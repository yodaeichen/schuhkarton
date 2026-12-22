"""Live-Suche: die drei besten Treffer, während man tippt."""
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import func, or_, select

from .. import config
from ..models import Article, Contact, Document, Expense
from ..util import dmy, money
from ..web import DB, CurrentUser

router = APIRouter()
STATE = {"entwurf": "Entwurf", "offen": "offen", "bezahlt": "bezahlt", "überfällig": "überfällig", "storniert": "storniert",
         "angenommen": "angenommen", "abgelehnt": "abgelehnt", "abgelaufen": "abgelaufen", "gebucht": "gebucht"}


def score(q: str, *fields: str) -> int:
    """Höher ist besser: Nummer oder Name genau, dann Wortanfang, dann irgendwo."""
    best = 0
    for rank, f in enumerate(fields):
        f = (f or "").lower()
        weight = 3 if rank == 0 else 2 if rank == 1 else 1
        if f == q:
            best = max(best, 100 * weight)
        elif f.startswith(q):
            best = max(best, 60 * weight)
        elif any(w.startswith(q) for w in f.replace("-", " ").replace("/", " ").split()):
            best = max(best, 40 * weight)
        elif q in f:
            best = max(best, 15 * weight)
    return best


def _docs(s, q, kinds):
    like = f"%{q}%"
    rows = s.scalars(select(Document).join(Contact).where(Document.kind.in_(kinds), or_(
        func.lower(Document.number).like(like), func.lower(Document.title).like(like), func.lower(Contact.company).like(like),
        func.lower(Contact.first_name).like(like), func.lower(Contact.last_name).like(like))).limit(200))
    t = config.today()
    for d in rows:
        yield (score(q, d.number or "", d.contact.name, d.title), d.doc_date, {
            "url": f"/dokumente/{d.id}", "title": d.number or f"{d.label}, Entwurf",
            "sub": " – ".join(x for x in (d.contact.name, d.title) if x), "meta": f"{money(d.total_cents)}, {STATE.get(d.state(t), d.state(t))}"})


def _expenses(s, q):
    like = f"%{q}%"
    rows = s.scalars(select(Expense).where(Expense.status != "storniert", or_(*(func.lower(c).like(like) for c in (
        Expense.number, Expense.supplier, Expense.invoice_no, Expense.description, Expense.file_name)))).limit(200))
    for e in rows:
        yield (score(q, e.number or "", e.supplier, e.invoice_no, e.description, e.file_name), e.doc_date, {
            "url": f"/belege/{e.id}", "title": e.supplier or e.file_name or "Beleg",
            "sub": " – ".join(x for x in (e.number or "zu buchen", e.invoice_no, dmy(e.doc_date) if e.doc_date else "") if x),
            "meta": money(e.amount_cents)})


def _articles(s, q):
    like = f"%{q}%"
    for a in s.scalars(select(Article).where(~Article.archived, or_(func.lower(Article.name).like(like),
                                                                     func.lower(Article.description).like(like))).limit(200)):
        yield (score(q, a.name, "", a.description), None, {"url": f"/artikel#a{a.id}", "title": a.name,
               "sub": a.description[:80], "meta": f"{money(a.price_cents)} je {a.unit}"})


def _contacts(s, q):
    like = f"%{q}%"
    for c in s.scalars(select(Contact).where(~Contact.archived, or_(*(func.lower(x).like(like) for x in (
            Contact.company, Contact.first_name, Contact.last_name, Contact.number, Contact.email, Contact.city)))).limit(200)):
        yield (score(q, c.name, c.number, c.person, c.email, c.city), None, {
            "url": f"/kontakte/{c.id}", "title": c.name, "sub": " – ".join(x for x in (c.number, c.city, c.email) if x),
            "meta": {"kunde": "Kunde", "lieferant": "Lieferant"}.get(c.kind, "Kunde und Lieferant")})


AREAS = {"rechnungen": lambda s, q: _docs(s, q, ("rechnung", "storno")), "angebote": lambda s, q: _docs(s, q, ("angebot",)),
         "belege": _expenses, "artikel": _articles, "kontakte": _contacts}


@router.get("/suche/live")
def live(s: DB, user: CurrentUser, bereich: str, q: str = ""):
    q = q.strip().lower()[:80]
    if len(q) < 2 or bereich not in AREAS:
        return JSONResponse([])
    hits = sorted(AREAS[bereich](s, q), key=lambda h: (h[0], h[1] or config.today().replace(year=1)), reverse=True)
    return JSONResponse([h[2] for h in hits[:3]])
