# Tomato Live — Food Delivery Dispatch & Live Tracking Backend

> **India AI Open Round 2 — Backend Build Challenge**  
> Production-style async FastAPI backend with idempotent orders, HMAC-signed payment webhooks, Redis GEO rider telemetry, ARQ background dispatch with transactional outbox, concurrency-safe row-locked offer acceptance, real-time SSE tracking, grounded Gemini AI support, Prometheus metrics, and a Render deployment blueprint.

---

## 1. Project Overview

Tomato Live models the core backend of a modern Indian food delivery platform (Swiggy/Zomato-style): customers place orders, payment providers confirm payment asynchronously via signed webhooks, kitchens accept/prepare meals, riders stream GPS coordinates every 5 seconds, a background worker dispatches offers to the nearest eligible riders with strict capacity guarantees, customers track orders in real time via SSE, and an AI support assistant answers order questions strictly grounded in live database/Redis tool outputs.

## 2. Problem Statement

Naive food delivery backends break under concurrency and retries: duplicate order checkouts, forged/replayed payment webhooks, lost dispatch jobs between DB commit and queue push, two riders winning the same order, riders exceeding capacity, database exhaustion from 5s GPS pings or open SSE connections, and hallucinated AI support replies. Tomato Live solves every one of these failure modes cleanly.

## 3. Features

- **JWT Auth & RBAC**: `customer`, `restaurant`, `rider`, `admin` roles with `bcrypt` hashing and row-level ownership checks.
- **Idempotent Orders & Server-Side Pricing**: required `Idempotency-Key`, SHA-256 canonical payload hash, replay vs `409 Conflict`, authoritative `Decimal` pricing.
- **Strict Order State Machine**: `PENDING_PAYMENT → PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED` (+ cancellation rules). `PENDING_PAYMENT → PLACED` only via verified payment webhook.
- **Signed Payment Webhooks**: raw-body constant-time `HMAC-SHA256`, replay timestamp window, `webhook_events` uniqueness, amount verification, late-payment-after-cancel protection.
- **High-Frequency Rider Telemetry**: Redis GEO (`riders:locations`) + ZSET heartbeats (`riders:last_seen`), 30s DB write throttling, 60s offline expiry & cleanup cron.
- **Transactional Outbox + ARQ Dispatch**: zero dispatch logic in HTTP handlers; `FOR UPDATE SKIP LOCKED` relay, 30s offer TTL, controlled exponential backoff, dead-letter queue (`FAILED` + admin replay).
- **Concurrency-Safe Offer Acceptance**: global lock order `Order → Rider → RiderOffer` (`SELECT FOR UPDATE`), atomic conditional SQL `UPDATE` (CAS), partial unique indexes, and `CHECK (active_order_count <= capacity)`.
- **Real-Time SSE Tracking**: `GET /api/orders/{id}/track` with Redis Pub/Sub (`order:{id}:tracking`), `Last-Event-ID` ring-buffer replay, 15s heartbeats, DB session closed pre-streaming.
- **Honest Stage-Aware ETA**: pluggable `DistanceProvider` (Haversine baseline with explicit `1.3×` detour factor & disclaimer — never falsely claims exact road routing).
- **Grounded AI Support & Delay Classification**: Gemini function calling with 5 read-only tools, deterministic fallback when Gemini is unavailable, and evidence-backed operational delay categorization.
- **Evaluation Harness, Rate Limiting & Metrics**: flag-gated `POST /api/eval/actors`, Redis fixed-window rate limiting (`429` + `Retry-After`), security headers, correlation IDs, redacted JSON logs, and Prometheus `GET /metrics`.

## 4. Architecture Diagram

