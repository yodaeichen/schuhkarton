from fastapi import APIRouter, Request

from .. import twofactor
from ..security import throttle, verify_password
from ..services import core
from ..util import UserError
from ..web import DB, Admin, CurrentUser, Form, go, is_https, render, text

router = APIRouter()
SETUP, CODES = "sk_2fa_setup", "sk_codes"


def _password(user, form) -> None:
    key = f"pw:{user.id}"
    throttle(key)
    if not verify_password(str(form.get("password", ""))[:500], user.password):
        throttle(key, fail=True)
        raise UserError("Das Passwort stimmt nicht.")


def _proxy(request: Request) -> str:
    """IP des Reverse Proxy, wenn ihm noch nicht vertraut wird. Dann zählt die Anmeldebremse alle Besucher zusammen."""
    chain = [x.strip() for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
    host = request.client.host if request.client else ""
    return host if chain and host not in chain else ""


def _finish(request: Request, s, user, message: str):
    """Nach dem ersten Verfahren die Notfallcodes zeigen. Sie reisen zwei Minuten in einem Cookie nur für diese Seite."""
    if twofactor.recovery_left(user):
        return go("/sicherheit", message)
    codes = twofactor.new_recovery(user)
    r = go("/sicherheit/codes", message)
    r.set_cookie(CODES, ".".join(codes), max_age=120, httponly=True, samesite="strict", secure=is_https(request), path="/sicherheit/codes")
    return r


@router.get("/sicherheit")
def page(request: Request, s: DB, user: CurrentUser):
    return render(request, s, "security.html", left=twofactor.recovery_left(user), proxy=_proxy(request) if user.role == "admin" else "")


@router.post("/sicherheit/app")
def app_start(s: DB, user: CurrentUser, form: Form):
    _password(user, form)
    user.totp_pending = twofactor.new_secret()
    return go("/sicherheit/app")


@router.get("/sicherheit/app")
def app_page(request: Request, s: DB, user: CurrentUser):
    if not user.totp_pending:
        return go("/sicherheit")
    return render(request, s, "security_app.html", qr=twofactor.qr(user.totp_pending, user.email),
                  secret=" ".join(user.totp_pending[i:i + 4] for i in range(0, 32, 4)))


@router.post("/sicherheit/app/bestaetigen")
def app_confirm(request: Request, s: DB, user: CurrentUser, form: Form):
    key = f"2fa:{user.id}"
    throttle(key)
    step = twofactor.check_totp(user.totp_pending, text(form, "code", 20).replace(" ", ""), 0) if user.totp_pending else None
    if not step:
        throttle(key, fail=True)
        raise UserError("Der Code stimmt nicht. Bitte den aktuellen Code aus der App eingeben und die Uhrzeit des Handys prüfen.")
    user.totp_secret, user.totp_pending, user.totp_last = user.totp_pending, "", step
    core.audit(s, user.name, "Authenticator-App eingerichtet", "zugang", user.email)
    return _finish(request, s, user, "Authenticator-App eingerichtet")


@router.post("/sicherheit/mail")
def mail_start(request: Request, s: DB, user: CurrentUser, form: Form):
    _password(user, form)
    token, c = twofactor.start(s, user, "einrichten")
    twofactor.send_code(s, c)
    r = go("/sicherheit/mail")
    r.set_cookie(SETUP, token, max_age=600, httponly=True, samesite="lax", secure=is_https(request))
    return r


@router.get("/sicherheit/mail")
def mail_page(request: Request, s: DB, user: CurrentUser):
    if not twofactor.challenge(s, request.cookies.get(SETUP, ""), "einrichten"):
        return go("/sicherheit")
    return render(request, s, "security_mail.html")


@router.post("/sicherheit/mail/bestaetigen")
def mail_confirm(request: Request, s: DB, user: CurrentUser, form: Form):
    c = twofactor.challenge(s, request.cookies.get(SETUP, ""), "einrichten")
    if not c or c.user_id != user.id:
        raise UserError("Der Code ist abgelaufen. Bitte die Einrichtung neu beginnen.")
    if twofactor.check(s, user, text(form, "code", 20), c) != "E-Mail":
        raise UserError("Bitte den Code aus der E-Mail eingeben.")
    s.delete(c)
    user.mail_2fa = True
    core.audit(s, user.name, "Code per E-Mail eingerichtet", "zugang", user.email)
    return _finish(request, s, user, "Code per E-Mail eingerichtet")


@router.get("/sicherheit/codes")
def codes_page(request: Request, s: DB, user: CurrentUser):
    codes = request.cookies.get(CODES, "")
    return render(request, s, "security_codes.html", codes=codes.split(".")) if codes else go("/sicherheit")


@router.post("/sicherheit/codes")
def codes_new(request: Request, s: DB, user: CurrentUser, form: Form):
    _password(user, form)
    if not user.has_2fa:
        raise UserError("Notfallcodes gibt es erst mit einem zweiten Faktor.")
    user.recovery_json = ""
    core.audit(s, user.name, "neue Notfallcodes", "zugang", user.email)
    return _finish(request, s, user, "Die alten Notfallcodes gelten nicht mehr")


@router.post("/sicherheit/aus")
def off(s: DB, user: CurrentUser, form: Form):
    _password(user, form)
    which = text(form, "which")
    if which == "app" and user.totp_secret:
        if twofactor.check(s, user, text(form, "code", 40)) not in ("App", "Notfallcode"):
            raise UserError("Bitte einen Code aus der App oder einen Notfallcode eingeben.")
        user.totp_secret = user.totp_pending = ""
    elif which == "mail" and user.mail_2fa:
        user.mail_2fa = False
    else:
        raise UserError("Dieses Verfahren ist nicht eingerichtet.")
    twofactor.forget_devices(s, user.id)
    if not user.has_2fa:
        twofactor.switch_off(s, user)
    core.audit(s, user.name, "zweiter Faktor entfernt", "zugang", user.email, verfahren="App" if which == "app" else "E-Mail")
    return go("/sicherheit", "Verfahren entfernt")


@router.post("/sicherheit/geraete")
def devices(s: DB, user: CurrentUser, form: Form):
    twofactor.forget_devices(s, user.id)
    core.audit(s, user.name, "vertraute Geräte vergessen", "zugang", user.email)
    return go("/sicherheit", "Alle Geräte fragen beim nächsten Anmelden wieder nach dem Code")


@router.post("/sicherheit/pflicht")
def require(s: DB, user: Admin, form: Form):
    on = bool(form.get("require_2fa"))
    if on and not user.has_2fa:
        raise UserError("Bitte zuerst für deinen eigenen Zugang einen zweiten Faktor einrichten.")
    core.save_settings(s, {"require_2fa": "1" if on else ""})
    core.audit(s, user.name, "zweiter Faktor Pflicht" if on else "zweiter Faktor freiwillig", "einstellungen")
    return go("/sicherheit", "Gilt ab sofort für alle Zugänge" if on else "Zweiter Faktor ist freiwillig")
