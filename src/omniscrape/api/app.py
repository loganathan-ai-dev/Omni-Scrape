"""``create_app``: the monitoring API as an ASGI application.

    from omniscrape.api import create_app
    app = create_app()          # the store named by the OMNISCRAPE_DEFENSE_* variables; OMNISCRAPE_API_TOKEN if set
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from omniscrape._version import __version__
from omniscrape.api.readonly import ReadOnlyDefenseStore, StoreUnavailable
from omniscrape.api.routes import build_router
from omniscrape.api.security import Guard, allowed_hosts, is_loopback, token_digest, token_from_env
from omniscrape.exceptions import ConfigError
from omniscrape.observability.defense import DefenseMonitor, DefenseStore, monitor_from_settings, settings_from_env


@dataclass(frozen=True)
class ApiSettings:
    """``host`` is the address that is listened on; ``allowed_hosts`` are further ``Host`` header names to accept."""

    token: Optional[str] = field(default=None, repr=False)
    host: str = "127.0.0.1"
    allowed_hosts: tuple[str, ...] = ()


def open_monitor(db: Optional[str] = None, store: Optional[str] = None,
                 env: Optional[Mapping[str, str]] = None) -> DefenseMonitor:
    """The monitor to serve. A SQLite database (``db``, or ``OMNISCRAPE_DEFENSE_DB``) is opened read-only; a memory store is
    this process's shared one, so it only holds what this process itself fetched. ``ConfigError`` for bad settings."""
    settings = settings_from_env(env, db=db, store=store, force=True)
    assert settings is not None                  # force=True
    if settings.backend == "sqlite":
        assert settings.path is not None
        return DefenseMonitor(ReadOnlyDefenseStore(settings.path, retention_days=settings.retention_days,
                                                   max_events=settings.max_events))
    monitor = monitor_from_settings(env, store="memory", force=True)
    assert monitor is not None
    return monitor


def create_app(monitor: Optional[DefenseMonitor] = None, settings: Optional[ApiSettings] = None,
               store: Optional[DefenseStore] = None) -> FastAPI:
    """Serve ``monitor``, or a monitor around ``store``, or what the environment names (see ``open_monitor``).

    ``settings`` defaults to loopback with the token of ``OMNISCRAPE_API_TOKEN``. ``ConfigError`` for a non-loopback host
    without a token or a bad allowed host. The application has no docs routes, no CORS headers and only ``GET``."""
    if settings is None:
        settings = ApiSettings(token=token_from_env())
    if not settings.token and not is_loopback(settings.host):
        raise ConfigError("a host other than loopback needs an API token (OMNISCRAPE_API_TOKEN)")
    hosts = allowed_hosts(settings.host, settings.allowed_hosts)
    if monitor is None:
        monitor = DefenseMonitor(store) if store is not None else open_monitor()
    app = FastAPI(title="OmniScrape monitoring", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False)
    digest = token_digest(settings.token) if settings.token else None
    app.add_middleware(Guard, digest=digest, hosts=hosts)           # repr(app.user_middleware) shows these arguments
    app.include_router(build_router(monitor))

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> Any:
        # only the parameter's name and the kind of error: never what was sent
        detail = [{"loc": [str(part) for part in error.get("loc", ())][:2], "type": str(error.get("type", "value_error")),
                   "msg": "invalid value"} for error in list(exc.errors())[:10]]
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(StoreUnavailable)
    async def unavailable(request: Request, exc: StoreUnavailable) -> Any:
        # an empty list would read as "nothing happened"
        return JSONResponse({"detail": "The monitoring database cannot be read"}, status_code=503)

    return app
