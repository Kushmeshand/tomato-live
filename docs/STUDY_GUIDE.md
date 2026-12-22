# Tomato Live — Complete Study Guide (Phase 1: Backend Foundation)

> **Language**: Beginner-friendly **Hinglish + English**  
> **Goal**: India AI Open Round 2 ke liye sirf code chalana nahi, balki har ek backend concept ko **under the hood** samajhna!

---

## Table of Contents

1. [Architecture Overview & Diagrams](#1-architecture-overview--diagrams)
2. [FastAPI & Async Architecture](#2-fastapi--async-architecture)
3. [Layered Architecture (Routes → Services → Repositories)](#3-layered-architecture-routes--services--repositories)
4. [PostgreSQL, SQLAlchemy 2.0 & Relational Modeling](#4-postgresql-sqlalchemy-20--relational-modeling)
5. [Alembic Migrations](#5-alembic-migrations)
6. [Redis Foundation](#6-redis-foundation)
7. [Password Hashing (bcrypt) & JWT Authentication](#7-password-hashing-bcrypt--jwt-authentication)
8. [Role-Based Access Control (RBAC) & Row-Level Ownership](#8-role-based-access-control-rbac--row-level-ownership)
9. [Consistent Error Handling](#9-consistent-error-handling)
10. [Idempotency Keys (Duplicate Request Safety)](#10-idempotency-keys-duplicate-request-safety)
11. [Server-Side Total Calculation & Decimal Precision](#11-server-side-total-calculation--decimal-precision)
12. [Order State Machine (Finite State Machine)](#12-order-state-machine-finite-state-machine)
13. [Automated Testing with Pytest + HTTPX](#13-automated-testing-with-pytest--httpx)
14. [Docker & Docker Compose](#14-docker--docker-compose)

---

## 1. Architecture Overview & Diagrams

### 1.1 Backend Architecture
```mermaid
flowchart TD
    Client["Client (Customer / Restaurant / Rider / Admin)"]
    App["FastAPI App (app/main.py)\nCORS + Global Error Handlers + Lifespan"]
    Routes["API Routes (app/api/routes/*)"]
    Deps["Deps (JWT + RBAC)"]
    Services["Services (Business Logic + FSM + Idempotency)"]
    Repos["Repositories (SQLAlchemy Async Queries)"]
    DB[("PostgreSQL 16")]
    Redis[("Redis 7")]

    Client --> App --> Routes --> Deps --> Services --> Repos --> DB
    App --> Redis
```

### 1.2 Authentication Flow
```mermaid
sequenceDiagram
    participant C as Client
    participant A as POST /api/auth/login
    participant DB as PostgreSQL
    participant P as Protected API
    C->>A: email + password
    A->>DB: Fetch user by email
    A->>A: bcrypt.checkpw()
    A-->>C: Signed JWT (sub, role, exp)
    C->>P: Authorization: Bearer <JWT>
    P->>P: Verify signature + expiry
    P->>DB: Load user & check role/ownership
    P-->>C: 200 OK or 401/403
```

### 1.3 Order Creation Flow (Idempotency + Server Total)
```mermaid
sequenceDiagram
    participant C as Customer
    participant API as POST /api/orders
    participant S as OrderService
    participant DB as PostgreSQL
    C->>API: Payload + Idempotency-Key + JWT
    API->>S: Validate role & key
    S->>S: SHA-256 hash canonical payload
    S->>DB: Check (user_id, endpoint, key)
    alt Same key + same hash
        S-->>C: Original order (X-Idempotency-Replayed: true)
    else Same key + different hash
        S-->>C: 409 IDEMPOTENCY_CONFLICT
    else New key
        S->>DB: Load restaurant menu & compute Decimal total
        S->>DB: Atomic TX: Order + OrderItems + Payment + IdempotencyRecord
        S-->>C: 201 Created (PENDING_PAYMENT)
    end
```

### 1.4 Order State Machine
```mermaid
stateDiagram-v2
    [*] --> PENDING_PAYMENT
    PENDING_PAYMENT --> PLACED: Payment Workflow Only (Prompt 2)
    PENDING_PAYMENT --> CANCELLED: Customer / Admin
    PLACED --> ACCEPTED: Restaurant / Admin (CAPTURED only)
    PLACED --> CANCELLED: Customer / Restaurant / Admin
    ACCEPTED --> READY: Restaurant / Admin
    ACCEPTED --> CANCELLED: Restaurant / Admin
    READY --> PICKED_UP: Assigned Rider / Admin
    READY --> CANCELLED: Admin
    PICKED_UP --> DELIVERED: Assigned Rider / Admin
    DELIVERED --> [*]
    CANCELLED --> [*]
```

### 1.5 Database Relationships
```mermaid
erDiagram
    users ||--o| customers : "1:1"
    users ||--o| riders : "1:1"
    users ||--o{ restaurants : "1:N"
    users ||--o{ idempotency_records : "1:N"
    customers ||--o{ orders : "1:N"
    restaurants ||--o{ orders : "1:N"
    riders ||--o{ orders : "1:N (nullable)"
    orders ||--|{ order_items : "1:N"
    orders ||--o{ payments : "1:N"
    orders ||--o{ idempotency_records : "0:N"
```

---

## 2. FastAPI & Async Architecture

- **Definition**: FastAPI ek modern, high-performance Python web framework hai jo ASGI (Uvicorn) aur Pydantic v2 type hints par based hai.
- **Why it is needed**: Food delivery apps mein hazaaron concurrent I/O calls hoti hain (DB queries, Redis lookups, payment webhooks). Async handlers event loop ko block kiye bina multiple requests serve karte hain.
- **Internal working**: Jab route `await session.execute(stmt)` call karta hai, Python ka `asyncio` event loop us thread ko free kar deta hai aur doosri incoming request ko process karta hai jab tak PostgreSQL response wapas nahi bhejta.
- **Real-world example**: Ek waiter (event loop) jo ek table ka order kitchen ko dekar wahi khada nahi rehta — tab tak doosri table ka order le leta hai!
- **Actual code explanation (`app/main.py`)**:
  - `create_app()` application factory pattern follow karta hai (tests mein clean isolated app instances banana easy hota hai).
  - `@asynccontextmanager async def lifespan(...)` startup par logging aur Redis init karta hai, aur shutdown par Redis + DB connection pool cleanly close karta hai.
  - `CORSMiddleware` browser frontends ko allowed origins se API call karne deta hai aur `X-Idempotency-Replayed` header expose karta hai.
- **Alternatives & trade-offs**:
  - **Django**: Batteries-included (built-in admin/ORM), par heavier aur async ecosystem traditionally slower.
  - **Flask**: Lightweight WSGI framework, par native validation/OpenAPI/async ke liye extra plugins chahiye.
- **Interview Q&A**:
  - *Q: FastAPI async endpoint mein blocking code (e.g., `time.sleep(5)`) likh dein to kya hoga?*
  - *A: Poora event loop freeze ho jayega aur saari concurrent requests ruk jayengi. I/O-bound kaam ke liye async libraries (`asyncpg`, `httpx`, `redis.asyncio`) use karni chahiye; CPU-bound heavy kaam ke liye threadpool/worker queue.*

---

## 3. Layered Architecture (Routes → Services → Repositories)

- **Definition**: Code ko alag-alag responsibilities mein baantna: API layer (HTTP), Service layer (Business rules), Repository layer (Database queries).
- **Why it is needed**: Agar saari SQL aur business logic route handler ke andar likh do, to code test karna mushkil hota hai aur logic reuse nahi hota (e.g., jab Prompt 2 mein payment webhook ya worker same service call karega).
- **Internal working**: Request flow: `Route (app/api/routes/orders.py)` → `OrderService (app/services/order_service.py)` → `OrderRepository (app/repositories/order_repository.py)` → `SQLAlchemy AsyncSession`.
- **Real-world example**: Restaurant mein Waiter (Route) order leta hai, Head Chef (Service) recipe aur rules follow karta hai, aur Storekeeper (Repository) fridge se ingredients laata hai.
- **Actual code explanation**:
  - `orders.py` sirf `Idempotency-Key` header check karta hai aur `OrderService(db).create_order(...)` call karta hai.
  - `order_service.py` ko HTTP `Request` object se koi lena-dena nahi hai!
- **Alternatives & trade-offs**:
  - **Active Record / Fat Controllers**: Small MVP mein fast lagta hai, par 5–10 features ke baad spaghetti ban jaata hai.
- **Interview Q&A**:
  - *Q: Repository pattern ka sabse bada benefit kya hai?*
  - *A: Queries centralized rehti hain (eager loading, filtering, indexing consistency) aur business logic ko storage engine se decouple karta hai.*

---

## 4. PostgreSQL, SQLAlchemy 2.0 & Relational Modeling

- **Definition**: PostgreSQL ek ACID-compliant relational database hai; SQLAlchemy 2.0 uska typed async Python ORM hai.
- **Why it is needed**: Orders aur payments mein data integrity critical hai — half-created order ya negative rider count kabhi allowed nahi hona chahiye!
- **Internal working**:
  - `UUID` primary keys distribute well aur sequential ID enumeration attack rok dete hain (`/orders/1`, `/orders/2` guess nahi kar sakte).
  - `CheckConstraint` database level par rules enforce karta hai (e.g. `active_order_count >= 0 AND active_order_count <= capacity`, `total > 0`, valid lat/lng bounds).
  - `ForeignKey(..., ondelete=...)`:
    - `customer_id`, `restaurant_id` par `RESTRICT` (order history accidentally delete na ho).
    - `rider_id` par `SET NULL` (rider profile delete ho to order history zinda rahe).
    - `order_items.order_id` par `CASCADE` (draft/parent order clean delete).
  - Composite indexes: `ix_orders_customer_created_at`, `ix_orders_restaurant_status`, `ix_orders_rider_status`, `ix_riders_online_last_seen` real-world dashboard queries ko ultra-fast banate hain.
  - `selectinload(...)` async SQLAlchemy mein N+1 query problem aur `MissingGreenlet` lazy-load error dono rokta hai.
- **Real-world example**: Database constraints seatbelt ki tarah hote hain — agar app code mein bug aa bhi jaye, PostgreSQL galat data save hone se bacha leta hai.
- **Actual code explanation (`app/models/*`, `app/db/base.py`)**:
  - `NAMING_CONVENTION` deterministic constraint/index names deta hai so Alembic migrations clean rahein.
  - `JSONVariant = JSON().with_variant(JSONB(), "postgresql")` production Postgres par fast `JSONB` aur local SQLite tests par standard `JSON` use karta hai.
- **Alternatives & trade-offs**:
  - **NoSQL (MongoDB)**: Flexible schema, par multi-table transactions, strong joins, aur strict check constraints food-order/payment systems mein Postgres se weak padte hain.
  - **Native PG ENUM vs `native_enum=False`**: Humne `native_enum=False` (VARCHAR + CHECK) choose kiya taaki future mein naye status values add karne par PG enum transaction lock na aaye aur SQLite tests 100% compatible rahein.
- **Interview Q&A**:
  - *Q: `rider.capacity` aur `active_order_count` par DB CHECK constraint kyun lagaya?*
  - *A: Dispatch race conditions mein bhi ek rider ko capacity se zyada orders assign hone se rokne ke liye last line of defense hai.*

---

## 5. Alembic Migrations

- **Definition**: Alembic PostgreSQL schema ka "Git version control" hai.
- **Why it is needed**: Team aur production mein `Base.metadata.create_all()` kabhi use nahi karte kyunki wo existing tables ko alter nahi kar sakta aur rollback history nahi deta.
- **Internal working**: `alembic_version` table DB mein current revision ID store karti hai (`0001_initial_schema`). `alembic upgrade head` `upgrade()` function run karta hai; `alembic downgrade base` `downgrade()` se cleanly undo karta hai.
- **Actual code explanation (`alembic/env.py`, `alembic/versions/0001_initial_schema.py`)**:
  - `env.py` runtime `settings.alembic_database_url` inject karta hai (hardcoded credentials nahi!) aur async engine (`async_engine_from_config`) ke through migrations run karta hai.
- **Alternatives & trade-offs**: Manual SQL scripts simple lagte hain, par drift aur ordering bugs create karte hain.
- **Interview Q&A**:
  - *Q: Production migration mein column rename/drop kaise karte ho bina downtime ke?*
  - *A: Expand-and-contract pattern: pehle naya column add karo (nullable), dual-write deploy karo, backfill karo, code switch karo, aur last mein purana column drop karo.*

---

## 6. Redis Foundation

- **Definition**: Redis ek ultra-fast in-memory key-value data store hai.
- **Why it is needed**: Phase 1 mein health-ready foundation hai; Prompt 2–5 mein Redis rider live GPS (`GEOADD`/`GEOSEARCH`), distributed locks, pub/sub WebSocket updates, aur rate limiting ke liye kaam aayega.
- **Internal working (`app/core/redis.py`)**: Shared async connection pool (`redis.asyncio.Redis.from_url`) app startup par initialize hota hai. `GET /health` Redis ko `PING` karke `ok` / `disabled` / `unavailable` report karta hai.
- **Alternatives & trade-offs**: Postgres ko high-frequency GPS pings (har 3 sec × 10,000 riders) se hit karna disk/WAL choke kar dega; Redis in-memory handle karta hai.
- **Interview Q&A**:
  - *Q: Redis down ho jaye to `/health` kya return karta hai?*
  - *A: `status: "degraded"`, `database: "ok"`, `redis: "unavailable"` — API crash nahi hoti aur DB-backed routes alive rehte hain.*

---

## 7. Password Hashing (bcrypt) & JWT Authentication

- **Definition**:
  - **bcrypt**: One-way adaptive cryptographic password hashing algorithm with random per-user salt.
  - **JWT (JSON Web Token)**: Digitally signed stateless token (`Header.Payload.Signature`) jo user identity aur role carry karta hai.
- **Why it is needed**:
  - Plain passwords store karna catastrophic security flaw hai.
  - JWT se har API request par server ko session store lookup nahi karna padta (horizontal scaling easy!).
- **Internal working (`app/core/security.py`)**:
  - `hash_password()` random salt (`rounds=12`) generate karke bcrypt hash banata hai — do identical passwords ka hash bhi alag hota hai!
  - `create_access_token()` `sub` (user UUID), `role`, `iat`, `nbf`, `exp`, aur `type="access"` claims ko `HS256` secret se sign karta hai.
  - `decode_access_token()` signature, required claims, expiry, aur `type` verify karta hai.
- **Real-world example**: Movie ticket par hologram stamp — koi fake ticket (payload edit) banaye to stamp (signature) mismatch ho jaata hai!
- **Alternatives & trade-offs**:
  - **Server-side Sessions (Redis/DB)**: Instant logout/revocation easy hai, par har request par extra lookup.
  - **JWT (short expiry + refresh tokens)**: Stateless aur scalable; logout/revocation ke liye short TTL (15–60 min) + refresh token rotation ya Redis denylist use hota hai.
  - **HS256 vs RS256**: HS256 single service ke liye simple; microservices mein RS256 (private/public key) better hai.
- **Interview Q&A**:
  - *Q: JWT Base64-encoded hota hai — kya usmein password ya secret rakh sakte hain?*
  - *A: Bilkul nahi! JWT sirf SIGNED hai, ENCRYPTED nahi. Koi bhi payload decode karke padh sakta hai, sirf modify nahi kar sakta.*

---

## 8. Role-Based Access Control (RBAC) & Row-Level Ownership

- **Definition**:
  - **RBAC**: Decide karta hai *kaunsa role* kaunsa endpoint access kar sakta hai (`customer`, `restaurant`, `rider`, `admin`).
  - **Row-Level Ownership**: Decide karta hai *kaunsa specific record* access kar sakta hai (Customer A cannot read Customer B's order!).
- **Why it is needed**: Sirf role check kafi nahi — warna ek customer doosre customer ka address aur order history dekh lega (IDOR vulnerability!).
- **Actual code explanation (`app/api/deps.py`, `app/services/order_service.py`)**:
  - `require_roles(UserRole.CUSTOMER)` endpoint level par role block karta hai.
  - `_assert_can_view_order()` aur `validate_public_transition()` database relation verify karte hain (`order.customer.user_id == actor.id`, `order.restaurant.owner_id == actor.id`, `order.rider.user_id == actor.id`).
  - Public `/api/auth/register` par `role="admin"` explicitly `403` deta hai (privilege escalation prevention!).
- **Interview Q&A**:
  - *Q: Authentication (401) aur Authorization (403) mein kya difference hai?*
  - *A: 401 = "Tum kaun ho? Token missing/invalid hai." 403 = "Tumhein pehchanta hoon, par is action ki permission nahi hai."*

---

## 9. Consistent Error Handling

- **Definition**: Har error response ka ek fixed JSON envelope: `{"error": {"code": "...", "message": "..."}}`.
- **Why it is needed**: Mobile/web frontend apps machine-readable `code` par logic likh sakte hain (e.g., `PAYMENT_REQUIRED` par payment modal kholna) bina string parsing kiye.
- **Actual code explanation (`app/core/errors.py`)**:
  - Custom exceptions (`AppError`, `AuthenticationError`, `ForbiddenError`, `NotFoundError`, `ConflictError`, `ValidationAppError`) + global handlers for `HTTPException`, `RequestValidationError`, and unexpected `Exception` (internal stacktrace kabhi client ko leak nahi hota!).

---

## 10. Idempotency Keys (Duplicate Request Safety)

- **Definition**: Same operation ko multiple times execute karne par bhi result exactly once create ho aur duplicate side-effects na hon.
- **Why it is needed**: Weak mobile network par customer "Place Order" dabata hai → request server tak pahunchti hai → response drop ho jata hai → app retry karti hai. Bina idempotency ke 2 orders aur 2 payments kat jayenge!
- **Internal working (`app/services/order_service.py`, `app/models/idempotency.py`)**:
  1. Client `Idempotency-Key` header bhejta hai (e.g., UUID).
  2. Server canonical payload ka **SHA-256 hash** banata hai (items ko sort karke taaki order difference false conflict na bane).
  3. Lookup on `(user_id, endpoint, idempotency_key)`:
     - Match + **same hash** → original response replay (`X-Idempotency-Replayed: true`).
     - Match + **different hash** → `409 IDEMPOTENCY_CONFLICT`!
     - Not found → **single DB transaction** mein `Order` + `OrderItem`s + `Payment` + `IdempotencyRecord` commit!
  4. **Concurrency race handling**: Do requests ek hi millisecond mein aayein to DB `UNIQUE(user_id, endpoint, idempotency_key)` constraint loser ko `IntegrityError` throw karwayega; hum rollback karke winner record read aur replay/409 karte hain.
- **Real-world example**: ATM withdraw ya Stripe/Razorpay payment APIs har mutation par idempotency key maangti hain.
- **Alternatives & trade-offs**:
  - **Redis-only lock**: Fast hai par Redis crash/eviction par duplicate order aa sakta hai.
  - **DB unique constraint + stored response** (hamara approach): Strong ACID durability!
- **Interview Q&A**:
  - *Q: Idempotency key ko global unique kyun nahi banaya, `user_id` aur `endpoint` ke saath scope kyun kiya?*
  - *A: Warna User A ki key `"order-1"` User B ko collision error de deti (ya galat order leak ho jata!).*

---

## 11. Server-Side Total Calculation & Decimal Precision

- **Definition**: Order ka price aur total hamesha backend DB ke authoritative menu catalog se calculate karna, client se aaye `total` par kabhi bharosa na karna.
- **Why it is needed**: Koi bhi attacker Postman/DevTools se `total: 1.00` bhej sakta hai (price tampering attack!).
- **Actual code explanation**:
  - `CreateOrderRequest` aur `OrderItemRequest` mein `ConfigDict(extra="ignore")` hai — client agar `total: "1.00"` ya `unit_price: "0.01"` bhejta bhi hai, server usko silently ignore karta hai.
  - Float binary rounding bug (`0.1 + 0.2 == 0.30000000000000004`) avoid karne ke liye Python `Decimal` + PostgreSQL `Numeric(12, 2)` + `ROUND_HALF_UP` use hota hai.
  - `order_items` table mein `item_name` aur `unit_price` ka **snapshot** save hota hai so kal restaurant menu price badal de to purane orders ka bill corrupt na ho!

---

## 12. Order State Machine (Finite State Machine)

- **Definition**: Allowed statuses aur unke beech legal transitions ka explicit rule table.
- **Why it is needed**: Illegal transitions (jaise `PENDING_PAYMENT → ACCEPTED`, ya `PLACED → DELIVERED`, ya `DELIVERED → CANCELLED`) business aur financial chaos create kar sakte hain.
- **Actual code explanation (`app/services/order_state_machine.py`)**:
  - `ALLOWED_TRANSITIONS` dictionary map karta hai `(current_status, target_status) -> TransitionRule(allowed_roles, timestamp_field, requires_payment_captured)`.
  - `PENDING_PAYMENT → PLACED` public status API mein **deliberately nahi hai** — wo sirf Prompt 2 ke verified payment webhook workflow se trigger hoga!
  - `PENDING_PAYMENT → ACCEPTED` bhi `409 PAYMENT_REQUIRED` se block hota hai.
  - Extra invariant: `PLACED → ACCEPTED` check karta hai `order.payment_status == PaymentStatus.CAPTURED`.

---

## 13. Automated Testing with Pytest + HTTPX

- **Definition**: Async integration tests jo asli HTTP requests (`ASGITransport`) FastAPI app ko bhejti hain against an isolated DB.
- **Actual code explanation (`tests/conftest.py`)**:
  - Har test ko fresh in-memory async SQLite DB milta hai (`PRAGMA foreign_keys=ON`).
  - `app.dependency_overrides[get_db]` real DB dependency ko test DB se swap karta hai.
  - Coverage includes: registration/login, duplicate email, admin self-reg block, JWT expiry/forgery, RBAC, server-side total against tampered payload, idempotency replay & 409 conflict, full happy-path lifecycle, unpaid guard, illegal transitions, unauthorized cross-user access, and cancellation rules.

---

## 14. Docker & Docker Compose

- **Definition**: Containerization jisse "mere laptop pe chal raha tha" problem khatam ho jaati hai.
- **Actual code explanation (`Dockerfile`, `docker-compose.yml`)**:
  - `Dockerfile` `python:3.12-slim` par non-root `appuser` use karta hai (security best practice!).
  - `docker-compose.yml` PostgreSQL 16, Redis 7, aur API service ko `healthcheck` + `depends_on: condition: service_healthy` ke saath start karta hai so API tabhi run ho jab DB/Redis ready hon.

---

*Phase 1 complete! Future prompts (2–5) will append Payments/Webhooks, Outbox Pattern, Dispatch Engine, and Live Tracking sections right below without removing any of this content.*


---
---

# PHASE 2 — PAYMENT WEBHOOK, REDIS GEO & ASYNC DISPATCH ENGINE

> **All Phase 1 material above is preserved unchanged.** Neeche Phase 2 ke saare 16 core production concepts Hinglish + English mein explain kiye gaye hain actual Tomato Live code ke saath.

---

## 15. Phase 2 Sequence Diagrams

### 15.1 Payment Webhook HMAC Verification & Atomic Transition
```mermaid
sequenceDiagram
    participant PG as Payment Gateway
    participant API as POST /api/payments/webhook
    participant SEC as webhook_security.py
    participant PS as PaymentService
    participant DB as PostgreSQL

    PG->>API: Raw JSON body + X-Signature: t=...,v1=...
    API->>PS: process_webhook(raw_body, x_signature)
    PS->>SEC: Verify timestamp tolerance (300s) + HMAC-SHA256 constant-time
    alt Bad/missing/stale signature
        SEC-->>PG: 401 INVALID_SIGNATURE / STALE_WEBHOOK_TIMESTAMP
    end
    PS->>DB: Check webhook_events.event_id (idempotency)
    alt Already processed
        DB-->>PG: 200 OK {"status": "duplicate"}
    end
    PS->>DB: BEGIN TX -> SELECT Order FOR UPDATE
    PS->>PS: Verify Decimal amount == order.total
    alt order.status == CANCELLED
        PS->>DB: Insert WebhookEvent(IGNORED) -> COMMIT
        PS-->>PG: 200 OK {"status": "ignored"}
    else payment.succeeded & PENDING_PAYMENT
        PS->>DB: Payment=CAPTURED, Order=PLACED, WebhookEvent=PROCESSED -> COMMIT
        PS-->>PG: 200 OK {"status": "processed"}
    end
```

### 15.2 Async Dispatch Engine (Transactional Outbox + ARQ + Redis GEO)
```mermaid
sequenceDiagram
    participant Rest as Restaurant
    participant API as POST /api/orders/{id}/status
    participant DB as PostgreSQL
    participant Rel as ARQ Outbox Cron
    participant Q as Redis ARQ Queue
    participant W as ARQ Worker
    participant Geo as Redis GEO

    Rest->>API: {"status": "READY"}
    API->>DB: BEGIN TX -> Order=READY + INSERT OutboxEvent(PENDING) -> COMMIT
    API-->>Rest: 200 OK (NO dispatch inside HTTP handler!)
    Rel->>DB: SELECT OutboxEvent FOR UPDATE SKIP LOCKED
    Rel->>Q: enqueue_job("dispatch_order_job", _job_id=dedupe_key)
    Q->>W: Deliver job
    W->>Geo: GEOSEARCH riders:locations (ASC, radius 10km)
    W->>Geo: ZSCORE riders:last_seen (filter > 60s silent)
    W->>DB: Filter active_order_count < capacity, exclude offered
    W->>DB: INSERT RiderOffer(PENDING, expires_at=+30s)
    W->>Q: enqueue_job("expire_offer_job", _defer_by=30)
```

---

## 16. HMAC-SHA256 & Webhook Signature Verification

- **Definition**: HMAC-SHA256 ek keyed cryptographic hash hai jo verify karta hai ki webhook request sach mein payment provider (e.g., Razorpay/Stripe) ne bheja hai aur raste mein tamper nahi hua.
- **Why it is needed**: `POST /api/payments/webhook` ek public endpoint hai (JWT nahi hota). Agar signature check na ho to koi bhi attacker Postman se fake `payment.succeeded` bhej kar free mein khana order kar lega!
- **Internal working (`app/core/webhook_security.py`)**:
  - Exact raw bytes padhe jaate hain (`raw_body = await request.body()`), JSON re-serialize nahi karte (kyunki whitespace/key order badalne se hash mismatch ho jaata hai!).
  - Signed message: `f"{timestamp}.".encode("utf-8") + raw_body`.
  - Compare using `hmac.compare_digest()` (**constant-time comparison**) taaki timing attacks se secret guess na ho sake.
- **Real-world example**: Wax seal stamp jiska pattern sirf bank aur merchant ko pata hai — agar kisi ne letter ke andar `amount` change kiya, seal invalid ho jayegi.
- **Trade-offs**: Shared secret (`HS256` HMAC) simple aur ultra-fast hai; alternative asymmetric signatures (RSA/Ed25519) multi-tenant setups mein key rotation aasan banate hain.

---

## 17. Replay Attacks & Timestamp Validation

- **Definition**: Replay attack tab hota hai jab attacker ek valid signed webhook capture karke baad mein dobara bhejta hai.
- **How we prevent it (Double Defense)**:
  1. **Timestamp freshness**: `abs(now_unix - t) > PAYMENT_WEBHOOK_TOLERANCE_SECONDS` (default 300s) -> `401 STALE_WEBHOOK_TIMESTAMP`.
  2. **Event ID uniqueness**: Even within 300s, `webhook_events.event_id` UNIQUE constraint duplicate delivery ko sirf ek baar process hone deta hai!

---

## 18. Idempotent Webhook Processing

- **Why it is needed**: Payment gateways **at-least-once** delivery guarantee dete hain — network blip par woh same `evt_123` 3-5 baar bhej sakte hain.
- **Actual code (`app/services/payment_service.py`)**:
  - Order row locked via `SELECT ... FOR UPDATE`.
  - Exact `Decimal` amount verification against `order.total`.
  - Cancelled order safety: late `payment.succeeded` never revives `CANCELLED -> PLACED`.
  - Concurrent duplicate webhooks race on `UNIQUE(event_id)` -> loser hits `IntegrityError`, rolls back, returns `200 {"status": "duplicate"}` so gateway retries stop cleanly!

---

## 19. Redis GEO, GPS Ingestion & Redis vs PostgreSQL Storage

- **Redis Keys (sirf 2 keys ALL riders ke liye — zero key explosion!)**:
  - `riders:locations` (GEO sorted set): `GEOADD riders:locations lng lat rider_id` (**yaad rakhna: Redis mein longitude FIRST aata hai, phir latitude!**)
  - `riders:last_seen` (ZSET): `ZADD riders:last_seen unix_ts rider_id`
- **GPS Ingestion (har 5 sec ping)**:
  - Pipeline se dono commands ek single network round-trip mein execute hoti hain (`app/services/location_service.py`).
  - **PostgreSQL write throttling**: Har 5 sec ping par Postgres hit karne ke bajaye sirf tab sync karte hain jab rider offline->online ho, `last_seen` null ho, ya `30s` beet gaye hon (~83% kam DB write load!).
- **60-Second Offline Rule**:
  - `GEOSEARCH` se nearest riders nikaalte hain, phir `ZSCORE riders:last_seen` check karte hain — 60s se zyada chup rider ignore ho jaata hai!
  - `cleanup_stale_riders` cron `ZRANGEBYSCORE -inf (now-60)` se stale riders ko `O(log N + K)` mein hata kar Postgres mein `is_online = False` mark karta hai.
- **Redis vs PostgreSQL Trade-off**:
  - **Redis**: In-memory, sub-millisecond geo queries & high write throughput; trade-off: volatile / eventual durability.
  - **PostgreSQL**: Durable ACID source of truth (orders, payments, rider capacity, offers); trade-off: har 5s x 10,000 riders = 2,000 writes/sec disk WAL choke kar dega!

---

## 20. Background Workers, Message Queues & ARQ

- **Definition**: Heavy, retryable, ya delayed kaam (dispatching riders, expiring offers after 30s, sending notifications) ko HTTP request se nikaal kar separate async worker process mein chalana.
- **Why ARQ?**: Python `asyncio` native lightweight Redis queue hai — zero extra broker (RabbitMQ/Kafka nahi chahiye), built-in `_defer_by`, deterministic `_job_id` deduplication, aur `cron` scheduling!
- **Actual code (`app/workers/dispatch_worker.py`)**:
  - `publish_outbox_events` (cron every 2s): DB outbox rows ko ARQ Redis queue par push karta hai.
  - `dispatch_order_job`: nearest eligible rider ko 30s ka `RiderOffer` bhejta hai, warna exponential backoff (5s, 10s, 20s, 40s, 60s) ke saath retry schedule karta hai.
  - `expire_offer_job` (`_defer_by=30`): 30s baad offer `EXPIRED` mark karta hai aur retry enqueue karta hai.
  - `sweep_expired_offers` (cron every 5s): worker crash/restart ke baad bhi missed expired offers recover karta hai!
  - `cleanup_stale_riders` (cron every 15s): 60s silent riders ko offline mark karta hai.

---

## 21. Database Transactions, Row-Level Locking & Race Conditions

- **Race condition**: Do requests same millisecond mein read karein (`rider.active_order_count == 0`, `capacity == 1`), dono Python mein pass ho jayein, aur dono write kar dein -> rider overbooked (`active_order_count == 2`)!
- **Why Python checks alone FAIL**: Process memory alag workers mein share nahi hoti aur check-then-act atomic nahi hota.
- **Exact Concurrency Strategy (`app/services/dispatch_service.py: accept_offer`)**:
  1. **Global Lock Order (Deadlock Prevention)**: Har transaction ALWAYS locks **`Order` -> `Rider` -> `RiderOffer`** using `SELECT ... FOR UPDATE`.
  2. **Inside locked transaction**, check ALL invariants: offer `PENDING` & `now < expires_at`, order `READY` & `rider_id IS NULL`, rider online (< 60s), `active_order_count < capacity`.
  3. **Atomic update** of all three rows + expire competing pending offers + commit.
  4. **Database safety net constraints**:
     - `CHECK (active_order_count >= 0 AND active_order_count <= capacity)` on `riders`
     - Partial unique index `uq_rider_offers_one_accepted_per_order` (`UNIQUE(order_id) WHERE status = 'ACCEPTED'`)
     - Partial unique index `uq_rider_offers_one_pending_per_order` (`UNIQUE(order_id) WHERE status = 'PENDING'`)

---

## 22. Transactional Outbox Pattern

- **Problem (Dual-Write Bug)**: Agar HTTP handler pehle DB commit kare aur phir Redis `enqueue_job()` call kare — aur beech mein server crash ho jaye — to order `READY` pada rahega par dispatch job **forever lost** ho jayega!
- **Solution (`OutboxEvent` table)**:
  - `order.status = READY` aur `INSERT INTO outbox_events (status='PENDING', dedupe_key=...)` **EK HI PostgreSQL transaction** mein commit hote hain!
  - Alag `publish_outbox_events` cron worker `FOR UPDATE SKIP LOCKED` se rows read karke ARQ queue par push karta hai aur `status='PUBLISHED'` mark karta hai.
  - Result: **zero lost dispatch jobs**, **zero duplicate jobs** (`dedupe_key` unique + ARQ `_job_id`).

---

## 23. Offer Expiry & Controlled Retry

- Offer creation sets `expires_at = now + 30s` and schedules `expire_offer_job` with `_defer_by=30`.
- Late accept check happens **inside** `accept_offer()` lock: agar `current >= offer.expires_at`, offer turant `EXPIRED` mark karke **`409 OFFER_EXPIRED`** return hota hai — kabhi late acceptance allow nahi hoti!
- Worker restart safety: `sweep_expired_offers` safety-net cron har 5s mein DB scan karke missed expired offers recover karta hai.


---
---

# PHASE 3 — LIVE SSE TRACKING, ETA, AI SUPPORT & OBSERVABILITY

> **All Phase 1 and Phase 2 chapters above are preserved unchanged.**

---

## 24. Phase 3 Architecture Diagrams

### 24.1 Real-Time SSE Tracking + Redis Pub/Sub Architecture
```mermaid
sequenceDiagram
    participant C as Customer / Rider / Admin
    participant SSE as GET /api/orders/{id}/track
    participant DB as PostgreSQL
    participant PS as Redis Pub/Sub (order:{id}:tracking)
    participant Loc as Rider Location / Order Services

    C->>SSE: Open SSE stream (JWT + optional Last-Event-ID)
    SSE->>DB: Fetch snapshot + verify ownership
    SSE->>DB: CLOSE DB session immediately!
    SSE-->>C: event: connected {status, lat, lng, eta_minutes}
    SSE->>PS: Replay missed events from bounded history buffer
    SSE->>PS: SUBSCRIBE order:{id}:tracking
    Loc->>PS: Post-commit PUBLISH location_update / status_update / eta_update
    PS-->>SSE: Push message
    SSE-->>C: event: location_update / status_update / eta_update
    Note over SSE,C: Sends heartbeat every 15s; unsubscribes cleanly on disconnect
```

### 24.2 Grounded Gemini AI Support with Function Calling
```mermaid
flowchart TD
    U["Customer Question\nPOST /api/support/ask"]
    Auth["Verify JWT + Order Ownership\n(401 / 403 / 404)"]
    Gem{"GEMINI_API_KEY set\n& reachable?"}
    LLM["Gemini API (function calling)\nStrict grounding prompt"]
    Tools["5 Read-Only Backend Tools\n1. get_order_details\n2. get_rider_location\n3. get_order_timeline\n4. get_dispatch_information\n5. calculate_current_eta"]
    FB["Deterministic Fallback\nUses exact same 5 tools\nZero invented facts"]
    Ans["Grounded Answer + used_tools + delay_analysis"]

    U --> Auth --> Gem
    Gem -->|Yes| LLM <-->|tool call / JSON response| Tools
    LLM --> Ans
    Gem -->|No / Timeout| FB --> Tools
    FB --> Ans
```

---

## 25. SSE vs WebSocket

- **SSE (Server-Sent Events)**: Standard HTTP one-way stream (`text/event-stream`) from server → client. Built-in browser `EventSource` auto-reconnect + `Last-Event-ID` replay!
- **WebSocket**: Full-duplex two-way persistent TCP socket (better for chat/multiplayer games).
- **Why SSE for Tomato Live tracking?**: Rider locations already arrive via `POST /api/riders/{id}/location` (HTTP). Customers ONLY need **server → client** live updates! SSE works cleanly behind CDNs/load balancers/HTTP2 with zero WS upgrade headaches.
- **Important production rule (`app/api/routes/orders.py`)**: We **close the DB session** (`await db.close()`) immediately after sending the initial snapshot — NEVER hold an idle PostgreSQL connection open during a 30-minute SSE stream!

---

## 26. Redis Pub/Sub & Transactional Event Publishing

- **Order-specific channel**: `order:{order_id}:tracking`
- **Fan-out**: Multiple devices (web + mobile + admin dashboard) subscribe to the same channel and receive every update instantly.
- **Last-Event-ID replay buffer**: Bounded Redis list `order:{order_id}:tracking:history` (max 50 events, 1h TTL) lets reconnecting mobile clients catch missed events!
- **Transactional rule**: `publish_tracking_event()` is called **ONLY AFTER `await session.commit()`** succeeds in `OrderService`, `PaymentService`, and `DispatchService`! Agar DB rollback ho jaye to clients ko kabhi phantom/ghost event nahi milega!

---

## 27. Haversine Formula & Stage-Aware ETA Estimation

- **Haversine Formula (`app/services/location_service.py`)**: Calculates great-circle straight-line distance on Earth's sphere between `(lat1, lng1)` and `(lat2, lng2)`.
- **Why NOT exact road ETA?**: Straight-line distance ignores one-way roads, flyovers, U-turns, and traffic jams!
- **Our Honest Implementation (`app/services/eta_service.py`)**:
  - Uses a pluggable `DistanceProvider` interface (`HaversineDistanceProvider` baseline; swap Google Maps / OSRM later!).
  - Applies a configurable `ETA_ROAD_DISTANCE_FACTOR` (`1.3`) + `ETA_AVG_SPEED_KMH` (`24 km/h`) + `ETA_PREP_BUFFER_MINUTES` (`10 min` for `PLACED`/`ACCEPTED`).
  - **Explicit disclaimer**: `is_exact_road_eta = False` + clearly states it is a Haversine baseline estimate, NOT exact road ETA.
  - Missing rider GPS → returns `eta_minutes = None`, `unavailable_reason = "rider_location_unavailable"` (never guesses!).

---

## 28. Grounded AI, Function Calling & Fallback Mechanisms

- **Tool Calling vs Direct LLM Answers**:
  - Direct LLM answers **hallucinate** ("Your rider Rahul is 2 minutes away!").
  - With **function calling**, Gemini cannot guess — it calls our 5 strictly scoped read-only Python tools (`get_order_details`, `get_rider_location`, `get_order_timeline`, `get_dispatch_information`, `calculate_current_eta`) and MUST ground its reply strictly on returned JSON tool outputs.
- **Security**: The LLM NEVER sees arbitrary SQL tools! Ownership is verified **before** Gemini is even invoked (`_assert_can_ask`).
- **Deterministic Fallback**: If `GEMINI_API_KEY` is missing, rate-limited, or times out, `SupportService._deterministic_fallback()` runs the exact same 5 backend tools and builds a truthful answer (`mode: "fallback"`). Zero downtime, zero hallucination!

---

## 29. Operational Delay Classification

- Classifies strictly from real DB timestamps, offer history, payment state, and rider heartbeat age (`app/services/delay_service.py`):
  - `PAYMENT_DELAY`
  - `RESTAURANT_PREPARATION_DELAY`
  - `NO_RIDER_AVAILABLE`
  - `RIDER_ASSIGNMENT_DELAY`
  - `RIDER_LOCATION_STALE`
  - `DELIVERY_DELAY`
  - `UNKNOWN`
- Returns `category`, factual `evidence` list, `explanation`, and `suggested_action`. Never invents evidence!

---

## 30. Structured Logging, Correlation IDs & Live Infra Verification

- **Structured JSON Logging (`app/core/logging.py`)**: Emits single-line JSON logs with `correlation_id` (from `X-Request-ID` header), `order_id`, `dispatch_job_id`, `webhook_event_id`, `latency_ms`.
- **Secret Redaction**: Automatically redacts `password`, `authorization`, `x-signature`, `jwt_secret_key`, `webhook_secret`, `gemini_api_key`.
- **Failed Outbox Visibility**: Admin-only `GET /api/admin/outbox/failed` surfaces stuck/retrying outbox events.
- **Live PostgreSQL & Redis Verification**: `scripts/verify_live_infra.py` + `tests/test_live_postgres_redis.py` (`LIVE_INFRA_TESTS=1`) test real PG `FOR UPDATE`, `SKIP LOCKED`, capacity concurrency, Redis GEO, and Pub/Sub once Docker Compose is running.


---
---

# PHASE 4 — EVALUATION HARNESS, SECURITY, RATE LIMITING, METRICS & SIMULATION

> **All Phase 1, Phase 2, and Phase 3 chapters above are preserved unchanged.**

---

## 31. Phase 4 Rate Limiting & Security Architecture

```mermaid
flowchart LR
    C["Incoming HTTP Request"] --> MW["Security Headers + X-Request-ID + Metrics"]
    MW --> RL{"Redis Rate Limiter\nINCR + EXPIRE"}
    RL -->|count > limit| R429["429 RATE_LIMITED\n+ Retry-After header"]
    RL -->|Redis down| FO["Fail-Open + Warning Log"]
    RL -->|count <= limit| Handler["Auth / RBAC / Service"]
```

---

## 32. Rate Limiting Algorithms & Redis Counters

- **Algorithms compared**:
  - **Fixed Window Counter** (our implementation in `app/core/rate_limiter.py`): `INCR rl:{scope}:{id}:{bucket}` + `EXPIRE`. Ultra-simple, O(1), tiny memory footprint. Trade-off: slight boundary burst possible (2x at minute boundary).
  - **Sliding Window Log**: Exact, stores every timestamp in ZSET — heavier memory at high QPS.
  - **Token Bucket / Leaky Bucket**: Smooth burst control — slightly more complex Redis Lua script.
- **Smart Limit Sizing**: `rider_location` allows `60/min` per rider so legitimate 5-second GPS pings (`12/min`) are never blocked, while runaway loops or abuse get throttled with `429 RATE_LIMITED`.

---

## 33. API Security Hardening

- Security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`) added on every response.
- Production secret guard warns loudly on startup if `APP_ENV=production` uses default `JWT_SECRET_KEY` or test webhook secret.
- Consistent `{"error": {"code", "message"}}` envelope prevents leaking stacktraces or SQL errors.
- Sensitive keys redacted automatically in structured JSON logs (`password`, `authorization`, `x-signature`, `jwt_secret_key`, `webhook_secret`, `gemini_api_key`).

---

## 34. Evaluation Actor Generation & JWT Actor Tokens

- `POST /api/eval/actors` is strictly gated behind `ENABLE_EVAL_ENDPOINTS=true` (returns `404 NOT_FOUND` when disabled!).
- Generates real PostgreSQL/SQLite-backed `User` + `Rider`/`Restaurant`/`Customer` rows with bounded safety limits (`EVAL_MAX_RIDERS=500`, `EVAL_MAX_RESTAURANTS=100`, `EVAL_MAX_CUSTOMERS=500`), unique batch email/slug suffixes (safe for repeated runs), realistic coordinate jitter near `{lat, lng}`, and live Redis GEO + `last_seen` entries.
- Issues real signed JWTs whose `sub` is `user.id` while returning the exact API resource ID (`rider.id`, `restaurant.id`, `customer.id`) expected by all downstream routes!

---

## 35. Prometheus Metrics (`GET /metrics`)

- Exposes standard `text/plain; version=0.0.4` format scrapeable by Prometheus + Grafana:
  - `tomato_http_requests_total` (Counter, labels: `method`, `path`, `status`)
  - `tomato_http_request_duration_seconds` (Histogram with buckets)
  - `tomato_dispatch_jobs_processed_total` (Counter)
  - `tomato_dispatch_failures_total` (Counter)
  - `tomato_offers_created_total` / `tomato_offers_expired_total` (Counters)
  - `tomato_rider_assignments_total` (Counter)
  - `tomato_webhooks_total` (Counter, labels: `type`, `outcome`)
  - `tomato_sse_active_connections` (Gauge)
- Zero secrets or PII ever exposed in metric labels (route templates like `/api/orders/{order_id}`, never raw UUIDs — prevents cardinality explosion!).

---

## 36. Dead-Letter Queues & Retry Policies

- Outbox publisher applies **bounded exponential backoff** via `next_retry_at` (`5s -> 10s -> 20s -> 40s -> 80s`).
- After `OUTBOX_MAX_ATTEMPTS=5`, events move to **`OutboxStatus.FAILED`** (dead-letter state) — **never silently dropped**!
- Operators inspect dead-letter rows via `GET /api/admin/outbox/failed` and safely replay them via `POST /api/admin/outbox/{id}/retry`.

---

## 37. End-to-End Integration Testing, Load Simulation & Failure Analysis

- `scripts/e2e_demo.py`: exercises all 18 real API steps from customer registration through signed webhook, outbox dispatch, GPS ping, offer accept, SSE tracking, AI support, pickup, and `DELIVERED`.
- `scripts/simulate_delivery.py`: creates 100 riders + 200 orders through real APIs, simulates rejections/retries, measures `p50`/`p95`/`max` dispatch latency, and audits `capacity_violations` and `duplicate_assignments`.
- **Honest measurement rule**: Never claim a target like "300 orders in 2 minutes" is met unless benchmarked against real PostgreSQL + Redis + ARQ workers under realistic concurrency!


---
---

# PHASE 5 — FINAL QUICK REVISION, INTERVIEW CHEAT SHEET & GLOSSARY

> **All Phases 1–4 chapters above are preserved unchanged.** Ye chapter Round 2 interview se 1 ghante pehle fast revision ke liye hai!

---

## 38. Two-Minute Project Explanation (Elevator Pitch)

"Tomato Live is an async Python/FastAPI food delivery dispatch and live tracking backend backed by PostgreSQL 16, SQLAlchemy 2.0, Redis 7, and ARQ. It enforces strict JWT + RBAC authentication, idempotent order creation with server-side Decimal pricing, and a payment-gated order state machine where `PENDING_PAYMENT -> PLACED` only happens through raw-body HMAC-SHA256 verified webhooks with replay protection. Rider GPS pings go into Redis GEO with throttled PostgreSQL sync and a 60-second offline cutoff. When an order becomes `READY`, a transactional outbox event is committed atomically and picked up by an independent ARQ worker that dispatches 30-second offers to the nearest eligible riders with exponential retries and dead-letter recovery. Acceptance uses deadlock-free `Order -> Rider -> RiderOffer` row locking, atomic CAS SQL updates, and database partial unique indexes so two riders can never win one order and capacity is never exceeded. Live tracking streams over SSE via Redis Pub/Sub without holding open DB sessions, ETA uses an honest Haversine baseline, and AI support calls 5 read-only backend tools via Gemini function calling with a deterministic fallback."

---

## 39. Five-Minute Architecture Walkthrough

1. **Problem & Goals (30s)**: Prevent double orders, forged webhooks, lost dispatch jobs, double-assigned riders, overbooking, DB overload from GPS/SSE, and hallucinated AI answers.
2. **Layered Codebase (45s)**: Clean separation — `Routes -> Services -> Repositories -> PostgreSQL/Redis`. Zero business logic in routes.
3. **Money & Security Path (60s)**: `bcrypt` + JWT + RBAC + row ownership -> `Idempotency-Key` + SHA-256 hash + DB `UNIQUE` -> `HMAC-SHA256` raw-body webhook + timestamp tolerance + `webhook_events` uniqueness -> never revive `CANCELLED`.
4. **High-Frequency GPS & Async Dispatch (90s)**: Redis GEO (`lng, lat`) + ZSET heartbeats + 30s DB throttle -> `READY` writes `OutboxEvent` atomically -> ARQ worker (`FOR UPDATE SKIP LOCKED`) dispatches nearest online rider with 30s TTL -> `Order -> Rider -> RiderOffer` locking + atomic CAS `UPDATE` + partial unique indexes.
5. **Tracking, ETA & Grounded AI (45s)**: SSE closes DB pre-stream, Redis Pub/Sub + `Last-Event-ID` buffer -> Haversine baseline labeled honestly -> Gemini 5 read-only tools + deterministic fallback + delay classification.
6. **Observability & Honest Status (30s)**: Structured redacted JSON logs, `X-Request-ID`, Prometheus `/metrics`, dead-letter replay, GitHub Actions CI with real PG 16 + Redis 7, Render Blueprint (`render.yaml`). Clearly state what ran on SQLite/FakeRedis locally vs CI/Render live infra.

---

## 40. One-Page Architecture Cheat Sheet

- **Core Tables (11)**: `users`, `customers`, `restaurants`, `riders`, `orders`, `order_items`, `payments`, `idempotency_records`, `webhook_events`, `rider_offers`, `outbox_events`.
- **Redis Keys**: `riders:locations` (GEO), `riders:last_seen` (ZSET), `order:{id}:tracking` (Pub/Sub), `order:{id}:tracking:history` (List, 50/1h), `rl:{scope}:{id}:{bucket}` (Rate limit).
- **Critical Invariants**:
  - `total > 0` (Decimal, server-computed only)
  - `0 <= active_order_count <= capacity` (DB CHECK + CAS UPDATE + FOR UPDATE)
  - At most 1 `ACCEPTED` and 1 `PENDING` offer per order (partial unique indexes)
  - `PENDING_PAYMENT -> PLACED` only via verified HMAC webhook
  - `CANCELLED` order never revived on late payment
  - `event_id` processed exactly once (`UNIQUE(event_id)`)
  - Rider silent > 60s = offline (excluded from dispatch & accept)
  - Offer TTL = 30s (late accept returns `409 OFFER_EXPIRED`)
  - Outbox DLQ after 5 exponential retries (`FAILED` + admin replay)
  - DB session closed BEFORE entering SSE loop

---

## 41. Top 10 Common Failure Scenarios & Our Defenses

1. **Client retries `POST /api/orders` on flaky 4G** -> `Idempotency-Key` replays original 201 (`X-Idempotency-Replayed: true`); changed payload returns `409`.
2. **Attacker forges `payment.succeeded` or replays old webhook** -> Raw-body `HMAC-SHA256` constant-time check + 300s timestamp window + `UNIQUE(event_id)`.
3. **Customer cancels right before late payment webhook lands** -> Locked order check sees `CANCELLED`, logs `IGNORED`, never revives order.
4. **Server crashes after DB `READY` commit before pushing to queue** -> `OutboxEvent` committed in same TX; ARQ relay picks it up after restart.
5. **Two riders accept the same order simultaneously** -> `Order` row lock + atomic CAS + partial unique index -> 1 wins, 1 gets `409`.
6. **One rider (capacity=1) accepts two orders simultaneously** -> `Rider` row lock + atomic `UPDATE ... WHERE active_order_count < capacity` -> 1 wins, 1 gets `409`.
7. **Rider closes app mid-shift** -> Silent > 60s filtered out by `ZSCORE` + `cleanup_stale_riders` cron marks offline.
8. **Worker restarts while offer TTL expires** -> `sweep_expired_offers` cron every 5s recovers missed expiries and queues retry.
9. **Gemini API times out or returns error** -> Automatic deterministic fallback using exact same 5 DB/Redis tools.
10. **500 clients open SSE tracking** -> DB session closed before stream loop; Redis Pub/Sub handles fan-out with zero DB pool exhaustion.

---

## 42. Rapid-Fire Technical & System-Design Checklist

*(Revise Q1-Q48 in `docs/INTERVIEW_QUESTIONS.md` plus these rapid checks!)*
- **50 Key Technical Concepts to Know**: Async event loop, ASGI vs WSGI, FastAPI DI, Pydantic v2 validation, `ConfigDict(extra="ignore")`, UUID vs BigInt, `Numeric/Decimal` vs `float`, price snapshotting, DB `CHECK`, `UNIQUE`, partial unique index, `ondelete` rules, composite indexes, `selectinload` (N+1), Alembic migrations, `native_enum=False`, `bcrypt` salting, JWT claims (`sub/role/iat/nbf/exp/type`), `HS256` vs `RS256`, `401` vs `403` vs `409` vs `422` vs `429`, IDOR, admin signup block, Idempotency-Key scoping, canonical SHA-256 hash, FSM, HMAC-SHA256, `compare_digest`, replay attacks, Redis GEO `(lng, lat)`, ZSET heartbeat, DB write throttling, ARQ `_job_id` & `_defer_by`, exponential backoff, DLQ, transactional outbox, `FOR UPDATE`, `SKIP LOCKED`, deadlock-free lock ordering, atomic CAS, lost update bug, SSE vs WebSocket, `Last-Event-ID`, Redis Pub/Sub vs Streams, Haversine formula, Gemini function calling, hallucination grounding, fixed-window vs token-bucket rate limiting, Prometheus cardinality, structured JSON logging + secret redaction, Render multi-service deployment.
- **20 Advanced System-Design Prompts**: Multi-city Redis GEO sharding; read replicas for order history; Kafka/Redpanda for GPS analytics; ClickHouse/TimescaleDB breadcrumbs; OSRM road-routing ETA service; ML ETA regression; surge pricing decoupling; multi-restaurant batching; rider acceptance probability ranking; Redis Streams consumer groups vs Pub/Sub; outbox Debezium CDC vs polling; PostgreSQL connection pooling (PgBouncer); multi-region failover; blue/green zero-downtime migrations (expand-contract); refresh token rotation + denylist; mTLS for internal services; WAF + distributed rate limiting; circuit breaker for payment gateway/Gemini; OpenTelemetry distributed tracing; load testing with Locust/k6.

---

## 43. Complete Glossary

- **ACID**: Atomicity, Consistency, Isolation, Durability — database transaction guarantees.
- **ARQ**: Async Redis Queue for Python `asyncio` background jobs and crons.
- **CAS (Compare-And-Swap)**: Conditional atomic `UPDATE ... WHERE <expected_state>` eliminating lost updates.
- **DLQ (Dead-Letter Queue)**: Isolation state (`OutboxStatus.FAILED`) for messages exceeding retry limits.
- **FSM (Finite State Machine)**: Explicit allow-list of states and legal transitions.
- **Haversine**: Great-circle straight-line distance formula between two lat/lng coordinates.
- **HMAC-SHA256**: Keyed cryptographic message authentication code verifying authenticity and integrity.
- **IDOR**: Insecure Direct Object Reference (missing row-level ownership check).
- **Idempotency**: Repeating the same request produces the exact same result without duplicate side effects.
- **Outbox Pattern**: Writing domain changes and outbound events in a single atomic DB transaction.
- **Partial Unique Index**: Unique constraint applied only to rows matching a `WHERE` filter (e.g., `status = 'ACCEPTED'`).
- **SKIP LOCKED**: PostgreSQL clause allowing concurrent workers to claim unlocked rows without blocking.
- **SSE**: Server-Sent Events — one-way HTTP streaming protocol (`text/event-stream`).


---
---

# FINAL AUDIT ADDENDUM — PRODUCTION BUGS CAUGHT & RENDER 502 TROUBLESHOOTING

> **All Phases 1–5 chapters above are preserved unchanged.**

## 44. Real Bugs Caught & Fixed During Final Audit

1. **`asyncpg` crash on external Render PostgreSQL `?sslmode=require`**: Updated `Settings.normalize_database_url()` in `app/core/config.py` to convert `postgres://` / `postgresql://` → `postgresql+asyncpg://` AND rewrite `sslmode=` → `ssl=`.
2. **Alembic `ConfigParser` crash on `%` in DB password**: Escaped `%` → `%%` in `alembic/env.py` before calling `config.set_main_option("sqlalchemy.url", ...)`.
3. **CORS Fetch-spec violation**: Fixed `app/main.py` so `allow_credentials=False` whenever `CORS_ORIGINS` contains `"*"`.
4. **Health check false-positive 200 on dead DB**: Updated `GET /health` in `app/api/routes/health.py` to return HTTP `503` when PostgreSQL is unavailable (keeping HTTP `200` `"degraded"` when only Redis is down).
5. **ARQ worker missing DB pool cleanup**: Added `await dispose_engine()` to `shutdown()` in `app/workers/dispatch_worker.py`.
6. **Sequential DB round-trips in `POST /api/eval/actors`**: Switched from per-actor `flush()` loop to bulk `db.add_all()` with pre-assigned UUIDs for fast 100-rider/50-customer/10-restaurant evaluation setup.
7. **Redis `noeviction` policy on free Key Value**: Changed `render.yaml` from `allkeys-lru` to `noeviction` so queued ARQ dispatch jobs cannot be silently evicted.
8. **Optional separate paid blueprint**: Added `render.production.yaml` alongside ₹0-cost `render.yaml` (`scripts/start_render_free.py`).

## 45. Diagnosing Render `HTTP 502` with `x-render-routing: no-deploy`

- **Exact meaning**: Render's edge router has **no live succeeded deployment** to route traffic to.
- **Checklist**: (1) Confirm latest deploy status is **Live** in Render Dashboard → Events/Logs. (2) Verify Docker build succeeded. (3) Check startup logs for `migrations_complete` and `supervisor_ready`. (4) Verify `DATABASE_URL` and `REDIS_URL` are wired properly in the same region. (5) Probe `/health` (`200` = healthy/degraded, `503` = DB down).
