# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Headline KPIs checked against arithmetic written out by hand.

Nothing here is computed with ``samba.economics``: every expected value is built
from the scenario's own numbers, so an error in the production formulas cannot
cancel out. The dispatch is synthetic, so no solver is needed.

The definitions are those in ``docs/developer/results-contract.md``. Load served is
all electricity demand, including heat pumps and car charging less car discharging,
minus what was not supplied. It does not include energy sold.

The second case, further down, covers price escalation, wind, a gas boiler,
battery degradation, a heat pump and a car that also feeds the grid. In the first, the
same day repeats 365 times. Energy in kWh, inverter efficiency 0.8:

======  ====================================  =======================
Hours   Supply                                Use
======  ====================================  =======================
0-3     diesel 4 AC                           load 4
4-6     grid import 4 at 0.30                 load 4
7-16    PV 8 DC (1 DC charges the battery,    load 4, export 1.6 at
        7 DC through the inverter = 5.6 AC)   0.05
17-18   battery 5 DC = 4 AC                   load 4
19-23   grid import 4 at 0.10                 load 4
======  ====================================  =======================

A heat pump and a hot-water tank stand idle, so they add fixed costs only.

If a change alters these results on purpose, change the arithmetic here in the
same commit.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from samba.run_result.kpis import compute_kpis
from samba.scenario.models import Scenario
from samba.solver.extract import DispatchResult
from samba.tariff.resolver import TariffArrays

_HOUR = np.arange(8760) % 24
_DIESEL = _HOUR < 4
_PEAK_GRID = (_HOUR >= 4) & (_HOUR < 7)
_SUN = (_HOUR >= 7) & (_HOUR < 17)
_EVENING = (_HOUR >= 17) & (_HOUR < 19)
_NIGHT_GRID = _HOUR >= 19

_COMPONENTS: dict[str, Any] = {
    "pv": {
        "capacity_kw": 10.0,
        "capex_per_kw": 1000.0,
        "opex_per_kw_yr": 20.0,
        "lifetime_years": 10,
    },
    "battery": {
        "capacity_kwh": 20.0,
        "capex_per_kwh": 300.0,
        "opex_per_kwh_yr": 5.0,
        "lifetime_years": 3,
    },
    "inverter": {
        "capacity_kw": 8.0,
        "capex_per_kw": 250.0,
        "opex_per_kw_yr": 10.0,
        "lifetime_years": 5,
        "efficiency": 0.8,
    },
    "diesel_generator": {
        "capacity_kw": 5.0,
        "capex_per_kw": 400.0,
        "opex_per_kw_yr": 30.0,
        "lifetime_years": 4,
        "fuel_price_per_l": 1.5,
        "slope_l_per_kwh": 0.25,
        "intercept_l_per_kw_hr": 0.1,
        "co2_per_liter_kg": 2.5,
    },
    "grid": {
        "capacity_kw": 20.0,
        "export_allowed": True,
        "export_capacity_kw": 10.0,
        "capex": 1000.0,
        "opex_yr": 120.0,
        "emission_factor_kg_per_kwh": 0.4,
    },
    "heat_pump": {
        "sizing": "fixed",
        "mode": "heating_only",
        "heating_capacity_kw": 6.0,
        "capex": 4000.0,
        "opex_per_year": 70.0,
        "lifetime_years": 2,
    },
    "thermal_storage": {
        "sizing": "fixed",
        "capacity_kwh_th": 40.0,
        "capex_per_kwh_th": 25.0,
        "opex_per_kwh_th_yr": 0.3,
        "lifetime_years": 20,
    },
}


