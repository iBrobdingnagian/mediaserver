#!/usr/bin/env bash
# Sync TRaSH quality profiles and custom formats into Radarr and Sonarr with Recyclarr (one-off container, no 13th stack service).
# Run on the server as the user that runs docker:   ~/mediaserver/stack/recyclarr-sync.sh [sync | sync --preview | sync radarr --preview | list ... | <any recyclarr args>]
#   no argument = "sync --preview" (shows what would change, changes nothing). A real sync needs the word "sync" without --preview.
# Keys: read from the apps' own config.xml and written to ~/mediaserver/config/recyclarr/secrets.yml (mode 0600). They are never put on a command line,
# in the environment or in a log. Config: recyclarr.yml next to this script (copied to the config folder).
# Existing movies/series keep their profile: Recyclarr only creates/updates the TRaSH profiles and formats. Switch items in the Radarr/Sonarr UI
# (Mass Editor) or change Seerr's default profile when you want to use them. Radarr's quality SIZE limits do change for all profiles right away (Sonarr's are set by hand, not synced).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
CFG=${CONFIG_ROOT:-$HOME/mediaserver/config}/recyclarr
IMAGE=${RECYCLARR_IMAGE:-ghcr.io/recyclarr/recyclarr:8}
NET=${STACK_NETWORK:-mediaserver_default}
[ -s "$HERE/recyclarr.yml" ] || { echo "recyclarr.yml missing next to the script"; exit 1; }
docker network inspect "$NET" >/dev/null 2>&1 || { echo "network $NET not found: is the stack running?"; exit 1; }
umask 077
mkdir -p "$CFG"; chmod 700 "$CFG"
cp -f "$HERE/recyclarr.yml" "$CFG/recyclarr.yml"
key() { grep -oP '(?<=<ApiKey>)[^<]+' "${CONFIG_ROOT:-$HOME/mediaserver/config}/$1/config.xml" 2>/dev/null | head -n1 || true; }   # empty on failure: the check below reports it
rk=$(key radarr); sk=$(key sonarr)
[ -n "$rk" ] && [ -n "$sk" ] || { echo "could not read an API key from the apps' config.xml"; exit 1; }
tmp=$(mktemp "$CFG/.secrets.XXXXXX"); printf 'radarr_api_key: %s\nsonarr_api_key: %s\n' "$rk" "$sk" > "$tmp"; chmod 600 "$tmp"; mv -f "$tmp" "$CFG/secrets.yml"
unset rk sk
args=("$@"); [ ${#args[@]} -eq 0 ] && args=(sync --preview)
exec docker run --rm --network "$NET" --user "$(id -u):$(id -g)" -e TZ="${TZ:-UTC}" -v "$CFG:/config" "$IMAGE" "${args[@]}"
