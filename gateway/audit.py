"""Gateway audit log: one JSON line per event, written to stdout.

Never pass passwords, tokens, keys or request bodies to audit().
"""
from datetime import datetime, timezone
import json
import logging
import sys

MAX_FIELD = 64

_logger = logging.getLogger("audit")
_logger.setLevel(logging.INFO)


class _StdoutHandler(logging.StreamHandler):
    """Write to the current sys.stdout, so redirections are honoured."""

    @property
    def stream(self):
        return sys.stdout

    @stream.setter
    def stream(self, _value):
        pass


# Without a handler, Python drops INFO records: nothing would reach the container log.
if not _logger.handlers:
    _handler = _StdoutHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(_handler)


def _short(value) -> str:
    return str(value)[:MAX_FIELD]


def audit(event: str, outcome: str, user: str = "-", **facts) -> None:
    """Record who (user) did what (event), when (UTC) and with which outcome.

    outcome is "success", "denied" or "failure".
    """
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event": _short(event),
        "user": _short(user or "-"),
        "outcome": _short(outcome),
    }
    for key, value in facts.items():
        record.setdefault(key, _short(value))  # facts cannot overwrite the fields above
    # json.dumps escapes newlines and control characters: one event, one line.
    _logger.info(json.dumps(record, ensure_ascii=True, separators=(",", ":")))
