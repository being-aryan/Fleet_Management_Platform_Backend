from sqlalchemy import Numeric

from app.database.base import Base
from app.models.inspection_model import InspectionPhoto, InspectionType, VehicleInspection


def test_inspection_models_are_registered_with_required_tables() -> None:
    assert VehicleInspection.__tablename__ == "vehicle_inspections"
    assert InspectionPhoto.__tablename__ == "inspection_photos"
    assert {"vehicle_inspections", "inspection_photos"}.issubset(Base.metadata.tables)


def test_inspection_fields_use_constraints_and_fixed_precision() -> None:
    inspection_table = VehicleInspection.__table__
    assert inspection_table.c.booking_id.nullable is False
    assert inspection_table.c.vehicle_id.nullable is False
    assert inspection_table.c.inspected_by.nullable is False
    assert isinstance(inspection_table.c.fuel_level.type, Numeric)
    assert (
        inspection_table.c.fuel_level.type.precision,
        inspection_table.c.fuel_level.type.scale,
    ) == (
        5,
        2,
    )
    assert isinstance(inspection_table.c.damage_fee.type, Numeric)
    assert (
        inspection_table.c.damage_fee.type.precision,
        inspection_table.c.damage_fee.type.scale,
    ) == (
        12,
        2,
    )
    assert [item.value for item in InspectionType] == ["PRE_PICKUP", "POST_RETURN"]
