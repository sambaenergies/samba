# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Solver runner for oemof-solph energy system models.

This module wraps the oemof-solph / Pyomo solve call with:

* A typed :class:'SolverConfig' configuration dataclass.
* A clean exception hierarchy for all failure modes.
* Deterministic termination-condition inspection (uses ''allow_nonoptimal=True''
  so we control the error type, rather than parsing exception message strings).
* Constraint injection (calls :func:'inject_hard_constraints' between model
  construction and the solve call -- Pyomo constraints must be added before
  ''model.solve()'').
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import oemof.solph as solph
import pyomo.environ as pyo

from samba.compiler.constraints import (
    fix_grid_direction,
    fixed_purchases,
    inject_hard_constraints,
    inject_net_metering,
    limit_resale,
)
from samba.tariff.endogenous import TIERED_TYPES, inject_tiered_cost, solver_tier_specs

if TYPE_CHECKING:
    from samba.scenario.models import Scenario

log = logging.getLogger(__name__)

# The largest gap at which a design found by the time limit is still worth reporting.
MAX_USABLE_GAP = 0.20
_NOT_USABLE = (
    "The solver reached its time limit, and the best design found so far is not usable: {}. "
    "Increase the time limit."
)

__all__ = [
    "SolverConfig",
    "SolverError",
    "InfeasibleError",
    "SolverNotFoundError",
    "SolverTimeLimitError",
    "check_budget",
    "solve",
]


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass
class SolverConfig:
    """Configuration for the LP/MILP solver.

    Attributes
    ----------
    solver_name:
        Solver name passed to Pyomo's ''SolverFactory''.  Defaults to
        ''"appsi_highs"'' (HiGHS via Pyomo's APPSI interface, free and
        pip-installable via ''highspy'').  Also accepts ''"cbc"'' or ''"glpk"''.
    solver_io:
        Pyomo solver interface format.  ''""'' (empty) means auto-detect:
        HiGHS (''appsi_highs'') uses ''None'' (APPSI -- no LP file, calls
        ''highspy'' Python bindings directly); CBC/GLPK use ''"lp"''.
        Set explicitly to override.
    time_limit_s:
        Wall-clock time limit in seconds, for LP and MILP models alike.  The
        solver is asked to stop after this many seconds, and can take longer to do so.
        A MILP solved with HiGHS then returns the best design found so far, if its gap
        is at most ''MAX_USABLE_GAP''.  ''0'' means no limit.
    mip_gap:
        Relative MIP optimality gap.  HiGHS: ''mip_rel_gap''; CBC: ''ratioGap''.
        Has no effect for pure LP problems.
    milp_time_limit_s:
        Time limit used instead of ''time_limit_s'' when the model has integer
        or binary variables.  ''None'' (default) means use ''time_limit_s''.
    milp_mip_gap:
        Gap used instead of ''mip_gap'' when the model has integer or binary
        variables.  ''None'' (default) means use ''mip_gap''.
    output_verbose:
        If ''True'', solver output is streamed to stdout (''tee=True'').
    kibam_validate:
        If ''True'' (default), the KiBaM two-tank feasibility check runs after
        the solve when ''battery.chemistry == "kibam"''.  Set ''False'' to skip.
    strict_kibam:
        If ''True'', KiBaM dispatch violations detected by the post-solve check
        raise :class:'~samba.compiler.constraints.ConstraintViolationError'
        instead of only logging a warning.  Defaults to ''False'' because the
        LP relaxation produces a small, bounded number of violations near low
        SOC (see ''docs/known-limitations.md''); enable it to fail hard.
    """

    solver_name: str = "appsi_highs"
    solver_io: str = ""  # "" = auto-detect: None for appsi_highs, "lp" for CBC/GLPK
    time_limit_s: int = 1200
    mip_gap: float = 0.02
    output_verbose: bool = False
    # MILP-specific overrides; None = use time_limit_s / mip_gap
    milp_time_limit_s: int | None = None
    milp_mip_gap: float | None = None
    # KiBaM post-solve validation (only runs when battery.chemistry == "kibam")
    kibam_validate: bool = True  # set False to skip two-tank feasibility check
    strict_kibam: bool = False  # if True, KiBaM dispatch violations raise instead of warn


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class SolverError(RuntimeError):
    """Base class for all solver-related failures."""


