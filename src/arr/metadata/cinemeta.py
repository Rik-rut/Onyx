"""Zero-config movie & TV discovery from Stremio's public Cinemeta catalog.

Cinemeta aggregates live popularity (Trakt + TMDB + Stremio), IMDb ratings,
release years, posters, genres, and synopses as plain JSON with no API keys
and no WAF challenges. Responses are cached on disk under ``cache_dir`` and
in memory so repeated Discover and Browse views stay instant.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

__all__ = ["CinemetaClient", "CinemetaError"]

_YEAR_RE = re.compile(r"((?:19|20)\d{2})")
_MEM_CACHE: dict[tuple[str, str], tuple[float, float, list[dict[str, Any]]]] = {}
_CATALOG_PAGE_SIZE = 50

# Genres Cinemeta accepts natively on /top and /imdbRating catalogs.
_CINEMETA_GENRES = {
    "action": "Action",
    "adventure": "Adventure",
    "animation": "Animation",
    "biography": "Biography",
    "comedy": "Comedy",
    "crime": "Crime",
    "documentary": "Documentary",
    "drama": "Drama",
    "family": "Family",
    "fantasy": "Fantasy",
    "history": "History",
    "horror": "Horror",
    "mystery": "Mystery",
    "romance": "Romance",
    "sci-fi": "Sci-Fi",
    "science-fiction": "Sci-Fi",
    "scifi": "Sci-Fi",
    "sport": "Sport",
    "thriller": "Thriller",
    "war": "War",
    "western": "Western",
    "reality-tv": "Reality-TV",
    "talk-show": "Talk-Show",
    "game-show": "Game-Show",
}


class CinemetaError(Exception):
    """Raised when the Cinemeta catalog cannot be fetched or parsed."""


def _parse_year(item: dict[str, Any]) -> int | None:
    for key in ("year", "releaseInfo", "released"):
        raw = item.get(key)
        if isinstance(raw, int) and 1880 <= raw <= 2100:
            return raw
        if isinstance(raw, str):
            m = _YEAR_RE.search(raw)
            if m:
                return int(m.group(1))
    return None


def _parse_rating(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return round(float(value), 1)
    if isinstance(value, str):
        text = value.strip()
        if text:
            try:
                return round(float(text), 1)
            except ValueError:
                return None
    return None


def _popularity_score(item: dict[str, Any]) -> float:
    pop = item.get("popularity")
    if isinstance(pop, (int, float)):
        return float(pop)
    pops = item.get("popularities")
    if isinstance(pops, dict):
        trakt = float(pops.get("trakt") or 0.0)
        moviedb = float(pops.get("moviedb") or 0.0)
        stremio = float(pops.get("stremio") or 0.0)
        return trakt + moviedb * 10.0 + stremio * 50.0
    return 0.0


def _canonical_genre(genre: str | None) -> str | None:
    raw = str(genre or "").strip()
    if not raw:
        return None
    return _CINEMETA_GENRES.get(raw.lower(), raw)


def _matches_genre(item: dict[str, Any], wanted: str) -> bool:
    canon = (_canonical_genre(wanted) or wanted).lower()
    aliases = {canon}
    if canon == "sci-fi":
        aliases.add("science-fiction")
    genres = [str(g).strip().lower() for g in (item.get("genres") or [])]
    return any(g in aliases for g in genres)


class CinemetaClient:
    """Keyless Cinemeta catalog client for live trending and sortable browse."""

    def __init__(self, cfg: Any, cache_dir: Path | None = None) -> None:
        self.cfg = cfg
        self.base = str(
            cfg.get("cinemeta_base_url", "https://v3-cinemeta.strem.io")
        ).rstrip("/")
        cache_root = Path(str(cfg.get("cache_dir") or ".cache/arr"))
        self.cache_dir = cache_dir or cache_root / "cinemeta"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _ttl(self) -> float:
        # Keep trending & browse catalogs fresh (capped at 6 hours even when the
        # general metadata cache TTL is 24 hours).
        configured = float(self.cfg.get("cache_ttl_hours", 24)) * 3600
        return min(configured, 6 * 3600.0)

    def _cache_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"{digest}.json"

    def _fetch_metas(self, path: str) -> list[dict[str, Any]]:
        key = f"{self.base}{path}"
        mem_key = (str(self.cache_dir.resolve()), key)
        ttl = self._ttl()
        cp = self._cache_path(key)
        now = time.time()
        try:
            mtime = cp.stat().st_mtime
        except OSError:
            mtime = -1.0

        mem = _MEM_CACHE.get(mem_key)
        if mem is not None and mem[0] == mtime and (now - mem[1]) <= min(ttl, 600.0):
            return [dict(row) for row in mem[2]]

        if cp.exists() and (now - mtime) <= ttl:
            try:
                cached = json.loads(cp.read_text(encoding="utf-8"))
                if isinstance(cached, list):
                    _MEM_CACHE[mem_key] = (mtime, now, cached)
                    return [dict(row) for row in cached]
            except (OSError, ValueError):
                pass

        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                resp = client.get(key)
            if resp.status_code != 200:
                raise CinemetaError(f"Cinemeta HTTP {resp.status_code}")
            payload = resp.json()
        except (httpx.HTTPError, ValueError, CinemetaError) as exc:
            if cp.exists():
                try:
                    cached = json.loads(cp.read_text(encoding="utf-8"))
                    if isinstance(cached, list):
                        _MEM_CACHE[mem_key] = (mtime, now, cached)
                        return [dict(row) for row in cached]
                except (OSError, ValueError):
                    pass
            raise CinemetaError(f"Cinemeta unreachable: {exc}") from exc

        metas = payload.get("metas") if isinstance(payload, dict) else None
        if not isinstance(metas, list):
            raise CinemetaError("Cinemeta returned no metas list")

        rows = [m for m in metas if isinstance(m, dict)]
        try:
            tmp = cp.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows), encoding="utf-8")
            os.replace(tmp, cp)
            try:
                new_mtime = cp.stat().st_mtime
            except OSError:
                new_mtime = now
            _MEM_CACHE[mem_key] = (new_mtime, now, rows)
        except OSError:
            pass
        return [dict(row) for row in rows]

    @staticmethod
    def _normalize(meta: dict[str, Any], media_type: str) -> dict[str, Any] | None:
        imdb_id = str(meta.get("imdb_id") or meta.get("id") or "").strip()
        title = str(meta.get("name") or "").strip()
        if not imdb_id or not title:
            return None
        # Guard against cross-type leaks (e.g. a series appearing inside a movie
        # catalog or vice versa).
        declared = str(meta.get("type") or "").strip().lower()
        expected = "series" if media_type == "tv" else "movie"
        if declared and declared != expected:
            return None
        raw_genres = meta.get("genres") or meta.get("genre") or []
        genres = [str(g) for g in raw_genres if g] if isinstance(raw_genres, list) else []
        return {
            "id": imdb_id,
            "imdb_id": imdb_id,
            "title": title,
            "name": title,
            "year": _parse_year(meta),
            "rating": _parse_rating(meta.get("imdbRating")),
            "poster": str(meta.get("poster") or ""),
            "genres": genres,
            "overview": str(meta.get("description") or ""),
            "media_type": media_type,
            "source": "Cinemeta",
            "_pop": _popularity_score(meta),
        }

    @staticmethod
    def _strip_internal(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{k: v for k, v in row.items() if k != "_pop"} for row in items]

    def _catalog_path(
        self, ctype: str, catalog_id: str, *, genre: str | None = None, skip: int = 0
    ) -> str:
        extras: list[str] = []
        if genre:
            extras.append(f"genre={urllib.parse.quote(genre, safe='')}")
        if skip > 0:
            extras.append(f"skip={skip}")
        if extras:
            return f"/catalog/{ctype}/{catalog_id}/{'&'.join(extras)}.json"
        return f"/catalog/{ctype}/{catalog_id}.json"

    def _fetch_normalized(
        self,
        ctype: str,
        catalog_id: str,
        media_type: str,
        *,
        genre: str | None = None,
        skip: int = 0,
    ) -> list[dict[str, Any]]:
        metas = self._fetch_metas(
            self._catalog_path(ctype, catalog_id, genre=genre, skip=skip)
        )
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for meta in metas:
            row = self._normalize(meta, media_type)
            if row is None or row["imdb_id"] in seen:
                continue
            seen.add(row["imdb_id"])
            out.append(row)
        return out

    # ------------------- live trending -------------------

    def trending_raw(self, media_type: str, *, pages: int = 2) -> list[dict[str, Any]]:
        """Fetch live trending movies or TV shows (~100 items across 2 pages)."""
        ctype = "series" if media_type == "tv" else "movie"
        skips = [i * _CATALOG_PAGE_SIZE for i in range(max(1, pages))]
        if len(skips) == 1:
            chunks = [self._fetch_normalized(ctype, "top", media_type, skip=0)]
        else:
            def _load(skip: int) -> list[dict[str, Any]]:
                try:
                    return self._fetch_normalized(ctype, "top", media_type, skip=skip)
                except CinemetaError:
                    if skip == 0:
                        raise
                    return []

            with ThreadPoolExecutor(max_workers=len(skips)) as pool:
                chunks = list(pool.map(_load, skips))

        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for chunk in chunks:
            for item in chunk:
                if item["imdb_id"] not in seen:
                    seen.add(item["imdb_id"])
                    merged.append(item)
        return self._strip_internal(merged)

    def trending_movies(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.trending_raw("movie", pages=1)[:limit]

    def trending_tv(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.trending_raw("tv", pages=1)[:limit]

    # ------------------- sortable endless browse -------------------

    def browse(
        self,
        media_type: str,
        *,
        genre: str | None = None,
        sort: str = "popular",
        page: int = 1,
        limit: int = 20,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        """One page of Movies or TV Shows ordered by popular, rating, or newest."""
        kind = "tv" if str(media_type).lower() in ("tv", "show", "series") else "movie"
        ctype = "series" if kind == "tv" else "movie"
        mode = str(sort or "popular").strip().lower()
        page_num = max(1, int(page))
        page_size = max(1, int(limit))
        canon_genre = _canonical_genre(genre)

        if mode == "newest":
            return self._browse_newest(ctype, kind, canon_genre, page_num, page_size)
        if mode == "rating":
            return self._browse_rating(ctype, kind, canon_genre, page_num, page_size)
        return self._browse_popular(ctype, kind, canon_genre, page_num, page_size)

    def _browse_popular(
        self,
        ctype: str,
        media_type: str,
        genre: str | None,
        page: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        start = (page - 1) * limit
        end = start + limit
        first_chunk = start // _CATALOG_PAGE_SIZE
        last_chunk = max(first_chunk, (end - 1) // _CATALOG_PAGE_SIZE)

        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        fetched_last_full = False

        # Fetch from chunk 0..last_chunk so deduplication across chunk boundaries
        # is stable and pages never shift items.
        skips = [c * _CATALOG_PAGE_SIZE for c in range(last_chunk + 1)]
        if len(skips) == 1:
            raw_chunks = [self._fetch_normalized(ctype, "top", media_type, genre=genre, skip=0)]
        else:
            def _load(skip: int) -> list[dict[str, Any]]:
                try:
                    return self._fetch_normalized(
                        ctype, "top", media_type, genre=genre, skip=skip
                    )
                except CinemetaError:
                    if skip == 0:
                        raise
                    return []

            with ThreadPoolExecutor(max_workers=min(4, len(skips))) as pool:
                raw_chunks = list(pool.map(_load, skips))

        for idx, chunk in enumerate(raw_chunks):
            if idx == len(raw_chunks) - 1 and len(chunk) >= _CATALOG_PAGE_SIZE // 2:
                fetched_last_full = True
            for item in chunk:
                if item["imdb_id"] not in seen:
                    seen.add(item["imdb_id"])
                    collected.append(item)

        sliced = self._strip_internal(collected[start:end])
        has_more = bool(sliced) and (len(collected) > end or fetched_last_full)
        total = max(len(collected), end + limit if has_more else len(collected))
        return sliced, total, has_more

    def _browse_newest(
        self,
        ctype: str,
        media_type: str,
        genre: str | None,
        page: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        """Walk Cinemeta's per-year catalogs starting from the current year."""
        current_year = datetime.datetime.now(datetime.UTC).year
        start = (page - 1) * limit
        end = start + limit
        # Need enough items to cover `end + 1` so we know accurately whether more exist.
        needed = end + 1

        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        # Walk backwards from current_year (at most 12 years per request so a
        # narrow genre never spins indefinitely).
        min_year = max(1970, current_year - 12)
        year = current_year
        any_succeeded = False

        while year >= min_year and len(collected) < needed:
            # Fetch up to 2 pages per year when filtering by genre or filling deeper pages.
            max_skips = 2 if (genre or page > 2) else 1
            for chunk_idx in range(max_skips):
                skip = chunk_idx * _CATALOG_PAGE_SIZE
                try:
                    rows = self._fetch_normalized(
                        ctype, "year", media_type, genre=str(year), skip=skip
                    )
                    any_succeeded = True
                except CinemetaError:
                    if not any_succeeded and year == current_year and skip == 0:
                        raise
                    break
                if not rows:
                    break
                for item in rows:
                    item_year = item.get("year")
                    # Strict year check prevents occasional miscataloged old titles
                    # (e.g. a 1993 film inside the 2026 bucket) from breaking sort order.
                    if item_year != year:
                        continue
                    if genre and not _matches_genre(item, genre):
                        continue
                    if item["imdb_id"] in seen:
                        continue
                    seen.add(item["imdb_id"])
                    collected.append(item)
                if len(rows) < _CATALOG_PAGE_SIZE // 2 or len(collected) >= needed:
                    break
            year -= 1

        sliced = self._strip_internal(collected[start:end])
        has_more = bool(sliced) and (len(collected) > end or year >= min_year)
        total = max(len(collected), end + limit if has_more else len(collected))
        return sliced, total, has_more

    def _browse_rating(
        self,
        ctype: str,
        media_type: str,
        genre: str | None,
        page: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        """Highest IMDb-rated titles across Cinemeta's top + featured pools."""
        start = (page - 1) * limit
        end = start + limit
        # Pull 2 pages of `top` and 2 pages of `imdbRating` in parallel (4 fast
        # cached JSON reads -> ~150-200 unique titles) and rank strictly by
        # IMDb rating descending, breaking ties by popularity.
        specs = [
            ("top", 0),
            ("top", _CATALOG_PAGE_SIZE),
            ("imdbRating", 0),
            ("imdbRating", _CATALOG_PAGE_SIZE),
        ]
        if end > 100:
            specs.extend([("top", _CATALOG_PAGE_SIZE * 2), ("imdbRating", _CATALOG_PAGE_SIZE * 2)])

        def _load(spec: tuple[str, int]) -> list[dict[str, Any]]:
            catalog_id, skip = spec
            try:
                return self._fetch_normalized(
                    ctype, catalog_id, media_type, genre=genre, skip=skip
                )
            except CinemetaError:
                if catalog_id == "top" and skip == 0:
                    raise
                return []

        with ThreadPoolExecutor(max_workers=4) as pool:
            chunks = list(pool.map(_load, specs))

        pool_map: dict[str, dict[str, Any]] = {}
        for chunk in chunks:
            for item in chunk:
                iid = item["imdb_id"]
                existing = pool_map.get(iid)
                if existing is None or (
                    existing.get("rating") is None and item.get("rating") is not None
                ):
                    pool_map[iid] = item

        rated = [item for item in pool_map.values() if item.get("rating") is not None]
        if not rated:
            rated = list(pool_map.values())
        rated.sort(
            key=lambda item: (
                float(item.get("rating") or 0.0),
                float(item.get("_pop") or 0.0),
            ),
            reverse=True,
        )
        sliced = self._strip_internal(rated[start:end])
        has_more = bool(sliced) and len(rated) > end
        return sliced, len(rated), has_more
