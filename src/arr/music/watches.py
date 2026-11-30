"""Watched playlists: the sweep, the diff, the prune, and the trash.

Three rules shape everything here.

*Already downloaded* is read from Onyx's own records, never from a folder scan:
a person moving a file by hand is not an instruction to fetch it again.

*A prune needs a complete read.*  "This track left the playlist" only means
something against a track list that was read to the end, so a partial read
downloads what it saw and removes nothing.

*Onyx retires only files it downloaded itself*, and only when no other enabled
watch still wants them: the row's ``path`` is the permission, and the trash
folder is where a retired file waits long enough to be recovered.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config.settings import Config
from ..core.models import DownloadState, MusicKind, MusicTrack
from ..db import DB, normalize_title
from ..importer.layout import audio_files, playlist_stem, prune_empty_dirs, sanitize_name
from .errors import MusicSourceError
from .export import write_playlist
from .fetcher import Fetcher
from .sources import MusicSources, parse_link

__all__ = ["SweepReport", "WatchService", "match_key"]

# The watch's own interval default, and the retention window, both come from
# config; these are only the fallbacks when a caller passes nothing.
# Stored as strings: a state read back out of sqlite is the string, and a
# StrEnum member hashes as its *name*, so membership against a set of enum
# members would silently miss every row.
DONE_STATES = {DownloadState.COMPLETED.value, DownloadState.IMPORTED.value}



def match_key(artist: str, title: str) -> str:
    """The identity used when a source id is missing or has changed.

    Duration is compared separately, with the configured tolerance: bucketing
    it into the key would miss a track whose stated length crosses a bucket
    edge, which is exactly the re-release case this exists for.
    """
    return f"{normalize_title(artist)}|{normalize_title(title)}"


@dataclass
class SweepReport:
    """What one check of one watch did, in the order the view shows it.

    A failed track is listed with its reason and stays eligible for a later
    sweep; nothing about a track that could not be fetched aborts the rest.
    """

    watch_id: int = 0
    name: str = ""
    checked_at: float = 0.0
    downloaded: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    complete: bool = True
    error: str = ""
    backfill: bool = False

    @property
    def as_dict(self) -> dict[str, Any]:
        return {
            "watch_id": self.watch_id,
            "name": self.name,
            "checked_at": self.checked_at,
            "downloaded": self.downloaded,
            "reused": self.reused,
            "failed": [{"title": title, "reason": reason} for title, reason in self.failed],
            "pruned": self.pruned,
            "complete": self.complete,
            "error": self.error,
            "backfill": self.backfill,
        }


@dataclass
class WatchService:
    """The service behind the watch list: add, sweep, switch, purge.

    The playlist reader and the track fetcher are injectable, which is how a
    sweep is tested against faked sources and a stubbed fetcher while the
    database stays real â€” the state machine is the thing under test.
    """

    cfg: Config
    db: DB
    sources: MusicSources | None = None
    fetcher: Fetcher | None = None
    clock: Callable[[], float] = time.time

    def __post_init__(self) -> None:
        self.sources = self.sources or MusicSources(self.cfg)
        self.fetcher = self.fetcher or Fetcher(self.cfg)

    @property
    def reader(self) -> MusicSources:
        """The playlist reader, real or injected.

        ``__post_init__`` fills the optional field in, which is how a test swaps
        in a faked source while production gets the real one.
        """
        assert self.sources is not None, "post_init guarantees a reader"
        return self.sources

    @property
    def acquirer(self) -> Fetcher:
        """The track fetcher, real or injected (same guarantee as ``reader``)."""
        assert self.fetcher is not None, "post_init guarantees a fetcher"
        return self.fetcher

    # ------------------------------------------------------------------
    # the three roots a watch touches

    @property
    def music_root(self) -> Path:
        """The folder a media server scans, and where the `.m3u` files live."""
        return Path(str(self.cfg.get("library_root"))) / "music"

    @property
    def staging_root(self) -> Path:
        """Where a track sits while yt-dlp is still pulling it."""
        return Path(str(self.cfg.get("download_root"))) / ".staging" / "music"

    @property
    def trash_root(self) -> Path:
        """A sibling of ``.staging``, outside the folder the server scans."""
        return Path(str(self.cfg.get("download_root"))) / ".trash" / "music"

    @property
    def library_root(self) -> Path:
        """The root `track_dest` files under; the music root is inside it."""
        return Path(str(self.cfg.get("library_root")))

    def _preexisting(self, track: MusicTrack, folder: str) -> str | None:
        """A file the person already had for this track, before Onyx fetched it.

        The extension is unknown until a stream arrives, so the playlist folder
        is the lookup: the track number or the title identifies the file.
        Finding one means there is nothing to download *and* no permission to
        retire it later â€” Onyx did not put that file there.
        """
        album_dir = self.music_root / folder
        candidates = audio_files(album_dir)
        if not candidates:
            return None
        number = f"{max(1, int(track.track_number or 1)):02d} - "
        title = sanitize_name(track.title)
        for path in candidates:
            if path.name.startswith(number) or (title and title in path.stem):
                try:
                    return path.relative_to(self.music_root).as_posix()
                except ValueError:
                    return str(path)
        return None

    # ------------------------------------------------------------------
    # creating a watch

    async def add(
        self, url: str, interval_minutes: int | None = None
    ) -> tuple[dict, bool]:
        """Add a watch from a pasted link, and say whether this call created it.

        A link Onyx cannot read at all is refused with the reason; a personal
        Spotify mix raises with its own explanation (``parse_link``), which the
        view shows verbatim rather than downloading a stranger's list.  A link
        that is already watched returns the existing watch: no second watch, and
        the caller surfaces what is there.
        """
        link = parse_link(url)
        if link is None:
            raise MusicSourceError(
                "music",
                f"Onyx has no keyless reader for {url}: paste a Spotify, Deezer "
                "or YouTube Music playlist, album or artist link",
            )
        key = self.db.link_key(link.source.value, link.kind.value, link.ref)
        existing = self.db.find_music_watch(key)
        if existing:
            return existing, False
        # A source that is down costs the watch's *name* here, not the watch
        # itself: the row is created so the interval can retry, and the first
        # sweep reports what the source did.
        try:
            # The watch's row needs the list's name and cover, not each row's
            # album art: the first sweep reads the list again, with covers.
            playlist = await self.reader.read(
                link.source.value, link.kind, link.ref, covers=False
            )
        except MusicSourceError as exc:
            playlist = None
            name = f"{link.source.value} {link.kind.value} {link.ref}"
            cover = ""
            del exc
        else:
            name = (
                playlist.name
                if playlist and playlist.name
                else f"{link.source.value} {link.kind.value} {link.ref}"
            )
            cover = playlist.cover if playlist else ""
        watch_id, _created = self.db.add_music_watch(
            link_key=key,
            source=link.source.value,
            kind=link.kind.value,
            ref=link.ref,
            url=url,
            name=name,
            cover=cover,
            interval_minutes=int(
                interval_minutes
                if interval_minutes
                else self.cfg.get("music_watch_interval_minutes") or 60
            ),
        )
        # The first check is not deferred to the interval: a watch is added
        # because someone wants that playlist on disk now, and the spec says its
        # tracks begin downloading at once.
        await self.sweep(watch_id)
        return self.db.music_watch(watch_id) or {}, True

    def set_enabled(self, watch_id: int, enabled: bool) -> dict:
        """Switch a watch. Its interval survives, so the next check re-syncs."""
        self.db.set_music_watch_enabled(watch_id, enabled)
        return self.db.music_watch(watch_id) or {}

    def due(self, now: float | None = None) -> list[dict]:
        """Watches whose interval has passed, oldest check first."""
        moment = now if now else self.clock()
        out: list[dict] = []
        for watch in self.db.list_music_watches():
            if not watch["enabled"]:
                continue
            last = watch["last_checked_at"]
            if last is None:
                out.append(watch)
                continue
            interval = float(watch["interval_minutes"] or 1) * 60.0
            if moment - float(last) >= interval:
                out.append(watch)
        return out

    # ------------------------------------------------------------------
    # the sweep

    async def sweep(self, watch_id: int) -> SweepReport:
        """Check one watch: fetch what is new, retire what left.

        A disabled watch is frozen in both directions â€” nothing is fetched,
        nothing is retired â€” and its ``last_checked_at`` stays where it was,
        so re-enabling it lands on a full re-sync rather than a stale diff.
        """
        watch = self.db.music_watch(watch_id)
        if watch is None:
            return SweepReport(watch_id=watch_id, error="no such watch")
        if not watch["enabled"]:
            return SweepReport(
                watch_id=watch_id,
                name=watch["name"],
                complete=True,
                error="disabled: the watch is frozen until it is switched back on",
            )
        backfill = watch["last_checked_at"] is None
        # The folder this watch files its tracks into: one name for the folder
        # and the m3u's stem, so the two can never drift apart.
        folder = playlist_stem(watch["name"], str(watch.get("kind", "playlist")))
        report = SweepReport(
            watch_id=watch_id,
            name=watch["name"],
            complete=True,
            backfill=backfill,
        )
        try:
            playlist = await self.reader.read(
                watch["source"], MusicKind(watch["kind"]), watch["ref"]
            )
        except MusicSourceError as exc:
            # A read that failed is not a read that finished: last_checked_at
            # stays put so the next interval retries instead of waiting a full
            # interval on the strength of an error.
            return SweepReport(
                watch_id=watch_id,
                name=watch["name"],
                complete=False,
                error=exc.message,
                backfill=backfill,
            )
        if playlist is None:
            return SweepReport(
                watch_id=watch_id,
                name=watch["name"],
                complete=False,
                error="the source returned no track list",
                backfill=backfill,
            )

        report.complete = bool(playlist.complete)
        self.db.set_music_watch_meta(watch_id, playlist.name, playlist.cover)

        new: list[MusicTrack] = []
        positions: dict[str, int] = {}
        for index, track in enumerate(playlist.tracks, start=1):
            key = match_key(track.artist, track.title)
            positions[key] = index
            row = self.db.find_music_watch_track(
                watch_id, source_id=track.source_id, match_key=key
            )
            if row is not None:
                state = row["state"]
                if state in DONE_STATES:
                    # Accounted for whatever happened to the file on disk: a
                    # moved or renamed file is still this watch's track.
                    if row["source_id"] != track.source_id or row["order_index"] != index:
                        self.db.update_music_watch_track(
                            watch_id,
                            row["match_key"],
                            source_id=track.source_id,
                            order_index=index,
                        )
                    continue
                # Failed or still queued: retry it, and keep the row's identity.
                new.append(track)
                continue
            adopted = self._shared_path(watch_id, key)
            if adopted is not None:
                # Another watch already has this recording on disk: one file
                # serves both, so nothing is fetched for this one.
                self.db.add_music_watch_track(
                    watch_id,
                    match_key=key,
                    source_id=track.source_id,
                    artist=track.artist,
                    album=track.album,
                    title=track.title,
                    track_number=track.track_number,
                    duration_ms=track.duration_ms,
                    state=DownloadState.COMPLETED,
                    path=adopted,
                    order_index=index,
                    cover=track.cover,
                )
                report.reused.append(track.title)
                continue
            owned = self._preexisting(track, folder)
            if owned is not None:
                # The person already had this recording. It counts as
                # accounted for, and Onyx records it with no permission to
                # retire it: when the track leaves the playlist the file stays.
                self.db.add_music_watch_track(
                    watch_id,
                    match_key=key,
                    source_id=track.source_id,
                    artist=track.artist,
                    album=track.album,
                    title=track.title,
                    track_number=track.track_number,
                    duration_ms=track.duration_ms,
                    state=DownloadState.COMPLETED,
                    path=owned,
                    order_index=index,
                    downloaded=False,
                    cover=track.cover,
                )
                report.reused.append(track.title)
                continue
            new.append(track)

        if new:
            results = await self.acquirer.fetch_batch(
                new,
                staging=self.staging_root,
                library_root=Path(str(self.cfg.get("library_root"))),
                backfill=backfill,
                folder=folder,
            )
            for track, result in zip(new, results):
                key = match_key(track.artist, track.title)
                if result.ok and result.path is not None:
                    filed = self._relative(result.path)
                    self.db.add_music_watch_track(
                        watch_id,
                        match_key=key,
                        source_id=result.source_id or track.source_id,
                        artist=track.artist,
                        album=track.album,
                        title=track.title,
                        track_number=track.track_number,
                        duration_ms=track.duration_ms or result.duration_ms,
                        state=DownloadState.COMPLETED,
                        path=filed,
                        order_index=positions.get(key, 0),
                        cover=track.cover,
                    )
                    report.downloaded.append(track.title)
                    # Rewritten after every completed track, so a sweep that
                    # dies half-way leaves a server with a valid playlist of
                    # what actually arrived.
                    self.write_playlist(watch_id)
                else:
                    self.db.add_music_watch_track(
                        watch_id,
                        match_key=key,
                        source_id=result.source_id or track.source_id,
                        artist=track.artist,
                        album=track.album,
                        title=track.title,
                        track_number=track.track_number,
                        duration_ms=track.duration_ms,
                        state=DownloadState.FAILED,
                        order_index=positions.get(key, 0),
                        reason=result.reason,
                    )
                    report.failed.append((track.title, result.reason))

        if playlist.complete:
            report.pruned = self._prune(watch_id, positions)

        checked_at = self.clock()
        self.db.set_music_watch_last_checked(watch_id, checked_at)
        report.checked_at = float(checked_at)
        self.write_playlist(watch_id)
        return report

    async def sweep_due(self, now: float | None = None) -> list[SweepReport]:
        """Check every watch whose interval has passed, one at a time.

        Sequential on purpose: these sweeps share one audio source, and the
        pacing that keeps the first download alive would be undone by running
        several watches' backfills at once.
        """
        out: list[SweepReport] = []
        for watch in self.due(now):
            out.append(await self.sweep(watch["id"]))
        return out

    # ------------------------------------------------------------------
    # pruning

    def _prune(self, watch_id: int, positions: dict[str, int]) -> list[str]:
        """Retire the tracks that left an enabled watch's playlist.

        A row leaves the watch's list whether or not its file goes anywhere:
        the watch no longer lists the track, and that is a fact about the
        playlist, not about the disk.  What the rules below decide is only
        whether Onyx may retire the file â€” its own, and nobody else's still
        wanted.
        """
        gone: list[str] = []
        for row in self.db.music_watch_tracks(watch_id):
            if row["match_key"] in positions:
                continue
            self.db.delete_music_watch_track(watch_id, row["match_key"])
            # The track left the watch either way: what the rules below decide
            # is only whether Onyx may retire the file.
            gone.append(row["title"] or Path(str(row["path"] or "?")).name)
            if not row["path"] or not row["downloaded"]:
                continue  # Onyx never put this file here: no permission to touch it
            if self._wanted_elsewhere(row["match_key"]):
                continue  # another enabled watch still lists it: the file stays
            source = self.music_root / str(row["path"]).replace("\\", "/")
            if not source.is_file():
                continue  # the person already moved or deleted it
            self._to_trash(source)
        return gone

    def _wanted_elsewhere(self, key: str) -> bool:
        """Is this recording still wanted by some other enabled watch?

        Called after this watch's own row is gone, so every row it sees belongs
        to someone else â€” which is exactly the question a prune has to ask.
        """
        return any(
            int(row["enabled"]) for row in self.db.watches_listing(key)
        )

    def _shared_path(self, watch_id: int, key: str) -> str | None:
        """A file another watch already filed for this same recording."""
        for other in self.db.watches_listing(key):
            if int(other["watch_id"]) == watch_id:
                continue
            path = other["path"]
            if path and (self.music_root / str(path)).is_file():
                return str(path)
        return None

    def _relative(self, path: Path) -> str:
        """Store a filed path relative to the music root, so the tree can move."""
        try:
            return path.relative_to(self.music_root).as_posix()
        except ValueError:
            return str(path)

    def _to_trash(self, source: Path) -> Path:
        """Move a retired file to the trash, keeping its shape inside it."""
        relative = source.relative_to(self.music_root)
        target = self.trash_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
        # The emptied album folder goes with it, and the music root itself
        # never does: prune_empty_dirs is audio-aware and boundary-aware.
        prune_empty_dirs(source.parent, stop_at=self.music_root)
        return target

    def write_playlist(self, watch_id: int) -> Path | None:
        """Rewrite this watch's exported file from its stored track rows.

        A disabled watch does not rewrite: its exported file is left exactly
        as it was when the switch went off, which is what makes "disabled"
        mean frozen rather than merely "not downloading".
        """
        watch = self.db.music_watch(watch_id)
        if watch is None or not watch["enabled"]:
            return None
        if not self.cfg.get("music_write_m3u"):
            return None
        tracks = self.db.music_watch_tracks(watch_id)
        listed = [row for row in tracks if row["path"] and row["state"] in DONE_STATES]
        if not listed:
            return None
        return write_playlist(self.music_root, watch["name"], listed, watch.get("kind", "playlist"))

    # ------------------------------------------------------------------
    # trash retention

    def purge_trash(self, now: float | None = None) -> int:
        """Delete trashed files past the retention window.

        Deliberately independent of any watch's enabled state: a watch that
        has been switched off for a month must not hold its retired files
        hostage, and a retention window that depends on a switch would.
        """
        days = float(self.cfg.get("music_trash_days") or 0)
        if days <= 0:
            return 0
        moment = now if now else self.clock()
        horizon = moment - days * 86_400.0
        removed = 0
        root = self.trash_root
        if not root.is_dir():
            return 0
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            try:
                modified = path.stat().st_mtime
            except OSError:
                continue
            if modified > horizon:
                continue
            parent = path.parent
            path.unlink(missing_ok=True)
            removed += 1
            # The album-shaped folder the file sat in goes with it, never the
            # trash root itself.
            prune_empty_dirs(parent, stop_at=root)
        return removed
