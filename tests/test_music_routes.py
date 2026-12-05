"""The music section's HTTP surface (tasks 8.1, 8.2 and 8.4).

The sources are faked and the fetcher stubbed, because what is under test is
the shape of a response: what a rail looks like when one site answered and
another did not, and what the SPA needs from a watch row.  The database stays
real, so the counts the list view shows come from stored state rather than from
a wish.
"""

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from arr.config.settings import DEFAULTS, Config
from arr.core.models import (
    DownloadState,
    MusicKind,
    MusicPlaylist,
    MusicSource,
    MusicTrack,
)
from arr.db import DB
from arr.music.errors import MusicSourceError
from arr.music.fetcher import Fetched
from arr.music.jobs import SingleJob
from arr.music.sources import ChartData, MusicGenre, SearchBuckets
from arr.web.routes import music as music_routes
from arr.web.routes import search as search_routes

PLAYLIST_URL = "https://open.spotify.com/playlist/XYZ"
MIX_URL = "https://open.spotify.com/user/3v2c/playlist/3iAQj0Hptd5QehH8F1X"
ALL_SOURCES = ("deezer", "spotify", "youtube_music")


def track(index: int, **over) -> MusicTrack:
    values = {
        "source": MusicSource.SPOTIFY,
        "source_id": f"TRK{index}",
        "artist": "Artist One",
        "album": "Album One",
        "title": f"Track {index}",
        "track_number": index,
        "duration_ms": 180_000,
        "order": index,
    }
    values.update(over)
    return MusicTrack(**values)


class FakeReader:
    """A reader whose playlist can change between calls, and can fail."""

    def __init__(self, holder: dict) -> None:
        self.holder = holder

    async def read(
        self, source: str, kind: MusicKind, ref: str, covers: bool = True
    ) -> MusicPlaylist:
        if self.holder.get("error"):
            raise MusicSourceError(source, self.holder["error"])
        return MusicPlaylist(
            source=MusicSource.SPOTIFY,
            playlist_id=ref,
            name="Today's Top Hits",
            cover="https://c/1.jpg",
            kind=kind,
            tracks=list(self.holder["tracks"]),
            complete=bool(self.holder.get("complete", True)),
        )

    async def enrich(self, source: str, track: MusicTrack) -> None:
        # The same best-effort fill the real sources do: only blanks are filled,
        # and the call is recorded so a test can prove it happened.
        self.holder.setdefault("enrich_calls", []).append(
            (source, track.source_id, track.album, track.cover)
        )
        if not track.album:
            track.album = "Enriched Album"
            track.album_id = "ALB9"
        if not track.cover:
            track.cover = "https://c/enriched.jpg"


