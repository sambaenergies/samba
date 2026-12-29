# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Headline KPIs checked against arithmetic written out by hand.

Nothing here is computed with ``samba.economics``: every expected value is built
from the scenario's own numbers, so an error in the production formulas cannot
cancel out. The dispatch is synthetic, so no solver is needed.

The same day repeats 365 times. Energy in kWh, inverter efficiency 0.8:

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
}


def _kpis(unmet: np.ndarray | None = None) -> dict[str, Any]:
    """Return the reported KPIs; *unmet* load replaces grid import in those hours."""
    scenario = Scenario.model_validate(
        {
            "project": {
                "name": "by-hand",
                "lifetime_years": 5,
                "discount_rate_nominal": 0.155,
                "inflation_rate": 0.05,
                "re_incentive_rate": 0.1,
            },
            "location": {"latitude": 0.0, "longitude": 0.0, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": {"source": "hourly_csv", "csv_path": "unused.csv"},
            "components": _COMPONENTS,
            "tariff": {
                "buy": {"type": "flat", "rate_per_kwh": 0.1},
                "sell": {"type": "flat", "rate_per_kwh": 0.05},
            },
        }
    )
    unmet = np.zeros(8760) if unmet is None else unmet
    dispatch = pd.DataFrame(
        {
            "eload": np.full(8760, 4.0),
            "pv_gen": 8.0 * _SUN,
            "wt_gen": np.zeros(8760),
            "dg_gen": 4.0 * _DIESEL,
            "grid_buy": 4.0 * (_PEAK_GRID | _NIGHT_GRID) - unmet,
            "grid_sell": 1.6 * _SUN,
            "batt_charge": 1.0 * _SUN,
            "batt_discharge": 5.0 * _EVENING,
            "unmet_load": unmet,
            "energy_dump": np.zeros(8760),
        }
    )
    tariff = TariffArrays(
        cbuy=np.where(_PEAK_GRID, 0.30, 0.10),
        csell=np.full(8760, 0.05),
        service_charge=np.full(12, 10.0),
    )
    kpis, _, _ = compute_kpis(scenario, DispatchResult(dispatch=dispatch), tariff)
    return kpis


# Real discount rate: (0.155 - 0.05) / 1.05 = 0.10, over five years.
_PWF = 1 / 1.1 + 1 / 1.1**2 + 1 / 1.1**3 + 1 / 1.1**4 + 1 / 1.1**5

# 10 kW PV, 20 kWh battery, 8 kW inverter, 5 kW diesel, grid connection, and a
# 10% incentive on PV and battery.
_CAPITAL = 10_000 + 6_000 + 2_000 + 2_000 + 1_000 - 0.1 * (10_000 + 6_000)

# The battery lasts 3 years and the diesel set 4, so each is replaced once. The
# inverter lasts exactly the project and PV outlives it.
_REPLACEMENT = 6_000 / 1.1**3 + 2_000 / 1.1**4

# Left at year 5: PV 5 of 10 years, second battery 1 of 3, second diesel set 3 of 4.
_SALVAGE = (10_000 * 5 / 10 + 6_000 * 1 / 3 + 2_000 * 3 / 4) / 1.1**5

# PV, battery, inverter, diesel set, grid connection.
_OM = (10 * 20 + 20 * 5 + 8 * 10 + 5 * 30 + 120) * _PWF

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
    # Level yearly payment over 24 h x 4 kWh x 365 days of load.
    "lcoe": _NPC / _PWF / (365 * 96),
    "lpsp": 0.0,
    # Per day on the AC side: PV 80 x 0.8 = 64, diesel 16, grid 32.
    "renewable_fraction": 64 / (64 + 16 + 32),
    "dg_fuel_consumption_liters": _FUEL_LITRES,
    "dg_emissions_kg": _FUEL_LITRES * 2.5,
    "grid_emissions_kg": 365 * 32 * 0.4,
    "total_emissions_kg": _FUEL_LITRES * 2.5 + 365 * 32 * 0.4,
}


@pytest.fixture(scope="module")
def reported() -> dict[str, Any]:
    return _kpis()


@pytest.mark.parametrize("name", _EXPECTED)
def test_kpi_matches_hand_calculation(name: str, reported: dict[str, Any]) -> None:
    # Money is reported to 4 decimals and ratios to 6; nothing else may differ.
    assert reported[name] == pytest.approx(_EXPECTED[name], rel=1e-6, abs=1e-6)


# One hour a day of the peak grid import is lost: 4 of 96 kWh a day unserved.
_OUTAGE = 4.0 * (_HOUR == 4)


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="#135: demand is counted as load served"
)
def test_lpsp_is_unmet_over_demand() -> None:
    assert _kpis(_OUTAGE)["lpsp"] == pytest.approx(4 / 96, abs=1e-6)


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="#135: demand is counted as load served"
)
def test_lcoe_divides_by_load_served() -> None:
    kpis = _kpis(_OUTAGE)
    npc = _NPC - 365 * 4 * 0.30 * _PWF
    if kpis["npc"] != pytest.approx(npc, rel=1e-6):
        pytest.fail("NPC is wrong, so this says nothing about the LCOE denominator")
    assert kpis["lcoe"] == pytest.approx(npc / _PWF / (365 * 92), rel=1e-5)
