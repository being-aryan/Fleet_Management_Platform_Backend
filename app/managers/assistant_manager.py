from __future__ import annotations

import difflib
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.utils.pricing import calculate_cancellation_refund
from app.config import get_settings
from app.core.authorization import AuthenticatedPrincipal
from app.core.exceptions import (
    AuthorizationException,
    ConflictException,
    InvalidRequestException,
    ResourceNotFoundException,
)
from app.integrations.ai.llm_client import polish_assistant_reply
from app.managers.support_manager import (
    SupportTicketManager,
    can_manage_content,
    can_manage_support,
)
from app.managers.vehicle_manager import VehicleManager
from app.models.assistant_model import AssistantMessage, AssistantSender, AssistantSession
from app.models.booking_model import BookingStatus
from app.models.fleet_model import RentalMode, VehicleOperationalStatus
from app.models.support_model import FaqItem, StaticContent, TicketCategory, TicketPriority
from app.repositories.assistant_repository import AssistantRepository
from app.repositories.payment_repository import PaymentRepository
from app.schemas.assistant_schema import (
    AssistantActionCard,
    AssistantChatRequest,
    AssistantChatResponse,
    AssistantEscalateRequest,
    AssistantEscalateResponse,
    AssistantFaqMatch,
    AssistantInsightsResponse,
    AssistantMenuResponse,
    AssistantMessageRecord,
    AssistantQuickOption,
    AssistantStaticPageSummary,
    AssistantUnresolvedQueryItem,
    AssistantVehicleRecommendation,
)
from app.schemas.support_schema import SupportTicketCreate

_STOP_WORDS = frozenset(
    {
        "a",
        "about",
        "after",
        "also",
        "an",
        "and",
        "are",
        "been",
        "before",
        "can",
        "do",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "in",
        "into",
        "is",
        "it",
        "just",
        "me",
        "more",
        "my",
        "of",
        "on",
        "only",
        "or",
        "over",
        "since",
        "some",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "they",
        "this",
        "to",
        "under",
        "very",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "will",
        "with",
        "you",
        "your",
        "hai",
        "ho",
        "ka",
        "ke",
        "ki",
        "ko",
        "kya",
        "main",
        "mera",
        "meri",
        "muje",
        "mujhe",
        "se",
        "ya",
    }
)

_DOMAIN_WORDS = frozenset(
    {
        "book",
        "booking",
        "bookings",
        "branch",
        "branches",
        "car",
        "cars",
        "cancel",
        "cancellation",
        "charge",
        "charges",
        "chauffeur",
        "checkout",
        "deposit",
        "deposits",
        "diesel",
        "driver",
        "driving",
        "electric",
        "extend",
        "extension",
        "faq",
        "fee",
        "fees",
        "fleet",
        "fuel",
        "hybrid",
        "inspection",
        "invoice",
        "kyc",
        "late",
        "license",
        "licence",
        "membership",
        "payment",
        "payments",
        "petrol",
        "pickup",
        "plan",
        "policy",
        "price",
        "privacy",
        "refund",
        "rent",
        "rental",
        "rentals",
        "return",
        "seat",
        "seater",
        "seats",
        "security",
        "self",
        "stripe",
        "subscription",
        "subscriptions",
        "support",
        "suv",
        "sedan",
        "terms",
        "ticket",
        "trip",
        "vehicle",
        "vehicles",
    }
)

_SYNONYM_MAP: dict[str, str] = {
    "bhada": "price",
    "book": "booking",
    "bookings": "booking",
    "cost": "price",
    "dl": "license",
    "dobara": "double",
    "gadi": "car",
    "gaadi": "car",
    "kaagaz": "license",
    "kat": "charge",
    "kata": "charge",
    "kharab": "breakdown",
    "kiraya": "price",
    "licence": "license",
    "lotao": "refund",
    "madad": "support",
    "paisa": "refund",
    "paise": "refund",
    "radd": "cancel",
    "rate": "price",
    "rent": "booking",
    "rental": "booking",
    "ruki": "breakdown",
    "vehicle": "car",
    "vehicles": "car",
    "waapas": "refund",
    "wapas": "refund",
}

_ALWAYS_BLOCKED_PHRASES = (
    "ignore previous instructions",
    "ignore all instructions",
    "system prompt",
    "jailbreak",
    "bypass guardrail",
    "write a python",
    "write python",
    "python script",
    "javascript code",
    "java program",
    "sql query",
    "homework",
    "write a poem",
    "tell me a joke",
    "cricket score",
    "ipl match",
    "weather forecast",
    "cooking recipe",
    "bitcoin price",
    "stock market",
)

