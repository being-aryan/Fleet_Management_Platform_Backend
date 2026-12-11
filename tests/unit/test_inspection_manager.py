from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.managers.inspection_manager import InspectionManager


class StatefulAsyncSession:
    def __init__(self, inspection: SimpleNamespace) -> None:
        self.inspection = inspection
        self.in_transaction = False
        self.added: list[object] = []

    def begin(self) -> "StatefulTransaction":
        return StatefulTransaction(self)

    async def scalar(self, *_args: object, **_kwargs: object) -> object:
        # Simulate SQLAlchemy autobegin when scalar() runs outside an explicit begin()
        if not self.in_transaction:
            self.in_transaction = True
        return self.inspection

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        return None


class StatefulTransaction:
    def __init__(self, session: StatefulAsyncSession) -> None:
        self.session = session

    async def __aenter__(self) -> None:
        if self.session.in_transaction:
            raise RuntimeError("A transaction is already begun on this Session.")
        self.session.in_transaction = True

    async def __aexit__(self, *args: object) -> bool:
        self.session.in_transaction = False
        return False


@pytest.mark.asyncio
async def test_get_followed_by_add_photo_does_not_leak_open_transaction() -> None:
    inspection_id = uuid4()
    booking_id = uuid4()
    inspection = SimpleNamespace(id=inspection_id, booking_id=booking_id, photos=[])
    session = StatefulAsyncSession(inspection)
    manager = InspectionManager(session)  # type: ignore[arg-type]

    fetched = await manager.get(
        inspection_id,
        user_id=uuid4(),
        permissions=frozenset({"inspections:manage"}),
    )
    assert fetched.id == inspection_id

    photo = await manager.add_photo(
        inspection_id=inspection_id,
        photo_id=uuid4(),
        user_id=uuid4(),
        permissions=frozenset({"inspections:manage"}),
        storage_key="inspections/test.png",
        image_url="/api/v1/inspections/test/photos/test/content",
        description="Front",
    )
    assert photo.inspection_id == inspection_id
    assert len(session.added) == 1
