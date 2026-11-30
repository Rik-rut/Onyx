"""The exported `.m3u`: the media server's whole view of a watch.

Covers tasks 7.1-7.5 of add-music-section.  These are byte-level where it
matters: a media server is not a text editor, and a BOM or a CR is something
it should not have to interpret.
"""

from pathlib import Path

from arr.config.settings import DEFAULTS, Config
from arr.music.export import (
    find_playlist_file,
    playlist_file_name,
    read_playlist,
    write_playlist,
)


def track(
    index: int,
    *,
    order: int,
    duration_ms: int = 181_000,
    artist: str = "Kali Zaythet",
    title: str = "Say You Love Me",
    album: str = "Re Rewind",
    present: bool = True,
    music_root: Path | None = None,
) -> dict:
    """A stored watch row: exactly what `write_playlist` is handed."""
    relative = f"{artist}/{album}/{index:02d} - {title}.mp3"
    if present and music_root is not None:
        target = music_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"audio")
    return {
        "match_key": f"{artist.lower()}|{title.lower()}",
        "source_id": f"TRK{index}",
        "artist": artist,
        "album": album,
        "title": title,
        "duration_ms": duration_ms,
        "path": relative if present else None,
        "order_index": order,
        "state": "completed",
        "downloaded": 1,
    }


def service_with(tmp_path: Path, **config_over):
    """A WatchService over a real database, for the export-side rules."""
    from arr.db import DB
    from arr.music.watches import WatchService

    library = tmp_path / "library"
    settings = Config(
        values=dict(
            DEFAULTS,
            library_root=str(library),
            download_root=str(library),
            **config_over,
        )
    )
    database = DB(tmp_path / "arr.db")
    return WatchService(settings, database), database, library


def filed_row(tmp_path: Path, database, library: Path, name: str = "Charts") -> Path:
    """One completed, filed track plus the watch that lists it."""
    database.add_music_watch(
        link_key=database.link_key("spotify", "playlist", "XYZ"),
        source="spotify",
        kind="playlist",
        ref="XYZ",
        url="https://open.spotify.com/playlist/XYZ",
        name=name,
        interval_minutes=60,
    )
    database.add_music_watch_track(
        1,
        match_key="kali zaythet|say you love me",
        source_id="TRK1",
        artist="Kali Zaythet",
        album="Re Rewind",
        title="Say You Love Me",
        duration_ms=181_000,
        state="completed",
        path="Kali Zaythet/Re Rewind/01 - Say You Love Me.mp3",
        order_index=1,
    )
    target = library / "music" / "Kali Zaythet" / "Re Rewind" / "01 - Say You Love Me.mp3"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"audio")
    return target


# ---------------------------------------------------------------------------
# 7.1 the file's shape


def test_the_exported_file_carries_durations_titles_and_relative_paths(tmp_path: Path):
    root = tmp_path / "library" / "music"
    rows = [track(1, order=1, music_root=root), track(2, order=2, music_root=root)]
    written = write_playlist(root, "Charts", rows)
    assert written is not None and written.is_file()
    # The file sits inside the folder the tracks are filed in, so its entries
    # are siblings of the file itself.
    assert written.parent.name == "Charts"
    assert written.name == "Charts.m3u"
    text = written.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "#EXTM3U"
    assert "#EXTINF:181,Kali Zaythet - Say You Love Me" in text
    assert "Kali Zaythet/Re Rewind/01 - Say You Love Me.mp3" in text
    assert "\\" not in text, "posix separators, so the file resolves anywhere"


def test_entries_resolve_from_a_different_mount_root(tmp_path: Path):
    """Relative paths are the point: the same tree served elsewhere still works.

    The entry is read back and opened against a *different* root than the one
    that was written, which is what a server mounting the folder somewhere else
    does every day.
    """
    root = tmp_path / "mnt" / "original" / "music"
    rows = [track(1, order=1, music_root=root)]
    written = write_playlist(root, "Charts", rows)

    mirror = tmp_path / "mnt" / "served" / "music"
    mirror.mkdir(parents=True)
    (mirror / "Kali Zaythet").mkdir(parents=True)
    (root / "Kali Zaythet" / "Re Rewind").replace(mirror / "Kali Zaythet" / "Re Rewind")
    (mirror / "Charts").mkdir()

    # The entry resolves from the m3u's own folder, not from the music root.
    entries = read_playlist(written)
    assert len(entries) == 1
    base = mirror / "Charts"
    assert (base / entries[0].path).is_file(), "the entry resolves under a foreign root"
    assert entries[0].duration_seconds == 181
    assert entries[0].title == "Kali Zaythet - Say You Love Me"


