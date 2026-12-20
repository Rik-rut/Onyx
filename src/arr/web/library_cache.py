"""In-memory snapshot cache for Onyx's media library and availability lookups.

Replaces repeated full-disk directory walks and per-card SQLite queries with
a single-pass snapshot refreshed on startup, torrent import, deletion,
track/untrack, Fix Match, and explicit Rescan requests.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from arr.config.settings import Config
from arr.db import normalize_title
from arr.importer.layout import MEDIA_EXTS
from arr.metadata.posters import PosterResolver
from arr.pipeline import _db, _library_root, _parse_title_year

_EPISODE_TAG_RE = re.compile(r"[Ss](\d{1,2})[Ee](\d{1,2})")
_QUEUED_STATES = ("queued", "added", "downloading", "completed")


def _norm_path(path: Path) -> str:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return os.path.normcase(str(resolved))


def _poster_route(kind: str, name: str) -> str:
    return f"/api/library/poster?kind={kind}&name={quote(name, safe='')}"


def _disk_space(root: Path) -> dict[str, int]:
    p = root
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        usage = shutil.disk_usage(str(p))
        return {"free_bytes": int(usage.free), "total_bytes": int(usage.total)}
    except OSError:
        return {"free_bytes": 0, "total_bytes": 0}


def _scandir_media(entry: Path) -> list[tuple[Path, int]]:
    """Fast recursive os.scandir walk returning (path, size_bytes) for media files."""
    results: list[tuple[Path, int]] = []
    stack = [entry]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        for de in entries:
            name_low = de.name.lower()
            if de.is_dir(follow_symlinks=False):
                if name_low not in ("sample", "extras") and not name_low.startswith("."):
                    stack.append(Path(de.path))
                continue
            if not de.is_file(follow_symlinks=False):
                continue
            dot = name_low.rfind(".")
            if dot == -1 or name_low[dot:] not in MEDIA_EXTS:
                continue
            try:
                sz = de.stat(follow_symlinks=False).st_size
            except OSError:
                sz = 0
            results.append((Path(de.path), sz))
    results.sort(key=lambda pair: str(pair[0]))
    return results


def _scan_dir_media(entry: Path) -> tuple[int, float, str]:
    """Single-pass stat summary for a movie folder."""
    files = _scandir_media(entry)
    if not files:
        return 0, 0.0, ""
    total_bytes = 0
    max_size = -1
    main_ext = ""
    for f, sz in files:
        total_bytes += sz
        if sz > max_size:
            max_size = sz
            main_ext = f.suffix.lower()
    return len(files), total_bytes / (1024 * 1024), main_ext


@dataclass(frozen=True)
class LibrarySnapshot:
    movies: list[dict[str, Any]]
    shows: list[dict[str, Any]]
    movie_infohashes: dict[str, set[str]]
    show_infohashes: dict[str, set[str]]
    movie_by_norm: dict[str, dict[str, Any]]
    movie_by_norm_year: dict[tuple[str, int], dict[str, Any]]
    movie_by_imdb: dict[str, dict[str, Any]]
    movie_paths: dict[str, str]
    show_by_norm: dict[str, dict[str, Any]]
    show_by_tmdb: dict[int, dict[str, Any]]
    show_episodes_by_norm: dict[str, dict[int, list[int]]]
    show_episode_paths: dict[str, dict[tuple[int, int], str]]
    queued_movies: set[str]
    queued_movie_imdbs: set[str]
    queued_tv: dict[str, list[dict[str, Any]]]
    monitored_by_norm: dict[str, dict[str, Any]]
    monitored_by_tmdb: dict[int, dict[str, Any]]
    disk_space: dict[str, int]
    built_at: float
    sync_stats: dict[str, int] = field(default_factory=dict)

    def with_live_torrents(
        self, live: dict[str, dict[str, Any]] | None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return (movies, shows) lists with `seeding` updated from live torrents."""
        if not live:
            return (
                [{**m, "seeding": False} for m in self.movies],
                [{**s, "seeding": False} for s in self.shows],
            )
        live_keys = set(live.keys())
        movies_out = [
            {**m, "seeding": bool(self.movie_infohashes.get(m["name"], set()) & live_keys)}
            for m in self.movies
        ]
        shows_out = [
            {**s, "seeding": bool(self.show_infohashes.get(s["name"], set()) & live_keys)}
            for s in self.shows
        ]
        return movies_out, shows_out

    def availability(
        self,
        *,
        media_type: str,
        title: str,
        year: int | None = None,
        imdb_id: str | None = None,
        tmdb_id: int | None = None,
        season: int | None = None,
        episode: int | None = None,
        alt_titles: Iterable[str] = (),
    ) -> dict[str, Any]:
        """O(1) availability check matching `check_media_availability`'s contract."""
        result: dict[str, Any] = {
            "in_library": False,
            "status": None,
            "path": None,
            "available_seasons": {},
            "monitored": False,
        }
        candidates = [title, *[t for t in alt_titles if t]]
        norms = [normalize_title(c) for c in candidates if normalize_title(c)]

        if str(media_type or "").lower() == "movie":
            hit: dict[str, Any] | None = None
            if imdb_id:
                hit = self.movie_by_imdb.get(str(imdb_id))
            if hit is None and year is not None:
                for norm in norms:
                    hit = self.movie_by_norm_year.get((norm, int(year)))
                    if hit is not None:
                        break
            if hit is None:
                for norm in norms:
                    candidate = self.movie_by_norm.get(norm)
                    if candidate is None:
                        continue
                    c_year = candidate.get("year")
                    if year is None or c_year is None or int(c_year) == int(year):
                        hit = candidate
                        break
            if hit is not None:
                result.update(
                    in_library=True,
                    status="available",
                    path=self.movie_paths.get(hit["name"]) or hit.get("path"),
                )
                return result
            if (imdb_id and str(imdb_id) in self.queued_movie_imdbs) or any(
                norm in self.queued_movies for norm in norms
            ):
                result["status"] = "queued"
            return result

        # TV / Series / Anime
        seasons: dict[int, list[int]] = {}
        ep_paths: dict[tuple[int, int], str] = {}
        matched_norm = ""
        lookup_norms = list(norms)
        if tmdb_id is not None and int(tmdb_id) in self.show_by_tmdb:
            tmdb_show = self.show_by_tmdb[int(tmdb_id)]
            tmdb_norm = normalize_title(tmdb_show.get("title"))
            if tmdb_norm and tmdb_norm not in lookup_norms:
                lookup_norms.insert(0, tmdb_norm)
        for norm in lookup_norms:
            if norm in self.show_episodes_by_norm:
                seasons = self.show_episodes_by_norm[norm]
                ep_paths = self.show_episode_paths.get(norm, {})
                matched_norm = norm
                break
        row = self.monitored_by_tmdb.get(int(tmdb_id)) if tmdb_id is not None else None
        if row is None:
            for norm in norms:
                row = self.monitored_by_norm.get(norm)
                if row is not None:
                    break
        queued: list[dict[str, Any]] = []
        for norm in norms:
            if norm in self.queued_tv:
                queued = self.queued_tv[norm]
                break
        if not matched_norm and norms:
            matched_norm = norms[0]

        result["available_seasons"] = {str(s): list(eps) for s, eps in sorted(seasons.items())}
        result["monitored"] = row is not None

        if season is not None and episode is not None:
            episode_on_disk = int(episode) in seasons.get(int(season), [])
            if episode_on_disk:
                result.update(
                    in_library=True,
                    status="available",
                    path=ep_paths.get((int(season), int(episode)), ""),
                )
            elif any(
                int(r.get("season") or 0) == int(season)
                and (r.get("episode") is None or int(r.get("episode") or 0) == int(episode))
                for r in queued
            ):
                result["status"] = "queued"
            elif row is not None:
                result["status"] = "monitored"
            elif seasons.get(int(season)):
                result["status"] = "partial"
            return result

        if season is not None:
            on_disk_season = bool(seasons.get(int(season)))
            if on_disk_season:
                result["in_library"] = True
                result["status"] = "partial" if row is not None else "available"
            elif any(int(r.get("season") or 0) == int(season) for r in queued):
                result["status"] = "queued"
            elif row is not None:
                result["status"] = "monitored"
            return result

        if seasons:
            result["in_library"] = True
            result["status"] = "partial" if row is not None else "available"
        elif queued:
            result["status"] = "queued"
        elif row is not None:
            result["status"] = "monitored"
        return result


