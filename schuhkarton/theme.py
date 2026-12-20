"""Farbschemata der Oberfläche. Jeder Zugang wählt selbst, die Verwaltung legt die Vorgabe fest."""
import json
import re

from .util import UserError

THEMES = {"schuhkarton": "Schuhkarton", "mbit": "MB-IT", "schiefer": "Schiefer", "eigen": "Eigene Farben"}
MODES = {"auto": "Wie das Gerät", "hell": "Hell", "dunkel": "Dunkel"}
DEFAULT = {"theme": "schuhkarton", "mode": "auto", "box": "#0f3f46", "accent": "#0f5c63"}


def parse(raw: str) -> dict:
    try:
        return DEFAULT | {k: v for k, v in json.loads(raw).items() if k in DEFAULT}
    except (ValueError, AttributeError):
        return dict(DEFAULT)


def check(theme: str, mode: str, box: str, accent: str) -> str:
    if theme not in THEMES or mode not in MODES:
        raise UserError("Bitte ein Farbschema auswählen.")
    for c in (box, accent):
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", c):
            raise UserError("Farben bitte im Format #1B5FA8 angeben.")
    return json.dumps({"theme": theme, "mode": mode, "box": box.lower(), "accent": accent.lower()})


def _rgb(h: str) -> list[float]:
    return [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]


def _lum(h: str) -> float:
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in _rgb(h)]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    x, y = sorted((_lum(a), _lum(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def _mix(a: str, b: str, t: float) -> str:
    return "#" + "".join(f"{round((x + (y - x) * t) * 255):02x}" for x, y in zip(_rgb(a), _rgb(b), strict=True))


def readable(color: str, on: str, toward: str) -> str:
    """Verschiebt eine Farbe so weit, bis Text darin auf dem Untergrund gut lesbar ist."""
    for i in range(21):
        c = _mix(color, toward, i / 20)
        if contrast(c, on) >= 4.5:
            return c
    return toward


def css(look: dict) -> str:
    """Variablen für „Eigene Farben“. Die anderen Schemata stehen in app.css."""
    if look["theme"] != "eigen":
        return ""

    def text_on(c):
        return "#ffffff" if contrast(c, "#ffffff") >= 4.5 else "#101619" if contrast(c, "#101619") >= 4.5 else "#ffffff"
    light, dark = readable(look["accent"], "#f2f3f4", "#000000"), readable(look["accent"], "#1d2327", "#ffffff")
    dark_box = _mix(look["box"], "#000000", 0.35)
    return (f":root{{--lbox:{look['box']};--lonbox:{text_on(look['box'])};--laccent:{light};--lonaccent:{text_on(light)};"
            f"--dbox:{dark_box};--donbox:{text_on(dark_box)};--daccent:{dark};--donaccent:{text_on(dark)}}}")
