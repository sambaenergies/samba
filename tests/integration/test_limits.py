# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Limits on unserved demand, diesel and battery use hold, and mean what the KPIs report."""

from __future__ import annotations

import importlib.util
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
_DAY = (_HOUR >= 6) & (_HOUR < 18)
_LOAD = np.where(_DAY, 2.0, 3.0)
_PV = np.where(_DAY, 0.5, 0.0) * (1.0 - 0.3 * np.cos(np.arange(8760) / 8760 * 2 * np.pi))
_HEAT = np.where(_DAY, 1.0, 3.0)

_GRID = {"capacity_kw": 50.0}
_SIZED_PV = {"capex_per_kw": 500.0}
_FREE_PV = {"capex_per_kw": 0.0, "capacity_kw": 30.0}
_BATTERY = {"capex_per_kwh": 200.0}
_HEAT_PUMP = {"sizing": "fixed", "mode": "heating_only", "heating_capacity_kw": 6.0}


def _run(
    components: dict[str, Any], tmp_path: Path, *, sell: float = 0.0, **limits: float
) -> samba.RunResult:
    load: dict[str, Any] = {"source": "hourly_csv", "csv_path": "unused.csv"}
    if "heat_pump" in components:
        csv = tmp_path / "heat.csv"
        np.savetxt(csv, _HEAT, header="kw_th", comments="")
        load["thermal"] = {"source": "csv", "heating_csv_path": str(csv)}
    scenario = Scenario.model_validate(
        {
            "project": {"name": "limits", "year": 2023, "discount_rate_nominal": 0.05},
            "location": {"latitude": 37.8, "longitude": -122.4, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": load,
            "components": {"inverter": {"capex_per_kw": 0.0, "capacity_kw": 50.0}} | components,
            "tariff": {
                "buy": {"type": "flat", "rate_per_kwh": 0.30},
                "sell": {"type": "flat", "rate_per_kwh": sell},
            },
            "constraints": limits,
        }
    )
    return samba.run(scenario, load_kw=_LOAD, pv_per_kwp=_PV, weather=stub_weather())


def test_unserved_load_is_used_up_to_the_limit_to_save_money(tmp_path: Path) -> None:
    off_grid = {"pv": _SIZED_PV, "battery": _BATTERY}
    everything = _run(off_grid, tmp_path)
    some = _run(off_grid, tmp_path, max_lpsp=0.02)
    assert everything.kpis["lpsp"] == 0.0
    assert everything.kpis["unmet_load_hours"] == 0
    assert some.kpis["lpsp"] == pytest.approx(0.02, abs=1e-5)
    assert some.kpis["npc"] < 0.95 * everything.kpis["npc"]

    short = some.dispatch["unmet_load"].to_numpy() > 0.01 * _LOAD
    assert some.kpis["unmet_load_hours"] == short.sum() > 0


def test_the_unmet_load_source_cannot_feed_the_grid(tmp_path: Path) -> None:
    """PV fills the export limit by day. At night only that source could export."""
    grid = _GRID | {"export_allowed": True, "export_capacity_kw": 4.0}
    result = _run({"grid": grid, "pv": _FREE_PV}, tmp_path, sell=0.20, max_lpsp=0.90)
    unmet = result.dispatch["unmet_load"].to_numpy()
    np.testing.assert_allclose(unmet, np.where(_DAY, 0.0, _LOAD), atol=1e-6)
    assert result.dispatch["grid_sell"].to_numpy()[~_DAY].max() < 1e-6


def test_load_is_served_when_energy_is_free(tmp_path: Path) -> None:
    """All of the load may go unserved, but by day there is more PV than it needs."""
    result = _run({"grid": _GRID, "pv": _FREE_PV}, tmp_path, max_lpsp=1.0)
    unmet = result.dispatch["unmet_load"].to_numpy()
    np.testing.assert_allclose(unmet, np.where(_DAY, 0.0, _LOAD), atol=1e-6)
    assert result.kpis["longest_unmet_load_hours"] == 12


def test_unserved_heat_is_an_allowance_and_cannot_be_stored(tmp_path: Path) -> None:
    tank = {"sizing": "fixed", "capacity_kwh_th": 20.0, "capex_per_kwh_th": 0.0}
    components = {"grid": _GRID, "heat_pump": _HEAT_PUMP, "thermal_storage": tank}
    result = _run(components, tmp_path, thermal_lpsp_max=0.05)
    assert result.kpis["thermal_lpsp_heating"] == pytest.approx(0.05, abs=1e-5)
    assert np.all(result.dispatch["heat_unmet_kw"].to_numpy() <= _HEAT + 1e-6)


@pytest.mark.parametrize("no_load", [0.0, 0.08], ids=["slope only", "with no-load fuel"])
def test_diesel_limit_holds_the_reported_fuel(no_load: float, tmp_path: Path) -> None:
    diesel = {
        "capacity_kw": 3.0,
        "capex_per_kw": 0.0,
        "fuel_price_per_l": 0.1,
        "intercept_l_per_kw_hr": no_load,
    }
    components = {"grid": _GRID, "diesel_generator": diesel}
    assert _run(components, tmp_path).kpis["dg_fuel_consumption_liters"] > 2000.0
    limited = _run(components, tmp_path, max_annual_diesel_l=500.0).kpis
    assert 495.0 < limited["dg_fuel_consumption_liters"] <= 500.01


@pytest.mark.parametrize(
    "battery",
    [
        pytest.param(_BATTERY, id="sized"),
        pytest.param(_BATTERY | {"capacity_kwh": 20.0}, id="fixed"),
        pytest.param(_BATTERY | {"chemistry": "kibam"}, id="sized KiBaM"),
    ],
)
def test_battery_limit_holds_the_reported_cycles(battery: dict[str, Any], tmp_path: Path) -> None:
    components = {"grid": _GRID, "pv": _FREE_PV, "battery": battery}
    assert _run(components, tmp_path).kpis["annual_throughput_cycles"] > 120.0
    limited = _run(components, tmp_path, max_battery_cycles_yr=100.0).kpis
    assert limited["annual_throughput_cycles"] == pytest.approx(100.0, abs=0.01)
    assert limited["total_battery_discharge"] > 100.0


def test_demand_that_nothing_can_serve_is_named(tmp_path: Path) -> None:
    pump = _HEAT_PUMP | {"mode": "cooling_only", "cooling_capacity_kw": 6.0}
    with pytest.raises(InfeasibleError, match="if there is heating demand") as error:
        _run({"grid": _GRID, "heat_pump": pump}, tmp_path)
    assert "if there is cooling demand" not in str(error.value)


def test_heating_demand_without_a_heat_source_is_an_error(tmp_path: Path) -> None:
    pump = _HEAT_PUMP | {"enabled": False}
    with pytest.raises(ValueError, match="no component can heat"):
        _run({"grid": _GRID, "heat_pump": pump}, tmp_path)


_DIESEL_ONLY = {
    "diesel_generator": {"capacity_kw": 4.0, "capex_per_kw": 0.0, "fuel_price_per_l": 1.0}
}
_SMALL_BATTERY = {"pv": _FREE_PV, "battery": _BATTERY | {"capacity_kwh": 60.0}}
_SMALL_HEAT_PUMP = {"grid": _GRID, "heat_pump": _HEAT_PUMP | {"heating_capacity_kw": 2.0}}


@pytest.mark.parametrize(
    ("components", "limit", "value"),
    [
        pytest.param({"grid": {"capacity_kw": 2.5}}, "max_lpsp", 0.05, id="electricity"),
        pytest.param(_SMALL_HEAT_PUMP, "thermal_lpsp_max", 0.1, id="heat"),
        pytest.param(_DIESEL_ONLY, "max_annual_diesel_l", 100.0, id="diesel"),
        pytest.param(_SMALL_BATTERY, "max_battery_cycles_yr", 50.0, id="battery"),
    ],
)
def test_a_limit_that_cannot_be_met_is_an_error(
    components: dict[str, Any], limit: str, value: float, tmp_path: Path
) -> None:
    with pytest.raises(InfeasibleError, match=f"constraints.{limit} = {value:g}"):
        _run(components, tmp_path, **{limit: value})
