# Tomato Live — Architecture (Phase 1)

## 1. High-Level Layered Architecture

Tomato Live strictly separates HTTP handling, business logic, data access, and persistence so every layer can be tested and evolved independently.

```mermaid
flowchart TD
    Client["Client Apps (Customer / Restaurant / Rider / Admin)"]
    FastAPI["FastAPI Application (app/main.py)\nCORS | Lifespan | Global Error Handlers"]
    Routes["API Routes (app/api/routes/*)\nRequest Validation & HTTP Mapping"]
    Deps["Auth & RBAC Dependencies (app/api/deps.py)\nJWT Verification & Role Enforcement"]
    Services["Service Layer (app/services/*)\nBusiness Logic | Idempotency | Pricing | State Machine"]
    Repos["Repository Layer (app/repositories/*)\nSQLAlchemy 2.0 Async Queries"]
    PG[("PostgreSQL 16\nUsers, Orders, Payments, Idempotency")]
    Redis[("Redis 7\nHealth Ready (Dispatch/GPS in Phase 2+)")]

    Client -->|HTTP / JSON + JWT + Idempotency-Key| FastAPI
    FastAPI --> Routes
    Routes --> Deps
    Deps --> Services
    Routes --> Services
    Services --> Repos
    Repos -->|asyncpg| PG
    FastAPI -->|redis.asyncio| Redis
```

**Strict rule**: Route handlers contain **zero** business logic or SQL queries. They parse HTTP inputs/headers, call a service, and return a typed Pydantic response.

---

## 2. Authentication & RBAC Flow

```mermaid
sequenceDiagram
    participant C as Client
    participant A as /api/auth
    participant S as AuthService
    participant DB as PostgreSQL
    participant P as Protected Endpoint

    C->>A: POST /api/auth/login (email, password)
    A->>S: login(payload)
    S->>DB: SELECT user BY email
    DB-->>S: User(password_hash, role, is_active)
    S->>S: bcrypt.checkpw(password, hash)
    S->>S: jwt.encode({sub, role, iat, nbf, exp, type="access"})
    S-->>C: 200 OK {access_token, token_type: "bearer", user}

    C->>P: GET /api/orders/{id} (Authorization: Bearer <token>)
    P->>P: decode_access_token() + verify signature & expiry
    P->>DB: Load User by sub UUID
    P->>P: Check role + row-level ownership
    P-->>C: 200 OK (OrderResponse) or 401/403 Standard Error JSON
```

- Password hashing uses **bcrypt** directly (cost factor 12, random per-password salt) to avoid legacy `passlib` compatibility issues on Python 3.12+.
- Public registration explicitly rejects `role="admin"` (`403 ADMIN_REGISTRATION_FORBIDDEN`).
- Row-level authorization guarantees a customer can only read their own order, a restaurant owner only orders for their restaurant, and a rider only orders assigned to them.

---

## 3. Order Creation & Idempotency Flow

```mermaid
sequenceDiagram
    participant C as Customer
    participant API as POST /api/orders
    participant OS as OrderService
    participant DB as PostgreSQL

    C->>API: POST /api/orders + Idempotency-Key + Bearer JWT
    API->>API: Verify CUSTOMER role & Idempotency-Key present
    API->>OS: create_order(user, payload, key)
    OS->>OS: Compute SHA-256 hash of canonical payload
    OS->>DB: Lookup (user_id, "POST /api/orders", key)

    alt Existing key with SAME request_hash
        DB-->>OS: Stored IdempotencyRecord
        OS-->>C: Original status (201) + original body + X-Idempotency-Replayed: true
    else Existing key with DIFFERENT request_hash
        DB-->>OS: Stored IdempotencyRecord
        OS-->>C: 409 Conflict (IDEMPOTENCY_CONFLICT)
    else New key
        OS->>DB: Fetch Restaurant & authoritative menu catalog
        OS->>OS: Validate items & availability; compute Decimal total server-side
        OS->>DB: BEGIN TX -> Insert Order (PENDING_PAYMENT), OrderItems, Payment (PENDING), IdempotencyRecord -> COMMIT
        OS-->>C: 201 Created {id, status: PENDING_PAYMENT, total, ...}
    end
```

### Race-Condition Protection
If two identical requests arrive at the exact same millisecond, both might miss the initial `SELECT`. The database enforces `UNIQUE (user_id, endpoint, idempotency_key)`:
- The winning transaction commits.
- The losing transaction hits `IntegrityError`, rolls back cleanly, re-reads the committed record, compares `request_hash`, and either replays the original order or returns `409 Conflict`.

