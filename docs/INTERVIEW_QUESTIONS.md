# Tomato Live — Interview Questions & Answers (Phase 1)

Beginner-to-Senior Q&A based directly on the **Phase 1 Backend Foundation** code. Written in clear **English + Hinglish** so you can explain confidently in Round 2 interviews!

---

## 1. Architecture & FastAPI

**Q1. Why did you split code into Routes, Services, and Repositories?**  
**A:** Taaki HTTP layer, business rules, aur SQL queries cleanly decoupled rahein.
- Routes (`app/api/routes/*`) parse requests/headers and map responses.
- Services (`app/services/*`) hold idempotency, pricing, state machine, and RBAC ownership logic.
- Repositories (`app/repositories/*`) encapsulate SQLAlchemy queries and eager loading (`selectinload`).
Isse unit/integration testing easy hoti hai aur Prompt 2 ke workers/webhooks same services ko reuse kar sakte hain bina HTTP duplication ke.

**Q2. Why use async FastAPI + `asyncpg` instead of sync Flask + `psycopg2`?**  
**A:** Food delivery backend heavily I/O-bound hai (DB, Redis, payment gateway HTTP calls). Async event loop single worker process mein hazaaron concurrent I/O waits efficiently handle karta hai without blocking OS threads.

**Q3. What happens if you run a slow blocking call inside an `async def` FastAPI endpoint?**  
**A:** Wo poora asyncio event loop block kar dega — saari doosri requests queue ho jayengi. Blocking CPU work ko background worker queue (Celery/RQ/worker process) ya `run_in_threadpool` mein off-load karna chahiye.

---

## 2. Database, SQLAlchemy 2.0 & Migrations

**Q4. Why did you choose `UUID` primary keys instead of auto-increment integers?**  
**A:**
1. Prevents ID enumeration / scraping (`/api/orders/101`, `102`, ...).
2. Safe for distributed ID generation and merging data across services.
3. Trade-off: slightly larger index size (16 bytes vs 4/8 bytes). Production scale par UUIDv7 (time-ordered) random B-tree fragmentation aur bhi kam karta hai.

**Q5. Why store money as `Numeric(12, 2)` and Python `Decimal` instead of `float`?**  
**A:** IEEE-754 binary floats exact decimal fractions represent nahi kar sakte (`0.1 + 0.2 = 0.30000000000000004`). Billing/payments mein even 1 paisa mismatch unacceptable hai — `Decimal` + `Numeric(12, 2)` exact arithmetic deta hai. (Alternative: integer paise `BigInteger`, e.g., `₹866.50` = `86650` paise.)

**Q6. Why does `order_items` store `item_name` and `unit_price` even though the restaurant already has a menu?**  
**A:** Ye **price/data snapshotting** hai. Agar kal restaurant Butter Chicken ka price ₹320 se ₹380 kar de, purane orders aur invoices ka total change nahi hona chahiye!

**Q7. Why did you add `CheckConstraint("active_order_count <= capacity")` on `riders`?**  
**A:** App-level checks alone can race when two dispatch requests run simultaneously. Database `CHECK` constraint last line of defense hai — PostgreSQL physically rejects any update that overbooks a rider!

**Q8. Why use `native_enum=False` in SQLAlchemy `Enum` columns?**  
**A:** PostgreSQL native `ENUM` types mein naya value add karna (`ALTER TYPE ... ADD VALUE`) transactional migrations aur rollbacks mein tricky hota hai. `native_enum=False` `VARCHAR + CHECK` banata hai — migrations clean rehti hain aur SQLite tests 100% compatible rehte hain.

**Q9. What is the N+1 query problem and how did you avoid it in `OrderRepository.get_by_id()`?**  
**A:** Agar pehle 1 query se orders lao aur phir loop mein har order ke `items`, `customer`, `rider` lazily fetch karo, to `1 + N` DB queries lagti hain (and async SQLAlchemy actually raises `MissingGreenlet`!). Humne explicit `selectinload(...)` use kiya so related entities batched queries mein eagerly load hon.

---

## 3. Authentication, Security & RBAC

