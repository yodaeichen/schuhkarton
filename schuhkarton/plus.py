"""Erweiterungen und Lizenzen.

Bezahlfunktionen liegen nicht in diesem Projekt, sondern in eigenen Python-Paketen. Schuhkarton findet sie über den
Einstiegspunkt "schuhkarton.erweiterung" und schaltet sie mit einem signierten Lizenzschlüssel frei. Geprüft wird nur
auf dem eigenen Server, es wird nichts übertragen. Anleitung: ERWEITERUNGEN.md
"""
import base64
import binascii
import json
import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from importlib.metadata import entry_points
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from fastapi import APIRouter, Depends

from . import config
from .util import UserError, dmy

log = logging.getLogger("schuhkarton")
GROUP, PREFIX, GRACE_DAYS = "schuhkarton.erweiterung", "SK1", 14


@dataclass(frozen=True)
class License:
    id: str
    name: str
    features: tuple[str, ...]  # ("*",) = alle
    until: date | None = None  # None = unbefristet

    @property
    def state(self) -> str:
        today = config.today()
        if not self.until or today <= self.until:
            return "gültig"
        return "Nachfrist" if today <= self.until + timedelta(GRACE_DAYS) else "abgelaufen"

    def allows(self, feature: str) -> bool:
        return self.state != "abgelaufen" and ("*" in self.features or feature in self.features)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(private: Ed25519PrivateKey, lic: License) -> str:
    """Stellt einen Lizenzschlüssel aus. Wird nur von werkzeuge/lizenz.py benutzt."""
    body = _b64(json.dumps({"id": lic.id, "name": lic.name, "features": lic.features,
                            "until": lic.until.isoformat() if lic.until else None}, ensure_ascii=False).encode())
    return f"{PREFIX}.{body}.{_b64(private.sign(f'{PREFIX}.{body}'.encode()))}"


def read(key: str, public_hex: str | None = None) -> License:
    """Prüft die Signatur und liest den Schlüssel. Wirft UserError, wenn er nicht passt."""
    public_hex = config.LICENSE_PUBLIC_KEY if public_hex is None else public_hex
    if not public_hex:
        raise UserError("In dieser Version ist noch kein Prüfschlüssel für Lizenzen hinterlegt.")
    key = "".join(key.split())
    if len(key) == 64 and all(c in "0123456789abcdef" for c in key.lower()):
        raise UserError("Das ist der öffentliche Prüfschlüssel, keine Lizenz. Eine Lizenz beginnt mit SK1 und wird mit "
                        "„lizenz.py ausstellen“ erzeugt.")
    try:
        prefix, body, sig = key.split(".")
        if prefix != PREFIX:
            raise ValueError
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_hex)).verify(_unb64(sig), f"{prefix}.{body}".encode())
        d = json.loads(_unb64(body))
        return License(d["id"], d["name"], tuple(d["features"]), date.fromisoformat(d["until"]) if d["until"] else None)
    except (InvalidSignature, ValueError, KeyError, TypeError, binascii.Error):
        raise UserError("Der Lizenzschlüssel ist nicht gültig. Bitte vollständig einfügen.") from None


def current(s) -> License | None:
    from .services.core import settings
    key = settings(s)["license_key"]
    try:
        return read(key) if key else None
    except UserError:
        return None


# ------------------------------------------------------------------ Erweiterungen

@dataclass
class Feature:
    key: str
    title: str
    text: str = ""
    paid: bool = True


