"""Structured JSON logging with correlation ID propagation and secret redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="-")

_REDACT_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]+"),
    re.compile(r"(?i)((?:api[_-]?key|password|secret|token)\s*[:=]\s*['\"]?)([^\s'\",&]+)"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"),
)


def set_correlation_id(value: str) -> None:
    correlation_id_var.set((value or "-").strip() or "-")


def get_correlation_id() -> str:
    return correlation_id_var.get()


def redact_secrets(text: str) -> str:
    masked = text
    masked = _REDACT_PATTERNS[0].sub(r"\1[REDACTED]", masked)
    masked = _REDACT_PATTERNS[1].sub(r"\1[REDACTED]", masked)
    masked = _REDACT_PATTERNS[2].sub("[REDACTED_KEY]", masked)
    return masked


class JsonLogFormatter(logging.Formatter):
    """Formats log records as single-line JSON safe for log aggregators."""

    def __init__(self, service_name: str) -> None:
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "service": self.service_name,
            "logger": record.name,
            "correlation_id": get_correlation_id(),
            "message": redact_secrets(record.getMessage()),
        }
        extra_fields = getattr(record, "fields", None)
        if isinstance(extra_fields, dict):
            for key, value in extra_fields.items():
                if key not in payload:
                    payload[key] = value
        if record.exc_info:
            payload["exception"] = redact_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, ensure_ascii=False)


class PlainLogFormatter(logging.Formatter):
    def __init__(self, service_name: str) -> None:
        super().__init__(
            fmt=f"%(asctime)s %(levelname)s [{service_name}] [cid=%(correlation_id)s] %(name)s: %(message)s"
        )

    def format(self, record: logging.LogRecord) -> str:
        record.correlation_id = get_correlation_id()
        return redact_secrets(super().format(record))


def configure_logging(
    service_name: str,
    level: str = "INFO",
    json_output: bool = True,
) -> None:
    """Configure root logger once with JSON or plain structured output."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        JsonLogFormatter(service_name) if json_output else PlainLogFormatter(service_name)
    )
    root.handlers.clear()
    root.addHandler(handler)
    # Prevent duplicate verbose uvicorn access logs with unformatted output.
    logging.getLogger("uvicorn.error").propagate = True
    logging.getLogger("uvicorn.access").propagate = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