def test_the_file_name_is_the_playlist_name_made_safe(tmp_path: Path):
    assert playlist_file_name("Today's Top Hits") == "Todays Top Hits.m3u"
    assert playlist_file_name("RapCaviar: 2026") == "RapCaviar - 2026.m3u"
    # A watch with no name still gets exactly one file: the kind it came from.
    assert playlist_file_name("") == "playlist.m3u"
    assert playlist_file_name("", "album") == "album.m3u"


# ---------------------------------------------------------------------------
# 7.2 order comes from the source playlist


def test_out_of_order_completions_still_produce_ordered_entries(tmp_path: Path):
    """The album filled in backwards; the playlist still plays forwards."""
    root = tmp_path / "library" / "music"
    rows = [
        track(3, order=3, music_root=root),
        track(1, order=1, music_root=root),
        track(2, order=2, music_root=root),
    ]
    written = write_playlist(root, "Charts", rows)
    entries = read_playlist(written)
    # The files sit outside the m3u's own folder in this fixture, so the
    # entries carry a relative hop; inside a real playlist folder they are
    # bare siblings.
    assert [e.path for e in entries] == [
        "../Kali Zaythet/Re Rewind/01 - Say You Love Me.mp3",
        "../Kali Zaythet/Re Rewind/02 - Say You Love Me.mp3",
        "../Kali Zaythet/Re Rewind/03 - Say You Love Me.mp3",
    ]


# ---------------------------------------------------------------------------
# 7.3 rewritten against the filesystem, not against intent


def test_a_partially_downloaded_playlist_yields_a_valid_file(tmp_path: Path):
    root = tmp_path / "library" / "music"
    rows = [
        track(1, order=1, music_root=root),
        track(2, order=2, present=False, music_root=root),
        track(3, order=3, music_root=root),
    ]
    written = write_playlist(root, "Charts", rows)
    text = written.read_text(encoding="utf-8")
    entries = read_playlist(written)
    assert len(entries) == 2, "the missing track is not listed, and the file is still valid"
    assert "02 -" not in text
    assert text.splitlines()[0] == "#EXTM3U"


def test_a_file_with_no_completed_tracks_lists_nothing_but_stays_valid(tmp_path: Path):
    root = tmp_path / "library" / "music"
    rows = [track(1, order=1, present=False, music_root=root)]
    written = write_playlist(root, "Charts", rows)
    assert written is not None
    assert written.read_text(encoding="utf-8") == "#EXTM3U\n"
    assert read_playlist(written) == []


def test_a_prune_rewrites_the_file_in_the_same_operation(tmp_path: Path):
    """The sweep prunes and rewrites in one operation: the server never sees
    a retired track."""
    root = tmp_path / "library" / "music"
    rows = [track(1, order=1, music_root=root), track(2, order=2, music_root=root)]
    written = write_playlist(root, "Charts", rows)
    assert len(read_playlist(written)) == 2

    (root / rows[0]["path"]).unlink()
    written = write_playlist(root, "Charts", rows)
    entries = read_playlist(written)
    assert [e.path for e in entries] == ["../Kali Zaythet/Re Rewind/02 - Say You Love Me.mp3"]


# ---------------------------------------------------------------------------
# 7.4 the rewrite rides on the watch's state


def test_a_disabled_watch_does_not_rewrite_its_file(tmp_path: Path):
    """A frozen watch's exported file is left exactly as it was."""
    service, database, library = service_with(tmp_path)
    filed_row(tmp_path, database, library)
    assert service.write_playlist(1) is not None
    exported = library / "music" / "Charts" / playlist_file_name("Charts")
    assert exported.is_file()
    exported.unlink()

    database.set_music_watch_enabled(1, False)
    assert service.write_playlist(1) is None, "a frozen watch does not touch its file"
    assert not exported.exists(), "and nothing recreated it"


