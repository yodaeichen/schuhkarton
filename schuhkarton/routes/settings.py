import re

from fastapi import APIRouter, Request
from sqlalchemy import func, select

from .. import config, plus, proxy, theme, twofactor
from ..models import Counter, Expense, Form as FormRow, User
from ..security import close_sessions, hash_password, verify_password
from ..services import core, forms, mail, paperless
from ..util import UserError, cents, day, plain
from ..web import DB, ROLES, Admin, CurrentUser, Form, get_or_error, go, render, send_file, text, to_int

router = APIRouter()
SECTIONS = {
    "firma": "company owner street zip city country email phone web tax_number vat_id bank_name iban bic accent".split(),
    "dokumente": ("payment_days quote_days hourly fmt_rechnung fmt_angebot fmt_beleg intro_rechnung outro_rechnung "
                  "intro_angebot outro_angebot ku_hint").split(),
    "mail": ("smtp_host smtp_port smtp_security smtp_user smtp_from smtp_bcc mail_rechnung mail_angebot "
             "mail_mahnung").split(),
}


def _iban_ok(iban: str) -> bool:
    i = re.sub(r"\s", "", iban).upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", i) or (i[:2] == "DE" and len(i) != 22):
        return False
    return int("".join(str(int(c, 36)) for c in i[4:] + i[:4])) % 97 == 1


@router.get("/einstellungen")
def page(request: Request, s: DB, user: CurrentUser, teil: str = "firma"):
    year = config.today().year
    last = {k: (c.last if (c := s.get(Counter, (k, year))) else 0) for k in ("rechnung", "angebot", "beleg")}
    if teil == "formulare" and user.role != "admin":
        return go("/formulare")
    open_ = (Expense.status == "gebucht") & Expense.paperless_id.is_(None) & (Expense.file != "")
    pl_missing = s.scalar(select(func.count()).where(open_, Expense.paperless_state != paperless.WAIT)) or 0
    pl_failed = s.scalar(select(func.count()).where(open_, Expense.paperless_state.startswith("fehler"))) or 0
    pl_lists, pl_error = {}, ""
    cfg = core.settings(s)
    if teil == "paperless" and user.role == "admin" and paperless.enabled(cfg):
        try:
            client = paperless.Client(cfg)
            pl_lists = {k: client.names(k) for k in ("document_types", "storage_paths", "tags")}
        except UserError as e:
            pl_error = str(e)
    return render(request, s, "settings.html", pl_missing=pl_missing, pl_failed=pl_failed, pl_lists=pl_lists, pl_error=pl_error, unknown_proxy=proxy.unknown(request),
                  own=list(s.scalars(select(FormRow).where(FormRow.key.is_(None)).order_by(FormRow.archived, func.lower(FormRow.name)))),
                  changed={f.key for f in s.scalars(select(FormRow)) if f.key}, BUILTIN=forms.BUILTIN, STARTERS=forms.STARTERS, THEMES=theme.THEMES, MODES=theme.MODES, teil=teil, last=last, year=year,
                  features=list(plus.registry.features.values()),
                  users=list(s.scalars(select(User).order_by(User.name))) if user.role == "admin" else [])


@router.get("/logo")
def logo(s: DB, user: CurrentUser):
    f = core.settings(s)["logo"]
    return send_file(f, f)


@router.post("/einstellungen/passwort")
def own_password(s: DB, user: CurrentUser, form: Form):
    if not verify_password(str(form.get("old", "")), user.password):
        raise UserError("Das bisherige Passwort stimmt nicht.")
    if form.get("password") != form.get("password2"):
        raise UserError("Die beiden neuen Passwörter stimmen nicht überein.")
    user.password = hash_password(str(form.get("password", "")))
    close_sessions(s, user.id)
    core.audit(s, user.name, "Passwort geändert", "zugang", user.email)
    return go("/anmelden", "Passwort geändert, bitte neu anmelden")


@router.post("/einstellungen/testmail")
def test_mail(s: DB, user: Admin, form: Form):
    mail.send(core.settings(s), user.email, "Testmail von Schuhkarton", "Der E-Mail-Versand funktioniert.")
    return go("/einstellungen?teil=mail", f"Testmail an {user.email} verschickt")


