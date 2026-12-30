# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""``samba serve`` settings: command line, then environment, then default."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from typer.testing import CliRunner

import samba_service.config as service_config
from samba_cli.main import app

#: (option, environment variable, ServiceConfig field,
#:  value on the command line, value in the environment, default)
_SETTINGS = [
    ("--host", "SAMBA_HOST", "host", "10.0.0.1", "10.0.0.2", "127.0.0.1"),
    ("--port", "SAMBA_PORT", "port", 9001, 9002, 8000),
    ("--run-dir", "SAMBA_RUN_DIR", "run_base_dir", Path("cli"), Path("env"), Path("results")),
    ("--data-dir", "SAMBA_DATA_DIR", "data_dir", Path("cli"), Path("env"), Path.cwd()),
    ("--solver", "SAMBA_SOLVER", "solver", "cbc", "glpk", "appsi_highs"),
    ("--time-limit", "SAMBA_TIME_LIMIT", "time_limit_s", 11, 12, 1200),
    ("--max-concurrent", "SAMBA_MAX_CONCURRENT", "max_concurrent", 2, 3, 4),
    ("--api-key", "SAMBA_API_KEY", "api_key", "cli-key", "env-key", None),
    ("--cors-origins", "SAMBA_CORS_ORIGINS", "cors_origins", ["http://a"], ["http://b"], ["*"]),
]


def _text(value: Any) -> str:
    return ",".join(value) if isinstance(value, list) else str(value)


def _serve(
    monkeypatch: pytest.MonkeyPatch, args: list[str], env: dict[str, str]
) -> tuple[service_config.ServiceConfig, dict[str, Any]]:
    """Run ``samba serve`` with a stubbed server; return its config and bind arguments."""
    for _, variable, *_rest in _SETTINGS:
        monkeypatch.delenv(variable, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    bound: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda _app, **kwargs: bound.update(kwargs))
    # The service reads its environment when it is imported, so start from a new config.
    monkeypatch.setattr(service_config, "config", service_config.ServiceConfig())

    result = CliRunner().invoke(app, ["serve", *args])
    assert result.exit_code == 0, result.output
    return service_config.config, bound


def test_every_field_with_an_option_is_covered() -> None:
    fields = {f.name for f in dataclasses.fields(service_config.ServiceConfig)}
    without_option = {"allow_any_path", "job_ttl_hours", "persist_jobs"}
    assert fields - {row[2] for row in _SETTINGS} == without_option


@pytest.mark.parametrize(
    ("option", "variable", "field", "cli", "env", "default"),
    _SETTINGS,
    ids=[row[0] for row in _SETTINGS],
)
def test_precedence(
    monkeypatch: pytest.MonkeyPatch,
    option: str,
    variable: str,
    field: str,
    cli: Any,
    env: Any,
    default: Any,
) -> None:
    from_env = {variable: _text(env)}

    config, _ = _serve(monkeypatch, [option, _text(cli)], from_env)
    assert getattr(config, field) == cli
    config, _ = _serve(monkeypatch, [], from_env)
    assert getattr(config, field) == env
    config, _ = _serve(monkeypatch, [], {variable: ""})  # empty counts as unset
    assert getattr(config, field) == default
    config, _ = _serve(monkeypatch, [], {})
    assert getattr(config, field) == default


def test_defaults_without_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Docker and the desktop app start the service without ``samba serve``."""
    for _, variable, *_rest in _SETTINGS:
        monkeypatch.delenv(variable, raising=False)
    config = service_config.ServiceConfig()
    assert {row[2]: getattr(config, row[2]) for row in _SETTINGS} == {
        row[2]: row[5] for row in _SETTINGS
    }


def test_option_set_to_its_default_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    config, bound = _serve(monkeypatch, ["--port", "8000"], {"SAMBA_PORT": "9002"})
    assert config.port == bound["port"] == 8000


def test_server_binds_to_the_environment_address(monkeypatch: pytest.MonkeyPatch) -> None:
    _, bound = _serve(monkeypatch, [], {"SAMBA_HOST": "0.0.0.0", "SAMBA_PORT": "9002"})
    assert (bound["host"], bound["port"]) == ("0.0.0.0", 9002)


def test_option_below_one_concurrent_job_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SAMBA_MAX_CONCURRENT", "0")
    result = CliRunner().invoke(app, ["serve"])
    assert result.exit_code == 2
    assert "SAMBA_MAX_CONCURRENT" in result.output


def test_app_started_directly_rejects_it_without_a_traceback() -> None:
    """As under uvicorn, in the Docker image and in the desktop sidecar."""
    result = subprocess.run(
        [sys.executable, "-c", "import samba_service.app"],
        env={**os.environ, "SAMBA_MAX_CONCURRENT": "0"},
        cwd=Path(__file__).parents[2],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "SAMBA_MAX_CONCURRENT must be at least 1, got 0." in result.stderr
    assert "Traceback" not in result.stderr
