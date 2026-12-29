# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Central economics orchestrator: investment, O&M, fuel, grid, replacement, salvage.

This module takes a solved :class:'~samba.solver.extract.DispatchResult' and
produces the ''economics'' dict that is written to ''economics.json'' (schema
in ''docs/developer/results-contract.md'').

Usage::

    from samba.economics.cashflow import build_economics

    economics_dict = build_economics(scenario, dispatch_result, tariff_arrays)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

from samba.compiler.annualize import crf
from samba.economics.npc import (
    escalated_present_worth_factor,
    present_worth_factor,
    real_discount_rate,
)
from samba.economics.replacement import replacement_npv, replacement_years
from samba.economics.salvage import salvage_fraction, salvage_npv
from samba.tariff.demand import annual_demand_charge, nem_annual_grid_cost

if TYPE_CHECKING:
    import pandas as pd

    from samba.scenario.models import Components, Scenario
    from samba.solver.extract import DispatchResult
    from samba.tariff.resolver import TariffArrays

__all__ = ["build_economics"]


@dataclass
class _ComponentCost:
    """Installed cost, yearly O&M and service life of one component."""

    capex: float
    om_yr: float
    lifetime_years: float = 0.0  # 0 = never replaced, nothing left to sell
    replaced: bool = True  # False = not renewed at the end of its life

    @property
    def wears_out(self) -> bool:
        return self.capex > 0 and self.lifetime_years > 0


