import base64
import io
import json
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select

from .. import config
from ..models import Contact, Document, Dunning, Form as FormRow, Line
from ..services import core, forms, invoices, pdf
from ..util import UserError
from ..web import DB, Admin, CurrentUser, Form, get_or_error, go, render, text, to_int

router = APIRouter()


def _raw(form) -> dict:
    v = form.get("layout")
    if not isinstance(v, str) or len(v) > 200_000:
        raise UserError("Das Formular ist zu groß.")
    try:
        return json.loads(v)
    except ValueError:
        raise UserError("Das Formular konnte nicht gelesen werden.") from None


def _find(s, key: str) -> tuple[str, FormRow | None]:
    """key ist eine feste Art (rechnung …) oder die Nummer eines eigenen Formulars."""
    if key in forms.BUILTIN:
        return key, forms.row(s, key)
    f = get_or_error(s, FormRow, to_int(key, "Formular"))
    if f.key:
        raise UserError("Das Formular wurde nicht gefunden.")
    return "eigen", f


def _name(value: str) -> str:
    if not value:
        raise UserError("Bitte einen Namen angeben.")
    if "rechnung" in value.lower():
        raise UserError("Rechnungen brauchen lückenlose Nummern und gehören in den Bereich Rechnungen. "
                        "Bitte einen anderen Namen wählen.")
    return value


@router.get("/formulare")
def index(request: Request, s: DB, user: CurrentUser, formular: int = 0):
    own = list(s.scalars(select(FormRow).where(FormRow.key.is_(None)).order_by(FormRow.archived, func.lower(FormRow.name))))
    sel = select(Document).where(Document.kind == "formular").order_by(Document.id.desc()).limit(300)
    if formular:
        sel = sel.where(Document.form_id == formular)
    return render(request, s, "forms.html", own=own, changed={f.key for f in s.scalars(select(FormRow)) if f.key},
                  rows=list(s.scalars(sel)), formular=formular, BUILTIN=forms.BUILTIN, STARTERS=forms.STARTERS)


@router.post("/formulare/neu")
def new(s: DB, user: Admin, form: Form):
    start = forms.STARTERS.get(text(form, "start"))
    if not start:
        raise UserError("Bitte eine Vorlage auswählen.")
    cfg, taken = core.settings(s), set(s.scalars(select(FormRow.number_format)))
    taken |= {cfg["fmt_rechnung"], cfg["fmt_angebot"]}
    prefix = next(p for p in [start[1], *(f"{start[1]}{n}" for n in range(2, 999))] if p + "-{JJJJ}-{NNNN}" not in taken)
    f = FormRow(name=_name(text(form, "name", 60) or start[0]), number_format=prefix + "-{JJJJ}-{NNNN}",
                layout_json=json.dumps({"style": forms.STYLE, "blocks": start[2]}, ensure_ascii=False))
    s.add(f)
    core.audit(s, user.name, "angelegt", "formular", f.name)
    return go(f"/formulare/{f.id}", "Formular angelegt")


@router.post("/formulare/briefpapier")
def letterhead(s: DB, user: Admin, form: Form):
    f = form.get("file")
    if form.get("remove"):
        core.save_settings(s, {"letterhead1": "", "letterhead2": ""})
        return go("/formulare", "Briefpapier entfernt")
    if not hasattr(f, "file") or not f.filename:
        raise UserError("Bitte eine Datei auswählen.")
    data = f.file.read(15_000_001)
    if len(data) > 15_000_000:
        raise UserError("Das Briefpapier darf höchstens 15 MB groß sein.")
    one, two = forms.store_letterhead(data)
    core.save_settings(s, {"letterhead1": one, "letterhead2": two})
    core.audit(s, user.name, "Briefpapier geändert", "formular")
    return go("/formulare", "Briefpapier gespeichert. Schalte es im jeweiligen Formular ein")


def _sample(s, kind: str, f: FormRow | None, lay: dict):
    """Beispieldokument für die Vorschau. Es wird nie gespeichert."""
    t, own = config.today(), kind == "eigen"
    c = Contact(company="Musterfirma GmbH", first_name="Erika", last_name="Muster", street="Musterstraße 12", zip="57223",
                city="Kreuztal", country="DE", number="1001", email="")
    cfg = core.settings(s)
    base = "angebot" if kind == "angebot" else "rechnung"
    d = Document(kind="formular" if own else "rechnung" if kind == "mahnung" else kind, form=f if own else None,
                 number=core.format_number((f.number_format if own and f else "") or cfg[f"fmt_{base}"], t.year, 42),
                 status="offen", doc_date=t if kind != "mahnung" else t - timedelta(30), contact=c, contact_id=0,
                 due_date=None if own or kind == "storno" else t + timedelta(14 if kind != "mahnung" else -16),
                 service_from=t - timedelta(2), service_to=None, title="Netzwerk erneuern", buyer_ref="", finalized_at=config.now(),
                 intro=cfg[f"intro_{base}"] if kind != "storno" else f"Hiermit storniere ich die Rechnung 0041 vom {t:%d.%m.%Y} vollständig.",
                 outro=cfg[f"outro_{base}"] if kind != "storno" else "",
                 fields_json=json.dumps({b["id"]: {"datum": str(t), "haken": "1"}.get(b["kind"], "Beispieltext") for b in forms.fields(lay)}))
    if own:
        d.intro, d.outro = "Hier steht die Einleitung, die du beim Ausfüllen eingibst.", "Hier steht der Schlusstext."
    sign = -1 if kind == "storno" else 1
    d.lines = [Line(pos=i, name=n, description=x, qty=str(q * sign), unit=u, price_cents=p, total_cents=round(q * p * sign))
               for i, (n, x, q, u, p) in enumerate((("Switch montieren", "24 Anschlüsse, im Serverschrank", 2, "Std", 7250),
                                                    ("Netzwerkkabel verlegen", "", 35, "m", 390)), 1)]
    d.total_cents = sum(x.total_cents for x in d.lines)
    return d