### Server-Side Total Integrity
- Client-submitted `total` or item `price`/`unit_price` fields are silently ignored (`ConfigDict(extra="ignore")`).
- Every line total and order total is computed using Python `Decimal` rounded with `ROUND_HALF_UP` to 2 decimal places (`Numeric(12, 2)` in PostgreSQL).

---

## 4. Order State Machine

```mermaid
stateDiagram-v2
    [*] --> PENDING_PAYMENT: POST /api/orders
    PENDING_PAYMENT --> PLACED: Internal Payment Workflow ONLY (Prompt 2)
    PENDING_PAYMENT --> CANCELLED: Customer owner / Admin
    PLACED --> ACCEPTED: Restaurant owner / Admin (requires CAPTURED payment)
    PLACED --> CANCELLED: Customer owner / Restaurant owner / Admin
    ACCEPTED --> READY: Restaurant owner / Admin
    ACCEPTED --> CANCELLED: Restaurant owner / Admin
    READY --> PICKED_UP: Assigned Rider / Admin
    READY --> CANCELLED: Admin only
    PICKED_UP --> DELIVERED: Assigned Rider / Admin
    DELIVERED --> [*]
    CANCELLED --> [*]
```

- `POST /api/orders/{id}/status` **never** allows `PENDING_PAYMENT → PLACED` or `PENDING_PAYMENT → ACCEPTED`. Both return `409 PAYMENT_REQUIRED`.
- Any transition not in `ALLOWED_TRANSITIONS` returns `409 INVALID_STATE_TRANSITION`.
- Unauthorized roles or non-owners return `403 FORBIDDEN`.
- Every transition stamps its dedicated UTC lifecycle column (`accepted_at`, `ready_at`, `picked_up_at`, `delivered_at`, `cancelled_at`).

---

## 5. Database Relationships (ER Diagram)

```mermaid
erDiagram
    users ||--o| customers : "has profile"
    users ||--o| riders : "has profile"
    users ||--o{ restaurants : "owns"
    users ||--o{ idempotency_records : "scopes keys"

    customers ||--o{ orders : "places"
    restaurants ||--o{ orders : "receives"
    riders ||--o{ orders : "delivers (nullable)"

    orders ||--|{ order_items : "contains"
    orders ||--o{ payments : "has attempts"
    orders ||--o{ idempotency_records : "linked result"

    users {
        uuid id PK
        string email UK
        string full_name
        string password_hash
        enum role
        bool is_active
        timestamptz created_at
        timestamptz updated_at
    }
    customers {
        uuid id PK
        uuid user_id FK,UK
        string phone
        string default_address
        float default_latitude
        float default_longitude
    }
    restaurants {
        uuid id PK
        uuid owner_id FK
        string name
        string slug UK
        string address
        float latitude
        float longitude
        bool is_active
        jsonb menu
    }
    riders {
        uuid id PK
        uuid user_id FK,UK
        int capacity
        int active_order_count
        bool is_online
        timestamptz last_seen
        float current_latitude
        float current_longitude
        string vehicle_number
    }
    orders {
        uuid id PK
        uuid customer_id FK
        uuid restaurant_id FK
        uuid rider_id FK
        enum status
        enum payment_status
        numeric total
        string currency
        string delivery_address
        float delivery_latitude
        float delivery_longitude
        timestamptz placed_at
        timestamptz accepted_at
        timestamptz ready_at
        timestamptz picked_up_at
        timestamptz delivered_at
        timestamptz cancelled_at
    }
    order_items {
        uuid id PK
        uuid order_id FK
        string menu_item_id
        string item_name
        numeric unit_price
        int quantity
        numeric line_total
    }
    payments {
        uuid id PK
        uuid order_id FK
        string provider
        string provider_payment_id UK
        numeric amount
        string currency
        enum status
        string idempotency_key UK
    }
    idempotency_records {
        uuid id PK
        uuid user_id FK
        string endpoint
        string idempotency_key
        string request_hash
        int response_status
        jsonb response_body
        uuid order_id FK
        timestamptz expires_at
    }
```

---

## 6. Key Design Decisions & Trade-Offs