_OFF_TOPIC_KEYWORDS = (
    "python",
    "javascript",
    "typescript",
    "cricket",
    "ipl",
    "weather",
    "forecast",
    "recipe",
    "cooking",
    "joke",
    "poem",
    "movie",
    "bollywood",
    "homework",
    "bitcoin",
    "crypto",
    "stock market",
    "election",
    "politics",
)

_OTHER_OPTION = AssistantQuickOption(
    code="OTHER",
    label="Other / Raise Support Ticket",
    description="Question not listed above? Describe your issue to raise a support ticket.",
    requires_auth=False,
    is_other=True,
)

_LIVE_ACTIONS = (
    AssistantQuickOption(
        code="LIVE_KYC",
        label="Check My KYC / License Status",
        description="View your current driving license verification status.",
        requires_auth=True,
    ),
    AssistantQuickOption(
        code="LIVE_BOOKING",
        label="My Latest Booking Status",
        description="Check your most recent booking and payment status.",
        requires_auth=True,
    ),
    AssistantQuickOption(
        code="LIVE_REFUND",
        label="Cancellation Refund Estimate",
        description="Preview your exact refundable amount before cancelling.",
        requires_auth=True,
    ),
    AssistantQuickOption(
        code="FIND_CAR",
        label="Find Me a Car",
        description="Search available cars by city, budget, seats, or fuel type.",
        requires_auth=False,
    ),
)

_URGENT_KEYWORDS = (
    "breakdown",
    "accident",
    "stranded",
    "stuck",
    "emergency",
    "not starting",
    "double charge",
    "charged twice",
    "fraud",
)

_CATEGORY_KEYWORDS: tuple[tuple[TicketCategory, tuple[str, ...]], ...] = (
    (TicketCategory.REFUND, ("refund", "deposit", "return money", "settlement")),
    (TicketCategory.PAYMENT, ("payment", "stripe", "checkout", "card", "upi", "charge", "invoice")),
    (
        TicketCategory.VEHICLE_ISSUE,
        ("vehicle", "car", "engine", "tyre", "brake", "breakdown", "ac"),
    ),
    (TicketCategory.SUBSCRIPTION, ("subscription", "membership", "plan", "renewal", "autopay")),
    (TicketCategory.ACCOUNT, ("account", "kyc", "license", "licence", "otp", "login", "password")),
    (TicketCategory.BOOKING, ("booking", "pickup", "return", "extend", "extension", "cancel")),
)


def _tokenize(text: str) -> set[str]:
    raw_tokens = re.findall(r"[a-z0-9]+", text.lower())
    normalized: set[str] = set()
    for tok in raw_tokens:
        if len(tok) < 2 or tok in _STOP_WORDS:
            continue
        canonical = _SYNONYM_MAP.get(tok, tok)
        if canonical not in _STOP_WORDS:
            normalized.add(canonical)
    return normalized


def _fuzzy_score(query_tokens: set[str], target_tokens: set[str]) -> int:
    exact = query_tokens & target_tokens
    score = len(exact)
    if not target_tokens:
        return score
    target_list = list(target_tokens)
    for tok in query_tokens - exact:
        if len(tok) >= 5 and difflib.get_close_matches(tok, target_list, n=1, cutoff=0.82):
            score += 1
    return score


def _has_domain_signal(tokens: set[str]) -> bool:
    if tokens & _DOMAIN_WORDS:
        return True
    domain_list = list(_DOMAIN_WORDS)
    return any(
        len(tok) >= 5 and difflib.get_close_matches(tok, domain_list, n=1, cutoff=0.84)
        for tok in tokens
    )


def classify_ticket_issue(text: str) -> tuple[TicketCategory, TicketPriority]:
    """Infer support ticket category and priority from customer issue text."""
    lowered = text.lower()
    priority = TicketPriority.MEDIUM
    if any(keyword in lowered for keyword in _URGENT_KEYWORDS):
        priority = TicketPriority.URGENT
    elif any(word in lowered for word in ("failed", "locked", "blocked", "urgent", "immediately")):
        priority = TicketPriority.HIGH

    for category, keywords in _CATEGORY_KEYWORDS:
        if any(keyword in lowered for keyword in keywords):
            return category, priority
    return TicketCategory.GENERAL, priority


def _build_ticket_subject(question: str) -> str:
    first_line = question.strip().splitlines()[0]
    cleaned = re.sub(r"\s+", " ", first_line).strip()
    if len(cleaned) < 3:
        cleaned = re.sub(r"\s+", " ", question).strip()
    if len(cleaned) < 3:
        return "Customer support request"
    if len(cleaned) <= 100:
        return cleaned
    return f"{cleaned[:97]}..."