@dataclass
class _GasCostBreakdown:
    """Gas fuel/service annual and NPV costs."""

    annual_kwh_th: float
    annual_cost: float
    fuel_npv: float
    service_npv: float


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def build_economics(
    scenario: Scenario,
    dispatch_result: DispatchResult,
    tariff_arrays: TariffArrays,
) -> dict[str, Any]:
    """Compute the full economics dictionary.

    Produces the schema described in ''docs/developer/results-contract.md
    Sec.economics.json''.

    Parameters
    ----------
    scenario:
        Validated :class:'~samba.scenario.models.Scenario'.
    dispatch_result:
        :class:'~samba.solver.extract.DispatchResult' from the solver.
    tariff_arrays:
        :class:'~samba.tariff.resolver.TariffArrays' (buy / sell price arrays
        and service charges).

    Returns
    -------
    dict
        ''economics.json''-compatible dictionary.
    """
    project = scenario.project
    comps = active_components(scenario)
    caps = dispatch_result.capacities  # e.g. {"pv_kw": 50.0, "battery_kwh": 100.0, ...}
    dispatch = dispatch_result.dispatch

    n: int = project.lifetime_years
    r_nom: float = project.discount_rate_nominal
    r_inf: float = project.inflation_rate
    r_real: float = real_discount_rate(r_nom, r_inf)
    pwf: float = present_worth_factor(r_real, n)
    crf_val: float = crf(r_real, n)

    # ------------------------------------------------------------------
    # Effective capacities (investment mode -> from solver; fixed -> from model)
    # ------------------------------------------------------------------
    pv_kw = _get_pv_kw(comps, caps)
    battery_kwh = _get_battery_kwh(comps, caps)
    inverter_kw = _get_inverter_kw(comps, caps)
    wt_count = getattr(getattr(comps, "wind_turbine", None), "count", 1)
    dg_kw = getattr(getattr(comps, "diesel_generator", None), "capacity_kw", 0.0) or 0.0
    # Fixed tank sizes are in the solved capacities too, so no fallback is needed.
    ts_kwh_th = sum(
        caps.get(f"thermal_storage_{side}_kwh_th", 0.0) for side in ("heating", "cooling")
    )
    ts_built = round(ts_kwh_th, 4) > 0  # below this is solver noise

    # Battery degradation (v4): derive an effective lifetime from solved throughput.
    battery_lifetime = _attr(comps, "battery", "lifetime_years", 10)
    batt_degradation = getattr(comps.battery, "degradation", None) if comps.battery else None
    annual_battery_discharge = (
        float(dispatch["batt_discharge"].sum()) if "batt_discharge" in dispatch else 0.0
    )
    if batt_degradation is not None and battery_kwh > 0:
        from samba.batteries.degradation import effective_battery_lifetime_years

        battery_lifetime = effective_battery_lifetime_years(
            batt_degradation,
            annual_battery_discharge,
            battery_kwh,
            battery_lifetime,
        )

    # ------------------------------------------------------------------
    # Capex (today's dollars), O&M per year and lifetime per component
    # ------------------------------------------------------------------
    gs = comps.gas_supply
    costs = {
        "pv": _ComponentCost(
            pv_kw * _attr(comps, "pv", "capex_per_kw", 0.0),
            pv_kw * _attr(comps, "pv", "opex_per_kw_yr", 0.0),
            _attr(comps, "pv", "lifetime_years", 25),
        ),
        "battery": _ComponentCost(
            battery_kwh * _attr(comps, "battery", "capex_per_kwh", 0.0),
            battery_kwh * _attr(comps, "battery", "opex_per_kwh_yr", 0.0),
            battery_lifetime,
        ),
        "inverter": _ComponentCost(
            inverter_kw * _attr(comps, "inverter", "capex_per_kw", 0.0),
            inverter_kw * _attr(comps, "inverter", "opex_per_kw_yr", 0.0),
            _attr(comps, "inverter", "lifetime_years", 10),
        ),
        "wind_turbine": _ComponentCost(
            wt_count * _attr(comps, "wind_turbine", "capex_per_unit", 0.0),
            wt_count * _attr(comps, "wind_turbine", "opex_per_unit_yr", 0.0),
            _attr(comps, "wind_turbine", "lifetime_years", 20),
            replaced=caps.get("wt_kw", 0.0) > 0,  # the solver may have built no turbine
        ),
        "diesel_generator": _ComponentCost(
            dg_kw * _attr(comps, "diesel_generator", "capex_per_kw", 0.0),
            dg_kw * _attr(comps, "diesel_generator", "opex_per_kw_yr", 0.0),
            _attr(comps, "diesel_generator", "lifetime_years", 15),
        ),
        "grid": _ComponentCost(
            _attr(comps, "grid", "capex", 0.0), _attr(comps, "grid", "opex_yr", 0.0)
        ),
        "gas_boiler": _whole_system_cost(comps, "gas_supply"),
        "heat_pump": _whole_system_cost(comps, "heat_pump"),
        # The yearly O&M is for the whole tank, so none is due if no tank is built.
        "thermal_storage": _ComponentCost(
            ts_kwh_th * _attr(comps, "thermal_storage", "capex_per_kwh_th", 0.0),
            _attr(comps, "thermal_storage", "opex_per_year", 0.0) if ts_built else 0.0,
            _attr(comps, "thermal_storage", "lifetime_years", 20),
        ),
        # Charger hardware, not the vehicle.
        "ev": _whole_system_cost(comps, "ev"),
    }

    # RE incentive deduction (applied to PV + battery, positive = reduction to owner)
    re_rate: float = project.re_incentive_rate
    re_incentive_applied = -re_rate * (  # negative value (reduces cost)
        costs["pv"].capex + costs["battery"].capex
    )

    engineering = 0.0  # v1: no engineering fee in scenario schema

    total_investment = sum(c.capex for c in costs.values()) + engineering + re_incentive_applied

    investment_breakdown = {
        **{name: round(c.capex, 4) for name, c in costs.items()},
        "charger": 0.0,
        "engineering": round(engineering, 4),
        "nem_fee": 0.0,
        "re_incentive_applied": round(re_incentive_applied, 4),
        "total": round(total_investment, 4),
    }

    replacement_schedule, total_replacement_npv = _build_replacement_schedule(costs, n, r_real)

    # ------------------------------------------------------------------
    # Annual O&M costs -> NPV over project lifetime
    # ------------------------------------------------------------------
    total_om_yr = sum(c.om_yr for c in costs.values())
    total_om_npv = total_om_yr * pwf
    om_annual_npv = {
        **{name: round(c.om_yr * pwf, 4) for name, c in costs.items()},
        "total": round(total_om_npv, 4),
    }

    # ------------------------------------------------------------------
    # Diesel fuel cost
    # ------------------------------------------------------------------
    dg_gen_kwh: np.ndarray = dispatch["dg_gen"].values
    fuel_annual_liters, fuel_annual_cost = _fuel_cost(scenario, comps, dg_gen_kwh, dg_kw)
    fuel_total_npv = fuel_annual_cost * pwf

    fuel_breakdown = {
        "annual_consumption_liters": round(fuel_annual_liters, 4),
        "total_npv": round(fuel_total_npv, 4),
    }

    gas_costs = _compute_gas_costs(gas_supply=gs, dispatch=dispatch, pwf=pwf)
    annual_gas_kwh_th = gas_costs.annual_kwh_th
    annual_gas_cost = gas_costs.annual_cost
    gas_fuel_npv = gas_costs.fuel_npv
    gas_service_npv = gas_costs.service_npv

    salvage_npvs = {
        name: salvage_npv(c.capex, n, int(c.lifetime_years), r_real) if c.wears_out else 0.0
        for name, c in costs.items()
    }
    total_salvage_npv = sum(salvage_npvs.values())
    salvage_breakdown = {
        **{name: round(value, 4) for name, value in salvage_npvs.items()},
        "total": round(total_salvage_npv, 4),
    }

    # ------------------------------------------------------------------
    # Grid costs
    # ------------------------------------------------------------------
    grid_breakdown, grid_net_npv = _grid_costs(
        dispatch,
        tariff_arrays,
        pwf,
        r_real,
        n,
        project.grid_escalation_rate,
        scenario.tariff,
        connected=comps.grid is not None,
    )

    # ------------------------------------------------------------------
    # NPC
    # ------------------------------------------------------------------
    npc = (
        total_investment
        + total_replacement_npv
        + total_om_npv
        + fuel_total_npv
        + gas_fuel_npv
        + gas_service_npv
        + grid_net_npv
        - total_salvage_npv
    )

    # ------------------------------------------------------------------
    # Annual cashflow table (year 0 ... n)
    # ------------------------------------------------------------------
    cashflow_annual = _build_cashflow_table(
        n=n,
        total_investment=total_investment,
        costs=costs,
        # Gas is a fuel: its purchase and service charges share the fuel column.
        fuel_annual=fuel_annual_cost + annual_gas_cost,
        grid_escalating=grid_breakdown["annual_energy_net_yr1"]
        + grid_breakdown["annual_demand_charge_yr1"],
        grid_service=grid_breakdown["annual_service_charge"],
        grid_escalation_rate=project.grid_escalation_rate,
    )

    # ------------------------------------------------------------------
    # Assemble economics dict
    # ------------------------------------------------------------------
    economics: dict[str, Any] = {
        "discount_rate_real": round(r_real, 6),
        "project_lifetime_years": n,
        "crf": round(crf_val, 6),
        "npc": round(npc, 4),
        "investment": investment_breakdown,
        "replacement_schedule": replacement_schedule,
        "om_annual_npv": om_annual_npv,
        "fuel": fuel_breakdown,
        "salvage": salvage_breakdown,
        "grid": grid_breakdown,
        "gas": {
            "annual_consumption_kwh_th": round(annual_gas_kwh_th, 4),
            "annual_cost_usd": round(annual_gas_cost, 4),
            "fuel_npv": round(gas_fuel_npv, 4),
            "service_npv": round(gas_service_npv, 4),
            "capex": investment_breakdown["gas_boiler"],
        },
        "cashflow_annual": cashflow_annual,
    }

    return economics


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def active_components(scenario: Scenario) -> Components:
    """Return the scenario's components with every switched-off one set to ``None``.

    The compiler builds no nodes for a component with ``enabled: false``, nor for
    the grid under ``constraints.force_grid_disconnect``. Costs, emissions and
    sizing must come from this view, or equipment that was never in the solved
    system is billed.
    """
    comps = scenario.components
    off: dict[str, None] = {
        name: None
        for name in type(comps).model_fields
        if not getattr(getattr(comps, name), "enabled", True)
    }
    if scenario.constraints.force_grid_disconnect:
        off["grid"] = None
    return comps.model_copy(update=off)


