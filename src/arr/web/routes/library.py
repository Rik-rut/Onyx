from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel

from arr.db import DB
from arr.importer.layout import AUDIO_EXTS, audio_files, playlist_stem
from arr.log import get_logger
from arr.metadata.matching import pick_match
from arr.metadata.posters import PosterResolver
from arr.metadata.tvmaze import TvmazeClient
from arr.music.deletion import DeletionService
from arr.music.tagging import read_embedded_artwork
from arr.music.watches import DONE_STATES
from arr.pipeline import (
    _DISK_HASH_PREFIX,
    _db,
    _delete_media_path,
    _find_monitored,
    _library_root,
    _parse_title_year,
    _rpc,
    remove_download_and_files,
)
from arr.web.library_cache import get_library_cache

logger = get_logger("library")
router = APIRouter(prefix="/api", tags=["library"])

# `music` is a browsable library folder like movies and tv-shows; the Library
# view itself still lists only movies and shows (music items are out of scope
# for this change), so the request models keep Literal["movie", "tv"].
LIBRARY_FOLDERS = {"movie": "movies", "tv": "tv-shows", "music": "music"}


class LibraryItemRequest(BaseModel):
    kind: Literal["movie", "tv"]
    name: str
    confirm: bool = False


class LibraryMatchRequest(BaseModel):
    kind: Literal["movie", "tv"]
    name: str
    external_id: str
    title: str | None = None
    year: int | None = None
    poster: str | None = None


class MonitorSeriesRequest(BaseModel):
    tmdb_id: int
    title: str
    imdb_id: str | None = None
    status: str = "Returning Series"
    quality: str | None = None


class MusicDeleteRequest(BaseModel):
    """A confirmed music deletion, from a song row or a collection header."""

    path: str | None = None
    watch_id: int | None = None
    match_key: str | None = None
    confirm: bool = False


def _norm(path: Path) -> str:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return os.path.normcase(str(resolved))


def _inside(path: object, entry: Path) -> bool:
    """Is `path` the library entry itself, or something below it?"""
    target = _norm(entry)
    candidate = _norm(Path(str(path)))
    return candidate == target or candidate.startswith(target + os.sep)


def _entry_path(cfg: Any, kind: str, name: str) -> Path:
    """The library folder or file called `name`; any other path is refused."""
    if kind not in LIBRARY_FOLDERS or not name or name.startswith(".") or Path(name).name != name:
        raise HTTPException(status_code=404, detail="No such library entry.")
    entry = _library_root(cfg) / LIBRARY_FOLDERS[kind] / name
    if not entry.exists():
        raise HTTPException(status_code=404, detail="No such library entry.")
    return entry


def _title_and_year(entry: Path) -> tuple[str, int | None]:
    return _parse_title_year(entry.stem if entry.is_file() else entry.name)


def _records_for(db: DB, entry: Path) -> list[dict[str, Any]]:
    """Download records whose imported or raw files sit inside this library entry."""
    keys = ("destination_path", "content_path")
    return [
        rec
        for rec in db.list_downloads()
        if any(rec.get(key) and _inside(rec[key], entry) for key in keys)
    ]


def _infohashes_for(cfg: Any, entry: Path) -> list[str]:
    db = _db(cfg)
    try:
        hashes = {str(r["infohash"]).lower() for r in _records_for(db, entry) if r.get("infohash")}
        return sorted(hashes)
    finally:
        db.close()


def _poster_url(kind: str, name: str) -> str:
    return f"/api/library/poster?kind={kind}&name={quote(name, safe='')}"


async def _live_torrents(cfg: Any) -> dict[str, dict[str, Any]] | None:
    """Transmission's torrents keyed by infohash, or None when Transmission is unreachable."""
    try:
        rpc = await asyncio.to_thread(_rpc, cfg)
        torrents = await rpc.list_torrents()
    except Exception as e:
        logger.debug(f"Transmission unreachable while reading the library: {e}")
        return None
    return {str(t.get("hashString", "")).lower(): t for t in torrents if t.get("hashString")}


