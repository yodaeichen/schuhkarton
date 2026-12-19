"""Beispiel für eine Bezahlfunktion: Jahresvergleich der EÜR."""
from pathlib import Path

from fastapi import APIRouter, Request

from schuhkarton import config
from schuhkarton.services import reports
from schuhkarton.web import DB, CurrentUser, render

router = APIRouter()


@router.get("/jahresvergleich")
def page(request: Request, s: DB, user: CurrentUser):
    year = config.today().year
    return render(request, s, "jahresvergleich.html", rows=[reports.euer(s, y) for y in range(year, year - 5, -1)])


def register(r) -> None:
    r.feature("jahresvergleich", "Jahresvergleich", "Einnahmen, Ausgaben und Gewinn der letzten fünf Jahre")
    r.templates(Path(__file__).parent / "templates")
    r.router(router, "jahresvergleich")
    r.link("/jahresvergleich", "Jahresvergleich", "jahresvergleich")
