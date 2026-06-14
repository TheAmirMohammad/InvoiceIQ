"""Model adapter + schema-constrained extraction with automatic repair/retry.

The pipeline only sees ModelAdapter.complete(). Backends: a deterministic offline stub
(default, `stub_model.py`) and any OpenAI-compatible chat-completions endpoint.
"""

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

import httpx
from pydantic import ValidationError

from .config import Settings
from .schemas import ModelInvoice

SYSTEM_PROMPT = (
    "Extract invoice fields from the document text into the given JSON schema. "
    "Use null for any field that is not explicitly present in the text; never guess or compute "
    "missing values. Amounts are decimal strings in the document's own currency, dates are "
    "ISO 8601. Add field_confidence (0..1) for each top-level field."
)


class ExtractionFailed(RuntimeError):
    pass


class ModelAdapter(Protocol):
    def complete(self, text: str, schema: dict, feedback: str | None) -> str:
        """Return a JSON string. `feedback` carries the validation error of the previous attempt."""


@dataclass
class Extraction:
    invoice: ModelInvoice
    attempts: int


def parse_model_json(raw: str) -> ModelInvoice:
    # parse_float=Decimal: a JSON number like 1234.56 never passes through a binary float
    return ModelInvoice.model_validate(json.loads(raw, parse_float=Decimal))


def extract_invoice(adapter: ModelAdapter, text: str, max_repairs: int = 2) -> Extraction:
    schema = ModelInvoice.model_json_schema()
    feedback: str | None = None
    for attempt in range(1, max_repairs + 2):
        raw = adapter.complete(text, schema, feedback)
        try:
            return Extraction(parse_model_json(raw), attempt)
        except (ValueError, ValidationError) as e:  # JSONDecodeError is a ValueError
            feedback = f"Your previous output was invalid: {str(e)[:500]}. Return valid JSON only."
    raise ExtractionFailed(f"invalid model output after {max_repairs + 1} attempts: {feedback}")


class OpenAICompatAdapter:
    """Chat-completions with json_schema response_format. Verified only against a mock transport."""

    def __init__(self, s: Settings, transport: httpx.BaseTransport | None = None):
        self.s = s
        self.client = httpx.Client(timeout=60, transport=transport)

    def complete(self, text: str, schema: dict, feedback: str | None) -> str:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text[:20000]},
        ]
        if feedback:
            messages.append({"role": "user", "content": feedback})
        r = self.client.post(
            f"{self.s.llm_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {self.s.llm_api_key or ''}"},
            json={
                "model": self.s.llm_model,
                "temperature": 0,
                "messages": messages,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "invoice", "schema": schema, "strict": False},
                },
            },
        )
        r.raise_for_status()
        return str(r.json()["choices"][0]["message"]["content"])


def make_adapter(s: Settings) -> ModelAdapter:
    if s.model_backend == "openai":
        return OpenAICompatAdapter(s)
    from .stub_model import StubModel

    return StubModel()