def _cover_url(cfg: Any, kind: str, entry: Path) -> str:
    title, year = _title_and_year(entry)
    resolver = PosterResolver(cfg)
    db = _db(cfg)
    try:
        manual = db.get_library_match(kind, entry.name)
        if manual:
            if manual.get("poster"):
                return str(manual["poster"])
            ext_id = str(manual.get("external_id") or "")
            m_title = str(manual.get("title") or title)
            m_year = manual.get("year") if manual.get("year") is not None else year
            if kind == "movie":
                return resolver.movie_poster(m_title, m_year, ext_id or None)
            tid = int(ext_id) if ext_id.isdigit() else None
            return resolver.show_poster(m_title, m_year, tid)
        if kind == "movie":
            imdb = next((r["imdb_id"] for r in _records_for(db, entry) if r.get("imdb_id")), None)
            return resolver.movie_poster(title, year, imdb)
        row = _find_monitored(db, title)
        return resolver.show_poster(title, year, int(row["tmdb_id"]) if row else None)
    finally:
        db.close()


def _untrack_for_delete(cfg: Any, entry: Path) -> bool:
    """Stop tracking a show whose files are being deleted, and forget its episode rows."""
    title, _ = _title_and_year(entry)
    db = _db(cfg)
    try:
        row = _find_monitored(db, title)
        if row is None:
            return False
        tmdb_id = int(row["tmdb_id"])
        for ep in db.episodes_for_series(tmdb_id):
            if ep.get("path") and _inside(ep["path"], entry):
                db.delete_episode(tmdb_id, int(ep["season"]), int(ep["episode"]))
        db.remove_monitored(int(row["id"]))
        return True
    finally:
        db.close()


def _untrack(cfg: Any, title: str) -> dict[str, Any]:
    db = _db(cfg)
    try:
        row = _find_monitored(db, title)
        if row is None:
            raise HTTPException(status_code=404, detail="This show is not tracked.")
        db.untrack_series(int(row["id"]))
        logger.info(f"Stopped tracking '{row['title']}' (id={row['id']})")
        return {"status": "untracked", "id": int(row["id"]), "title": row["title"]}
    finally:
        db.close()


def _track(cfg: Any, title: str, year: int | None) -> dict[str, Any]:
    client = TvmazeClient(cfg)
    try:
        candidates = client.search_tv_shows(title)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"TVMaze is not reachable: {e}") from e
    match = pick_match(candidates, title, year)
    if match is None:
        raise HTTPException(status_code=404, detail=f"No TVMaze match for '{title}'.")
    series = client.tv_details(int(match["id"]))
    db = _db(cfg)
    try:
        series_id = db.add_monitored(
            tmdb_id=series.tmdb_id,
            title=series.title,
            imdb_id=series.imdb_id,
            status=series.status,
            quality=None,
        )
    finally:
        db.close()
    logger.info(f"Tracking '{series.title}' (id={series_id}, tmdb={series.tmdb_id})")
    return {"status": "tracked", "id": series_id, "title": series.title}


def _track_identity(relative: str) -> tuple[str, str, int, str]:
    """``(artist, album, number, title)`` out of a music-root-relative path.

    The layout is the record for a track no watch accounts for.  One-shot
    downloads file as ``<Artist>/<Album>/NN - <Title>.<ext>`` (what
    ``track_dest`` files), so a one-shot still names its performer, its album
    and its position in the list it came from.  A watched playlist files its
    tracks flat as ``<Playlist Name>/NN - <Title>.<ext>``, where the top folder
    parses as the artist line and the album line stays empty — the playlist's
    name is the honest "album" for its tracks.  A file without the ``NN - ``
    prefix (a person's own file, or one the source could not number) carries no
    position rather than a guessed one, and deeper nesting is folded into the
    album line instead of losing the track.
    """
    parts = [part for part in str(relative).replace("\\", "/").split("/") if part]
    if not parts:
        return "", "", 0, ""
    stem = Path(parts.pop()).stem
    number = 0
    title = stem
    named_artist = ""
    match = re.match(r"^(\d{1,4})\s+-\s+(.+)$", stem)
    if match:
        number, title = int(match.group(1)), match.group(2)
    else:
        # A playlist files its tracks as `<Artist> - <Title>.<ext>`.  That name
        # is the honest identity; the folder above it is only the collection.
        # The numeric rule has to win first, or `01 - Title` would name "01"
        # as its performer.
        match = re.match(r"^(.+?)\s+-\s+(.+)$", stem)
        if match:
            named_artist, title = match.group(1), match.group(2)
    artist = named_artist or (parts[0] if parts else "")
    album = " / ".join(parts[1:]) if len(parts) > 1 else ""
    return artist, album, number, title


