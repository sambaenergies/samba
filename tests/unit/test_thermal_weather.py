# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Heat pumps and degree-day loads always get real weather, or a clear error.

No test here solves or uses the network: NSRDB responses are stubbed.
"""

from __future__ import annotations

import io
import threading
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import yaml
from typer.testing import CliRunner

import samba
from samba.input_resolver import resolve_thermal_weather
from samba.pareto import run_pareto_sweep, run_pareto_sweep_epsilon
from samba.scenario.models import Scenario
from samba.weather import WeatherData, fetch, read_nsrdb_csv, stub_weather
from samba.weather.fetch import WeatherFetchError, nsrdb_cache_file
from samba_cli.main import app

_WEATHER_CSV = Path(__file__).parents[2] / "examples" / "content" / "weather_sf_2019.csv"
_CSV_TEXT = _WEATHER_CSV.read_text(encoding="utf-8")
_LOAD = np.ones(8760)
_DEGREE_DAY = {"source": "degree_day", "building_ua_kw_per_k": 0.5}
_HEAT_PUMP = {"mode": "heating_only", "capex": 4000.0}
_FIXED_COP = {**_HEAT_PUMP, "cop_source": "fixed", "fixed_cop_heating": 3.0}
_NSRDB = {"source": "nsrdb", "nsrdb_api_key": "k", "nsrdb_email": "e@example.com"}


class _Compiled(Exception):
    """Stops a run once its weather is known."""


def _scenario_dict(
    *,
    heat_pump: dict[str, Any] | None = None,
    thermal: dict[str, Any] | None = None,
    weather: dict[str, Any] | None = None,
) -> dict[str, Any]:
    load: dict[str, Any] = {"source": "generic_annual_total", "annual_kwh": 4000.0}
    if thermal is not None:
        load["thermal"] = thermal
    components: dict[str, Any] = {
        "inverter": {"capex_per_kw": 314.0},
        "grid": {"capacity_kw": 30.0},
    }
    if heat_pump is not None:
        components["heat_pump"] = heat_pump
    return {
        "schema_version": "1.1",
        "project": {
            "name": "t",
            "year": 2019,
            "lifetime_years": 20,
            "discount_rate_nominal": 0.06,
        },
        "location": {"latitude": 37.77, "longitude": -122.42, "timezone": "America/Los_Angeles"},
        "weather": weather or {"source": "csv", "csv_path": "weather.csv"},
        "load": load,
        "components": components,
        "tariff": {"buy": {"type": "flat", "rate_per_kwh": 0.15}},
    }


def _scenario(**kwargs: Any) -> Scenario:
    return Scenario.model_validate(_scenario_dict(**kwargs))


@pytest.fixture
def used(monkeypatch: pytest.MonkeyPatch) -> list[WeatherData]:
    """Collect the weather each run would compile with, and stop the run there."""
    seen: list[WeatherData] = []

    def _record(*args: Any) -> None:
        seen.extend(a for a in args if isinstance(a, WeatherData))
        raise _Compiled

    monkeypatch.setattr("samba._pipeline._compile_energy_system", _record)
    return seen


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    (tmp_path / "weather.csv").write_text(_CSV_TEXT, encoding="utf-8")
    return tmp_path


@pytest.fixture
def nsrdb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, str]]:
    """Answer NSRDB requests with the sample file; return the requests made."""
    requests: list[dict[str, str]] = []

    def _get(url: str, params: dict[str, str]) -> str:
        requests.append(params)
        return _CSV_TEXT

    monkeypatch.setattr(fetch, "_http_get", _get)
    monkeypatch.setenv("SAMBA_WEATHER_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv("NREL_API_KEY", raising=False)
    monkeypatch.delenv("NREL_API_EMAIL", raising=False)
    return requests


@pytest.fixture
def solve_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run service jobs in this process, where the stubs above apply."""
    from samba_service import worker

    monkeypatch.setattr(
        worker, "run_in_process", lambda request, _cancelled: worker._solve(request)
    )


def _assert_real(weather: WeatherData) -> None:
    np.testing.assert_array_equal(weather.tamb_c, read_nsrdb_csv(_WEATHER_CSV).tamb_c)


_THERMAL = pytest.mark.parametrize(
    "parts",
    [{"heat_pump": _HEAT_PUMP}, {"thermal": _DEGREE_DAY}],
    ids=["heat_pump", "degree_day"],
)