@router.post("/einstellungen/nummern")
def counters(s: DB, user: Admin, form: Form):
    year = config.today().year
    for kind in ("rechnung", "angebot", "beleg"):
        n = to_int(text(form, kind), "Letzte Nummer", 0, 9_999_999)
        c = s.get(Counter, (kind, year)) or Counter(kind=kind, year=year, last=0)
        if n < c.last:
            raise UserError("Nummern lassen sich nur hochsetzen. Sonst würde eine Nummer doppelt vergeben.")
        if n != c.last:
            core.audit(s, user.name, "Nummernkreis gesetzt", kind, year, von=c.last, auf=n)
        c.last = n
        s.add(c)
    return go("/einstellungen?teil=dokumente", "Nummernkreise gespeichert")


@router.post("/einstellungen/steuer")
def tax(s: DB, user: Admin, form: Form):
    founded, locked = day(text(form, "founded"), "Gründung"), day(text(form, "locked_until"), "Abgeschlossen bis")
    prior = text(form, "prior_revenue")
    if locked and locked >= config.today():
        raise UserError("Abschließen lässt sich nur ein vergangener Zeitraum.")
    old = core.settings(s)["locked_until"]
    new = {"founded": str(founded or ""), "locked_until": str(locked or ""),
           "prior_revenue": f"{config.today().year - 1}|{plain(cents(prior, 'Vorjahresumsatz'))}" if prior else ""}
    core.save_settings(s, new)
    if old != new["locked_until"]:
        core.audit(s, user.name, "Abschluss geändert", "einstellungen", "", von=old, auf=new["locked_until"])
    return go("/einstellungen?teil=steuer", "Gespeichert")


@router.post("/einstellungen/aussehen")
def look(s: DB, user: CurrentUser, form: Form):
    if form.get("reset"):
        user.look = ""
        return go("/einstellungen?teil=aussehen", "Es gilt wieder die Vorgabe")
    value = theme.check(text(form, "theme"), text(form, "mode"), text(form, "box"), text(form, "accent"))
    if form.get("default") and user.role == "admin":
        core.save_settings(s, {"look": value})
        user.look = ""
    else:
        user.look = value
    return go("/einstellungen?teil=aussehen", "Aussehen gespeichert")


@router.post("/einstellungen/paperless")
def save_paperless(s: DB, user: Admin, form: Form):
    tags = [str(t) for t in form.getlist("pl_tag")] + [t.strip() for t in text(form, "pl_tags", 300).split(",")]
    tags = list(dict.fromkeys(t for t in tags if t))
    storage = text(form, "pl_storage", 12)
    if storage and not storage.isdigit():
        raise UserError("Bitte einen Speicherpfad aus der Liste wählen.")
    v = {"pl_url": text(form, "pl_url", 300).rstrip("/"), "pl_tags": ", ".join(tags)[:600],
         "pl_doctype": text(form, "pl_doctype", 128), "pl_doctype_in": text(form, "pl_doctype_in", 128),
         "pl_auto": "1" if form.get("pl_auto") else "", "pl_storage": storage, "pl_scope": "1" if form.get("pl_scope") else ""}
    if "pl_lists" not in form:  # Erstes Speichern ohne Listen: Auswahl nicht verwerfen
        v.pop("pl_storage"), v.pop("pl_scope")
    if form.get("pl_token"):
        v["pl_token"] = str(form["pl_token"]).strip()
    c, who = core.settings(s) | v, user.name
    s.rollback()  # keine Sperre halten, während Paperless antwortet
    if c["pl_url"]:
        paperless.Client(c).check()
    core.save_settings(s, v)
    core.audit(s, who, "Paperless-ngx geändert", "einstellungen", v["pl_url"])
    return go("/einstellungen?teil=paperless", "Verbindung zu Paperless-ngx klappt" if c["pl_url"] else "Paperless-ngx ist ausgeschaltet")


@router.post("/einstellungen/paperless/nachreichen")
def paperless_backfill(s: DB, user: Admin, form: Form):
    rows = list(s.scalars(select(Expense).where(Expense.status == "gebucht", Expense.paperless_id.is_(None),
                                                Expense.file != "", Expense.paperless_state != paperless.WAIT)))
    for e in rows:
        e.paperless_state, e.paperless_task = paperless.WAIT, ""
    if rows:
        paperless.kick()
    return go("/einstellungen?teil=paperless", f"{len(rows)} {'Beleg wird' if len(rows) == 1 else 'Belege werden'} in den nächsten Minuten übertragen")


@router.post("/einstellungen/proxy")
def save_proxy(request: Request, s: DB, user: Admin, form: Form):
    value = ", ".join(str(n.network_address) if n.num_addresses == 1 else str(n) for n in proxy.parse(text(form, "trusted_proxy", 500)))
    core.save_settings(s, {"trusted_proxy": value})
    core.audit(s, user.name, "Reverse Proxy geändert", "einstellungen", "", auf=value or "keiner")
    s.commit()
    proxy.load(value)
    return go("/einstellungen?teil=proxy", "Reverse Proxy gespeichert, gilt ab sofort" if value else "Kein Reverse Proxy eingetragen")


