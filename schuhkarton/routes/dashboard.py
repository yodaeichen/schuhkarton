from fastapi import APIRouter, Request
from sqlalchemy import func, select

from .. import config
from ..models import BankTx, Document, Expense, TimeEntry
from ..services import core, reports
from ..web import DB, CurrentUser, render

router = APIRouter()


@router.get("/")
def home(request: Request, s: DB, user: CurrentUser):
    t, c = config.today(), core.settings(s)

    def count(model, *where):
        return s.scalar(select(func.count()).select_from(model).where(*where))
    docs = list(s.scalars(select(Document).where(Document.kind.in_(("rechnung", "storno")), Document.status == "offen")
                          .order_by(Document.due_date)))
    open_docs = [d for d in docs if d.open_cents > 0]
    overdue = [d for d in open_docs if d.due_date and d.due_date < t]
    todo = [
        (len(overdue), "Rechnung überfällig", "Rechnungen überfällig", "/rechnungen?status=überfällig", True),
        (sum(d.open_cents < 0 for d in docs), "Erstattung offen", "Erstattungen offen", "/rechnungen?status=erstattung offen", True),
        (count(Document, Document.kind == "rechnung", Document.status == "entwurf"), "Rechnungsentwurf",
         "Rechnungsentwürfe", "/rechnungen?status=entwurf", False),
        (count(Expense, Expense.status == "entwurf"), "Beleg noch nicht gebucht", "Belege noch nicht gebucht",
         "/belege?status=entwurf", False),
        (count(BankTx, BankTx.status == "offen"), "Bankumsatz nicht zugeordnet", "Bankumsätze nicht zugeordnet",
         "/bank", False),
    ]
    months = reports.months(s, t.year)
    missing = [label for key, label in (("street", "Anschrift"), ("iban", "IBAN")) if not c[key]]
    if not (c["tax_number"] or c["vat_id"]):
        missing.append("Steuernummer")
    return render(request, s, "dashboard.html", todo=[x for x in todo if x[0]], months=months,
                  peak=max([m["in"] for m in months] + [m["out"] for m in months] + [1]),
                  ku=reports.small_business(s), euer=reports.euer(s, t.year), missing=missing,
                  open_docs=open_docs[:6], open_sum=sum(d.open_cents for d in open_docs), year=t.year,
                  running=s.scalar(select(TimeEntry).where(TimeEntry.user_id == user.id,
                                                          TimeEntry.started_at.is_not(None))))
