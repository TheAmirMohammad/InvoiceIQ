"""Combine model self-reported confidence, OCR quality and validation into a routing decision."""

from .schemas import Invoice
from .validation import Issue

CRITICAL = ("invoice_number", "issue_date", "currency", "total", "supplier_name")


def route(inv: Invoice, issues: list[Issue], field_conf: dict[str, float], ocr_quality: float,
          threshold: float, duplicate: bool) -> dict:
    errors = [i for i in issues if i.severity == "error"]
    warns = [i for i in issues if i.severity == "warn"]
    model_conf = min((field_conf.get(f, 0.0) for f in CRITICAL), default=0.0)
    score = round(max(0.0, min(model_conf, ocr_quality) - 0.1 * len(warns)), 3)
    reasons: list[str] = []
    if duplicate:
        return {"decision": "reject", "score": score, "reasons": ["duplicate_invoice"]}
    if all(getattr(inv, f) is None for f in ("invoice_number", "total", "supplier_name")):
        return {"decision": "reject", "score": score, "reasons": ["not_an_invoice"]}
    reasons += sorted({i.code for i in errors})
    if score < threshold:
        reasons.append(f"low_confidence:{score}<{threshold}")
    decision = "review" if reasons else "approve"
    return {"decision": decision, "score": score, "reasons": reasons}
