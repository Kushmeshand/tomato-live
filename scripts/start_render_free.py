"""Supervised dual-process launcher for ₹0 Render Free Web Service deployment.

Runs database migrations (optional), then starts both:
  1. ARQ background dispatch worker (`arq app.workers.dispatch_worker.WorkerSettings`)
  2. FastAPI Uvicorn web server (`uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000}`)

Both processes inherit identical environment variables (DATABASE_URL, REDIS_URL,
JWT_SECRET_KEY, PAYMENT_WEBHOOK_SECRET, etc.). Neither process is silently restarted:
if either exits unexpectedly, the supervisor logs the failure clearly, cleanly shuts
down the sibling process, and exits non-zero so the platform reports and handles it.

Usage:
    python -m scripts.start_render_free
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from typing import Any


def _log(level: str, message: str, **fields: Any) -> None:
    payload: dict[str, Any] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "level": level,
        "logger": "tomato_live.supervisor",
        "message": message,
        **fields,
    }
    print(json.dumps(payload, default=str, ensure_ascii=True), flush=True)


def run_migrations(cmd: list[str] | None = None) -> int:
    """Run Alembic migrations synchronously before starting API or worker."""
    migration_cmd = cmd or [sys.executable, "-m", "alembic", "upgrade", "head"]
    _log("INFO", "Running database migrations before starting processes", event="migrations_start", command=" ".join(migration_cmd))
    result = subprocess.run(migration_cmd, check=False)
    if result.returncode != 0:
        _log(
            "ERROR",
            "Database migrations failed; aborting startup without starting API or worker",
            event="migrations_failed",
            exit_code=result.returncode,
        )
    else:
        _log("INFO", "Database migrations completed successfully", event="migrations_complete")
    return result.returncode


def terminate_process(
    name: str,
    proc: subprocess.Popen[Any],
    *,
    grace_seconds: float,
) -> None:
    """Send SIGTERM (or terminate on Windows) and force-kill only after grace period."""
    if proc.poll() is not None:
        return
    _log("INFO", f"Sending terminate signal to {name}", event="process_terminating", process=name, pid=proc.pid)
    try:
        proc.terminate()
    except OSError:
        return

    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            _log("INFO", f"{name} exited cleanly", event="process_stopped", process=name, pid=proc.pid, exit_code=proc.returncode)
            return
        time.sleep(0.1)

    _log("WARNING", f"{name} did not exit within grace period; sending kill signal", event="process_killing", process=name, pid=proc.pid)
    try:
        proc.kill()
        proc.wait(timeout=5)
    except Exception:
        pass
    _log("WARNING", f"{name} force-stopped", event="process_killed", process=name, pid=proc.pid, exit_code=proc.returncode)


def run_supervisor(
    *,
    api_cmd: list[str] | None = None,
    worker_cmd: list[str] | None = None,
    migration_cmd: list[str] | None = None,
    skip_migrations: bool = False,
    poll_interval_seconds: float = 0.5,
    shutdown_timeout_seconds: float = 15.0,
) -> int:
    """Start, supervise, and cleanly shut down the FastAPI and ARQ worker processes."""
    port = os.getenv("PORT", "10000")
    effective_api_cmd = api_cmd or [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "0.0.0.0",
        "--port",
        port,
    ]
    effective_worker_cmd = worker_cmd or [
        sys.executable,
        "-m",
        "arq",
        "app.workers.dispatch_worker.WorkerSettings",
    ]

    if not skip_migrations:
        mig_rc = run_migrations(migration_cmd)
        if mig_rc != 0:
            return mig_rc

    # Share the exact same environment dictionary across both supervised children.
    shared_env = os.environ.copy()

    shutdown_requested = False
    received_signal: str | None = None

    def _handle_signal(signum: int, _frame: Any) -> None:
        nonlocal shutdown_requested, received_signal
        received_signal = signal.Signals(signum).name if signum in signal.Signals._value2member_map_ else str(signum)
        shutdown_requested = True

    old_sigterm = signal.getsignal(signal.SIGTERM)
    old_sigint = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    processes: dict[str, subprocess.Popen[Any]] = {}
    exit_code = 0

    try:
        _log("INFO", "Starting ARQ background dispatch worker", event="process_starting", process="arq_worker", command=" ".join(effective_worker_cmd))
        processes["arq_worker"] = subprocess.Popen(effective_worker_cmd, env=shared_env)

        _log("INFO", "Starting FastAPI Uvicorn web server", event="process_starting", process="api_server", command=" ".join(effective_api_cmd), port=port)
        processes["api_server"] = subprocess.Popen(effective_api_cmd, env=shared_env)

        _log(
            "INFO",
            "Both supervised processes started",
            event="supervisor_ready",
            arq_worker_pid=processes["arq_worker"].pid,
            api_server_pid=processes["api_server"].pid,
            port=port,
        )

        while True:
            if shutdown_requested:
                _log(
                    "INFO",
                    "Shutdown signal received; stopping both processes cleanly",
                    event="supervisor_shutdown_requested",
                    signal=received_signal,
                )
                exit_code = 0
                break

            failed: tuple[str, int] | None = None
            for name, proc in processes.items():
                rc = proc.poll()
                if rc is not None:
                    failed = (name, rc)
                    break

            if failed is not None:
                failed_name, failed_rc = failed
                _log(
                    "ERROR",
                    f"Supervised process '{failed_name}' exited unexpectedly; not restarting silently — shutting down sibling process",
                    event="process_crashed",
                    process=failed_name,
                    exit_code=failed_rc,
                    pid=processes[failed_name].pid,
                )
                exit_code = failed_rc if failed_rc != 0 else 1
                break

            time.sleep(poll_interval_seconds)
    finally:
        for name, proc in processes.items():
            terminate_process(name, proc, grace_seconds=shutdown_timeout_seconds)
        signal.signal(signal.SIGTERM, old_sigterm)
        signal.signal(signal.SIGINT, old_sigint)
        _log("INFO", "Supervisor shutdown complete", event="supervisor_exited", exit_code=exit_code)

    return exit_code


def main() -> int:
    skip_migrations = os.getenv("RUN_MIGRATIONS_ON_START", "true").lower() in {"0", "false", "no"}
    shutdown_timeout = float(os.getenv("SUPERVISOR_SHUTDOWN_TIMEOUT_SECONDS", "15"))
    return run_supervisor(
        skip_migrations=skip_migrations,
        shutdown_timeout_seconds=shutdown_timeout,
    )


if __name__ == "__main__":
    raise SystemExit(main())
