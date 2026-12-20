from __future__ import annotations

import asyncio
import re
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, model_validator

from arr.core.models import MediaType, Release
from arr.core.parsing import Scored
from arr.db import normalize_title
from arr.importer.layout import looks_like_raw_release, parse_raw_release_name
from arr.log import get_logger
from arr.pipeline import (
    _DISK_HASH_PREFIX,
    _db,
    _rpc,
    check_media_availability,
    download_magnet,
    enqueue_release,
    remove_download_and_files,
    search_candidates,
)
from arr.transmission.process import RpcClient

logger = get_logger("queue")
router = APIRouter(prefix="/api/queue", tags=["queue"])

STATUS_NAMES = {
    0: "Paused",
    1: "Check Pending",
    2: "Checking",
    3: "Queue Pending",
    4: "Downloading",
    5: "Seed Pending",
    6: "Seeding",
}


def _get_rpc(cfg: Any) -> RpcClient:
    return _rpc(cfg)


def _coerce_tid(tid: str) -> int | str:
    s = str(tid).strip()
    return int(s) if s.isdigit() else s


_QUEUE_EP_RE = re.compile(r"\b[Ss](\d{1,2})[Ee](\d{1,2})\b")
_QUEUE_SEASON_RE = re.compile(r"\b(?:[Ss](\d{1,2})|Season[\s._-]+(\d{1,2}))\b", re.I)


