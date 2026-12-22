"""Suche: Live-Treffer beim Tippen, eingegrenzt auf einen Bereich oder über alles, und die Seite /suche."""
import re
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import exists, func, or_, select

from .. import config
from ..models import Article, Contact, Document, Expense, Line, Project
from ..services import core, paperless
from ..util import UserError, dmy, money
from ..web import DB, CurrentUser, render

router = APIRouter()
KIND = {"rechnung": "Rechnung", "storno": "Stornorechnung", "angebot": "Angebot"}


def score(q: str, *fields: str) -> int:
    """Höher ist besser: Nummer oder Name genau, dann Wortanfang, dann irgendwo. Spätere Felder zählen weniger."""
    best = 0
    for rank, f in enumerate(fields):
        f = (f or "").lower()
        weight = 3 if rank == 0 else 2 if rank == 1 else 1
        if f == q:
            best = max(best, 100 * weight)
        elif f.startswith(q):
            best = max(best, 60 * weight)
        elif any(w.startswith(q) for w in re.split(r"[\s\-/,.;:()]+", f)):
            best = max(best, 40 * weight)
        elif q in f:
            best = max(best, 15 * weight)
    return best


def snippet(q: str, text: str, width: int = 70) -> str:
    """Ausschnitt um die Fundstelle."""
    t = re.sub(r"\s+", " ", text or "")
    i = t.lower().find(q)
    if i < 0:
        return ""
    a, b = max(0, i - width // 2), min(len(t), i + len(q) + width // 2)
    return ("… " if a else "") + t[a:b] + (" …" if b < len(t) else "")


def doc_query(q: str, kinds):
    """Dokumente, in denen q irgendwo vorkommt: Nummer, Kunde, Betreff, Texte und Positionen."""
    like = f"%{q.lower()}%"
    in_lines = exists().where(Line.document_id == Document.id, or_(func.lower(Line.name).like(like),
                                                                   func.lower(Line.description).like(like)))
    return select(Document).join(Contact).where(Document.kind.in_(kinds), or_(
        *(func.lower(c).like(like) for c in (Document.number, Document.title, Document.intro, Document.outro,
                                              Document.buyer_ref, Contact.company, Contact.first_name, Contact.last_name)),
        in_lines))


def _docs(s, q, kinds, limit=200):
    t = config.today()
    for d in s.scalars(doc_query(q, kinds).limit(limit)):
        body = " ".join([d.intro, d.outro] + [f"{li.name} {li.description}" for li in d.lines])
        sc = score(q, d.number or "", d.contact.name, d.title) or score(q, "", "", body) // 2 or 5
        found = "" if score(q, d.number or "", d.contact.name, d.title) else snippet(q, body)
        yield (sc, d.doc_date, {"kind": KIND.get(d.kind, d.label), "url": f"/dokumente/{d.id}",
               "title": d.number or f"{d.label}, Entwurf",
               "sub": found or " – ".join(x for x in (d.contact.name, d.title) if x),
               "meta": f"{money(d.total_cents)}, {d.state(t)}"})


def _expenses(s, q, limit=200):
    like = f"%{q}%"
    rows = s.scalars(select(Expense).where(Expense.status != "storniert", or_(*(func.lower(c).like(like) for c in (
        Expense.number, Expense.supplier, Expense.invoice_no, Expense.description, Expense.file_name, Expense.category)))).limit(limit))
    for e in rows:
        yield (score(q, e.number or "", e.supplier, e.invoice_no, e.description, e.file_name) or 5, e.doc_date, {
            "kind": "Beleg", "url": f"/belege/{e.id}", "title": e.supplier or e.file_name or "Beleg",
            "sub": " – ".join(x for x in (e.number or "zu buchen", e.invoice_no, dmy(e.doc_date) if e.doc_date else "") if x),
            "meta": money(e.amount_cents)})


def _articles(s, q, limit=200):
    like = f"%{q}%"
    for a in s.scalars(select(Article).where(~Article.archived, or_(func.lower(Article.name).like(like),
                                                                     func.lower(Article.description).like(like))).limit(limit)):
        yield (score(q, a.name, "", a.description) or 5, None, {"kind": "Leistung", "url": f"/artikel#a{a.id}", "title": a.name,
               "sub": a.description[:80], "meta": f"{money(a.price_cents)} je {a.unit}"})


def _contacts(s, q, limit=200):
    like = f"%{q}%"
    cols = (Contact.company, Contact.first_name, Contact.last_name, Contact.number, Contact.email, Contact.city,
            Contact.street, Contact.phone, Contact.note)
    for c in s.scalars(select(Contact).where(~Contact.archived, or_(*(func.lower(x).like(like) for x in cols))).limit(limit)):
        yield (score(q, c.name, c.number, c.person, c.email, c.city) or 5, None, {
            "kind": "Kontakt", "url": f"/kontakte/{c.id}", "title": c.name,
            "sub": " – ".join(x for x in (c.number, c.city, c.email) if x) or snippet(q, c.note),
            "meta": {"kunde": "Kunde", "lieferant": "Lieferant"}.get(c.kind, "Kunde und Lieferant")})


def _projects(s, q, limit=200):
    like = f"%{q}%"
    for p in s.scalars(select(Project).where(or_(func.lower(Project.name).like(like), func.lower(Project.note).like(like))).limit(limit)):
        yield (score(q, p.name, "", p.note) or 5, None, {"kind": "Projekt", "url": f"/projekte/{p.id}", "title": p.name,
               "sub": p.contact.name if p.contact else "", "meta": "abgeschlossen" if p.done else "läuft"})


AREAS = {"rechnungen": lambda s, q, n=200: _docs(s, q, ("rechnung", "storno"), n),
         "angebote": lambda s, q, n=200: _docs(s, q, ("angebot",), n),
         "belege": _expenses, "artikel": _articles, "kontakte": _contacts, "projekte": _projects}
GROUPS = [("Rechnungen", "rechnungen", "/rechnungen"), ("Angebote", "angebote", "/angebote"), ("Belege", "belege", "/belege"),
          ("Kontakte", "kontakte", "/kontakte"), ("Projekte", "projekte", None), ("Leistungen", "artikel", "/artikel")]


def best(s, area: str, q: str, n: int) -> list:
    hits = sorted(AREAS[area](s, q), key=lambda h: (h[0], h[1] or config.today().replace(year=1)), reverse=True)
    return hits[:n]


@router.get("/suche/live")
def live(s: DB, user: CurrentUser, bereich: str, q: str = ""):
    q = q.strip().lower()[:80]
    if len(q) < 2 or (bereich not in AREAS and bereich != "alles"):
        return JSONResponse([])
    if bereich == "alles":
        hits = sorted((h for a in AREAS for h in best(s, a, q, 3)),
                      key=lambda h: (h[0], h[1] or config.today().replace(year=1)), reverse=True)[:5]
        out = [h[2] | {"meta": f"{h[2]['kind']}, {h[2]['meta']}"} for h in hits]
        out.append({"kind": "", "url": f"/suche?q={quote(q)}", "title": "Alle Treffer anzeigen", "sub": "", "meta": "auch im Text der Belege" if paperless.enabled(core.settings(s)) else ""})
        return JSONResponse(out)
    return JSONResponse([h[2] for h in best(s, bereich, q, 3)])


@router.get("/suche")
def page(request: Request, s: DB, user: CurrentUser, q: str = ""):
    term = q.strip().lower()[:80]
    groups, pl, pl_error = [], [], ""
    if len(term) >= 2:
        for title, area, url in GROUPS:
            hits = best(s, area, term, 10)
            if hits:
                groups.append({"title": title, "hits": [h[2] for h in hits], "more": f"{url}?q={quote(q)}" if url and len(hits) == 10 else ""})
        cfg = core.settings(s)
        if paperless.enabled(cfg):
            s.rollback()
            try:
                client = paperless.Client(cfg)
                found = client.search(q.strip()[:200], cfg["pl_storage"] if cfg["pl_scope"] else "")[:10]
                pl = [{"id": h["id"], "title": h.get("title") or "Ohne Titel", "created": str(h.get("created") or "")[:10],
                       "snippet": re.sub(r"<[^>]+>", "", (h.get("__search_hit__") or {}).get("highlights") or "")[:200]} for h in found]
            except UserError as e:
                pl_error = str(e)
    return render(request, s, "search.html", q=q, groups=groups, pl=pl, pl_error=pl_error,
                  pl_on=paperless.enabled(core.settings(s)), count=sum(len(g["hits"]) for g in groups) + len(pl))
