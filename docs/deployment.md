# Deploying the SAMBA REST Service

The `samba_service` package is a FastAPI app (`samba_service.app:app`) that runs
solves as background jobs and serves their artifacts. This guide covers running it
in production.

## Quick start (Docker)

```bash
docker build -t samba-service .
docker run -p 8000:8000 -v "$PWD/data:/data" samba-service
# API now at http://localhost:8000  (docs at /docs)
```

The image (uv-based, see [`Dockerfile`](https://github.com/sambaenergies/samba/blob/main/Dockerfile)) enables the **persistent
job store** and writes results under `/data`, which is exposed as a volume so jobs
and artifacts survive container restarts.

## Configuration

All settings are environment variables (see `samba_service/config.py`). `samba serve`
also has an option for most of them; an option given on the command line wins
over the environment variable:

| Variable | Default | Purpose |
|---|---|---|
| `SAMBA_HOST` / `SAMBA_PORT` | `127.0.0.1` / `8000` | Bind address |
| `SAMBA_RUN_DIR` | `results` | Where per-run artifacts are written |
| `SAMBA_DATA_DIR` | cwd | Base dir for scenario `csv_path`s. Files outside it are refused |
| `SAMBA_ALLOW_ANY_PATH` | off | Accept files outside `SAMBA_DATA_DIR`. Only for a service nobody else can reach |
| `SAMBA_SOLVER` | `appsi_highs` | Solver name |
| `SAMBA_TIME_LIMIT` | `1200` | Solver time limit in seconds. `0` means no limit. A scenario with a diesel generator normally needs up to 10 minutes on one core, but some, such as wind, PV, battery and diesel together, can use the whole limit; at the limit the job completes with the best design found and a `warning`, or fails if that design is not [usable](api-reference.md#time-limit). |
| `SAMBA_API_KEY` | _(unset)_ | When set, all non-health routes require `X-API-Key` |
| `SAMBA_CORS_ORIGINS` | `*` | Comma-separated allowed origins |
| `SAMBA_MAX_CONCURRENT` | `4` | Max simultaneous background solves |
| `SAMBA_JOB_TTL_HOURS` | `24` | Retention before completed/failed jobs are evicted |
| `SAMBA_PERSIST_JOBS` | `false` | **Use the SQLite job store** (`SAMBA_RUN_DIR/jobs.db`) so jobs survive restart |

## Concurrent solves

Each solve runs in its own process, so jobs can overlap without affecting each
other. Up to `SAMBA_MAX_CONCURRENT` run at once and the rest wait in the queue.
Allow memory and CPU for that many solver processes, plus a few seconds of
start-up time per job.

If a solver process dies, for example because it ran out of memory, its job is
marked `failed`. Stopping the server stops its solves and marks its unfinished
jobs `failed`.

Deleting an unfinished job stops its solve only when the request is handled by the
server process that runs it. With several server processes on one job store, which
includes `uvicorn --workers N`, another process may handle the request. The job
then disappears from the list, but its solve keeps running and using one of the
`SAMBA_MAX_CONCURRENT` places until it finishes or reaches its time limit.

## Job persistence

By default the job store is **in-process and non-persistent** — job records (and
in-flight solves) are lost on restart, and polling a `run_id` afterwards returns
404. For any deployment with auto-restart (k8s eviction, redeploy, OOM), set
`SAMBA_PERSIST_JOBS=1` (the Docker image does this by default). Job metadata is
then stored in a SQLite database at `SAMBA_RUN_DIR/jobs.db`; artifacts live under
`SAMBA_RUN_DIR`. Mount both on a persistent volume.

> Unfinished jobs are not resumed after a restart. The next server to start marks
> them `failed` with a message to submit them again. Several server processes may
> share one store: jobs that belong to a server that is still running are left
> alone. For this, each server that has run jobs keeps a small
> `jobs.db.<id>.lock` file, and a `jobs.db.<id>.lock-journal` file beside it, next
> to the database. It removes them when it stops, and the next server to start
> removes those of a crashed server. Do not delete them while servers are running.
>
> During a rolling upgrade from a version without these lock files, a new server
> marks jobs `failed` that an old server sharing the database is still running.

## Running without Docker

```bash
uv sync --all-extras
SAMBA_PERSIST_JOBS=1 uv run uvicorn samba_service.app:app --host 0.0.0.0 --port 8000
# or via the CLI:
SAMBA_PERSIST_JOBS=1 uv run samba serve
```

## Continuous integration

CI runs via GitHub Actions (`.github/workflows/`):

- **`ci.yml`** — on push / pull request: a backend matrix (Ubuntu on
  Python 3.11–3.14, Windows on 3.11–3.12) running ruff lint + format check, mypy, and the pytest suite
  (which includes the schema-export drift test); plus a **UI** job (generated-type
  drift gate, eslint, vue-tsc, vitest). Path-gated jobs check the Tauri crate,
  build these docs, and build the Docker image and query `/health`.
- **`goldens.yml`** — nightly (and on `samba/**` / `tests/goldens/**` changes):
  the golden-scenario benchmark suite.

Both are uv-based and cached.
