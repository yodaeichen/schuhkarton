import re
import urllib.parse

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import func, select

from .. import config
from ..models import BankTx, Contact, Expense
from ..services import core, paperless, receipts
from ..services.reports import CATEGORIES
from ..util import UserError, cents, day, dmy, money
from ..web import DB, CurrentUser, Form, get_or_error, go, render, send_file, text, to_int

router = APIRouter()


@router.get("/belege")
def index(request: Request, s: DB, user: CurrentUser, q: str = "", status: str = "", jahr: int = 0):
    sel = select(Expense).order_by(Expense.status != "entwurf", Expense.doc_date.desc(), Expense.id.desc())
    rows = list(s.scalars(sel))
    years = sorted({e.doc_date.year for e in rows if e.doc_date} | {config.today().year}, reverse=True)
    if status == "unbezahlt":
        rows = [e for e in rows if e.status == "gebucht" and not e.paid_date]
    elif status:
        rows = [e for e in rows if e.status == status]
    if jahr:
        rows = [e for e in rows if e.doc_date and e.doc_date.year == jahr]
    if q:
        rows = [e for e in rows if q.lower() in f"{e.number} {e.supplier} {e.invoice_no} {e.description}".lower()]
    return render(request, s, "expenses.html", rows=rows, q=q, status=status, jahr=jahr, years=years,
                  paperless_on=paperless.enabled(core.settings(s)))


@router.get("/belege/paperless")
def search(request: Request, s: DB, user: CurrentUser, q: str = ""):
    """Volltextsuche in Paperless-ngx. Treffer, die zu einem Beleg gehören, führen zum Beleg."""
    cfg = core.settings(s)
    client = paperless.Client(cfg)
    hits = []
    if q.strip():
        s.rollback()
        found = client.search(q.strip()[:200], cfg["pl_storage"] if cfg["pl_scope"] else "")
        ids = [h["id"] for h in found]
        mine = {e.paperless_id: e for e in s.scalars(select(Expense).where(Expense.paperless_id.in_(ids)))} if ids else {}
        for h in found:
            hit = h.get("__search_hit__") or {}
            hits.append({"title": h.get("title") or "Ohne Titel", "created": str(h.get("created") or "")[:10],
                         "snippet": re.sub(r"<[^>]+>", "", hit.get("highlights") or "")[:240],
                         "id": h["id"], "url": client.doc_url(h["id"]), "e": mine.get(h["id"])})
    return render(request, s, "paperless_search.html", q=q, hits=hits)


@router.post("/belege/hochladen")
def upload(s: DB, user: CurrentUser, form: Form):
    files = [f for f in form.getlist("file") if hasattr(f, "file") and f.filename]
    if not files:
        raise UserError("Bitte mindestens eine Datei auswählen.")
    for f in files:
        e = receipts.add(s, user.name, f.filename, f.file.read(config.MAX_UPLOAD + 1))
    if len(files) == 1:
        return go(f"/belege/{e.id}", "E-Rechnung ausgelesen, bitte prüfen" if e.invoice_no else "Beleg hochgeladen")
    return go("/belege?status=entwurf", f"{len(files)} Belege hochgeladen")


SAFE_TYPES = {"application/pdf", "image/png", "image/jpeg", "image/webp", "image/gif"}


def _pl(s):
    cfg = core.settings(s)
    s.rollback()  # keine Sperre halten, während Paperless antwortet
    return paperless.Client(cfg), cfg["pl_storage"] if cfg["pl_scope"] else ""


@router.get("/belege/paperless/{doc}")
def pl_show(request: Request, s: DB, user: CurrentUser, doc: int, q: str = ""):
    client, storage = _pl(s)
    d = client.document(doc, storage)
    e = s.scalar(select(Expense).where(Expense.paperless_id == doc))
    tags = [client.name_of("tags", t) for t in d.get("tags", [])[:12]]
    return render(request, s, "paperless_doc.html", doc=doc, d=d, q=q, e=e, url=client.doc_url(doc), tags=[t for t in tags if t],
                  correspondent=client.name_of("correspondents", d.get("correspondent")),
                  doctype=client.name_of("document_types", d.get("document_type")))


