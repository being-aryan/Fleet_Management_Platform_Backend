from datetime import date
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException, ResourceNotFoundException
from app.core.pii import hash_pii_identifier
from app.core.vehicle_cache import invalidate_vehicle_search
from app.models.booking_model import DriverAssignment, DriverAssignmentStatus, DriverTimeBlock
from app.models.fleet_model import (
    Branch,
    Driver,
    RentalMode,
    Vehicle,
    VehicleDocument,
    VehicleImage,
    VehicleRentalOption,
)
from app.models.identity_model import Role, User, UserRole
from app.schemas.fleet_asset_schema import (
    DriverCreate,
    DriverUpdate,
    DriverVerificationStatus,
    VehicleDocumentStatus,
)


class FleetAssetManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add_image(
        self,
        *,
        vehicle_id: UUID,
        image_id: UUID,
        storage_key: str,
        content_url: str,
        is_primary: bool,
        display_order: int,
    ) -> VehicleImage:
        async with self.session.begin():
            vehicle = await self._active_vehicle(vehicle_id, lock=True)
            if is_primary:
                await self.session.execute(
                    update(VehicleImage)
                    .where(VehicleImage.vehicle_id == vehicle.id, VehicleImage.is_primary.is_(True))
                    .values(is_primary=False)
                )
            image = VehicleImage(
                id=image_id,
                vehicle_id=vehicle.id,
                storage_key=storage_key,
                image_url=content_url,
                is_primary=is_primary,
                display_order=display_order,
            )
            self.session.add(image)
            await self.session.flush()
        return image

    async def get_image(self, *, vehicle_id: UUID, image_id: UUID) -> VehicleImage:
        image = await self.session.scalar(
            select(VehicleImage).where(
                VehicleImage.vehicle_id == vehicle_id, VehicleImage.id == image_id
            )
        )
        if image is None:
            raise ResourceNotFoundException("Vehicle image was not found")
        return image

    async def delete_image(self, *, vehicle_id: UUID, image_id: UUID) -> str:
        async with self.session.begin():
            image = await self.session.scalar(
                select(VehicleImage)
                .where(VehicleImage.vehicle_id == vehicle_id, VehicleImage.id == image_id)
                .with_for_update()
            )
            if image is None:
                raise ResourceNotFoundException("Vehicle image was not found")
            storage_key = image.storage_key
            await self.session.delete(image)
        return storage_key

    async def add_document(
        self,
        *,
        vehicle_id: UUID,
        document_id: UUID,
        storage_key: str,
        content_url: str,
        document_type: str,
        document_number: str | None,
        issued_at: date | None,
        expires_at: date | None,
    ) -> VehicleDocument:
        async with self.session.begin():
            vehicle = await self._active_vehicle(vehicle_id)
            document = VehicleDocument(
                id=document_id,
                vehicle_id=vehicle.id,
                storage_key=storage_key,
                file_url=content_url,
                document_type=document_type,
                document_number=(
                    hash_pii_identifier(document_number) if document_number is not None else None
                ),
                issued_at=issued_at,
                expires_at=expires_at,
                verification_status=VehicleDocumentStatus.PENDING.value,
            )
            self.session.add(document)
            await self.session.flush()
        return document

    async def get_document(self, *, vehicle_id: UUID, document_id: UUID) -> VehicleDocument:
        document = await self.session.scalar(
            select(VehicleDocument).where(
                VehicleDocument.vehicle_id == vehicle_id, VehicleDocument.id == document_id
            )
        )
        if document is None:
            raise ResourceNotFoundException("Vehicle document was not found")
        return document

    async def delete_document(self, *, vehicle_id: UUID, document_id: UUID) -> str:
        async with self.session.begin():
            document = await self.session.scalar(
                select(VehicleDocument)
                .where(VehicleDocument.vehicle_id == vehicle_id, VehicleDocument.id == document_id)
                .with_for_update()
            )
            if document is None:
                raise ResourceNotFoundException("Vehicle document was not found")
            storage_key = document.storage_key
            await self.session.delete(document)
        return storage_key

    async def replace_rental_modes(
        self, *, vehicle_id: UUID, modes: list[RentalMode]
    ) -> list[VehicleRentalOption]:
        async with self.session.begin():
            await self._active_vehicle(vehicle_id, lock=True)
            current = await self.session.scalars(
                select(VehicleRentalOption).where(VehicleRentalOption.vehicle_id == vehicle_id)
            )
            for option in current.all():
                await self.session.delete(option)
            await self.session.flush()
            options = [
                VehicleRentalOption(vehicle_id=vehicle_id, rental_mode=mode) for mode in modes
            ]
            self.session.add_all(options)
            await self.session.flush()
        await invalidate_vehicle_search()
        return options

    async def update_document_status(
        self, *, vehicle_id: UUID, document_id: UUID, status: VehicleDocumentStatus
    ) -> VehicleDocument:
        async with self.session.begin():
            document = await self.session.scalar(
                select(VehicleDocument)
                .where(VehicleDocument.vehicle_id == vehicle_id, VehicleDocument.id == document_id)
                .with_for_update()
            )
            if document is None:
                raise ResourceNotFoundException("Vehicle document was not found")
            document.verification_status = status.value
        return document

    async def _active_vehicle(self, vehicle_id: UUID, *, lock: bool = False) -> Vehicle:
        query = select(Vehicle).where(
            Vehicle.id == vehicle_id,
            Vehicle.deleted_at.is_(None),
        )
        if lock:
            query = query.with_for_update()
        vehicle = await self.session.scalar(query)
        if vehicle is None:
            raise ResourceNotFoundException("Vehicle was not found")
        return vehicle


class DriverManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_drivers(
        self,
        *,
        page: int,
        page_size: int,
        search: str | None = None,
        branch_id: UUID | None = None,
        verification_status: DriverVerificationStatus | None = None,
    ) -> tuple[list[Driver], int]:
        conditions: list[ColumnElement[bool]] = [Driver.is_active.is_(True)]
        if branch_id is not None:
            conditions.append(Driver.branch_id == branch_id)
        if verification_status is not None:
            conditions.append(Driver.verification_status == verification_status.value)
        query = select(Driver)
        count_query = select(func.count(Driver.id)).select_from(Driver)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            query = query.join(User, User.id == Driver.user_id).join(
                Branch, Branch.id == Driver.branch_id
            )
            count_query = count_query.join(User, User.id == Driver.user_id).join(
                Branch, Branch.id == Driver.branch_id
            )
            conditions.append(
                or_(
                    User.first_name.ilike(pattern),
                    User.last_name.ilike(pattern),
                    User.email.ilike(pattern),
                    Branch.name.ilike(pattern),
                    Branch.city.ilike(pattern),
                )
            )
        total = await self.session.scalar(count_query.where(*conditions))
        rows = await self.session.scalars(
            query.where(*conditions)
            .order_by(Driver.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return list(rows.all()), int(total or 0)

    async def get(self, driver_id: UUID) -> Driver:
        driver = await self.session.get(Driver, driver_id)
        if driver is None:
            raise ResourceNotFoundException("Driver was not found")
        return driver

    async def create(self, data: DriverCreate) -> Driver:
        try:
            async with self.session.begin():
                user = await self.session.scalar(
                    select(User).where(
                        User.id == data.user_id,
                        User.deleted_at.is_(None),
                        User.is_active.is_(True),
                        User.is_blocked.is_(False),
                        User.is_email_verified.is_(True),
                    )
                )
                branch = await self.session.scalar(
                    select(Branch).where(Branch.id == data.branch_id, Branch.is_active.is_(True))
                )
                driver_role = await self.session.scalar(select(Role).where(Role.name == "DRIVER"))
                if user is None:
                    raise ResourceNotFoundException("Verified active user was not found")
                if branch is None:
                    raise ResourceNotFoundException("Active branch was not found")
                if driver_role is None:
                    raise ResourceNotFoundException("Driver role is not seeded")
                existing_role = await self.session.scalar(
                    select(UserRole).where(
                        UserRole.user_id == user.id, UserRole.role_id == driver_role.id
                    )
                )
                if existing_role is None:
                    self.session.add(UserRole(user_id=user.id, role_id=driver_role.id))
                driver_data = data.model_dump()
                driver_data["license_number"] = hash_pii_identifier(data.license_number)
                driver = Driver(**driver_data)
                self.session.add(driver)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("User or driver license is already assigned") from error
        return driver

    async def update(self, driver_id: UUID, data: DriverUpdate) -> Driver:
        values = data.model_dump(exclude_unset=True, exclude_none=True)
        if "license_number" in values:
            values["license_number"] = hash_pii_identifier(str(values["license_number"]))
        try:
            async with self.session.begin():
                driver = await self.session.scalar(
                    select(Driver).where(Driver.id == driver_id).with_for_update()
                )
                if driver is None:
                    raise ResourceNotFoundException("Driver was not found")
                if "branch_id" in values:
                    branch = await self.session.scalar(
                        select(Branch).where(
                            Branch.id == values["branch_id"], Branch.is_active.is_(True)
                        )
                    )
                    if branch is None:
                        raise ResourceNotFoundException("Active branch was not found")
                for field, value in values.items():
                    setattr(driver, field, value)
        except IntegrityError as error:
            raise ConflictException("Driver license number is already assigned") from error
        return driver

    async def set_verification_status(
        self, driver_id: UUID, status: DriverVerificationStatus
    ) -> Driver:
        async with self.session.begin():
            driver = await self.session.scalar(
                select(Driver).where(Driver.id == driver_id).with_for_update()
            )
            if driver is None:
                raise ResourceNotFoundException("Driver was not found")
            driver.verification_status = status.value
        return driver

    async def deactivate(self, driver_id: UUID) -> None:
        async with self.session.begin():
            driver = await self.session.scalar(
                select(Driver).where(Driver.id == driver_id).with_for_update()
            )
            if driver is None:
                raise ResourceNotFoundException("Driver was not found")
            active_assignment = await self.session.scalar(
                select(DriverAssignment.id)
                .where(
                    DriverAssignment.driver_id == driver_id,
                    DriverAssignment.assignment_status == DriverAssignmentStatus.ASSIGNED,
                )
                .limit(1)
            )
            active_block = await self.session.scalar(
                select(DriverTimeBlock.id)
                .where(
                    DriverTimeBlock.driver_id == driver_id,
                    DriverTimeBlock.is_active.is_(True),
                )
                .limit(1)
            )
            if active_assignment is not None or active_block is not None:
                raise ConflictException(
                    "Driver cannot be deactivated while assigned to an active booking"
                )
            driver.is_active = False
