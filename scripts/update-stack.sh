#!/usr/bin/env bash
# Update the mediaserver stack safely: preflight, config backup, pull, recreate only what changed, verify, automatic rollback.
# Run on the server as the user that runs docker, from anywhere:   ~/mediaserver/stack/update-stack.sh [option]
#   (no option)   full update
#   --pull-only   only download new images and list which ones changed; containers are not touched
#   --rollback D  put back the images recorded in backup folder D (e.g. ~/mediaserver/backups/20261122-210000)
#   --prune       after a good update, delete the old images (cannot be undone; rollback needs them)
#   --force       update even if someone is watching Plex right now
# This script prunes only with --prune. lab-docker-prune (weekly, Sunday) removes untagged images but keeps every image named in
# an update backup of the last 14 days, so a rollback works for two weeks after an update.
set -euo pipefail

STACK=${STACK_DIR:-$HOME/mediaserver/stack}
CONFIG=${CONFIG_ROOT:-$HOME/mediaserver/config}
BACKUPS=${BACKUP_DIR:-$HOME/mediaserver/backups}
KEEP=${KEEP_BACKUPS:-5}
MIN_FREE_GB=${MIN_FREE_GB:-5}
WAIT=${WAIT_SECONDS:-180}
cd "$STACK"
DC=(docker compose -f compose.yaml)
MODE=update; FORCE=0; ROLL=""
while [ $# -gt 0 ]; do
  case $1 in
    --pull-only) MODE=pull ;;
    --prune) MODE=prune ;;
    --force) FORCE=1 ;;
    --rollback) MODE=rollback; ROLL=${2:?folder missing}; shift ;;
    *) echo "unknown option $1"; exit 2 ;;
  esac
  shift
done
# Shared with lab-docker-prune (weekly): it skips its run while this lock is held, so no image cleanup overlaps an update or rollback.
mkdir -p "$BACKUPS"; exec 9>>"$BACKUPS/.images.lock"
flock -w 600 9 || { echo "another update, rollback or the weekly image cleanup holds $BACKUPS/.images.lock; try again later"; exit 1; }

services() { "${DC[@]}" config --services | sort; }
image_ids() {  # "service image-id image-reference" of every running container (the reference, e.g. lscr.io/...:latest, is what a rollback re-tags)
  for s in $(services); do
    id=$(docker inspect "$s" --format '{{.Image}}' 2>/dev/null || true)
    ref=$(docker inspect "$s" --format '{{.Config.Image}}' 2>/dev/null || true)
    [ -n "$id" ] && echo "$s $id ${ref:-?}"
  done
}
# ports the apps answer on (same list as the metrics collector)
declare -A PORT=([radarr]=7878/ping [sonarr]=8989/ping [prowlarr]=9696/ping [bazarr]=6767/ [seerr]=5055/api/v1/status [tautulli]=8181/status [sabnzbd]=8086/ [plex]=32400/identity [qbittorrent]=8085/)
verify() {  # returns 0 when every container runs, healthchecks are healthy, apps answer and qbittorrent is inside gluetun's network
  local bad=0 s st h code gid mode
  for s in $(services); do
    st=$(docker inspect "$s" --format '{{.State.Status}}' 2>/dev/null || echo missing)
    h=$(docker inspect "$s" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' 2>/dev/null || echo none)
    if [ "$st" != running ] || { [ "$h" != none ] && [ "$h" != healthy ]; }; then echo "  NOT READY: $s ($st/$h)"; bad=1; fi
  done
  for s in "${!PORT[@]}"; do
    code=$(curl -q -s --noproxy '*' -o /dev/null -m 8 -w '%{http_code}' "http://127.0.0.1:${PORT[$s]}" || true)
    case $code in 2??|3??|401) ;; *) echo "  NO ANSWER: $s ($code)"; bad=1 ;; esac
  done
  gid=$(docker inspect gluetun --format '{{.Id}}' 2>/dev/null || echo x)
  mode=$(docker inspect qbittorrent --format '{{.HostConfig.NetworkMode}}' 2>/dev/null || echo x)
  [ "$mode" = "container:$gid" ] || { echo "  qbittorrent is not on gluetun's network (recreate it)"; bad=1; }
  return $bad
}
wait_ready() { local t=0; until verify >/tmp/update-verify.$$ 2>&1; do t=$((t+10)); [ $t -ge "$WAIT" ] && { cat /tmp/update-verify.$$; rm -f /tmp/update-verify.$$; return 1; }; sleep 10; done; rm -f /tmp/update-verify.$$; return 0; }

rollback_to() {  # $1 = backup folder with images.txt
  local d=$1 f=$1/rollback.override.yaml s id ref
  [ -s "$d/images.txt" ] || { echo "no images.txt in $d"; return 1; }
  echo "putting back the images from $d"
  if [ "$(head -n1 "$d/images.txt" | wc -w)" -ge 3 ]; then
    # Re-tag the old image ids with their original references, then a plain up -d: containers keep a normal reference (so the update check and a
    # later redeploy see the tag, not an image id) and the local tag no longer points at the bad pulled image.
    while read -r s id ref; do
      case $ref in ''|'?'|sha256:*) echo "  $s: no usable reference, skipped" ;; *) docker tag "$id" "$ref" ;; esac
    done < "$d/images.txt"
    "${DC[@]}" up -d --no-build 2>&1 | tail -15
  else    # older backup folder without references: pin the ids with an override (containers then show an id as their image)
    { echo "services:"; while read -r s id; do echo "  $s:"; echo "    image: $id"; done < "$d/images.txt"; } > "$f"
    "${DC[@]}" -f "$f" up -d --no-build 2>&1 | tail -15
  fi
  wait_ready && echo "rollback OK" || { echo "rollback did not reach a healthy state: check docker compose ps"; return 1; }
}

