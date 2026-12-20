#!/usr/bin/env python3
"""Lizenzschlüssel verwalten. Nur für den Herausgeber, läuft auf dem eigenen Rechner.

  python werkzeuge/lizenz.py schluessel  ~/schuhkarton-lizenz.key
  python werkzeuge/lizenz.py ausstellen  ~/schuhkarton-lizenz.key --name "Muster GmbH" --bis 2027-12-31 --funktion datev
  python werkzeuge/lizenz.py lesen       ~/schuhkarton-lizenz.key SK1...

Der private Schlüssel darf nie in das Repository. Geht er verloren, lassen sich keine neuen Lizenzen mehr ausstellen.
"""
import argparse
import os
import secrets
import sys
from datetime import date
from pathlib import Path

from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from schuhkarton import config, plus  # noqa: E402


def load(path: str) -> Ed25519PrivateKey:
    return ser.load_pem_private_key(Path(path).expanduser().read_bytes(), None)


def public_hex(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw).hex()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("schluessel", "ausstellen", "lesen"):
        q = sub.add_parser(name)
        q.add_argument("datei")
        if name == "ausstellen":
            q.add_argument("--name", required=True, help="Name des Lizenznehmers")
            q.add_argument("--bis", type=date.fromisoformat, help="letzter Tag, JJJJ-MM-TT; ohne Angabe unbefristet")
            q.add_argument("--funktion", action="append", help="mehrfach möglich; ohne Angabe alle Funktionen")
        if name == "lesen":
            q.add_argument("lizenz")
    a = p.parse_args()
    if a.cmd == "schluessel":
        key = Ed25519PrivateKey.generate()
        fd = os.open(Path(a.datei).expanduser(), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
        print(f"Privater Schlüssel gespeichert: {a.datei}\nIn schuhkarton/config.py eintragen:\n"
              f'LICENSE_PUBLIC_KEY = "{public_hex(key)}"')
    elif a.cmd == "ausstellen":
        lic = plus.License(secrets.token_hex(4), a.name, tuple(a.funktion or ["*"]), a.bis)
        key = load(a.datei)
        if public_hex(key) != config.LICENSE_PUBLIC_KEY:
            print("ACHTUNG: Dieser Schlüssel passt nicht zum Prüfschlüssel in schuhkarton/config.py. "
                  "Schuhkarton wird die Lizenz ablehnen.", file=sys.stderr)
        print(plus.sign(key, lic))
    else:
        print(plus.read(a.lizenz, public_hex(load(a.datei))))


if __name__ == "__main__":
    main()
