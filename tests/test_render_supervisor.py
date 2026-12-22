from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.start_render_free import run_supervisor

ROOT = Path(__file__).resolve().parent.parent


def test_render_yaml_uses_only_free_services_and_combined_supervisor() -> None:
    data = yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))

    # PostgreSQL 16 free
    databases = data.get("databases", [])
    assert len(databases) == 1
    assert databases[0]["name"] == "tomato-live-db"
    assert databases[0]["plan"] == "free"
    assert str(databases[0]["postgresMajorVersion"]) == "16"

    services = data.get("services", [])
    # No separate paid worker service!
    assert all(s["type"] != "worker" for s in services)
    # Every single service MUST be plan: free (zero paid services)
    assert all(s["plan"] == "free" for s in services)

    kv_services = [s for s in services if s["type"] == "keyvalue"]
    assert len(kv_services) == 1
    assert kv_services[0]["name"] == "tomato-live-redis"
    assert kv_services[0]["maxmemoryPolicy"] == "noeviction"

    web_services = [s for s in services if s["type"] == "web"]
    assert len(web_services) == 1
    web = web_services[0]
    assert web["runtime"] == "docker"
    assert web["healthCheckPath"] == "/health"
    assert "scripts.start_render_free" in web["dockerCommand"]

    env_keys = {entry["key"]: entry for entry in web["envVars"]}
    for required_key in (
        "APP_ENV",
        "DEBUG",
        "ENABLE_EVAL_ENDPOINTS",
        "PAYMENT_WEBHOOK_SECRET",
        "JWT_SECRET_KEY",
        "DATABASE_URL",
        "REDIS_URL",
    ):
        assert required_key in env_keys, f"Missing env var {required_key} in render.yaml"

    assert env_keys["APP_ENV"]["value"] == "production"
    assert env_keys["DEBUG"]["value"] == "false"
    assert env_keys["ENABLE_EVAL_ENDPOINTS"]["value"] == "true"
    assert env_keys["PAYMENT_WEBHOOK_SECRET"]["value"] == "whsec_aiopen_r2_test"


def test_supervisor_aborts_if_migrations_fail(capsys: pytest.CaptureFixture[str]) -> None:
    rc = run_supervisor(
        migration_cmd=[sys.executable, "-c", "import sys; sys.exit(42)"],
        api_cmd=[sys.executable, "-c", "import time; time.sleep(10)"],
        worker_cmd=[sys.executable, "-c", "import time; time.sleep(10)"],
        skip_migrations=False,
    )
    assert rc == 42
    out = capsys.readouterr().out
    assert "migrations_failed" in out
    assert "supervisor_ready" not in out


def test_supervisor_stops_api_and_logs_loudly_when_worker_crashes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = run_supervisor(
        worker_cmd=[sys.executable, "-c", "import sys, time; time.sleep(0.3); sys.exit(7)"],
        api_cmd=[sys.executable, "-c", "import time; time.sleep(30)"],
        skip_migrations=True,
        poll_interval_seconds=0.1,
        shutdown_timeout_seconds=5.0,
    )
    assert rc == 7
    events = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines() if line.strip()]
    crashed = [e for e in events if e.get("event") == "process_crashed"]
    assert len(crashed) == 1
    assert crashed[0]["process"] == "arq_worker"
    assert crashed[0]["exit_code"] == 7
    assert any(e.get("event") == "process_terminating" and e.get("process") == "api_server" for e in events)
    # Must NEVER silently restart the crashed process!
    starts = [e for e in events if e.get("event") == "process_starting" and e.get("process") == "arq_worker"]
    assert len(starts) == 1


def test_supervisor_stops_worker_and_logs_loudly_when_api_crashes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = run_supervisor(
        worker_cmd=[sys.executable, "-c", "import time; time.sleep(30)"],
        api_cmd=[sys.executable, "-c", "import sys, time; time.sleep(0.3); sys.exit(9)"],
        skip_migrations=True,
        poll_interval_seconds=0.1,
        shutdown_timeout_seconds=5.0,
    )
    assert rc == 9
    events = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines() if line.strip()]
    crashed = [e for e in events if e.get("event") == "process_crashed"]
    assert len(crashed) == 1
    assert crashed[0]["process"] == "api_server"
    assert crashed[0]["exit_code"] == 9
    assert any(e.get("event") == "process_terminating" and e.get("process") == "arq_worker" for e in events)


def test_supervisor_shares_identical_env_vars_with_both_children(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://shared:pw@db:5432/tl")
    monkeypatch.setenv("REDIS_URL", "redis://shared-redis:6379/0")
    monkeypatch.setenv("JWT_SECRET_KEY", "shared-jwt-secret-key-32bytes-minimum")
    monkeypatch.setenv("PAYMENT_WEBHOOK_SECRET", "whsec_shared_test")

    api_dump = tmp_path / "api_env.json"
    worker_dump = tmp_path / "worker_env.json"

    dump_code = (
        "import json, os, sys, time; "
        "keys = ['DATABASE_URL', 'REDIS_URL', 'JWT_SECRET_KEY', 'PAYMENT_WEBHOOK_SECRET']; "
        "open(sys.argv[1], 'w').write(json.dumps({k: os.environ.get(k) for k in keys})); "
        "time.sleep(0.4)"
    )

    rc = run_supervisor(
        api_cmd=[sys.executable, "-c", dump_code, str(api_dump)],
        worker_cmd=[sys.executable, "-c", dump_code, str(worker_dump)],
        skip_migrations=True,
        poll_interval_seconds=0.1,
        shutdown_timeout_seconds=5.0,
    )
    # Normal clean exit after 0.4s is treated as unexpected exit -> non-zero exit code 1
    assert rc == 1
    api_env = json.loads(api_dump.read_text(encoding="utf-8"))
    worker_env = json.loads(worker_dump.read_text(encoding="utf-8"))
    assert api_env == worker_env
    assert api_env["DATABASE_URL"] == "postgresql+asyncpg://shared:pw@db:5432/tl"
    assert api_env["REDIS_URL"] == "redis://shared-redis:6379/0"
    assert api_env["JWT_SECRET_KEY"] == "shared-jwt-secret-key-32bytes-minimum"
    assert api_env["PAYMENT_WEBHOOK_SECRET"] == "whsec_shared_test"
