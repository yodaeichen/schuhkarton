"""Formulare: Aufbau und Aussehen der PDFs. Jedes Formular besteht aus Einstellungen und einer Liste von Bausteinen."""
import hashlib
import io
import json
import re
import threading
from copy import deepcopy

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..models import Document, Form
from ..util import UserError, dmy, money
from .core import settings

BUILTIN = {"angebot": "Angebot", "rechnung": "Rechnung", "storno": "Stornorechnung", "mahnung": "Mahnung"}
# Baustein: (Bezeichnung, mehrfach erlaubt)
BLOCKS = {
    "titel": ("Überschrift und Betreff", False), "einleitung": ("Einleitung", False), "positionen": ("Positionen", False),
    "hinweis19": ("Hinweis zu § 19 UStG", False), "schluss": ("Schlusstext", False), "qr": ("QR-Code zum Bezahlen", False),
    "mahntext": ("Mahntexte", False), "forderung": ("Offener Betrag", False),
    "text": ("Eigener Text", True), "feld": ("Eingabefeld", True), "unterschrift": ("Unterschriften", True),
    "linie": ("Trennlinie", True), "abstand": ("Abstand", True), "umbruch": ("Neue Seite", True),
}
FIELD_KINDS = {"text": "Kurzer Text", "lang": "Langer Text", "datum": "Datum", "haken": "Ankreuzfeld"}
COLUMNS = {"pos": "Nummer", "menge": "Menge", "preis": "Einzelpreis", "gesamt": "Gesamt"}
FONTS = {"barlow": "Barlow", "plex": "IBM Plex Sans mit Archivo"}
PLACEHOLDERS = {"nummer": "Nummer", "datum": "Datum", "faellig": "Fälligkeit oder Gültigkeit", "betrag": "Gesamtbetrag",
                "kunde": "Name des Kunden", "betreff": "Betreff", "leistung": "Leistungszeitraum", "firma": "Deine Firma",
                "inhaber": "Inhaber", "offen": "Offener Betrag", "frist": "Zahlungsfrist der Mahnung"}
# Ohne diese Bausteine wäre das Dokument unvollständig
REQUIRED = {"rechnung": ("titel", "positionen", "hinweis19"), "storno": ("titel", "einleitung", "positionen", "hinweis19"),
            "angebot": ("titel", "positionen"), "mahnung": ("titel", "mahntext", "forderung"), "eigen": ("titel",)}
ALLOWED = {
    "rechnung": set(BLOCKS) - {"mahntext", "forderung"}, "angebot": set(BLOCKS) - {"mahntext", "forderung", "qr"},
    "storno": set(BLOCKS) - {"mahntext", "forderung", "qr", "feld"},
    "mahnung": {"titel", "mahntext", "forderung", "qr", "text", "unterschrift", "linie", "abstand", "umbruch"},
    "eigen": set(BLOCKS) - {"mahntext", "forderung", "qr"},
}
STYLE = {"font": "barlow", "size": 10, "accent": "", "logo": "rechts", "logo_mm": 22, "table": "linien", "footer": True,
         "marks": False, "letterhead": False, "bottom_mm": 34}
MAHNTEXT = [
    "Guten Tag,\n\ndie Rechnung {nummer} vom {datum} war am {faellig} fällig und ist noch nicht vollständig bezahlt. Sicher ist "
    "das im Alltag untergegangen. Bitte überweisen Sie den offenen Betrag bis zum {frist}.\n\nHat sich Ihre Zahlung mit diesem "
    "Schreiben überschnitten, betrachten Sie es bitte als gegenstandslos.",
    "Guten Tag,\n\ntrotz unserer Erinnerung ist die Rechnung {nummer} vom {datum} noch offen. Sie war am {faellig} fällig. Bitte "
    "überweisen Sie den offenen Betrag bis spätestens {frist}.",
    "Guten Tag,\n\ntrotz mehrfacher Erinnerung ist die Rechnung {nummer} vom {datum} noch offen. Sie war am {faellig} fällig. "
    "Bitte überweisen Sie den offenen Betrag bis spätestens {frist}. Nach Ablauf dieser Frist behalten wir uns weitere "
    "rechtliche Schritte vor.",
]


def _blocks(*types) -> list[dict]:
    return [{"type": t} if isinstance(t, str) else t for t in types]


POS = {"type": "positionen", "cols": ["pos", "menge", "preis", "gesamt"]}
DEFAULT_BLOCKS = {
    "rechnung": _blocks("titel", "einleitung", POS, "hinweis19", "schluss", "qr"),
    "angebot": _blocks("titel", "einleitung", POS, "hinweis19", "schluss"),
    "storno": _blocks("titel", "einleitung", POS, "hinweis19", "schluss"),
    "mahnung": _blocks("titel", {"type": "mahntext", "texts": MAHNTEXT}, "forderung", "qr"),
}
SIGN = {"type": "unterschrift", "left": "Ort, Datum", "right": "Unterschrift Kunde"}