def _whole_system_cost(comps: object, comp_name: str) -> _ComponentCost:
    """Return the cost of a component priced as one installed unit."""
    return _ComponentCost(
        _attr(comps, comp_name, "capex", 0.0),
        _attr(comps, comp_name, "opex_per_year", 0.0),
        _attr(comps, comp_name, "lifetime_years", 0.0),
    )


def _build_replacement_schedule(
    costs: dict[str, _ComponentCost], n: int, r_real: float
) -> tuple[dict[str, Any], float]:
    """Build replacement schedule breakdown and total replacement NPV."""
    schedule: dict[str, Any] = {}
    for name, c in costs.items():
        if not (c.wears_out and c.replaced):
            continue
        lifetime_years = int(c.lifetime_years)
        schedule[name] = {
            "lifetime_years": lifetime_years,
            "replacements": len(replacement_years(n, lifetime_years)),
            "npv": round(replacement_npv(c.capex, n, lifetime_years, r_real), 4),
        }
    return schedule, sum(item["npv"] for item in schedule.values())


def _compute_gas_costs(
    *,
    gas_supply: Any | None,
    dispatch: pd.DataFrame,
    pwf: float,
) -> _GasCostBreakdown:
    """Compute gas annual and NPV costs."""
    if gas_supply is None or not bool(getattr(gas_supply, "enabled", False)):
        return _GasCostBreakdown(0.0, 0.0, 0.0, 0.0)

    from samba.tariff.gas import build_gas_rate_array

    gas_rate_array = build_gas_rate_array(gas_supply.tariff)
    if "gas_boiler_input_kw_th" in dispatch.columns:
        gas_input_kw_arr: np.ndarray = dispatch["gas_boiler_input_kw_th"].to_numpy()
    else:
        gas_input_kw_arr = np.zeros(len(dispatch))

    annual_kwh_th = float(gas_input_kw_arr.sum())
    annual_unit_cost = float((gas_input_kw_arr * gas_rate_array).sum())
    service_per_year = float(getattr(gas_supply.tariff, "monthly_service_charge", 0.0)) * 12
    annual_cost = annual_unit_cost + service_per_year
    return _GasCostBreakdown(
        annual_kwh_th=annual_kwh_th,
        annual_cost=annual_cost,
        fuel_npv=annual_unit_cost * pwf,
        service_npv=service_per_year * pwf,
    )