@router.get("/belege/paperless/{doc}/{what}")
def pl_file(s: DB, user: CurrentUser, doc: int, what: str):
    """Vorschau, Vorschaubild oder Original aus Paperless, durch Schuhkarton gereicht. Das Token verlässt den Server nicht."""
    path = {"vorschau": "preview", "bild": "thumb", "original": "download"}.get(what)
    if not path:
        raise UserError("Diese Ansicht gibt es nicht.")
    client, storage = _pl(s)
    d = client.document(doc, storage)
    data, ctype, name = client.raw(f"/api/documents/{doc}/{path}/" + ("?original=true" if what == "original" else ""))
    safe = ctype in SAFE_TYPES
    name = (name or d.get("original_file_name") or f"dokument-{doc}").replace('"', "")
    disp = "inline" if safe and what != "original" else "attachment"
    return Response(data, media_type=ctype if safe else "application/octet-stream", headers={
        "Content-Disposition": f"{disp}; filename*=UTF-8''{urllib.parse.quote(name)}",
        "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; frame-ancestors 'self'",
        **({"Cache-Control": "private, max-age=3600"} if what == "bild" else {})})


@router.get("/belege/{id_}")
def show(request: Request, s: DB, user: CurrentUser, id_: int, tx: int = 0):
    if id_:
        e = get_or_error(s, Expense, id_)
    else:
        e = Expense(kind="ausgabe", status="entwurf", amount_cents=0, supplier="", invoice_no="", description="",
                    category="", file="", doc_date=config.today())
        if tx and (t := s.get(BankTx, tx)):
            e.kind = "einnahme" if t.amount_cents > 0 else "ausgabe"
            e.amount_cents, e.supplier, e.description = abs(t.amount_cents), t.name, t.purpose
            e.doc_date = e.paid_date = t.day
    suppliers = {c.name for c in s.scalars(select(Contact).where(Contact.kind != "kunde", ~Contact.archived))}
    suppliers |= set(s.scalars(select(Expense.supplier).where(Expense.supplier != "")))
    last = dict(s.execute(select(Expense.supplier, Expense.category).where(Expense.category != "").order_by(Expense.id)).all())
    if not e.category and e.kind == "ausgabe":
        e_cat = last.get(e.supplier, "")  # Vorschlag: Kategorie vom letzten Beleg dieses Lieferanten
    else:
        e_cat = e.category
    cfg_ = core.settings(s)
    pl_url = f"{cfg_['pl_url'].rstrip('/')}/documents/{e.paperless_id}/details" if e.paperless_id and cfg_["pl_url"] else ""
    return render(request, s, "expense.html", pl_url=pl_url, pl_on=paperless.enabled(cfg_), e=e, e_cat=e_cat, suppliers=sorted(suppliers), last=last, tx=tx,
                  ext=e.file.rsplit(".", 1)[-1] if e.file else "")


@router.post("/belege/{id_}")
def save(s: DB, user: CurrentUser, form: Form, id_: int):
    e = get_or_error(s, Expense, id_) if id_ else Expense(status="entwurf")
    if e.status == "storniert":
        raise UserError("Stornierte Belege lassen sich nicht ändern.")
    was_booked = e.status == "gebucht"
    linked = s.scalar(select(BankTx).where(BankTx.expense_id == e.id)) if e.id else None
    keys = "kind supplier invoice_no doc_date description category amount_cents paid_date tax_year useful_years".split()
    before = {k: getattr(e, k) for k in keys}
    if was_booked:
        core.check_open(s, e.paid_date, e.doc_date if e.category == "anlage" else None)
    e.kind = "einnahme" if text(form, "kind") == "einnahme" else "ausgabe"
    e.supplier, e.invoice_no = text(form, "supplier", 200), text(form, "invoice_no", 100)
    e.description, e.category = text(form, "description"), text(form, "category") if e.kind == "ausgabe" else ""
    e.doc_date = day(text(form, "doc_date"), "Belegdatum")
    e.paid_date = day(text(form, "paid_date"), "Bezahlt am")
    e.amount_cents = cents(text(form, "amount") or "0")
    e.tax_year = to_int(text(form, "tax_year"), "EÜR-Jahr", 2000, 2100) if text(form, "tax_year") else None
    e.useful_years = (to_int(text(form, "useful_years"), "Nutzungsdauer", 1, 50)
                      if e.category == "anlage" and text(form, "useful_years") else None)
    if linked and (e.amount_cents, e.paid_date, e.kind) != (before["amount_cents"], before["paid_date"], before["kind"]):
        raise UserError("Der Beleg ist mit einem Bankumsatz verknüpft. Betrag und Zahlungsdatum stehen damit fest. "
                        "Zum Ändern zuerst die Zuordnung unter Bank lösen.")
    s.add(e)
    if text(form, "action") == "book" or was_booked:
        _check(e)
        core.check_open(s, e.paid_date, e.doc_date if e.category == "anlage" else None)
        if not was_booked:
            e.number = core.next_number(s, "beleg", e.doc_date.year)
            s.flush()
            e.status = "gebucht"
            cfg = core.settings(s)
            if paperless.enabled(cfg) and cfg["pl_auto"] and e.file and not e.paperless_id:
                e.paperless_state = paperless.WAIT
                paperless.kick()
            core.audit(s, user.name, "gebucht", "beleg", e.number, lieferant=e.supplier, betrag=money(e.amount_cents),
                       kategorie=e.category, bezahlt=dmy(e.paid_date))
        else:
            diff = {k: [str(before[k]), str(getattr(e, k))] for k in keys if before[k] != getattr(e, k)}
            if diff:
                core.audit(s, user.name, "geändert", "beleg", e.number, **diff)
    s.flush()
    if tx_id := text(form, "tx"):
        _link(s, get_or_error(s, BankTx, to_int(tx_id)), e, user.name)
        return go("/bank", f"Beleg {e.number} gebucht und zugeordnet")
    return go(f"/belege/{e.id}", f"Beleg {e.number} gespeichert" if e.number else "Entwurf gespeichert")


