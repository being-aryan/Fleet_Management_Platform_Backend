"""FastAPI application entry point and foundation health checks."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import ORJSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.database.redis import close_redis, redis_client
from app.database.session import SessionFactory, engine
from app.middleware.body_limit import BodySizeLimitMiddleware
from app.middleware.request_id import RequestIDMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware
from app.routers.admin_rbac_router import router as admin_rbac_router
from app.routers.assistant_router import router as assistant_router
from app.routers.audit_router import router as audit_router
from app.routers.auth_router import router as auth_router
from app.routers.booking_router import router as booking_router
from app.routers.branch_router import router as branch_router
from app.routers.content_router import router as content_router
from app.routers.dashboard_router import router as dashboard_router
from app.routers.driver_router import router as driver_router
from app.routers.inspection_router import router as inspection_router
from app.routers.invoice_router import router as invoice_router
from app.routers.maintenance_router import router as maintenance_router
from app.routers.notification_router import router as notification_router
from app.routers.payment_method_router import router as payment_method_router
from app.routers.payment_router import router as payment_router
from app.routers.review_router import router as review_router
from app.routers.subscription_router import router as subscription_router
from app.routers.support_router import router as support_router
from app.routers.user_admin_router import router as user_admin_router
from app.routers.vehicle_router import router as vehicle_router
from app.routers.webhook_router import router as webhook_router
from app.websocket.router import router as websocket_router
from app.workers.scheduler import start_scheduler, stop_scheduler

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    configure_logging(settings.environment)
    scheduler = start_scheduler()
    try:
        yield
    finally:
        stop_scheduler(scheduler)
        await close_redis()
        await engine.dispose()


app = FastAPI(
    title=settings.app_name,
    debug=settings.debug,
    default_response_class=ORJSONResponse,
    lifespan=lifespan,
    docs_url="/docs" if settings.environment == "local" else None,
    redoc_url="/redoc" if settings.environment == "local" else None,
    openapi_url="/openapi.json" if settings.environment == "local" else None,
)
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
)
register_exception_handlers(app)
app.include_router(auth_router, prefix=settings.api_v1_prefix)
app.include_router(audit_router, prefix=settings.api_v1_prefix)
app.include_router(booking_router, prefix=settings.api_v1_prefix)
app.include_router(branch_router, prefix=settings.api_v1_prefix)
app.include_router(dashboard_router, prefix=settings.api_v1_prefix)
app.include_router(driver_router, prefix=settings.api_v1_prefix)
app.include_router(inspection_router, prefix=settings.api_v1_prefix)
app.include_router(invoice_router, prefix=settings.api_v1_prefix)
app.include_router(maintenance_router, prefix=settings.api_v1_prefix)
app.include_router(payment_method_router, prefix=settings.api_v1_prefix)
app.include_router(payment_router, prefix=settings.api_v1_prefix)
app.include_router(subscription_router, prefix=settings.api_v1_prefix)
app.include_router(webhook_router, prefix=settings.api_v1_prefix)
app.include_router(review_router, prefix=settings.api_v1_prefix)
app.include_router(notification_router, prefix=settings.api_v1_prefix)
app.include_router(websocket_router, prefix=settings.api_v1_prefix)
app.include_router(vehicle_router, prefix=settings.api_v1_prefix)
app.include_router(user_admin_router, prefix=settings.api_v1_prefix)
app.include_router(admin_rbac_router, prefix=settings.api_v1_prefix)
app.include_router(support_router, prefix=settings.api_v1_prefix)
app.include_router(content_router, prefix=settings.api_v1_prefix)
app.include_router(assistant_router, prefix=settings.api_v1_prefix)


@app.get("/health/live", tags=["health"], summary="Check process liveness")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready", tags=["health"], summary="Check service dependencies")
async def ready() -> ORJSONResponse:
    try:
        async with SessionFactory() as session:
            await session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return ORJSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "dependencies": {"postgres": "unavailable", "redis": "not_checked"},
            },
        )
    try:
        await redis_client.ping()
    except RedisError:
        return ORJSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "dependencies": {"postgres": "ok", "redis": "unavailable"},
            },
        )
    return ORJSONResponse(
        content={"status": "ready", "dependencies": {"postgres": "ok", "redis": "ok"}}
    )
