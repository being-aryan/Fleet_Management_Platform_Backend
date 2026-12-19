from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = structlog.get_logger(__name__)


class ApplicationException(Exception):
    status_code = 400
    code = "application_error"

    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class ResourceNotFoundException(ApplicationException):
    status_code = 404
    code = "resource_not_found"


class AuthenticationException(ApplicationException):
    status_code = 401
    code = "authentication_error"


class AuthorizationException(ApplicationException):
    status_code = 403
    code = "authorization_error"


class ExternalServiceException(ApplicationException):
    status_code = 503
    code = "external_service_unavailable"


class RateLimitException(ApplicationException):
    status_code = 429
    code = "rate_limit_exceeded"


class ConflictException(ApplicationException):
    status_code = 409
    code = "conflict"


class InvalidRequestException(ApplicationException):
    status_code = 422
    code = "validation_error"


class PayloadTooLargeException(ApplicationException):
    status_code = 413
    code = "payload_too_large"


def _error_response(
    request: Request, status: int, code: str, message: str, details: Any = None
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    body: dict[str, Any] = {
        "error": {"code": code, "message": message, "details": details},
        "request_id": request_id,
    }
    return JSONResponse(status_code=status, content=jsonable_encoder(body))


async def application_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ApplicationException):
        raise TypeError("Unexpected exception handler input")
    return _error_response(request, exc.status_code, exc.code, exc.message, exc.details)


async def validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):
        raise TypeError("Unexpected exception handler input")
    errors = [
        {"loc": list(item["loc"]), "msg": item["msg"], "type": item["type"]}
        for item in exc.errors()
    ]
    return _error_response(request, 422, "validation_error", "Request validation failed", errors)


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):
        raise TypeError("Unexpected exception handler input")
    message = str(exc.detail) if isinstance(exc.detail, str) else "Request failed"
    return _error_response(request, exc.status_code, "http_error", message)


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    logger.exception("unhandled_server_error", request_id=request_id, exc_info=exc)
    return _error_response(request, 500, "internal_error", "Something went wrong")


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApplicationException, application_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
