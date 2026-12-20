"""Einstellungen aus Umgebungsvariablen. Alles andere steht in der Datenbank."""
import os
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DATA = Path(os.environ.get("SK_DATA", "./data")).resolve()
ARCHIVE = DATA / "archiv"      # festgeschriebene Rechnungen, Mahnungen
RECEIPTS = DATA / "belege"     # hochgeladene Belege
DB_FILE = DATA / "schuhkarton.db"
TZ = ZoneInfo(os.environ.get("SK_TZ", "Europe/Berlin"))
MAX_UPLOAD = int(os.environ.get("SK_MAX_UPLOAD_MB", "20")) * 1024 * 1024
REPO_URL = "https://github.com/yodaeichen/schuhkarton"
# Öffentlicher Schlüssel für Lizenzen, siehe ERWEITERUNGEN.md. Leer = es werden keine Lizenzen angenommen.
LICENSE_PUBLIC_KEY = "dff2c70d742a9e708e388f62f1a1eb20dbf3f4d288fa8252b9ed958f7b17d925"
SPONSOR_URL = "https://github.com/sponsors/yodaeichen"


def today() -> date:
    return datetime.now(TZ).date()


def now() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None, microsecond=0)
