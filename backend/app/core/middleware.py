from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app.core.config import get_settings
from app.core.data_access import DataUnavailable
from app.core.rate_limit import limiter
from app.models.errors import ErrorResponse


def add_cors_middleware(app: FastAPI) -> None:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_settings().cors_allowed_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def add_rate_limit_middleware(app: FastAPI) -> None:
    # NOT SlowAPIMiddleware: verified by hand that it silently no-ops on this FastAPI version
    # (0.140+'s app.routes returns lazy `_IncludedRouter` wrappers instead of flat Starlette
    # Route objects, so slowapi's own route lookup - which expects `route.matches()` - never
    # finds a handler and treats every request as exempt). Confirmed with a 70-request burst
    # against an undecorated GET route: all 70 returned 200, zero were limited. Every rate-limited
    # route below is therefore decorated directly with @limiter.limit(...) - see chat.py,
    # quiz.py, dashboard.py, legal.py - which does NOT depend on this middleware at
    # all (the decorator's own wrapper calls the limiter check directly). app.state.limiter is
    # still set here since it's what those decorators' underlying Limiter instance is attached
    # to for FastAPI app introspection.
    app.state.limiter = limiter


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RateLimitExceeded)
    async def rate_limit_exceeded_handler(_: Request, exc: RateLimitExceeded) -> JSONResponse:
        payload = ErrorResponse(
            error={"code": "rate_limit_exceeded", "message": f"Too many requests - limit is {exc.detail}."}
        )
        return JSONResponse(status_code=status.HTTP_429_TOO_MANY_REQUESTS, content=payload.model_dump())

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
        payload = ErrorResponse(error={"code": "http_error", "message": str(exc.detail)})
        return JSONResponse(status_code=exc.status_code, content=payload.model_dump())

    # Registered as its OWN handler, not left to the catch-all Exception handler below, because of
    # where Starlette runs each one. Handlers for specific exception classes run in
    # ExceptionMiddleware, which sits INSIDE CORSMiddleware, so their responses get CORS headers
    # like any other. The Exception/500 handler runs in ServerErrorMiddleware, OUTSIDE
    # CORSMiddleware, so its responses carry no Access-Control-Allow-Origin - and a browser then
    # reports a CORS failure instead of the error, hiding the status code from the frontend
    # entirely. A data outage has to reach the page as "could not load, try again", not as an
    # opaque network error.
    @app.exception_handler(DataUnavailable)
    async def data_unavailable_handler(_: Request, exc: DataUnavailable) -> JSONResponse:
        if exc.transient:
            payload = ErrorResponse(error={
                "code": "data_unavailable",
                "message": "Data is temporarily unavailable - please try again.",
            })
            return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=payload.model_dump())
        payload = ErrorResponse(error={"code": "data_read_failed", "message": "Data could not be read."})
        return JSONResponse(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, content=payload.model_dump())

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        payload = ErrorResponse(error={"code": "validation_error", "message": "Request validation failed"})
        return JSONResponse(status_code=422, content=payload.model_dump())

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
        from app.core.logging import get_logger, log_exception_without_message

        log_exception_without_message(get_logger(__name__), "Unhandled server error")
        payload = ErrorResponse(error={"code": "internal_server_error", "message": "Internal server error"})
        return JSONResponse(status_code=500, content=payload.model_dump())
