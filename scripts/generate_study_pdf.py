"""Generate docs/TOMATO_LIVE_STUDY_GUIDE.pdf from Markdown docs + crisp vector diagrams.

Re-run this script after every phase so all earlier documentation is preserved
and compiled into one polished printable PDF.

Usage:
    python scripts/generate_study_pdf.py
"""

from __future__ import annotations

import re
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    HRFlowable,
    PageBreak,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT / "docs"
STUDY_MD = DOCS_DIR / "STUDY_GUIDE.md"
INTERVIEW_MD = DOCS_DIR / "INTERVIEW_QUESTIONS.md"
OUTPUT_PDF = DOCS_DIR / "TOMATO_LIVE_STUDY_GUIDE.pdf"

# Brand palette
TOMATO = colors.HexColor("#C0392B")
TOMATO_DARK = colors.HexColor("#8E281E")
TOMATO_SOFT = colors.HexColor("#FDECEC")
SLATE = colors.HexColor("#1F2937")
MUTED = colors.HexColor("#4B5563")
BORDER = colors.HexColor("#D1D5DB")
BG_LIGHT = colors.HexColor("#F8FAFC")
BLUE = colors.HexColor("#1D4ED8")
BLUE_SOFT = colors.HexColor("#EFF6FF")
GREEN = colors.HexColor("#047857")
GREEN_SOFT = colors.HexColor("#ECFDF5")
AMBER = colors.HexColor("#B45309")
AMBER_SOFT = colors.HexColor("#FFFBEB")


def _draw_box(
    d: Drawing,
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    subtitle: str = "",
    fill: colors.Color = BG_LIGHT,
    stroke: colors.Color = SLATE,
    title_color: colors.Color = SLATE,
    font_size: float = 8.0,
) -> None:
    d.add(
        Rect(
            x,
            y,
            w,
            h,
            rx=5,
            ry=5,
            fillColor=fill,
            strokeColor=stroke,
            strokeWidth=1.0,
        )
    )
    if subtitle:
        d.add(
            String(
                x + w / 2,
                y + h * 0.60,
                title,
                fontName="Helvetica-Bold",
                fontSize=font_size,
                fillColor=title_color,
                textAnchor="middle",
            )
        )
        d.add(
            String(
                x + w / 2,
                y + h * 0.25,
                subtitle,
                fontName="Helvetica",
                fontSize=max(6.2, font_size - 1.5),
                fillColor=MUTED,
                textAnchor="middle",
            )
        )
    else:
        d.add(
            String(
                x + w / 2,
                y + h / 2 - font_size * 0.35,
                title,
                fontName="Helvetica-Bold",
                fontSize=font_size,
                fillColor=title_color,
                textAnchor="middle",
            )
        )


def _draw_arrow(
    d: Drawing,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    stroke: colors.Color = SLATE,
    label: str = "",
    label_dx: float = 0,
    label_dy: float = 4,
) -> None:
    d.add(Line(x1, y1, x2, y2, strokeColor=stroke, strokeWidth=1.0))
    import math

    angle = math.atan2(y2 - y1, x2 - x1)
    head = 5.0
    p1 = (x2 - head * math.cos(angle - 0.45), y2 - head * math.sin(angle - 0.45))
    p2 = (x2 - head * math.cos(angle + 0.45), y2 - head * math.sin(angle + 0.45))
    d.add(Polygon([x2, y2, p1[0], p1[1], p2[0], p2[1]], fillColor=stroke, strokeColor=stroke))
    if label:
        mx = (x1 + x2) / 2 + label_dx
        my = (y1 + y2) / 2 + label_dy
        d.add(
            String(
                mx,
                my,
                label,
                fontName="Helvetica",
                fontSize=6.2,
                fillColor=MUTED,
                textAnchor="middle",
            )
        )


