#!/usr/bin/env bash
# Installiert oder aktualisiert Schuhkarton auf Debian 12/13 (Server, VM oder LXC). Als root ausführen.
set -euo pipefail
REPO="${SK_REPO:-https://github.com/yodaeichen/schuhkarton.git}"
BRANCH="${SK_BRANCH:-main}"
APP=/opt/schuhkarton
DATA=/var/lib/schuhkarton
CONF=/etc/schuhkarton.env
BACKUP=/var/backups/schuhkarton

[ "$(id -u)" = 0 ] || { echo "Bitte als root ausführen."; exit 1; }
export DEBIAN_FRONTEND=noninteractive
echo "Installiere Systempakete (1 bis 2 Minuten) ..."
apt-get update -qq
apt-get install -y -qq git ca-certificates python3 python3-venv libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 >/dev/null

id schuhkarton >/dev/null 2>&1 || useradd --system --home "$DATA" --shell /usr/sbin/nologin schuhkarton
install -d -m 700 -o schuhkarton -g schuhkarton "$DATA" "$BACKUP"

if [ -x "$APP/venv/bin/schuhkarton" ] && [ -f "$DATA/schuhkarton.db" ]; then
  echo "Sichere die Daten vor der Aktualisierung ..."
  runuser -u schuhkarton -- env SK_DATA="$DATA" "$APP/venv/bin/schuhkarton" sicherung "$BACKUP/vor-update-$(date +%F-%H%M%S).zip"
fi

# Aus einem entpackten Ordner installieren, wenn das Skript darin liegt, sonst von GitHub
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-/nonexistent/x}")/.." 2>/dev/null && pwd || true)"
install -d "$APP"
if [ -n "$HERE" ] && [ -f "$HERE/pyproject.toml" ] && [ "$HERE" != "$APP/src" ]; then
  SRC="$HERE"
elif [ -d "$APP/src/.git" ]; then
  git -C "$APP/src" fetch -q --depth 1 origin "$BRANCH"
  git -C "$APP/src" reset -q --hard FETCH_HEAD
  SRC="$APP/src"
else
  git clone -q --depth 1 -b "$BRANCH" "$REPO" "$APP/src"
  SRC="$APP/src"
fi

# GitHub liefert dieses Skript manchmal noch einige Minuten in alter Fassung aus. Immer mit der aus dem Projekt weitermachen.
if [ "$SRC" = "$APP/src" ] && [ -z "${SK_REEXEC:-}" ]; then
  SK_REEXEC=1 exec bash "$APP/src/install/install.sh"
fi

echo "Installiere Schuhkarton (1 bis 3 Minuten) ..."
[ -d "$APP/venv" ] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q --upgrade --force-reinstall --no-deps "$SRC"
"$APP/venv/bin/pip" install -q "$SRC"

if [ ! -f "$CONF" ]; then
  cat > "$CONF" <<EOF
SK_DATA=$DATA
SK_HOST=${SK_HOST:-0.0.0.0}
SK_PORT=${SK_PORT:-8090}
SK_TZ=Europe/Berlin
# IP-Adresse des Reverse Proxy. Nur diesem Absender wird die Angabe "HTTPS" geglaubt.
SK_TRUSTED_PROXY=${SK_TRUSTED_PROXY:-127.0.0.1}
EOF
fi

cat > /etc/systemd/system/schuhkarton.service <<EOF
[Unit]
Description=Schuhkarton Buchhaltung
After=network-online.target
Wants=network-online.target

[Service]
User=schuhkarton
EnvironmentFile=$CONF
ExecStart=$APP/venv/bin/schuhkarton start
Restart=on-failure
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=$DATA $BACKUP

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/schuhkarton-sicherung.service <<EOF
[Unit]
Description=Schuhkarton Sicherung

[Service]
Type=oneshot
User=schuhkarton
EnvironmentFile=$CONF
ExecStart=/bin/sh -c '$APP/venv/bin/schuhkarton sicherung $BACKUP/taeglich-\$\$(date +%%F).zip'
ExecStartPost=/usr/bin/find $BACKUP -name "taeglich-*.zip" -mtime +14 -delete
EOF
cat > /etc/systemd/system/schuhkarton-sicherung.timer <<EOF
[Unit]
Description=Schuhkarton Sicherung jede Nacht

[Timer]
OnCalendar=*-*-* 02:40
Persistent=true

[Install]
WantedBy=timers.target
EOF
cat > /usr/local/bin/schuhkarton <<EOF
#!/bin/sh
set -a; . $CONF; set +a
cd $DATA && exec runuser -u schuhkarton -- $APP/venv/bin/schuhkarton "\$@"
EOF
chmod 755 /usr/local/bin/schuhkarton
cat > /usr/local/bin/schuhkarton-update <<EOF
#!/bin/sh
export LC_ALL=C.UTF-8
exec bash $APP/src/install/install.sh
EOF
chmod 755 /usr/local/bin/schuhkarton-update
cat > /usr/local/bin/schuhkarton-erweiterung <<EOF
#!/bin/sh
# Installiert ein Erweiterungspaket (.whl) und startet den Dienst neu
set -e
[ -f "\$1" ] || { echo "Aufruf: schuhkarton-erweiterung PAKET.whl [WEITERES.whl]"; exit 1; }
$APP/venv/bin/pip install -q --upgrade --force-reinstall --no-deps "\$@"
systemctl restart schuhkarton.service
echo "Installiert. Den Lizenzschlüssel trägst du unter Einstellungen, Erweiterungen ein."
EOF
chmod 755 /usr/local/bin/schuhkarton-erweiterung
systemctl daemon-reload
systemctl enable -q schuhkarton.service
systemctl enable -q --now schuhkarton-sicherung.timer
systemctl restart schuhkarton.service
for _ in $(seq 20); do systemctl is-active -q schuhkarton.service && [ -f "$DATA/schuhkarton.db" ] && break; sleep 1; done
systemctl is-active -q schuhkarton.service || { echo "Der Dienst startet nicht:"; journalctl -u schuhkarton -n 30 --no-pager; exit 1; }
echo "Fertig: http://$(hostname -I | awk '{print $1}'):$(sed -n 's/^SK_PORT=//p' "$CONF")"
