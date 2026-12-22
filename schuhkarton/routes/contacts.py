import csv
import io
import re
import secrets
import time

from fastapi import APIRouter, Request
from sqlalchemy import func, or_, select

from .. import config
from ..models import Article, Contact, Document, Project, Recurring
from ..services import core
from ..services.bank import _decode
from ..services.einvoice import UNITS
from ..util import UserError, cents
from ..web import DB, CurrentUser, Form, get_or_error, go, render, text, to_int

router = APIRouter()
FIELDS = ("company first_name last_name street zip city country email phone vat_id buyer_ref note").split()
KINDS = {"kunde": "Kunde", "lieferant": "Lieferant", "beides": "Kunde und Lieferant"}
# Zielfeld: (Bezeichnung, erkannte Überschriften ohne Sonderzeichen). Reihenfolge = Reihenfolge der Erkennung.
COLUMNS = {
    "kind": ("Kontaktart (Kunde oder Lieferant)", ("kontaktart", "kontakttyp", "typ", "art")),
    "number": ("Kundennummer", ("kundennummer", "kundennr", "kdnr", "kontaktnummer", "nummer", "nr")),
    "supplier_no": ("Lieferantennummer", ("lieferantennummer", "lieferantennr")),
    "first_name": ("Vorname", ("vorname",)),
    "last_name": ("Nachname", ("nachname", "familienname")),
    "company": ("Firma oder Name", ("firma", "firmenname", "unternehmen", "unternehmensname", "kunde", "lieferant", "name")),
    "house_no": ("Hausnummer (eigene Spalte)", ("hausnummer", "hausnr")),
    "street": ("Straße", ("strasse", "strassehausnummer", "strasseundhausnummer", "anschrift", "adresse")),
    "zip": ("PLZ", ("plz", "postleitzahl")),
    "city": ("Ort", ("ort", "stadt", "wohnort")),
    "country": ("Land", ("land", "laendercode", "landcode", "staat")),
    "email": ("E-Mail", ("email", "emailadresse", "mail")),
    "phone": ("Telefon", ("telefon", "telefonnummer", "tel", "telefongeschaeftlich", "mobil")),
    "vat_id": ("USt-IdNr.", ("ustidnr", "ustid", "umsatzsteuerid", "umsatzsteueridentifikationsnummer")),
    "buyer_ref": ("Leitweg-ID", ("leitwegid",)),
    "note": ("Notiz", ("notiz", "notizen", "bemerkung", "bemerkungen", "kommentar")),
}
COUNTRIES = {"deutschland": "DE", "germany": "DE", "d": "DE", "oesterreich": "AT", "austria": "AT", "a": "AT",
             "schweiz": "CH", "switzerland": "CH", "niederlande": "NL", "frankreich": "FR", "belgien": "BE",
             "luxemburg": "LU", "italien": "IT", "spanien": "ES", "polen": "PL", "tschechien": "CZ", "daenemark": "DK",
             "irland": "IE", "vereinigtekoenigreich": "GB", "grossbritannien": "GB", "usa": "US", "vereinigtestaaten": "US"}


def _plain(t: str) -> str:
    t = t.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[^a-z0-9]", "", t)


def _guess(head: list[str]) -> dict[str, int]:
    """Ordnet Überschriften zu: erst exakte Treffer, dann längere Begriffe als Teil der Überschrift."""
    low, used, out = [_plain(h) for h in head], set(), {}
    for exact in (True, False):
        for f, (_, names) in COLUMNS.items():
            if f in out:
                continue
            for n in names:
                hit = next((i for i, h in enumerate(low) if i not in used
                            and (h == n if exact else len(n) > 5 and n in h)), None)
                if hit is not None:
                    out[f] = hit
                    used.add(hit)
                    break
    return out


def _kind(value: str) -> str | None:
    """Kunde, Kund:in, Lieferant, Lieferant:innen, Kunde/Lieferant ... None = nicht erkannt"""
    t = _plain(value)
    customer, supplier = "kund" in t or "debitor" in t, "lieferant" in t or "kreditor" in t
    return "beides" if customer and supplier else "kunde" if customer else "lieferant" if supplier else None


def _table(data: bytes) -> list[list[str]]:
    raw = _decode(data)
    first = raw.split("\n", 1)[0]
    rows = list(csv.reader(io.StringIO(raw, newline=""), delimiter=max(";,\t", key=first.count)))
    return [r for r in rows if any(c.strip() for c in r)]


def _upload(token: str):
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise UserError("Diese Importdatei gibt es nicht.")
    f = config.DATA / "import" / f"{token}.csv"
    if not f.is_file():
        raise UserError("Die Importdatei ist nicht mehr da. Bitte noch einmal hochladen.")
    return f