def _check(e: Expense) -> None:
    if not e.doc_date or not e.amount_cents or not e.supplier:
        raise UserError("Zum Buchen fehlen noch Lieferant, Belegdatum oder Betrag.")
    if e.paid_date and e.paid_date > config.today():
        raise UserError("Das Zahlungsdatum liegt in der Zukunft.")
    if e.kind == "ausgabe" and e.category not in CATEGORIES:
        raise UserError("Bitte eine Kategorie auswählen.")
    if e.category == "anlage" and not e.useful_years:
        raise UserError("Bitte die Nutzungsdauer in Jahren angeben.")
    if e.category == "bewirtung" and len(e.description) < 10:
        raise UserError("Bei Bewirtung bitte Anlass und Teilnehmer in der Beschreibung angeben.")
    if e.tax_year and (not e.paid_date or abs(e.tax_year - e.paid_date.year) != 1):
        raise UserError("Das abweichende EÜR-Jahr darf nur das Vor- oder Folgejahr der Zahlung sein.")


def _link(s, tx: BankTx, e: Expense, user: str) -> None:
    if tx.status == "zugeordnet":
        raise UserError("Der Bankumsatz ist schon zugeordnet.")
    if e.status != "gebucht":
        raise UserError("Bitte den Beleg buchen, damit er zugeordnet werden kann.")
    if (e.amount_cents if e.kind == "einnahme" else -e.amount_cents) != tx.amount_cents:
        raise UserError("Betrag von Beleg und Bankumsatz stimmen nicht überein.")
    core.check_open(s, tx.day)
    e.paid_date, tx.expense_id, tx.status = tx.day, e.id, "zugeordnet"
    core.audit(s, user, "bezahlt laut Bank", "beleg", e.number, datum=dmy(tx.day))


@router.post("/belege/{id_}/paperless")
def to_paperless(s: DB, user: CurrentUser, form: Form, id_: int):
    e = get_or_error(s, Expense, id_)
    if e.status != "gebucht" or not e.file:
        raise UserError("Nur gebuchte Belege mit Datei kommen nach Paperless-ngx.")
    if e.paperless_id:
        raise UserError("Der Beleg liegt schon in Paperless-ngx.")
    e.paperless_state, e.paperless_task = paperless.WAIT, ""
    s.commit()
    paperless.run(only=id_)
    s.refresh(e)
    if e.paperless_state.startswith("fehler"):
        raise UserError(e.paperless_state.removeprefix("fehler: "))
    return go(f"/belege/{id_}", "An Paperless-ngx übergeben. Der Link erscheint, sobald Paperless den Beleg verarbeitet hat.")


@router.post("/belege/{id_}/storno")
def cancel(s: DB, user: CurrentUser, form: Form, id_: int):
    e = get_or_error(s, Expense, id_)
    if e.status == "entwurf":
        name, path = e.file_name, e.file
        s.delete(e)
        core.audit(s, user.name, "Entwurf gelöscht", "beleg", name or id_)
        s.commit()
        if path:
            (config.DATA / path).unlink(missing_ok=True)
        return go("/belege", "Entwurf gelöscht")
    core.check_open(s, e.paid_date, e.doc_date if e.category == "anlage" else None)
    if s.scalar(select(func.count()).select_from(BankTx).where(BankTx.expense_id == id_)):
        raise UserError("Bitte zuerst die Zuordnung zum Bankumsatz lösen.")
    e.status = "storniert"
    core.audit(s, user.name, "storniert", "beleg", e.number)
    return go("/belege", f"Beleg {e.number} storniert")


@router.get("/belege/{id_}/datei")
def file(s: DB, user: CurrentUser, id_: int, download: bool = False):
    e = get_or_error(s, Expense, id_)
    return send_file(e.file, e.file_name, download)