class StubFetcher:
    """Files one track where the music layout says it goes."""

    def __init__(self, holder: dict) -> None:
        self.holder = holder

    async def fetch_one(
        self, wanted, *, staging: Path, library_root: Path, folder: str | None = None
    ) -> Fetched:
        from arr.importer.layout import playlist_track_dest, track_dest

        # The route's job is to hand the fetcher a complete *wanted* row; keep
        # that hand-off observable without going near a real audio source.
        self.holder["wanted"] = {
            "artist": wanted.artist,
            "album": wanted.album,
            "album_id": wanted.album_id,
            "title": wanted.title,
            "cover": wanted.cover,
            "source": wanted.source.value,
            "source_id": wanted.source_id,
        }
        if self.holder.get("fail"):
            return Fetched(reason="no audio within 3s of the expected 180s")
        staging.mkdir(parents=True, exist_ok=True)
        payload = staging / "audio.mp3"
        payload.write_bytes(b"audio")
        if folder:
            destination = playlist_track_dest(
                library_root, folder, wanted.artist, wanted.title, ".mp3"
            )
        else:
            destination = track_dest(
                library_root,
                wanted.artist,
                wanted.album,
                wanted.track_number,
                wanted.title,
                ".mp3",
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        payload.replace(destination)
        return Fetched(
            ok=True,
            path=destination,
            source_id=wanted.source_id,
            duration_ms=180_000,
        )

    async def fetch_batch(
        self,
        tracks,
        *,
        staging: Path,
        library_root: Path,
        backfill=False,
        folder: str | None = None,
        on_start=None,
        on_finish=None,
    ):
        # The live per-track callbacks _sync passes: fire them around each
        # fetch exactly as the real fetcher does, so a sweep here settles
        # rows one by one instead of only at the end.
        out = []
        for index, t in enumerate(tracks):
            if on_start is not None:
                on_start(index, t)
            result = await self.fetch_one(
                t, staging=staging, library_root=library_root, folder=folder
            )
            out.append(result)
            if on_finish is not None:
                on_finish(index, t, result)
        return out


class FakeSources:
    """Discovery for the rails: chosen sources fail, the rest answer."""

    def __init__(self) -> None:
        self.tracks = [track(1), track(2)]
        self.empty = False
        self.trending_down: tuple[str, ...] = ()
        self.curated_down: tuple[str, ...] = ()
        self.search_down: tuple[str, ...] = ()
        self.chart_data = ChartData(
            tracks=[track(1), track(2)],
            albums=[self.card("Album One", MusicKind.ALBUM, "ALB1")],
            playlists=[self.card("Today's Top Hits", MusicKind.PLAYLIST, "PLS1")],
            genres=[MusicGenre("0", "All"), MusicGenre("132", "Pop")],
        )
        self.chart_down = False
        self.genres_down = False
        self.chart_calls: list[tuple[str, str, int]] = []
        self.enrich_calls: list[tuple[str, str, str, str]] = []

    async def charts(
        self, kind: str, genre: str = "0", limit: int = 0
    ) -> tuple[ChartData, dict[str, str]]:
        self.chart_calls.append((kind, genre, limit))
        errors = {"deezer": "unreachable"} if self.chart_down or self.genres_down else {}
        data = self.chart_data
        if self.chart_down:
            data = ChartData(
                genres=[] if self.genres_down else list(self.chart_data.genres)
            )
        elif self.genres_down:
            data = ChartData(
                tracks=list(self.chart_data.tracks),
                albums=list(self.chart_data.albums),
                playlists=list(self.chart_data.playlists),
            )
        return data, errors

    async def enrich(self, source: str, track: MusicTrack) -> None:
        self.enrich_calls.append((source, track.source_id, track.album, track.cover))
        if not track.album:
            track.album = "Enriched Album"
            track.album_id = "ALB9"
        if not track.cover:
            track.cover = "https://c/enriched.jpg"

    async def trending(self, limit: int = 0) -> tuple[list[MusicTrack], dict[str, str]]:
        errors = {name: "unreachable" for name in self.trending_down}
        if set(self.trending_down) >= set(ALL_SOURCES):
            return [], errors
        return list(self.tracks)[: limit or None], errors

    async def curated(self, limit: int = 0) -> tuple[list[MusicPlaylist], dict[str, str]]:
        errors = {name: "unreachable" for name in self.curated_down}
        if set(self.curated_down) >= set(ALL_SOURCES):
            return [], errors
        return [self.card("Today's Top Hits", MusicKind.PLAYLIST, "PLS1")], errors

    async def search(self, q: str, limit: int = 0) -> tuple[SearchBuckets, dict[str, str]]:
        errors = {name: "unreachable" for name in self.search_down}
        if set(self.search_down) >= set(ALL_SOURCES):
            return SearchBuckets(), errors
        if self.empty:
            return SearchBuckets(), errors
        return (
            SearchBuckets(
                tracks=list(self.tracks),
                albums=[self.card("Album One", MusicKind.ALBUM, "ALB1")],
                playlists=[self.card("Today's Top Hits", MusicKind.PLAYLIST, "PLS1")],
            ),
            errors,
        )

    async def read(
        self, source: str, kind: MusicKind, ref: str, covers: bool = True
    ) -> MusicPlaylist:
        return MusicPlaylist(
            source=MusicSource.SPOTIFY,
            playlist_id=ref,
            name="Today's Top Hits",
            cover="https://c/1.jpg",
            kind=kind,
            tracks=list(self.tracks),
        )

    async def resolve(self, url: str) -> tuple[MusicPlaylist | None, dict[str, str]]:
        from arr.music.sources import parse_link

        link = parse_link(url)
        if link is None:
            return None, {"music": "no reader"}
        return (
            MusicPlaylist(
                source=MusicSource.SPOTIFY,
                playlist_id=link.ref,
                name="Today's Top Hits",
                cover="https://c/1.jpg",
                kind=link.kind,
                tracks=list(self.tracks),
            ),
            {},
        )

    async def status(self) -> dict[str, dict[str, str]]:
        return {
            "spotify": {"status": "online", "detail": ""},
            "deezer": {"status": "offline", "detail": "unreachable"},
        }

    def card(self, name: str, kind: MusicKind, ref: str) -> MusicPlaylist:
        return MusicPlaylist(
            source=MusicSource.DEEZER,
            playlist_id=ref,
            name=name,
            cover="https://c/1.jpg",
            kind=kind,
            tracks=list(self.tracks),
        )


@pytest.fixture
def music_cfg(tmp_path: Path) -> Config:
    values = dict(DEFAULTS)
    values["download_root"] = str(tmp_path / "downloads")
    values["library_root"] = str(tmp_path / "downloads")
    values["db_path"] = str(tmp_path / "arr.db")
    return Config(values=values)


@pytest.fixture
def client(music_cfg: Config, tmp_path: Path, monkeypatch) -> TestClient:
    from arr.web.app import create_app

    app = create_app(music_cfg, auth_path=tmp_path / "auth.toml")
    # The context manager keeps one event loop alive for the whole test, so a
    # background music job a route started keeps running until the test drains
    # it.  The poller must never reach for a real Transmission daemon.
    from unittest.mock import patch

    # The poller's own music timers stay out of these tests: every sweep and
    # purge they would fire is one the test starts and drains explicitly.
    monkeypatch.setattr("arr.web.app.MUSIC_SWEEP_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr("arr.web.app.MUSIC_PURGE_INTERVAL_SECONDS", 3600.0)
    with patch("arr.pipeline.ensure_daemon", return_value=None):
        with TestClient(app) as made:
            # Every /api/* route is session-gated; log in with the seeded account.
            made.post("/api/auth/login", json={"username": "admin", "password": "1234"})
            yield made


def drain(client: TestClient) -> None:
    """Wait for the background music jobs a route started to settle."""
    client.portal.call(client.app.state.music_jobs.drain)


@pytest.fixture
def sources(monkeypatch) -> FakeSources:
    fake = FakeSources()
    monkeypatch.setattr(music_routes, "source_service", lambda cfg: fake)
    return fake


@pytest.fixture
def watches(monkeypatch, music_cfg: Config, client: TestClient) -> dict:
    """Patch the watch seam: a real service, a real database, a fake reader.

    The holder is the test's dial: what the playlist lists, whether the fetcher
    fails, and how complete the read was.  A fresh database handle per request
    is what the route opens anyway, so its own ``close()`` cannot poison the
    next call.
    """
    from arr.music.watches import WatchService

    holder: dict = {"tracks": [track(1), track(2)], "fail": False, "complete": True, "error": ""}

    def make_service() -> WatchService:
        return WatchService(
            music_cfg,
            DB(str(music_cfg.get("db_path"))),
            sources=FakeReader(holder),
            fetcher=StubFetcher(holder),
        )

    monkeypatch.setattr(music_routes, "watch_service", lambda cfg: make_service())
    # The routes' background jobs (first sweep, check, manual download, retry)
    # build their service through the coordinator, not through the module seam.
    client.app.state.music_jobs.make_service = make_service
    return holder


def filed(tmp_path: Path, *names: str, under: str = "Todays Top Hits") -> list[Path]:
    """The files a download should have left under the music root.

    The default is a watch's playlist folder; a one-shot download passes its
    own ``under`` (the artist/album tree).
    """
    root = tmp_path / "downloads" / "music" / under
    return [root / name for name in names]


# ---------------------------------------------------------------------------
# 8.1 the rails, and their inline retry state


def test_trending_shows_what_answered_and_names_the_dead_site(
    client: TestClient, sources: FakeSources
) -> None:
    sources.trending_down = ("deezer",)
    resp = client.get("/api/music/trending")
    assert resp.status_code == 200, "one site down still renders"
    payload = resp.json()
    assert [row["title"] for row in payload["tracks"]] == ["Track 1", "Track 2"]
    assert payload["errors"] == {"deezer": "unreachable"}


def test_trending_fails_only_when_no_source_answered(
    client: TestClient, sources: FakeSources
) -> None:
    sources.trending_down = ALL_SOURCES
    resp = client.get("/api/music/trending")
    assert resp.status_code == 500, "nothing at all is the retry state"
    assert "Trending music unavailable" in resp.json()["detail"]


def test_the_curated_rail_degrades_the_same_way(
    client: TestClient, sources: FakeSources
) -> None:
    ok = client.get("/api/music/playlists")
    assert ok.status_code == 200
    assert ok.json()["playlists"][0]["name"] == "Today's Top Hits"

    sources.curated_down = ALL_SOURCES
    dead = client.get("/api/music/playlists")
    assert dead.status_code == 500


def test_source_state_is_reported_site_by_site(client: TestClient, sources: FakeSources) -> None:
    """Source state comes from one probe per site, not from a guess."""
    payload = client.get("/api/music/status").json()
    assert payload["deezer"]["status"] == "offline"
    assert payload["spotify"]["status"] == "online"


def test_a_query_with_no_matches_reports_nothing_without_failing(
    client: TestClient, sources: FakeSources
) -> None:
    sources.empty = True
    sources.search_down = ("deezer",)  # partial: the others answered, with nothing

    resp = client.get("/api/music/search?q=no such song")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["mode"] == "search"
    assert payload["tracks"] == [] and payload["albums"] == [] and payload["playlists"] == []


def test_a_query_no_source_can_answer_is_the_retry_state(
    client: TestClient, sources: FakeSources
) -> None:
    sources.search_down = ALL_SOURCES
    assert client.get("/api/music/search?q=zzz").status_code == 500


def test_a_pasted_link_opens_its_track_list_instead_of_being_searched(
    client: TestClient, sources: FakeSources
) -> None:
    resp = client.get("/api/music/search", params={"q": PLAYLIST_URL})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["mode"] == "link", "the playlist itself, not a text match on its URL"
    assert payload["playlist"]["name"] == "Today's Top Hits"
    assert len(payload["tracks"]) == 2


def test_a_personal_mix_is_refused_with_an_explanation(
    client: TestClient, sources: FakeSources
) -> None:
    resp = client.get("/api/music/search", params={"q": MIX_URL})
    assert resp.status_code == 400
    detail = resp.json()["detail"].lower()
    assert "mix" in detail or "listener" in detail, detail


def test_a_playlist_can_be_read_without_becoming_a_watch(
    client: TestClient, sources: FakeSources
) -> None:
    resp = client.get("/api/music/playlist", params={"url": PLAYLIST_URL})
    assert resp.status_code == 200
    assert resp.json()["playlist"]["name"] == "Today's Top Hits"
    assert client.get("/api/playlists").json() == [], "reading is not watching"


def test_an_unreadable_link_is_refused_not_searched(
    client: TestClient, sources: FakeSources
) -> None:
    resp = client.get("/api/music/playlist", params={"url": "https://example.com/thing"})
    assert resp.status_code == 400
    assert "no keyless reader" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# 5.1 chart tabs: one read, three buckets, isolated errors


def test_charts_songs_tab_carries_the_active_bucket_and_the_genre_filter(
    client: TestClient, sources: FakeSources
) -> None:
    resp = client.get("/api/music/charts", params={"kind": "songs", "genre": "132", "limit": 7})
    assert resp.status_code == 200
    payload = resp.json()
    assert list(payload) == [
        "kind",
        "genre",
        "items",
        "tracks",
        "albums",
        "playlists",
        "genres",
        "errors",
    ]
    assert payload["kind"] == "songs" and payload["genre"] == "132"
    assert [row["title"] for row in payload["items"]] == ["Track 1", "Track 2"]
    assert payload["items"] == payload["tracks"], "songs is the active bucket"
    assert payload["genres"] == [{"id": "0", "name": "All"}, {"id": "132", "name": "Pop"}]
    assert payload["errors"] == {}
    assert sources.chart_calls == [("songs", "132", 7)]


def test_charts_playlists_and_albums_tabs_keep_their_own_order(
    client: TestClient, sources: FakeSources
) -> None:
    playlists = client.get("/api/music/charts", params={"kind": "playlists"}).json()
    assert playlists["kind"] == "playlists" and playlists["genre"] == "0"
    assert playlists["items"] == playlists["playlists"]
    assert [row["name"] for row in playlists["items"]] == ["Today's Top Hits"]

    albums = client.get("/api/music/charts", params={"kind": "albums"}).json()
    assert albums["items"] == albums["albums"]
    assert [row["name"] for row in albums["items"]] == ["Album One"]
    assert sources.chart_calls == [("playlists", "0", 30), ("albums", "0", 30)]


def test_chart_limit_is_clamped_to_a_page_size(client: TestClient, sources: FakeSources) -> None:
    assert client.get("/api/music/charts", params={"limit": 0}).status_code == 422
    assert client.get("/api/music/charts", params={"limit": 101}).status_code == 422
    assert client.get("/api/music/charts", params={"kind": "artists"}).status_code == 422
    assert sources.chart_calls == []


def test_a_failed_chart_still_returns_genres_and_its_error(
    client: TestClient, sources: FakeSources
) -> None:
    sources.chart_down = True
    resp = client.get("/api/music/charts", params={"kind": "albums"})
    assert resp.status_code == 200, "one failed source does not fail the request"
    payload = resp.json()
    assert payload["items"] == [] and payload["albums"] == []
    assert [row["name"] for row in payload["genres"]] == ["All", "Pop"]
    assert payload["errors"] == {"deezer": "unreachable"}


def test_a_failed_genre_list_keeps_a_chart_that_did_answer(
    client: TestClient, sources: FakeSources
) -> None:
    sources.genres_down = True
    payload = client.get("/api/music/charts").json()
    assert [row["title"] for row in payload["items"]] == ["Track 1", "Track 2"]
    assert payload["genres"] == []
    assert payload["errors"] == {"deezer": "unreachable"}


def test_a_chart_with_nothing_at_all_is_the_retry_state(
    client: TestClient, sources: FakeSources
) -> None:
    sources.chart_down = True
    sources.genres_down = True
    dead = client.get("/api/music/charts")
    assert dead.status_code == 500
    assert "Charts unavailable" in dead.json()["detail"]


def test_compatibility_wrappers_keep_their_original_payload_shapes(
    client: TestClient, sources: FakeSources
) -> None:
    trending = client.get("/api/music/trending").json()
    assert set(trending) == {"tracks", "errors"}
    assert [row["title"] for row in trending["tracks"]] == ["Track 1", "Track 2"]
    curated = client.get("/api/music/playlists").json()
    assert set(curated) == {"playlists", "errors"}
    assert curated["playlists"][0]["name"] == "Today's Top Hits"
    assert sources.chart_calls == [], "the wrappers keep their own source path"


# ---------------------------------------------------------------------------
# 8.1 the watch routes


def test_adding_a_watch_files_its_tracks_and_reports_the_watch(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    resp = client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    assert resp.status_code == 200
    watch = resp.json()["watch"]
    assert watch["name"] == "Today's Top Hits", "the row is real, not a placeholder"
    assert watch["source"] == "spotify" and watch["interval_minutes"] == 60
    # The first sweep is a background job: the response returns with the watch
    # row and the tracks settle behind it, streaming to the Queue view.
    drain(client)
    row = client.get("/api/playlists").json()[0]
    assert row["done"] == 2, "its tracks began downloading at once"
    for name in ("Artist One - Track 1.mp3", "Artist One - Track 2.mp3"):
        assert filed(tmp_path, name)[0].is_file()


def test_adding_the_same_link_twice_surfaces_the_existing_watch(
    client: TestClient, watches: dict
) -> None:
    assert client.post("/api/playlists", json={"url": PLAYLIST_URL}).status_code == 200
    drain(client)
    second = client.post("/api/playlists", json={"url": PLAYLIST_URL})
    assert second.status_code == 409
    assert "already watched" in second.json()["detail"]
    assert len(client.get("/api/playlists").json()) == 1, "and no second watch"


def test_adding_a_link_onyx_cannot_read_is_refused(
    client: TestClient, watches: dict
) -> None:
    resp = client.post("/api/playlists", json={"url": "https://example.com/playlist"})
    assert resp.status_code == 400
    assert "no keyless reader" in resp.json()["detail"]
    assert client.get("/api/playlists").json() == []


def test_the_watch_list_carries_counts_and_the_exported_file_name(
    client: TestClient, watches: dict
) -> None:
    client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    drain(client)
    row = client.get("/api/playlists").json()[0]
    assert row["track_count"] == 2 and row["done"] == 2 and row["failed"] == 0
    assert row["playlist_file"] == "Todays Top Hits.m3u"
    assert row["folder"] == "Todays Top Hits", "the card can link to its library folder"


def test_toggling_freezes_the_watch_and_keeps_its_interval(
    client: TestClient, watches: dict
) -> None:
    client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    drain(client)
    off = client.post("/api/playlists/1/toggle")
    assert off.status_code == 200
    watch = off.json()["watch"]
    assert watch["enabled"] == 0 and watch["interval_minutes"] == 60

    blocked = client.post("/api/playlists/1/check")
    assert blocked.status_code == 409, "a frozen watch ignores a manual check too"

    watches["tracks"] = [track(1), track(2), track(3)]
    on = client.post("/api/playlists/1/toggle", json={"enabled": True})
    assert on.json()["status"] == "enabled"
    synced = client.post("/api/playlists/1/check?wait=true")
    assert synced.status_code == 200
    assert synced.json()["sweep"]["downloaded"] == ["Track 3"], "re-enabling re-syncs"


def test_checking_now_downloads_only_what_is_new(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    drain(client)
    watches["tracks"] = [track(1), track(2), track(3)]
    sweep = client.post("/api/playlists/1/check?wait=true").json()["sweep"]
    assert sweep["downloaded"] == ["Track 3"], "an unchanged track is not fetched again"
    assert sweep["complete"] is True

    watches["tracks"] = [track(1), track(2), track(3)]
    again = client.post("/api/playlists/1/check?wait=true").json()["sweep"]
    assert again["downloaded"] == [] and again["checked_at"] > 0, "nothing new: nothing fetched"


def test_a_pruned_track_leaves_the_watch_and_the_exported_file(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    drain(client)
    watches["tracks"] = [track(2)]
    sweep = client.post("/api/playlists/1/check?wait=true").json()["sweep"]
    assert sweep["pruned"] == ["Track 1"]
    assert not filed(tmp_path, "Artist One - Track 1.mp3")[0].exists()
    exported = tmp_path / "downloads" / "music" / "Todays Top Hits" / "Todays Top Hits.m3u"
    listed = exported.read_text(encoding="utf-8")
    assert "Artist One - Track 2.mp3" in listed and "Artist One - Track 1.mp3" not in listed


def test_a_partial_read_downloads_but_retires_nothing(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    drain(client)
    watches["tracks"] = [track(2)]
    watches["complete"] = False
    sweep = client.post("/api/playlists/1/check?wait=true").json()["sweep"]
    assert sweep["pruned"] == [], "absent from a partial read means nothing"
    assert filed(tmp_path, "Artist One - Track 1.mp3")[0].is_file()


def test_a_failed_track_is_recorded_as_failed_not_misfiled(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    watches["fail"] = True
    resp = client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    assert resp.status_code == 200
    drain(client)
    row = client.get("/api/playlists").json()[0]
    assert row["done"] == 0 and row["failed"] == 2
    assert not filed(tmp_path, "Artist One - Track 1.mp3")[0].exists(), "nothing was filed"


def test_checking_or_toggling_an_unknown_watch_is_404(
    client: TestClient, watches: dict
) -> None:
    assert client.post("/api/playlists/9/toggle").status_code == 404
    assert client.post("/api/playlists/9/check").status_code == 404
    assert client.delete("/api/playlists/9").status_code == 404


def test_removing_a_watch_forgets_it_and_keeps_its_files(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    drain(client)
    assert client.delete("/api/playlists/1").status_code == 200
    assert client.get("/api/playlists").json() == []
    assert filed(tmp_path, "Artist One - Track 1.mp3")[0].is_file(), "forgetting is not deleting"


def test_a_selected_track_downloads_on_its_own(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    resp = client.post(
        "/api/music/track",
        json={
            "artist": "Artist One",
            "title": "Track 1",
            "album": "Album One",
            "track_number": 1,
            "duration_ms": 180_000,
            "source": "spotify",
            "source_id": "TRK1",
        },
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "downloaded"
    assert payload["path"].replace("\\", "/") == "music/Artist One/Album One/01 - Track 1.mp3"
    assert filed(tmp_path, "01 - Track 1.mp3", under="Artist One/Album One")[0].is_file()


def test_a_track_with_no_matching_audio_stays_a_retry(
    client: TestClient, watches: dict
) -> None:
    watches["fail"] = True
    resp = client.post(
        "/api/music/track",
        json={"artist": "Artist One", "title": "Track 1", "duration_ms": 180_000},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "failed"
    assert "no audio within" in resp.json()["reason"]


def test_a_sparse_row_is_enriched_before_the_fetcher_sees_it(
    client: TestClient, watches: dict
) -> None:
    resp = client.post(
        "/api/music/track",
        json={
            "artist": "Artist One",
            "title": "Track 1",
            "duration_ms": 180_000,
            "source": "spotify",
            "source_id": "TRK1",
        },
    )
    assert resp.json()["status"] == "downloaded"
    wanted = watches["wanted"]
    assert wanted["artist"] == "Artist One", "the candidate cannot own the identity"
    assert wanted["album"] == "Enriched Album"
    assert wanted["album_id"] == "ALB9"
    assert wanted["cover"] == "https://c/enriched.jpg"
    assert watches["enrich_calls"] == [("spotify", "TRK1", "", "")]


def test_the_selected_rows_cover_and_album_id_survive_enrichment(
    client: TestClient, watches: dict
) -> None:
    resp = client.post(
        "/api/music/track",
        json={
            "artist": "Artist One",
            "title": "Track 1",
            "album": "Album One",
            "album_id": "ALB7",
            "cover": "https://c/row.jpg",
            "duration_ms": 180_000,
            "source": "deezer",
            "source_id": "TRK1",
        },
    )
    assert resp.json()["status"] == "downloaded"
    wanted = watches["wanted"]
    assert wanted["cover"] == "https://c/row.jpg"
    assert wanted["album_id"] == "ALB7"
    assert wanted["album"] == "Album One"
    assert watches["enrich_calls"] == [("deezer", "TRK1", "Album One", "https://c/row.jpg")]


# ---------------------------------------------------------------------------
# 11.3 downloading a pasted playlist whole


def test_a_pasted_playlist_downloads_whole_without_becoming_a_watch(
    client: TestClient, sources: FakeSources, watches: dict, tmp_path: Path, music_cfg: Config
) -> None:
    resp = client.post("/api/music/playlist/download?wait=true", json={"url": PLAYLIST_URL})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "done"
    assert payload["downloaded"] == 2 and payload["failed"] == 0
    assert [row["title"] for row in payload["results"]] == ["Track 1", "Track 2"]
    for name in ("Artist One - Track 1.mp3", "Artist One - Track 2.mp3"):
        assert filed(tmp_path, name)[0].is_file()
    assert client.get("/api/playlists").json() == [], "a batch is not a subscription"

    # A one-shot collection is stored, but never scheduled or listed as a watch.
    db = DB(str(music_cfg.get("db_path")))
    try:
        all_collections = db.list_music_watches(include_manual=True)
        assert len(all_collections) == 1
        row = all_collections[0]
        assert row["manual_only"] == 1 and row["enabled"] == 0
        assert row["last_checked_at"] is None
        assert payload["watch_id"] == row["id"]
        tracks = db.music_watch_tracks(int(row["id"]))
        assert [t["order_index"] for t in tracks] == [1, 2]
        assert all(t["downloaded"] == 1 for t in tracks)
    finally:
        db.close()
    # The exported file resolves from its own folder, in the source's order.
    from arr.music.export import read_playlist

    m3u = tmp_path / "downloads" / "music" / "Todays Top Hits" / "Todays Top Hits.m3u"
    assert m3u.is_file()
    assert [entry.path for entry in read_playlist(m3u)] == [
        "Artist One - Track 1.mp3",
        "Artist One - Track 2.mp3",
    ]


def test_repeating_a_manual_download_reuses_the_collection(
    client: TestClient, sources: FakeSources, watches: dict, music_cfg: Config
) -> None:
    first = client.post(
        "/api/music/playlist/download?wait=true", json={"url": PLAYLIST_URL}
    ).json()
    second = client.post(
        "/api/music/playlist/download?wait=true", json={"url": PLAYLIST_URL}
    ).json()
    assert second["watch_id"] == first["watch_id"]
    assert second["downloaded"] == 2 and second["failed"] == 0
    db = DB(str(music_cfg.get("db_path")))
    try:
        assert len(db.list_music_watches(include_manual=True)) == 1
        assert len(db.music_watch_tracks(int(first["watch_id"]))) == 2
    finally:
        db.close()


def test_manual_download_does_not_change_an_existing_watch(
    client: TestClient, sources: FakeSources, watches: dict, music_cfg: Config
) -> None:
    added = client.post(
        "/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 45}
    ).json()
    drain(client)
    watch_id = int(added["watch"]["id"])
    manual = client.post(
        "/api/music/playlist/download?wait=true", json={"url": PLAYLIST_URL}
    ).json()
    assert manual["watch_id"] == watch_id
    db = DB(str(music_cfg.get("db_path")))
    try:
        watch = db.music_watch(watch_id)
        assert watch["enabled"] == 1 and watch["manual_only"] == 0
        assert watch["interval_minutes"] == 45
        assert len(db.list_music_watches(include_manual=True)) == 1
    finally:
        db.close()


def test_a_failed_track_of_a_batch_is_reported_not_swallowed(
    client: TestClient, sources: FakeSources, watches: dict
) -> None:
    watches["fail"] = True
    resp = client.post("/api/music/playlist/download?wait=true", json={"url": PLAYLIST_URL})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["downloaded"] == 0 and payload["failed"] == 2
    assert all(row["status"] == "failed" and row["reason"] for row in payload["results"])
    assert payload["watch_id"], "a partial batch is still a persisted collection"


def test_a_manual_download_starts_promptly_and_reports_when_asked(
    client: TestClient, sources: FakeSources, watches: dict, tmp_path: Path
) -> None:
    """The default answer says the job started; the queue shows it live."""
    resp = client.post("/api/music/playlist/download", json={"url": PLAYLIST_URL})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "started"
    assert payload["playlist"]["name"] == "Today's Top Hits"
    drain(client)
    assert filed(tmp_path, "Artist One - Track 1.mp3")[0].is_file()


def test_a_check_starts_promptly_and_reports_when_asked(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    drain(client)
    watching = client.post("/api/playlists/1/check")
    assert watching.status_code == 200
    assert watching.json()["status"] == "checking"
    drain(client)
    row = client.get("/api/playlists").json()[0]
    assert row["done"] == 2


def test_a_batch_link_onyx_cannot_read_is_refused(
    client: TestClient, sources: FakeSources, watches: dict
) -> None:
    resp = client.post(
        "/api/music/playlist/download", json={"url": "https://example.com/playlist"}
    )
    assert resp.status_code == 400
    assert "no keyless reader" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# the music queue: manual collections, single jobs, retry and clear


def test_the_music_queue_carries_display_fields_and_collection_counts(
    client: TestClient, sources: FakeSources, watches: dict
) -> None:
    """A one-shot collection is queue work: it groups with cover, folder, counts."""
    client.post("/api/music/playlist/download?wait=true", json={"url": PLAYLIST_URL})
    payload = client.get("/api/queue/music").json()
    assert payload["total"] == 2 and payload["in_flight"] == 0
    row = payload["tracks"][0]
    assert row["cover"] == "https://c/1.jpg"
    assert row["folder"] == "Todays Top Hits"
    assert row["manual_only"] is True
    assert row["kind"] == "playlist"
    assert row["updated_at"] > 0
    collection = payload["collections"][0]
    assert collection["watch_id"] == row["watch_id"]
    assert collection["name"] == "Today's Top Hits"
    assert collection["done"] == 2 and collection["total"] == 2
    assert collection["failed"] == 0 and collection["in_flight"] == 0
    assert collection["folder"] == "Todays Top Hits"


def test_clear_done_hides_settled_rows_without_touching_files(
    client: TestClient, sources: FakeSources, watches: dict, tmp_path: Path
) -> None:
    client.post("/api/music/playlist/download?wait=true", json={"url": PLAYLIST_URL})
    cleared = client.post("/api/queue/music/clear", json={})
    assert cleared.status_code == 200
    assert cleared.json()["hidden"] == 2
    payload = client.get("/api/queue/music").json()
    assert payload["tracks"] == [] and payload["total"] == 0
    assert payload["collections"] == [], "a fully cleared collection leaves the group"
    assert filed(tmp_path, "Artist One - Track 1.mp3")[0].is_file(), "clearing is not deleting"


def test_clearing_never_hides_work_in_flight(
    client: TestClient, watches: dict, music_cfg: Config
) -> None:
    db = DB(str(music_cfg.get("db_path")))
    try:
        watch_id, _created = db.add_music_watch(
            link_key="deezer:playlist:Q1",
            source="deezer",
            kind="playlist",
            ref="Q1",
            url="https://www.deezer.com/playlist/1",
            name="Queued One",
        )
        db.add_music_watch_track(
            watch_id, match_key="a|fetching", state=DownloadState.DOWNLOADING.value
        )
        db.add_music_watch_track(
            watch_id, match_key="b|done", state=DownloadState.COMPLETED.value
        )
    finally:
        db.close()
    cleared = client.post("/api/queue/music/clear", json={})
    assert cleared.json()["hidden"] == 1, "only the settled row is hidden"
    payload = client.get("/api/queue/music").json()
    assert [row["state"] for row in payload["tracks"]] == [DownloadState.DOWNLOADING.value]
    assert payload["in_flight"] == 1


def test_retry_requeues_failed_watch_tracks_and_fetches_them_again(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    watches["fail"] = True
    client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    drain(client)
    queue = client.get("/api/queue/music").json()
    assert queue["in_flight"] == 0 and queue["total"] == 2
    assert all(row["state"] == DownloadState.FAILED.value for row in queue["tracks"])

    watches["fail"] = False
    retry = client.post("/api/queue/music/retry", json={"watch_id": 1})
    assert retry.status_code == 200
    assert retry.json()["requeued"] == 2
    # The retry re-entered the queued rows and swept the collection again.
    drain(client)
    row = client.get("/api/playlists").json()[0]
    assert row["done"] == 2 and row["failed"] == 0
    assert filed(tmp_path, "Artist One - Track 1.mp3")[0].is_file()


def test_retry_reruns_a_failed_single_track_job(
    client: TestClient, watches: dict, tmp_path: Path
) -> None:
    watches["fail"] = True
    first = client.post(
        "/api/music/track",
        json={"artist": "Artist One", "title": "Track 1", "source": "deezer", "source_id": "S1"},
    )
    assert first.json()["status"] == "failed"

    watches["fail"] = False
    retry = client.post("/api/queue/music/retry", json={"key": "single:deezer:S1"})
    assert retry.status_code == 200
    drain(client)
    payload = client.get("/api/queue/music").json()
    single = next(row for row in payload["tracks"] if row.get("single"))
    assert single["state"] == "completed"
    assert single["artist"] == "Artist One" and single["title"] == "Track 1"


def test_retry_of_an_unknown_single_key_is_a_404(client: TestClient) -> None:
    resp = client.post("/api/queue/music/retry", json={"key": "single:deezer:nope"})
    assert resp.status_code == 404
    assert client.post("/api/queue/music/retry", json={"key": "watch:1:x"}).status_code == 400


def test_single_track_jobs_ride_the_queue_feed_while_running(
    client: TestClient, watches: dict
) -> None:
    coordinator = client.app.state.music_jobs
    job = SingleJob(
        key="single:deezer:Q9", artist="Artist", title="Track", state="downloading"
    )
    coordinator.begin_single(job)
    try:
        payload = client.get("/api/queue/music").json()
        single = next(row for row in payload["tracks"] if row.get("single"))
        assert single["state"] == "downloading"
        assert single["watch_name"] == "Single tracks"
        assert payload["in_flight"] == 1
    finally:
        coordinator.drop_single(job.key)


def test_clearing_forgets_settled_single_jobs(client: TestClient) -> None:
    coordinator = client.app.state.music_jobs
    coordinator.begin_single(SingleJob(key="single:deezer:C1", state="completed"))
    cleared = client.post("/api/queue/music/clear", json={})
    assert cleared.json()["singles_forgotten"] == 1
    assert coordinator.single("single:deezer:C1") is None


def test_retry_single_collection_track_and_manual_collection_work(
    client: TestClient, sources: FakeSources, watches: dict, tmp_path: Path
) -> None:
    """Retrying one track by match_key or retrying a manual collection actually fetches it."""
    watches["fail"] = True
    client.post("/api/music/playlist/download?wait=true", json={"url": PLAYLIST_URL})
    queue = client.get("/api/queue/music").json()
    first = next(row for row in queue["tracks"] if row["title"] == "Track 1")
    assert first["match_key"]

    # Retrying one failed track in a manual collection transitions it to completed.
    watches["fail"] = False
    retry_one = client.post(
        "/api/queue/music/retry",
        json={"watch_id": first["watch_id"], "match_key": first["match_key"]},
    )
    assert retry_one.status_code == 200
    assert retry_one.json()["requeued"] == 1
    drain(client)

    after = client.get("/api/queue/music").json()
    states = {row["title"]: row["state"] for row in after["tracks"]}
    assert states["Track 1"] == DownloadState.COMPLETED.value
    assert states["Track 2"] == DownloadState.COMPLETED.value
    assert filed(tmp_path, "Artist One - Track 1.mp3")[0].is_file()


def test_retry_refuses_frozen_watch_with_409(
    client: TestClient, watches: dict
) -> None:
    watches["fail"] = True
    client.post("/api/playlists", json={"url": PLAYLIST_URL, "interval_minutes": 60})
    drain(client)
    client.post("/api/playlists/1/toggle", json={"enabled": False})
    resp = client.post("/api/queue/music/retry", json={"watch_id": 1})
    assert resp.status_code == 409


def test_single_track_download_reports_relative_destination_and_timestamp_in_queue(
    client: TestClient, watches: dict
) -> None:
    resp = client.post(
        "/api/music/track",
        json={
            "artist": "Artist One",
            "title": "Track 1",
            "album": "Album One",
            "track_number": 1,
            "duration_ms": 180_000,
            "source": "deezer",
            "source_id": "S_REL",
        },
    )
    assert resp.status_code == 200
    payload = client.get("/api/queue/music").json()
    single = next(row for row in payload["tracks"] if row["key"] == "single:deezer:S_REL")
    assert single["destination"].replace("\\", "/") == "Artist One/Album One/01 - Track 1.mp3"
    assert single["folder"] == "Artist One/Album One"
    assert single["updated_at"] > 0


# ---------------------------------------------------------------------------
# 6.2 the explicit repair endpoint


class StubRepairService:
    """A repair result with a call counter: explicit-only execution is observable."""

    def __init__(self, report) -> None:
        self.report = report
        self.calls = 0
        self.db = type("Db", (), {"close": lambda self: None})()

    async def repair(self):
        self.calls += 1
        return self.report


def test_repair_refuses_without_an_explicit_confirmation(
    client: TestClient, monkeypatch
) -> None:
    from arr.music.repair import RepairReport

    stub = StubRepairService(RepairReport())
    monkeypatch.setattr(music_routes, "repair_service", lambda cfg: stub)
    assert client.post("/api/music/repair").status_code == 400
    assert client.post("/api/music/repair", json={"confirm": False}).status_code == 400
    assert stub.calls == 0, "upgrade alone never repairs anything"
    assert client.post("/api/music/repair", json={"confirm": True}).status_code == 200
    assert stub.calls == 1


def test_repair_reports_partial_failure_per_track(client: TestClient, monkeypatch) -> None:
    from arr.music.repair import RepairReport

    report = RepairReport()
    report.add("repaired", "Track 1")
    report.add("skipped", "Track 2", "adopted file: Onyx did not download it")
    report.add("failed", "Track 3", "collision: Track 3.mp3 already exists")
    stub = StubRepairService(report)
    monkeypatch.setattr(music_routes, "repair_service", lambda cfg: stub)

    payload = client.post("/api/music/repair", json={"confirm": True}).json()
    assert (payload["repaired"], payload["skipped"], payload["failed"]) == (1, 1, 1)
    assert payload["results"] == [
        {"title": "Track 1", "status": "repaired", "reason": ""},
        {
            "title": "Track 2",
            "status": "skipped",
            "reason": "adopted file: Onyx did not download it",
        },
        {
            "title": "Track 3",
            "status": "failed",
            "reason": "collision: Track 3.mp3 already exists",
        },
    ]


def test_repair_route_protects_a_preexisting_file(
    client: TestClient, monkeypatch, music_cfg: Config, tmp_path: Path
) -> None:
    from arr.core.models import DownloadState, MusicSource
    from arr.music.repair import RepairService
    from arr.music.watches import match_key

    class Sources:
        async def read(self, source, kind, ref, covers=False):
            from arr.core.models import MusicPlaylist

            return MusicPlaylist(
                source=MusicSource.DEEZER,
                playlist_id=ref,
                name="Old Mix",
                tracks=[
                    track(1, source=MusicSource.DEEZER, source_id="1", artist="Artist One")
                ],
            )

        async def enrich(self, source, item):
            return None

    class Tagger:
        def __init__(self) -> None:
            self.calls = 0

        def tag(self, path, item, artwork, mime):
            self.calls += 1
            return path

    db = DB(str(music_cfg.get("db_path")))
    watch_id, _ = db.add_music_watch(
        link_key=db.link_key("deezer", "playlist", "1"),
        source="deezer",
        kind="playlist",
        ref="1",
        url="https://deezer.com/playlist/1",
        name="Old Mix",
    )
    old = tmp_path / "downloads" / "music" / "Old Mix" / "user-file.mp3"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"the person's own file")
    db.add_music_watch_track(
        watch_id,
        match_key=match_key("Artist One", "Track 1"),
        source_id="1",
        artist="Artist One",
        title="Track 1",
        path="Old Mix/user-file.mp3",
        state=DownloadState.COMPLETED,
        downloaded=False,
    )
    db.close()
    tagger = Tagger()
    monkeypatch.setattr(
        music_routes,
        "repair_service",
        lambda cfg: RepairService(cfg, DB(str(music_cfg.get("db_path"))), Sources(), tagger),
    )
    resp = client.post("/api/music/repair", json={"confirm": True})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["skipped"] == 1 and payload["repaired"] == 0
    assert "adopted" in payload["results"][0]["reason"]
    assert old.read_bytes() == b"the person's own file"
    assert tagger.calls == 0


# ---------------------------------------------------------------------------
# 10.3 hearing a row before buying it


@pytest.fixture
def acquirer(monkeypatch):
    """A fetch client for previews: it cuts a clip into the preview root.

    The real client reaches YouTube Music and yt-dlp; the route's contract is
    only about what it answers with, so the fake writes the file the same way
    the real cut would.
    """

    class FakePreview:
        def __init__(self) -> None:
            self.calls = 0
            self.refuse = ""
            self.asked_for: dict = {}

        async def preview(self, wanted, *, clip_dir: Path, seconds: int):
            from arr.music.fetcher import Preview

            self.calls += 1
            self.asked_for = {
                "artist": wanted.artist,
                "title": wanted.title,
                "duration_ms": wanted.duration_ms,
                "seconds": seconds,
            }
            if self.refuse:
                return Preview(reason=self.refuse)
            clip_dir.mkdir(parents=True, exist_ok=True)
            stem = f"preview-{wanted.source_id or wanted.title}"
            payload = clip_dir / f"{stem}.webm"
            payload.write_bytes(b"clip" * seconds)
            return Preview(
                ok=True, path=payload, source_id=wanted.source_id, seconds=seconds
            )

    fake = FakePreview()
    monkeypatch.setattr(music_routes, "acquirer_service", lambda cfg: fake)
    return fake


TRACK_QUERY = {
    "artist": "A$AP Rocky",
    "title": "HELICOPTER",
    "album": "Soundtrack",
    "duration_ms": 160966,
    "source": "spotify",
    "source_id": "TRK1",
}


def test_a_row_can_be_heard_before_it_is_downloaded(
    client: TestClient, acquirer, tmp_path: Path
) -> None:
    resp = client.get("/api/music/preview", params=TRACK_QUERY)
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "ready", payload
    assert payload["url"].startswith("/api/music/preview/clip/preview-TRK1")
    assert payload["seconds"] == 30, "a clip, not the recording"

    served = client.get(payload["url"])
    assert served.status_code == 200
    assert served.headers["accept-ranges"] == "bytes", "the player can seek inside it"
    assert served.content == b"clip" * 30

    # The row asked for was the one the download would use, length included.
    assert acquirer.asked_for["title"] == "HELICOPTER"
    assert acquirer.asked_for["duration_ms"] == 160966
    # And nothing was filed: hearing a track claims no file Onyx owns.
    music_root = tmp_path / "downloads" / "music"
    assert not music_root.exists() or list(music_root.rglob("*")) == []


def test_the_player_can_seek_inside_a_clip(client: TestClient, acquirer) -> None:
    client.get("/api/music/preview", params=TRACK_QUERY)
    url = client.get("/api/music/preview", params=TRACK_QUERY).json()["url"]
    partial = client.get(url, headers={"Range": "bytes=0-3"})
    assert partial.status_code == 206, "an <audio> element asks for ranges first"
    assert partial.content == b"clip"


def test_a_refused_preview_says_so_and_keeps_the_row(client: TestClient, acquirer) -> None:
    """Unavailability is a state on the row, never a failed request: the
    download action beside it still works."""
    acquirer.refuse = "YouTube refused the request as a bot"
    payload = client.get("/api/music/preview", params=TRACK_QUERY).json()
    assert payload["status"] == "unavailable"
    assert "bot" in payload["reason"]


def test_the_clip_route_only_serves_names_onyx_made(client: TestClient, acquirer) -> None:
    resp = client.get("/api/music/preview/clip/not-ours.webm")
    assert resp.status_code == 400, "a name Onyx did not cut is not served"
    missing = client.get("/api/music/preview/clip/preview-GONE123.webm")
    assert missing.status_code == 404, "an expired clip asks for a fresh one"


# ---------------------------------------------------------------------------
# 8.2 the Music tab of /search?q=, typed so it cannot leak


@pytest.fixture
def browse_sources(monkeypatch) -> None:
    """Stub the movie and TV search clients, and skip availability enrichment."""

    class FakeImdb:
        def __init__(self, cfg: Config) -> None:
            self.cfg = cfg

        def search_movies(self, q: str) -> list[dict]:
            return [{"title": "Dune (2021)", "type": "movie", "media_type": "movie"}]

    class FakeTvmaze:
        def __init__(self, cfg: Config) -> None:
            self.cfg = cfg

        def search_tv_shows(self, q: str) -> list[dict]:
            return [{"id": 42, "name": "Dune", "media_type": "tv"}]

    monkeypatch.setattr(search_routes, "ImdbClient", FakeImdb)
    monkeypatch.setattr(search_routes, "TvmazeClient", FakeTvmaze)
    monkeypatch.setattr(
        search_routes,
        "annotate_availability",
        lambda cfg, items, media_type, snapshot=None: items,
    )


def test_music_rows_never_appear_in_the_movies_or_tv_tabs(
    client: TestClient, sources: FakeSources, browse_sources: None
) -> None:
    movies = client.get("/api/search/movies?q=dune").json()
    shows = client.get("/api/search/tv?q=dune").json()
    music = client.get("/api/search/music?q=dune").json()

    assert [row["title"] for row in movies] == ["Dune (2021)"]
    assert [row["name"] for row in shows] == ["Dune"]
    every = [*music["tracks"], *music["albums"], *music["playlists"]]
    assert every, "the tab has results"
    assert {row["media_type"] for row in every} == {"music"}, "typed, so the tabs cannot mix"
    assert all(row.get("media_type") != "music" for row in movies)
    assert all(row.get("media_type") != "music" for row in shows)


def test_a_dead_music_source_leaves_the_other_tabs_visible(
    client: TestClient, sources: FakeSources, browse_sources: None
) -> None:
    sources.search_down = ALL_SOURCES
    assert client.get("/api/search/music?q=dune").status_code == 500, "the tab retries alone"
    assert client.get("/api/search/movies?q=dune").status_code == 200
    assert client.get("/api/search/tv?q=dune").status_code == 200


def test_a_partial_music_failure_still_shows_what_answered(
    client: TestClient, sources: FakeSources, browse_sources: None
) -> None:
    sources.search_down = ("deezer",)
    payload = client.get("/api/search/music?q=dune").json()
    assert payload["tracks"], "the surviving sources keep the tab visible"
    assert payload["errors"] == {"deezer": "unreachable"}


def test_a_pasted_link_resolves_in_the_search_tab_too(
    client: TestClient, sources: FakeSources
) -> None:
    """The palette and ``/search?q=`` both submit to this tab, so the link has
    to open there.

    Searching for the URL text was the reported bug: it returned no rows and
    no error, which reads as a broken app rather than as the wrong field.
    """
    payload = client.get("/api/search/music", params={"q": PLAYLIST_URL}).json()
    assert payload["mode"] == "link", "the playlist itself, not a text match on its URL"
    assert payload["playlist"]["name"] == "Today's Top Hits", "the tab says what it opened"
    assert payload["playlist"]["media_type"] == "music"
    assert payload["tracks"], "the link's own tracks are the rows"
    assert {row["media_type"] for row in payload["tracks"]} == {"music"}
    assert payload["albums"] == [] and payload["playlists"] == []


def test_a_link_that_needs_credentials_is_refused_in_every_surface(
    client: TestClient, sources: FakeSources
) -> None:
    """The refusal is the same sentence on both fields: neither fetches a
    different listener's version of a personal mix."""
    for path in ("/api/music/search", "/api/search/music"):
        resp = client.get(path, params={"q": MIX_URL})
        assert resp.status_code == 400, path
        detail = resp.json()["detail"].lower()
        assert "mix" in detail or "listener" in detail, path


# ---------------------------------------------------------------------------
# 8.4 the SPA routes reload, and the API stays JSON


def test_refreshing_the_music_routes_returns_the_spa(client: TestClient) -> None:
    entry = client.get("/").text
    for path in ("/music", "/playlists"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.text == entry, f"{path} must reload to the SPA document"


def test_an_unknown_api_path_stays_a_json_404(client: TestClient) -> None:
    resp = client.get("/api/music/nothing-like-this")
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "Not Found"}


# ---------------------------------------------------------------------------
# the music settings on PUT /api/config


def test_music_settings_round_trip_and_lossless_rejection(client: TestClient) -> None:
    from unittest.mock import patch

    with patch("arr.web.routes.config.save_config"):
        resp = client.put(
            "/api/config",
            json={
                "music_format": "320",
                "music_trash_days": 7,
                "music_write_m3u": False,
                "cookies_file": "C:/onyx/cookies.txt",
            },
        )
    assert resp.status_code == 200
    saved = resp.json()["config"]
    assert saved["music_format"] == "320"
    assert saved["music_trash_days"] == 7
    assert saved["music_write_m3u"] is False
    assert saved["cookies_file"] == "C:/onyx/cookies.txt"

    with patch("arr.web.routes.config.save_config"):
        bad = client.put("/api/config", json={"music_format": "flac"})
    assert bad.status_code == 400
    assert (
        client.get("/api/config").json()["music_format"] == "320"
    ), "a refused format leaves the saved configuration unchanged"

    with patch("arr.web.routes.config.save_config"):
        negative = client.put("/api/config", json={"music_trash_days": -1})
    assert negative.status_code == 400
    assert client.get("/api/config").json()["music_trash_days"] == 7

    with patch("arr.web.routes.config.save_config"):
        zero = client.put(
            "/api/config", json={"music_trash_days": 0, "music_format": "best"}
        )
    assert zero.status_code == 200
    assert zero.json()["config"]["music_trash_days"] == 0
    assert zero.json()["config"]["music_format"] == "best"
