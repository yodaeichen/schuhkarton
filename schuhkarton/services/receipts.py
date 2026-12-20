"""Nimmt Belegdateien an, egal ob hochgeladen, geteilt oder per E-Mail geschickt. Es entsteht immer ein Entwurf."""
import hashlib
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..models import Expense
from ..util import UserError
from . import core, einvoice


class Duplicate(UserError):
    """Die Datei ist schon vorhanden."""


def suffix(data: bytes) -> str:
    if data[:5] == b"%PDF-":
        return ".pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data.lstrip(b"\xef\xbb\xbf \r\n\t")[:1] == b"<" and b"Invoice" in data[:4000] or b"CreditNote" in data[:4000]:
        return ".xml"
    raise UserError("Erlaubt sind PDF, JPG, PNG und E-Rechnungen als XML.")


def add(s: Session, user: str, name: str, data: bytes, note: str = "") -> Expense:
    if len(data) > config.MAX_UPLOAD:
        raise UserError(f"{name} ist größer als {config.MAX_UPLOAD // 1024 // 1024} MB.")
    ext, sha = suffix(data), hashlib.sha256(data).hexdigest()
    dup = s.scalar(select(Expense).where(Expense.sha256 == sha, Expense.status != "storniert"))
    if dup:
        raise Duplicate(f"{name} ist schon vorhanden ({dup.number or 'noch nicht gebucht'}, {dup.supplier or 'ohne Lieferant'}).")
    folder = config.RECEIPTS / str(config.today().year)
    folder.mkdir(parents=True, exist_ok=True)
    stored = f"{secrets.token_hex(12)}{ext}"
    (folder / stored).write_bytes(data)
    e = Expense(file=f"belege/{folder.name}/{stored}", file_name=name[-150:], sha256=sha, description=note)
    info = einvoice.read(data, ext == ".pdf") if ext in (".pdf", ".xml") else None
    if info:
        e.supplier, e.invoice_no, e.doc_date = info["supplier"][:200], info["invoice_no"][:100], info["doc_date"]
        e.amount_cents, e.description = info["amount_cents"], info["description"] or note
    s.add(e)
    core.audit(s, user, "hochgeladen", "beleg", e.file_name, sha256=sha, e_rechnung=bool(info))
    return e
