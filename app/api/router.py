from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import admin, auth, eval as eval_routes, orders, payments, restaurants, riders, support

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(restaurants.router)
api_router.include_router(orders.router)
api_router.include_router(payments.router)
api_router.include_router(riders.router)
api_router.include_router(support.router)
api_router.include_router(admin.router)
api_router.include_router(eval_routes.router)
