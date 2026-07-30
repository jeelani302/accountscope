"""FastAPI application factory.

Two cross-cutting concerns live here and nowhere else: every request gets an id
that follows it into every log line, and every domain exception becomes a typed
JSON body carrying a message written for the person on the other end.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from accountscope import __version__
from accountscope.api.routes import accounts, health, research
from accountscope.api.schemas import ErrorResponse
from accountscope.config import Settings, get_settings
from accountscope.container import Container
from accountscope.errors import AccountScopeError
from accountscope.logging import (
    configure_logging,
    get_logger,
    get_request_id,
    new_request_id,
    request_context,
)

logger = get_logger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"

DESCRIPTION = """
Evidence-backed account research for e-commerce GTM teams.

Import accounts from a sheet, research one against public web sources, review
every extracted signal, then publish only what a human approved.
"""


def create_app(
    settings: Settings | None = None, container: Container | None = None
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Only build (and therefore only close) a container we own. One injected
        # by the caller has its own lifetime.
        owns_container = getattr(app.state, "container", None) is None
        if owns_container:
            app.state.container = Container(settings)

        logger.info(
            "api_started", extra={"version": __version__, "env": settings.accountscope_env}
        )
        try:
            yield
        finally:
            if owns_container:
                app.state.container.close()

    app = FastAPI(
        title="AccountScope",
        description=DESCRIPTION,
        version=__version__,
        lifespan=lifespan,
    )

    # Attached before startup so callers that drive the app without running the
    # lifespan protocol — tests over ASGITransport, the MCP server — still work.
    if container is not None:
        app.state.container = container

    # The dashboard is a separate origin in the Docker setup.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_logging(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Tag the request, log its outcome, and echo the id back to the caller."""
        request_id = request.headers.get(REQUEST_ID_HEADER) or new_request_id()
        started = time.perf_counter()

        with request_context(request_id):
            response = await call_next(request)
            logger.info(
                "http_request",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                },
            )
            response.headers[REQUEST_ID_HEADER] = request_id
            return response

    @app.exception_handler(AccountScopeError)
    async def domain_error_handler(
        request: Request, exc: AccountScopeError
    ) -> JSONResponse:
        """One place turns domain failures into responses, so every client agrees."""
        logger.warning(
            "domain_error",
            extra={"code": exc.code, "path": request.url.path, "detail": exc.detail[:300]},
        )
        body = ErrorResponse(
            code=exc.code,
            message=exc.user_message,
            detail=exc.detail,
            request_id=get_request_id(),
        )
        return JSONResponse(status_code=exc.status_code, content=body.model_dump())

    app.include_router(health.router)
    app.include_router(accounts.router)
    app.include_router(research.router)

    return app


# Module-level instance so `uvicorn accountscope.api.app:app` works directly.
# Building it is cheap: providers and the database are created in the lifespan.
app = create_app()


def main() -> None:
    """Console-script entry point: ``accountscope-api``."""
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "accountscope.api.app:create_app",
        factory=True,
        host="0.0.0.0",  # containers must bind all interfaces
        port=8000,
        log_config=None,  # our JSON logging owns the output
        reload=settings.accountscope_env == "local",
    )


if __name__ == "__main__":
    main()
