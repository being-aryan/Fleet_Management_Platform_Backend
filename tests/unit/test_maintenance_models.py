from sqlalchemy import Numeric

from app.database.base import Base
from app.models.booking_model import VehicleTimeBlock
from app.models.maintenance_model import MaintenanceRecord, MaintenanceStatus


def test_maintenance_records_and_vehicle_time_block_foreign_key_are_registered() -> None:
    assert MaintenanceRecord.__tablename__ == "maintenance_records"
    assert "maintenance_records" in Base.metadata.tables
    maintenance_foreign_keys = {
        foreign_key.target_fullname
        for foreign_key in VehicleTimeBlock.__table__.c.maintenance_id.foreign_keys
    }
    assert maintenance_foreign_keys == {"maintenance_records.id"}


def test_maintenance_status_and_cost_precision() -> None:
    assert [status.value for status in MaintenanceStatus] == [
        "SCHEDULED",
        "IN_PROGRESS",
        "COMPLETED",
        "CANCELLED",
    ]
    cost_type = MaintenanceRecord.__table__.c.cost.type
    assert isinstance(cost_type, Numeric)
    assert (cost_type.precision, cost_type.scale) == (12, 2)
