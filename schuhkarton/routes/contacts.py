import csv
import io

from fastapi import APIRouter, Request
from sqlalchemy import func, or_, select

from ..models import Article, Contact, Document, Project
from ..services import core
from ..services.bank import _decode
from ..services.einvoice import UNITS
from ..util import UserError, cents
from ..web import DB, CurrentUser, Form, get_or_error, go, render, text, to_int

router = APIRouter()
FIELDS = ("company first_name last_name street zip city country email phone vat_id buyer_ref note").split()
HEADERS = {
    "number": ("kundennummer", "kundennr", "nummer", "kunden-nr."), "company": ("firma", "unternehmen", "name"),
    "first_name": ("vorname",), "last_name": ("nachname",), "street": ("straße", "strasse", "adresse"),
    "zip": ("plz", "postleitzahl"), "city": ("ort", "stadt"), "country": ("land",),
    "email": ("e-mail", "email", "mail"), "phone": ("telefon", "tel", "telefonnummer"),
    "vat_id": ("ust-idnr.", "ust-id", "ustid", "ust-idnr"), "note": ("notiz", "bemerkung", "notizen"),
}


def _number(s) -> str:
    nums = [int(n) for n in s.scalars(select(Contact.number)) if n.isdigit()]
    return str(max(nums, default=1000) + 1)


def _fill(c: Contact, v: dict) -> None:
    for k in FIELDS:
        setattr(c, k, v.get(k, ""))
    c.country = (c.country or "DE").upper()
    if c.country in ("DEUTSCHLAND", "GERMANY", "D"):
        c.country = "DE"
    if len(c.country) != 2 or not c.country.isalpha():
        raise UserError("Land: Bitte das zweistellige Kürzel angeben, zum Beispiel DE, AT oder CH.")
    if not c.name:
        raise UserError("Bitte eine Firma oder einen Namen angeben.")


@router.get("/kontakte")
def index(request: Request, s: DB, user: CurrentUser, q: str = "", archiv: bool = False):
    sel = select(Contact).where(Contact.archived == archiv)
    if q:
        like = f"%{q}%"
        sel = sel.where(or_(*[getattr(Contact, k).ilike(like) for k in
                              ("company", "first_name", "last_name", "city", "email", "number")]))
    rows = sorted(s.scalars(sel), key=lambda c: c.name.lower())
    return render(request, s, "contacts.html", rows=rows, q=q, archiv=archiv)


@router.get("/kontakte/neu")
def new(request: Request, s: DB, user: CurrentUser):
    return render(request, s, "contact.html", c=Contact(kind="kunde", country="DE"), docs=[], projects=[])


@router.get("/kontakte/{id_}")
def show(request: Request, s: DB, user: CurrentUser, id_: int):
    c = get_or_error(s, Contact, id_)
    docs = list(s.scalars(select(Document).where(Document.contact_id == id_).order_by(Document.id.desc())))
    return render(request, s, "contact.html", c=c, docs=docs,
                  projects=list(s.scalars(select(Project).where(Project.contact_id == id_))))


@router.post("/kontakte/import")
def import_csv(s: DB, user: CurrentUser, form: Form):
    raw = _decode(form["file"].file.read(5_000_000)) if hasattr(form.get("file"), "file") else ""
    rows = list(csv.reader(io.StringIO(raw), delimiter=";" if raw.count(";") >= raw.count(",") else ","))
    if len(rows) < 2:
        raise UserError("Die Datei enthält keine Kontakte.")
    low = [h.strip().lower() for h in rows[0]]
    idx = {f: next((low.index(n) for n in names if n in low), None) for f, names in HEADERS.items()}
    if idx["company"] is None and idx["last_name"] is None:
        raise UserError("Es wurde keine Spalte „Firma“, „Name“ oder „Nachname“ gefunden.")
    known, n = {(c.name.lower(), c.zip) for c in s.scalars(select(Contact))}, 0
    for r in rows[1:]:
        v = {f: r[i].strip().lstrip("'") for f, i in idx.items() if i is not None and i < len(r)}
        if not any(v.get(k) for k in ("company", "last_name", "first_name")):
            continue
        c = Contact(number=v.get("number") or _number(s))
        _fill(c, v)
        if (c.name.lower(), c.zip) in known:
            continue
        known.add((c.name.lower(), c.zip))
        s.add(c)
        s.flush()
        n += 1
    core.audit(s, user.name, "importiert", "kontakt", "", anzahl=n)
    return go("/kontakte", f"{n} Kontakte übernommen")


@router.post("/kontakte/{id_}")
def save(s: DB, user: CurrentUser, form: Form, id_: int):
    c = get_or_error(s, Contact, id_) if id_ else Contact(number=_number(s))
    _fill(c, {k: text(form, k) for k in FIELDS})
    c.kind = text(form, "kind") if text(form, "kind") in ("kunde", "lieferant", "beides") else "kunde"
    c.number = text(form, "number", 30) or c.number
    if s.scalar(select(func.count()).select_from(Contact).where(Contact.number == c.number, Contact.id != (c.id or 0))):
        raise UserError("Diese Kundennummer ist schon vergeben.")
    c.payment_days = to_int(text(form, "payment_days"), "Zahlungsziel", 0, 365) if text(form, "payment_days") else None
    s.add(c)
    core.audit(s, user.name, "geändert" if id_ else "angelegt", "kontakt", c.number)
    return go(f"/kontakte/{c.id}", "Kontakt gespeichert")


@router.post("/kontakte/{id_}/archiv")
def archive(s: DB, user: CurrentUser, form: Form, id_: int):
    c = get_or_error(s, Contact, id_)
    c.archived = not c.archived
    core.audit(s, user.name, "archiviert" if c.archived else "wiederhergestellt", "kontakt", c.number)
    return go("/kontakte", "Kontakt archiviert" if c.archived else "Kontakt wieder aktiv")


@router.get("/artikel")
def articles(request: Request, s: DB, user: CurrentUser):
    return render(request, s, "articles.html", units=list(UNITS),
                  rows=list(s.scalars(select(Article).where(~Article.archived).order_by(func.lower(Article.name)))))


@router.post("/artikel/{id_}")
def save_article(s: DB, user: CurrentUser, form: Form, id_: int):
    a = get_or_error(s, Article, id_) if id_ else Article()
    if form.get("archive"):
        a.archived = True
        return go("/artikel", "Leistung entfernt")
    a.name, a.description, a.unit = text(form, "name", 200), text(form, "description"), text(form, "unit", 20)
    a.price_cents = cents(text(form, "price"), "Preis")
    if not a.name:
        raise UserError("Bitte eine Bezeichnung angeben.")
    s.add(a)
    return go("/artikel", "Leistung gespeichert")
