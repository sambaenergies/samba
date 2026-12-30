# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Smoke-test an installed ``samba-core[cli]`` by solving a small scenario.

Every other CI job installs from ``uv.lock``. This runs against whatever versions
a user would get, so it catches a dependency release that breaks the package.
Standard library only: run it with the Python of the environment under test::

    uv run --no-project --isolated --with "samba-core[cli]" \
        python scripts/smoke_test_install.py [--tag v6.0.1]

With ``--service`` (install ``samba-core[cli,service]``) it first starts the REST
service and waits for ``/health``.

Exit code 0 when the package solves the scenario with a sane result, 1 otherwise.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import math
import os
import socket
import subprocess
import sys
import sysconfig
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTENT = REPO_ROOT / "examples" / "content"

SOLVE_TIMEOUT_S = 600
HEALTH_TIMEOUT_S = 60

# Kept here rather than in examples/ so that a new optional field in an example
# does not fail the check of an already published release.
SCENARIO: dict[str, Any] = {
    "schema_version": "1.0",
    "project": {
        "name": "smoke",
        "year": 2025,
        "lifetime_years": 20,
        "discount_rate_nominal": 0.07,
        "inflation_rate": 0.02,
    },
    "location": {
        "latitude": 37.77,
        "longitude": -122.42,
        "altitude_m": 32.0,
        "timezone": "America/Los_Angeles",
    },
    "weather": {"source": "csv", "csv_path": str(CONTENT / "weather_sf_2019.csv")},
    "load": {"source": "hourly_csv", "csv_path": str(CONTENT / "load_residential_8760.csv")},
    "components": {
        "pv": {"capacity_kw": None, "capex_per_kw": 900.0, "azimuth_deg": 180.0},
        "battery": {"capacity_kwh": 5.0, "capex_per_kwh": 350.0},
        "inverter": {"capacity_kw": None, "capex_per_kw": 200.0},
        "grid": {"capacity_kw": 20.0},
    },
    "tariff": {"buy": {"type": "flat", "rate_per_kwh": 0.30}},
}


def tag_problem(tag: str, version: str) -> str | None:
    """Return why release *tag* does not match the package *version*, or None."""
    if tag == f"v{version}":
        return None
    return f"tag {tag!r} does not match the package version, expected 'v{version}'"


def kpi_problems(kpis: dict[str, Any], annual_load_kwh: float) -> list[str]:
    """Return what is wrong with the KPIs of the smoke scenario (empty when sane)."""
    keys = ("npc", "lcoe", "total_load_served", "total_pv_generation", "total_grid_bought")
    bad = [
        f"{key} is {kpis.get(key)!r}, expected a positive number"
        for key in keys
        if not isinstance(kpis.get(key), int | float)
        or not math.isfinite(kpis[key])
        or kpis[key] <= 0
    ]
    if bad:
        return bad
    served = kpis["total_load_served"]
    if not math.isclose(served, annual_load_kwh, rel_tol=0.01):
        bad.append(f"served {served} kWh of a {annual_load_kwh:.0f} kWh load")
    supply = kpis["total_pv_generation"] + kpis["total_grid_bought"]
    if supply < served * 0.99:
        bad.append(f"PV and grid supply {supply:.0f} kWh, less than the {served} kWh served")
    return bad


def _fail(message: str) -> int:
    print(f"[smoke] FAILED: {message}", file=sys.stderr)
    return 1


def service_problem(cli: Path, cwd: str, env: dict[str, str]) -> str | None:
    """Start ``samba serve`` and return why ``/health`` did not answer, or None."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen([str(cli), "serve", "--port", str(port)], cwd=cwd, env=env)
    try:
        deadline = time.monotonic() + HEALTH_TIMEOUT_S
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return f"`samba serve` exited with code {proc.returncode}"
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as reply:
                    health = json.load(reply)
            except OSError:  # not listening yet, or an HTTP error status
                time.sleep(0.5)
                continue
            return None if health.get("status") == "ok" else f"/health answered {health}"
        return f"/health did not answer within {HEALTH_TIMEOUT_S} s"
    finally:
        proc.kill()
        proc.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test an installed samba-core[cli].")
    parser.add_argument("--tag", default="", help="release tag the version must match")
    parser.add_argument("--service", action="store_true", help="also check the REST service")
    args = parser.parse_args()

    import samba

    module = Path(samba.__file__).resolve()
    if module.is_relative_to(REPO_ROOT):
        return _fail(f"imported the source tree, not an installed package: {module}")
    print(f"[smoke] Python {sys.version.split()[0]}, samba {samba.__version__} from {module}")
    for dist in sorted(importlib.metadata.distributions(), key=lambda d: d.name.lower()):
        print(f"[smoke]   {dist.name}=={dist.version}")
    sys.stdout.flush()  # keep the order in a CI log once `samba` writes too

    if args.tag and (problem := tag_problem(args.tag, samba.__version__)):
        return _fail(problem)

    load_csv = CONTENT / "load_residential_8760.csv"
    annual_load_kwh = sum(float(line) for line in load_csv.read_text().split())

    with tempfile.TemporaryDirectory(prefix="samba-smoke-") as tmp:
        scenario = Path(tmp, "scenario.yaml")
        scenario.write_text(json.dumps(SCENARIO))  # JSON is valid YAML
        out = Path(tmp, "out")
        cli = Path(sysconfig.get_path("scripts"), "samba")
        # Run outside the checkout, without a PYTHONPATH that could lead back to it.
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        if args.service and (problem := service_problem(cli, tmp, env)):
            return _fail(problem)
        # Typer builds the help text separately; it can fail when `run` works.
        if subprocess.run([str(cli), "run", "--help"], cwd=tmp, env=env).returncode != 0:
            return _fail("`samba run --help` failed")
        command = [str(cli), "run", str(scenario), "-o", str(out)]
        code = subprocess.run(command, cwd=tmp, env=env, timeout=SOLVE_TIMEOUT_S).returncode
        if code != 0:
            return _fail(f"`samba run` exited with code {code}")
        found = list(out.glob("*/kpis.json"))
        if len(found) != 1:
            return _fail(f"expected one kpis.json, found {len(found)}")
        kpis = json.loads(found[0].read_text())

    if problems := kpi_problems(kpis, annual_load_kwh):
        return _fail("; ".join(problems))
    print(f"[smoke] OK: npc={kpis['npc']}, lcoe={kpis['lcoe']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
