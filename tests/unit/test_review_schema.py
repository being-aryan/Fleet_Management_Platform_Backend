import pytest
from pydantic import ValidationError

from app.schemas.review_schema import ReviewCreate, ReviewUpdate


def test_review_create_normalizes_optional_comment() -> None:
    data = ReviewCreate(booking_id="00000000-0000-0000-0000-000000000001", rating=5, comment="  ")
    assert data.comment is None


@pytest.mark.parametrize("rating", [0, 6])
def test_review_create_rejects_rating_outside_one_to_five(rating: int) -> None:
    with pytest.raises(ValidationError):
        ReviewCreate(booking_id="00000000-0000-0000-0000-000000000001", rating=rating)


def test_review_update_requires_a_non_null_change() -> None:
    with pytest.raises(ValidationError):
        ReviewUpdate()
    with pytest.raises(ValidationError):
        ReviewUpdate(rating=None)
