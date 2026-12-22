"""Gemeinsames für alle Seiten: Datenbank-Sitzung, Anmeldung, Formularprüfung, Vorlagen."""
import hmac
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from . import __version__, config, db, plus, theme
from .models import LoginSession, User
from .security import token_hash
from .services import core
from .services.invoices import DUNNING, LABEL
from .services.reports import CATEGORIES
from .util import UserError, dmy, hours, money, plain, qty

ROOT = Path(__file__).resolve().parent
COOKIE = "sk_session"
SAFE = ("GET", "HEAD")
ROLES = {"admin": "Verwaltung (alles)", "bearbeiten": "Bearbeiten", "lesen": "Nur lesen (Steuerberater)"}

templates = Jinja2Templates(directory=ROOT / "templates")
templates.env.filters |= {"money": money, "plain": plain, "dmy": dmy, "qty": qty, "hours": hours}
templates.env.globals |= {"version": __version__, "REPO_URL": config.REPO_URL, "SPONSOR_URL": config.SPONSOR_URL,
                          "LABEL": LABEL, "DUNNING": DUNNING, "CATEGORIES": CATEGORIES, "today": config.today, "now": config.now,
                          "ROLES": ROLES}
_macros = templates.env.get_template("macros.html").module
templates.env.globals |= {"stamp": _macros.stamp, "field": _macros.field}


class NeedLogin(Exception):
    pass


class NeedSecondFactor(Exception):
    """Die Verwaltung verlangt einen zweiten Faktor, der Zugang hat aber noch keinen."""


def is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


def _db(request: Request):
    with (db.reader() if request.method in SAFE else db.writer()) as s:
        try:
            yield s
            s.commit()
        except BaseException:
            s.rollback()
            raise


# scope="function": Der Commit passiert, bevor die Antwort zum Browser geht.
DB = Annotated[Session, Depends(_db, scope="function")]


def _user(request: Request, s: DB) -> User:
    row = s.get(LoginSession, token_hash(request.cookies.get(COOKIE, "")))
    if not row or row.expires < config.now() or not row.user.active:
        raise NeedLogin
    request.state.user, request.state.csrf = row.user, row.csrf
    if (not row.user.has_2fa and not request.url.path.startswith(("/sicherheit", "/abmelden", "/logo"))
            and core.settings(s)["require_2fa"]):
        raise NeedSecondFactor
    if request.method not in SAFE and row.user.role == "lesen" and request.url.path not in (
            "/abmelden", "/einstellungen/aussehen", "/einstellungen/passwort") and not request.url.path.startswith("/sicherheit"):
        raise UserError("Dein Zugang darf nur lesen.")
    return row.user


CurrentUser = Annotated[User, Depends(_user, scope="function")]


def _admin(user: CurrentUser) -> User:
    if user.role != "admin":
        raise UserError("Das darf nur ein Zugang mit der Rolle Verwaltung.")
    return user


Admin = Annotated[User, Depends(_admin, scope="function")]


async def _raw_form(request: Request) -> FormData:
    if int(request.headers.get("content-length") or 0) > config.MAX_UPLOAD * 3:
        raise UserError("Die Dateien sind zu groß.")
    return await request.form(max_files=50, max_fields=3000)


RawForm = Annotated[FormData, Depends(_raw_form)]


def _form(request: Request, user: CurrentUser, form: RawForm) -> FormData:
    if not hmac.compare_digest(str(form.get("_csrf", "")), request.state.csrf):
        raise UserError("Die Seite ist abgelaufen. Bitte neu laden und noch einmal versuchen.")
    return form


Form = Annotated[FormData, Depends(_form, scope="function")]


def render(request: Request, s: Session, name: str, **ctx):
    user = getattr(request.state, "user", None)
    cfg = core.settings(s)
    look = theme.parse((user.look if user else "") or cfg["look"])
    return templates.TemplateResponse(request, name, {
        "look": look, "look_css": theme.css(look), "user": user, "csrf": getattr(request.state, "csrf", ""), "cfg": cfg,
        "can_write": bool(user) and user.role != "lesen", "extras": plus.menu(s) if user else [], "head_extra": plus.head(s),
        "extra_pages": plus.menu(s, "pages") if user else [], "actions": plus.menu(s, "actions") if user else [],
        "open_receipts": _open_receipts(s) if user else 0, **ctx})


def _open_receipts(s: Session) -> int:
    from .models import Expense
    return s.scalar(select(func.count()).select_from(Expense).where(Expense.status == "entwurf")) or 0


def go(url: str, message: str = "") -> RedirectResponse:
    r = RedirectResponse(url, status_code=303)
    if message:
        r.set_cookie("sk_flash", quote(message), max_age=30, samesite="lax")
    return r


def get_or_error(s: Session, model, id_: int):
    obj = s.get(model, id_)
    if obj is None:
        raise UserError("Der Eintrag wurde nicht gefunden.")
    return obj


def text(form: FormData, key: str, limit: int = 4000) -> str:
    v = form.get(key)
    return v.strip().replace("\r\n", "\n")[:limit] if isinstance(v, str) else ""


def to_int(value, label: str = "Auswahl", lo: int = 0, hi: int = 2**31) -> int:
    try:
        n = int(str(value).strip())
    except ValueError:
        raise UserError(f"{label}: Bitte eine ganze Zahl angeben.") from None
    if not lo <= n <= hi:
        raise UserError(f"{label}: Erlaubt ist {lo} bis {hi}.")
    return n


MIME = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".xml": "text/plain; charset=utf-8"}


def send_file(rel: str, name: str, download: bool = False) -> FileResponse:
    path = (config.DATA / rel).resolve()
    if not rel or not path.is_relative_to(config.DATA) or not path.is_file():
        raise UserError("Die Datei ist nicht vorhanden.")
    return FileResponse(path, media_type=MIME.get(path.suffix, "application/octet-stream"), filename=name,
                        content_disposition_type="attachment" if download else "inline")
