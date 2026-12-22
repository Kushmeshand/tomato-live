from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import ForbiddenError, NotFoundError
from app.models.enums import UserRole
from app.models.order import Order
from app.models.user import User
from app.repositories.order_repository import OrderRepository
from app.schemas.support import SupportAskResponse
from app.services.support_tools import GEMINI_TOOL_DECLARATIONS, SupportTools

logger = logging.getLogger("tomato_live.support")

SYSTEM_PROMPT = (
    "You are Tomato Live's order support assistant. "
    "STRICT GROUNDING RULES: "
    "1. ALWAYS call the provided backend tools before answering factual questions about the order. "
    "2. NEVER invent an order status, rider location, ETA, or payment confirmation. "
    "3. If a tool returns available=false or null data, explicitly state that the information is unavailable. "
    "4. Clearly note when an ETA is a Haversine straight-line baseline estimate and not an exact road ETA. "
    "5. Keep answers concise, polite, and grounded strictly in tool outputs."
)


class SupportService:
    """Grounded AI order support using Gemini function calling with deterministic fallback."""

    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self.session = session
        self.redis = redis
        self.order_repo = OrderRepository(session)
        self.tools = SupportTools(session, redis=redis)

    @staticmethod
    def _assert_can_ask(*, order: Order, actor: User) -> None:
        if actor.role == UserRole.ADMIN:
            return
        if actor.role == UserRole.CUSTOMER and order.customer and order.customer.user_id == actor.id:
            return
        if actor.role == UserRole.RESTAURANT and order.restaurant and order.restaurant.owner_id == actor.id:
            return
        if actor.role == UserRole.RIDER and order.rider and order.rider.user_id == actor.id:
            return
        raise ForbiddenError(
            code="FORBIDDEN",
            message="You are not authorized to access support information for this order.",
        )

    async def ask(self, *, order_id: UUID, question: str, actor: User) -> SupportAskResponse:
        order = await self.order_repo.get_by_id(order_id)
        if order is None:
            raise NotFoundError(code="ORDER_NOT_FOUND", message=f"Order '{order_id}' was not found.")

        self._assert_can_ask(order=order, actor=actor)

        # Always collect grounded dispatch/delay info only via tools; try Gemini first if configured.
        if settings.GEMINI_API_KEY:
            try:
                answer, used_tools, tool_outputs = await self._ask_gemini(
                    order_id=order_id,
                    question=question,
                )
                delay_analysis = None
                if "get_dispatch_information" in tool_outputs:
                    delay_analysis = tool_outputs["get_dispatch_information"].get("delay_analysis")
                return SupportAskResponse(
                    order_id=order_id,
                    answer=answer,
                    mode="gemini",
                    used_tools=used_tools,
                    delay_analysis=delay_analysis,
                )
            except Exception as exc:
                logger.warning(
                    "Gemini API unavailable; falling back to deterministic grounded support",
                    extra={
                        "event": "ai_support_fallback",
                        "order_id": str(order_id),
                        "error": str(exc),
                    },
                )

        return await self._deterministic_fallback(order_id=order_id, question=question)

    async def _ask_gemini(
        self,
        *,
        order_id: UUID,
        question: str,
    ) -> tuple[str, list[str], dict[str, dict[str, Any]]]:
        """Run Gemini REST function-calling loop strictly scoped to pre-verified order_id."""
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{settings.GEMINI_MODEL}:generateContent"
        )
        contents: list[dict[str, Any]] = [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            f"Order ID: {order_id}\n"
                            f"Customer question: {question}\n"
                            "Use the tools to verify live facts before responding."
                        )
                    }
                ],
            }
        ]
        used_tools: list[str] = []
        tool_outputs: dict[str, dict[str, Any]] = {}

        async with httpx.AsyncClient(timeout=settings.GEMINI_TIMEOUT_SECONDS) as client:
            for _round in range(4):
                body = {
                    "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                    "contents": contents,
                    "tools": [{"functionDeclarations": GEMINI_TOOL_DECLARATIONS}],
                }
                resp = await client.post(
                    url,
                    params={"key": settings.GEMINI_API_KEY},
                    json=body,
                )
                resp.raise_for_status()
                data = resp.json()

                candidates = data.get("candidates") or []
                if not candidates:
                    raise RuntimeError("Gemini returned no candidates.")
                content = candidates[0].get("content") or {}
                parts = content.get("parts") or []
                contents.append({"role": "model", "parts": parts})

                function_calls = [p["functionCall"] for p in parts if "functionCall" in p]
                if not function_calls:
                    text_parts = [p.get("text", "") for p in parts if "text" in p]
                    final_answer = "\n".join(t.strip() for t in text_parts if t.strip())
                    if not final_answer:
                        raise RuntimeError("Gemini returned an empty final answer.")
                    return final_answer, used_tools, tool_outputs

                response_parts: list[dict[str, Any]] = []
                for call in function_calls:
                    tool_name = str(call.get("name", ""))
                    output = await self.tools.execute_tool(tool_name, order_id)
                    used_tools.append(tool_name)
                    tool_outputs[tool_name] = output
                    response_parts.append(
                        {
                            "functionResponse": {
                                "name": tool_name,
                                "response": output,
                            }
                        }
                    )
                contents.append({"role": "user", "parts": response_parts})

        raise RuntimeError("Gemini exceeded maximum tool-calling rounds.")

    async def _deterministic_fallback(
        self,
        *,
        order_id: UUID,
        question: str,
    ) -> SupportAskResponse:
        """Grounded deterministic answer using the exact same backend tools (zero fabrication)."""
        q = question.lower()
        used_tools: list[str] = []

        details = await self.tools.execute_tool("get_order_details", order_id)
        used_tools.append("get_order_details")
        timeline = await self.tools.execute_tool("get_order_timeline", order_id)
        used_tools.append("get_order_timeline")
        dispatch = await self.tools.execute_tool("get_dispatch_information", order_id)
        used_tools.append("get_dispatch_information")
        location = await self.tools.execute_tool("get_rider_location", order_id)
        used_tools.append("get_rider_location")
        eta = await self.tools.execute_tool("calculate_current_eta", order_id)
        used_tools.append("calculate_current_eta")

        lines: list[str] = []
        status = details.get("status", "UNKNOWN")
        pay_status = details.get("payment_status", "UNKNOWN")
        lines.append(f"Current order status: {status} (payment status: {pay_status}).")

        if details.get("rider_assigned"):
            if location.get("available"):
                lines.append(
                    f"Rider assigned ({details['rider_id']}). Latest location: "
                    f"lat={location['lat']}, lng={location['lng']} "
                    f"(online={location['is_online']}, last_seen={location['last_seen']})."
                )
            else:
                lines.append(
                    f"Rider assigned ({details['rider_id']}), but live rider location is currently unavailable."
                )
        else:
            lines.append("No rider is currently assigned to this order.")

        if eta.get("eta_minutes") is not None:
            lines.append(
                f"Estimated ETA: {eta['eta_minutes']} minutes "
                f"(straight-line distance: {eta.get('straight_line_distance_km')} km). "
                f"Note: {eta.get('disclaimer')}"
            )
        else:
            reason = eta.get("unavailable_reason") or "unavailable"
            lines.append(f"Current ETA is unavailable (reason: {reason}).")

        delay = dispatch.get("delay_analysis")
        if delay and (
            any(word in q for word in ("late", "delay", "why", "dispatch", "rider", "assign"))
            or delay.get("category") != "UNKNOWN"
        ):
            lines.append(
                f"Delay classification: {delay['category']} — {delay['explanation']} "
                f"Suggested action: {delay['suggested_action']}"
            )
            if delay.get("evidence"):
                lines.append("Evidence: " + " | ".join(delay["evidence"]))

        if timeline.get("available") and any(word in q for word in ("when", "timeline", "history", "late")):
            ts = {k: v for k, v in (timeline.get("timestamps") or {}).items() if v is not None}
            if ts:
                formatted = ", ".join(f"{k}={v}" for k, v in ts.items())
                lines.append(f"Recorded timeline: {formatted}.")

        return SupportAskResponse(
            order_id=order_id,
            answer=" ".join(lines),
            mode="fallback",
            used_tools=used_tools,
            delay_analysis=delay,
        )
