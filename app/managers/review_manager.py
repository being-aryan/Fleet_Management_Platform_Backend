from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationException, ConflictException, ResourceNotFoundException
from app.models.booking_model import BookingStatus
from app.models.review_model import Review
from app.repositories.review_repository import ReviewRepository
from app.schemas.review_schema import ReviewCreate, ReviewUpdate


class ReviewManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = ReviewRepository(session)

    async def create(
        self,
        data: ReviewCreate,
        *,
        user_id: UUID,
        permissions: frozenset[str],
    ) -> Review:
        if "*:*" not in permissions and "reviews:create_own" not in permissions:
            raise AuthorizationException("You do not have permission to submit a review")
        try:
            async with self.session.begin():
                booking = await self.repository.get_booking(data.booking_id, lock=True)
                if booking is None:
                    raise ResourceNotFoundException("Booking was not found")
                if booking.customer_id != user_id:
                    raise AuthorizationException("Only the booking customer can submit its review")
                if booking.booking_status != BookingStatus.COMPLETED:
                    raise ConflictException("Reviews can be submitted only for completed bookings")
                review = Review(
                    booking_id=booking.id,
                    customer_id=user_id,
                    vehicle_id=booking.vehicle_id,
                    rating=data.rating,
                    comment=data.comment,
                )
                self.session.add(review)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("A review already exists for this booking") from error
        return review

    async def list_for_vehicle(
        self,
        vehicle_id: UUID,
        *,
        page: int,
        page_size: int,
        search: str | None = None,
        rating: int | None = None,
    ) -> tuple[list[Review], int, float | None, dict[int, int]]:
        if not await self.repository.vehicle_exists(vehicle_id):
            raise ResourceNotFoundException("Vehicle was not found")
        return await self.repository.list_visible_for_vehicle(
            vehicle_id=vehicle_id,
            offset=(page - 1) * page_size,
            limit=page_size,
            search=search,
            rating=rating,
        )

    async def update(
        self,
        review_id: UUID,
        data: ReviewUpdate,
        *,
        user_id: UUID,
        permissions: frozenset[str],
    ) -> Review:
        can_moderate = "*:*" in permissions or "reviews:moderate" in permissions
        async with self.session.begin():
            review = await self.repository.get_review(review_id, lock=True)
            if review is None:
                raise ResourceNotFoundException("Review was not found")
            fields = data.model_fields_set
            if can_moderate:
                if fields != {"is_visible"}:
                    raise AuthorizationException("Moderators can only change review visibility")
            else:
                if "reviews:create_own" not in permissions or review.customer_id != user_id:
                    raise AuthorizationException("You cannot update this review")
                if "is_visible" in fields:
                    raise AuthorizationException("Customers cannot change review visibility")
            for field in fields:
                setattr(review, field, getattr(data, field))
            await self.session.flush()
            await self.session.refresh(review)
        return review

    async def delete(
        self,
        review_id: UUID,
        *,
        user_id: UUID,
        permissions: frozenset[str],
    ) -> None:
        async with self.session.begin():
            review = await self.repository.get_review(review_id, lock=True)
            if review is None:
                raise ResourceNotFoundException("Review was not found")
            can_moderate = "*:*" in permissions or "reviews:moderate" in permissions
            owns_review = "reviews:create_own" in permissions and review.customer_id == user_id
            if not can_moderate and not owns_review:
                raise AuthorizationException("You cannot delete this review")
            await self.repository.delete(review)