@_THERMAL
class TestEveryEntryPointReadsTheWeather:
    def test_scenario_file(
        self, parts: dict[str, Any], used: list[WeatherData], data_dir: Path
    ) -> None:
        path = data_dir / "scenario.yaml"
        path.write_text(yaml.dump(_scenario_dict(**parts)), encoding="utf-8")
        with pytest.raises(_Compiled):
            samba.run(path, load_kw=_LOAD)
        _assert_real(used[0])

    def test_scenario_object_without_scenario_dir(
        self,
        parts: dict[str, Any],
        used: list[WeatherData],
        data_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An absolute path is enough; a relative one starts from the working directory."""
        absolute = {"source": "csv", "csv_path": str(data_dir / "weather.csv")}
        with pytest.raises(_Compiled):
            samba.run(_scenario(**parts, weather=absolute), load_kw=_LOAD)
        monkeypatch.chdir(data_dir)
        with pytest.raises(_Compiled):
            samba.run(_scenario(**parts), load_kw=_LOAD)
        assert len(used) == 2
        for weather in used:
            _assert_real(weather)

    def test_nsrdb(
        self,
        parts: dict[str, Any],
        used: list[WeatherData],
        nsrdb: list[dict[str, str]],
        tmp_path: Path,
    ) -> None:
        with pytest.raises(_Compiled):
            samba.run(_scenario(**parts, weather=_NSRDB), load_kw=_LOAD, scenario_dir=tmp_path)
        _assert_real(used[0])
        assert len(nsrdb) == 1

    def test_pareto_sweeps(
        self, parts: dict[str, Any], used: list[WeatherData], data_dir: Path
    ) -> None:
        scenario = _scenario(**parts)
        run_pareto_sweep(scenario, _LOAD, [0.0, 1.0], scenario_dir=data_dir)
        assert len(used) == 2
        run_pareto_sweep_epsilon(scenario, _LOAD, 2, scenario_dir=data_dir)
        assert len(used) > 2
        for weather in used:
            _assert_real(weather)

    def test_pareto_sweep_stops_on_unreadable_weather(
        self, parts: dict[str, Any], used: list[WeatherData], tmp_path: Path
    ) -> None:
        """A failed solve only skips its point; missing weather would fail them all."""
        for sweep, arg in ((run_pareto_sweep, [0.0]), (run_pareto_sweep_epsilon, 2)):
            with pytest.raises(FileNotFoundError, match=r"weather\.csv_path"):
                sweep(_scenario(**parts), _LOAD, arg, scenario_dir=tmp_path)  # type: ignore[operator]
        assert used == []

    @pytest.mark.parametrize("command", ["run", "pareto"])
    def test_cli_reports_a_missing_file(
        self, parts: dict[str, Any], command: str, tmp_path: Path
    ) -> None:
        path = tmp_path / "scenario.yaml"
        path.write_text(yaml.dump(_scenario_dict(**parts)), encoding="utf-8")
        result = CliRunner().invoke(app, [command, str(path), "-o", str(tmp_path / "out")])
        assert result.exit_code == 3, result.output
        assert "weather.csv_path" in result.output

    def test_given_weather_is_used(
        self, parts: dict[str, Any], used: list[WeatherData], tmp_path: Path
    ) -> None:
        """Callers that pass arrays may have no weather file at all."""
        given = stub_weather()
        with pytest.raises(_Compiled):
            samba.run(_scenario(**parts), load_kw=_LOAD, scenario_dir=tmp_path, weather=given)
        run_pareto_sweep(_scenario(**parts), _LOAD, [0.0], scenario_dir=tmp_path, weather=given)
        assert [w is given for w in used] == [True, True]


@pytest.mark.parametrize(
    "parts",
    [
        {},
        {"heat_pump": _FIXED_COP},
        {"heat_pump": {**_HEAT_PUMP, "enabled": False}},
        {"thermal": {**_DEGREE_DAY, "enabled": False}},
        {"thermal": {"source": "csv", "heating_csv_path": "heat.csv"}},
    ],
    ids=["no_thermal", "fixed_cop", "heat_pump_off", "thermal_off", "thermal_csv"],
)
def test_weather_is_not_read_when_nothing_thermal_needs_it(
    parts: dict[str, Any], used: list[WeatherData], tmp_path: Path
) -> None:
    pv = np.zeros(8760)
    with pytest.raises(_Compiled):
        samba.run(_scenario(**parts), load_kw=_LOAD, pv_per_kwp=pv, scenario_dir=tmp_path)
    assert len(used) == 1


class TestSourcesAgree:
    def test_csv_and_nsrdb_give_the_same_hours(
        self, data_dir: Path, nsrdb: list[dict[str, str]]
    ) -> None:
        from_csv = resolve_thermal_weather(_scenario(heat_pump=_HEAT_PUMP), data_dir)
        from_api = resolve_thermal_weather(_scenario(heat_pump=_HEAT_PUMP, weather=_NSRDB), None)
        assert from_csv is not None and from_api is not None
        np.testing.assert_array_equal(from_csv.tamb_c, from_api.tamb_c)
        assert from_csv.timestamp.equals(from_api.timestamp)
        assert from_csv.tz_offset == from_api.tz_offset
        # Local standard time, hourly, no leap day: the hours of the load profile
        request = nsrdb[0]
        assert (request["utc"], request["interval"], request["leap_day"]) == (
            "false",
            "60",
            "false",
        )

    def test_leap_day_is_dropped_from_both(
        self, tmp_path: Path, nsrdb: list[dict[str, str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """1 March must be day 60 whichever source the leap year came from."""
        head, rows = _CSV_TEXT.split("Year,", 1)
        table = pd.read_csv(io.StringIO("Year," + rows))
        table["Year"] = 2020
        leap = table[(table["Month"] == 2) & (table["Day"] == 28)].assign(Day=29, Temperature=99.0)
        end = 59 * 24
        text = head + pd.concat([table[:end], leap, table[end:]]).to_csv(index=False)
        (tmp_path / "weather.csv").write_text(text, encoding="utf-8")
        monkeypatch.setattr(fetch, "_http_get", lambda url, params: text)
        for source in (None, _NSRDB):
            weather = resolve_thermal_weather(
                _scenario(thermal=_DEGREE_DAY, weather=source), tmp_path
            )
            assert weather is not None
            _assert_real(weather)


class TestUnreadableWeather:
    def test_run_stops(self, used: list[WeatherData], tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match=r"weather\.csv_path"):
            samba.run(_scenario(heat_pump=_HEAT_PUMP), load_kw=_LOAD, scenario_dir=tmp_path)
        assert used == []

    def test_service_job_fails(
        self,
        used: list[WeatherData],
        solve_here: None,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from samba_service.config import config
        from samba_service.jobs import JobStatus, _run_job, store

        monkeypatch.setattr(config, "data_dir", tmp_path)
        monkeypatch.setattr(config, "run_base_dir", tmp_path / "runs")
        store.create("unreadable-weather")
        try:
            scenario = _scenario_dict(heat_pump=_HEAT_PUMP)
            _run_job("unreadable-weather", scenario, None, threading.Event())
            job = store.get("unreadable-weather")
        finally:
            store.remove("unreadable-weather")
        assert job is not None
        assert job.status == JobStatus.FAILED
        assert "weather.csv_path" in str(job.error)
        assert used == []

    @pytest.mark.parametrize("command", ["run", "pareto"])
    def test_cli_reports_a_failed_download(
        self, command: str, nsrdb: list[dict[str, str]], tmp_path: Path
    ) -> None:
        scenario = _scenario_dict(heat_pump=_HEAT_PUMP, weather={"source": "nsrdb"})
        path = tmp_path / "scenario.yaml"
        path.write_text(yaml.dump(scenario), encoding="utf-8")
        result = CliRunner().invoke(app, [command, str(path), "-o", str(tmp_path / "out")])
        assert result.exit_code == 3, result.output
        assert "weather.source 'nsrdb'" in result.output
        assert "Unexpected" not in result.output
        assert nsrdb == []

    def test_missing_csv(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError) as err:
            resolve_thermal_weather(_scenario(heat_pump=_HEAT_PUMP), tmp_path)
        for part in (
            "weather.csv_path",
            str(tmp_path / "weather.csv"),
            "scenario_dir=",
            "weather=",
        ):
            assert part in str(err.value)

    @pytest.mark.parametrize("text", ["", "a,b\n1,2\n", "Latitude,Longitude,Time Zone\n"])
    def test_malformed_csv(self, text: str, tmp_path: Path) -> None:
        (tmp_path / "weather.csv").write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match=r"weather\.csv_path: cannot read .*weather\.csv"):
            resolve_thermal_weather(_scenario(heat_pump=_HEAT_PUMP), tmp_path)

    def test_nsrdb_without_credentials(self, nsrdb: list[dict[str, str]]) -> None:
        scenario = _scenario(thermal=_DEGREE_DAY, weather={"source": "nsrdb"})
        with pytest.raises(WeatherFetchError, match=r"weather\.source 'nsrdb'.*nsrdb_api_key"):
            resolve_thermal_weather(scenario, None)
        assert nsrdb == []

    def test_nsrdb_answer_that_is_not_weather(
        self, nsrdb: list[dict[str, str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(fetch, "_http_get", lambda url, params: '{"errors": ["busy"]}')
        with pytest.raises(ValueError, match="Delete it") as err:
            resolve_thermal_weather(_scenario(heat_pump=_HEAT_PUMP, weather=_NSRDB), None)
        assert str(nsrdb_cache_file(37.77, -122.42, 2019)) in str(err.value)


@_THERMAL
def test_service_job_reads_nsrdb_weather(
    parts: dict[str, Any],
    used: list[WeatherData],
    nsrdb: list[dict[str, str]],
    solve_here: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from samba_service.config import config
    from samba_service.jobs import _run_job

    monkeypatch.setattr(config, "data_dir", tmp_path)
    monkeypatch.setattr(config, "run_base_dir", tmp_path / "runs")
    _run_job("weather", _scenario_dict(**parts, weather=_NSRDB), None, threading.Event())
    _assert_real(used[0])