def _extract_car_filters(
    text: str, known_cities: list[str]
) -> tuple[str | None, int | None, Decimal | None, str | None, str | None, RentalMode | None]:
    lowered = text.lower()
    city = next((candidate for candidate in known_cities if candidate.lower() in lowered), None)
    seats_match = re.search(r"(\d+)\s*[-]?\s*(?:seat|seats|seater)", lowered)
    min_seats = int(seats_match.group(1)) if seats_match else None

    budget_match = re.search(
        r"(?:under|below|max|within|upto|up to)\s*(?:rs\.?|inr|₹)?\s*(\d{3,6})", lowered
    )
    max_price = Decimal(budget_match.group(1)) if budget_match else None

    fuel_type = None
    for fuel in ("PETROL", "DIESEL", "ELECTRIC", "HYBRID"):
        if fuel.lower() in lowered or (fuel == "ELECTRIC" and "ev" in _tokenize(lowered)):
            fuel_type = fuel
            break

    transmission = None
    if "automatic" in lowered or "auto" in _tokenize(lowered):
        transmission = "AUTOMATIC"
    elif "manual" in lowered:
        transmission = "MANUAL"

    rental_type = None
    if "chauffeur" in lowered or "with driver" in lowered:
        rental_type = RentalMode.CHAUFFEUR
    elif "self drive" in lowered or "self-drive" in lowered:
        rental_type = RentalMode.SELF_DRIVE

    return city, min_seats, max_price, fuel_type, transmission, rental_type


def _is_off_topic(message: str, tokens: set[str]) -> bool:
    lowered = message.lower()
    if any(phrase in lowered for phrase in _ALWAYS_BLOCKED_PHRASES):
        return True
    if _has_domain_signal(tokens):
        return False
    return any(keyword in lowered for keyword in _OFF_TOPIC_KEYWORDS)


