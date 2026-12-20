"""PDF-Erzeugung mit WeasyPrint (PDF/A-3b, Schriften eingebettet)."""
import base64
import json
from pathlib import Path

import segno
from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

from .. import config
from ..util import day, dmy, money, qty
from . import forms

ROOT = Path(__file__).resolve().parent.parent
_env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
_env.filters |= {"money": money, "dmy": dmy, "qty": qty, "day": lambda t: dmy(day(t))}


def girocode(seller: dict, amount_cents: int, text: str) -> str:
    """EPC-QR-Code für Banking-Apps als SVG-Data-URI."""
    if not seller["iban"] or amount_cents <= 0:
        return ""
    payload = "\n".join(["BCD", "002", "1", "SCT", seller["bic"].replace(" ", ""), seller["name"][:70],
                         seller["iban"].replace(" ", ""), f"EUR{amount_cents // 100}.{amount_cents % 100:02d}",
                         "", "", text[:140]])
    return segno.make(payload, error="m", micro=False, encoding="utf-8").svg_data_uri(scale=3, border=0)


def _logo(seller: dict) -> str:
    return _image(seller.get("logo"))


def _image(name: str | None) -> str:
    f = config.DATA / name if name else None
    if not f or not f.is_file():
        return ""
    mime = "image/png" if f.suffix == ".png" else "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(f.read_bytes()).decode()}"


def render(doc, layout: dict, seller: dict | None = None, buyer: dict | None = None, dunning=None) -> bytes:
    seller = seller or json.loads(doc.seller_json)
    buyer = buyer or json.loads(doc.buyer_json)
    qr = ""
    if dunning:
        qr = girocode(seller, doc.open_cents + dunning.fee_cents, doc.number)
    elif doc.kind == "rechnung" and doc.number:
        qr = girocode(seller, doc.total_cents, doc.number)
    values = json.loads(doc.fields_json or "{}")
    html = _env.get_template("pdf.html").render(
        doc=doc, s=seller, b=buyer, dunning=dunning, qr=qr, st=layout["style"], blocks=layout["blocks"], values=values,
        accent=layout["style"]["accent"] or seller["accent"], label="Mahnung" if dunning else doc.label,
        logo="" if layout["style"]["logo"] == "ohne" else _logo(seller),
        sheets=[_image(n) for n in layout.get("sheets", []) if n],
        fill=lambda t: forms.fill(t, doc, seller, buyer, dunning))
    return HTML(string=html, base_url=str(ROOT / "static") + "/").write_pdf(pdf_variant="pdf/a-3b")