case $MODE in
  prune)
    verify || { echo "stack is not healthy: not pruning"; exit 1; }
    docker image prune -f; docker system df | head -3; exit 0 ;;
  rollback)
    rollback_to "$(readlink -f "$ROLL")"; exit $? ;;
esac

# ---------- preflight ----------
"${DC[@]}" config -q
free=$(df --output=avail -BG / | tail -1 | tr -dc 0-9); [ "$free" -ge "$MIN_FREE_GB" ] || { echo "only ${free} GB free (< $MIN_FREE_GB): stop"; exit 1; }
echo "== before: $(verify >/dev/null 2>&1 && echo healthy || echo NOT healthy)"
if [ "$MODE" = update ]; then
  verify >/dev/null 2>&1 || { echo "the stack is not healthy before the update; fix that first (see: docker compose ps)"; exit 1; }
  if [ "$FORCE" -eq 0 ]; then   # do not interrupt a stream: ask Tautulli how many are active
    n=$(python3 -I - "$CONFIG/tautulli/config.ini" <<'PY' 2>/dev/null || echo "?"
import re, sys, json, urllib.request
k = re.search(r"^api_key\s*=\s*(\S+)", open(sys.argv[1]).read(), re.M).group(1)
d = json.load(urllib.request.urlopen("http://127.0.0.1:8181/api/v2?apikey=%s&cmd=get_activity" % k, timeout=8))
print(d["response"]["data"].get("stream_count", 0))
PY
)
    if [ "$n" != 0 ]; then echo "Plex activity: $n stream(s) (or unknown). Wait, or use --force."; exit 1; fi
  fi
fi

TS=$(date +%Y%m%d-%H%M%S); B=$BACKUPS/$TS; mkdir -p "$B"; chmod 700 "$BACKUPS" "$B"
image_ids > "$B/images.txt"
cp -a compose.yaml "$B/compose.yaml"
echo "== backing up app configs"
if [ -n "${BACKUP_CMD:-}" ] && bash -c "$BACKUP_CMD"; then   # optional: your own consistent backup command (see extras/ops)
  echo "   backup made by BACKUP_CMD"
else   # default: a plain tar (a live database plus its -wal file is NOT a consistent snapshot: set BACKUP_CMD to a SQLite-aware backup for real safety)
  echo "   no BACKUP_CMD: plain tar of the config folders (Plex caches and metadata excluded)"
  tar -C "$CONFIG" --exclude='plex/Library/Application Support/Plex Media Server/Cache' --exclude='plex/Library/Application Support/Plex Media Server/Media' \
      --exclude='plex/Library/Application Support/Plex Media Server/Metadata' --exclude='plex/Library/Application Support/Plex Media Server/Codecs' \
      --exclude='plex/Library/Application Support/Plex Media Server/Logs' --exclude='plex/Library/Application Support/Plex Media Server/Crash Reports' \
      -czf "$B/config.tgz" . || rc=$?
  [ "${rc:-0}" -le 1 ] || { echo "!!! the fallback backup failed (tar exit $rc): not updating without a backup"; exit 1; }   # 1 = a file changed while reading: fine
  chmod 600 "$B/config.tgz"
  echo "   $(du -h "$B/config.tgz" | cut -f1) -> $B"
fi

# ---------- pull ----------
echo "== pulling images"
"${DC[@]}" pull --quiet 2>&1 | tail -15 || true
image_ids_new() { for s in $(services); do ref=$("${DC[@]}" config --format json | python3 -c "import json,sys;print(json.load(sys.stdin)['services']['$s']['image'])"); id=$(docker image inspect "$ref" --format '{{.Id}}' 2>/dev/null || true); [ -n "$id" ] && echo "$s $id"; done; }
changed=$(join <(cut -d' ' -f1,2 "$B/images.txt" | sort) <(image_ids_new | sort) | awk '$2!=$3{print $1}' | tr '\n' ' ')
echo "== images with a newer version: ${changed:-none}"
[ "$MODE" = pull ] && { echo "pull-only: containers untouched"; exit 0; }

# ---------- recreate + verify ----------
echo "== recreating changed containers (a config change, e.g. log rotation, also recreates)"
trap 'echo "!!! FAILED at line $LINENO"; rollback_to "$B" || true; exit 1' ERR
"${DC[@]}" up -d --remove-orphans 2>&1 | tail -20
if wait_ready; then
  trap - ERR
  echo "== OK: stack healthy after update. Backup: $B (old images kept; --prune removes them)"
  ls -1dt "$BACKUPS"/*/ 2>/dev/null | tail -n +$((KEEP+1)) | xargs -r rm -rf
else
  echo "!!! not healthy after the update: rolling back"; trap - ERR
  rollback_to "$B" && echo "rolled back to the previous images" || echo "ROLLBACK FAILED: see docker compose ps"
  exit 1
fi