| Decision | Chosen Approach | Trade-Off / Upgrade Path |
|----------|----------------|--------------------------|
| Money storage | `Numeric(12, 2)` + Python `Decimal` | Avoids float rounding bugs; integer paise is also viable for payment gateways. |
| Enum columns | `Enum(..., native_enum=False)` (VARCHAR + CHECK) | Easier Alembic migrations & SQLite test compatibility vs slightly larger row footprint than PG native ENUM. |
| Menu catalog | `JSONB` column on `restaurants` | Keeps Phase 1 strictly to 8 core tables; normalize to `menu_items` table when modifiers/search are needed. |
| Idempotency scope | `UNIQUE(user_id, endpoint, idempotency_key)` | Prevents cross-user key collisions; add periodic cleanup job for expired records. |
| Passwords | `bcrypt` directly (12 rounds) | Zero `passlib` bugs on modern Python; Argon2id is a great future upgrade. |
| Redis dependency | Graceful health degradation | API stays healthy for DB-backed routes even if Redis restarts; Phase 2+ will rely on Redis for GEO/locks/pub-sub. |


---

## 7. Phase 4 Extensions (Eval Harness, Security, Rate Limiting & Metrics)

- **Evaluation Actor Factory (`POST /api/eval/actors`)**: Strictly returns `404` unless `ENABLE_EVAL_ENDPOINTS=true`. Generates real DB-backed riders (seeded into Redis GEO + `riders:last_seen`), restaurants (with valid default menu items), and customers with signed JWT tokens matching the exact challenge contract.
- **Redis Rate Limiting (`app/core/rate_limiter.py`)**: Atomic fixed-window `INCR` + `EXPIRE` keys (`rl:{scope}:{identifier}:{bucket}`), returning `429 RATE_LIMITED` with `Retry-After`. Fails open with structured warning if Redis blips so legitimate traffic isn't dropped. `rider_location` allows `60/min` (5× headroom over 5s GPS pings).
- **Security Hardening**: Security response headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`), startup warning for default dev secrets when `APP_ENV=production`, correlation ID propagation (`X-Request-ID`), and sensitive key redaction in JSON logs.
- **Outbox Reliability & Dead-Letter Queue (`0003_outbox_retry_fields`)**: Failed publishes apply exponential backoff via `next_retry_at` (`5s → 10s → 20s → 40s → 80s`). After `OUTBOX_MAX_ATTEMPTS=5`, events move to `FAILED` (dead-letter), visible at `GET /api/admin/outbox/failed` and replayable via `POST /api/admin/outbox/{id}/retry`.
- **Prometheus Metrics (`GET /metrics`)**: Dependency-free exposition registry tracking HTTP count/duration histograms, dispatch jobs/failures, offers created/expired, rider assignments, webhook outcomes, and active SSE connections.


---

## 8. Why This Architecture Handles High-Frequency GPS & Async Dispatch

1. **Decoupled Hot Path vs Source of Truth**: 100+ riders pinging every 5s hit only **2 compact Redis keys** (`riders:locations` GEO + `riders:last_seen` ZSET) via pipelined `O(log N)` RAM operations; PostgreSQL writes are throttled to every 30s (or offline→online transition), cutting DB write pressure by ~83%.
2. **Non-Blocking HTTP Lifecycle**: `POST /api/orders/{id}/status` (`READY`) returns immediately after committing an `OutboxEvent` inside the same ACID transaction — dispatch retries, geo searches, and 30s offer timers run completely outside the API server in independent ARQ workers.
3. **Failure Recovery**: Dead-lettered outbox events (`FAILED` after 5 exponential retries) remain inspectable and replayable; `sweep_expired_offers` cron recovers timed-out offers missed during worker restarts.
4. **Connection Pool Protection**: SSE tracking streams snapshot once, close the DB session immediately, and fan out exclusively via Redis Pub/Sub (`order:{id}:tracking`) with bounded replay history for `Last-Event-ID`.
5. **Deployment Topology (`docker-compose.yml` vs ₹0 `render.yaml`)**:
   - Local/production Docker Compose runs `api` and `worker` as separate containers for independent horizontal scaling.
   - Because Render does not offer a free Background Worker tier, [render.yaml](render.yaml) deploys a **₹0-cost stack** (Free PostgreSQL 16 + Free Key Value with `noeviction` + Free Docker Web Service) running **both** Uvicorn and the ARQ worker as separate supervised child processes inside one container via [scripts/start_render_free.py](scripts/start_render_free.py).
   - **Trade-offs & free-tier caveats**: Both processes share 512 MB RAM/CPU and `DB_POOL_SIZE=5` (`DB_MAX_OVERFLOW=5`), the web service sleeps after ~15 min idle (pausing ARQ crons until wake-up, though outbox events remain durable in PostgreSQL), free PostgreSQL expires after 30 days, and free Key Value is ephemeral. Neither child is silently restarted on crash — failures log loudly and tear down the sibling process cleanly with a non-zero exit code.
