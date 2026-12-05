"""The in-process music job coordinator.

Covers polish-music-queue-and-playlists 1.3.  The service behind the
coordinator is faked, so these tests are about the coordination itself: that
collection jobs run one at a time, that a watch is never swept twice, that
single tracks are tracked in memory, and that shutdown unwinds cleanly â€” all
without a real source, fetcher, or database.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from arr.config.settings import DEFAULTS, Config
from arr.music.fetcher import Fetched
from arr.music.jobs import (
    SINGLE_COMPLETED,
    SINGLE_FAILED,
    MusicJobCoordinator,
    SingleJob,
)


def cfg() -> Config:
    return Config(values=dict(DEFAULTS))


class FakeDB:
    def close(self) -> None:
        return None


class FakeReader:
    def __init__(self) -> None:
        self.enriched: list[str] = []

    async def enrich(self, source: str, track) -> None:
        self.enriched.append(track.title)


class FakeService:
    """A WatchService stand-in: the coordinator only calls these four verbs."""

    def __init__(self, *, sweep=None, due=None, purge=0, fetch=None) -> None:
        self.db = FakeDB()
        self.reader = FakeReader()
        self.staging_root = Path("staging")
        self.library_root = Path("library")
        self._sweep = sweep
        self._due = due or []
        self._purge = purge
        self.acquirer = _FakeAcquirer(fetch)
        self.swept: list[int] = []
        self.downloads: list = []

    async def sweep(self, watch_id):
        self.swept.append(int(watch_id))
        if self._sweep is not None:
            return await self._sweep(int(watch_id))
        return None

    async def download_manual(self, playlist):
        self.downloads.append(playlist)
        return None

    def due(self):
        return list(self._due)

    def purge_trash(self):
        return self._purge


class _FakeAcquirer:
    def __init__(self, fetch=None) -> None:
        self._fetch = fetch
        self.calls: list = []

    async def fetch_one(self, wanted, *, staging, library_root, folder=None):
        self.calls.append(wanted)
        if self._fetch is not None:
            return self._fetch(wanted)
        return Fetched(ok=True, path=Path("library/file.mp3"), source_id="YT1")


# ---------------------------------------------------------------------------
# collection jobs: serialized and deduplicated


def test_collection_jobs_run_one_at_a_time():
    async def scenario() -> int:
        active = 0
        peak = 0

        async def slow_sweep(watch_id):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return None

        service = FakeService(sweep=slow_sweep)
        coord = MusicJobCoordinator(cfg(), make_service=lambda: service)
        tasks = [coord.enqueue_sweep(wid) for wid in (1, 2, 3)]
        await asyncio.gather(*tasks)
        return peak

    assert asyncio.run(scenario()) == 1, "the serialization lock keeps one sweep in flight"


def test_a_watch_already_being_swept_is_not_swept_twice():
    async def scenario():
        release = asyncio.Event()
        started: list[int] = []

        async def blocking_sweep(watch_id):
            started.append(watch_id)
            await release.wait()
            return None

        service = FakeService(sweep=blocking_sweep)
        coord = MusicJobCoordinator(cfg(), make_service=lambda: service)
        first = coord.enqueue_sweep(7)
        await asyncio.sleep(0)  # let the first job reach the blocking sweep
        second = coord.enqueue_sweep(7)  # deduplicated: the same task comes back
        assert first is second
        assert started == [7]
        release.set()
        await first

    asyncio.run(scenario())


def test_enqueue_due_sweeps_every_watch_whose_interval_passed():
    async def scenario():
        service = FakeService(due=[{"id": 3}, {"id": 5}])
        coord = MusicJobCoordinator(cfg(), make_service=lambda: service)
        enqueued = coord.enqueue_due()
        await asyncio.gather(*[t for t in coord._tasks if not t.done()])
        return enqueued, sorted(service.swept)

    enqueued, swept = asyncio.run(scenario())
    assert enqueued == 2
    assert swept == [3, 5]


def test_purge_trash_runs_through_the_service():
    service = FakeService(purge=4)
    coord = MusicJobCoordinator(cfg(), make_service=lambda: service)
    assert coord.purge_trash() == 4


# ---------------------------------------------------------------------------
# single-track jobs: tracked in memory


def test_a_single_track_is_tracked_and_settles_completed():
    async def scenario():
        service = FakeService()
        coord = MusicJobCoordinator(cfg(), make_service=lambda: service)
        job = SingleJob(
            key=coord.single_key("deezer", "D1"),
            artist="Artist",
            title="Track",
            source="deezer",
            source_id="D1",
        )
        coord.begin_single(job)
        assert coord.single(job.key).state == "downloading"
        outcome = await coord.run_single(job)
        assert outcome["ok"] is True
        assert coord.single(job.key).state == SINGLE_COMPLETED
        assert coord.single(job.key).path == str(Path("library/file.mp3"))
        # The wanted track was enriched and fetched through the service.
        assert service.reader.enriched == ["Track"]
        assert [t.title for t in service.acquirer.calls] == ["Track"]

    asyncio.run(scenario())


def test_a_failed_single_track_is_recorded_with_its_reason():
    async def scenario():
        service = FakeService(
            fetch=lambda wanted: Fetched(reason="no audio within 3s of the expected 180s")
        )
        coord = MusicJobCoordinator(cfg(), make_service=lambda: service)
        job = SingleJob(key="single:deezer:D2", artist="A", title="T", source_id="D2")
        coord.begin_single(job)
        outcome = await coord.run_single(job)
        assert outcome["ok"] is False
        settled = coord.single(job.key)
        assert settled.state == SINGLE_FAILED
        assert "no audio" in settled.reason

    asyncio.run(scenario())


def test_forget_settled_clears_done_and_failed_but_leaves_in_flight():
    coord = MusicJobCoordinator(cfg(), make_service=lambda: FakeService())
    coord.begin_single(SingleJob(key="a", state=SINGLE_COMPLETED))
    coord.begin_single(SingleJob(key="b", state=SINGLE_FAILED))
    coord.begin_single(SingleJob(key="c", state="downloading"))
    assert coord.forget_settled_singles() == 2
    assert [job.key for job in coord.singles()] == ["c"]


def test_retry_single_reruns_a_failed_job_in_the_background():
    async def scenario():
        service = FakeService()
        coord = MusicJobCoordinator(cfg(), make_service=lambda: service)
        job = SingleJob(key="single:deezer:D3", artist="A", title="T", source_id="D3")
        coord.begin_single(job)
        task = coord.retry_single(job)
        await task
        assert coord.single(job.key).state == SINGLE_COMPLETED

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# lifecycle


def test_shutdown_cancels_background_jobs_and_stops_new_ones():
    async def scenario():
        release = asyncio.Event()

        async def blocking_sweep(watch_id):
            await release.wait()
            return None

        service = FakeService(sweep=blocking_sweep)
        coord = MusicJobCoordinator(cfg(), make_service=lambda: service)
        task = coord.enqueue_sweep(1)
        await asyncio.sleep(0)
        await coord.shutdown()
        assert task.cancelled() or task.done()
        # A stopped coordinator refuses new work instead of leaking tasks.
        assert coord.enqueue_sweep(2) is None
        assert coord.enqueue_due() == 0

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# web app wiring (1.4): startup recovery and the poller's own timers


def _web_cfg(tmp_path: Path, **extra) -> Config:
    vals = dict(DEFAULTS)
    vals["download_root"] = str(tmp_path / "downloads")
    vals["library_root"] = str(tmp_path / "downloads")
    # Pin the DB so the seeded row and the app's recovery read the same file.
    vals["db_path"] = str(tmp_path / "arr.db")
    vals.update(extra)
    return Config(values=vals)


def test_web_app_attaches_a_music_job_coordinator(tmp_path: Path) -> None:
    from arr.web.app import create_app

    app = create_app(_web_cfg(tmp_path), auth_path=tmp_path / "auth.toml")
    assert isinstance(app.state.music_jobs, MusicJobCoordinator)


def test_startup_fails_tracks_a_previous_exit_left_fetching(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    from arr.core.models import DownloadState
    from arr.pipeline import _db
    from arr.web.app import create_app

    web_cfg = _web_cfg(tmp_path)
    db = _db(web_cfg)
    watch_id, _created = db.add_music_watch(
        link_key="deezer:playlist:W1",
        source="deezer",
        kind="playlist",
        ref="1",
        url="https://www.deezer.com/playlist/1",
        name="Mixed",
    )
    db.add_music_watch_track(
        watch_id,
        match_key="artist|song",
        source_id="D1",
        artist="Artist",
        title="Song",
        state=DownloadState.DOWNLOADING.value,
    )
    db.close()

    # Entering the TestClient runs the lifespan, whose startup recovery marks
    # the stranded row failed before serving a single request.
    app = create_app(web_cfg, auth_path=tmp_path / "auth.toml")
    with TestClient(app):
        pass

    db = _db(web_cfg)
    try:
        row = db.music_watch_tracks(watch_id)[0]
    finally:
        db.close()
    assert row["state"] == DownloadState.FAILED.value
    assert row["reason"] == "Interrupted by server restart"


def test_poller_runs_music_sweep_and_purge_on_their_timers(
    tmp_path: Path, monkeypatch
) -> None:
    import time
    from unittest.mock import patch

    from starlette.testclient import TestClient

    import arr.web.app as app_module
    from arr.web.app import create_app

    # Zero-width timers so the poller's first tick fires both music actions.
    monkeypatch.setattr(app_module, "MUSIC_SWEEP_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(app_module, "MUSIC_PURGE_INTERVAL_SECONDS", 0.0)

    app = create_app(_web_cfg(tmp_path), auth_path=tmp_path / "auth.toml")
    calls: list[str] = []
    coordinator = app.state.music_jobs
    # Record the calls instead of sweeping a real (empty) library or trashing
    # real files: the tick plumbing is what this test is about.
    coordinator.enqueue_due = lambda: calls.append("sweep") or 0
    coordinator.purge_trash = lambda: calls.append("purge") or 0

    with patch("arr.pipeline.ensure_daemon", return_value=None):
        with TestClient(app):
            # The poller's first tick lands ~1s after startup; the test thread
            # sleeps while the app's loop runs in TestClient's own thread.
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                time.sleep(0.1)
                if "sweep" in calls and "purge" in calls:
                    break

    assert "sweep" in calls, "the poller ticks enqueue_due on its own timer"
    assert "purge" in calls, "the poller ticks purge_trash on its own timer"

