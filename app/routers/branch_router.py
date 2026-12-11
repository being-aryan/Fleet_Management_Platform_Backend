from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import require_permission
from app.database.session import get_db
from app.managers.branch_manager import BranchManager
from app.schemas.branch_schema import BranchCreate, BranchResponse, BranchUpdate

router = APIRouter(prefix="/branches", tags=["branches"])
DatabaseSession = Annotated[AsyncSession, Depends(get_db)]


@router.get("", response_model=list[BranchResponse])
async def list_branches(
    session: DatabaseSession,
    search: Annotated[str | None, Query(max_length=120)] = None,
) -> list[BranchResponse]:
    branches = await BranchManager(session).list_active(search=search)
    return [BranchResponse.model_validate(branch) for branch in branches]


@router.get("/{branch_id}", response_model=BranchResponse)
async def get_branch(branch_id: UUID, session: DatabaseSession) -> BranchResponse:
    branch = await BranchManager(session).get_active(branch_id)
    return BranchResponse.model_validate(branch)


@router.post(
    "",
    response_model=BranchResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("branches:manage"))],
)
async def create_branch(data: BranchCreate, session: DatabaseSession) -> BranchResponse:
    branch = await BranchManager(session).create(data)
    return BranchResponse.model_validate(branch)


@router.patch(
    "/{branch_id}",
    response_model=BranchResponse,
    dependencies=[Depends(require_permission("branches:manage"))],
)
async def update_branch(
    branch_id: UUID, data: BranchUpdate, session: DatabaseSession
) -> BranchResponse:
    branch = await BranchManager(session).update(branch_id, data)
    return BranchResponse.model_validate(branch)


@router.delete(
    "/{branch_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission("branches:manage"))],
)
async def delete_branch(branch_id: UUID, session: DatabaseSession) -> Response:
    await BranchManager(session).deactivate(branch_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
