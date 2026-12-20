import logging

from fastapi import APIRouter, Request
from sqlalchemy import delete, func, select

from .. import twofactor
from ..models import LoginSession, User
from ..security import SESSION_DAYS, hash_password, open_session, throttle, token_hash, verify_password
from ..services import core
from ..util import UserError
from ..web import COOKIE, DB, Form, RawForm, go, is_https, render, text

router = APIRouter()
log = logging.getLogger("schuhkarton")
PENDING, TRUST = "sk_2fa", "sk_trust"


def _login(request: Request, s, user: User, url: str):
    r = go(url)
    r.set_cookie(COOKIE, open_session(s, user), max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                 secure=is_https(request))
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
    if not u.has_2fa or twofactor.trusted(s, u, request.cookies.get(TRUST, "")):
        return _login(request, s, u, "/")
    token, c = twofactor.start(s, u, "anmelden")
    r = go("/anmelden/code")
    r.set_cookie(PENDING, token, max_age=twofactor.CHALLENGE_MINUTES * 60, httponly=True, samesite="lax", secure=is_https(request))
    if not u.totp_secret:  # ohne App sofort den Code schicken
        try:
            twofactor.send_code(s, c)
        except UserError as e:
            log.warning("Anmeldecode für %s nicht verschickt: %s", u.email, e)
    return r


def _pending(request: Request, s):
    c = twofactor.challenge(s, request.cookies.get(PENDING, ""), "anmelden")
    if not c:
        raise UserError("Die Anmeldung ist abgelaufen. Bitte von vorn beginnen.")
    return c


@router.get("/anmelden/code")
def code_page(request: Request, s: DB):
    c = twofactor.challenge(s, request.cookies.get(PENDING, ""), "anmelden")
    if not c:
        return go("/anmelden")
    name, _, domain = c.user.email.partition("@")
    return render(request, s, "login_code.html", app=bool(c.user.totp_secret), mail=c.user.mail_2fa, sent=bool(c.code_hash),
                  address=f"{name[:2]}…@{domain}", days=twofactor.TRUST_DAYS)


@router.post("/anmelden/code")
def code(request: Request, s: DB, form: RawForm):
    c = _pending(request, s)
    u = c.user
    how = twofactor.check(s, u, text(form, "code", 40), c)
    s.delete(c)
    if how == "Notfallcode":
        core.audit(s, u.name, "mit Notfallcode angemeldet", "zugang", u.email, uebrig=twofactor.recovery_left(u))
    r = _login(request, s, u, "/sicherheit" if how == "Notfallcode" else "/")
    r.delete_cookie(PENDING)
    if form.get("trust"):
        r.set_cookie(TRUST, twofactor.trust(s, u), max_age=twofactor.TRUST_DAYS * 86400, httponly=True, samesite="lax",
                     secure=is_https(request))
    return r


@router.post("/anmelden/code/mail")
def code_by_mail(request: Request, s: DB, form: RawForm):
    c = _pending(request, s)
    if not c.user.mail_2fa:
        raise UserError("Für diesen Zugang ist der Code per E-Mail nicht eingerichtet.")
    twofactor.send_code(s, c)
    return go("/anmelden/code", "Code verschickt")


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
