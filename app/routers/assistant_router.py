from __future__ import annotations

import hashlib
from typing import Annotated, Protocol, cast
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, Query, Request, status
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.authorization import (
    AuthenticatedPrincipal,
    get_current_principal,
    get_optional_principal,
    require_any_permission,
)
from app.core.client_ip import get_client_ip
from app.core.exceptions import RateLimitException
from app.database.redis import redis_client
from app.database.session import get_db
from app.managers.assistant_manager import AssistantManager
from app.schemas.assistant_schema import (
    AssistantChatRequest,
    AssistantChatResponse,
    AssistantEscalateRequest,
    AssistantEscalateResponse,
    AssistantInsightsResponse,
    AssistantMenuResponse,
    AssistantMessageRecord,
)

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/assistant", tags=["assistant"])

DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
OptionalPrincipal = Annotated[AuthenticatedPrincipal | None, Depends(get_optional_principal)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]


class _RateLimitRedis(Protocol):
    async def incr(self, name: str) -> int: ...

    async def expire(self, name: str, time: int) -> bool: ...


async def check_assistant_rate_limit(
    *,
    request: Request,
    principal: AuthenticatedPrincipal | None,
    store: _RateLimitRedis | None = None,
) -> None:
    """Enforce per-IP and per-user rate limits on assistant endpoints."""
    settings = get_settings()
    redis_store = store or cast(_RateLimitRedis, redis_client)
    ip_hash = hashlib.sha256(get_client_ip(request).encode("utf-8")).hexdigest()
    keys = [f"assistant:rate:ip:{ip_hash}"]
    if principal is not None:
        keys.append(f"assistant:rate:user:{principal.user_id}")
    for key in keys:
        try:
            attempts = await redis_store.incr(key)
            if attempts == 1:
                await redis_store.expire(key, settings.ai_rate_limit_window_seconds)
        except (RedisError, OSError) as exc:
            logger.warning("assistant_rate_limit_unavailable", error_type=type(exc).__name__)
            return
        if attempts > settings.ai_rate_limit_max_requests:
            raise RateLimitException("Too many assistant requests; please try again shortly")


async def assistant_rate_limit_dependency(
    request: Request,
    principal: OptionalPrincipal = None,
) -> None:
    await check_assistant_rate_limit(request=request, principal=principal)


@router.get("/menu", response_model=AssistantMenuResponse)
async def get_assistant_menu(session: DatabaseSession) -> AssistantMenuResponse:
    return await AssistantManager(session).get_menu()


@router.post(
    "/chat",
    response_model=AssistantChatResponse,
    dependencies=[Depends(assistant_rate_limit_dependency)],
)
async def chat_with_assistant(
    payload: AssistantChatRequest,
    session: DatabaseSession,
    principal: OptionalPrincipal = None,
) -> AssistantChatResponse:
    return await AssistantManager(session).chat(principal=principal, payload=payload)


@router.post(
    "/escalate",
    status_code=status.HTTP_201_CREATED,
    response_model=AssistantEscalateResponse,
    dependencies=[Depends(assistant_rate_limit_dependency)],
)
async def escalate_to_support_ticket(
    payload: AssistantEscalateRequest,
    session: DatabaseSession,
    principal: OptionalPrincipal = None,
) -> AssistantEscalateResponse:
    if principal is not None:
        require_any_permission(principal, "support:create_own", "support:manage")
    return await AssistantManager(session).escalate_to_ticket(
        principal=principal,
        payload=payload,
    )


@router.get("/sessions/{session_id}/messages", response_model=list[AssistantMessageRecord])
async def list_assistant_session_messages(
    session_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> list[AssistantMessageRecord]:
    return await AssistantManager(session).get_session_messages(
        session_id=session_id,
        principal=principal,
    )


@router.get("/insights", response_model=AssistantInsightsResponse)
async def get_assistant_insights(
    session: DatabaseSession,
    principal: CurrentPrincipal,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AssistantInsightsResponse:
    require_any_permission(principal, "support:manage", "content:manage")
    return await AssistantManager(session).get_insights(
        principal=principal,
        limit=page_size,
        offset=(page - 1) * page_size,
    )
