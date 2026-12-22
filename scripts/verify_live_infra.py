"""End-to-end live verification script for Docker Compose (PostgreSQL + Redis + API + ARQ worker).

Run after `docker compose up --build -d`:
    python -m scripts.verify_live_infra
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys


def main() -> int:
    pg_url = os.getenv("POSTGRES_TEST_URL", "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato_live")
    redis_url = os.getenv("REDIS_TEST_URL", "redis://localhost:6379/0")

    print("1/3 Running Alembic migrations against PostgreSQL...")
    env = dict(os.environ)
    env["DATABASE_URL"] = pg_url
    mig = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env)
    if mig.returncode != 0:
        print("FAILED: Alembic migration failed.")
        return mig.returncode

    print("2/3 Running live PostgreSQL + Redis concurrency & Pub/Sub pytest suite...")
    env["LIVE_INFRA_TESTS"] = "1"
    env["POSTGRES_TEST_URL"] = pg_url
    env["REDIS_TEST_URL"] = redis_url
    tests = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_live_postgres_redis.py", "-v"],
        env=env,
    )
    if tests.returncode != 0:
        print("FAILED: Live infra pytest failed.")
        return tests.returncode

    print("3/3 Checking Redis ping...")
    async def _ping() -> None:
        from redis.asyncio import Redis

        r = Redis.from_url(redis_url)
        try:
            ok = await r.ping()
            print(f"Redis PING: {ok}")
        finally:
            await r.aclose()

    asyncio.run(_ping())
    print("SUCCESS: Live PostgreSQL + Redis verification passed!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
