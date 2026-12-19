from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidRequestException
from app.models.booking_model import BookingStatus
from app.models.fleet_model import VehicleOperationalStatus
from app.repositories.dashboard_repository import DashboardRepository, end_of_day_exclusive
from app.schemas.dashboard_schema import (
    CityDistribution,
    DashboardBookings,
    DashboardOverview,
    DashboardResponse,
    DashboardRevenue,
    DashboardUtilization,
    DashboardVehicles,
    MonthlyBookingValue,
    MostRentedVehiclesPage,
    RevenueCurrencySummary,
)


class DashboardManager:
    def __init__(self, session: AsyncSession) -> None:
        self.repository = DashboardRepository(session)

    async def summary(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        most_rented_page: int = 1,
        most_rented_page_size: int = 10,
    ) -> DashboardResponse:
        resolved_start, resolved_end = self._resolve_date_window(
            start_date, end_date, default_days=30
        )
        overview = await self.overview(window_start=window_start, window_end=window_end)
        bookings = await self.bookings(start_date=resolved_start, end_date=resolved_end)
        vehicles = await self.vehicles()
        most_rented = await self.most_rented(
            page=most_rented_page,
            page_size=most_rented_page_size,
            start_date=start_date,
            end_date=end_date,
        )
        city_distribution = await self.city_distribution(
            start_date=start_date,
            end_date=end_date,
        )
        if window_start is not None and window_end is not None:
            util_start, util_end = window_start, window_end
        else:
            util_start = datetime.combine(resolved_start, time.min, tzinfo=UTC)
            util_end = end_of_day_exclusive(resolved_end)
        utilization = await self.utilization(start_datetime=util_start, end_datetime=util_end)
        revenue = await self.revenue(start_date=resolved_start, end_date=resolved_end)
        return DashboardResponse(
            overview=overview,
            bookings=bookings,
            vehicles=vehicles,
            most_rented=most_rented,
            city_distribution=city_distribution,
            utilization=utilization,
            revenue=revenue,
        )

    async def overview(
        self, *, window_start: datetime | None, window_end: datetime | None
    ) -> DashboardOverview:
        start, end = self._resolve_datetime_window(window_start, window_end)
        data = await self.repository.overview(window_start=start, window_end=end)
        return DashboardOverview(**data)

    async def bookings(
        self, *, start_date: date | None, end_date: date | None
    ) -> DashboardBookings:
        start, end = self._resolve_date_window(start_date, end_date, default_days=30)
        counts = await self.repository.booking_status_breakdown()
        by_status = {item["status"]: item["count"] for item in counts}
        trends = await self.repository.booking_trend(
            start_date=start,
            end_date=end,
            end_datetime=end_of_day_exclusive(end),
        )
        return DashboardBookings(
            status_breakdown=[
                {"status": status.value, "count": by_status.get(status.value, 0)}
                for status in BookingStatus
            ],
            trend=trends,
            start_date=start,
            end_date=end,
        )

    async def vehicles(self) -> DashboardVehicles:
        data = await self.repository.vehicles()
        counts = {item["status"]: item["count"] for item in data["status_breakdown"]}
        data["status_breakdown"] = [
            {"status": status.value, "count": counts.get(status.value, 0)}
            for status in VehicleOperationalStatus
        ]
        return DashboardVehicles(**data)

    async def most_rented(
        self,
        *,
        page: int,
        page_size: int,
        start_date: date | None,
        end_date: date | None,
    ) -> MostRentedVehiclesPage:
        if (start_date is None) != (end_date is None):
            raise InvalidRequestException("start_date and end_date must be supplied together")
        if start_date is not None and end_date is not None and end_date < start_date:
            raise InvalidRequestException("end_date must be on or after start_date")
        rows, total = await self.repository.most_rented(
            page=page,
            page_size=page_size,
            start_date=start_date,
            end_date=end_date,
        )
        return MostRentedVehiclesPage(items=rows, total=total, page=page, page_size=page_size)

    async def revenue(self, *, start_date: date | None, end_date: date | None) -> DashboardRevenue:
        start, end = self._resolve_date_window(start_date, end_date, default_days=30)
        summaries, monthly, expenses = await self.repository.revenue(
            start_date=start,
            end_date=end,
        )
        return DashboardRevenue(
            start_date=start,
            end_date=end,
            calculation_basis="paid_booking_value_before_refunds",
            currency_summaries=[RevenueCurrencySummary(**item) for item in summaries],
            monthly_values=[
                MonthlyBookingValue(
                    month=item["month"].date(),
                    currency=item["currency"],
                    paid_booking_value_before_refunds=item["paid_booking_value_before_refunds"],
                )
                for item in monthly
            ],
            maintenance_expenses_inr=expenses.quantize(Decimal("0.01")),
        )

    async def city_distribution(
        self, *, start_date: date | None, end_date: date | None
    ) -> list[CityDistribution]:
        if (start_date is None) != (end_date is None):
            raise InvalidRequestException("start_date and end_date must be supplied together")
        if start_date is not None and end_date is not None and end_date < start_date:
            raise InvalidRequestException("end_date must be on or after start_date")
        rows = await self.repository.city_distribution(
            start_date=start_date,
            end_date=end_date,
        )
        return [CityDistribution(**row) for row in rows]

    async def utilization(
        self, *, start_datetime: datetime, end_datetime: datetime
    ) -> DashboardUtilization:
        start, end = self._resolve_datetime_window(start_datetime, end_datetime)
        rows = await self.repository.utilization(start_datetime=start, end_datetime=end)
        return DashboardUtilization(
            start_datetime=start,
            end_datetime=end,
            items=rows,
        )

    @staticmethod
    def _resolve_datetime_window(
        start: datetime | None, end: datetime | None
    ) -> tuple[datetime, datetime]:
        if (start is None) != (end is None):
            raise InvalidRequestException(
                "start_datetime and end_datetime must be supplied together"
            )
        if start is None or end is None:
            now = datetime.now(UTC)
            start = now
            end = now + timedelta(microseconds=1)
        if start.tzinfo is None or end.tzinfo is None:
            raise InvalidRequestException("Date-time values must include a timezone")
        start = start.astimezone(UTC)
        end = end.astimezone(UTC)
        if end <= start:
            raise InvalidRequestException("end_datetime must be after start_datetime")
        return start, end

    @staticmethod
    def _resolve_date_window(
        start: date | None, end: date | None, *, default_days: int
    ) -> tuple[date, date]:
        if (start is None) != (end is None):
            raise InvalidRequestException("start_date and end_date must be supplied together")
        if start is None or end is None:
            end = datetime.now(UTC).date()
            start = end - timedelta(days=default_days - 1)
        if end < start:
            raise InvalidRequestException("end_date must be on or after start_date")
        if (end - start).days > 366:
            raise InvalidRequestException("Date ranges cannot exceed 367 days")
        return start, end