def _report(
    components: dict[str, Any],
    dispatch: dict[str, np.ndarray],
    tariff: TariffArrays,
    capacities: dict[str, float] | None = None,
    **project: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the reported ``(kpis, economics)`` for a five-year project."""
    scenario = Scenario.model_validate(
        {
            "project": {
                "name": "by-hand",
                "lifetime_years": 5,
                "discount_rate_nominal": 0.155,
                "inflation_rate": 0.05,
            }
            | project,
            "location": {"latitude": 0.0, "longitude": 0.0, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": {"source": "hourly_csv", "csv_path": "unused.csv"},
            "components": components,
            "tariff": {
                "buy": {"type": "flat", "rate_per_kwh": 0.1},
                "sell": {"type": "flat", "rate_per_kwh": 0.05},
            },
        }
    )
    columns = ["pv_gen", "wt_gen", "dg_gen", "batt_charge", "batt_discharge"]
    columns += ["unmet_load", "energy_dump"]
    frame = pd.DataFrame({name: np.zeros(8760) for name in columns} | dispatch)
    result = DispatchResult(dispatch=frame, capacities=capacities or {})
    kpis, economics, _ = compute_kpis(scenario, result, tariff)
    return kpis, economics


def _first_case(unmet: np.ndarray | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Report the first case; *unmet* load replaces grid import in those hours."""
    unmet = np.zeros(8760) if unmet is None else unmet
    return _report(
        _COMPONENTS,
        {
            "eload": np.full(8760, 4.0),
            "pv_gen": 8.0 * _SUN,
            "dg_gen": 4.0 * _DIESEL,
            "grid_buy": 4.0 * (_PEAK_GRID | _NIGHT_GRID) - unmet,
            "grid_sell": 1.6 * _SUN,
            "batt_charge": 1.0 * _SUN,
            "batt_discharge": 5.0 * _EVENING,
            "unmet_load": unmet,
        },
        TariffArrays(
            cbuy=np.where(_PEAK_GRID, 0.30, 0.10),
            csell=np.full(8760, 0.05),
            service_charge=np.full(12, 10.0),
        ),
        {"thermal_storage_heating_kwh_th": 40.0},
        re_incentive_rate=0.1,
    )


# Real discount rate: (0.155 - 0.05) / 1.05 = 0.10, over five years.
_PWF = 1 / 1.1 + 1 / 1.1**2 + 1 / 1.1**3 + 1 / 1.1**4 + 1 / 1.1**5

# 10 kW PV, 20 kWh battery, 8 kW inverter, 5 kW diesel, grid connection, heat pump
# (one price for the whole unit), 40 kWh tank at 25, and a 10% incentive on PV and
# battery.
_CAPITAL = 10_000 + 6_000 + 2_000 + 2_000 + 1_000 + 4_000 + 1_000 - 0.1 * (10_000 + 6_000)

# The battery lasts 3 years and the diesel set 4, so each is replaced once. The heat
# pump lasts 2, so it is replaced in years 2 and 4. The inverter lasts exactly the
# project; PV and the tank outlive it.
_REPLACEMENT = 6_000 / 1.1**3 + 2_000 / 1.1**4 + 4_000 / 1.1**2 + 4_000 / 1.1**4

# Left at year 5: PV 5 of 10 years, second battery 1 of 3, second diesel set 3 of 4,
# third heat pump 1 of 2, tank 15 of 20.
_SALVAGE = (
    10_000 * 5 / 10 + 6_000 * 1 / 3 + 2_000 * 3 / 4 + 4_000 * 1 / 2 + 1_000 * 15 / 20
) / 1.1**5

# PV, battery, inverter, diesel set, grid connection, heat pump, tank.
_OM = (10 * 20 + 20 * 5 + 8 * 10 + 5 * 30 + 120 + 70 + 40 * 0.3) * _PWF

# Per day: 16 kWh at 0.25 L/kWh plus 4 running hours at 0.1 L/h per rated kW.
_FUEL_LITRES = 365 * (16 * 0.25 + 4 * 0.1 * 5)
_FUEL = _FUEL_LITRES * 1.5 * _PWF

# Per day: 12 kWh at 0.30, 20 kWh at 0.10, 16 kWh sold at 0.05. Plus 10 a month.
_GRID = (365 * (12 * 0.30 + 20 * 0.10 - 16 * 0.05) + 12 * 10) * _PWF

_NPC = _CAPITAL + _REPLACEMENT + _OM + _FUEL + _GRID - _SALVAGE

_EXPECTED = {
    "initial_investment": _CAPITAL,
    "total_replacement_cost": _REPLACEMENT,
    "total_salvage": _SALVAGE,
    "total_om_cost": _OM,
    "total_fuel_cost": _FUEL,
    "total_grid_cost_net": _GRID,
    "npc": _NPC,
    # Level yearly payment for everything but capital.
    "operating_cost": (_OM + _FUEL + _GRID) / _PWF,
    # Level yearly payment over 24 h x 4 kWh x 365 days of load.
    "lcoe": _NPC / _PWF / (365 * 96),
    "lpsp": 0.0,
    # Per day on the AC side: load 96 and sales 16, supplied by diesel 16, grid 32
    # and otherwise the sun.
    "renewable_fraction": 1 - (16 + 32) / 96,
    "renewable_fraction_with_sales": 1 - (16 + 32) / (96 + 16),
    "dg_fuel_consumption_liters": _FUEL_LITRES,
    "dg_emissions_kg": _FUEL_LITRES * 2.5,
    "grid_emissions_kg": 365 * 32 * 0.4,
    "total_emissions_kg": _FUEL_LITRES * 2.5 + 365 * 32 * 0.4,
    "lem": (_FUEL_LITRES * 2.5 + 365 * 32 * 0.4) / (365 * 96),
}


@pytest.fixture(scope="module")
def reported() -> tuple[dict[str, Any], dict[str, Any]]:
    return _first_case()


@pytest.mark.parametrize("name", _EXPECTED)
def test_kpi_matches_hand_calculation(
    name: str, reported: tuple[dict[str, Any], dict[str, Any]]
) -> None:
    # Money is reported to 4 decimals and ratios to 6; nothing else may differ.
    assert reported[0][name] == pytest.approx(_EXPECTED[name], rel=1e-6, abs=1e-6)


def test_cashflow_table_matches_hand_calculation(
    reported: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """The last row credits the salvage, and the discounted rows add up to NPC."""
    table = reported[1]["cashflow_annual"]
    assert table[5]["salvage"] == pytest.approx(
        10_000 * 5 / 10 + 6_000 * 1 / 3 + 2_000 * 3 / 4 + 4_000 * 1 / 2 + 1_000 * 15 / 20
    )
    assert sum(row["total"] / 1.1 ** row["year"] for row in table) == pytest.approx(_NPC, rel=1e-6)


# One hour a day of the peak grid import is lost: 4 of 96 kWh a day unserved.
_OUTAGE = 4.0 * (_HOUR == 4)


def test_lpsp_is_unmet_over_demand() -> None:
    assert _first_case(_OUTAGE)[0]["lpsp"] == pytest.approx(4 / 96, abs=1e-6)


def test_lcoe_divides_by_load_served() -> None:
    kpis, _ = _first_case(_OUTAGE)
    npc = _NPC - 365 * 4 * 0.30 * _PWF
    assert kpis["npc"] == pytest.approx(npc, rel=1e-6)
    assert kpis["lcoe"] == pytest.approx(npc / _PWF / (365 * 92), rel=1e-5)


# Second case. The same day repeats 365 times, inverter efficiency 0.8:
#
#   0-9    wind 8 DC (2 charge the battery, 6 through the inverter = 4.8 AC)
#          serve the load of 4 and export 0.8 at 0.05
#   10-13  battery 5 DC = 4 AC serve the load
#   14-22  grid import 4 at 0.20 serves the load
#   23     the load of 4 is not served
#   14-15  the car also discharges 2, exported at 0.25
#   16-17  the car also charges 3 from the grid
#   14-17  the heat pump also draws 0.5 on standby from the grid
#   18-23  the heat pump also draws 1 from the grid to heat
#
# A gas boiler burns 2 kWh an hour at 0.04. Grid energy prices rise 2% a year, on
# top of inflation, from the first year on. The monthly service charge does not.
_WIND = _HOUR < 10
_BATTERY = (_HOUR >= 10) & (_HOUR < 14)
_GRID_HOURS = _HOUR >= 14
_CAR_OUT = (_HOUR >= 14) & (_HOUR < 16)
_CAR_IN = (_HOUR >= 16) & (_HOUR < 18)
_STANDBY = (_HOUR >= 14) & (_HOUR < 18)
_HEATING = _HOUR >= 18
_DARK = _HOUR == 23


@pytest.fixture(scope="module")
def reported_second() -> tuple[dict[str, Any], dict[str, Any]]:
    components = {
        "inverter": {"capacity_kw": 8.0, "capex_per_kw": 0.0, "efficiency": 0.8},
        "wind_turbine": {
            "turbine_model": "generic_10kw",
            "count": 2,
            "capex_per_unit": 5000.0,
            "opex_per_unit_yr": 100.0,
            "lifetime_years": 4,
        },
        "battery": {
            "capacity_kwh": 73.0,
            "capex_per_kwh": 100.0,
            "lifetime_years": 8,
            "degradation": {
                "calendar_fade_pct_yr": 3.75,
                "cycle_fade_pct_per_efc": 0.0625,
                "end_of_life_capacity_pct": 80.0,
            },
        },
        "gas_supply": {
            "capex": 2000.0,
            "opex_per_year": 50.0,
            "lifetime_years": 3,
            "co2_per_kwh_th": 0.2,
            "tariff": {"rate_type": "flat", "flat_rate": 0.04, "monthly_service_charge": 5.0},
        },
        "ev": {
            "capacity_kwh": 40.0,
            "max_charge_kw": 7.0,
            "max_discharge_kw": 7.0,
            "v2g_enabled": True,
            "capex": 1200.0,
            "opex_per_year": 30.0,
            "lifetime_years": 4,
        },
        "heat_pump": {
            "sizing": "fixed",
            "mode": "heating_only",
            "heating_capacity_kw": 6.0,
            "capex": 900.0,
            "opex_per_year": 20.0,
            "lifetime_years": 10,
        },
        "grid": {
            "capacity_kw": 20.0,
            "export_allowed": True,
            "export_capacity_kw": 10.0,
            "emission_factor_kg_per_kwh": 0.4,
        },
    }
    dispatch = {
        "eload": np.full(8760, 4.0),
        "wt_gen": 8.0 * _WIND,
        "batt_charge": 2.0 * _WIND,
        "batt_discharge": 5.0 * _BATTERY,
        "inverter_dc_to_ac": 4.8 * _WIND + 4.0 * _BATTERY,
        "grid_buy": 4.0 * (_GRID_HOURS & ~_DARK) + 3.0 * _CAR_IN + 0.5 * _STANDBY + 1.0 * _HEATING,
        "grid_sell": 0.8 * _WIND + 2.0 * _CAR_OUT,
        "ev_discharge_kw": 2.0 * _CAR_OUT,
        "ev_charge_kw": 3.0 * _CAR_IN,
        "hp_standby_kw": 0.5 * _STANDBY,
        "hp_elec_heating_kw": 1.0 * _HEATING,
        "unmet_load": 4.0 * _DARK,
        "gas_boiler_input_kw_th": np.full(8760, 2.0),
    }
    tariff = TariffArrays(
        cbuy=np.full(8760, 0.20),
        csell=np.where(_CAR_OUT, 0.25, 0.05),
        service_charge=np.full(12, 10.0),
    )
    return _report(components, dispatch, tariff, {"wt_kw": 20.0}, grid_escalation_rate=0.02)


# Each year's energy bill is 2% above the last, starting with year 1.
_ESCALATED_PWF = sum((1.02 / 1.1) ** year for year in (1, 2, 3, 4, 5))

# Two turbines last 4 years: replaced once, and 3 of 4 years are left at year 5.
_WIND_COST = 10_000 + 10_000 / 1.1**4 - 10_000 * 3 / 4 / 1.1**5 + 2 * 100 * _PWF

# 20 kWh a day from 73 kWh is 100 full cycles a year. Fade is 3.75% + 100 x 0.0625%
# = 10% a year, so 20% is lost in 2 years and not in the 8 on the nameplate. The
# battery is replaced in years 2 and 4, and the third has 1 of 2 years left.
_BATTERY_COST = 7_300 + 7_300 / 1.1**2 + 7_300 / 1.1**4 - 7_300 * 1 / 2 / 1.1**5

# The boiler lasts 3 years: replaced once, and 1 of 3 years is left. Then O&M,
# 48 kWh of gas a day and the monthly charge.
_GAS_COST = 2_000 + 2_000 / 1.1**3 - 2_000 * 1 / 3 / 1.1**5 + (50 + 365 * 48 * 0.04 + 12 * 5) * _PWF

# The car charger lasts 4 years: replaced once, 3 of 4 years left. The heat pump
# lasts 10: never replaced, 5 of 10 years left.
_CAR_COST = 1_200 + 1_200 / 1.1**4 - 1_200 * 3 / 4 / 1.1**5 + 30 * _PWF
_HEAT_PUMP_COST = 900 - 900 * 5 / 10 / 1.1**5 + 20 * _PWF

# Per day: 36 kWh of import for the load, 6 for the car, 2 + 6 for the heat pump, all
# at 0.20. 8 kWh are sold at 0.05 and 4 at 0.25. Plus 10 a month.
_IMPORT = 36 + 6 + 2 + 6
_SECOND_GRID = 365 * (_IMPORT * 0.20 - 8 * 0.05 - 4 * 0.25) * _ESCALATED_PWF + 12 * 10 * _PWF

_SECOND_NPC = _WIND_COST + _BATTERY_COST + _GAS_COST + _CAR_COST + _HEAT_PUMP_COST + _SECOND_GRID

# Two turbines, boiler, car charger, heat pump.
_SECOND_OM_A_YEAR = 2 * 100 + 50 + 30 + 20
_GAS_BILL_A_YEAR = 365 * 48 * 0.04 + 12 * 5

# Turbines, battery, boiler, car charger, heat pump.
_SECOND_SALVAGE = 10_000 * 3 / 4 + 7_300 * 1 / 2 + 2_000 * 1 / 3 + 1_200 * 3 / 4 + 900 * 5 / 10

# Per day: 96 kWh of load, 8 for the heat pump, 6 into the car and 4 out of it. The 4
# kWh of load at hour 23 are not served.
_DEMAND = 96 + 8 + 6 - 4
_SERVED = _DEMAND - 4

# Per year: grid import at 0.4 kg/kWh and 48 kWh of gas a day at 0.2.
_SECOND_CO2 = 365 * (_IMPORT * 0.4 + 48 * 0.2)

_EXPECTED_SECOND = {
    "npc": _SECOND_NPC,
    "gas_boiler_npc": _GAS_COST,
    "initial_investment": 10_000 + 7_300 + 2_000 + 1_200 + 900,
    "total_om_cost": _SECOND_OM_A_YEAR * _PWF,
    "total_replacement_cost": 10_000 / 1.1**4
    + 7_300 / 1.1**2
    + 7_300 / 1.1**4
    + 2_000 / 1.1**3
    + 1_200 / 1.1**4,
    "total_salvage": _SECOND_SALVAGE / 1.1**5,
    "total_grid_cost_net": _SECOND_GRID,
    # Level yearly payment for everything but capital, gas included.
    "operating_cost": _SECOND_OM_A_YEAR + _GAS_BILL_A_YEAR + _SECOND_GRID / _PWF,
    "total_load_served": 365 * _SERVED,
    "lcoe": _SECOND_NPC / _PWF / (365 * _SERVED),
    "lpsp": 4 / _DEMAND,
    "annual_gas_co2_kg": 365 * 48 * 0.2,
    "total_emissions_kg": _SECOND_CO2,
    "lem": _SECOND_CO2 / (365 * _SERVED),
    "battery_eol_year": 2,
    "annual_throughput_cycles": 100.0,
    # While the car discharges 2, the grid also supplies 4.5. The export of 2 is shared
    # between them, so 2 / 6.5 of it comes from the car, for 2 hours a day at 0.25.
    "ev_v2g_revenue": 365 * 2 * (2 * 2 / 6.5) * 0.25,
    # Per day: 96 of load less 4 not served, and 8 for the heat pump. The car makes no
    # trips, so the 2 kWh it loses are not use. 8 + 4 are sold.
    "renewable_fraction": 1 - _IMPORT / (96 - 4 + 8),
    "renewable_fraction_with_sales": 1 - _IMPORT / (96 - 4 + 8 + 12),
}


@pytest.mark.parametrize("name", _EXPECTED_SECOND)
def test_second_case_matches_hand_calculation(
    name: str, reported_second: tuple[dict[str, Any], dict[str, Any]]
) -> None:
    assert reported_second[0][name] == pytest.approx(_EXPECTED_SECOND[name], rel=1e-6, abs=1e-6)


def test_second_cashflow_table_matches_hand_calculation(
    reported_second: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """With gas and rising grid prices, the discounted rows still add up to NPC."""
    table = reported_second[1]["cashflow_annual"]
    assert table[5]["salvage"] == pytest.approx(_SECOND_SALVAGE)
    total = sum(row["total"] / 1.1 ** row["year"] for row in table)
    assert total == pytest.approx(_SECOND_NPC, rel=1e-6)
