"""Structured JSON logging with request and task correlation ID propagation."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="")

_REDACTION_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"([?&](?:key|api_key|apikey|token|access_token|secret|password|auth)=)"
            r"[^&\s'\"<>]+",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/-]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b"),
        "[REDACTED_JWT]",
    ),
    (
        re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s:@]*:[^@\s/]+@"),
        r"\1[REDACTED]@",
    ),
    (
        re.compile(
            r"((?:x-goog-api-key|x-api-key|authorization|api[_-]?key|"
            r"jwt_secret_key|postgres_password|secret_key|password)"
            r"\s*[:=]\s*['\"]?)([^\s,'\";\}]+)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
)


def sanitize_error_message(message: object, *, max_length: int = 1000) -> str:
    """Redact API keys, bearer tokens, JWTs, and URL credentials from text."""
    text = str(message)
    for pattern, replacement in _REDACTION_RULES:
        text = pattern.sub(replacement, text)
    if max_length > 0 and len(text) > max_length:
        if max_length <= 3:
            return text[:max_length]
        return f"{text[: max_length - 3]}..."
    return text


def _sanitize_log_value(value: Any) -> Any:
    """Recursively redact secrets from structured log context values."""
    if isinstance(value, str):
        return sanitize_error_message(value, max_length=4000)
    if isinstance(value, list):
        return [_sanitize_log_value(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_log_value(item) for item in value]
    if isinstance(value, dict):
        return {k: _sanitize_log_value(v) for k, v in value.items()}
    return value

_RESERVED_LOG_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
    }
)


class StructuredJSONFormatter(logging.Formatter):
    """Formats log records as single-line JSON with correlation IDs."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialize LogRecord fields and safe extra context into JSON."""
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": sanitize_error_message(record.getMessage(), max_length=4000),
        }
        cid = correlation_id_var.get()
        if cid:
            payload["correlation_id"] = cid

        for key, value in record.__dict__.items():
            if key not in _RESERVED_LOG_ATTRS and not key.startswith("_"):
                payload[key] = _sanitize_log_value(value)

        if record.exc_info:
            payload["exception"] = sanitize_error_message(
                self.formatException(record.exc_info),
                max_length=8000,
            )

        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger with StructuredJSONFormatter on stdout."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(StructuredJSONFormatter())

    root_logger = logging.getLogger()
    preserved = [h for h in root_logger.handlers if type(h).__module__.startswith("_pytest")]
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    for existing_handler in preserved:
        root_logger.addHandler(existing_handler)
    root_logger.setLevel(level.upper())
