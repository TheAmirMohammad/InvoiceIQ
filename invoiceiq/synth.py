"""Synthetic invoice generator with ground truth (EN/DE/FR/NL x 4 layout templates)."""

import io
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from .money import exponent

LANGS = {
    "en": {"inv": "Invoice", "no": "Invoice No", "date": "Invoice date", "due": "Due date",
               "sub": "Subtotal", "tax": "VAT", "total": "Total due", "dec": ".", "thou": ","},
    "de": {"inv": "Rechnung", "no": "Rechnungsnummer", "date": "Rechnungsdatum", "due": "Fälligkeitsdatum",
               "sub": "Zwischensumme", "tax": "MwSt", "total": "Gesamtbetrag", "dec": ",", "thou": "."},
    "fr": {"inv": "Facture", "no": "Facture n°", "date": "Date de facture", "due": "Date d'échéance",
               "sub": "Sous-total", "tax": "TVA", "total": "Total TTC", "dec": ",", "thou": " "},
    "nl": {"inv": "Factuur", "no": "Factuurnummer", "date": "Factuurdatum", "due": "Vervaldatum",
               "sub": "Subtotaal", "tax": "BTW", "total": "Totaal", "dec": ",", "thou": "."},
}
TEMPLATES = ("classic", "compact", "us", "footer")
SUPPLIERS = {"en": ["Brightwell Supplies Ltd", "Harbor & Stone LLP"], "de": ["Müller Bürobedarf GmbH", "Schäfer Technik AG"],
             "fr": ["Société Lefèvre SARL", "Atelier Dubois SA"], "nl": ["Van der Berg Groothandel BV", "De Vries Techniek BV"]}
ITEMS = {"en": ["Consulting hours", "Printer paper", "Cable set"], "de": ["Beratungsstunden", "Druckerpapier", "Kabelset"],
         "fr": ["Heures de conseil", "Papier imprimante", "Jeu de câbles"], "nl": ["Adviesuren", "Printerpapier", "Kabelset"]}
CURRENCIES = {"en": ["GBP", "USD", "EUR"], "de": ["EUR", "CHF"], "fr": ["EUR", "CHF"], "nl": ["EUR"]}
MONTHS_LONG = {"en": ["January", "February", "March", "April", "May", "June", "July", "August",
                      "September", "October", "November", "December"]}


@dataclass
class Sample:
    pdf: bytes
    truth: dict
    lang: str
    template: str
    noisy: bool


def fmt(minor: int, cur: str, lang: str) -> str:
    e = exponent(cur)
    q = Decimal(minor).scaleb(-e)
    s = f"{q:,.{e}f}"  # 1,234.56
    L = LANGS[lang]
    return s.replace(",", "\0").replace(".", L["dec"]).replace("\0", L["thou"])


def fmt_date(d: date, lang: str, template: str) -> str:
    if template == "us":
        return d.strftime("%Y-%m-%d")  # unambiguous ISO on the us template's date label
    if lang == "en":
        return f"{d.day} {MONTHS_LONG['en'][d.month - 1]} {d.year}"
    return d.strftime("%d.%m.%Y") if lang == "de" else d.strftime("%d/%m/%Y") if lang == "fr" else d.strftime("%d-%m-%Y")


def make(rng: random.Random, lang: str, template: str, noisy: bool = False) -> Sample:
    L = LANGS[lang]
    cur = rng.choice(CURRENCIES[lang])
    issue = date(2025, 1, 1) + timedelta(days=rng.randrange(0, 600))
    due = None if rng.random() < 0.15 else issue + timedelta(days=rng.choice([14, 30, 45]))
    lines = []
    for desc in rng.sample(ITEMS[lang], rng.randint(1, 3)):
        qty = rng.randint(1, 12)
        unit = rng.randint(250, 25000)
        lines.append((desc, qty, unit, qty * unit))
    sub = sum(x[3] for x in lines)
    rate = rng.choice([7, 19, 20, 21]) if lang != "en" else rng.choice([0, 20])
    tax = int((Decimal(sub) * rate / 100).quantize(Decimal(1)))
    total = sub + tax
    supplier = rng.choice(SUPPLIERS[lang])
    number = f"{rng.choice(['INV', 'RE', 'FA', 'F'])}-{rng.randint(2025, 2026)}-{rng.randint(1, 99999):05d}"
    truth = {"supplier_name": supplier, "invoice_number": number, "issue_date": issue.isoformat(),
             "due_date": due.isoformat() if due else None, "currency": cur,
             "subtotal": sub, "tax_total": tax, "total": total, "n_lines": len(lines)}

    if template == "us":  # this layout prints no subtotal line: truth is null, not invented
        truth["subtotal"] = None
    rows: list[str] = [supplier, f"{L['inv']}"]
    if template == "footer":
        rows = [f"{L['inv']} {number}", supplier]
    if template != "footer":
        rows.append(f"{L['no']}: {number}")
    rows.append(f"{L['date']}: {fmt_date(issue, lang, template)}")
    if due:
        rows.append(f"{L['due']}: {fmt_date(due, lang, template)}")
    rows.append(f"Currency: {cur}")
    rows.append("")
    for desc, qty, unit, amt in lines:
        a, u = fmt(amt, cur, lang), fmt(unit, cur, lang)
        rows.append(f"{desc:<28}  {qty:>3}  {u:>10}  {a:>12}" if template != "compact"
                    else f"{desc}  {a}")
    rows.append("")
    tot_rows = [f"{L['sub']}:  {fmt(sub, cur, lang)}", f"{L['tax']} {rate}%:  {fmt(tax, cur, lang)}",
                f"{L['total']}:  {fmt(total, cur, lang)}"]
    if template == "us":  # US template: no subtotal line, labels differ
        tot_rows = [f"Sales tax:  {fmt(tax, cur, lang)}", f"Amount due:  {fmt(total, cur, lang)}"]
    rows += tot_rows
    buf = io.BytesIO()
    cv = canvas.Canvas(buf, pagesize=A4)
    cv.setFont("Courier", 10)
    y = 800
    for r in rows:
        cv.drawString(50, y, r)
        y -= 14
    cv.save()
    return Sample(buf.getvalue(), truth, lang, template, noisy)


def generate(n: int, seed: int, out: Path | None = None) -> list[Sample]:
    rng = random.Random(seed)
    combos = [(lg, t) for lg in LANGS for t in TEMPLATES]
    samples = [make(rng, *combos[i % len(combos)]) for i in range(n)]
    if out:
        out.mkdir(parents=True, exist_ok=True)
        with (out / "ground_truth.jsonl").open("w") as f:
            for i, s in enumerate(samples):
                (out / f"{i:04d}.pdf").write_bytes(s.pdf)
                f.write(json.dumps({"file": f"{i:04d}.pdf", "lang": s.lang, "template": s.template,
                                    **s.truth}) + "\n")
    return samples
