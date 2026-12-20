"""Vertrauenswürdige Reverse Proxys. Nur ihnen wird geglaubt, von wem und ob per HTTPS eine Anfrage kam."""
import ipaddress
import os
import re

from .util import UserError

_nets: list = []


def parse(text: str) -> list:
    """Liest Adressen und Netze, getrennt durch Komma oder Leerzeichen."""
    out = []
    for part in re.split(r"[\s,;]+", text.strip()):
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise UserError(f"„{part}“ ist keine gültige IP-Adresse. Beispiel: 172.20.0.2 oder 172.20.0.0/24.") from None
        if net.prefixlen < (8 if net.version == 4 else 32):
            raise UserError(f"Das Netz {part} ist zu groß. Trage nur die Adresse deines Proxys ein.")
        out.append(net)
    return out


def load(setting: str) -> None:
    """Übernimmt die Einstellung sofort, ohne Neustart. Die Umgebungsvariable gilt zusätzlich."""
    global _nets
    nets = parse(setting)
    try:
        nets += parse(os.environ.get("SK_TRUSTED_PROXY", "127.0.0.1"))
    except UserError:
        pass
    _nets = nets


def trusted(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip.version == n.version and ip in n for n in _nets)


class ProxyMiddleware:
    """Setzt Absender und https anhand der Kopfzeilen, wenn die Verbindung von einem vertrauten Proxy kommt."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("client"):
            peer = scope["client"][0]
            scope["sk_peer"] = peer
            if trusted(peer):
                h = {k: v.decode("latin-1") for k, v in scope["headers"] if k in (b"x-forwarded-for", b"x-forwarded-proto")}
                chain = [x.strip() for x in h.get(b"x-forwarded-for", "").split(",") if x.strip()]
                # Von rechts: der erste Eintrag, der nicht selbst ein vertrauter Proxy ist
                client = next((x for x in reversed(chain) if not trusted(x)), chain[0] if chain else "")
                try:
                    ipaddress.ip_address(client)
                    scope["client"] = (client, 0)
                except ValueError:
                    pass
                proto = h.get(b"x-forwarded-proto", "").split(",")[-1].strip()
                if proto in ("http", "https"):
                    scope["scheme"] = proto
        await self.app(scope, receive, send)


def unknown(request) -> str:
    """Adresse eines Proxys vor Schuhkarton, dem noch nicht vertraut wird."""
    peer = request.scope.get("sk_peer", "")
    return peer if request.headers.get("x-forwarded-for") and not trusted(peer) else ""
