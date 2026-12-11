from uuid import UUID

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fleet_model import Branch


class BranchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_active(self, *, search: str | None = None) -> list[Branch]:
        conditions: list[ColumnElement[bool]] = [Branch.is_active.is_(True)]
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    Branch.name.ilike(pattern),
                    Branch.city.ilike(pattern),
                    Branch.state.ilike(pattern),
                    Branch.address.ilike(pattern),
                )
            )
        result = await self.session.scalars(
            select(Branch).where(*conditions).order_by(Branch.city, Branch.name)
        )
        return list(result.all())

    async def get_active(self, branch_id: UUID) -> Branch | None:
        return await self.session.scalar(
            select(Branch).where(Branch.id == branch_id, Branch.is_active.is_(True))
        )
