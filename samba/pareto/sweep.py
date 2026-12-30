# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Weighted-sum Pareto front sweep for cost-emissions trade-offs.

.. warning::

   The ''samba pareto'' sweep generates a **weighted-sum approximation** of
   the Pareto front -- one solution per alpha (carbon price) value.  This is NOT a
   true Pareto-efficient set; non-convex regions of the true Pareto frontier
   can be missed.  The results are suitable for sensitivity analysis and
   scenario comparison, but should not be presented as an exact Pareto front
   in publications without this qualification.

Running N points at ~1-5 min each means a 10-point sweep takes 10-50 minutes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np

if TYPE_CHECKING:
    from samba.run_result.reader import RunResult
    from samba.scenario.models import Scenario
    from samba.weather import WeatherData

log = logging.getLogger(__name__)

__all__ = [
    "ParetoPoint",
    "default_alpha_range",
    "run_pareto_sweep",
    "run_pareto_sweep_epsilon",
]


@dataclass
class ParetoPoint:
    """A single point on the weighted-sum Pareto approximation.

    Attributes
    ----------
    alpha:
        Carbon price used for this run [$/kg CO2].  ''0.0'' = cost-only.
    npc:
        Net Present Cost [$].
    lem:
        Levelised Emissions Metric [kg CO2 / kWh delivered].
    total_emissions_kg:
        Total annual CO2-equivalent emissions [kg/yr].
    sizing:
        Dict of component capacities: ''pv_kw'', ''battery_kwh'',
        ''battery_kw'', ''inverter_kw'', ''wt_kw'', ''dg_kw''.
    run_dir:
        Path to the artifact directory for this point (or ''Path(".")'' when
        *output_dir* was ''None'').
    dominated:
        ''True'' when another point in the sweep has NPC and total emissions
        both no higher, and at least one of them strictly lower.
        Set by :func:'run_pareto_sweep' after all points are collected.
    """

    alpha: float
    npc: float
    lem: float
    total_emissions_kg: float
    sizing: dict[str, float] = field(default_factory=dict)
    run_dir: Path = field(default_factory=lambda: Path("."))
    dominated: bool = False
    # emissions cap for epsilon-constraint points (None = weighted-sum point)
    epsilon: float | None = None
    # the solver ran out of time: this is the best design found, not the optimum
    time_limit_reached: bool = False
    optimality_gap: float | None = None


def default_alpha_range(n_points: int = 10) -> list[float]:
    """Return a list of *n_points* alpha values suitable for a Pareto sweep.

    The range starts at ''0.0'' (cost-only) and continues with
    ''n_points - 1'' log-spaced values from ''0.001'' to ''50.0''
    [$/kg CO2].  Log-spacing concentrates points near the cost-optimal
    end where the transition from cost-only to emissions-penalised
    behaviour occurs.

    Parameters
    ----------
    n_points:
        Total number of alpha values including the ''0.0'' point.

    Returns
    -------
    list[float]
    """
    if n_points < 1:
        raise ValueError("n_points must be >= 1")
    if n_points == 1:
        return [0.0]
    tail = list(np.logspace(np.log10(0.001), np.log10(50.0), n_points - 1))
    return [0.0] + tail


