import logging
import sys
from collections.abc import Mapping
from typing import Any, cast

import structlog

_sensitive_markers = (
    "password",
    "token",
    "secret",
    "otp",
    "authorization",
    "email",
    "phone",
    "ip_address",
    "user_id",
    "actor_user_id",
    "first_name",
    "last_name",
    "customer_name",
    "address",
    "license_number",
    "access_key",
)


def redact_sensitive_fields(
    logger: Any, method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    del logger, method_name

    def redact(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {
                key: "[REDACTED]"
                if any(marker in str(key).casefold() for marker in _sensitive_markers)
                else redact(item)
                for key, item in value.items()
            }
        if isinstance(value, list | tuple):
            return [redact(item) for item in value]
        return value

    return cast(dict[str, Any], redact(event_dict))


def configure_logging(environment: str) -> None:
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        redact_sensitive_fields,
    ]
    renderer: Any = (
        structlog.processors.JSONRenderer()
        if environment == "production"
        else structlog.dev.ConsoleRenderer()
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        processor=renderer,
        foreign_pre_chain=shared_processors,
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    root_logger = logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(logging.INFO)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    structlog.configure(
        processors=[*shared_processors, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
