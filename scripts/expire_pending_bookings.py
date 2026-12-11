import asyncio

from app.database.session import SessionFactory, engine
from app.managers.booking_manager import BookingManager


async def main() -> None:
    try:
        async with SessionFactory() as session:
            expired_count = await BookingManager(session).expire_stale_pending_bookings()
            print(expired_count)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
