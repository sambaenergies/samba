# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Tests for how the service runs solve jobs: overlap, crashes and shutdown."""

from __future__ import annotations

import copy
import importlib.util
import multiprocessing
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from samba_service import jobs, worker
from samba_service.app import app
from samba_service.config import config
from samba_service.jobs import JobStatus, JobStore

_REPO_ROOT = Path(__file__).parents[2]

skip_no_solver = pytest.mark.skipif(
    importlib.util.find_spec("highspy") is None, reason="highspy not installed"
)

#: Grid-only scenario: solves without reading any data file.
_SCENARIO: dict[str, Any] = {
    "schema_version": "1.0",
    "project": {
        "name": "svc-jobs-test",
        "lifetime_years": 10,
        "discount_rate_nominal": 0.08,
        "inflation_rate": 0.02,
    },
    "location": {"latitude": 37.77, "longitude": -122.42, "timezone": "America/Los_Angeles"},
    "weather": {"source": "csv", "csv_path": "dummy.csv"},
    "load": {"source": "generic_annual_total", "annual_kwh": 17520.0},
    "components": {
        "inverter": {"capex_per_kw": 200.0, "capacity_kw": 50.0},
        "grid": {"capacity_kw": 100.0},
    },
    "tariff": {"buy": {"type": "flat", "rate_per_kwh": 0.15}},
}


