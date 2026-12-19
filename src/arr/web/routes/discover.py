"""Zero-config Discover endpoints (R4.1/R4.2).

Everything here works without API keys: IMDb charts/search/suggestions and the
TVMaze show index, both cached on disk, with curated fallbacks when a source is
unreachable or bot-blocked.
"""

from __future__ import annotations

import asyncio
import datetime
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi import Query as FastQuery

from arr.config.settings import Config
from arr.log import get_logger
from arr.metadata.anilist import ANIME_GENRES, AniListClient, AniListError
from arr.metadata.cinemeta import CinemetaClient, CinemetaError
from arr.metadata.imdb import CURATED_DISCOVERY_NOTE, ImdbClient, ImdbError
from arr.metadata.tvmaze import TvmazeClient
from arr.metadata.yts import YtsCatalog
from arr.music.sources import MusicSources
from arr.web.routes.search import annotate_availability

logger = get_logger("discover")
router = APIRouter(prefix="/api", tags=["discover"])

# Genre chips offered by the Discover UI (R4.1).
DISCOVER_GENRES = [
    "Action",
    "Adventure",
    "Animation",
    "Anime",
    "Comedy",
    "Crime",
    "Drama",
    "Fantasy",
    "Horror",
    "Mystery",
    "Romance",
    "Sci-Fi",
    "Thriller",
]
# Movies come from YTS, which has no Anime genre; TVMaze and AniList have their own.
MOVIE_GENRES = [g for g in DISCOVER_GENRES if g != "Anime"]
GENRES_BY_TYPE = {"movie": MOVIE_GENRES, "tv": list(DISCOVER_GENRES), "anime": list(ANIME_GENRES)}
PAGE_SIZE = 20


# IMDb -> TVMaze show ID resolutions. Show IDs are stable, so the mapping only
# ever grows; newly trending shows are the ones that cost a TVMaze search.
_SHOW_ID_MAP_PATH = Path(".cache") / "arr" / "imdb_tvmaze_map.json"


def _show_id_map_path(cfg: Config | None = None) -> Path:
    if cfg is not None:
        cache_root = Path(str(cfg.get("cache_dir") or ".cache/arr"))
        return cache_root / "imdb_tvmaze_map.json"
    return _SHOW_ID_MAP_PATH


def _load_show_id_map(cfg: Config | None = None) -> dict[str, int]:
    path = _show_id_map_path(cfg)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): int(v) for k, v in data.items() if isinstance(v, int)}


def _save_show_id_map(mapping: dict[str, int], cfg: Config | None = None) -> None:
    path = _show_id_map_path(cfg)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(mapping), encoding="utf-8")
    except OSError:
        pass


def _attach_show_ids(cfg, items: list[dict]) -> list[dict]:
    """Attach TVMaze show IDs to IMDb/Cinemeta TV items so cards navigate and badges work.

    Trending/browse TV sources yield ``imdb_id``; the SPA navigates by TVMaze ID
    (with on-demand IMDb-ID resolution as a safety net on ``/api/tv/{id}/details``).
    """
    if not items:
        return items
    known = _load_show_id_map(cfg)
    tvmaze = TvmazeClient(cfg)
    dirty = False

    def resolve(item: dict) -> None:
        nonlocal dirty
        imdb_id = str(item.get("imdb_id") or "")
        if not imdb_id or item.get("tmdb_id") is not None:
            return
        cached = known.get(imdb_id)
        if cached is not None:
            item["tmdb_id"] = cached
            return
        # Exact lookup by IMDb ID is one fast cached redirect on TVMaze and
        # avoids title collisions (e.g. multiple remakes with the same name).
        try:
            exact = tvmaze.lookup_by_imdb(imdb_id)
        except Exception:
            exact = None
        if exact is not None and exact.get("id"):
            item["tmdb_id"] = int(exact["id"])
            known[imdb_id] = int(exact["id"])
            dirty = True
            return
        title = str(item.get("title") or "").lower()
        try:
            results = tvmaze.search_tv_shows(item.get("title") or "")
        except Exception:
            return
        match = next(
            (r for r in results if (r.get("externals") or {}).get("imdb") == imdb_id), None
        )
        if match is None:
            match = next(
                (r for r in results if str(r.get("name") or "").lower() == title), None
            )
        if match is not None:
            item["tmdb_id"] = int(match["id"])
            known[imdb_id] = int(match["id"])
            dirty = True

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(resolve, items))
    if dirty:
        _save_show_id_map(known, cfg)
    return items