def _music_root(cfg: Any) -> Path:
    return Path(str(cfg.get("library_root", "downloads"))) / "music"


def _cover_endpoint(relative: str) -> str:
    """The local URL for a picture tagged into a downloaded audio file."""
    return "/api/library/music/cover?path=" + quote(str(relative).replace("\\", "/"), safe="")


def _resolve_music_path(music_root: Path, relative: str) -> Path | None:
    """Resolve a stored relative path, refusing anything outside the music root."""
    if not relative:
        return None
    target = (music_root / Path(str(relative))).resolve()
    return target if _inside(target, music_root) else None


def _added_at(recorded: object, payload: Path) -> float:
    """When a track was added: the recorded membership time, else file mtime.

    A watch track carries ``created_at`` in epoch seconds.  A loose file has no
    membership row at all, so its own modification time is the only honest
    answer; a missing file reports 0 rather than guessing.
    """
    try:
        value = float(recorded) if isinstance(recorded, (int, float, str)) else 0.0
    except (TypeError, ValueError):
        value = 0.0
    if value > 0:
        return value
    try:
        return payload.stat().st_mtime
    except OSError:
        return 0.0


def _row_cover(music_root: Path, relative: str, fallback: str) -> str:
    """Embedded picture first, then the recorded source URL, then nothing."""
    payload = _resolve_music_path(music_root, relative)
    if payload is not None:
        try:
            data, _mime = read_embedded_artwork(payload)
        except Exception:
            data = b""  # a broken file costs a cover, not the whole Library
        if data:
            return _cover_endpoint(relative)
    return str(fallback or "")