class InfeasibleError(SolverError):
    """Raised when the problem is infeasible or unbounded."""


class SolverNotFoundError(SolverError):
    """Raised when the requested solver executable is not installed."""


class SolverTimeLimitError(SolverError):
    """Raised when the solver hit the time limit without a design to return."""


def time_limit_warning(gap: float) -> str:
    """Tell the user that a design is the best found in time, and how good it is."""
    return (
        "The solver reached its time limit. This is the best design found so far; the "
        f"optimised cost (not NPC) could still fall by up to {gap:.1%}. Increase the time "
        "limit to search on."
    )


def falling_tiers_warning(scenario: Scenario) -> str | None:
    """Tell the user when the design was made with approximate prices, or return ''None''."""
    grid, buy = scenario.components.grid, scenario.tariff.buy
    if grid is None or not grid.enabled or scenario.constraints.force_grid_disconnect:
        return None
    if buy.type not in TIERED_TYPES or solver_tier_specs(buy) is not None:
        return None
    return (
        "tariff.buy gets cheaper in a higher tier. The bill is exact, but the design was "
        "chosen with prices placed by the base load, so a cheaper design may exist, above all "
        "with a heat pump or an EV, whose use is not in the base load."
    )


def _check_gap(gap: float | None) -> None:
    """Raise :class:'SolverTimeLimitError' unless *gap* is known and at most ''MAX_USABLE_GAP''."""
    if gap is None or not math.isfinite(gap):
        problem = "the solver cannot tell yet how far it is from the best one"
    elif gap > MAX_USABLE_GAP:
        problem = (
            f"the optimised cost could still fall by up to {gap:.1%} "
            f"(at most {MAX_USABLE_GAP:.0%} is accepted)"
        )
    else:
        return
    raise SolverTimeLimitError(_NOT_USABLE.format(problem))


def _is_not_replacement(record: logging.LogRecord) -> bool:
    """Drop Pyomo's "modelling error" warning about oemof's non-convex flow block.

    The block sets its start-up and activity costs twice, to the same value.
    """
    message = record.getMessage()
    return not ("Implicitly replacing" in message and "NonConvexFlowBlock" in message)


# ---------------------------------------------------------------------------
# Solve function
# ---------------------------------------------------------------------------


