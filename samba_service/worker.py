# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at
# https://mozilla.org/MPL/2.0/.
"""samba_service.worker -- Runs one solve in its own process.

Pyomo captures solver output by redirecting the process-wide stdout and stderr,
so two solves cannot overlap inside one process.  Each job therefore gets a
fresh interpreter, started with the ''spawn'' method: the service is
multi-threaded, which makes ''fork'' unsafe, and ''spawn'' is the only method
available on every platform.

This module is imported by the child, so it must not import
:mod:'samba_service.jobs', which opens the job store.
"""

from __future__ import annotations

import contextlib
import multiprocessing
import os
import signal
import threading
import traceback
from dataclasses import dataclass
from multiprocessing.connection import Connection, wait
from pathlib import Path
from typing import Any

__all__ = ["JobCancelledError", "SolveError", "SolveRequest", "run_in_process"]

#: How often the parent checks for cancellation while a solve runs (seconds).
_POLL_S = 0.25

#: How long a worker may take to exit after delivering its result (seconds).
_EXIT_GRACE_S = 5.0


@dataclass(frozen=True)
class SolveRequest:
    """Everything a worker needs; it does not see the parent's live config."""

    scenario_path: Path
    output_dir: Path
    data_dir: Path
    solver: str
    time_limit_s: int


class SolveError(Exception):
    """The solve failed.  ''details'' holds the worker's traceback, if any."""

    def __init__(self, message: str, details: str = "") -> None:
        super().__init__(message)
        self.details = details


class JobCancelledError(Exception):
    """The solve was stopped on request."""


# ---------------------------------------------------------------------------
# Parent side
# ---------------------------------------------------------------------------


def run_in_process(request: SolveRequest, cancelled: threading.Event) -> dict[str, Any]:
    """Run *request* in a new process and return the job fields it produced.

    Blocks until the worker has finished and exited.

    Raises
    ------
    SolveError
        The solve raised, or the worker died without reporting a result.
    JobCancelledError
        *cancelled* was set before a result arrived.
    """
    ctx = multiprocessing.get_context("spawn")
    receiver, sender = ctx.Pipe(duplex=False)
    process = ctx.Process(
        target=_worker_main, args=(request, sender), name="samba-solve", daemon=True
    )
    try:
        with sender:
            process.start()
        # Wait on the process as well as the pipe, so that a worker that dies at
        # any point, start-up included, ends the wait.
        while not wait([receiver, process.sentinel], timeout=_POLL_S):
            if cancelled.is_set():
                raise JobCancelledError
        ok, payload = _receive(receiver)
        if payload is None:
            wait([process.sentinel], timeout=_EXIT_GRACE_S)
            _kill_group(process)
            process.join()
            raise SolveError(_describe_exit(process.exitcode))
        if not ok:
            raise SolveError(*payload)
        process.join(_EXIT_GRACE_S)
        result: dict[str, Any] = payload
        return result
    finally:
        receiver.close()
        if process.pid is not None:
            _kill(process)


def _receive(receiver: Connection) -> tuple[bool, Any]:
    """Return the worker's message, or ''(False, None)'' if it died without one."""
    try:
        return receiver.recv() if receiver.poll() else (False, None)
    except (EOFError, OSError):
        # The pipe is closed.  On Windows poll() reports that as BrokenPipeError.
        return False, None


def _describe_exit(exitcode: int | None, *, posix: bool = os.name == "posix") -> str:
    """Explain to the user why a worker ended without reporting a result."""
    if not posix:
        # Windows exit codes do not tell a requested stop from a crash: ending a
        # process from outside is reported as SIGTERM whatever the reason.
        return (
            f"The solver process stopped unexpectedly (exit code {exitcode}). "
            "Please submit the job again."
        )
    if exitcode in (-signal.SIGTERM, -signal.SIGINT):
        # A service manager may signal every process of the service at once, so
        # the worker can go before the server has begun to shut down.
        return (
            f"The solver process was told to stop ({signal.Signals(-exitcode).name}), "
            "usually because the server is stopping. Please submit the job again."
        )
    return (
        f"The solver process stopped unexpectedly (exit code {exitcode}). "
        "It may have run out of memory or been killed."
    )


def _kill(process: multiprocessing.process.BaseProcess) -> None:
    """Stop *process* and any external solver it started, then reap it."""
    if process.is_alive():
        _kill_group(process)
        process.kill()
        process.join()


def _kill_group(process: multiprocessing.process.BaseProcess) -> None:
    """Kill the worker's process group.  Call only before the worker is reaped.

    Windows has no equivalent: an external solver (not the bundled HiGHS, which
    runs inside the worker) keeps going there until its own time limit.
    """
    if os.name == "posix" and process.pid is not None:
        # Fails when the worker has not become a group leader yet, in which case
        # it has no children either.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)


# ---------------------------------------------------------------------------
# Child side
# ---------------------------------------------------------------------------


def _worker_main(request: SolveRequest, sender: Connection) -> None:
    """Process entry point: solve, then send ''(ok, payload)'' to the parent."""
    # End on Ctrl-C like on any other signal, without a KeyboardInterrupt traceback.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    if os.name == "posix":
        # Own session: Ctrl-C in the server's terminal reaches only the server,
        # and the parent can kill this process together with its children.
        os.setsid()
    threading.Thread(target=_exit_with_parent, name="parent-watch", daemon=True).start()
    try:
        message: tuple[bool, Any] = (True, _solve(request))
    except Exception as exc:  # noqa: BLE001
        # Send text, not the exception: not every exception survives pickling.
        message = (False, (str(exc) or type(exc).__name__, traceback.format_exc()))
    sender.send(message)


def _exit_with_parent() -> None:
    """Stop this process, and its children, once the server process is gone."""
    parent = multiprocessing.parent_process()
    if parent is None:
        return
    parent.join()
    if os.name == "posix":
        os.killpg(os.getpgrp(), signal.SIGKILL)
    os._exit(1)


def _solve(request: SolveRequest) -> dict[str, Any]:
    import samba
    from samba.input_resolver import resolve_arrays
    from samba.scenario import load_scenario
    from samba.solver.runner import SolverConfig

    scene = load_scenario(request.scenario_path)
    load_kw, pv_per_kwp, wind_power_kw = resolve_arrays(scene, request.data_dir)
    result = samba.run(
        scene,
        load_kw=load_kw,
        pv_per_kwp=pv_per_kwp,
        wind_power_kw=wind_power_kw,
        output_dir=request.output_dir,
        config=SolverConfig(solver_name=request.solver, time_limit_s=request.time_limit_s),
        # Resolve weather + thermal/HP CSV paths relative to the data dir so
        # degree-day thermal demand is computed (not stubbed to zero).
        scenario_dir=request.data_dir,
    )

    sizing: list[dict[str, Any]] | None = None
    if result.sizing is not None and not result.sizing.empty:
        sizing = result.sizing.to_dict(orient="records")
    return {
        "run_dir": result.run_dir,
        "kpis": result.kpis,
        "sizing": sizing,
        "solve_time_s": result.metadata.get("wall_time_seconds"),
    }
