"""Datenbankzugriff, Schema-Versionen und die Trigger, die Festgeschriebenes schützen."""
import sqlite3

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from . import config
from .models import Base

SCHEMA_VERSION = 4
MIGRATIONS: dict[int, list[str]] = {
    2: ["ALTER TABLE user ADD COLUMN look TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE document ADD COLUMN form_id INTEGER REFERENCES form(id)",
        "ALTER TABLE document ADD COLUMN fields_json TEXT NOT NULL DEFAULT ''",
        "DROP TRIGGER IF EXISTS doc_upd"],  # wird unten mit den neuen Spalten wieder angelegt
    3: ["ALTER TABLE user ADD COLUMN totp_secret TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE user ADD COLUMN totp_pending TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE user ADD COLUMN totp_last INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE user ADD COLUMN mail_2fa BOOLEAN NOT NULL DEFAULT 0",
        "ALTER TABLE user ADD COLUMN recovery_json TEXT NOT NULL DEFAULT ''"],
    4: ["ALTER TABLE expense ADD COLUMN paperless_id INTEGER",
        "ALTER TABLE expense ADD COLUMN paperless_task TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE expense ADD COLUMN paperless_state TEXT NOT NULL DEFAULT ''"],
}

_LOCKED = ("kind, number, contact_id, ref_id, doc_date, service_from, service_to, due_date, title, intro, "
           "outro, buyer_ref, tax_mode, total_cents, buyer_json, seller_json, finalized_at, file, sha256, form_id, fields_json")


def _abort(msg: str) -> str:
    return f"BEGIN SELECT RAISE(ABORT, '{msg}'); END"


_FINAL = "(SELECT finalized_at FROM document WHERE id = {}.document_id) IS NOT NULL"
TRIGGERS = [
    f"CREATE TRIGGER IF NOT EXISTS doc_upd BEFORE UPDATE OF {_LOCKED} ON document "
    f"WHEN OLD.finalized_at IS NOT NULL {_abort('Dokument ist festgeschrieben')}",
    f"CREATE TRIGGER IF NOT EXISTS doc_del BEFORE DELETE ON document "
    f"WHEN OLD.finalized_at IS NOT NULL {_abort('Dokument ist festgeschrieben')}",
    *[f"CREATE TRIGGER IF NOT EXISTS line_{op.lower()} BEFORE {op} ON line "
      f"WHEN {_FINAL.format(row)} {_abort('Dokument ist festgeschrieben')}"
      for op, row in (("INSERT", "NEW"), ("UPDATE", "OLD"), ("DELETE", "OLD"))],
    f"CREATE TRIGGER IF NOT EXISTS pay_upd BEFORE UPDATE OF document_id, day, amount_cents ON payment "
    f"{_abort('Zahlungen nur stornieren')}",
    f"CREATE TRIGGER IF NOT EXISTS pay_del BEFORE DELETE ON payment {_abort('Zahlungen nur stornieren')}",
    f"CREATE TRIGGER IF NOT EXISTS exp_del BEFORE DELETE ON expense "
    f"WHEN OLD.status <> 'entwurf' {_abort('Gebuchte Belege nur stornieren')}",
    f"CREATE TRIGGER IF NOT EXISTS exp_file BEFORE UPDATE OF file, sha256, number ON expense "
    f"WHEN OLD.status <> 'entwurf' {_abort('Belegdatei ist festgeschrieben')}",
    f"CREATE TRIGGER IF NOT EXISTS audit_upd BEFORE UPDATE ON audit {_abort('Protokoll ist unveränderlich')}",
    f"CREATE TRIGGER IF NOT EXISTS audit_del BEFORE DELETE ON audit {_abort('Protokoll ist unveränderlich')}",
]


def _engine(begin: str):
    eng = create_engine(f"sqlite:///{config.DB_FILE}", connect_args={"timeout": 15, "check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _connect(con, _):
        con.isolation_level = None  # Transaktionen steuern wir selbst
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=FULL")
        con.execute("PRAGMA foreign_keys=ON")

    @event.listens_for(eng, "begin")
    def _begin(con):
        con.exec_driver_sql(begin)

    return eng


read_engine = write_engine = None


def init() -> None:
    global read_engine, write_engine
    for d in (config.DATA, config.ARCHIVE, config.RECEIPTS):
        d.mkdir(parents=True, exist_ok=True)
    config.DATA.chmod(0o700)
    read_engine, write_engine = _engine("BEGIN"), _engine("BEGIN IMMEDIATE")
    with write_engine.begin() as con:
        version = con.exec_driver_sql("PRAGMA user_version").scalar()
        if version > SCHEMA_VERSION:
            raise SystemExit("Die Datenbank stammt aus einer neueren Version von Schuhkarton.")
        if version:
            for v in range(version + 1, SCHEMA_VERSION + 1):
                for sql in MIGRATIONS[v]:
                    con.exec_driver_sql(sql)
        Base.metadata.create_all(con)  # legt nur fehlende Tabellen an, auch die von Erweiterungen
        for sql in TRIGGERS:
            con.exec_driver_sql(sql)
        con.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")


def reader() -> Session:
    return Session(read_engine)


def writer() -> Session:
    """Schreibende Sitzung. Sperrt sofort, damit Nummern lückenlos und eindeutig bleiben."""
    return Session(write_engine)


def snapshot(target) -> None:
    """Konsistente Kopie der laufenden Datenbank."""
    src, dst = sqlite3.connect(config.DB_FILE), sqlite3.connect(target)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
