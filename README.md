# mediaserver

A self-hosted media server as one Docker Compose project: **request** a film or series, have it **found and downloaded through a VPN**, **imported and given subtitles**, and **watched** in Plex. Twelve containers, one `.env` file, every web UI behind your own reverse proxy with HTTPS.

| App | Role | Local port | Name (example) |
|---|---|---|---|
| **Plex** | plays the library on phones, TVs and Chromecast | 32400 (also on the LAN) | `plex.example.com` |
| **Seerr** | request page: pick a title, it is sent to Radarr or Sonarr | 5055 | `seerr.example.com` |
| **Radarr** / **Sonarr** | manage films / series: search, pick the best release, import, rename | 7878 / 8989 | `radarr.…` / `sonarr.…` |
| **Prowlarr** (+ **FlareSolverr**) | one place for all indexers; FlareSolverr opens Cloudflare-protected ones | 9696 | `prowlarr.…` |
| **qBittorrent** behind **gluetun** | torrent client that lives *inside* the VPN container's network (kill switch) | 8085 | `qbit.…` |
| **SABnzbd** | Usenet downloader (needs a Usenet provider account) | 8086 | `sabnzbd.…` |
| **Unpackerr** | unpacks rar/zip releases so they can be imported | – | – |
| **Bazarr** | downloads subtitles next to each file | 6767 | `bazarr.…` |
| **Tautulli** | Plex statistics and play history | 8181 | `tautulli.…` |

All UIs listen on `127.0.0.1` only. Nothing is exposed to the internet by this project; you decide how to reach the proxy (LAN, VPN, tunnel).

> Use it only for content you are allowed to have, and indexers/providers that you have the right to use. This project ships no indexers and no content.

---

## How it works (flows)

### 1 · The big picture

```mermaid
flowchart LR
    You(["You: phone, TV, Chromecast"])
    subgraph Server["Your server (Docker Compose project: mediaserver)"]
        NGX["Reverse proxy<br/>(nginx, HTTPS)"]
        Seerr["Seerr<br/>requests"]
        Radarr["Radarr<br/>films"]
        Sonarr["Sonarr<br/>series"]
        Prowlarr["Prowlarr<br/>indexers"]
        Flare["FlareSolverr"]
        subgraph VPN["VPN network namespace"]
            Gluetun["gluetun<br/>OpenVPN + kill switch"]
            QB["qBittorrent"]
        end
        SAB["SABnzbd"]
        Unp["Unpackerr"]
        Bazarr["Bazarr<br/>subtitles"]
        Plex["Plex"]
        Taut["Tautulli"]
        Disk[("One /data tree<br/>torrents, usenet, media")]
    end
    Idx["Indexers"]
    Prov["VPN provider"]
    Use["Usenet provider"]

    You -->|"https://name.example.com"| NGX
    NGX --> Seerr & Radarr & Sonarr & Prowlarr & Bazarr & Plex & Taut & SAB & QB
    Seerr -->|request| Radarr
    Seerr -->|request| Sonarr
    Radarr -->|search| Prowlarr
    Sonarr -->|search| Prowlarr
    Prowlarr --> Flare
    Prowlarr --> Idx
    Radarr -->|torrent| QB
    Sonarr -->|torrent| QB
    Radarr -->|nzb| SAB
    Sonarr -->|nzb| SAB
    QB --- Gluetun
    Gluetun ==>|"only way out"| Prov
    SAB --> Use
    QB --> Disk
    SAB --> Disk
    Unp --> Disk
    Radarr -->|"hard-link import"| Disk
    Sonarr -->|"hard-link import"| Disk
    Bazarr -->|subtitles| Disk
    Disk --> Plex
    Plex --> You
    Taut --> Plex
```

### 2 · One film, from request to playback

