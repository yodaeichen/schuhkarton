import logging
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError

from . import __version__, db, plus, proxy, theme
from .routes import (auth, bank, contacts, dashboard, documents, expenses, formulare, live, projects, reports, settings,
                     sicherheit)
from .services import paperless
from .services.core import settings as settings_of
from .services.invoices import run_recurring
from .util import UserError
from .web import ROOT, NeedLogin, NeedSecondFactor, templates

log = logging.getLogger("schuhkarton")


def _background(stop: threading.Event) -> None:
    """Legt stündlich fällige wiederkehrende Rechnungen als Entwurf an und startet Aufgaben der Erweiterungen."""
    due = pl_due = 0.0
    while True:
        now = time.monotonic()
        if now >= due:
            due = now + 3600
            try:
                with db.writer() as s:
                    run_recurring(s)
                    s.commit()
            except Exception:
                log.exception("Wiederkehrende Rechnungen: Lauf fehlgeschlagen")
        if now >= pl_due:
            pl_due = now + 120
            try:
                paperless.run()
            except Exception:
                log.exception("Paperless-ngx: Lauf fehlgeschlagen")
        plus.run_jobs(now)
        if stop.wait(30):
            return


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    with db.reader() as s:
        proxy.load(settings_of(s)["trusted_proxy"])
    stop = threading.Event()
    threading.Thread(target=_background, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="Schuhkarton", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
for module in (auth, dashboard, contacts, documents, formulare, expenses, bank, projects, reports, settings, sicherheit, live):
    app.include_router(module.router)
plus.load(app)


@app.get("/version")
def version():
    """Für den Hinweis auf eine neue Version in der installierten App."""
    return JSONResponse({"version": __version__})


@app.get("/manifest.webmanifest")
def manifest():
    with db.reader() as s:
        return JSONResponse(plus.manifest(s), media_type="application/manifest+json")


@app.middleware("http")
async def headers(request: Request, call_next):
    r = await call_next(request)
    r.headers.setdefault("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                         "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    if not request.url.path.startswith("/static"):
        r.headers.setdefault("Cache-Control", "no-store")
    return r


app.add_middleware(proxy.ProxyMiddleware)


def _fail(request: Request, message: str, status: int):
    if "application/json" in request.headers.get("accept", ""):  # Formulare senden per fetch, siehe app.js
        return JSONResponse({"error": message}, status)
    return templates.TemplateResponse(request, "error.html", {"message": message, "look": theme.DEFAULT, "look_css": ""}, status_code=status)


@app.exception_handler(UserError)
def user_error(request: Request, e: UserError):
    return _fail(request, str(e), 422)


@app.exception_handler(IntegrityError)
def integrity(request: Request, e: IntegrityError):
    log.warning("Abgelehnt: %s", e)
    return _fail(request, "Die Änderung wurde abgelehnt. Festgeschriebene Daten lassen sich nicht ändern.", 409)


@app.exception_handler(Exception)
def server_error(request: Request, _):  # die Einzelheiten landen trotzdem im Protokoll des Dienstes
    return _fail(request, "Auf dem Server ist ein Fehler aufgetreten. Einzelheiten zeigt: journalctl -u schuhkarton", 500)


@app.exception_handler(404)
def not_found(request: Request, _):
    return _fail(request, "Diese Seite gibt es nicht.", 404)


@app.exception_handler(NeedSecondFactor)
def need_second_factor(request: Request, _):
    if request.method != "GET" and "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"error": "Bitte richte zuerst unter „Sicherheit“ einen zweiten Faktor ein."}, 403)
    return RedirectResponse("/sicherheit", 303)


@app.exception_handler(NeedLogin)
def need_login(request: Request, _):
    if request.method != "GET" and "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"error": "Du bist abgemeldet. Bitte in einem neuen Tab anmelden und erneut senden."}, 401)
    return RedirectResponse("/anmelden", 303)