def _wait_for(condition: Callable[[], Any], timeout: float = 60.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := condition():
            return value
        time.sleep(0.05)
    pytest.fail(f"condition not met within {timeout} s")


def _workers() -> list[Any]:
    return [p for p in multiprocessing.active_children() if p.name == "samba-solve"]


def _finished(store: JobStore, run_id: str) -> bool:
    job = store.get(run_id)
    return job is not None and job.status in (JobStatus.COMPLETED, JobStatus.FAILED)


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> JobStore:
    """A private job store and run directory for one test."""
    fresh = JobStore()
    monkeypatch.setattr(jobs, "store", fresh)
    monkeypatch.setattr("samba_service.app.store", fresh)
    monkeypatch.setattr(config, "run_base_dir", tmp_path)
    monkeypatch.setattr(config, "data_dir", tmp_path)
    monkeypatch.setattr(config, "max_concurrent", 2)
    return fresh


@pytest.fixture()
def client(store: JobStore) -> Generator[TestClient, None, None]:
    with TestClient(app) as c:
        yield c


def _submit(client: TestClient, scenario: dict[str, Any] = _SCENARIO) -> str:
    resp = client.post("/api/v1/jobs", json={"scenario": scenario})
    assert resp.status_code == 202, resp.text
    return str(resp.json()["run_id"])


@pytest.mark.slow
@pytest.mark.integration
@skip_no_solver
class TestRealSolves:
    def test_overlapping_jobs_all_complete(self, client: TestClient, store: JobStore) -> None:
        for _ in range(3):
            run_ids = []
            for annual_kwh in (10_000.0, 20_000.0):
                scenario = copy.deepcopy(_SCENARIO)
                scenario["load"]["annual_kwh"] = annual_kwh
                run_ids.append(_submit(client, scenario))
            _wait_for(lambda ids=run_ids: all(_finished(store, r) for r in ids), 240)
            done = [client.get(f"/api/v1/jobs/{r}").json() for r in run_ids]

            assert [d["error"] for d in done] == [None, None]
            assert [d["status"] for d in done] == ["completed", "completed"]
            # Each job reports its own result: twice the load costs more.
            assert done[0]["kpis"]["npc"] < done[1]["kpis"]["npc"]
            assert "kpis.json" in done[0]["artifacts"]

    def test_solve_error_reaches_the_job(self, client: TestClient, store: JobStore) -> None:
        scenario = copy.deepcopy(_SCENARIO)
        scenario["load"] = {"source": "hourly_csv", "csv_path": "no_such_load.csv"}
        run_id = _submit(client, scenario)
        _wait_for(lambda: _finished(store, run_id), 120)

        job = store.get(run_id)
        assert job is not None and job.status == JobStatus.FAILED
        assert "no_such_load.csv" in (job.error or "")
        # The temporary file goes just after the job is marked failed.
        _wait_for(lambda: not list((config.run_base_dir / ".tmp").iterdir()), 5)


class TestWorkerLifetime:
    def test_killed_worker_fails_the_job(self, client: TestClient, store: JobStore) -> None:
        run_id = _submit(client)
        _wait_for(_workers)[0].kill()
        _wait_for(lambda: _finished(store, run_id))

        body = client.get(f"/api/v1/jobs/{run_id}").json()
        assert body["status"] == "failed"
        assert "stopped unexpectedly" in body["error"]
        assert body["completed_at"] is not None
        assert client.get("/health").json()["active_jobs"] == 0

    @pytest.mark.skipif(os.name != "posix", reason="needs POSIX signals")
    @pytest.mark.parametrize(
        ("signum", "expected", "memory_hint"),
        [
            (signal.SIGTERM, "told to stop (SIGTERM)", False),
            (signal.SIGINT, "told to stop (SIGINT)", False),
            (getattr(signal, "SIGKILL", None), "stopped unexpectedly", True),
        ],
    )
    def test_error_tells_a_stop_from_a_crash(
        self, client: TestClient, store: JobStore, signum: int, expected: str, memory_hint: bool
    ) -> None:
        run_id = _submit(client)
        pid = _wait_for(_workers)[0].pid
        _wait_for(lambda: os.getpgid(pid) == pid)  # start-up done, solve begun
        os.kill(pid, signum)
        _wait_for(lambda: _finished(store, run_id))

        job = store.get(run_id)
        assert job is not None and job.status == JobStatus.FAILED
        assert expected in (job.error or "")
        assert ("out of memory" in (job.error or "")) is memory_hint

    def test_deleting_a_running_job_stops_its_worker(self, client: TestClient) -> None:
        run_id = _submit(client)
        _wait_for(_workers)
        assert client.delete(f"/api/v1/jobs/{run_id}").status_code == 204
        _wait_for(lambda: not _workers(), 30)
        assert client.get(f"/api/v1/jobs/{run_id}").status_code == 404

    def test_shutdown_stops_workers_and_fails_unfinished_jobs(self, store: JobStore) -> None:
        with TestClient(app) as client:
            run_ids = [_submit(client) for _ in range(3)]  # two run, one is queued
            _wait_for(lambda: len(_workers()) == 2)

        assert _workers() == []
        for run_id in run_ids:
            job = store.get(run_id)
            assert job is not None and job.status == JobStatus.FAILED
            assert "submit it again" in (job.error or "")

    @pytest.mark.skipif(os.name != "posix", reason="uses POSIX signals to look for the process")
    def test_worker_exits_when_the_server_is_killed(self, tmp_path: Path) -> None:
        script = tmp_path / "server.py"
        script.write_text(
            "import multiprocessing, time\n"
            "from samba_service import jobs, worker\n"
            # The worker imports this script too, so its solve never ends by itself.
            "worker._solve = lambda request: time.sleep(600)\n"
            "if __name__ == '__main__':\n"
            "    jobs.init_executor(1)\n"
            f"    jobs.submit_job('run', {_SCENARIO!r})\n"
            "    while not (found := multiprocessing.active_children()):\n"
            "        time.sleep(0.05)\n"
            "    print(found[0].pid, flush=True)\n"
            "    time.sleep(600)\n",
            encoding="utf-8",
        )
        env = {**os.environ, "SAMBA_RUN_DIR": str(tmp_path), "PYTHONPATH": str(_REPO_ROOT)}
        server = subprocess.Popen(
            [sys.executable, str(script)], env=env, stdout=subprocess.PIPE, text=True
        )
        assert server.stdout is not None
        with server.stdout:
            pid = int(server.stdout.readline())
        os.kill(pid, 0)  # running
        server.kill()
        server.wait()

        def gone() -> bool:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False

        try:
            _wait_for(gone, 20)
        except pytest.fail.Exception:
            os.kill(pid, signal.SIGKILL)
            raise


class TestWorkerEndsWithoutResult:
    """What the parent makes of it, on either platform."""

    @pytest.mark.parametrize(
        ("posix", "exitcode", "stop", "memory"),
        [
            (True, -15, True, False),
            (True, -2, True, False),
            (True, -9, False, True),
            (True, 1, False, True),
            (False, -15, False, False),  # any TerminateProcess, Process.kill included
            (False, 0xC000013A, False, False),  # Ctrl-C
            (False, 1, False, False),
        ],
    )
    def test_message(self, posix: bool, exitcode: int, stop: bool, memory: bool) -> None:
        message = worker._describe_exit(exitcode, posix=posix)
        assert ("told to stop" in message) is stop
        assert ("stopped unexpectedly" in message) is not stop
        assert ("out of memory" in message) is memory

    @pytest.mark.parametrize("error", [EOFError(), BrokenPipeError(109, "pipe ended")])
    def test_closed_pipe_means_no_result(self, error: Exception) -> None:
        """Windows raises BrokenPipeError from poll(), POSIX EOFError from recv()."""

        class ClosedPipe:
            def poll(self) -> bool:
                if isinstance(error, OSError):
                    raise error
                return True

            def recv(self) -> None:
                raise error

        assert worker._receive(ClosedPipe()) == (False, None)  # type: ignore[arg-type]


class TestFailureIsRecordedFirst:
    @pytest.mark.parametrize("error", [worker.SolveError("boom"), RuntimeError("boom")])
    def test_job_is_failed_even_if_logging_raises(
        self,
        client: TestClient,
        store: JobStore,
        monkeypatch: pytest.MonkeyPatch,
        error: Exception,
    ) -> None:
        def broken(*_args: Any, **_kwargs: Any) -> None:
            raise ValueError("I/O operation on closed file.")

        def fail(*_args: Any) -> None:
            raise error

        monkeypatch.setattr(worker, "run_in_process", fail)
        monkeypatch.setattr(jobs.log, "error", broken)
        monkeypatch.setattr(jobs.log, "exception", broken)
        run_id = _submit(client)
        _wait_for(lambda: _finished(store, run_id), 5)

        job = store.get(run_id)
        assert job is not None and job.error == "boom"


def test_time_limit_and_solver_reach_the_solve(
    store: JobStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the service settings, through the job, to the solver configuration."""
    seen: dict[str, Any] = {}

    def run(_scenario: Any, **kwargs: Any) -> Any:
        seen["config"] = kwargs["config"]
        raise RuntimeError("stop here")

    def run_here(request: worker.SolveRequest, _cancelled: Any) -> dict[str, Any]:
        return worker._solve(request)

    monkeypatch.setattr("samba.run", run)
    monkeypatch.setattr(worker, "run_in_process", run_here)
    monkeypatch.setattr(config, "time_limit_s", 7)
    monkeypatch.setattr(config, "solver", "cbc")

    run_id = "time-limit"
    store.create(run_id)
    jobs._run_job(run_id, copy.deepcopy(_SCENARIO), None, threading.Event())
    assert (seen["config"].time_limit_s, seen["config"].solver_name) == (7, "cbc")