def run_pareto_sweep(
    scenario: object,  # samba.scenario.models.Scenario
    load_kw: np.ndarray,
    alphas: list[float],
    run_base_dir: Path | str | None = None,
    pv_per_kwp: np.ndarray | None = None,
    wind_power_kw: np.ndarray | None = None,
    config: object | None = None,  # samba.solver.runner.SolverConfig
    progress_callback: Callable[[int, int, float], None] | None = None,
    scenario_dir: Path | str | None = None,
    weather: WeatherData | None = None,
) -> list[ParetoPoint]:
    """Run SAMBA for each alpha value in *alphas* and return colected Pareto points.

    Each call resolves the tariff arrays once from the base scenario, then
    loops over *alphas*, overriding ''scenario.objective.emissions_weight''
    for each solve.  Arrays (load, PV, wind) are reused across calls.

    Parameters
    ----------
    scenario:
        Validated :class:'~samba.scenario.models.Scenario' base case.
    load_kw:
        Hourly load profile [kW], shape ''(8760,)''.
    alphas:
        Ordered list of carbon prices [$/kg CO2].  Include ''0.0'' to
        capture the cost-only reference point.
    run_base_dir:
        If given, artifact directories are written under this path (one
        sub-directory per alpha point).  ''None'' = in-memory only.
    pv_per_kwp:
        Normalised PV output per kWp [fraction], shape ''(8760,)'' or
        ''None'' if no PV component.
    wind_power_kw:
        Per-turbine wind power [kW], shape ''(8760,)'' or ''None'' if no
        wind component.
    config:
        :class:'~samba.solver.runner.SolverConfig' instance or ''None''
        (uses the default HiGHS configuration).
    progress_callback:
        Optional ''(point_index, total_points, alpha) -> None'' callable
        invoked before each solve for progress reporting.
    scenario_dir:
        Directory that relative data file paths start from.
    weather:
        Weather for heat pumps and degree-day loads.  ''None'' = read it once
        from the scenario's weather source, if a thermal model needs it.

    Returns
    -------
    list[ParetoPoint]
        All collected points, sorted by NPC ascending.  The ''dominated''
        flag is set on each point: a point is dominated if another has NPC
        and total emissions both no higher, and at least one strictly lower.
    """
    import samba
    from samba.input_resolver import resolve_thermal_weather
    from samba.scenario import ScenarioValidationError
    from samba.scenario.models import Objective
    from samba.solver.runner import SolverConfig, check_budget

    solver_config: SolverConfig | None = cast("SolverConfig | None", config)

    run_base = Path(run_base_dir) if run_base_dir is not None else None
    # Checked and read once, before the solves: an error in a solve only skips that point.
    check_budget(cast("Scenario", scenario))
    weather = resolve_thermal_weather(cast("Scenario", scenario), scenario_dir, weather)

    points: list[ParetoPoint] = []
    n = len(alphas)

    for i, alpha in enumerate(alphas):
        if progress_callback is not None:
            progress_callback(i, n, alpha)

        log.info("Pareto sweep: point %d/%d  alpha=%.4f $/kg CO2", i + 1, n, alpha)

        # Build modified scenario: override objective only
        if alpha > 0.0:
            modified_obj = Objective(type="cost_and_emissions", emissions_weight=alpha)
        else:
            modified_obj = Objective(type="cost", emissions_weight=alpha)
        modified_scenario = scenario.model_copy(update={"objective": modified_obj})  # type: ignore[attr-defined]

        # Determine per-point output directory
        point_dir: Path | None = None
        if run_base is not None:
            alpha_label = f"alpha_{alpha:.6g}".replace(".", "_")
            point_dir = run_base / alpha_label

        try:
            result = samba.run(
                modified_scenario,
                load_kw=load_kw,
                pv_per_kwp=pv_per_kwp,
                wind_power_kw=wind_power_kw,
                output_dir=point_dir,
                config=solver_config,
                scenario_dir=scenario_dir,
                weather=weather,
            )
        except ScenarioValidationError:
            raise  # it would fail every point
        except Exception:
            log.exception("Pareto sweep: point %d (alpha=%.4g) failed -- skipping", i + 1, alpha)
            continue

        # Extract sizing dict from the sizing DataFrame
        sizing_dict: dict[str, float] = {}
        if result.sizing is not None and not result.sizing.empty:
            for _, row in result.sizing.iterrows():
                comp: str = str(row["component"])
                sizing_dict[comp] = float(row["capacity"])

        point = ParetoPoint(
            alpha=alpha,
            npc=result.kpis.get("npc", float("inf")),
            lem=result.kpis.get("lem", 0.0),
            total_emissions_kg=result.kpis.get("total_emissions_kg", 0.0),
            sizing=sizing_dict,
            run_dir=result.run_dir or Path("."),
            **_time_limit_fields(result, f"alpha={alpha:.4g}"),
        )
        points.append(point)
        log.info(
            "  NPC=%.2f  LEM=%.4f kg/kWh  emissions=%.1f kg/yr",
            point.npc,
            point.lem,
            point.total_emissions_kg,
        )

    # Sort by NPC ascending, then mark dominated points
    points.sort(key=lambda p: p.npc)
    _mark_dominated(points)
    return points


