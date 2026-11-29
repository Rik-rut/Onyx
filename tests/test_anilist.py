"""Offline tests for the keyless AniList GraphQL client and anime endpoints."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from starlette.testclient import TestClient

from arr.config.settings import DEFAULTS, Config
from arr.metadata.anilist import AniListClient
from arr.web.app import create_app

ANILIST = "https://anilist.test/graphql"


def make_cfg(tmp_path: Path) -> Config:
    return Config(
        values=dict(
            DEFAULTS,
            anilist_base_url=ANILIST,
            download_root=str(tmp_path / "downloads"),
            library_root=str(tmp_path / "downloads"),
        )
    )


ANILIST_PAGE = {
    "data": {
        "Page": {
            "pageInfo": {"total": 42, "currentPage": 1, "lastPage": 3, "hasNextPage": True},
            "media": [
                {
                    "id": 154587,
                    "title": {
                        "english": "Frieren: Beyond Journey's End",
                        "romaji": "Sousou no Frieren",
                        "native": "葬送のフリーレン",
                    },
                    "format": "TV",
                    "status": "FINISHED",
                    "episodes": 28,
                    "seasonYear": 2023,
                    "startDate": {"year": 2023},
                    "averageScore": 91,
                    "genres": ["Adventure", "Drama", "Fantasy"],
                    "description": "An <b>elf</b> mage sets out on a journey.",
                    "coverImage": {
                        "extraLarge": "https://img.anilist.test/frieren.jpg",
                        "large": "",
                    },
                    "bannerImage": "https://img.anilist.test/frieren-banner.jpg",
                    "studios": {"nodes": [{"name": "Madhouse"}]},
                },
                {
                    "id": 21519,
                    "title": {
                        "english": "Your Name.",
                        "romaji": "Kimi no Na wa.",
                        "native": "君の名は。",
                    },
                    "format": "MOVIE",
                    "status": "FINISHED",
                    "episodes": 1,
                    "seasonYear": 2016,
                    "startDate": {"year": 2016},
                    "averageScore": 86,
                    "genres": ["Drama", "Romance"],
                    "description": "Body swap.",
                    "coverImage": {"extraLarge": "", "large": "https://img.anilist.test/yourname.jpg"},
                    "bannerImage": "",
                    "studios": {"nodes": [{"name": "CoMix Wave Films"}]},
                },
            ],
        }
    }
}

ANILIST_DETAILS = {
    "data": {
        "Media": {
            "id": 154587,
            "title": {
                "english": "Frieren: Beyond Journey's End",
                "romaji": "Sousou no Frieren",
                "native": "葬送のフリーレン",
            },
            "format": "TV",
            "status": "FINISHED",
            "episodes": 3,
            "duration": 24,
            "seasonYear": 2023,
            "startDate": {"year": 2023},
            "averageScore": 91,
            "genres": ["Adventure", "Drama", "Fantasy"],
            "description": "An elf mage journey.",
            "coverImage": {"extraLarge": "https://img.anilist.test/frieren.jpg", "large": ""},
            "bannerImage": "https://img.anilist.test/frieren-banner.jpg",
            "studios": {"nodes": [{"name": "Madhouse"}]},
            "airingSchedule": {
                "nodes": [
                    {"episode": 1, "airingAt": 1696000000},
                    {"episode": 2, "airingAt": 1696604800},
                ]
            },
            "recommendations": {
                "nodes": [
                    {
                        "mediaRecommendation": {
                            "id": 101,
                            "title": {
                                "english": "Violet Evergarden",
                                "romaji": "Violet Evergarden",
                            },
                            "format": "TV",
                            "seasonYear": 2018,
                            "startDate": {"year": 2018},
                            "averageScore": 87,
                            "genres": ["Drama", "Fantasy"],
                            "coverImage": {
                                "extraLarge": "https://img.anilist.test/violet.jpg",
                                "large": "",
                            },
                        }
                    }
                ]
            },
        }
    }
}


@pytest.fixture
def test_cfg(tmp_path: Path) -> Config:
    return make_cfg(tmp_path)


@pytest.fixture
def client(test_cfg: Config, tmp_path: Path) -> TestClient:
    c = TestClient(create_app(test_cfg, auth_path=tmp_path / "auth.toml"))
    c.post("/api/auth/login", json={"username": "admin", "password": "1234"})
    return c


def test_anilist_browse_caches_and_maps_variables(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    with respx.mock:
        route = respx.post(ANILIST).mock(return_value=httpx.Response(200, json=ANILIST_PAGE))
        items, total, has_more = AniListClient(cfg, cache_dir=tmp_path).browse(
            genre="Fantasy", sort="rating", page=2, limit=20
        )
        # Second identical call hits disk/memory cache without HTTP POST.
        items2, _, _ = AniListClient(cfg, cache_dir=tmp_path).browse(
            genre="Fantasy", sort="rating", page=2, limit=20
        )

    assert route.call_count == 1
    sent = json.loads(route.calls.last.request.content.decode("utf-8"))
    assert sent["variables"]["genre"] == "Fantasy"
    assert sent["variables"]["sort"] == ["SCORE_DESC"]
    assert sent["variables"]["page"] == 2
    assert total == 42
    assert has_more is True
    assert items[0]["title"] == "Frieren: Beyond Journey's End"
    assert items[0]["romaji_title"] == "Sousou no Frieren"
    assert items[0]["rating"] == 9.1
    assert items[0]["media_type"] == "tv"
    assert items[1]["media_type"] == "movie"
    assert items2 == items


def test_anilist_offline_falls_back_to_curated(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    with respx.mock:
        respx.post(ANILIST).mock(return_value=httpx.Response(503))
        items, total, has_more = AniListClient(cfg, cache_dir=tmp_path).trending(page=1, limit=20)
    assert len(items) >= 3
    assert total == len(items)
    assert has_more is False


def test_anime_browse_and_details_endpoints(client: TestClient, test_cfg: Config) -> None:
    # Put an episode on disk in tv-shows/ using the Romaji title to verify dual-title matching.
    ep_dir = (
        Path(test_cfg.get("library_root"))
        / "tv-shows"
        / "Sousou no Frieren (2023)"
        / "Season 01"
    )
    ep_dir.mkdir(parents=True)
    (ep_dir / "Sousou no Frieren - S01E01.mkv").write_bytes(b"x" * 64)

    with respx.mock:
        respx.post(ANILIST).mock(
            side_effect=[
                httpx.Response(200, json=ANILIST_PAGE),
                httpx.Response(200, json=ANILIST_DETAILS),
            ]
        )
        browse = client.get(
            "/api/discover/browse?media_type=anime&genre=Fantasy&sort=rating&page=1"
        )
        assert browse.status_code == 200
        bdata = browse.json()
        assert bdata["media_type"] == "anime"
        assert bdata["sort"] == "rating"
        assert bdata["has_more"] is True
        assert bdata["items"][0]["anilist_id"] == 154587

        details = client.get("/api/anime/154587/details")
        assert details.status_code == 200
        ddata = details.json()
        assert ddata["title"] == "Frieren: Beyond Journey's End"
        assert ddata["in_library"] is True
        assert len(ddata["episodes_list"]) == 3
        assert ddata["episodes_list"][0]["available"] is True
        assert ddata["episodes_list"][1]["available"] is False
        assert ddata["similar"][0]["title"] == "Violet Evergarden"


def test_anime_releases_supports_anime_flag_and_alt_title_fallback(
    client: TestClient, test_cfg: Config
) -> None:
    from unittest.mock import patch

    from arr.core.models import MediaType, Release

    romaji_release = Release(
        indexer="nyaa",
        title="Sousou no Frieren - 05 [1080p].mkv",
        raw_title="[SubsPlease] Sousou no Frieren - 05 (1080p) [ABC123].mkv",
        infohash="c" * 40,
        magnet="magnet:?xt=urn:btih:" + "c" * 40,
        seeds=50,
        peers=10,
        size_bytes=500_000_000,
        resolution="1080p",
        media_type=MediaType.TV,
        episode=5,
    )

    seen_queries: list[str] = []

    async def fake_fan_out(q, _cfg):
        seen_queries.append(q.text)
        if "Frieren" in q.text and "Sousou" not in q.text:
            return []
        return [romaji_release]

    with patch("arr.pipeline._fan_out", side_effect=fake_fan_out):
        resp = client.get(
            "/api/releases/tv?title=Frieren&season=1&episode=5&anime=true&alt_title=Sousou%20no%20Frieren"
        )
    assert resp.status_code == 200
    rows = resp.json()
    assert len(rows) == 1
    assert rows[0]["season_label"] == "EP005"
    assert seen_queries == ["Frieren", "Sousou no Frieren"]
