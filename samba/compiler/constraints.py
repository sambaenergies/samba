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
model constraint:

+--------------------------------+---------------------------------------+--------+
| Schema field                   | Implementation                        | Phase  |
+================================+=======================================+========+
| ''force_grid_disconnect''      | Compiler guard (no Grid nodes added)  | 4      |
+--------------------------------+---------------------------------------+--------+
| ''min_renewable_fraction''     | Pyomo ''Constraint'' on model         | 4/5    |
+--------------------------------+---------------------------------------+--------+
| ''budget''                     | Pyomo ''Constraint'' on invest vars   | 4/5    |
+--------------------------------+---------------------------------------+--------+
| ''max_lpsp''                   | Pyomo ''Constraint'' on model         | 5      |
+--------------------------------+---------------------------------------+--------+
| ''thermal_lpsp_max''           | Pyomo ''Constraint'' on model         | 5      |
+--------------------------------+---------------------------------------+--------+
| ''max_annual_diesel_l''        | Pyomo ''Constraint'' on model         | 5      |
+--------------------------------+---------------------------------------+--------+
| ''max_battery_cycles_yr''      | Pyomo ''Constraint'' on model         | 5      |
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

__all__ = [
    "UNSERVED_TIE_BREAK",
    "ConstraintViolationError",
    "fixed_purchases",
    "fix_grid_direction",
    "inject_hard_constraints",
    "limit_resale",
    "inject_net_metering",
]

#: Weights [$/kWh] that settle ties under net metering.  Exporting pays a little, importing
#: costs more than that, and discharging a battery or an EV costs more than either, so
#: neither trading in a circle nor cycling storage is done for its own sake.
NEM_TIE_BREAK = {"export": -1e-5, "import": 2e-5, "storage": 3e-5}

#: Price of unserved demand [$/kWh].  It only settles ties, so that demand is not left
#: unserved while free energy is dumped.  How much may go unserved is set by the limits.
UNSERVED_TIE_BREAK = 1e-4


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

    _limit_unserved_demand(model, scenario, energy_system)
    if constraints.max_annual_diesel_l is not None:
        _limit_diesel_fuel(model, scenario, energy_system)
    if constraints.max_battery_cycles_yr is not None:
        _limit_battery_cycles(model, scenario, energy_system)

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


