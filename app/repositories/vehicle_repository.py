import hashlib
import json
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import ColumnElement, exists, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.vehicle_cache import cache_vehicle_search, search_cache_version
from app.models.booking_model import VehicleTimeBlock
from app.models.fleet_model import (
    Branch,
    RentalMode,
    Vehicle,
    VehicleCategory,
    VehicleOperationalStatus,
    VehicleRentalOption,
)


class VehicleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_categories(self, *, search: str | None = None) -> list[VehicleCategory]:
        conditions: list[ColumnElement[bool]] = [VehicleCategory.is_active.is_(True)]
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    VehicleCategory.name.ilike(pattern),
                    VehicleCategory.description.ilike(pattern),
                )
            )
        result = await self.session.scalars(
            select(VehicleCategory).where(*conditions).order_by(VehicleCategory.name)
        )
        return list(result.all())

    async def get_category(self, category_id: UUID) -> VehicleCategory | None:
        return await self.session.scalar(
            select(VehicleCategory).where(
                VehicleCategory.id == category_id, VehicleCategory.is_active.is_(True)
            )
        )

    async def list_vehicles(
        self,
        *,
        branch_id: UUID | None,
        category_id: UUID | None,
        operational_status: VehicleOperationalStatus | None,
        search: str | None,
        city: str | None = None,
        fuel_type: str | None = None,
        transmission: str | None = None,
        min_seats: int | None = None,
        max_price_per_day: Decimal | None = None,
        rental_type: RentalMode | None = None,
        available_from: datetime | None = None,
        available_to: datetime | None = None,
        page: int,
        page_size: int,
    ) -> tuple[list[Vehicle], int]:
        has_window = available_from is not None and available_to is not None
        cache_parameters = {
            "branch_id": str(branch_id) if branch_id else None,
            "category_id": str(category_id) if category_id else None,
            "operational_status": operational_status.value if operational_status else None,
            "search": search.strip().casefold() if search else None,
            "city": city.strip().casefold() if city else None,
            "fuel_type": fuel_type.strip().casefold() if fuel_type else None,
            "transmission": transmission.strip().casefold() if transmission else None,
            "min_seats": min_seats,
            "max_price_per_day": str(max_price_per_day) if max_price_per_day is not None else None,
            "rental_type": rental_type.value if rental_type else None,
            "page": page,
            "page_size": page_size,
        }
        version = None if has_window else await search_cache_version()
        cache_key = None
        if version is not None:
            digest = hashlib.sha256(
                json.dumps(cache_parameters, sort_keys=True).encode("utf-8")
            ).hexdigest()
            cache_key = f"vehicles:search:{version}:{digest}"
            try:
                cached = await self._read_cache(cache_key)
                if cached is not None:
                    return cached
            except Exception:
                cache_key = None
        conditions = [
            Vehicle.deleted_at.is_(None),
            Vehicle.operational_status != VehicleOperationalStatus.INACTIVE,
            Branch.is_active.is_(True),
            VehicleCategory.is_active.is_(True),
        ]
        if branch_id is not None:
            conditions.append(Vehicle.branch_id == branch_id)
        if category_id is not None:
            conditions.append(Vehicle.category_id == category_id)
        if operational_status is not None:
            conditions.append(Vehicle.operational_status == operational_status)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    Vehicle.brand.ilike(pattern),
                    Vehicle.model.ilike(pattern),
                    Vehicle.registration_number.ilike(pattern),
                )
            )
        if city and city.strip():
            conditions.append(Branch.city.ilike(city.strip()))
        if fuel_type and fuel_type.strip():
            conditions.append(Vehicle.fuel_type.ilike(fuel_type.strip()))
        if transmission and transmission.strip():
            conditions.append(Vehicle.transmission.ilike(transmission.strip()))
        if min_seats is not None:
            conditions.append(Vehicle.seating_capacity >= min_seats)
        if max_price_per_day is not None:
            conditions.append(Vehicle.price_per_day <= max_price_per_day)
        if rental_type is not None:
            conditions.append(
                exists(
                    select(literal(1)).where(
                        VehicleRentalOption.vehicle_id == Vehicle.id,
                        VehicleRentalOption.rental_mode == rental_type,
                    )
                )
            )
        if has_window and available_from is not None and available_to is not None:
            conditions.append(Vehicle.operational_status == VehicleOperationalStatus.AVAILABLE)
            buffer_end = available_to + func.make_interval(
                0, 0, 0, 0, 0, Branch.turnaround_buffer_minutes, 0
            )
            conditions.append(
                ~exists(
                    select(literal(1)).where(
                        VehicleTimeBlock.vehicle_id == Vehicle.id,
                        VehicleTimeBlock.is_active.is_(True),
                        VehicleTimeBlock.start_datetime < buffer_end,
                        VehicleTimeBlock.end_datetime > available_from,
                    )
                )
            )
        joins = select(Vehicle).join(Branch).join(VehicleCategory)
        total = await self.session.scalar(
            select(func.count())
            .select_from(Vehicle)
            .join(Branch)
            .join(VehicleCategory)
            .where(*conditions)
        )
        result = await self.session.scalars(
            joins.where(*conditions)
            .order_by(Vehicle.created_at.desc(), Vehicle.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        vehicles = list(result.all())
        total_count = int(total or 0)
        if cache_key is not None:
            await cache_vehicle_search(
                cache_key,
                json.dumps({"ids": [str(item.id) for item in vehicles], "total": total_count}),
            )
        return vehicles, total_count

    async def _read_cache(self, key: str) -> tuple[list[Vehicle], int] | None:
        from typing import cast

        from app.core.vehicle_cache import VehicleCacheStore
        from app.database.redis import redis_client

        cache = cast(VehicleCacheStore, redis_client)
        raw = await cache.get(key)
        if raw is None:
            return None
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not isinstance(payload.get("ids"), list):
            return None
        vehicle_ids = [UUID(value) for value in payload["ids"]]
        if not vehicle_ids:
            return [], int(payload.get("total", 0))
        rows = await self.session.scalars(
            select(Vehicle)
            .join(Branch)
            .join(VehicleCategory)
            .where(
                Vehicle.id.in_(vehicle_ids),
                Vehicle.deleted_at.is_(None),
                Vehicle.operational_status != VehicleOperationalStatus.INACTIVE,
                Branch.is_active.is_(True),
                VehicleCategory.is_active.is_(True),
            )
        )
        by_id = {vehicle.id: vehicle for vehicle in rows.all()}
        if len(by_id) != len(vehicle_ids):
            return None
        return [by_id[vehicle_id] for vehicle_id in vehicle_ids], int(payload.get("total", 0))

    async def get_vehicle(self, vehicle_id: UUID) -> Vehicle | None:
        return await self.session.scalar(
            select(Vehicle).where(Vehicle.id == vehicle_id, Vehicle.deleted_at.is_(None))
        )

    async def get_active_branch(self, branch_id: UUID) -> Branch | None:
        return await self.session.scalar(
            select(Branch).where(Branch.id == branch_id, Branch.is_active.is_(True))
        )
