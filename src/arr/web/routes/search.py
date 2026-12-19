from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi import Query as FastQuery
from pydantic import BeforeValidator

from arr.core.models import MediaType, Release
from arr.core.parsing import Scored, explain
from arr.log import get_logger
from arr.metadata.imdb import ImdbClient
from arr.metadata.tvmaze import TvmazeClient
from arr.pipeline import check_media_availability, search_candidates

logger = get_logger("search")
router = APIRouter(prefix="/api", tags=["search"])


def _blank_to_none(value: Any) -> Any:
    """The UI sends `key=` for empty fields; an empty query value means "not given"."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


OptionalInt = Annotated[int | None, BeforeValidator(_blank_to_none)]
OptionalText = Annotated[str | None, BeforeValidator(_blank_to_none)]


def _imdb_like(value: Any) -> str | None:
    text = str(value or "")
    return text if text.startswith("tt") else None


def annotate_availability(
    cfg: Any,
    items: list[dict[str, Any]],
    media_type: str,
    snapshot: Any = None,
) -> list[dict[str, Any]]:
    """Attach `in_library` / `library_status` to search or discover results (R3.2)."""
    if snapshot is None:
        from arr.web.library_cache import get_library_cache

        snapshot = get_library_cache(cfg).get_snapshot()

    out: list[dict[str, Any]] = []
    for item in items:
        enriched = dict(item)
        title = str(item.get("title") or item.get("name") or "")
        alt = str(item.get("romaji_title") or "")
        alt_titles = (alt,) if alt and alt != title else ()
        item_kind = str(item.get("media_type") or media_type)
        tmdb_id = item.get("id") if item_kind == "tv" else item.get("tmdb_id")
        imdb_id = _imdb_like(item.get("imdb_id")) or _imdb_like(item.get("id"))
        try:
            if snapshot is not None:
                avail = snapshot.availability(
                    media_type=item_kind,
                    title=title,
                    year=item.get("year"),
                    imdb_id=imdb_id,
                    tmdb_id=int(tmdb_id) if isinstance(tmdb_id, int) else None,
                    alt_titles=alt_titles,
                )
            else:
                avail = check_media_availability(
                    cfg,
                    media_type=item_kind,
                    title=title,
                    year=item.get("year"),
                    imdb_id=imdb_id,
                    tmdb_id=int(tmdb_id) if isinstance(tmdb_id, int) else None,
                )
        except Exception as e:
            logger.debug(f"Availability check failed for '{title}': {e}")
            avail = {}
        enriched["in_library"] = bool(avail.get("in_library"))
        enriched["library_status"] = avail.get("status")
        enriched["available_seasons"] = avail.get("available_seasons") or {}
        enriched["monitored"] = bool(avail.get("monitored"))
        out.append(enriched)
    return out


def _season_label(r: Release) -> str | None:
    """S/E coverage of a release name: S02E05, S02, S01-S05, or EP045."""
    if r.season is not None and r.episode is not None:
        return f"S{r.season:02d}E{r.episode:02d}"
    seasons = sorted({s for s in (r.seasons or []) if isinstance(s, int)})
    if not seasons and r.season is not None:
        seasons = [r.season]
    if seasons:
        if len(seasons) == 1:
            return f"S{seasons[0]:02d}"
        return f"S{seasons[0]:02d}-S{seasons[-1]:02d}"
    if r.episode is not None:
        # Anime releases number episodes globally without season tokens
        # ("Demon Slayer -Kimetsu no Yaiba- 045 [...]").
        return f"EP{r.episode:03d}"
    return None


def _release_row(r: Release, s: Scored | None) -> dict[str, Any]:
    """Endpoint row for a ranked release: score, coverage, and raw name."""
    if s is not None and isinstance(s.score, dict):
        score_val = max(
            0,
            1000 - s.score.get("resolution_rank", 10) * 100 + s.score.get("seeders", 0),
        )
    elif s is not None and isinstance(s.score, (int, float)):
        score_val = s.score
    else:
        score_val = 0
    reasons: list[str] = []
    if s is not None:
        try:
            reasons = [explain([s])]
        except Exception:
            reasons = [f"Score: {score_val}"]
    return {
        "indexer": r.indexer,
        "title": r.title,
        "raw_title": r.raw_title or None,
        "infohash": r.infohash,
        "magnet": r.magnet,
        "seeds": r.seeds,
        "peers": r.peers,
        "size_bytes": r.size_bytes,
        "resolution": r.resolution or r.quality,
        "codec": r.codec,
        "source": r.source,
        "score": score_val,
        "is_pack": r.is_pack,
        "season": r.season,
        "episode": r.episode,
        "seasons": r.seasons,
        "season_label": _season_label(r),
        "reasons": reasons,
    }


@router.get("/search/movies")
async def search_movies(
    request: Request, q: str = FastQuery(..., min_length=1)
) -> list[dict[str, Any]]:
    cfg = request.app.state.cfg
    imdb = ImdbClient(cfg)
    logger.info(f"Searching movies (IMDb): '{q}'")
    try:
        results = await asyncio.to_thread(imdb.search_movies, q)
        # The unified search page splits results by media type; TV-typed IMDb
        # suggestions must not leak into the Movies section.
        results = [
            r for r in results
            if "tv" not in str(r.get("type") or "").lower()
        ]
        logger.info(f"Found {len(results)} movie result(s) for '{q}'")
        return await asyncio.to_thread(annotate_availability, cfg, results, "movie")
    except Exception as e:
        logger.error(f"Movie search failed for '{q}': {e}")
        raise HTTPException(status_code=500, detail=f"Search failed: {e}") from e


@router.get("/search/tv")
async def search_tv(
    request: Request, q: str = FastQuery(..., min_length=1)
) -> list[dict[str, Any]]:
    cfg = request.app.state.cfg
    tvmaze = TvmazeClient(cfg)
    logger.info(f"Searching TV shows (TVMaze): '{q}'")
    try:
        results = await asyncio.to_thread(tvmaze.search_tv_shows, q)
        logger.info(f"Found {len(results)} TV show result(s) for '{q}'")
        return await asyncio.to_thread(annotate_availability, cfg, results, "tv")
    except Exception as e:
        logger.error(f"TV search failed for '{q}': {e}")
        raise HTTPException(status_code=500, detail=f"Search failed: {e}") from e


@router.get("/tv/{show_id}/details")
async def get_tv_details(request: Request, show_id: str) -> dict[str, Any]:
    from arr.web.library_cache import get_library_cache

    cfg = request.app.state.cfg
    tvmaze = TvmazeClient(cfg)
    raw_id = str(show_id).strip()
    if raw_id.isdigit():
        numeric_id = int(raw_id)
    elif raw_id.startswith("tt"):
        resolved = await asyncio.to_thread(tvmaze.lookup_by_imdb, raw_id)
        if resolved is None or not resolved.get("id"):
            raise HTTPException(
                status_code=404, detail=f"TV show not found on TVMaze for {raw_id}"
            )
        numeric_id = int(resolved["id"])
    else:
        raise HTTPException(status_code=404, detail=f"Invalid TV show ID: {raw_id}")

    logger.info(f"Fetching TV show details for show ID {numeric_id}")
    try:
        series = await asyncio.to_thread(tvmaze.tv_details, numeric_id)
        raw_episodes = await asyncio.to_thread(tvmaze._get, f"/shows/{numeric_id}/episodes")
        episodes_list = raw_episodes if isinstance(raw_episodes, list) else []

        seasons_dict: dict[int, list[dict[str, Any]]] = {}
        for ep in episodes_list:
            s_num = int(ep.get("season") or 0)
            if s_num == 0:
                continue
            if s_num not in seasons_dict:
                seasons_dict[s_num] = []
            seasons_dict[s_num].append(
                {
                    "episode_number": int(ep.get("number") or 0),
                    "name": str(ep.get("name") or ""),
                    "air_date": ep.get("airdate"),
                }
            )

        seasons: list[dict[str, Any]] = [
            {"season_number": s, "episodes": seasons_dict[s]}
            for s in sorted(seasons_dict.keys())
        ]
        logger.info(f"Loaded {len(seasons)} season(s) for '{series.title}'")

        # R3.2: flag episodes that are already on disk and report library status.
        availability: dict[str, Any] = {}
        try:
            snapshot = get_library_cache(cfg).get_snapshot()
            if snapshot is not None:
                availability = snapshot.availability(
                    media_type="tv",
                    title=series.title,
                    year=series.year,
                    imdb_id=series.imdb_id,
                    tmdb_id=series.tmdb_id,
                )
            else:
                availability = await asyncio.to_thread(
                    check_media_availability,
                    cfg,
                    media_type="tv",
                    title=series.title,
                    year=series.year,
                    imdb_id=series.imdb_id,
                    tmdb_id=series.tmdb_id,
                )
        except Exception as e:
            logger.debug(f"Availability check failed for '{series.title}': {e}")
            availability = {}
        raw_available = availability.get("available_seasons")
        available_seasons: dict[str, list[int]] = (
            raw_available if isinstance(raw_available, dict) else {}
        )
        for season in seasons:
            present = set(available_seasons.get(str(season["season_number"]), []))
            for ep in season["episodes"]:
                ep["available"] = int(ep.get("episode_number") or 0) in present

        # R4.2: rich show metadata (poster, rating, genres, network, synopsis)
        # plus "More Like This" recommendations, degrading safely offline.
        show_meta: dict[str, Any] = {}
        try:
            show_meta = await asyncio.to_thread(tvmaze.tv_show_summary, numeric_id)
        except Exception as e:
            logger.debug(f"TVMaze summary unavailable for {numeric_id}: {e}")
        similar: list[dict[str, Any]] = []
        try:
            similar = await asyncio.to_thread(tvmaze.similar_shows, numeric_id, 10)
        except Exception as e:
            logger.debug(f"TVMaze similar lookup failed for {numeric_id}: {e}")
        similar = await asyncio.to_thread(annotate_availability, cfg, similar, "tv")

        return {
            "id": series.tmdb_id,
            "title": series.title,
            "year": series.year,
            "imdb_id": series.imdb_id,
            "tvdb_id": series.tvdb_id,
            "status": series.status,
            "seasons": seasons,
            "in_library": bool(availability.get("in_library")),
            "library_status": availability.get("status"),
            "monitored": bool(availability.get("monitored")),
            "available_seasons": available_seasons,
            "overview": show_meta.get("summary") or "",
            "rating": show_meta.get("rating"),
            "genres": show_meta.get("genres") or [],
            "poster": show_meta.get("poster") or "",
            "network": show_meta.get("network") or "",
            "similar": similar,
        }
    except Exception as e:
        logger.error(f"Failed to fetch show details for ID {show_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch show details: {e}") from e


@router.get("/releases/movie")
async def get_movie_releases(
    request: Request,
    title: str = FastQuery(..., min_length=1),
    year: OptionalInt = None,
    imdb_id: OptionalText = None,
    alt_title: OptionalText = None,
) -> list[dict[str, Any]]:
    cfg = request.app.state.cfg
    logger.info(f"Searching movie releases: '{title}' (year={year}, imdb_id={imdb_id})")
    try:
        releases, scored_list, _q = await search_candidates(
            MediaType.MOVIE,
            title,
            cfg,
            year=year,
            imdb_id=imdb_id,
            title=title,
            alt_title=alt_title,
        )
        scored_map = {s.release.infohash: s for s in scored_list}
        out = [_release_row(r, scored_map.get(r.infohash)) for r in releases]
        logger.info(f"Found {len(out)} release candidate(s) for movie '{title}'")
        return out
    except Exception as e:
        logger.error(f"Failed to search movie releases for '{title}': {e}")
        raise HTTPException(status_code=500, detail=f"Failed to search releases: {e}") from e


@router.get("/releases/tv")
async def get_tv_releases(
    request: Request,
    title: str = FastQuery(..., min_length=1),
    season: OptionalInt = None,
    episode: OptionalInt = None,
    pack: bool = False,
    anime: bool = False,
    alt_title: OptionalText = None,
) -> list[dict[str, Any]]:
    cfg = request.app.state.cfg
    ep_str = (
        f"S{season:02d}E{episode:02d}"
        if season is not None and episode is not None
        else (f"Season {season}" if season is not None else "all")
    )
    logger.info(f"Searching TV releases: '{title}' ({ep_str}, pack={pack}, anime={anime})")
    try:
        releases, scored_list, _q = await search_candidates(
            MediaType.TV,
            title,
            cfg,
            season=season,
            episode=episode,
            title=title,
            season_pack=pack,
            # A single-episode request never offers season packs (spec:
            # "episode Releases -> no packs"); a pack search wants packs only.
            exclude_packs=(episode is not None) and (not pack),
            anime=anime,
            alt_title=alt_title,
        )
        scored_map = {s.release.infohash: s for s in scored_list}
        out = [_release_row(r, scored_map.get(r.infohash)) for r in releases]
        logger.info(f"Found {len(out)} release candidate(s) for TV '{title}' ({ep_str})")
        return out
    except Exception as e:
        logger.error(f"Failed to search TV releases for '{title}': {e}")
        raise HTTPException(status_code=500, detail=f"Failed to search releases: {e}") from e