def _attr(comps: object, comp_name: str, attr: str, default: float) -> float:
    """Safely get a numeric attribute from a component model, with default."""
    comp = getattr(comps, comp_name, None)
    if comp is None:
        return default
    val = getattr(comp, attr, default)
    if val is None:
        return default
    return float(val)


def _get_pv_kw(comps: object, caps: dict[str, float]) -> float:
    """Return effective PV capacity (kW)."""
    if "pv_kw" in caps:
        return caps["pv_kw"]
    pv = getattr(comps, "pv", None)
    if pv is None:
        return 0.0
    return float(getattr(pv, "capacity_kw", 0.0) or 0.0)


def _get_battery_kwh(comps: object, caps: dict[str, float]) -> float:
    """Return effective battery capacity (kWh)."""
    if "battery_kwh" in caps:
        return caps["battery_kwh"]
    batt = getattr(comps, "battery", None)
    if batt is None:
        return 0.0
    return float(getattr(batt, "capacity_kwh", 0.0) or 0.0)


def _get_inverter_kw(comps: object, caps: dict[str, float]) -> float:
    """Return effective inverter capacity (kW)."""
    if "inverter_kw" in caps:
        return caps["inverter_kw"]
    inv = getattr(comps, "inverter", None)
    if inv is None:
        return 0.0
    return float(getattr(inv, "capacity_kw", 0.0) or 0.0)


def _fuel_cost(
    scenario: object, comps: object, dg_gen_kwh: np.ndarray, dg_kw: float
) -> tuple[float, float]:
    """Return (annual_liters, annual_cost_usd) for DG fuel."""
    if dg_kw <= 0 or dg_gen_kwh.sum() == 0:
        return 0.0, 0.0
    dg = getattr(comps, "diesel_generator", None)
    if dg is None:
        return 0.0, 0.0

    slope = float(getattr(dg, "slope_l_per_kwh", 0.246))
    intercept = float(getattr(dg, "intercept_l_per_kw_hr", 0.084))
    price = float(getattr(dg, "fuel_price_per_l", 0.0))

    from samba.economics.emissions import dg_fuel_liters

    fuel_l = dg_fuel_liters(dg_gen_kwh, dg_kw, slope, intercept)
    return fuel_l, fuel_l * price


