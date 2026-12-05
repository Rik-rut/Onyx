"""Safe, recoverable deletion of music from the Library.

Deleting a song or a whole collection is the one Library action that changes
bytes on disk, so it follows three rules and nothing else:

* a path any other collection still lists is protected — the membership being
  deleted is tombstoned, and the file (and its exported playlists) stay put;
* a file Onyx did not download (``downloaded=0``) leaves the collection but
  stays on disk, because the person put it there;
* everything else moves into ``download_root/.trash/music`` with its ``.lrc``,
  so the existing retention window can still recover it.

A tombstone, not row removal alone, is what makes a deletion from a monitored
playlist durable: the sweep still sees the row and skips the source track
instead of fetching it all over again.

Both surfaces — a song row and a whole collection — go through the same path
helper, so the sharing and ownership checks cannot drift apart.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config.settings import Config
from ..db import DB
from .export import find_playlist_file, write_playlist
from .trash import move_to_trash
from .watches import DONE_STATES

__all__ = ["DeletionService"]


def _result() -> dict[str, Any]:
    """The shared shape both deletion surfaces answer with."""
    return {
        "deleted": False,
        "trashed": [],
        "kept_shared": [],
        "left_on_disk": [],
        "reason": "",
    }


class DeletionService:
    """Delete songs and collections without ever losing a file outright.

    The caller supplies the database handle, which keeps this service usable
    from both the HTTP routes and the CLI and lets a route close it at the end
    of a request.
    """

    def __init__(self, cfg: Config, db: DB) -> None:
        self.cfg = cfg
        self.db = db

    @property
    def music_root(self) -> Path:
        return Path(str(self.cfg.get("library_root"))) / "music"

    @property
    def trash_root(self) -> Path:
        return Path(str(self.cfg.get("download_root"))) / ".trash" / "music"

    # ------------------------------------------------------------------
    # paths

    def _relative(self, raw: object) -> str | None:
        """A safe music-root-relative path, or None if it is not one.

        Stored rows can carry Windows separators and older rows use them, so
        both sides are normalized the same way ``DB.path_references`` does.
        An absolute path is accepted only when it points inside the music root;
        ``..`` segments and anything outside that root are refused, because
        nothing there is ours to move.
        """
        text = str(raw or "").strip().replace("\\", "/")
        if not text:
            return None
        candidate = Path(text)
        has_drive = len(text) >= 2 and text[1] == ":" and text[0].isalpha()
        if candidate.is_absolute() or has_drive or text.startswith("/"):
            try:
                candidate = candidate.relative_to(self.music_root)
            except ValueError:
                return None
        parts = [part for part in candidate.as_posix().split("/") if part and part != "."]
        if not parts or any(part == ".." for part in parts):
            return None
        relative = Path(*parts)
        try:
            base = self.music_root.resolve()
            target = (self.music_root / relative).resolve()
        except OSError:
            return None
        if target != base and base not in target.parents:
            return None
        return relative.as_posix()

    def _absolute(self, relative: str) -> Path:
        return self.music_root / Path(*relative.split("/"))

    def _trashed_relative(self, destination: Path) -> str:
        """Report a trash destination relative to the trash root, when possible."""
        try:
            return destination.relative_to(self.trash_root).as_posix()
        except ValueError:
            return str(destination)

    @staticmethod
    def _note(result: dict[str, Any], text: str) -> None:
        """Keep every distinct outcome in one readable reason."""
        if not result["reason"]:
            result["reason"] = text
        elif text not in result["reason"]:
            result["reason"] += "; " + text

    @staticmethod
    def _is_target(
        row: dict[str, Any], watch_id: int | None, match_key: str | None
    ) -> bool:
        """Is this reference the membership the caller asked to delete?"""
        if watch_id is not None and int(row["watch_id"]) != watch_id:
            return False
        if match_key is not None and str(row["match_key"]) != match_key:
            return False
        return True

    def _rewrite_exports(self, watch_ids: list[int]) -> None:
        """Re-export every collection whose membership just changed.

        A sweep leaves a disabled watch's playlist frozen, but pressing Delete
        is an explicit instruction for that collection: its M3U must stop
        listing the song too.  Collections that merely share the file are not
        in this list, so their frozen exports keep resolving.  A failed write
        is left for the next export, never allowed to undo the deletion.
        """
        if not self.cfg.get("music_write_m3u"):
            return
        for watch_id in set(watch_ids):
            watch = self.db.music_watch(watch_id)
            if watch is None:
                continue
            rows = [
                row
                for row in self.db.music_watch_tracks(watch_id)
                if row["path"] and str(row["state"]) in DONE_STATES
            ]
            try:
                write_playlist(
                    self.music_root,
                    str(watch["name"]),
                    rows,
                    str(watch.get("kind") or "playlist"),
                )
            except OSError:
                continue

    # ------------------------------------------------------------------
    # one physical path

    def _delete_path(
        self,
        relative: str,
        *,
        watch_id: int | None,
        match_key: str | None,
        result: dict[str, Any],
        rewrite: bool = True,
    ) -> bool:
        """Check whether bytes may move, then forget the target membership.

        ``path_references`` answers the ownership question for every path,
        including manual one-shots and disabled real watches.  The target
        membership is excluded from that set: it is the one being deleted, not
        a reason to protect the file.  A path with no membership row at all is
        a loose library file and may be removed without an owner.

        A listed path without a ``watch_id`` is refused.  A path alone cannot
        say which collection's membership to forget, and treating every row as
        the target would tombstone the very protectors this check exists to
        honor.  ``match_key`` narrows a row inside one collection; on its own
        it is not collection-scoped and is not enough either.
        """
        refs = self.db.path_references(relative)
        if refs and watch_id is None:
            self._note(result, "a collection owns this file: resend with its watch_id")
            return False
        targets = [row for row in refs if self._is_target(row, watch_id, match_key)]
        if refs and not targets:
            self._note(result, "this collection does not list that path")
            return False

        others = [row for row in refs if not self._is_target(row, watch_id, match_key)]
        shared = bool(others)
        adopted = bool(refs and not any(int(row["downloaded"]) for row in targets))

        # Every step that can refuse the move happens before the membership is
        # forgotten: a failed move must never leave the collection listing no
        # song while the audio is still on disk. Shared and adopted files are
        # explicitly never moved, but still forget the membership below.
        destination = None
        if not shared and not adopted:
            source = self._absolute(relative)
            if source.exists() and not source.is_file():
                self._note(result, "that path is not a music file")
                return False
            if not source.is_file():
                self._note(result, "the file was already missing")
            else:
                try:
                    moved = move_to_trash(self.cfg, source, self.music_root)
                except OSError as exc:
                    self._note(result, f"could not move the file to trash: {exc}")
                    return False
                if Path(moved) == source:
                    self._note(result, "refused: the file is outside the music root")
                    return False
                destination = moved

        for row in targets:
            self.db.mark_music_watch_track_deleted(
                int(row["watch_id"]), str(row["match_key"])
            )
        if rewrite:
            self._rewrite_exports([int(row["watch_id"]) for row in targets])

        if shared:
            result["kept_shared"].append(relative)
            self._note(result, "kept: another collection still lists this file")
        elif adopted:
            result["left_on_disk"].append(relative)
            self._note(result, "left on disk: Onyx did not download this file")
        elif destination is not None:
            result["trashed"].append(self._trashed_relative(destination))
            self._note(result, "moved to recoverable trash")
        return True

    # ------------------------------------------------------------------
    # the two public surfaces

    def delete_song(
        self,
        path: str,
        *,
        watch_id: int | None = None,
        match_key: str | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Delete one Library song (a membership, a file, or both).

        ``watch_id`` (optionally narrowed by ``match_key``) identifies the
        membership being removed and is required whenever a collection lists
        the path.  A loose file with no membership row supplies neither and is
        treated as library-managed, so it goes to recoverable trash.
        """
        result = _result()
        if not confirm:
            self._note(result, 'confirmation required: resend with {"confirm": true}')
            return result
        relative = self._relative(path)
        if relative is None:
            self._note(result, "no such music file")
            return result
        result["deleted"] = self._delete_path(
            relative,
            watch_id=int(watch_id) if watch_id else None,
            match_key=str(match_key) if match_key else None,
            result=result,
        )
        return result

    def delete_collection(self, watch_id: int, *, confirm: bool = False) -> dict[str, Any]:
        """Delete a whole collection: its memberships, files and exported M3U.

        This is deliberately not the watch routes' "forget" action.  Monitoring
        stops because the watch is removed outright, every owned song goes
        through the same sharing checks as a single deletion, and the exported
        playlist moves to the same trash folder as its audio.
        """
        result = _result()
        if not confirm:
            self._note(result, 'confirmation required: resend with {"confirm": true}')
            return result
        wid = int(watch_id) if watch_id else 0
        watch = self.db.music_watch(wid)
        if watch is None:
            self._note(result, "no such collection")
            return result

        for row in self.db.music_watch_tracks(wid):
            relative = self._relative(row["path"])
            if relative is None:
                continue
            self._delete_path(
                relative,
                watch_id=wid,
                match_key=str(row["match_key"]),
                result=result,
                rewrite=False,  # this collection's M3U is about to be trashed
            )
        self.db.remove_music_watch(wid)

        playlist = find_playlist_file(
            self.music_root, str(watch["name"]), str(watch.get("kind") or "playlist")
        )
        if playlist is not None:
            try:
                destination = move_to_trash(self.cfg, playlist, self.music_root)
            except OSError as exc:
                self._note(result, f"could not move the playlist to trash: {exc}")
            else:
                if Path(destination) != playlist:
                    result["trashed"].append(self._trashed_relative(destination))
                    self._note(result, "exported playlist moved to recoverable trash")
        self._note(result, "collection removed: monitoring stopped")
        result["deleted"] = True
        return result
