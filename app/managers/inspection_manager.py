from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationException, ConflictException, ResourceNotFoundException
from app.models.booking_model import BookingStatus
from app.models.inspection_model import InspectionPhoto, InspectionType, VehicleInspection
from app.repositories.inspection_repository import InspectionRepository
from app.schemas.inspection_schema import InspectionCreate


class InspectionManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = InspectionRepository(session)

    async def create(
        self,
        data: InspectionCreate,
        *,
        user_id: UUID,
        permissions: frozenset[str],
    ) -> VehicleInspection:
        try:
            async with self.session.begin():
                booking = await self.repository.get_booking(data.booking_id, lock=True)
                if booking is None:
                    raise ResourceNotFoundException("Booking was not found")
                await self._require_access(
                    booking_id=booking.id,
                    user_id=user_id,
                    permissions=permissions,
                )
                if (
                    data.inspection_type == InspectionType.PRE_PICKUP
                    and booking.booking_status
                    not in {
                        BookingStatus.CONFIRMED,
                        BookingStatus.READY_FOR_PICKUP,
                    }
                ):
                    raise ConflictException("Pre-pickup inspection requires a confirmed booking")
                if (
                    data.inspection_type == InspectionType.POST_RETURN
                    and booking.booking_status != BookingStatus.ACTIVE
                ):
                    raise ConflictException("Post-return inspection requires an active booking")
                vehicle = await self.repository.get_vehicle(booking.vehicle_id, lock=True)
                if vehicle is not None and data.odometer_reading < vehicle.odometer_reading:
                    raise ConflictException(
                        "Inspection odometer reading cannot be lower than "
                        "the vehicle's current odometer"
                    )
                if data.inspection_type == InspectionType.POST_RETURN:
                    pre_pickup = await self.repository.get_pre_pickup_inspection(booking.id)
                    if (
                        pre_pickup is not None
                        and data.odometer_reading < pre_pickup.odometer_reading
                    ):
                        raise ConflictException(
                            "Post-return odometer reading cannot be lower than "
                            "the pre-pickup odometer reading"
                        )
                inspection = VehicleInspection(
                    booking_id=booking.id,
                    vehicle_id=booking.vehicle_id,
                    inspected_by=user_id,
                    inspection_type=data.inspection_type,
                    fuel_level=data.fuel_level,
                    odometer_reading=data.odometer_reading,
                    damage_description=data.damage_description.strip()
                    if data.damage_description and data.damage_description.strip()
                    else None,
                    damage_fee=data.damage_fee,
                )
                self.session.add(inspection)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException(
                "An inspection of this type already exists for this booking"
            ) from error
        return inspection

    async def get(
        self,
        inspection_id: UUID,
        *,
        user_id: UUID,
        permissions: frozenset[str],
    ) -> VehicleInspection:
        async with self.session.begin():
            inspection = await self.repository.get_inspection(inspection_id, include_photos=True)
            if inspection is None:
                raise ResourceNotFoundException("Inspection was not found")
            await self._require_access(
                booking_id=inspection.booking_id,
                user_id=user_id,
                permissions=permissions,
                allow_released=True,
            )
            return inspection

    async def list_for_booking(
        self,
        booking_id: UUID,
        *,
        user_id: UUID,
        permissions: frozenset[str],
    ) -> list[VehicleInspection]:
        if await self.repository.get_booking(booking_id) is None:
            raise ResourceNotFoundException("Booking was not found")
        await self._require_access(
            booking_id=booking_id,
            user_id=user_id,
            permissions=permissions,
            allow_released=True,
        )
        return await self.repository.list_for_booking(booking_id)

    async def add_photo(
        self,
        *,
        inspection_id: UUID,
        photo_id: UUID,
        user_id: UUID,
        permissions: frozenset[str],
        storage_key: str,
        image_url: str,
        description: str | None,
    ) -> InspectionPhoto:
        async with self.session.begin():
            inspection = await self.repository.get_inspection(inspection_id, lock=True)
            if inspection is None:
                raise ResourceNotFoundException("Inspection was not found")
            await self._require_access(
                booking_id=inspection.booking_id,
                user_id=user_id,
                permissions=permissions,
                allow_released=True,
            )
            photo = InspectionPhoto(
                id=photo_id,
                inspection_id=inspection.id,
                storage_key=storage_key,
                image_url=image_url,
                description=description.strip() if description and description.strip() else None,
            )
            self.session.add(photo)
            await self.session.flush()
        return photo

    async def get_photo(
        self,
        *,
        inspection_id: UUID,
        photo_id: UUID,
        user_id: UUID,
        permissions: frozenset[str],
    ) -> InspectionPhoto:
        photo = await self.repository.get_photo(inspection_id=inspection_id, photo_id=photo_id)
        if photo is None:
            raise ResourceNotFoundException("Inspection photo was not found")
        inspection = await self.repository.get_inspection(inspection_id)
        if inspection is None:
            raise ResourceNotFoundException("Inspection was not found")
        await self._require_access(
            booking_id=inspection.booking_id,
            user_id=user_id,
            permissions=permissions,
            allow_released=True,
        )
        return photo

    async def _require_access(
        self,
        *,
        booking_id: UUID,
        user_id: UUID,
        permissions: frozenset[str],
        allow_released: bool = False,
    ) -> None:
        if "*:*" in permissions or "inspections:manage" in permissions:
            return
        if "inspections:create_assigned" not in permissions:
            raise AuthorizationException("You do not have permission to access this inspection")
        driver_id = await self.repository.get_driver_id(user_id)
        if driver_id is None or not await self.repository.has_active_assignment(
            booking_id=booking_id,
            driver_id=driver_id,
            allow_released=allow_released,
        ):
            raise AuthorizationException("Inspection access requires an active booking assignment")
