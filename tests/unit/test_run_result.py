# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Unit tests for samba.run_result.reader.RunResult convenience accessors."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from samba.run_result.reader import RunResult, load_result
from samba.scenario.models import Scenario

_SCENARIO_RAW = {
    "project": {"name": "reader-test", "discount_rate_nominal": 0.08},
    "location": {"latitude": 37.0, "longitude": -122.0, "timezone": "America/Los_Angeles"},
    "weather": {"source": "csv", "csv_path": "d.csv"},
    "load": {"source": "hourly_csv", "csv_path": "d.csv"},
    "components": {
        "inverter": {"capex_per_kw": 200.0, "capacity_kw": 50.0},
        "grid": {"capacity_kw": 100.0},
    },
    "tariff": {"buy": {"type": "flat", "rate_per_kwh": 0.15}},
}


class TestRunResultScenario:
    """The lazy, typed ``RunResult.scenario`` property (audit L4)."""

    def test_returns_typed_scenario(self) -> None:
        rr = RunResult(run_dir=Path("."), scenario_raw=dict(_SCENARIO_RAW))
        scenario = rr.scenario
        assert isinstance(scenario, Scenario)
        assert scenario.project.name == "reader-test"

    def test_none_when_scenario_raw_missing(self) -> None:
        rr = RunResult(run_dir=Path("."), scenario_raw=None)
        assert rr.scenario is None

    def test_result_is_cached(self) -> None:
        rr = RunResult(run_dir=Path("."), scenario_raw=dict(_SCENARIO_RAW))
        assert rr.scenario is rr.scenario  # same object returned on repeat access


@pytest.mark.parametrize(
    ("section", "changes", "message"),
    [
        ("load", {"source": "generic_annual", "annual_kwh": 5000.0}, "annual_kwh is not used"),
        ("load", {"source": "generic", "peak_month": "August"}, "summer peak"),
        (
            "tariff",
            {
                "buy": {
                    "type": "tou",
                    "tou_schedule": [{"name": "night", "hours": [0], "rate_per_kwh": 0.1}],
                }
            },
            "has no rate",
        ),
        ("load", {"source": "generic", "csv_path": "load.csv"}, None),
    ],
    ids=["unused_field", "peak_month", "tariff_gap", "leftover_csv_path"],
)
def test_finished_run_with_a_scenario_that_is_now_rejected(
    tmp_path: Path, section: str, changes: dict[str, Any], message: str | None
) -> None:
    """The results and the raw scenario load; only the typed scenario may raise."""
    raw = {**_SCENARIO_RAW, section: changes}
    (tmp_path / "scenario.json").write_text(json.dumps(raw), encoding="utf-8")
    (tmp_path / "kpis.json").write_text('{"npc": 1.0}', encoding="utf-8")

    result = load_result(tmp_path)
    assert (result.scenario_raw, result.kpis) == (raw, {"npc": 1.0})
    if message is None:
        assert result.scenario is not None
    else:
        with pytest.raises(ValueError, match=message):
            _ = result.scenario
