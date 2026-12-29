# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Requests cannot reach files outside the service's directories."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from threading import Event
from typing import Any

import numpy as np
import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import BaseModel

import samba
from samba.scenario.models import Scenario
from samba.weather import stub_weather
from samba_service import jobs
from samba_service.app import app
from samba_service.config import config
from samba_service.paths import path_errors

client = TestClient(app)


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    (tmp_path / "outside.csv").touch()
    monkeypatch.setattr(config, "data_dir", data)
    monkeypatch.setattr(config, "allow_any_path", False)
    monkeypatch.setattr("samba_service.app.submit_job", lambda *_args: None)
    return data


def _request(csv_path: str, **extra: Any) -> dict[str, Any]:
    golden = Path(__file__).parents[1] / "goldens/g05_grid_only_baseline/scenario.yaml"
    scenario = yaml.safe_load(golden.read_text(encoding="utf-8"))
    scenario["weather"]["csv_path"] = "weather.csv"
    scenario["load"]["csv_path"] = csv_path
    return {"scenario": scenario, **extra}


def _outside(kind: str, data: Path) -> str:
    outside = data.parent / "outside.csv"
    if kind == "link":
        try:
            (data / "link.csv").symlink_to(outside)
        except OSError:
            pytest.skip("symbolic links are not allowed here")
        return "link.csv"
    return {"absolute": str(outside), "parent": "../outside.csv", "missing": "../none.csv"}[kind]


@pytest.mark.parametrize("kind", ["absolute", "parent", "missing", "link"])
def test_files_outside_the_data_dir_are_refused(kind: str, data_dir: Path) -> None:
    request = _request(_outside(kind, data_dir))
    expected = ["load.csv_path: must be a file inside the service's data directory"]
    job = client.post("/api/v1/jobs", json=request)
    assert (job.status_code, job.json()["errors"]) == (422, expected)
    checked = client.post("/api/v1/validate", json=request).json()
    assert (checked["valid"], checked["errors"]) == (False, expected)


def test_files_inside_the_data_dir_are_accepted(data_dir: Path) -> None:
    for path in ("load.csv", "sub/load.csv", str(data_dir / "load.csv")):
        assert client.post("/api/v1/jobs", json=_request(path)).status_code == 202


def test_the_desktop_app_may_open_any_file(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "allow_any_path", True)
    request = _request(_outside("absolute", data_dir))
    assert client.post("/api/v1/jobs", json=request).status_code == 202


@pytest.mark.parametrize("name", ["../out", "/tmp/out", "a/b", "a\\b", "C:out", "..", "a\n"])
def test_run_dir_name_must_be_a_folder_name(name: str, data_dir: Path) -> None:
    response = client.post("/api/v1/jobs", json=_request("load.csv", run_dir_name=name))
    assert response.status_code == 422
    ok = client.post("/api/v1/jobs", json=_request("load.csv", run_dir_name="Site 1_v2.0"))
    assert ok.status_code == 202


def _fields(model: type[BaseModel], seen: set[type[BaseModel]]) -> Iterator[str]:
    if model in seen:
        return
    seen.add(model)
    for name, field in model.model_fields.items():
        yield name
        for arg in (field.annotation, *getattr(field.annotation, "__args__", ())):
            if isinstance(arg, type) and issubclass(arg, BaseModel):
                yield from _fields(arg, seen)


def test_every_file_field_is_named_path() -> None:
    """The check finds fields by the ending ``_path``, so a file field needs that name."""
    names = set(_fields(Scenario, set()))
    assert {"csv_path", "heating_csv_path", "cop_dataset_path", "presence_csv_path"} <= names
    assert not {
        n for n in names if re.search(r"(^|_)(csv|file|dir|path)", n) and not n.endswith("_path")
    }


def test_fields_in_nested_components_are_checked(tmp_path: Path) -> None:
    class Inner(BaseModel):
        presence_csv_path: str = "../x.csv"

    class Outer(BaseModel):
        ev: Inner = Inner()

    assert path_errors(Outer(), tmp_path)[0].startswith("ev.presence_csv_path: ")
    assert path_errors(Outer(), None) == []


def test_the_solver_gets_an_absolute_data_dir(
    data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Joined to ``.``, ``file:/x`` stays a URL and ``~/x`` the home directory."""
    requests: list[Any] = []

    def record(request: Any, _cancelled: Any) -> None:
        requests.append(request)
        raise RuntimeError("stop here")

    monkeypatch.chdir(data_dir)
    monkeypatch.setattr(config, "data_dir", Path())
    monkeypatch.setattr(config, "run_base_dir", tmp_path / "runs")
    monkeypatch.setattr("samba_service.worker.run_in_process", record)
    jobs._run_job("paths", _request("file:/x.csv")["scenario"], None, Event())
    assert requests[0].data_dir == data_dir.resolve()


def test_the_ev_file_is_read_from_the_scenario_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = _request("load.csv")["scenario"]
    scenario["components"]["ev"] = {
        "capacity_kwh": 40.0,
        "max_charge_kw": 7.0,
        "presence_source": "csv",
        "presence_csv_path": "ev.csv",
    }
    (tmp_path / "ev.csv").write_text("only here\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path.parent)
    with pytest.raises(ValueError, match="presence"):  # found, and refused for its content
        samba.run(
            Scenario.model_validate(scenario),
            load_kw=np.ones(8760),
            weather=stub_weather(),
            scenario_dir=tmp_path,
        )