def _number(s) -> str:
    nums = [int(n) for n in s.scalars(select(Contact.number)) if n.isdigit()]
    return str(max(nums, default=1000) + 1)


def _fill(c: Contact, v: dict) -> None:
    for k in FIELDS:
        setattr(c, k, v.get(k, ""))
    c.country = COUNTRIES.get(_plain(c.country), (c.country or "DE").upper())
    if len(c.country) != 2 or not c.country.isalpha():
        raise UserError("Land: Bitte das zweistellige Kürzel angeben, zum Beispiel DE, AT oder CH.")
    if not c.name:
        raise UserError("Bitte eine Firma oder einen Namen angeben.")


@router.get("/kontakte")
def index(request: Request, s: DB, user: CurrentUser, q: str = "", art: str = ""):
    sel = select(Contact).where(Contact.archived == (art == "archiv"))
    if art in ("kunde", "lieferant"):
        sel = sel.where(Contact.kind.in_((art, "beides")))
    if q:
        like = f"%{q}%"
        sel = sel.where(or_(*[getattr(Contact, k).ilike(like) for k in
                              ("company", "first_name", "last_name", "city", "email", "number")]))
    rows = sorted(s.scalars(sel), key=lambda c: c.name.lower())
    return render(request, s, "contacts.html", rows=rows, q=q, art=art, KINDS=KINDS)


@router.get("/kontakte/neu")
def new(request: Request, s: DB, user: CurrentUser):
    return render(request, s, "contact.html", c=Contact(kind="kunde", country="DE"), docs=[], projects=[])


@router.get("/kontakte/import/{token}")
def import_preview(request: Request, s: DB, user: CurrentUser, token: str, art: str = "kunde"):
    rows = _table(_upload(token).read_bytes())
    guess, found = _guess(rows[0]), {}
    if "kind" in guess:
        i = guess["kind"]
        for r in rows[1:]:
            k = KINDS.get(_kind(r[i]) if i < len(r) else None, "nicht erkannt")
            found[k] = found.get(k, 0) + 1
    return render(request, s, "contacts_import.html", token=token, found=found, head=rows[0], sample=rows[1:6], count=len(rows) - 1,
                  columns=COLUMNS, guess=guess, KINDS=KINDS, art=art)


@router.get("/kontakte/{id_}")
def show(request: Request, s: DB, user: CurrentUser, id_: int):
    c = get_or_error(s, Contact, id_)
    docs = list(s.scalars(select(Document).where(Document.contact_id == id_).order_by(Document.id.desc())))
    return render(request, s, "contact.html", c=c, docs=docs,
                  projects=list(s.scalars(select(Project).where(Project.contact_id == id_))))


@router.post("/kontakte/import")
def import_upload(s: DB, user: CurrentUser, form: Form):
    f = form.get("file")
    data = f.file.read(5_000_001) if hasattr(f, "file") else b""
    if data[:2] == b"PK":
        raise UserError("Das ist eine ZIP- oder Excel-Datei. Bitte entpacken und die CSV-Datei mit den Kontakten wählen.")
    if len(data) > 5_000_000:
        raise UserError("Die Datei ist größer als 5 MB.")
    if len(_table(data)) < 2:
        raise UserError("Die Datei enthält keine Kontakte.")
    folder = config.DATA / "import"
    folder.mkdir(exist_ok=True)
    for old in folder.glob("*.csv"):  # liegen gebliebene Uploads
        if time.time() - old.stat().st_mtime > 3600:
            old.unlink(missing_ok=True)
    token = secrets.token_hex(16)
    (folder / f"{token}.csv").write_bytes(data)
    art = text(form, "kind") if text(form, "kind") in KINDS else "kunde"
    return go(f"/kontakte/import/{token}?art={art}")


