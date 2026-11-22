#!/usr/bin/env bash
# Run on the server as root (sudo) BEFORE the first start. Creates the media tree and config dirs
# owned by PUID/PGID (otherwise Docker creates them as root and the apps cannot write).
# Seerr ignores PUID/PGID and always runs as uid 1000, so its config dir stays 1000:1000.
set -euo pipefail
MEDIA_ROOT=${MEDIA_ROOT:-/srv/media}
CONFIG_ROOT=${CONFIG_ROOT:-/srv/mediaserver/config}
PUID=${PUID:-1000}; PGID=${PGID:-1000}

# Refuse anything that is not a deep path under /home, /srv, /mnt or /data (guards the recursive chown).
# The sentinel keeps trailing newlines that $(...) would otherwise strip.
safe_root() {
  local raw=$1 p
  case $raw in *$'\n'*|*$'\r'*) echo "refusing path with control characters" >&2; return 1 ;; esac
  p=$(realpath -m -- "$raw"; printf x); p=${p%x}; p=${p%$'\n'}
  case $p in *$'\n'*|*$'\r'*) echo "refusing resolved path with control characters" >&2; return 1 ;; esac
  case $p in
    /home/?*/?*|/srv/?*|/mnt/?*|/data/?*) printf '%s\n' "$p" ;;
    *) echo "refusing unsafe path: $raw (resolved to $p)" >&2; return 1 ;;
  esac
}
MEDIA_ROOT=$(safe_root "$MEDIA_ROOT")
CONFIG_ROOT=$(safe_root "$CONFIG_ROOT")

# Every directory we create must stay inside its root: reject symlinked components before any mutation.
contained() {
  local r; r=$(realpath -m -- "$1"; printf x); r=${r%x}; r=${r%$'\n'}   # sentinel: keep a trailing newline in the name
  case $r in *$'\n'*|*$'\r'*) echo "refusing: $1 resolves to a path with control characters" >&2; return 1 ;; esac
  [ "$r" = "$1" ] || { echo "refusing: $1 is or passes through a symlink" >&2; return 1; }
}
media_dirs=(torrents usenet media media/movies media/tv)
conf_dirs=(qbittorrent sabnzbd prowlarr radarr sonarr bazarr plex tautulli seerr)
for d in "${media_dirs[@]}"; do contained "$MEDIA_ROOT/$d"; done
for d in "${conf_dirs[@]}"; do contained "$CONFIG_ROOT/$d"; done

for d in "${media_dirs[@]}"; do mkdir -p -- "$MEDIA_ROOT/$d"; done
for d in "${conf_dirs[@]}"; do mkdir -p -- "$CONFIG_ROOT/$d"; done
chown -R --preserve-root -- "$PUID:$PGID" "$MEDIA_ROOT" "$CONFIG_ROOT"
chown -R --preserve-root -- 1000:1000 "$CONFIG_ROOT/seerr"
df -h -- "$MEDIA_ROOT" | tail -1
