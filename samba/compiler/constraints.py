# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Hard constraint injection for oemof-solph models.

This module is called from Phase 5's ''solve()'' function **after**
''model = solph.Model(energy_system)'' has been created and **before**
''model.solve()'' is called.

Constraint mapping
------------------
Every field in :class:'~samba.scenario.models.Constraints' maps to a hard
model constraint here, except as noted:

+--------------------------------+---------------------------------------+--------+
| Schema field                   | Implementation                        | Phase  |
+================================+=======================================+========+
| ''force_grid_disconnect''      | Compiler guard (no Grid nodes added)  | 4      |
+--------------------------------+---------------------------------------+--------+
| ''min_renewable_fraction''     | Pyomo ''Constraint'' on model         | 4/5    |
+--------------------------------+---------------------------------------+--------+
| ''budget''                     | Pyomo ''Constraint'' on invest vars   | 4/5    |
+--------------------------------+---------------------------------------+--------+
| ''max_lpsp''                   | Pyomo ''Constraint'', only together   | 5      |
|                                | with ''min_renewable_fraction''       |        |
+--------------------------------+---------------------------------------+--------+
| ''thermal_lpsp_max''           | As ''max_lpsp''                       | 5      |
+--------------------------------+---------------------------------------+--------+
| ''max_annual_diesel_l''        | Not enforced yet                      | -      |
+--------------------------------+---------------------------------------+--------+
| ''max_battery_cycles_yr''      | Not enforced yet                      | -      |
+--------------------------------+---------------------------------------+--------+
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from samba.thermal.cop import lowest_cops

if TYPE_CHECKING:
    import oemof.solph as solph

    from samba.scenario.models import Scenario

log = logging.getLogger(__name__)

__all__ = ["ConstraintViolationError", "inject_hard_constraints"]


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class ConstraintViolationError(Exception):
    """Raised when a post-solve or post-process hard constraint is violated.

    Attributes
    ----------
    field:
        The Scenario constraints field name that was violated.
    value:
        The computed value from the solve results.
    limit:
        The allowed limit defined in the scenario.
    deviation:
        ''value - limit'' (positive means over-limit).
    """

    def __init__(
        self,
        field: str,
        value: float,
        limit: float,
        deviation: float,
        message: str = "",
    ) -> None:
        self.field = field
        self.value = value
        self.limit = limit
        self.deviation = deviation
        msg = message or (
            f"Constraint violated: {field}={value:.6g} exceeds limit {limit:.6g} "
            f"(deviation={deviation:+.6g})"
        )
        super().__init__(msg)


# ---------------------------------------------------------------------------
# Constraint injector
# ---------------------------------------------------------------------------


