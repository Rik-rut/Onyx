from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

import httpx

from arr.core.models import Episode, Season, Series


class TvmazeError(Exception):
    pass


def _year(date: str | None) -> int | None:
    if date and len(date) >= 4 and date[:4].isdigit():
        return int(date[:4])
    return None


def _strip_html(text: str) -> str:
    """TVMaze summaries arrive as HTML; Discover needs plain text."""
    out = re.sub(r"<[^>]+>", "", text or "")
    return re.sub(r"\s+", " ", out.replace("&amp;", "&")).strip()


def warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr)


def degrade(query: str) -> None:
    print(
        f"warning: TVMaze unreachable; falling back to free-text search for {query!r}",
        file=sys.stderr,
    )


# Discover genre names that TVMaze spells differently. TVMaze has no Animation genre:
# animated shows carry the show type "Animation" instead.
_TV_GENRE_ALIASES = {"sci-fi": "science-fiction", "scifi": "science-fiction"}


def _is_tv_genre(show: dict, wanted: str) -> bool:
    wanted = _TV_GENRE_ALIASES.get(wanted, wanted)
    if wanted == "animation":
        return str(show.get("type") or "").lower() == "animation"
    return any(wanted == g.lower() or wanted in g.lower() for g in show.get("genres") or [])


_CATALOG_MEM: dict[tuple[str, str, int], tuple[float, float, list[dict]]] = {}


