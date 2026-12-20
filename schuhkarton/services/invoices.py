"""Angebote und Rechnungen: Entwurf, Festschreiben, Storno, Zahlung, Mahnung, Wiederholung."""
import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..models import Contact, Document, Dunning, Line, Payment, Project, Recurring, TimeEntry
from ..util import UserError, add_months, dmy, hours, line_total, money
from . import einvoice, forms, pdf
from .core import audit, check_open, next_number, settings

LABEL = {"angebot": "Angebot", "rechnung": "Rechnung", "storno": "Stornorechnung"}
DUNNING = {1: "Zahlungserinnerung", 2: "1. Mahnung", 3: "2. Mahnung"}


def seller_data(s: Session) -> dict:
    c = settings(s)
    keys = ("owner street zip city country email phone web tax_number vat_id bank_name iban bic logo accent "
            "ku_hint").split()
    return {"name": c["company"] or c["owner"]} | {k: c[k] for k in keys}


def buyer_data(c: Contact) -> dict:
    return {"name": c.name, "extra": c.person if c.company else "", "street": c.street, "zip": c.zip,
            "city": c.city, "country": c.country, "email": c.email, "vat_id": c.vat_id, "number": c.number}


def set_lines(doc: Document, rows: list[dict]) -> None:
    """rows: name, description, qty (Decimal), unit, price_cents"""
    doc.lines = [Line(pos=i, name=r["name"], description=r["description"], qty=str(r["qty"]), unit=r["unit"],
                      price_cents=r["price_cents"], total_cents=line_total(Decimal(r["qty"]), r["price_cents"]))
                 for i, r in enumerate(rows, 1)]
    doc.total_cents = sum(x.total_cents for x in doc.lines)


def new_form(s: Session, form, contact: Contact, **kw) -> Document:
    """Neues Dokument aus einem eigenen Formular."""
    doc = Document(**({"kind": "formular", "form": form, "contact": contact, "contact_id": contact.id,
                       "doc_date": config.today(), "buyer_ref": contact.buyer_ref} | kw))
    s.add(doc)
    return doc


def rows_of(doc: Document, sign: int = 1) -> list[dict]:
    return [{"name": x.name, "description": x.description, "qty": str(sign * x.quantity), "unit": x.unit,
             "price_cents": x.price_cents} for x in doc.lines]


def new_draft(s: Session, kind: str, contact: Contact, **kw) -> Document:
    c, t = settings(s), config.today()
    days = int(c["quote_days"]) if kind == "angebot" else (
        contact.payment_days if contact.payment_days is not None else int(c["payment_days"]))
    doc = Document(**({"kind": kind, "contact_id": contact.id, "contact": contact, "doc_date": t,
                       "due_date": t + timedelta(days=days), "intro": c[f"intro_{kind}"],
                       "outro": c[f"outro_{kind}"], "buyer_ref": contact.buyer_ref} | kw))
    s.add(doc)
    return doc


def _store(name: str, year: int, data: bytes) -> tuple[str, str]:
    folder = config.ARCHIVE / str(year)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    return f"archiv/{year}/{name}", hashlib.sha256(data).hexdigest()


def check_ready(s: Session, doc: Document) -> None:
    if doc.kind == "formular":
        if not doc.contact.name:
            raise UserError("Beim Kunden fehlt der Name.")
        return
    c, missing = settings(s), []
    if not (c["company"] or c["owner"]) or not c["street"] or not c["zip"] or not c["city"]:
        missing.append("deine vollständige Anschrift (Einstellungen)")
    if not c["tax_number"] and not c["vat_id"]:
        missing.append("deine Steuernummer oder USt-IdNr. (Einstellungen)")
    k = doc.contact
    if not k.name or not k.street or not k.zip or not k.city:
        missing.append("die vollständige Anschrift des Kunden")
    if not doc.lines:
        missing.append("mindestens eine Position")
    if missing:
        raise UserError("Es fehlt noch: " + "; ".join(missing) + ".")
    if doc.kind == "rechnung":
        if doc.total_cents <= 0:
            raise UserError("Der Rechnungsbetrag muss größer als 0 sein.")
        if any(x.price_cents < 0 for x in doc.lines):
            raise UserError("Für einen Abzug bitte eine negative Menge statt eines negativen Preises verwenden.")
        if not (doc.service_from or doc.service_to):
            raise UserError("Bitte das Leistungsdatum angeben.")
    if doc.service_from and doc.service_to and doc.service_from > doc.service_to:
        raise UserError("Der Leistungszeitraum endet vor seinem Beginn.")


