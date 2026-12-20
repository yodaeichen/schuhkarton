import hashlib
import secrets

from fastapi import APIRouter, Request
from sqlalchemy import func, select

from .. import config
from ..models import BankTx, Contact, Expense
from ..services import core, einvoice
from ..services.reports import CATEGORIES
from ..util import UserError, cents, day, dmy, money
from ..web import DB, CurrentUser, Form, get_or_error, go, render, send_file, text, to_int

router = APIRouter()


def _suffix(data: bytes) -> str:
    if data[:5] == b"%PDF-":
        return ".pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data.lstrip(b"\xef\xbb\xbf \r\n\t")[:1] == b"<" and b"Invoice" in data[:4000] or b"CreditNote" in data[:4000]:
        return ".xml"
    raise UserError("Erlaubt sind PDF, JPG, PNG und E-Rechnungen als XML.")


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
    return render(request, s, "expenses.html", rows=rows, q=q, status=status, jahr=jahr, years=years)


@router.post("/belege/hochladen")
def upload(s: DB, user: CurrentUser, form: Form):
    files = [f for f in form.getlist("file") if hasattr(f, "file") and f.filename]
    if not files:
        raise UserError("Bitte mindestens eine Datei auswählen.")
    e = None
    for f in files:
        data = f.file.read(config.MAX_UPLOAD + 1)
        if len(data) > config.MAX_UPLOAD:
            raise UserError(f"{f.filename} ist größer als {config.MAX_UPLOAD // 1024 // 1024} MB.")
        ext, sha = _suffix(data), hashlib.sha256(data).hexdigest()
        dup = s.scalar(select(Expense).where(Expense.sha256 == sha, Expense.status != "storniert"))
        if dup:
            raise UserError(f"{f.filename} ist schon vorhanden ({dup.number or 'noch nicht gebucht'}, {dup.supplier or 'ohne Lieferant'}).")
        folder = config.RECEIPTS / str(config.today().year)
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{secrets.token_hex(12)}{ext}"
        (folder / name).write_bytes(data)
        e = Expense(file=f"belege/{folder.name}/{name}", file_name=f.filename[-150:], sha256=sha)
        if info := einvoice.read(data, ext == ".pdf") if ext in (".pdf", ".xml") else None:
            e.supplier, e.invoice_no, e.doc_date = info["supplier"][:200], info["invoice_no"][:100], info["doc_date"]
            e.amount_cents, e.description = info["amount_cents"], info["description"]
        s.add(e)
        core.audit(s, user.name, "hochgeladen", "beleg", e.file_name, sha256=sha, e_rechnung=bool(info) if ext in (".pdf", ".xml") else False)
    if len(files) == 1:
        return go(f"/belege/{e.id}", "E-Rechnung ausgelesen, bitte prüfen" if e.invoice_no else "Beleg hochgeladen")
    return go("/belege?status=entwurf", f"{len(files)} Belege hochgeladen")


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
    return render(request, s, "expense.html", e=e, e_cat=e_cat, suppliers=sorted(suppliers), last=last, tx=tx,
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
