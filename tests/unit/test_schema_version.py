# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Tests that unknown or missing schema_version values are rejected."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from samba.scenario.models import Scenario


class TestSchemaVersionValidation:
    """Files must state a known version. In Python it is optional, but not unchecked."""

    def _dump_yaml(self, tmp_path: Path, data: dict) -> Path:  # type: ignore[type-arg]
        p = tmp_path / "scenario.yaml"
        p.write_text(yaml.dump(data), encoding="utf-8")
        return p

    def _minimal_raw(self) -> dict:  # type: ignore[type-arg]
        """Return the minimal valid raw dict (schema_version will be overridden)."""
        return {
            "schema_version": "1.0",
            "project": {
                "name": "sv-test",
                "lifetime_years": 20,
                "discount_rate_nominal": 0.05,
                "inflation_rate": 0.02,
            },
            "location": {
                "latitude": 37.77,
                "longitude": -122.42,
                "timezone": "America/Los_Angeles",
            },
            "weather": {"source": "csv", "csv_path": "dummy.csv"},
            "load": {"source": "generic_annual_total", "annual_kwh": 8760.0},
            "tariff": {"buy": {"type": "flat", "rate_per_kwh": 0.15}},
            "components": {
                "inverter": {"capex_per_kw": 200.0, "capacity_kw": 5.0},
                "grid": {"capacity_kw": 20.0},
            },
        }

    # ------------------------------------------------------------------
    # Known versions — must NOT raise
    # ------------------------------------------------------------------

    @pytest.mark.parametrize("version", ["1.0", "1.1", "2.0", "3.0", "4.0"])
    def test_known_version_accepted(self, version: str, tmp_path: Path) -> None:
        """Known schema versions load without error."""
        from samba.scenario import load_scenario

        raw = {**self._minimal_raw(), "schema_version": version}
        assert load_scenario(self._dump_yaml(tmp_path, raw)).schema_version == version

    # ------------------------------------------------------------------
    # Unknown or missing versions — must be rejected
    # ------------------------------------------------------------------

    @pytest.mark.parametrize("version", ["9.9", "0.0", None])
    def test_unknown_version_raises(self, version: object, tmp_path: Path) -> None:
        """The error names the field and lists the known versions."""
        from samba.scenario import ScenarioValidationError, load_scenario

        raw = {**self._minimal_raw(), "schema_version": version}
        with pytest.raises(ScenarioValidationError) as exc_info:
            load_scenario(self._dump_yaml(tmp_path, raw))
        assert str(exc_info.value) == (
            "schema_version: Input should be '1.0', '1.1', '2.0', '3.0' or '4.0'"
        )
        with pytest.raises(ValidationError, match="schema_version"):
            Scenario.model_validate(raw)

    @pytest.mark.parametrize("version", [1.0, 2])
    def test_unquoted_version_says_to_quote_it(self, version: object, tmp_path: Path) -> None:
        """An unquoted ``schema_version: 1.0`` is a number in YAML."""
        from samba.scenario import ScenarioValidationError, load_scenario

        raw = {**self._minimal_raw(), "schema_version": version}
        with pytest.raises(
            ScenarioValidationError, match="^schema_version: must be text.*in quotes: '1.0', "
        ):
            load_scenario(self._dump_yaml(tmp_path, raw))

    def test_missing_version_raises(self, tmp_path: Path) -> None:
        """Missing schema_version raises ScenarioValidationError."""
        from samba.scenario import ScenarioValidationError, load_scenario

        raw = self._minimal_raw()
        del raw["schema_version"]
        with pytest.raises(
            ScenarioValidationError, match="^schema_version: missing. Add it .*'1.0', .*'4.0'$"
        ):
            load_scenario(self._dump_yaml(tmp_path, raw))


# ---------------------------------------------------------------------------
# Golden scenario.yaml files must all stay valid
# ---------------------------------------------------------------------------

_GOLDENS_DIR = Path(__file__).parent.parent / "goldens"
_GOLDEN_YAML_FILES = sorted(_GOLDENS_DIR.glob("*/scenario.yaml"))


@pytest.mark.parametrize(
    "scenario_path",
    _GOLDEN_YAML_FILES,
    ids=[p.parent.name for p in _GOLDEN_YAML_FILES],
)
def test_golden_scenarios_are_valid(scenario_path: Path) -> None:
    """Every golden scenario passes validation."""
    from samba.scenario import load_scenario

    load_scenario(scenario_path)