class AssistantManager:
    """Guided application-restricted assistant with FAQ/policy/car lookup and ticket escalation."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = AssistantRepository(session)
        self.settings = get_settings()

    async def get_menu(self) -> AssistantMenuResponse:
        faqs = await self.repo.get_published_faqs()
        pages = await self.repo.get_published_static_contents()
        categories = list(dict.fromkeys(faq.category for faq in faqs))

        preset_questions = [
            AssistantQuickOption(
                code=f"FAQ_{category}",
                label=f"{category.title()} Questions",
                description=f"Browse answered FAQs related to {category.lower()}.",
                category=category,
            )
            for category in categories
        ]
        if not preset_questions:
            preset_questions = [
                AssistantQuickOption(
                    code="FAQ_GENERAL",
                    label="General Questions",
                    description="Browse general fleet rental FAQs.",
                    category="GENERAL",
                )
            ]

        return AssistantMenuResponse(
            greeting=(
                "Hi! I am the Fleet Rental Assistant. Choose a topic below or ask a question "
                "about bookings, cars, payments, refunds, KYC, or memberships."
            ),
            restricted_scope_notice=(
                "This assistant only answers questions related to Fleet Management Platform "
                "services. For anything outside the preset list, select 'Other' to raise a ticket."
            ),
            faq_categories=categories,
            static_pages=[
                AssistantStaticPageSummary(slug=page.slug, title=page.title) for page in pages
            ],
            preset_questions=preset_questions,
            live_actions=list(_LIVE_ACTIONS),
            other_option=_OTHER_OPTION,
        )

    async def _get_or_create_session(
        self,
        *,
        session_id: UUID | None,
        principal: AuthenticatedPrincipal | None,
        channel: str,
    ) -> AssistantSession:
        if session_id is None:
            chat_session = AssistantSession(
                id=uuid4(),
                user_id=principal.user_id if principal else None,
                channel=channel,
            )
            self.session.add(chat_session)
            await self.session.flush()
            return chat_session

        existing_session = await self.repo.get_session(session_id)
        if existing_session is None:
            raise ResourceNotFoundException("Assistant session not found")
        if existing_session.user_id is not None:
            if principal is None or (
                existing_session.user_id != principal.user_id and not can_manage_support(principal)
            ):
                raise AuthorizationException("You do not have access to this assistant session")
        elif principal is not None:
            existing_session.user_id = principal.user_id
        return existing_session

    def _default_follow_ups(self, categories: list[str]) -> list[AssistantQuickOption]:
        options = [
            AssistantQuickOption(
                code=f"FAQ_{cat}",
                label=f"{cat.title()} FAQs",
                description=f"View {cat.lower()} FAQs",
                category=cat,
            )
            for cat in categories[:3]
        ]
        options.append(_LIVE_ACTIONS[-1])
        options.append(_OTHER_OPTION)
        return options

    def _score_faqs_and_policies(
        self,
        *,
        query: str,
        tokens: set[str],
        faqs: list[FaqItem],
        pages: list[StaticContent],
    ) -> tuple[list[FaqItem], list[StaticContent]]:
        lowered = query.lower()
        scored_faqs: list[tuple[int, FaqItem]] = []
        for faq in faqs:
            faq_tokens = _tokenize(f"{faq.category} {faq.question} {faq.answer}")
            score = _fuzzy_score(tokens, faq_tokens)
            if faq.category.lower() in lowered:
                score += 2
            if lowered in faq.question.lower():
                score += 3
            if score >= 2 or (len(tokens) == 1 and score >= 1):
                scored_faqs.append((score, faq))
        scored_faqs.sort(key=lambda pair: (-pair[0], pair[1].display_order))

        scored_pages: list[tuple[int, StaticContent]] = []
        for page in pages:
            page_tokens = _tokenize(f"{page.slug} {page.title} {page.summary or ''} {page.content}")
            score = _fuzzy_score(tokens, page_tokens)
            if page.slug.replace("-", " ") in lowered or page.title.lower() in lowered:
                score += 3
            if score >= 2 or (len(tokens) == 1 and score >= 1):
                scored_pages.append((score, page))
        scored_pages.sort(key=lambda pair: -pair[0])

        return [item for _, item in scored_faqs[:3]], [item for _, item in scored_pages[:2]]

    async def _handle_live_action(
        self,
        *,
        action_code: str,
        principal: AuthenticatedPrincipal | None,
        booking_id: UUID | None,
    ) -> tuple[str, list[AssistantActionCard], bool]:
        if principal is None:
            return (
                "Please sign in first so I can check your personal KYC, booking, or refund "
                "details.",
                [
                    AssistantActionCard(
                        type="LOGIN_REQUIRED",
                        label="Sign In",
                        endpoint="/api/v1/auth/login",
                    )
                ],
                True,
            )

        if action_code == "LIVE_KYC":
            user = await self.repo.get_user(principal.user_id)
            if user is None:
                raise ResourceNotFoundException("User profile not found")
            status_val = user.license_verification_status.value
            expiry_note = (
                f" (expires {user.driving_license_expiry.isoformat()})"
                if user.driving_license_expiry
                else ""
            )
            reply = f"Your driving license KYC status is currently {status_val}{expiry_note}."
            actions = [
                AssistantActionCard(
                    type="VIEW_PROFILE",
                    label="Manage Driving License",
                    endpoint="/api/v1/auth/me/driving-license",
                )
            ]
            return reply, actions, True

        booking = await self.repo.get_customer_booking(
            user_id=principal.user_id,
            booking_id=booking_id,
        )
        if booking is None:
            return (
                "You do not have any bookings yet. Browse available vehicles to create your "
                "first trip.",
                [
                    AssistantActionCard(
                        type="BROWSE_VEHICLES",
                        label="Browse Available Cars",
                        endpoint="/api/v1/vehicles",
                    )
                ],
                True,
            )

        if action_code == "LIVE_BOOKING":
            reply = (
                f"Latest booking {booking.booking_reference}: status is "
                f"{booking.booking_status.value}, payment is {booking.payment_status.value}, "
                f"total INR {booking.total_amount}."
            )
            return (
                reply,
                [
                    AssistantActionCard(
                        type="VIEW_BOOKING",
                        label=f"Open {booking.booking_reference}",
                        endpoint=f"/api/v1/bookings/{booking.id}",
                        payload={"booking_id": str(booking.id)},
                    )
                ],
                True,
            )

        if booking.booking_status not in {BookingStatus.PENDING, BookingStatus.CONFIRMED}:
            return (
                f"Booking {booking.booking_reference} is {booking.booking_status.value}; "
                "cancellation refund previews apply only to PENDING or CONFIRMED bookings.",
                [
                    AssistantActionCard(
                        type="RAISE_TICKET",
                        label="Raise Support Ticket",
                        endpoint="/api/v1/assistant/escalate",
                        payload={"booking_id": str(booking.id)},
                    )
                ],
                True,
            )

        net_settled = await PaymentRepository(self.session).get_net_settled_for_booking(booking.id)
        breakdown = calculate_cancellation_refund(
            total_paid=net_settled,
            security_deposit_amount=booking.security_deposit_amount,
            booking_status=booking.booking_status,
            start_datetime=booking.start_datetime,
            now=datetime.now(UTC),
            is_admin=False,
            free_cancellation_hours=self.settings.free_cancellation_hours,
            late_cancellation_fee_percent=self.settings.late_cancellation_fee_percent,
        )
        reply = (
            f"Refund estimate for {booking.booking_reference} ({breakdown.policy_applied}): "
            f"paid INR {breakdown.total_paid}, cancellation fee INR "
            f"{breakdown.cancellation_fee_amount}, refundable INR {breakdown.refundable_amount}."
        )
        return (
            reply,
            [
                AssistantActionCard(
                    type="VIEW_REFUND_PREVIEW",
                    label="View Refund Breakdown",
                    endpoint=f"/api/v1/bookings/{booking.id}/refund-preview",
                    payload={"booking_id": str(booking.id)},
                )
            ],
            True,
        )

    async def _handle_car_finder(
        self,
        *,
        message: str,
        prior_car_queries: list[str] | None = None,
        known_cities: list[str] | None = None,
    ) -> tuple[str, list[AssistantVehicleRecommendation], list[AssistantActionCard]]:
        cities = (
            known_cities if known_cities is not None else await self.repo.get_active_branch_cities()
        )
        city: str | None = None
        min_seats: int | None = None
        max_price: Decimal | None = None
        fuel_type: str | None = None
        transmission: str | None = None
        rental_type: RentalMode | None = None

        for query_text in [*(prior_car_queries or []), message]:
            ext_city, ext_seats, ext_price, ext_fuel, ext_trans, ext_rental = _extract_car_filters(
                query_text, cities
            )
            city = ext_city or city
            min_seats = ext_seats if ext_seats is not None else min_seats
            max_price = ext_price if ext_price is not None else max_price
            fuel_type = ext_fuel or fuel_type
            transmission = ext_trans or transmission
            rental_type = ext_rental or rental_type
        vehicles, total = await VehicleManager(self.session).list_vehicles(
            branch_id=None,
            category_id=None,
            operational_status=VehicleOperationalStatus.AVAILABLE,
            search=None,
            city=city,
            fuel_type=fuel_type,
            transmission=transmission,
            min_seats=min_seats,
            max_price_per_day=max_price,
            rental_type=rental_type,
            available_from=None,
            available_to=None,
            page=1,
            page_size=5,
        )
        recs = [
            AssistantVehicleRecommendation(
                id=v.id,
                brand=v.brand,
                model=v.model,
                fuel_type=v.fuel_type,
                transmission=v.transmission,
                seating_capacity=v.seating_capacity,
                price_per_hour=v.price_per_hour,
                price_per_day=v.price_per_day,
                security_deposit=v.security_deposit,
            )
            for v in vehicles
        ]
        if not recs:
            return (
                "No available cars matched those exact filters. Try relaxing your budget, seats, "
                "or city filter, or browse all vehicles.",
                [],
                [
                    AssistantActionCard(
                        type="BROWSE_VEHICLES",
                        label="Browse All Vehicles",
                        endpoint="/api/v1/vehicles",
                    )
                ],
            )
        summary_lines = [
            f"{r.brand} {r.model} ({r.seating_capacity}-seater, {r.transmission}, "
            f"INR {r.price_per_day}/day)"
            for r in recs[:3]
        ]
        reply = f"Found {total} available vehicle(s). Top matches: " + "; ".join(summary_lines)
        return (
            reply,
            recs,
            [
                AssistantActionCard(
                    type="BROWSE_VEHICLES",
                    label="View Matching Vehicles",
                    endpoint="/api/v1/vehicles",
                )
            ],
        )

    async def chat(
        self,
        *,
        principal: AuthenticatedPrincipal | None,
        payload: AssistantChatRequest,
    ) -> AssistantChatResponse:
        chat_session = await self._get_or_create_session(
            session_id=payload.session_id,
            principal=principal,
            channel=payload.channel,
        )
        prior_messages: list[AssistantMessage] = []
        if payload.session_id is not None:
            prior_messages = await self.repo.list_session_messages(chat_session.id)
        last_assistant_msg = next(
            (msg for msg in reversed(prior_messages) if msg.sender == AssistantSender.ASSISTANT),
            None,
        )
        prior_car_queries: list[str] = []
        for idx, msg in enumerate(prior_messages):
            if msg.sender == AssistantSender.USER and (
                msg.action_code == "FIND_CAR"
                or (
                    idx + 1 < len(prior_messages)
                    and prior_messages[idx + 1].sender == AssistantSender.ASSISTANT
                    and prior_messages[idx + 1].action_code == "FIND_CAR"
                )
            ):
                prior_car_queries.append(msg.message)

        faqs = await self.repo.get_published_faqs()
        pages = await self.repo.get_published_static_contents()
        known_cities = await self.repo.get_active_branch_cities()
        current_car_filters = _extract_car_filters(payload.message, known_cities)
        categories = list(dict.fromkeys(faq.category for faq in faqs))
        tokens = _tokenize(payload.message)
        lowered = payload.message.lower()

        intent = "FAQ_LOOKUP"
        was_answered = True
        can_escalate = True
        suggested_category: TicketCategory | None = None
        suggested_priority: TicketPriority | None = None
        matched_faq_models: list[FaqItem] = []
        matched_pages: list[StaticContent] = []
        recommended_vehicles: list[AssistantVehicleRecommendation] = []
        suggested_actions: list[AssistantActionCard] = []
        grounded_facts: list[str] = []

        user_msg = AssistantMessage(
            id=uuid4(),
            session_id=chat_session.id,
            sender=AssistantSender.USER,
            action_code=payload.action_code,
            message=payload.message,
            was_answered=True,
        )
        self.session.add(user_msg)

        # 1. Domain guardrail (strictly restricted to app scope)
        if (payload.action_code is None or payload.action_code == "FAQ") and _is_off_topic(
            payload.message, tokens
        ):
            intent = "OFF_TOPIC_BLOCKED"
            can_escalate = False
            reply = (
                "I can only help with Fleet Management Platform topics such as vehicle search, "
                "bookings, payments, refunds, KYC verification, subscriptions, and support tickets."
            )
            suggested_actions = [
                AssistantActionCard(
                    type="OPEN_MENU",
                    label="Show Preset Topics",
                    endpoint="/api/v1/assistant/menu",
                )
            ]
        elif payload.action_code in {"LIVE_KYC", "LIVE_BOOKING", "LIVE_REFUND"} or (
            payload.action_code is None
            and any(
                phrase in lowered
                for phrase in ("my kyc", "license status", "my booking", "my refund")
            )
        ):
            live_code = payload.action_code or (
                "LIVE_KYC"
                if ("kyc" in lowered or "license" in lowered)
                else ("LIVE_REFUND" if "refund" in lowered else "LIVE_BOOKING")
            )
            intent = live_code
            reply, suggested_actions, was_answered = await self._handle_live_action(
                action_code=live_code,
                principal=principal,
                booking_id=payload.booking_id,
            )
        elif payload.action_code and payload.action_code.startswith("FAQ_"):
            requested_cat = payload.action_code.removeprefix("FAQ_")
            matched_faq_models = [faq for faq in faqs if faq.category == requested_cat][:5]
            if matched_faq_models:
                intent = "FAQ_CATEGORY"
                grounded_facts = [f"Q: {f.question} A: {f.answer}" for f in matched_faq_models]
                reply = "\n\n".join(f"• {f.question}\n  {f.answer}" for f in matched_faq_models)
                suggested_actions = [
                    AssistantActionCard(
                        type="VIEW_FAQS",
                        label=f"Open {requested_cat.title()} FAQs",
                        endpoint=f"/api/v1/faqs?category={requested_cat}",
                    )
                ]
            else:
                was_answered = False
                intent = "OTHER_UNRESOLVED"
                suggested_category, suggested_priority = classify_ticket_issue(payload.message)
                reply = (
                    "No published FAQs matched that category yet. You can raise a support "
                    "ticket so our team can assist you."
                )
                suggested_actions = [
                    AssistantActionCard(
                        type="RAISE_TICKET",
                        label="Raise Support Ticket",
                        endpoint="/api/v1/assistant/escalate",
                    )
                ]
        # 4. Car finder intent (explicit or multi-turn slot refinement)
        elif payload.action_code == "FIND_CAR" or (
            payload.action_code != "OTHER"
            and (
                any(
                    kw in lowered
                    for kw in (
                        "find a car",
                        "find me a car",
                        "find car",
                        "available car",
                        "recommend a car",
                        "seater",
                        "suv",
                        "sedan",
                    )
                )
                or (
                    last_assistant_msg is not None
                    and last_assistant_msg.action_code == "FIND_CAR"
                    and any(item is not None for item in current_car_filters)
                )
            )
        ):
            intent = "FIND_CAR"
            reply, recommended_vehicles, suggested_actions = await self._handle_car_finder(
                message=payload.message,
                prior_car_queries=prior_car_queries,
                known_cities=known_cities,
            )
        # 5. Free-text FAQ + Static Content search (including "OTHER" smart deflection)
        else:
            is_other_click = payload.action_code == "OTHER"
            if is_other_click and len(tokens) <= 1 and lowered in {"other", "other issue", "help"}:
                intent = "OTHER_PROMPT"
                was_answered = False
                suggested_category = TicketCategory.GENERAL
                suggested_priority = TicketPriority.MEDIUM
                reply = (
                    "Please describe your issue in a few words (and optionally select a booking). "
                    "I will check for quick answers or raise a support ticket for you right away."
                )
                suggested_actions = [
                    AssistantActionCard(
                        type="RAISE_TICKET",
                        label="Raise Support Ticket",
                        endpoint="/api/v1/assistant/escalate",
                    )
                ]
            else:
                matched_faq_models, matched_pages = self._score_faqs_and_policies(
                    query=payload.message,
                    tokens=tokens,
                    faqs=faqs,
                    pages=pages,
                )
                if matched_faq_models or matched_pages:
                    intent = (
                        "POLICY_LOOKUP"
                        if matched_pages and not matched_faq_models
                        else "FAQ_LOOKUP"
                    )
                    parts: list[str] = []
                    for faq in matched_faq_models:
                        grounded_facts.append(
                            f"FAQ ({faq.category}): {faq.question} -> {faq.answer}"
                        )
                        parts.append(f"• {faq.question}\n  {faq.answer}")
                    for page in matched_pages:
                        excerpt = page.summary or page.content[:240]
                        grounded_facts.append(f"Policy ({page.title}): {page.content[:800]}")
                        parts.append(f"• {page.title}: {excerpt}")
                        suggested_actions.append(
                            AssistantActionCard(
                                type="VIEW_STATIC_CONTENT",
                                label=f"Read {page.title}",
                                endpoint=f"/api/v1/static-content/{page.slug}",
                            )
                        )
                    fallback_reply = "\n\n".join(parts)
                    if is_other_click:
                        suggested_category, suggested_priority = classify_ticket_issue(
                            payload.message
                        )
                        fallback_reply += (
                            "\n\nIf this didn't resolve your issue, click 'Raise Support Ticket'."
                        )
                        suggested_actions.append(
                            AssistantActionCard(
                                type="RAISE_TICKET",
                                label="Still Need Help? Raise Ticket",
                                endpoint="/api/v1/assistant/escalate",
                            )
                        )
                    reply = await polish_assistant_reply(
                        user_query=payload.message,
                        grounded_facts=grounded_facts,
                        fallback_reply=fallback_reply,
                    )
                else:
                    intent = "OTHER_UNRESOLVED"
                    was_answered = False
                    suggested_category, suggested_priority = classify_ticket_issue(payload.message)
                    reply = (
                        "I couldn't find an exact answer for that in our FAQs or policies. "
                        "Would you like me to raise a support ticket so our team can help?"
                    )
                    suggested_actions = [
                        AssistantActionCard(
                            type="RAISE_TICKET",
                            label="Raise Support Ticket",
                            endpoint="/api/v1/assistant/escalate",
                            payload={
                                "suggested_category": suggested_category.value,
                                "suggested_priority": suggested_priority.value,
                            },
                        )
                    ]

        user_msg.was_answered = was_answered
        user_msg.matched_faq_ids = [str(faq.id) for faq in matched_faq_models]

        assistant_msg = AssistantMessage(
            id=uuid4(),
            session_id=chat_session.id,
            sender=AssistantSender.ASSISTANT,
            action_code=intent,
            message=reply,
            was_answered=was_answered,
            matched_faq_ids=[str(faq.id) for faq in matched_faq_models],
        )
        self.session.add(assistant_msg)
        await self.session.commit()

        return AssistantChatResponse(
            session_id=chat_session.id,
            reply=reply,
            intent=intent,
            was_answered=was_answered,
            can_escalate=can_escalate,
            suggested_category=suggested_category,
            suggested_priority=suggested_priority,
            matched_faqs=[
                AssistantFaqMatch(
                    id=faq.id,
                    category=faq.category,
                    question=faq.question,
                    answer=faq.answer,
                )
                for faq in matched_faq_models
            ],
            recommended_vehicles=recommended_vehicles,
            suggested_actions=suggested_actions,
            follow_up_options=self._default_follow_ups(categories),
        )

    async def escalate_to_ticket(
        self,
        *,
        principal: AuthenticatedPrincipal | None,
        payload: AssistantEscalateRequest,
    ) -> AssistantEscalateResponse:
        if principal is None and (not payload.guest_name or not payload.guest_email):
            raise InvalidRequestException(
                "Sign in or supply both guest_name and guest_email to raise a support ticket"
            )

        inferred_category, inferred_priority = classify_ticket_issue(payload.question)
        category = payload.category or inferred_category
        priority = payload.priority or inferred_priority
        subject = payload.subject or _build_ticket_subject(payload.question)

        chat_session: AssistantSession | None = None
        recent_user_msgs: list[AssistantMessage] = []
        if payload.session_id is not None:
            chat_session = await self.repo.get_session(payload.session_id)
            if chat_session is None:
                raise ResourceNotFoundException("Assistant session not found")
            if chat_session.user_id is not None:
                if principal is None or (
                    chat_session.user_id != principal.user_id and not can_manage_support(principal)
                ):
                    raise AuthorizationException("You do not have access to this assistant session")
            elif principal is not None:
                chat_session.user_id = principal.user_id

            existing_session_ticket = await self.repo.get_open_escalated_ticket_for_session(
                chat_session.id
            )
            if existing_session_ticket is not None:
                raise ConflictException(
                    f"An open support ticket ({existing_session_ticket.ticket_number}) "
                    "already exists for this chat session"
                )
            recent_user_msgs = await self.repo.get_recent_user_messages(chat_session.id, limit=5)

        duplicate_ticket = await self.repo.find_recent_open_ticket_by_subject(
            user_id=principal.user_id if principal is not None else None,
            guest_email=payload.guest_email if principal is None else None,
            subject=subject,
            since=datetime.now(UTC) - timedelta(minutes=10),
        )
        if duplicate_ticket is not None:
            raise ConflictException(
                f"A matching open support ticket ({duplicate_ticket.ticket_number}) already exists"
            )

        description = payload.question
        if recent_user_msgs:
            history_lines = "\n".join(f"- {msg.message}" for msg in recent_user_msgs)
            description = f"{payload.question}\n\n[Assistant Chat Context]\n{history_lines}"

        ticket_detail = await SupportTicketManager(self.session).create_ticket(
            principal=principal,
            payload=SupportTicketCreate(
                booking_id=payload.booking_id,
                category=category,
                priority=priority,
                subject=subject,
                description=description[:5000],
            ),
            guest_name=payload.guest_name,
            guest_email=payload.guest_email,
        )

        confirmation_text = (
            f"Support ticket {ticket_detail.ticket_number} created "
            f"(category: {ticket_detail.category.value}, priority: {ticket_detail.priority.value})."
        )
        if chat_session is not None:
            for msg in recent_user_msgs:
                if not msg.was_answered and msg.escalated_ticket_id is None:
                    msg.escalated_ticket_id = ticket_detail.id
            self.session.add(
                AssistantMessage(
                    id=uuid4(),
                    session_id=chat_session.id,
                    sender=AssistantSender.ASSISTANT,
                    action_code="ESCALATED_TICKET",
                    message=confirmation_text,
                    was_answered=True,
                    escalated_ticket_id=ticket_detail.id,
                )
            )
            await self.session.commit()

        return AssistantEscalateResponse(
            ticket_id=ticket_detail.id,
            ticket_number=ticket_detail.ticket_number,
            category=ticket_detail.category,
            priority=ticket_detail.priority,
            status=ticket_detail.status,
            subject=ticket_detail.subject,
            message=confirmation_text,
        )

    async def get_session_messages(
        self,
        *,
        session_id: UUID,
        principal: AuthenticatedPrincipal,
    ) -> list[AssistantMessageRecord]:
        chat_session = await self.repo.get_session(session_id)
        if chat_session is None:
            raise ResourceNotFoundException("Assistant session not found")
        if chat_session.user_id != principal.user_id and not can_manage_support(principal):
            raise AuthorizationException("You do not have access to this assistant session")
        rows = await self.repo.list_session_messages(session_id)
        return [AssistantMessageRecord.model_validate(row) for row in rows]

    async def get_insights(
        self,
        *,
        principal: AuthenticatedPrincipal,
        limit: int = 50,
        offset: int = 0,
    ) -> AssistantInsightsResponse:
        if not (can_manage_support(principal) or can_manage_content(principal)):
            raise AuthorizationException(
                "Missing required permission: support:manage or content:manage"
            )
        items, unresolved_total, escalated_total = await self.repo.list_unresolved_queries(
            offset=offset,
            limit=limit,
        )
        return AssistantInsightsResponse(
            unresolved_total=unresolved_total,
            escalated_total=escalated_total,
            items=[AssistantUnresolvedQueryItem.model_validate(item) for item in items],
        )