def finalize(s: Session, doc: Document, user: str) -> None:
    """Vergibt die Nummer, friert Anschriften ein, erzeugt das PDF. Danach ist keine Änderung mehr möglich."""
    if doc.finalized_at:
        raise UserError("Das Dokument ist bereits festgeschrieben.")
    check_ready(s, doc)
    check_open(s, doc.doc_date)
    if doc.doc_date > config.today():
        raise UserError("Das Datum des Dokuments liegt in der Zukunft.")
    doc.seller_json = json.dumps(seller_data(s), ensure_ascii=False)
    doc.buyer_json = json.dumps(buyer_data(doc.contact), ensure_ascii=False)
    with s.no_autoflush:
        if doc.kind == "formular":
            doc.number = next_number(s, f"form{doc.form_id}", doc.doc_date.year, doc.form.number_format)
        else:  # Storno läuft im Nummernkreis der Rechnungen
            doc.number = next_number(s, "angebot" if doc.kind == "angebot" else "rechnung", doc.doc_date.year)
        title = f"{doc.label} {doc.number}"
        data = pdf.render(doc, forms.layout(s, doc))
        if doc.is_invoice:
            data = einvoice.embed(data, einvoice.build_xml(doc), title, json.loads(doc.seller_json)["name"])
        doc.file, doc.sha256 = _store(f"{doc.number}.pdf", doc.doc_date.year, data)
        doc.status = "offen"
        doc.finalized_at = config.now()
    s.flush()
    audit(s, user, "festgeschrieben", doc.kind, doc.number, betrag=money(doc.total_cents), sha256=doc.sha256)


def cancel(s: Session, doc: Document, user: str) -> Document:
    if doc.kind != "rechnung" or not doc.finalized_at or doc.status == "storniert":
        raise UserError("Nur eine gültige, festgeschriebene Rechnung lässt sich stornieren.")
    st = Document(kind="storno", contact_id=doc.contact_id, contact=doc.contact, project_id=doc.project_id,
                  ref=doc, doc_date=config.today(), service_from=doc.service_from, service_to=doc.service_to,
                  intro=f"Hiermit storniere ich die Rechnung {doc.number} vom {dmy(doc.doc_date)} vollständig.",
                  buyer_ref=doc.buyer_ref)
    s.add(st)
    set_lines(st, rows_of(doc, -1))
    s.flush()
    finalize(s, st, user)
    doc.status = "storniert"
    for t in s.scalars(select(TimeEntry).where(TimeEntry.document_id == doc.id)):
        t.document_id = None
    audit(s, user, "storniert", "rechnung", doc.number, durch=st.number)
    return st


def pay(s: Session, doc: Document, user: str, day: date, amount: int, method: str = "Überweisung") -> Payment:
    if not doc.finalized_at or not doc.is_invoice or doc.status == "storniert":
        raise UserError("Auf dieses Dokument kann keine Zahlung gebucht werden.")
    if amount == 0 or (amount > 0) != (doc.kind == "rechnung"):
        raise UserError("Auf eine Rechnung gehört ein positiver Betrag, auf ein Storno eine Erstattung (negativ).")
    if day > config.today():
        raise UserError("Das Zahlungsdatum liegt in der Zukunft.")
    check_open(s, day)
    p = Payment(document=doc, day=day, amount_cents=amount, method=method)
    s.add(p)
    audit(s, user, "zahlung", doc.kind, doc.number, datum=dmy(day), betrag=money(amount), art=method)
    return p


def void_payment(s: Session, p: Payment, user: str) -> None:
    from ..models import BankTx
    if p.voided:
        return
    if p.document.status == "storniert":
        raise UserError("Die Rechnung ist storniert. Zahlungen lassen sich nicht mehr zurücknehmen.")
    check_open(s, p.day)
    p.voided = True
    for tx in s.scalars(select(BankTx).where(BankTx.payment_id == p.id)):
        tx.payment_id, tx.status = None, "offen"
    audit(s, user, "zahlung storniert", p.document.kind, p.document.number, betrag=money(p.amount_cents))


