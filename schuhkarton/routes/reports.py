import csv
import io

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from starlette.background import BackgroundTask

from .. import config
from ..models import Audit
from ..services import core, export, reports
from ..util import UserError, plain
from ..web import DB, Admin, CurrentUser, render

router = APIRouter()


@router.get("/auswertung")
def page(request: Request, s: DB, user: CurrentUser, jahr: int = 0):
    year = jahr or config.today().year
    if not 2000 <= year <= 2100:
        raise UserError("Dieses Jahr wird nicht unterstützt.")
    return render(request, s, "reports.html", r=reports.euer(s, year), ku=reports.small_business(s, year),
                  months=reports.months(s, year))


@router.get("/auswertung/euer.csv")
def euer_csv(s: DB, user: CurrentUser, jahr: int):
    r, buf = reports.euer(s, jahr), io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Position", "Betrag", "davon abziehbar"])
    w.writerow(["Betriebseinnahmen als umsatzsteuerlicher Kleinunternehmer", plain(r["invoices"]), ""])
    w.writerow(["Sonstige Betriebseinnahmen", plain(r["other"]), ""])
    for _, label, gross, net in r["rows"]:
        w.writerow([label, plain(gross), plain(net)])
    w.writerow(["Summe Betriebsausgaben", "", plain(r["costs"])])
    w.writerow(["Gewinn oder Verlust", plain(r["profit"]), ""])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="EUER-{jahr}.csv"'})


@router.get("/export.zip")
def full_export(s: DB, user: CurrentUser):
    f = export.build(s, with_db=False)
    return FileResponse(f, filename=f"schuhkarton-export-{config.today()}.zip", media_type="application/zip",
                        background=BackgroundTask(f.unlink, missing_ok=True))


@router.get("/sicherung.zip")
def backup(s: DB, user: Admin):
    f = export.build(s, with_db=True)
    return FileResponse(f, filename=f"schuhkarton-sicherung-{config.today()}.zip", media_type="application/zip",
                        background=BackgroundTask(f.unlink, missing_ok=True))


@router.get("/protokoll")
def audit_log(request: Request, s: DB, user: CurrentUser, seite: int = 1):
    n = 100
    rows = list(s.scalars(select(Audit).order_by(Audit.id.desc()).offset((max(seite, 1) - 1) * n).limit(n + 1)))
    return render(request, s, "audit.html", rows=rows[:n], more=len(rows) > n, seite=max(seite, 1),
                  broken=core.verify_audit(s))