@router.post("/formulare/vorschau/{key}")
def preview(s: DB, user: Admin, form: Form, key: str):
    kind, f = _find(s, key)
    lay = forms.with_letterhead(s, forms.clean(_raw(form), kind))
    d = _sample(s, kind, f, lay)
    dun = None
    if kind == "mahnung":
        level = min(max(to_int(text(form, "level") or "1", "Stufe", 1, 3), 1), 3)
        dun = Dunning(level=level, day=config.today(), due_date=config.today() + timedelta(7), fee_cents=0 if level == 1 else 500)
    with s.no_autoflush:
        data = pdf.render(d, lay, invoices.seller_data(s), invoices.buyer_data(d.contact), dunning=dun)
    s.expunge_all()
    out = []
    for img in forms.pages(data, 1.6, 4):
        buf = io.BytesIO()
        img.save(buf, "PNG")
        out.append("data:image/png;base64," + base64.b64encode(buf.getvalue()).decode())
    return JSONResponse({"pages": out})


@router.get("/formulare/{key}")
def editor(request: Request, s: DB, user: Admin, key: str):
    kind, f = _find(s, key)
    return render(request, s, "form_edit.html", key=key, kind=kind, f=f, form_name=f.name if kind == "eigen" else forms.BUILTIN[kind],
                  data={"layout": json.loads(f.layout_json) if f else forms.default(kind),
                        "blocks": {t: {"title": v[0], "many": v[1], "required": t in forms.REQUIRED[kind]}
                                   for t, v in forms.BLOCKS.items() if t in forms.ALLOWED[kind]},
                        "columns": forms.COLUMNS, "fixedCols": kind != "eigen", "kinds": forms.FIELD_KINDS,
                        "mahntext": forms.MAHNTEXT},
                  FONTS=forms.FONTS, PLACEHOLDERS={k: v for k, v in forms.PLACEHOLDERS.items() if kind == "mahnung" or k not in ("offen", "frist")})


@router.post("/formulare/{key}")
def save(s: DB, user: Admin, form: Form, key: str):
    kind, f = _find(s, key)
    action = text(form, "action")
    if kind != "eigen" and action == "reset":
        if f:
            s.delete(f)
        core.audit(s, user.name, "zurückgesetzt", "formular", kind)
        return go(f"/formulare/{key}", "Formular auf Standard zurückgesetzt")
    if kind == "eigen" and action in ("archive", "delete"):
        if action == "delete":
            if s.scalar(select(Document.id).where(Document.form_id == f.id).limit(1)):
                raise UserError("Zu diesem Formular gibt es schon Dokumente. Du kannst es archivieren.")
            s.delete(f)
        else:
            f.archived = not f.archived
        core.audit(s, user.name, {"delete": "gelöscht", "archive": "archiviert" if f.archived else "wieder aktiv"}[action], "formular", f.name)
        return go("/formulare", "Formular gelöscht" if action == "delete" else "Formular archiviert" if f.archived else "Formular wieder aktiv")
    layout = json.dumps(forms.clean(_raw(form), kind), ensure_ascii=False)
    if kind == "eigen":
        f.name, f.number_format = _name(text(form, "name", 60)), core.check_format(text(form, "number_format", 60))
        taken = {core.settings(s)[k] for k in ("fmt_rechnung", "fmt_angebot")} | set(
            s.scalars(select(FormRow.number_format).where(FormRow.id != f.id, FormRow.key.is_(None))))
        if f.number_format in taken:
            raise UserError("Dieses Nummernformat ist schon vergeben. Bitte ein anderes Kürzel wählen.")
    elif not f:
        f = FormRow(key=kind, name=forms.BUILTIN[kind])
        s.add(f)
    f.layout_json = layout
    core.audit(s, user.name, "geändert", "formular", f.name)
    return go(f"/formulare/{key}", "Formular gespeichert")