```mermaid
sequenceDiagram
    actor You
    participant Seerr
    participant Radarr
    participant Prowlarr
    participant QB as qBittorrent (in the VPN)
    participant Disk as /data
    participant Bazarr
    participant Plex
    You->>Seerr: request a film
    Seerr->>Radarr: add movie (monitored)
    Radarr->>Prowlarr: search all indexers
    Prowlarr-->>Radarr: releases
    Radarr->>QB: send the best release (category radarr)
    QB->>Disk: download to /data/torrents/radarr
    Radarr->>Disk: hard-link into /data/media/movies (no copy)
    Radarr->>Plex: refresh the library
    Bazarr->>Disk: add subtitles next to the file
    You->>Plex: watch (direct play on the LAN, or through the proxy)
```

### 3 · The VPN kill switch

qBittorrent has **no network of its own**: `network_mode: service:gluetun` puts it inside gluetun's network namespace. The only route out is the VPN tunnel, and gluetun's firewall drops everything else. If the tunnel drops, qBittorrent simply has no connectivity: nothing leaks.

```mermaid
flowchart LR
    QB["qBittorrent"] -->|"same network namespace"| G["gluetun"]
    G -->|"tun0 up: encrypted"| P["VPN provider"]
    G -.->|"tun0 down: firewall drops all traffic"| X(("no egress"))
    LAN["Your LAN"] -->|"UI port only (127.0.0.1:8085)"| G
```

Because qBittorrent shares gluetun's namespace *by id*, recreating gluetun leaves qBittorrent on a dead namespace. `depends_on … restart: true` handles a restart through Compose; if Docker restarts gluetun on its own, recreate qBittorrent (`docker compose up -d --force-recreate qbittorrent`).

### 4 · One storage tree, so imports are hard links

Every container that touches media sees the **same** `/data`. Radarr/Sonarr then import a finished download with a **hard link**: instant, no second copy, and the torrent keeps seeding.

```mermaid
flowchart TB
    Root["MEDIA_ROOT (one filesystem)"] --> T["torrents/<br/>qBittorrent downloads"]
    Root --> U["usenet/<br/>SABnzbd downloads"]
    Root --> M["media/"]
    M --> Mov["movies/ (Radarr root folder)"]
    M --> Tv["tv/ (Sonarr root folder)"]
    T -. "hard link on import" .-> Mov
    T -. "hard link on import" .-> Tv
```

Keep `MEDIA_ROOT` on **one** filesystem (hard links cannot cross filesystems). Move the library later by changing only `MEDIA_ROOT`.

### 5 · Names and TLS

```mermaid
flowchart LR
    Dev["Browser / app"] -->|"1 radarr.example.com?"| DNS["Your DNS<br/>(A record to the server)"]
    DNS -->|"2 server LAN address"| Dev
    Dev -->|"3 https"| NGX["nginx :443<br/>wildcard certificate"]
    NGX -->|"4 http://127.0.0.1:7878"| App["Radarr"]
    LE["Let's Encrypt<br/>DNS-01 challenge"] -. "issues *.example.com" .-> NGX
```

Plex is special: apps and Chromecasts do not use your DNS and cannot resolve `plex.example.com`, so Plex **advertises the LAN address only** (`ADVERTISE_IP`). Browsers can still use the HTTPS name; TVs and casting use `http://<LAN_IP>:32400`.

### 6 · Keeping it healthy (optional)

```mermaid
flowchart LR
    U["scripts/update-stack.sh"] -->|"1 preflight, 2 backup, 3 pull, 4 up -d"| S["stack"]
    S -->|"5 verify: containers, apps, qBittorrent on gluetun"| V{"healthy?"}
    V -->|yes| OK["done (old images kept for rollback)"]
    V -->|no| RB["automatic rollback to the previous images"]
    C["extras/ops: update check + nightly backup"] -.->|"metrics for Prometheus (optional)"| M["monitoring"]
```

---

## Requirements