@router.post("/kontakte/import/{token}")
def import_run(s: DB, user: CurrentUser, form: Form, token: str):
    path = _upload(token)
    rows = _table(path.read_bytes())
    default = text(form, "kind")
    if default not in KINDS:
        raise UserError("Bitte auswählen, ob es Kunden oder Lieferanten sind.")
    idx = {f: to_int(text(form, f"col_{f}"), "Spalte", 0, len(rows[0]) - 1) for f in COLUMNS if text(form, f"col_{f}")}
    if not {"company", "last_name"} & idx.keys():
        raise UserError("Bitte mindestens die Spalte für „Firma oder Name“ oder „Nachname“ zuordnen.")
    contacts = list(s.scalars(select(Contact)))
    known = {(c.name.lower(), c.zip): c for c in contacts}
    numbers, new, merged, skipped, renumbered = {c.number for c in contacts}, 0, 0, 0, 0
    for line, r in enumerate(rows[1:], 2):
        v = {f: r[i].strip().lstrip("'") if i < len(r) else "" for f, i in idx.items()}
        v["street"] = f"{v.get('street', '')} {v.pop('house_no', '')}".strip()
        if v.get("company") and v.get("company") == f"{v.get('first_name', '')} {v.get('last_name', '')}".strip():
            v["company"] = ""  # Privatperson, sonst stünde der Name doppelt in der Anschrift
        if not any(v.get(k) for k in ("company", "last_name", "first_name")):
            skipped += 1
            continue
        kind = _kind(v.get("kind", "")) or default
        c = Contact(kind=kind)
        try:
            _fill(c, v)
        except UserError as e:
            raise UserError(f"Zeile {line}: {e}") from None
        old = known.get((c.name.lower(), c.zip))
        if old:
            if old.kind != kind and old.kind != "beides":
                old.kind = "beides"
                merged += 1
            else:
                skipped += 1
            continue
        c.number = v.get("number") or v.get("supplier_no", "")
        if not c.number or c.number in numbers:
            renumbered += bool(c.number)
            c.number = _number(s)
        numbers.add(c.number)
        known[(c.name.lower(), c.zip)] = c
        s.add(c)
        s.flush()
        new += 1
    core.audit(s, user.name, "importiert", "kontakt", "", neu=new, zusammengefuehrt=merged, uebersprungen=skipped)
    path.unlink(missing_ok=True)
    msg = f"{new} neu, {merged} als Kunde und Lieferant zusammengeführt, {skipped} übersprungen"
    return go("/kontakte", msg + (f", {renumbered} mit neuer Nummer" if renumbered else ""))


@router.post("/kontakte/auswahl")
def bulk(s: DB, user: CurrentUser, form: Form):
    ids = {to_int(i) for i in form.getlist("id")}
    contacts = [c for c in s.scalars(select(Contact)) if c.id in ids]
    if not contacts:
        raise UserError("Bitte zuerst Kontakte markieren.")
    action, n, numbers = text(form, "action"), len(contacts), [c.number for c in contacts]
    if action == "loeschen":
        used = set()
        for model in (Document, Project, Recurring):
            used |= set(s.scalars(select(model.contact_id).distinct()))
        keep = [c for c in contacts if c.id in used]
        for c in contacts:
            if c.id not in used:
                s.delete(c)
        numbers, msg = [c.number for c in contacts if c.id not in used], f"{n - len(keep)} gelöscht"
        if keep:
            msg += f", {len(keep)} behalten, weil es dazu Dokumente oder Projekte gibt. Diese kannst du archivieren"
    elif action in ("archiv", "aktiv"):
        for c in contacts:
            c.archived = action == "archiv"
        msg = f"{n} archiviert" if action == "archiv" else f"{n} wieder aktiv"
    elif action == "art":
        kind = text(form, "new_kind")
        if kind not in KINDS:
            raise UserError("Bitte eine Art auswählen.")
        for c in contacts:
            c.kind = kind
        msg = f"{n} geändert auf {KINDS[kind]}"
    elif action == "ziel":
        raw = text(form, "new_days")
        days = to_int(raw, "Zahlungsziel", 0, 365) if raw else None
        for c in contacts:
            c.payment_days = days
        msg = f"Zahlungsziel bei {n} geändert"
    else:
        raise UserError("Diese Aktion gibt es nicht.")
    if numbers:
        core.audit(s, user.name, f"Auswahl: {action}", "kontakt", "", nummern=numbers)
    return go(f"/kontakte?art={text(form, 'art', 20) if text(form, 'art', 20) in ('kunde', 'lieferant', 'archiv') else ''}", msg)


@router.post("/kontakte/{id_}")
def save(s: DB, user: CurrentUser, form: Form, id_: int):
    c = get_or_error(s, Contact, id_) if id_ else Contact(number=_number(s))
    _fill(c, {k: text(form, k) for k in FIELDS})
    c.kind = text(form, "kind") if text(form, "kind") in KINDS else "kunde"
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
def articles(request: Request, s: DB, user: CurrentUser, q: str = ""):
    rows = list(s.scalars(select(Article).where(~Article.archived).order_by(func.lower(Article.name))))
    if q:
        rows = [a for a in rows if q.lower() in f"{a.name} {a.description}".lower()]
    return render(request, s, "articles.html", units=list(UNITS), rows=rows, q=q)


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
