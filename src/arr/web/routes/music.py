"""The music section's REST surface: discovery rails, search, and playlist watches.

Every endpoint here answers with what the sources that replied could show, plus
an ``errors`` map naming the ones that did not.  A dead site is a line of text
next to a rail that still loaded, so the payload stays 200 and the SPA renders
its inline retry state; only a rail where *every* source failed becomes a 500,
because that is the one case where "try again" is the whole answer.

Music never touches Transmission: the watch routes talk to ``WatchService``
(files on disk plus the ``music_watches`` tables), and a track download is a
``yt-dlp`` stream, so a stopped daemon costs none of these routes.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi import Query as FastQuery
from fastapi.responses import FileResponse
from pydantic import BaseModel

from arr.config.settings import Config
from arr.core.models import DownloadState, MusicPlaylist, MusicSource, MusicTrack
from arr.db import DB
from arr.importer.layout import playlist_stem
from arr.log import get_logger
from arr.music import ytdlp
from arr.music.errors import MusicError
from arr.music.export import playlist_file_name
from arr.music.fetcher import Fetcher
from arr.music.jobs import SingleJob
from arr.music.repair import RepairService
from arr.music.sources import SOURCE_NAMES, MusicSources, parse_link
from arr.music.watches import DONE_STATES, SweepReport, WatchService, match_key
from arr.pipeline import _db

logger = get_logger("music")
router = APIRouter(prefix="/api", tags=["music"])

# Rail and search sizes are clamped so one page cannot ask a source for a
# thousand rows; the defaults are set per route, what the music view renders.
LIMIT = Annotated[int, FastQuery(ge=1, le=100)]


def source_service(cfg: Config) -> MusicSources:
    """The discovery client.

    A seam: route tests inject a faked one, which is how source failure is
    exercised without a network.
    """
    return MusicSources(cfg)


def watch_service(cfg: Config) -> WatchService:
    """The watch service, over its own database handle.

    The handle is opened per request and closed by the route that made it,
    matching the library routes; a sweep is long, so the connection lives exactly
    as long as the sweep does.
    """
    return WatchService(cfg, _db(cfg))


def repair_service(cfg: Config) -> RepairService:
    """The explicit repair service, over its own database handle.

    A seam for the route tests; nothing calls this at startup — repair only
    ever runs behind the ``confirm`` check on ``POST /api/music/repair``.
    """
    return RepairService(cfg, _db(cfg), source_service(cfg))


def _row(item: Any) -> dict[str, Any]:
    """A model or a stored db row, as a JSON-safe dict.

    ``model_dump(mode="json")`` turns the source enums into their string values,
    which is what the watch tables already store, so both shapes look alike.
    """
    dump = getattr(item, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    return dict(item)


def _joined(errors: dict[str, str]) -> str:
    """One readable line out of the per-source error map."""
    return "; ".join(f"{name}: {text}" for name, text in sorted(errors.items()))


def _every_source_failed(errors: dict[str, str]) -> bool:
    """True only when no source is left that could have answered.

    One site down with an empty answer is still an answer: the view says
    "nothing matched, Deezer is offline" rather than offering a retry that
    cannot change the result.
    """
    return len(errors) >= len(SOURCE_NAMES)


def _rails(items: list[Any], errors: dict[str, str], what: str) -> list[dict[str, Any]]:
    """Refuse a rail only when nothing answered.

    One source down still renders, with its name in ``errors``; every source
    down is worth the retry state the SPA shows, which needs a failed request.
    """
    if not items and _every_source_failed(errors):
        raise HTTPException(status_code=500, detail=f"{what} unavailable: {_joined(errors)}")
    return [_row(item) for item in items]


def _watch_rows(db: DB, watch_id: int | None = None) -> list[dict[str, Any]]:
    """Watch rows with the counts the list view needs.

    The counts come from the stored track rows, never from a folder scan, so
    the list agrees with what the watch believes it owns.
    """
    watches = [db.music_watch(watch_id)] if watch_id is not None else db.list_music_watches()
    out: list[dict[str, Any]] = []
    for watch in watches:
        if not watch:
            continue
        rows = db.music_watch_tracks(int(watch["id"]))
        states = [str(row.get("state") or "") for row in rows]
        row = dict(watch)
        row["track_count"] = len(rows)
        row["done"] = sum(1 for state in states if state in DONE_STATES)
        row["failed"] = sum(1 for state in states if state == DownloadState.FAILED.value)
        row["pending"] = len(rows) - row["done"] - row["failed"]
        row["playlist_file"] = playlist_file_name(
            str(watch.get("name") or ""), str(watch.get("kind") or "playlist")
        )
        # The library folder the collection files into, so a watch card can
        # link straight to /library?kind=music&folder=... without re-deriving it.
        row["folder"] = playlist_stem(
            str(watch.get("name") or ""), str(watch.get("kind") or "playlist")
        )
        out.append(row)
    return out


class PlaylistAddRequest(BaseModel):
    url: str = ""
    interval_minutes: int | None = None


class PlaylistToggleRequest(BaseModel):
    # Absent means "flip it"; an explicit value makes the view idempotent.
    enabled: bool | None = None


class MusicTrackRequest(BaseModel):
    """A selected track row, sent back to download it."""

    artist: str = ""
    title: str = ""
    album: str = ""
    duration_ms: int = 0
    track_number: int | None = None
    source: str = "deezer"
    source_id: str = ""
    album_id: str = ""
    cover: str = ""


async def _follow_link(sources: MusicSources, query: str) -> MusicPlaylist | None:
    """Open a pasted link instead of searching for its text, or refuse it loudly.

    Shared by both search surfaces on purpose: a person cannot be expected to
    know which field parses URLs, and a silent empty result reads as a broken
    app rather than as the wrong field.  ``None`` means "not a link", which is
    the caller's cue to run a text search.
    """
    try:
        link = parse_link(query)
    except MusicError as exc:
        # A personal Spotify mix: refused with its own explanation, because
        # fetching "a" version of it would silently fetch another listener's.
        raise HTTPException(status_code=400, detail=exc.message or str(exc)) from exc

    if link is None:
        return None
    playlist, errors = await sources.resolve(query)
    if playlist is None:
        raise HTTPException(
            status_code=500,
            detail=f"Could not read {link.kind.value} {link.ref}: "
            f"{_joined(errors) or 'the source answered with nothing'}",
        )
    logger.info(
        f"Music link resolved: {link.source.value} {link.kind.value} "
        f"{link.ref} ({len(playlist.tracks)} track(s))"
    )
    return playlist


def _typed(row: Any) -> dict[str, Any]:
    """A music row for the unified search page, marked with its media type."""
    return {**_row(row), "media_type": "music"}


# ---------------------------------------------------------------------------
# discovery


# The two rails below are kept as compatibility wrappers for the SPA: both are
# global (genre 0) views with the payload shapes the existing client expects.
# New callers should use /music/charts, which serves all three tabs from one
# keyless chart read instead of a hard-coded curated list.
@router.get("/music/trending")
async def music_trending(request: Request, limit: LIMIT = 30) -> dict[str, Any]:
    """The trending rail: current tracks, each selectable for download."""
    cfg = request.app.state.cfg
    sources = source_service(cfg)
    tracks, errors = await sources.trending(limit)
    logger.info(f"Music trending: {len(tracks)} track(s), {len(errors)} source(s) failed")
    return {"tracks": _rails(tracks, errors, "Trending music"), "errors": errors}


@router.get("/music/playlists")
async def music_curated(request: Request, limit: LIMIT = 20) -> dict[str, Any]:
    """The curated playlist rail: playlists that can be downloaded or watched."""
    cfg = request.app.state.cfg
    sources = source_service(cfg)
    playlists, errors = await sources.curated(limit)
    logger.info(f"Music curated: {len(playlists)} playlist(s), {len(errors)} source(s) failed")
    return {"playlists": _rails(playlists, errors, "Curated playlists"), "errors": errors}


@router.get("/music/charts")
async def music_charts(
    request: Request,
    kind: Literal["songs", "playlists", "albums"] = "songs",
    genre: str = "0",
    limit: LIMIT = 30,
) -> dict[str, Any]:
    """One keyless chart, with the active tab first and the other buckets beside it.

    Deezer's ``/chart/{genre}`` answer carries songs, albums and playlists at
    once, so switching tabs costs no extra request.  Genre choices come from the
    same source but are isolated: a chart outage still leaves the filter list
    and an ``errors`` line the view can retry, while a failure that leaves
    *nothing* at all is the one case worth a failed request.
    """
    sources = source_service(request.app.state.cfg)
    data, errors = await sources.charts(kind, genre or "0", limit)
    buckets: dict[str, list[Any]] = {
        "songs": list(data.tracks),
        "playlists": list(data.playlists),
        "albums": list(data.albums),
    }
    if not any(buckets.values()) and not data.genres and errors:
        # The chart source is the only source for this view: no bucket and no
        # genres with an error from it means every source that could answer did
        # fail — the same retry state `_rails` gives an all-dead rail.
        raise HTTPException(status_code=500, detail=f"Charts unavailable: {_joined(errors)}")
    payload = {
        "kind": kind,
        "genre": genre or "0",
        "items": [_row(item) for item in buckets[kind]],
        "tracks": [_row(item) for item in buckets["songs"]],
        "albums": [_row(item) for item in buckets["albums"]],
        "playlists": [_row(item) for item in buckets["playlists"]],
        "genres": [{"id": str(item.id), "name": item.name} for item in data.genres],
        "errors": errors,
    }
    logger.info(
        f"Music charts: kind={kind} genre={genre} -> {len(payload['items'])} item(s), "
        f"{len(errors)} source(s) failed"
    )
    return payload


@router.get("/music/status")
async def music_status(request: Request) -> dict[str, dict[str, str]]:
    """One probe per source, for the page that shows what is reachable."""
    sources = source_service(request.app.state.cfg)
    return await sources.status()


@router.get("/music/search")
async def music_search(
    request: Request,
    q: str = FastQuery(..., min_length=1),
    limit: LIMIT = 30,
) -> dict[str, Any]:
    """Free-text music search, or the playlist a pasted link names.

    A pasted link is opened rather than searched: a person who pastes a
    playlist wants that playlist's tracks, not a text match on the URL.
    """
    cfg = request.app.state.cfg
    sources = source_service(cfg)
    playlist = await _follow_link(sources, q)
    if playlist is not None:
        return {
            "mode": "link",
            "playlist": _row(playlist),
            "tracks": [_row(track) for track in playlist.tracks],
            "errors": {},
        }

    buckets, errors = await sources.search(q, limit)
    found = {
        "tracks": [_row(track) for track in buckets.tracks],
        "albums": [_row(card) for card in buckets.albums],
        "playlists": [_row(card) for card in buckets.playlists],
    }
    total = sum(len(rows) for rows in found.values())
    logger.info(f"Music search: '{q}' -> {total} result(s), {len(errors)} source(s) failed")
    if not total and _every_source_failed(errors):
        raise HTTPException(status_code=500, detail=f"Music search unavailable: {_joined(errors)}")
    return {"mode": "search", **found, "errors": errors}


@router.get("/music/playlist")
async def music_playlist(
    request: Request,
    url: str = FastQuery(..., min_length=1),
) -> dict[str, Any]:
    """Read one playlist/album/artist link without creating a watch."""
    cfg = request.app.state.cfg
    sources = source_service(cfg)
    try:
        link = parse_link(url)
    except MusicError as exc:
        raise HTTPException(status_code=400, detail=exc.message or str(exc)) from exc
    if link is None:
        raise HTTPException(
            status_code=400,
            detail="Onyx has no keyless reader for that link: paste a Spotify, "
            "Deezer or YouTube Music playlist, album or artist link",
        )
    playlist = await sources.read(link.source.value, link.kind, link.ref)
    if playlist is None:
        raise HTTPException(status_code=500, detail=f"Could not read {link.kind.value} {link.ref}")
    logger.info(f"Music playlist read: {playlist.name} ({len(playlist.tracks)} track(s))")
    return {
        "playlist": _row(playlist),
        "tracks": [_row(track) for track in playlist.tracks],
    }


@router.post("/music/track")
async def music_download_track(request: Request, body: MusicTrackRequest) -> dict[str, Any]:
    """Download one selected row, carrying that row's identity all the way through.

    The selected row owns artist, album, cover and album id.  A source lookup may
    fill in what the row left blank; the duration-matched YouTube candidate is
    only audio bytes and never gets to overwrite the wanted metadata.

    The download is tracked as a single-track job in the coordinator, so the
    Queue view shows it live while this request still awaits the outcome and
    answers with the same inline verdict.
    """
    cfg = request.app.state.cfg
    coordinator = getattr(request.app.state, "music_jobs", None)
    if coordinator is None:
        raise HTTPException(
            status_code=503, detail="the music job coordinator is unavailable"
        )
    job = SingleJob(
        key=coordinator.single_key(
            body.source, body.source_id, match_key(body.artist, body.title)
        ),
        artist=body.artist,
        title=body.title,
        album=body.album,
        album_id=body.album_id,
        cover=body.cover,
        source=body.source,
        source_id=body.source_id,
        track_number=body.track_number,
        duration_ms=body.duration_ms,
    )
    coordinator.begin_single(job)
    outcome = await coordinator.run_single(job)
    if not outcome["ok"]:
        # A reason is more useful than a failed request: the row stays eligible
        # for a later attempt instead of turning into a stack trace.
        logger.info(f"Music track failed: '{body.artist} - {body.title}': {outcome['reason']}")
        return {"status": "failed", "reason": outcome["reason"]}
    library_root = Path(str(cfg.get("library_root", "")))
    try:
        shown = str(Path(outcome["path"]).relative_to(library_root))
    except ValueError:  # outside the library: report the path the file has
        shown = str(outcome["path"])
    logger.info(f"Music track downloaded: '{body.artist} - {body.title}' -> {shown}")
    return {
        "status": "downloaded",
        "path": shown,
        "duration_ms": outcome["duration_ms"],
        "source_id": outcome["source_id"],
    }


def _source(name: str) -> MusicSource:
    """A source name from a request body, defaulting rather than raising.

    The row came from Onyx's own list, so an unrecognized value means an older
    row shape, not a bad request worth refusing.
    """
    try:
        return MusicSource(name)
    except ValueError:
        return MusicSource.DEEZER


class PlaylistDownloadRequest(BaseModel):
    url: str = ""


def _manual_download_payload(
    cfg: Config, playlist: MusicPlaylist, report: Any
) -> dict[str, Any]:
    """The one-shot download's verdict, built from stored membership.

    Paths come from stored membership, not from the fetch result: a repeated
    download reuses an earlier file and still reports it.  Per-track outcomes
    ride back so a partial download is visible track by track instead of as
    one vague failure.
    """
    watch_id = int(report.watch_id) if report and report.watch_id else None
    db = _db(cfg)
    try:
        stored = {
            str(row["match_key"]): row
            for row in (db.music_watch_tracks(watch_id) if watch_id else [])
        }
    finally:
        db.close()
    library_root = Path(str(cfg.get("library_root", "")))
    reasons = {title: reason for title, reason in (report.failed if report else [])}
    rows: list[dict[str, Any]] = []
    downloaded = 0
    failed = 0
    for item in playlist.tracks:
        title = item.title
        reason = reasons.get(title, "")
        if reason:
            failed += 1
            rows.append({"title": title, "status": "failed", "reason": reason})
            continue
        row = stored.get(match_key(item.artist, title))
        raw = str(row["path"] or "") if row else ""
        if raw:
            path = Path(raw.replace("\\", "/"))
            if not path.is_absolute():
                path = library_root / path
            try:
                shown = str(path.relative_to(library_root))
            except ValueError:  # outside the library: report the path the file has
                shown = str(path)
        else:
            shown = ""
        downloaded += 1
        rows.append({"title": title, "status": "downloaded", "path": shown})
    logger.info(
        f"Playlist download: '{playlist.name}' \u2014 {downloaded} downloaded, {failed} failed"
    )
    payload: dict[str, Any] = {
        "status": "done",
        "playlist": {"name": playlist.name, "cover": playlist.cover, "url": playlist.url},
        "downloaded": downloaded,
        "failed": failed,
        "results": rows,
    }
    if watch_id:
        payload["watch_id"] = watch_id
    return payload


@router.post("/music/playlist/download")
async def download_playlist(
    request: Request, body: PlaylistDownloadRequest, wait: bool = FastQuery(False)
) -> dict[str, Any]:
    """Download a pasted collection as a non-monitored collection.

    It is not a subscription — no interval, no pruning, no scheduling — but it
    *is* stored with the same membership a watch uses, so sharing, M3U export
    and a later explicit repair all see the same ownership.  A repeated request
    finds that collection again instead of downloading the list twice.
    The download itself runs as a background music job, deduplicated per
    collection, so the request returns as soon as it starts; ``wait=true``
    awaits the job and carries the per-track verdict inline instead.
    """
    cfg = request.app.state.cfg
    try:
        link = parse_link(body.url)
    except MusicError as exc:
        raise HTTPException(status_code=400, detail=exc.message or str(exc)) from exc
    if link is None:
        raise HTTPException(
            status_code=400,
            detail="Onyx has no keyless reader for that link: paste a Spotify, "
            "Deezer or YouTube Music playlist, album or artist link",
        )
    sources = source_service(cfg)
    try:
        playlist = await sources.read(link.source.value, link.kind, link.ref)
    except MusicError as exc:
        raise HTTPException(status_code=500, detail=exc.message or str(exc)) from exc
    if playlist is None or not playlist.tracks:
        raise HTTPException(
            status_code=500,
            detail=f"Could not read {link.kind.value} {link.ref}: the source answered with nothing",
        )
    coordinator = getattr(request.app.state, "music_jobs", None)
    if coordinator is not None:
        task = coordinator.enqueue_download(playlist)
        if task is None:
            raise HTTPException(status_code=503, detail="the server is shutting down")
        if wait:
            report = await task
            if report is None:
                raise HTTPException(
                    status_code=500, detail="The download failed; see the server log"
                )
            return _manual_download_payload(cfg, playlist, report)
        logger.info(f"Manual music download started: '{playlist.name}'")
        return {
            "status": "started",
            "playlist": {"name": playlist.name, "cover": playlist.cover, "url": body.url},
        }
    # No coordinator (embedded use): the download runs inline, as before.
    service = watch_service(cfg)
    try:
        report = await service.download_manual(playlist)
    finally:
        service.db.close()
    return _manual_download_payload(cfg, playlist, report)


class RepairRequest(BaseModel):
    """Explicit permission for a one-time, ownership-limited existing-file repair."""

    confirm: bool = False


@router.post("/music/repair")
async def repair_music(request: Request, body: RepairRequest | None = None) -> dict[str, Any]:
    """Rename, retag and re-export Onyx-owned music — only when asked to.

    No startup hook reaches this route: upgrade alone leaves every existing
    file, sidecar and playlist untouched.  A missing or false ``confirm`` is a
    400 refusal, because the operation changes files a person may have arranged
    by hand.  The report is per track, so a partial run says what happened.
    """
    if not body or not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Repair changes existing music files; send {\"confirm\": true} to proceed",
        )
    service = repair_service(request.app.state.cfg)
    try:
        report = await service.repair()
    finally:
        service.db.close()
    logger.info(
        f"Music repair: {report.repaired} repaired, {report.skipped} skipped, "
        f"{report.failed} failed"
    )
    return report.as_dict


# ---------------------------------------------------------------------------
# hearing a row before buying it


def acquirer_service(cfg: Config) -> Fetcher:
    """The fetch client behind a preview.

    A preview needs no watch tables and no daemon, so the route reaches the
    fetcher directly instead of opening a database handle it would never use.
    """
    return Fetcher(cfg)


def _preview_root(cfg: Config) -> Path:
    """Clips live beside ``.staging``, outside the folder the media server scans.

    A thirty-second clip is not a library file.  Keeping it in a dot-folder
    beside the staging area is what stops a server indexing a fragment of a
    song it also holds whole, and it is why a preview cannot be pruned.
    """
    return Path(str(cfg.get("download_root", "downloads"))) / ".preview" / "music"


# A clip is served back by the name Onyx gave it, so the name is validated
# rather than trusted: the browser is free to ask for anything.
_CLIP_TOKEN = re.compile(
    r"^preview-[A-Za-z0-9_.-]{1,96}\.(m4a|mp3|opus|ogg|flac|wav|m4b|webm|mp4|mka)$"
)
_CLIP_MEDIA = {
    ".webm": "audio/webm",
    ".mp4": "audio/mp4",
    ".m4a": "audio/mp4",
    ".opus": "audio/ogg",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".mka": "audio/x-matroska",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".m4b": "audio/mp4",
}


@router.get("/music/preview")
async def music_preview(
    request: Request,
    artist: str = "",
    title: str = "",
    album: str = "",
    duration_ms: int = 0,
    source: str = "deezer",
    source_id: str = "",
    seconds: Annotated[int, FastQuery(ge=5, le=120)] = ytdlp.PREVIEW_SECONDS,
) -> dict[str, Any]:
    """Hear the audio a row would download, without downloading it.

    The candidate is the one the download would pick, so what a person hears
    answers "is this the version I want" instead of "does a song of that name
    exist".  A refusal is a state and a sentence, never a failed request: the
    row keeps its download action either way, which is what lets a refused
    preview cost one row rather than the whole rail.
    """
    cfg = request.app.state.cfg
    wanted = MusicTrack(
        source=_source(source),
        source_id=source_id,
        artist=artist,
        album=album,
        title=title,
        duration_ms=duration_ms,
    )
    try:
        clip = await acquirer_service(cfg).preview(
            wanted, clip_dir=_preview_root(cfg), seconds=seconds
        )
    except MusicError as exc:
        # A missing yt-dlp is worth its hint; the row is still downloadable
        # the moment the binary is, and the sentence says which one is meant.
        reason = exc.message or str(exc)
        logger.info(f"Music preview refused: '{artist} - {title}': {reason} | {exc.hint}")
        return {"status": "unavailable", "reason": reason}
    if not clip.ok or clip.path is None:
        logger.info(f"Music preview unavailable: '{artist} - {title}': {clip.reason}")
        return {"status": "unavailable", "reason": clip.reason}
    name = clip.path.name
    logger.info(f"Music preview ready: '{artist} - {title}' <- {name} ({clip.seconds}s)")
    return {
        "status": "ready",
        "url": f"/api/music/preview/clip/{quote(name, safe='')}",
        "seconds": clip.seconds,
        "source_id": clip.source_id,
    }


@router.get("/music/preview/clip/{token}")
async def music_preview_clip(request: Request, token: str) -> FileResponse:
    """Serve one cached clip with range support, so the player can seek inside it."""
    if not _CLIP_TOKEN.match(token):
        raise HTTPException(status_code=400, detail="Not a preview clip Onyx made.")
    root = _preview_root(request.app.state.cfg).resolve()
    path = (root / token).resolve()
    if path.parent != root or not path.is_file():
        raise HTTPException(
            status_code=404,
            detail="That preview is gone: ask again for a fresh clip",
        )
    return FileResponse(
        path,
        media_type=_CLIP_MEDIA.get(path.suffix, "application/octet-stream"),
    )


# ---------------------------------------------------------------------------
# playlist watches


@router.get("/playlists")
async def list_playlists(request: Request) -> list[dict[str, Any]]:
    """The watch list: name, cover, source, interval, state, counts."""
    db = _db(request.app.state.cfg)
    try:
        return _watch_rows(db)
    finally:
        db.close()


@router.post("/playlists")
async def add_playlist(request: Request, body: PlaylistAddRequest) -> dict[str, Any]:
    """Add a watch from a pasted link and start its first check.

    The response returns as soon as the watch exists â€” it already carries the
    watch's name and cover â€” while the first sweep runs as a background music
    job, so the tracks stream live progress to /queue instead of blocking this
    request until every track completes.
    """
    cfg = request.app.state.cfg
    service = watch_service(cfg)
    try:
        try:
            watch, created = await service.create(body.url, body.interval_minutes)
        except MusicError as exc:
            # Refused, not crashed: a personal mix or an unreadable link is
            # worth the sentence that says why Onyx will not follow it.
            raise HTTPException(status_code=400, detail=exc.message or str(exc)) from exc
        if not created:
            raise HTTPException(
                status_code=409,
                detail=f"'{watch.get('name') or body.url}' is already watched: "
                "the existing watch is in the list",
            )
        coordinator = getattr(request.app.state, "music_jobs", None)
        if coordinator is not None:
            coordinator.enqueue_sweep(int(watch["id"]))
        else:
            await service.sweep(int(watch["id"]))
        logger.info(
            f"Added music watch: '{watch.get('name')}' "
            f"({watch.get('source')} {watch.get('kind')})"
        )
        rows = _watch_rows(service.db, int(watch["id"]))
        return {"status": "watching", "watch": rows[0] if rows else dict(watch)}
    finally:
        service.db.close()


@router.post("/playlists/{watch_id}/toggle")
async def toggle_playlist(
    request: Request,
    watch_id: int,
    body: PlaylistToggleRequest | None = None,
) -> dict[str, Any]:
    """Switch a watch on or off; disabled means frozen, not merely idle."""
    db = _db(request.app.state.cfg)
    try:
        current = db.music_watch(watch_id)
        if current is None:
            raise HTTPException(status_code=404, detail=f"No playlist watch with id {watch_id}")
        wanted = body.enabled if body and body.enabled is not None else not bool(current["enabled"])
        db.set_music_watch_enabled(watch_id, wanted)
        logger.info(f"Playlist watch {watch_id} {'enabled' if wanted else 'disabled'}")
        rows = _watch_rows(db, watch_id)
        return {
            "status": "enabled" if wanted else "disabled",
            "watch": rows[0] if rows else dict(current),
        }
    finally:
        db.close()


def _checked_payload(cfg: Config, watch_id: int, watch: dict, report: Any) -> dict[str, Any]:
    """The check-now verdict: the watch's fresh counts plus the sweep report."""
    db = _db(cfg)
    try:
        rows = _watch_rows(db, watch_id)
    finally:
        db.close()
    if report is None:
        # A sweep that raised still answers: the watch row is real, and the
        # error rides in the report instead of turning into a stack trace.
        report = SweepReport(
            watch_id=watch_id,
            name=str(watch.get("name") or ""),
            complete=False,
            error="the sweep failed; see the server log",
        )
    return {
        "status": "checked",
        "watch": rows[0] if rows else dict(watch),
        "sweep": report.as_dict,
    }


