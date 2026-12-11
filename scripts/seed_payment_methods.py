import asyncio

from sqlalchemy import select

from app.database.session import SessionFactory
from app.models.payment_method_model import PaymentMethod

INITIAL_PAYMENT_METHODS = (
    ("UPI", "UPI", "Pay using a supported UPI application"),
    ("CREDIT_CARD", "Credit card", "Pay using a credit card"),
    ("DEBIT_CARD", "Debit card", "Pay using a debit card"),
    ("NET_BANKING", "Net banking", "Pay through supported online banking"),
    ("WALLET", "Wallet", "Pay using a supported digital wallet"),
    ("CASH", "Cash", "Pay in cash where the rental branch supports it"),
)


async def seed_payment_methods() -> None:
    async with SessionFactory() as session, session.begin():
        for code, display_name, description in INITIAL_PAYMENT_METHODS:
            existing = await session.scalar(
                select(PaymentMethod.id).where(PaymentMethod.code == code)
            )
            if existing is None:
                session.add(
                    PaymentMethod(
                        code=code,
                        display_name=display_name,
                        description=description,
                    )
                )


async def main() -> None:
    await seed_payment_methods()


if __name__ == "__main__":
    asyncio.run(main())