```mermaid
flowchart TD
    Client["Clients / Evaluator"] --> API["FastAPI Web Service\n(CORS | Security Headers | Rate Limit | Metrics)"]
    API --> PG[("PostgreSQL 16\nACID | Locks | Outbox | Partial Unique Indexes")]
    API --> Redis[("Redis 7\nGEO | ZSET Heartbeats | Pub/Sub | Rate Limits")]
    Worker["ARQ Background Worker\n(Outbox Relay | Dispatch | 30s Expiry | Cleanup)"] --> PG
    Worker --> Redis
    API -.->|Optional Function Calling| Gemini["Gemini API\n(5 Read-Only Tools + Fallback)"]
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for sequence diagrams, ER diagram, locking strategy, and trade-offs.

## 5. Technology Stack

- **Python 3.12+**, **FastAPI**, **Uvicorn**
- **PostgreSQL 16**, **SQLAlchemy 2.0 (async)**, **asyncpg**, **Alembic**
- **Redis 7** (`redis.asyncio`: GEO, ZSET, List, Pub/Sub, INCR/EXPIRE), **ARQ**
- **Pydantic v2**, **PyJWT**, **bcrypt**, **HTTPX**
- **Pytest + `pytest-asyncio`**, **ReportLab** (Study PDF)
- **Docker Compose**, **GitHub Actions CI**, **Render Blueprint (`render.yaml`)**

## 6. Project Folder Structure

```text
app/
  api/routes/       # auth, restaurants, orders, payments, riders, support, admin, eval, metrics, health
  core/             # config, errors, logging, metrics, rate_limiter, redis, security, webhook_security
  db/               # base, session, types (JSONB/JSON variant)
  models/           # 11 SQLAlchemy 2.0 models + enums + mixins
  schemas/          # Pydantic v2 request/response contracts
  repositories/     # Pure async SQLAlchemy data access
  services/         # Auth, restaurant, order FSM, payment, location, dispatch, ETA, delay, Pub/Sub, AI
  workers/          # ARQ dispatch worker, outbox relay, offer expiry & stale-rider cleanup crons
  main.py           # App factory, middleware, lifespan hooks
alembic/versions/   # 0001_initial_schema, 0002_phase2_payments_dispatch, 0003_outbox_retry_fields
scripts/            # seed_db, e2e_demo, simulate_delivery, verify_live_infra, smoke_test_deployment, generate_study_pdf
tests/              # 65 unit/integration/concurrency/live-infra tests
docs/               # STUDY_GUIDE.md, INTERVIEW_QUESTIONS.md, TOMATO_LIVE_STUDY_GUIDE.pdf
.github/workflows/  # ci.yml (real PostgreSQL 16 + Redis 7 service containers)
Dockerfile
docker-compose.yml
render.yaml
requirements.txt
.env.example
```

## 7. Local Setup

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# For quick SQLite dev without Docker, set DATABASE_URL=sqlite+aiosqlite:///./local.db and REDIS_ENABLED=false
alembic upgrade head
python -m scripts.seed_db
uvicorn app.main:app --reload
```

Swagger UI: `http://localhost:8000/docs` | Health: `http://localhost:8000/health` | Metrics: `http://localhost:8000/metrics`

## 8. Docker Compose Setup

```bash
cp .env.example .env
docker compose up --build -d
python -m scripts.verify_live_infra
```

Starts `postgres:16-alpine`, `redis:7-alpine`, `api` (runs `alembic upgrade head` automatically), and `worker` (`arq app.workers.dispatch_worker.WorkerSettings`).

## 9. Environment Variables

See [.env.example](.env.example) for the complete list. Key production vars:
- `APP_ENV=production`, `DEBUG=false`
- `DATABASE_URL` (auto-normalizes `postgres://` / `postgresql://` → `postgresql+asyncpg://`)
- `REDIS_URL`, `REDIS_ENABLED=true`
- `JWT_SECRET_KEY` (strong 32+ byte random string)
- `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test`
- `ENABLE_EVAL_ENDPOINTS=true` (for challenge evaluator; **set `false` afterwards!**)
- `CORS_ORIGINS`, `GEMINI_API_KEY` (optional), `RATE_LIMIT_*`, `OUTBOX_MAX_ATTEMPTS=5`, `METRICS_ENABLED=true`

## 10. API Endpoint Documentation