@router.post("/einstellungen/sponsor")
def sponsor(s: DB, user: Admin, form: Form):
    core.save_settings(s, {"sponsor": "1" if form.get("sponsor") else ""})
    return go("/einstellungen?teil=unterstuetzen", "Danke! Der Hinweis ist ausgeblendet" if form.get("sponsor") else "Gespeichert")


@router.post("/einstellungen/zugang/{id_}")
def save_user(s: DB, user: Admin, form: Form, id_: int):
    u = get_or_error(s, User, id_) if id_ else User(active=True)
    role, email, pw = text(form, "role"), text(form, "email", 200).lower(), str(form.get("password", ""))
    if role not in ROLES or not text(form, "name") or "@" not in email:
        raise UserError("Bitte Name, E-Mail-Adresse und Rolle angeben.")
    active = bool(form.get("active")) if id_ else True
    if u.id == user.id and (role != "admin" or not active):
        raise UserError("Du kannst dir nicht selbst die Verwaltung entziehen.")
    if s.scalar(select(func.count()).select_from(User).where(func.lower(User.email) == email, User.id != (u.id or 0))):
        raise UserError("Diese E-Mail-Adresse hat schon einen Zugang.")
    u.name, u.email, u.role, u.active = text(form, "name", 100), email, role, active
    if pw or not id_:
        u.password = hash_password(pw)
    s.add(u)
    s.flush()
    if id_ and form.get("reset_2fa") and u.id != user.id:
        twofactor.switch_off(s, u)
        core.audit(s, user.name, "zweiter Faktor zurückgesetzt", "zugang", u.email)
    if id_ and (pw or not active or form.get("reset_2fa")) and u.id != user.id:
        close_sessions(s, u.id)
    core.audit(s, user.name, "geändert" if id_ else "angelegt", "zugang", u.email, rolle=role, aktiv=active)
    return go("/einstellungen?teil=zugaenge", "Zugang gespeichert")


@router.post("/einstellungen/{section}")
def save(s: DB, user: Admin, form: Form, section: str):
    if section not in SECTIONS:
        raise UserError("Diesen Bereich gibt es nicht.")
    v = {k: text(form, k) for k in SECTIONS[section]}
    if section == "firma":
        if v["iban"] and not _iban_ok(v["iban"]):
            raise UserError("Die IBAN ist nicht gültig. Bitte auf Tippfehler prüfen.")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", v["accent"]):
            raise UserError("Die Akzentfarbe muss ein Farbwert wie #0F5C63 sein.")
        v["country"] = (v["country"] or "DE").upper()[:2]
        f = form.get("logo")
        if hasattr(f, "file") and f.filename:
            data = f.file.read(2_000_001)
            ext = ".png" if data[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg" if data[:3] == b"\xff\xd8\xff" else ""
            if not ext or len(data) > 2_000_000:
                raise UserError("Das Logo muss ein PNG oder JPG bis 2 MB sein.")
            (config.DATA / f"logo{ext}").write_bytes(data)
            v["logo"] = f"logo{ext}"
        elif form.get("logo_remove"):
            v["logo"] = ""
    elif section == "dokumente":
        for k in ("fmt_rechnung", "fmt_angebot", "fmt_beleg"):
            v[k] = core.check_format(v[k])
        if v["fmt_rechnung"] == v["fmt_angebot"]:
            raise UserError("Rechnungen und Angebote brauchen verschiedene Nummernformate.")
        for k in ("payment_days", "quote_days"):
            v[k] = str(to_int(v[k], "Tage", 0, 365))
        v["hourly"] = plain(cents(v["hourly"], "Stundensatz")) if v["hourly"] else ""
        if "19" not in v["ku_hint"]:
            raise UserError("Der Hinweis auf die Steuerbefreiung nach § 19 UStG ist Pflicht.")
    else:
        v["smtp_port"] = str(to_int(v["smtp_port"], "Port", 1, 65535))
        if v["smtp_security"] not in ("starttls", "ssl", "none"):
            v["smtp_security"] = "starttls"
        if form.get("smtp_password"):
            v["smtp_password"] = str(form["smtp_password"])
    core.save_settings(s, v)
    core.audit(s, user.name, "geändert", "einstellungen", section)
    return go(f"/einstellungen?teil={section}", "Einstellungen gespeichert")
