"""Einstellungen, Nummernkreise, Protokoll, Buchungssperre."""
import hashlib
import json
import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..models import Audit, Counter, Setting
from ..util import UserError, dmy

DEFAULTS = {
    "pl_url": "", "pl_token": "", "pl_tags": "Schuhkarton", "pl_doctype": "Rechnung", "pl_doctype_in": "", "pl_auto": "1", "pl_storage": "", "pl_scope": "1",
    "company": "", "owner": "", "street": "", "zip": "", "city": "", "country": "DE",
    "email": "", "phone": "", "web": "", "tax_number": "", "vat_id": "",
    "bank_name": "", "iban": "", "bic": "", "logo": "", "accent": "#0F5C63",
    "founded": "", "prior_revenue": "", "locked_until": "",
    "payment_days": "14", "quote_days": "30", "hourly": "",
    "fmt_rechnung": "RE-{JJJJ}-{NNNN}", "fmt_angebot": "AN-{JJJJ}-{NNNN}", "fmt_beleg": "B-{JJJJ}-{NNNN}",
    "intro_rechnung": "Vielen Dank für Ihren Auftrag. Ich berechne Ihnen folgende Leistungen:",
    "outro_rechnung": "Bitte überweisen Sie den Betrag unter Angabe der Rechnungsnummer.",
    "intro_angebot": "Vielen Dank für Ihre Anfrage. Gerne biete ich Ihnen an:",
    "outro_angebot": "Ich freue mich auf Ihre Rückmeldung.",
    "ku_hint": "Steuerfreier Umsatz eines Kleinunternehmers gemäß § 19 UStG. Es wird keine Umsatzsteuer berechnet.",
    "mail_rechnung": "Guten Tag,\n\nanbei erhalten Sie die Rechnung {nummer} über {betrag}, zahlbar bis {faellig}.\n\nMit freundlichen Grüßen\n{firma}",
    "mail_angebot": "Guten Tag,\n\nanbei erhalten Sie unser Angebot {nummer}.\n\nMit freundlichen Grüßen\n{firma}",
    "mail_mahnung": "Guten Tag,\n\nzur Rechnung {nummer} konnten wir noch keinen vollständigen Zahlungseingang feststellen. Die Einzelheiten finden Sie im Anhang.\n\nMit freundlichen Grüßen\n{firma}",
    "smtp_host": "", "smtp_port": "587", "smtp_user": "", "smtp_password": "", "smtp_from": "", "smtp_bcc": "",
    "smtp_security": "starttls",
    "sponsor": "",
    "require_2fa": "", "trusted_proxy": "", "letterhead1": "", "letterhead2": "", "look": "", "setup_done": "",
}

def settings(s: Session) -> dict[str, str]:
    return DEFAULTS | {r.key: r.value for r in s.scalars(select(Setting))}


def save_settings(s: Session, values: dict[str, str]) -> None:
    for k, v in values.items():
        if k not in DEFAULTS:
            raise KeyError(k)
        s.merge(Setting(key=k, value=v))
    s.flush()


def format_number(fmt: str, year: int, n: int) -> str:
    out = fmt.replace("{JJJJ}", str(year)).replace("{JJ}", f"{year % 100:02d}")
    return re.sub(r"\{(N+)\}", lambda m: str(n).zfill(len(m[1])), out)


def check_format(fmt: str) -> str:
    fmt = fmt.strip()
    if not re.search(r"\{N+\}", fmt) or not re.search(r"\{JJ(JJ)?\}", fmt):
        raise UserError("Das Nummernformat braucht ein Jahr {JJJJ} und eine laufende Nummer {NNNN}.")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+", re.sub(r"\{(N+|JJJJ|JJ)\}", "0", fmt)):
        raise UserError("Im Nummernformat sind nur Buchstaben, Ziffern, Punkt, Binde- und Unterstrich erlaubt.")
    return fmt


def next_number(s: Session, kind: str, year: int, fmt: str = "") -> str:
    c = s.get(Counter, (kind, year))
    if c is None:
        c = Counter(kind=kind, year=year, last=0)
        s.add(c)
    c.last += 1
    s.flush()
    return format_number(fmt or settings(s)[f"fmt_{kind}"], year, c.last)


def audit(s: Session, user: str, action: str, entity: str, entity_id="", **details) -> None:
    s.flush()
    prev = s.scalar(select(Audit.hash).order_by(Audit.id.desc()).limit(1)) or ""
    row = Audit(ts=config.now(), user=user, action=action, entity=entity, entity_id=str(entity_id),
                details=json.dumps(details, ensure_ascii=False, default=str) if details else "", prev_hash=prev)
    row.hash = audit_hash(row)
    s.add(row)
    s.flush()


def audit_hash(r: Audit) -> str:
    raw = json.dumps([r.prev_hash, r.ts.isoformat(), r.user, r.action, r.entity, r.entity_id, r.details],
                     ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def verify_audit(s: Session) -> int | None:
    """None = Kette in Ordnung, sonst die Nummer des ersten fehlerhaften Eintrags."""
    prev = ""
    for r in s.scalars(select(Audit).order_by(Audit.id)):
        if r.prev_hash != prev or r.hash != audit_hash(r):
            return r.id
        prev = r.hash
    return None


def check_open(s: Session, *days: date | None) -> None:
    """Verhindert Buchungen in einem abgeschlossenen Zeitraum."""
    lock = settings(s)["locked_until"]
    for d in days:
        if lock and d and d <= date.fromisoformat(lock):
            raise UserError(f"Der Zeitraum bis {dmy(date.fromisoformat(lock))} ist abgeschlossen. "
                            f"Eine Buchung zum {dmy(d)} ist nicht mehr möglich.")