@router.post("/playlists/{watch_id}/check")
async def check_playlist_now(
    request: Request, watch_id: int, wait: bool = FastQuery(False)
) -> dict[str, Any]:
    """Sweep one watch immediately, whatever its interval says.

    The sweep runs as a background music job by default, so the request
    returns as soon as the check starts; ``wait=true`` awaits the job and
    carries its report inline.
    """
    cfg = request.app.state.cfg
    db = _db(cfg)
    try:
        watch = db.music_watch(watch_id)
        if watch is None:
            raise HTTPException(status_code=404, detail=f"No playlist watch with id {watch_id}")
        if not watch["enabled"]:
            # A frozen watch ignores a manual check too: "disabled" would mean
            # nothing if a check could walk past it.
            raise HTTPException(
                status_code=409,
                detail="this watch is switched off: turn it on before checking it",
            )
    finally:
        db.close()
    coordinator = getattr(request.app.state, "music_jobs", None)
    if coordinator is None:
        # No coordinator (embedded use): sweep inline, as before.
        service = watch_service(cfg)
        try:
            report = await service.sweep(watch_id)
        finally:
            service.db.close()
        return _checked_payload(cfg, watch_id, watch, report)
    task = coordinator.enqueue_sweep(watch_id)
    if wait and task is not None:
        report = await task
        return _checked_payload(cfg, watch_id, watch, report)
    db = _db(cfg)
    try:
        rows = _watch_rows(db, watch_id)
    finally:
        db.close()
    return {"status": "checking", "watch": rows[0] if rows else dict(watch)}


