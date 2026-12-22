# Schuhkarton

Rechnungen, Belege und EÜR für Kleinunternehmer nach § 19 UStG. Zum Selbsthosten, ohne Cloud.

**Stand: Version 0.8, frühe Testversion.** Bitte erst mit Beispieldaten ausprobieren und parallel zum bisherigen Programm laufen lassen. Schuhkarton ist nicht GoBD-zertifiziert und ersetzt keine Steuerberatung.

## Was es kann

| Bereich | Funktionen |
| --- | --- |
| Angebote | schreiben, verschicken, per Klick in eine Rechnung übernehmen |
| Rechnungen | lückenlose Nummern, Festschreiben, Storno, Teilzahlungen, Girocode, wiederkehrende Entwürfe |
| E-Rechnung | jede Rechnung als PDF mit eingebettetem XML (ZUGFeRD, EN 16931), zusätzlich XRechnung als XML |
| Mahnwesen | Zahlungserinnerung und zwei Mahnstufen mit Gebühr |
| Belege | hochladen oder fotografieren, E-Rechnungen (ZUGFeRD, CII, UBL) werden ausgelesen, Ablage und Volltextsuche in Paperless-ngx |
| Bank | Kontoauszug als CSV oder CAMT.053 einlesen, Vorschläge zur Zuordnung |
| Projekte | Zeiten, Stoppuhr, Budget, offene Stunden abrechnen |
| Erweiterungen (kostenlos, in Vorbereitung) | Zeiterfassung mit Ort und Ticket, Auswertung, CSV, Abrechnung je Kunde; App-Komfort (Beleg fotografieren, Teilen, Schnellzugriffe, eigenes Symbol); Belege per E-Mail |
| Steuer | EÜR nach Zahlungsdatum, Abschreibung, Bewirtung zu 70 %, Wächter für die Umsatzgrenzen |
| Formulare | Editor mit Vorschau, eigene Formulare (Lieferschein, Wartungsprotokoll …), Briefpapier |
| Aussehen | Farbschemata, eigene Farben, hell oder dunkel, je Zugang wählbar |
| Zugänge | Zweiter Faktor per App oder E-Mail; Verwaltung, Bearbeiten, Nur lesen (für das Steuerbüro) |
| Export | alle Daten als CSV samt Dokumenten, vollständige Sicherung |

Was noch fehlt, steht in [ROADMAP.md](ROADMAP.md).

## Installation

**Proxmox** (legt einen eigenen Container an und fragt alles per Dialog ab):

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/yodaeichen/schuhkarton/main/install/proxmox.sh)"
```

**Debian 12 oder 13**, aus dem entpackten Ordner:

```bash
sudo bash install/install.sh
```

**Docker:**

```bash
docker compose up -d --build
```

Danach `http://SERVER:8090` öffnen und den ersten Zugang anlegen. Mach das sofort, denn der erste Besucher wird Verwalter.

### Hinter dem Nginx Proxy Manager

Proxy Host auf `http://IP:8090` anlegen, SSL einschalten und unter „Advanced“ `client_max_body_size 60m;` eintragen. Die IP des Proxys trägst du unter „Einstellungen, Reverse Proxy“ ein, sie wird dort schon vorgeschlagen.

## Umstieg von einem anderen Programm

1. Einstellungen, Firma: Anschrift, Steuernummer und IBAN eintragen.
2. Einstellungen, Dokumente: Nummernformat anpassen und die letzte vergebene Nummer eintragen.
3. Einstellungen, Steuer: den Vorjahresumsatz eintragen.
4. Kontakte: CSV-Datei des alten Programms einlesen. Eine Spalte „Kontaktart“ trennt Kunden und Lieferanten.

Am einfachsten ist der Wechsel zum Jahresanfang. Alte Rechnungen und Belege müssen im alten Programm oder als Export aufbewahrt werden.

## Betrieb

| Aufgabe | Befehl |
| --- | --- |
| Aktualisieren | `schuhkarton-update`, sichert vorher. Vom Proxmox-Host: `pct exec ID -- /usr/local/bin/schuhkarton-update` |
| Passwort neu setzen | `schuhkarton passwort mail@example.org` |
| Zweiter Faktor verloren | `schuhkarton 2fa-aus mail@example.org` |
| Sicherung | `schuhkarton sicherung /var/backups/schuhkarton/heute.zip` |
| Protokoll des Dienstes | `journalctl -u schuhkarton` |

Das Skript richtet eine nächtliche Sicherung nach `/var/backups/schuhkarton` ein und behält 14 Tage. Kopiere sie zusätzlich auf ein anderes Gerät. Die Sicherung enthält das SMTP-Passwort und die Schlüssel der Authenticator-Apps im Klartext.

Wiederherstellen: Dienst stoppen, Inhalt der ZIP-Datei nach `/var/lib/schuhkarton` entpacken, vorhandene Dateien `schuhkarton.db-wal` und `schuhkarton.db-shm` entfernen, `chown -R schuhkarton: /var/lib/schuhkarton`, Dienst starten.

## Wie die Daten geschützt sind

- Festgeschriebene Rechnungen, Positionen und Zahlungen sperrt die Datenbank selbst gegen Änderungen.
- Buchungen und Änderungen stehen im Protokoll, das mit einer Prüfkette gesichert ist.
- Zu jeder Rechnung und jedem Beleg ist die SHA-256-Prüfsumme gespeichert.
- Abgeschlossene Zeiträume lassen sich sperren.

Wer vollen Zugriff auf den Server hat, kann diese Sperren umgehen. Für die GoBD brauchst du zusätzlich eine Verfahrensdokumentation.

## Unterstützen

Schuhkarton ist ein privates Projekt und für alle kostenlos, mit allen Funktionen und Erweiterungen. Wir entwickeln es in unserer Freizeit weiter und sind dafür auf Unterstützung angewiesen.

**Unser Vorschlag:** 5 $ im Jahr je Erweiterung, die du nutzt, als einmaliger Beitrag über [GitHub Sponsors](https://github.com/sponsors/yodaeichen). Jeder andere Betrag hilft auch.

Die Unterstützung ist freiwillig. Es gibt dafür keine Gegenleistung: keine Zusatzfunktionen, keinen bevorzugten Support und keinen Anspruch auf Weiterentwicklung. Eine Spendenquittung können wir nicht ausstellen.

## Lizenz

AGPL-3.0. Wer Schuhkarton verändert und anderen über das Netz anbietet, muss den Quellcode offenlegen. Schriften: Barlow, Archivo und IBM Plex Sans, SIL Open Font License.

Schuhkarton steht in keiner Verbindung zu Papierkram oder anderen Anbietern.