def run_pareto_sweep_epsilon(
    scenario: object,  # samba.scenario.models.Scenario
    load_kw: np.ndarray,
    n_points: int = 10,
    run_base_dir: Path | str | None = None,
    pv_per_kwp: np.ndarray | None = None,
    wind_power_kw: np.ndarray | None = None,
    config: object | None = None,  # samba.solver.runner.SolverConfig
    progress_callback: Callable[[int, int, float], None] | None = None,
    scenario_dir: Path | str | None = None,
    weather: WeatherData | None = None,
) -> list[ParetoPoint]:
    """Trace the Pareto front by the **epsilon-constraint** method.

    Unlike :func:`run_pareto_sweep` (weighted-sum, convex-hull only), this caps
    annual emissions at a series of thresholds and minimises cost subject to each
    cap, so it can recover **non-convex** regions of the true frontier.

    The two endpoints are found first: a cost-only solve (max emissions, min cost)
    and a strongly emissions-weighted solve (min achievable emissions). The cap is
    then swept linearly between them; each interior point is a cost-minimising solve
    with ``constraints.max_total_emissions_kg = epsilon``.

    The cap covers grid imports, gas and all diesel fuel, no-load fuel included, so the
    reported ``total_emissions_kg`` stays within it.

    Returns the collected points sorted by NPC ascending (``dominated`` flagged).
    """
    import samba
    from samba.input_resolver import resolve_thermal_weather
    from samba.scenario import ScenarioValidationError
    from samba.scenario.models import Objective
    from samba.solver.runner import SolverConfig, check_budget

    if n_points < 2:
        raise ValueError("epsilon sweep needs n_points >= 2 (two endpoints)")

    solver_config: SolverConfig | None = cast("SolverConfig | None", config)
    run_base = Path(run_base_dir) if run_base_dir is not None else None
    # Checked and read once, before the solves: an error in a solve only skips that point.
    check_budget(cast("Scenario", scenario))
    weather = resolve_thermal_weather(cast("Scenario", scenario), scenario_dir, weather)
    sc: Any = scenario

    def _solve(modified: Any, label: str, epsilon: float | None) -> ParetoPoint | None:
        point_dir = run_base / label if run_base is not None else None
        try:
            result = samba.run(
                modified,
                load_kw=load_kw,
                pv_per_kwp=pv_per_kwp,
                wind_power_kw=wind_power_kw,
                output_dir=point_dir,
                config=solver_config,
                scenario_dir=scenario_dir,
                weather=weather,
            )
        except ScenarioValidationError:
            raise  # it would fail every point
        except Exception:
            log.exception("Epsilon sweep: solve %r failed -- skipping", label)
            return None
        sizing_dict: dict[str, float] = {}
        if result.sizing is not None and not result.sizing.empty:
            for _, row in result.sizing.iterrows():
                sizing_dict[str(row["component"])] = float(row["capacity"])
        return ParetoPoint(
            alpha=0.0,
            npc=result.kpis.get("npc", float("inf")),
            lem=result.kpis.get("lem", 0.0),
            total_emissions_kg=result.kpis.get("total_emissions_kg", 0.0),
            sizing=sizing_dict,
            run_dir=result.run_dir or Path("."),
            epsilon=epsilon,
            **_time_limit_fields(result, label),
        )

    # Endpoint 1: cost-only (max emissions / min cost)
    if progress_callback is not None:
        progress_callback(0, n_points, 0.0)
    cost_only = sc.model_copy(update={"objective": Objective(type="cost")})
    p_cost = _solve(cost_only, "epsilon_cost_only", None)

    # Endpoint 2: strongly emissions-weighted (min achievable emissions)
    if progress_callback is not None:
        progress_callback(1, n_points, 0.0)
    min_emis_obj = Objective(type="cost_and_emissions", emissions_weight=1.0e6)
    min_emis = sc.model_copy(update={"objective": min_emis_obj})
    p_min = _solve(min_emis, "epsilon_min_emissions", None)

    points: list[ParetoPoint] = [p for p in (p_cost, p_min) if p is not None]

    # Interior caps swept between the two endpoints' emissions.
    if p_cost is not None and p_min is not None and n_points > 2:
        e_high = p_cost.total_emissions_kg
        e_low = p_min.total_emissions_kg
        if e_high > e_low:
            interior = np.linspace(e_low, e_high, n_points)[1:-1]
            base_constraints = sc.constraints
            for i, eps in enumerate(interior):
                if progress_callback is not None:
                    progress_callback(i + 2, n_points, float(eps))
                new_constraints = base_constraints.model_copy(
                    update={"max_total_emissions_kg": float(eps)}
                )
                modified = sc.model_copy(
                    update={
                        "objective": Objective(type="cost"),
                        "constraints": new_constraints,
                    }
                )
                pt = _solve(modified, f"epsilon_{eps:.6g}".replace(".", "_"), float(eps))
                if pt is not None:
                    points.append(pt)

    points.sort(key=lambda p: p.npc)
    _mark_dominated(points)
    return points


