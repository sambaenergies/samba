# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""``min_renewable_fraction`` in the optimiser means the same as the reported KPI."""

from __future__ import annotations

import importlib.util
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import samba
from samba.scenario.models import Scenario
from samba.solver import InfeasibleError
from samba.weather import stub_weather

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(importlib.util.find_spec("highspy") is None, reason="highspy not installed"),
]

_HOUR = np.arange(8760) % 24
_LOAD = np.full(8760, 2.0)
_PV = np.where((_HOUR >= 6) & (_HOUR < 18), 0.5, 0.0)  # 12 of 24 hours

# Warmer by day, so the heat pump's COP changes from hour to hour.
_WEATHER = replace(stub_weather(), tamb_c=np.where(_PV > 0, 15.0, 5.0))

_PV_CHEAP = {"capex_per_kw": 100.0}
_GRID = {"capacity_kw": 50.0}
_EXPORT = _GRID | {"export_allowed": True, "export_capacity_kw": 50.0}


def _run(
    components: dict[str, Any],
    tmp_path: Path,
    *,
    target: float,
    sell: float = 0.0,
    budget: float | None = None,
    **limits: float,
) -> samba.RunResult:
    load: dict[str, Any] = {"source": "hourly_csv", "csv_path": "unused.csv"}
    if "heat_pump" in components:
        # 2 kW all year of whatever the heat pump supplies: heating, cooling or both
        csv = tmp_path / "thermal.csv"
        np.savetxt(csv, np.full(8760, 2.0), header="kw_th", comments="")
        mode = components["heat_pump"]["mode"]
        load["thermal"] = {
            "source": "csv",
            "heating_csv_path": None if mode == "cooling_only" else str(csv),
            "cooling_csv_path": None if mode == "heating_only" else str(csv),
        }
    scenario = Scenario.model_validate(
        {
            "project": {
                "name": "limit",
                "year": 2023,
                "discount_rate_nominal": 0.05,
                "budget": budget,
            },
            "location": {"latitude": 37.8, "longitude": -122.4, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": load,
            "components": {"inverter": {"capex_per_kw": 0.0, "capacity_kw": 50.0}} | components,
            "tariff": {
                "buy": {"type": "flat", "rate_per_kwh": 0.01},
                "sell": {"type": "flat", "rate_per_kwh": sell},
            },
            "constraints": {"min_renewable_fraction": target} | limits,
        }
    )
    return samba.run(scenario, load_kw=_LOAD, pv_per_kwp=_PV, weather=_WEATHER, output_dir=None)


def test_target_is_met_exactly_with_every_kind_of_use(tmp_path: Path) -> None:
    # Nothing is gained by using less grid power than allowed, except for the last of
    # the cheap PV, so the target binds. The EV is the only storage.
    result = _run(
        {
            "grid": _EXPORT,
            "pv": _PV_CHEAP,
            "heat_pump": {
                "sizing": "fixed",
                "mode": "both",
                "heating_capacity_kw": 6.0,
                "cooling_capacity_kw": 6.0,
                "standby_power_kw": 0.1,
            },
            "ev": {
                "capacity_kwh": 60.0,
                "max_charge_kw": 7.0,
                "max_discharge_kw": 7.0,
                "v2g_enabled": True,
            },
        },
        tmp_path,
        target=0.6,
        max_lpsp=0.01,
    )
    assert result.kpis["renewable_fraction"] == pytest.approx(0.6, abs=1e-4)
    assert result.kpis["annual_ev_charge_kwh"] > 0.0
    assert result.kpis["annual_hp_elec_kwh"] > 0.0


@pytest.mark.parametrize("sell", [0.0, 0.05], ids=["dumping", "selling"])
def test_surplus_cannot_meet_the_target(sell: float, tmp_path: Path) -> None:
    # PV runs 12 of 24 hours, so without storage it covers at most half of the load.
    grid = _EXPORT if sell else _GRID
    with pytest.raises(InfeasibleError) as error:
        _run({"grid": grid, "pv": _PV_CHEAP}, tmp_path, target=0.6, sell=sell)
    message = str(error.value)
    assert "min_renewable_fraction = 0.6" in message
    assert "storage" in message and "lower the renewable target" in message
    assert "grid capacity if it is too small for the load (this does not help" in message


def test_diesel_cannot_meet_the_target(tmp_path: Path) -> None:
    diesel = {"capacity_kw": 5.0, "capex_per_kw": 0.0, "fuel_price_per_l": 1.0}
    with pytest.raises(InfeasibleError):
        _run({"diesel_generator": diesel, "pv": _PV_CHEAP}, tmp_path, target=0.6)


def test_diesel_is_held_to_its_share(tmp_path: Path) -> None:
    # After the inverter (96%) the PV gives 1.6 of the 2 kW used, half of the time: a
    # share of 0.4. The generator, on or off because it has no-load fuel, gives the rest.
    diesel = {"capacity_kw": 5.0, "capex_per_kw": 0.0, "fuel_price_per_l": 1.0}
    components = {"diesel_generator": diesel, "pv": _PV_CHEAP | {"capacity_kw": 3.2 / 0.96}}
    kpis = _run(components, tmp_path, target=0.399).kpis
    assert kpis["renewable_fraction"] == pytest.approx(0.4, abs=1e-3)
    assert kpis["total_dg_generation"] == pytest.approx(0.6 * 2.0 * 8760, rel=2e-3)
    with pytest.raises(InfeasibleError):
        _run(components, tmp_path, target=0.401)


def test_unmet_load_is_held_to_max_lpsp(tmp_path: Path) -> None:
    # Per kWh of load: PV 0.5, dropped 0.05, bought 0.45. Of the 0.95 served that is
    # a share of 1 - 0.45 / 0.95 = 0.526, the most that a max_lpsp of 0.05 can give.
    components = {"grid": _GRID, "pv": _PV_CHEAP}
    kpis = _run(components, tmp_path, target=0.525, max_lpsp=0.05).kpis
    assert kpis["renewable_fraction"] == pytest.approx(1 - 0.45 / 0.95, abs=1e-4)
    assert kpis["lpsp"] == pytest.approx(0.05, abs=1e-5)
    with pytest.raises(InfeasibleError):
        _run(components, tmp_path, target=0.53, max_lpsp=0.05)


@pytest.mark.parametrize("mode", ["heating_only", "cooling_only"])
def test_unmet_heating_and_cooling_are_held_to_their_limit(mode: str, tmp_path: Path) -> None:
    # The heat pump takes 1 kW day and night, so half of the 3 kWh used per hour is PV.
    # Dropping 10% of it at night gives 1 - 1.4 / 2.9 = 0.517, dropping all of it 0.6.
    heat_pump = {
        "sizing": "fixed",
        "mode": mode,
        "heating_capacity_kw": 6.0,
        "cooling_capacity_kw": 6.0,
        "cop_source": "fixed",
        "fixed_cop_heating": 2.0,
        "fixed_cop_cooling": 2.0,
    }
    components = {"grid": _GRID, "pv": _PV_CHEAP, "heat_pump": heat_pump}
    with pytest.raises(InfeasibleError):
        _run(components, tmp_path, target=0.51)
    kpis = _run(components, tmp_path, target=0.51, thermal_lpsp_max=0.1).kpis
    assert kpis["renewable_fraction"] >= 0.51 - 1e-4
    unmet = kpis[f"thermal_lpsp_{mode.removesuffix('_only')}"]
    assert 0.0 < unmet <= 0.1


def test_wasting_pv_in_the_ev_cannot_meet_the_target(tmp_path: Path) -> None:
    components = {
        "grid": _GRID,
        "pv": _PV_CHEAP,
        "ev": {
            "capacity_kwh": 5.0,
            "max_charge_kw": 7.0,
            "max_discharge_kw": 7.0,
            "v2g_enabled": True,
        },
    }
    with pytest.raises(InfeasibleError):
        _run(components, tmp_path, target=0.6)


@pytest.mark.parametrize("mode", ["heating_only", "both"])
def test_wasting_pv_in_the_tank_cannot_meet_the_target(mode: str, tmp_path: Path) -> None:
    # The tank gives nothing back, so all it can do is lose heat (or cold) made by day. As without
    # it, half of all use is PV; counting the losses as use would give more than 0.6.
    components = {
        "grid": _GRID,
        "pv": _PV_CHEAP,
        "heat_pump": {
            "sizing": "fixed",
            "mode": mode,
            "heating_capacity_kw": 20.0,
            "cooling_capacity_kw": 20.0,
        },
        "thermal_storage": {
            "sizing": "fixed",
            "capacity_kwh_th": 100.0,
            "include_cooling_storage": mode == "both",
            "cooling_capacity_kwh_th": 100.0,
            "discharge_power_max_kw_th": 1e-6,
            "loss_rate_per_hour": 0.1,
        },
    }
    with pytest.raises(InfeasibleError):
        _run(components, tmp_path, target=0.505)


def test_error_names_every_limit_that_is_set(tmp_path: Path) -> None:
    with pytest.raises(InfeasibleError) as error:
        _run({"grid": {"capacity_kw": 1.0}, "pv": _PV_CHEAP}, tmp_path, target=0.0, budget=10.0)
    message = str(error.value)
    assert "raise the grid capacity" in message
    assert "budget = 10" in message and "grid.capacity_kw = 1" in message
    assert "min_renewable_fraction" not in message
