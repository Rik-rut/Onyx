"""Explicit, ownership-limited repair of music Onyx filed itself.

Repair is deliberately *not* an upgrade hook.  A person may have renamed,
retagged or shared files by hand since they were downloaded, so the only safe
moment to change anything is after they have pressed a button that says so.
Even then the operation is narrow:

* only rows Onyx downloaded (``downloaded=1``) are eligible — adopted files are
  listed as skipped and never touched;
* a disabled real watch is frozen in both directions, including a repair of a
  file it shares with a manual or enabled collection;
* rows are grouped by physical path, so a file shared by several collections is
  rewritten once and every row pointing at it is updated afterwards;
* tagging happens in a working sibling and the original is replaced only after
  tagging succeeded, so a failed tag leaves the old path and bytes intact;
* the new name always stays in the file's current folder, and an existing
  unrelated destination is a reported collision rather than an overwrite.

Everything external — source reads, artwork, lyrics, tagging — is injectable,
which is how the rollback paths are tested offline.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config.settings import Config
from ..core.models import DownloadState, MusicKind, MusicTrack
from ..db import DB
from ..importer.layout import sanitize_name
from .errors import MusicSourceError
from .export import write_playlist
from .lyrics import LyricsClient, write_sidecar
from .sources import MusicSources
from .tagging import Tagger, fetch_artwork
from .watches import DONE_STATES, match_key

__all__ = ["RepairReport", "RepairService"]

DONE = {str(state) for state in DONE_STATES} | {
    DownloadState.COMPLETED.value,
    DownloadState.IMPORTED.value,
}


@dataclass
class RepairReport:
    """What one explicit repair did, with a reason for every track it saw."""

    repaired: int = 0
    skipped: int = 0
    failed: int = 0
    results: list[dict[str, str]] = field(default_factory=list)

    def add(self, status: str, title: str, reason: str = "") -> None:
        self.results.append({"title": title or "?", "status": status, "reason": reason})
        if status == "repaired":
            self.repaired += 1
        elif status == "skipped":
            self.skipped += 1
        else:
            self.failed += 1

    @property
    def as_dict(self) -> dict[str, Any]:
        return {
            "repaired": self.repaired,
            "skipped": self.skipped,
            "failed": self.failed,
            "results": [dict(row) for row in self.results],
        }


@dataclass
class _Candidate:
    """A stored track row, the source row it matched, and its collection."""

    watch: dict
    row: dict
    track: MusicTrack


class RepairService:
    """Rewrite existing Onyx-owned files from a fresh read of their source.

    ``sources`` is the same aggregate the watch sweeper uses: repair re-reads
    each collection with ``covers=False`` and enriches only the rows that still
    match.  ``tagger``, ``artwork_fetcher`` and ``lyrics`` are the seams that
    keep artwork, codecs and LRCLIB out of the offline tests.
    """

    def __init__(
        self,
        cfg: Config,
        db: DB,
        sources: MusicSources,
        tagger: Tagger | None = None,
        *,
        artwork_fetcher: Callable[..., Any] | None = None,
        lyrics: Any | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.sources = sources
        self.tagger = tagger or Tagger(cfg)
        self.artwork_fetcher = artwork_fetcher
        self.lyrics = lyrics

    # ------------------------------------------------------------------
    # paths and companions

    @property
    def music_root(self) -> Path:
        return Path(str(self.cfg.get("library_root"))) / "music"

    def _absolute(self, stored: str) -> Path:
        path = Path(str(stored).replace("\\", "/"))
        return path if path.is_absolute() else self.music_root / path

    def _relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.music_root).as_posix()
        except ValueError:
            return str(path)

    @staticmethod
    def _same_file(left: Path, right: Path) -> bool:
        try:
            return left.resolve() == right.resolve() or os.path.samefile(left, right)
        except OSError:
            return False

    async def _artwork(self, wanted: MusicTrack) -> tuple[bytes, str]:
        """Fetch only this track's own cover; a failure is simply no picture."""
        get_art = self.artwork_fetcher or fetch_artwork
        try:
            result: Any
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

    async def _sidecar(self, old: Path, new: Path, wanted: MusicTrack) -> None:
        """Move an existing `.lrc` with its audio, or try to fetch a missing one."""
        previous = old.with_suffix(".lrc")
        target = new.with_suffix(".lrc")
        if previous.is_file() and not self._same_file(previous, target):
            if not target.exists():
                try:
                    shutil.move(str(previous), str(target))
                except OSError:
                    pass
            return  # a person's own lyrics are never replaced by a lookup
        if target.exists():
            return
        client = self.lyrics if self.lyrics is not None else LyricsClient(self.cfg)
        try:
            text = await client.fetch(wanted)
            write_sidecar(new, text)
        except Exception:
            pass  # a companion never fails a successful audio repair

    def _rewrite_exports(self, watches: list[dict]) -> None:
        """Rewrite affected manual and enabled-watch M3U files from stored rows.

        A disabled watch's file stays exactly as it was when it was frozen,
        even when it shares a newly repaired path with a manual collection.
        """
        if not self.cfg.get("music_write_m3u"):
            return
        for watch in watches:
            if not (watch.get("manual_only") or watch.get("enabled")):
                continue
            rows = [
                row
                for row in self.db.music_watch_tracks(int(watch["id"]))
                if row["path"] and str(row["state"]) in DONE
            ]
            try:
                write_playlist(
                    self.music_root,
                    str(watch["name"]),
                    rows,
                    str(watch.get("kind") or "playlist"),
                )
            except OSError:
                # A file server holding the m3u open must not undo the audio
                # repair; the next rewrite (or sweep) picks it up.
                continue

    # ------------------------------------------------------------------
    # the repair

    async def repair(self) -> RepairReport:
        """Repair every eligible collection, reporting each track's outcome."""
        report = RepairReport()
        collections = self.db.list_music_watches(include_manual=True)
        references: dict[str, list[tuple[dict, dict]]] = {}
        blocked: dict[str, str] = {}
        for watch in collections:
            for row in self.db.music_watch_tracks(int(watch["id"])):
                stored = row["path"]
                if not stored:
                    continue
                key = str(stored)
                references.setdefault(key, []).append((watch, row))
                if not watch.get("enabled") and not watch.get("manual_only"):
                    blocked[key] = (
                        "disabled watch: its files are frozen until it is switched back on"
                    )
                if not row["downloaded"]:
                    blocked[key] = "adopted file: Onyx did not download it"

        candidates: dict[str, list[_Candidate]] = {}
        for watch in collections:
            watch_id = int(watch["id"])
            rows = self.db.music_watch_tracks(watch_id)
            title = str(watch.get("name") or "collection")
            if not watch.get("enabled") and not watch.get("manual_only"):
                for row in rows:
                    report.add(
                        "skipped",
                        str(row["title"] or title),
                        "disabled watch: its files are frozen until it is switched back on",
                    )
                continue
            try:
                playlist = await self.sources.read(
                    str(watch["source"]),
                    MusicKind(str(watch["kind"])),
                    str(watch["ref"]),
                    covers=False,
                )
            except Exception as exc:
                reason = getattr(exc, "message", "") or str(exc) or "the source did not answer"
                for row in rows:
                    if row["downloaded"] and row["path"]:
                        report.add("failed", str(row["title"] or title), reason)
                    else:
                        report.add(
                            "skipped",
                            str(row["title"] or title),
                            "adopted file: Onyx did not download it",
                        )
                continue
            if playlist is None:
                for row in rows:
                    if row["downloaded"] and row["path"]:
                        report.add(
                            "failed",
                            str(row["title"] or title),
                            "the source returned no track list",
                        )
                    else:
                        report.add(
                            "skipped",
                            str(row["title"] or title),
                            "adopted file: Onyx did not download it",
                        )
                continue
            by_key = {match_key(track.artist, track.title): track for track in playlist.tracks}
            for row in rows:
                name = str(row["title"] or title)
                if not row["downloaded"]:
                    report.add("skipped", name, "adopted file: Onyx did not download it")
                    continue
                if not row["path"]:
                    report.add("skipped", name, "no stored path: nothing to repair")
                    continue
                source_path = self._absolute(str(row["path"]))
                if not source_path.is_file():
                    report.add("skipped", name, "the stored file is missing on disk")
                    continue
                track = by_key.get(match_key(str(row["artist"]), str(row["title"])))
                if track is None:
                    report.add("skipped", name, "no longer listed by the source")
                    continue
                candidates.setdefault(str(row["path"]), []).append(
                    _Candidate(watch=watch, row=row, track=track)
                )

        # Only rows that still match get enriched — unchanged rows pay nothing.
        enriched: set[tuple[str, str]] = set()
        for group in candidates.values():
            for candidate in group:
                identity = match_key(candidate.track.artist, candidate.track.title)
                marker = (str(candidate.watch["source"]), candidate.track.source_id or identity)
                if marker in enriched:
                    continue
                enriched.add(marker)
                try:
                    await self.sources.enrich(str(candidate.watch["source"]), candidate.track)
                except Exception:
                    pass  # enrichment is best effort, never a reason to fail repair

        for stored, group in candidates.items():
            reason = blocked.get(stored, "")
            if reason:
                for candidate in group:
                    report.add("skipped", str(candidate.row["title"]), reason)
                continue
            await self._repair_path(stored, group, references, report)
        return report

    async def _repair_path(
        self,
        stored: str,
        group: list[_Candidate],
        references: dict[str, list[tuple[dict, dict]]],
        report: RepairReport,
    ) -> None:
        """Tag one physical file via a working sibling, then replace it atomically."""
        old = self._absolute(stored)
        wanted = group[0].track
        artwork, mime = await self._artwork(wanted)
        work: Path | None = None
        tagged: Path | None = None
        destination: Path | None = None
        try:
            fd, name = tempfile.mkstemp(
                prefix=".repair-", suffix=old.suffix or ".audio", dir=str(old.parent)
            )
            os.close(fd)
            work = Path(name)
            shutil.copy2(old, work)
            tagged = self.tagger.tag(work, wanted, artwork, mime)
            if inspect.isawaitable(tagged):
                tagged = await tagged
            tagged = Path(tagged)
            if not tagged.is_file() or not tagged.stat().st_size:
                raise MusicSourceError("music", "tagging produced no usable audio file")
            destination = old.with_name(
                f"{sanitize_name(wanted.artist)} - {sanitize_name(wanted.title)}{tagged.suffix}"
            )
            if destination.exists() and not self._same_file(destination, old):
                raise MusicSourceError(
                    "music",
                    f"collision: {destination.name} already exists; the original was left alone",
                )
            # Same filesystem: os.replace is an atomic rename.  The tagged
            # output first takes the original path (so a crash between the two
            # steps leaves correct bytes under the old name), then that path is
            # renamed to its artist-title name — still inside this folder.
            os.replace(tagged, old)
            if destination != old:
                os.replace(old, destination)
            await self._sidecar(old, destination, wanted)
            new_stored = self._relative(destination)
            if new_stored != stored:
                affected = references.get(stored, [])
                for watch, row in affected:
                    self.db.update_music_watch_track(
                        int(watch["id"]), str(row["match_key"]), path=new_stored
                    )
                self._rewrite_exports([watch for watch, _row in affected])
            for index, candidate in enumerate(group):
                report.add(
                    "repaired",
                    str(candidate.row["title"] or wanted.title),
                    "" if index == 0 else "shared file repaired once",
                )
        except Exception as exc:
            reason = getattr(exc, "message", "") or str(exc) or type(exc).__name__
            for candidate in group:
                report.add("failed", str(candidate.row["title"] or wanted.title), reason)
        finally:
            if work is not None:
                for leftover in old.parent.glob(f"{work.stem}.*"):
                    if leftover != destination and leftover != old:
                        try:
                            leftover.unlink()
                        except OSError:
                            pass