**Q10. Why `bcrypt` directly instead of plain SHA-256 or `passlib`?**  
**A:**
- Plain SHA-256 **bahut fast** hai — attackers GPU se billions guesses/sec try kar sakte hain.
- `bcrypt` intentionally slow hai (cost factor 12) + har password ke liye random salt add karta hai (rainbow table proof).
- Modern Python 3.12+/3.14 aur `bcrypt>=4.1` ke saath legacy `passlib` compatibility bugs aate hain, isliye `bcrypt` directly use karna cleaner & safer hai.

**Q11. Why does JWT have `sub`, `role`, `iat`, `nbf`, `exp`, and `type` claims?**  
**A:**
- `sub`: user UUID identity.
- `role`: RBAC claim.
- `iat`/`nbf`: token kab issue hua aur kab se valid hai.
- `exp`: expiry (limits blast radius if leaked).
- `type="access"`: refresh token ko access token ki jagah use hone se rokta hai!

**Q12. Is JWT encrypted? Can a user decode their own JWT?**  
**A:** Nahi! Standard JWS JWT sirf **Base64URL-encoded + digitally signed** hota hai. Koi bhi payload padh sakta hai, par `JWT_SECRET_KEY` ke bina tamper nahi kar sakta (signature mismatch → `401 INVALID_TOKEN`).