def _safe(fn, *args, **kwargs) -> list[dict]:
    """Call a metadata source, degrading to an empty list instead of failing."""
    try:
        result = fn(*args, **kwargs)
    except Exception as e:
        logger.debug(f"Discovery source failed: {e}")
        return []
    return result if isinstance(result, list) else []


def music_chart_service(cfg: Config) -> MusicSources:
    """The keyless songs-chart client.

    A seam: route tests inject a faked chart, so a chart outage is exercised
    without touching the network.
    """
    return MusicSources(cfg)


def _music_row(track: Any) -> dict[str, Any]:
    """A chart track in the same shape the music routes' ``_row`` returns."""
    dump = getattr(track, "model_dump", None)
    row = dump(mode="json") if callable(dump) else dict(track)
    return {
        "source": str(row.get("source") or "deezer"),
        "source_id": str(row.get("source_id") or ""),
        "artist": str(row.get("artist") or ""),
        "album": str(row.get("album") or ""),
        "title": str(row.get("title") or ""),
        "track_number": row.get("track_number"),
        "duration_ms": int(row.get("duration_ms") or 0),
        "cover": str(row.get("cover") or ""),
        "url": str(row.get("url") or ""),
        "order": int(row.get("order") or 0),
    }


async def _load_trending_music(cfg: Config) -> tuple[list[dict[str, Any]], str]:
    """Read the global songs chart on its own, with its own failure slot.

    This rail is a bonus next to the established movie/TV/anime rails: a chart
    outage is a sentence in the rail, never a reason to throw the other rails
    away.  Everything is caught here so the caller can gather it independently.
    """
    try:
        data, errors = await music_chart_service(cfg).charts("songs", genre="0", limit=20)
        tracks = [_music_row(track) for track in (getattr(data, "tracks", None) or [])]
        if tracks:
            return tracks, ""
        if errors:
            return [], "; ".join(f"{name}: {text}" for name, text in sorted(errors.items()))
    except Exception as e:
        logger.debug(f"Discover songs chart failed: {e}")
        return [], str(e) or "Trending songs unavailable"
    return [], ""


@router.get("/discover")
async def get_discover(request: Request) -> dict[str, Any]:
    """Trending movies, trending TV, trending anime, and hero spotlight."""
    cfg = request.app.state.cfg
    imdb = ImdbClient(cfg)
    anilist = AniListClient(cfg)
    logger.info("Building Discover homepage")
    try:
        trending_movies, trending_tv, anime_res = await asyncio.gather(
            asyncio.to_thread(_safe, imdb.trending_movies, 20),
            asyncio.to_thread(_safe, imdb.trending_tv, 20),
            asyncio.to_thread(lambda: _safe_trending_anime(anilist, 20)),
        )
        trending_anime, anime_total, _anime_has_more = anime_res

        trending_movies = await asyncio.to_thread(
            annotate_availability, cfg, trending_movies, "movie"
        )
        trending_tv = await asyncio.to_thread(_attach_show_ids, cfg, trending_tv)
        trending_tv = await asyncio.to_thread(annotate_availability, cfg, trending_tv, "tv")
        trending_anime = await asyncio.to_thread(
            annotate_availability, cfg, trending_anime, "tv"
        )

        candidates = trending_movies or trending_tv
        spotlight = candidates[0] if candidates else None
        totals = {
            "trending_movies": imdb.chart_total("/chart/moviemeter/") or len(trending_movies),
            "trending_tv": imdb.chart_total("/chart/tvmeter/") or len(trending_tv),
            "trending_anime": anime_total or len(trending_anime),
        }
        payload: dict[str, Any] = {
            "spotlight": spotlight,
            "trending_movies": trending_movies,
            "trending_tv": trending_tv,
            "trending_anime": trending_anime,
            "top_rated_movies": [],
            "totals": totals,
            # Per-rail degradation flags: true when the rail is served from the
            # curated fallback list because the live IMDb charts were unreachable.
            "degraded": {
                "movies": _rail_is_curated(trending_movies),
                "tv": _rail_is_curated(trending_tv),
                "anime": _rail_is_curated(trending_anime),
            },
            "genres": DISCOVER_GENRES,
            "genres_by_type": GENRES_BY_TYPE,
        }
    except Exception as e:
        logger.error(f"Discover homepage failed: {e}")
        raise HTTPException(status_code=500, detail=f"Discover unavailable: {e}") from e

    # The songs chart is gathered after the established rails and behind its
    # own try/except, so its failure cannot suppress any of them.
    trending_music, music_error = await _load_trending_music(cfg)
    payload["trending_music"] = trending_music
    payload["music_error"] = music_error
    return payload


