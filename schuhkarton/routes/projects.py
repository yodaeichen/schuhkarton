from fastapi import APIRouter, Request
from sqlalchemy import select

from .. import config
from ..models import Contact, Document, Project, TimeEntry
from ..services import core, invoices
from ..util import UserError, cents, day, minutes
from ..web import DB, CurrentUser, Form, get_or_error, go, render, text, to_int

router = APIRouter()


def _running(s, user):
    return s.scalar(select(TimeEntry).where(TimeEntry.user_id == user.id, TimeEntry.started_at.is_not(None)))


def _open(p: Project) -> list[TimeEntry]:
    return [t for t in p.times if t.billable and not t.document_id and not t.started_at]


@router.get("/projekte")
def index(request: Request, s: DB, user: CurrentUser, fertig: bool = False):
    rows = list(s.scalars(select(Project).where(Project.done == fertig).order_by(Project.name)))
    return render(request, s, "projects.html", fertig=fertig, running=_running(s, user),
                  rows=[(p, sum(t.minutes for t in p.times), sum(t.minutes for t in _open(p))) for p in rows])


@router.get("/projekte/{id_}")
def show(request: Request, s: DB, user: CurrentUser, id_: int):
    if id_:
        p = get_or_error(s, Project, id_)
    else:
        h = core.settings(s)["hourly"]
        p = Project(name="", hourly_cents=cents(h) if h else 0, budget_minutes=0, done=False, note="")
    return render(request, s, "project.html", p=p, running=_running(s, user),
                  contacts=sorted(s.scalars(select(Contact).where(~Contact.archived)), key=lambda c: c.name.lower()),
                  spent=sum(t.minutes for t in p.times), open_min=sum(t.minutes for t in _open(p)) if id_ else 0,
                  docs=list(s.scalars(select(Document).where(Document.project_id == id_))) if id_ else [])


@router.post("/projekte/{id_}")
def save(s: DB, user: CurrentUser, form: Form, id_: int):
    p = get_or_error(s, Project, id_) if id_ else Project()
    p.name, p.note, p.done = text(form, "name", 200), text(form, "note"), bool(form.get("done"))
    if not p.name or not text(form, "contact_id"):
        raise UserError("Bitte Namen und Kunden angeben.")
    contact = get_or_error(s, Contact, to_int(text(form, "contact_id")))
    if id_ and contact.id != p.contact_id and s.scalar(select(Document.id).where(Document.project_id == id_).limit(1)):
        raise UserError("Zum Projekt gibt es schon Dokumente. Der Kunde lässt sich nicht mehr ändern.")
    p.contact = contact
    p.hourly_cents = cents(text(form, "hourly") or "0", "Stundensatz")
    p.budget_minutes = minutes(text(form, "budget")) if text(form, "budget") else 0
    s.add(p)
    s.flush()
    return go(f"/projekte/{p.id}", "Projekt gespeichert")


@router.post("/projekte/{id_}/zeit")
def add_time(s: DB, user: CurrentUser, form: Form, id_: int):
    p = get_or_error(s, Project, id_)
    s.add(TimeEntry(project_id=p.id, user_id=user.id, day=day(text(form, "day"), "Datum", True),
                    minutes=minutes(text(form, "duration")), text=text(form, "text"),
                    billable=bool(form.get("billable"))))
    return go(f"/projekte/{id_}", "Zeit eingetragen")


@router.post("/projekte/{id_}/start")
def start(s: DB, user: CurrentUser, form: Form, id_: int):
    if _running(s, user):
        raise UserError("Es läuft schon eine Stoppuhr. Bitte zuerst anhalten.")
    p = get_or_error(s, Project, id_)
    s.add(TimeEntry(project_id=p.id, user_id=user.id, day=config.today(), started_at=config.now(),
                    text=text(form, "text")))
    return go(f"/projekte/{id_}", "Stoppuhr läuft")


@router.post("/zeiten/stopp")
def stop(s: DB, user: CurrentUser, form: Form):
    t = _running(s, user)
    if not t:
        raise UserError("Es läuft keine Stoppuhr.")
    t.minutes = max(1, round((config.now() - t.started_at).total_seconds() / 60))
    t.started_at, t.text = None, text(form, "text") or t.text
    return go(f"/projekte/{t.project_id}", "Zeit gespeichert")


@router.post("/zeiten/{id_}/loeschen")
def delete(s: DB, user: CurrentUser, form: Form, id_: int):
    t = get_or_error(s, TimeEntry, id_)
    if t.document_id:
        raise UserError("Abgerechnete Zeiten lassen sich nicht löschen.")
    if t.user_id != user.id and user.role != "admin":
        raise UserError("Du kannst nur eigene Zeiten löschen.")
    s.delete(t)
    return go(f"/projekte/{t.project_id}", "Zeit gelöscht")


@router.post("/projekte/{id_}/abrechnen")
def bill(s: DB, user: CurrentUser, form: Form, id_: int):
    p = get_or_error(s, Project, id_)
    d = invoices.invoice_from_times(s, p, _open(p))
    return go(f"/dokumente/{d.id}", "Rechnungsentwurf aus den offenen Zeiten angelegt")
