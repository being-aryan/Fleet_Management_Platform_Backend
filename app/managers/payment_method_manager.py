from uuid import UUID

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictException, ResourceNotFoundException
from app.models.payment_method_model import PaymentMethod
from app.schemas.payment_method_schema import PaymentMethodCreate, PaymentMethodUpdate


class PaymentMethodManager:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_active(self, *, search: str | None = None) -> list[PaymentMethod]:
        conditions: list[ColumnElement[bool]] = [PaymentMethod.is_active.is_(True)]
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    PaymentMethod.code.ilike(pattern),
                    PaymentMethod.display_name.ilike(pattern),
                    PaymentMethod.description.ilike(pattern),
                )
            )
        rows = await self.session.scalars(
            select(PaymentMethod)
            .where(*conditions)
            .order_by(PaymentMethod.display_name, PaymentMethod.code)
        )
        return list(rows.all())

    async def get_active(self, method_id: UUID) -> PaymentMethod:
        method = await self.session.scalar(
            select(PaymentMethod).where(
                PaymentMethod.id == method_id,
                PaymentMethod.is_active.is_(True),
            )
        )
        if method is None:
            raise ResourceNotFoundException("Payment method was not found")
        return method

    async def create(self, data: PaymentMethodCreate) -> PaymentMethod:
        try:
            async with self.session.begin():
                method = PaymentMethod(**data.model_dump())
                self.session.add(method)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("A payment method with this code already exists") from error
        return method

    async def update(self, method_id: UUID, data: PaymentMethodUpdate) -> PaymentMethod:
        try:
            async with self.session.begin():
                method = await self.session.scalar(
                    select(PaymentMethod).where(PaymentMethod.id == method_id).with_for_update()
                )
                if method is None:
                    raise ResourceNotFoundException("Payment method was not found")
                for field, value in data.model_dump(exclude_unset=True).items():
                    setattr(method, field, value)
                await self.session.flush()
        except IntegrityError as error:
            raise ConflictException("A payment method with this code already exists") from error
        return method

    async def update_status(self, method_id: UUID, *, is_active: bool) -> PaymentMethod:
        async with self.session.begin():
            method = await self.session.scalar(
                select(PaymentMethod).where(PaymentMethod.id == method_id).with_for_update()
            )
            if method is None:
                raise ResourceNotFoundException("Payment method was not found")
            method.is_active = is_active
            await self.session.flush()
        return method
