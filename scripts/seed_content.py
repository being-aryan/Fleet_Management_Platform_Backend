import asyncio
from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import SessionFactory
from app.models.support_model import FaqItem, StaticContent


class StaticContentSeed(TypedDict):
    slug: str
    title: str
    summary: str
    content: str


class FaqSeed(TypedDict):
    category: str
    question: str
    answer: str
    display_order: int


INITIAL_STATIC_CONTENTS: tuple[StaticContentSeed, ...] = (
    {
        "slug": "terms-and-conditions",
        "title": "Terms and Conditions",
        "summary": "Core rental eligibility, vehicle usage, and return terms.",
        "content": (
            "1. Eligibility & Verification: Customers booking self-drive vehicles must hold a "
            "valid, unexpired driving license verified by our compliance team prior to pickup.\n\n"
            "2. Vehicle Usage: Vehicles may only be operated within permitted jurisdictions by the "
            "verified renter or an approved secondary driver. Commercial sub-leasing, racing, or "
            "off-road use is prohibited.\n\n"
            "3. Pickup, Extensions & Late Returns: Pickups and returns occur at the designated "
            "branch within the booked window. Trip extensions must be requested before expiry and "
            "are subject to vehicle availability. Unapproved late returns incur hourly late "
            "fees.\n\n"
            "4. Fines & Tolls: The renter is responsible for traffic citations, parking penalties, "
            "and toll charges incurred during the active rental period."
        ),
    },
    {
        "slug": "privacy-policy",
        "title": "Privacy Policy",
        "summary": "How customer profile, KYC, booking, and payment data are handled.",
        "content": (
            "1. Information Collected: We collect account details (name, email, phone), driving "
            "license verification records, booking history, inspection records, and support "
            "logs.\n\n"
            "2. Payment Security: Online card payments and subscriptions are processed directly "
            "through Stripe Checkout and Customer Portal; raw card numbers are never stored on our "
            "servers.\n\n"
            "3. Access & Audit Controls: Sensitive administrative actions are recorded in our "
            "audit trail, and role-based access control restricts internal data access strictly to "
            "authorized staff.\n\n"
            "4. Contact: For data corrections or account deletion requests, submit a ticket via "
            "the Support section."
        ),
    },
    {
        "slug": "cancellation-policy",
        "title": "Cancellation and Refund Policy",
        "summary": "Free cancellation window, late cancellation charges, and refund timelines.",
        "content": (
            "1. Free Cancellation (24+ Hours): Bookings cancelled at least 24 hours before the "
            "scheduled pickup time qualify for a 100% refund of any amount paid.\n\n"
            "2. Late Cancellation (< 24 Hours): Bookings cancelled within 24 hours of scheduled "
            "pickup incur a 20% cancellation fee on the paid rental charges; the remaining balance "
            "and security deposit are refunded.\n\n"
            "3. Unpaid Checkout Expiry: Pending bookings whose payment is not completed within "
            "15 minutes expire automatically and release the vehicle time block.\n\n"
            "4. Refund Processing: Approved refunds are initiated to the original Stripe payment "
            "method and typically reflect within 5 to 7 business days depending on your bank."
        ),
    },
    {
        "slug": "security-deposit-policy",
        "title": "Security Deposit Policy",
        "summary": "Deposit collection, membership waivers, and post-trip settlement.",
        "content": (
            "1. Deposit Requirement: Each vehicle category specifies a refundable security deposit "
            "included in the booking checkout total.\n\n"
            "2. Membership Waiver: Active fleet subscription plans configured with deposit waivers "
            "automatically waive the security deposit during booking quotes and checkout.\n\n"
            "3. Post-Trip Settlement: Upon vehicle return and completion of the return inspection, "
            "applicable late fees or damage deductions (if any) are reconciled and the remaining "
            "deposit is refunded to the original payment method."
        ),
    },
    {
        "slug": "about-us",
        "title": "About Us",
        "summary": "Overview of our multi-branch fleet rental and subscription platform.",
        "content": (
            "Our Fleet Management Platform connects travelers and businesses with well-maintained "
            "self-drive and chauffeur-driven vehicles across multiple city branches.\n\n"
            "With transparent hourly and daily pricing, real-time vehicle availability, digital "
            "inspections, flexible membership subscriptions, and dedicated customer support, we "
            "make every trip predictable and reliable."
        ),
    },
)

