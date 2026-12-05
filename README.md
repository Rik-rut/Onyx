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
  download engine — Onyx never stores your data itself). Music skips the
  daemon entirely and is fetched with `yt-dlp`.
- **Imports & manages your NAS library fast** with non-blocking startup sync, an
  in-memory library snapshot cache, free disk-space telemetry, Sonarr/Radarr
  naming, and manual **Fix Match** for existing disk folders.
- **Finds music** — trending tracks and curated playlists, plus search for a
  song, album or playlist by name — with no API key of any kind.
- **Adds English subtitles** next to each movie/episode by default.
- **Monitors** TV shows and anime series you care about and downloads new
  episodes as they air (optional), and keeps a watched playlist in sync the
  same way.
- **Seeds** downloads for a configurable time/ratio before removing them,
  or keeps them until you tell it to stop.

## Quick start (web dashboard — recommended)

Requirements:

- [uv](https://docs.astral.sh/uv/) — the Python/tool manager (one install,
  no other Python setup)
- Transmission (the download daemon) — install from
  [transmission-torrent.com](https://transmission-torrent.com/) and make sure
  `transmission-daemon` is available on your PATH
- **`yt-dlp`** — required for the Music section (tracks are fetched with it,
  never with Transmission). Install it so `yt-dlp` is on PATH
  (`uv tool install yt-dlp`, `pip install yt-dlp`, or the release binary from
  <https://github.com/yt-dlp/yt-dlp#installation>), or point `yt_dlp_binary`
  in `config.toml` at the executable. Movies and TV work without it; music
  reports an actionable error instead of failing silently.
- Optional: ffmpeg, for converting `.ass`/`.sub` subtitles to `.srt`. Music
  needs it only if you choose `music_format = "320"` (MP3); the default
  `best` format keeps the source's native audio and needs no ffmpeg.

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
5. **Music** — browse trending tracks and curated playlists, or paste a
   playlist link into **Playlists** to keep it in sync automatically.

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
- **Music** (separate path) — trending, curated playlists and search metadata
  come from Deezer and Spotify's public embed page; the audio is a duration
  -matched YouTube Music stream fetched with `yt-dlp`, filed under
  `downloads/music/` and exported as one relative-path `.m3u` per collection —
  watched or downloaded once. The wanted track's own metadata and artwork are
  written into the file with `mutagen` (an ffmpeg stream-copy remux is used
  when the source container cannot be tagged directly), and a matching keyless
  LRCLIB `.lrc` is written beside it on a best-effort basis. No daemon, no
  queue entry, and a stopped Transmission does not affect it.

## Library layout

```
downloads/
  movies/<Title> (<Year>)/<Title> (<Year>).<ext>
                                     <Title> (<Year>).en.srt
  tv-shows/<Show> (<Year>)/Season NN/<Show> - S01E01 - <Episode Title>.<ext>
                                                       <...>.en.srt
  music/<Playlist Name>/<Artist> - <Title>.<ext>
  music/<Playlist Name>/<Artist> - <Title>.lrc
  music/<Playlist Name>/<Playlist Name>.m3u
  music/<Artist>/<Album>/NN - <Title>.<ext>
```

Files in `.incomplete/` subfolders are never treated as library. Anime series are
imported directly into `tv-shows/` and anime films into `movies/` (no separate
`anime/` folder is created). If two files with the same name exist, identical
ones are skipped and different ones get a `.1` / `.2` suffix. A folder that holds only audio files counts as populated, so an album folder is never pruned as an empty directory.

## Music

Music is a separate acquisition path: no Transmission, no API keys, no
accounts. It works on a default install out of the box.

- **Discovery** — a trending rail, a curated/top-playlists rail, and search
  for a song, album or playlist by name. Deezer's public chart and track-search
  endpoints supply the metadata (`api.deezer.com` needs no credentials).
- **Playlist identity** — a pasted Spotify playlist/album/artist link is read
  from Spotify's public *embed* page (`open.spotify.com/embed/playlist/<id>`),
  which returns the name, cover and track URIs without a token. The official
  `api.spotify.com/v1` endpoints answer HTTP 401 without a client-credentials
  token, so they are not used; a link that only a signed-in listener can read
  (a personal mix such as Discover Weekly or a Daily Mix) is refused with an
  explanation rather than downloading someone else's track list. A pasted
  link works on every search surface — the music search box, the global
  search page, and the Ctrl+K palette, which submits to the same search —
  and each one names the list it opened, so the answer cannot be mistaken
  for a strange text match.
- **Audio** — YouTube Music supplies the bytes, chosen by duration: the
  candidate closest to the catalogue length wins, and one further out than
  `music_duration_tolerance_seconds` is rejected so a track is recorded as
  failed instead of filed as the wrong recording. Deezer and Spotify never
  have to supply audio.
- **Identity and tags** — the tracked artist, album, title and track number
  come from the selected source row, never from the YouTube candidate. They
  are written into the imported file with `mutagen` together with that track's
  own album art (no playlist-art substitute). If the downloaded container
  cannot be tagged directly, ffmpeg remuxes it to a compatible container with
  **stream copy — no re-encoding and no quality loss** — or the track fails
  with an actionable reason rather than importing untagged audio.
- **Lyrics** — a matching `.lrc` is fetched from LRCLIB (no key, no account)
  on a best-effort basis and written beside the audio, preferring synced lines
  over plain ones. A missing match or a rate limit only skips the sidecar; the
  audio download and the rest of the batch still succeed. When a tracked file
  is retired, its companion `.lrc` moves to trash with it.
- **Filing** — a collection (watched, or downloaded once without a watch)
  files its tracks flat in a folder named after the playlist,
  `music/<Playlist Name>/<Artist> - <Title>.<ext>`, with the playlist's
  `<Playlist Name>.m3u` inside that same folder. The artist goes in the
  filename because a playlist mixes albums; the source position lives in the
  export order, not in the name. A single track with no playlist of its own
  keeps the `music/<Artist>/<Album>/NN - <Title>.<ext>` tree, with the
  zero-padded track number so an album sorts correctly. All names are
  Windows-safe, and an existing file is never overwritten.
- **Visibility** — a finished track is listed where it was started and where
  it lives: the Library view shows it behind a `Music` filter, the Queue view
  keeps it in its own labelled group fed by the watch, and a saved
  `/library?kind=music` bookmark opens that collection. Nothing about it
  pretends to be a torrent.
- **Preview** — a row can be heard before it is bought: 30 seconds of the
  same duration-matched candidate the download would have used, from a clip
  cache that is never imported and never counted as owned.
- **Failure isolation** — one unavailable track does not abort a playlist
  sweep; the rest keep downloading and the failed track keeps its reason and
  stays eligible for a later attempt. A whole source being unreachable only
  darkens its own rail, with an inline Retry.

### Where downloaded music shows up

A finished track has two homes, and neither is a folder a person has to open:

- **Library view** — `/library` lists tracks behind a `Music` filter, and a
  saved `/library?kind=music` bookmark opens the same view already filtered.
  Rows are read from the watch's own account of its
  list rather than by re-walking the music folder, so the view agrees with
  the watch: artist, album, the position the track holds in the list it came
  from, and the watch that produced it. A track that has not finished, and a
  preview clip, are never listed as owned.
- **Queue view** — `/queue` keeps music in its own labelled group, fed from
  watch and track state rather than from the daemon. It shows the work still
  being fetched and the most recent settled rows, each with its state and,
  once acquired, its destination under the music root. The group needs no
  daemon: with Transmission stopped it is still there, and the torrent list
  above it is unchanged by its presence.
- **Artwork** — a row carries cover art when its source has any. A Spotify
  track's album cover is read from the track's own embed page, so a playlist
  spanning many albums shows each album's art rather than the playlist's; a
  track whose source supplies no art at all inherits the art of the album or
  playlist it came from. Only a row with no art at any level falls back to
  initials, so a grid is never a field of broken images.

A track has no infohash, so the Queue's pause, resume, priority and
confirmed-removal controls are offered on torrent rows only, and a music
row links to the watch that fetched it instead of acting on its own.

### Browsing the Music Library

The `Music` filter is folder-first: it mirrors the directories under
`downloads/music/` instead of showing one flat grid of tiles. Opening the
filter shows a grid of folder groups — playlists, albums and artists — each
with a cover, a name and a song count. Opening a group shows its songs and
any nested folders, with a breadcrumb trail back to the root. Audio filed
directly in the music root has no group, so it appears as its own row.
The current folder lives in the address (`/library?kind=music&folder=<path>`),
so reloading, deep links and Back/Forward keep the same place; the Library's
search box filters the current folders and rows through the same address.

An opened collection is a **list**, not a tile grid: a header with the
collection's cover, name, kind and track count, followed by one row per song
in playlist order. Columns are **#** (source position), **Title** (with the
artist), **Album**, **Added**, **Time** (duration) and actions. "Added" is the
date Onyx recorded the track for a collection membership; a loose file with
no membership uses the file's own modification time, and a row with neither
shows `—`. Each row keeps its **Hear it** preview and download action, now
alongside a confirmed delete.

Cover art is resolved locally and never needs a remote request at display
time: a song's own embedded picture is served by
`GET /api/library/music/cover?path=<relative>`, then a stored source URL is
used, and only a row with neither falls back to initials. A folder shows its
first member's embedded picture before its stored collection cover, then
initials. Other songs' artwork is never borrowed to fill a blank card.

### Hearing a track before downloading it

A track row offers a player beside its download button:

- The clip is the first **30 seconds** of the same duration-matched candidate
  the download would have used, so what a person hears is the recording they
  would get rather than another site's version of the song.
- It is cached under `download_root/.preview/music`, beside the staging and
  trash folders, and served by one route that accepts range requests so the
  player can scrub. It is never staged, never imported, never written to the
  database, and never counted as something Onyx owns.
- When a preview cannot be made — the source refused the request, no candidate
  is within the duration tolerance, or the binary is missing — the row says
  why inline and keeps its download button. A refusal costs that row alone.
- Nothing new is required: the clip comes from `yt-dlp`, the binary every
  music download already needs. No key, no account, no token.

The curated playlist cards read the same thing sideways: their `Preview`
action lists the playlist's tracks with their artwork, artist and duration,
because a track count told nobody which version of a song they were about
to get.

### Playlist watches

Paste a playlist URL to download it once, or choose a check interval and Onyx
keeps it in sync:

- **One-shot (manual) downloads** keep the same membership and export as a
  watch, but are stored as `manual_only=1`, disabled and unchecked: they are
  never scheduled, never pruned, and never appear in the watch list or music
  queue work. They still write `<Playlist Name>.m3u`, retry failed tracks on
  a repeat download, and reuse files they already accounted for. Choosing
  **Monitor** later promotes that same collection to a real watch (keeping
  every track) and starts a sweep immediately; downloading a playlist that
  is already watched never changes its interval or switch.
- Adding a watch starts its first check immediately, downloading every track
  the playlist lists at **backfill** pacing (slower, so a long first download
  does not exhaust the audio source's tolerance for request rate). Later
  sweeps that find a couple of new tracks use the faster steady-state pacing.
- A sweep only downloads tracks that are **new to the watch**; a sweep that
  finds nothing new fetches no audio and just moves `last_checked_at` forward.
- **Already downloaded** is decided from Onyx's own records, not from a folder
  scan, so moving a downloaded file by hand does not re-download it.
- The **enable switch** freezes the watch completely: while disabled, Onyx
  neither checks it, downloads from it, prunes it, nor rewrites its playlist
  file. Re-enabling re-syncs it to the playlist's current contents and keeps
  the interval you chose.
- **Pruning mirrors the playlist**: when a track leaves an *enabled* watch,
  it disappears from that watch's list and its audio is **moved** to
  `downloads/.trash/music/` (never deleted outright), together with its
  `.lrc` sidecar so no orphaned lyrics remain in the scanned library.
  Pruning only ever runs for watches — a playlist you downloaded once,
  without a watch, is never pruned — and only for files Onyx downloaded
  itself, so a song you already owned stays put. A file still listed by a
  **manual collection** or another **enabled** watch is kept for them; a
  merely disabled watch does not reserve a file. Tracks listed by more than
  one collection share a single file, and one collection dropping it leaves
  the others' exports resolving.
- Pruning needs a **complete** read of the playlist. If the track list could
  not be read to the end, Onyx still downloads what it saw but removes
  nothing, because "absent from the playlist" is only meaningful against a
  full list.
- Trash retention runs on its own schedule and does not care whether any
  watch is enabled.

### The media-server contract (`.m3u`)

Onyx writes files and lets your music server's own scanner do the rest — no
server API, no credentials, and the server does not have to be running.

- One `<Playlist Name>.m3u` per collection — watched or manually downloaded
  once — written **inside the folder the playlist's tracks are filed in**
  (`downloads/music/<Playlist Name>/<Playlist Name>.m3u`), under the
  **music root** (`downloads/music/`), which is the folder you point the
  music server at. Movie and TV folders sit outside that root, so they are
  never indexed as music.
- Entries are `#EXTM3U` / `#EXTINF:<seconds>,<Artist> - <Title>` followed by
  the audio path, **in the source playlist's own order** regardless of the
  order downloads happened to finish in, and always relative to the `.m3u`
  file — so the same library mounted at a different root on another machine
  or container still resolves every entry.
- The file is rewritten **with** each file change: after every completed
  track, once more at the end of a sweep against what is actually on disk
  (so a partially downloaded playlist yields a valid file listing only present
  files), and in the same operation as a prune. A disabled watch's file is
  left untouched. Rewriting refreshes the mtime, which is what makes a lagging
  scanner re-import the playlist.
- UTF-8 without a BOM, LF line endings; `.m3u8` is accepted on read.
- Onyx owns the file: playlists imported into the media server are read-only
  there, so edits made in the media server's own UI are overwritten by the
  next rewrite. This is surfaced in the watch's own view.

### Deleting music from the Library

Every delete is confirmed in the UI first, and both surfaces — one song row
and a whole collection — share the same server-side rules:

- **Collected songs must name their collection.** A song listed by a watch or
  a one-shot collection is deleted with its `watch_id` (optionally a
  `match_key` to pick a row inside that collection); a path-only request is
  refused because it cannot say which membership to drop. A loose file in the
  music root has no membership and may be deleted with its path alone.
- **Shared files are kept.** Before anything moves, Onyx checks every
  collection that lists the path, including **manual collections and disabled
  real watches**. If any other collection still wants it, the audio stays on
  disk and that collection's exported `.m3u` keeps resolving. The same check
  applies to a whole-collection delete. Only folders the Library identifies
  as collections offer that action; a plain directory containing watched
  songs does not.
- **Deletions stick.** The membership being deleted gets a durable tombstone
  rather than being simply erased: the next playlist sweep still sees the row
  and skips that source track, so a song deleted from a monitored playlist is
  not fetched again. A deleted membership also disappears from the Library,
  and affected `.m3u` exports are rewritten.
- **Your own files stay put.** A file Onyx did not download (`downloaded=0`)
  leaves the collection's list but is never moved from disk.
- **Removals are recoverable.** Audio Onyx downloaded is **moved** — not
  deleted — into `downloads/.trash/music/`, together with its `.lrc` sidecar,
  under the same `music_trash_days` retention window used by pruning. Deleting
  a whole collection also moves its exported `<Playlist Name>.m3u` to trash,
  stops monitoring and forgets the watch. That is deliberately different from
  the existing **unmonitor** action, which keeps both the files and the
  collection record. A folder stays in place if it still holds files.
- **The answer says what happened.** Each call returns `deleted`, `trashed`,
  `kept_shared`, `left_on_disk` and a human-readable `reason`, so the UI can
  report a shared or adopted file accurately.

Deleting changes no settings and needs no credentials: no Navidrome account,
no Transmission daemon and no new configuration key are involved.

### Music HTTP API

Every music endpoint is session-gated like the rest of `/api`, and none of them
asks for a key, account or token. Charts are read from Deezer's public API,
audio comes from the `yt-dlp` binary, and lyrics from LRCLIB — all keyless.
Genre `0` (**All**) is Deezer's **global** chart only: there is no regional
chart selector, and Spotify and YouTube Music expose no keyless equivalent
global genre chart, so a tab is a single-source Deezer view rather than a mix
of unrelated rankings. `GET /api/music/trending` and
`GET /api/music/playlists` remain compatibility wrappers with their original
`{"tracks", "errors"}` and `{"playlists", "errors"}` payloads while clients
move to the chart endpoint.

**Charts** — one genre read supplies all three tabs; `items` is the active
bucket, so a client never guesses which array to render:

```
GET /api/music/charts?kind=songs&genre=0&limit=30
```

```json
{
  "kind": "songs",
  "genre": "0",
  "items": [
    {
      "source": "deezer",
      "source_id": "3135556",
      "artist": "Daft Punk",
      "title": "Harder Better Faster Stronger",
      "album": "Discovery",
      "album_id": "302127",
      "track_number": 6,
      "duration_ms": 224000,
      "cover": "https://cdn-images.deezer.com/images/cover/abc/500x500.jpg",
      "url": "https://www.deezer.com/track/3135556",
      "order": 1
    }
  ],
  "tracks": [],
  "albums": [],
  "playlists": [],
  "genres": [{"id": "0", "name": "All"}, {"id": "132", "name": "Pop"}],
  "errors": {}
}
```

`kind` is `songs`, `playlists` or `albums`; `genre` is a Deezer genre id string;
`limit` is 1–100 (default 30). A successful chart fills all three buckets and
`items` equals the bucket for `kind`. A failed chart still returns the genre
list and an `errors` entry such as `{"deezer": "unreachable"}`; only when
nothing at all comes back does the request fail with HTTP 500.

**Manual downloads** — a pasted collection is downloaded as a non-monitored
collection with the same membership, sharing and `.m3u` export as a watch:

```
POST /api/music/playlist/download
{"url": "https://open.spotify.com/playlist/XYZ"}
```

```json
{
  "status": "done",
  "playlist": {
    "name": "Today's Top Hits",
    "cover": "https://c/1.jpg",
    "url": "https://open.spotify.com/playlist/XYZ"
  },
  "downloaded": 2,
  "failed": 0,
  "results": [
    {"title": "Track 1", "status": "downloaded", "path": "music/Todays Top Hits/Artist One - Track 1.mp3"},
    {"title": "Track 2", "status": "downloaded", "path": "music/Todays Top Hits/Artist One - Track 2.mp3"}
  ],
  "watch_id": 1
}
```

`watch_id` is present when a collection row was created or reused. The row is
`manual_only=1`, disabled and unchecked: it is never scheduled, never pruned
and never appears in the watch list. A repeat download reuses the same row and
its files; a partially failed batch still returns every track with its reason.
Downloading a collection that is already watched does not change its interval
or switch. Individual rows follow the same ownership rule:

```
POST /api/music/track
{"artist": "Artist One", "title": "Track 1", "album": "", "album_id": "", "cover": "", "source": "spotify", "source_id": "TRK1", "duration_ms": 180000}
```

Missing album, album id and cover are filled from that row's own source before
the fetch; a `cover` and `album_id` supplied by the client are passed through
unchanged. The duration-matched YouTube stream supplies only bytes — it never
replaces the wanted artist, album or artwork.

**Repairing existing music** — repair is explicit and changes nothing until a
person confirms it; there is no startup invocation:

```
POST /api/music/repair
{"confirm": true}
```

```json
{
  "repaired": 1,
  "skipped": 1,
  "failed": 1,
  "results": [
    {"title": "Track 1", "status": "repaired", "reason": ""},
    {"title": "Track 2", "status": "skipped", "reason": "adopted file: Onyx did not download it"},
    {"title": "Track 3", "status": "failed", "reason": "collision: Artist One - Track 3.mp3 already exists; the original was left alone"}
  ]
}
```

A missing or false `confirm` is refused with HTTP 400. Repair re-reads each
manual or monitored collection, enriches only the tracks that still match, and
processes only files Onyx downloaded (`downloaded=1`). Pre-existing files you
supplied are skipped, and a **disabled real watch** is frozen — its files are
skipped even when another collection shares them; manual-only collections are
eligible. Each file is tagged in a working sibling and atomically replaced only
after tagging succeeds, then renamed inside its **current** playlist folder to
`<Artist> - <Title>.<ext>`; a shared file is repaired once and every row that
points at it is updated, with affected manual and enabled-watch `.m3u` files
rewritten. An existing `.lrc` moves with the audio and a missing one is fetched
best-effort. Reruns are idempotent.

Rollback is deliberately per file, not library-wide: a collision or tagging
failure leaves that file's old bytes at its old path and reports the reason,
but repairs that already succeeded are not undone, and reverting application
code later does not rename files back.

**Library tree, covers and deletion** — the Music filter reads its folders
from the tree endpoint; the empty `folder` is the music root:

```
GET /api/library/music?folder=<Playlist Name>
```

```json
{
  "folder": "Playlist Name",
  "breadcrumb": [{"name": "Music", "path": ""}, {"name": "Playlist Name", "path": "Playlist Name"}],
  "folders": [],
  "songs": [
    {
      "title": "Track 1",
      "artist": "Artist One",
      "album": "",
      "path": "Playlist Name/Artist One - Track 1.mp3",
      "cover": "/api/library/music/cover?path=Playlist%20Name%2FArtist%20One%20-%20Track%201.mp3",
      "duration_ms": 180000,
      "added_at": 1764585600,
      "watch_id": 1,
      "media_type": "music"
    }
  ]
}
```

`folders` carries a `name`, `path`, `cover`, `song_count`, `kind` and owning
`watch_id` (`0` for a plain directory); `songs` carries the row fields above.
An unknown or non-directory `folder` answers HTTP 404. The cover endpoint
reads a picture embedded in a file **under the music root only** — `path` is
validated so nothing outside that root can be read — and answers HTTP 404 when
the file or its embedded picture is absent. Deletion always requires
`confirm: true` (otherwise HTTP 422):

```
POST /api/library/music/song/delete
{"path": "Playlist Name/Artist One - Track 1.mp3", "watch_id": 1, "confirm": true}

POST /api/library/music/collection/delete
{"watch_id": 1, "confirm": true}
```

Both return the shared `{deleted, trashed, kept_shared, left_on_disk, reason}`
shape described above; `match_key` may be sent with a song to narrow the row
within a collection.

### Music settings

Every default is on and needs no credentials. `cookies_file` is a path, not a
secret, so the zero-config guarantee still holds (`SECRET_KEYS` is unchanged).

| Setting | Default | What it does |
| --- | --- | --- |
| `music_enabled` | `true` | Turns the whole section on or off |
| `music_format` | `best` | Source's best audio, kept native (no ffmpeg). `320` means MP3 and needs ffmpeg; no lossless option, because the sources have none |
| `music_write_m3u` | `true` | Writes the `<Playlist Name>.m3u` export |
| `music_trash_days` | `14` | Days a pruned file stays recoverable in `.trash/music/` before being purged |
| `music_watch_interval_minutes` | `60` | Default interval between checks of a playlist watch |
| `music_delay_seconds` | `2.0` | Steady-state spacing between track fetches |
| `music_backfill_delay_seconds` | `6.0` | First-sweep (backfill) spacing — slower on purpose |
| `music_backfill_concurrency` | `2` | Tracks fetched in parallel during a backfill |
| `music_duration_tolerance_seconds` | `3` | How far an audio candidate may be from the catalogue length |
| `cookies_file` | `""` | Optional YouTube cookie file to recover a signed-in session |
| `yt_dlp_binary` | `""` | Optional explicit path to the yt-dlp executable |

Out of scope: lossless audio, an in-Onyx player (your music server plays it),
artist watches, personal Spotify mixes, and **automatic migration of existing
music**. New downloads use the artist-title layout, tags and lyrics immediately;
older files are only renamed, retagged or given lyrics by the explicit,
user-confirmed **repair** action, which touches files Onyx owns (never a
pre-existing file you supplied) and reports each track's outcome.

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
- **Music says "yt-dlp not found"** — install `yt-dlp` so it is on PATH, or set
  `yt_dlp_binary` in `config.toml`. Movies and TV are unaffected.
- **Music tracks fail with a bot-block** ("Sign in to confirm you're not a
  bot") — YouTube is rate-limiting you. Backfill pacing and the configured
  delay reduce the odds; set `cookies_file` to an exported cookie file to
  recover a signed-in session. Only the affected track fails, the rest of the
  batch continues, and the track is retried on the next sweep.
- **`music_format = "320"` fails** — MP3 needs ffmpeg. Either install ffmpeg
  or go back to `music_format = "best"`, which keeps the source's native audio
  and needs no ffmpeg at all.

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
