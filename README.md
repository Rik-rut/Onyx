# Onyx

Onyx helps you find and download movies and TV shows from public torrent
indexers, then puts them in a tidy folder layout that Plex, Jellyfin and
similar media servers can read. No accounts, no API keys, no cloud service —
it runs entirely on your own machine.

It ships with a web dashboard (the easiest way to use it), an interactive
console app, and a plain command-line tool.

## What it does

- **Discovers & browses endlessly** across **Movies**, **TV Shows**, and **Anime**
  (via keyless IMDb, TVMaze, YTS, and AniList feeds) with genre chips, sort
  controls, and dedicated full-page **Trending** grids.
- **Searches** movies, TV shows and anime across public indexers (YTS, EZTV,
  Nyaa, animetosho, The Pirate Bay and a Torrentio sidecar).
- **Ranks & profiles downloads** by seeders, resolution (`Any`, `2160p`, `1080p`,
  `720p`), quality score, or smallest size — including **Download All** with a
  Download Profile modal that prefers season packs and falls back to individual
  missing episodes automatically.
- **Downloads** chosen releases via a local Transmission daemon (the actual
  download engine — Onyx never stores your data itself).
- **Imports & manages your NAS library fast** with non-blocking startup sync, an
  in-memory library snapshot cache, free disk-space telemetry, Sonarr/Radarr
  naming, and manual **Fix Match** for existing disk folders.
- **Adds English subtitles** next to each movie/episode by default.
- **Monitors** TV shows and anime series you care about and downloads new
  episodes as they air (optional).
- **Seeds** downloads for a configurable time/ratio before removing them,
  or keeps them until you tell it to stop.

## Quick start (web dashboard — recommended)

Requirements:

- [uv](https://docs.astral.sh/uv/) — the Python/tool manager (one install,
  no other Python setup)
