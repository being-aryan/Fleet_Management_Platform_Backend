from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.database.base import Base
from app.models.payment_method_model import PaymentMethod
from app.schemas.booking_schema import BookingCreateRequest
from app.schemas.payment_method_schema import PaymentMethodCreate, PaymentMethodUpdate
from scripts.seed_payment_methods import INITIAL_PAYMENT_METHODS


def test_payment_method_model_is_registered() -> None:
    assert PaymentMethod.__tablename__ == "payment_methods"
    assert "payment_methods" in Base.metadata.tables
    assert "payment_method_id" in Base.metadata.tables["bookings"].c


def test_seed_contains_all_initial_payment_options() -> None:
    assert {item[0] for item in INITIAL_PAYMENT_METHODS} == {
        "UPI",
        "CREDIT_CARD",
        "DEBIT_CARD",
        "NET_BANKING",
        "WALLET",
        "CASH",
    }


def test_payment_method_create_normalizes_code_and_text() -> None:
    method = PaymentMethodCreate(
        code="  credit_card ",
        display_name=" Credit Card ",
        description=" Card payment ",
    )
    assert method.code == "CREDIT_CARD"
    assert method.display_name == "Credit Card"
    assert method.description == "Card payment"


def test_payment_method_code_rejects_unsupported_characters() -> None:
    with pytest.raises(ValidationError):
        PaymentMethodCreate(code="UPI / CARD", display_name="UPI")


def test_payment_method_update_requires_a_change() -> None:
    with pytest.raises(ValidationError):
        PaymentMethodUpdate()


def test_booking_creation_requires_a_payment_method_id() -> None:
    with pytest.raises(ValidationError):
        BookingCreateRequest(
            vehicle_id=uuid4(),
            pickup_branch_id=uuid4(),
            dropoff_branch_id=uuid4(),
            rental_type="SELF_DRIVE",
            start_datetime="2027-01-01T10:00:00+05:30",
            end_datetime="2027-01-02T10:00:00+05:30",
        )
