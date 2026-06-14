"""Deterministic business-rule checks. Every extracted total is re-added by code."""

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from .money import ISO_CURRENCIES
from .schemas import Invoice

REQUIRED = ("supplier_name", "invoice_number", "issue_date", "currency", "total")


@dataclass
class Issue:
    code: str
    severity: str  # error | warn
    field: str | None
    message: str

    def dict(self) -> dict:
        return asdict(self)


def validate(inv: Invoice, today: date | None = None) -> list[Issue]:
    today = today or date.today()
    out: list[Issue] = []

    def err(code: str, field: str | None, msg: str) -> None:
        out.append(Issue(code, "error", field, msg))

    def warn(code: str, field: str | None, msg: str) -> None:
        out.append(Issue(code, "warn", field, msg))

    for f in REQUIRED:
        if getattr(inv, f) is None:
            err("missing_required", f, f"{f} is missing")
    if inv.currency is not None and inv.currency not in ISO_CURRENCIES:
        err("currency_invalid", "currency", f"unknown currency {inv.currency!r}")
    if inv.issue_date and inv.issue_date > today + timedelta(days=1):
        err("issue_date_future", "issue_date", "issue date is in the future")
    if inv.issue_date and inv.issue_date < today - timedelta(days=3650):
        warn("issue_date_old", "issue_date", "issue date is more than 10 years old")
    if inv.issue_date and inv.due_date and inv.due_date < inv.issue_date:
        err("due_before_issue", "due_date", "due date precedes issue date")

    amounts = [li.amount for li in inv.line_items if li.amount is not None]
    if inv.subtotal is not None and amounts and sum(amounts) != inv.subtotal:
        err("subtotal_mismatch", "subtotal",
            f"line items sum to {sum(amounts)}, subtotal is {inv.subtotal} (minor units)")
    if inv.subtotal is not None and inv.tax_total is not None and inv.total is not None:
        if inv.subtotal + inv.tax_total != inv.total:
            err("total_mismatch", "total",
                f"subtotal+tax={inv.subtotal + inv.tax_total}, total is {inv.total}")
    elif (inv.total is not None and inv.subtotal is None and inv.tax_total is None and amounts
          and sum(amounts) != inv.total):
        warn("total_unverified", "total", "no tax lines; total differs from line sum")
    if inv.total is not None and inv.total < 0:
        warn("negative_total", "total", "negative total (credit note?)")

    for i, li in enumerate(inv.line_items):
        if li.quantity is not None and li.unit_price is not None and li.amount is not None:
            exp = (li.quantity * li.unit_price).quantize(Decimal(1), rounding=ROUND_HALF_UP)
            if abs(int(exp) - li.amount) > 1:
                warn("line_math", f"line_items[{i}]", "quantity x unit price != amount")
        if li.tax_rate is not None and not (0 <= li.tax_rate <= 30):
            err("tax_rate_implausible", f"line_items[{i}]", f"tax rate {li.tax_rate}%")
    if inv.subtotal and inv.tax_total is not None and inv.subtotal > 0:
        rate = Decimal(inv.tax_total) * 100 / Decimal(inv.subtotal)
        if not (0 <= rate <= 30):
            err("tax_rate_implausible", "tax_total", f"implied tax rate {rate:.1f}%")
    return out