def dun(s: Session, doc: Document, user: str, fee: int = 0) -> Dunning:
    if doc.kind != "rechnung" or doc.open_cents <= 0 or not doc.due_date or doc.due_date >= config.today():
        raise UserError("Mahnen geht nur bei überfälligen Rechnungen.")
    if fee < 0:
        raise UserError("Die Mahngebühr darf nicht negativ sein.")
    t = config.today()
    d = Dunning(document=doc, level=min(len(doc.dunnings) + 1, 3), day=t, due_date=t + timedelta(days=7), fee_cents=fee)
    s.add(d)
    s.flush()
    d.file, sha = _store(f"{doc.number}-Mahnung-{len(doc.dunnings)}.pdf", t.year, pdf.render(doc, forms.layout(s, kind="mahnung"), dunning=d))
    audit(s, user, DUNNING[d.level], "rechnung", doc.number, offen=money(doc.open_cents), sha256=sha)
    return d


def invoice_from_quote(s: Session, q: Document, user: str) -> Document:
    if q.kind != "angebot" or not q.finalized_at:
        raise UserError("Bitte das Angebot zuerst festschreiben.")
    inv = new_draft(s, "rechnung", q.contact, title=q.title, project_id=q.project_id, ref=q, buyer_ref=q.buyer_ref,
                    service_from=config.today())
    set_lines(inv, rows_of(q))
    q.status = "angenommen"
    audit(s, user, "in Rechnung übernommen", "angebot", q.number)
    return inv


def invoice_from_times(s: Session, p: Project, entries: list[TimeEntry]) -> Document:
    if not entries:
        raise UserError("Es gibt keine offenen, abrechenbaren Zeiten.")
    if not p.hourly_cents:
        raise UserError("Im Projekt fehlt der Stundensatz.")
    entries = sorted(entries, key=lambda t: (t.day, t.id))
    inv = new_draft(s, "rechnung", p.contact, title=p.name, project_id=p.id,
                    service_from=entries[0].day, service_to=entries[-1].day)
    set_lines(inv, [{"name": t.text.split("\n")[0][:120] or p.name,
                     "description": f"{dmy(t.day)}, {hours(t.minutes)} Std.",
                     "qty": str((Decimal(t.minutes) / 60).quantize(Decimal("0.01"))), "unit": "Std",
                     "price_cents": p.hourly_cents} for t in entries])
    s.flush()
    for t in entries:
        t.document_id = inv.id
    return inv


def make_recurring(s: Session, doc: Document, months: int, first: date, user: str) -> Recurring:
    if months not in (1, 3, 6, 12):
        raise UserError("Dieser Rhythmus wird nicht unterstützt.")
    r = Recurring(contact_id=doc.contact_id, title=doc.title or f"Wie {doc.number or 'Entwurf'}", months=months,
                  next_date=first, anchor_day=first.day,
                  template_json=json.dumps({"intro": doc.intro, "outro": doc.outro, "lines": rows_of(doc)},
                                           ensure_ascii=False))
    s.add(r)
    s.flush()
    audit(s, user, "angelegt", "wiederkehrend", r.id, titel=r.title, monate=months)
    return r


def run_recurring(s: Session) -> int:
    """Legt fällige Rechnungen als Entwurf an. Verschickt wird nie automatisch."""
    made, today = 0, config.today()
    for r in s.scalars(select(Recurring).where(Recurring.active, Recurring.next_date <= today)):
        while r.next_date <= today:
            start, r.next_date = r.next_date, add_months(r.next_date, r.months, r.anchor_day)
            t = json.loads(r.template_json)
            doc = new_draft(s, "rechnung", r.contact, title=r.title, intro=t["intro"], outro=t["outro"],
                            service_from=start, service_to=r.next_date - timedelta(days=1))
            set_lines(doc, t["lines"])
            s.flush()
            audit(s, "Automatik", "Entwurf angelegt", "wiederkehrend", r.id, entwurf=doc.id)
            made += 1
    return made
