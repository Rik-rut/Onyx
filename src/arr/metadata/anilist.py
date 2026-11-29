"""Keyless AniList GraphQL discovery and details client.

Queries https://graphql.anilist.co without requiring any API key, caches
responses on disk (24h TTL, stale-on-error fallback), and degrades cleanly to a
curated anime list when offline.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

ANIME_GENRES: list[str] = [
    "Action",
    "Adventure",
    "Comedy",
    "Drama",
    "Fantasy",
    "Horror",
    "Mecha",
    "Mystery",
    "Psychological",
    "Romance",
    "Sci-Fi",
    "Slice of Life",
    "Sports",
    "Supernatural",
    "Thriller",
]

_SORT_MAP: dict[str, list[str]] = {
    "popular": ["POPULARITY_DESC"],
    "rating": ["SCORE_DESC"],
    "newest": ["START_DATE_DESC"],
    "trending": ["TRENDING_DESC"],
    "airing": ["TRENDING_DESC", "POPULARITY_DESC"],
}

_PAGE_QUERY = """
query (
  $page: Int,
  $perPage: Int,
  $sort: [MediaSort],
  $genre: String,
  $status: MediaStatus,
  $search: String
) {
  Page(page: $page, perPage: $perPage) {
    pageInfo {
      total
      currentPage
      lastPage
      hasNextPage
    }
    media(
      type: ANIME,
      isAdult: false,
      sort: $sort,
      genre: $genre,
      status: $status,
      search: $search
    ) {
      id
      title {
        english
        romaji
        native
      }
      format
      status
      episodes
      seasonYear
      startDate {
        year
      }
      averageScore
      genres
      description(asHtml: false)
      coverImage {
        extraLarge
        large
      }
      bannerImage
      studios(isMain: true) {
        nodes {
          name
        }
      }
    }
  }
}
"""

_DETAILS_QUERY = """
query ($id: Int) {
  Media(id: $id, type: ANIME) {
    id
    title {
      english
      romaji
      native
    }
    format
    status
    episodes
    duration
    seasonYear
    startDate {
      year
    }
    averageScore
    genres
    description(asHtml: false)
    coverImage {
      extraLarge
      large
    }
    bannerImage
    studios(isMain: true) {
      nodes {
        name
      }
    }
    airingSchedule(notYetAired: false, perPage: 50) {
      nodes {
        episode
        airingAt
      }
    }
    recommendations(sort: RATING_DESC, perPage: 12) {
      nodes {
        mediaRecommendation {
          id
          title {
            english
            romaji
          }
          format
          seasonYear
          startDate {
            year
          }
          averageScore
          genres
          coverImage {
            extraLarge
            large
          }
        }
      }
    }
  }
}
"""

_MEM_CACHE: dict[tuple[str, str, str], tuple[float, float, dict[str, Any]]] = {}


class AniListError(Exception):
    pass


def _strip_html(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", "", text or "")
    return re.sub(r"\s+", " ", cleaned.replace("&amp;", "&")).strip()


def _normalize_media(node: dict[str, Any]) -> dict[str, Any]:
    title_obj = node.get("title") or {}
    english = str(title_obj.get("english") or "").strip()
    romaji = str(title_obj.get("romaji") or "").strip()
    native = str(title_obj.get("native") or "").strip()
    title = english or romaji or native or f"Anime {node.get('id', '')}"

    start_date = node.get("startDate") or {}
    year = node.get("seasonYear") or (
        start_date.get("year") if isinstance(start_date, dict) else None
    )
    score = node.get("averageScore")
    rating = (
        round(float(score) / 10.0, 1)
        if isinstance(score, (int, float)) and score > 0
        else None
    )

    fmt = str(node.get("format") or "TV").upper()
    cover = node.get("coverImage") or {}
    poster = (
        str(cover.get("extraLarge") or cover.get("large") or "")
        if isinstance(cover, dict)
        else ""
    )
    studios_nodes = ((node.get("studios") or {}).get("nodes")) or []
    studios = [str(s.get("name")) for s in studios_nodes if isinstance(s, dict) and s.get("name")]

    anilist_id = int(node.get("id") or 0)
    return {
        "id": anilist_id,
        "anilist_id": anilist_id,
        "title": title,
        "romaji_title": romaji or None,
        "native_title": native or None,
        "year": int(year) if isinstance(year, int) else None,
        "rating": rating,
        "format": fmt,
        "status": str(node.get("status") or ""),
        "episodes": int(node["episodes"]) if isinstance(node.get("episodes"), int) else None,
        "duration": int(node["duration"]) if isinstance(node.get("duration"), int) else None,
        "genres": [str(g) for g in (node.get("genres") or []) if g],
        "poster": poster,
        "banner": str(node.get("bannerImage") or ""),
        "studios": studios,
        "overview": _strip_html(str(node.get("description") or "")),
        "media_type": "movie" if fmt == "MOVIE" else "tv",
        "kind": "anime",
        "source": "AniList",
    }


class AniListClient:
    def __init__(self, cfg: Any, cache_dir: Path | None = None) -> None:
        self.cfg = cfg
        self.url = str(cfg.get("anilist_base_url", "https://graphql.anilist.co")).rstrip("/")
        if cache_dir is None:
            library = Path(str(cfg.get("library_root", "downloads"))).resolve()
            cache_dir = library.parent / ".cache" / "arr" / "anilist"
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, key: str) -> Path:
        digest = hashlib.sha256(f"{self.url}:{key}".encode()).hexdigest()[:24]
        return self.cache_dir / f"{digest}.json"

    def _query(self, key: str, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        ttl = float(self.cfg.get("cache_ttl_hours", 24)) * 3600
        cp = self._cache_path(key)
        mem_key = (self.url, str(self.cache_dir.resolve()), key)
        now = time.time()
        try:
            mtime = cp.stat().st_mtime
        except OSError:
            mtime = -1.0

        mem = _MEM_CACHE.get(mem_key)
        if mem is not None and mem[0] == mtime and (now - mem[1]) <= min(ttl, 600.0):
            return mem[2]

        if cp.exists() and (now - mtime) <= ttl:
            try:
                cached = json.loads(cp.read_text(encoding="utf-8"))
                if isinstance(cached, dict):
                    _MEM_CACHE[mem_key] = (mtime, now, cached)
                    return cached
            except (OSError, ValueError):
                pass

        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(
                    self.url,
                    json={"query": query, "variables": variables},
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
            if resp.status_code == 429:
                raise AniListError("AniList rate limited (429)")
            if resp.status_code != 200:
                raise AniListError(f"AniList HTTP {resp.status_code}")
            payload = resp.json()
        except (httpx.HTTPError, ValueError, AniListError) as e:
            if cp.exists():
                try:
                    cached = json.loads(cp.read_text(encoding="utf-8"))
                    if isinstance(cached, dict):
                        _MEM_CACHE[mem_key] = (mtime, now, cached)
                        return cached
                except (OSError, ValueError):
                    pass
            raise AniListError(f"AniList unreachable: {e}") from e

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise AniListError("AniList returned no data object")
        try:
            tmp = cp.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, cp)
            try:
                new_mtime = cp.stat().st_mtime
            except OSError:
                new_mtime = now
            _MEM_CACHE[mem_key] = (new_mtime, now, data)
        except OSError:
            pass
        return data

    def trending(self, page: int = 1, limit: int = 20) -> tuple[list[dict[str, Any]], int, bool]:
        return self.browse(genre=None, sort="trending", page=page, limit=limit)

    def browse(
        self,
        *,
        genre: str | None = None,
        sort: str = "popular",
        page: int = 1,
        limit: int = 20,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        sort_key = str(sort or "popular").strip().lower()
        sort_list = _SORT_MAP.get(sort_key, ["POPULARITY_DESC"])
        variables: dict[str, Any] = {
            "page": max(1, int(page)),
            "perPage": max(1, int(limit)),
            "sort": sort_list,
        }
        if genre:
            variables["genre"] = genre
        if sort_key == "airing":
            variables["status"] = "RELEASING"

        cache_key = f"browse:{genre or ''}:{sort_key}:{variables['page']}:{variables['perPage']}"
        try:
            data = self._query(cache_key, _PAGE_QUERY, variables)
        except AniListError:
            return self._curated_page(
                genre=genre, page=variables["page"], limit=variables["perPage"]
            )

        page_obj = data.get("Page") or {}
        info = page_obj.get("pageInfo") or {}
        media_list = page_obj.get("media") or []
        items = [_normalize_media(m) for m in media_list if isinstance(m, dict) and m.get("id")]
        total = int(info.get("total") or len(items))
        has_more = bool(info.get("hasNextPage"))
        return items, total, has_more

    def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        clean = str(query or "").strip()
        if not clean:
            return []
        variables = {
            "page": 1,
            "perPage": max(1, int(limit)),
            "sort": ["SEARCH_MATCH"],
            "search": clean,
        }
        data = self._query(f"search:{clean.lower()}:{limit}", _PAGE_QUERY, variables)
        page_obj = data.get("Page") or {}
        media_list = page_obj.get("media") or []
        return [_normalize_media(m) for m in media_list if isinstance(m, dict) and m.get("id")]

    def details(self, anilist_id: int) -> dict[str, Any]:
        aid = int(anilist_id)
        try:
            data = self._query(f"details:{aid}", _DETAILS_QUERY, {"id": aid})
        except AniListError:
            for item in _CURATED_ANIME:
                if item["id"] == aid:
                    return {**item, "airing_schedule": [], "similar": []}
            raise
        media = data.get("Media")
        if not isinstance(media, dict) or not media.get("id"):
            raise AniListError(f"Anime {aid} not found")

        item = _normalize_media(media)
        sched_nodes = ((media.get("airingSchedule") or {}).get("nodes")) or []
        airing_schedule = [
            {"episode": int(n["episode"]), "airingAt": n.get("airingAt")}
            for n in sched_nodes
            if isinstance(n, dict) and isinstance(n.get("episode"), int)
        ]
        rec_nodes = ((media.get("recommendations") or {}).get("nodes")) or []
        similar: list[dict[str, Any]] = []
        seen: set[int] = {aid}
        for rn in rec_nodes:
            rec = rn.get("mediaRecommendation") if isinstance(rn, dict) else None
            if not isinstance(rec, dict) or not rec.get("id"):
                continue
            rid = int(rec["id"])
            if rid in seen:
                continue
            seen.add(rid)
            similar.append(_normalize_media(rec))
        item["airing_schedule"] = airing_schedule
        item["similar"] = similar
        return item

    def _curated_page(
        self, *, genre: str | None, page: int, limit: int
    ) -> tuple[list[dict[str, Any]], int, bool]:
        pool = list(_CURATED_ANIME)
        if genre:
            wanted = genre.strip().lower()
            pool = [a for a in pool if any(g.lower() == wanted for g in a.get("genres", []))]
        start = (max(1, page) - 1) * limit
        sliced = [dict(a) for a in pool[start : start + limit]]
        return sliced, len(pool), start + limit < len(pool)


_CURATED_ANIME: list[dict[str, Any]] = [
    {
        "id": 16498,
        "anilist_id": 16498,
        "title": "Attack on Titan",
        "romaji_title": "Shingeki no Kyojin",
        "year": 2013,
        "rating": 8.5,
        "format": "TV",
        "status": "FINISHED",
        "episodes": 25,
        "genres": ["Action", "Drama", "Fantasy", "Mystery"],
        "poster": "",
        "banner": "",
        "studios": ["Wit Studio"],
        "overview": (
            "Centuries ago, mankind was slaughtered to near extinction by monstrous "
            "humanoid creatures called Titans."
        ),
        "media_type": "tv",
        "kind": "anime",
        "source": "AniList",
    },
    {
        "id": 101922,
        "anilist_id": 101922,
        "title": "Demon Slayer: Kimetsu no Yaiba",
        "romaji_title": "Kimetsu no Yaiba",
        "year": 2019,
        "rating": 8.3,
        "format": "TV",
        "status": "FINISHED",
        "episodes": 26,
        "genres": ["Action", "Adventure", "Drama", "Fantasy", "Supernatural"],
        "poster": "",
        "banner": "",
        "studios": ["ufotable"],
        "overview": "A family is attacked by demons and only two members survive.",
        "media_type": "tv",
        "kind": "anime",
        "source": "AniList",
    },
    {
        "id": 154587,
        "anilist_id": 154587,
        "title": "Frieren: Beyond Journey's End",
        "romaji_title": "Sousou no Frieren",
        "year": 2023,
        "rating": 9.1,
        "format": "TV",
        "status": "FINISHED",
        "episodes": 28,
        "genres": ["Adventure", "Drama", "Fantasy"],
        "poster": "",
        "banner": "",
        "studios": ["Madhouse"],
        "overview": (
            "The elf mage Frieren and her courageous fellow adventurers have defeated "
            "the Demon King."
        ),
        "media_type": "tv",
        "kind": "anime",
        "source": "AniList",
    },
    {
        "id": 21519,
        "anilist_id": 21519,
        "title": "Your Name.",
        "romaji_title": "Kimi no Na wa.",
        "year": 2016,
        "rating": 8.6,
        "format": "MOVIE",
        "status": "FINISHED",
        "episodes": 1,
        "genres": ["Drama", "Romance", "Supernatural"],
        "poster": "",
        "banner": "",
        "studios": ["CoMix Wave Films"],
        "overview": (
            "Two teenagers share a profound, magical connection upon discovering "
            "they are swapping bodies."
        ),
        "media_type": "movie",
        "kind": "anime",
        "source": "AniList",
    },
    {
        "id": 21,
        "anilist_id": 21,
        "title": "One Piece",
        "romaji_title": "ONE PIECE",
        "year": 1999,
        "rating": 8.8,
        "format": "TV",
        "status": "RELEASING",
        "episodes": None,
        "genres": ["Action", "Adventure", "Comedy", "Drama", "Fantasy"],
        "poster": "",
        "banner": "",
        "studios": ["Toei Animation"],
        "overview": (
            "Monkey D. Luffy sails with his crew of Straw Hat Pirates to find the "
            "legendary treasure One Piece."
        ),
        "media_type": "tv",
        "kind": "anime",
        "source": "AniList",
    },
]
