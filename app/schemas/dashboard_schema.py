from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class DashboardOverview(BaseModel):
    total_vehicles: int
    available_vehicles: int
    currently_rented_vehicles: int
    total_active_customers: int
    total_bookings: int
    cancelled_bookings: int
    pending_payments: int
    customer_booking_conversion_percent: Decimal
    availability_window_start: datetime
    availability_window_end: datetime


class BookingStatusCount(BaseModel):
    status: str
    count: int


class BookingTrendPoint(BaseModel):
    date: date
    bookings: int


class DashboardBookings(BaseModel):
    status_breakdown: list[BookingStatusCount]
    trend: list[BookingTrendPoint]
    start_date: date
    end_date: date


class VehicleStatusCount(BaseModel):
    status: str
    count: int


class VehicleCategoryCount(BaseModel):
    category_id: UUID
    category_name: str
    count: int


class DashboardVehicles(BaseModel):
    total_vehicles: int
    status_breakdown: list[VehicleStatusCount]
    category_breakdown: list[VehicleCategoryCount]


class MostRentedVehicle(BaseModel):
    vehicle_id: UUID
    registration_number: str
    brand: str
    model: str
    booking_count: int
    paid_booking_value_before_refunds: Decimal
    currency: str


class MostRentedVehiclesPage(BaseModel):
    items: list[MostRentedVehicle]
    total: int
    page: int
    page_size: int


class CityDistribution(BaseModel):
    city: str
    vehicle_count: int
    booking_count: int


class DashboardUtilizationItem(BaseModel):
    branch_id: UUID
    branch_name: str
    category_id: UUID
    category_name: str
    vehicle_count: int
    booked_hours: Decimal
    available_fleet_hours: Decimal
    utilization_percent: Decimal


class DashboardUtilization(BaseModel):
    start_datetime: datetime
    end_datetime: datetime
    items: list[DashboardUtilizationItem]


class RevenueCurrencySummary(BaseModel):
    currency: str
    paid_booking_value_before_refunds: Decimal
    average_paid_booking_value: Decimal


class MonthlyBookingValue(BaseModel):
    month: date
    currency: str
    paid_booking_value_before_refunds: Decimal


class DashboardRevenue(BaseModel):
    start_date: date
    end_date: date
    calculation_basis: Literal["paid_booking_value_before_refunds"]
    currency_summaries: list[RevenueCurrencySummary]
    monthly_values: list[MonthlyBookingValue]
    maintenance_expenses_inr: Decimal


class DashboardResponse(BaseModel):
    overview: DashboardOverview
    bookings: DashboardBookings
    vehicles: DashboardVehicles
    most_rented: MostRentedVehiclesPage
    city_distribution: list[CityDistribution]
    utilization: DashboardUtilization
    revenue: DashboardRevenue
