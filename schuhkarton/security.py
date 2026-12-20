"""Passwörter, Sitzungen, Bremse gegen Durchprobieren."""
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from . import config
from .models import LoginSession, User
from .util import UserError

SESSION_DAYS = 14
_fails: dict[str, deque] = defaultdict(deque)


def hash_password(pw: str) -> str:
    if len(pw) < 10:
        raise UserError("Das Passwort braucht mindestens 10 Zeichen.")
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_scrypt(pw, salt).hex()}"


def _scrypt(pw: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pw.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)


_DUMMY = f"scrypt${'00' * 16}${'00' * 64}"


def verify_password(pw: str, stored: str | None) -> bool:
    _, salt, want = (stored or _DUMMY).split("$")  # auch ohne Treffer rechnen: gleiche Antwortzeit
    return hmac.compare_digest(_scrypt(pw, bytes.fromhex(salt)).hex(), want) and stored is not None


def throttle(*keys: str, fail: bool = False) -> None:
    """Höchstens 8 Fehlversuche je Schlüssel in 10 Minuten."""
    t = time.monotonic()
    for k in keys:
        q = _fails[k]
        while q and q[0] < t - 600:
            q.popleft()
        if fail:
            q.append(t)
        elif len(q) >= 8:
            raise UserError("Zu viele Fehlversuche. Bitte in 10 Minuten erneut versuchen.")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(s: Session, user: User) -> str:
    s.execute(delete(LoginSession).where(LoginSession.expires < config.now()))
    token = secrets.token_urlsafe(32)
    s.add(LoginSession(token_hash=token_hash(token), user_id=user.id, csrf=secrets.token_urlsafe(24),
                       expires=config.now() + timedelta(days=SESSION_DAYS)))
    return token


def close_sessions(s: Session, user_id: int) -> None:
    """Meldet den Zugang überall ab und vergisst vertraute Geräte."""
    from .twofactor import forget_devices
    forget_devices(s, user_id)
    s.execute(delete(LoginSession).where(LoginSession.user_id == user_id))
