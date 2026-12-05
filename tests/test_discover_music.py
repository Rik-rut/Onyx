"""Discover's global songs chart (task 8.1).

The chart is a bonus rail beside the movie/TV/anime feeds, so the interesting
cases are isolation ones: a chart outage must cost one line of text on its own
rail, never the payload of the rails that did answer.  The chart service is
injected, which keeps every case offline.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from arr.config.settings import DEFAULTS, Config
from arr.core.models import MusicSource, MusicTrack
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


@pytest.fixture
def media_sources(monkeypatch) -> dict[str, list[dict]]:
    """The three established rails answer, without any network access."""
    rails = {
        "movies": [{"title": "Heat", "imdb_id": "tt222", "poster": "https://img/movie.jpg"}],
        "tv": [{"title": "The Last of Us", "tmdb_id": 1403, "poster": "https://img/tv.jpg"}],
        "anime": [{"id": 154587, "anilist_id": 154587, "title": "Frieren", "poster": ""}],
    }
    monkeypatch.setattr(
        discover_routes.ImdbClient, "trending_movies", lambda self, limit=20: rails["movies"]
    )
    monkeypatch.setattr(
        discover_routes.ImdbClient, "trending_tv", lambda self, limit=20: rails["tv"]
    )
    monkeypatch.setattr(discover_routes.ImdbClient, "chart_total", lambda self, path: 99)
    monkeypatch.setattr(
        discover_routes.AniListClient,
        "trending",
        lambda self, page=1, limit=20: (rails["anime"], 30, True),
    )
    monkeypatch.setattr(
        discover_routes,
        "annotate_availability",
        lambda cfg, items, media_type, snapshot=None: items,
    )
    return rails


class FakeChartService:
    """A chart that answers, reports a source error, or raises."""

    def __init__(
        self,
        data: ChartData | None = None,
        errors: dict[str, str] | None = None,
        error: str = "",
    ) -> None:
        self.data = data or ChartData()
        self.errors = errors or {}
        self.error = error
        self.calls: list[tuple[tuple, dict]] = []

    async def charts(self, kind: str, genre: str = "0", limit: int = 0):
        self.calls.append(((kind,), {"genre": genre, "limit": limit}))
        if self.error:
            raise RuntimeError(self.error)
        return self.data, self.errors


def chart_track(index: int, cover: str) -> MusicTrack:
    return MusicTrack(
        source=MusicSource.DEEZER,
        source_id=f"TRK{index}",
        artist=f"Artist {index}",
        album=f"Album {index}",
        title=f"Song {index}",
        track_number=index,
        duration_ms=180_000 + index,
        cover=cover,
        url=f"https://deezer.test/track/{index}",
        order=index,
    )


def inject_chart(monkeypatch, fake: FakeChartService) -> FakeChartService:
    monkeypatch.setattr(discover_routes, "music_chart_service", lambda cfg: fake)
    return fake


def test_discover_adds_trending_songs_with_their_own_artwork(
    client: TestClient, media_sources: dict, monkeypatch
) -> None:
    tracks = [chart_track(1, "https://art.test/album1.jpg"), chart_track(2, "https://art.test/album2.jpg")]
    fake = inject_chart(monkeypatch, FakeChartService(ChartData(tracks=tracks)))

    resp = client.get("/api/discover")

    assert resp.status_code == 200
    data = resp.json()
    assert data["music_error"] == ""
    assert [row["title"] for row in data["trending_music"]] == ["Song 1", "Song 2"]
    first, second = data["trending_music"]
    # Each row carries its own album art, not a movie poster or a shared cover.
    assert first["cover"] == "https://art.test/album1.jpg"
    assert second["cover"] == "https://art.test/album2.jpg"
    assert first["cover"] != data["trending_movies"][0]["poster"]
    assert first["source"] == "deezer"
    assert first["source_id"] == "TRK1"
    assert first["artist"] == "Artist 1"
    assert first["album"] == "Album 1"
    assert first["track_number"] == 1
    assert first["duration_ms"] == 180_001
    assert first["url"] == "https://deezer.test/track/1"
    assert first["order"] == 1
    # The global songs chart, not a playlist or album bucket.
    assert fake.calls == [(("songs",), {"genre": "0", "limit": 20})]


def test_chart_failure_leaves_movie_tv_anime_payloads_intact(
    client: TestClient, media_sources: dict, monkeypatch
) -> None:
    inject_chart(monkeypatch, FakeChartService(error="Deezer is down"))

    resp = client.get("/api/discover")

    assert resp.status_code == 200
    data = resp.json()
    assert data["trending_music"] == []
    assert "Deezer is down" in data["music_error"]
    assert [item["title"] for item in data["trending_movies"]] == ["Heat"]
    assert [item["title"] for item in data["trending_tv"]] == ["The Last of Us"]
    assert [item["title"] for item in data["trending_anime"]] == ["Frieren"]
    assert data["spotlight"]["title"] == "Heat"
    assert data["totals"]["trending_anime"] == 30


def test_chart_source_error_is_a_music_only_message(
    client: TestClient, media_sources: dict, monkeypatch
) -> None:
    inject_chart(monkeypatch, FakeChartService(errors={"deezer": "chart read failed"}))

    data = client.get("/api/discover").json()

    assert data["trending_music"] == []
    assert data["music_error"] == "deezer: chart read failed"
    assert len(data["trending_movies"]) == 1
