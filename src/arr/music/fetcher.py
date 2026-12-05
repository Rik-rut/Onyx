"""How a wanted track becomes a file on disk.

The service that names a track never supplies its audio, so every track is
fetched from a **duration-matched** YouTube Music stream.  That is why the
expected length is part of the identity check: a 30-second preview of a
three-minute song is not that song, and filing it anyway would leave the
library holding a wrong recording nobody thinks to look for.

A batch survives individual failures — one unavailable track is recorded with
its reason and stays eligible for a later sweep — and a first sweep is paced
more slowly than later ones, because a whole playlist arriving at once is
what makes the audio source start refusing requests.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config.settings import Config
from ..core.models import MusicTrack
from ..importer.layout import import_file, playlist_track_dest, require_ffmpeg, track_dest
from . import ytdlp
from .errors import DependencyUnavailable, TrackUnavailable
from .lyrics import LyricsClient, write_sidecar
from .tagging import Tagger, fetch_artwork

__all__ = ["Fetched", "Preview", "Fetcher", "pick_candidate", "candidate_query"]


def candidate_query(track: MusicTrack) -> str:
    """The text used to find a track's audio: artist and title, nothing else.

    The album is left out deliberately — it is the most re-issue-prone part of
    a recording's name, and a stream search narrowed by it tends to return
    nothing while artist + title returns the right song under any album.
    """
    parts = [track.artist, track.title]
    return " ".join(p for p in parts if p).strip()


def pick_candidate(
    wanted: MusicTrack,
    candidates: Sequence[MusicTrack],
    *,
    tolerance_seconds: float = 3.0,
) -> MusicTrack | None:
    """Closest length within tolerance wins; anything further is not used.

    The tolerance is a setting because sources disagree on a track's length by
    a second or two (radio edits, fade-outs), and a fixed window would either
    reject legitimate matches or admit the wrong recording.  A wanted track with
    no stated length has nothing to match against, so the source's top hit is
    taken rather than pretending a zero is a duration.
    """
    if not candidates:
        return None
    if not wanted.duration_ms:
        return candidates[0]
    best: MusicTrack | None = None
    best_delta = 0
    for candidate in candidates:
        if not candidate.duration_ms:
            continue  # an unknown length cannot be confirmed, only hoped for
        delta = abs(candidate.duration_ms - wanted.duration_ms)
        if best is None or delta < best_delta:
            best, best_delta = candidate, delta
    if best is None:
        return None
    if best_delta > tolerance_seconds * 1000:
        return None  # the wrong recording: failed, not misfiled
    return best


# How many streams to look at before giving up on a track.  More than this
# and a miss costs seconds rather than answers: the right recording is almost
# always in the first handful of hits for "artist title".
CANDIDATE_LIMIT = 6


@dataclass
class Fetched:
    """One track's outcome: a filed path, or the reason to try it again later.

    ``reason`` is what the watch's track row stores as its failure state, so
    the track keeps showing up as failed rather than vanishing silently.
    """

    ok: bool = False
    path: Path | None = None
    reason: str = ""
    source_id: str = ""
    duration_ms: int = 0


@dataclass
class Preview:
    """A row heard before it is bought: a clip, or the reason there is none.

    Nothing about a preview is recorded anywhere — no library row, no download
    state, no watch entry — so hearing a track never claims a file Onyx owns,
    which is what lets a prune still refuse to touch it.
    """

    ok: bool = False
    path: Path | None = None
    reason: str = ""
    source_id: str = ""
    seconds: int = 0


def _format_needs_ffmpeg(cfg: Config) -> bool:
    """``320`` normalizes to a compressed mp3, which is an ffmpeg job."""
    return (cfg.get("music_format") or "best").strip().lower() == "320"


async def _fire(callback: Callable[..., Any] | None, *args: Any) -> None:
    """Call an optional per-track progress callback, awaiting it if needed.

    The ``on_start`` / ``on_finish`` observers a caller supplies are allowed to
    be plain functions (a quick database update) or coroutines; both are
    honored, and a ``None`` callback is a no-op, so a batch never has to know
    whether anyone is watching.
    """
    if callback is None:
        return
    produced = callback(*args)
    if inspect.isawaitable(produced):
        await produced


@dataclass
class Fetcher:
    """Turn wanted tracks into files, with the audio source kept injectable.

    Both halves are swappable: ``candidates`` finds streams (YouTube Music
    through yt-dlp by default) and ``download`` pulls one (the yt-dlp subprocess
    by default).  Tests stub them, which is how a batch's pacing and isolation
    are checked without touching a network or a binary.
    """

    cfg: Config
    candidates: Callable[..., Awaitable[Sequence[MusicTrack]]] | None = None
    download: Callable[..., Awaitable[tuple[bool, str, Path | None]]] | None = None
    clip: Callable[..., Awaitable[tuple[bool, str, Path | None]]] | None = None
    sleeper: Callable[[float], Awaitable[None]] | None = None
    tagger: Tagger | None = None
    lyrics: LyricsClient | None = None
    artwork_fetcher: Callable[..., Any] | None = None
    in_flight: int = 0
    peak_in_flight: int = 0
    # A lock belongs to the loop that first uses it; a fetcher reused under a
    # fresh asyncio.run() gets a fresh lock rather than a stale one.
    _lyrics_lock: asyncio.Lock | None = field(default=None, init=False, repr=False, compare=False)
    _lyrics_loop: object | None = field(default=None, init=False, repr=False, compare=False)

    # ------------------------------------------------------------------
    # metadata companions (all optional, all best-effort)

    def _lyrics_gate(self) -> asyncio.Lock:
        """The per-fetcher lock that keeps LRCLIB requests one at a time."""
        loop = asyncio.get_running_loop()
        if self._lyrics_lock is None or self._lyrics_loop is not loop:
            self._lyrics_lock = asyncio.Lock()
            self._lyrics_loop = loop
        return self._lyrics_lock

    async def _artwork_for(self, wanted: MusicTrack) -> tuple[bytes, str]:
        """Fetch only the wanted track's own cover; no playlist fallback."""
        if not (wanted.cover or "").strip():
            return b"", ""
        get_art = self.artwork_fetcher or fetch_artwork
        try:
            if inspect.iscoroutinefunction(get_art):
                result = await get_art(wanted.cover, self.cfg)
            else:
                result = await asyncio.to_thread(get_art, wanted.cover, self.cfg)
            if inspect.isawaitable(result):
                result = await result
            data, mime = result
            return bytes(data or b""), str(mime or "")
        except Exception:
            return b"", ""

    async def _tag_payload(self, payload: Path, wanted: MusicTrack) -> Path:
        """Tag with the *wanted* metadata and return the final (maybe remuxed) path."""
        tagger = self.tagger or Tagger(self.cfg)
        artwork, mime = await self._artwork_for(wanted)
        return await asyncio.to_thread(tagger.tag, payload, wanted, artwork, mime)

    async def _sidecar(self, path: Path, wanted: MusicTrack) -> None:
        """Fetch lyrics under the batch lock and write them beside the audio."""
        client = self.lyrics if self.lyrics is not None else LyricsClient(self.cfg)
        async with self._lyrics_gate():
            text = await client.fetch(wanted)
        write_sidecar(path, text)

    # ------------------------------------------------------------------
    # the audio source

    async def _default_candidates(self, track: MusicTrack) -> list[MusicTrack]:
        """Search YouTube Music for a track's audio, without touching a stream."""
        from .sources import YouTubeClient

        client = YouTubeClient(self.cfg)
        return await client.search_tracks(candidate_query(track), CANDIDATE_LIMIT)

    async def _default_download(
        self, url: str, workdir: Path, *, track_id: str = ""
    ) -> tuple[bool, str, Path | None]:
        """Pull one stream's audio into the staging folder.

        ``track_id`` is the recording's own id: with it, a clean yt-dlp exit
        that reuses an earlier attempt's staging file is recognized as the
        payload instead of failing "left no file" (see ``ytdlp.fetch_audio``).
        """
        return await ytdlp.fetch_audio(self.cfg, url, workdir, track_id=track_id)

    async def _default_clip(
        self, url: str, workdir: Path, *, out_stem: str, seconds: int
    ) -> tuple[bool, str, Path | None]:
        """Cut the first seconds of one stream into the preview folder."""
        return await ytdlp.fetch_clip(
            self.cfg,
            url,
            workdir,
            out_name=f"{out_stem}.%(ext)s",
            seconds=seconds,
        )

    # ------------------------------------------------------------------
    # one track

    async def fetch_one(
        self,
        wanted: MusicTrack,
        *,
        staging: Path,
        library_root: Path,
        folder: str | None = None,
    ) -> Fetched:
        """Fetch one wanted track, or say why it is still waiting.

        ``folder`` names the collection the track is filed for: a watched
        playlist files its tracks flat in that folder, while a track with no
        collection of its own keeps the artist/album tree.  Nothing here
        raises for a single track: a failure is a ``Fetched`` with a reason,
        because a playlist of forty tracks is not forty chances to abort
        thirty-nine of them.
        """
        if _format_needs_ffmpeg(self.cfg):
            # Probe it the way ffprobe is probed: a missing ffmpeg is worth
            # saying once, up front, rather than after the stream arrived.
            require_ffmpeg(self.cfg)
        find = self.candidates or self._default_candidates
        try:
            found = await find(wanted)
        except (DependencyUnavailable, TrackUnavailable) as exc:
            return Fetched(reason=str(exc))
        chosen = pick_candidate(
            wanted,
            found,
            tolerance_seconds=float(self.cfg.get("music_duration_tolerance_seconds") or 3),
        )
        if chosen is None:
            expected = f"{wanted.duration_ms / 1000:.0f}s" if wanted.duration_ms else "unknown"
            return Fetched(
                reason=(
                    f"no audio within {self.cfg.get('music_duration_tolerance_seconds')}s "
                    f"of the expected {expected} for {wanted.artist} - {wanted.title}"
                ),
                source_id=wanted.source_id,
            )
        staging.mkdir(parents=True, exist_ok=True)
        url = chosen.url or chosen.source_id
        if self.download is None:
            # The default fetch names the file after the recording, so it can
            # recognize the file when yt-dlp reuses an earlier attempt's.
            ok, error, payload = await self._default_download(
                url, staging, track_id=chosen.source_id
            )
        else:
            ok, error, payload = await self.download(url, staging)
        if not ok or payload is None:
            return Fetched(
                reason=error or "the audio could not be fetched", source_id=chosen.source_id
            )
        # Tag before choosing a name: a WebM that has to be remuxed to Ogg must
        # be filed with its *final* extension, and an untaggable file must not
        # be imported at all.  The audio candidate's own metadata is never a
        # source of tags — only the wanted track's identity is written.
        try:
            payload = await self._tag_payload(payload, wanted)
        except (DependencyUnavailable, TrackUnavailable) as exc:
            return Fetched(reason=str(exc), source_id=chosen.source_id)
        except Exception as exc:
            return Fetched(
                reason=f"tagging failed: {type(exc).__name__}: {exc}",
                source_id=chosen.source_id,
            )
        if folder:
            destination = playlist_track_dest(
                library_root, folder, wanted.artist, wanted.title, payload.suffix
            )
        else:
            destination = track_dest(
                library_root,
                wanted.artist,
                wanted.album,
                wanted.track_number,
                wanted.title,
                payload.suffix,
            )
        final = import_file(payload, destination, mode=str(self.cfg.get("import_mode") or "move"))
        # Lyrics are a companion: anything that goes wrong here leaves the
        # successfully imported audio (and the rest of the batch) untouched.
        try:
            await self._sidecar(final, wanted)
        except Exception:
            pass
        return Fetched(
            ok=True,
            path=final,
            source_id=chosen.source_id,
            duration_ms=chosen.duration_ms,
        )

    # ------------------------------------------------------------------
    # one track, heard first

    async def preview(
        self,
        wanted: MusicTrack,
        *,
        clip_dir: Path,
        seconds: int = ytdlp.PREVIEW_SECONDS,
    ) -> Preview:
        """Hear the audio this row would download, without downloading it.

        The candidate is chosen exactly as :meth:`fetch_one` would choose it —
        same search, same duration tolerance — because a preview of a different
        recording is worse than none: it sounds like a promise the library will
        not keep.  The clip is cut into its own folder beside ``.staging``, so
        the media server never sees a thirty-second version of a song it also
        has whole.
        """
        find = self.candidates or self._default_candidates
        cut = self.clip or self._default_clip
        try:
            found = await find(wanted)
        except (DependencyUnavailable, TrackUnavailable) as exc:
            return Preview(reason=str(exc))
        chosen = pick_candidate(
            wanted,
            found,
            tolerance_seconds=float(self.cfg.get("music_duration_tolerance_seconds") or 3),
        )
        if chosen is None:
            expected = f"{wanted.duration_ms / 1000:.0f}s" if wanted.duration_ms else "unknown"
            return Preview(
                reason=(
                    f"no audio within {self.cfg.get('music_duration_tolerance_seconds')}s "
                    f"of the expected {expected} for {wanted.artist} - {wanted.title}"
                ),
                source_id=wanted.source_id,
            )
        stem = f"preview-{chosen.source_id or wanted.source_id}"
        clip_dir.mkdir(parents=True, exist_ok=True)
        # One clip per recording: asking twice for the same preview costs a
        # request to the source and nothing else, so the cache is the whole
        # answer rather than a policy to tune.
        cached = sorted(clip_dir.glob(f"{stem}.*"))
        if cached:
            return Preview(ok=True, path=cached[0], source_id=chosen.source_id, seconds=seconds)
        ok, error, payload = await cut(
            chosen.url or chosen.source_id, clip_dir, out_stem=stem, seconds=seconds
        )
        if not ok or payload is None:
            return Preview(
                reason=error or "the preview could not be fetched", source_id=chosen.source_id
            )
        return Preview(ok=True, path=payload, source_id=chosen.source_id, seconds=seconds)

    # ------------------------------------------------------------------
    # a batch, paced

    async def fetch_batch(
        self,
        tracks: Sequence[MusicTrack],
        *,
        staging: Path,
        library_root: Path,
        backfill: bool = False,
        folder: str | None = None,
        on_start: Callable[[int, MusicTrack], Any] | None = None,
        on_finish: Callable[[int, MusicTrack, Fetched], Any] | None = None,
    ) -> list[Fetched]:
        """Fetch a batch at one of two paces, and never let one track stop another.

        ``backfill`` means a watch's first sweep: the whole existing list arriving
        at once, which is exactly the load that gets a source refusing requests,
        so it gets ``music_backfill_delay_seconds`` between starts and at most
        ``music_backfill_concurrency`` in flight.  Later sweeps found two new
        tracks, not two hundred, so they use the ordinary ``music_delay_seconds``
        one at a time.  ``folder`` is where the collection files its tracks.

        ``on_start(index, track)`` and ``on_finish(index, track, result)`` are
        optional observers fired as each track begins and settles, so a live
        view can stream ``queued`` -> ``downloading`` -> ``completed``/``failed``
        without waiting for the whole batch.  They never affect the returned
        results: a batch is the same outcome whether or not anyone is watching.
        """
        if not tracks:
            return []
        if backfill:
            pace = float(self.cfg.get("music_backfill_delay_seconds") or 0)
            cap = max(1, int(self.cfg.get("music_backfill_concurrency") or 1))
        else:
            pace = float(self.cfg.get("music_delay_seconds") or 0)
            cap = 1
        gate = asyncio.Semaphore(cap)
        sleep = self.sleeper or asyncio.sleep
        results: list[Fetched | None] = [None] * len(tracks)

        async def one(index: int, track: MusicTrack) -> None:
            if index:
                await sleep(index * pace)
            async with gate:
                # The track is starting its download now: tell the observer
                # before the audio source is touched, so a live view shows the
                # transition the moment it happens rather than at the end.
                await _fire(on_start, index, track)
                # In-flight is counted so pacing tests can see the cap is real
                # rather than implied by a delay that happens to be long.
                self.in_flight += 1
                self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
                try:
                    results[index] = await self.fetch_one(
                        track,
                        staging=staging,
                        library_root=library_root,
                        folder=folder,
                    )
                except Exception as exc:  # a track cannot abort its siblings
                    results[index] = Fetched(reason=f"{type(exc).__name__}: {exc}")
                finally:
                    self.in_flight -= 1
            # The outcome is known: report it outside the gate, so an observer's
            # bookkeeping never holds a concurrency slot from the next track.
            outcome = results[index]
            if outcome is not None:
                await _fire(on_finish, index, track, outcome)

        await asyncio.gather(*(one(i, t) for i, t in enumerate(tracks)))
        return [r if r is not None else Fetched(reason="not attempted") for r in results]

    def pacing(self, backfill: bool) -> tuple[float, int]:
        """The delay and concurrency a sweep of this kind will use.

        Exposed because a view showing "this watch is backfilling at 6s/2" is
        worth more than a guess, and because the numbers are the point of the
        two-pacing requirement.
        """
        if backfill:
            return (
                float(self.cfg.get("music_backfill_delay_seconds") or 0),
                max(1, int(self.cfg.get("music_backfill_concurrency") or 1)),
            )
        return (float(self.cfg.get("music_delay_seconds") or 0), 1)
