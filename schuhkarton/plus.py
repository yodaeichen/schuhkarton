"""Erweiterungen.

Zusätzliche Funktionen liegen in eigenen Python-Paketen. Schuhkarton findet sie über den Einstiegspunkt
"schuhkarton.erweiterung". Sie sind für alle frei nutzbar, es gibt keine Lizenzschlüssel. Anleitung: ERWEITERUNGEN.md
"""
import json
import logging
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path

from fastapi import APIRouter, Depends

from .util import UserError

log = logging.getLogger("schuhkarton")
GROUP = "schuhkarton.erweiterung"


@dataclass
class Feature:
    key: str
    title: str
    text: str = ""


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

    def feature(self, key: str, title: str, text: str = "", paid: bool = False) -> None:
        """Funktion anmelden. paid stammt aus früheren Fassungen und wird nicht mehr beachtet."""
        if key in self.features:
            raise ValueError(f"Funktion {key} ist doppelt angemeldet")
        self.features[key] = Feature(key, title, text)

    def router(self, router: APIRouter, feature: str) -> None:
        """Seiten einbinden. Die Anmeldung wird vor jedem Aufruf geprüft."""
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
    """Ob eine Funktion da ist. Alle angemeldeten Funktionen sind frei."""
    return feature in registry.features


def require(feature: str):
    """Abhängigkeit für Seiten: nur mit Anmeldung."""
    from .web import DB, CurrentUser

    def check(s: DB, user: CurrentUser) -> None:
        if not unlocked(s, feature):
            raise UserError("Diese Erweiterung ist nicht installiert.")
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
