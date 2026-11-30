"""The exported playlist file: what a media server actually scans.

Onyx writes one `.m3u` per watch into the music root, listing the tracks that
are on disk *right now*, in the source playlist's own order.  That file is the
whole media-server contract: the server scans the music folder, imports the
playlist, and shows it.  Because the server's import is read-only, Onyx rewrites
the file rather than trying to keep it in sync — a listener's edits made inside
the server are overwritten at the next rewrite, which is why the rewrite happens
after every completed track and not just at the end of a sweep.

Paths inside the file are relative to the file itself, so the same tree served
from a different mount root still resolves.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..importer.layout import sanitize_name

__all__ = [
    "playlist_file_name",
    "find_playlist_file",
    "write_playlist",
    "read_playlist",
    "PlaylistEntry",
]

# A media server accepts either extension on read; Onyx writes the plain one.
PLAYLIST_EXTS = (".m3u", ".m3u8")


@dataclass
class PlaylistEntry:
    """One parsed playlist line: duration, display title, resolved file."""

    duration_seconds: int = 0
    title: str = ""
    path: str = ""


def playlist_file_name(name: str, kind: str = "playlist") -> str:
    """`<Playlist Name>.m3u`, with the name made filesystem-safe.

    Apostrophes are dropped here rather than inside :func:`sanitize_name`,
    which also names movies and TV shows, where ``Don't Look Back`` should
    keep its apostrophe.  A watch with no name at all falls back to the kind
    it came from, so it still has exactly one file.
    """
    safe = sanitize_name(str(name or "").replace("'", "").replace("’", ""))
    if not safe or safe == "Unknown":  # sanitize_name's own "nothing left" marker
        safe = sanitize_name(kind)
    return f"{safe}.m3u"


def find_playlist_file(music_root: Path, name: str, kind: str = "playlist") -> Path | None:
    """The exported file for a playlist name, either extension.

    A server (or a person) may hand back a `.m3u8`; reading only the extension
    Onyx wrote would make a watch look like it lost its file.
    """
    stem = playlist_file_name(name, kind)[: -len(".m3u")]
    for suffix in PLAYLIST_EXTS:
        candidate = music_root / f"{stem}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def _field(track: Any, key: str, default: Any = None) -> Any:
    """Read a track's field whether it is a model or a stored db row."""
    if isinstance(track, Mapping):
        value = track.get(key, default)
    else:
        value = getattr(track, key, default)
    return default if value is None else value


def write_playlist(
    music_root: Path,
    name: str,
    tracks: Sequence[Any],
    kind: str = "playlist",
) -> Path | None:
    """Rewrite `<Playlist Name>.m3u` against the filesystem.

    Only files that exist right now are listed, so a half-downloaded playlist
    yields a valid file rather than one full of entries the server cannot open.
    Order comes from the source playlist (``order_index``), never from the
    order downloads happened to finish in — a playlist that fills in out of
    order still plays in order.
    """
    root = Path(music_root)
    ordered = sorted(
        tracks,
        key=lambda t: int(_field(t, "order_index", _field(t, "order", 0)) or 0),
    )
    lines = ["#EXTM3U"]
    listed = 0
    for track in ordered:
        raw = _field(track, "path", "")
        if not raw:
            continue
        stored = Path(str(raw))
        if stored.is_absolute():
            absolute = stored
        else:
            # A watch's stored path is relative to the music root, so the tree
            # can be moved wholesale and the watch still finds its files.
            absolute = root / stored
        if not absolute.is_file():
            continue
        try:
            relative = absolute.relative_to(root)
        except ValueError:  # the file is outside the music root: nothing to list
            continue
        duration = int(_field(track, "duration_ms", 0) or 0) // 1000
        artist = _field(track, "artist", "") or ""
        title = _field(track, "title", "") or ""
        lines.append(f"#EXTINF:{duration},{artist} - {title}".rstrip())
        lines.append(relative.as_posix())  # posix, so the file resolves anywhere
        listed += 1
    target = root / playlist_file_name(name, kind)
    # A watch created before its first track still gets a file: the server should
    # see an empty playlist rather than a folder that has no playlist at all.
    target.parent.mkdir(parents=True, exist_ok=True)
    # UTF-8 without BOM, LF endings: a media server that is not a text editor
    # should not have to guess what a BOM or a CR means.
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return target


def read_playlist(path: Path) -> list[PlaylistEntry]:
    """Parse an exported (or server-exported) playlist file.

    Tolerant on purpose: servers emit extra directives, blank lines and either
    extension, and a reader that throws on any of them makes the watch look
    broken for no reason the user can see.
    """
    out: list[PlaylistEntry] = []
    duration = 0
    title = ""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            head, _, label = line[len("#EXTINF:") :].partition(",")
            try:
                duration = int(float(head.split(".")[0]))
            except (TypeError, ValueError):
                duration = 0
            title = label.strip()
            continue
        if line.startswith("#"):
            continue
        out.append(
            PlaylistEntry(duration_seconds=duration, title=title, path=line.replace("\\", "/"))
        )
        duration, title = 0, ""
    return out
