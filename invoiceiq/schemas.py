"""Extraction schemas.

ModelInvoice is what the model must return (decimal strings, explicit nulls allowed).
Invoice is the canonical stored form: integer minor units, never floats.
"""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from .money import to_minor


class ModelLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None
    tax_rate: Decimal | None = Field(None, description="percent, e.g. 19")


class ModelInvoice(BaseModel):
    """Every field may be null: the model must not invent values that are not in the document."""

    model_config = ConfigDict(extra="forbid")
    supplier_name: str | None = None
    invoice_number: str | None = None
    issue_date: date | None = None
    due_date: date | None = None
    currency: str | None = Field(None, description="ISO 4217 code")
    line_items: list[ModelLine] = Field(default_factory=list)
    subtotal: Decimal | None = None
    tax_total: Decimal | None = None
    total: Decimal | None = None
    field_confidence: dict[str, float] = Field(
        default_factory=dict, description="self-reported 0..1 per top-level field"
    )


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: int | None = None  # minor units
    amount: int | None = None  # minor units
    tax_rate: Decimal | None = None


class Invoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supplier_name: str | None = None
    invoice_number: str | None = None
    issue_date: date | None = None
    due_date: date | None = None
    currency: str | None = None
    line_items: list[Line] = Field(default_factory=list)
    subtotal: int | None = None  # minor units
    tax_total: int | None = None
    total: int | None = None


def _m(v: Decimal | None, cur: str | None) -> int | None:
    return None if v is None else to_minor(v, cur)


def to_invoice(m: ModelInvoice) -> Invoice:
    cur = m.currency.strip().upper() if m.currency else None
    return Invoice(
        supplier_name=(m.supplier_name or "").strip() or None,
        invoice_number=(m.invoice_number or "").strip() or None,
        issue_date=m.issue_date,
        due_date=m.due_date,
        currency=cur,
        line_items=[
            Line(
                description=li.description,
                quantity=li.quantity,
                unit_price=_m(li.unit_price, cur),
                amount=_m(li.amount, cur),
                tax_rate=li.tax_rate,
            )
            for li in m.line_items
        ],
        subtotal=_m(m.subtotal, cur),
        tax_total=_m(m.tax_total, cur),
        total=_m(m.total, cur),
    )
