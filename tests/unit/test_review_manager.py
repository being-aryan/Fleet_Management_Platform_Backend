from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core.exceptions import AuthorizationException, ConflictException
from app.managers.review_manager import ReviewManager
from app.models.booking_model import BookingStatus
from app.schemas.review_schema import ReviewCreate, ReviewUpdate


class AsyncTransaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> bool:
        return False


def make_session(booking: SimpleNamespace) -> Mock:
    session = Mock()
    session.begin.return_value = AsyncTransaction()
    session.scalar = AsyncMock(return_value=booking)
    session.add = Mock()
    session.flush = AsyncMock()
    return session


@pytest.mark.asyncio
async def test_customer_can_review_their_completed_booking() -> None:
    customer_id = uuid4()
    booking = SimpleNamespace(
        id=uuid4(),
        customer_id=customer_id,
        vehicle_id=uuid4(),
        booking_status=BookingStatus.COMPLETED,
    )
    session = make_session(booking)
    manager = ReviewManager(session)

    review = await manager.create(
        ReviewCreate(booking_id=booking.id, rating=5, comment="Great rental"),
        user_id=customer_id,
        permissions=frozenset({"reviews:create_own"}),
    )

    assert review.customer_id == customer_id
    assert review.vehicle_id == booking.vehicle_id
    assert review.rating == 5
    session.add.assert_called_once_with(review)


@pytest.mark.asyncio
async def test_review_rejects_a_booking_that_is_not_completed() -> None:
    customer_id = uuid4()
    booking = SimpleNamespace(
        id=uuid4(),
        customer_id=customer_id,
        vehicle_id=uuid4(),
        booking_status=BookingStatus.ACTIVE,
    )
    manager = ReviewManager(make_session(booking))

    with pytest.raises(ConflictException, match="completed bookings"):
        await manager.create(
            ReviewCreate(booking_id=booking.id, rating=4),
            user_id=customer_id,
            permissions=frozenset({"reviews:create_own"}),
        )


@pytest.mark.asyncio
async def test_review_rejects_a_different_customer() -> None:
    booking = SimpleNamespace(
        id=uuid4(),
        customer_id=uuid4(),
        vehicle_id=uuid4(),
        booking_status=BookingStatus.COMPLETED,
    )
    manager = ReviewManager(make_session(booking))

    with pytest.raises(AuthorizationException, match="booking customer"):
        await manager.create(
            ReviewCreate(booking_id=booking.id, rating=4),
            user_id=uuid4(),
            permissions=frozenset({"reviews:create_own"}),
        )


@pytest.mark.asyncio
async def test_customer_can_update_their_review_content() -> None:
    customer_id = uuid4()
    review = SimpleNamespace(customer_id=customer_id, rating=3, comment="Okay")
    session = Mock()
    session.begin.return_value = AsyncTransaction()
    session.scalar = AsyncMock(return_value=review)
    session.flush = AsyncMock()
    session.refresh = AsyncMock()

    result = await ReviewManager(session).update(
        uuid4(),
        ReviewUpdate(rating=5, comment="Excellent"),
        user_id=customer_id,
        permissions=frozenset({"reviews:create_own"}),
    )

    assert result.rating == 5
    assert result.comment == "Excellent"


@pytest.mark.asyncio
async def test_moderator_can_change_visibility_only() -> None:
    review = SimpleNamespace(customer_id=uuid4(), is_visible=True)
    session = Mock()
    session.begin.return_value = AsyncTransaction()
    session.scalar = AsyncMock(return_value=review)
    session.flush = AsyncMock()
    session.refresh = AsyncMock()

    result = await ReviewManager(session).update(
        uuid4(),
        ReviewUpdate(is_visible=False),
        user_id=uuid4(),
        permissions=frozenset({"reviews:moderate"}),
    )

    assert result.is_visible is False