INITIAL_FAQS: tuple[FaqSeed, ...] = (
    {
        "category": "BOOKING",
        "question": "How do I book a car on the platform?",
        "answer": (
            "Search available cars by city, dates, seats, or rental mode (self-drive or "
            "chauffeur), generate an instant quote, and create your booking. Complete the Stripe "
            "checkout within 15 minutes to confirm your reservation."
        ),
        "display_order": 0,
    },
    {
        "category": "KYC",
        "question": "What documents are required for a self-drive booking?",
        "answer": (
            "You need a valid, unexpired driving license verified in your account profile before "
            "pickup. Chauffeur-driven bookings do not require a customer driving license."
        ),
        "display_order": 1,
    },
    {
        "category": "BOOKING",
        "question": "Can I extend my active trip after pickup?",
        "answer": (
            "Yes. Use the booking extension option before your scheduled return time. Extensions "
            "are confirmed automatically if the vehicle has no conflicting upcoming booking."
        ),
        "display_order": 2,
    },
    {
        "category": "PAYMENT",
        "question": "How long do I have to complete checkout after creating a booking?",
        "answer": (
            "Unpaid pending bookings hold the vehicle for 15 minutes. If checkout is not "
            "completed within that window, the reservation expires automatically."
        ),
        "display_order": 3,
    },
    {
        "category": "CANCELLATION",
        "question": "Will I be charged if I cancel my booking?",
        "answer": (
            "Cancellations made at least 24 hours before pickup are free (full refund). "
            "Cancellations within 24 hours of pickup carry a 20% cancellation fee."
        ),
        "display_order": 4,
    },
    {
        "category": "DEPOSIT",
        "question": "When is my security deposit refunded?",
        "answer": (
            "After you return the vehicle and the return inspection is finalized, any remaining "
            "security deposit is settled back to your original Stripe payment method."
        ),
        "display_order": 5,
    },
    {
        "category": "SUBSCRIPTION",
        "question": "What benefits do fleet membership subscriptions provide?",
        "answer": (
            "Active membership plans apply automatic percentage discounts on bookings and may "
            "include a security deposit waiver depending on the plan tier."
        ),
        "display_order": 6,
    },
    {
        "category": "SUPPORT",
        "question": "How do I get help with a booking or refund issue?",
        "answer": (
            "Open a support ticket under Support Tickets and optionally link your booking ID so "
            "our customer support team can review the trip and reply directly."
        ),
        "display_order": 7,
    },
)


async def seed_content(session: AsyncSession | None = None) -> tuple[int, int]:
    """Insert default static content pages and FAQs without overwriting existing records."""
    if session is not None:
        return await _seed_with_session(session)
    async with SessionFactory() as owned_session, owned_session.begin():
        return await _seed_with_session(owned_session)


async def _seed_with_session(session: AsyncSession) -> tuple[int, int]:
    created_pages = 0
    created_faqs = 0

    existing_slugs = set(
        (
            await session.scalars(
                select(StaticContent.slug).where(
                    StaticContent.slug.in_([item["slug"] for item in INITIAL_STATIC_CONTENTS])
                )
            )
        ).all()
    )
    for page in INITIAL_STATIC_CONTENTS:
        if page["slug"] not in existing_slugs:
            session.add(
                StaticContent(
                    slug=page["slug"],
                    title=page["title"],
                    summary=page["summary"],
                    content=page["content"],
                    version=1,
                    is_published=True,
                )
            )
            created_pages += 1

    existing_questions = set(
        (
            await session.scalars(
                select(FaqItem.question).where(
                    FaqItem.question.in_([item["question"] for item in INITIAL_FAQS])
                )
            )
        ).all()
    )
    for faq in INITIAL_FAQS:
        if faq["question"] not in existing_questions:
            session.add(
                FaqItem(
                    category=faq["category"],
                    question=faq["question"],
                    answer=faq["answer"],
                    display_order=faq["display_order"],
                    is_published=True,
                )
            )
            created_faqs += 1

    return created_pages, created_faqs


async def main() -> None:
    pages, faqs = await seed_content()
    print(f"Seeded {pages} static content pages and {faqs} FAQs.")


if __name__ == "__main__":
    asyncio.run(main())
