"""Unit tests for samba_cli - CLI adapter (Phase 7).

Tests use both subprocess-based invocation (end-to-end) and
:class:`typer.testing.CliRunner` (in-process) for faster unit coverage.

No solver is invoked in these tests — integration tests that actually call the
solver are marked ``@pytest.mark.integration`` and excluded from the default
test run.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import typer
import yaml
from typer.testing import CliRunner

from samba_cli.main import app

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

EXAMPLES_DIR: Path = Path(__file__).parent.parent.parent / "examples"
BASE_SCENARIO: Path = EXAMPLES_DIR / "base_scenario.yaml"

# Use ``sys.executable -m samba_cli`` so tests always use the active interpreter
# (works even if the ``samba`` entry-point is not on PATH after an editable install).
CLI_BASE = [sys.executable, "-m", "samba_cli"]

runner = CliRunner()

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run a CLI command via subprocess and return the result."""
    # PYTHONUTF8=1 forces UTF-8 I/O on Windows (avoids cp1252 UnicodeEncodeError
    # when Rich emits Unicode symbols like ✓/✗ to a piped stdout/stderr).
    # COLUMNS pins the Rich/Typer render width so help text renders at a stable
    # width across environments (headless CI terminals otherwise vary).
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "COLUMNS": "200",
        "LINES": "50",
    }
    return subprocess.run(
        [*CLI_BASE, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )


def _minimal_scenario_yaml() -> str:
    """Return a minimal but schema-valid scenario YAML string."""
    return textwrap.dedent("""\
        schema_version: "1.0"
        project:
          name: "CLI Test"
          discount_rate_nominal: 0.06
        location:
          latitude: 0.0
          longitude: 0.0
          timezone: "UTC"
        weather:
          source: "csv"
          csv_path: "weather.csv"
        load:
          source: "hourly_csv"
          csv_path: "load.csv"
        components:
          inverter:
            capex_per_kw: 200.0
          pv:
            capex_per_kw: 900.0
          battery:
            capex_per_kwh: 350.0
        tariff:
          buy:
            type: "flat"
            rate_per_kwh: 0.15
    """)


# ---------------------------------------------------------------------------
# Subprocess tests — help / meta
# ---------------------------------------------------------------------------


class TestHelp:
    """``samba --help`` and sub-command help flags."""

    def test_root_help_exit_0(self) -> None:
        proc = _cli("--help")
        assert proc.returncode == 0

    def test_root_help_mentions_commands(self) -> None:
        proc = _cli("--help")
        output = proc.stdout + proc.stderr
        assert "run" in output
        assert "validate" in output
        assert "info" in output

    def test_run_help_exit_0(self) -> None:
        proc = _cli("run", "--help")
        assert proc.returncode == 0

    def test_run_help_mentions_options(self) -> None:
        # Introspect the registered command rather than scraping rendered --help
        # text: Rich/Typer wraps option names at the terminal width, which made
        # this substring assertion flaky on headless CI runners (surfaced when CI
        # was re-enabled). Same intent — the `run` command exposes `--output-dir`
        # and `--solver` — without any rendering dependency.
        run_cmd = typer.main.get_command(app).commands["run"]
        option_names = {opt for param in run_cmd.params for opt in getattr(param, "opts", [])}
        assert "--output-dir" in option_names
        assert "--solver" in option_names

    def test_validate_help_exit_0(self) -> None:
        proc = _cli("validate", "--help")
        assert proc.returncode == 0

    def test_info_help_exit_0(self) -> None:
        proc = _cli("info", "--help")
        assert proc.returncode == 0


# ---------------------------------------------------------------------------
# Subprocess tests — validate command
# ---------------------------------------------------------------------------


class TestValidateSubprocess:
    """``samba validate`` via subprocess."""

    def test_validate_valid_scenario_exit_0(self) -> None:
        proc = _cli("validate", str(BASE_SCENARIO))
        assert proc.returncode == 0, proc.stderr

    def test_validate_nonexistent_file_exit_1(self) -> None:
        proc = _cli("validate", "/nonexistent/path.yaml")
        assert proc.returncode == 1

    def test_validate_nonexistent_prints_error(self) -> None:
        proc = _cli("validate", "/nonexistent/path.yaml")
        output = proc.stdout + proc.stderr
        # Should mention the missing path in some form
        assert "not found" in output.lower() or "error" in output.lower()

    def test_validate_invalid_yaml_exit_1(self, tmp_path: Path) -> None:
        bad_yaml = tmp_path / "bad.yaml"
        bad_yaml.write_text(
            "project:\n  name: Test\n  discount_rate_nominal: not_a_float\n",
            encoding="utf-8",
        )
        proc = _cli("validate", str(bad_yaml))
        assert proc.returncode == 1

    def test_validate_missing_required_field_exit_1(self, tmp_path: Path) -> None:
        # Missing 'location' field entirely
        bad_yaml = tmp_path / "incomplete.yaml"
        bad_yaml.write_text(
            textwrap.dedent("""\
                project:
                  name: "test"
                  discount_rate_nominal: 0.06
                weather:
                  source: "csv"
                  csv_path: "w.csv"
            """),
            encoding="utf-8",
        )
        proc = _cli("validate", str(bad_yaml))
        assert proc.returncode == 1

    def test_validate_success_prints_valid(self) -> None:
        proc = _cli("validate", str(BASE_SCENARIO))
        output = proc.stdout + proc.stderr
        assert "valid" in output.lower()


# ---------------------------------------------------------------------------
# Subprocess tests — info command
# ---------------------------------------------------------------------------


class TestInfoSubprocess:
    """``samba info`` via subprocess."""

    def test_info_exit_0(self) -> None:
        proc = _cli("info")
        assert proc.returncode == 0

    def test_info_prints_version(self) -> None:
        from samba._version import __version__

        proc = _cli("info")
        output = proc.stdout + proc.stderr
        assert __version__ in output

    def test_info_prints_python_version(self) -> None:
        proc = _cli("info")
        output = proc.stdout + proc.stderr
        python_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
        assert python_ver in output

    def test_info_mentions_solver(self) -> None:
        proc = _cli("info")
        output = proc.stdout + proc.stderr
        # Should mention at least one solver
        assert "highs" in output.lower() or "cbc" in output.lower()


# ---------------------------------------------------------------------------
# Subprocess tests — run command (error paths only; no solver)
# ---------------------------------------------------------------------------


class TestRunSubprocess:
    """``samba run`` error-path tests that do not invoke the solver."""

    def test_run_nonexistent_scenario_exit_1(self) -> None:
        proc = _cli("run", "/nonexistent/scenario.yaml")
        assert proc.returncode == 1

    def test_run_nonexistent_prints_error(self) -> None:
        proc = _cli("run", "/nonexistent/scenario.yaml")
        output = proc.stdout + proc.stderr
        assert "not found" in output.lower() or "error" in output.lower()

    def test_run_invalid_yaml_exit_1(self, tmp_path: Path) -> None:
        bad_yaml = tmp_path / "bad.yaml"
        bad_yaml.write_text(
            "project:\n  name: Test\n  discount_rate_nominal: not_a_float\n",
            encoding="utf-8",
        )
        proc = _cli("run", str(bad_yaml))
        assert proc.returncode == 1


# ---------------------------------------------------------------------------
# CliRunner unit tests — info command
# ---------------------------------------------------------------------------


class TestInfoCliRunner:
    """In-process CliRunner tests for ``info``."""

    def test_info_exit_code_0(self) -> None:
        result = runner.invoke(app, ["info"])
        assert result.exit_code == 0, result.output

    def test_info_output_contains_version(self) -> None:
        from samba._version import __version__

        result = runner.invoke(app, ["info"])
        assert __version__ in result.output

    def test_info_output_contains_samba_location(self) -> None:
        result = runner.invoke(app, ["info"])
        # Should contain a path to the samba package
        assert "samba" in result.output.lower()


# ---------------------------------------------------------------------------
# CliRunner unit tests — validate command
# ---------------------------------------------------------------------------


class TestValidateCliRunner:
    """In-process CliRunner tests for ``validate``."""

    def test_validate_valid_scenario_exit_0(self) -> None:
        result = runner.invoke(app, ["validate", str(BASE_SCENARIO)])
        assert result.exit_code == 0, result.output

    def test_validate_valid_scenario_output(self) -> None:
        result = runner.invoke(app, ["validate", str(BASE_SCENARIO)])
        assert "valid" in result.output.lower()

    def test_validate_nonexistent_exit_1(self) -> None:
        result = runner.invoke(app, ["validate", "/nonexistent/path.yaml"])
        assert result.exit_code == 1

    def test_validate_invalid_schema_exit_1(self, tmp_path: Path) -> None:
        bad_yaml = tmp_path / "bad.yaml"
        bad_yaml.write_text(
            "project:\n  name: Test\n  discount_rate_nominal: not_a_float\n",
            encoding="utf-8",
        )
        result = runner.invoke(app, ["validate", str(bad_yaml)])
        assert result.exit_code == 1

    def test_validate_good_temp_yaml_exit_0(self, tmp_path: Path) -> None:
        good_yaml = tmp_path / "good.yaml"
        good_yaml.write_text(_minimal_scenario_yaml(), encoding="utf-8")
        (tmp_path / "weather.csv").touch()
        (tmp_path / "load.csv").touch()
        result = runner.invoke(app, ["validate", str(good_yaml)])
        assert result.exit_code == 0, result.output

    def test_tariff_gaps_name_the_field(self, tmp_path: Path) -> None:
        data = yaml.safe_load(_minimal_scenario_yaml())
        period = {"name": "p", "hours": [0], "rate_per_kwh": 0.2}
        gap = {"type": "tou", "tou_schedule": [period]}
        season = {"months": [1], "rate": 0.05}
        data["components"]["grid"] = {"capacity_kw": 10.0}
        path = tmp_path / "scenario.yaml"

        def errors() -> str:
            path.write_text(yaml.dump(data), encoding="utf-8")
            result = runner.invoke(app, ["validate", str(path)])
            assert result.exit_code == 1
            return result.output

        data["tariff"] = {"buy": gap, "sell": gap}
        output = errors()
        assert "tariff.buy: " in output
        assert "tariff.sell: " in output
        data["tariff"] = {"buy": {"type": "flat", "rate_per_kwh": 0.2}}
        gas = {"rate_type": "seasonal", "seasonal_schedule": [season]}
        data["components"]["gas_supply"] = {"tariff": gas}
        assert "components.gas_supply.tariff: " in errors()

    def _missing(self, tmp_path: Path, **overrides: Any) -> list[str]:
        """Return the fields whose files ``samba validate`` reports as missing."""
        data = yaml.safe_load(_minimal_scenario_yaml())
        for key, value in overrides.items():
            data[key] = {**data[key], **value}
        path = tmp_path / "scenario.yaml"
        path.write_text(yaml.dump(data), encoding="utf-8")
        result = runner.invoke(app, ["validate", str(path)])
        fields = re.findall(r"\* ([\w.]+): file not found", result.output)
        assert result.exit_code == (1 if fields else 0), result.output
        return fields

    def test_validate_reports_every_missing_data_file(self, tmp_path: Path) -> None:
        assert self._missing(tmp_path) == ["load.csv_path", "weather.csv_path"]
        (tmp_path / "load.csv").touch()
        assert self._missing(tmp_path) == ["weather.csv_path"]

    def test_validate_checks_thermal_and_ev_files(self, tmp_path: Path) -> None:
        ev = {
            "capacity_kwh": 40.0,
            "max_charge_kw": 7.0,
            "presence_source": "csv",
            "presence_csv_path": "ev.csv",
        }
        heat_pump = {"cop_source": "dataset", "cop_dataset_path": "cop.csv", "capex": 1.0}
        fields = self._missing(
            tmp_path,
            load={
                "thermal": {
                    "source": "csv",
                    "heating_csv_path": "heat.csv",
                    "cooling_csv_path": "cool.csv",
                }
            },
            # No PV: the heat pump alone needs the weather file
            components={"pv": None, "grid": {"capacity_kw": 9.0}, "ev": ev, "heat_pump": heat_pump},
        )
        assert fields == [
            "load.csv_path",
            "weather.csv_path",
            "load.thermal.heating_csv_path",
            "load.thermal.cooling_csv_path",
            "components.heat_pump.cop_dataset_path",
            "components.ev.presence_csv_path",
        ]

    @pytest.mark.parametrize(
        ("components", "load", "needed"),
        [
            ({"wind_turbine": {"turbine_model": "generic_100kw", "capex_per_unit": 1.0}}, {}, True),
            ({}, {"thermal": {"source": "degree_day", "building_ua_kw_per_k": 0.5}}, True),
            ({}, {"thermal": {"source": "csv", "heating_csv_path": "load.csv"}}, False),
        ],
        ids=["wind", "degree_day", "thermal_csv"],
    )
    def test_validate_checks_the_weather_file_for_wind_and_degree_days(
        self, tmp_path: Path, components: dict[str, Any], load: dict[str, Any], needed: bool
    ) -> None:
        (tmp_path / "load.csv").touch()
        grid_only = {"pv": None, "grid": {"capacity_kw": 9.0}}
        missing = self._missing(tmp_path, components={**grid_only, **components}, load=load)
        assert missing == (["weather.csv_path"] if needed else [])

    def test_validate_ignores_files_of_sources_that_are_not_used(self, tmp_path: Path) -> None:
        """Each path below is left over from a source that is no longer selected."""
        ev = {"capacity_kwh": 40.0, "max_charge_kw": 7.0, "presence_csv_path": "ev.csv"}
        heat_pump = {
            "mode": "heating_only",
            "cop_source": "fixed",
            "fixed_cop_heating": 3.0,
            "cop_dataset_path": "cop.csv",
            "capex": 1.0,
        }
        thermal = {
            "source": "degree_day",
            "building_ua_kw_per_k": 0.5,
            "heating_csv_path": "heat.csv",
            "cooling_csv_path": "cool.csv",
        }
        assert (
            self._missing(
                tmp_path,
                weather={"source": "nsrdb"},
                load={"source": "generic", "thermal": thermal},
                components={"ev": ev, "heat_pump": heat_pump},
            )
            == []
        )

    def test_validate_looks_for_the_ev_file_next_to_the_scenario(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "load.csv").touch()
        (tmp_path / "cwd").mkdir()
        (tmp_path / "cwd" / "ev.csv").touch()
        monkeypatch.chdir(tmp_path / "cwd")
        ev = {
            "capacity_kwh": 40.0,
            "max_charge_kw": 7.0,
            "presence_source": "csv",
            "presence_csv_path": "ev.csv",
        }
        components = {"pv": None, "grid": {"capacity_kw": 9.0}, "ev": ev}
        field = "components.ev.presence_csv_path"
        assert self._missing(tmp_path, components=components) == [field]
        (tmp_path / "ev.csv").touch()
        assert self._missing(tmp_path, components=components) == []

    def test_validate_ignores_a_weather_file_the_run_does_not_read(self, tmp_path: Path) -> None:
        """Without PV, wind or thermal parts the weather file is never opened."""
        (tmp_path / "load.csv").touch()
        off = {"enabled": False, "capex_per_kw": 900.0}
        assert self._missing(tmp_path, components={"pv": off}) == []


# ---------------------------------------------------------------------------
# CliRunner unit tests — run command (error paths)
# ---------------------------------------------------------------------------


class TestRunCliRunner:
    """In-process CliRunner tests for ``run`` (error paths, no solver)."""

    def test_run_nonexistent_file_exit_1(self) -> None:
        result = runner.invoke(app, ["run", "/nonexistent/scenario.yaml"])
        assert result.exit_code == 1

    def test_run_invalid_yaml_exit_1(self, tmp_path: Path) -> None:
        bad_yaml = tmp_path / "bad.yaml"
        bad_yaml.write_text(
            "project:\n  name: Test\n  discount_rate_nominal: not_a_float\n",
            encoding="utf-8",
        )
        result = runner.invoke(app, ["run", str(bad_yaml)])
        assert result.exit_code == 1


# ---------------------------------------------------------------------------
# CliRunner unit tests — formatting helpers
# ---------------------------------------------------------------------------


class TestTimeLimitOption:
    """``--time-limit`` must reach the solver configuration."""

    @pytest.mark.parametrize(
        ("command", "target"),
        [
            (["run"], "samba.run"),
            (["pareto"], "samba.pareto.run_pareto_sweep"),
            (["pareto", "--method", "epsilon"], "samba.pareto.run_pareto_sweep_epsilon"),
        ],
    )
    @pytest.mark.parametrize("args", [[], ["--time-limit", "7"]])
    def test_reaches_solver_config(
        self,
        command: list[str],
        target: str,
        args: list[str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from samba.solver.runner import SolverConfig, SolverTimeLimitError

        configs: list[SolverConfig] = []

        def fake(*_args: object, config: SolverConfig, **_kwargs: object) -> None:
            configs.append(config)
            raise SolverTimeLimitError("stop here")

        monkeypatch.setattr(target, fake)
        runner.invoke(app, [*command, str(BASE_SCENARIO), "-o", str(tmp_path), *args])

        expected = 7 if args else SolverConfig().time_limit_s
        assert [c.time_limit_s for c in configs] == [expected]
        assert configs[0].milp_time_limit_s is None


class TestFormatting:
    """Unit tests for samba_cli.formatting helpers."""

    def test_format_currency_usd(self) -> None:
        from samba_cli.formatting import format_currency

        assert format_currency(125432.0) == "$125,432"

    def test_format_currency_custom_symbol(self) -> None:
        from samba_cli.formatting import format_currency

        assert format_currency(1200.0, symbol="€") == "€1,200"

    def test_format_currency_zero(self) -> None:
        from samba_cli.formatting import format_currency

        assert format_currency(0.0) == "$0"

    def test_format_currency_nan(self) -> None:
        from samba_cli.formatting import format_currency

        assert format_currency(float("nan")) == "$?"

    def test_print_error_does_not_raise(self, capsys: pytest.CaptureFixture[str]) -> None:
        from samba_cli.formatting import print_error

        # Should not raise; output goes to console (captured by capsys)
        print_error("Test Title", "Test detail message")

    @pytest.mark.parametrize("warning", [None, "The solver reached its time limit."])
    def test_print_success_shows_the_warning(
        self, warning: str | None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from samba.run_result.reader import RunResult
        from samba_cli.formatting import print_success

        print_success(RunResult(run_dir=Path("run"), metadata={"warning": warning}), Path("run"))
        assert ("reached its time limit" in capsys.readouterr().out) is (warning is not None)

    @staticmethod
    def _base_scenario_with(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **changes: dict[str, Any]
    ) -> str:
        """Write the base example with changed components or project; its data files stay put."""
        data = yaml.safe_load(BASE_SCENARIO.read_text(encoding="utf-8"))
        data["project"].update(changes.pop("project"))
        data["components"].update(changes)
        path = tmp_path / "scenario.yaml"
        path.write_text(yaml.dump(data), encoding="utf-8")
        ones = np.ones(8760)
        monkeypatch.setattr(
            "samba_cli.handlers._resolve_arrays_or_exit", lambda *_a: (ones, ones, None, None)
        )
        return str(path)

    @pytest.mark.parametrize("command", ["run", "pareto"])
    def test_incentive_above_the_cost_is_a_scenario_error(
        self, command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = self._base_scenario_with(
            tmp_path,
            monkeypatch,
            project={"re_incentive_rate": 0.5, "lifetime_years": 5},
            pv={"capex_per_kw": 1000.0, "lifetime_years": 40},
        )
        result = runner.invoke(app, [command, path, "-o", str(tmp_path / "out")])
        assert result.exit_code == 1, result.output
        assert result.output.count("Scenario validation error") == 1
        assert "re_incentive_rate" in result.output
        assert "Traceback" not in result.output

    @pytest.mark.parametrize("method", ["weighted_sum", "epsilon"])
    def test_pareto_checks_the_budget_once(
        self, method: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = self._base_scenario_with(
            tmp_path,
            monkeypatch,
            project={"budget": 100.0},
            pv={"capex_per_kw": 1000.0, "capacity_kw": 3.0},
        )
        monkeypatch.setattr("samba.run", lambda *_a, **_k: pytest.fail("a point was run"))
        args = ["pareto", path, "-o", str(tmp_path / "out"), "-n", "3", "-m", method]
        result = runner.invoke(app, args)
        assert result.exit_code == 2, result.output
        assert result.output.count("project.budget = 100 does not cover") == 1
        assert "Traceback" not in result.output

    @pytest.mark.parametrize("out_of_time", [True, False])
    def test_pareto_marks_points_that_ran_out_of_time(
        self, out_of_time: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The table, CSV and JSON mark the point, and the log warning names it."""
        import json

        import pandas as pd

        from samba.pareto import sweep
        from samba.run_result.reader import RunResult

        def fake_run(scenario: Any, **_kwargs: object) -> RunResult:
            late = out_of_time and scenario.objective.emissions_weight > 0
            metadata = {
                "status": "time_limit" if late else "optimal",
                "warning": "ran out" if late else None,
                "optimality_gap": 0.034 if late else 0.012,
            }
            return RunResult(run_dir=tmp_path, metadata=metadata, kpis={"npc": 1.0})

        warned: list[str] = []
        monkeypatch.setattr("samba.run", fake_run)
        monkeypatch.setattr("samba.pareto.default_alpha_range", lambda _n: [0.0, 0.5])
        monkeypatch.setattr(sweep.log, "warning", lambda msg, *args: warned.append(msg % args))
        for method, point in [("weighted_sum", "alpha=0.5"), ("epsilon", "epsilon_min_emissions")]:
            warned.clear()
            out = tmp_path / method
            args = ["pareto", str(BASE_SCENARIO), "-o", str(out), "-n", "2", "-m", method]
            result = runner.invoke(app, args)

            assert result.exit_code == 0, result.output
            assert ("gap 3.4%" in result.output) is out_of_time
            assert "gap 1.2%" not in result.output
            assert warned == ([f"Pareto point {point}: ran out"] if out_of_time else [])
            rows = pd.read_csv(out / "pareto_front.csv")
            points = json.loads((out / "pareto_front.json").read_text())
            assert list(rows["time_limit_reached"]) == [False, out_of_time]
            assert [p["time_limit_reached"] for p in points] == [False, out_of_time]
            assert [p["optimality_gap"] for p in points] == list(rows["optimality_gap"])

    @pytest.mark.parametrize(
        ("method", "fails", "message"),
        [
            ("weighted_sum", 0.0, "1 of 4 points failed"),
            ("weighted_sum", None, None),
            (
                "epsilon",
                0.0,
                "1 of 2 points failed or had no usable design. "
                "2 of 4 points were not run: the sweep needs both end points.",
            ),
            # equal end points: nothing in between to run
            ("epsilon", None, "2 of 4 points were not run: the cheapest design found already has"),
        ],
    )
    def test_pareto_says_how_many_points_are_missing(
        self,
        method: str,
        fails: float | None,
        message: str | None,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from samba.run_result.reader import RunResult
        from samba.solver.runner import SolverTimeLimitError

        def fake_run(scenario: Any, **_kwargs: object) -> RunResult:
            if scenario.objective.emissions_weight == fails:
                raise SolverTimeLimitError("no usable design")
            metadata = {"status": "optimal", "warning": None, "optimality_gap": None}
            return RunResult(run_dir=tmp_path, metadata=metadata, kpis={"npc": 1.0})

        monkeypatch.setattr("samba.run", fake_run)
        args = ["pareto", str(BASE_SCENARIO), "-o", str(tmp_path), "-n", "4", "-m", method]
        result = runner.invoke(app, args)

        assert result.exit_code == 0, result.output
        summary = " ".join(result.output.split())
        if message is None:
            assert "failed" not in summary and "not run" not in summary
        else:
            assert message in summary
            assert ("failed" in summary) is (fails is not None)

    def test_print_validation_errors_does_not_raise(self) -> None:
        from samba_cli.formatting import print_validation_errors

        print_validation_errors(["field.name: some error", "field.other: another"])
