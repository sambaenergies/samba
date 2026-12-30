# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""``min_renewable_fraction`` in the optimiser means the same as the reported KPI."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import samba
from samba.scenario.models import Scenario
from samba.solver import InfeasibleError

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(importlib.util.find_spec("highspy") is None, reason="highspy not installed"),
]

_HOUR = np.arange(8760) % 24
_LOAD = np.full(8760, 2.0)
_PV = np.where((_HOUR >= 6) & (_HOUR < 18), 0.5, 0.0)  # 12 of 24 hours

_PV_CHEAP = {"capex_per_kw": 100.0}
_GRID = {"capacity_kw": 50.0}
_EXPORT = _GRID | {"export_allowed": True, "export_capacity_kw": 50.0}


def _run(
    components: dict[str, Any],
    tmp_path: Path,
    *,
    target: float,
    max_lpsp: float = 0.0,
    sell: float = 0.0,
) -> samba.RunResult:
    load: dict[str, Any] = {"source": "hourly_csv", "csv_path": "unused.csv"}
    if "heat_pump" in components:
        heat_csv = tmp_path / "heat.csv"
        np.savetxt(heat_csv, np.full(8760, 2.0), header="kw_th", comments="")
        load["thermal"] = {"source": "csv", "heating_csv_path": str(heat_csv)}
    scenario = Scenario.model_validate(
        {
            "project": {"name": "limit", "year": 2023, "discount_rate_nominal": 0.05},
            "location": {"latitude": 37.8, "longitude": -122.4, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": load,
            "components": {"inverter": {"capex_per_kw": 0.0, "capacity_kw": 50.0}} | components,
            "tariff": {
                "buy": {"type": "flat", "rate_per_kwh": 0.01},
                "sell": {"type": "flat", "rate_per_kwh": sell},
            },
            "constraints": {"min_renewable_fraction": target, "max_lpsp": max_lpsp},
        }
    )
    return samba.run(scenario, load_kw=_LOAD, pv_per_kwp=_PV, output_dir=None)


def test_target_is_met_exactly_with_every_kind_of_use(tmp_path: Path) -> None:
    # Nothing is gained by using less grid power than allowed, except for the last of
    # the cheap PV, so the target binds. The EV is the only storage.
    result = _run(
        {
            "grid": _EXPORT,
            "pv": _PV_CHEAP,
            "heat_pump": {
                "sizing": "fixed",
                "mode": "heating_only",
                "heating_capacity_kw": 6.0,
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


def test_dropping_load_cannot_meet_the_target(tmp_path: Path) -> None:
    with pytest.raises(InfeasibleError, match="min_renewable_fraction"):
        _run({"grid": _GRID, "pv": _PV_CHEAP}, tmp_path, target=0.6, max_lpsp=0.05)


def test_other_infeasible_problems_do_not_blame_the_target(tmp_path: Path) -> None:
    with pytest.raises(InfeasibleError) as error:
        _run({"grid": {"capacity_kw": 1.0}}, tmp_path, target=0.0)
    assert "min_renewable_fraction" not in str(error.value)
