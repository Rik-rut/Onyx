"""Playlist files are flat ``<Playlist>/Artist - Title``; singles are unchanged.

The layout is the contract a media server sees, so these tests are byte-level
about the returned paths: the sanitized name, the final extension chosen by
the fetcher, and the collision suffix are all part of it.
"""

from pathlib import Path

from arr.importer.layout import (
    import_file,
    playlist_track_dest,
    sanitize_name,
    track_dest,
)


def test_playlist_tracks_are_flat_artist_title_files(tmp_path: Path):
    dest = playlist_track_dest(
        tmp_path, "Today's Top Hits", "Kali Zaythet", "Say You Love Me", ".mp3"
    )
    assert dest == tmp_path / "music" / "Todays Top Hits" / "Kali Zaythet - Say You Love Me.mp3"
    assert dest.parent.parent == tmp_path / "music", "no artist/album subfolders"


def test_playlist_names_are_sanitized(tmp_path: Path):
    dest = playlist_track_dest(tmp_path, "RapCaviar: 2026", "AC/DC?", "Why: Now?", ".flac")
    assert dest == tmp_path / "music" / "RapCaviar - 2026" / "ACDC - Why - Now.flac"


def test_reserved_and_empty_names_get_safe_filenames(tmp_path: Path):
    reserved = playlist_track_dest(tmp_path, "CON", "NUL", "AUX", ".mp3")
    assert reserved.name == "_NUL - _AUX.mp3"
    empty = playlist_track_dest(tmp_path, "", "", "", ".mp3")
    assert empty == tmp_path / "music" / "playlist" / "Unknown - Unknown.mp3"


def test_the_final_extension_is_the_one_the_fetcher_chose(tmp_path: Path):
    for ext in (".mp3", ".m4a", ".opus", ".ogg", ".flac"):
        dest = playlist_track_dest(tmp_path, "Charts", "Artist", "Title", ext)
        assert dest.suffix == ext
        assert dest.stem == "Artist - Title"


def test_a_collision_gets_a_numeric_suffix_and_never_overwrites(tmp_path: Path):
    first = playlist_track_dest(tmp_path, "Charts", "Artist", "Title", ".mp3")
    first.parent.mkdir(parents=True)
    first.write_bytes(b"first")
    src = tmp_path / "incoming.mp3"
    src.write_bytes(b"second")

    imported = import_file(src, first)
    assert imported == first.with_name("Artist - Title.1.mp3")
    assert first.read_bytes() == b"first", "the existing file is left alone"
    assert imported.read_bytes() == b"second"


def test_identical_files_are_not_duplicated(tmp_path: Path):
    dest = playlist_track_dest(tmp_path, "Charts", "Artist", "Title", ".mp3")
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"same")
    src = tmp_path / "incoming.mp3"
    src.write_bytes(b"same")
    assert import_file(src, dest) == dest
    assert sorted(p.name for p in dest.parent.iterdir()) == ["Artist - Title.mp3"]


def test_single_tracks_keep_the_artist_album_numbered_layout(tmp_path: Path):
    dest = track_dest(tmp_path, "Artist", "Album", 3, "Title", ".mp3")
    assert dest == tmp_path / "music" / "Artist" / "Album" / "03 - Title.mp3"
    # Sanitization still applies to singles.
    unsafe = track_dest(tmp_path, "AC/DC", "Back: Black", 1, "Why? Now", ".flac")
    assert unsafe == tmp_path / "music" / "ACDC" / "Back - Black" / "01 - Why Now.flac"


def test_the_playlist_name_is_the_m3u_stem(tmp_path: Path):
    dest = playlist_track_dest(tmp_path, "Today's Top Hits", "A", "B", ".mp3")
    assert dest.parent.name == "Todays Top Hits"
    assert sanitize_name("Today's Top Hits") == "Today's Top Hits"
