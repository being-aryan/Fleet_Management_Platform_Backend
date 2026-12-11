import asyncio
import getpass
import re

from sqlalchemy import select

from app.core.security import hash_password
from app.database.session import SessionFactory
from app.models.identity_model import Role, User, UserRole

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def prompt_admin_details() -> tuple[str, str, str, str]:
    first_name = input("First name: ").strip()
    last_name = input("Last name: ").strip()
    email = input("Email: ").strip().casefold()
    if not first_name or not last_name:
        raise ValueError("First and last name are required")
    if not EMAIL_PATTERN.fullmatch(email):
        raise ValueError("Enter a valid email address")
    password = getpass.getpass("Password (minimum 12 characters): ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise ValueError("Passwords do not match")
    if len(password) < 12:
        raise ValueError("Password must contain at least 12 characters")
    return first_name, last_name, email, password


async def create_admin(first_name: str, last_name: str, email: str, hashed_password: str) -> None:
    async with SessionFactory() as session, session.begin():
        existing_user = await session.scalar(
            select(User.id).where(User.email == email, User.deleted_at.is_(None))
        )
        if existing_user is not None:
            raise ValueError("An active user with this email already exists")
        role = await session.scalar(select(Role).where(Role.name == "SUPER_ADMIN"))
        if role is None:
            raise ValueError("SUPER_ADMIN role is missing; run scripts.seed_rbac first")
        user = User(
            first_name=first_name,
            last_name=last_name,
            email=email,
            password_hash=hashed_password,
            is_email_verified=True,
        )
        session.add(user)
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))


async def main() -> None:
    first_name, last_name, email, password = prompt_admin_details()
    await create_admin(first_name, last_name, email, hash_password(password))
    print(f"Created super administrator: {email}")


if __name__ == "__main__":
    asyncio.run(main())
