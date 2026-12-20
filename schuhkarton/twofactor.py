"""Zweiter Faktor: Authenticator-App (TOTP nach RFC 6238), Code per E-Mail und Notfallcodes."""
import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from datetime import timedelta
from urllib.parse import quote

import segno
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import config
from .models import Challenge, TrustedDevice, User
from .security import throttle, token_hash
from .services import core, mail
from .util import UserError

CHALLENGE_MINUTES, TRUST_DAYS = 10, 30


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def _code(secret: str, step: int) -> str:
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    i = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[i:i + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def check_totp(secret: str, code: str, last: int) -> int | None:
    """Gibt den Zeitschritt zurück, wenn der Code passt. Jeder Code gilt nur einmal, eine Minute Abweichung ist erlaubt."""
    now = int(time.time()) // 30
    for step in (now, now - 1, now + 1):
        if step > last and hmac.compare_digest(_code(secret, step), code):
            return step
    return None


def qr(secret: str, email: str) -> str:
    uri = f"otpauth://totp/{quote(f'Schuhkarton:{email}')}?secret={secret}&issuer=Schuhkarton"
    return segno.make(uri, error="m", micro=False).svg_data_uri(scale=5, border=3, light="white")


def _normal(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def new_recovery(user: User) -> list[str]:
    """Erzeugt acht Notfallcodes. Gespeichert werden nur die Prüfsummen."""
    raw = [base64.b32encode(secrets.token_bytes(10)).decode() for _ in range(8)]
    user.recovery_json = json.dumps([token_hash(r) for r in raw])
    return ["-".join(r[i:i + 4] for i in range(0, 16, 4)) for r in raw]


def recovery_left(user: User) -> int:
    return len(json.loads(user.recovery_json or "[]"))


def challenge(s: Session, token: str, purpose: str) -> Challenge | None:
    c = s.get(Challenge, token_hash(token)) if token else None
    return c if c and c.purpose == purpose and c.expires > config.now() and c.user.active else None


def start(s: Session, user: User, purpose: str) -> tuple[str, Challenge]:
    s.execute(delete(Challenge).where(Challenge.expires < config.now()))
    token = secrets.token_urlsafe(32)
    c = Challenge(token_hash=token_hash(token), user=user, user_id=user.id, purpose=purpose,
                  expires=config.now() + timedelta(minutes=CHALLENGE_MINUTES))
    s.add(c)
    s.flush()
    return token, c


def send_code(s: Session, c: Challenge) -> None:
    """Schickt einen neuen Code an die Adresse des Zugangs, höchstens einen je Minute."""
    now = config.now()
    recent = s.scalar(select(Challenge.sent_at).where(Challenge.user_id == c.user_id, Challenge.sent_at.is_not(None))
                      .order_by(Challenge.sent_at.desc()).limit(1))
    if recent and now - recent < timedelta(minutes=1):
        if c.code_hash:
            raise UserError("Der Code ist schon unterwegs. Einen neuen gibt es nach einer Minute.")
        raise UserError("Bitte eine Minute warten, dann lässt sich ein neuer Code anfordern.")
    code, cfg, to = f"{secrets.randbelow(1_000_000):06d}", core.settings(s), c.user.email
    c.code_hash, c.sent_at = token_hash(f"{c.token_hash}{code}"), now
    s.commit()  # die Datenbank nicht sperren, während der Mailserver antwortet
    try:
        mail.send(cfg | {"smtp_bcc": ""}, to, "Dein Anmeldecode für Schuhkarton",
                  f"Dein Code lautet: {code}\n\nEr gilt {CHALLENGE_MINUTES} Minuten. Hast du dich nicht gerade angemeldet, "
                  "kennt jemand dein Passwort. Ändere es dann sofort.")
    except UserError:
        c.code_hash, c.sent_at = "", None
        s.commit()
        raise


def check(s: Session, user: User, code: str, c: Challenge | None = None) -> str:
    """Prüft App-Code, E-Mail-Code oder Notfallcode. Gibt das Verfahren zurück oder wirft UserError."""
    key, code = f"2fa:{user.id}", _normal(code)
    throttle(key)
    if len(code) == 6 and code.isdigit():
        if user.totp_secret and (step := check_totp(user.totp_secret, code, user.totp_last)):
            user.totp_last = step
            return "App"
        if c and c.code_hash and hmac.compare_digest(c.code_hash, token_hash(f"{c.token_hash}{code}")):
            c.code_hash = ""
            return "E-Mail"
    elif len(code) == 16:
        left = json.loads(user.recovery_json or "[]")
        if (h := token_hash(code)) in left:
            left.remove(h)
            user.recovery_json = json.dumps(left)
            return "Notfallcode"
    throttle(key, fail=True)
    raise UserError("Der Code stimmt nicht oder ist abgelaufen. Bei der App hilft es, den nächsten Code abzuwarten "
                    "und die Uhrzeit des Geräts zu prüfen.")


def trust(s: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    s.execute(delete(TrustedDevice).where(TrustedDevice.expires < config.now()))
    s.add(TrustedDevice(token_hash=token_hash(token), user_id=user.id, expires=config.now() + timedelta(days=TRUST_DAYS)))
    return token


def trusted(s: Session, user: User, token: str) -> bool:
    d = s.get(TrustedDevice, token_hash(token)) if token else None
    return bool(d and d.user_id == user.id and d.expires > config.now())


def forget_devices(s: Session, user_id: int) -> None:
    s.execute(delete(TrustedDevice).where(TrustedDevice.user_id == user_id))
    s.execute(delete(Challenge).where(Challenge.user_id == user_id))


def switch_off(s: Session, user: User) -> None:
    user.totp_secret = user.totp_pending = user.recovery_json = ""
    user.mail_2fa = False
    forget_devices(s, user.id)