def build_snapshot(
    cfg: Config,
    *,
    live_torrents: dict[str, dict[str, Any]] | None = None,
    sync_stats: dict[str, int] | None = None,
) -> LibrarySnapshot:
    """Scan movies/ and tv-shows/ in one pass and assemble an immutable LibrarySnapshot."""
    lib_root = _library_root(cfg)
    movies_dir = lib_root / "movies"
    tv_dir = lib_root / "tv-shows"
    resolver = PosterResolver(cfg)

    db = _db(cfg)
    try:
        downloads = db.list_downloads()
        monitored_rows = db.list_monitored()
        list_matches = getattr(db, "list_library_matches", None)
        matches_rows = list_matches() if callable(list_matches) else []
        episodes_by_tmdb: dict[int, list[dict[str, Any]]] = {}
        for m in monitored_rows:
            tid = int(m["tmdb_id"])
            episodes_by_tmdb[tid] = db.episodes_for_series(tid)
    finally:
        db.close()

    manual_matches: dict[tuple[str, str], dict[str, Any]] = {
        (str(r.get("kind") or ""), str(r.get("entry_name") or "")): r for r in matches_rows
    }

    # Pre-index download records and excluded raw content paths in O(downloads).
    excluded_paths: list[Path] = []
    rec_with_paths: list[tuple[dict[str, Any], list[str]]] = []
    queued_movies: set[str] = set()
    queued_movie_imdbs: set[str] = set()
    queued_tv: dict[str, list[dict[str, Any]]] = {}
    imported_movies: dict[str, dict[str, Any]] = {}
    imported_movie_imdbs: dict[str, dict[str, Any]] = {}

    for rec in downloads:
        cp = rec.get("content_path")
        dp = rec.get("destination_path")
        norm_paths: list[str] = []
        if dp:
            norm_paths.append(_norm_path(Path(str(dp))))
        if cp:
            norm_paths.append(_norm_path(Path(str(cp))))
        rec_with_paths.append((rec, norm_paths))

        if cp and dp:
            try:
                cp_path = Path(str(cp)).resolve()
                dp_path = Path(str(dp)).resolve()
            except OSError:
                cp_path = Path(str(cp))
                dp_path = Path(str(dp))
            if cp_path != dp_path and cp_path not in dp_path.parents:
                excluded_paths.append(cp_path)

        mtype = str(rec.get("media_type") or "")
        state = str(rec.get("state") or "")
        r_norm = normalize_title(rec.get("title"))
        if mtype == "movie":
            if state in _QUEUED_STATES:
                if r_norm:
                    queued_movies.add(r_norm)
                if rec.get("imdb_id"):
                    queued_movie_imdbs.add(str(rec["imdb_id"]))
            elif state == "imported":
                if r_norm and r_norm not in imported_movies:
                    imported_movies[r_norm] = rec
                if rec.get("imdb_id"):
                    imported_movie_imdbs[str(rec["imdb_id"])] = rec
        elif mtype == "tv" and state in _QUEUED_STATES and r_norm:
            queued_tv.setdefault(r_norm, []).append(rec)

    def _is_raw(entry: Path) -> bool:
        if entry.name == ".incomplete":
            return True
        if not excluded_paths:
            return False
        try:
            resolved = entry.resolve()
        except OSError:
            resolved = entry
        is_dir = entry.is_dir()
        for cp_path in excluded_paths:
            if resolved == cp_path or cp_path in resolved.parents:
                return True
            if is_dir and cp_path.parent == resolved:
                return True
        return False

    def _hashes_under(entry_norm: str) -> tuple[set[str], str | None]:
        hashes: set[str] = set()
        imdb_found: str | None = None
        prefix = entry_norm + os.sep
        for rec, norm_paths in rec_with_paths:
            if any(p == entry_norm or p.startswith(prefix) for p in norm_paths):
                if rec.get("infohash"):
                    hashes.add(str(rec["infohash"]).lower())
                if not imdb_found and rec.get("imdb_id"):
                    imdb_found = str(rec["imdb_id"])
        return hashes, imdb_found

    monitored_by_norm: dict[str, dict[str, Any]] = {}
    monitored_by_tmdb: dict[int, dict[str, Any]] = {}
    for row in monitored_rows:
        tid = int(row.get("tmdb_id") or 0)
        if tid:
            monitored_by_tmdb[tid] = row
        norm = normalize_title(row.get("title"))
        if norm:
            monitored_by_norm[norm] = row

    def _years_compatible(y1: int | None, y2: int | None) -> bool:
        return y1 is None or y2 is None or int(y1) == int(y2)

    def _merge_ep_maps(
        target_eps: dict[int, list[int]],
        target_paths: dict[tuple[int, int], str],
        src_eps: dict[int, list[int]],
        src_paths: dict[tuple[int, int], str],
    ) -> None:
        for s_num, eps in src_eps.items():
            bucket = target_eps.setdefault(s_num, [])
            for e_num in eps:
                if e_num not in bucket:
                    bucket.append(e_num)
            bucket.sort()
        for key, val in src_paths.items():
            target_paths.setdefault(key, val)

    # --- Scan movies/ ---
    movies: list[dict[str, Any]] = []
    movie_infohashes: dict[str, set[str]] = {}
    movie_by_norm: dict[str, dict[str, Any]] = {}
    movie_by_norm_year: dict[tuple[str, int], dict[str, Any]] = {}
    movie_by_imdb: dict[str, dict[str, Any]] = {}
    movie_paths: dict[str, str] = {}
    live_keys = set((live_torrents or {}).keys())

    if movies_dir.is_dir():
        try:
            entries = sorted(os.scandir(movies_dir), key=lambda d: d.name)
        except OSError:
            entries = []
        for de in entries:
            entry = Path(de.path)
            if _is_raw(entry):
                continue
            if de.is_dir():
                file_count, size_mb, primary_ext = _scan_dir_media(entry)
                if file_count == 0:
                    continue
                raw_name = entry.name
            elif de.is_file() and entry.suffix.lower() in MEDIA_EXTS:
                try:
                    sz = de.stat().st_size
                except OSError:
                    sz = 0
                file_count, size_mb, primary_ext = 1, sz / (1024 * 1024), entry.suffix.lower()
                raw_name = entry.stem
            else:
                continue

            parsed_title, parsed_year = _parse_title_year(raw_name)
            title = parsed_title or entry.name
            year = parsed_year
            hashes, imdb_id = _hashes_under(_norm_path(entry))
            manual = manual_matches.get(("movie", entry.name))
            if manual:
                if manual.get("external_id"):
                    imdb_id = str(manual["external_id"])
                if manual.get("title"):
                    title = str(manual["title"])
                if manual.get("year") is not None:
                    year = int(manual["year"])

            cached_poster = (
                (str(manual["poster"]) if manual and manual.get("poster") else None)
                or resolver.peek_cached("movie", title, year, imdb_id)
            )
            item = {
                "name": entry.name,
                "title": title,
                "year": year,
                "path": str(entry),
                "file_count": file_count,
                "size_mb": round(size_mb, 1),
                "primary_ext": primary_ext,
                "imdb_id": imdb_id,
                "seeding": bool(hashes & live_keys),
                "poster": cached_poster or _poster_route("movie", entry.name),
            }

            # Deduplicate same movie (e.g. `Inception` beside `Inception (2010)`).
            item_norms = {k for k in (normalize_title(title), normalize_title(parsed_title)) if k}
            existing_movie: dict[str, Any] | None = None
            if imdb_id and imdb_id in movie_by_imdb:
                existing_movie = movie_by_imdb[imdb_id]
            else:
                for cand in movies:
                    cand_norm = normalize_title(cand.get("title"))
                    if cand_norm in item_norms and _years_compatible(cand.get("year"), year):
                        existing_movie = cand
                        break

            if existing_movie is not None:
                old_name = str(existing_movie["name"])
                combined_hashes = set(movie_infohashes.get(old_name, set())) | hashes
                # Prefer the year-tagged or larger/IMDb-linked entry as canonical.
                item_size = round(size_mb, 1)
                existing_size = float(existing_movie.get("size_mb") or 0)
                prefer_new = (
                    (year is not None and existing_movie.get("year") is None)
                    or (
                        _years_compatible(existing_movie.get("year"), year)
                        and (year is not None) == (existing_movie.get("year") is not None)
                        and item_size > existing_size
                    )
                )
                if prefer_new:
                    movie_infohashes.pop(old_name, None)
                    movie_paths.pop(old_name, None)
                    existing_movie["name"] = item["name"]
                    existing_movie["title"] = item["title"]
                    existing_movie["path"] = item["path"]
                    existing_movie["size_mb"] = item["size_mb"]
                    existing_movie["primary_ext"] = item["primary_ext"]
                    existing_movie["file_count"] = max(
                        int(existing_movie.get("file_count") or 0), file_count
                    )
                if existing_movie.get("year") is None and year is not None:
                    existing_movie["year"] = year
                if not existing_movie.get("imdb_id") and imdb_id:
                    existing_movie["imdb_id"] = imdb_id
                if cached_poster and str(existing_movie.get("poster") or "").startswith(
                    "/api/library/poster"
                ):
                    existing_movie["poster"] = cached_poster
                elif prefer_new and str(existing_movie.get("poster") or "").startswith(
                    "/api/library/poster"
                ):
                    existing_movie["poster"] = item["poster"]
                existing_movie["seeding"] = bool(combined_hashes & live_keys)
                movie_infohashes[str(existing_movie["name"])] = combined_hashes
                movie_paths[str(existing_movie["name"])] = str(existing_movie["path"])
                target_item = existing_movie
            else:
                movies.append(item)
                movie_infohashes[entry.name] = hashes
                movie_paths[entry.name] = str(entry)
                target_item = item

            target_year = target_item.get("year")
            for norm_key in item_norms:
                movie_by_norm[norm_key] = target_item
                if target_year is not None:
                    movie_by_norm_year[(norm_key, int(target_year))] = target_item
            if target_item.get("imdb_id"):
                movie_by_imdb[str(target_item["imdb_id"])] = target_item

    # Also index imported movie DB rows whose file exists outside standard folder names
    for imdb_id, rec in imported_movie_imdbs.items():
        if imdb_id not in movie_by_imdb:
            dest = rec.get("destination_path") or rec.get("content_path")
            if dest and Path(str(dest)).exists():
                movie_by_imdb[imdb_id] = {
                    "name": Path(str(dest)).name,
                    "title": rec.get("title") or "",
                    "year": rec.get("year"),
                    "path": str(dest),
                    "imdb_id": imdb_id,
                }
                movie_paths[Path(str(dest)).name] = str(dest)
    for norm_key, rec in imported_movies.items():
        if norm_key not in movie_by_norm:
            dest = rec.get("destination_path") or rec.get("content_path")
            if dest and Path(str(dest)).exists():
                movie_by_norm[norm_key] = {
                    "name": Path(str(dest)).name,
                    "title": rec.get("title") or "",
                    "year": rec.get("year"),
                    "path": str(dest),
                    "imdb_id": rec.get("imdb_id"),
                }
                movie_paths[Path(str(dest)).name] = str(dest)

    # --- Scan tv-shows/ ---
    shows: list[dict[str, Any]] = []
    show_infohashes: dict[str, set[str]] = {}
    show_by_norm: dict[str, dict[str, Any]] = {}
    show_by_tmdb: dict[int, dict[str, Any]] = {}
    show_episodes_by_norm: dict[str, dict[int, list[int]]] = {}
    show_episode_paths: dict[str, dict[tuple[int, int], str]] = {}
    show_accums: list[dict[str, Any]] = []

    if tv_dir.is_dir():
        try:
            tv_entries = sorted(os.scandir(tv_dir), key=lambda d: d.name)
        except OSError:
            tv_entries = []
        for de in tv_entries:
            if not de.is_dir():
                continue
            entry = Path(de.path)
            if _is_raw(entry):
                continue

            files = [p for p, _sz in _scandir_media(entry)]
            seasons = {p.parent.name for p in files if "season" in p.parent.name.lower()}
            parsed_title, parsed_year = _parse_title_year(entry.name)
            title = parsed_title or entry.name
            year = parsed_year

            manual = manual_matches.get(("tv", entry.name))
            manual_tmdb: int | None = None
            if manual:
                if manual.get("external_id") and str(manual["external_id"]).isdigit():
                    manual_tmdb = int(manual["external_id"])
                if manual.get("title"):
                    title = str(manual["title"])
                if manual.get("year") is not None:
                    year = int(manual["year"])

            monitored_row = (
                (monitored_by_tmdb.get(manual_tmdb) if manual_tmdb else None)
                or monitored_by_norm.get(normalize_title(title))
                or monitored_by_norm.get(normalize_title(parsed_title))
            )
            monitored_eps: set[str] = set()
            if monitored_row is not None:
                for ep in episodes_by_tmdb.get(int(monitored_row["tmdb_id"]), []):
                    if ep.get("monitored", True):
                        monitored_eps.add(f"s{int(ep['season']):02d}e{int(ep['episode']):02d}")

            present_eps: set[str] = set()
            ep_map: dict[int, list[int]] = {}
            ep_path_map: dict[tuple[int, int], str] = {}
            untagged_count = 0
            for f in files:
                ep_match = _EPISODE_TAG_RE.search(f.name)
                if not ep_match:
                    untagged_count += 1
                    continue
                s_num, e_num = int(ep_match.group(1)), int(ep_match.group(2))
                present_eps.add(f"s{s_num:02d}e{e_num:02d}")
                ep_map.setdefault(s_num, [])
                if e_num not in ep_map[s_num]:
                    ep_map[s_num].append(e_num)
                ep_path_map.setdefault((s_num, e_num), str(f))
            for s_num in ep_map:
                ep_map[s_num].sort()

            hashes, _ = _hashes_under(_norm_path(entry))
            tmdb_id = int(monitored_row["tmdb_id"]) if monitored_row else manual_tmdb
            cached_poster = (
                (str(manual["poster"]) if manual and manual.get("poster") else None)
                or resolver.peek_cached("tv", title, year, tmdb_id)
            )
            item_norms = {k for k in (normalize_title(title), normalize_title(parsed_title)) if k}

            # Deduplicate same TV show across folders (e.g. `Show` + `Show (2008)`):
            # union episodes so one folder never hides episodes present in its sibling folder.
            matched_accum: dict[str, Any] | None = None
            for acc in show_accums:
                acc_item = acc["item"]
                if tmdb_id is not None and acc_item.get("tmdb_id") == tmdb_id:
                    matched_accum = acc
                    break
                if (acc["norms"] & item_norms) and _years_compatible(acc_item.get("year"), year):
                    matched_accum = acc
                    break

            if matched_accum is not None:
                acc_item = matched_accum["item"]
                old_name = str(acc_item["name"])
                matched_accum["seasons"].update(seasons)
                matched_accum["present_eps"].update(present_eps)
                matched_accum["monitored_eps"].update(monitored_eps)
                matched_accum["hashes"].update(hashes)
                matched_accum["untagged_count"] += untagged_count
                matched_accum["norms"].update(item_norms)
                _merge_ep_maps(
                    matched_accum["ep_map"], matched_accum["ep_paths"], ep_map, ep_path_map
                )
                # Prefer the year-tagged folder (or the folder with more files) as canonical.
                prefer_new = (
                    (year is not None and acc_item.get("year") is None)
                    or (
                        (year is not None) == (acc_item.get("year") is not None)
                        and len(files) > matched_accum["primary_files"]
                    )
                )
                if prefer_new:
                    show_infohashes.pop(old_name, None)
                    acc_item["name"] = entry.name
                    acc_item["title"] = title
                    acc_item["path"] = str(entry)
                    matched_accum["primary_files"] = len(files)
                if acc_item.get("year") is None and year is not None:
                    acc_item["year"] = year
                if acc_item.get("tmdb_id") is None and tmdb_id is not None:
                    acc_item["tmdb_id"] = tmdb_id
                if monitored_row is not None and not acc_item.get("monitored"):
                    acc_item["monitored"] = True
                    acc_item["monitored_id"] = int(monitored_row["id"])
                if cached_poster and str(acc_item.get("poster") or "").startswith(
                    "/api/library/poster"
                ):
                    acc_item["poster"] = cached_poster
                elif prefer_new and str(acc_item.get("poster") or "").startswith(
                    "/api/library/poster"
                ):
                    acc_item["poster"] = cached_poster or _poster_route("tv", entry.name)

                total_ep_count = len(matched_accum["present_eps"]) + matched_accum["untagged_count"]
                if matched_accum["ep_map"]:
                    season_count = len(matched_accum["ep_map"])
                elif matched_accum["seasons"]:
                    season_count = len(matched_accum["seasons"])
                else:
                    season_count = 1 if total_ep_count else 0
                acc_item["seasons_count"] = season_count
                acc_item["episodes_count"] = total_ep_count
                acc_item["monitored_count"] = len(matched_accum["monitored_eps"])
                acc_item["missing"] = (
                    sorted(matched_accum["monitored_eps"] - matched_accum["present_eps"])
                    if matched_accum["monitored_eps"]
                    else []
                )
                acc_item["seeding"] = bool(matched_accum["hashes"] & live_keys)
                show_infohashes[str(acc_item["name"])] = set(matched_accum["hashes"])
                target_item = acc_item
                target_norms = matched_accum["norms"]
                target_ep_map = matched_accum["ep_map"]
                target_ep_paths = matched_accum["ep_paths"]
            else:
                missing = sorted(monitored_eps - present_eps) if monitored_eps else []
                show_item: dict[str, Any] = {
                    "name": entry.name,
                    "title": title,
                    "year": year,
                    "path": str(entry),
                    "seasons_count": len(seasons) if seasons else (1 if files else 0),
                    "episodes_count": len(files),
                    "monitored_count": len(monitored_eps),
                    "missing": missing,
                    "monitored": monitored_row is not None,
                    "monitored_id": int(monitored_row["id"]) if monitored_row else None,
                    "tmdb_id": tmdb_id,
                    "seeding": bool(hashes & live_keys),
                    "poster": cached_poster or _poster_route("tv", entry.name),
                }
                shows.append(show_item)
                show_infohashes[entry.name] = set(hashes)
                acc = {
                    "item": show_item,
                    "seasons": set(seasons),
                    "present_eps": set(present_eps),
                    "monitored_eps": set(monitored_eps),
                    "hashes": set(hashes),
                    "untagged_count": untagged_count,
                    "ep_map": {k: list(v) for k, v in ep_map.items()},
                    "ep_paths": dict(ep_path_map),
                    "norms": set(item_norms),
                    "primary_files": len(files),
                }
                show_accums.append(acc)
                target_item = show_item
                target_norms = acc["norms"]
                target_ep_map = acc["ep_map"]
                target_ep_paths = acc["ep_paths"]

            for norm_key in target_norms:
                if not norm_key:
                    continue
                show_by_norm[norm_key] = target_item
                if target_ep_map:
                    _merge_ep_maps(
                        show_episodes_by_norm.setdefault(norm_key, {}),
                        show_episode_paths.setdefault(norm_key, {}),
                        target_ep_map,
                        target_ep_paths,
                    )
            if target_item.get("tmdb_id") is not None:
                show_by_tmdb[int(target_item["tmdb_id"])] = target_item

    return LibrarySnapshot(
        movies=movies,
        shows=shows,
        movie_infohashes=movie_infohashes,
        show_infohashes=show_infohashes,
        movie_by_norm=movie_by_norm,
        movie_by_norm_year=movie_by_norm_year,
        movie_by_imdb=movie_by_imdb,
        movie_paths=movie_paths,
        show_by_norm=show_by_norm,
        show_by_tmdb=show_by_tmdb,
        show_episodes_by_norm=show_episodes_by_norm,
        show_episode_paths=show_episode_paths,
        queued_movies=queued_movies,
        queued_movie_imdbs=queued_movie_imdbs,
        queued_tv=queued_tv,
        monitored_by_norm=monitored_by_norm,
        monitored_by_tmdb=monitored_by_tmdb,
        disk_space=_disk_space(lib_root),
        built_at=time.time(),
        sync_stats=dict(sync_stats or {}),
    )