def _safe_trending_anime(anilist: AniListClient, limit: int) -> tuple[list[dict], int, bool]:
    try:
        return anilist.trending(page=1, limit=limit)
    except Exception as e:
        logger.debug(f"AniList trending failed: {e}")
        return [], 0, False


def _rail_is_curated(items: list[dict]) -> bool:
    """True when a rail is served from the curated fallback list.

    Curated items carry the ``CURATED_DISCOVERY_NOTE`` source annotation
    (set when an IMDb chart scrape failed); the UI uses the derived flag to
    label a degraded rail instead of passing static data off as live.
    """
    return any(
        str(item.get("source") or "") == CURATED_DISCOVERY_NOTE for item in items
    )


@router.get("/discover/trending")
async def get_discover_trending(
    request: Request,
    category: Literal["movies", "tv", "anime", "top_rated"] = FastQuery("movies"),
    page: int = FastQuery(1, ge=1),
    limit: int = FastQuery(20, ge=1, le=50),
) -> dict[str, Any]:
    """Paginated trending/top-rated slices used when expanding Discover rails."""
    cfg = request.app.state.cfg
    imdb = ImdbClient(cfg)
    try:
        if category == "anime":
            items, total, has_more = await asyncio.to_thread(
                AniListClient(cfg).trending, page, limit
            )
            annotated = await asyncio.to_thread(annotate_availability, cfg, items, "tv")
        elif category == "tv":
            items, total = await asyncio.to_thread(imdb.trending_tv_page, page, limit)
            items = await asyncio.to_thread(_attach_show_ids, cfg, items)
            annotated = await asyncio.to_thread(annotate_availability, cfg, items, "tv")
            has_more = bool(items) and page * limit < total
        elif category == "top_rated":
            items, total = await asyncio.to_thread(imdb.top_rated_movies_page, page, limit)
            annotated = await asyncio.to_thread(annotate_availability, cfg, items, "movie")
            has_more = bool(items) and page * limit < total
        else:
            items, total = await asyncio.to_thread(imdb.trending_movies_page, page, limit)
            annotated = await asyncio.to_thread(annotate_availability, cfg, items, "movie")
            has_more = bool(items) and page * limit < total
    except Exception as e:
        logger.error(f"Discover trending failed ({category}, page {page}): {e}")
        raise HTTPException(status_code=502, detail=f"Could not load trending titles: {e}") from e
    return {
        "category": category,
        "page": page,
        "total": total,
        "has_more": has_more,
        "items": annotated,
        "degraded": _rail_is_curated(annotated),
    }


@router.get("/discover/genre")
async def get_discover_genre(
    request: Request,
    genre: str = FastQuery(..., min_length=1),
    media_type: str = FastQuery("movie"),
) -> dict[str, Any]:
    """Browse movies or TV shows by genre (zero key required)."""
    cfg = request.app.state.cfg
    kind = "tv" if str(media_type).lower() in ("tv", "show", "series") else "movie"
    logger.info(f"Discover genre browse: {genre} ({kind})")
    try:
        if kind == "tv":
            items = await asyncio.to_thread(_safe, TvmazeClient(cfg).tv_by_genre, genre, 20)
        else:
            items = await asyncio.to_thread(_safe, ImdbClient(cfg).movies_by_genre, genre, 20)
        annotated = await asyncio.to_thread(annotate_availability, cfg, items, kind)
        return {"genre": genre, "media_type": kind, "items": annotated}
    except Exception as e:
        logger.error(f"Genre browse failed for '{genre}': {e}")
        raise HTTPException(status_code=500, detail=f"Genre browse failed: {e}") from e