| Method | Path | Auth / Role | Contract Notes |
|---|---|---|---|
| `GET` | `/health` | Public | DB + Redis health (`ok` / `degraded` / `unhealthy`) |
| `GET` | `/metrics` | Public | Prometheus exposition format |
| `POST` | `/api/auth/register` | Public | Creates `customer`, `restaurant`, or `rider` (`admin` blocked) |
| `POST` | `/api/auth/login` | Public | Returns JWT `access_token` |
| `GET` | `/api/auth/me` | Authenticated | Current user + profile IDs |
| `POST` | `/api/restaurants` | `restaurant`, `admin` | Create restaurant with menu |
| `GET` | `/api/restaurants` | Public | List active restaurants |
| `POST` | `/api/orders` | `customer` + `Idempotency-Key` | Returns `{id, status: PENDING_PAYMENT, total, ...}` |
| `GET` | `/api/orders/{id}` | Owner / assigned rider / `admin` | Order details + latest Redis rider location |
| `POST` | `/api/orders/{id}/status` | Role + owner scoped | Legal FSM transitions + outbox event on `READY` |
| `GET` | `/api/orders/{id}/track` | Customer owner / assigned rider / `admin` | SSE stream (`connected`, `location_update`, `status_update`, `eta_update`, `heartbeat`) |
| `POST` | `/api/payments/initiate` | `customer` / `admin` | Local/sandbox payment intent helper |
| `POST` | `/api/payments/webhook` | `X-Signature: t=<unix>,v1=<hex>` | Raw-body HMAC-SHA256 verification; `PENDING_PAYMENT → PLACED` |
| `POST` | `/api/riders/{id}/location` | `rider` (owner) / `admin` | `{lat, lng}` → Redis GEO + throttled DB sync |
| `GET` | `/api/riders/{id}/offers` | `rider` (owner) / `admin` | Exact contract: `{"offers": [{"offer_id", "order_id"}]}` |
| `POST` | `/api/riders/{id}/offers/{offerId}/accept` | `rider` (owner) | Row-locked atomic accept (`409 OFFER_EXPIRED` if stale) |
| `POST` | `/api/riders/{id}/offers/{offerId}/reject` | `rider` (owner) | Reject + queue retry via Outbox |
| `POST` | `/api/support/ask` | Authorized order party / `admin` | Gemini function calling (5 tools) + deterministic fallback |
| `GET` | `/api/admin/outbox/failed` | `admin` | Dead-letter/retrying outbox events |
| `POST` | `/api/admin/outbox/{id}/retry` | `admin` | Re-queue failed outbox event |
| `POST` | `/api/eval/actors` | Flag-gated (`404` if disabled) | Returns `{riders, restaurants, customers}` with real UUIDs & JWTs |

## 11. Authentication Instructions

Pass `Authorization: Bearer <JWT>` returned by `/api/auth/login`, `/api/auth/register`, or `/api/eval/actors`. All errors use:

```json
{"error": {"code": "ERROR_CODE", "message": "Human readable message"}}
```

## 12. Test Commands

```bash
# Full local suite (isolated SQLite + FakeRedis)
pytest

# Live PostgreSQL + Redis concurrency & Pub/Sub suite
LIVE_INFRA_TESTS=1 pytest tests/test_live_postgres_redis.py -v

# 18-step E2E smoke test
python -m scripts.e2e_demo

# Public deployment smoke test
python -m scripts.smoke_test_deployment --base-url https://your-service.onrender.com
```

## 13. Test Results (Local Verified)

- **Pytest (local isolated mode)**: `63 passed, 2 skipped, 0 failed, 0 warnings` (the 2 skipped tests require live PostgreSQL + Redis via `LIVE_INFRA_TESTS=1`, executed in GitHub Actions CI [.github/workflows/ci.yml](.github/workflows/ci.yml)).
- **E2E Demo (`scripts/e2e_demo.py`, embedded mode)**: `18/18 steps succeeded`.
- **Alembic migrations**: `0001 → 0002 → 0003` upgrade/downgrade round-trip passed on SQLite.

## 14. Evaluation Actor Endpoint Usage

When `ENABLE_EVAL_ENDPOINTS=true`:

```bash
curl -X POST http://localhost:8000/api/eval/actors \
  -H "Content-Type: application/json" \
  -d '{"riders":100,"restaurants":10,"customers":50,"near":{"lat":28.6139,"lng":77.2090},"rider_capacity":2}'
```

Returned `riders[].id`, `restaurants[].id`, and `customers[].id` match the exact domain entity IDs expected by all API endpoints, and returned `token` values authenticate those actors immediately.

## 15. Simulator Instructions

```bash
python -m scripts.simulate_delivery --orders 200 --riders 100 --restaurants 10 --customers 50 --capacity 2 --reject-rate 0.1
```

Measured locally in **embedded SQLite + FakeRedis mode**: `200/200` orders completed, `0` unassigned, `0` capacity violations, `0` duplicate assignments, `22` rejected offers retried, `p50=31.01 ms`, `p95=57.2 ms`, `max=96.55 ms`, elapsed `37.16s`. Run with `--base-url` against deployed PostgreSQL + Redis for real distributed throughput measurement.

## 16. Deployment Information (₹0-Cost Render Free Tier)