def _music_rows(cfg: Any) -> list[dict[str, Any]]:
    """Downloaded tracks, for the Library's Music filter.

    Two paths file music, and the view must not miss either one.  A playlist
    watch accounts for every track it filed in the watch tables — artist,
    album, the position in the list, and the watch that produced it — so those
    rows are read from the tables, which also keeps a preview fragment (never
    recorded) out of the list and lists a file the watch filed even before a
    media server sees it.  A manual one-shot collection has a watch row too
    (``manual_only=1``), so it takes the same path; a file with no membership
    row at all is read from the music folder itself, with identity parsed from
    the layout it was filed into.  A file a watch row already claims is not
    listed a second time.
    """
    rows: list[dict[str, Any]] = []
    try:
        with _db(cfg) as db:
            music_root = _music_root(cfg)
            # A one-shot playlist download is stored as manual_only=1: its
            # tracks have the same identity as a monitored watch's, so hiding
            # those rows would demote them to nameless folder-scan entries.
            for watch in db.list_music_watches(include_manual=True):
                cover = str(watch.get("cover") or "")
                for track in db.music_watch_tracks(int(watch["id"])):
                    state = str(track.get("state") or "")
                    relative = str(track.get("path") or "")
                    if state not in DONE_STATES or relative == "":
                        continue
                    payload = music_root / relative
                    try:
                        size_mb = round(payload.stat().st_size / 1_048_576, 1)
                    except OSError:
                        # Recorded but not on disk: listed anyway, because the
                        # watch says it filed it, with a size nobody should read.
                        size_mb = 0.0
                    position = track.get("track_number") or int(track.get("order_index") or 0) + 1
                    artist = str(track.get("artist") or "")
                    album = str(track.get("album") or "")
                    rows.append(
                        {
                            "name": f"{artist} - {album}".strip(" -"),
                            "title": str(track.get("title") or ""),
                            "artist": artist,
                            "album": album,
                            "track_number": position,
                            "year": None,
                            "path": relative,
                            "file_count": 1,
                            "size_mb": size_mb,
                            "primary_ext": payload.suffix.lstrip(".").lower(),
                            # A picture tagged into the file is what a person
                            # sees on a recent download, even when the URL the
                            # source supplied is gone; the recorded URL stands
                            # in only until there is one.
                            "cover": _row_cover(
                                music_root,
                                relative,
                                str(track.get("cover") or "") or cover,
                            ),
                            "watch_id": int(watch["id"]),
                            "watch_name": str(watch.get("name") or ""),
                            "source": str(watch.get("source") or ""),
                            "source_id": str(track.get("source_id") or ""),
                            "duration_ms": int(track.get("duration_ms") or 0),
                            "added_at": _added_at(track.get("created_at"), payload),
                            "media_type": "music",
                            # Music never touches the daemon, so it can never be
                            # seeding: the Library's Seeding filter excludes it
                            # on purpose rather than by accident.
                            "seeding": False,
                            "poster": "",
                        }
                    )
            # A one-shot download never created a watch, so the watch tables
            # remember nothing about it: the folder itself must speak.  Every
            # audio file under the music root that no watch row claims is a
            # library entry too, named by the layout Onyx filed it into.
            claimed = {str(row["path"]).replace("\\", "/").lower() for row in rows}
            for file in audio_files(music_root):
                try:
                    relative = file.relative_to(music_root).as_posix()
                except ValueError:
                    continue
                if relative.lower() in claimed:
                    continue  # a watch row already lists this file
                artist, album, number, title = _track_identity(relative)
                try:
                    size_mb = round(file.stat().st_size / 1_048_576, 1)
                except OSError:
                    size_mb = 0.0
                rows.append(
                    {
                        "name": f"{artist} - {album}".strip(" -"),
                        "title": title,
                        "artist": artist,
                        "album": album,
                        "track_number": number,
                        "year": None,
                        "path": relative,
                        "file_count": 1,
                        "size_mb": size_mb,
                        "primary_ext": file.suffix.lstrip(".").lower(),
                        # No watch means no recorded artwork, but the file can
                        # still carry a tagged picture; otherwise the card
                        # falls back to the initials it renders for any row
                        # without a cover.
                        "cover": _row_cover(music_root, relative, ""),
                        "watch_id": 0,
                        "watch_name": "",
                        "source": "",
                        "source_id": "",
                        "duration_ms": 0,
                        "added_at": _added_at(0, file),
                        "media_type": "music",
                        "seeding": False,
                        "poster": "",
                    }
                )
    except Exception as exc:  # a missing database costs the Music filter, not the view
        logger.warning(f"Library music rows unavailable: {exc}")
        return []
    return rows


def _music_watch_folders(cfg: Any) -> dict[str, dict[str, Any]]:
    """Collections keyed by the folder stem they file their tracks into."""
    db = _db(cfg)
    try:
        watches = db.list_music_watches(include_manual=True)
    finally:
        db.close()
    return {
        playlist_stem(str(w.get("name") or ""), str(w.get("kind") or "playlist")).casefold(): w
        for w in watches
    }


def _music_breadcrumb(relative: str) -> list[dict[str, str]]:
    crumbs = [{"name": "Music", "path": ""}]
    current = ""
    for part in [p for p in str(relative).replace("\\", "/").split("/") if p]:
        current = f"{current}/{part}" if current else part
        crumbs.append({"name": part, "path": current})
    return crumbs


def _folder_cover(rows: list[dict[str, Any]], watch: dict[str, Any] | None) -> str:
    """A group shows a member's embedded picture before its stored collection art."""
    local = next(
        (
            str(row.get("cover") or "")
            for row in rows
            if str(row.get("cover") or "").startswith("/api/library/music/cover?")
        ),
        "",
    )
    if local:
        return local
    if watch and watch.get("cover"):
        return str(watch["cover"])
    return next((str(row.get("cover") or "") for row in rows if row.get("cover")), "")


