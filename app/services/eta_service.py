from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

from app.core.config import settings
from app.models.enums import OrderStatus
from app.services.location_service import haversine_km


class DistanceProvider(Protocol):
    """Pluggable routing/distance provider (swap Haversine with Google/OSRM later)."""

    basis: str

    def distance_km(self, lat1: float, lng1: float, lat2: float, lng2: float) -> float: ...


class HaversineDistanceProvider:
    """Straight-line great-circle distance baseline (NOT exact road routing)."""

    basis = "haversine_straight_line_baseline"

    def distance_km(self, lat1: float, lng1: float, lat2: float, lng2: float) -> float:
        return haversine_km(lat1, lng1, lat2, lng2)


@dataclass(frozen=True)
class ETAResult:
    eta_minutes: int | None
    straight_line_distance_km: float | None
    pickup_distance_km: float | None
    delivery_distance_km: float | None
    distance_basis: str
    road_distance_factor: float
    is_exact_road_eta: bool
    stage: str
    disclaimer: str
    unavailable_reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "eta_minutes": self.eta_minutes,
            "straight_line_distance_km": self.straight_line_distance_km,
            "pickup_distance_km": self.pickup_distance_km,
            "delivery_distance_km": self.delivery_distance_km,
            "distance_basis": self.distance_basis,
            "road_distance_factor": self.road_distance_factor,
            "is_exact_road_eta": self.is_exact_road_eta,
            "stage": self.stage,
            "disclaimer": self.disclaimer,
            "unavailable_reason": self.unavailable_reason,
        }


class ETAService:
    """Stage-aware ETA estimation service using a pluggable distance provider."""

    DISCLAIMER = (
        "Estimated from Haversine straight-line baseline with a road-detour factor; "
        "this is NOT an exact road-network or live-traffic ETA."
    )

    def __init__(
        self,
        *,
        provider: DistanceProvider | None = None,
        avg_speed_kmh: float | None = None,
        road_factor: float | None = None,
        prep_buffer_minutes: int | None = None,
    ) -> None:
        self.provider: DistanceProvider = provider or HaversineDistanceProvider()
        self.avg_speed_kmh = max(
            1.0,
            avg_speed_kmh if avg_speed_kmh is not None else settings.ETA_AVG_SPEED_KMH,
        )
        self.road_factor = max(
            1.0,
            road_factor if road_factor is not None else settings.ETA_ROAD_DISTANCE_FACTOR,
        )
        self.prep_buffer_minutes = max(
            0,
            prep_buffer_minutes
            if prep_buffer_minutes is not None
            else settings.ETA_PREP_BUFFER_MINUTES,
        )

    def _travel_minutes(self, straight_line_km: float) -> float:
        effective_km = max(0.0, straight_line_km) * self.road_factor
        return (effective_km / self.avg_speed_kmh) * 60.0

    def calculate_eta(
        self,
        *,
        order_status: OrderStatus,
        restaurant_lat: float,
        restaurant_lng: float,
        delivery_lat: float,
        delivery_lng: float,
        rider_lat: float | None = None,
        rider_lng: float | None = None,
    ) -> ETAResult:
        rest_to_cust_km = round(
            max(0.0, self.provider.distance_km(restaurant_lat, restaurant_lng, delivery_lat, delivery_lng)),
            3,
        )

        if order_status == OrderStatus.DELIVERED:
            return ETAResult(
                eta_minutes=0,
                straight_line_distance_km=0.0,
                pickup_distance_km=0.0,
                delivery_distance_km=0.0,
                distance_basis=self.provider.basis,
                road_distance_factor=self.road_factor,
                is_exact_road_eta=False,
                stage="delivered",
                disclaimer=self.DISCLAIMER,
            )

        if order_status == OrderStatus.CANCELLED:
            return ETAResult(
                eta_minutes=None,
                straight_line_distance_km=None,
                pickup_distance_km=None,
                delivery_distance_km=None,
                distance_basis=self.provider.basis,
                road_distance_factor=self.road_factor,
                is_exact_road_eta=False,
                stage="cancelled",
                disclaimer=self.DISCLAIMER,
                unavailable_reason="order_cancelled",
            )

        if order_status == OrderStatus.PENDING_PAYMENT:
            return ETAResult(
                eta_minutes=None,
                straight_line_distance_km=rest_to_cust_km,
                pickup_distance_km=None,
                delivery_distance_km=rest_to_cust_km,
                distance_basis=self.provider.basis,
                road_distance_factor=self.road_factor,
                is_exact_road_eta=False,
                stage="awaiting_payment",
                disclaimer=self.DISCLAIMER,
                unavailable_reason="payment_pending",
            )

        if order_status == OrderStatus.PICKED_UP:
            if rider_lat is None or rider_lng is None:
                return ETAResult(
                    eta_minutes=None,
                    straight_line_distance_km=None,
                    pickup_distance_km=0.0,
                    delivery_distance_km=None,
                    distance_basis=self.provider.basis,
                    road_distance_factor=self.road_factor,
                    is_exact_road_eta=False,
                    stage="in_transit_to_customer",
                    disclaimer=self.DISCLAIMER,
                    unavailable_reason="rider_location_unavailable",
                )
            rider_to_cust_km = round(
                max(0.0, self.provider.distance_km(rider_lat, rider_lng, delivery_lat, delivery_lng)),
                3,
            )
            minutes = max(1, int(math.ceil(self._travel_minutes(rider_to_cust_km)))) if rider_to_cust_km > 0 else 0
            return ETAResult(
                eta_minutes=minutes,
                straight_line_distance_km=rider_to_cust_km,
                pickup_distance_km=0.0,
                delivery_distance_km=rider_to_cust_km,
                distance_basis=self.provider.basis,
                road_distance_factor=self.road_factor,
                is_exact_road_eta=False,
                stage="in_transit_to_customer",
                disclaimer=self.DISCLAIMER,
            )

        # PLACED / ACCEPTED / READY stages: require live rider GPS for a rider-backed ETA.
        if rider_lat is None or rider_lng is None:
            return ETAResult(
                eta_minutes=None,
                straight_line_distance_km=rest_to_cust_km,
                pickup_distance_km=None,
                delivery_distance_km=rest_to_cust_km,
                distance_basis=self.provider.basis,
                road_distance_factor=self.road_factor,
                is_exact_road_eta=False,
                stage="awaiting_rider_location",
                disclaimer=self.DISCLAIMER,
                unavailable_reason="rider_location_unavailable",
            )

        pickup_km = round(
            max(0.0, self.provider.distance_km(rider_lat, rider_lng, restaurant_lat, restaurant_lng)),
            3,
        )
        total_km = round(pickup_km + rest_to_cust_km, 3)
        travel_mins = self._travel_minutes(pickup_km) + self._travel_minutes(rest_to_cust_km)
        prep_mins = self.prep_buffer_minutes if order_status in {OrderStatus.PLACED, OrderStatus.ACCEPTED} else 0
        eta_mins = max(1, int(math.ceil(travel_mins + prep_mins)))

        return ETAResult(
            eta_minutes=eta_mins,
            straight_line_distance_km=total_km,
            pickup_distance_km=pickup_km,
            delivery_distance_km=rest_to_cust_km,
            distance_basis=self.provider.basis,
            road_distance_factor=self.road_factor,
            is_exact_road_eta=False,
            stage="pickup_and_delivery",
            disclaimer=self.DISCLAIMER,
        )
