# Erweiterungen

Zusätzliche Funktionen kommen als eigenes Python-Paket dazu. Erweiterungen sind für alle kostenlos und laufen ohne Lizenzschlüssel. Wer sie nutzt, kann das Projekt [freiwillig unterstützen](SPONSORS.md).

## Aufbau

Ein Paket meldet sich über den Einstiegspunkt `schuhkarton.erweiterung` an. Ein lauffähiges Beispiel liegt in `beispiele/erweiterung`.

| Aufruf in `register(r)` | Wirkung |
| --- | --- |
| `r.feature(schluessel, titel, text)` | Funktion anmelden |
| `r.router(router, schluessel)` | Seiten einbinden, die Anmeldung wird geprüft |
| `r.link(adresse, text, schluessel)` | Menüpunkt |
| `r.templates(ordner)` | eigene Vorlagen |
| `r.settings_page(adresse, text, schluessel)` | Seite unter Einstellungen |
| `r.setting(schluessel, vorgabe)` | eigener Wert in den Einstellungen |
| `r.action(adresse, text, schluessel)` | Knopf auf der Übersicht, nur Handy und Tablet |
| `r.job(funktion, minuten, schluessel)` | regelmäßige Aufgabe |
| `r.head(funktion, schluessel)`, `r.manifest(funktion, schluessel)` | Seitenkopf und App-Manifest ergänzen |
| `r.public(router)` | Adressen ohne Anmeldung, Prüfung liegt bei der Erweiterung |

Eigene Tabellen erben von `schuhkarton.models.Base` und werden beim Start angelegt. Installiert wird in dieselbe Umgebung:

```bash
schuhkarton-erweiterung /root/mein_paket-1.0.0-py3-none-any.whl
```