- A Linux server with Docker Engine + the Compose plugin (v2). 4 cores / 8 GB RAM is plenty (memory limits are set per container).
- A VPN account from a provider gluetun knows (default `VPN_SERVICE_PROVIDER=protonvpn`) with OpenVPN user name/password. gluetun picks a random server from its built-in list on every (re)connect and moves to another one when the health check fails. Filters such as `VPN_SERVER_COUNTRIES`: see the [gluetun wiki](https://github.com/qdm12/gluetun-wiki). A single custom `.ovpn` also works but needs a compose edit and gives no failover (gluetun uses only its first `remote`).
- Disk space for the library (one filesystem for `MEDIA_ROOT`).
- Optional: a domain + a reverse proxy with a wildcard certificate; a Plex account (Plex Pass only for hardware transcoding); a Usenet provider and/or torrent indexers.

## Quick start

```bash
git clone https://github.com/iBrobdingnagian/mediaserver.git
cd mediaserver
```

**1 · Prepare the folders** (creates the media tree and config folders owned by `PUID:PGID`):

```bash
sudo MEDIA_ROOT=/srv/media CONFIG_ROOT=/srv/mediaserver/config PUID=1000 PGID=1000 scripts/prepare-host.sh
```

**2 · Put the VPN files on the server** (never in git). gluetun refuses to start without them, so qBittorrent can never run unprotected:

```bash
sudo install -d -m 700 /srv/mediaserver/vpn
printf '%s' 'YOUR_VPN_USER'     | sudo tee /srv/mediaserver/vpn/openvpn_user     >/dev/null
printf '%s' 'YOUR_VPN_PASSWORD' | sudo tee /srv/mediaserver/vpn/openvpn_password >/dev/null
sudo chmod 600 /srv/mediaserver/vpn/openvpn_*
```

**3 · Configure** `cp .env.example .env` and edit it. The ones you almost certainly change: `LAN_IP`, `LAN_SUBNET`, `TZ`, `PUID/PGID`, `MEDIA_ROOT`, `VIDEO_GID`/`RENDER_GID` (`getent group video render`), and `PLEX_CLAIM` once (get a token at <https://plex.tv/claim>, valid 4 minutes; empty it afterwards). Everything else has a working default (see [Variables](#variables)).

**4 · Start**

```bash
docker compose config -q && docker compose up -d
docker compose ps          # gluetun must become "healthy" before qbittorrent starts
```

**5 · Names and TLS** (skip if you use the apps by `http://127.0.0.1:<port>` through an SSH tunnel). Create DNS A records (or one wildcard) for `plex seerr radarr sonarr prowlarr bazarr tautulli qbit sabnzbd` pointing at the server's LAN address, get a wildcard certificate, then generate the vhosts:

```bash
# one wildcard certificate with a DNS-01 challenge (no open port needed), example with the Cloudflare plugin:
sudo certbot certonly --dns-cloudflare --dns-cloudflare-credentials /etc/letsencrypt/cloudflare.ini -d example.com -d '*.example.com'

DOMAIN=example.com scripts/nginx-vhosts.sh ./nginx-out     # writes one .conf per app, changes nothing
sudo cp nginx-out/*.conf /etc/nginx/conf.d/ && sudo nginx -t && sudo systemctl reload nginx
```

The generated files use `http2 on;` (nginx 1.25.1 or newer; older: use `listen 443 ssl http2;`). Any other reverse proxy works the same way: one name per app → `127.0.0.1:<port>` with WebSocket upgrade headers.

### First-run settings (do these in order)

1. **qBittorrent** (`docker logs qbittorrent` prints a temporary password on first start). Options → Downloads: default save path `/data/torrents`, incomplete `/data/torrents/incomplete`; create categories `radarr` and `sonarr` with save paths `/data/torrents/radarr` and `/data/torrents/sonarr`. Options → Web UI: keep authentication on and add your `qbit.<domain>` name to the allowed host headers.
2. **SABnzbd** (optional, needs a Usenet provider): Folders → completed `/data/usenet/complete`, incomplete `/data/usenet/incomplete`; categories `radarr`/`sonarr`; add `sabnzbd.<domain>` to `host_whitelist`; add your provider under Servers.
3. **Prowlarr**: add indexers; Settings → Indexers → add a FlareSolverr proxy `http://flaresolverr:8191` (give it a tag and put the tag on the indexers behind Cloudflare); Settings → Apps → add Radarr `http://radarr:7878` and Sonarr `http://sonarr:8989` with their API keys (Settings → General in each app).
4. **Radarr / Sonarr**: Settings → Media Management → root folders `/data/media/movies` and `/data/media/tv`, enable *Use hardlinks instead of copy*. Settings → Download Clients: qBittorrent host `gluetun`, port `8080`, category `radarr`/`sonarr`; SABnzbd host `sabnzbd`, port `8080`.
5. **Unpackerr**: put the two API keys in `.env` (`RADARR_API_KEY`, `SONARR_API_KEY`) and run `docker compose up -d unpackerr`.
6. **Bazarr**: connect Radarr and Sonarr (hosts `radarr`/`sonarr`, same ports and keys), pick languages, add subtitle providers.
7. **Plex**: sign in, add libraries `/data/media/movies` and `/data/media/tv` (mounted read-only). Settings → Network: set *Custom server access URLs* to your HTTPS name and *List of IP addresses and networks that are allowed without auth* to your LAN. Hardware transcoding needs Plex Pass and the GPU device (`PLEX_DRI_DEVICE`).
8. **Seerr**: sign in with Plex, add Radarr (`radarr:7878`) and Sonarr (`sonarr:8989`) with their keys, choose default profiles and root folders. Settings → Plex → Tautulli: host `tautulli`, port `8181`, API key from Tautulli.
9. **Check the kill switch** once: `docker exec qbittorrent curl -s https://ifconfig.me` should show the VPN address, never your home address; stop the tunnel (`docker exec gluetun ip link set tun0 down`) and the same command must fail.

## Variables

All variables are optional; defaults are in `docker-compose.yml` and listed in [`.env.example`](.env.example).

| Group | Variables |
|---|---|
| General | `DOMAIN`, `TZ`, `PUID`, `PGID`, `RESTART_POLICY`, `LAN_IP`, `LAN_SUBNET` |
| Storage | `MEDIA_ROOT` (one filesystem), `CONFIG_ROOT` |
| Images | one `*_IMAGE` per app, for example `RADARR_IMAGE=lscr.io/linuxserver/radarr:5.14.0` to pin a version |
| Resources | one `MEM_*` limit per app; `LOG_MAX_SIZE`, `LOG_MAX_FILE` (log rotation) |
| VPN | `VPN_DIR`, `VPN_USER_FILE`, `VPN_PASSWORD_FILE`, `VPN_SERVICE_PROVIDER`, `VPN_TYPE`, `VPN_SERVER_COUNTRIES`, `VPN_SECURE_CORE_ONLY`, `VPN_PORT` |
| Plex | `PLEX_CLAIM`, `PLEX_VERSION`, `PLEX_ADVERTISE_IP`, `PLEX_DRI_DEVICE`, `VIDEO_GID`, `RENDER_GID` |
| Keys | `RADARR_API_KEY`, `SONARR_API_KEY` (for Unpackerr) |

Ports, the `127.0.0.1` bind address and the container names are intentionally **not** variables: the proxy config, the update script and the optional monitoring refer to them.

## Day 2

**Update** with the guarded script instead of a blind `pull`:

```bash
scripts/update-stack.sh --pull-only     # download, list which images are newer, touch no container
scripts/update-stack.sh                 # preflight, backup, pull, recreate what changed, verify, automatic rollback
scripts/update-stack.sh --rollback <backup-folder>
scripts/update-stack.sh --prune         # delete old images after a good update
```

It refuses to run while someone is watching Plex (`--force` to override), checks free disk space, backs up the config folders (set `BACKUP_CMD` to a SQLite-aware backup for a consistent copy; see `extras/ops`), and after the update verifies that every container is healthy, every app answers and qBittorrent is still inside gluetun's network; otherwise it re-tags the previous images and recreates. Pin versions with the `*_IMAGE` variables to stop an app from moving.

**Quality profiles** (TRaSH Guides) for Radarr and Sonarr with [Recyclarr](https://recyclarr.dev), as a one-off container, no extra service:

```bash
scripts/recyclarr-sync.sh              # preview only (changes nothing)
scripts/recyclarr-sync.sh sync         # create/update the TRaSH profiles and custom formats
```

It reads the API keys from the apps' own `config.xml` into a mode-0600 `secrets.yml` (never on a command line). Existing movies and series keep their profile; switch them in the Mass Editor.

**Backup and update notices (optional)**: [`extras/ops`](extras/ops) has a nightly backup (config folders plus every SQLite database as a consistent snapshot, verified before it is kept, root-only archives) and a daily check for newer images that never pulls, both writing metrics for Prometheus' node exporter textfile collector, with systemd units and an installer that rolls back on failure. Read the header comments before installing; adjust the user name and paths for your server. Tests: `python3 -I extras/ops/test_lab_media_backup.py`.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| qBittorrent UI unreachable after gluetun restarted | qBittorrent holds the old namespace: `docker compose up -d --force-recreate qbittorrent` |
| Chromecast/TV says "unable to play" | The advertised address must be the **LAN IP** (`ADVERTISE_IP`), not an HTTPS name those devices cannot resolve |
| Radarr/Sonarr cannot import ("file not found") | The download client's paths differ from `/data`: use the categories and paths from the first-run list; both apps and the client must see the same `/data` |
| Imports copy instead of hard-link | `MEDIA_ROOT` spans two filesystems, or *Use hardlinks* is off |
| qBittorrent login returns HTTP 204 / "Unauthorized" through the proxy | qBittorrent 5 checks Host/Referer: keep the proxy's `Host` header and list the name in the allowed host headers |
| Containers cannot write their config | Wrong owner: re-run `scripts/prepare-host.sh` with the right `PUID/PGID` (Seerr always uses uid 1000) |
| Plex shows no hardware transcoding | Needs Plex Pass; check `PLEX_DRI_DEVICE` exists and `VIDEO_GID`/`RENDER_GID` match `getent group video render` |

## Security notes

- Nothing real is committed: `.env`, `secrets.yml`, `*.ovpn` and the VPN folder are in `.gitignore`. Keep the VPN files `0600` in a `0700` folder, outside the repository.
- Web UIs bind to `127.0.0.1`; only Plex (32400) listens on the LAN address. Put a reverse proxy with HTTPS in front and enable authentication in every app.
- All containers run with `no-new-privileges`; Seerr also drops all capabilities.
- The compose file is for a single trusted host. If you expose any of this to the internet, add proper authentication in front (an SSO proxy or VPN access) and read each app's security notes.

## Repository layout

```
docker-compose.yml        the stack (12 containers)
.env.example              every variable with its default
scripts/
  prepare-host.sh         create folders with the right owner (guards against unsafe paths)
  nginx-vhosts.sh         generate one nginx vhost per app (writes files only)
  update-stack.sh         guarded update with backup, verification and rollback
  recyclarr-sync.sh       TRaSH profiles for Radarr/Sonarr via a one-off Recyclarr container
recyclarr/recyclarr.yml   the Recyclarr configuration (profile ids from the TRaSH Guides)
extras/ops/               optional: nightly backup + image-update check, systemd units, tests
```

No license has been chosen yet; until one is added all rights are reserved by the author.
