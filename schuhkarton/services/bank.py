"""Kontoauszüge einlesen (CSV der gängigen Banken, CAMT.053) und Zuordnungen vorschlagen."""
import csv
import hashlib
import io
import re
import zipfile
from collections import Counter as Count

from lxml import etree
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import BankTx, Document, Expense
from ..util import UserError, cents, day

COLUMNS = {
    "day": ("buchungstag", "buchungsdatum", "buchung", "datum", "valutadatum", "wertstellung"),
    "amount": ("betrag", "betrag (eur)", "betrag (€)", "umsatz", "betrag eur", "amount (eur)", "betrag in eur"),
    "name": ("beguenstigter/zahlungspflichtiger", "begünstigter/zahlungspflichtiger", "name zahlungsbeteiligter",
             "auftraggeber/empfänger", "zahlungsempfänger*in", "zahlungsempfänger", "auftraggeber / begünstigter",
             "name", "empfänger", "partner name", "payee"),
    "purpose": ("verwendungszweck", "buchungstext", "referenz", "payment reference", "vorgang/verwendungszweck"),
}


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def parse_csv(data: bytes) -> list[tuple]:
    text = _decode(data)
    delim = ";" if text.count(";") >= text.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    for i, head in enumerate(rows[:40]):  # viele Banken schreiben erst ein paar Zeilen Vorspann
        low = [h.strip().lower() for h in head]
        idx = {f: next((low.index(n) for n in names if n in low), None) for f, names in COLUMNS.items()}
        if idx["day"] is not None and idx["amount"] is not None:
            break
    else:
        raise UserError("In der Datei wurden keine Spalten für Datum und Betrag gefunden. "
                        "Bitte den CSV- oder CAMT-Export der Bank verwenden.")
    out = []
    for r in rows[i + 1:]:
        if len(r) <= max(idx["day"], idx["amount"]) or not r[idx["amount"]].strip():
            continue
        try:
            d, a = day(r[idx["day"]]), cents(r[idx["amount"]])
        except UserError:
            continue  # Summenzeilen am Ende
        if d:
            get = lambda f: r[idx[f]].strip() if idx[f] is not None and idx[f] < len(r) else ""  # noqa: E731
            out.append((d, a, get("name"), get("purpose")))
    if not out:
        raise UserError("Die Datei enthält keine lesbaren Umsätze.")
    return out


def parse_camt(data: bytes) -> list[tuple]:
    try:
        root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        raise UserError("Die CAMT-Datei ist beschädigt.") from None

    def txt(node, path):
        hit = node.xpath("/".join(f"*[local-name()='{p}']" for p in path.split("/")))
        return (hit[0].text or "").strip() if hit else ""
    out = []
    for n in root.xpath("//*[local-name()='Ntry']"):
        credit = txt(n, "CdtDbtInd") == "CRDT"
        d = day((txt(n, "BookgDt/Dt") or txt(n, "BookgDt/DtTm"))[:10], "Buchungstag", True)
        who = "Dbtr" if credit else "Cdtr"
        tx = n.xpath(".//*[local-name()='TxDtls']")
        name = (txt(tx[0], f"RltdPties/{who}/Nm") or txt(tx[0], f"RltdPties/{who}/Pty/Nm")) if tx else ""
        purpose = " ".join(e.text or "" for e in n.xpath(".//*[local-name()='Ustrd']"))
        amount = cents(txt(n, "Amt"))
        out.append((d, amount if credit else -amount, name, purpose or txt(n, "AddtlNtryInf")))
    if not out:
        raise UserError("Die CAMT-Datei enthält keine Umsätze.")
    return out


def parse(data: bytes) -> list[tuple]:
    if data[:2] == b"PK":  # Banken liefern CAMT oft als ZIP
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = [i for i in z.infolist() if i.filename.lower().endswith((".xml", ".csv"))]
            if sum(i.file_size for i in infos) > 50_000_000 or len(infos) > 400:
                raise UserError("Die ZIP-Datei ist zu groß.")
            return [t for i in infos for t in parse(z.read(i))]
    return parse_camt(data) if data.lstrip(b"\xef\xbb\xbf \r\n\t")[:1] == b"<" else parse_csv(data)


def store(s: Session, account_id: int, txs: list[tuple]) -> tuple[int, int]:
    """Speichert neue Umsätze. Überlappende Auszüge sind kein Problem."""
    seen, new = Count(), 0
    for t in txs:
        words = re.sub(r"\s", "", t[2] + t[3])
        base = f"{account_id}|{t[0]}|{t[1]}|{words}"
        seen[base] += 1  # zwei gleiche Umsätze am selben Tag bleiben zwei
        fp = hashlib.sha256(f"{base}|{seen[base]}".encode()).hexdigest()
        if s.scalar(select(BankTx.id).where(BankTx.fingerprint == fp)):
            continue
        s.add(BankTx(account_id=account_id, day=t[0], amount_cents=t[1], name=t[2], purpose=t[3], fingerprint=fp))
        s.flush()
        new += 1
    return new, len(txs) - new


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]", "", t.lower())


def suggest(tx: BankTx, docs: list[Document], expenses: list[Expense]) -> list[tuple[int, str, object]]:
    """Sortierte Vorschläge: (Punkte, 'doc'|'exp', Objekt)"""
    hay, name, out = _norm(tx.purpose), _norm(tx.name), []
    for d in docs:
        if (tx.amount_cents > 0) != (d.open_cents > 0):
            continue
        p = 60 * (_norm(d.number) in hay) + 30 * (d.open_cents == tx.amount_cents)
        p += 10 * any(len(w) > 3 and _norm(w) in name for w in re.split(r"\W+", d.contact.name))
        if p >= 30:
            out.append((p, "doc", d))
    for e in expenses:
        if (e.amount_cents if e.kind == "einnahme" else -e.amount_cents) != tx.amount_cents:
            continue
        p = 30 + 60 * bool(e.invoice_no and len(e.invoice_no) > 3 and _norm(e.invoice_no) in hay)
        p += 10 * any(len(w) > 3 and _norm(w) in name for w in re.split(r"\W+", e.supplier))
        out.append((p, "exp", e))
    return sorted(out, key=lambda x: -x[0])[:4]
