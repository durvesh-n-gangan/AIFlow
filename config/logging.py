"""Structured (one JSON object per line) logging to stdout.

journald / Docker capture stdout, so no files are written. Every record
carries the current request id (see config.middleware.RequestIdMiddleware).
"""
import json
import logging
from contextvars import ContextVar

from core.redact import redact

request_id_var: ContextVar[str] = ContextVar("request_id", default="")

_STANDARD = set(vars(logging.LogRecord("x", 0, "x", 0, "", (), None))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        rid = request_id_var.get()
        if rid:
            payload["request_id"] = rid
        for key, value in vars(record).items():  # extra=... fields
            if key not in _STANDARD and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        # mask the values, not the finished line: that could eat an escaping backslash
        masked = {k: v if v is None or isinstance(v, (bool, int, float)) else redact(v) for k, v in payload.items()}
        return json.dumps(masked)
