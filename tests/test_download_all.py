"""Offline tests for profile-driven POST /api/queue/download/all."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient

from arr.config.settings import DEFAULTS, Config
from arr.core.models import MediaType, Query, Release
from arr.core.parsing import Scored
from arr.web.app import create_app


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    vals = dict(DEFAULTS)
    vals["download_root"] = str(tmp_path / "downloads")
    vals["library_root"] = str(tmp_path / "downloads")
    return Config(values=vals)


@pytest.fixture
def client(cfg: Config, tmp_path: Path) -> TestClient:
    app = create_app(cfg, auth_path=tmp_path / "auth.toml")
    c = TestClient(app)
    c.post("/api/auth/login", json={"username": "admin", "password": "1234"})
    return c


def _rel(
    title: str,
    infohash: str,
    *,
    seeds: int = 10,
    size_bytes: int = 500_000_000,
    resolution: str = "1080p",
    is_pack: bool = False,
) -> Release:
    return Release(
        indexer="eztv",
        title=title,
        infohash=infohash,
        magnet=f"magnet:?xt=urn:btih:{infohash}",
        media_type=MediaType.TV,
        seeds=seeds,
        peers=2,
        size_bytes=size_bytes,
        resolution=resolution,
        is_pack=is_pack,
    )


def _scored(rel: Release, *, res_rank: int = 0) -> Scored:
    return Scored(
        release=rel,
        score={
            "resolution_rank": res_rank,
            "seeders": rel.seeds,
            "source_rank": 0,
            "codec_rank": 0,
            "size_bytes": rel.size_bytes,
            "infohash": rel.infohash,
        },
    )


def test_download_all_720p_with_pack_fallback_and_disk_skip(
    client: TestClient, cfg: Config
) -> None:
    # Put S02E01 on disk so it gets skipped automatically.
    ep1 = Path(cfg.get("library_root")) / "tv-shows" / "Sample Show" / "Season 02" / "S02E01.mkv"
    ep1.parent.mkdir(parents=True)
    ep1.write_bytes(b"video")

    # Populate snapshot so _episode_exists checks the LibrarySnapshot.
    client.app.state.library_cache.refresh(cfg)

    s1_1080 = _rel("Sample.Show.S01.1080p", "h1108", seeds=200, resolution="1080p", is_pack=True)
    s1_720 = _rel("Sample.Show.S01.720p", "h1720", seeds=45, resolution="720p", is_pack=True)
    s2_pack_1080 = _rel(
        "Sample.Show.S02.1080p", "h2108", seeds=90, resolution="1080p", is_pack=True
    )
    s2e2_720_low = _rel("Sample.Show.S02E02.720p.A", "h22a", seeds=15, resolution="720p")
    s2e2_720_high = _rel("Sample.Show.S02E02.720p.B", "h22b", seeds=120, resolution="720p")

    async def fake_search(
        media_type: MediaType,
        query: str,
        conf: Config,
        season: int | None = None,
        episode: int | None = None,
        *,
        season_pack: bool = False,
        **kwargs,
    ):
        q = Query(media_type=media_type, text=query, season=season, episode=episode)
        if season == 1 and season_pack:
            rels = [s1_1080, s1_720]
            return rels, [_scored(s1_1080, res_rank=0), _scored(s1_720, res_rank=2)], q
        if season == 2 and season_pack:
            # No 720p pack for season 2 — triggers per-episode fallback.
            return [s2_pack_1080], [_scored(s2_pack_1080, res_rank=0)], q
        if season == 2 and episode == 2:
            rels = [s2e2_720_low, s2e2_720_high]
            return rels, [_scored(s2e2_720_low, res_rank=0), _scored(s2e2_720_high, res_rank=1)], q
        return [], [], q

    enqueued: list[tuple[str, int | None, int | None]] = []

    async def fake_enqueue(chosen: Release, conf: Config, **kwargs):
        enqueued.append((chosen.infohash, kwargs.get("season"), kwargs.get("episode")))
        return True, chosen.title

    with (
        patch("arr.pipeline.ensure_daemon", return_value=None),
        patch("arr.web.routes.queue.search_candidates", side_effect=fake_search),
        patch("arr.web.routes.queue.enqueue_release", side_effect=fake_enqueue),
    ):
        resp = client.post(
            "/api/queue/download/all",
            json={
                "title": "Sample Show",
                "tmdb_id": 99,
                "anime": False,
                "resolution": "720p",
                "strategy": "seeds",
                "prefer_packs": True,
                "seasons": [
                    {"season_number": 1, "episodes": [1, 2]},
                    {"season_number": 2, "episodes": [1, 2, 3]},
                ],
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["skipped_existing"] == 1  # S02E01
    assert body["queued_count"] == 2
    assert enqueued == [
        ("h1720", 1, None),   # Season 1 packed in 720p
        ("h22b", 2, 2),       # Season 2 fell back to E02 (highest seeds in 720p)
    ]
    assert body["not_found"] == [{"season": 2, "episode": 3}]


def test_download_all_size_strategy_and_anime_hints(client: TestClient) -> None:
    small = _rel("Frieren - 01 [720p]", "sm1", seeds=10, size_bytes=150_000_000, resolution="720p")
    big = _rel("Frieren - 01 [1080p]", "bg1", seeds=90, size_bytes=900_000_000, resolution="1080p")
    seen_calls: list[dict] = []

    async def fake_search(media_type: MediaType, query: str, conf: Config, **kwargs):
        seen_calls.append({"query": query, **kwargs})
        q = Query(media_type=media_type, text=query)
        return [big, small], [_scored(big, res_rank=0), _scored(small, res_rank=2)], q

    with (
        patch("arr.pipeline.ensure_daemon", return_value=None),
        patch("arr.web.routes.queue.search_candidates", side_effect=fake_search),
        patch(
            "arr.web.routes.queue.enqueue_release",
            new_callable=AsyncMock,
            return_value=(True, "queued"),
        ),
    ):
        resp = client.post(
            "/api/queue/download/all",
            json={
                "title": "Frieren",
                "alt_title": "Sousou no Frieren",
                "anime": True,
                "resolution": "any",
                "strategy": "size",
                "prefer_packs": False,
                "seasons": [{"season_number": 1, "episodes": [1]}],
            },
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["queued_count"] == 1
    assert data["queued"][0]["infohash"] == "sm1"
    assert seen_calls[0]["anime"] is True
    assert seen_calls[0]["alt_title"] == "Sousou no Frieren"


def test_download_all_unchecked_packs_sets_exclude_packs_and_skips_packs(
    client: TestClient,
) -> None:
    """When prefer_packs=False on Western TV, episode search must pass exclude_packs=True."""
    pack = _rel(
        "Magical Sempai S01 1080p Dual Audio BDRip 10 bits AAC x265-EMBER",
        "badpack",
        seeds=50,
        resolution="1080p",
        is_pack=True,
    )
    seen_calls: list[dict] = []

    async def fake_search(media_type: MediaType, query: str, conf: Config, **kwargs):
        seen_calls.append({"query": query, **kwargs})
        q = Query(media_type=media_type, text=query, season=1, episode=3)
        return [pack], [_scored(pack, res_rank=0)], q

    with (
        patch("arr.pipeline.ensure_daemon", return_value=None),
        patch("arr.web.routes.queue.search_candidates", side_effect=fake_search),
        patch(
            "arr.web.routes.queue.enqueue_release",
            new_callable=AsyncMock,
            return_value=(True, "queued"),
        ) as mock_enq,
    ):
        resp = client.post(
            "/api/queue/download/all",
            json={
                "title": "The Mentalist",
                "tmdb_id": 116,
                "year": 2008,
                "anime": False,
                "resolution": "1080p",
                "strategy": "score",
                "prefer_packs": False,
                "seasons": [{"season_number": 1, "episodes": [3]}],
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert seen_calls[0]["exclude_packs"] is True
    assert body["queued_count"] == 0
    assert body["not_found"] == [{"season": 1, "episode": 3}]
    mock_enq.assert_not_awaited()