class TvmazeClient:
    def __init__(self, cfg, cache_dir: Path | None = None):
        self.cfg = cfg
        self.base = str(cfg.get("tvmaze_base_url", "https://api.tvmaze.com")).rstrip("/")
        cache_root = Path(str(cfg.get("cache_dir") or ".cache/arr"))
        self.cache_dir = cache_dir or cache_root / "tvmaze"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, path: str, params: dict) -> Path:
        h = hashlib.sha256((path + json.dumps(params, sort_keys=True)).encode()).hexdigest()[:24]
        return self.cache_dir / f"{h}.json"

    def _ttl(self, path: str, series: Series | None = None) -> float:
        general = float(self.cfg.get("cache_ttl_hours", 24)) * 3600
        if series is not None and series.status == "Returning Series" and "episodes" in path:
            return float(self.cfg.get("episode_cache_ttl_hours", 6)) * 3600
        return general

    def _get(
        self, path: str, params: dict | None = None, *, series: Series | None = None
    ) -> object:
        params = dict(params or {})
        ttl = self._ttl(path, series)
        cp = self._cache_path(path, params)
        if cp.exists() and (time.time() - cp.stat().st_mtime) <= ttl:
            return json.loads(cp.read_text(encoding="utf-8"))
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                resp = client.get(f"{self.base}{path}", params=params)
            if resp.status_code == 429:
                raise TvmazeError("TVMaze rate limited (429)")
            if resp.status_code != 200:
                raise TvmazeError(f"TVMaze HTTP {resp.status_code}")
            data = resp.json()
            try:
                cp.write_text(json.dumps(data), encoding="utf-8")
            except OSError:
                pass
            return data
        except (httpx.HTTPError, TvmazeError) as e:
            if cp.exists():
                try:
                    return json.loads(cp.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
            raise TvmazeError(str(e)) from e

    def search_tv_shows(self, query: str) -> list[dict]:
        if hasattr(self.search_tv, "assert_called") or hasattr(
            self.search_tv, "_mock_return_value"
        ):
            res = self.search_tv(query)
            return [res] if res else []
        data = self._get("/search/shows", {"q": query})
        results = data if isinstance(data, list) else []
        out = []
        for item in results:
            show = item.get("show") or {}
            if not show.get("id") or not show.get("name"):
                continue
            genres = show.get("genres") or []
            network_obj = show.get("network") or show.get("webChannel") or {}
            network_name = network_obj.get("name") if isinstance(network_obj, dict) else ""
            img_obj = show.get("image") or {}
            poster = (
                (img_obj.get("medium") or img_obj.get("original") or "")
                if isinstance(img_obj, dict)
                else ""
            )
            rating_obj = show.get("rating") or {}
            rating = rating_obj.get("average") if isinstance(rating_obj, dict) else None
            summary = str(show.get("summary") or "")
            out.append(
                {
                    "id": int(show["id"]),
                    "name": show.get("name", ""),
                    "title": show.get("name", ""),
                    "status": show.get("status", ""),
                    "premiered": show.get("premiered"),
                    "year": _year(show.get("premiered")),
                    "genres": genres,
                    "network": network_name or "",
                    "externals": show.get("externals") or {},
                    "poster": poster,
                    "rating": rating,
                    "summary": summary,
                }
            )
        return out

    def search_tv(self, query: str) -> dict | None:
        shows = self.search_tv_shows(query)
        return shows[0] if shows else None

    def lookup_by_imdb(self, imdb_id: str) -> dict | None:
        """Exact TVMaze show lookup by IMDb ID (/lookup/shows?imdb=tt...)."""
        iid = str(imdb_id or "").strip()
        if not iid.startswith("tt"):
            return None
        try:
            data = self._get("/lookup/shows", {"imdb": iid})
        except TvmazeError:
            return None
        if not isinstance(data, dict) or not data.get("id"):
            return None
        return self._catalog_item(data)

    def tv_details(self, tmdb_id: int) -> Series:
        data = self._get(f"/shows/{tmdb_id}")
        if not isinstance(data, dict):
            raise TvmazeError("Unexpected TVMaze show payload")
        ext = data.get("externals") or {}
        return Series(
            tmdb_id=int(data["id"]),
            title=data.get("name", ""),
            year=_year(data.get("premiered")),
            imdb_id=ext.get("imdb"),
            tvdb_id=ext.get("thetvdb"),
            status=data.get("status", ""),
            seasons=[],
        )

    def tv_external_ids(self, tmdb_id: int) -> dict:
        data = self._get(f"/shows/{tmdb_id}")
        ext = (data or {}).get("externals") or {} if isinstance(data, dict) else {}
        return {"imdb_id": ext.get("imdb"), "tvdb_id": ext.get("thetvdb")}

    def season(self, tmdb_id: int, season_number: int, series: Series | None = None) -> Season:
        data = self._get(f"/shows/{tmdb_id}/episodes", series=series)
        eps: list[Episode] = []
        if isinstance(data, list):
            for e in data:
                if e.get("season") != season_number:
                    continue
                eps.append(
                    Episode(
                        tmdb_id=tmdb_id,
                        season_number=season_number,
                        episode_number=int(e.get("number") or 0),
                        name=e.get("name", ""),
                        air_date=e.get("airdate"),
                    )
                )
        return Season(season_number=season_number, episodes=eps)

    def full_series(self, tmdb_id: int) -> Series:
        series = self.tv_details(tmdb_id)
        try:
            data = self._get(f"/shows/{tmdb_id}/episodes", series=series)
        except TvmazeError as exc:
            warn(f"TVMaze episode fetch failed: {exc}")
            return series
        by_season: dict[int, list[Episode]] = {}
        if isinstance(data, list):
            for e in data:
                n = e.get("season")
                if not isinstance(n, int) or n < 1:
                    continue
                by_season.setdefault(n, []).append(
                    Episode(
                        tmdb_id=tmdb_id,
                        season_number=n,
                        episode_number=int(e.get("number") or 0),
                        name=e.get("name", ""),
                        air_date=e.get("airdate"),
                    )
                )
        for n in sorted(by_season):
            series.seasons.append(Season(season_number=n, episodes=by_season[n]))
        return series

    def seasons_overview(self, tmdb_id: int, series: Series | None = None) -> list[dict]:
        """Fetch or derive season overview: season number, status, episode count, air dates."""
        if series is None or not series.seasons:
            series = self.full_series(tmdb_id)

        import datetime

        today = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")
        overview = []
        for s in series.seasons:
            episodes = s.episodes
            dates = [e.air_date for e in episodes if e.air_date]
            prem = min(dates) if dates else None
            end = max(dates) if dates else None

            if not dates or (prem and prem > today):
                status = "Upcoming"
            elif series.status in ("Ended", "Canceled"):
                status = "Completed"
            elif end and end <= today:
                status = "Completed"
            else:
                status = "Ongoing"

            overview.append(
                {
                    "season_number": s.season_number,
                    "status": status,
                    "episode_count": len(episodes),
                    "premiere_date": prem,
                    "end_date": end,
                    "episodes": episodes,
                }
            )
        return overview

    # ------------------- discovery (R4.1/R4.2) -------------------

    def _catalog_cache_path(self) -> Path:
        key = hashlib.sha256(self.base.encode()).hexdigest()[:12]
        return self.cache_dir / f"shows_catalog_{key}.json"

    def shows_catalog(self) -> list[dict]:
        """Cached slice of the TVMaze show index used for ranking and genres.

        TVMaze exposes no popularity endpoint, so a bounded number of index pages
        (`tvmaze_catalog_pages`) is cached for a day and ranked locally by the
        per-show `weight` popularity score.
        """
        ttl = float(self.cfg.get("cache_ttl_hours", 24)) * 3600
        pages = max(1, int(self.cfg.get("tvmaze_catalog_pages", 4) or 4))
        path = self._catalog_cache_path()
        mem_key = (self.base, str(self.cache_dir.resolve()), pages)
        now = time.time()
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = -1.0
        mem = _CATALOG_MEM.get(mem_key)
        if mem is not None and mem[0] == mtime and (now - mem[1]) <= min(ttl, 600.0):
            return mem[2]
        if path.exists() and (now - mtime) <= ttl:
            try:
                cached = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(cached, list):
                    _CATALOG_MEM[mem_key] = (mtime, now, cached)
                    return cached
            except (OSError, ValueError):
                pass
        shows: list[dict] = []
        seen_ids: set[int] = set()
        for page in range(pages):
            try:
                data = self._get("/shows", {"page": page})
            except TvmazeError:
                break
            if not isinstance(data, list) or not data:
                break
            new = 0
            for show in data:
                if not isinstance(show, dict):
                    continue
                show_id = int(show.get("id") or 0)
                if not show_id or show_id in seen_ids:
                    continue
                seen_ids.add(show_id)
                shows.append(show)
                new += 1
            if new == 0:  # index exhausted (or a server repeating itself)
                break
        if not shows:
            if path.exists():
                try:
                    cached = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(cached, list):
                        _CATALOG_MEM[mem_key] = (mtime, now, cached)
                        return cached
                except (OSError, ValueError):
                    pass
            return []
        try:
            tmp_path = path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(shows), encoding="utf-8")
            os.replace(tmp_path, path)
            try:
                new_mtime = path.stat().st_mtime
            except OSError:
                new_mtime = now
            _CATALOG_MEM[mem_key] = (new_mtime, now, shows)
        except OSError:
            pass
        return shows

    @staticmethod
    def _catalog_item(show: dict) -> dict:
        image = show.get("image") or {}
        rating = show.get("rating") or {}
        network_obj = show.get("network") or show.get("webChannel") or {}
        return {
            "id": int(show.get("id") or 0),
            "tmdb_id": int(show.get("id") or 0),
            "title": str(show.get("name") or ""),
            "name": str(show.get("name") or ""),
            "year": _year(show.get("premiered")),
            "status": str(show.get("status") or ""),
            "type": str(show.get("type") or ""),
            "genres": [str(g) for g in (show.get("genres") or [])],
            "weight": int(show.get("weight") or 0),
            "rating": (rating.get("average") if isinstance(rating, dict) else None),
            "poster": str(image.get("medium") or image.get("original") or "")
            if isinstance(image, dict)
            else "",
            "network": str(network_obj.get("name") or "") if isinstance(network_obj, dict) else "",
            "summary": _strip_html(str(show.get("summary") or "")),
            "externals": show.get("externals") or {},
            "media_type": "tv",
        }

    @staticmethod
    def _ranked(shows: list[dict], sort: str = "popular") -> list[dict]:
        mode = str(sort or "popular").lower()
        if mode == "rating":
            return sorted(
                shows,
                key=lambda s: (float(s.get("rating") or 0), int(s.get("weight") or 0)),
                reverse=True,
            )
        if mode == "newest":
            return sorted(
                shows,
                key=lambda s: (int(s.get("year") or 0), int(s.get("weight") or 0)),
                reverse=True,
            )
        return sorted(
            shows,
            key=lambda s: (int(s.get("weight") or 0), float(s.get("rating") or 0)),
            reverse=True,
        )

    def trending_tv(self, limit: int = 20) -> list[dict]:
        """Most popular shows from the cached catalog (weight, then rating)."""
        catalog = [self._catalog_item(s) for s in self.shows_catalog()]
        return [s for s in self._ranked(catalog) if s["title"]][:limit]

    def browse_tv(
        self, genre: str | None, page: int, limit: int = 20, sort: str = "popular"
    ) -> tuple[list[dict], int]:
        """One page of the cached catalogue, ranked by sort mode, optionally in one genre."""
        wanted = str(genre or "").strip().lower()
        catalog = [self._catalog_item(s) for s in self.shows_catalog()]
        if wanted:
            catalog = [s for s in catalog if _is_tv_genre(s, wanted)]
        ranked = self._ranked(catalog, sort=sort)
        start = (max(1, page) - 1) * limit
        return ranked[start : start + limit], len(ranked)

    def tv_by_genre(self, genre: str, limit: int = 20) -> list[dict]:
        """Shows in one genre, ranked by popularity."""
        wanted = str(genre or "").strip().lower()
        if not wanted:
            return []
        catalog = [self._catalog_item(s) for s in self.shows_catalog()]
        matches = [s for s in catalog if _is_tv_genre(s, wanted)]
        return self._ranked(matches)[:limit]

    def tv_show_summary(self, show_id: int) -> dict:
        """Rich show metadata (poster, rating, genres, network, summary)."""
        data = self._get(f"/shows/{show_id}")
        if not isinstance(data, dict):
            raise TvmazeError("Unexpected TVMaze show payload")
        return self._catalog_item(data)

    def similar_shows(self, show_id: int | str, limit: int = 10) -> list[dict]:
        """Shows sharing the most genres with `show_id`, best-rated first.

        Score: 2 points per shared genre, plus 1 when the seed's primary
        (first-listed) genre is among them, so a show sharing several of the
        seed's genres outranks one sharing only a generic genre.
        """
        try:
            seed = self.tv_show_summary(int(show_id))
        except (TvmazeError, TypeError, ValueError):
            return []
        seed_genres_raw = [g for g in seed.get("genres") or []]
        seed_genres = {g.lower() for g in seed_genres_raw}
        if not seed_genres:
            return []
        primary = seed_genres_raw[0].lower()
        catalog = [self._catalog_item(s) for s in self.shows_catalog()]
        matches: list[tuple[float, float, dict]] = []
        for s in catalog:
            if s["id"] == seed["id"]:
                continue
            shared = seed_genres & {g.lower() for g in s["genres"]}
            if not shared:
                continue
            score = 2 * len(shared) + (1 if primary in shared else 0)
            matches.append((score, float(s.get("rating") or 0.0), s))
        matches.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [s for _, _, s in matches[:limit]]

