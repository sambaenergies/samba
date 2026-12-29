# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""SQLite-backed persistent job store (v4 Phase 28).

A drop-in replacement for :class:`samba_service.jobs.JobStore` with the identical
public interface (``create``/``get``/``update``/``remove``/``list_all``/
``expire_old``).  Job records survive a service restart, so a client polling a
``run_id`` after a redeploy / pod eviction still gets its status and artifacts.

Several server processes may share one database.  Each job records which of them
owns it, and an owner holds a lock file for as long as its process lives, so a
starting server can tell interrupted jobs from ones another server is running.

The default in-memory store is used unless ``SAMBA_PERSIST_JOBS`` is enabled
(see :mod:`samba_service.config`).
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from samba_service.jobs import INTERRUPTED, Job, JobStatus, JobStore

log = logging.getLogger(__name__)

__all__ = ["PersistentJobStore"]

_COLUMNS = (
    "run_id",
    "status",
    "submitted_at",
    "started_at",
    "completed_at",
    "run_dir",
    "error",
    "kpis",
    "sizing",
    "owner",
)


def _dt_to_str(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _str_to_dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


class PersistentJobStore(JobStore):
    """Thread-safe SQLite job store with the same interface as ``JobStore``."""

    def __init__(self, db_path: Path | str) -> None:
        super().__init__()
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the ThreadPoolExecutor workers and the request
        # threads share this connection; all access is serialised by self._lock.
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._owner = uuid.uuid4().hex
        self._owner_lock: sqlite3.Connection | None = None
        self._create_schema()

    def _create_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    run_id       TEXT PRIMARY KEY,
                    status       TEXT NOT NULL,
                    submitted_at TEXT NOT NULL,
                    started_at   TEXT,
                    completed_at TEXT,
                    run_dir      TEXT,
                    error        TEXT,
                    kpis         TEXT,
                    sizing       TEXT,
                    owner        TEXT
                )
                """
            )
            self._conn.commit()

    def _begin_write(self) -> None:
        """Open a write transaction, first upgrading an older database."""
        self._conn.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(jobs)")}
        if "owner" not in columns:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN owner TEXT")

    # ------------------------------------------------------------------
    # Ownership
    # ------------------------------------------------------------------

    def _lock_path(self, owner: str) -> Path:
        return self.db_path.with_name(f"{self.db_path.name}.{owner}.lock")

    def _hold_owner_lock(self) -> None:
        """Lock this server's lock file until the process ends.

        The file is an empty SQLite database held in an exclusive transaction.
        That is a file lock which works on every platform, wherever ''jobs.db''
        itself does, and the operating system drops it even after a crash.

        Call only inside a write transaction on ''jobs.db''.  Clean-up runs in one
        too, so it never sees a file that exists but is not locked yet.
        """
        if self._owner_lock is None:
            lock = sqlite3.connect(
                str(self._lock_path(self._owner)), check_same_thread=False, isolation_level=None
            )
            lock.execute("BEGIN EXCLUSIVE")
            self._owner_lock = lock

    def _is_alive(self, owner: str) -> bool:
        """Return whether the server process *owner* still holds its lock."""
        path = self._lock_path(owner)
        # Connecting would create a missing file.  A "file:" URI could forbid that,
        # but SQLite rejects URIs for Windows network paths.
        if not path.exists():
            return False
        try:
            probe = sqlite3.connect(str(path), timeout=0, isolation_level=None)
            with contextlib.closing(probe):
                probe.execute("BEGIN EXCLUSIVE")
        except sqlite3.DatabaseError:
            # Locked, or not a lock file that can be read: leave it and its jobs alone.
            return True
        return False

    def _lock_file_owners(self) -> set[str]:
        """Return the owners that have a lock file, or a leftover journal of one."""
        # The exact id format, so that no file of another database or tool matches.
        pattern = re.compile(re.escape(self.db_path.name) + r"\.([0-9a-f]{32})\.lock(-journal)?")
        names = (path.name for path in self.db_path.parent.iterdir())
        return {match[1] for name in names if (match := pattern.fullmatch(name))}

    def _remove_lock_files(self, owner: str) -> None:
        path = self._lock_path(owner)
        for leftover in (path.with_name(f"{path.name}-journal"), path):
            with contextlib.suppress(OSError):
                leftover.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Row <-> Job serialisation
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> Job:
        return Job(
            run_id=row["run_id"],
            status=JobStatus(row["status"]),
            submitted_at=_str_to_dt(row["submitted_at"]) or datetime.now(UTC),
            started_at=_str_to_dt(row["started_at"]),
            completed_at=_str_to_dt(row["completed_at"]),
            run_dir=Path(row["run_dir"]) if row["run_dir"] else None,
            error=row["error"],
            kpis=json.loads(row["kpis"]) if row["kpis"] else None,
            sizing=json.loads(row["sizing"]) if row["sizing"] else None,
        )

    @staticmethod
    def _job_to_params(job: Job) -> dict[str, Any]:
        return {
            "run_id": job.run_id,
            "status": job.status.value,
            "submitted_at": _dt_to_str(job.submitted_at),
            "started_at": _dt_to_str(job.started_at),
            "completed_at": _dt_to_str(job.completed_at),
            "run_dir": str(job.run_dir) if job.run_dir is not None else None,
            "error": job.error,
            "kpis": json.dumps(job.kpis) if job.kpis is not None else None,
            "sizing": json.dumps(job.sizing) if job.sizing is not None else None,
        }

    def _upsert(self, job: Job) -> None:
        cols = ", ".join(_COLUMNS)
        placeholders = ", ".join(f":{c}" for c in _COLUMNS)
        with self._conn:  # commits, or rolls back on an error
            self._begin_write()
            self._hold_owner_lock()
            self._conn.execute(
                f"INSERT OR REPLACE INTO jobs ({cols}) VALUES ({placeholders})",
                {**self._job_to_params(job), "owner": self._owner},
            )

    # ------------------------------------------------------------------
    # Public API (mirrors JobStore)
    # ------------------------------------------------------------------

    def create(self, run_id: str) -> Job:
        job = Job(run_id=run_id)
        with self._lock:
            self._upsert(job)
        return job

    def get(self, run_id: str) -> Job | None:
        with self._lock:
            cur = self._conn.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,))
            row = cur.fetchone()
        return self._row_to_job(row) if row is not None else None

    def update(self, run_id: str, **kwargs: Any) -> None:
        with self._lock:
            cur = self._conn.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,))
            row = cur.fetchone()
            if row is None:
                return  # silently ignore unknown / expired run_id
            job = self._row_to_job(row)
            for k, v in kwargs.items():
                setattr(job, k, v)
            self._upsert(job)

    def remove(self, run_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM jobs WHERE run_id = ?", (run_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_all(self, status_filter: str | None = None) -> list[Job]:
        self.expire_old()
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs").fetchall()
        jobs = [self._row_to_job(r) for r in rows]
        if status_filter is not None:
            jobs = [j for j in jobs if j.status.value == status_filter]
        jobs.sort(key=lambda j: j.submitted_at, reverse=True)
        return jobs

    def expire_old(self, ttl_hours: float | None = None) -> int:
        from samba_service.config import config

        ttl = ttl_hours if ttl_hours is not None else config.job_ttl_hours
        now = datetime.now(UTC)
        with self._lock:
            rows = self._conn.execute(
                "SELECT run_id, status, completed_at FROM jobs WHERE completed_at IS NOT NULL"
            ).fetchall()
            evict: list[str] = []
            for row in rows:
                if row["status"] not in (JobStatus.COMPLETED.value, JobStatus.FAILED.value):
                    continue
                completed = _str_to_dt(row["completed_at"])
                if completed is None:
                    continue
                if (now - completed).total_seconds() / 3600.0 > ttl:
                    evict.append(row["run_id"])
            for rid in evict:
                self._conn.execute("DELETE FROM jobs WHERE run_id = ?", (rid,))
            if evict:
                self._conn.commit()
        return len(evict)

    def fail_interrupted(self) -> int:
        """Mark unfinished jobs whose server is gone as failed.

        Also removes the lock files of such servers.  Writes nothing when there
        is nothing to clean up.  Clean-up that is not possible, because the
        database is read-only or stays locked, is left to the next start.
        """
        try:
            return self._fail_interrupted()
        except (sqlite3.OperationalError, OSError) as exc:
            log.warning("Could not clean up after stopped servers: %s", exc)
            return 0

    def _fail_interrupted(self) -> int:
        unfinished = (JobStatus.PENDING.value, JobStatus.RUNNING.value)
        failed = 0
        with self._lock, self._conn:
            found = self._conn.execute(
                "SELECT 1 FROM jobs WHERE status IN (?, ?) LIMIT 1", unfinished
            ).fetchone()
            if found is None and not self._lock_file_owners():
                return 0
            self._begin_write()
            rows = self._conn.execute(
                "SELECT DISTINCT owner FROM jobs WHERE status IN (?, ?)", unfinished
            )
            owners = {row["owner"] for row in rows} | self._lock_file_owners()
            for owner in owners:
                # No owner: written by a version that did not record one.
                if owner is not None and (owner == self._owner or self._is_alive(owner)):
                    continue
                cur = self._conn.execute(
                    "UPDATE jobs SET status = ?, completed_at = ?, error = ? "
                    "WHERE owner IS ? AND status IN (?, ?)",
                    (
                        JobStatus.FAILED.value,
                        _dt_to_str(datetime.now(UTC)),
                        INTERRUPTED,
                        owner,
                        *unfinished,
                    ),
                )
                failed += cur.rowcount
                if owner is not None:
                    self._remove_lock_files(owner)
        return failed

    def release(self) -> None:
        with self._lock:
            if self._owner_lock is not None:
                self._owner_lock.close()
                self._owner_lock = None
                self._remove_lock_files(self._owner)

    def close(self) -> None:
        """Close the store as the end of the process would (for tests / shutdown)."""
        with self._lock:
            self._conn.close()
            if self._owner_lock is not None:
                self._owner_lock.close()
                self._owner_lock = None
