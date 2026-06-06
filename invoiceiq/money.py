"""Money is Decimal at the edges and integer minor units everywhere else. Never float."""

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# Currencies with a non-2 exponent (ISO 4217). Everything else is 2.
EXPONENT = {"JPY": 0, "KRW": 0, "HUF": 2, "ISK": 0, "CLP": 0, "BHD": 3, "KWD": 3, "TND": 3}

ISO_CURRENCIES = frozenset(
    ["EUR", "USD", "GBP", "CHF", "JPY", "CAD", "AUD", "NZD", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF", "RON", "BGN", "HRK", "ISK", "TRY", "CNY", "INR", "BRL", "MXN", "ZAR", "SGD", "HKD", "KRW", "AED", "SAR", "ILS", "THB", "MYR", "IDR", "PHP", "RUB", "UAH", "CLP", "COP", "ARS", "BHD", "KWD", "TND"]
)


def exponent(currency: str | None) -> int:
    return EXPONENT.get((currency or "").upper(), 2)


def to_minor(amount: Decimal, currency: str | None) -> int:
    q = Decimal(1).scaleb(-exponent(currency))
    return int(amount.quantize(q, rounding=ROUND_HALF_UP).scaleb(exponent(currency)))


def from_minor(minor: int, currency: str | None) -> Decimal:
    return Decimal(minor).scaleb(-exponent(currency))


def format_minor(minor: int, currency: str | None) -> str:
    e = exponent(currency)
    return f"{from_minor(minor, currency):.{e}f}"


def parse_amount(raw: str, currency: str | None = None) -> Decimal:
    """Parse '1.234,56' / '1,234.56' / '1 234,56' / "1'234.50" / '12.345' into a Decimal."""
    s = re.sub(r"[^\d.,\-]", "", raw.replace(" ", "").replace("\xa0", "").replace(" ", ""))
    neg = s.startswith("-")
    s = s.lstrip("-")
    if not s or not re.search(r"\d", s):
        raise ValueError(f"not an amount: {raw!r}")
    last_dot, last_comma = s.rfind("."), s.rfind(",")
    dec: str | None
    if last_dot >= 0 and last_comma >= 0:
        dec = "." if last_dot > last_comma else ","
    elif last_dot >= 0 or last_comma >= 0:
        sep = "." if last_dot >= 0 else ","
        after = len(s) - s.rfind(sep) - 1
        # repeated separator or exactly 3 trailing digits (for 0/2-exponent currencies) = thousands
        dec = None if (s.count(sep) > 1 or (after == 3 and exponent(currency) != 3)) else sep
    else:
        dec = None
    if dec:
        ip, fp = s.rsplit(dec, 1)
        s = re.sub(r"[.,]", "", ip) + "." + fp
    else:
        s = re.sub(r"[.,]", "", s)
    try:
        d = Decimal(s)
    except InvalidOperation as e:
        raise ValueError(f"not an amount: {raw!r}") from e
    return -d if neg else d