def _grid_costs(
    dispatch: pd.DataFrame,
    tariff_arrays: TariffArrays,
    pwf: float,
    r_real: float = 0.0,
    n: int = 0,
    grid_escalation_rate: float = 0.0,
    tariff: Any = None,
    connected: bool = True,
) -> tuple[dict[str, Any], float]:
    """Compute grid cost breakdown and total net NPV.

    The monthly service charge is billed only when the site is ``connected``.

    When ``tariff.nem`` is set, energy cost uses monthly NEM reconciliation
    instead of the simple annual ``bought − sold`` netting. When
    ``tariff.demand_charge`` is set, a ``$/kW-month`` charge on the monthly
    peak import is added (v4).
    """
    grid_buy: np.ndarray = dispatch["grid_buy"].values
    grid_sell: np.ndarray = dispatch["grid_sell"].values

    cbuy: np.ndarray = np.asarray(tariff_arrays.cbuy)
    csell: np.ndarray = np.asarray(tariff_arrays.csell)
    service_charges: np.ndarray = np.asarray(tariff_arrays.service_charge)

    annual_bought_cost = float(np.dot(grid_buy, cbuy))
    annual_sold_revenue = float(np.dot(grid_sell, csell))
    annual_service_charge = float(service_charges.sum()) if connected else 0.0

    nem = getattr(tariff, "nem", None) if tariff is not None else None
    if nem is not None:
        annual_energy_net = nem_annual_grid_cost(
            grid_buy,
            grid_sell,
            cbuy,
            csell,
            carryover=nem.carryover,
            annual_excess_credit_fraction=nem.annual_excess_credit_fraction,
        )
    else:
        annual_energy_net = annual_bought_cost - annual_sold_revenue

    demand = getattr(tariff, "demand_charge", None) if tariff is not None else None
    if demand is not None:
        annual_demand = annual_demand_charge(grid_buy, demand.rate_per_kw_month, demand.hours)
    else:
        annual_demand = 0.0

    if grid_escalation_rate != 0.0 and n > 0:
        buy_pwf = escalated_present_worth_factor(r_real, grid_escalation_rate, n)
        sell_pwf = buy_pwf  # sell price tracks buy price escalation
        svc_pwf = pwf  # service charges use standard PWF (no escalation assumed)
    else:
        buy_pwf = pwf
        sell_pwf = pwf
        svc_pwf = pwf

    total_bought_npv = annual_bought_cost * buy_pwf
    total_sold_npv = annual_sold_revenue * sell_pwf
    total_demand_npv = annual_demand * buy_pwf
    total_net_npv = annual_energy_net * buy_pwf + annual_service_charge * svc_pwf + total_demand_npv

    breakdown = {
        "annual_bought_cost_yr1": round(annual_bought_cost, 4),
        "annual_sold_revenue_yr1": round(annual_sold_revenue, 4),
        "annual_service_charge": round(annual_service_charge, 4),
        "annual_energy_net_yr1": round(annual_energy_net, 4),
        "annual_demand_charge_yr1": round(annual_demand, 4),
        "total_bought_npv": round(total_bought_npv, 4),
        "total_sold_npv": round(total_sold_npv, 4),
        "total_demand_charge_npv": round(total_demand_npv, 4),
        "total_credits_npv": 0.0,
        "total_net_npv": round(total_net_npv, 4),
    }
    return breakdown, total_net_npv


def _build_cashflow_table(
    n: int,
    total_investment: float,
    costs: dict[str, _ComponentCost],
    fuel_annual: float,
    grid_escalating: float,
    grid_service: float,
    grid_escalation_rate: float,
) -> list[dict[str, Any]]:
    """Build the year-by-year cashflow table (undiscounted nominal values).

    Each row contains nominal (real) costs; the NPV columns in ''economics.json''
    use the discounted values already computed.  The cashflow table is provided
    for plotting / audit purposes using *real* (inflation-adjusted) annual values.

    Returns
    -------
    list[dict]
        One dict per year from 0 to ''n'' inclusive.
    """
    om_annual = sum(c.om_yr for c in costs.values())

    # Replacements by year, and what is left at the end (both in today's dollars)
    replacements_by_year: dict[int, float] = {}
    total_salvage_nominal = 0.0
    for c in costs.values():
        if not c.wears_out:
            continue
        lifetime_years = int(c.lifetime_years)
        for yr in replacement_years(n, lifetime_years) if c.replaced else []:
            replacements_by_year[yr] = replacements_by_year.get(yr, 0.0) + c.capex
        total_salvage_nominal += c.capex * salvage_fraction(n, lifetime_years)

    rows = []
    for yr in range(n + 1):
        investment = total_investment if yr == 0 else 0.0
        om = om_annual if yr > 0 else 0.0
        fuel = fuel_annual if yr > 0 else 0.0
        replacement = replacements_by_year.get(yr, 0.0)
        # Same convention as the NPC: year t costs (1 + rate)^t, the service charge is flat.
        grid_net = (
            grid_escalating * (1 + grid_escalation_rate) ** yr + grid_service if yr > 0 else 0.0
        )
        salvage = total_salvage_nominal if yr == n else 0.0
        total = investment + om + fuel + replacement + grid_net - salvage
        rows.append(
            {
                "year": yr,
                "investment": round(investment, 4),
                "om": round(om, 4),
                "fuel": round(fuel, 4),
                "replacement": round(replacement, 4),
                "grid_net": round(grid_net, 4),
                "salvage": round(salvage, 4),
                "total": round(total, 4),
            }
        )

    return rows