@router.get("/discover/browse")
async def get_discover_browse(
    request: Request,
    media_type: str = FastQuery("movie"),
    genre: str | None = None,
    sort: str = FastQuery("popular"),
    page: int = FastQuery(1, ge=1),
) -> dict[str, Any]:
    """One page of endless Discover: movies (YTS), shows (TVMaze), anime (AniList)."""
    cfg = request.app.state.cfg
    raw_kind = str(media_type).lower()
    if raw_kind == "anime":
        kind = "anime"
    elif raw_kind in ("tv", "show", "series"):
        kind = "tv"
    else:
        kind = "movie"
    genre = genre or None
    sort_key = str(sort or "popular").strip().lower() or "popular"
    logger.info(f"Discover browse: {kind} genre={genre or 'all'} sort={sort_key} page={page}")
    try:
        if kind == "anime":
            items, total, has_more = await asyncio.to_thread(
                AniListClient(cfg).browse,
                genre=genre,
                sort=sort_key,
                page=page,
                limit=PAGE_SIZE,
            )
            annotated = await asyncio.to_thread(annotate_availability, cfg, items, "tv")
        elif kind == "tv":
            # TVMaze's paged /shows index (pages 0..11) only covers IDs 1..2999
            # (shows created in ~2014–2017), so sorting by newest capped out at
            # 2017 and Popular missed everything newer. Cinemeta indexes current
            # year (2026+) shows with live popularity, ratings, and per-year
            # catalogs; fall back to TVMaze if Cinemeta is unreachable or for
            # the TVMaze-only "Anime" chip.
            use_cinemeta = (genre or "").strip().lower() != "anime"
            items = []
            has_more = False
            cinemeta_failed = False
            if use_cinemeta:
                try:
                    items, _total, has_more = await asyncio.to_thread(
                        CinemetaClient(cfg).browse,
                        "tv",
                        genre=genre,
                        sort=sort_key,
                        page=page,
                        limit=PAGE_SIZE,
                    )
                    if items:
                        items = await asyncio.to_thread(_attach_show_ids, cfg, items)
                except CinemetaError as ce:
                    logger.debug(f"Cinemeta TV browse fallback to TVMaze: {ce}")
                    cinemeta_failed = True
                    items = []
            if not items and (not use_cinemeta or cinemeta_failed):
                tvmaze_args: tuple[Any, ...] = (
                    (genre, page, PAGE_SIZE, sort_key)
                    if sort_key != "popular"
                    else (genre, page, PAGE_SIZE)
                )
                items, total = await asyncio.to_thread(TvmazeClient(cfg).browse_tv, *tvmaze_args)
                has_more = bool(items) and page * PAGE_SIZE < total
            annotated = await asyncio.to_thread(annotate_availability, cfg, items, "tv")
        else:
            items = []
            has_more = False
            cinemeta_failed = False
            try:
                items, _total, has_more = await asyncio.to_thread(
                    CinemetaClient(cfg).browse,
                    "movie",
                    genre=genre,
                    sort=sort_key,
                    page=page,
                    limit=PAGE_SIZE,
                )
            except CinemetaError as ce:
                logger.debug(f"Cinemeta movie browse fallback to YTS: {ce}")
                cinemeta_failed = True
                items = []
            if not items and cinemeta_failed:
                yts_kwargs: dict[str, Any] = {"genre": genre, "page": page, "limit": PAGE_SIZE}
                if sort_key != "popular":
                    yts_kwargs["sort"] = sort_key
                items, total = await asyncio.to_thread(YtsCatalog(cfg).browse, **yts_kwargs)
                has_more = bool(items) and page * PAGE_SIZE < total
            annotated = await asyncio.to_thread(annotate_availability, cfg, items, "movie")
    except Exception as e:
        logger.error(f"Discover browse failed ({kind}, page {page}): {e}")
        raise HTTPException(status_code=502, detail=f"Could not load titles: {e}") from e
    return {
        "media_type": kind,
        "genre": genre or "",
        "sort": sort_key,
        "page": page,
        "has_more": has_more,
        "items": annotated,
    }


