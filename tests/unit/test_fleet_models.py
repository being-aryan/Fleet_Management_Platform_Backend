from sqlalchemy import Numeric, UniqueConstraint

from app.database.base import Base
from app.models.fleet_model import (
    Branch,
    Driver,
    RentalMode,
    Vehicle,
    VehicleCategory,
    VehicleDocument,
    VehicleImage,
    VehicleOperationalStatus,
    VehicleRentalOption,
)


def test_fleet_models_are_registered_with_expected_tables() -> None:
    assert Branch.__tablename__ == "branches"
    assert VehicleCategory.__tablename__ == "vehicle_categories"
    assert Vehicle.__tablename__ == "vehicles"
    assert {"branches", "vehicle_categories", "vehicles"}.issubset(Base.metadata.tables)


def test_vehicle_price_columns_use_fixed_precision() -> None:
    table = Base.metadata.tables["vehicles"]
    for column_name in ("price_per_hour", "price_per_day", "security_deposit"):
        column_type = table.c[column_name].type
        assert isinstance(column_type, Numeric)
        assert (column_type.precision, column_type.scale) == (12, 2)


def test_vehicle_foreign_keys_restrict_parent_deletion() -> None:
    table = Base.metadata.tables["vehicles"]
    foreign_keys = {foreign_key.parent.name: foreign_key for foreign_key in table.foreign_keys}
    assert foreign_keys["branch_id"].ondelete == "RESTRICT"
    assert foreign_keys["category_id"].ondelete == "RESTRICT"


def test_vehicle_registration_and_vin_indexes_ignore_soft_deleted_rows() -> None:
    table = Base.metadata.tables["vehicles"]
    indexes = {index.name: index for index in table.indexes}
    registration_index = indexes["uq_vehicles_registration_number_active"]
    vin_index = indexes["uq_vehicles_vin_active"]
    assert registration_index.unique is True
    assert vin_index.unique is True
    assert str(registration_index.dialect_options["postgresql"]["where"]) == "deleted_at IS NULL"
    assert (
        str(vin_index.dialect_options["postgresql"]["where"])
        == "vin IS NOT NULL AND deleted_at IS NULL"
    )


def test_operational_status_is_independent_of_rental_availability() -> None:
    assert [status.value for status in VehicleOperationalStatus] == [
        "AVAILABLE",
        "IN_SERVICE",
        "INACTIVE",
    ]


def test_fleet_asset_and_driver_models_are_registered() -> None:
    assert VehicleImage.__tablename__ == "vehicle_images"
    assert VehicleDocument.__tablename__ == "vehicle_documents"
    assert VehicleRentalOption.__tablename__ == "vehicle_rental_options"
    assert Driver.__tablename__ == "drivers"
    assert {
        "vehicle_images",
        "vehicle_documents",
        "vehicle_rental_options",
        "drivers",
    }.issubset(Base.metadata.tables)


def test_vehicle_images_allow_one_primary_image_per_vehicle() -> None:
    table = Base.metadata.tables["vehicle_images"]
    indexes = {index.name: index for index in table.indexes}
    primary_index = indexes["uq_vehicle_images_primary_per_vehicle"]
    assert primary_index.unique is True
    assert str(primary_index.dialect_options["postgresql"]["where"]) == "is_primary IS TRUE"
    vehicle_fk = next(iter(table.foreign_keys))
    assert vehicle_fk.ondelete == "CASCADE"


def test_vehicle_rental_modes_are_unique_per_vehicle() -> None:
    table = Base.metadata.tables["vehicle_rental_options"]
    assert frozenset({"vehicle_id", "rental_mode"}) in {
        frozenset(constraint.columns.keys()) for constraint in table.constraints
    }
    assert [mode.value for mode in RentalMode] == ["SELF_DRIVE", "CHAUFFEUR"]


def test_driver_identity_and_branch_references_are_protected() -> None:
    table = Base.metadata.tables["drivers"]
    unique_sets = {
        frozenset(constraint.columns.keys())
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert {"user_id"} in unique_sets
    assert {"license_number"} in unique_sets
    foreign_keys = {foreign_key.parent.name: foreign_key for foreign_key in table.foreign_keys}
    assert foreign_keys["user_id"].ondelete == "RESTRICT"
    assert foreign_keys["branch_id"].ondelete == "RESTRICT"
