from sqlalchemy import SmallInteger

from app.database.base import Base
from app.models.review_model import Review


def test_review_model_is_registered_with_booking_uniqueness() -> None:
    assert Review.__tablename__ == "reviews"
    assert "reviews" in Base.metadata.tables
    unique_constraints = [
        constraint
        for constraint in Review.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    ]
    assert any(
        tuple(constraint.columns.keys()) == ("booking_id",) for constraint in unique_constraints
    )
    assert isinstance(Review.__table__.c.rating.type, SmallInteger)
    assert Review.__table__.c.comment.nullable