def _infeasible_message(scenario: Scenario) -> str:
    """List the limits that are set, because the solver does not say which one fails."""
    limits = scenario.constraints
    grid = scenario.components.grid
    found: list[str] = []
    hints = ["allow more generation or storage"]
    parts = scenario.components
    thermal, pump, gas = scenario.load.thermal, parts.heat_pump, parts.gas_supply
    if thermal is not None and thermal.enabled:
        found.append(f"constraints.thermal_lpsp_max = {limits.thermal_lpsp_max:g}")
        hints.append("raise thermal_lpsp_max to accept some unmet heating or cooling")
        mode = pump.mode if pump is not None and pump.enabled else None
        if mode == "heating_only":
            hints.append(
                "if there is cooling demand (degree_day loads have it above "
                "cooling_setpoint_c), let the heat pump cool, because nothing else can"
            )
        if mode == "cooling_only" and not (gas is not None and gas.enabled):
            hints.append("if there is heating demand, add a heat source, because there is none")
    diesel, battery = parts.diesel_generator, parts.battery
    if limits.max_annual_diesel_l is not None and diesel is not None and diesel.enabled:
        found.append(f"constraints.max_annual_diesel_l = {limits.max_annual_diesel_l:g}")
        hints.append("raise the diesel limit")
    if limits.max_battery_cycles_yr is not None and battery is not None and battery.enabled:
        found.append(f"constraints.max_battery_cycles_yr = {limits.max_battery_cycles_yr:g}")
        hints.append("raise the battery cycle limit")
    if limits.min_renewable_fraction > 0.0:
        found.append(f"constraints.min_renewable_fraction = {limits.min_renewable_fraction:g}")
        hints.append("lower the renewable target (sold and dumped energy do not count towards it)")
    if scenario.project.budget is not None:
        found.append(f"project.budget = {scenario.project.budget:g}")
        hints.append("raise the budget")
    if limits.max_total_emissions_kg is not None:
        found.append(f"constraints.max_total_emissions_kg = {limits.max_total_emissions_kg:g}")
        hints.append("raise the emissions limit")
    if grid is not None and grid.enabled and not limits.force_grid_disconnect:
        found.append(f"components.grid.capacity_kw = {grid.capacity_kw:g}")
        if limits.min_renewable_fraction > 0.0:
            hints.append(
                "raise the grid capacity if it is too small for the load "
                "(this does not help to reach the renewable target)"
            )
        else:
            hints.append("raise the grid capacity")
    found.append(f"constraints.max_lpsp = {limits.max_lpsp:g}")
    hints.append("raise max_lpsp to accept some unmet load")
    return (
        "Problem is infeasible: no design meets the demand within all limits. "
        f"Limits set: {', '.join(found)}. Component sizes that are fixed or capped also "
        f"limit the design. What can help: {'; '.join(hints)}."
    )


def check_budget(scenario: Scenario) -> None:
    """Raise if the components that are not sized already cost more than the budget."""
    budget = scenario.project.budget
    if budget is None:
        return
    costs = fixed_purchases(scenario)
    if sum(costs.values()) > budget:
        listed = ", ".join(f"{name} {cost:,.0f}" for name, cost in costs.items())
        raise InfeasibleError(
            f"project.budget = {budget:,.0f} does not cover the components whose size is "
            f"fixed: {listed}. Raise the budget, or remove or shrink a component."
        )


