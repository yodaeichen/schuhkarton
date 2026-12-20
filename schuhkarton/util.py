import calendar
import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


class UserError(Exception):
    """Fehler mit verständlicher Meldung für die Oberfläche."""


def number(text: str, label: str = "Zahl", places: int = 2) -> Decimal:
    """Liest deutsche und englische Schreibweise: 1.234,56 · 1234.56 · 1.234"""
    s = re.sub(r"[\s€\u00a0']", "", text or "").replace("−", "-")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    elif re.fullmatch(r"-?[1-9]\d{0,2}(\.\d{3})+", s):
        s = s.replace(".", "")
    if not re.fullmatch(r"[+-]?\d{1,9}(\.\d+)?", s):
        raise UserError(f"{label}: „{text}“ ist keine gültige Zahl.")
    try:
        return Decimal(s).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
    except InvalidOperation:
        raise UserError(f"{label}: „{text}“ ist keine gültige Zahl.") from None


def cents(text: str, label: str = "Betrag") -> int:
    return int(number(text, label) * 100)


def line_total(qty: Decimal, price_cents: int) -> int:
    return int((qty * price_cents).quantize(Decimal(1), ROUND_HALF_UP))


def money(c: int | None, symbol: bool = True) -> str:
    c = c or 0
    s = f"{abs(c) // 100:,}".replace(",", ".") + f",{abs(c) % 100:02d}"
    return ("−" if c < 0 else "") + s + ("\u00a0€" if symbol else "")


def plain(c: int | None) -> str:
    """Betrag für Eingabefelder und CSV: 1234,56"""
    c = c or 0
    return f"{'-' if c < 0 else ''}{abs(c) // 100},{abs(c) % 100:02d}"


def qty(q) -> str:
    q = Decimal(q)
    s = f"{q:f}"
    return (s.rstrip("0").rstrip(".") if "." in s else s).replace(".", ",")


def hours(minutes: int | None) -> str:
    m = minutes or 0
    return f"{m // 60}:{m % 60:02d}"


def minutes(text: str) -> int:
    """1:30 · 1,5 · 90m"""
    t = (text or "").strip().lower()
    if m := re.fullmatch(r"(\d{1,3}):([0-5]\d)", t):
        return int(m[1]) * 60 + int(m[2])
    if m := re.fullmatch(r"(\d{1,4})\s*m(in)?", t):
        return int(m[1])
    val = int((number(t.rstrip("h "), "Dauer", 4) * 60).quantize(Decimal(1), ROUND_HALF_UP))
    if val <= 0:
        raise UserError("Die Dauer muss größer als 0 sein, zum Beispiel 1:30 oder 1,5.")
    return val


def day(text: str, label: str = "Datum", required: bool = False) -> date | None:
    t = (text or "").strip()
    if not t:
        if required:
            raise UserError(f"{label} fehlt.")
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y%m%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            pass
    raise UserError(f"{label}: „{text}“ ist kein gültiges Datum.")


def dmy(d) -> str:
    return d.strftime("%d.%m.%Y") if d else ""


def add_months(d: date, months: int, anchor: int | None = None) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    return date(y, m + 1, min(anchor or d.day, calendar.monthrange(y, m + 1)[1]))


def csv_cell(v) -> str:
    """Schutz vor Formel-Ausführung, wenn die Datei in Excel geöffnet wird."""
    s = "" if v is None else str(v)
    return "'" + s if s and s[0] in "=+@\t\r" or (s[:1] == "-" and not re.fullmatch(r"-[\d.,]+", s)) else s
