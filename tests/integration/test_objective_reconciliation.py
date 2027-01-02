# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""The cost the optimiser minimises must be the cost the report shows.

The compiler prices the system for the solver and ``build_economics`` prices the
solved system again for the report. When the two disagree, the design is optimal
for a bill the user never sees. Each case below solves a small system and checks

    objective [$/yr]  ==  NPC x CRF

Costs that are constants to the solver (fixed-capacity capex, fixed O&M, monthly
service charges) are left at zero or subtracted explicitly.

``KNOWN_MISMATCHES`` lists features that are priced differently today. They are
strict expected failures: fixing one makes its test fail until it is moved to
``RECONCILED``. The list covers the features tried here and is not exhaustive.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from samba.compiler.constraints import UNSERVED_TIE_BREAK

pytestmark = pytest.mark.integration

skip_no_solver = pytest.mark.skipif(
    importlib.util.find_spec("highspy") is None, reason="highspy not installed"
)

_N = 8760
_LIFETIME = 20
_HOUR = np.arange(_N) % 24
_LOAD = np.where((_HOUR >= 17) & (_HOUR < 22), 8.0, 3.0)
_PV = np.clip(np.sin((_HOUR - 6) / 12 * np.pi), 0.0, None)
# Strong in summer and weak in winter, so net metering credit is carried over.
_SEASONAL_PV = _PV * (0.7 - 0.3 * np.cos(np.arange(_N) / _N * 2 * np.pi))
_HEAT = np.full(_N, 2.0)

_FLAT: dict[str, Any] = {
    "buy": {"type": "flat", "rate_per_kwh": 0.20},
    "sell": {"type": "flat", "rate_per_kwh": 0.05},
}
_TIERED: dict[str, Any] = {
    "buy": {
        "type": "tiered",
        "tiers": [
            {"limit_kwh": 500.0, "rate_per_kwh": 0.10},
            {"limit_kwh": 1000.0, "rate_per_kwh": 0.20},
            {"limit_kwh": None, "rate_per_kwh": 0.40},
        ],
    },
    "sell": {"type": "flat", "rate_per_kwh": 0.05},
}
# Nothing is paid for exports, so PV is sized by the tiers alone.
_TIERED_NO_SALES = _TIERED | {"sell": {"type": "flat", "rate_per_kwh": 0.0}}
_FALLING = _TIERED | {
    "buy": {
        "type": "tiered",
        "tiers": [
            {"limit_kwh": 1000.0, "rate_per_kwh": 0.30},
            {"limit_kwh": None, "rate_per_kwh": 0.10},
        ],
    }
}
_GRID = {"capacity_kw": 100.0, "export_allowed": True, "export_capacity_kw": 50.0}
_FIXED_PV = {"capacity_kw": 15.0, "capex_per_kw": 0.0}
_FIXED_BATTERY = {"capacity_kwh": 30.0, "capex_per_kwh": 0.0}
_SIZED_PV = {"capex_per_kw": 900.0, "lifetime_years": _LIFETIME}
_SIZED_BATTERY = {"capex_per_kwh": 150.0, "lifetime_years": _LIFETIME}
_SIZED_INVERTER = {"capex_per_kw": 100.0, "lifetime_years": _LIFETIME}
_DIESEL = {"capacity_kw": 10.0, "capex_per_kw": 0.0, "fuel_price_per_l": 1.0}
_HEAT_PUMP = {"sizing": "fixed", "mode": "heating_only", "heating_capacity_kw": 6.0}
# Heat is cheapest to make in the four night hours, so a tank pays for itself.
_NIGHT_RATE: dict[str, Any] = {
    "buy": {
        "type": "tou",
        "tou_schedule": [
            {
                "name": name,
                "months": list(range(1, 13)),
                "weekday": True,
                "weekend": True,
                "hours": hours,
                "rate_per_kwh": rate,
            }
            for name, hours, rate in [
                ("night", list(range(4)), 0.05),
                ("day", list(range(4, 24)), 0.40),
            ]
        ],
    },
    "sell": {"type": "flat", "rate_per_kwh": 0.0},
}
_SIZED_TANK = {
    "sizing": "investment",
    "capex_per_kwh_th": 15.0,
    "lifetime_years": _LIFETIME,
}
_V2G = {
    "capacity_kwh": 60.0,
    "max_charge_kw": 7.0,
    "max_discharge_kw": 7.0,
    "v2g_enabled": True,
}
_GAS = {
    "capex": 0.0,
    "opex_per_year": 0.0,
    "tariff": {"rate_type": "flat", "flat_rate": 0.04},
}


