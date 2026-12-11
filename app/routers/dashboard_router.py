from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import require_permission
from app.database.session import get_db
from app.managers.dashboard_manager import DashboardManager
from app.schemas.dashboard_schema import DashboardResponse

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]
CanReadDashboard = Depends(require_permission("dashboard:read"))


@router.get("", response_model=DashboardResponse, dependencies=[CanReadDashboard])
async def get_dashboard(
    session: DatabaseSession,
    start_date: date | None = None,
    end_date: date | None = None,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
    most_rented_page: Annotated[int, Query(ge=1)] = 1,
    most_rented_page_size: Annotated[int, Query(ge=1, le=100)] = 10,
) -> DashboardResponse:
    return await DashboardManager(session).summary(
        start_date=start_date,
        end_date=end_date,
        window_start=window_start,
        window_end=window_end,
        most_rented_page=most_rented_page,
        most_rented_page_size=most_rented_page_size,
    )
