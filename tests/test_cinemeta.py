"""Keyless Cinemeta live trending, year-first newest sorting, and TV IMDb lookup."""

from __future__ import annotations

import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
import respx
from starlette.testclient import TestClient

from arr.config.settings import DEFAULTS, Config
from arr.metadata.cinemeta import CinemetaClient
from arr.metadata.imdb import CURATED_DISCOVERY_NOTE, ImdbClient
from arr.metadata.tvmaze import TvmazeClient
from arr.web.app import create_app

CINEMETA = "https://cinemeta.test"
TVMAZE = "https://api.tvmaze.test"


def make_cfg(tmp_path: Path) -> Config:
    return Config(
        values=dict(
            DEFAULTS,
            cinemeta_base_url=CINEMETA,
            tvmaze_base_url=TVMAZE,
            cache_dir=str(tmp_path / "cache"),
            download_root=str(tmp_path / "downloads"),
            library_root=str(tmp_path / "downloads"),
        )
    )


def test_cinemeta_trending_movies_and_tv_skip_cross_type_and_cache(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    movie_metas = [
        {
            "imdb_id": "tt33764258",
            "name": "The Odyssey",
            "type": "movie",
            "year": "2026",
            "imdbRating": "8.4",
            "poster": "https://img.test/odyssey.jpg",
            "genres": ["Action", "Adventure"],
            "description": "An epic journey.",
        },
        {
            # Series leaked into movie catalog must be filtered out.
            "imdb_id": "tt0098936",
            "name": "Twin Peaks",
            "type": "series",
            "releaseInfo": "1990-1991",
            "imdbRating": "8.7",
        },
    ]
    with respx.mock:
        route = respx.get(f"{CINEMETA}/catalog/movie/top.json").mock(
            return_value=httpx.Response(200, json={"metas": movie_metas})
        )
        respx.get(f"{CINEMETA}/catalog/movie/top/skip=50.json").mock(
            return_value=httpx.Response(200, json={"metas": []})
        )
        client = CinemetaClient(cfg)
        first = client.trending_raw("movie", pages=2)
        second = client.trending_raw("movie", pages=2)

    assert route.call_count == 1
    assert len(first) == 1
    assert first[0]["imdb_id"] == "tt33764258"
    assert first[0]["year"] == 2026
    assert first[0]["rating"] == 8.4
    assert first[0]["source"] == "Cinemeta"
    assert first[0]["source"] != CURATED_DISCOVERY_NOTE
    assert second == first


def test_cinemeta_browse_newest_starts_at_current_year_and_drops_wrong_years(
    tmp_path: Path,
) -> None:
    cfg = make_cfg(tmp_path)
    cur = datetime.datetime.now(datetime.UTC).year
    prev = cur - 1

    this_year_metas = [
        {
            "imdb_id": "tt1000001",
            "name": "Brand New Show",
            "type": "series",
            "releaseInfo": f"{cur}–",
            "imdbRating": "8.2",
            "genres": ["Drama", "Sci-Fi"],
        },
        {
            # Miscataloged old entry inside current year's bucket must be excluded.
            "imdb_id": "tt0001993",
            "name": "Old Miscataloged Show",
            "type": "series",
            "releaseInfo": "1993",
            "genres": ["Drama"],
        },
    ]
    prev_year_metas = [
        {
            "imdb_id": "tt2000002",
            "name": "Last Year Hit",
            "type": "series",
            "releaseInfo": f"{prev}–",
            "imdbRating": "9.0",
            "genres": ["Drama"],
        },
    ]

    with respx.mock:
        respx.get(f"{CINEMETA}/catalog/series/year/genre={cur}.json").mock(
            return_value=httpx.Response(200, json={"metas": this_year_metas})
        )
        respx.get(f"{CINEMETA}/catalog/series/year/genre={prev}.json").mock(
            return_value=httpx.Response(200, json={"metas": prev_year_metas})
        )
        for older in range(prev - 1, max(1970, cur - 12) - 1, -1):
            respx.get(f"{CINEMETA}/catalog/series/year/genre={older}.json").mock(
                return_value=httpx.Response(200, json={"metas": []})
            )
        items, _total, _has_more = CinemetaClient(cfg).browse(
            "tv", genre=None, sort="newest", page=1, limit=20
        )

    assert [i["title"] for i in items] == ["Brand New Show", "Last Year Hit"]
    assert [i["year"] for i in items] == [cur, prev]


def test_cinemeta_browse_rating_sorts_strictly_by_imdb_rating(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    top_metas = [
        {"imdb_id": "tt1", "name": "Unrated New", "type": "series", "releaseInfo": "2026–"},
        {
            "imdb_id": "tt2",
            "name": "Great Show",
            "type": "series",
            "releaseInfo": "2025–",
            "imdbRating": "9.1",
        },
    ]
    rating_metas = [
        {
            "imdb_id": "tt3",
            "name": "Good Show",
            "type": "series",
            "releaseInfo": "2024–",
            "imdbRating": "8.4",
        },
    ]
    with respx.mock:
        respx.get(f"{CINEMETA}/catalog/series/top.json").mock(
            return_value=httpx.Response(200, json={"metas": top_metas})
        )
        respx.get(f"{CINEMETA}/catalog/series/top/skip=50.json").mock(
            return_value=httpx.Response(200, json={"metas": []})
        )
        respx.get(f"{CINEMETA}/catalog/series/imdbRating.json").mock(
            return_value=httpx.Response(200, json={"metas": rating_metas})
        )
        respx.get(f"{CINEMETA}/catalog/series/imdbRating/skip=50.json").mock(
            return_value=httpx.Response(200, json={"metas": []})
        )
        items, total, has_more = CinemetaClient(cfg).browse(
            "tv", genre=None, sort="rating", page=1, limit=20
        )

    assert [i["title"] for i in items] == ["Great Show", "Good Show"]
    assert total == 2
    assert has_more is False


def test_imdb_trending_prefers_live_cinemeta_without_waf(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    metas = [
        {
            "imdb_id": "tt33764258",
            "name": "The Odyssey",
            "type": "movie",
            "year": "2026",
            "imdbRating": "8.4",
            "poster": "https://img.test/odyssey.jpg",
        }
    ]
    with respx.mock:
        respx.get(f"{CINEMETA}/catalog/movie/top.json").mock(
            return_value=httpx.Response(200, json={"metas": metas})
        )
        respx.get(f"{CINEMETA}/catalog/movie/top/skip=50.json").mock(
            return_value=httpx.Response(200, json={"metas": []})
        )
        items = ImdbClient(cfg).trending_movies(limit=5)

    assert len(items) == 1
    assert items[0]["title"] == "The Odyssey"
    assert items[0]["year"] == 2026
    assert items[0]["source"] == "Cinemeta"


def test_tvmaze_lookup_by_imdb_and_tv_details_route_accepts_imdb_id(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    show_payload = {
        "id": 78665,
        "name": "Dexter: Resurrection",
        "status": "Running",
        "premiered": "2025-07-11",
        "genres": ["Crime", "Drama"],
        "externals": {"imdb": "tt33043892", "thetvdb": 456},
        "image": {"medium": "https://img.test/dexter.jpg"},
        "rating": {"average": 9.0},
        "summary": "<p>Dexter returns.</p>",
    }
    episodes_payload = [
        {"season": 1, "number": 1, "name": "Pilot", "airdate": "2025-07-11"},
    ]
    with respx.mock:
        respx.get(f"{TVMAZE}/lookup/shows", params={"imdb": "tt33043892"}).mock(
            return_value=httpx.Response(
                301, headers={"Location": f"{TVMAZE}/shows/78665"}
            )
        )
        respx.get(f"{TVMAZE}/shows/78665").mock(
            return_value=httpx.Response(200, json=show_payload)
        )
        respx.get(f"{TVMAZE}/shows/78665/episodes").mock(
            return_value=httpx.Response(200, json=episodes_payload)
        )
        respx.get(f"{TVMAZE}/shows").mock(
            return_value=httpx.Response(200, json=[show_payload])
        )
        found = TvmazeClient(cfg).lookup_by_imdb("tt33043892")
        assert found is not None and found["id"] == 78665

        with patch("arr.pipeline.ensure_daemon", return_value=None):
            client = TestClient(create_app(cfg, auth_path=tmp_path / "auth.toml"))
            client.post("/api/auth/login", json={"username": "admin", "password": "1234"})
            resp = client.get("/api/tv/tt33043892/details")

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == 78665
    assert body["title"] == "Dexter: Resurrection"
    assert len(body["seasons"]) == 1