def solve(
    energy_system: Any,  # solph.EnergySystem
    scenario: Scenario,
    config: SolverConfig | None = None,
) -> Any:  # solph.Results
    """Solve *energy_system* and return a :class:'solph.Results' object.

    The function:

    1. Builds a ''solph.Model'' from the energy system.
    2. Injects hard Pyomo constraints (budget, min-RE fraction) via
       :func:'~samba.compiler.constraints.inject_hard_constraints'.
    3. Calls ''model.solve(allow_nonoptimal=True)'' so we can inspect the
       termination condition ourselves.
    4. Raises a typed exception for infeasible, not-found, or time-limit
       outcomes.
    5. Solves again if the site buys and resells power in the same hour, with
       each such hour held to buying or selling.
    6. Returns the ''solph.Results'' that ''model.solve()'' produced.  The
       design meets every limit, also after a time-out.

    Parameters
    ----------
    energy_system:
        A fully compiled ''solph.EnergySystem'' (from Phase 4).
    scenario:
        The validated scenario; passed to :func:'inject_hard_constraints' so
        constraint parameters are available.
    config:
        Solver configuration.  Defaults to ''SolverConfig()'' (HiGHS, 1200 s).

    Returns
    -------
    solph.Results
        Solver outcome in ''results.solver''.  Access flows via
        ''results.get("flow")'', investments via ''results.get("invest")'',
        and storage content via ''results.get("storage_content")''.

    Raises
    ------
    SolverNotFoundError
        If the solver executable is not found on ''PATH''.
    InfeasibleError
        If the problem is infeasible or unbounded, or the budget does not cover
        the components whose size is fixed.
    SolverTimeLimitError
        If the solver hit the time limit without a design to return: no feasible
        design found, a gap that is unknown or above ''MAX_USABLE_GAP'', an LP, or
        a solver other than HiGHS.
    SolverError
        For any other non-optimal termination.
    """
    if config is None:
        config = SolverConfig()

    check_budget(scenario)

    # ------------------------------------------------------------------
    # 1. Build Pyomo model
    # ------------------------------------------------------------------
    log.info("Building solph.Model ...")
    pyomo_log = logging.getLogger("pyomo.core")
    pyomo_log.addFilter(_is_not_replacement)
    try:
        model: Any = solph.Model(energy_system)
    finally:
        pyomo_log.removeFilter(_is_not_replacement)

    # ------------------------------------------------------------------
    # 2. Inject hard constraints (must happen before model.solve())
    # ------------------------------------------------------------------
    inject_hard_constraints(model, scenario, energy_system)

    # ------------------------------------------------------------------
    # 2b. Charge tiered buying prices by the energy bought each month
    # ------------------------------------------------------------------
    tier_specs = solver_tier_specs(scenario.tariff.buy)
    tier_prices = None
    if tier_specs is not None:
        from samba.economics.npc import grid_price_factor  # lazy import to avoid circular deps

        factor = grid_price_factor(scenario.project)
        inject_tiered_cost(model, energy_system, tier_specs, price_factor=factor)
        tier_prices = [factor * spec.rates[0] for spec in tier_specs]
    warning = falling_tiers_warning(scenario)
    if warning is not None:
        log.warning(warning)

    if scenario.tariff.nem is not None:
        inject_net_metering(model, scenario, energy_system)

    # ------------------------------------------------------------------
    # 3. Solve, twice where power sells for more than it costs
    # ------------------------------------------------------------------
    resale_hours = limit_resale(model, energy_system, tier_prices)
    results = _run(model, scenario, config)
    if resale_hours and fix_grid_direction(model, energy_system, resale_hours):
        log.info("Solving again with each hour either buying or selling")
        results = _run(model, scenario, config)
    return results


