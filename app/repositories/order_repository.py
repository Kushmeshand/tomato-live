from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.customer import Customer
from app.models.enums import OrderStatus, PaymentStatus
from app.models.order import Order
from app.models.order_item import OrderItem
from app.models.payment import Payment
from app.models.rider import Rider


class OrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, order_id: UUID) -> Order | None:
        stmt = (
            select(Order)
            .options(
                selectinload(Order.items),
                selectinload(Order.customer).selectinload(Customer.user),
                selectinload(Order.restaurant),
                selectinload(Order.rider).selectinload(Rider.user),
                selectinload(Order.payments),
            )
            .where(Order.id == order_id)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_order_with_payment(
        self,
        *,
        customer_id: UUID,
        restaurant_id: UUID,
        total: Decimal,
        delivery_address: str,
        delivery_latitude: float,
        delivery_longitude: float,
        notes: str | None,
        items_data: list[dict[str, object]],
        payment_idempotency_key: str | None = None,
    ) -> Order:
        order = Order(
            customer_id=customer_id,
            restaurant_id=restaurant_id,
            status=OrderStatus.PENDING_PAYMENT,
            payment_status=PaymentStatus.PENDING,
            total=total,
            currency="INR",
            delivery_address=delivery_address,
            delivery_latitude=delivery_latitude,
            delivery_longitude=delivery_longitude,
            notes=notes,
        )
        self.session.add(order)
        await self.session.flush()

        for item in items_data:
            order_item = OrderItem(
                order_id=order.id,
                menu_item_id=str(item["menu_item_id"]),
                item_name=str(item["item_name"]),
                unit_price=Decimal(str(item["unit_price"])),
                quantity=int(item["quantity"]),  # type: ignore[arg-type]
                line_total=Decimal(str(item["line_total"])),
            )
            self.session.add(order_item)

        payment = Payment(
            order_id=order.id,
            provider="mock_razorpay",
            amount=total,
            currency="INR",
            status=PaymentStatus.PENDING,
            idempotency_key=payment_idempotency_key,
        )
        self.session.add(payment)
        await self.session.flush()

        return order