def _case(
    components: dict[str, Any],
    tariff: dict[str, Any] | None = None,
    project: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {"components": components, "tariff": tariff or _FLAT, "project": project or {}}


RECONCILED: dict[str, dict[str, Any]] = {
    "grid_pv_battery": _case({"grid": _GRID, "pv": _FIXED_PV, "battery": _FIXED_BATTERY}),
    "demand_charge": _case(
        {"grid": _GRID, "pv": _FIXED_PV, "battery": _FIXED_BATTERY},
        _FLAT | {"demand_charge": {"rate_per_kw_month": 12.0}},
    ),
    "gas_boiler": _case({"grid": _GRID, "gas_supply": _GAS}),
    "diesel_without_no_load_fuel": _case(
        {"diesel_generator": _DIESEL | {"intercept_l_per_kw_hr": 0.0}}
    ),
    "diesel_no_load_fuel": _case({"diesel_generator": _DIESEL}),
    "diesel_no_load_fuel_or_grid": _case(
        {"grid": _GRID, "diesel_generator": _DIESEL | {"fuel_price_per_l": 0.5}}
    ),
    "sized_pv_battery_inverter": _case(
        {
            "grid": _GRID,
            "pv": _SIZED_PV,
            "battery": _SIZED_BATTERY,
            "inverter": _SIZED_INVERTER,
        }
    ),
    "sized_with_incentive": _case(
        {
            "grid": _GRID,
            "pv": _SIZED_PV,
            "battery": _SIZED_BATTERY,
            "inverter": _SIZED_INVERTER,
        },
        project={"re_incentive_rate": 0.3},
    ),
    # Capital costs of a heat pump and an EV charger are constants to the solver and
    # stay at zero here, so these two check only the electricity they use.
    "heat_pump_energy": _case({"grid": _GRID, "heat_pump": _HEAT_PUMP}),
    "sized_thermal_storage": _case(
        {"grid": _GRID, "heat_pump": _HEAT_PUMP, "thermal_storage": _SIZED_TANK}, _NIGHT_RATE
    ),
    "sized_thermal_storage_opex": _case(
        {
            "grid": _GRID,
            "heat_pump": _HEAT_PUMP,
            "thermal_storage": _SIZED_TANK | {"opex_per_kwh_th_yr": 3.0},
        },
        _NIGHT_RATE,
    ),
    "ev_charging_energy": _case(
        {"grid": _GRID, "ev": {"capacity_kwh": 60.0, "max_charge_kw": 7.0}}, _NIGHT_RATE
    ),
    "sized_component_opex": _case({"grid": _GRID, "pv": _SIZED_PV | {"opex_per_kw_yr": 30.0}}),
    # The incentive must not reduce O&M or replacements, and O&M is paid every project
    # year even when the component is replaced.
    "sized_opex_with_incentive": _case(
        {
            "grid": _GRID,
            "pv": _SIZED_PV | {"lifetime_years": 5, "opex_per_kw_yr": 5.0},
            "battery": _SIZED_BATTERY | {"lifetime_years": 10, "opex_per_kwh_yr": 2.0},
            "inverter": _SIZED_INVERTER | {"lifetime_years": 10, "opex_per_kw_yr": 5.0},
        },
        project={"re_incentive_rate": 0.3},
    ),
    "sized_kibam_opex": _case(
        {
            "diesel_generator": _DIESEL | {"intercept_l_per_kw_hr": 0.0},
            "pv": _FIXED_PV | {"capacity_kw": 30.0},
            "battery": _SIZED_BATTERY
            | {"chemistry": "kibam", "lifetime_years": 10, "opex_per_kwh_yr": 5.0},
        },
        project={"re_incentive_rate": 0.3},
    ),
    "vehicle_to_grid": _case({"grid": _GRID, "ev": _V2G}),
    # Selling pays by day, buying is cheap at night, and import peaks cost money.
    "vehicle_to_grid_arbitrage": _case(
        {"grid": _GRID, "pv": _FIXED_PV, "ev": _V2G},
        _NIGHT_RATE
        | {
            "sell": {"type": "flat", "rate_per_kwh": 0.30},
            "demand_charge": {"rate_per_kw_month": 12.0},
        },
    ),
    "tiers": _case({"grid": _GRID, "pv": _FIXED_PV}, _TIERED),
    "tiers_sized_with_demand_charge": _case(
        {
            "grid": _GRID,
            "pv": _SIZED_PV,
            "battery": _SIZED_BATTERY | {"capex_per_kwh": 500.0},
            "inverter": _SIZED_INVERTER,
        },
        _TIERED_NO_SALES | {"demand_charge": {"rate_per_kw_month": 3.0}},
        {"grid_escalation_rate": 0.04},
    ),
    "tiers_heat_pump": _case({"grid": _GRID, "pv": _FIXED_PV, "heat_pump": _HEAT_PUMP}, _TIERED),
    "tiers_vehicle_to_grid": _case({"grid": _GRID, "pv": _FIXED_PV, "ev": _V2G}, _TIERED),
    # Every hour sells for more than it costs, or only the first tier does.
    "selling_pays_more": _case(
        {
            "grid": _GRID,
            "pv": _SIZED_PV,
            "battery": _SIZED_BATTERY,
            "inverter": _SIZED_INVERTER,
        },
        _FLAT | {"sell": {"type": "flat", "rate_per_kwh": 0.25}},
        {"grid_escalation_rate": 0.02},
    ),
    "selling_pays_more_than_first_tier": _case(
        {"grid": _GRID, "pv": _FIXED_PV, "ev": _V2G},
        _TIERED | {"sell": {"type": "flat", "rate_per_kwh": 0.15}},
    ),
    "unserved_load": _case(
        {"pv": _SIZED_PV, "battery": _SIZED_BATTERY, "inverter": _SIZED_INVERTER}
    )
    | {"constraints": {"max_lpsp": 0.05}},
    "unserved_heat": _case({"grid": _GRID, "heat_pump": _HEAT_PUMP})
    | {"constraints": {"thermal_lpsp_max": 0.05}},
    "disabled_components": _case(
        {
            "grid": _GRID,
            "pv": _FIXED_PV,
            "battery": _SIZED_BATTERY | {"capacity_kwh": 40.0, "enabled": False},
            "diesel_generator": _DIESEL | {"capex_per_kw": 500.0, "enabled": False},
            "wind_turbine": {
                "turbine_model": "generic_10kw",
                "capex_per_unit": 450_000.0,
                "opex_per_unit_yr": 10_000.0,
                "enabled": False,
            },
        }
    ),
}

# Project and component lifetimes [years] that leave some of the component's life unused.
LIFETIMES = [(10, 25), (20, 25), (20, 7), (25, 10)]

# Grid prices that rise by a rate above inflation, over the whole project life.
ESCALATION_RATES = [-0.01, 0.0, 0.02, 0.04]
ESCALATING: dict[str, dict[str, Any]] = {
    "energy": _case({"grid": _GRID, "pv": _FIXED_PV, "battery": _FIXED_BATTERY}),
    "demand_charge": RECONCILED["demand_charge"],
    "sized_components": RECONCILED["sized_pv_battery_inverter"],
}

# 60 kW of PV earns more credit than the site can use; 15 kW earns some to carry over.
_BIG_PV = _FIXED_PV | {"capacity_kw": 60.0}
_RETAIL = _FLAT | {"sell": _FLAT["buy"]}
NET_METERING: dict[str, dict[str, Any]] = {
    "credit_forfeited": _case({"grid": _GRID, "pv": _BIG_PV}, _FLAT | {"nem": {}}),
    "no_carryover": _case(
        {"grid": _GRID, "pv": _FIXED_PV, "battery": _FIXED_BATTERY},
        _RETAIL | {"nem": {"carryover": False}},
    ),
    # Without carryover every month forfeits its credit, so nothing is left to pay out.
    "no_carryover_nothing_paid_out": _case(
        {"grid": _GRID, "pv": _BIG_PV},
        _RETAIL | {"nem": {"carryover": False, "annual_excess_credit_fraction": 1.0}},
    ),
    "half_paid_out": _case(
        {"grid": _GRID, "pv": _BIG_PV}, _RETAIL | {"nem": {"annual_excess_credit_fraction": 0.5}}
    ),
    "all_paid_out": _case(
        {"grid": _GRID, "pv": _BIG_PV}, _RETAIL | {"nem": {"annual_excess_credit_fraction": 1.0}}
    ),
    "escalation": _case(
        {"grid": _GRID, "pv": _SIZED_PV}, _RETAIL | {"nem": {}}, {"grid_escalation_rate": 0.04}
    ),
    "sized_with_demand_charge": _case(
        {
            "grid": _GRID,
            "pv": _SIZED_PV,
            "battery": _SIZED_BATTERY,
            "inverter": _SIZED_INVERTER,
        },
        _RETAIL | {"nem": {}, "demand_charge": {"rate_per_kw_month": 12.0}},
    ),
    "tiers": _case(
        {"grid": _GRID, "pv": _SIZED_PV, "battery": _FIXED_BATTERY},
        _RETAIL | {"buy": _TIERED["buy"], "nem": {}},
    ),
}

KNOWN_MISMATCHES: dict[str, tuple[str, dict[str, Any]]] = {
    "falling_tiers": (
        "the solver places tiers that get cheaper by the base load; the bill is exact",
        _case({"grid": _GRID, "pv": _FIXED_PV}, _FALLING),
    ),
}


def _solve(
    case: dict[str, Any], tmp_path: Path
) -> tuple[float, dict[str, Any], dict[str, Any], pd.DataFrame]:
    """Return the annual objective and the three reports for *case*."""
    from samba.compiler import CompilerInputs, compile_energy_system
    from samba.run_result.kpis import compute_kpis
    from samba.scenario.models import Scenario
    from samba.solver import SolverConfig, extract_dispatch, solve
    from samba.tariff import resolve_tariff
    from samba.weather import stub_weather

    load: dict[str, Any] = {"source": "hourly_csv", "csv_path": "unused.csv"}
    if {"gas_supply", "heat_pump"} & set(case["components"]):
        heat_csv = tmp_path / "heat.csv"
        np.savetxt(heat_csv, _HEAT, header="kw_th", comments="")
        load["thermal"] = {"source": "csv", "heating_csv_path": str(heat_csv)}

    scenario = Scenario.model_validate(
        {
            "project": {
                "name": "reconcile",
                "year": 2023,
                "lifetime_years": _LIFETIME,
                "discount_rate_nominal": 0.08,
                "inflation_rate": 0.02,
            }
            | case["project"],
            "location": {"latitude": 37.8, "longitude": -122.4, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": load,
            "components": {"inverter": {"capacity_kw": 50.0, "capex_per_kw": 0.0}}
            | case["components"],
            "tariff": case["tariff"],
            "objective": case.get("objective", {}),
            "constraints": case.get("constraints", {}),
        }
    )
    tariff = resolve_tariff(scenario.tariff, _LOAD, year=2023)
    system = compile_energy_system(
        CompilerInputs(
            scenario=scenario,
            load_kw=_LOAD,
            tariff_arrays=tariff,
            weather=stub_weather(),
            pv_per_kwp=_SEASONAL_PV if "nem" in case["tariff"] else _PV,
            wind_power_kw=np.full(_N, 5.0),
        )
    )
    results = solve(system, scenario, SolverConfig(solver_name="appsi_highs"))
    kpis, economics, sizing = compute_kpis(scenario, extract_dispatch(system, results), tariff)
    return float(results.solver.objective), kpis, economics, sizing


def _tie_break(kpis: dict[str, Any]) -> float:
    """Return what the solver adds to settle ties under net metering; no one pays it."""
    from samba.compiler.constraints import NEM_TIE_BREAK

    return float(
        NEM_TIE_BREAK["import"] * kpis["total_grid_bought"]
        + NEM_TIE_BREAK["export"] * kpis["total_grid_sold"]
        + NEM_TIE_BREAK["storage"]
        * (kpis["total_battery_discharge"] + kpis["annual_ev_discharge_kwh"])
    )


def _assert_reconciled(case: dict[str, Any], tmp_path: Path, built: tuple[str, ...] = ()) -> None:
    from samba.compiler.annualize import crf, real_discount_rate

    objective, kpis, economics, sizing = _solve(case, tmp_path)
    if "nem" in case["tariff"]:
        objective -= _tie_break(kpis)
    heat = kpis["thermal_lpsp_heating"] * kpis["annual_heating_demand_kwh_th"]
    objective -= UNSERVED_TIE_BREAK * (kpis["total_unmet_load"] + heat)
    assert set(built) <= set(sizing["component"])
    years = case["project"].get("lifetime_years", _LIFETIME)
    reported = economics["npc"] * crf(real_discount_rate(0.08, 0.02), years)
    assert reported == pytest.approx(objective, rel=1e-5, abs=0.01)


@skip_no_solver
@pytest.mark.parametrize(
    ("count", "capex_per_unit", "other"),
    [
        pytest.param(1, 450_000.0, {"pv": _FIXED_PV}, id="single-with-pv"),
        pytest.param(3, 50_000.0, {}, id="fleet-without-pv-or-battery"),
    ],
)
def test_fixed_wind_fleet(
    count: int, capex_per_unit: float, other: dict[str, Any], tmp_path: Path
) -> None:
    """An expensive turbine cannot be sized away, even without PV or a battery."""
    from samba.compiler.annualize import crf, real_discount_rate

    components = {
        **other,
        "grid": _GRID,
        "wind_turbine": {
            "turbine_model": "generic_10kw",
            "count": count,
            "capex_per_unit": capex_per_unit,
            "lifetime_years": _LIFETIME,
        },
    }

    objective, kpis, economics, sizing = _solve(_case(components), tmp_path)
    assert kpis["total_wt_generation"] == pytest.approx(5.0 * count * _N)
    wind = sizing.set_index("component").loc["wind_turbine"]
    assert wind["count"] == count
    assert wind["capacity"] == 10.0
    assert wind["capital_cost"] == count * capex_per_unit

    # Fixed capex is paid once in the report, outside the dispatch objective.
    variable_npc = economics["npc"] - count * capex_per_unit
    reported = variable_npc * crf(real_discount_rate(0.08, 0.02), _LIFETIME)
    assert reported == pytest.approx(objective, rel=1e-5, abs=0.01)


@skip_no_solver
def test_wind_fleet_running_costs_are_counted_once(tmp_path: Path) -> None:
    """Three turbines with yearly O&M, renewed once: constants the solver does not see."""
    from samba.compiler.annualize import crf, real_discount_rate

    wind = {
        "turbine_model": "generic_10kw",
        "count": 3,
        "capex_per_unit": 50_000.0,
        "opex_per_unit_yr": 1_000.0,
        "lifetime_years": 10,
    }
    objective, _, economics, _ = _solve(_case({"grid": _GRID, "wind_turbine": wind}), tmp_path)

    r = real_discount_rate(0.08, 0.02)
    annuity = crf(r, _LIFETIME)
    fleet = 150_000 + 150_000 / (1 + r) ** 10 + 3_000 / annuity
    assert (economics["npc"] - fleet) * annuity == pytest.approx(objective, rel=1e-5, abs=0.01)
    discounted = sum(row["total"] / (1 + r) ** row["year"] for row in economics["cashflow_annual"])
    assert discounted == pytest.approx(economics["npc"], abs=0.01)


@skip_no_solver
@pytest.mark.parametrize("name", RECONCILED)
def test_reported_cost_equals_objective(name: str, tmp_path: Path) -> None:
    _assert_reconciled(RECONCILED[name], tmp_path)


@skip_no_solver
@pytest.mark.parametrize("name", NET_METERING)
def test_net_metering_reconciles(name: str, tmp_path: Path) -> None:
    _assert_reconciled(NET_METERING[name], tmp_path)


@skip_no_solver
@pytest.mark.parametrize("carryover", [True, False])
def test_net_metering_sizes_pv_for_the_lowest_reported_cost(
    carryover: bool, tmp_path: Path
) -> None:
    tariff = _RETAIL | {"nem": {"carryover": carryover}}
    _, _, best, sizing = _solve(_case({"grid": _GRID, "pv": _SIZED_PV}, tariff), tmp_path)
    kw = float(sizing.set_index("component").loc["pv", "capacity"])

    assert 5.0 < kw < 40.0  # without the monthly floor, PV grows until exports are full
    for other in (0.9 * kw, 1.1 * kw):
        pv = _SIZED_PV | {"capacity_kw": other}
        _, _, economics, _ = _solve(_case({"grid": _GRID, "pv": pv}, tariff), tmp_path)
        assert economics["npc"] > best["npc"]


@skip_no_solver
def test_net_metering_exports_surplus_and_does_not_trade_in_circles(tmp_path: Path) -> None:
    """Neither changes the bill, so only the tie-break keeps the energy figures right."""
    pv = _FIXED_PV | {"capacity_kw": 25.0}
    _, kpis, _, _ = _solve(_case({"grid": _GRID, "pv": pv}, _RETAIL | {"nem": {}}), tmp_path)
    ac = 25.0 * _SEASONAL_PV * 0.96  # inverter efficiency
    assert kpis["total_grid_bought"] == pytest.approx(np.maximum(_LOAD - ac, 0).sum(), rel=1e-3)
    assert kpis["total_grid_sold"] == pytest.approx(np.maximum(ac - _LOAD, 0).sum(), rel=1e-3)


@skip_no_solver
@pytest.mark.parametrize("efficiency", [0.95, 1.0], ids=["default", "lossless"])
@pytest.mark.parametrize("pv_kw", [25.0, 60.0])
def test_net_metering_does_not_wear_out_a_battery_for_nothing(
    pv_kw: float, efficiency: float, tmp_path: Path
) -> None:
    """Surplus credit is forfeited, so a battery can save a little in January at most."""
    components = {
        "grid": _GRID,
        "pv": _FIXED_PV | {"capacity_kw": pv_kw},
        "battery": _FIXED_BATTERY
        | {"charge_efficiency": efficiency, "discharge_efficiency": efficiency},
    }
    _, kpis, _, _ = _solve(_case(components, _RETAIL | {"nem": {}}), tmp_path)
    print("cycles", kpis["annual_throughput_cycles"])
    assert kpis["annual_throughput_cycles"] < 5.0


@skip_no_solver
def test_net_metering_does_not_cycle_an_ev_for_nothing(tmp_path: Path) -> None:
    case = _case({"grid": _GRID, "pv": _BIG_PV, "ev": _V2G}, _RETAIL | {"nem": {}})
    _, kpis, _, _ = _solve(case, tmp_path)
    assert kpis["annual_ev_discharge_kwh"] < 100.0


@skip_no_solver
def test_net_metering_keeps_the_carbon_price_off_the_bill(tmp_path: Path) -> None:
    from samba.compiler.annualize import crf, real_discount_rate

    grid = _GRID | {"emission_factor_kg_per_kwh": 0.5}
    case = _case({"grid": grid, "pv": _BIG_PV}, _RETAIL | {"nem": {}})
    case["objective"] = {"type": "cost_and_emissions", "emissions_weight": 0.2}
    objective, kpis, economics, _ = _solve(case, tmp_path)
    bill = economics["npc"] * crf(real_discount_rate(0.08, 0.02), _LIFETIME)
    carbon = 0.2 * 0.5 * kpis["total_grid_bought"]
    assert objective - _tie_break(kpis) == pytest.approx(bill + carbon, rel=1e-5, abs=0.01)


@skip_no_solver
def test_net_metering_still_lets_a_battery_save_money(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Using surplus PV at night saves 0.4 cents per kWh; the tie-break must not outweigh it."""
    components = {
        "grid": _GRID,
        "pv": _FIXED_PV | {"capacity_kw": 10.0},
        "battery": _FIXED_BATTERY,
    }
    prices = _FLAT | {"buy": {"type": "flat", "rate_per_kwh": 0.06}}
    monkeypatch.setitem(globals(), "_PV", _SEASONAL_PV)  # the same sun with and without
    _, plain, _, _ = _solve(_case(components, prices), tmp_path)
    _, kpis, _, _ = _solve(_case(components, prices | {"nem": {}}), tmp_path)
    assert kpis["total_battery_discharge"] > 1000.0
    # Every month has a bill to pay, so net metering changes nothing here.
    assert kpis["total_battery_discharge"] == pytest.approx(
        plain["total_battery_discharge"], rel=1e-3
    )


@skip_no_solver
def test_net_metering_bills_tiers(tmp_path: Path) -> None:
    """Tiers that all cost the same must give the flat bill."""
    tiers = [
        {"limit_kwh": 500.0, "rate_per_kwh": 0.20},
        {"limit_kwh": None, "rate_per_kwh": 0.20},
    ]
    tiered = {"buy": {"type": "tiered", "tiers": tiers}}
    components = {"grid": _GRID, "pv": _FIXED_PV}
    flat, *_ = _solve(_case(components, _RETAIL | {"nem": {}}), tmp_path)
    same, *_ = _solve(_case(components, _RETAIL | tiered | {"nem": {}}), tmp_path)
    assert same == pytest.approx(flat, rel=1e-6)


@skip_no_solver
@pytest.mark.parametrize("rate", ESCALATION_RATES)
@pytest.mark.parametrize("name", ESCALATING)
def test_escalating_grid_prices_reconcile(name: str, rate: float, tmp_path: Path) -> None:
    case = ESCALATING[name] | {"project": {"grid_escalation_rate": rate}}
    _assert_reconciled(case, tmp_path)


@skip_no_solver
@pytest.mark.parametrize("incentive", [0.0, 0.3])
@pytest.mark.parametrize(("project", "component"), LIFETIMES)
def test_any_lifetime_reconciles(
    project: int, component: int, incentive: float, tmp_path: Path
) -> None:
    life = {"lifetime_years": component}
    components = {
        "grid": _GRID,
        "pv": _SIZED_PV | life,
        "battery": _SIZED_BATTERY | life,
        "inverter": _SIZED_INVERTER | life,
        "heat_pump": _HEAT_PUMP,
        "thermal_storage": _SIZED_TANK | life,
    }
    terms = {"lifetime_years": project, "re_incentive_rate": incentive}
    case = _case(components, _NIGHT_RATE, terms)
    _assert_reconciled(case, tmp_path, built=("pv", "battery_energy", "thermal_storage_heating"))


@skip_no_solver
def test_mixed_lifetimes_reconcile(tmp_path: Path) -> None:
    components = {
        "grid": _GRID,
        "pv": _SIZED_PV | {"lifetime_years": 25},
        "battery": _SIZED_BATTERY | {"lifetime_years": 7},
        "inverter": _SIZED_INVERTER | {"lifetime_years": 15},
    }
    case = _case(components, _NIGHT_RATE, {"re_incentive_rate": 0.3})
    _assert_reconciled(case, tmp_path, built=("pv", "battery_energy", "inverter"))


@skip_no_solver
def test_tiers_bill_the_energy_bought(tmp_path: Path) -> None:
    """Price the monthly imports by hand."""
    _, kpis, _, _ = _solve(_case({"grid": _GRID, "pv": _FIXED_PV}, _TIERED), tmp_path)
    for kwh, cost in zip(kpis["monthly_grid_kwh"], kpis["monthly_grid_cost"], strict=True):
        tiers = [(0.10, 0.0), (0.10, 500.0), (0.20, 1000.0)]  # extra rate above each limit
        assert cost == pytest.approx(sum(r * max(0.0, kwh - limit) for r, limit in tiers), abs=0.05)


@skip_no_solver
def test_tiers_size_pv_to_stay_out_of_the_expensive_one(tmp_path: Path) -> None:
    """Energy below the limit is too cheap to replace, so PV stops where the limit is met."""
    tiers = [
        {"limit_kwh": 2400.0, "rate_per_kwh": 0.02},
        {"limit_kwh": None, "rate_per_kwh": 0.40},
    ]
    tariff = _TIERED_NO_SALES | {"buy": {"type": "tiered", "tiers": tiers}}
    _, kpis, best, sizing = _solve(_case({"grid": _GRID, "pv": _SIZED_PV}, tariff), tmp_path)
    assert max(kpis["monthly_grid_kwh"]) == pytest.approx(2400.0, abs=0.1)

    kw = float(sizing.set_index("component").loc["pv", "capacity"])
    for other in (0.9 * kw, 1.1 * kw):
        pv = _SIZED_PV | {"capacity_kw": other}
        _, _, economics, _ = _solve(_case({"grid": _GRID, "pv": pv}, tariff), tmp_path)
        assert economics["npc"] > best["npc"]


@skip_no_solver
def test_tier_prices_escalate(tmp_path: Path) -> None:
    # Buying the same energy must cost k times as much.
    flat, *_ = _solve(_case({"grid": _GRID}, _TIERED), tmp_path)
    rising, *_ = _solve(_case({"grid": _GRID}, _TIERED, {"grid_escalation_rate": 0.04}), tmp_path)
    discount = 1.02 / 1.08  # one year at 8% nominal and 2% inflation
    years = range(1, _LIFETIME + 1)
    k = sum((1.04 * discount) ** t for t in years) / sum(discount**t for t in years)
    assert rising == pytest.approx(k * flat, rel=1e-6)


@skip_no_solver
@pytest.mark.parametrize(
    "name",
    [
        pytest.param(name, marks=pytest.mark.xfail(strict=True, raises=AssertionError, reason=why))
        for name, (why, _) in KNOWN_MISMATCHES.items()
    ],
)
def test_known_mismatch(name: str, tmp_path: Path) -> None:
    _assert_reconciled(KNOWN_MISMATCHES[name][1], tmp_path)
