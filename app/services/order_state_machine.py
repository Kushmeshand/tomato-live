from __future__ import annotations

from dataclasses import dataclass

from app.core.errors import ConflictError, ForbiddenError
from app.models.enums import OrderStatus, PaymentStatus, UserRole
from app.models.order import Order
from app.models.user import User


@dataclass(frozen=True)
class TransitionRule:
    allowed_roles: frozenset[UserRole]
    timestamp_field: str | None = None
    requires_payment_captured: bool = False


# Strict Finite State Machine (FSM) for public POST /api/orders/{id}/status transitions.
# IMPORTANT: PENDING_PAYMENT -> PLACED is intentionally NOT exposed here. It can only be
# triggered internally by the verified payment confirmation workflow (Prompt 2).
ALLOWED_TRANSITIONS: dict[tuple[OrderStatus, OrderStatus], TransitionRule] = {
    (OrderStatus.PENDING_PAYMENT, OrderStatus.CANCELLED): TransitionRule(
        allowed_roles=frozenset({UserRole.CUSTOMER, UserRole.ADMIN}),
        timestamp_field="cancelled_at",
    ),
    (OrderStatus.PLACED, OrderStatus.ACCEPTED): TransitionRule(
        allowed_roles=frozenset({UserRole.RESTAURANT, UserRole.ADMIN}),
        timestamp_field="accepted_at",
        requires_payment_captured=True,
    ),
    (OrderStatus.PLACED, OrderStatus.CANCELLED): TransitionRule(
        allowed_roles=frozenset({UserRole.CUSTOMER, UserRole.RESTAURANT, UserRole.ADMIN}),
        timestamp_field="cancelled_at",
    ),
    (OrderStatus.ACCEPTED, OrderStatus.READY): TransitionRule(
        allowed_roles=frozenset({UserRole.RESTAURANT, UserRole.ADMIN}),
        timestamp_field="ready_at",
    ),
    (OrderStatus.ACCEPTED, OrderStatus.CANCELLED): TransitionRule(
        allowed_roles=frozenset({UserRole.RESTAURANT, UserRole.ADMIN}),
        timestamp_field="cancelled_at",
    ),
    (OrderStatus.READY, OrderStatus.PICKED_UP): TransitionRule(
        allowed_roles=frozenset({UserRole.RIDER, UserRole.ADMIN}),
        timestamp_field="picked_up_at",
    ),
    (OrderStatus.READY, OrderStatus.CANCELLED): TransitionRule(
        allowed_roles=frozenset({UserRole.ADMIN}),
        timestamp_field="cancelled_at",
    ),
    (OrderStatus.PICKED_UP, OrderStatus.DELIVERED): TransitionRule(
        allowed_roles=frozenset({UserRole.RIDER, UserRole.ADMIN}),
        timestamp_field="delivered_at",
    ),
}

# Legal forward lifecycle order for helpful error messaging & validation.
TERMINAL_STATUSES: frozenset[OrderStatus] = frozenset(
    {OrderStatus.DELIVERED, OrderStatus.CANCELLED}
)


def validate_public_transition(
    *,
    order: Order,
    target_status: OrderStatus,
    actor: User,
) -> TransitionRule:
    """Validate whether actor can transition order to target_status via public API."""
    current_status = order.status

    # Explicit business rule guard: orders cannot leave PENDING_PAYMENT into PLACED/ACCEPTED
    # via the public status endpoint — payment workflow (Prompt 2) owns PENDING_PAYMENT -> PLACED.
    if current_status == OrderStatus.PENDING_PAYMENT and target_status in {
        OrderStatus.PLACED,
        OrderStatus.ACCEPTED,
    }:
        raise ConflictError(
            code="PAYMENT_REQUIRED",
            message=(
                f"Order cannot transition from {current_status.value} to {target_status.value} "
                "before payment is successfully captured."
            ),
        )

    if current_status == target_status:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Order is already in status {current_status.value}.",
        )

    if current_status in TERMINAL_STATUSES:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Order is in terminal status {current_status.value} and cannot be modified.",
        )

    rule = ALLOWED_TRANSITIONS.get((current_status, target_status))
    if rule is None:
        raise ConflictError(
            code="INVALID_STATE_TRANSITION",
            message=f"Illegal order status transition: {current_status.value} -> {target_status.value}.",
        )

    # Role check
    if actor.role not in rule.allowed_roles:
        raise ForbiddenError(
            code="FORBIDDEN",
            message=(
                f"Role '{actor.role.value}' is not allowed to transition order "
                f"from {current_status.value} to {target_status.value}."
            ),
        )

    # Row-level ownership check
    if actor.role == UserRole.CUSTOMER:
        if order.customer is None or order.customer.user_id != actor.id:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="You can only modify your own orders.",
            )
    elif actor.role == UserRole.RESTAURANT:
        if order.restaurant is None or order.restaurant.owner_id != actor.id:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="You can only update orders belonging to your own restaurant.",
            )
    elif actor.role == UserRole.RIDER:
        if order.rider is None or order.rider.user_id != actor.id:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="Only the assigned rider can update delivery status for this order.",
            )

    # Extra payment invariant guard before accepting an order
    if rule.requires_payment_captured and order.payment_status != PaymentStatus.CAPTURED:
        raise ConflictError(
            code="PAYMENT_REQUIRED",
            message="Order cannot be accepted until payment is captured.",
        )

    return rule
