"""EÜR, Kleinunternehmer-Grenzen und Monatsübersicht."""
from collections import defaultdict
from datetime import date

from sqlalchemy import extract, select
from sqlalchemy.orm import Session

from .. import config
from ..models import Expense, Payment
from ..util import cents
from .core import settings

# Schlüssel: (Bezeichnung angelehnt an die Anlage EÜR, abziehbar in %, Hinweis)
CATEGORIES = {
    "ware": ("Waren, Rohstoffe und Hilfsstoffe", 100, ""),
    "fremd": ("Bezogene Fremdleistungen", 100, ""),
    "gwg": ("Geringwertige Wirtschaftsgüter", 100, "Selbstständig nutzbar, bis 800 € netto je Stück"),
    "anlage": ("Anlagegut (Abschreibung über mehrere Jahre)", 100, "Nutzungsdauer angeben"),
    "miete": ("Miete und Pacht für Geschäftsräume", 100, ""),
    "telefon": ("Telekommunikation", 100, "Nur der betriebliche Anteil"),
    "edv": ("EDV, Software und Hosting", 100, ""),
    "arbeitsmittel": ("Arbeitsmittel und Büromaterial", 100, ""),
    "kfz": ("Fahrzeugkosten", 100, ""),
    "reise": ("Übernachtung und Reisenebenkosten", 100, ""),
    "fortbildung": ("Fortbildung", 100, ""),
    "beratung": ("Rechts- und Steuerberatung, Buchführung", 100, ""),
    "versicherung": ("Beiträge, Gebühren und Versicherungen", 100, "Nur betriebliche"),
    "werbung": ("Werbung", 100, ""),
    "bewirtung": ("Bewirtung", 70, "70 % abziehbar, Anlass und Teilnehmer angeben"),
    "geschenke": ("Geschenke", 100, "Bis 50 € je Empfänger und Jahr"),
    "zinsen": ("Zinsen und Kontogebühren", 100, ""),
    "gewst": ("Gewerbesteuer und Bußgelder", 0, "Nicht abziehbar"),
    "sonst": ("Übrige Betriebsausgaben", 100, ""),
}
LIMIT_PRIOR, LIMIT_CURRENT = 25_000_00, 100_000_00


def depreciation(e: Expense, year: int) -> int:
    """Lineare Abschreibung, im ersten Jahr anteilig nach Monaten. Cent-genau bis zum vollen Betrag."""
    if not e.useful_years or not e.doc_date:
        return 0
    n, start = e.useful_years * 12, e.doc_date.year * 12 + e.doc_date.month - 1

    def upto(month: int) -> int:
        return round(e.amount_cents * min(max(month - start, 0), n) / n)
    return upto((year + 1) * 12) - upto(year * 12)


def _payments(s: Session, year: int) -> list[Payment]:
    return list(s.scalars(select(Payment).where(~Payment.voided, extract("year", Payment.day) == year)))


def _in_year(e: Expense, year: int) -> bool:
    return bool(e.paid_date) and (e.tax_year or e.paid_date.year) == year


def euer(s: Session, year: int) -> dict:
    booked = list(s.scalars(select(Expense).where(Expense.status == "gebucht")))
    invoices = sum(p.amount_cents for p in _payments(s, year))
    other = sum(e.amount_cents for e in booked if e.kind == "einnahme" and _in_year(e, year))
    gross, assets = defaultdict(int), []
    for e in booked:
        if e.kind != "ausgabe":
            continue
        if e.category == "anlage":
            if d := depreciation(e, year):
                gross["anlage"] += d
                assets.append((e, d))
        elif _in_year(e, year):
            gross[e.category] += e.amount_cents
    rows = [(k, CATEGORIES[k][0] if k != "anlage" else "Abschreibung auf Anlagegüter", gross[k],
             round(gross[k] * CATEGORIES[k][1] / 100)) for k in CATEGORIES if gross[k]]
    costs = sum(r[3] for r in rows)
    return {"year": year, "invoices": invoices, "other": other, "income": invoices + other, "rows": rows,
            "costs": costs, "profit": invoices + other - costs, "assets": assets,
            "unpaid": [e for e in booked if not e.paid_date and e.category != "anlage"]}


def small_business(s: Session, year: int | None = None) -> dict:
    """Stand zur Kleinunternehmergrenze: vereinnahmte Umsätze, § 19 UStG in der Fassung seit 2025."""
    year, c = year or config.today().year, settings(s)
    current = sum(p.amount_cents for p in _payments(s, year))
    prior = sum(p.amount_cents for p in _payments(s, year - 1))
    if c["prior_revenue"]:
        y, amount = c["prior_revenue"].split("|")
        if int(y) == year - 1:
            prior += cents(amount)
    founding = bool(c["founded"]) and date.fromisoformat(c["founded"]).year == year
    limit = LIMIT_PRIOR if founding else LIMIT_CURRENT
    if not founding and prior > LIMIT_PRIOR:
        level, text = "stopp", (f"Der Umsatz {year - 1} lag über 25.000 €. Die Kleinunternehmerregelung gilt {year} "
                                "nicht mehr. Bitte mit dem Steuerberater klären.")
    elif current > limit:
        level, text = "stopp", "Die Grenze ist überschritten. Ab dem übersteigenden Umsatz fällt Umsatzsteuer an."
    elif current > LIMIT_PRIOR:
        level, text = "warnung", f"Über 25.000 €: Ab {year + 1} gilt die Kleinunternehmerregelung nicht mehr."
    elif current > LIMIT_PRIOR * 0.8:
        level, text = "warnung", "Über 80 % der Grenze, die für das nächste Jahr zählt."
    else:
        level, text = "ok", f"Noch {(LIMIT_PRIOR - current) // 100:,} € bis zur Grenze von 25.000 €.".replace(",", ".")
    return {"year": year, "current": current, "prior": prior, "founding": founding, "level": level, "text": text,
            "percent": min(100, max(0, round(current * 100 / LIMIT_PRIOR)))}


def months(s: Session, year: int) -> list[dict]:
    out = [{"m": m, "in": 0, "out": 0} for m in range(1, 13)]
    for p in _payments(s, year):
        out[p.day.month - 1]["in"] += p.amount_cents
    for e in s.scalars(select(Expense).where(Expense.status == "gebucht", extract("year", Expense.paid_date) == year)):
        out[e.paid_date.month - 1]["in" if e.kind == "einnahme" else "out"] += e.amount_cents
    return out