@router.get("/anime/{anilist_id}/details")
async def get_anime_details(request: Request, anilist_id: int) -> dict[str, Any]:
    """Rich anime details from keyless AniList with library status and episode list."""
    from arr.pipeline import check_media_availability
    from arr.web.library_cache import get_library_cache

    cfg = request.app.state.cfg
    logger.info(f"Fetching anime details for AniList ID {anilist_id}")
    try:
        details = await asyncio.to_thread(AniListClient(cfg).details, anilist_id)
    except AniListError as e:
        raise HTTPException(status_code=502, detail=f"AniList unavailable: {e}") from e
    except Exception as e:
        logger.error(f"Anime details failed for {anilist_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Anime details failed: {e}") from e

    title = str(details.get("title") or "")
    romaji = str(details.get("romaji_title") or "")
    alt_titles = (romaji,) if romaji and romaji != title else ()
    is_movie = str(details.get("format") or "").upper() == "MOVIE"
    media_kind = "movie" if is_movie else "tv"

    snapshot = get_library_cache(cfg).get_snapshot()
    if snapshot is not None:
        availability = snapshot.availability(
            media_type=media_kind,
            title=title,
            year=details.get("year"),
            alt_titles=alt_titles,
        )
    else:
        availability = await asyncio.to_thread(
            check_media_availability,
            cfg,
            media_type=media_kind,
            title=title,
            year=details.get("year"),
        )
        if not availability.get("in_library") and alt_titles:
            alt_avail = await asyncio.to_thread(
                check_media_availability,
                cfg,
                media_type=media_kind,
                title=romaji,
                year=details.get("year"),
            )
            if alt_avail.get("in_library") or alt_avail.get("status"):
                availability = alt_avail

    raw_available = availability.get("available_seasons")
    available_seasons: dict[str, list[int]] = (
        raw_available if isinstance(raw_available, dict) else {}
    )
    all_present: set[int] = {
        int(ep) for eps_list in available_seasons.values() for ep in eps_list
    }

    episodes: list[dict[str, Any]] = []
    if not is_movie:
        sched = details.get("airing_schedule") or []
        air_dates: dict[int, str] = {}
        max_aired = 0
        for row in sched:
            if not isinstance(row, dict):
                continue
            ep_num = row.get("episode")
            if not isinstance(ep_num, int) or ep_num < 1:
                continue
            max_aired = max(max_aired, ep_num)
            ts = row.get("airingAt")
            if isinstance(ts, (int, float)) and ts > 0:
                air_dates[ep_num] = datetime.datetime.fromtimestamp(
                    ts, tz=datetime.UTC
                ).strftime("%Y-%m-%d")
        total_eps = details.get("episodes")
        ep_count = int(total_eps) if isinstance(total_eps, int) and total_eps > 0 else max_aired
        ep_count = min(ep_count, 2000)
        for num in range(1, ep_count + 1):
            episodes.append(
                {
                    "episode_number": num,
                    "name": f"Episode {num}",
                    "air_date": air_dates.get(num),
                    "available": num in all_present,
                }
            )

    similar = await asyncio.to_thread(
        annotate_availability, cfg, list(details.get("similar") or []), "tv"
    )
    return {
        **details,
        "episodes_list": episodes,
        "episodes_count": len(episodes) if not is_movie else 1,
        "similar": similar,
        "in_library": bool(availability.get("in_library")),
        "library_status": availability.get("status"),
        "monitored": bool(availability.get("monitored")),
        "available_seasons": available_seasons,
    }


@router.get("/movie/{imdb_id}/details")
async def get_movie_details(request: Request, imdb_id: str) -> dict[str, Any]:
    """Rich movie details plus "More Like This" suggestions (R4.2)."""
    cfg = request.app.state.cfg
    logger.info(f"Fetching movie details for {imdb_id}")
    try:
        details = await asyncio.to_thread(ImdbClient(cfg).movie_details, imdb_id)
    except ImdbError as e:
        # Scraper blocked: still return a usable (degraded) payload.
        logger.warning(f"IMDb details unavailable for {imdb_id}: {e}")
        details = {
            "id": imdb_id,
            "imdb_id": imdb_id,
            "title": "",
            "year": None,
            "overview": "",
            "rating": None,
            "genres": [],
            "runtime": None,
            "poster": "",
            "stars": [],
            "similar": [],
            "degraded": True,
        }
    except Exception as e:
        logger.error(f"Movie details failed for {imdb_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Movie details failed: {e}") from e

    title = str(details.get("title") or "")
    availability = await asyncio.to_thread(
        annotate_availability,
        cfg,
        [{"title": title, "year": details.get("year"), "id": imdb_id}],
        "movie",
    )
    annotated = availability[0] if availability else {}
    similar = await asyncio.to_thread(
        annotate_availability, cfg, list(details.get("similar") or []), "movie"
    )
    return {
        **details,
        "title": title or details.get("title") or imdb_id,
        "similar": similar,
        "in_library": bool(annotated.get("in_library")),
        "library_status": annotated.get("library_status"),
        "degraded": bool(details.get("degraded")),
    }