class LibraryCache:
    """Thread-safe container around the active LibrarySnapshot and sync status."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshot: LibrarySnapshot | None = None
        self._syncing = False
        self._synced = False

    @property
    def syncing(self) -> bool:
        with self._lock:
            return self._syncing

    @property
    def synced(self) -> bool:
        with self._lock:
            return self._synced

    def set_syncing(self, value: bool) -> None:
        with self._lock:
            self._syncing = value

    def mark_synced(self) -> None:
        with self._lock:
            self._synced = True

    def get_snapshot(self) -> LibrarySnapshot | None:
        with self._lock:
            return self._snapshot

    def refresh(
        self,
        cfg: Config,
        *,
        live_torrents: dict[str, dict[str, Any]] | None = None,
        sync_stats: dict[str, int] | None = None,
    ) -> LibrarySnapshot:
        snap = build_snapshot(cfg, live_torrents=live_torrents, sync_stats=sync_stats)
        with self._lock:
            self._snapshot = snap
        return snap

    def remove_entry(self, kind: str, name: str, lib_root: Path) -> LibrarySnapshot | None:
        """O(1) incremental snapshot update after deleting a movie or TV show.

        Avoids re-walking the entire movies/ and tv-shows/ disk trees when a
        single library title was just deleted.
        """
        with self._lock:
            snap = self._snapshot
            if snap is None:
                return None
            if kind == "movie":
                movies = [m for m in snap.movies if m.get("name") != name]
                movie_infohashes = {
                    k: v for k, v in snap.movie_infohashes.items() if k != name
                }
                movie_paths = {k: v for k, v in snap.movie_paths.items() if k != name}
                movie_by_norm = {
                    k: v for k, v in snap.movie_by_norm.items() if v.get("name") != name
                }
                movie_by_norm_year = {
                    k: v for k, v in snap.movie_by_norm_year.items() if v.get("name") != name
                }
                movie_by_imdb = {
                    k: v for k, v in snap.movie_by_imdb.items() if v.get("name") != name
                }
                updated = LibrarySnapshot(
                    movies=movies,
                    shows=snap.shows,
                    movie_infohashes=movie_infohashes,
                    show_infohashes=snap.show_infohashes,
                    movie_by_norm=movie_by_norm,
                    movie_by_norm_year=movie_by_norm_year,
                    movie_by_imdb=movie_by_imdb,
                    movie_paths=movie_paths,
                    show_by_norm=snap.show_by_norm,
                    show_by_tmdb=snap.show_by_tmdb,
                    show_episodes_by_norm=snap.show_episodes_by_norm,
                    show_episode_paths=snap.show_episode_paths,
                    queued_movies=snap.queued_movies,
                    queued_movie_imdbs=snap.queued_movie_imdbs,
                    queued_tv=snap.queued_tv,
                    monitored_by_norm=snap.monitored_by_norm,
                    monitored_by_tmdb=snap.monitored_by_tmdb,
                    disk_space=_disk_space(lib_root),
                    built_at=time.time(),
                    sync_stats=snap.sync_stats,
                )
            else:
                removed_shows = [s for s in snap.shows if s.get("name") == name]
                shows = [s for s in snap.shows if s.get("name") != name]
                removed_norms = {
                    k for k, v in snap.show_by_norm.items() if v.get("name") == name
                }
                removed_tmdbs = {
                    int(s["tmdb_id"]) for s in removed_shows if s.get("tmdb_id") is not None
                }
                updated = LibrarySnapshot(
                    movies=snap.movies,
                    shows=shows,
                    movie_infohashes=snap.movie_infohashes,
                    show_infohashes={
                        k: v for k, v in snap.show_infohashes.items() if k != name
                    },
                    movie_by_norm=snap.movie_by_norm,
                    movie_by_norm_year=snap.movie_by_norm_year,
                    movie_by_imdb=snap.movie_by_imdb,
                    movie_paths=snap.movie_paths,
                    show_by_norm={
                        k: v for k, v in snap.show_by_norm.items() if k not in removed_norms
                    },
                    show_by_tmdb={
                        k: v for k, v in snap.show_by_tmdb.items() if k not in removed_tmdbs
                    },
                    show_episodes_by_norm={
                        k: v
                        for k, v in snap.show_episodes_by_norm.items()
                        if k not in removed_norms
                    },
                    show_episode_paths={
                        k: v
                        for k, v in snap.show_episode_paths.items()
                        if k not in removed_norms
                    },
                    queued_movies=snap.queued_movies,
                    queued_movie_imdbs=snap.queued_movie_imdbs,
                    queued_tv=snap.queued_tv,
                    monitored_by_norm={
                        k: v
                        for k, v in snap.monitored_by_norm.items()
                        if k not in removed_norms
                    },
                    monitored_by_tmdb={
                        k: v
                        for k, v in snap.monitored_by_tmdb.items()
                        if k not in removed_tmdbs
                    },
                    disk_space=_disk_space(lib_root),
                    built_at=time.time(),
                    sync_stats=snap.sync_stats,
                )
            self._snapshot = updated
            return updated

    def invalidate(self) -> None:
        with self._lock:
            self._snapshot = None
            self._synced = False


_REGISTRY_LOCK = threading.Lock()
_CACHES: dict[str, LibraryCache] = {}


def get_library_cache(cfg: Config) -> LibraryCache:
    key = _norm_path(_library_root(cfg))
    with _REGISTRY_LOCK:
        cache = _CACHES.get(key)
        if cache is None:
            cache = LibraryCache()
            _CACHES[key] = cache
        return cache