**Q13. Difference between 401 Unauthorized and 403 Forbidden?**  
**A:** `401` means *unauthenticated* (missing/invalid/expired token). `403` means *authenticated, but not allowed* (wrong role, or trying to access another customer's order).

**Q14. What is IDOR and how did you prevent it?**  
**A:** **Insecure Direct Object Reference** — e.g., Customer B guessing Customer A's `order_id` and calling `GET /api/orders/{id}`. Humne sirf `require_roles` nahi, balki service layer mein row-level ownership checks lagaye hain (`order.customer.user_id == actor.id`, `order.restaurant.owner_id == actor.id`, `order.rider.user_id == actor.id`).

**Q15. Why block `role="admin"` on `/api/auth/register`?**  
**A:** Privilege escalation rokne ke liye! Admin accounts sirf seeded DB, CLI script, ya existing admin ke through create hone chahiye — kabhi public signup endpoint se nahi.

---

## 4. Idempotency & Business Logic

**Q16. Walk through how `POST /api/orders` handles duplicate retries and payload tampering.**  
**A:**
1. Requires `CUSTOMER` role and `Idempotency-Key` header.
2. Computes canonical SHA-256 hash of request payload (items sorted by `(menu_item_id, quantity)`).
3. Checks `idempotency_records` for `(user_id, "POST /api/orders", key)`:
   - Same hash → returns exact stored response (`X-Idempotency-Replayed: true`).
   - Different hash → `409 IDEMPOTENCY_CONFLICT`.
4. New key → ignores client `total`/`price`, fetches restaurant menu from DB, computes `Decimal` total, and inserts `Order (PENDING_PAYMENT)` + `OrderItem`s + `Payment (PENDING)` + `IdempotencyRecord` in **one atomic DB transaction**.
5. Concurrent duplicate race hits `UNIQUE(user_id, endpoint, idempotency_key)` → rolls back loser → re-reads winner → replays or returns `409`.

**Q17. Why scope the idempotency unique key by `(user_id, endpoint, idempotency_key)`?**  
**A:** Do alag users accidentally same key `"checkout-1"` bhej dein to unka request collide nahi hona chahiye aur na hi kisi ek user ko doosre user ka order response leak hona chahiye.

**Q18. Why ignore client-supplied `total` (`extra="ignore"`) instead of throwing 422?**  
**A:** Do reasons:
1. Backward compatibility with clients that send informational totals.
2. Security invariant test mein client jab tampered `total: "1.00"` bhejta hai, order fail hone ke bajaye authoritative server total (`866.50`) se create hoke prove karta hai ki server client total par kabhi trust nahi karta.

---

## 5. Order State Machine

**Q19. Why is `PENDING_PAYMENT → PLACED` NOT allowed in `POST /api/orders/{id}/status`?**  
**A:** Because payment capture ek verified cryptographic webhook / payment workflow (Prompt 2) ka kaam hai! Agar public status endpoint se koi bhi (even admin by mistake) order ko `PLACED` ya `ACCEPTED` mark kar sake, to unpaid orders kitchen ko chale jayenge aur financial loss hoga.

**Q20. What happens if a restaurant calls `ACCEPTED` on an order whose `payment_status` is still `PENDING`?**  
**A:** Double defense:
1. `validate_public_transition()` blocks `PENDING_PAYMENT → ACCEPTED` with `409 PAYMENT_REQUIRED`.
2. Even if status were somehow `PLACED`, `rule.requires_payment_captured` verifies `order.payment_status == PaymentStatus.CAPTURED` before allowing `ACCEPTED`.

**Q21. Why are `DELIVERED` and `CANCELLED` terminal states?**  
**A:** Delivered order ko wapas `READY` ya `CANCELLED` banana real-world logistics aur accounting invariants todta hai. Refunds (post-delivery disputes) alag workflow/table se handle hote hain, status overwrite se nahi.

---

## 6. Testing & Production Readiness

**Q22. Why test against an isolated in-memory SQLite DB when production uses PostgreSQL?**  
**A:** Fast local/CI feedback without Docker dependency! We kept SQLAlchemy models dialect-agnostic (`JSONVariant`, `Uuid`, `native_enum=False`) and enabled `PRAGMA foreign_keys=ON`. **Important caveat:** Before shipping to production, we should ALSO run integration tests against real PostgreSQL (via Docker/CI service) to verify PostgreSQL-specific concurrency (`SELECT FOR UPDATE`), locking, and `JSONB` behavior.

**Q23. What are the known limitations of Phase 1 that Phases 2–5 will solve?**  
**A:**
1. Payment confirmation endpoint + webhook signature verification (`PENDING_PAYMENT → PLACED`) — Prompt 2.
2. Transactional outbox + background worker for reliable events — Prompt 2/3.
3. Rider live GPS ingestion (Redis GEO), heartbeat expiry, and dispatch engine with row locking — Prompt 3/4.
4. WebSocket real-time tracking updates and rate limiting — Prompt 4/5.
5. Refresh tokens / token revocation denylist & expired idempotency cleanup job.


---
---

# PHASE 2 — INTERVIEW QUESTIONS & ANSWERS (PAYMENTS, REDIS GEO, DISPATCH & CONCURRENCY)

## Mandatory Deep-Dive Walkthrough Answers

### W1. "How do you prevent two riders from getting the same order?"
**A:** Teen layers of defense lagate hain:
1. **Dispatch layer**: Partial unique index `uq_rider_offers_one_pending_per_order` (`UNIQUE(order_id) WHERE status='PENDING'`) ensures normal flow mein ek order par ek hi active pending offer hota hai.
2. **Acceptance transaction locking**: `accept_offer()` mein hum `SELECT ... FROM orders WHERE id = :order_id FOR UPDATE` sabse pehle acquire karte hain. Do riders agar same millisecond mein accept hit karein, PostgreSQL unko serialize kar deta hai. Winner `order.rider_id` set karke commit karta hai; loser ko lock milne par `order.rider_id IS NOT NULL` dikhta hai aur woh `409 ORDER_ALREADY_ASSIGNED` return karta hai.
3. **Database constraint last line of defense**: Partial unique index `uq_rider_offers_one_accepted_per_order` (`UNIQUE(order_id) WHERE status='ACCEPTED'`) physically second accepted row allow hi nahi karta!

### W2. "What happens if a rider accepts after timeout?"
**A:** Even if the background `expire_offer_job` hasn't executed yet (e.g., 200ms worker lag), `accept_offer()` acquires locks and checks `if current >= offer.expires_at:` **inside the DB transaction**. It immediately marks the offer `EXPIRED`, commits, and returns **`HTTP 409 OFFER_EXPIRED`**. Meanwhile, the expiry worker/sweeper sees the order is still `READY` and unassigned, increments `dispatch_attempts`, and enqueues a deduplicated outbox retry for the next nearest eligible rider.

### W3. "How do you prevent rider capacity overflow?"
**A:**
1. Dispatch query pre-filters `active_order_count < capacity`.
2. `accept_offer()` locks the **Rider row** (`SELECT ... FROM riders WHERE id = :rider_id FOR UPDATE`) inside the transaction, re-checks `rider.active_order_count < rider.capacity`, and only then atomically increments `active_order_count += 1`. So even if the same rider taps "Accept" on two different orders simultaneously, both transactions serialize on that Rider row — winner gets `1/1`, loser gets `409 RIDER_AT_CAPACITY`.
3. DB `CHECK (active_order_count >= 0 AND active_order_count <= capacity)` makes overbooking mathematically impossible even if future code has a bug!
4. When an assigned order reaches `DELIVERED` or `CANCELLED`, we lock the Rider row and decrement `active_order_count` so capacity returns safely.

### W4. "Why not run dispatch inside the HTTP request?"
**A:**
1. **Latency & UX**: Restaurant ko `READY` button click karne par instant `200 OK` chahiye — rider search, timeouts, ya retry backoff mein HTTP connection hold karna bad design hai.
2. **Reliability**: Agar request beech mein drop/timeout ho jaye ya worker restart ho, HTTP thread ke saath retry logic mar jaata hai.
3. **Scalability & Isolation**: Peak dinner traffic (10x spikes) par slow dispatch API server workers exhaust kar degi aur login/checkout down ho jayenge. Transactional Outbox + ARQ decouples both cleanly!

### W5. "How do you scale location writes?"
**A:**
1. **Hot path in Redis**: 10,000 riders x 1 ping/5s = 2,000 writes/sec directly into **2 compact Redis keys** (`riders:locations` GEO + `riders:last_seen` ZSET) via non-transactional pipeline (`O(log N)` in RAM, zero per-ping key bloat).
2. **Write throttling to PostgreSQL**: DB write only happens on offline->online flip, first ping, or every `30s` (`RIDER_DB_SYNC_INTERVAL_SECONDS`), cutting Postgres write load by ~83%+.
3. **Future scale path**: Redis Cluster / city-based sharding (`riders:locations:blr`, `riders:locations:del`), Kafka/Redpanda ingestion stream if writing historical GPS breadcrumbs to TimescaleDB/ClickHouse for ETA ML.

---

## Basic Questions

**Q24. What is the exact Redis GEO argument order for `GEOADD`?**  
**A:** **`(longitude, latitude, member)`** — longitude FIRST, latitude SECOND! Bahut common bug hai lat/lng swap kar dena.

**Q25. Why use `hmac.compare_digest()` instead of `==` for webhook signatures?**  
**A:** Normal `==` first mismatched byte par turant `False` return karta hai (timing side-channel leak). `compare_digest()` hamesha constant time leta hai.

**Q26. What is the difference between `401` and `400` in webhook validation?**  
**A:** Missing/stale/invalid `X-Signature` -> `401` (caller authentication failed). Valid signature par malformed JSON or amount mismatch -> `400` (bad request payload).

---

## Intermediate Questions

**Q27. Why must you read `await request.body()` raw bytes instead of verifying the signature on `json.dumps(payload)`?**  
**A:** Signature raw bytes par bani hoti hai. Re-serializing JSON spaces, Unicode escaping, ya float formatting (`320` vs `320.0`) change karke HMAC mismatch kar deta hai!

**Q28. What happens if a customer cancels an order and a delayed `payment.succeeded` webhook arrives 10 seconds later?**  
**A:** `PaymentService.process_webhook()` order row ko lock karke dekhta hai `order.status == CANCELLED`. It **never** transitions `CANCELLED -> PLACED`; it records the event as `IGNORED` in `webhook_events` and returns `200 OK` (and in production triggers an auto-refund workflow).

**Q29. How do you ensure duplicate ARQ dispatch jobs aren't created?**  
**A:** Har outbox event ka unique `dedupe_key = f"dispatch:{order_id}:attempt:{attempt}"` DB par `UNIQUE` constraint se protected hai AND same string ARQ `_job_id` ke roop mein pass hota hai.

---

## Advanced Questions

**Q30. Why lock rows in the exact order `Order -> Rider -> RiderOffer`?**  
**A:** Consistent global lock ordering **deadlocks** eliminate karta hai! Agar Transaction A `Order` lock karke `Rider` maange aur Transaction B `Rider` lock karke `Order` maange, to circular wait (deadlock) hoga. Har code path ko strict hierarchy follow karne se deadlock cycle form hi nahi ho sakta.

**Q31. What is `FOR UPDATE SKIP LOCKED` in `OutboxRepository.claim_pending_batch()`?**  
**A:** Agar multiple outbox publisher workers horizontally run kar rahe hain, to `SKIP LOCKED` har worker ko alag unlocked `PENDING` rows grab karne deta hai bina ek dusre ko block kiye ya duplicate publish kiye!

**Q32. Why do we still need `sweep_expired_offers` cron when ARQ already schedules `expire_offer_job` with `_defer_by=30`?**  
**A:** Defense in depth! Agar Redis flush/restart ho jaye ya worker crash ho, koi deferred job drop ho sakta hai. 5-second safety-net cron DB ko source-of-truth maan kar sab missed expired offers cleanly recover karta hai.

**Q33. Why are SQLite concurrency tests NOT sufficient to prove production PostgreSQL row-locking?**  
**A:** SQLite `with_for_update()` ko ignore karta hai aur database-wide write locking use karta hai instead of PostgreSQL's row-level MVCC locks + `SKIP LOCKED`. Isliye production confidence ke liye Docker/CI mein real PostgreSQL + Redis par concurrency stress tests zaroori hain!


---
---

# PHASE 3 — INTERVIEW QUESTIONS & ANSWERS (SSE, PUB/SUB, ETA, AI & OBSERVABILITY)

**Q34. Why did you choose SSE instead of WebSocket for live order tracking?**  
**A:** Order tracking is predominantly **one-way** (server -> customer). Rider GPS writes already use standard HTTP `POST /api/riders/{id}/location`. SSE runs over standard HTTP, auto-reconnects via `EventSource`, natively supports `Last-Event-ID` replay, and works cleanly behind HTTP/2 load balancers without sticky WebSocket upgrade complexity.

**Q35. Why must you close the database session before entering the SSE streaming loop?**  
**A:** PostgreSQL connection pools are finite (e.g., 10-20 connections per worker). Agar 50 connected SSE clients har ek DB session hold karke rakhein to poori API (`login`, `orders`, `payments`) connection pool exhaustion se crash ho jayegi! We snapshot once, close DB immediately (`await db.close()`), and stream purely from Redis Pub/Sub.

**Q36. Why publish to Redis Pub/Sub AFTER `await session.commit()` instead of before?**  
**A:** Agar commit se pehle publish karo aur commit fail/rollback ho jaye, to customer ko fake `DELIVERED` ya `RIDER_ASSIGNED` event chala jayega jo DB mein exist hi nahi karta (ghost/phantom event)!

**Q37. How does `Last-Event-ID` work when Redis Pub/Sub is fire-and-forget?**  
**A:** Classic Pub/Sub drops messages while a client is disconnected. Humne saath mein ek bounded Redis ring buffer (`order:{id}:tracking:history`, max 50 events, 1h TTL) maintain kiya hai. Reconnecting client `Last-Event-ID` header bhejta hai to server missing buffered events replay karke live Pub/Sub stream resume karta hai. (At massive scale, Redis Streams or Kafka replaces the list buffer!)

**Q38. Why can't Haversine distance be presented as an exact road ETA?**  
**A:** Haversine calculates straight-line great-circle distance ("as the crow flies"). It ignores road topology, one-way streets, signals, and live traffic congestion. Our API explicitly returns `distance_basis="haversine_straight_line_baseline"`, `is_exact_road_eta=False`, and a disclaimer while keeping a pluggable `DistanceProvider` interface for future OSRM/Google Maps routing.

**Q39. Why use LLM tool/function calling instead of stuffing DB rows into the prompt directly or letting the LLM write SQL?**  
**A:**
1. **No arbitrary SQL** (eliminates SQL injection / cross-customer data leaks).
2. **Smallest grounded context**: LLM fetches only the exact real-time tool outputs it needs (order details, live Redis GPS, offer history, ETA).
3. **Auditability**: Response records `used_tools` and `mode` (`gemini` or `fallback`).
4. Ownership is checked in Python **before** the LLM ever sees the request!

**Q40. What happens if Gemini API goes down or rate-limits during peak dinner hour?**  
**A:** `SupportService` catches timeouts/errors, logs a structured `ai_support_fallback` warning, and runs `_deterministic_fallback()` using the **exact same 5 backend tools** — returning real DB/Redis facts with zero hallucinations and zero downtime.

**Q41. Why is `correlation_id` (`X-Request-ID`) critical in distributed microservices + workers?**  
**A:** Ek single order flows across HTTP API -> Payment Webhook -> Outbox -> ARQ Worker -> Redis Pub/Sub -> SSE. Single `correlation_id` JSON logs mein saari hops link kar deta hai so debugging seconds mein ho jaati hai.

**Q42. How do you ensure logs never leak secrets?**  
**A:** `StructuredJsonFormatter` explicitly redacts sensitive keys (`password`, `authorization`, `x-signature`, `jwt_secret_key`, `webhook_secret`, `gemini_api_key`) with `"[REDACTED]"` before emitting JSON stdout logs.


---
---

# PHASE 4 — INTERVIEW QUESTIONS & ANSWERS (EVAL, RATE LIMITING, SECURITY, METRICS & SIMULATION)

**Q43. Why return HTTP 404 (not 403) when `ENABLE_EVAL_ENDPOINTS=false`?**  
**A:** Security by obscurity isn't our only defense, par disabled test endpoints ko `404` return karne se endpoint existence advertise nahi hota aur challenge evaluator contract ko bhi cleanly satisfy karta hai.

**Q44. Why must `POST /api/eval/actors` return `rider.id` / `restaurant.id` / `customer.id` instead of `user.id`?**  
**A:** Because downstream APIs (`/api/riders/{id}/location`, `/api/riders/{id}/offers`, `POST /api/orders` `restaurant_id`) operate on domain entity IDs, while JWT `sub` holds `user.id` for authentication/ownership lookups. Returning mismatched IDs breaks automated evaluator runs!

**Q45. Why do you use route templates (`/api/orders/{order_id}`) instead of raw paths (`/api/orders/<uuid>`) in Prometheus labels?**  
**A:** High-cardinality labels (unique UUID per request) explode Prometheus TSDB RAM and crash monitoring! Always use bounded low-cardinality labels (`method`, `route_template`, `status`).

**Q46. Why should `rider_location` rate limiting fail open if Redis is temporarily down?**  
**A:** Availability trade-off: agar Redis briefly restart ho jaye, login/auth endpoints fail-closed option consider kar sakte hain, par active rider deliveries par fail-open + warning log ensure karta hai ki delivery flow freeze na ho.

**Q47. Why is a Dead-Letter Queue (`FAILED` outbox rows + replay endpoint) mandatory in production?**  
**A:** Infinite retries queue ko poison messages se jam kar dete hain, aur silently dropping failed jobs orders ko stuck chhod deta hai. Dead-lettering isolates poison messages after bounded retries (`OUTBOX_MAX_ATTEMPTS=5`) and lets ops inspect root cause and replay cleanly via `POST /api/admin/outbox/{id}/retry`.

**Q48. What is the difference between `p50` and `p95` dispatch latency?**  
**A:** `p50` (median) typical user experience batata hai; `p95` worst-case tail latency (slowest 5% orders) dikhata hai — peak dinner spikes mein tail latency average se zyada important hoti hai!


---
---

# FINAL AUDIT — ADDITIONAL INTERVIEW Q&A

**Q49. What does Render's `x-render-routing: no-deploy` header tell you on a 502 Bad Gateway?**  
**A:** It means the edge router has zero live healthy deployments registered for that service — the issue is at build/deploy/startup/health-check stage (or never deployed), not a normal runtime exception inside a serving endpoint.

**Q50. Why does `asyncpg` crash with `?sslmode=require` from managed PostgreSQL providers?**  
**A:** `sslmode` is a `libpq`/`psycopg2` query parameter. `asyncpg` uses `ssl=` instead, throwing `TypeError: connect() got an unexpected keyword argument 'sslmode'` unless normalized.

**Q51. Why must you escape `%` as `%%` when passing `DATABASE_URL` into Alembic's `ConfigParser`?**  
**A:** Python's `configparser` treats `%` as string interpolation syntax; URL-encoded database passwords like `%2B` or `%3D` crash `alembic upgrade head` before migrations even begin!

**Q52. Why must `GET /health` return HTTP `503` when PostgreSQL is down instead of `200 {"status": "unhealthy"}`?**  
**A:** Load balancers and platforms (Render/Kubernetes) check the **HTTP status code**, not the JSON body. Returning `200` causes routers to keep sending traffic to a broken container!