def _limit_unserved_demand(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Hold unserved demand to ``max_lpsp`` and ``thermal_lpsp_max``.

    Each limits the yearly unserved energy to a share of the base load, or of the heating
    or cooling demand.  Within an hour no more can go unserved than is asked for.  Without
    that, the unmet-demand source could feed the grid or a storage tank.
    """
    import pyomo.environ as pyo

    limits = scenario.constraints
    groups = energy_system.groups
    for unmet, bus, load, allowed in (
        ("unmet_load", "ac_bus", "load", limits.max_lpsp),
        ("heat_unmet", "heat_bus", "heat_load", limits.thermal_lpsp_max),
        ("cool_unmet", "cool_bus", "cool_load", limits.thermal_lpsp_max),
    ):
        source, node, sink = (groups.get(label) for label in (unmet, bus, load))
        if source is None or node is None or sink is None:
            continue
        flow = sink.inputs[node]
        demand = [flow.fix[t] * flow.nominal_capacity[t] for t in model.TIMESTEPS]
        for t in model.TIMESTEPS:
            model.flow[source, node, t].setub(demand[t])
        unserved = pyo.quicksum(model.flow[source, node, t] for t in model.TIMESTEPS)
        cap = pyo.Constraint(expr=unserved <= allowed * sum(demand))
        model.add_component(f"samba_max_{unmet}", cap)


def _diesel_fuel_l(model: Any, scenario: Scenario, energy_system: solph.EnergySystem) -> Any:
    """Return the diesel burned in the year [L], no-load fuel included."""
    import pyomo.environ as pyo

    dg = scenario.components.diesel_generator
    diesel = energy_system.groups.get("diesel_generator")
    if dg is None or diesel is None:
        return 0.0
    key = (diesel, energy_system.groups["ac_bus"])
    fuel = dg.slope_l_per_kwh * pyo.quicksum(model.flow[(*key, t)] for t in model.TIMESTEPS)
    if dg.intercept_l_per_kw_hr > 0.0:
        running = model.NonConvexFlowBlock.status
        hours = pyo.quicksum(running[(*key, t)] for t in model.TIMESTEPS)
        fuel += dg.intercept_l_per_kw_hr * dg.capacity_kw * hours
    return fuel


def _limit_diesel_fuel(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Hold ``dg_fuel_consumption_liters`` to ``max_annual_diesel_l``."""
    import pyomo.environ as pyo

    if energy_system.groups.get("diesel_generator") is not None:
        fuel = _diesel_fuel_l(model, scenario, energy_system)
        cap = pyo.Constraint(expr=fuel <= scenario.constraints.max_annual_diesel_l)
        model.add_component("samba_max_diesel", cap)


def _limit_battery_cycles(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Hold ``annual_throughput_cycles`` (discharge / capacity) to ``max_battery_cycles_yr``."""
    import pyomo.environ as pyo

    config, cycles = scenario.components.battery, scenario.constraints.max_battery_cycles_yr
    battery, dc_bus = (energy_system.groups.get(label) for label in ("battery", "dc_bus"))
    if config is None or cycles is None or battery is None or dc_bus is None:
        return
    capacity = config.capacity_kwh
    if capacity is None:
        capacity = model.GenericInvestmentStorageBlock.invest[battery, 0]
    discharge = pyo.quicksum(model.flow[battery, dc_bus, t] for t in model.TIMESTEPS)
    cap = pyo.Constraint(expr=discharge <= cycles * capacity)
    model.add_component("samba_max_battery_cycles", cap)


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
    - Leaving demand unserved, beyond ``max_lpsp`` and ``thermal_lpsp_max``.
    """
    import pyomo.environ as pyo

    frac = scenario.constraints.min_renewable_fraction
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


def inject_net_metering(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Bill grid energy by the month when ``tariff.nem`` is set, as the report does.

    Constraint
    ----------
    .. math::

       b_m - k_m = B_m - S_m - k_{m-1}, \\qquad b_m, k_m \\geq 0

    where :math:`B_m` and :math:`S_m` are the energy bought and sold in month *m* [$],
    :math:`b_m` is the bill and :math:`k_m` the credit left over.  :math:`k_{m-1}` is 0
    in January and without ``nem.carryover``.  The objective then pays
    :math:`\\sum_m b_m - \\phi k_{12}`, with :math:`\\phi` =
    ``nem.annual_excess_credit_fraction``, in place of :math:`\\sum_m (B_m - S_m)`.
    Without carryover no credit reaches the year end, so :math:`\\phi` is 0.
    This is :func:`samba.tariff.demand.nem_annual_grid_cost`.  Credit is never worth more
    than a lower bill, so the solver gains nothing by raising both.

    Some choices do not change the bill.  ``NEM_TIE_BREAK`` settles them: energy is not
    bought and sold in the same hour at one price, surplus that earns nothing is exported
    and not dumped, and a battery or an EV is not cycled when that saves nothing.

    Call this after :func:`samba.tariff.endogenous.inject_tiered_cost`, whose monthly
    cost is part of :math:`B_m`.
    """
    import pyomo.environ as pyo

    from samba.economics.emissions import calc_grid_co2_var_cost
    from samba.tariff.demand import hour_month_index

    nem = scenario.tariff.nem
    grid = scenario.components.grid
    groups = energy_system.groups
    grid_import, grid_export = groups.get("grid_import"), groups.get("grid_export")
    if nem is None or grid is None or grid_import is None:
        return
    ac_bus = groups["ac_bus"]

    # The flow costs hold the prices, levelled for escalation.  The carbon price on
    # imports is not part of the bill.
    buy = grid_import.outputs[ac_bus].variable_costs
    carbon = calc_grid_co2_var_cost(
        grid.emission_factor_kg_per_kwh, scenario.objective.emissions_weight
    )
    sell = grid_export.inputs[ac_bus].variable_costs if grid_export is not None else None
    tier_cost = model.component("samba_tier_cost")
    months = hour_month_index()
    hours: list[list[int]] = [[] for _ in range(12)]
    for t in model.TIMESTEPS:
        hours[months[t]].append(t)

    def _net_rule(m: Any, k: int) -> Any:
        net = pyo.quicksum((buy[t] - carbon) * m.flow[grid_import, ac_bus, t] for t in hours[k])
        if sell is not None:  # a negative cost
            net += pyo.quicksum(sell[t] * m.flow[ac_bus, grid_export, t] for t in hours[k])
        if tier_cost is not None:
            net += tier_cost[k]
        return m.samba_nem_net[k] == net

    def _bill_rule(m: Any, k: int) -> Any:
        carried = m.samba_nem_credit[k - 1] if nem.carryover and k > 0 else 0.0
        return m.samba_nem_bill[k] - m.samba_nem_credit[k] == m.samba_nem_net[k] - carried

    model.add_component("samba_nem_net", pyo.Var(range(12)))
    model.add_component("samba_nem_bill", pyo.Var(range(12), domain=pyo.NonNegativeReals))
    model.add_component("samba_nem_credit", pyo.Var(range(12), domain=pyo.NonNegativeReals))
    model.add_component("samba_nem_net_def", pyo.Constraint(range(12), rule=_net_rule))
    model.add_component("samba_nem_bill_def", pyo.Constraint(range(12), rule=_bill_rule))

    paid_out = nem.annual_excess_credit_fraction if nem.carryover else 0.0
    model.objective.expr += (
        pyo.quicksum(model.samba_nem_bill[k] - model.samba_nem_net[k] for k in range(12))
        - paid_out * model.samba_nem_credit[11]
    )
    if grid_export is not None:
        ties = [
            (NEM_TIE_BREAK["import"], grid_import, ac_bus),
            (NEM_TIE_BREAK["export"], ac_bus, grid_export),
            (NEM_TIE_BREAK["storage"], groups.get("battery"), groups.get("dc_bus")),
            (NEM_TIE_BREAK["storage"], groups.get("ev_v2g"), ac_bus),
        ]
        model.objective.expr += pyo.quicksum(
            weight * model.flow[source, target, t]
            for weight, source, target in ties
            if source is not None
            for t in model.TIMESTEPS
        )
    log.info("Injected monthly net metering bills")


def limit_resale(
    model: Any, energy_system: solph.EnergySystem, tier_prices: list[float] | None
) -> list[int]:
    """Cap exports in the hours when power sells for what it costs or more, and return them.

    One meter only sees the difference between what a site buys and sells in an hour.  The
    model has two flows, and could buy power only to sell it straight back.  In these hours
    exports are held to what the site itself supplies:

    .. math::

        P_{export}[t] \\leq \\sum_{s \\notin \\{grid, unmet\\}} P_s[t]

    This still lets a site sell all its PV and buy its whole load in one hour, so
    :func:`fix_grid_direction` has to follow.

    *tier_prices* holds the lowest tier price of each month, already levelled, where
    :func:`samba.tariff.endogenous.inject_tiered_cost` has taken the price off the import flow.
    """
    import pyomo.environ as pyo

    from samba.tariff.demand import hour_month_index

    groups = energy_system.groups
    grid_import, grid_export = groups.get("grid_import"), groups.get("grid_export")
    if grid_import is None or grid_export is None:
        return []
    ac_bus = groups["ac_bus"]
    buy = grid_import.outputs[ac_bus].variable_costs
    sell = grid_export.inputs[ac_bus].variable_costs  # a negative cost
    months = hour_month_index()
    hours = [
        t
        for t in model.TIMESTEPS
        if -sell[t] >= buy[t] + (tier_prices[months[t]] if tier_prices else 0.0) - 1e-9
    ]
    if not hours:
        return []

    own = [node for node in ac_bus.inputs if node.label not in ("grid_import", "unmet_load")]

    def _rule(m: Any, t: int) -> Any:
        supply = pyo.quicksum(m.flow[node, ac_bus, t] for node in own)
        return m.flow[ac_bus, grid_export, t] - supply <= 0.0

    model.add_component("samba_resale", pyo.Constraint(hours, rule=_rule))
    log.info("Power sells for what it costs or more in %d hours", len(hours))
    return hours


def fix_grid_direction(model: Any, energy_system: solph.EnergySystem, hours: list[int]) -> bool:
    """Let each of *hours* only buy or only sell, as its net flow in the solved *model* does.

    Returns ``False``, and changes nothing, if no hour does both.

    The model stays feasible.  Taking the same amount off both flows of an hour keeps the
    balance, and no limit gets harder to meet when less is bought and sold.
    """
    groups = energy_system.groups
    ac_bus = groups["ac_bus"]
    bought = [model.flow[groups["grid_import"], ac_bus, t] for t in hours]
    sold = [model.flow[ac_bus, groups["grid_export"], t] for t in hours]
    if not any(min(b.value, s.value) > 1e-6 for b, s in zip(bought, sold, strict=True)):
        return False
    for b, s in zip(bought, sold, strict=True):
        (s if b.value > s.value else b).setub(0.0)
    return True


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

    kg_per_l = 0.0
    if diesel is not None and comps.diesel_generator is not None:
        kg_per_l = float(comps.diesel_generator.co2_per_liter_kg)

    gas_source = groups.get("gas_supply")
    gas_bus = groups.get("gas_bus")
    gas_factor = 0.0
    if gas_source is not None and comps.gas_supply is not None:
        gas_factor = float(comps.gas_supply.co2_per_kwh_th)

    if ac_bus is None or (grid_factor == kg_per_l == gas_factor == 0.0):
        log.warning("Cannot inject max_total_emissions_kg: no emitting source found; skipping")
        return

    def _emissions_rule(m: Any) -> Any:
        T = list(m.TIMESTEPS)
        terms = []
        if grid_import is not None and grid_factor > 0.0:
            terms.append(grid_factor * pyo.quicksum(m.flow[grid_import, ac_bus, t] for t in T))
        if kg_per_l > 0.0:
            terms.append(kg_per_l * _diesel_fuel_l(m, scenario, energy_system))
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


def fixed_purchases(scenario: Scenario) -> dict[str, float]:
    """Return what each component that is not sized costs to buy, as the report charges it."""
    from samba.economics.cashflow import active_components

    comps = active_components(scenario)
    costs = {
        name: comp.capex
        for name in ("grid", "gas_supply", "heat_pump", "ev")
        if (comp := getattr(comps, name)) is not None
    }
    if comps.pv is not None and comps.pv.capacity_kw is not None:
        costs["pv"] = comps.pv.capacity_kw * comps.pv.capex_per_kw
    if comps.battery is not None and comps.battery.capacity_kwh is not None:
        costs["battery"] = comps.battery.capacity_kwh * comps.battery.capex_per_kwh
    if comps.inverter.capacity_kw is not None:
        costs["inverter"] = comps.inverter.capacity_kw * comps.inverter.capex_per_kw
    if comps.wind_turbine is not None:
        costs["wind_turbine"] = comps.wind_turbine.count * comps.wind_turbine.capex_per_unit
    if comps.diesel_generator is not None:
        diesel = comps.diesel_generator
        costs["diesel_generator"] = diesel.capacity_kw * diesel.capex_per_kw
    tank = comps.thermal_storage
    if tank is not None and tank.sizing == "fixed":
        kwh = tank.capacity_kwh_th or 0.0
        if tank.include_cooling_storage:
            kwh += tank.cooling_capacity_kwh_th or 0.0
        costs["thermal_storage"] = kwh * tank.capex_per_kwh_th
    return {name: cost for name, cost in costs.items() if cost > 0.0}


def _inject_budget_constraint(
    model: solph.Model,
    scenario: Scenario,
    energy_system: solph.EnergySystem,
) -> None:
    """Hold the purchase of every component to ''scenario.project.budget''.

    Constraint
    ----------
    .. math::

       C_{fixed} + \\sum_{i} \\hat{C}_i \\cdot x_i \\leq B

    where :math:'\\hat{C}_i' is the price per kW or kWh of sized component *i*,
    :math:'x_i' is its oemof Investment variable, :math:'C_{fixed}' is the cost of
    everything that is not sized, and :math:'B' is the budget.  Prices are before the
    incentive.
    """
    import pyomo.environ as pyo

    budget = scenario.project.budget
    if budget is None:
        return

    comps = scenario.components
    tank = comps.thermal_storage
    groups = energy_system.groups

    # (price, variable) of every sized component in the model
    sized: list[tuple[float, Any]] = []
    for label, bus, price in (
        ("pv", "dc_bus", comps.pv.capex_per_kw if comps.pv else 0.0),
        ("inverter", "ac_bus", comps.inverter.capex_per_kw),
    ):
        node = groups.get(label)
        if node is not None and node.outputs[groups[bus]].investment is not None:
            sized.append((price, model.InvestmentFlowBlock.invest[node, groups[bus], 0]))
    for label, price in (
        ("battery", comps.battery.capex_per_kwh if comps.battery else 0.0),
        ("thermal_storage_heating", tank.capex_per_kwh_th if tank else 0.0),
        ("thermal_storage_cooling", tank.capex_per_kwh_th if tank else 0.0),
    ):
        node = groups.get(label)
        if node is not None and node.investment is not None:
            sized.append((price, model.GenericInvestmentStorageBlock.invest[node, 0]))

    if not sized:
        return  # nothing to decide; the runner has checked the fixed purchases

    fixed = sum(fixed_purchases(scenario).values())
    model.add_component(
        "samba_budget",
        pyo.Constraint(expr=pyo.quicksum(price * var for price, var in sized) <= budget - fixed),
    )
    log.info("Injected budget constraint (<= %.2f)", budget)
