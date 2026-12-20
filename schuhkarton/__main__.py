"""Befehle für die Kommandozeile: start, passwort, 2fa-aus, sicherung"""
import getpass
import os
import shutil
import sys

from sqlalchemy import func, select

from . import db
from .models import User
from .security import close_sessions, hash_password
from .services import core, export
from .util import UserError


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "start"
    if cmd == "start":
        import uvicorn
        uvicorn.run("schuhkarton.main:app", host=os.environ.get("SK_HOST", "127.0.0.1"),
                    port=int(os.environ.get("SK_PORT", "8090")), proxy_headers=True,
                    forwarded_allow_ips=os.environ.get("SK_TRUSTED_PROXY", "127.0.0.1"), server_header=False)
    elif cmd == "passwort" and len(argv) == 2:
        db.init()
        pw = getpass.getpass("Neues Passwort: ")
        with db.writer() as s:
            u = s.scalar(select(User).where(func.lower(User.email) == argv[1].lower()))
            if not u:
                print("Kein Zugang mit dieser E-Mail-Adresse.")
                return 1
            try:
                u.password = hash_password(pw)
            except UserError as e:
                print(e)
                return 1
            u.active = True
            close_sessions(s, u.id)
            core.audit(s, "Kommandozeile", "Passwort gesetzt", "zugang", u.email)
            s.commit()
        print("Passwort geändert.")
    elif cmd == "2fa-aus" and len(argv) == 2:
        from .twofactor import switch_off
        db.init()
        with db.writer() as s:
            u = s.scalar(select(User).where(func.lower(User.email) == argv[1].lower()))
            if not u:
                print("Kein Zugang mit dieser E-Mail-Adresse.")
                return 1
            switch_off(s, u)
            core.save_settings(s, {"require_2fa": ""})
            core.audit(s, "Kommandozeile", "zweiter Faktor abgeschaltet", "zugang", u.email)
            s.commit()
        print("Zweiter Faktor abgeschaltet, auch die Pflicht für alle. Das Passwort bleibt unverändert.")
    elif cmd == "sicherung" and len(argv) == 2:
        db.init()
        with db.reader() as s:
            tmp = export.build(s, with_db=True)
        shutil.move(tmp, argv[1])
        os.chmod(argv[1], 0o600)
        print("Sicherung geschrieben:", argv[1])
    else:
        print("Aufruf: schuhkarton [start | passwort E-MAIL | 2fa-aus E-MAIL | sicherung DATEI.zip]")
        return 2
    return 0


def cli() -> None:
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    cli()
