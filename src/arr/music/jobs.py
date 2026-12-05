"""In-process background music jobs: collection sweeps and single tracks.

Two kinds of work share one audio source and must not stampede it.  Collection
jobs â€” a watch's first sweep, ``Check now``, a manual ``Download all``, a retry,
and the scheduled ``sweep_due`` â€” run as background ``asyncio`` tasks behind a
single serialization lock, so YouTube backfills never run concurrently and a
watch that is already being swept is not swept twice.  Single-track downloads
are tracked in memory so the Queue view can show them while their own request
still awaits the outcome.

This is deliberately not a job broker: it is ``asyncio`` tasks inside the web
process, which is what keeps Onyx zero-config (no Redis, no Celery, no external
worker, and nothing here ever touches Transmission).  Each job opens its own
short-lived database handle, so a long sweep never holds the request's handle
and concurrent jobs cannot wedge SQLite.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass, field
from typing import Any

from ..config.settings import Config
from ..core.models import MusicSource, MusicTrack
from ..log import get_logger
from .watches import WatchService

logger = get_logger("music.jobs")

__all__ = ["MusicJobCoordinator", "SingleJob"]

# The states a single-track job moves through.  Plain strings, because they are
# what the Queue feed carries and what an in-memory job is read back as.
SINGLE_DOWNLOADING = "downloading"
SINGLE_COMPLETED = "completed"
SINGLE_FAILED = "failed"


def _value(value: Any) -> str:
    """A source/kind enum or a plain string, as its stable text form."""
    return str(getattr(value, "value", value))


@dataclass
class SingleJob:
    """One single-track download, tracked in memory for the Queue view.

    The job carries the wanted track's own catalogue identity, so a failed
    single can be re-run from the Queue view without asking the caller to send
    the metadata again.  Nothing here is persisted: a restart forgets the
    in-flight singles, which is fine because their request already returned.
    """

    key: str
    state: str = SINGLE_DOWNLOADING
    artist: str = ""
    title: str = ""
    album: str = ""
    album_id: str = ""
    cover: str = ""
    source: str = "deezer"
    source_id: str = ""
    track_number: int | None = None
    duration_ms: int = 0
    reason: str = ""
    path: str = ""
    updated_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "state": self.state,
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "album_id": self.album_id,
            "cover": self.cover,
            "source": self.source,
            "source_id": self.source_id,
            "track_number": self.track_number,
            "duration_ms": self.duration_ms,
            "reason": self.reason,
            "path": self.path,
            "updated_at": self.updated_at,
            "media_type": "music",
        }


class MusicJobCoordinator:
    """Serialize collection jobs, deduplicate them, and track single tracks.

    ``make_service`` builds a :class:`WatchService` over its own database handle;
    it is injectable so a test can watch the coordination without a real source
    or fetcher.  The lock is created lazily, on first use inside the event loop,
    so the coordinator can be built before a loop is running.
    """

    def __init__(
        self,
        cfg: Config,
        make_service: Callable[[], WatchService] | None = None,
    ) -> None:
        self.cfg = cfg
        # Public on purpose: the web layer and the route tests both swap the
        # service factory (fake sources/fetcher offline, real ones in prod).
        self.make_service = make_service or _default_make_service(cfg)
        self._lock: asyncio.Lock | None = None
        self._jobs: dict[Hashable, asyncio.Task] = {}
        self._singles: dict[str, SingleJob] = {}
        self._tasks: set[asyncio.Task] = set()
        self._stopping = False

    # ------------------------------------------------------------------
    # internals

    def _loop_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def _spawn(self, coro: Awaitable) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _guarded(self, factory: Callable[[], Awaitable]) -> Any:
        # One collection job at a time: the audio source is the scarce resource,
        # so a second sweep waits for the first rather than racing it.
        async with self._loop_lock():
            return await factory()

    def _enqueue(
        self, key: Hashable, factory: Callable[[], Awaitable]
    ) -> asyncio.Task | None:
        if self._stopping:
            return None
        running = self._jobs.get(key)
        if running is not None and not running.done():
            # Deduplicated: a watch already queued/running is not started twice.
            return running
        task = self._spawn(self._guarded(factory))
        self._jobs[key] = task
        return task

    # ------------------------------------------------------------------
    # collection jobs

    def enqueue_sweep(self, watch_id: int) -> asyncio.Task | None:
        """Run one watch's sweep in the background, at most one at a time."""
        wid = int(watch_id)
        return self._enqueue(("sweep", wid), lambda: self._sweep_job(wid))

    def enqueue_retry(self, watch_id: int) -> asyncio.Task | None:
        """Retry failed/queued rows of a watch or manual collection."""
        wid = int(watch_id)
        return self._enqueue(("sweep", wid), lambda: self._retry_job(wid))

    async def _retry_job(self, watch_id: int) -> Any:
        service = self.make_service()
        try:
            runner = getattr(service, "retry_collection", service.sweep)
            report = await runner(watch_id)
            if report is not None:
                logger.info(
                    f"Music retry {watch_id}: {len(report.downloaded)} downloaded, "
                    f"{len(report.failed)} failed"
                )
            return report
        except Exception as exc:
            logger.warning(f"Music retry {watch_id} failed: {exc}")
            return None
        finally:
            service.db.close()

    async def _sweep_job(self, watch_id: int) -> Any:
        service = self.make_service()
        try:
            report = await service.sweep(watch_id)
            logger.info(
                f"Music sweep {watch_id}: {len(report.downloaded)} downloaded, "
                f"{len(report.failed)} failed"
            )
            return report
        except Exception as exc:  # a failed sweep is logged, never raised to the loop
            logger.warning(f"Music sweep {watch_id} failed: {exc}")
            return None
        finally:
            service.db.close()

    def enqueue_download(self, playlist: Any) -> asyncio.Task | None:
        """Run a manual one-shot collection download in the background.

        Deduplicated by the collection's own identity, so clicking "Download all"
        twice does not start the same list twice.
        """
        key = (
            "download",
            _value(playlist.source),
            _value(playlist.kind),
            str(playlist.playlist_id or ""),
        )
        return self._enqueue(key, lambda: self._download_job(playlist))

    async def _download_job(self, playlist: Any) -> Any:
        service = self.make_service()
        try:
            return await service.download_manual(playlist)
        except Exception as exc:
            logger.warning(f"Manual music download failed: {exc}")
            return None
        finally:
            service.db.close()

    def enqueue_due(self) -> int:
        """Enqueue every watch whose interval has passed; the poller's call."""
        if self._stopping:
            return 0
        service = self.make_service()
        try:
            due = service.due()
        finally:
            service.db.close()
        enqueued = 0
        for watch in due:
            if self.enqueue_sweep(int(watch["id"])) is not None:
                enqueued += 1
        return enqueued

    def purge_trash(self) -> int:
        """Delete trashed files past the retention window (the poller's call)."""
        service = self.make_service()
        try:
            return service.purge_trash()
        finally:
            service.db.close()

    async def drain(self) -> None:
        """Await every pending job, including jobs a running job spawns.

        Production never calls this; it exists so a test (or a graceful-wait
        caller) can deterministically observe the outcome of background jobs
        instead of racing them.
        """
        while True:
            tasks = [task for task in self._tasks if not task.done()]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------
    # single-track jobs

    @staticmethod
    def single_key(source: str, source_id: str, match_key: str = "") -> str:
        """The in-memory key for one single-track download."""
        return f"single:{source}:{source_id or match_key}"

    def begin_single(self, job: SingleJob) -> None:
        job.updated_at = time.time()
        self._singles[job.key] = job

    def single(self, key: str) -> SingleJob | None:
        return self._singles.get(key)

    def singles(self) -> list[SingleJob]:
        return list(self._singles.values())

    def settle_single(
        self, key: str, *, state: str, path: str = "", reason: str = ""
    ) -> None:
        job = self._singles.get(key)
        if job is None:
            return
        job.state = state
        job.updated_at = time.time()
        if path:
            job.path = path
        if reason:
            job.reason = reason

    async def run_single(self, job: SingleJob) -> dict[str, Any]:
        """Fetch one track, settling the job's state, and report the outcome.

        The caller may await this (the download route does, so its response keeps
        its inline feedback) or hand it to :meth:`retry_single` to run in the
        background.  Either way the job's state is what the Queue feed reads.
        """
        job.state = SINGLE_DOWNLOADING
        job.reason = ""
        job.path = ""
        job.updated_at = time.time()
        self._singles[job.key] = job
        service = self.make_service()
        try:
            wanted = MusicTrack(
                source=_source(job.source),
                source_id=job.source_id,
                artist=job.artist,
                album=job.album,
                album_id=job.album_id,
                title=job.title,
                track_number=job.track_number,
                duration_ms=job.duration_ms,
                cover=job.cover,
            )
            # Best effort, only ever filling what the row left blank; a refused
            # lookup never costs the download.
            enrich = getattr(service.reader, "enrich", None)
            if enrich is not None:
                try:
                    await enrich(job.source, wanted)
                except Exception:
                    pass
            result = await service.acquirer.fetch_one(
                wanted,
                staging=service.staging_root,
                library_root=service.library_root,
            )
            if result.ok and result.path is not None:
                job.state = SINGLE_COMPLETED
                relative = getattr(service, "_relative", None)
                job.path = relative(result.path) if callable(relative) else str(result.path)
                job.reason = ""
                job.updated_at = time.time()
                return {
                    "ok": True,
                    "path": result.path,
                    "reason": "",
                    "duration_ms": result.duration_ms,
                    "source_id": result.source_id,
                }
            job.state = SINGLE_FAILED
            job.reason = result.reason
            job.updated_at = time.time()
            return {
                "ok": False,
                "path": None,
                "reason": result.reason,
                "duration_ms": 0,
                "source_id": result.source_id,
            }
        except Exception as exc:
            job.state = SINGLE_FAILED
            job.reason = f"{type(exc).__name__}: {exc}"
            job.updated_at = time.time()
            return {
                "ok": False,
                "path": None,
                "reason": job.reason,
                "duration_ms": 0,
                "source_id": "",
            }
        finally:
            service.db.close()

    def retry_single(self, job: SingleJob) -> asyncio.Task | None:
        """Re-run a single track in the background (the Queue view's retry)."""
        if self._stopping:
            return None
        return self._spawn(self.run_single(job))

    def forget_settled_singles(self) -> int:
        """Drop completed/failed single jobs from memory (the Queue view's clear)."""
        settled = [
            key
            for key, job in self._singles.items()
            if job.state in (SINGLE_COMPLETED, SINGLE_FAILED)
        ]
        for key in settled:
            del self._singles[key]
        return len(settled)

    def drop_single(self, key: str) -> None:
        self._singles.pop(key, None)

    # ------------------------------------------------------------------
    # lifecycle

    async def shutdown(self) -> None:
        """Cancel every background job and wait for them to unwind."""
        self._stopping = True
        tasks = [task for task in self._tasks if not task.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()
        self._jobs.clear()


def _source(name: str) -> MusicSource:
    """A source name from a job, defaulting rather than raising on an old row."""
    try:
        return MusicSource(name)
    except ValueError:
        return MusicSource.DEEZER


def _default_make_service(cfg: Config) -> Callable[[], WatchService]:
    """The production factory: one short-lived WatchService per job.

    The pipeline import is inside the factory so importing this module never
    drags the whole download pipeline in at module load.
    """

    def build() -> WatchService:
        from ..pipeline import _db

        return WatchService(cfg, _db(cfg))

    return build
