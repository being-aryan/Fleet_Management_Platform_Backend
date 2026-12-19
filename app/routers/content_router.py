from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import (
    AuthenticatedPrincipal,
    get_current_principal,
    get_optional_principal,
    require_permission,
)
from app.database.session import get_db
from app.managers.support_manager import FaqManager, StaticContentManager
from app.schemas.support_schema import (
    FaqCreate,
    FaqPage,
    FaqResponse,
    FaqUpdate,
    StaticContentCreate,
    StaticContentPage,
    StaticContentResponse,
    StaticContentUpdate,
)

router = APIRouter(tags=["content"])

DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
OptionalPrincipal = Annotated[AuthenticatedPrincipal | None, Depends(get_optional_principal)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]
CanManageContent = Depends(require_permission("content:manage"))


@router.get("/faqs", response_model=FaqPage)
async def list_faqs(
    session: DatabaseSession,
    principal: OptionalPrincipal = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    category: str | None = None,
    include_unpublished: bool = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> FaqPage:
    return await FaqManager(session).list_faqs(
        principal=principal,
        search=search,
        category=category,
        include_unpublished=include_unpublished,
        page=page,
        page_size=page_size,
    )


@router.get("/faqs/{faq_id}", response_model=FaqResponse)
async def get_faq(
    faq_id: UUID,
    session: DatabaseSession,
    principal: OptionalPrincipal = None,
) -> FaqResponse:
    return await FaqManager(session).get_faq(faq_id=faq_id, principal=principal)


@router.post(
    "/faqs",
    status_code=status.HTTP_201_CREATED,
    response_model=FaqResponse,
    dependencies=[CanManageContent],
)
async def create_faq(
    payload: FaqCreate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> FaqResponse:
    return await FaqManager(session).create_faq(principal=principal, payload=payload)


@router.patch("/faqs/{faq_id}", response_model=FaqResponse, dependencies=[CanManageContent])
async def update_faq(
    faq_id: UUID,
    payload: FaqUpdate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> FaqResponse:
    return await FaqManager(session).update_faq(faq_id=faq_id, principal=principal, payload=payload)


@router.delete(
    "/faqs/{faq_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[CanManageContent],
)
async def delete_faq(
    faq_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> Response:
    await FaqManager(session).delete_faq(faq_id=faq_id, principal=principal)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/static-content", response_model=StaticContentPage)
async def list_static_contents(
    session: DatabaseSession,
    principal: OptionalPrincipal = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    include_unpublished: bool = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> StaticContentPage:
    return await StaticContentManager(session).list_contents(
        principal=principal,
        search=search,
        include_unpublished=include_unpublished,
        page=page,
        page_size=page_size,
    )


@router.get("/static-content/{slug}", response_model=StaticContentResponse)
async def get_static_content(
    slug: str,
    session: DatabaseSession,
    principal: OptionalPrincipal = None,
) -> StaticContentResponse:
    return await StaticContentManager(session).get_by_slug(slug=slug, principal=principal)


@router.post(
    "/static-content",
    status_code=status.HTTP_201_CREATED,
    response_model=StaticContentResponse,
    dependencies=[CanManageContent],
)
async def create_static_content(
    payload: StaticContentCreate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> StaticContentResponse:
    return await StaticContentManager(session).create_content(
        principal=principal,
        payload=payload,
    )


@router.patch(
    "/static-content/{slug}",
    response_model=StaticContentResponse,
    dependencies=[CanManageContent],
)
async def update_static_content(
    slug: str,
    payload: StaticContentUpdate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> StaticContentResponse:
    return await StaticContentManager(session).update_content(
        slug=slug,
        principal=principal,
        payload=payload,
    )


@router.delete(
    "/static-content/{slug}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[CanManageContent],
)
async def delete_static_content(
    slug: str,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> Response:
    await StaticContentManager(session).delete_content(slug=slug, principal=principal)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
