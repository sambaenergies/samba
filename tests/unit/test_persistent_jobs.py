# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""Unit tests for the v4 SQLite PersistentJobStore."""

from __future__ import annotations

import contextlib
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from samba_service.app import app
from samba_service.jobs import JobStatus
from samba_service.persistent_jobs import PersistentJobStore


def _store(tmp_path: Path) -> PersistentJobStore:
    return PersistentJobStore(tmp_path / "jobs.db")


class TestInterfaceParity:
    def test_create_and_get(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        job = store.create("run-1")
        assert job.run_id == "run-1"
        assert job.status == JobStatus.PENDING
        got = store.get("run-1")
        assert got is not None and got.run_id == "run-1"

    def test_get_missing_returns_none(self, tmp_path: Path) -> None:
        assert _store(tmp_path).get("nope") is None

    def test_update_fields(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.create("run-1")
        store.update(
            "run-1",
            status=JobStatus.COMPLETED,
            run_dir=Path("/tmp/out"),
            kpis={"npc": 123.0},
            sizing=[{"component": "pv", "capacity": 5.0}],
        )
        got = store.get("run-1")
        assert got is not None
        assert got.status == JobStatus.COMPLETED
        assert got.run_dir == Path("/tmp/out")
        assert got.kpis == {"npc": 123.0}
        assert got.sizing == [{"component": "pv", "capacity": 5.0}]

    def test_update_unknown_is_silent(self, tmp_path: Path) -> None:
        _store(tmp_path).update("ghost", status=JobStatus.FAILED)  # no raise

    def test_remove(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.create("run-1")
        assert store.remove("run-1") is True
        assert store.remove("run-1") is False
        assert store.get("run-1") is None

    def test_list_all_sorted_and_filtered(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.create("a")
        store.create("b")
        store.update("b", status=JobStatus.COMPLETED, completed_at=datetime.now(UTC))
        all_jobs = store.list_all()
        assert {j.run_id for j in all_jobs} == {"a", "b"}
        completed = store.list_all(status_filter="completed")
        assert [j.run_id for j in completed] == ["b"]


class TestPersistenceAcrossRestart:
    def test_job_survives_reopen(self, tmp_path: Path) -> None:
        db = tmp_path / "jobs.db"
        store1 = PersistentJobStore(db)
        store1.create("run-1")
        store1.update(
            "run-1",
            status=JobStatus.COMPLETED,
            started_at=datetime.now(UTC),
            completed_at=datetime.now(UTC),
            run_dir=Path("/tmp/run-1"),
            kpis={"npc": 42.0, "lcoe": 0.3},
            sizing=[{"component": "battery", "capacity": 10.0}],
        )
        store1.close()

        # Simulate a service restart: a fresh store on the same DB file.
        store2 = PersistentJobStore(db)
        got = store2.get("run-1")
        assert got is not None
        assert got.status == JobStatus.COMPLETED
        assert got.run_dir == Path("/tmp/run-1")
        assert got.kpis == {"npc": 42.0, "lcoe": 0.3}
        assert got.sizing == [{"component": "battery", "capacity": 10.0}]
        assert got.started_at is not None and got.completed_at is not None


class TestExpiry:
    def test_expire_old_removes_stale_completed(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.create("old")
        store.update(
            "old",
            status=JobStatus.COMPLETED,
            completed_at=datetime.now(UTC) - timedelta(hours=100),
        )
        store.create("fresh")
        store.update("fresh", status=JobStatus.COMPLETED, completed_at=datetime.now(UTC))
        removed = store.expire_old(ttl_hours=24.0)
        assert removed == 1
        assert store.get("old") is None
        assert store.get("fresh") is not None

    def test_pending_jobs_not_expired(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.create("pending")  # no completed_at
        assert store.expire_old(ttl_hours=0.0) == 0
        assert store.get("pending") is not None


def _start_other_server(db_path: Path) -> subprocess.Popen[str]:
    """Run a second process that owns the job ''theirs'' until it is killed."""
    script = (
        "import sys, time\n"
        "from samba_service.persistent_jobs import PersistentJobStore\n"
        "store = PersistentJobStore(sys.argv[1])\n"
        "store.create('theirs')\n"
        "print('ready', flush=True)\n"
        "time.sleep(600)\n"
    )
    other = subprocess.Popen(
        [sys.executable, "-c", script, str(db_path)],
        cwd=Path(__file__).parents[2],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert other.stdout is not None and other.stdout.readline() == "ready\n"
    return other


def _lock_files(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if ".lock" in p.name)


def _wait_for_cleanup(store: PersistentJobStore, *, failed: int) -> None:
    """Clean up after a killed server; Windows may release its lock with a delay."""
    deadline = time.monotonic() + 10
    total = store.fail_interrupted()
    while (total < failed or _lock_files(store.db_path.parent)) and time.monotonic() < deadline:
        time.sleep(0.05)
        total += store.fail_interrupted()
    assert total == failed


class TestInterruptedJobs:
    def test_unfinished_jobs_of_a_stopped_server_fail(self, tmp_path: Path) -> None:
        old = _store(tmp_path)
        old.create("queued")
        old.create("running")
        old.update("running", status=JobStatus.RUNNING, started_at=datetime.now(UTC))
        old.create("done")
        old.update("done", status=JobStatus.COMPLETED, completed_at=datetime.now(UTC))
        old.close()

        new = _store(tmp_path)
        assert new.fail_interrupted() == 2
        for run_id in ("queued", "running"):
            job = new.get(run_id)
            assert job is not None and job.status == JobStatus.FAILED
            assert job.completed_at is not None
            assert "submit it again" in (job.error or "")
        done = new.get("done")
        assert done is not None and done.status == JobStatus.COMPLETED and done.error is None
        assert not list(tmp_path.glob("*.lock"))

    def test_jobs_of_a_live_server_are_left_alone(self, tmp_path: Path) -> None:
        """A second process owns the job; it is interrupted only once killed."""
        other = _start_other_server(tmp_path / "jobs.db")
        try:
            store = _store(tmp_path)
            store.create("ours")
            assert store.fail_interrupted() == 0
            theirs = store.get("theirs")
            assert theirs is not None and theirs.status == JobStatus.PENDING
        finally:
            other.kill()
            other.communicate()

        store.release()  # leaves only the other server's files to wait for
        _wait_for_cleanup(store, failed=1)
        theirs, ours = store.get("theirs"), store.get("ours")
        assert theirs is not None and theirs.status == JobStatus.FAILED
        assert ours is not None and ours.status == JobStatus.PENDING

    def test_database_from_an_older_version(self, tmp_path: Path) -> None:
        conn = sqlite3.connect(tmp_path / "jobs.db")
        conn.execute(
            "CREATE TABLE jobs (run_id TEXT PRIMARY KEY, status TEXT NOT NULL, "
            "submitted_at TEXT NOT NULL, started_at TEXT, completed_at TEXT, "
            "run_dir TEXT, error TEXT, kpis TEXT, sizing TEXT)"
        )
        conn.execute(
            "INSERT INTO jobs (run_id, status, submitted_at) VALUES ('old', 'running', ?)",
            (datetime.now(UTC).isoformat(),),
        )
        conn.commit()
        conn.close()

        store = _store(tmp_path)
        assert store.fail_interrupted() == 1
        job = store.get("old")
        assert job is not None and job.status == JobStatus.FAILED

    def test_service_startup_cleans_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old = _store(tmp_path)
        old.create("run-1")
        old.close()

        store = _store(tmp_path)
        monkeypatch.setattr("samba_service.app.store", store)
        monkeypatch.setattr("samba_service.jobs.store", store)
        with TestClient(app) as client:
            assert client.get("/health").json()["active_jobs"] == 0
            assert client.get("/api/v1/jobs/run-1").json()["status"] == "failed"


class TestLockFiles:
    def test_a_stopped_service_leaves_none(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _store(tmp_path)
        monkeypatch.setattr("samba_service.app.store", store)
        with TestClient(app):
            store.create("run-1")
            assert _lock_files(tmp_path)
        assert _lock_files(tmp_path) == []

        store.create("run-2")  # the store can be used again, with a new lock
        assert _lock_files(tmp_path)

    def test_startup_removes_those_of_a_crashed_server(self, tmp_path: Path) -> None:
        """Also when no job of that server is left in the database."""
        store = _store(tmp_path)
        other = _start_other_server(tmp_path / "jobs.db")
        try:
            assert store.remove("theirs")
            before = _lock_files(tmp_path)
            assert any(name.endswith("-journal") for name in before)
            store.fail_interrupted()
            assert _lock_files(tmp_path) == before  # still running
        finally:
            other.kill()
            other.communicate()

        _wait_for_cleanup(store, failed=0)
        assert _lock_files(tmp_path) == []

    def test_startup_removes_a_lone_journal(self, tmp_path: Path) -> None:
        (tmp_path / f"jobs.db.{'0a' * 16}.lock-journal").touch()
        _store(tmp_path).fail_interrupted()
        assert _lock_files(tmp_path) == []

    def test_cleanup_waits_for_a_server_that_is_starting(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Clean-up in the moment between creating the file and locking it."""
        starting, cleaning = _store(tmp_path), _store(tmp_path)
        cleaner = threading.Thread(target=cleaning.fail_interrupted)
        hold = starting._hold_owner_lock

        def slow_hold() -> None:
            starting._lock_path(starting._owner).touch()
            cleaner.start()
            time.sleep(0.5)
            assert _lock_files(tmp_path), "removed while the server was starting"
            hold()

        monkeypatch.setattr(starting, "_hold_owner_lock", slow_hold)
        starting.create("run-1")
        cleaner.join()

        assert _lock_files(tmp_path)
        job = cleaning.get("run-1")
        assert job is not None and job.status == JobStatus.PENDING

    def test_works_where_sqlite_rejects_uris(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """As it does for a database on a Windows network share."""
        real_connect = sqlite3.connect

        def connect(database: str, **kwargs: Any) -> sqlite3.Connection:
            if kwargs.get("uri"):
                raise sqlite3.OperationalError("invalid uri authority: server")
            return real_connect(database, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", connect)
        old = _store(tmp_path)
        old.create("run-1")
        old.close()
        assert _store(tmp_path).fail_interrupted() == 1

    def test_checking_an_owner_creates_no_file(self, tmp_path: Path) -> None:
        assert _store(tmp_path)._is_alive("nobody") is False
        assert _lock_files(tmp_path) == []

    def test_files_that_are_not_ours_are_left_alone(self, tmp_path: Path) -> None:
        contents = {
            "jobs.db.backup.lock": b"",
            "jobs.db.notes.lock": b"not a database" * 100,
            "jobs.db.lock": b"",
            f"jobs.db.{'0A' * 16}.lock": b"",
            f"jobs.db.{'0b' * 16}.lock": b"not a database" * 100,  # right name, not a lock
        }
        for name, data in contents.items():
            (tmp_path / name).write_bytes(data)
        second = PersistentJobStore(tmp_path / "jobs.db.old")
        second.create("run-1")
        second.close()  # leaves a lock file that only the second database may remove
        before = _lock_files(tmp_path)
        assert len(before) == len(contents) + 1

        store = _store(tmp_path)
        assert store.fail_interrupted() == 0
        assert _lock_files(tmp_path) == before
        for name, data in contents.items():
            assert (tmp_path / name).read_bytes() == data

        assert PersistentJobStore(tmp_path / "jobs.db.old").fail_interrupted() == 1
        assert _lock_files(tmp_path) == sorted(contents)


class TestStartupOnAnUnwritableStore:
    def test_nothing_to_clean_up_writes_nothing(self, tmp_path: Path) -> None:
        old = _store(tmp_path)
        old.create("done")
        old.update("done", status=JobStatus.COMPLETED, completed_at=datetime.now(UTC))
        old.release()
        old.close()

        db = tmp_path / "jobs.db"
        db.chmod(stat.S_IREAD)
        try:
            store = _store(tmp_path)
            statements: list[str] = []
            store._conn.set_trace_callback(statements.append)
            assert store.fail_interrupted() == 0
            assert [s for s in statements if not s.startswith("SELECT")] == []
            assert store.get("done") is not None
            store.close()
        finally:
            db.chmod(stat.S_IREAD | stat.S_IWRITE)

    def test_locked_database_does_not_stop_the_server(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        old = _store(tmp_path)
        old.create("run-1")
        old.close()

        store = _store(tmp_path)
        store._conn.execute("PRAGMA busy_timeout = 50")
        with contextlib.closing(sqlite3.connect(tmp_path / "jobs.db")) as busy:
            busy.execute("BEGIN IMMEDIATE")
            assert store.fail_interrupted() == 0
            assert "database is locked" in caplog.text
        assert store.fail_interrupted() == 1  # the next start
