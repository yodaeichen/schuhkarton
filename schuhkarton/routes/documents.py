import json
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import select

from .. import config
from ..models import Article, Contact, Document, Dunning, Form as FormRow, Payment, Project, Recurring, TimeEntry
from ..services import core, einvoice, forms, invoices, mail, pdf
from ..util import UserError, cents, day, dmy, money, number
from ..web import DB, CurrentUser, Form, get_or_error, go, render, send_file, text, to_int

router = APIRouter()
PATH = {"angebot": "angebote", "rechnung": "rechnungen", "storno": "rechnungen", "formular": "formulare"}


def url(d: Document) -> str:
    return f"/dokumente/{d.id}"


def _index(request, s, kind, q, status):
    kinds = ("angebot",) if kind == "angebot" else ("rechnung", "storno")
    rows = list(s.scalars(select(Document).where(Document.kind.in_(kinds))
                          .order_by(Document.finalized_at.is_not(None), Document.doc_date.desc(), Document.id.desc())))
    t = config.today()
    if q:  # Volltext: auch Texte und Positionen
        from .live import doc_query
        found = set(s.scalars(doc_query(q.strip(), kinds).with_only_columns(Document.id)))
        rows = [d for d in rows if d.id in found]
    states = ["offen", "überfällig", "bezahlt", "entwurf"] if kind == "rechnung" else [
        "offen", "angenommen", "abgelehnt", "entwurf"]
    if status and status not in states:
        states.append(status)
    if status == "offen" and kind == "rechnung":
        rows = [d for d in rows if d.open_cents > 0]
    elif status:
        rows = [d for d in rows if d.state(t) == status]
    return render(request, s, "documents.html", rows=rows, kind=kind, q=q, status=status, states=states,
                  total=sum(d.total_cents for d in rows if d.status != "entwurf"),
                  recurring=list(s.scalars(select(Recurring).order_by(Recurring.active.desc(), Recurring.next_date)))
                  if kind == "rechnung" else [])


@router.get("/rechnungen")
def invoices_list(request: Request, s: DB, user: CurrentUser, q: str = "", status: str = ""):
    return _index(request, s, "rechnung", q, status)


@router.get("/angebote")
def quotes_list(request: Request, s: DB, user: CurrentUser, q: str = "", status: str = ""):
    return _index(request, s, "angebot", q, status)


def _editor(request, s, d: Document):
    lay = forms.layout(s, d)
    return render(request, s, "doc_edit.html", d=d, fields=forms.fields(lay), values=json.loads(d.fields_json or "{}"),
                  pos=forms.block(lay, "positionen"), units=list(einvoice.UNITS),
                  contacts=sorted(s.scalars(select(Contact).where(~Contact.archived)), key=lambda c: (c.kind == "lieferant", c.name.lower())),
                  projects=list(s.scalars(select(Project).where(~Project.done))),
                  articles=list(s.scalars(select(Article).where(~Article.archived).order_by(Article.name))))


@router.get("/dokumente/neu")
def new(request: Request, s: DB, user: CurrentUser, art: str = "rechnung", kontakt: int = 0, formular: int = 0):
    if formular:
        f, c = get_or_error(s, FormRow, formular), s.get(Contact, kontakt) if kontakt else None
        return _editor(request, s, Document(kind="formular", form=f, form_id=f.id, status="entwurf", doc_date=config.today(),
                                            contact_id=kontakt, title="", intro="", outro="",
                                            buyer_ref=c.buyer_ref if c else ""))
    if art not in ("rechnung", "angebot"):
        raise UserError("Unbekannte Dokumentart.")
    c, t = core.settings(s), config.today()
    contact = s.get(Contact, kontakt) if kontakt else None
    days = int(c["quote_days"] if art == "angebot" else c["payment_days"])
    if contact and contact.payment_days is not None and art == "rechnung":
        days = contact.payment_days
    d = Document(kind=art, status="entwurf", doc_date=t, due_date=t + timedelta(days=days),
                 intro=c[f"intro_{art}"], outro=c[f"outro_{art}"], contact_id=kontakt, title="",
                 service_from=t if art == "rechnung" else None, buyer_ref=contact.buyer_ref if contact else "")
    return _editor(request, s, d)


