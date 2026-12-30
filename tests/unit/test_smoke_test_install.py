"""The release smoke test must reject a wrong tag and an implausible result."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "smoke_test_install.py"
_spec = importlib.util.spec_from_file_location("smoke_test_install", _SCRIPT)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)

_LOAD = 5256.0
_GOOD: dict[str, Any] = {
    "npc": 13949.0,
    "lcoe": 0.21,
    "total_load_served": 5256.0,
    "total_pv_generation": 4900.0,
    "total_grid_bought": 1600.0,
}


def test_scenario_is_valid() -> None:
    from samba.scenario.models import Scenario

    Scenario.model_validate(smoke.SCENARIO)


def test_matching_tag_is_accepted() -> None:
    assert smoke.tag_problem("v6.0.1", "6.0.1") is None


@pytest.mark.parametrize("tag", ["v6.0.0", "6.0.1", "v6.0.10", "v6.0.1rc1"])
def test_other_tag_is_rejected(tag: str) -> None:
    assert smoke.tag_problem(tag, "6.0.1")


def test_sane_kpis_are_accepted() -> None:
    assert smoke.kpi_problems(_GOOD, _LOAD) == []


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("npc", None),
        ("npc", float("nan")),
        ("npc", -1.0),
        ("lcoe", 0.0),
        ("total_load_served", 2000.0),
        ("total_grid_bought", 100.0),
    ],
)
def test_implausible_kpis_are_rejected(key: str, value: float | None) -> None:
    assert smoke.kpi_problems({**_GOOD, key: value}, _LOAD)


def test_missing_kpi_is_rejected() -> None:
    assert smoke.kpi_problems({}, _LOAD)
