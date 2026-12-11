from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.models.maintenance_model import MaintenanceStatus
from app.schemas.maintenance_schema import (
    MaintenanceComplete,
    MaintenanceCreate,
    MaintenanceUpdate,
)


def test_maintenance_create_requires_timezone_and_valid_window() -> None:
    start = datetime.now(UTC) + timedelta(days=2)
    data = MaintenanceCreate(
        vehicle_id=uuid4(),
        maintenance_type="Scheduled service",
        description="Oil and filter replacement",
        scheduled_at=start,
        scheduled_end_at=start + timedelta(hours=2),
    )
    assert data.scheduled_end_at > data.scheduled_at
    with pytest.raises(ValidationError, match="include a timezone"):
        MaintenanceCreate(
            vehicle_id=uuid4(),
            maintenance_type="Scheduled service",
            description="Oil and filter replacement",
            scheduled_at=datetime(2027, 1, 1),
            scheduled_end_at=datetime(2027, 1, 1, 1),
        )


def test_maintenance_update_requires_a_valid_change() -> None:
    with pytest.raises(ValidationError, match="At least one field"):
        MaintenanceUpdate()
    with pytest.raises(ValidationError, match="cannot be null"):
        MaintenanceUpdate(scheduled_at=None)
    assert MaintenanceUpdate(status=MaintenanceStatus.IN_PROGRESS).status == (
        MaintenanceStatus.IN_PROGRESS
    )


def test_maintenance_completion_cost_uses_decimal_precision() -> None:
    assert MaintenanceComplete(cost=Decimal("1250.50")).cost == Decimal("1250.50")
    with pytest.raises(ValidationError):
        MaintenanceComplete(cost=Decimal("-1.00"))