def _music_tree(
    rows: list[dict[str, Any]], relative: str, watches: dict[str, dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split the flat rows into this folder's songs and its immediate children."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    songs: list[dict[str, Any]] = []
    for row in rows:
        path = str(row.get("path") or "").replace("\\", "/")
        if relative:
            # Stored paths are normalized before comparison: Windows is
            # case-insensitive, so the query's case must not hide a folder.
            if not path.casefold().startswith(relative.casefold() + "/"):
                continue
            rest = path[len(relative) + 1 :]
        else:
            rest = path
        parent = rest.rpartition("/")[0]
        if not parent:
            songs.append(row)
            continue
        child = parent.split("/", 1)[0]
        child_path = f"{relative}/{child}" if relative else child
        grouped.setdefault(child_path, []).append(row)

    folders: list[dict[str, Any]] = []
    for path, members in grouped.items():
        watch = watches.get(path.casefold())
        folders.append(
            {
                "name": path.rsplit("/", 1)[-1],
                "path": path,
                "cover": _folder_cover(members, watch),
                "song_count": len(members),
                "kind": str(watch.get("kind") or "playlist") if watch else "folder",
                # The collection that owns this folder, never guessed from a
                # member song: another watch may file a song into it too.
                "watch_id": int(watch["id"]) if watch else 0,
            }
        )
    folders.sort(key=lambda folder: folder["name"].casefold())
    return folders, songs


@router.get("/library/music/cover")
async def music_library_cover(request: Request, path: str) -> Response:
    """Serve a picture tagged into an audio file under the music root only."""
    cfg = request.app.state.cfg
    music_root = _music_root(cfg)
    payload = _resolve_music_path(music_root, path)
    if payload is None or not payload.is_file():
        raise HTTPException(status_code=404, detail="No such music file.")
    data, mime = await asyncio.to_thread(read_embedded_artwork, payload)
    if not data:
        raise HTTPException(status_code=404, detail="No embedded cover art found.")
    return Response(content=data, media_type=mime or "image/jpeg")


# The same audio MIME map the preview clip route serves, minus video: a
# library stream is a file Onyx already owns, never a remote candidate.
_STREAM_MEDIA = {
    ".webm": "audio/webm",
    ".m4a": "audio/mp4",
    ".m4b": "audio/mp4",
    ".opus": "audio/ogg",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".mka": "audio/x-matroska",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
}


@router.get("/library/music/stream")
async def music_library_stream(request: Request, path: str) -> FileResponse:
    """Stream an owned audio file from the music root, with range support.

    Playing a downloaded track stays local: the browser gets a plain file
    response it can seek inside, so nothing contacts YouTube or runs yt-dlp
    for a file Onyx already owns.  Only real audio files under the music root
    are served - a traversal, a directory, or any non-audio file is a 404.
    """
    cfg = request.app.state.cfg
    music_root = _music_root(cfg)
    payload = _resolve_music_path(music_root, path)
    if payload is None or not payload.is_file():
        raise HTTPException(status_code=404, detail="No such music file.")
    suffix = payload.suffix.lower()
    if suffix not in AUDIO_EXTS:
        raise HTTPException(status_code=404, detail="Not a playable audio file.")
    return FileResponse(payload, media_type=_STREAM_MEDIA.get(suffix, "audio/mpeg"))


@router.get("/library/music")
async def music_library_tree(request: Request, folder: str = "") -> dict[str, Any]:
    """The Music Library at `folder`, mirroring the on-disk folder structure."""
    cfg = request.app.state.cfg
    music_root = _music_root(cfg)
    relative = str(folder or "").replace("\\", "/").strip("/")
    if relative:
        target = _resolve_music_path(music_root, relative)
        if target is None or not target.is_dir():
            raise HTTPException(status_code=404, detail="No such music folder.")
    rows = await asyncio.to_thread(_music_rows, cfg)
    watches = await asyncio.to_thread(_music_watch_folders, cfg)
    folders, songs = _music_tree(rows, relative, watches)
    return {
        "folder": relative,
        "breadcrumb": _music_breadcrumb(relative),
        "folders": folders,
        "songs": songs,
    }


@router.post("/library/music/song/delete")
async def delete_music_song(request: Request, body: MusicDeleteRequest) -> dict[str, Any]:
    """Remove one song from the Library, keeping shared and adopted files."""
    if not body.confirm:
        raise HTTPException(
            status_code=422,
            detail='Deleting music moves it to trash: resend with {"confirm": true}.',
        )
    if not body.path:
        raise HTTPException(status_code=422, detail="path is required.")
    cfg = request.app.state.cfg
    db = _db(cfg)
    try:
        service = DeletionService(cfg, db)
        result = service.delete_song(
            body.path,
            watch_id=body.watch_id,
            match_key=body.match_key,
            confirm=True,
        )
    finally:
        db.close()
    logger.info(f"Music song deletion ({body.path}): {result['reason']}")
    return result


@router.post("/library/music/collection/delete")
async def delete_music_collection(request: Request, body: MusicDeleteRequest) -> dict[str, Any]:
    """Delete a collection: stop monitoring, remove its files and its M3U."""
    if not body.confirm:
        raise HTTPException(
            status_code=422,
            detail='Deleting a collection moves its files to trash: resend with {"confirm": true}.',
        )
    if body.watch_id is None:
        raise HTTPException(status_code=422, detail="watch_id is required.")
    cfg = request.app.state.cfg
    db = _db(cfg)
    try:
        service = DeletionService(cfg, db)
        result = service.delete_collection(body.watch_id, confirm=True)
    finally:
        db.close()
    logger.info(f"Music collection deletion ({body.watch_id}): {result['reason']}")
    return result


@router.get("/library")
async def get_library(request: Request, rescan: bool = False) -> dict[str, Any]:
    cfg = request.app.state.cfg
    cache = getattr(request.app.state, "library_cache", None) or get_library_cache(cfg)

    try:
        live = await _live_torrents(cfg) or {}
        snapshot = cache.get_snapshot()

        if rescan or (not cache.synced and not cache.syncing):
            from arr.pipeline import cleanup_duplicate_folders, sync_disk_library

            cache.set_syncing(True)
            try:
                await asyncio.to_thread(cleanup_duplicate_folders, cfg)
                sync_stats = await asyncio.to_thread(sync_disk_library, cfg, skip_cleanup=True)
                refreshed = await asyncio.to_thread(
                    cache.refresh, cfg, live_torrents=live, sync_stats=sync_stats
                )
                cache.mark_synced()
            finally:
                cache.set_syncing(False)
            movies, shows = refreshed.movies, refreshed.shows
            sync_out = refreshed.sync_stats
            storage_out = refreshed.disk_space
        elif snapshot is None:
            refreshed = await asyncio.to_thread(cache.refresh, cfg, live_torrents=live)
            movies, shows = refreshed.movies, refreshed.shows
            sync_out = refreshed.sync_stats
            storage_out = refreshed.disk_space
        else:
            movies, shows = snapshot.with_live_torrents(live)
            sync_out = snapshot.sync_stats
            storage_out = snapshot.disk_space

        return {
            "movies": movies,
            "shows": shows,
            # Downloaded tracks ride along so the Library view can show them:
            # they come from the watch tables, not from a second folder walk.
            "music": _music_rows(cfg),
            "sync": sync_out,
            "syncing": cache.syncing,
            "storage": storage_out,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to scan library: {e}") from e


@router.get("/library/poster")
async def library_poster(
    request: Request, kind: Literal["movie", "tv"], name: str
) -> RedirectResponse:
    """Redirect to the cover art of a library entry; 404 when none can be found."""
    cfg = request.app.state.cfg
    entry = _entry_path(cfg, kind, name)
    url = await asyncio.to_thread(_cover_url, cfg, kind, entry)
    if not url:
        raise HTTPException(status_code=404, detail="No cover art found.")
    return RedirectResponse(url, status_code=302)


@router.post("/library/delete")
async def delete_library_item(request: Request, body: LibraryItemRequest) -> dict[str, Any]:
    """Delete a title's files, its Transmission torrent and its records (after confirmation)."""
    if not body.confirm:
        raise HTTPException(
            status_code=422,
            detail='Deleting a title removes its files: resend with {"confirm": true}.',
        )
    cfg = request.app.state.cfg
    entry = _entry_path(cfg, body.kind, body.name)
    infohashes = await asyncio.to_thread(_infohashes_for, cfg, entry)
    real_torrents = [h for h in infohashes if not h.startswith(_DISK_HASH_PREFIX)]
    if real_torrents and await _live_torrents(cfg) is None:
        raise HTTPException(
            status_code=503,
            detail="Transmission is not reachable, so nothing was deleted. Try again shortly.",
        )

    torrents_removed = 0
    files_removed = 0
    for infohash in infohashes:
        result = await remove_download_and_files(infohash, cfg, delete_files=True)
        torrents_removed += int(bool(result.get("torrent_removed")))
        files_removed += len(result.get("deleted_paths") or [])

    if await asyncio.to_thread(_delete_media_path, entry, cfg):
        files_removed += 1
    untracked = False
    if body.kind == "tv":
        untracked = await asyncio.to_thread(_untrack_for_delete, cfg, entry)
    db = _db(cfg)
    try:
        db.delete_library_match(body.kind, body.name)
    finally:
        db.close()
    cache = getattr(request.app.state, "library_cache", None) or get_library_cache(cfg)
    await asyncio.to_thread(cache.refresh, cfg)
    logger.info(
        f"Deleted library entry '{body.name}' "
        f"({torrents_removed} torrent(s), {files_removed} path(s))"
    )
    return {
        "status": "deleted",
        "name": body.name,
        "torrents_removed": torrents_removed,
        "files_removed": files_removed,
        "untracked": untracked,
    }


@router.post("/library/remove-seed")
async def remove_library_seed(request: Request, body: LibraryItemRequest) -> dict[str, Any]:
    """Stop seeding a title: its torrent leaves Transmission, its files stay in the library."""
    cfg = request.app.state.cfg
    entry = _entry_path(cfg, body.kind, body.name)
    infohashes = set(await asyncio.to_thread(_infohashes_for, cfg, entry))
    rpc = await asyncio.to_thread(_rpc, cfg)
    try:
        torrents = await rpc.list_torrents()
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail="Transmission is not reachable, so seeding cannot be changed.",
        ) from e
    removed = 0
    for torrent in torrents:
        if str(torrent.get("hashString", "")).lower() in infohashes:
            await rpc.remove(torrent["id"], delete_data=False)
            removed += 1
    cache = getattr(request.app.state, "library_cache", None) or get_library_cache(cfg)
    await asyncio.to_thread(cache.refresh, cfg)
    return {"status": "seed_removed" if removed else "not_seeding", "removed": removed}


@router.post("/library/track")
async def track_library_show(request: Request, body: LibraryItemRequest) -> dict[str, Any]:
    if body.kind != "tv":
        raise HTTPException(status_code=400, detail="Only TV shows can be tracked.")
    cfg = request.app.state.cfg
    entry = _entry_path(cfg, "tv", body.name)
    title, year = _title_and_year(entry)
    result = await asyncio.to_thread(_track, cfg, title, year)
    cache = getattr(request.app.state, "library_cache", None) or get_library_cache(cfg)
    await asyncio.to_thread(cache.refresh, cfg)
    return result


@router.post("/library/untrack")
async def untrack_library_show(request: Request, body: LibraryItemRequest) -> dict[str, Any]:
    if body.kind != "tv":
        raise HTTPException(status_code=400, detail="Only TV shows can be tracked.")
    cfg = request.app.state.cfg
    entry = _entry_path(cfg, "tv", body.name)
    title, _ = _title_and_year(entry)
    result = await asyncio.to_thread(_untrack, cfg, title)
    cache = getattr(request.app.state, "library_cache", None) or get_library_cache(cfg)
    await asyncio.to_thread(cache.refresh, cfg)
    return result


@router.post("/library/match")
async def match_library_item(request: Request, body: LibraryMatchRequest) -> dict[str, Any]:
    """Manually bind an existing library entry to an IMDb or TVMaze metadata ID."""
    cfg = request.app.state.cfg
    entry = _entry_path(cfg, body.kind, body.name)
    ext_id = str(body.external_id or "").strip()
    if not ext_id:
        raise HTTPException(status_code=422, detail="external_id is required.")

    parsed_title, parsed_year = _title_and_year(entry)
    title = (body.title or "").strip() or parsed_title or entry.name
    year = body.year if body.year is not None else parsed_year
    poster = (body.poster or "").strip() or None

    def _save_match() -> None:
        db = _db(cfg)
        try:
            db.upsert_library_match(
                body.kind,
                entry.name,
                ext_id,
                title=title,
                year=year,
                poster=poster,
            )
        finally:
            db.close()
        if poster:
            key = f"movie:{ext_id}" if body.kind == "movie" else f"tv:{ext_id}"
            PosterResolver(cfg).set_cached(key, poster)

    await asyncio.to_thread(_save_match)
    cache = getattr(request.app.state, "library_cache", None) or get_library_cache(cfg)
    await asyncio.to_thread(cache.refresh, cfg)
    return {
        "status": "matched",
        "kind": body.kind,
        "name": entry.name,
        "external_id": ext_id,
        "title": title,
        "year": year,
        "poster": poster or _poster_url(body.kind, entry.name),
    }


@router.get("/series")
async def list_monitored_series(request: Request) -> list[dict[str, Any]]:
    cfg = request.app.state.cfg
    db = _db(cfg)
    try:
        monitored = db.list_monitored()
        out = []
        for s in monitored:
            tmdb_id = int(s["tmdb_id"])
            episodes = db.episodes_for_series(tmdb_id)
            total_eps = len(episodes)
            imported_eps = sum(1 for ep in episodes if ep.get("state") == "imported")
            out.append(
                {
                    "id": s["id"],
                    "tmdb_id": tmdb_id,
                    "imdb_id": s.get("imdb_id"),
                    "title": s["title"],
                    "status": s.get("status"),
                    "quality": s.get("quality"),
                    "total_episodes": total_eps,
                    "imported_episodes": imported_eps,
                    "missing_episodes": max(0, total_eps - imported_eps),
                }
            )
        return out
    finally:
        db.close()


@router.post("/series/monitor")
async def monitor_series(request: Request, body: MonitorSeriesRequest) -> dict[str, Any]:
    cfg = request.app.state.cfg
    db = _db(cfg)
    try:
        series_id = db.add_monitored(
            tmdb_id=body.tmdb_id,
            title=body.title,
            imdb_id=body.imdb_id,
            status=body.status,
            quality=body.quality,
        )
        logger.info(
            f"Added series to monitor list: '{body.title}' (id={series_id}, tmdb={body.tmdb_id})"
        )
        cache = getattr(request.app.state, "library_cache", None) or get_library_cache(cfg)
        await asyncio.to_thread(cache.refresh, cfg)
        return {"status": "monitored", "id": series_id, "title": body.title}
    finally:
        db.close()


@router.delete("/series/{series_id}")
async def unmonitor_series(request: Request, series_id: int) -> dict[str, str]:
    cfg = request.app.state.cfg
    db = _db(cfg)
    try:
        db.untrack_series(series_id)
        logger.info(f"Stopped monitoring series ID {series_id}")
        cache = getattr(request.app.state, "library_cache", None) or get_library_cache(cfg)
        await asyncio.to_thread(cache.refresh, cfg)
        return {"status": "unmonitored", "id": str(series_id)}
    finally:
        db.close()
