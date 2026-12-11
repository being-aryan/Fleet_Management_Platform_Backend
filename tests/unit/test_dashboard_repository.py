from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.dialects import postgresql

from app.repositories.dashboard_repository import DashboardRepository


class ResultRow:
    def __init__(self, values: dict[str, object]) -> None:
        self._mapping = values


@pytest.mark.asyncio
async def test_revenue_uses_paid_stored_booking_value_without_deposit() -> None:
    session = Mock()
    session.execute = AsyncMock(
        side_effect=[
            [
                ResultRow(
                    {
                        "currency": "INR",
                        "paid_booking_value_before_refunds": Decimal("200.00"),
                        "average_paid_booking_value": Decimal("200.00"),
                    }
                )
            ],
            [
                ResultRow(
                    {
                        "month": datetime(2026, 12, 1, tzinfo=UTC),
                        "currency": "INR",
                        "paid_booking_value_before_refunds": Decimal("200.00"),
                    }
                )
            ],
        ]
    )
    session.scalar = AsyncMock(return_value=Decimal("25.00"))

    summary, monthly, expenses = await DashboardRepository(session).revenue(
        start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 31),
    )

    sql = str(session.execute.await_args_list[0].args[0].compile(dialect=postgresql.dialect()))
    assert "bookings.total_amount - bookings.security_deposit_amount" in sql
    assert "bookings.payment_status" in sql
    assert summary[0]["paid_booking_value_before_refunds"] == Decimal("200.00")
    assert monthly[0]["currency"] == "INR"
    assert expenses == Decimal("25.00")
