import os

from fastapi import APIRouter, Request
from sqlalchemy import delete, func, select

from ..models import LoginSession, User
from ..security import SESSION_DAYS, hash_password, open_session, throttle, token_hash, verify_password
from ..services import core
from ..util import UserError
from ..web import COOKIE, DB, Form, RawForm, go, render, text

router = APIRouter()


def _login(request: Request, s, user: User, url: str):
    r = go(url)
    r.set_cookie(COOKIE, open_session(s, user), max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                 secure=request.url.scheme == "https" or os.environ.get("SK_HTTPS") == "1")
    return r


def _empty(s) -> bool:
    return not s.scalar(select(func.count()).select_from(User))


@router.get("/anmelden")
def login_page(request: Request, s: DB):
    return go("/einrichten") if _empty(s) else render(request, s, "login.html")


@router.post("/anmelden")
def login(request: Request, s: DB, form: RawForm):
    email = text(form, "email", 200).lower()
    keys = (f"ip:{request.client.host if request.client else ''}", f"mail:{email}")
    throttle(*keys)
    u = s.scalar(select(User).where(func.lower(User.email) == email, User.active))
    if not verify_password(str(form.get("password", ""))[:500], u.password if u else None):
        throttle(*keys, fail=True)
        raise UserError("E-Mail-Adresse oder Passwort stimmt nicht.")
    return _login(request, s, u, "/")


@router.post("/abmelden")
def logout(request: Request, s: DB, form: Form):
    s.execute(delete(LoginSession).where(LoginSession.token_hash == token_hash(request.cookies.get(COOKIE, ""))))
    r = go("/anmelden")
    r.delete_cookie(COOKIE)
    return r


@router.get("/einrichten")
def setup_page(request: Request, s: DB):
    return render(request, s, "setup.html") if _empty(s) else go("/")


@router.post("/einrichten")
def setup(request: Request, s: DB, form: RawForm):
    if not _empty(s):
        raise UserError("Die Einrichtung ist bereits abgeschlossen.")
    name, email = text(form, "name", 100), text(form, "email", 200).lower()
    if not name or "@" not in email:
        raise UserError("Bitte Name und gültige E-Mail-Adresse angeben.")
    if form.get("password") != form.get("password2"):
        raise UserError("Die beiden Passwörter stimmen nicht überein.")
    u = User(name=name, email=email, password=hash_password(str(form.get("password", ""))[:500]), role="admin")
    s.add(u)
    s.flush()
    core.save_settings(s, {"owner": name, "company": text(form, "company", 200), "email": email})
    core.audit(s, name, "Einrichtung", "zugang", email)
    return _login(request, s, u, "/einstellungen")
