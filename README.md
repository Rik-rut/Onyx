# Onyx

Onyx is a free app that runs on your home server and takes care of
everything between "I want to watch this" and "it's on my media server".
It finds movies, TV shows, anime and music, downloads them, and files them
away neatly — with English subtitles, tidy folders Plex/Jellyfin/Emby
understand, and **no accounts, API keys or subscriptions** anywhere.

## What you can do with it

- **Find something to watch or listen to** — browse what's popular in
  movies, TV and anime, or search for any title.
- **Let Onyx do the downloading** — pick a release and Onyx grabs it for
  you, ranking results by quality and speed so the best choice is easy.
- **Get a tidy library** — finished files land in clean, correctly named
  folders with subtitles added automatically.
- **Never miss an episode** — Onyx can watch your favourite shows and
  download new episodes as they air.
- **Download music and playlists** — browse trending songs, or paste a
  playlist link and Onyx keeps it up to date automatically.
- **Delete safely** — removed files go to a recoverable trash folder
  first, never straight to the bin.

## Install it on your server (recommended)

Onyx runs as one app on any Docker server. On ZimaOS it's a two-minute
import:

1. Save the compose file below as `onyx.yml` (a copy lives in the repo as
   [docker-compose.yml](docker-compose.yml)).
2. In ZimaOS: **Settings → App Store → Import from compose file** and pick
   the file. On any other Docker machine, `docker compose up -d` works too.
3. Open **http://your-server-ip:3698**, sign in with the default username
   `admin` and password `1234`, and choose your own straight away.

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
      - /DATA/AppData/onyx/downloads/music:/downloads/music
x-casaos:
  id: com.onyx.media
  main: onyx
  index: /
  port_map: "3698"
  scheme: http
  icon: https://raw.githubusercontent.com/Rik-rut/Onyx/master/assets/onyx.png
  title:
    en_US: Onyx Media Discovery & Downloader
  tagline:
    en_US: Automated Movie, TV & Music Downloader & Library Manager
  description:
    en_US: Onyx autonomously discovers, downloads, and organises movies, TV shows and music with zero API keys.
  author: Rikrut
  developer: Rikrut
  category: Media
  architectures:
    - amd64
    - arm64
  version: "0.1.4"
```

Point your media server (Plex, Jellyfin, Emby) at the `movies`, `tv-shows`
and `music` folders, and you're done — Onyx keeps everything organised from
there.

> **Existing installs:** new containers automatically keep scraper caches
> (IMDb chart cache + solved IMDb WAF token) in `/config/cache` so they survive
> container recreates. If you installed before this setting existed, add one
> line to `/DATA/AppData/onyx/config/config.toml` to opt in:
> `cache_dir = "/config/cache"` (defaults to `.cache/arr` otherwise).

## Or run it on your own computer

Requirements:

- [uv](https://docs.astral.sh/uv/) — the app's one-time installer and runner
- [Transmission](https://transmission-torrent.com/) — the download engine;
  install it and make sure `transmission-daemon` is on your PATH
- [`yt-dlp`](https://github.com/yt-dlp/yt-dlp#installation) — only needed
  for **music**; movies and TV work without it. If it lives somewhere
  unusual, set `yt_dlp_binary` in `config.toml` to point at it
- Optional: ffmpeg, only for converting `.ass`/`.sub` subtitles and the
  320 kbps music format

Then:

```bat
:: Windows
run.bat web
```

```sh
# Linux/macOS
./run.sh web
```

The dashboard opens in your browser at **http://localhost:3698**. Sign in
with the default `admin` / `1234`; the app makes you choose a new password
before you can use it. Forgot it later? Click **Forgot account?** on the
login screen and check the app's logs for one-time credentials.

## First steps in the app

1. **Discover** — browse trending movies, TV and anime, or press `Ctrl+K`
   to search for a specific title.
2. **Pick a release** — or click **Download All** on a series to grab every
   missing season or episode at once.
3. **Watch the Queue** — Onyx shows download progress and lets you pause
   or cancel.
4. **Find it in the Library** — finished items appear there, named and
   foldered for your media server.
5. **Music** — browse trending songs and playlists, or paste a Spotify
   playlist link into **Playlists** and Onyx keeps it in sync.

## Where your files end up

```
downloads/
  movies/     →  One folder per film, with subtitles
  tv-shows/   →  One folder per show, episodes in season folders
  music/      →  Playlists and albums, ready for your music server
```

Point Plex, Jellyfin or Emby at these folders and they just work. If you
delete something by mistake, Onyx moves it to a trash folder first and
keeps it there for a couple of weeks.

## Stuck?

- **The page won't open** — something else is probably using port 3698;
  close it or change the port.
- **A search finds nothing** — the sources are public and sometimes slow;
  try again in a bit.
- **Downloads never start** — make sure Transmission is installed and
  running (the Docker image includes it automatically).
- **Music shows an error** — music needs the `yt-dlp` tool; install it, or
  set `yt_dlp_binary` in `config.toml`. Movies and TV are unaffected.

## More detail

- The full music guide — playlist syncing, lyrics, `.m3u` files, the HTTP
  API and every setting: [MUSIC.md](MUSIC.md)
- Building or modifying Onyx? See [AGENTS.md](AGENTS.md) for the test,
  lint and frontend-build commands.

## License

MIT — see [LICENSE](LICENSE).
