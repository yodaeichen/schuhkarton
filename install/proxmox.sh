#!/usr/bin/env bash
# Legt auf einem Proxmox-Host einen LXC-Container mit Schuhkarton an.
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/yodaeichen/schuhkarton/main/install/proxmox.sh)"
set -euo pipefail
RAW="https://raw.githubusercontent.com/yodaeichen/schuhkarton/${SK_BRANCH:-main}/install/install.sh"
TITLE="Schuhkarton"
command -v pct >/dev/null || { echo "Dieses Skript läuft nur auf einem Proxmox-Host."; exit 1; }
[ "$(id -u)" = 0 ] || { echo "Bitte als root ausführen."; exit 1; }

ask() { whiptail --title "$TITLE" --inputbox "$1" 10 70 "$2" 3>&1 1>&2 2>&3 || exit 1; }
pick_storage() {  # $1 = Inhalt (rootdir/vztmpl), $2 = Frage
  local items=()
  while read -r name type _ _ _ free _; do
    items+=("$name" "$type, $((free / 1024 / 1024)) GB frei")
  done < <(pvesm status -content "$1" | awk 'NR>1 && $3=="active"')
  [ "${#items[@]}" -gt 0 ] || { echo "Kein passender Speicher für $1 gefunden." >&2; exit 1; }
  if [ "${#items[@]}" = 2 ]; then echo "${items[0]}"; return; fi
  whiptail --title "$TITLE" --menu "$2" 18 70 8 "${items[@]}" 3>&1 1>&2 2>&3 || exit 1
}

CTID=$(ask "Nummer des neuen Containers" "$(pvesh get /cluster/nextid)")
[[ "$CTID" =~ ^[0-9]+$ ]] || { echo "Ungültige Nummer."; exit 1; }
if pct status "$CTID" >/dev/null 2>&1 || qm status "$CTID" >/dev/null 2>&1; then echo "Die Nummer $CTID ist schon vergeben."; exit 1; fi
NAME=$(ask "Hostname" "schuhkarton")
STORE=$(pick_storage rootdir "Speicher für den Container")
TPL_STORE=$(pick_storage vztmpl "Speicher für die Debian-Vorlage")
BRIDGE=$(ask "Netzwerkbrücke" "vmbr0")
IP=$(ask "IP-Adresse mit Netz, zum Beispiel 192.168.1.50/24, oder dhcp" "dhcp")
NET="name=eth0,bridge=$BRIDGE,ip=$IP"
if [ "$IP" != dhcp ]; then NET="$NET,gw=$(ask "Gateway" "")"; fi
VLAN=$(ask "VLAN-Nummer (leer lassen, wenn nicht benötigt)" "")
[ -z "$VLAN" ] || NET="$NET,tag=$VLAN"
PROXY=$(ask "IP-Adresse des Nginx Proxy Managers (leer lassen, wenn keiner davor steht)" "")
whiptail --title "$TITLE" --yesno "Container $CTID ($NAME) auf $STORE anlegen?\n\nNetz: $NET\nProxy: ${PROXY:-keiner}\n2 Kerne, 1 GB RAM, 8 GB Platte, Debian 13" 14 72 || exit 1

pveam update >/dev/null || true
ARCH=$(dpkg --print-architecture)  # die Liste enthält Vorlagen für amd64 und arm64
find_template() {  # $1 = Debian-Version; neueste Vorlage für die Architektur dieses Hosts
  pveam available --section system | awk -v v="debian-$1-standard" -v a="_$ARCH." 'index($2, v) == 1 && index($2, a) {print $2}' \
    | sort -V | tail -1
}
TPL=$(find_template 13)
[ -n "$TPL" ] || TPL=$(find_template 12)
[ -n "$TPL" ] || { echo "Keine Debian-Vorlage für $ARCH gefunden."; exit 1; }
pveam list "$TPL_STORE" | grep -q "$TPL" || pveam download "$TPL_STORE" "$TPL"

pct create "$CTID" "$TPL_STORE:vztmpl/$TPL" --hostname "$NAME" --cores 2 --memory 1024 --swap 512 \
  --rootfs "$STORE:8" --net0 "$NET" --unprivileged 1 --features nesting=1 --onboot 1 --timezone host
pct start "$CTID" || { echo "Container $CTID startet nicht. Einzelheiten: pct start $CTID --debug"; echo "Entfernen: pct destroy $CTID"; exit 1; }
echo "Warte auf das Netzwerk ..."
for _ in $(seq 30); do pct exec "$CTID" -- getent hosts deb.debian.org >/dev/null 2>&1 && break; sleep 2; done
echo "Richte Debian auf Deutsch ein ..."
pct exec "$CTID" -- env LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive bash -c "apt-get update -qq && apt-get install -y -qq curl locales >/dev/null \
  && sed -i 's/^# *de_DE.UTF-8/de_DE.UTF-8/' /etc/locale.gen && locale-gen >/dev/null && update-locale LANG=de_DE.UTF-8"
pct exec "$CTID" -- env LC_ALL=C.UTF-8 SK_TRUSTED_PROXY="${PROXY:-127.0.0.1}" bash -c "curl -fsSL '$RAW' -o /root/install.sh && bash /root/install.sh"
echo
echo "Öffne jetzt die angezeigte Adresse und lege den ersten Zugang an. Wer zuerst kommt, wird Verwalter."
echo "Aktualisieren: pct exec $CTID -- bash -c \"curl -fsSL $RAW | bash\""