def _f(id_: str, label: str, kind: str = "text") -> dict:
    return {"type": "feld", "id": id_, "label": label, "kind": kind}


STARTERS = {
    "lieferschein": ("Lieferschein", "LS", _blocks("titel", "einleitung", {"type": "positionen", "cols": ["pos", "menge"]},
                                                   "schluss", {"type": "text", "text": "Ware vollständig und in einwandfreiem Zustand erhalten."}, SIGN)),
    "auftrag": ("Auftragsbestätigung", "AB", _blocks("titel", "einleitung", POS, "hinweis19", "schluss")),
    "protokoll": ("Wartungsprotokoll", "WP", _blocks("titel", _f("anlage", "Anlage oder Gerät"), _f("ort", "Standort"),
                                                     _f("arbeiten", "Durchgeführte Arbeiten", "lang"), _f("maengel", "Festgestellte Mängel", "lang"),
                                                     _f("sicherung", "Datensicherung geprüft", "haken"), _f("updates", "Updates eingespielt", "haken"),
                                                     _f("naechste", "Nächster Termin", "datum"), SIGN)),
    "leer": ("Neues Formular", "F", _blocks("titel", "einleitung", "schluss")),
}


def family(kind: str) -> str:
    return kind if kind in BUILTIN else "eigen"


def default(kind: str) -> dict:
    return {"style": dict(STYLE), "blocks": deepcopy(DEFAULT_BLOCKS.get(kind) or _blocks("titel", "einleitung", "schluss"))}


def clean(raw, kind: str) -> dict:
    """Übernimmt nur bekannte Angaben in erlaubten Grenzen und prüft die Pflichtbausteine."""
    fam = family(kind)
    if not isinstance(raw, dict) or not isinstance(raw.get("blocks"), list) or not isinstance(raw.get("style"), dict):
        raise UserError("Das Formular konnte nicht gelesen werden.")
    st, style = raw["style"], dict(STYLE)

    def num(v, lo, hi, d):
        try:
            return min(hi, max(lo, int(v)))
        except (TypeError, ValueError):
            return d

    def txt(v, n):
        return v.strip().replace("\r\n", "\n")[:n] if isinstance(v, str) else ""
    style["font"] = st.get("font") if st.get("font") in FONTS else "barlow"
    style["size"], style["logo_mm"] = num(st.get("size"), 9, 12, 10), num(st.get("logo_mm"), 8, 30, 22)
    style["bottom_mm"] = num(st.get("bottom_mm"), 15, 60, 34)
    style["accent"] = st["accent"] if re.fullmatch(r"#[0-9a-fA-F]{6}", str(st.get("accent"))) else ""
    style["logo"] = st.get("logo") if st.get("logo") in ("links", "mitte", "rechts", "ohne") else "rechts"
    style["table"] = st.get("table") if st.get("table") in ("linien", "streifen", "schlicht") else "linien"
    for k in ("footer", "marks", "letterhead"):
        style[k] = bool(st.get(k))
    out, seen, ids = [], set(), set()
    for b in raw["blocks"][:60]:
        t = b.get("type") if isinstance(b, dict) else None
        if t not in ALLOWED[fam] or (t in seen and not BLOCKS[t][1]):
            continue
        seen.add(t)
        n = {"type": t}
        if t == "titel":
            n["text"] = txt(b.get("text"), 120)
        elif t == "text":
            n["text"] = txt(b.get("text"), 5000)
            n["bold"], n["small"] = bool(b.get("bold")), bool(b.get("small"))
        elif t == "positionen":
            cols = b.get("cols") if isinstance(b.get("cols"), list) else []
            n["cols"] = [c for c in COLUMNS if c in cols]
            if fam != "eigen":  # Menge, Preis und Summe gehören auf jede Rechnung
                n["cols"] = [c for c in COLUMNS if c != "pos" or "pos" in cols]
        elif t == "feld":
            n["label"] = txt(b.get("label"), 120)
            n["kind"] = b.get("kind") if b.get("kind") in FIELD_KINDS else "text"
            n["id"] = b["id"] if re.fullmatch(r"[a-z0-9]{1,20}", str(b.get("id"))) else ""
            if not n["label"]:
                raise UserError("Jedes Eingabefeld braucht eine Bezeichnung.")
            if not n["id"] or n["id"] in ids:
                n["id"] = hashlib.sha256(f"{len(out)}{n['label']}{len(ids)}".encode()).hexdigest()[:10]
            ids.add(n["id"])
        elif t == "unterschrift":
            n["left"], n["right"] = txt(b.get("left"), 80), txt(b.get("right"), 80)
        elif t == "abstand":
            n["mm"] = num(b.get("mm"), 2, 100, 10)
        elif t == "mahntext":
            texts = b.get("texts") if isinstance(b.get("texts"), list) else []
            n["texts"] = [(txt(texts[i], 3000) if i < len(texts) else "") or MAHNTEXT[i] for i in range(3)]
        out.append(n)
    missing = [BLOCKS[t][0] for t in REQUIRED[fam] if t not in seen]
    if missing:
        raise UserError("Dieser Baustein ist hier Pflicht: " + ", ".join(missing) + ".")
    return {"style": style, "blocks": out}


