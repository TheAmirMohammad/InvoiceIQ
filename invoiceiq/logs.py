"""Structured JSON logs with PII redaction."""

import logging
import re
from collections.abc import MutableMapping
from typing import Any

import structlog

SENSITIVE_KEYS = {"supplier_name", "invoice_number", "text", "fields", "iban", "email", "secret",
                  "after", "before", "api_key", "payload", "description"}
_PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
    (re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b"), "[iban]"),
]


def redact_value(v: object) -> object:
    if isinstance(v, str):
        for pat, rep in _PATTERNS:
            v = pat.sub(rep, v)
    return v


def redact(_logger: object, _method: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    for k, v in list(event_dict.items()):
        event_dict[k] = "[redacted]" if k in SENSITIVE_KEYS else redact_value(v)
    return event_dict


def configure_logging() -> None:
    structlog.configure(
        processors=[structlog.processors.add_log_level,
                    structlog.processors.TimeStamper(fmt="iso"), redact,
                    structlog.processors.JSONRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
    )


log = structlog.get_logger("invoiceiq")