@router.get("/dokumente/{id_}")
def show(request: Request, s: DB, user: CurrentUser, id_: int):
    d = get_or_error(s, Document, id_)
    if not d.finalized_at and user.role != "lesen":
        return _editor(request, s, d)
    c = core.settings(s)
    own = list(s.scalars(select(FormRow).where(FormRow.key.is_(None), ~FormRow.archived).order_by(FormRow.name)))
    key = "angebot" if d.kind == "angebot" else "rechnung"
    values = {"nummer": d.number or "", "betrag": money(d.total_cents), "faellig": dmy(d.due_date),
              "firma": c["company"] or c["owner"]}
    if d.kind in ("storno", "formular"):
        body = f"Guten Tag,\n\nanbei erhalten Sie: {d.label} {d.number}.\n\nMit freundlichen Grüßen\n{values['firma']}"
    else:
        body = _fill(c[f"mail_{key}"], values)
    return render(request, s, "doc_show.html", d=d, own_forms=own, state=d.state(config.today()), mail_body=body,
                  dun_body=_fill(c["mail_mahnung"], values),
                  follow=list(s.scalars(select(Document).where(Document.ref_id == d.id))))


def _fill(tpl: str, values: dict) -> str:
    for k, v in values.items():
        tpl = tpl.replace("{" + k + "}", v)
    return tpl


@router.post("/dokumente/{id_}")
def save(s: DB, user: CurrentUser, form: Form, id_: int):
    if id_:
        d = get_or_error(s, Document, id_)
        if d.finalized_at:
            raise UserError("Das Dokument ist festgeschrieben und kann nicht mehr geändert werden.")
    else:
        kind = text(form, "kind")
        if kind not in ("rechnung", "angebot", "formular"):
            raise UserError("Unbekannte Dokumentart.")
        d = Document(kind=kind)
        if kind == "formular":
            d.form = get_or_error(s, FormRow, to_int(text(form, "form_id")))
            if d.form.key:
                raise UserError("Unbekannte Dokumentart.")
    if not text(form, "contact_id"):
        raise UserError("Bitte einen Kunden auswählen.")
    d.contact = get_or_error(s, Contact, to_int(text(form, "contact_id")))
    d.project = get_or_error(s, Project, to_int(text(form, "project_id"))) if text(form, "project_id") else None
    if d.project and d.project.contact_id != d.contact.id:
        raise UserError("Das Projekt gehört zu einem anderen Kunden.")
    d.doc_date = day(text(form, "doc_date"), "Datum", True)
    d.due_date = day(text(form, "due_date"), "Gültig bis" if d.kind == "angebot" else "Fällig am", d.kind != "formular")
    if d.due_date and d.due_date < d.doc_date:
        raise UserError("Das Fälligkeits- oder Gültigkeitsdatum liegt vor dem Dokumentdatum.")
    d.service_from = day(text(form, "service_from"), "Leistung von")
    d.service_to = day(text(form, "service_to"), "Leistung bis")
    for k in ("title", "intro", "outro", "buyer_ref"):
        setattr(d, k, text(form, k))
    cols = [form.getlist(k) for k in ("l_name", "l_desc", "l_qty", "l_unit", "l_price")]
    rows = []
    for i, (name, desc, q, unit, price) in enumerate(zip(*cols, strict=True), 1):
        if not (name.strip() or desc.strip() or price.strip()):
            continue
        if not name.strip():
            raise UserError(f"Position {i}: Bitte eine Bezeichnung angeben.")
        rows.append({"name": name.strip()[:300], "description": desc.strip().replace("\r\n", "\n")[:4000],
                     "qty": number(q, f"Menge in Position {i}", 3).normalize().__format__("f"),
                     "unit": unit[:20], "price_cents": cents(price, f"Preis in Position {i}")})
    invoices.set_lines(d, rows)
    s.add(d)
    values = {}
    for b in forms.fields(forms.layout(s, d)):
        v = text(form, f"f_{b['id']}")
        values[b["id"]] = str(day(v, b["label"]) or "") if b["kind"] == "datum" else ("1" if v else "") if b["kind"] == "haken" else v
    d.fields_json = json.dumps(values, ensure_ascii=False)
    s.flush()
    if text(form, "action") == "finalize":
        invoices.finalize(s, d, user.name)
        return go(url(d), f"{d.label} {d.number} erstellt")
    return go(url(d), "Entwurf gespeichert")