def diagram_architecture() -> Drawing:
    d = Drawing(490, 210)
    d.add(Rect(0, 0, 490, 210, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 194, "1. Backend Layered Architecture", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 15, 130, 110, 42, "Clients", "Customer / Restaurant / Rider", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE)
    _draw_box(d, 160, 130, 140, 42, "FastAPI App (main.py)", "CORS | Errors | Lifespan", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK)
    _draw_box(d, 335, 130, 140, 42, "API Routes & Deps", "JWT Auth + RBAC Checks", fill=BG_LIGHT, stroke=SLATE)
    _draw_box(d, 255, 70, 220, 40, "Service Layer (app/services/*)", "Idempotency | Pricing | Order FSM", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER)
    _draw_box(d, 255, 14, 105, 38, "Repositories", "SQLAlchemy 2.0 Async", fill=BG_LIGHT, stroke=SLATE)
    _draw_box(d, 380, 14, 95, 38, "PostgreSQL 16", "ACID | Constraints", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN)
    _draw_box(d, 15, 14, 145, 38, "Redis 7 (Ready)", "Health OK | Phase 2+ GEO/Locks", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN)

    _draw_arrow(d, 125, 151, 160, 151, label="HTTP")
    _draw_arrow(d, 300, 151, 335, 151)
    _draw_arrow(d, 405, 130, 405, 110)
    _draw_arrow(d, 308, 70, 308, 52)
    _draw_arrow(d, 360, 33, 380, 33)
    _draw_arrow(d, 200, 130, 95, 52, stroke=GREEN, label="PING / async", label_dx=-22, label_dy=4)
    return d


def diagram_auth_flow() -> Drawing:
    d = Drawing(490, 150)
    d.add(Rect(0, 0, 490, 150, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 134, "2. JWT Authentication & RBAC Flow", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 15, 76, 95, 38, "1. Login", "email + password", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE)
    _draw_box(d, 135, 76, 105, 38, "2. Verify", "bcrypt.checkpw()", fill=BG_LIGHT, stroke=SLATE)
    _draw_box(d, 265, 76, 105, 38, "3. Sign JWT", "sub, role, exp, HS256", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER)
    _draw_box(d, 395, 76, 80, 38, "4. Client", "Stores Token", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN)

    _draw_arrow(d, 110, 95, 135, 95)
    _draw_arrow(d, 240, 95, 265, 95)
    _draw_arrow(d, 370, 95, 395, 95)

    _draw_box(d, 15, 16, 140, 38, "5. Protected API", "Bearer <JWT>", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK)
    _draw_box(d, 180, 16, 140, 38, "6. Decode + DB Load", "Signature & expiry check", fill=BG_LIGHT, stroke=SLATE)
    _draw_box(d, 345, 16, 130, 38, "7. RBAC + Ownership", "200 OK or 401 / 403", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN)

    _draw_arrow(d, 435, 76, 85, 54, stroke=BLUE, label="Authorization Header", label_dx=0, label_dy=5)
    _draw_arrow(d, 155, 35, 180, 35)
    _draw_arrow(d, 320, 35, 345, 35)
    return d


def diagram_order_flow() -> Drawing:
    d = Drawing(490, 155)
    d.add(Rect(0, 0, 490, 155, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 139, "3. Order Creation & Idempotency Flow (POST /api/orders)", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 15, 82, 105, 38, "Request", "JWT + Idemp-Key", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE)
    _draw_box(d, 140, 82, 105, 38, "SHA-256 Hash", "Canonical Payload", fill=BG_LIGHT, stroke=SLATE)
    _draw_box(d, 265, 82, 100, 38, "Key Exists?", "(user, path, key)", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER)

    _draw_box(d, 385, 96, 90, 30, "Same Hash", "Replay 201", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN, font_size=7.0)
    _draw_box(d, 385, 58, 90, 30, "Diff Hash", "409 CONFLICT", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK, font_size=7.0)

    _draw_box(d, 140, 16, 155, 38, "Server Pricing (Decimal)", "Ignore client total/price", fill=BG_LIGHT, stroke=SLATE)
    _draw_box(d, 320, 16, 155, 38, "Single Atomic TX", "Order + Items + Payment + Key", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN)

    _draw_arrow(d, 120, 101, 140, 101)
    _draw_arrow(d, 245, 101, 265, 101)
    _draw_arrow(d, 365, 108, 385, 111, stroke=GREEN)
    _draw_arrow(d, 365, 94, 385, 73, stroke=TOMATO)
    _draw_arrow(d, 315, 82, 220, 54, label="No (new key)", label_dx=-15, label_dy=4)
    _draw_arrow(d, 295, 35, 320, 35)
    return d


def diagram_state_machine() -> Drawing:
    d = Drawing(490, 145)
    d.add(Rect(0, 0, 490, 145, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 129, "4. Order State Machine & Role Guards", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 12, 74, 78, 36, "PENDING", "PAYMENT", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER, font_size=7.0)
    _draw_box(d, 112, 74, 62, 36, "PLACED", "Paid only", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE, font_size=7.2)
    _draw_box(d, 196, 74, 68, 36, "ACCEPTED", "Restaurant", fill=BG_LIGHT, stroke=SLATE, font_size=7.0)
    _draw_box(d, 286, 74, 56, 36, "READY", "Restaurant", fill=BG_LIGHT, stroke=SLATE, font_size=7.2)
    _draw_box(d, 364, 74, 58, 36, "PICKED_UP", "Rider", fill=BG_LIGHT, stroke=SLATE, font_size=6.6)
    _draw_box(d, 440, 74, 42, 36, "DONE", "Delivered", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN, font_size=6.6)

    _draw_box(d, 155, 16, 175, 32, "CANCELLED (Terminal)", "Rule-based by role & current state", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK, font_size=7.2)

    _draw_arrow(d, 90, 92, 112, 92, stroke=AMBER, label="P2*", label_dy=5)
    _draw_arrow(d, 174, 92, 196, 92)
    _draw_arrow(d, 264, 92, 286, 92)
    _draw_arrow(d, 342, 92, 364, 92)
    _draw_arrow(d, 422, 92, 440, 92)

    _draw_arrow(d, 51, 74, 155, 34, stroke=TOMATO)
    _draw_arrow(d, 143, 74, 185, 48, stroke=TOMATO)
    _draw_arrow(d, 230, 74, 230, 48, stroke=TOMATO)
    _draw_arrow(d, 314, 74, 290, 48, stroke=TOMATO)

    d.add(
        String(
            12,
            6,
            "* P2: PENDING_PAYMENT -> PLACED is blocked on public API (409 PAYMENT_REQUIRED); owned by Prompt 2 payment workflow.",
            fontName="Helvetica-Oblique",
            fontSize=6.2,
            fillColor=MUTED,
        )
    )
    return d


def diagram_er() -> Drawing:
    d = Drawing(490, 185)
    d.add(Rect(0, 0, 490, 185, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 169, "5. Database Entity-Relationship Overview (Phase 1 Core)", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 18, 114, 95, 38, "users", "id PK | email UK | role", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE, font_size=7.6)
    _draw_box(d, 140, 126, 95, 30, "customers", "user_id FK, UK", fill=BG_LIGHT, stroke=SLATE, font_size=7.2)
    _draw_box(d, 140, 88, 95, 30, "restaurants", "owner_id FK | menu JSONB", fill=BG_LIGHT, stroke=SLATE, font_size=7.0)
    _draw_box(d, 140, 50, 95, 30, "riders", "cap | active | online | seen", fill=BG_LIGHT, stroke=SLATE, font_size=6.8)
    _draw_box(d, 18, 14, 155, 30, "idempotency_records", "UQ(user, endpoint, key)", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER, font_size=7.0)

    _draw_box(d, 265, 80, 98, 46, "orders", "cust, rest, rider FK | status\ntotal Numeric | lat/lng", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK, font_size=7.6)
    _draw_box(d, 388, 114, 88, 34, "order_items", "order_id FK | snapshot", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN, font_size=7.2)
    _draw_box(d, 388, 60, 88, 34, "payments", "order_id FK | amount", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN, font_size=7.2)

    _draw_arrow(d, 113, 138, 140, 141)
    _draw_arrow(d, 113, 126, 140, 103)
    _draw_arrow(d, 113, 114, 140, 65)
    _draw_arrow(d, 65, 114, 65, 44)

    _draw_arrow(d, 235, 141, 265, 114)
    _draw_arrow(d, 235, 103, 265, 103)
    _draw_arrow(d, 235, 65, 265, 92)
    _draw_arrow(d, 363, 112, 388, 131)
    _draw_arrow(d, 363, 94, 388, 77)
    _draw_arrow(d, 173, 29, 285, 80, stroke=AMBER, label="order_id FK", label_dx=0, label_dy=-8)
    return d


def diagram_webhook_hmac() -> Drawing:
    d = Drawing(490, 130)
    d.add(Rect(0, 0, 490, 130, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 114, "6. Phase 2: Payment Webhook HMAC-SHA256 Verification Flow", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 14, 62, 96, 36, "Webhook POST", "Raw bytes + X-Sig", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE, font_size=7.2)
    _draw_box(d, 130, 62, 104, 36, "Verify Fresh + HMAC", "300s | compare_digest", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER, font_size=6.8)
    _draw_box(d, 254, 62, 102, 36, "event_id Unique?", "webhook_events", fill=BG_LIGHT, stroke=SLATE, font_size=7.0)
    _draw_box(d, 376, 62, 100, 36, "Lock Order + TX", "PENDING -> PLACED", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN, font_size=7.0)

    _draw_box(d, 130, 12, 104, 30, "401 Unauthorized", "Bad/Stale Sig", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK, font_size=6.8)
    _draw_box(d, 254, 12, 102, 30, "200 Duplicate", "Already Processed", fill=BG_LIGHT, stroke=SLATE, font_size=6.8)
    _draw_box(d, 376, 12, 100, 30, "Cancelled? Ignore", "Never revive order", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER, font_size=6.6)

    _draw_arrow(d, 110, 80, 130, 80)
    _draw_arrow(d, 234, 80, 254, 80)
    _draw_arrow(d, 356, 80, 376, 80)
    _draw_arrow(d, 182, 62, 182, 42, stroke=TOMATO)
    _draw_arrow(d, 305, 62, 305, 42)
    _draw_arrow(d, 426, 62, 426, 42, stroke=AMBER)
    return d


def diagram_outbox_dispatch() -> Drawing:
    d = Drawing(490, 135)
    d.add(Rect(0, 0, 490, 135, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 119, "7. Phase 2: Transactional Outbox + ARQ + Redis GEO Dispatch", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 14, 66, 98, 36, "Order -> READY", "Atomic TX w/ Outbox", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK, font_size=7.0)
    _draw_box(d, 132, 66, 100, 36, "Outbox Cron (2s)", "SKIP LOCKED", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER, font_size=7.0)
    _draw_box(d, 252, 66, 98, 36, "ARQ Redis Queue", "dedupe _job_id", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE, font_size=7.0)
    _draw_box(d, 370, 66, 106, 36, "Dispatch Worker", "Nearest Rider + 30s", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN, font_size=7.0)

    _draw_box(d, 132, 12, 155, 32, "Redis GEO + Last-Seen", "riders:locations | filter >60s", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE, font_size=6.8)
    _draw_box(d, 310, 12, 166, 32, "Expire Job (30s) + Sweeper", "409 OFFER_EXPIRED | Retry", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER, font_size=6.6)

    _draw_arrow(d, 112, 84, 132, 84)
    _draw_arrow(d, 232, 84, 252, 84)
    _draw_arrow(d, 350, 84, 370, 84)
    _draw_arrow(d, 405, 66, 255, 44, stroke=BLUE, label="GEOSEARCH", label_dx=-10, label_dy=4)
    _draw_arrow(d, 423, 66, 423, 44, stroke=AMBER)
    return d


def diagram_concurrency_accept() -> Drawing:
    d = Drawing(490, 115)
    d.add(Rect(0, 0, 490, 115, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 99, "8. Phase 2: Deadlock-Free Row-Locking Order (accept_offer)", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 14, 44, 104, 38, "1. Lock ORDER", "FOR UPDATE (1 winner)", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK, font_size=7.2)
    _draw_box(d, 136, 44, 104, 38, "2. Lock RIDER", "active < capacity", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER, font_size=7.2)
    _draw_box(d, 258, 44, 104, 38, "3. Lock OFFER", "PENDING & < expires", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE, font_size=7.2)
    _draw_box(d, 380, 44, 96, 38, "Atomic Commit", "Assign + load++", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN, font_size=7.2)

    _draw_arrow(d, 118, 63, 136, 63)
    _draw_arrow(d, 240, 63, 258, 63)
    _draw_arrow(d, 362, 63, 380, 63)

    d.add(
        String(
            14,
            16,
            "DB Safety Net: Partial UNIQUE(order_id) WHERE status='ACCEPTED'  |  CHECK (active_order_count <= capacity)",
            fontName="Helvetica-Bold",
            fontSize=7.2,
            fillColor=SLATE,
        )
    )
    return d


def diagram_sse_pubsub() -> Drawing:
    d = Drawing(490, 130)
    d.add(Rect(0, 0, 490, 130, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 114, "9. Phase 3: Real-Time SSE Tracking + Redis Pub/Sub", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 14, 62, 102, 36, "Order / Location", "Post-commit PUBLISH", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER, font_size=6.8)
    _draw_box(d, 138, 62, 110, 36, "Redis Pub/Sub", "order:{id}:tracking", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE, font_size=7.0)
    _draw_box(d, 270, 62, 102, 36, "SSE Endpoint", "DB closed pre-stream", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK, font_size=6.8)
    _draw_box(d, 394, 62, 82, 36, "Clients", "Web / Mobile", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN, font_size=7.2)

    _draw_box(d, 138, 12, 234, 30, "History Ring Buffer (50 events / 1h TTL)", "Supports Last-Event-ID reconnect replay + 15s heartbeat", fill=BG_LIGHT, stroke=SLATE, font_size=6.6)

    _draw_arrow(d, 116, 80, 138, 80)
    _draw_arrow(d, 248, 80, 270, 80)
    _draw_arrow(d, 372, 80, 394, 80)
    _draw_arrow(d, 193, 62, 193, 42, stroke=BLUE)
    _draw_arrow(d, 321, 42, 321, 62, stroke=SLATE)
    return d


def diagram_ai_support() -> Drawing:
    d = Drawing(490, 130)
    d.add(Rect(0, 0, 490, 130, rx=6, ry=6, fillColor=colors.white, strokeColor=BORDER, strokeWidth=0.7))
    d.add(String(12, 114, "10. Phase 3: Grounded Gemini AI Support & Fallback Flow", fontName="Helvetica-Bold", fontSize=9.5, fillColor=TOMATO_DARK))

    _draw_box(d, 14, 62, 92, 36, "POST /support", "Auth + Ownership", fill=BLUE_SOFT, stroke=BLUE, title_color=BLUE, font_size=7.0)
    _draw_box(d, 128, 62, 110, 36, "Gemini Function Call", "Strict grounding prompt", fill=AMBER_SOFT, stroke=AMBER, title_color=AMBER, font_size=6.8)
    _draw_box(d, 260, 62, 112, 36, "5 Read-Only Tools", "DB + Redis + ETA + Delay", fill=GREEN_SOFT, stroke=GREEN, title_color=GREEN, font_size=6.8)
    _draw_box(d, 394, 62, 82, 36, "Response", "mode + used_tools", fill=TOMATO_SOFT, stroke=TOMATO, title_color=TOMATO_DARK, font_size=6.8)

    _draw_box(d, 128, 12, 244, 30, "Deterministic Fallback (no key / timeout / error)", "Calls exact same 5 tools - NEVER hallucinates facts", fill=BG_LIGHT, stroke=SLATE, font_size=6.6)

    _draw_arrow(d, 106, 80, 128, 80)
    _draw_arrow(d, 238, 80, 260, 80)
    _draw_arrow(d, 372, 80, 394, 80)
    _draw_arrow(d, 183, 62, 183, 42, stroke=TOMATO)
    _draw_arrow(d, 316, 42, 316, 62, stroke=GREEN)
    return d


def _inline_md_to_rl(text: str) -> str:
    """Convert minimal Markdown inline formatting (**bold**, *italic*, `code`) to ReportLab XML."""
    safe = escape(text)
    safe = safe.replace("→", "-&gt;").replace("—", "-").replace("–", "-").replace("₹", "Rs. ")

    # Stash inline code spans so asterisks inside code (e.g. app/models/*) aren't parsed as italic.
    code_spans: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        idx = len(code_spans)
        code_spans.append(f'<font name="Courier" color="#8E281E">{match.group(1)}</font>')
        return f"\x00CODE{idx}\x00"

    safe = re.sub(r"`([^`]+)`", _stash_code, safe)
    safe = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", safe)
    safe = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", safe)

    for idx, html in enumerate(code_spans):
        safe = safe.replace(f"\x00CODE{idx}\x00", html)
    return safe


def _append_markdown(story: list, md_text: str, styles: dict[str, ParagraphStyle], *, skip_mermaid: bool = True) -> None:
    lines = md_text.splitlines()
    in_code = False
    code_lang = ""
    code_buf: list[str] = []

    for raw in lines:
        stripped = raw.strip()

        if stripped.startswith("```"):
            if not in_code:
                in_code = True
                code_lang = stripped[3:].strip().lower()
                code_buf = []
            else:
                in_code = False
                if not (skip_mermaid and code_lang == "mermaid"):
                    block = "\n".join(code_buf)
                    story.append(Preformatted(block, styles["code"]))
                    story.append(Spacer(1, 5))
                code_lang = ""
            continue

        if in_code:
            code_buf.append(raw)
            continue

        if not stripped:
            story.append(Spacer(1, 3))
            continue

        if stripped == "---":
            story.append(Spacer(1, 4))
            story.append(HRFlowable(width="100%", thickness=0.6, color=BORDER))
            story.append(Spacer(1, 6))
            continue

        if stripped.startswith("# "):
            story.append(Paragraph(_inline_md_to_rl(stripped[2:].strip()), styles["h1"]))
        elif stripped.startswith("## "):
            story.append(Paragraph(_inline_md_to_rl(stripped[3:].strip()), styles["h2"]))
        elif stripped.startswith("### "):
            story.append(Paragraph(_inline_md_to_rl(stripped[4:].strip()), styles["h3"]))
        elif stripped.startswith("> "):
            story.append(Paragraph(_inline_md_to_rl(stripped[2:].strip()), styles["callout"]))
        elif re.match(r"^[-*]\s+", stripped):
            content = re.sub(r"^[-*]\s+", "", stripped)
            story.append(Paragraph(f"&bull; {_inline_md_to_rl(content)}", styles["bullet"]))
        elif re.match(r"^\d+\.\s+", stripped):
            story.append(Paragraph(_inline_md_to_rl(stripped), styles["bullet"]))
        else:
            story.append(Paragraph(_inline_md_to_rl(stripped), styles["body"]))


def _footer(canvas, doc) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(1.8 * cm, 1.1 * cm, "Tomato Live — India AI Open Round 2 | Complete Study Guide (Phases 1-5)")
    canvas.drawRightString(A4[0] - 1.8 * cm, 1.1 * cm, f"Page {doc.page}")
    canvas.restoreState()


def build_pdf() -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(OUTPUT_PDF),
        pagesize=A4,
        leftMargin=1.8 * cm,
        rightMargin=1.8 * cm,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        title="Tomato Live — Backend Study Guide (Phase 1)",
        author="Tomato Live Engineering",
    )

    base = getSampleStyleSheet()
    styles: dict[str, ParagraphStyle] = {
        "cover_tag": ParagraphStyle(
            "cover_tag", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=10,
            textColor=TOMATO, alignment=TA_CENTER, spaceAfter=10,
        ),
        "cover_title": ParagraphStyle(
            "cover_title", parent=base["Title"], fontName="Helvetica-Bold", fontSize=28,
            leading=34, textColor=SLATE, alignment=TA_CENTER, spaceAfter=10,
        ),
        "cover_sub": ParagraphStyle(
            "cover_sub", parent=base["Normal"], fontName="Helvetica", fontSize=12.5,
            leading=18, textColor=MUTED, alignment=TA_CENTER, spaceAfter=24,
        ),
        "h1": ParagraphStyle(
            "h1", parent=base["Heading1"], fontName="Helvetica-Bold", fontSize=16,
            leading=20, textColor=TOMATO_DARK, spaceBefore=12, spaceAfter=6,
        ),
        "h2": ParagraphStyle(
            "h2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=12.5,
            leading=16, textColor=SLATE, spaceBefore=10, spaceAfter=4,
        ),
        "h3": ParagraphStyle(
            "h3", parent=base["Heading3"], fontName="Helvetica-Bold", fontSize=10.5,
            leading=14, textColor=BLUE, spaceBefore=7, spaceAfter=2,
        ),
        "body": ParagraphStyle(
            "body", parent=base["Normal"], fontName="Helvetica", fontSize=9.2,
            leading=13.2, textColor=SLATE, alignment=TA_LEFT, spaceAfter=3,
        ),
        "bullet": ParagraphStyle(
            "bullet", parent=base["Normal"], fontName="Helvetica", fontSize=9.0,
            leading=12.8, textColor=SLATE, leftIndent=14, firstLineIndent=-8, spaceAfter=2,
        ),
        "callout": ParagraphStyle(
            "callout", parent=base["Normal"], fontName="Helvetica-Oblique", fontSize=9.0,
            leading=12.6, textColor=TOMATO_DARK, backColor=TOMATO_SOFT,
            borderPadding=6, spaceBefore=4, spaceAfter=6,
        ),
        "code": ParagraphStyle(
            "code", parent=base["Code"], fontName="Courier", fontSize=7.2,
            leading=9.6, textColor=SLATE, backColor=BG_LIGHT,
            borderColor=BORDER, borderWidth=0.5, borderPadding=5,
        ),
    }

    story: list = []

    # Cover Page
    story.append(Spacer(1, 3.2 * cm))
    story.append(Paragraph("INDIA AI OPEN — ROUND 2", styles["cover_tag"]))
    story.append(Paragraph("TOMATO LIVE<br/>BACKEND STUDY GUIDE", styles["cover_title"]))
    story.append(
        Paragraph(
            "Complete Edition (Phases 1-5): Foundation, Payments, Dispatch, SSE, ETA, AI, Security &amp; Deployment<br/>"
            "FastAPI &bull; PostgreSQL 16 &bull; Redis 7 &bull; ARQ &bull; SSE &bull; Gemini Tools &bull; Prometheus &bull; Render",
            styles["cover_sub"],
        )
    )
    summary_table = Table(
        [
            ["Edition", "Final Complete Study Guide — Prompts 1-5 / 5"],
            ["Language", "Beginner-Friendly Hinglish + English"],
            ["Contents", "10 Vector Diagrams + Full Guide + 48 Q&A + Revision Sheet + Glossary"],
            ["Tables", "11 relational tables (incl. outbox next_retry_at + DLQ status)"],
            ["Source Docs", "docs/STUDY_GUIDE.md & docs/INTERVIEW_QUESTIONS.md"],
        ],
        colWidths=[3.6 * cm, 12.2 * cm],
    )
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), TOMATO_SOFT),
                ("BACKGROUND", (1, 0), (1, -1), BG_LIGHT),
                ("TEXTCOLOR", (0, 0), (0, -1), TOMATO_DARK),
                ("TEXTCOLOR", (1, 0), (1, -1), SLATE),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (1, 0), (1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ]
        )
    )
    story.append(summary_table)
    story.append(PageBreak())

    # Visual Diagrams Page
    story.append(Paragraph("Visual System Diagrams (Phase 1)", styles["h1"]))
    story.append(Spacer(1, 4))
    story.append(diagram_architecture())
    story.append(Spacer(1, 10))
    story.append(diagram_auth_flow())
    story.append(Spacer(1, 10))
    story.append(diagram_order_flow())
    story.append(PageBreak())

    story.append(diagram_state_machine())
    story.append(Spacer(1, 14))
    story.append(diagram_er())
    story.append(PageBreak())

    story.append(Paragraph("Visual System Diagrams (Phase 2)", styles["h1"]))
    story.append(Spacer(1, 4))
    story.append(diagram_webhook_hmac())
    story.append(Spacer(1, 12))
    story.append(diagram_outbox_dispatch())
    story.append(Spacer(1, 12))
    story.append(diagram_concurrency_accept())
    story.append(PageBreak())

    story.append(Paragraph("Visual System Diagrams (Phase 3)", styles["h1"]))
    story.append(Spacer(1, 6))
    story.append(diagram_sse_pubsub())
    story.append(Spacer(1, 14))
    story.append(diagram_ai_support())
    story.append(PageBreak())

    # Study Guide content
    if STUDY_MD.exists():
        _append_markdown(story, STUDY_MD.read_text(encoding="utf-8"), styles)
    story.append(PageBreak())

    # Interview Questions content
    if INTERVIEW_MD.exists():
        _append_markdown(story, INTERVIEW_MD.read_text(encoding="utf-8"), styles)

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    print(f"Generated PDF successfully: {OUTPUT_PDF} ({OUTPUT_PDF.stat().st_size} bytes)")


if __name__ == "__main__":
    build_pdf()
