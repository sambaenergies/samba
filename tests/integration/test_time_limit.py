# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""A solve that runs out of time gives a usable design with a warning, or an error."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(importlib.util.find_spec("highspy") is None, reason="highspy not installed"),
]

_LOAD = np.where(np.arange(8760) % 24 < 12, 2.0, 4.0)  # mean 3 kW


def _scenario(grid_kw: float = 10.0, max_lpsp: float = 0.0) -> Any:
    from samba.scenario.models import Scenario

    return Scenario.model_validate(
        {
            "project": {"name": "time limit", "year": 2023, "discount_rate_nominal": 0.08},
            "location": {"latitude": 37.8, "longitude": -122.4, "timezone": "UTC"},
            "weather": {"source": "csv", "csv_path": "unused.csv"},
            "load": {"source": "hourly_csv", "csv_path": "unused.csv"},
            "components": {
                "grid": {"capacity_kw": grid_kw},
                "inverter": {"capacity_kw": 1.0, "capex_per_kw": 0.0},
            },
            "tariff": {
                "buy": {"type": "flat", "rate_per_kwh": 0.40},
                "sell": {"type": "flat", "rate_per_kwh": 0.05},
            },
            "constraints": {"max_lpsp": max_lpsp},
        }
    )


def test_real_time_out_returns_a_design_and_its_gap(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Six generators to schedule for a week: easy to do, very slow to prove optimal.

    Leaving the load unserved is a valid first schedule, and the fixed cost of 1e6
    keeps every gap small, so the result does not depend on how fast the machine is.
    """
    import oemof.solph as solph

    from samba.run_result.writer import write_metadata
    from samba.solver import SolverConfig, solve

    n = 168
    rng = np.random.default_rng(0)
    system = solph.EnergySystem(
        timeindex=pd.date_range("2023-01-01", periods=n + 1, freq="h"), infer_last_interval=False
    )
    bus = solph.buses.Bus(label="bus")
    load = solph.Flow(fix=rng.uniform(20, 60, n), nominal_capacity=1)
    fixed_cost = solph.Flow(fix=[1.0] * n, nominal_capacity=1, variable_costs=1e6 / n)
    system.add(
        bus,
        solph.components.Sink(label="load", inputs={bus: load}),
        solph.components.Source(label="fixed", outputs={bus: fixed_cost}),
        solph.components.Source(label="unserved", outputs={bus: solph.Flow(variable_costs=10)}),
    )
    for i in range(6):
        on_off = solph.NonConvex(
            startup_costs=7 + 1.3 * i,
            minimum_uptime=4,
            minimum_downtime=3,
            activity_costs=1 + 0.31 * i,
        )
        output = solph.Flow(
            nominal_capacity=11 + 3.7 * i,
            minimum=0.5,
            variable_costs=0.3 - 0.013 * i,
            nonconvex=on_off,
        )
        system.add(solph.components.Source(label=f"generator_{i}", outputs={bus: output}))

    config = SolverConfig(time_limit_s=5, mip_gap=0.0)
    results = solve(system, _scenario(), config)
    write_metadata(tmp_path, _scenario(), config, 5.0, results)

    metadata = json.loads((tmp_path / "metadata.json").read_text())
    assert metadata["status"] == "time_limit"
    assert 0.0 < metadata["optimality_gap"] < 0.1
    assert "optimised cost (not NPC) could still fall" in metadata["warning"]
    assert "modelling error" not in caplog.text


@pytest.mark.parametrize(
    ("grid_kw", "max_lpsp", "error"),
    [
        pytest.param(10.0, 0.0, None, id="usable"),
        # 1 of 4 kW is missing in half the hours: 0.5 of 3 kW on average
        pytest.param(3.0, 0.05, "lpsp is 16.67%, above max_lpsp", id="too_much_unserved"),
        pytest.param(3.0, 0.20, None, id="allowed_unserved"),
    ],
)
def test_run_checks_the_design_found_in_time(
    grid_kw: float,
    max_lpsp: float,
    error: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The solve finishes; its outcome is then relabelled as a time-out."""
    import samba
    from samba.solver import runner

    solve = runner.solve

    def out_of_time(*args: Any) -> Any:
        results = solve(*args)
        results.solver.termination_condition = "maxTimeLimit"
        results.solver.gap = 0.03
        return results

    monkeypatch.setattr(runner, "solve", out_of_time)
    scenario = _scenario(grid_kw, max_lpsp)
    if error is None:
        result = samba.run(scenario, load_kw=_LOAD, output_dir=tmp_path)
        assert "3.0%" in result.metadata["warning"]
    else:
        with pytest.raises(runner.SolverTimeLimitError, match=error):
            samba.run(scenario, load_kw=_LOAD, output_dir=tmp_path)
        assert not list(tmp_path.iterdir())