@router.post("/dokumente/{id_}/loeschen")
def delete(s: DB, user: CurrentUser, form: Form, id_: int):
    d = get_or_error(s, Document, id_)
    if d.finalized_at:
        raise UserError("Festgeschriebene Dokumente lassen sich nicht löschen, nur stornieren.")
    for t in s.scalars(select(TimeEntry).where(TimeEntry.document_id == id_)):
        t.document_id = None
    s.flush()
    s.delete(d)
    core.audit(s, user.name, "Entwurf gelöscht", d.kind, id_)
    return go("/" + PATH[d.kind], "Entwurf gelöscht")


@router.post("/dokumente/{id_}/kopieren")
def copy(s: DB, user: CurrentUser, form: Form, id_: int):
    o = get_or_error(s, Document, id_)
    if o.kind == "formular":
        d = invoices.new_form(s, o.form, o.contact, title=o.title, intro=o.intro, outro=o.outro, project_id=o.project_id,
                              fields_json=o.fields_json)
        invoices.set_lines(d, invoices.rows_of(o))
        s.flush()
        return go(url(d), "Kopie als Entwurf angelegt")
    d = invoices.new_draft(s, "angebot" if o.kind == "angebot" else "rechnung", o.contact, title=o.title,
                           project_id=o.project_id, buyer_ref=o.buyer_ref,
                           **({"intro": o.intro, "outro": o.outro} if o.kind != "storno" else {}))
    invoices.set_lines(d, invoices.rows_of(o, -1 if o.kind == "storno" else 1))
    s.flush()
    return go(url(d), "Kopie als Entwurf angelegt")


@router.post("/dokumente/{id_}/rechnung")
def to_invoice(s: DB, user: CurrentUser, form: Form, id_: int):
    d = invoices.invoice_from_quote(s, get_or_error(s, Document, id_), user.name)
    s.flush()
    return go(url(d), "Rechnungsentwurf aus dem Angebot angelegt")


@router.post("/dokumente/{id_}/formular")
def to_form(s: DB, user: CurrentUser, form: Form, id_: int):
    """Eigenes Formular aus einem Dokument, zum Beispiel ein Lieferschein aus der Rechnung."""
    o, f = get_or_error(s, Document, id_), get_or_error(s, FormRow, to_int(text(form, "form_id"), "Formular"))
    if f.key:
        raise UserError("Bitte ein eigenes Formular auswählen.")
    d = invoices.new_form(s, f, o.contact, title=o.title, project_id=o.project_id, ref=o,
                          service_from=o.service_from, service_to=o.service_to)
    if forms.block(forms.layout(s, d), "positionen"):
        invoices.set_lines(d, invoices.rows_of(o, -1 if o.kind == "storno" else 1))
    s.flush()
    return go(url(d), f"{f.name} als Entwurf angelegt")


@router.post("/dokumente/{id_}/ungueltig")
def invalidate(s: DB, user: CurrentUser, form: Form, id_: int):
    d = get_or_error(s, Document, id_)
    if d.kind != "formular" or not d.finalized_at:
        raise UserError("Das geht nur bei fertigen eigenen Formularen.")
    d.status = "storniert"
    core.audit(s, user.name, "für ungültig erklärt", d.label, d.number)
    return go(url(d), "Als ungültig markiert")


@router.post("/dokumente/{id_}/status")
def quote_status(s: DB, user: CurrentUser, form: Form, id_: int):
    d, st = get_or_error(s, Document, id_), text(form, "status")
    if d.kind != "angebot" or not d.finalized_at or st not in ("offen", "angenommen", "abgelehnt"):
        raise UserError("Dieser Status ist hier nicht möglich.")
    d.status = st
    core.audit(s, user.name, st, "angebot", d.number)
    return go(url(d), f"Angebot {st}")


@router.post("/dokumente/{id_}/storno")
def cancel(s: DB, user: CurrentUser, form: Form, id_: int):
    st = invoices.cancel(s, get_or_error(s, Document, id_), user.name)
    return go(url(st), f"Stornorechnung {st.number} erstellt")


@router.post("/dokumente/{id_}/zahlung")
def pay(s: DB, user: CurrentUser, form: Form, id_: int):
    d = get_or_error(s, Document, id_)
    invoices.pay(s, d, user.name, day(text(form, "day"), "Zahlungsdatum", True), cents(text(form, "amount")),
                 text(form, "method", 40) or "Überweisung")
    return go(url(d), "Zahlung gebucht")


