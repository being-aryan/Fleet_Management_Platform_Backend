from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import AuthenticatedPrincipal, get_current_principal
from app.core.exceptions import AuthorizationException
from app.database.session import get_db
from app.managers.review_manager import ReviewManager
from app.schemas.review_schema import ReviewCreate, ReviewPage, ReviewResponse, ReviewUpdate

router = APIRouter(tags=["reviews"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CurrentPrincipal = Annotated[AuthenticatedPrincipal, Depends(get_current_principal)]


def require_any_permission(principal: AuthenticatedPrincipal, *permissions: str) -> None:
    if "*:*" not in principal.permissions and not principal.permissions.intersection(permissions):
        raise AuthorizationException("You do not have permission to perform this action")


@router.post("/reviews", response_model=ReviewResponse, status_code=status.HTTP_201_CREATED)
async def create_review(
    data: ReviewCreate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> ReviewResponse:
    require_any_permission(principal, "reviews:create_own")
    review = await ReviewManager(session).create(
        data,
        user_id=principal.user_id,
        permissions=principal.permissions,
    )
    return ReviewResponse.model_validate(review)


@router.get("/vehicles/{vehicle_id}/reviews", response_model=ReviewPage)
async def list_vehicle_reviews(
    vehicle_id: UUID,
    session: DatabaseSession,
    search: Annotated[str | None, Query(max_length=120)] = None,
    rating: Annotated[int | None, Query(ge=1, le=5)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ReviewPage:
    items, total, average_rating, rating_breakdown = await ReviewManager(session).list_for_vehicle(
        vehicle_id,
        page=page,
        page_size=page_size,
        search=search,
        rating=rating,
    )
    return ReviewPage(
        items=[ReviewResponse.model_validate(review) for review in items],
        total=total,
        page=page,
        page_size=page_size,
        average_rating=average_rating,
        rating_breakdown=rating_breakdown,
    )


@router.patch("/reviews/{review_id}", response_model=ReviewResponse)
async def update_review(
    review_id: UUID,
    data: ReviewUpdate,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> ReviewResponse:
    require_any_permission(principal, "reviews:create_own", "reviews:moderate")
    review = await ReviewManager(session).update(
        review_id,
        data,
        user_id=principal.user_id,
        permissions=principal.permissions,
    )
    return ReviewResponse.model_validate(review)


@router.delete("/reviews/{review_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_review(
    review_id: UUID,
    session: DatabaseSession,
    principal: CurrentPrincipal,
) -> Response:
    require_any_permission(principal, "reviews:create_own", "reviews:moderate")
    await ReviewManager(session).delete(
        review_id,
        user_id=principal.user_id,
        permissions=principal.permissions,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
