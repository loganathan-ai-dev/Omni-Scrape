"""OmniScrape structured logging.

Logs go to **stderr** so that stdout stays clean for CLI output (``omniscrape get -f json``) and for
the MCP stdio transport, whose JSON-RPC stream would be corrupted by stray log lines.
"""

import json
import logging
import re
import sys
from datetime import UTC, datetime

_USERINFO = re.compile(r"(?<=://)[^/\s?#]*@")


def hide_credentials(text: str) -> str:
    """``text`` with the ``user:password@`` part of every address in it replaced by ``***@``."""
    return _USERINFO.sub("***@", text) if "@" in text else text


class _HideCredentials(logging.Filter):
    """Page addresses may hold a login (``https://user:password@host/``), which must not reach any log handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        hidden = hide_credentials(message)
        if hidden != message:
            record.msg, record.args = hidden, None
        extra = getattr(record, "extra", None)
        if isinstance(extra, dict):
            record.extra = {k: hide_credentials(v) if isinstance(v, str) else v for k, v in extra.items()}
        return True


class JSONFormatter(logging.Formatter):
    """Formats log records as structured JSON."""

    def format(self, record: logging.LogRecord) -> str:
        log_obj = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if hasattr(record, "extra") and isinstance(record.extra, dict):
            log_obj.update(record.extra)
        if record.exc_info:
            log_obj["exception"] = hide_credentials(self.formatException(record.exc_info))
        return json.dumps(log_obj)


def get_logger(name: str = "omniscrape") -> logging.Logger:
    """Get a configured logger."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JSONFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    if not any(isinstance(f, _HideCredentials) for f in logger.filters):
        logger.addFilter(_HideCredentials())
    return logger
