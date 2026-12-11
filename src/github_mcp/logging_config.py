"""stderr-only logging with token redaction.

With the stdio transport, stdout IS the JSON-RPC channel. A single stray print() or a
logging handler bound to stdout would corrupt the protocol stream, so everything here
is bound to sys.stderr explicitly.
"""

from __future__ import annotations

import logging
import re
import sys

_SECRET_RE = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|(?i:bearer)\s+[A-Za-z0-9._\-]{10,})"
)


class RedactingFilter(logging.Filter):
    """Replaces anything that looks like a GitHub token or bearer credential."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _SECRET_RE.sub("[REDACTED]", record.getMessage())
        record.args = ()
        return True


def configure_logging(level: str = "INFO") -> None:
    logger = logging.getLogger("github_mcp")
    logger.handlers.clear()

    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    logger.addHandler(handler)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    # httpx logs every request URL at INFO; keep it quiet unless debugging.
    logging.getLogger("httpx").setLevel(logging.WARNING)