def _queue_group_meta(
    raw_name: str,
    item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive canonical show/movie grouping metadata for one queue entry."""
    rec = item or {}
    media_type = rec.get("media_type")
    season = rec.get("season")
    episode = rec.get("episode")
    year = rec.get("year")
    tmdb_id = rec.get("tmdb_id")
    imdb_id = rec.get("imdb_id")

    decoded_name = str(raw_name or "").replace("+", " ")
    ep_match = _QUEUE_EP_RE.search(decoded_name)
    if ep_match:
        if season is None:
            season = int(ep_match.group(1))
        if episode is None:
            episode = int(ep_match.group(2))
    elif season is None:
        s_match = _QUEUE_SEASON_RE.search(decoded_name)
        if s_match:
            season = int(s_match.group(1) or s_match.group(2))

    db_title = str(rec.get("title") or "").strip()
    if (
        db_title
        and not looks_like_raw_release(db_title)
        and not _QUEUE_EP_RE.search(db_title.replace("+", " "))
        and "+" not in db_title
        and not db_title.lower().startswith("www.")
    ):
        group_title = db_title
    else:
        parsed_t, parsed_y = parse_raw_release_name(decoded_name or db_title)
        group_title = parsed_t if parsed_t and parsed_t != "Unknown" else (db_title or decoded_name)
        if year is None and parsed_y is not None:
            year = parsed_y

    if not media_type:
        if tmdb_id is not None or season is not None or episode is not None:
            media_type = "tv"
        elif imdb_id:
            media_type = "movie"

    norm = normalize_title(group_title) or normalize_title(decoded_name)
    if media_type == "tv":
        group_key = f"tv:tmdb:{int(tmdb_id)}" if tmdb_id else f"tv:{norm}"
    elif media_type == "movie":
        group_key = f"movie:imdb:{imdb_id}" if imdb_id else f"movie:{norm}"
    else:
        group_key = f"other:{norm}"

    return {
        "group_title": group_title or raw_name,
        "group_key": group_key,
        "media_type": media_type,
        "year": int(year) if isinstance(year, int) else None,
        "season": int(season) if isinstance(season, int) else None,
        "episode": int(episode) if isinstance(episode, int) else None,
        "imdb_id": str(imdb_id) if imdb_id else None,
        "tmdb_id": int(tmdb_id) if isinstance(tmdb_id, int) else None,
    }


def _queue_status_rank(row: dict[str, Any]) -> int:
    code = int(row.get("status_code") or 0)
    if code in (1, 2, 3, 4, 5):
        return 0  # active / downloading / checking
    if code == 0:
        return 1  # paused / queued
    if code < 0:
        return 2  # failed / cancelled
    return 3  # seeding / imported


async def fetch_merged_queue(cfg: Any, rpc: Any = None) -> list[dict[str, Any]]:
    """Merge tracked downloads from SQLite with live torrents from Transmission RPC."""
    from arr.pipeline import list_queue

    try:
        db_items = list_queue(cfg)
    except Exception:
        db_items = []

    active_rpc = rpc
    if active_rpc is None:
        try:
            active_rpc = _get_rpc(cfg)
        except Exception:
            active_rpc = None

    rpc_torrents: list[dict[str, Any]] = []
    if active_rpc is not None:
        try:
            rpc_torrents = await active_rpc.list_torrents()
        except Exception:
            rpc_torrents = []

    rpc_by_hash = {
        str(t.get("hashString", "")).lower(): t for t in rpc_torrents if t.get("hashString")
    }

    out: list[dict[str, Any]] = []
    seen_hashes: set[str] = set()

    for item in db_items:
        h = str(item.get("infohash", "")).lower()
        if not h or h.startswith(_DISK_HASH_PREFIX):
            continue
        seen_hashes.add(h)
        t = rpc_by_hash.get(h)
        state = str(item.get("state") or "unknown").lower()

        if t is not None:
            p_done = float(t.get("percentDone") or 0.0)
            status_val = int(t.get("status") or 0)
            display_name = t.get("name") or item.get("title") or h[:8]
            meta = _queue_group_meta(str(display_name), item)
            out.append(
                {
                    "id": t.get("id"),
                    "infohash": t.get("hashString", h),
                    "name": display_name,
                    "progress": round(p_done * 100, 1),
                    "status_code": status_val,
                    "status": STATUS_NAMES.get(status_val, f"Status {status_val}"),
                    "rate_download": int(t.get("rateDownload") or 0),
                    "rate_upload": int(t.get("rateUpload") or 0),
                    "eta": int(t.get("eta") or -1),
                    "total_size": int(t.get("totalSize") or 0),
                    "uploaded": int(t.get("uploadedEver") or 0) or None,
                    "seeds": int(t.get("peersSendingToUs") or 0),
                    "created_at": t.get("addedDate") or item.get("created_at"),
                    **meta,
                }
            )
        else:
            if state in ("imported", "completed"):
                p_done = 100.0
                status_code = 6
                status_label = "Imported" if state == "imported" else "Completed"
            elif state == "downloading":
                p_done = 0.0
                status_code = 4
                status_label = "Downloading"
            elif state == "queued":
                p_done = 0.0
                status_code = 0
                status_label = "Queued"
            elif state == "failed":
                p_done = 0.0
                status_code = -1
                status_label = "Failed"
            elif state == "skipped":
                p_done = 0.0
                status_code = -1
                status_label = "Cancelled"
            else:
                p_done = 0.0
                status_code = 3
                status_label = state.capitalize()

            display_name = item.get("title") or h[:8]
            meta = _queue_group_meta(str(display_name), item)
            out.append(
                {
                    "id": h,
                    "infohash": h,
                    "name": display_name,
                    "progress": p_done,
                    "status_code": status_code,
                    "status": status_label,
                    "rate_download": 0,
                    "rate_upload": 0,
                    "eta": -1,
                    "total_size": 0,
                    "uploaded": None,
                    "seeds": 0,
                    "created_at": item.get("created_at"),
                    **meta,
                }
            )

    for t in rpc_torrents:
        h = str(t.get("hashString", "")).lower()
        if h in seen_hashes:
            continue
        p_done = float(t.get("percentDone") or 0.0)
        status_val = int(t.get("status") or 0)
        display_name = t.get("name", "")
        meta = _queue_group_meta(str(display_name), None)
        out.append(
            {
                "id": t.get("id"),
                "infohash": t.get("hashString", ""),
                "name": display_name,
                "progress": round(p_done * 100, 1),
                "status_code": status_val,
                "status": STATUS_NAMES.get(status_val, f"Status {status_val}"),
                "rate_download": int(t.get("rateDownload") or 0),
                "rate_upload": int(t.get("rateUpload") or 0),
                "eta": int(t.get("eta") or -1),
                "total_size": int(t.get("totalSize") or 0),
                "uploaded": int(t.get("uploadedEver") or 0) or None,
                "seeds": int(t.get("peersSendingToUs") or 0),
                "created_at": t.get("addedDate"),
                **meta,
            }
        )

    # Order groups so active downloads lead, then paused/queued, then seeding,
    # keeping all items of the same show/movie together and sorted by S/E.
    group_rank: dict[str, int] = {}
    group_label: dict[str, str] = {}
    for row in out:
        gk = str(row.get("group_key") or "")
        rank = _queue_status_rank(row)
        if gk not in group_rank or rank < group_rank[gk]:
            group_rank[gk] = rank
        group_label.setdefault(gk, str(row.get("group_title") or "").lower())

    out.sort(
        key=lambda row: (
            group_rank.get(str(row.get("group_key") or ""), 9),
            group_label.get(str(row.get("group_key") or ""), ""),
            row.get("season") if row.get("season") is not None else 9999,
            row.get("episode") if row.get("episode") is not None else 9999,
            str(row.get("name") or "").lower(),
        )
    )
    return out


@router.get("")
async def get_queue(request: Request) -> list[dict[str, Any]]:
    cfg = request.app.state.cfg
    return await fetch_merged_queue(cfg)


async def fetch_music_queue(
    cfg: Any, *, limit: int = 25, coordinator: Any = None
) -> dict[str, Any]:
    """Music jobs and settled tracks, read from the watch tables and jobs.

    A track has no infohash and no daemon-side identity, so the Queue view's
    music group cannot come from ``rpc.list_torrents()``: it comes from the
    state a watch keeps about its own list, plus the in-memory single-track
    jobs the coordinator tracks.  That is also why this read works with
    Transmission stopped, unreachable or not installed.

    The group is capped rather than exhaustive.  ``tracks`` holds the work
    nearest the front of each playlist plus the ``limit`` most recent
    settled rows, while ``collections`` carries every collection's exact
    done/failed/in-flight/total counts, so a hundred-track list costs the
    view a bounded number of rows and its progress bars still tell the truth.

    ``manual_only=1`` collections ride along: a one-shot download is queue
    work exactly like a watch sweep.  Settled rows dismissed with "Clear done"
    (``queue_hidden``) drop out of ``tracks`` and the counts, but an in-flight
    row is never hidden while it is still work.
    """
    from pathlib import Path

    from arr.core.models import DownloadState
    from arr.importer.layout import playlist_stem
    from arr.music.watches import DONE_STATES

    working = {
        DownloadState.QUEUED.value,
        DownloadState.ADDED.value,
        DownloadState.DOWNLOADING.value,
        DownloadState.RETRY_PENDING.value,
    }

    pending: list[dict[str, Any]] = []
    settled: list[dict[str, Any]] = []
    collections: list[dict[str, Any]] = []
    total = 0
    in_flight = 0

    # Single-track jobs first: they are the newest thing the person started,
    # and they live only in this process, so the cap must not push them out.
    if coordinator is not None:
        try:
            for job in coordinator.singles():
                data = job.as_dict()
                dest = str(data["path"] or "")
                dest_path = Path(dest) if dest else None
                folder = (
                    dest_path.parent.as_posix()
                    if dest_path is not None
                    and not dest_path.is_absolute()
                    and dest_path.parent != Path(".")
                    else ""
                )
                row = {
                    "key": data["key"],
                    "match_key": "",
                    "watch_id": None,
                    "watch_name": "Single tracks",
                    "state": data["state"],
                    "title": data["title"],
                    "artist": data["artist"],
                    "album": data["album"],
                    "track_number": data.get("track_number"),
                    "position": 0,
                    "destination": dest,
                    "reason": data["reason"],
                    "cover": data["cover"],
                    "folder": folder,
                    "kind": "single",
                    "manual_only": False,
                    "updated_at": float(data.get("updated_at") or 0.0),
                    "single": True,
                    "source": data["source"],
                    "source_id": data["source_id"],
                    "duration_ms": data["duration_ms"],
                    "media_type": "music",
                }
                total += 1
                if data["state"] in working:
                    in_flight += 1
                    pending.append(row)
                else:
                    settled.append(row)
        except Exception as exc:  # a job-read failure never costs the DB rows
            logger.debug(f"Single-track queue jobs unavailable: {exc}")

    try:
        with _db(cfg) as db:
            for watch in db.list_music_watches(include_manual=True):
                watch_id = int(watch["id"])
                name = str(watch.get("name") or "")
                kind = str(watch.get("kind") or "playlist")
                cover = str(watch.get("cover") or "")
                manual = bool(watch.get("manual_only"))
                # One stem names both the library folder and the exported m3u,
                # so the "Open in Library" link can never drift from the files.
                folder = playlist_stem(name, kind)
                shown = done = failed = flight = 0
                for track in db.music_watch_tracks(watch_id):
                    state = str(track.get("state") or "")
                    if track.get("queue_hidden") and state not in working:
                        # "Clear done" hid this settled row from the view; the
                        # membership, path and file all stay exactly as they were.
                        continue
                    shown += 1
                    total += 1
                    row = {
                        "key": f"{watch_id}:{track.get('match_key') or ''}",
                        "match_key": str(track.get("match_key") or ""),
                        "watch_id": watch_id,
                        "watch_name": name,
                        "state": state,
                        "title": str(track.get("title") or ""),
                        "artist": str(track.get("artist") or ""),
                        "album": str(track.get("album") or ""),
                        "track_number": track.get("track_number"),
                        # A track's place in the list it came from, which is
                        # how a person finds it again in a long playlist.
                        "position": int(track.get("order_index") or 0) + 1,
                        "destination": str(track.get("path") or ""),
                        "reason": str(track.get("reason") or ""),
                        # Display fields the grouped Queue view groups by:
                        # the collection's art, the library folder a settled
                        # track lives in, and when the row last moved.
                        "cover": cover,
                        "folder": folder,
                        "kind": kind,
                        "manual_only": manual,
                        "updated_at": float(track.get("updated_at") or 0.0),
                        "media_type": "music",
                    }
                    if state in working:
                        in_flight += 1
                        flight += 1
                        # Emitted in playlist order, so the cap keeps the work
                        # nearest the front rather than an arbitrary slice.
                        pending.append(row)
                    else:
                        # Acquired, refused or skipped: all three are settled,
                        # so they share the recency-capped half of the group
                        # and a fresh failure stays visible as long as a fresh
                        # acquisition would.
                        if state in DONE_STATES:
                            done += 1
                        elif state == DownloadState.FAILED.value:
                            failed += 1
                        settled.append(row)
                if shown:
                    # Exact per-collection counts, so a progress bar stays
                    # correct even while ``tracks`` itself is capped.
                    collections.append(
                        {
                            "watch_id": watch_id,
                            "name": name,
                            "cover": cover,
                            "folder": folder,
                            "kind": kind,
                            "manual_only": manual,
                            "done": done,
                            "failed": failed,
                            "in_flight": flight,
                            "total": shown,
                        }
                    )
    except Exception as exc:
        logger.warning(f"Music queue rows unavailable: {exc}")
        return {"tracks": [], "collections": [], "total": 0, "in_flight": 0}

    settled.sort(key=lambda row: row.get("updated_at") or 0.0, reverse=True)
    tracks = pending[:limit] + settled[:limit]
    return {
        "tracks": tracks,
        "collections": collections,
        "total": total,
        "in_flight": in_flight,
    }


@router.get("/music")
async def get_queue_music(request: Request) -> dict[str, Any]:
    # Separate from ``/api/queue`` on purpose: that endpoint stays a list of
    # torrents, so nothing that addresses a daemon id has to learn that a
    # track might turn up in it.
    cfg = request.app.state.cfg
    return await fetch_music_queue(
        cfg, coordinator=getattr(request.app.state, "music_jobs", None)
    )


class MusicRetryRequest(BaseModel):
    """What to retry: one single job by ``key``, watch tracks by scope."""

    watch_id: int | None = None
    match_key: str = ""
    key: str = ""


@router.post("/music/retry")
async def retry_music_queue(request: Request, body: MusicRetryRequest) -> dict[str, Any]:
    """Re-enter failed music work into the Queued -> Fetching lifecycle.

    A single-track job is retried by its in-memory ``key``; watch rows are
    requeued by scope (one track, one collection, or everything failed) and
    their collections are swept again so the requeued rows are fetched.  No
    file is ever deleted here: a retry only ever adds work.
    """
    cfg = request.app.state.cfg
    coordinator = getattr(request.app.state, "music_jobs", None)
    if body.key:
        if not body.key.startswith("single:"):
            raise HTTPException(status_code=400, detail="unknown music queue key")
        if coordinator is None:
            raise HTTPException(status_code=404, detail="no such single-track job")
        job = coordinator.single(body.key)
        if job is None:
            raise HTTPException(status_code=404, detail="no such single-track job")
        if coordinator.retry_single(job) is None:
            raise HTTPException(status_code=409, detail="the server is shutting down")
        logger.info(f"Retrying single-track music job {body.key}")
        return {"status": "retrying", "key": body.key}

    target_watch_id = body.watch_id
    target_match_key = body.match_key
    # Accept both bare match_key (with watch_id) and composite "<watch_id>:<match_key>".
    if target_match_key and target_watch_id is None and ":" in target_match_key:
        prefix, _, rest = target_match_key.partition(":")
        if prefix.isdigit() and rest:
            target_watch_id = int(prefix)
            target_match_key = rest

    scope_ids: list[int] = []
    requeued = 0
    with _db(cfg) as db:
        if target_watch_id is not None:
            watch = db.music_watch(int(target_watch_id))
            if watch is None:
                raise HTTPException(
                    status_code=404, detail=f"No playlist watch with id {target_watch_id}"
                )
            if not watch["enabled"] and not watch.get("manual_only"):
                raise HTTPException(
                    status_code=409,
                    detail="this watch is switched off: turn it on before retrying",
                )
            scope_ids = [int(target_watch_id)]
        elif target_match_key:
            # A bare track retry: find the collection that owns the row so the
            # sweep that refetches it is the right one.
            for watch in db.list_music_watches(include_manual=True):
                if db.find_music_watch_track(int(watch["id"]), match_key=target_match_key):
                    if not watch["enabled"] and not watch.get("manual_only"):
                        raise HTTPException(
                            status_code=409,
                            detail="this watch is switched off: turn it on before retrying",
                        )
                    scope_ids = [int(watch["id"])]
                    target_watch_id = scope_ids[0]
                    break
            if not scope_ids:
                return {"status": "retrying", "requeued": 0, "watch_ids": []}
        else:
            # Global retry skips frozen real watches so their rows never sit
            # stranded in Queued while disabled.
            scope_ids = [
                int(watch["id"])
                for watch in db.list_music_watches(include_manual=True)
                if watch["enabled"] or watch.get("manual_only")
            ]

        if target_watch_id is not None or target_match_key:
            requeued = db.requeue_failed_music_tracks(
                watch_id=target_watch_id, match_key=target_match_key
            )
            active_scopes = scope_ids if requeued else []
        else:
            active_scopes = []
            for wid in scope_ids:
                moved = db.requeue_failed_music_tracks(watch_id=wid)
                if moved:
                    requeued += moved
                    active_scopes.append(wid)
    if requeued and coordinator is not None:
        for watch_id in active_scopes:
            coordinator.enqueue_retry(watch_id)
    logger.info(
        f"Music retry requeued {requeued} track(s) in {len(active_scopes)} collection(s)"
    )
    return {"status": "retrying", "requeued": requeued, "watch_ids": active_scopes}


class MusicClearRequest(BaseModel):
    """Scope of a "Clear done": one collection, or every settled row."""

    watch_id: int | None = None


@router.post("/music/clear")
async def clear_music_queue(request: Request, body: MusicClearRequest) -> dict[str, Any]:
    """Dismiss settled music rows from the Queue view.

    A view operation, never a library one: hidden rows keep their membership,
    paths, files and M3U exports, and in-flight rows are never hidden.  The
    in-memory single-track jobs are forgotten the same way once settled.
    """
    cfg = request.app.state.cfg
    with _db(cfg) as db:
        hidden = db.hide_settled_music_queue_tracks(watch_id=body.watch_id)
    coordinator = getattr(request.app.state, "music_jobs", None)
    forgotten = coordinator.forget_settled_singles() if coordinator is not None else 0
    logger.info(f"Music queue clear: {hidden} row(s) hidden, {forgotten} single job(s) forgotten")
    return {"status": "cleared", "hidden": hidden, "singles_forgotten": forgotten}


@router.post("/{torrent_id}/pause")
async def pause_torrent(request: Request, torrent_id: str) -> dict[str, str]:
    cfg = request.app.state.cfg
    cid = _coerce_tid(torrent_id)
    try:
        rpc = _get_rpc(cfg)
        logger.info(f"Pausing torrent {cid}")
        await rpc.stop(cid)
        return {"status": "paused", "id": str(torrent_id)}
    except Exception as e:
        logger.error(f"Failed to pause torrent {cid}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to pause torrent: {e}") from e


@router.post("/{torrent_id}/resume")
async def resume_torrent(request: Request, torrent_id: str) -> dict[str, str]:
    cfg = request.app.state.cfg
    cid = _coerce_tid(torrent_id)
    try:
        rpc = _get_rpc(cfg)
        logger.info(f"Resuming torrent {cid}")
        await rpc.start(cid)
        return {"status": "resumed", "id": str(torrent_id)}
    except Exception as e:
        logger.error(f"Failed to resume torrent {cid}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to resume torrent: {e}") from e


@router.post("/{torrent_id}/delete")
@router.delete("/{torrent_id}")
async def delete_torrent(
    request: Request, torrent_id: str, body: DeleteConfirmation | None = None
) -> dict[str, Any]:
    """Remove a queue item: torrent, downloaded files, and local queue state.

    R1.1/R1.2 require the files to go too, so the call must carry an explicit
    JSON confirmation: a cross-site HTML form post (which cannot set
    `Content-Type: application/json`) is rejected before anything is deleted.
    """
    if body is None or not body.confirm:
        raise HTTPException(
            status_code=422,
            detail="Removal deletes the downloaded files: resend with {\"confirm\": true}.",
        )
    cfg = request.app.state.cfg
    logger.info(f"Removing torrent {torrent_id} and its downloaded files")
    try:
        result = await remove_download_and_files(str(torrent_id), cfg)
        if result.get("ambiguous"):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"'{torrent_id}' matches {len(result.get('candidates') or [])} downloads; "
                    "use the full infohash."
                ),
            )
        logger.info(
            f"Removed torrent {torrent_id} "
            f"[infohash={str(result['infohash'])[:12]}, "
            f"files={len(result['deleted_paths'])}, "
            f"torrent_removed={result['torrent_removed']}, "
            f"rpc_error={result['rpc_error']}]"
        )
        return {
            "status": "deleted",
            "id": str(torrent_id),
            "infohash": str(result["infohash"]),
            "torrent_removed": str(result["torrent_removed"]).lower(),
            "files_removed": str(len(result["deleted_paths"])),
            "rpc_error": str(result["rpc_error"] or ""),
        }
    except Exception as e:
        logger.error(f"Failed to remove torrent {torrent_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to remove torrent: {e}") from e


@router.post("/{torrent_id}/priority/up")
async def priority_up(request: Request, torrent_id: str) -> dict[str, str]:
    cfg = request.app.state.cfg
    cid = _coerce_tid(torrent_id)
    try:
        rpc = _get_rpc(cfg)
        logger.info(f"Moving torrent {cid} up in queue")
        await rpc.queue_move_up(cid)
        return {"status": "moved_up", "id": str(torrent_id)}
    except Exception as e:
        logger.error(f"Failed to move torrent {cid} up: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to move torrent up: {e}") from e


@router.post("/{torrent_id}/priority/down")
async def priority_down(request: Request, torrent_id: str) -> dict[str, str]:
    cfg = request.app.state.cfg
    cid = _coerce_tid(torrent_id)
    try:
        rpc = _get_rpc(cfg)
        logger.info(f"Moving torrent {cid} down in queue")
        await rpc.queue_move_down(cid)
        return {"status": "moved_down", "id": str(torrent_id)}
    except Exception as e:
        logger.error(f"Failed to move torrent {cid} down: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to move torrent down: {e}") from e


class DownloadReleaseRequest(BaseModel):
    indexer: str
    title: str
    infohash: str
    magnet: str
    media_type: str
    seeds: int = 0
    peers: int = 0
    size_bytes: int = 0
    resolution: str | None = None
    codec: str | None = None
    source: str | None = None
    is_pack: bool = False
    display_title: str | None = None
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    imdb_id: str | None = None
    tmdb_id: int | None = None
    force: bool = False

    @model_validator(mode="before")
    @classmethod
    def normalize_identifiers(cls, data: Any) -> Any:
        if isinstance(data, dict):
            raw_tmdb = data.get("tmdb_id")
            raw_imdb = data.get("imdb_id")
            # If tmdb_id was passed an IMDb format string (e.g. "tt1302011")
            if isinstance(raw_tmdb, str) and raw_tmdb.startswith("tt"):
                if not raw_imdb:
                    data["imdb_id"] = raw_tmdb
                data["tmdb_id"] = None
            elif raw_tmdb is not None:
                try:
                    data["tmdb_id"] = int(raw_tmdb)
                except (ValueError, TypeError):
                    data["tmdb_id"] = None
        return data


@router.post("/download/release")
async def download_release(request: Request, body: DownloadReleaseRequest) -> dict[str, Any]:
    cfg = request.app.state.cfg
    mtype = MediaType.MOVIE if body.media_type == "movie" else MediaType.TV
    release = Release(
        indexer=body.indexer,
        title=body.title,
        infohash=body.infohash,
        magnet=body.magnet,
        media_type=mtype,
        seeds=body.seeds,
        peers=body.peers,
        size_bytes=body.size_bytes,
        resolution=body.resolution,
        codec=body.codec,
        source=body.source,
        is_pack=body.is_pack,
        year=body.year,
        season=body.season,
        episode=body.episode,
        imdb_id=body.imdb_id,
        tmdb_id=body.tmdb_id,
    )
    logger.info(
        f"Queuing release for download: '{body.title}' ({body.indexer}) "
        f"[hash={body.infohash[:8]}..., type={body.media_type}, "
        f"year={body.year}, imdb={body.imdb_id}, tmdb={body.tmdb_id}]"
    )
    if not body.force:
        # R3.2: warn instead of silently downloading something already in downloads/.
        try:
            display = body.display_title or body.title
            availability = await asyncio.to_thread(
                check_media_availability,
                cfg,
                media_type=body.media_type,
                title=display,
                year=body.year,
                imdb_id=body.imdb_id,
                tmdb_id=body.tmdb_id,
                season=body.season,
                episode=body.episode,
            )
        except Exception as e:
            logger.debug(f"Availability check failed for '{body.title}': {e}")
            availability = {}
        if availability.get("in_library"):
            label = body.display_title or body.title
            detail = (
                f"Already in Library — '{label}' is already downloaded in your library. "
                "Do you want to download it again?"
            )
            logger.info(f"Duplicate download blocked pending confirmation: '{label}'")
            raise HTTPException(status_code=409, detail=detail)
    try:
        ok, res = await enqueue_release(
            release,
            cfg,
            media_type=body.media_type,
            season=body.season,
            episode=body.episode,
            imdb_id=body.imdb_id,
            tmdb_id=body.tmdb_id,
            year=body.year,
            display_title=body.display_title,
            force=body.force,
        )
        if not ok:
            logger.error(f"Failed to enqueue release '{body.title}': {res}")
            raise HTTPException(status_code=500, detail=str(res))
        logger.info(f"Release successfully queued: {res}")
        return {"status": "queued", "result": str(res), "infohash": release.infohash}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to enqueue release '{body.title}': {e}")
        raise HTTPException(status_code=500, detail=f"Failed to enqueue release: {e}") from e


class DeleteConfirmation(BaseModel):
    """Body of a destructive queue removal; must be sent as JSON."""

    confirm: bool = False


class DownloadMagnetRequest(BaseModel):
    magnet: str


@router.post("/download/magnet")
async def download_magnet_api(request: Request, body: DownloadMagnetRequest) -> dict[str, Any]:
    cfg = request.app.state.cfg
    logger.info(f"Ingesting raw magnet URI: {body.magnet[:60]}...")
    try:
        res = await download_magnet(body.magnet, cfg)
        logger.info(f"Magnet successfully ingested: {res}")
        return {"status": "queued", "result": str(res)}
    except Exception as e:
        logger.error(f"Failed to ingest magnet: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to ingest magnet: {e}") from e


@router.post("/import")
async def trigger_import(request: Request) -> dict[str, str]:
    cfg = request.app.state.cfg
    logger.info("Triggering manual library import scan")
    try:
        from arr.pipeline import _db, _poll_and_import, _sync_rpc_state

        db = _db(cfg)
        try:
            _sync_rpc_state(cfg, db)
            count = _poll_and_import(cfg, db)
            logger.info(f"Manual import scan completed ({count} item(s) imported)")
            return {"status": "import_completed", "imported_count": str(count)}
        finally:
            db.close()
    except Exception as e:
        logger.error(f"Import failed: {e}")
        raise HTTPException(status_code=500, detail=f"Import failed: {e}") from e


_RES_PATTERNS: dict[str, re.Pattern[str]] = {
    "2160p": re.compile(r"(2160p|\b4k\b|\buhd\b)", re.I),
    "1080p": re.compile(r"1080p", re.I),
    "720p": re.compile(r"720p", re.I),
}


class DownloadAllSeasonSpec(BaseModel):
    """Target season and episode numbers for bulk Download All."""

    season_number: int = Field(ge=0)
    episodes: list[int] = Field(default_factory=list)


class DownloadAllRequest(BaseModel):
    """Profile-driven bulk download request for a TV show or Anime series."""

    title: str = Field(min_length=1)
    alt_title: str | None = None
    tmdb_id: int | None = None
    imdb_id: str | None = None
    year: int | None = None
    anime: bool = False
    seasons: list[DownloadAllSeasonSpec] = Field(default_factory=list)
    resolution: Literal["any", "2160p", "1080p", "720p"] = "1080p"
    strategy: Literal["score", "seeds", "size"] = "score"
    prefer_packs: bool = True


def _matches_resolution(release: Release, resolution: str) -> bool:
    """Return True if a release satisfies the requested resolution profile."""
    if resolution == "any":
        return True
    pattern = _RES_PATTERNS.get(resolution)
    if pattern is None:
        return True
    haystack = " ".join(
        part
        for part in (
            release.resolution or "",
            release.quality or "",
            release.title or "",
            release.raw_title or "",
        )
        if part
    )
    return bool(pattern.search(haystack))


def _score_value(scored_item: Scored | None) -> int:
    if scored_item is None:
        return 0
    raw = scored_item.score
    if isinstance(raw, dict):
        return max(
            0,
            1000 - int(raw.get("resolution_rank", 10)) * 100 + int(raw.get("seeders", 0)),
        )
    if isinstance(raw, (int, float)):
        return int(raw)
    return 0


def _pick_release(
    candidates: list[Release],
    scored: list[Scored],
    *,
    resolution: str,
    strategy: str,
    pack_only: bool = False,
    exclude_packs: bool = False,
) -> Release | None:
    """Select the highest-priority release matching resolution & strategy."""
    score_by_hash = {
        s.release.infohash.lower(): _score_value(s) for s in scored if s.rejected is None
    }
    rejected_hashes = {s.release.infohash.lower() for s in scored if s.rejected is not None}
    pool = candidates if candidates else [s.release for s in scored if s.rejected is None]

    matched: list[tuple[Release, int]] = []
    for rel in pool:
        if not (rel.magnet or rel.infohash):
            continue
        key = rel.infohash.lower()
        if key in rejected_hashes:
            continue
        if pack_only and not rel.is_pack:
            continue
        if exclude_packs and rel.is_pack:
            continue
        if not _matches_resolution(rel, resolution):
            continue
        matched.append((rel, score_by_hash.get(key, 0)))

    if not matched:
        return None

    if strategy == "seeds":
        matched.sort(key=lambda pair: (-int(pair[0].seeds), -pair[1]))
    elif strategy == "size":
        matched.sort(
            key=lambda pair: (
                int(pair[0].size_bytes) if int(pair[0].size_bytes) > 0 else (1 << 62),
                -int(pair[0].seeds),
                -pair[1],
            )
        )
    else:
        matched.sort(key=lambda pair: (-pair[1], -int(pair[0].seeds)))
    return matched[0][0]


def _episode_exists(
    snap: Any,
    cfg: Any,
    body: DownloadAllRequest,
    *,
    season_num: int,
    episode_num: int | None,
) -> bool:
    """Check whether a season/episode is already in library or actively queued."""
    titles = [body.title]
    if body.alt_title and body.alt_title.strip() and body.alt_title != body.title:
        titles.append(body.alt_title)

    for candidate_title in titles:
        if snap is not None:
            avail = snap.availability(
                media_type="tv",
                title=candidate_title,
                year=body.year,
                imdb_id=body.imdb_id,
                tmdb_id=body.tmdb_id,
                season=season_num,
                episode=episode_num,
            )
        else:
            avail = check_media_availability(
                cfg,
                media_type="tv",
                title=candidate_title,
                year=body.year,
                imdb_id=body.imdb_id,
                tmdb_id=body.tmdb_id,
                season=season_num,
                episode=episode_num,
            )
        if avail.get("in_library") or avail.get("status") == "queued":
            return True
    return False


async def _try_enqueue(
    rel: Release,
    cfg: Any,
    body: DownloadAllRequest,
    *,
    season_num: int,
    episode_num: int | None,
    seen_hashes: set[str],
    queued: list[dict[str, Any]],
) -> bool:
    """Enqueue a chosen release once, guarding duplicate hashes in the same batch."""
    h = rel.infohash.lower()
    if h and h in seen_hashes:
        return True
    ok, _msg = await enqueue_release(
        rel,
        cfg,
        media_type="tv",
        season=season_num,
        episode=episode_num,
        imdb_id=body.imdb_id,
        tmdb_id=body.tmdb_id,
        year=body.year,
        display_title=body.title,
        force=True,
    )
    if not ok:
        return False
    if h:
        seen_hashes.add(h)
    queued.append(
        {
            "title": rel.title,
            "season": season_num,
            "episode": episode_num,
            "infohash": rel.infohash,
            "is_pack": bool(rel.is_pack),
            "resolution": rel.resolution or rel.quality or "",
            "seeds": int(rel.seeds),
        }
    )
    return True


@router.post("/download/all")
async def download_all_with_profile(
    request: Request, body: DownloadAllRequest
) -> dict[str, Any]:
    """Download missing seasons/episodes matching a chosen resolution & priority profile."""
    cfg = request.app.state.cfg
    cache = getattr(request.app.state, "library_cache", None)
    snap = cache.get_snapshot() if cache is not None else None

    queued: list[dict[str, Any]] = []
    not_found: list[dict[str, Any]] = []
    skipped_existing = 0
    seen_hashes: set[str] = set()

    logger.info(
        f"Download All '{body.title}': seasons={len(body.seasons)}, "
        f"res={body.resolution}, strategy={body.strategy}, prefer_packs={body.prefer_packs}"
    )

    for spec in body.seasons:
        season_num = int(spec.season_number)
        unique_eps = sorted({int(e) for e in spec.episodes if int(e) > 0})
        missing_eps: list[int] = []

        if unique_eps:
            for ep_num in unique_eps:
                exists = await asyncio.to_thread(
                    _episode_exists, snap, cfg, body, season_num=season_num, episode_num=ep_num
                )
                if exists:
                    skipped_existing += 1
                else:
                    missing_eps.append(ep_num)
            if not missing_eps:
                continue
        else:
            exists = await asyncio.to_thread(
                _episode_exists, snap, cfg, body, season_num=season_num, episode_num=None
            )
            if exists:
                skipped_existing += 1
                continue

        # Try a matching season pack first when enabled & sensible (>1 missing ep or whole season).
        pack_queued = False
        if body.prefer_packs and (not unique_eps or len(missing_eps) > 1 or len(unique_eps) == 1):
            candidates, scored, _q = await search_candidates(
                MediaType.TV,
                body.title,
                cfg,
                season=season_num,
                episode=None,
                year=body.year,
                imdb_id=body.imdb_id,
                tmdb_id=body.tmdb_id,
                title=body.title,
                season_pack=True,
                anime=body.anime,
                alt_title=body.alt_title,
            )
            chosen_pack = _pick_release(
                candidates,
                scored,
                resolution=body.resolution,
                strategy=body.strategy,
                pack_only=True,
            )
            if chosen_pack is not None:
                pack_queued = await _try_enqueue(
                    chosen_pack,
                    cfg,
                    body,
                    season_num=season_num,
                    episode_num=None,
                    seen_hashes=seen_hashes,
                    queued=queued,
                )

        if pack_queued:
            continue

        if not unique_eps:
            not_found.append({"season": season_num, "episode": None})
            continue

        # Fall back to individual missing episodes when no matching pack was found.
        for ep_num in missing_eps:
            candidates, scored, _q = await search_candidates(
                MediaType.TV,
                body.title,
                cfg,
                season=season_num,
                episode=ep_num,
                year=body.year,
                imdb_id=body.imdb_id,
                tmdb_id=body.tmdb_id,
                title=body.title,
                season_pack=False,
                exclude_packs=not body.anime,
                anime=body.anime,
                alt_title=body.alt_title,
            )
            chosen_ep = _pick_release(
                candidates,
                scored,
                resolution=body.resolution,
                strategy=body.strategy,
                pack_only=False,
                exclude_packs=not body.anime,
            )
            if chosen_ep is not None:
                ok = await _try_enqueue(
                    chosen_ep,
                    cfg,
                    body,
                    season_num=season_num,
                    episode_num=ep_num,
                    seen_hashes=seen_hashes,
                    queued=queued,
                )
                if ok:
                    continue
            not_found.append({"season": season_num, "episode": ep_num})

    if queued and cache is not None:
        try:
            await asyncio.to_thread(cache.refresh, cfg)
        except Exception as e:
            logger.debug(f"Cache refresh after download_all failed: {e}")

    return {
        "status": "ok",
        "queued": queued,
        "queued_count": len(queued),
        "skipped_existing": skipped_existing,
        "not_found": not_found,
    }
