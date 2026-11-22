#!/usr/bin/env bash
# Run with sudo on the server from a folder holding: lab-media-backup, lab-media-updates and their .service/.timer files.
# Installs both jobs, runs each once and checks the result; restores the previous state (removes the new units) on any failure.
set -euo pipefail
D=${1:-/tmp/lmo-install}; B=/var/backups/lab-media-ops-$(date +%Y%m%d-%H%M%S)
for f in lab-media-backup lab-media-updates; do for e in "" .service .timer; do [ -s "$D/$f$e" ]; done; python3 -I -m py_compile "$D/$f"; done
rm -rf "$D/__pycache__"
mkdir -p "$B"; chmod 700 "$B"
for f in lab-media-backup lab-media-updates; do
  [ -e /usr/local/bin/$f ] && cp -a /usr/local/bin/$f "$B/"
  for e in .service .timer; do [ -e /etc/systemd/system/$f$e ] && cp -a /etc/systemd/system/$f$e "$B/"; done
done
rollback() {
  echo "!!! FAILED at line $1: restoring the previous state"
  for f in lab-media-backup lab-media-updates; do
    systemctl disable --now $f.timer 2>/dev/null || true
    if [ -e "$B/$f" ]; then install -m 755 "$B/$f" /usr/local/bin/$f; else rm -f /usr/local/bin/$f; fi
    for e in .service .timer; do if [ -e "$B/$f$e" ]; then install -m 644 "$B/$f$e" /etc/systemd/system/$f$e; else rm -f /etc/systemd/system/$f$e; fi; done
  done
  systemctl daemon-reload; echo "rolled back"; exit 1
}
trap 'rollback $LINENO' ERR
for f in lab-media-backup lab-media-updates; do
  install -m 755 -o root -g root "$D/$f" /usr/local/bin/$f
  install -m 644 -o root -g root "$D/$f.service" /etc/systemd/system/$f.service
  install -m 644 -o root -g root "$D/$f.timer" /etc/systemd/system/$f.timer
done
systemctl daemon-reload
echo "== backup run"; systemctl start lab-media-backup.service
[ "$(systemctl show lab-media-backup.service -p Result --value)" = success ]
grep -q '^lab_media_config_backup_success 1$' /var/lib/prometheus/node-exporter/lab_media_config_backup.prom
ls -l /var/backups/mediaserver/mediaserver-config-*.tar.gz | tail -1 | awk '{print $1, $5, $9}'
/usr/local/bin/lab-media-backup --restore-test
echo "== update check run"; systemctl start lab-media-updates.service
[ "$(systemctl show lab-media-updates.service -p Result --value)" = success ] || echo "(some services gave no answer: see the metric file)"
grep -E '^lab_media_updates_(total|success|oldest_age_seconds)' /var/lib/prometheus/node-exporter/lab_media_updates.prom
systemctl enable --now lab-media-backup.timer lab-media-updates.timer
systemctl list-timers lab-media-backup.timer lab-media-updates.timer --no-legend | cut -c1-90
trap - ERR
echo "OK: lab-media-backup and lab-media-updates installed (previous state in $B)"
