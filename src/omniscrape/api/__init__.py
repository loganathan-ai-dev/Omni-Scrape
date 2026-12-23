"""Read-only monitoring API (the ``api`` extra), started by ``omniscrape serve``.

Nothing else imports it. The names below are loaded on first use, so that ``omniscrape.api.security`` (standard library only)
can be imported without FastAPI."""

from typing import TYPE_CHECKING, Any

__all__ = ["ApiSettings", "create_app", "open_monitor"]

if TYPE_CHECKING:
    from omniscrape.api.app import ApiSettings, create_app, open_monitor


def __getattr__(name: str) -> Any:
    if name in __all__:
        from omniscrape.api import app

        return getattr(app, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
