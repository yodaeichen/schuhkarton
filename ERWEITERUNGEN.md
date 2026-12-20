# Erweiterungen und Bezahlfunktionen

Schuhkarton selbst ist frei. Bezahlfunktionen kommen als eigenes Python-Paket dazu, am besten aus einem **privaten** Repository. Läge ihr Code hier, könnte jeder die Lizenzabfrage entfernen.

## Aufbau

Ein Paket meldet sich über den Einstiegspunkt `schuhkarton.erweiterung` an. Ein lauffähiges Beispiel liegt in `beispiele/erweiterung`.

| Aufruf in `register(r)` | Wirkung |
| --- | --- |
| `r.feature(schluessel, titel, text, paid=True)` | Funktion anmelden, mit `paid=False` ohne Lizenz nutzbar |
| `r.router(router, schluessel)` | Seiten einbinden, Anmeldung und Lizenz werden geprüft |
| `r.link(adresse, text, schluessel)` | Menüpunkt, nur mit Lizenz sichtbar |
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

## Lizenzen einrichten (einmalig, durch den Herausgeber)

```bash
python werkzeuge/lizenz.py schluessel ~/schuhkarton-lizenz.key
```

Den ausgegebenen öffentlichen Schlüssel in `schuhkarton/config.py` bei `LICENSE_PUBLIC_KEY` eintragen. Den privaten Schlüssel sicher aufbewahren, er gehört in kein Repository.

## Lizenz ausstellen

```bash
python werkzeuge/lizenz.py ausstellen ~/schuhkarton-lizenz.key --name "Muster GmbH" --bis 2027-12-31 --funktion jahresvergleich
```

Ohne `--funktion` gilt sie für alle Funktionen, ohne `--bis` unbefristet. Der Kunde fügt den Schlüssel unter Einstellungen, Erweiterungen ein.

## Verhalten

- Geprüft wird die Signatur auf dem Server des Kunden. Es gibt keine Verbindung nach außen. Eine ausgestellte Lizenz lässt sich daher nicht zurückziehen, sie läuft nur ab.
- Nach dem Ablauf gilt eine Nachfrist von 14 Tagen. Danach sind nur die Bezahlfunktionen gesperrt. Daten bleiben erhalten.
- Ein Verkauf, eine Zahlungsabwicklung und der automatische Versand von Schlüsseln sind nicht enthalten.