def inject_hard_constraints(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Add hard Pyomo constraints to *model* before calling ''model.solve()''.

    ''force_grid_disconnect'' is applied when the system is compiled, not here.
    ''max_lpsp'' and ''thermal_lpsp_max'' are added only with ''min_renewable_fraction'' (#129).

    Parameters
    ----------
    model:
        The ''solph.Model'' (Pyomo ''ConcreteModel'') built from *energy_system*.
    scenario:
        Validated scenario -- constraint parameters are read from
        ''scenario.constraints''.
    energy_system:
        The ''solph.EnergySystem'' that was compiled; used to look up node
        references when building Pyomo expressions.

    Notes
    -----
    Pyomo constraints are added via ''model.add_component(name, constraint_obj)''.
    The oemof-solph flow variable block is ''model.flow'' with keys
    ''(source_node, target_node, period, timestep)''.
    """
    constraints = scenario.constraints

    if constraints.min_renewable_fraction > 0.0:
        _inject_min_renewable_fraction(model, scenario, energy_system)

    if scenario.project.budget is not None:
        _inject_budget_constraint(model, scenario, energy_system)

    demand_charge = getattr(scenario.tariff, "demand_charge", None)
    if demand_charge is not None and demand_charge.rate_per_kw_month > 0.0:
        _inject_demand_charge(model, scenario, energy_system)

    if constraints.max_total_emissions_kg is not None:
        _inject_max_emissions(model, scenario, energy_system)

    diesel = scenario.components.diesel_generator
    if diesel is not None and diesel.enabled and diesel.intercept_l_per_kw_hr > 0.0:
        _limit_diesel_to_usable_output(model, energy_system)


# ---------------------------------------------------------------------------
# Individual constraint builders
# ---------------------------------------------------------------------------


def _inject_min_renewable_fraction(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Require a minimum share of the electricity served to come from PV and wind.

    Constraint
    ----------
    .. math::

       \\sum_t (P_{grid,t} + P_{DG,t}) \\leq (1 - f_{RE}) \\cdot \\sum_t P_{served,t}

    where :math:`f_{RE}` = ``scenario.constraints.min_renewable_fraction`` and
    :math:`P_{served}` is the base load, heat pump electricity and the charging needed
    for driving, less thermal storage losses and unmet load.  This is the definition of the
    ``renewable_fraction`` KPI, see :func:`samba.run_result.kpis.compute_kpis`.

    Limiting what is bought and burned, instead of asking for PV and wind output,
    means that dumped and sold energy cannot meet the target, and that the origin
    of stored energy need not be tracked.  Everything is measured on the AC bus.

    Three ways to meet the target without serving the site better are ruled out:

    - Losing surplus PV in the EV battery.  EV use is therefore the fixed driving
      energy, not the charging the solver chooses.
    - Losing it in a thermal storage tank.  Heat pump electricity is therefore reduced
      by the tank's losses, valued at the lowest COP of the year so that losing heat
      never pays.
    - Leaving demand unserved.  Unmet electricity is held to ``max_lpsp`` of the base
      load, and unmet heating and cooling to ``thermal_lpsp_max`` of their demand.
      These loads are fixed, so the solver cannot raise the allowance.
    """
    import pyomo.environ as pyo

    limits = scenario.constraints
    frac = limits.min_renewable_fraction
    groups = energy_system.groups  # dict label -> Node
    ac_bus = groups.get("ac_bus")

    if ac_bus is None or groups.get("load") is None:
        log.warning("Cannot inject min_renewable_fraction: load or ac_bus not found in groups")
        return

    def _total(m: Any, source: str, target: str) -> Any:
        """Yearly energy from one node to another; 0 if either was not built."""
        a, b = groups.get(source), groups.get(target)
        if a is None or b is None:
            return 0.0
        return pyo.quicksum(m.flow[a, b, t] for t in m.TIMESTEPS)

    def _served(m: Any) -> Any:
        uses = ("load", "hp_heater", "hp_cooler", "hp_standby")
        served = sum(_total(m, "ac_bus", use) for use in uses)
        ev = scenario.components.ev
        if ev is not None:
            served += _total(m, "ev_bus", "ev_travel") * ev.charge_per_kwh_driven
        for mode, cop in lowest_cops(groups).items():
            bus, tank = f"{mode.removesuffix('ing')}_bus", f"thermal_storage_{mode}"
            served -= (_total(m, bus, tank) - _total(m, tank, bus)) / cop
        return served - _total(m, "unmet_load", "ac_bus")

    def _renewable_fraction_rule(m: Any) -> Any:
        non_renewable = _total(m, "grid_import", "ac_bus") + _total(m, "diesel_generator", "ac_bus")
        return non_renewable <= (1.0 - frac) * _served(m)

    model.add_component(
        "samba_min_renewable_fraction",
        pyo.Constraint(rule=_renewable_fraction_rule),
    )
    for unmet, bus, load, allowed in (
        ("unmet_load", "ac_bus", "load", limits.max_lpsp),
        ("heat_unmet", "heat_bus", "heat_load", limits.thermal_lpsp_max),
        ("cool_unmet", "cool_bus", "cool_load", limits.thermal_lpsp_max),
    ):
        if groups.get(unmet) is not None:
            cap = _total(model, unmet, bus) <= allowed * _total(model, bus, load)
            model.add_component(f"samba_min_renewable_fraction_{unmet}", pyo.Constraint(expr=cap))
    log.info("Injected min_renewable_fraction constraint (>= %.1f%%)", frac * 100)


def _inject_demand_charge(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Add a monthly-peak demand charge to the LP (v4).

    For each calendar month *m*, a non-negative peak variable ``peak[m]`` is
    constrained to be >= the grid import at every (eligible) timestep in that
    month, and ``rate_per_kw_month x Σ_m peak[m]`` is added to the objective.
    Because the peak enters the objective, the solver has an incentive to shave
    it (e.g. by discharging storage) rather than merely being billed for it.

    The objective term is in the same annual-cost basis as oemof's
    ``variable_costs`` (one representative year); the economics layer applies the
    present-worth factor in post-processing (see ``economics.cashflow._grid_costs``).
    """
    import pyomo.environ as pyo

    from samba.economics.npc import grid_price_factor
    from samba.tariff.demand import hour_month_index

    dc = scenario.tariff.demand_charge
    if dc is None or dc.rate_per_kw_month <= 0.0:
        return

    groups = energy_system.groups
    grid_import = groups.get("grid_import")
    ac_bus = groups.get("ac_bus")
    if grid_import is None or ac_bus is None:
        log.warning("Cannot inject demand_charge: grid_import or ac_bus not found in groups")
        return

    n_ts = len(list(model.TIMESTEPS))
    months = hour_month_index()  # (8760,) month index 0-11 per hour-of-year
    allowed_hours = set(dc.hours) if dc.hours is not None else None

    model.add_component("samba_demand_peak", pyo.Var(range(12), domain=pyo.NonNegativeReals))
    peak_var = model.samba_demand_peak

    def _peak_rule(m: Any, t: int) -> Any:
        if t >= n_ts or t >= months.shape[0]:
            return pyo.Constraint.Skip
        if allowed_hours is not None and (t % 24) not in allowed_hours:
            return pyo.Constraint.Skip
        month_idx = int(months[t])
        return peak_var[month_idx] >= m.flow[grid_import, ac_bus, t]

    model.add_component(
        "samba_demand_peak_con",
        pyo.Constraint(model.TIMESTEPS, rule=_peak_rule),
    )

    # Level price escalation over the project life, as the report's NPC does.
    rate = dc.rate_per_kw_month * grid_price_factor(scenario.project)
    model.objective.expr += rate * pyo.quicksum(peak_var[m] for m in range(12))
    log.info("Injected demand charge: %.2f $/kW-month (LP peak-shaving)", dc.rate_per_kw_month)


def _inject_max_emissions(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Cap annual CO2 at ``constraints.max_total_emissions_kg`` (epsilon-constraint, v4).

    Constraint
    ----------
    .. math::

       f_{grid} \\cdot \\sum_t P_{grid,t}
       + (\\sigma_{DG} \\cdot \\gamma_{DG}) \\cdot \\sum_t P_{DG,t}
       + (\\beta_{DG} \\cdot P_{rated} \\cdot \\gamma_{DG}) \\cdot \\sum_t u_t
       + \\gamma_{gas} \\cdot \\sum_t Q_{gas,t}
       \\leq \\varepsilon

    where :math:`f_{grid}` = ``grid.emission_factor_kg_per_kwh``,
    :math:`\\sigma_{DG}` = ``diesel.slope_l_per_kwh``,
    :math:`\\beta_{DG}` = ``diesel.intercept_l_per_kw_hr`` (no-load fuel),
    :math:`\\gamma_{DG}` = ``diesel.co2_per_liter_kg``, :math:`u_t` is 1 when the
    generator runs, :math:`\\gamma_{gas}` = ``gas_supply.co2_per_kwh_th`` and
    :math:`Q_{gas,t}` is the gas burned (boiler input).  This is
    ``total_emissions_kg``.  Driving :math:`\\varepsilon`
    across a range traces the **true** Pareto frontier, including non-convex
    regions the weighted-sum method misses.
    """
    import pyomo.environ as pyo

    epsilon = scenario.constraints.max_total_emissions_kg
    if epsilon is None:
        return

    groups = energy_system.groups
    ac_bus = groups.get("ac_bus")
    grid_import = groups.get("grid_import")
    diesel = groups.get("diesel_generator")
    comps = scenario.components

    grid_factor = 0.0
    if grid_import is not None and comps.grid is not None:
        grid_factor = float(comps.grid.emission_factor_kg_per_kwh)

    dg_factor = 0.0
    no_load_kg_per_h = 0.0
    if diesel is not None and comps.diesel_generator is not None:
        dg = comps.diesel_generator
        dg_factor = float(dg.slope_l_per_kwh) * float(dg.co2_per_liter_kg)
        no_load_kg_per_h = dg.intercept_l_per_kw_hr * dg.capacity_kw * dg.co2_per_liter_kg

    gas_source = groups.get("gas_supply")
    gas_bus = groups.get("gas_bus")
    gas_factor = 0.0
    if gas_source is not None and comps.gas_supply is not None:
        gas_factor = float(comps.gas_supply.co2_per_kwh_th)

    if ac_bus is None or (grid_factor == dg_factor == no_load_kg_per_h == gas_factor == 0.0):
        log.warning("Cannot inject max_total_emissions_kg: no emitting source found; skipping")
        return

    def _emissions_rule(m: Any) -> Any:
        T = list(m.TIMESTEPS)
        terms = []
        if grid_import is not None and grid_factor > 0.0:
            terms.append(grid_factor * pyo.quicksum(m.flow[grid_import, ac_bus, t] for t in T))
        if diesel is not None and dg_factor > 0.0:
            terms.append(dg_factor * pyo.quicksum(m.flow[diesel, ac_bus, t] for t in T))
        if no_load_kg_per_h > 0.0:
            running = m.NonConvexFlowBlock.status
            terms.append(no_load_kg_per_h * pyo.quicksum(running[diesel, ac_bus, t] for t in T))
        if gas_factor > 0.0:
            terms.append(gas_factor * pyo.quicksum(m.flow[gas_source, gas_bus, t] for t in T))
        return pyo.quicksum(terms) <= epsilon

    model.add_component("samba_max_emissions", pyo.Constraint(rule=_emissions_rule))
    log.info("Injected max_total_emissions_kg constraint (<= %.2f kg)", epsilon)


def _limit_diesel_to_usable_output(model: solph.Model, energy_system: solph.EnergySystem) -> None:
    """Keep diesel output at or below what the AC bus can use in that hour.

    Output above that would only be dumped, so no best design is lost.  The limit
    is there for speed: a 30 kW generator that can use 1 kW would otherwise count
    as 1/30 running in the solver's relaxation and pay 1/30 of its no-load fuel,
    which makes the optimality gap slow to close.

    A generator with a minimum load may still run at that load.  When the use of
    a flow has no known limit, the constraint is skipped.
    """
    import pyomo.environ as pyo

    diesel = energy_system.groups["diesel_generator"]
    ac_bus = energy_system.groups["ac_bus"]
    output = diesel.outputs[ac_bus]

    usable = [0.0] * len(model.TIMESTEPS)
    for node, flow in ac_bus.outputs.items():
        if node.label == "ac_dump":
            continue
        ratio = None
        if flow.nominal_capacity is None:
            # A heat pump is rated by its heat output: electricity = heat / COP.
            outputs = list(getattr(node, "conversion_factors", {}).keys() & node.outputs.keys())
            if len(outputs) != 1 or node.outputs[outputs[0]].nominal_capacity is None:
                log.debug("No known limit on %s; diesel output not tightened", node.label)
                return
            ratio = node.conversion_factors[outputs[0]]
            flow = node.outputs[outputs[0]]
        profile = flow.maximum if flow.fix is None else flow.fix
        for t in model.TIMESTEPS:
            limit = flow.nominal_capacity[t] * profile[t]
            usable[t] += limit / ratio[t] if ratio is not None else limit

    def _rule(m: Any, t: int) -> Any:
        rating = output.nominal_capacity[t]
        limit = min(rating, max(output.minimum[t] * rating, usable[t]))
        return m.flow[diesel, ac_bus, t] <= limit * m.NonConvexFlowBlock.status[diesel, ac_bus, t]

    model.add_component("samba_diesel_usable_output", pyo.Constraint(model.TIMESTEPS, rule=_rule))


def _inject_budget_constraint(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Add a Pyomo constraint enforcing the capital budget limit.

    Constraint
    ----------
    .. math::

       \\sum_{i} \\hat{C}_i \\cdot x_i \\leq B

    where :math:'\\hat{C}_i' is the unit capital cost ($/kW or $/kWh) of
    component *i*, :math:'x_i' is the oemof Investment variable (kW or kWh),
    and :math:'B' is ''scenario.project.budget''.

    The budget is expressed in **total capital cost** (same currency as the
    ''capex_per_kw'' / ''capex_per_kwh'' fields in the scenario).

    Implementation note
    -------------------
    Investment variables for flows are in ''model.InvestmentFlowBlock.invest''
    keyed by ''(source_node, target_node, period_idx)''.

    Investment variables for storage are in
    ''model.GenericInvestmentStorageBlock.invest''
    keyed by ''(storage_node, period_idx)''.

    We build a *capex map* directly from ''scenario.components'' and
    ''energy_system.groups'' so we can look up the correct $/unit value for
    each Pyomo variable.
    """
    import pyomo.environ as pyo

    budget = scenario.project.budget
    if budget is None:
        return

    # ------------------------------------------------------------------
    # Build capex maps from scenario component definitions
    #   capex_flow_map:    (src_node, tgt_node) -> capex_$/kW
    #   capex_storage_map:  storage_node        -> capex_$/kWh
    # ------------------------------------------------------------------
    groups = energy_system.groups
    comps = scenario.components

    capex_flow_map: dict[tuple[Any, Any], float] = {}
    capex_storage_map: dict[Any, float] = {}

    if comps.pv is not None and comps.pv.enabled and comps.pv.capacity_kw is None:
        pv_node = groups.get("pv")
        dc_bus = groups.get("dc_bus")
        if pv_node is not None and dc_bus is not None:
            capex_flow_map[(pv_node, dc_bus)] = comps.pv.capex_per_kw

    if comps.battery is not None and comps.battery.enabled and comps.battery.capacity_kwh is None:
        batt_node = groups.get("battery")
        if batt_node is not None:
            capex_storage_map[batt_node] = comps.battery.capex_per_kwh

    if comps.inverter is not None and comps.inverter.capacity_kw is None:
        inv_node = groups.get("inverter")
        ac_bus = groups.get("ac_bus")
        if inv_node is not None and ac_bus is not None:
            capex_flow_map[(inv_node, ac_bus)] = comps.inverter.capex_per_kw

    def _budget_rule(m: Any) -> Any:
        terms: list[Any] = []

        # --- Flow investment variables ---
        invest_block = getattr(m, "InvestmentFlowBlock", None)
        if invest_block is not None:
            for (i, o, _p), var in invest_block.invest.items():
                cost = capex_flow_map.get((i, o), 0.0)
                if cost > 0.0:
                    terms.append(cost * var)

        # --- Storage investment variables ---
        storage_block = getattr(m, "GenericInvestmentStorageBlock", None)
        if storage_block is not None:
            for (n, _p), var in storage_block.invest.items():
                cost = capex_storage_map.get(n, 0.0)
                if cost > 0.0:
                    terms.append(cost * var)

        if not terms:
            log.warning(
                "Budget constraint: no investment variables with known capex found; skipping"
            )
            return pyo.Constraint.Skip

        return pyo.quicksum(terms) <= budget

    model.add_component(
        "samba_budget",
        pyo.Constraint(rule=_budget_rule),
    )
    log.info("Injected budget constraint (<= %.2f)", budget)