def row(s: Session, kind: str) -> Form | None:
    return s.scalar(select(Form).where(Form.key == kind))


def layout(s: Session, doc=None, kind: str = "") -> dict:
    """Gültiger Aufbau für ein Dokument oder eine Dokumentart, samt Briefpapier."""
    f = doc.form if doc is not None and doc.kind == "formular" else row(s, kind or doc.kind)
    lay = json.loads(f.layout_json) if f else default(kind or doc.kind)
    return with_letterhead(s, lay)


def with_letterhead(s: Session, lay: dict) -> dict:
    c = settings(s)
    lay["sheets"] = [c["letterhead1"], c["letterhead2"]] if lay["style"]["letterhead"] and c["letterhead1"] else []
    return lay


def block(lay: dict, type_: str) -> dict | None:
    return next((b for b in lay["blocks"] if b["type"] == type_), None)


def fields(lay: dict) -> list[dict]:
    return [b for b in lay["blocks"] if b["type"] == "feld"]


def fill(text: str, doc: Document, seller: dict, buyer: dict, dunning=None) -> str:
    a, b = doc.service_from or doc.service_to, doc.service_to or doc.service_from
    v = {"nummer": doc.number or "Entwurf", "datum": dmy(doc.doc_date), "faellig": dmy(doc.due_date),
         "betrag": money(doc.total_cents), "kunde": buyer["name"], "betreff": doc.title or "",
         "leistung": dmy(a) if a == b else f"{dmy(a)} bis {dmy(b)}", "firma": seller["name"], "inhaber": seller["owner"],
         "offen": money(doc.open_cents + (dunning.fee_cents if dunning else 0)),
         "frist": dmy(dunning.due_date) if dunning else ""}
    return re.sub(r"\{(\w+)\}", lambda m: v.get(m[1], m[0]), text)


# ------------------------------------------------------------------ Briefpapier und Vorschau

_pdfium = threading.Lock()  # PDFium verträgt keine gleichzeitigen Aufrufe


def pages(pdf: bytes, scale: float, limit: int) -> list:
    """Seiten eines PDFs als Bilder (Pillow)."""
    import pypdfium2
    with _pdfium:
        doc = pypdfium2.PdfDocument(pdf)
        try:
            return [doc[i].render(scale=scale).to_pil().convert("RGB") for i in range(min(len(doc), limit))]
        finally:
            doc.close()


def store_letterhead(data: bytes) -> list[str]:
    """Wandelt Briefpapier (PDF, PNG, JPG) in Seitenhintergründe um. Seite 2 gilt für alle Folgeseiten."""
    from PIL import Image
    try:
        if data[:5] == b"%PDF-":
            imgs = pages(data, 200 / 72, 2)
        else:
            img = Image.open(io.BytesIO(data), formats=["PNG", "JPEG"])
            if img.width * img.height > 40_000_000:
                raise UserError("Das Bild ist zu groß. Für A4 reichen 1654 × 2339 Punkte.")
            img = img.convert("RGBA")
            base = Image.new("RGB", img.size, "white")
            base.paste(img, mask=img.getchannel("A"))
            imgs = [base]
    except UserError:
        raise
    except Exception:
        raise UserError("Die Datei konnte nicht gelesen werden. Erlaubt sind PDF, PNG und JPG.") from None
    if not imgs or not 1.35 < imgs[0].height / imgs[0].width < 1.48:
        raise UserError("Das Briefpapier muss A4 im Hochformat sein.")
    folder = config.DATA / "briefpapier"
    folder.mkdir(exist_ok=True)
    names = []
    for img in imgs:
        if img.width > 1700:
            img = img.resize((1654, 2339))
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        ext = "png"
        if buf.tell() > 900_000:  # Fotos und Verläufe
            buf, ext = io.BytesIO(), "jpg"
            img.save(buf, "JPEG", quality=90)
        name = f"briefpapier/{hashlib.sha256(buf.getvalue()).hexdigest()[:16]}.{ext}"
        (config.DATA / name).write_bytes(buf.getvalue())
        names.append(name)
    return (names + [""])[:2]
