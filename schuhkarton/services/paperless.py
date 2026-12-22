"""Anbindung an Paperless-ngx: gebuchte Belege dort ablegen und dort im Volltext suchen.

Netzwerkzugriffe laufen immer ohne offene Schreibsperre auf der Datenbank.
"""
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from sqlalchemy import select

from .. import config, db
from ..models import Expense
from ..util import UserError
from . import core

log = logging.getLogger("schuhkarton")
WAIT, OK = "wartet", "ok"   # sonst: "fehler: …", leer = nicht vorgesehen
_lock = threading.Lock()


class Client:
    def __init__(self, cfg: dict):
        url = cfg["pl_url"].strip().rstrip("/")
        if not url or not cfg["pl_token"]:
            raise UserError("Bitte Adresse und API-Token von Paperless-ngx angeben.")
        if not re.match(r"https?://[^/\s]+", url):
            raise UserError("Die Adresse muss mit http:// oder https:// beginnen.")
        self.url, self.token = url, cfg["pl_token"].strip()

    def call(self, method: str, path: str, data: bytes | None = None, ctype: str = "application/json", timeout: int = 30):
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={
            "Authorization": f"Token {self.token}", "Accept": "application/json", **({"Content-Type": ctype} if data else {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise UserError("Paperless-ngx hat das API-Token abgelehnt.") from None
            detail = e.read()[:300].decode("utf-8", "replace")
            raise UserError(f"Paperless-ngx meldet Fehler {e.code}: {detail}") from None
        except (OSError, ValueError) as e:
            raise UserError(f"Paperless-ngx ist nicht erreichbar: {getattr(e, 'reason', e)}") from None
        try:
            return json.loads(body) if body else None
        except ValueError:
            raise UserError("Unter der Adresse antwortet kein Paperless-ngx. Bitte die Adresse prüfen.") from None

    def raw(self, path: str, limit: int = 60_000_000) -> tuple[bytes, str, str]:
        """Datei aus Paperless: (Inhalt, Typ, Dateiname)."""
        req = urllib.request.Request(self.url + path, headers={"Authorization": f"Token {self.token}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read(limit + 1)
                ctype = (r.headers.get_content_type() or "application/octet-stream").lower()
                name = r.headers.get_filename() or ""
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise UserError("Das Dokument gibt es in Paperless nicht, oder Schuhkarton darf es nicht sehen.") from None
            if e.code in (401, 403):
                raise UserError("Paperless-ngx hat das API-Token abgelehnt.") from None
            raise UserError(f"Paperless-ngx meldet Fehler {e.code}.") from None
        except (OSError, ValueError) as e:
            raise UserError(f"Paperless-ngx ist nicht erreichbar: {getattr(e, 'reason', e)}") from None
        if len(data) > limit:
            raise UserError("Das Dokument ist zu groß für die Vorschau.")
        return data, ctype, name

    def document(self, doc: int, storage: str = "") -> dict:
        """Angaben zu einem Dokument. Mit storage nur, wenn es in diesem Speicherpfad liegt."""
        try:
            d = self.call("GET", f"/api/documents/{doc}/")
        except UserError as e:
            if "404" in str(e):
                raise UserError("Das Dokument gibt es in Paperless nicht, oder Schuhkarton darf es nicht sehen.") from None
            raise
        if storage and str(d.get("storage_path") or "") != storage:
            raise UserError("Das Dokument liegt nicht im Speicherpfad, auf den die Suche beschränkt ist.")
        return d

    def name_of(self, kind: str, ref) -> str:
        if not ref:
            return ""
        try:
            return (self.call("GET", f"/api/{kind}/{int(ref)}/") or {}).get("name", "")
        except UserError:
            return ""

    def check(self) -> None:
        data = self.call("GET", "/api/documents/?page_size=1&fields=id")
        if not isinstance(data, dict) or "count" not in data:
            raise UserError("Unter der Adresse antwortet kein Paperless-ngx. Bitte die Adresse prüfen.")

    def ref(self, kind: str, name: str) -> int | None:
        """ID eines Korrespondenten, Dokumenttyps oder Tags. Fehlt er, wird er angelegt."""
        name = name.strip()[:128]
        if not name:
            return None
        found = self.call("GET", f"/api/{kind}/?name__iexact={urllib.parse.quote(name)}&fields=id,name")
        for item in (found or {}).get("results", []):
            if item["name"].lower() == name.lower():
                return item["id"]
        made = self.call("POST", f"/api/{kind}/", json.dumps({"name": name, "matching_algorithm": 0}).encode())
        return made["id"]

    def names(self, kind: str) -> list[dict]:
        """Alle Einträge einer Liste, die der Benutzer des Tokens sehen darf."""
        out, page = [], 1
        while page <= 20:
            data = self.call("GET", f"/api/{kind}/?page_size=100&page={page}&ordering=name") or {}
            out += [{"id": x["id"], "name": x["name"], "path": x.get("path", "")} for x in data.get("results", [])]
            if not data.get("next"):
                break
            page += 1
        return out

    def upload(self, fields: list[tuple[str, str]], name: str, data: bytes, mime: str) -> str:
        b = "----sk" + secrets.token_hex(12)
        parts = [f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields]
        safe = re.sub(r'["\r\n\\]', "_", name) or "beleg"
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="document"; filename="{safe}"\r\n'
                     f"Content-Type: {mime}\r\n\r\n".encode() + data + b"\r\n")
        task = self.call("POST", "/api/documents/post_document/", b"".join(parts) + f"--{b}--\r\n".encode(),
                         f"multipart/form-data; boundary={b}", timeout=120)
        if not isinstance(task, str):
            raise UserError("Paperless-ngx hat das Hochladen nicht bestätigt.")
        return task

    def task(self, uuid: str) -> tuple[str, int | None, str]:
        """(Zustand, Dokument-ID, Meldung). Zustand: fertig, fehler oder läuft."""
        items = self.call("GET", f"/api/tasks/?task_id={urllib.parse.quote(uuid)}") or []
        if isinstance(items, dict):
            items = items.get("results", [])
        if not items:
            return "läuft", None, ""
        t = items[0]
        status, result = str(t.get("status", "")).upper(), str(t.get("result") or "")
        if status == "SUCCESS" and t.get("related_document"):
            return "fertig", int(t["related_document"]), ""
        dup = re.search(r"duplicate.*?#\s*(\d+)", result, re.I | re.S)
        if dup:  # liegt schon in Paperless, zum Beispiel vom Scanner
            return "fertig", int(dup[1]), "war schon vorhanden"
        if status in ("FAILURE", "REVOKED") or status == "SUCCESS":
            return "fehler", None, result[:200] or "Paperless-ngx hat den Beleg nicht übernommen"
        return "läuft", None, ""

    def search(self, query: str, storage: str = "") -> list[dict]:
        p = {"query": query, "page_size": 25, "fields": "id,title,created,correspondent,__search_hit__"}
        if storage:
            p["storage_path__id"] = storage
        q = urllib.parse.urlencode(p)
        return (self.call("GET", f"/api/documents/?{q}") or {}).get("results", [])

    def doc_url(self, doc: int) -> str:
        return f"{self.url}/documents/{doc}/details"


def kick() -> None:
    """Startet einen Lauf kurz nach der Antwort, wenn die Buchung gespeichert ist."""
    threading.Timer(2, _quiet).start()


def _quiet() -> None:
    try:
        run()
    except Exception:
        log.exception("Paperless-ngx: Lauf fehlgeschlagen")


def enabled(cfg: dict) -> bool:
    return bool(cfg["pl_url"] and cfg["pl_token"])


def _mime(path: str) -> str:
    return {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png", "xml": "application/xml"}.get(
        path.rsplit(".", 1)[-1].lower(), "application/octet-stream")


def _set(eid: int, **values) -> None:
    with db.writer() as s:
        e = s.get(Expense, eid)
        for k, v in values.items():
            setattr(e, k, v)
        s.commit()


def send(eid: int, cfg: dict, client: Client, refs: dict) -> None:
    with db.reader() as s:
        e = s.get(Expense, eid)
        if not e or e.status != "gebucht" or e.paperless_id or not e.file:
            return
        meta = (e.number, e.supplier, e.invoice_no, e.doc_date, e.file, e.file_name or e.file, e.kind)
    number, supplier, invoice_no, doc_date, file, name, kind = meta
    path = config.DATA / file
    if not path.is_file():
        _set(eid, paperless_state="fehler: Die Belegdatei fehlt")
        return
    fields = [("title", " ".join(x for x in (supplier, invoice_no) if x)[:120] or name[:120])]
    if doc_date:
        fields.append(("created", doc_date.isoformat()))
    if cid := client.ref("correspondents", supplier):
        fields.append(("correspondent", str(cid)))
    dtype = cfg["pl_doctype_in"] if kind == "einnahme" else cfg["pl_doctype"]
    if dtype:
        refs.setdefault(("dt", dtype), client.ref("document_types", dtype))
        fields.append(("document_type", str(refs[("dt", dtype)])))
    if cfg["pl_storage"]:
        fields.append(("storage_path", cfg["pl_storage"]))
    for tag in [t for t in re.split(r"\s*,\s*", cfg["pl_tags"]) if t]:
        refs.setdefault(("tag", tag), client.ref("tags", tag))
        fields.append(("tags", str(refs[("tag", tag)])))
    task = client.upload(fields, name, path.read_bytes(), _mime(file))
    _set(eid, paperless_task=task, paperless_state=WAIT)
    log.info("Paperless-ngx: Beleg %s hochgeladen, Aufgabe %s", number, task)


def poll(eid: int, client: Client) -> None:
    with db.reader() as s:
        e = s.get(Expense, eid)
        task = e.paperless_task if e else ""
    if not task:
        return
    state, doc, note = client.task(task)
    if state == "fertig":
        _set(eid, paperless_id=doc, paperless_state=OK if not note else f"{OK}: {note}")
    elif state == "fehler":
        _set(eid, paperless_task="", paperless_state=f"fehler: {note}")


def run(only: int | None = None) -> tuple[int, int]:
    """Lädt wartende Belege hoch und fragt laufende Aufgaben ab. (gesendet, Fehler)"""
    if not _lock.acquire(blocking=only is not None):
        return 0, 0
    try:
        with db.reader() as s:
            cfg = core.settings(s)
            if not enabled(cfg):
                return 0, 0
            q = select(Expense.id, Expense.paperless_task).where(Expense.paperless_state == WAIT, Expense.paperless_id.is_(None))
            if only:
                q = q.where(Expense.id == only)
            jobs = list(s.execute(q.limit(50)))
        client, refs, sent, failed, fresh = Client(cfg), {}, 0, 0, []
        for eid, task in jobs:
            try:
                if task:
                    poll(eid, client)
                else:
                    send(eid, cfg, client, refs)
                    sent += 1
                    fresh.append(eid)
            except UserError as e:
                failed += 1
                log.warning("Paperless-ngx: Beleg %s: %s", eid, e)
                if "nicht erreichbar" in str(e) or "abgelehnt" in str(e):
                    break  # später noch einmal versuchen, nichts als Fehler markieren
                _set(eid, paperless_task="", paperless_state=f"fehler: {e}"[:300])
        for i, eid in enumerate(fresh):  # Paperless braucht meist nur Sekunden, dann gleich verknüpfen
            time.sleep(4 if i == 0 else 0)
            try:
                poll(eid, client)
            except UserError:
                pass  # der nächste Lauf fragt noch einmal
        return sent, failed
    finally:
        _lock.release()
