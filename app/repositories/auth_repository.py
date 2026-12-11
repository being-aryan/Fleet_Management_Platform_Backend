from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity_model import Role, User


class AuthRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_user_by_email(self, email: str) -> User | None:
        return await self.session.scalar(
            select(User).where(User.email == email, User.deleted_at.is_(None))
        )

    async def get_role_by_name(self, name: str) -> Role | None:
        return await self.session.scalar(select(Role).where(Role.name == name))

    async def get_user_by_id(self, user_id: UUID) -> User | None:
        return await self.session.get(User, user_id)
