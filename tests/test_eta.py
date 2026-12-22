from __future__ import annotations

from app.models.enums import OrderStatus
from app.services.eta_service import ETAService
from app.services.location_service import haversine_km


def test_haversine_known_distance_bengaluru() -> None:
    # Koramangala (12.9352, 77.6245) to Indiranagar (12.9784, 77.6408) ~5.1 km straight-line
    d = haversine_km(12.9352, 77.6245, 12.9784, 77.6408)
    assert 4.5 <= d <= 5.8
    assert haversine_km(12.9352, 77.6245, 12.9352, 77.6245) == 0.0


def test_eta_valid_and_clearly_labeled_not_exact_road() -> None:
    service = ETAService(avg_speed_kmh=24.0, road_factor=1.3, prep_buffer_minutes=10)
    eta = service.calculate_eta(
        order_status=OrderStatus.PICKED_UP,
        restaurant_lat=12.9352,
        restaurant_lng=77.6245,
        delivery_lat=12.9784,
        delivery_lng=77.6408,
        rider_lat=12.9500,
        rider_lng=77.6300,
    )
    assert eta.eta_minutes is not None and eta.eta_minutes > 0
    assert eta.is_exact_road_eta is False
    assert eta.distance_basis == "haversine_straight_line_baseline"
    assert "NOT an exact road-network" in eta.disclaimer
    assert eta.stage == "in_transit_to_customer"


def test_eta_updates_as_rider_moves_closer() -> None:
    service = ETAService(avg_speed_kmh=24.0, road_factor=1.3, prep_buffer_minutes=0)
    far = service.calculate_eta(
        order_status=OrderStatus.PICKED_UP,
        restaurant_lat=12.9352,
        restaurant_lng=77.6245,
        delivery_lat=12.9784,
        delivery_lng=77.6408,
        rider_lat=12.9352,
        rider_lng=77.6245,
    )
    near = service.calculate_eta(
        order_status=OrderStatus.PICKED_UP,
        restaurant_lat=12.9352,
        restaurant_lng=77.6245,
        delivery_lat=12.9784,
        delivery_lng=77.6408,
        rider_lat=12.9750,
        rider_lng=77.6395,
    )
    assert far.eta_minutes is not None and near.eta_minutes is not None
    assert near.eta_minutes < far.eta_minutes


def test_eta_missing_gps_returns_unavailable_never_invents() -> None:
    service = ETAService()
    eta = service.calculate_eta(
        order_status=OrderStatus.PICKED_UP,
        restaurant_lat=12.9352,
        restaurant_lng=77.6245,
        delivery_lat=12.9784,
        delivery_lng=77.6408,
        rider_lat=None,
        rider_lng=None,
    )
    assert eta.eta_minutes is None
    assert eta.unavailable_reason == "rider_location_unavailable"


def test_eta_pickup_stage_and_terminal_states() -> None:
    service = ETAService(prep_buffer_minutes=10)
    accepted = service.calculate_eta(
        order_status=OrderStatus.ACCEPTED,
        restaurant_lat=12.9352,
        restaurant_lng=77.6245,
        delivery_lat=12.9784,
        delivery_lng=77.6408,
        rider_lat=12.9300,
        rider_lng=77.6200,
    )
    ready = service.calculate_eta(
        order_status=OrderStatus.READY,
        restaurant_lat=12.9352,
        restaurant_lng=77.6245,
        delivery_lat=12.9784,
        delivery_lng=77.6408,
        rider_lat=12.9300,
        rider_lng=77.6200,
    )
    assert accepted.eta_minutes is not None and ready.eta_minutes is not None
    assert accepted.eta_minutes > ready.eta_minutes  # includes prep buffer

    delivered = service.calculate_eta(
        order_status=OrderStatus.DELIVERED,
        restaurant_lat=12.9352,
        restaurant_lng=77.6245,
        delivery_lat=12.9784,
        delivery_lng=77.6408,
    )
    assert delivered.eta_minutes == 0

    cancelled = service.calculate_eta(
        order_status=OrderStatus.CANCELLED,
        restaurant_lat=12.9352,
        restaurant_lng=77.6245,
        delivery_lat=12.9784,
        delivery_lng=77.6408,
    )
    assert cancelled.eta_minutes is None