- Transmission (the download daemon) — install from
  [transmission-torrent.com](https://transmission-torrent.com/) and make sure
  `transmission-daemon` is available on your PATH
- Optional: ffmpeg, for converting `.ass`/`.sub` subtitles to `.srt`

Then:

```bat
:: Windows
run.bat web
```

```sh
# Linux/macOS
./run.sh web
```

The dashboard opens in your browser automatically — and if Transmission isn't already running, Onyx starts it for you. If it doesn't open, go to **http://localhost:3698**. The first time you log in you will use the default credentials `admin` / `1234` (also printed in the startup logs until changed) — the app will ask you to create a new account immediately, and it will not let you use the dashboard until you have.

If you ever forget your login later, click **Forgot account?** on the login screen to print single-use temporary credentials in the Onyx server / ZimaOS container logs; signing in with them prompts you to set a new username and password.

From there:

1. **Discover / Movies / TV / Anime** — browse trending rails (`View all` opens a
   full endless-scroll Trending page), explore by genre and sort order, or use
   **Search** (`Ctrl+K`) to look for a specific title.
2. Pick a release — or click **Download All** on TV/Anime series to pick a
   resolution/seeders profile and queue all missing seasons or episodes.
3. Watch progress in **Queue**.
4. Once downloaded, items appear in **Library** (with disk-space status and
   **Fix Match** if an existing folder needs manual metadata matching).

## Using the console

If you prefer the terminal, double-click `run.bat` (or `./run.sh`) with no
arguments to launch the interactive console — it walks you through search,
download and monitoring from a menu.

The plain command-line tool is also available:

```sh
arr search movie "Inception"
arr download movie "Inception" --auto
arr series add "Breaking Bad"
arr daemon          # background monitor loop for TV shows
```

Run `arr --help` for the full list.

## How it works

```
search  →  pick a release  →  Transmission downloads it  →  Onyx imports it
                                                          →  library folder + subtitles
```

- **Search** — public indexers are queried and results ranked by seeders/quality.
- **Download** — the release is handed to the local Transmission daemon; Onyx
  tracks progress and lets you cancel.
- **Import** — when the download completes, the file is moved/linked into
  `downloads/movies/` or `downloads/tv-shows/` under a
  `<Title> (<Year>)` / `<Show> (<Year>)/Season NN/` layout. English subtitles
  are fetched automatically and named so your media server picks them up.
- **Monitor** (optional) — for shows you add, the daemon checks for new
  episodes on a schedule, downloads and imports them automatically.

## Library layout

```
downloads/
  movies/<Title> (<Year>)/<Title> (<Year>).<ext>
                                     <Title> (<Year>).en.srt
  tv-shows/<Show> (<Year>)/Season NN/<Show> - S01E01 - <Episode Title>.<ext>
                                                       <...>.en.srt
```

Files in `.incomplete/` subfolders are never treated as library. Anime series are
imported directly into `tv-shows/` and anime films into `movies/` (no separate
`anime/` folder is created). If two files with the same name exist, identical
ones are skipped and different ones get a `.1` / `.2` suffix.

## Configuration

`arr config init` writes a documented template; `arr config show` prints the
effective settings (secrets are redacted). The file lives at
`%APPDATA%\arr\config.toml` (Windows) or `~/.config/arr/config.toml`
(Linux/macOS) — override with `--config <path>`.

Nothing needs to be configured to get started. The important settings are
`download_root`, `library_root`, and the Transmission connection
(`transmission_rpc_*`). Everything else has sensible defaults.

## Running on a server (ZimaOS)

`docker-compose.yml` carries a `x-casaos` block and pulls the pre-built
multi-arch image (`ghcr.io/rik-rut/onyx:latest`), so ZimaOS can import it
directly without cloning the repository: Settings → App Store → *Import from
compose file* → select `docker-compose.yml`. The app appears as **Onyx Media
Discovery & Downloader**, exposing the web dashboard on port 3698 plus the
Transmission ports (9091, 51413 tcp/udp). Initial default credentials
(`admin` / `1234`) and any **Forgot account?** recovery credentials are printed
directly to the container logs in ZimaOS. After a new release is published,
pull/update the app in ZimaOS to fetch the latest image.

The compose file:

```yaml
name: onyx
services:
  onyx:
    image: ghcr.io/rik-rut/onyx:latest
    container_name: onyx
    restart: unless-stopped
    ports:
      - "3698:3698"
      - "9091:9091"
      - "51413:51413"
      - "51413:51413/udp"
    environment:
      - PUID=1000
      - PGID=1000
      - TZ=UTC
    volumes:
      - /DATA/AppData/onyx/config:/config
      - /DATA/AppData/onyx/downloads/movies:/downloads/movies
      - /DATA/AppData/onyx/downloads/tv-shows:/downloads/tv-shows
x-casaos:
  id: com.onyx.media
  main: onyx
  index: /
  port_map: "3698"
  scheme: http
  icon: https://raw.githubusercontent.com/Rik-rut/Onyx/master/assets/onyx.svg
  title:
    en_US: Onyx Media Discovery & Downloader
  tagline:
    en_US: Automated Movie & TV Torrent Downloader & Library Manager
  description:
    en_US: Onyx autonomously discovers, downloads, and organises movies and TV shows with zero API keys.
  author: Rikrut
  developer: Rikrut
  category: Media
  architectures:
    - amd64
    - arm64
  version: "0.1.4"
```

## Troubleshooting

- **Forgot account / locked out** — click **Forgot account?** on the login
  page and check the Onyx console or ZimaOS container logs for the
  `[ACCOUNT RECOVERY]` block; sign in with those single-use credentials to
  create a new account.

- **Dashboard won't open / port busy** — something else is already using port
  3698; find it with `netstat -ano | grep :3698` and stop it, or change the
  port.
- **No results for a search** — the indexers are public and may be slow or
  temporarily unreachable; try again, and check that Torrentio (if used) is
  running.
- **Downloads never start** — the web UI starts Transmission automatically, so if nothing downloads, make sure Transmission is installed and the daemon is reachable on `127.0.0.1:9091` (or the port in your config).
- **Old anime episodes missing** — Nyaa only returns its ~30 most recent
  uploads, so very old episodes can legitimately not appear.

## Developers

```sh
uv sync
uv run pytest
uv run ruff check .
uv run mypy arr
```

Frontend (the web dashboard) lives in `frontend/`:

```sh
cd frontend && npm install && npm run build
```

The compiled SPA is written to `src/arr/web/static/dist/` (gitignored).

## License

MIT — see [LICENSE](LICENSE).
