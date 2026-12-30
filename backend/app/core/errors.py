"""One error envelope for the whole API: ``{"error": {"code": "...", "message": "..."}}``.

The console translates ``code``; ``message`` is an English fallback for scripts and logs.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("app.errors")


class ApiError(Exception):
    """Invalid request"""

    status = 400
    code = "bad_request"

    def __init__(self, message: str = "", *, code: str | None = None, **extra: str | int):
        self.message = message or (self.__class__.__doc__ or self.code)
        super().__init__(self.message)
        if code:
            self.code = code
        self.extra = extra


class Unauthorized(ApiError):
    """Sign in first"""

    status, code = 401, "unauthorized"


class StepUpRequired(ApiError):
    """Confirm with a code from your authenticator app"""

    status, code = 403, "step_up_required"


class Forbidden(ApiError):
    """Not allowed"""

    status, code = 403, "forbidden"


class NotFound(ApiError):
    """Not found"""

    status, code = 404, "not_found"


class Conflict(ApiError):
    """Conflicts with existing data"""

    status, code = 409, "conflict"


class Invalid(ApiError):
    """Invalid value"""

    status, code = 422, "validation"


class RateLimited(ApiError):
    """Too many attempts, try again later"""

    status, code = 429, "rate_limited"


class Upstream(ApiError):
    """The remote service did not accept the request"""

    status, code = 502, "upstream"


def _body(code: str, message: str, extra: dict[str, str | int] | None = None) -> dict[str, object]:
    return {"error": {"code": code, "message": message, **(extra or {})}}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api(_: Request, exc: ApiError) -> JSONResponse:
        headers = {}
        if isinstance(exc, RateLimited):
            headers["Retry-After"] = str(exc.extra.get("retry_after", 60))
        return JSONResponse(_body(exc.code, exc.message, exc.extra), exc.status, headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Field name and rule only: the rejected input may be a password.
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(p) for p in first.get("loc", ()) if p not in ("body", "query", "path"))
        message = str(first.get("msg", "invalid"))[:200]
        return JSONResponse(_body("validation", message, {"field": field} if field else None), 422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "bad_request"}.get(exc.status_code, "bad_request")
        return JSONResponse(_body(code, str(exc.detail)), exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        rid = getattr(request.state, "request_id", "-")
        log.error("unhandled error rid=%s type=%s", rid, type(exc).__name__, exc_info=exc)
        return JSONResponse(_body("internal", "Internal error", {"request_id": rid}), 500)
