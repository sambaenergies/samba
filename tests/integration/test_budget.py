# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""``project.budget`` limits what all components cost to buy, sized and fixed."""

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
_PV = np.where((_HOUR >= 6) & (_HOUR < 18), 0.5, 0.0)
_NIGHT = _HOUR < 6

_GRID = {"capacity_kw": 50.0, "capex": 1_000.0}
_WIND = {"turbine_model": "generic_1kw", "count": 2, "capex_per_unit": 2_000.0}
_HEAT_PUMP = {
    "sizing": "fixed",
    "mode": "both",
    "heating_capacity_kw": 6.0,
    "cooling_capacity_kw": 6.0,
    "capex": 3_000.0,
}


def _run(components: dict[str, Any], budget: float | None, tmp_path: Path) -> samba.RunResult:
    csv = tmp_path / "thermal.csv"
    np.savetxt(csv, np.full(8760, 2.0), header="kw_th", comments="")
    load: dict[str, Any] = {"source": "hourly_csv", "csv_path": "unused.csv"}
    if "heat_pump" in components:
        load["thermal"] = {
            "source": "csv",
            "heating_csv_path": str(csv),
            "cooling_csv_path": str(csv),
        }
    hours = {"months": list(range(1, 13)), "weekday": True, "weekend": True}
    scenario = Scenario.model_validate(
        {
            "project": {
                "name": "budget",
                "year": 2023,
                "discount_rate_nominal": 0.05,
                "budget": budget,
            },
            "location": {"latitude": 37.8, "longitude": -122.4, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": load,
            "components": {"inverter": {"capex_per_kw": 100.0}} | components,
            "tariff": {
                "buy": {
                    "type": "tou",
                    "tou_schedule": [
                        hours | {"name": "night", "hours": list(range(6)), "rate_per_kwh": 0.05},
                        hours | {"name": "day", "hours": list(range(6, 24)), "rate_per_kwh": 0.60},
                    ],
                },
                "sell": {"type": "flat", "rate_per_kwh": 0.0},
            },
        }
    )
    return samba.run(
        scenario,
        load_kw=np.full(8760, 4.0),
        pv_per_kwp=_PV,
        wind_power_kw=np.where(_NIGHT, 0.5, 0.2),
        weather=stub_weather(),
        output_dir=None,
    )


def _purchases(result: samba.RunResult) -> dict[str, float]:
    parts = result.economics["investment"]
    return {name: cost for name, cost in parts.items() if cost > 0 and name != "total"}


@pytest.mark.parametrize(
    ("components", "sized"),
    [
        pytest.param({"wind_turbine": _WIND, "pv": {"capex_per_kw": 900.0}}, "pv", id="wind"),
        pytest.param(
            {
                "heat_pump": _HEAT_PUMP,
                "thermal_storage": {"capex_per_kwh_th": 40.0, "include_cooling_storage": True},
            },
            "thermal_storage",
            id="both-tanks",
        ),
    ],
)
def test_sized_components_get_what_the_fixed_ones_leave(
    components: dict[str, Any], sized: str, tmp_path: Path
) -> None:
    components = {"grid": _GRID} | components
    free = _purchases(_run(components, None, tmp_path))
    budget = sum(free.values()) - free[sized] / 2
    limited = _purchases(_run(components, budget, tmp_path))

    assert sum(limited.values()) == pytest.approx(budget, rel=1e-4)
    assert 0 < limited[sized] < free[sized]


def test_budget_with_nothing_to_size(tmp_path: Path) -> None:
    result = _run(
        {
            "grid": _GRID,
            "wind_turbine": _WIND,
            "inverter": {"capacity_kw": 5.0, "capex_per_kw": 100.0},
        },
        5_500.0,
        tmp_path,
    )
    assert sum(_purchases(result).values()) == 5_500.0


def test_fixed_components_above_the_budget_are_named(tmp_path: Path) -> None:
    with pytest.raises(InfeasibleError, match="does not cover.*grid 1,000, wind_turbine 4,000"):
        _run({"grid": _GRID, "wind_turbine": _WIND}, 4_999.0, tmp_path)