def test_music_write_m3u_off_skips_the_file(tmp_path: Path):
    service, database, library = service_with(tmp_path, music_write_m3u=False)
    filed_row(tmp_path, database, library)
    assert service.write_playlist(1) is None


def test_a_watch_with_no_filed_tracks_writes_no_file(tmp_path: Path):
    service, database, library = service_with(tmp_path)
    database.add_music_watch(
        link_key=database.link_key("spotify", "playlist", "XYZ"),
        source="spotify",
        kind="playlist",
        ref="XYZ",
        url="https://open.spotify.com/playlist/XYZ",
        name="Charts",
        interval_minutes=60,
    )
    database.add_music_watch_track(
        1,
        match_key="k|t",
        source_id="TRK1",
        artist="A",
        album="B",
        title="T",
        duration_ms=181_000,
        state="failed",
        reason="no audio within 3s",
        order_index=1,
    )
    assert service.write_playlist(1) is None, "nothing on disk: nothing to export"


# ---------------------------------------------------------------------------
# 7.5 bytes on disk, and both extensions on read


def test_the_file_is_utf8_without_a_bom_and_with_lf_endings(tmp_path: Path):
    root = tmp_path / "library" / "music"
    rows = [
        track(1, order=1, artist="Björk", title="Würe & Wild", music_root=root),
        track(2, order=2, artist="Björk", title="Würe & Wild", music_root=root),
    ]
    written = write_playlist(root, "Charts", rows)
    payload = written.read_bytes()
    assert not payload.startswith(b"\xef\xbb\xbf"), "no BOM"
    assert b"\r" not in payload, "LF only"
    assert "Björk".encode() in payload, "the name is stored as UTF-8, not escaped"


def test_a_server_exported_m3u8_is_read_as_the_same_playlist(tmp_path: Path):
    root = tmp_path / "library" / "music"
    target = root / "Charts" / "Charts.m3u8"
    target.parent.mkdir(parents=True)
    target.write_text(
        "#EXTM3U\r\n"
        "#EXTINF:200.00000,Artist - Song\r\n"
        "Artist/Album/01 - Song.mp3\r\n"
        "#EXTVLCOPT:download=false\r\n"
        "#EXTINF:120,Other - Track\r\n"
        "Other/Album/02 - Track.mp3\r\n",
        encoding="utf-8",
        newline="",
    )
    assert find_playlist_file(root, "Charts") == target, "a .m3u8 counts as the watch's file"
    entries = read_playlist(target)
    assert [e.path for e in entries] == [
        "Artist/Album/01 - Song.mp3",
        "Other/Album/02 - Track.mp3",
    ], "extra directives are skipped, not fatal"
    assert entries[0].duration_seconds == 200, "a fractional duration still parses"
    assert entries[0].title == "Artist - Song"


def test_find_playlist_file_reports_nothing_when_there_is_no_file(tmp_path: Path):
    root = tmp_path / "library" / "music"
    root.mkdir(parents=True)
    assert find_playlist_file(root, "Charts") is None
    target = root / "Charts" / "Charts.m3u"
    target.parent.mkdir(parents=True)
    target.write_text("#EXTM3U\n", encoding="utf-8")
    assert find_playlist_file(root, "Charts") == target


# ---------------------------------------------------------------------------
# manual collections export from the same stored rows as watches
# ---------------------------------------------------------------------------


def manual_watch(database, library: Path, name: str = "Manual Mix") -> int:
    watch_id, created = database.add_music_watch(
        link_key=database.link_key("spotify", "playlist", name),
        source="spotify",
        kind="playlist",
        ref=name,
        url=f"https://open.spotify.com/playlist/{name}",
        name=name,
        interval_minutes=60,
        manual_only=True,
    )
    assert created
    return watch_id


