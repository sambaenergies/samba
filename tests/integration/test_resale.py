# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""A site never buys grid power and sells it in the same hour."""

from __future__ import annotations

import importlib.util
from typing import Any

import numpy as np
import pytest

import samba
from samba.scenario.models import Scenario
from samba.solver import runner
from samba.weather import stub_weather

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(importlib.util.find_spec("highspy") is None, reason="highspy not installed"),
]

_HOUR = np.arange(8760) % 24
_LOAD = np.where(_HOUR >= 17, 4.0, 2.0)
_PV = np.clip(np.sin((_HOUR - 6) / 12 * np.pi), 0.0, None)
_NIGHT = _HOUR < 6

_GRID = {
    "capacity_kw": 30.0,
    "export_allowed": True,
    "export_capacity_kw": 10.0,
    "emission_factor_kg_per_kwh": 0.4,
}
_FIXED_PV = {"capacity_kw": 8.0, "capex_per_kw": 0.0}
_SIZED = {"pv": {"capex_per_kw": 1500.0}, "battery": {"capex_per_kwh": 200.0}}
_V2G = {"capacity_kwh": 60.0, "max_charge_kw": 7.0, "max_discharge_kw": 7.0, "v2g_enabled": True}
_DIESEL = {"capacity_kw": 4.0, "capex_per_kw": 0.0, "fuel_price_per_l": 0.5}


def _flat(rate: float) -> dict[str, Any]:
    return {"type": "flat", "rate_per_kwh": rate}


_CHEAP_NIGHTS = {
    "type": "tou",
    "tou_schedule": [
        {"name": "night", "hours": list(range(6)), "rate_per_kwh": 0.10},
        {"name": "day", "hours": list(range(6, 24)), "rate_per_kwh": 0.30},
    ],
}
_TIERED = {
    "type": "tiered",
    "tiers": [
        {"limit_kwh": 5000.0, "rate_per_kwh": 0.10},
        {"limit_kwh": None, "rate_per_kwh": 0.40},
    ],
}


def _run(
    components: dict[str, Any], buy: dict[str, Any], sell: float, **sections: Any
) -> samba.RunResult:
    tariff = {"buy": buy, "sell": _flat(sell)} | sections.pop("tariff", {})
    scenario = Scenario.model_validate(
        {
            "project": {"name": "resale", "year": 2023, "discount_rate_nominal": 0.05},
            "location": {"latitude": 37.8, "longitude": -122.4, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": {"source": "hourly_csv", "csv_path": "unused.csv"},
            "components": {"grid": _GRID, "inverter": {"capacity_kw": 50.0, "capex_per_kw": 0.0}}
            | components,
            "tariff": tariff,
        }
        | sections
    )
    return samba.run(scenario, load_kw=_LOAD, pv_per_kwp=_PV, weather=stub_weather())


def _flows(result: samba.RunResult) -> tuple[np.ndarray, np.ndarray]:
    return result.dispatch["grid_buy"].to_numpy(), result.dispatch["grid_sell"].to_numpy()


@pytest.mark.parametrize(
    ("components", "buy", "sell", "sections"),
    [
        pytest.param(_SIZED, _flat(0.20), 0.30, {}, id="sells for more in every hour"),
        pytest.param(_SIZED, _flat(0.20), 0.20, {}, id="sells at the buying price"),
        pytest.param({"ev": _V2G, "pv": _FIXED_PV}, _CHEAP_NIGHTS, 0.20, {}, id="V2G"),
        pytest.param({"pv": _FIXED_PV}, _TIERED, 0.20, {}, id="only the first tier is cheaper"),
        pytest.param({"diesel_generator": _DIESEL}, _CHEAP_NIGHTS, 0.20, {}, id="diesel"),
        pytest.param(
            {"pv": _FIXED_PV}, _CHEAP_NIGHTS, 0.20, {"tariff": {"nem": {}}}, id="net metering"
        ),
        pytest.param(
            _SIZED, _flat(0.20), 0.30, {"constraints": {"min_renewable_fraction": 0.9}},
            id="tight renewable target",
        ),
        pytest.param(
            _SIZED, _flat(0.20), 0.30, {"constraints": {"max_total_emissions_kg": 500.0}},
            id="tight emissions limit",
        ),
    ],
)  # fmt: skip
def test_no_hour_both_buys_and_sells(
    components: dict[str, Any], buy: dict[str, Any], sell: float, sections: dict[str, Any]
) -> None:
    result = _run(components, buy, sell, **sections)
    bought, sold = _flows(result)
    assert np.minimum(bought, sold).max() < 1e-4
    limits = sections.get("constraints", {})
    assert result.kpis["renewable_fraction"] >= limits.get("min_renewable_fraction", 0.0) - 1e-5
    assert result.kpis["total_emissions_kg"] <= limits.get("max_total_emissions_kg", np.inf) + 0.01


def test_one_meter_sees_the_difference_between_load_and_pv() -> None:
    bought, sold = _flows(_run({"pv": _FIXED_PV}, _flat(0.20), 0.30))
    surplus = 8.0 * 0.96 * _PV - _LOAD  # after the inverter
    np.testing.assert_allclose(sold, np.maximum(surplus, 0.0), atol=1e-4)
    np.testing.assert_allclose(bought, np.maximum(-surplus, 0.0), atol=1e-4)


def test_cheap_energy_can_still_be_stored_and_sold_later() -> None:
    # Short trips and a fast charger leave energy to sell after the evening load.
    ev = _V2G | {"max_charge_kw": 11.0, "max_discharge_kw": 11.0, "soc_departure": 0.4}
    result = _run({"ev": ev}, _CHEAP_NIGHTS, 0.25)
    bought, sold = _flows(result)
    assert sold[~_NIGHT].sum() > 3000.0
    assert bought[_NIGHT].sum() > _LOAD[_NIGHT].sum() + 3000.0


@pytest.mark.parametrize(
    ("buy", "sell", "solves"),
    [
        pytest.param(_flat(0.20), 0.10, 1, id="never pays"),
        pytest.param(_flat(0.20), 0.30, 2, id="pays"),
    ],
)
def test_second_solve_only_when_power_was_resold(
    buy: dict[str, Any], sell: float, solves: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    once = runner._run
    monkeypatch.setattr(runner, "_run", lambda *args: calls.append(1) or once(*args))
    _run({"pv": _FIXED_PV}, buy, sell)
    assert len(calls) == solves
