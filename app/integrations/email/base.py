from typing import Protocol


class EmailProvider(Protocol):
    async def send_verification_code(
        self, *, recipient: str, code: str, expires_in_minutes: int
    ) -> None: ...

    async def send_email(
        self,
        *,
        recipient: str,
        subject: str,
        text_body: str,
        html_body: str | None = None,
    ) -> str: ...
