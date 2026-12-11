from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking_model import Booking
from app.models.fleet_model import Vehicle
from app.models.review_model import Review


class ReviewRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_booking(self, booking_id: UUID, *, lock: bool = False) -> Booking | None:
        query = select(Booking).where(Booking.id == booking_id)
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def get_review(self, review_id: UUID, *, lock: bool = False) -> Review | None:
        query = select(Review).where(Review.id == review_id)
        if lock:
            query = query.with_for_update()
        return await self.session.scalar(query)

    async def vehicle_exists(self, vehicle_id: UUID) -> bool:
        return bool(
            await self.session.scalar(
                select(Vehicle.id).where(
                    Vehicle.id == vehicle_id,
                    Vehicle.deleted_at.is_(None),
                )
            )
        )

    async def list_visible_for_vehicle(
        self,
        *,
        vehicle_id: UUID,
        offset: int,
        limit: int,
        search: str | None = None,
        rating: int | None = None,
    ) -> tuple[list[Review], int, float | None, dict[int, int]]:
        base_conditions: list[ColumnElement[bool]] = [
            Review.vehicle_id == vehicle_id,
            Review.is_visible.is_(True),
        ]
        average_rating = await self.session.scalar(
            select(func.avg(Review.rating)).where(*base_conditions)
        )
        rating_rows = await self.session.execute(
            select(Review.rating, func.count()).where(*base_conditions).group_by(Review.rating)
        )
        rating_counts = {row_rating: int(count) for row_rating, count in rating_rows.all()}
        rating_breakdown = {score: rating_counts.get(score, 0) for score in range(1, 6)}
        item_conditions = list(base_conditions)
        if rating is not None:
            item_conditions.append(Review.rating == rating)
        if search and search.strip():
            item_conditions.append(Review.comment.ilike(f"%{search.strip()}%"))
        total = int(
            await self.session.scalar(
                select(func.count()).select_from(Review).where(*item_conditions)
            )
            or 0
        )
        rows = await self.session.scalars(
            select(Review)
            .where(*item_conditions)
            .order_by(Review.created_at.desc(), Review.id)
            .offset(offset)
            .limit(limit)
        )
        average = float(average_rating) if average_rating is not None else None
        return list(rows.all()), total, average, rating_breakdown

    async def delete(self, review: Review) -> None:
        await self.session.delete(review)