def write_pareto_results(points: list[ParetoPoint], output_path: Path | str) -> None:
    """Write ''pareto_front.csv'' and ''pareto_front.json'' to *output_path*.

    Parameters
    ----------
    points:
        List of :class:'ParetoPoint' objects from :func:'run_pareto_sweep'.
    output_path:
        Directory where the output files are written (created if missing).
    """
    import json

    import pandas as pd

    out = Path(output_path)
    out.mkdir(parents=True, exist_ok=True)

    rows = [
        {
            "alpha": p.alpha,
            "epsilon": p.epsilon,
            "npc": p.npc,
            "lem": p.lem,
            "total_emissions_kg": p.total_emissions_kg,
            "dominated": p.dominated,
            "time_limit_reached": p.time_limit_reached,
            "optimality_gap": p.optimality_gap,
            "run_dir": str(p.run_dir),
            **{f"size_{k}": v for k, v in p.sizing.items()},
        }
        for p in points
    ]
    df = pd.DataFrame(rows)
    df.to_csv(out / "pareto_front.csv", index=False)

    json_data = [
        {
            "alpha": p.alpha,
            "epsilon": p.epsilon,
            "npc": p.npc,
            "lem": p.lem,
            "total_emissions_kg": p.total_emissions_kg,
            "dominated": p.dominated,
            "time_limit_reached": p.time_limit_reached,
            "optimality_gap": p.optimality_gap,
            "sizing": p.sizing,
            "run_dir": str(p.run_dir),
        }
        for p in points
    ]
    (out / "pareto_front.json").write_text(json.dumps(json_data, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _time_limit_fields(result: RunResult, label: str) -> dict[str, Any]:
    """Return the ParetoPoint fields on the time limit; warn, naming the point, if reached."""
    out_of_time = result.metadata["status"] == "time_limit"
    if out_of_time:
        log.warning("Pareto point %s: %s", label, result.metadata["warning"])
    return {
        "time_limit_reached": out_of_time,
        "optimality_gap": result.metadata["optimality_gap"],
    }


def _mark_dominated(points: list[ParetoPoint]) -> None:
    """Set ''point.dominated'' on every point that another point beats.

    One point beats another when its NPC and total emissions are both no higher
    and at least one is strictly lower, so exact ties do not dominate each other.
    Total emissions are what the sweeps price or cap.  LEM would not do: its
    denominator, the electricity served, differs between points.
    """
    costs = [(p.npc, p.total_emissions_kg) for p in points]
    for point, (npc, kg) in zip(points, costs, strict=True):
        point.dominated = any(
            other != (npc, kg) and other[0] <= npc and other[1] <= kg for other in costs
        )