@router.delete("/playlists/{watch_id}")
async def remove_playlist(request: Request, watch_id: int) -> dict[str, Any]:
    """Forget a watch; its files stay where they are, like unmonitoring a show."""
    db = _db(request.app.state.cfg)
    try:
        current = db.music_watch(watch_id)
        if current is None:
            raise HTTPException(status_code=404, detail=f"No playlist watch with id {watch_id}")
        db.remove_music_watch(watch_id)
        logger.info(f"Removed playlist watch {watch_id} ('{current['name']}')")
        return {"status": "removed", "id": watch_id, "name": str(current["name"])}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# the Music tab of the unified search page


@router.get("/search/music")
async def search_music(
    request: Request,
    q: str = FastQuery(..., min_length=1),
    limit: LIMIT = 20,
) -> dict[str, Any]:
    """The Music tab of ``/search?q=``, typed so it cannot leak.

    Every row carries ``media_type: "music"``; the movie and TV tabs are built
    by their own endpoints from their own sources, so a song named after a
    film appears in exactly one tab.  A pasted source link is opened rather
    than searched, which is the same door the music section's own field uses:
    the palette submits to this tab, so a link pasted there resolves too.
    """
    cfg = request.app.state.cfg
    sources = source_service(cfg)
    playlist = await _follow_link(sources, q)
    if playlist is not None:
        # The tab opened the link: the rows are that list's tracks, and ``playlist``
        # names what was opened so the view can say so.
        return {
            "mode": "link",
            "playlist": _typed(playlist),
            "tracks": [_typed(track) for track in playlist.tracks],
            "albums": [],
            "playlists": [],
            "errors": {},
        }
    buckets, errors = await sources.search(q, limit)
    typed = {
        "tracks": [_typed(track) for track in buckets.tracks],
        "albums": [_typed(card) for card in buckets.albums],
        "playlists": [_typed(card) for card in buckets.playlists],
    }
    total = sum(len(rows) for rows in typed.values())
    logger.info(f"Music search tab: '{q}' -> {total} result(s), {len(errors)} source(s) failed")
    if not total and _every_source_failed(errors):
        raise HTTPException(status_code=500, detail=f"Music search unavailable: {_joined(errors)}")
    return {"mode": "search", **typed, "errors": errors}