@router.post("/zahlungen/{id_}/storno")
def void(s: DB, user: CurrentUser, form: Form, id_: int):
    p = get_or_error(s, Payment, id_)
    invoices.void_payment(s, p, user.name)
    return go(url(p.document), "Zahlung storniert")


@router.post("/dokumente/{id_}/mahnung")
def dun(s: DB, user: CurrentUser, form: Form, id_: int):
    d = invoices.dun(s, get_or_error(s, Document, id_), user.name, cents(text(form, "fee") or "0", "Mahngebühr"))
    return go(url(d.document), f"{invoices.DUNNING[d.level]} erstellt")


@router.post("/dokumente/{id_}/wiederholen")
def recur(s: DB, user: CurrentUser, form: Form, id_: int):
    d = get_or_error(s, Document, id_)
    if d.kind != "rechnung":
        raise UserError("Nur Rechnungen lassen sich wiederholen.")
    first = day(text(form, "first"), "Erste Rechnung", True)
    if first < config.today():
        raise UserError("Die erste Wiederholung muss heute oder später sein.")
    invoices.make_recurring(s, d, to_int(text(form, "months")), first, user.name)
    invoices.run_recurring(s)
    return go("/rechnungen#wiederkehrend", "Wiederkehrende Rechnung angelegt")


@router.post("/wiederkehrend/{id_}")
def toggle_recurring(s: DB, user: CurrentUser, form: Form, id_: int):
    r = get_or_error(s, Recurring, id_)
    r.active = not r.active
    if r.active and r.next_date < config.today():  # keine Nachholung für die Pause
        from ..util import add_months
        while r.next_date < config.today():
            r.next_date = add_months(r.next_date, r.months, r.anchor_day)
    core.audit(s, user.name, "fortgesetzt" if r.active else "pausiert", "wiederkehrend", id_)
    return go("/rechnungen#wiederkehrend", "Läuft wieder" if r.active else "Pausiert")


@router.post("/dokumente/{id_}/mail")
def send(s: DB, user: CurrentUser, form: Form, id_: int):
    d = get_or_error(s, Document, id_)
    dunning = get_or_error(s, Dunning, to_int(text(form, "dunning_id"))) if text(form, "dunning_id") else None
    if not d.finalized_at or (dunning and dunning.document_id != d.id):
        raise UserError("Bitte zuerst festschreiben.")
    to, files = text(form, "to", 200), [(f"{d.number}.pdf", (config.DATA / d.file).read_bytes())]
    if dunning:
        files.insert(0, (f"{d.number}-Mahnung.pdf", (config.DATA / dunning.file).read_bytes()))
    mail.send(core.settings(s), to, text(form, "subject", 200), text(form, "body"), files)
    (dunning or d).sent_at = config.now()
    core.audit(s, user.name, "per E-Mail verschickt", d.kind, d.number, an=to, mahnung=bool(dunning))
    return go(url(d), f"Verschickt an {to}")


@router.get("/dokumente/{id_}/pdf")
def get_pdf(s: DB, user: CurrentUser, id_: int, download: bool = False):
    d = get_or_error(s, Document, id_)
    if d.finalized_at:
        return send_file(d.file, f"{d.number}.pdf", download)
    data = pdf.render(d, forms.layout(s, d), invoices.seller_data(s), invoices.buyer_data(d.contact))
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": 'inline; filename="Entwurf.pdf"'})


@router.get("/dokumente/{id_}/xrechnung")
def get_xml(s: DB, user: CurrentUser, id_: int):
    d = get_or_error(s, Document, id_)
    if not d.finalized_at or not d.is_invoice:
        raise UserError("Eine XRechnung gibt es nur für festgeschriebene Rechnungen.")
    return Response(einvoice.build_xml(d, "xrechnung"), media_type="application/xml",
                    headers={"Content-Disposition": f'attachment; filename="{d.number}-xrechnung.xml"'})


@router.get("/mahnungen/{id_}/pdf")
def dunning_pdf(s: DB, user: CurrentUser, id_: int):
    d = get_or_error(s, Dunning, id_)
    return send_file(d.file, d.file.rsplit("/", 1)[-1])