@dataclass
class Registry:
    """Was eine Erweiterung anmelden darf."""
    app: object = None
    features: dict[str, Feature] = field(default_factory=dict)
    menu: list[tuple[str, str, str]] = field(default_factory=list)  # (Adresse, Text, Funktion)
    pages: list[tuple[str, str, str]] = field(default_factory=list)     # Seiten unter Einstellungen
    actions: list[tuple[str, str, str]] = field(default_factory=list)   # Knöpfe auf der Übersicht, nur Handy und Tablet
    heads: list[tuple[object, str]] = field(default_factory=list)       # (fn(s) -> HTML für den Kopf, Funktion)
    manifests: list[tuple[object, str]] = field(default_factory=list)   # (fn(s, manifest), Funktion)
    jobs: list[list] = field(default_factory=list)                      # [fn, Abstand in Sekunden, Funktion, nächster Lauf]

    def feature(self, key: str, title: str, text: str = "", paid: bool = True) -> None:
        if key in self.features:
            raise ValueError(f"Funktion {key} ist doppelt angemeldet")
        self.features[key] = Feature(key, title, text, paid)

    def router(self, router: APIRouter, feature: str) -> None:
        """Seiten einbinden. Anmeldung und Lizenz werden vor jedem Aufruf geprüft."""
        self.app.include_router(router, dependencies=[Depends(require(feature), scope="function")])

    def link(self, url: str, text: str, feature: str) -> None:
        self.menu.append((url, text, feature))

    def public(self, router: APIRouter) -> None:
        """Seiten ohne Anmeldung, zum Beispiel Symbole und Skripte. Die Erweiterung prüft selbst mit unlocked()."""
        self.app.include_router(router)

    def settings_page(self, url: str, text: str, feature: str) -> None:
        self.pages.append((url, text, feature))

    def action(self, url: str, text: str, feature: str) -> None:
        self.actions.append((url, text, feature))

    def setting(self, key: str, default: str = "") -> None:
        from .services.core import DEFAULTS
        DEFAULTS.setdefault(key, default)

    def head(self, fn, feature: str) -> None:
        self.heads.append((fn, feature))

    def manifest(self, fn, feature: str) -> None:
        self.manifests.append((fn, feature))

    def job(self, fn, minutes: int, feature: str) -> None:
        """Regelmäßige Aufgabe. fn() öffnet ihre Datenbank-Sitzungen selbst."""
        self.jobs.append([fn, minutes * 60, feature, 0.0])

    def templates(self, folder: Path) -> None:
        from jinja2 import ChoiceLoader, FileSystemLoader

        from .web import templates
        templates.env.loader = ChoiceLoader([templates.env.loader, FileSystemLoader(folder)])


registry = Registry()


def unlocked(s, feature: str) -> bool:
    f = registry.features.get(feature)
    if not f:
        return False
    if not f.paid:
        return True
    lic = current(s)
    return bool(lic and lic.allows(feature))


def require(feature: str):
    """Abhängigkeit für Seiten: nur mit Anmeldung und passender Lizenz."""
    from .web import DB, CurrentUser

    def check(s: DB, user: CurrentUser) -> None:
        if not unlocked(s, feature):
            title = registry.features[feature].title if feature in registry.features else feature
            lic = current(s)
            if lic and lic.state == "abgelaufen":
                raise UserError(f"„{title}“ ist gesperrt, weil die Lizenz am {dmy(lic.until)} abgelaufen ist. "
                                "Deine Daten bleiben erhalten.")
            raise UserError(f"„{title}“ ist eine Funktion für Unterstützer. Wie du sie freischaltest, steht unter "
                            "Einstellungen, Erweiterungen.")
    return check


def menu(s, kind: str = "menu") -> list[tuple[str, str]]:
    return [(url, text) for url, text, feature in getattr(registry, kind) if unlocked(s, feature)]


def head(s) -> str:
    return "".join(fn(s) for fn, feature in registry.heads if unlocked(s, feature))


def manifest(s) -> dict:
    m = json.loads((Path(__file__).parent / "static" / "manifest.webmanifest").read_text("utf-8"))
    for fn, feature in registry.manifests:
        if unlocked(s, feature):
            fn(s, m)
    return m


def run_jobs(now: float) -> None:
    """Führt fällige Aufgaben aus. Ein Fehler in einer hält die anderen nicht auf."""
    from . import db
    for job in registry.jobs:
        fn, every, feature, due = job
        if now < due:
            continue
        job[3] = now + every
        try:
            with db.reader() as s:
                ok = unlocked(s, feature)
            if ok:
                fn()
        except Exception:
            log.exception("Aufgabe der Erweiterung %s fehlgeschlagen", feature)


def load(app) -> None:
    """Bindet alle installierten Erweiterungen ein. Eine fehlerhafte darf das Programm nicht aufhalten."""
    registry.app = app
    for ep in entry_points(group=GROUP):
        try:
            ep.load()(registry)
            log.info("Erweiterung geladen: %s", ep.name)
        except Exception:
            log.exception("Erweiterung %s konnte nicht geladen werden", ep.name)
