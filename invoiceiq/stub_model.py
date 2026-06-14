"""Deterministic, offline stand-in for an LLM. It is a regex/heuristic parser, NOT a language model.

Returns JSON in the ModelInvoice schema, null for anything it cannot find, and a self-reported
confidence per field (0.95 explicit label, 0.7 positional guess, 0.6 ambiguous date).
`fail_first=n` makes the first n calls return invalid JSON to exercise the repair loop.
"""

import json
import re
from datetime import date

from .money import parse_amount

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7,
    "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "januar": 1, "februar": 2, "märz": 3, "mai": 5, "juni": 6, "juli": 7, "oktober": 10,
    "dezember": 12, "janvier": 1, "février": 2, "mars": 3, "avril": 4, "juin": 6, "juillet": 7,
    "août": 8, "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12, "januari": 1,
    "februari": 2, "maart": 3, "mei": 5, "augustus": 8, "juli_": 7,
}
TITLE_WORDS = re.compile(r"^(invoice|rechnung|facture|factuur|tax invoice|receipt)\b", re.IGNORECASE)
NUM = r"-?[\d][\d.,'  ]*[\d]"

L_NUMBER = r"(?:invoice\s*(?:no|number|#)|rechnungs?\s*(?:nummer|nr)|facture\s*n[°o]|num[ée]ro de facture|factuur\s*(?:nummer|nr))"
L_ISSUE = r"(?:invoice date|date of issue|rechnungsdatum|date de facture|date d'[ée]mission|factuurdatum)"
L_DUE = r"(?:due date|payment due|f[äa]lligkeitsdatum|zahlbar bis|date d'[ée]ch[ée]ance|[ée]ch[ée]ance|vervaldatum)"
L_SUB = r"(?:subtotal|zwischensumme|nettobetrag|sous-total|total ht|subtotaal)"
L_TAX = r"(?:vat|mwst\.?|ust\.?|tva|btw|sales tax|tax)"
L_TOTAL = r"(?:total due|amount due|total ttc|gesamtbetrag|totaal|te betalen|total)"


def _date(s: str) -> tuple[date | None, bool]:
    """Return (date, ambiguous). Numeric d/m/y is assumed day-first (European)."""
    s = s.strip()
    if m := re.match(r"(\d{4})-(\d{2})-(\d{2})$", s):
        return _mk(int(m[1]), int(m[2]), int(m[3])), False
    if m := re.match(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", s):
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        return _mk(y, b, a), a <= 12 and b <= 12 and a != b
    if m := re.match(r"(\d{1,2})\.? ([^\W\d_]+),? (\d{4})$", s):
        mon = MONTHS.get(m[2].lower())
        return (_mk(int(m[3]), mon, int(m[1])) if mon else None), False
    return None, False


def _mk(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _find(text: str, label: str, value: str) -> str | None:
    m = re.search(rf"{label}\s*[:.]?\s*({value})", text, re.IGNORECASE)
    return m[1].strip() if m else None


def _amount_on_label(text: str, label: str, cur: str | None) -> str | None:
    """Last amount on the line that starts with `label` (after indentation)."""
    best = None
    for line in text.splitlines():
        if re.match(rf"\s*{label}\b", line, re.IGNORECASE):
            nums = re.findall(NUM, line.split(":")[-1] if ":" in line else line)
            if nums:
                try:
                    best = str(parse_amount(nums[-1], cur))
                except ValueError:
                    pass
    return best


class StubModel:
    def __init__(self, fail_first: int = 0):
        self.fail_first = fail_first
        self.calls = 0

    def complete(self, text: str, schema: dict, feedback: str | None) -> str:
        self.calls += 1
        if self.calls <= self.fail_first:
            return '{"supplier_name": "oops", '  # truncated JSON
        return json.dumps(self.parse(text))

    def parse(self, text: str) -> dict:
        conf: dict[str, float] = {}
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

        cur = None
        if m := re.search(r"\b(EUR|USD|GBP|CHF|JPY)\b", text):
            cur = m[1]
        elif "€" in text:
            cur = "EUR"
        elif "£" in text:
            cur = "GBP"
        elif "$" in text:
            cur = "USD"
        conf["currency"] = 0.95 if cur else 0.0

        supplier = next((ln for ln in lines if not TITLE_WORDS.match(ln)), None)
        if supplier:
            supplier = re.split(r"\s{3,}", supplier)[0]
        legal = re.search(r"\b(Ltd|LLP|GmbH|AG|SARL|SA|BV|Inc|LLC)\b", supplier or "")
        conf["supplier_name"] = (0.9 if legal else 0.7) if supplier else 0.0

        number = _find(text, L_NUMBER, r"[A-Z0-9][A-Z0-9\-/]*")
        conf["invoice_number"] = 0.95 if number else 0.0

        out_dates = {}
        for key, label in (("issue_date", L_ISSUE), ("due_date", L_DUE)):
            raw = _find(text, label, r"[\w.,/-]+(?: [^\W\d_]+,? \d{4})?")
            d, amb = _date(raw) if raw else (None, False)
            out_dates[key] = d.isoformat() if d else None
            conf[key] = (0.6 if amb else 0.95) if d else 0.0

        subtotal = _amount_on_label(text, L_SUB, cur)
        total = _amount_on_label(text, L_TOTAL, cur)
        tax_vals = []
        for line in text.splitlines():
            if re.match(rf"\s*{L_TAX}\b", line, re.IGNORECASE):
                nums = re.findall(NUM, line)
                if nums:
                    try:
                        tax_vals.append(parse_amount(nums[-1], cur))
                    except ValueError:
                        pass
        tax = str(sum(tax_vals)) if tax_vals else None
        conf.update(subtotal=0.95 if subtotal else 0.0, tax_total=0.95 if tax else 0.0,
                    total=0.95 if total else 0.0)

        items = []
        for ln in lines:
            # description  qty  unit  amount   |   description  amount (2+ spaces between cells)
            cells = re.split(r"\s{2,}", ln)
            if len(cells) >= 2 and re.fullmatch(NUM, cells[-1].replace(cur or "~", "").strip()):
                if re.match(rf"{L_SUB}|{L_TAX}|{L_TOTAL}|{L_DUE}|{L_ISSUE}|{L_NUMBER}", cells[0], re.IGNORECASE):
                    continue
                try:
                    amt = parse_amount(cells[-1], cur)
                    qty = unit = None
                    if len(cells) >= 4 and re.fullmatch(NUM, cells[-3]) and re.fullmatch(NUM, cells[-2]):
                        qty, unit = parse_amount(cells[-3], cur), parse_amount(cells[-2], cur)
                    items.append({"description": cells[0], "quantity": qty and str(qty),
                                  "unit_price": unit and str(unit), "amount": str(amt),
                                  "tax_rate": None})
                except ValueError:
                    continue
        conf["line_items"] = 0.9 if items else 0.0

        return {"supplier_name": supplier, "invoice_number": number, **out_dates,
                "currency": cur, "line_items": items, "subtotal": subtotal, "tax_total": tax,
                "total": total, "field_confidence": conf}
