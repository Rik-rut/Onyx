"""Recoverable removal of music files from the scanned library.

Every deletion path — a watch prune, a song row, a whole collection — moves a
file into the same ``download_root/.trash/music`` area, preserving its relative
folder so a later restore knows where it came from.  Nothing is ever deleted
outright here, and the existing ``music_trash_days`` purge owns retention.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from ..config.settings import Config
from ..importer.layout import prune_empty_dirs

__all__ = ["move_to_trash"]


def move_to_trash(cfg: Config, source: Path, music_root: Path) -> Path:
    """Move a retired file and its lyric sidecar into the music trash.

    Only files under the music root are ours to retire: an absolute path
    outside it is returned untouched, because Onyx cannot account for how it
    got there.  The ``.lrc`` companion moves with the audio, so a retired track
    never leaves an orphaned lyric in the folder the media server scans.  The
    emptied album folder goes with it, but the music root itself never does —
    ``prune_empty_dirs`` is audio-aware and boundary-aware.

    Returns the path the audio was moved to, or ``source`` when it was outside
    the root and therefore refused.
    """
    try:
        relative = source.relative_to(music_root)
    except ValueError:
        return source  # outside the scanned root: never move it
    target_root = Path(str(cfg.get("download_root"))) / ".trash" / "music"
    target = target_root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    sidecar = source.with_suffix(".lrc")
    if sidecar.is_file():
        # Same relative location in the trash; the sidecar keeps the audio's
        # stem, so a later restore still pairs them.
        shutil.move(str(sidecar), str(target.with_suffix(".lrc")))
    prune_empty_dirs(source.parent, stop_at=music_root)
    return target