def playlist_row(
    library: Path,
    index: int,
    order: int,
    *,
    folder: str = "Manual Mix",
    artist: str = "Kali Zaythet",
    title: str = "Say You Love Me",
    present: bool = True,
    shared: bool = False,
) -> dict:
    """A stored row whose file sits beside the m3u (or in a shared folder)."""
    relative = f"{folder}/{artist} - {title} {index}.mp3"
    if present:
        target = library / "music" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"audio")
    return {
        "match_key": f"{artist.lower()}|{title.lower()}|{index}",
        "artist": artist,
        "title": f"{title} {index}",
        "duration_ms": 181_000,
        "path": relative,
        "order_index": order,
        "state": "completed",
        "downloaded": 1,
        "shared": shared,
    }


def add_rows(database, watch_id: int, rows: list[dict]) -> None:
    for row in rows:
        database.add_music_watch_track(
            watch_id,
            match_key=row["match_key"],
            artist=row["artist"],
            title=row["title"],
            duration_ms=row["duration_ms"],
            path=row["path"],
            order_index=row["order_index"],
            state=row["state"],
        )


def test_a_manual_collection_exports_an_m3u_although_it_is_disabled(tmp_path: Path):
    service, database, library = service_with(tmp_path)
    watch_id = manual_watch(database, library)
    assert database.music_watch(watch_id)["enabled"] == 0
    add_rows(database, watch_id, [playlist_row(library, 1, order=1)])

    written = service.write_playlist(watch_id)
    assert written is not None
    assert written == library / "music" / "Manual Mix" / "Manual Mix.m3u"
    entries = read_playlist(written)
    assert [e.path for e in entries] == ["Kali Zaythet - Say You Love Me 1.mp3"]
    assert (written.parent / entries[0].path).is_file(), (
        "the entry resolves from the m3u's own folder"
    )


def test_manual_entries_follow_the_source_order_not_completion_order(tmp_path: Path):
    service, database, library = service_with(tmp_path)
    watch_id = manual_watch(database, library)
    add_rows(
        database,
        watch_id,
        [
            playlist_row(library, 3, order=3),
            playlist_row(library, 1, order=1),
            playlist_row(library, 2, order=2),
        ],
    )
    written = service.write_playlist(watch_id)
    entries = read_playlist(written)
    assert [e.path for e in entries] == [
        "Kali Zaythet - Say You Love Me 1.mp3",
        "Kali Zaythet - Say You Love Me 2.mp3",
        "Kali Zaythet - Say You Love Me 3.mp3",
    ]


def test_a_partial_manual_batch_still_exports_a_valid_file(tmp_path: Path):
    service, database, library = service_with(tmp_path)
    watch_id = manual_watch(database, library)
    add_rows(
        database,
        watch_id,
        [
            playlist_row(library, 1, order=1),
            playlist_row(library, 2, order=2, present=False),
            playlist_row(library, 3, order=3),
        ],
    )
    written = service.write_playlist(watch_id)
    assert written is not None
    entries = read_playlist(written)
    assert [e.path for e in entries] == [
        "Kali Zaythet - Say You Love Me 1.mp3",
        "Kali Zaythet - Say You Love Me 3.mp3",
    ]
    assert "2.mp3" not in written.read_text(encoding="utf-8")


def test_a_shared_file_is_exported_with_a_relative_hop_that_resolves(tmp_path: Path):
    service, database, library = service_with(tmp_path)
    watch_id = manual_watch(database, library)
    # The file belongs to a different collection's folder: the export must
    # point at it with a hop that resolves from this m3u's own folder.
    add_rows(
        database,
        watch_id,
        [playlist_row(library, 1, order=1, folder="Other Mix", shared=True)],
    )
    written = service.write_playlist(watch_id)
    assert written is not None
    entries = read_playlist(written)
    assert [e.path for e in entries] == ["../Other Mix/Kali Zaythet - Say You Love Me 1.mp3"]
    assert (written.parent / entries[0].path).is_file()


def test_a_disabled_real_watch_is_frozen_while_a_manual_one_exports(tmp_path: Path):
    service, database, library = service_with(tmp_path)
    real = filed_row(tmp_path, database, library)
    del real  # the file exists; only the export state matters here
    database.set_music_watch_enabled(1, False)
    assert service.write_playlist(1) is None

    manual = manual_watch(database, library, "Manual Mix")
    add_rows(database, manual, [playlist_row(library, 1, order=1)])
    assert service.write_playlist(manual) is not None
