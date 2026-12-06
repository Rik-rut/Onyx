"""Curated-fallback discovery rails are flagged; live rails are not.

When an IMDb chart scrape fails, the rails answer with the curated fallback
list whose items carry the ``CURATED_DISCOVERY_NOTE`` source annotation. The
routes derive per-rail ``degraded`` flags from that annotation so the UI can
label the rail instead of passing static data off as live trending.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from arr.config.settings import DEFAULTS, Config
from arr.metadata.imdb import CURATED_DISCOVERY_NOTE
from arr.music.sources import ChartData
from arr.web.app import create_app
from arr.web.routes import discover as discover_routes


def make_cfg(tmp_path: Path) -> Config:
    return Config(
        values=dict(
            DEFAULTS,
            download_root=str(tmp_path / "downloads"),
            library_root=str(tmp_path / "downloads"),
            db_path=str(tmp_path / "arr.db"),
        )
    )


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    app = create_app(make_cfg(tmp_path), auth_path=tmp_path / "auth.toml")
    made = TestClient(app)
    made.post("/api/auth/login", json={"username": "admin", "password": "1234"})
    return made


@pytest.fixture(autouse=True)
def _no_real_daemon():
    with patch("arr.pipeline.ensure_daemon", return_value=None):
        yield


class _EmptyChartService:
    async def charts(self, kind: str, genre: str = "0", limit: int = 0):
        return ChartData(), {}


def _item(title: str, curated: bool) -> dict:
    item = {"title": title, "imdb_id": "tt000", "poster": "https://img/p.jpg"}
    if curated:
        item["source"] = CURATED_DISCOVERY_NOTE
    return item


def _inject_rails(monkeypatch, movies: list[dict], tv: list[dict]) -> None:
    monkeypatch.setattr(
        discover_routes.ImdbClient, "trending_movies", lambda self, limit=20: movies
    )
    monkeypatch.setattr(
        discover_routes.ImdbClient, "trending_tv", lambda self, limit=20: tv
    )
    monkeypatch.setattr(discover_routes.ImdbClient, "chart_total", lambda self, path: 0)
    monkeypatch.setattr(
        discover_routes.AniListClient, "trending", lambda self, page=1, limit=20: ([], 0, False)
    )
    monkeypatch.setattr(
        discover_routes,
        "annotate_availability",
        lambda cfg, items, media_type, snapshot=None: items,
    )
    monkeypatch.setattr(discover_routes, "music_chart_service", lambda cfg: _EmptyChartService())


def test_curated_rails_are_flagged_degraded(client: TestClient, monkeypatch) -> None:
    _inject_rails(
        monkeypatch,
        movies=[_item("Inception", curated=True)],
        tv=[_item("The Last of Us", curated=False)],
    )
    data = client.get("/api/discover").json()
    assert data["degraded"] == {"movies": True, "tv": False, "anime": False}


def test_live_rails_are_not_flagged(client: TestClient, monkeypatch) -> None:
    _inject_rails(
        monkeypatch,
        movies=[_item("Dune", curated=False)],
        tv=[_item("Severance", curated=False)],
    )
    data = client.get("/api/discover").json()
    assert data["degraded"] == {"movies": False, "tv": False, "anime": False}


def test_trending_endpoint_flags_curated_pages(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(
        discover_routes.ImdbClient,
        "trending_movies_page",
        lambda self, page=1, limit=20: ([_item("Inception", curated=True)], 1),
    )
    monkeypatch.setattr(
        discover_routes,
        "annotate_availability",
        lambda cfg, items, media_type, snapshot=None: items,
    )
    data = client.get("/api/discover/trending?category=movies").json()
    assert data["degraded"] is True


def test_trending_endpoint_live_page_is_not_flagged(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(
        discover_routes.ImdbClient,
        "trending_movies_page",
        lambda self, page=1, limit=20: ([_item("Dune", curated=False)], 1),
    )
    monkeypatch.setattr(
        discover_routes,
        "annotate_availability",
        lambda cfg, items, media_type, snapshot=None: items,
    )
    data = client.get("/api/discover/trending?category=movies").json()
    assert data["degraded"] is False