[render.yaml](render.yaml) uses **only free-tier Render resources** (no paid Background Worker instance, no card required):
1. `tomato-live-db` — Free PostgreSQL 16
2. `tomato-live-redis` — Free Key Value (Redis-compatible, `maxmemoryPolicy: noeviction` so queued ARQ dispatch jobs are not evicted)
3. `tomato-live-api` — Free Docker Web Service running **both** FastAPI (Uvicorn on `${PORT:-10000}`) and the ARQ background dispatch worker (`arq app.workers.dispatch_worker.WorkerSettings`) as separate supervised processes via [start_render_free.py](scripts/start_render_free.py).

How [start_render_free.py](scripts/start_render_free.py) works:
- Runs `alembic upgrade head` first (aborts startup cleanly if migrations fail).
- Launches both ARQ worker and Uvicorn sharing the exact same `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET_KEY`, and `PAYMENT_WEBHOOK_SECRET`.
- Logs failures loudly and shuts down the sibling process cleanly if either crashes — **never** silently restarts a broken process.
- Handles `SIGTERM`/`SIGINT` cleanly for Render deploys/sleep/restarts.
- Uses conservative `DB_POOL_SIZE=5` / `DB_MAX_OVERFLOW=5` so both processes share Free PostgreSQL connections safely.

**After evaluation**: change `ENABLE_EVAL_ENDPOINTS` to `false` in the Render dashboard and redeploy.

*(For separate always-on paid API + worker services, use [render.production.yaml](render.production.yaml). For local multi-container Docker Compose, use [docker-compose.yml](docker-compose.yml).)*

### Troubleshooting Render `502` (`x-render-routing: no-deploy`)
`x-render-routing: no-deploy` means Render's edge router has **no live healthy deployment** for the service yet (not necessarily an app bug). Verify in Render Dashboard:
1. Open the service **Events / Logs** tab and confirm the latest deploy is **Live** (not Failed, Building, or Canceled).
2. Confirm the blueprint/service is attached to branch `main` of `Kushmeshand/tomato-live`.
3. Check build logs for Docker/pip errors and startup logs for `migrations_complete` → `supervisor_ready` (or `alembic` errors if DB is unreachable).
4. Confirm `DATABASE_URL` and `REDIS_URL` are linked from `tomato-live-db` and `tomato-live-redis` in the same region.
5. Verify `/health` returns HTTP `200` (`503` indicates PostgreSQL is unreachable).

## 17. Known Limitations

- **Render Free Tier Limitations**:
  - Free Web Services **spin down after ~15 minutes of inactivity**; the first request triggers a ~30–60s cold start, and **ARQ background crons (`publish_outbox_events`, `sweep_expired_offers`, `cleanup_stale_riders`) pause while the container is asleep**. Any pending outbox events remain safely persisted in PostgreSQL and are picked up automatically when the service wakes.
  - Free PostgreSQL databases **expire 30 days after creation** unless upgraded.
  - Free Key Value (Redis) instances are **ephemeral (no disk persistence)** — live GPS cache and Pub/Sub state reset on restart, while authoritative orders/offers/outbox survive in PostgreSQL.
  - Running API + ARQ worker in one Free container shares 512 MB RAM and CPU (fine for evaluation/demos; separate worker service is recommended for heavy production traffic).
- Docker is not installed on the local Windows dev machine, so live multi-container PostgreSQL/Redis verification runs via GitHub Actions CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)).
- ETA uses a Haversine straight-line baseline with a `1.3×` heuristic detour factor rather than live road routing/traffic.
- Live Gemini API calls require `GEMINI_API_KEY`; without it, deterministic tool-grounded fallback runs automatically.
- Metrics are in-process per worker (multi-worker deployments should export to Prometheus/OTel).

## 18. AI Usage Log

Built interactively across 5 structured phases using Antigravity (Gemini) for architecture design, FastAPI/SQLAlchemy/ARQ/Redis implementation, Alembic migrations, test authoring, security hardening, CI/Render configuration, and Hinglish + English study documentation. Every code path was verified via automated tests (`63 passed, 2 skipped` locally), migration round-trips, OpenAPI contract auditing, E2E smoke test (`18/18`), and the 200-order embedded simulator.

---

## Study Guide PDF

Printable complete guide covering Phases 1–5 (with diagrams, Hinglish + English explanations, and interview Q&A):  
**`docs/TOMATO_LIVE_STUDY_GUIDE.pdf`** — regenerate anytime with `python scripts/generate_study_pdf.py`.