def _run(model: Any, scenario: Scenario, config: SolverConfig) -> Any:
    """Solve *model* and raise a typed exception unless it gives a usable design."""
    t0 = time.perf_counter()

    # ------------------------------------------------------------------
    # 1. Detect MILP mode.  oemof registers NonConvexFlowBlock on every model,
    # so look for integer or binary variables instead.
    # ------------------------------------------------------------------
    is_milp = any(not var.is_continuous() for var in model.component_data_objects(pyo.Var))
    effective_time_limit = config.time_limit_s
    effective_mip_gap = config.mip_gap
    if is_milp and config.milp_time_limit_s is not None:
        effective_time_limit = config.milp_time_limit_s
    if is_milp and config.milp_mip_gap is not None:
        effective_mip_gap = config.milp_mip_gap

    # ------------------------------------------------------------------
    # 2. Solve (allow_nonoptimal=True so we inspect the condition ourselves)
    # ------------------------------------------------------------------
    log.info(
        "Solving with solver=%r  time_limit=%ds  mip_gap=%.3f  milp=%s ...",
        config.solver_name,
        effective_time_limit,
        effective_mip_gap,
        is_milp,
    )

    # Build solver-specific keyword arguments.
    #
    # HiGHS (via oemof's native "highs" path: Pyomo APPSI + highspy Python API)
    #   options are passed to HiGHS by name: time_limit (seconds), mip_rel_gap
    #
    # CBC / GLPK (LP-file interface, via oemof's model.solve())
    #   solver_io="lp", options passed via cmdline_options dict
    #   CBC keys: sec (seconds), ratioGap (float)
    #   GLPK keys: tmlim (seconds), mipgap (float)
    solver_name_lower = config.solver_name.lower()
    _is_highs = solver_name_lower in ("highs", "highs_cmdline", "appsi_highs")
    _is_glpk = solver_name_lower == "glpk"

    try:
        if _is_highs:
            highs_options: dict[str, Any] = {"mip_rel_gap": effective_mip_gap}
            if effective_time_limit > 0:
                highs_options["time_limit"] = float(effective_time_limit)
            results = model.solve(
                solver="highs",
                allow_nonoptimal=True,
                solve_kwargs={"tee": config.output_verbose},
                cmdline_options=highs_options,
            )

        elif _is_glpk:
            solver_io = config.solver_io or "lp"
            glpk_cmdline: dict[str, Any] = {"mipgap": str(effective_mip_gap)}
            if effective_time_limit > 0:
                glpk_cmdline["tmlim"] = str(effective_time_limit)
            results = model.solve(
                solver=config.solver_name,
                solver_io=solver_io,
                allow_nonoptimal=True,
                solve_kwargs={"tee": config.output_verbose},
                cmdline_options=glpk_cmdline,
            )

        else:
            # CBC (default) and any other LP-file solver
            solver_io = config.solver_io or "lp"
            cbc_cmdline: dict[str, Any] = {"ratioGap": str(effective_mip_gap)}
            if effective_time_limit > 0:
                cbc_cmdline["sec"] = str(effective_time_limit)
            results = model.solve(
                solver=config.solver_name,
                solver_io=solver_io,
                allow_nonoptimal=True,
                solve_kwargs={"tee": config.output_verbose},
                cmdline_options=cbc_cmdline,
            )

    except (SolverError, SolverNotFoundError, SolverTimeLimitError, InfeasibleError):
        raise  # re-raise our own typed exceptions unchanged
    except Exception as exc:
        # This branch handles hard failures (solver not installed, Python
        # error, etc.) -- NOT non-optimal termination (that never raises when
        # allow_nonoptimal=True).
        msg = str(exc).lower()
        # Some solver interfaces raise "A feasible solution was not found".
        # Check this BEFORE the generic "not found" test so it isn't
        # mis-classified as SolverNotFoundError.
        if "feasible solution was not found" in msg or "infeasible" in msg:
            raise InfeasibleError(
                f"Solver '{config.solver_name}' reported infeasibility: {exc}"
            ) from exc
        if (
            "not found" in msg
            or "executable" in msg
            or "applicationerror" in msg
            or "no solver" in msg
            or "notfound" in msg
            or "unavailable" in msg
        ):
            raise SolverNotFoundError(
                f"Solver '{config.solver_name}' not found. "
                "Install HiGHS with: pip install highspy  (recommended), "
                "or use: solver_name='cbc' (pip install coincbc)."
            ) from exc
        raise SolverError(f"Solver raised an unexpected error: {exc}") from exc

    # ------------------------------------------------------------------
    # 3. Inspect termination condition
    # ------------------------------------------------------------------
    tc = str(results.solver.termination_condition).lower()
    status = str(results.solver.status).lower()
    build_time = time.perf_counter() - t0
    log.info("Solver finished in %.1f s -- status=%r  tc=%r", build_time, status, tc)

    if "infeasible" in tc or "infeasible" in status:
        raise InfeasibleError(_infeasible_message(scenario))
    if "unbounded" in tc:
        raise InfeasibleError(
            "Problem is unbounded: cost can fall without limit. Check for "
            "negative prices or export revenue with no capacity limit."
        )
    # "maxtimelimit", "timelimit", "time" are all CBC / pyomo variants
    if "time" in tc:
        # An unfinished LP is only feasible, with no gap to say how good it is.
        if _is_highs and is_milp and results.solver.best_feasible_objective is not None:
            _check_gap(results.solver.gap)
            return results
        raise SolverTimeLimitError(
            f"Solver hit the time limit ({effective_time_limit} s) before "
            "finding a design to return. Increase time_limit_s or simplify "
            "the scenario."
        )
    if "optimal" not in tc:
        raise SolverError(
            f"Solver returned a non-optimal status: tc={tc!r}  status={status!r}. "
            "Check solver output for details."
        )

    return results
