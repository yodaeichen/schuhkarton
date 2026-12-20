"""Gesamtexport: alle Daten als CSV, alle Dateien, Datenbankkopie. Für Steuerberater, Prüfung, Umzug."""
import csv
import io
import tempfile
import zipfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import __version__, config
from ..db import snapshot
from ..models import (Article, Audit, BankTx, Contact, Document, Dunning, Expense, Form, Line, Payment, Project, TimeEntry)
from ..util import csv_cell, plain
from .core import verify_audit

README = """Schuhkarton {version}, Export vom {now}

daten/       Alle Tabellen als CSV (UTF-8, Semikolon, Beträge in Euro)
archiv/      Festgeschriebene Angebote, Rechnungen und Mahnungen im Original
belege/      Eingangsbelege im Original
{db}
Prüfsummen: document.sha256 und expense.sha256 sind die SHA-256-Werte der Dateien.
Änderungsprotokoll (audit.csv): Jeder Eintrag enthält den Hash des vorigen. Prüfung beim Export: {chain}
"""


def table(s: Session, model) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    cols = [c.key for c in model.__table__.columns]
    w.writerow([c.removesuffix("_cents") for c in cols])
    for o in s.scalars(select(model).order_by(model.id)):
        w.writerow([plain(getattr(o, c)) if c.endswith("_cents") else csv_cell(getattr(o, c)) for c in cols])
    return "\ufeff" + buf.getvalue()


def build(s: Session, with_db: bool) -> Path:
    """Schreibt das ZIP in eine temporäre Datei. Mit Datenbank ist es zugleich ein vollständiges Backup."""
    out = Path(tempfile.mkstemp(suffix=".zip", dir=config.DATA)[1])
    bad = verify_audit(s)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for m in (Contact, Article, Project, TimeEntry, Form, Document, Line, Payment, Dunning, Expense, BankTx, Audit):
            z.writestr(f"daten/{m.__tablename__}.csv", table(s, m))
        for folder in (config.ARCHIVE, config.RECEIPTS):
            for f in sorted(folder.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(config.DATA))
        if with_db:
            with tempfile.TemporaryDirectory(dir=config.DATA) as tmp:
                snapshot(Path(tmp) / "db")
                z.write(Path(tmp) / "db", config.DB_FILE.name)
            for f in [*config.DATA.glob("logo.*"), *config.DATA.glob("briefpapier/*")]:
                z.write(f, f.relative_to(config.DATA))
        z.writestr("LIESMICH.txt", README.format(
            version=__version__, now=config.now(),
            db="schuhkarton.db  Datenbank (enthält Zugangsdaten, sicher verwahren)\n" if with_db else "",
            chain="in Ordnung" if bad is None else f"FEHLER ab Eintrag {bad}"))
    return out
