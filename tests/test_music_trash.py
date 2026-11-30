"""The shared recoverable-trash helper used by every music removal.

A file leaves the scanned library only by moving into
``download_root/.trash/music`` with its relative folder layout and its lyric
sidecar intact.  Every fixture here is a local temporary file; no binary or
network is involved.
"""

from __future__ import annotations

from pathlib import Path

from arr.config.settings import DEFAULTS, Config
from arr.db import DB
from arr.music import watches
from arr.music.trash import move_to_trash


def cfg(tmp_path: Path, **over) -> Config:
    values = dict(
        DEFAULTS,
        library_root=str(tmp_path / "library"),
        download_root=str(tmp_path / "library"),
    )
    values.update(over)
    return Config(values=values)


def root(tmp_path: Path) -> Path:
    return tmp_path / "library" / "music"


def filed(tmp_path: Path, relative: str, *, lyrics: bool = True) -> tuple[Path, Path, Path]:
    source = root(tmp_path) / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"audio")
    sidecar = source.with_suffix(".lrc")
    if lyrics:
        sidecar.write_text("[00:00.00]hello\n", encoding="utf-8")
    return source, sidecar, root(tmp_path)


def trash(tmp_path: Path) -> Path:
    return tmp_path / "library" / ".trash" / "music"


# ---------------------------------------------------------------------------
# move_to_trash: the one way a tracked music file leaves the library


def test_mp3_and_its_lyrics_move_to_trash_preserving_the_relative_path(tmp_path: Path):
    source, sidecar, music_root = filed(tmp_path, "Todays Top Hits/Artist - Song.mp3")
    target = trash(tmp_path) / "Todays Top Hits" / "Artist - Song.mp3"

    result = move_to_trash(cfg(tmp_path), source, music_root)

    assert result == target
    assert target.read_bytes() == b"audio"
    assert target.with_suffix(".lrc").read_text(encoding="utf-8") == "[00:00.00]hello\n"
    assert not source.exists() and not sidecar.exists(), "nothing is left in the scanned root"


def test_an_emptied_album_folder_is_pruned_but_the_music_root_survives(tmp_path: Path):
    source, _, music_root = filed(tmp_path, "Playlist/Deep Album/One - Song.mp3")

    move_to_trash(cfg(tmp_path), source, music_root)

    assert not (music_root / "Playlist").exists(), "the empty folder goes with the file"
    assert music_root.is_dir(), "the folder a media server scans is never removed"
    assert (trash(tmp_path) / "Playlist" / "Deep Album" / "One - Song.mp3").is_file()


def test_a_track_without_a_sidecar_moves_cleanly(tmp_path: Path):
    source, _, music_root = filed(tmp_path, "Playlist/Song.mp3", lyrics=False)

    move_to_trash(cfg(tmp_path), source, music_root)

    assert (trash(tmp_path) / "Playlist" / "Song.mp3").is_file()
    assert not any(trash(tmp_path).rglob("*.lrc"))


def test_a_file_outside_the_music_root_is_refused_and_left_alone(tmp_path: Path):
    outside = tmp_path / "elsewhere" / "Artist - Song.mp3"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"audio")
    sidecar = outside.with_suffix(".lrc")
    sidecar.write_text("lyrics", encoding="utf-8")

    result = move_to_trash(cfg(tmp_path), outside, root(tmp_path))

    assert result == outside, "a path Onyx cannot account for is not ours to retire"
    assert outside.is_file() and sidecar.is_file()
    assert not trash(tmp_path).exists()


# ---------------------------------------------------------------------------
# WatchService keeps its private entry point for the existing sweep/prune path


def test_watch_service_to_trash_delegates_to_the_shared_helper(tmp_path: Path, monkeypatch):
    service = watches.WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"))
    source, _, _ = filed(tmp_path, "Playlist/Song.mp3")
    calls: list[tuple] = []

    def fake(cfg_arg, source_arg, music_root_arg):
        calls.append((cfg_arg, source_arg, music_root_arg))
        return source_arg.parent / "sentinel.mp3"

    monkeypatch.setattr(watches, "move_to_trash", fake)
    result = service._to_trash(source)

    assert result.name == "sentinel.mp3"
    assert calls == [(service.cfg, source, service.music_root)]
    assert source.is_file(), "the wrapper itself owns no move logic"
