"""Watched playlists: add, sweep, switch, prune, trash.

Covers tasks 5.2-5.7 and 6.1-6.5 of add-music-section.  The source reader and
the track fetcher are faked while the database stays real, because the state
machine — what counts as already downloaded, what a prune may touch — is what
these tests are about.
"""

import asyncio
import os
import time
from pathlib import Path

import pytest

from arr.config.settings import DEFAULTS, Config
from arr.core.models import (
    MusicPlaylist,
    MusicSource,
    MusicTrack,
)
from arr.db import DB
from arr.music.errors import MusicSourceError
from arr.music.export import playlist_file_name, read_playlist
from arr.music.fetcher import Fetched
from arr.music.watches import WatchService, match_key

PLAYLIST_URL = "https://open.spotify.com/playlist/XYZ"
DEEZER_URL = "https://www.deezer.com/playlist/7983699971"


def cfg(tmp_path: Path, **over) -> Config:
    values = dict(
        DEFAULTS,
        library_root=str(tmp_path / "library"),
        download_root=str(tmp_path / "library"),
        music_write_m3u=True,
    )
    values.update(over)
    return Config(values=values)


def service_with(
    tmp_path: Path,
    sources=None,
    fetcher=None,
    **config_over,
) -> WatchService:
    """A WatchService over a real database, with the reader and fetcher faked."""
    return WatchService(
        cfg(tmp_path, **config_over),
        DB(tmp_path / "arr.db"),
        sources=sources,
        fetcher=fetcher,
    )


def mt(
    index: int,
    artist: str = "Artist One",
    album: str = "Album One",
    title: str | None = None,
    number: int | None = None,
    duration_seconds: int = 180,
    source_id: str | None = None,
    cover: str = "",
) -> MusicTrack:
    return MusicTrack(
        source=MusicSource.SPOTIFY,
        source_id=source_id or f"TRK{index}",
        artist=artist,
        album=album,
        title=title or f"Track {index}",
        track_number=number if number is not None else index,
        duration_ms=duration_seconds * 1000,
        order=index,
        cover=cover,
    )


class FakeSources:
    """A playlist reader whose list can change between sweeps."""

    def __init__(
        self,
        tracks: list[MusicTrack] | None = None,
        *,
        complete: bool = True,
        name: str = "Today's Top Hits",
        cover: str = "https://c/1.jpg",
        error: str = "",
    ) -> None:
        self.tracks = list(tracks if tracks is not None else [])
        self.complete = complete
        self.name = name
        self.cover = cover
        self.error = error
        self.reads = 0

    async def read(self, source, kind, ref, covers: bool = True):
        self.reads += 1
        if self.error:
            raise MusicSourceError(source, self.error)
        return MusicPlaylist(
            source=MusicSource(source),
            playlist_id=ref,
            name=self.name,
            cover=self.cover,
            kind=kind,
            tracks=list(self.tracks),
            complete=self.complete,
        )


class StubFetcher:
    """A fetcher that files tracks where the library layout says they go."""

    def __init__(self, fail: tuple[str, ...] = ()) -> None:
        self.fail = fail
        self.seen: list[str] = []
        self.paces: list[bool] = []

    async def fetch_batch(self, tracks, *, staging, library_root, backfill=False, folder=None):
        from arr.importer.layout import playlist_track_dest, track_dest

        self.seen.extend(t.title for t in tracks)
        self.paces.append(backfill)
        out = []
        for track in tracks:
            if track.title in self.fail:
                out.append(
                    Fetched(
                        reason=(
                            f"no audio within 3s of the expected 180s for "
                            f"{track.artist} - {track.title}"
                        ),
                        source_id=track.source_id,
                        duration_ms=track.duration_ms,
                    )
                )
                continue
            if folder:
                dest = playlist_track_dest(
                    library_root, folder, track.track_number, track.title, ".mp3"
                )
            else:
                dest = track_dest(
                    library_root,
                    track.artist,
                    track.album,
                    track.track_number,
                    track.title,
                    ".mp3",
                )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"audio")
            out.append(
                Fetched(
                    ok=True,
                    path=dest,
                    source_id=track.source_id,
                    duration_ms=track.duration_ms,
                )
            )
        return out


def build(
    tmp_path: Path,
    tracks: list[MusicTrack] | None = None,
    *,
    complete: bool = True,
    name: str = "Today's Top Hits",
    cover: str = "https://c/1.jpg",
    error: str = "",
    fail: tuple[str, ...] = (),
    **config_over,
):
    """A service wired to fakes, with a real database in a temp folder."""
    database = DB(tmp_path / "arr.db")
    service = WatchService(
        cfg(tmp_path, **config_over),
        database,
        sources=FakeSources(
            tracks, complete=complete, name=name, cover=cover, error=error
        ),
        fetcher=StubFetcher(fail=fail),
    )
    return service, database


def music_root(tmp_path: Path) -> Path:
    return tmp_path / "library" / "music"


def trash_root(tmp_path: Path) -> Path:
    return tmp_path / "library" / ".trash" / "music"


# ---------------------------------------------------------------------------
# 5.2 creating a watch


def test_adding_a_watch_files_every_track_the_playlist_lists_at_once(tmp_path: Path):
    service, db = build(tmp_path, [mt(1), mt(2)])
    watch, created = asyncio.run(service.add(PLAYLIST_URL, interval_minutes=15))
    assert created and watch["name"] == "Today's Top Hits"
    assert watch["source"] == "spotify" and watch["kind"] == "playlist"
    assert watch["interval_minutes"] == 15 and watch["cover"] == "https://c/1.jpg"
    assert watch["last_checked_at"] is not None, "the first check is immediate"
    assert (music_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3").is_file()
    assert len(db.music_watch_tracks(watch["id"])) == 2


def test_the_same_link_added_twice_is_refused_and_the_watch_is_surfaced(tmp_path: Path):
    service, db = build(tmp_path, [mt(1)])
    first, created = asyncio.run(service.add(PLAYLIST_URL))
    fetcher_calls = len(service.fetcher.seen)  # type: ignore[union-attr]
    second, created_again = asyncio.run(service.add(PLAYLIST_URL + "?si=tracking"))
    assert created and not created_again
    assert second["id"] == first["id"]
    assert len(db.list_music_watches()) == 1
    assert len(service.fetcher.seen) == fetcher_calls, "the duplicate fetched nothing"  # type: ignore[union-attr]


def test_a_link_onyx_has_no_reader_for_is_refused_with_a_reason(tmp_path: Path):
    service, _db = build(tmp_path)
    with pytest.raises(MusicSourceError) as raised:
        asyncio.run(service.add("https://example.com/song.mp3"))
    assert "no keyless reader" in raised.value.message


def test_the_default_interval_comes_from_config(tmp_path: Path):
    service, db = build(tmp_path, [mt(1)])
    watch, _ = asyncio.run(service.add(DEEZER_URL))
    assert watch["interval_minutes"] == int(DEFAULTS["music_watch_interval_minutes"])
    assert watch["source"] == "deezer"
    assert db.find_music_watch(db.link_key("deezer", "playlist", "7983699971")) is not None


# ---------------------------------------------------------------------------
# 5.3 the incremental sweep


def test_a_sweep_records_the_track_s_own_artwork(tmp_path: Path):
    """The sweep stores each track's album cover, so the library can render it
    instead of the watch's playlist cover; a track the source gives no art for
    records nothing, and nothing is invented."""
    service, db = build(
        tmp_path, [mt(1, cover="https://c/album1.jpg"), mt(2, cover="")]
    )
    watch, _ = asyncio.run(service.add(PLAYLIST_URL))
    rows = {row["title"]: row for row in db.music_watch_tracks(watch["id"])}
    assert rows["Track 1"]["cover"] == "https://c/album1.jpg", "the track's own art is recorded"
    assert rows["Track 2"]["cover"] == "", "no art supplied means nothing is invented"


def test_only_a_track_new_to_the_playlist_is_downloaded(tmp_path: Path):
    sources = FakeSources([mt(1), mt(2)])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    watch, _ = asyncio.run(service.add(PLAYLIST_URL))
    fetcher.seen.clear()

    sources.tracks.append(mt(3))
    report = asyncio.run(service.sweep(watch["id"]))
    assert fetcher.seen == ["Track 3"], "an incremental sweep fetches only what is new"
    assert report.downloaded == ["Track 3"]
    assert len(service.db.music_watch_tracks(watch["id"])) == 3


def test_an_unchanged_playlist_fetches_nothing_and_still_checks(tmp_path: Path):
    sources = FakeSources([mt(1), mt(2)])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    watch, _ = asyncio.run(service.add(PLAYLIST_URL))
    before = float(watch["last_checked_at"] or 0)
    fetcher.seen.clear()

    report = asyncio.run(service.sweep(watch["id"]))
    assert fetcher.seen == [], "nothing new means no audio touched"
    assert report.downloaded == [] and report.pruned == []
    after = float(service.db.music_watch(watch["id"])["last_checked_at"] or 0)
    assert after >= before and after > 0, "the check still counts"


def test_a_first_sweep_backfills_and_a_later_one_uses_steady_pacing(tmp_path: Path):
    sources = FakeSources([mt(1), mt(2)])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    asyncio.run(service.add(PLAYLIST_URL))
    assert fetcher.paces[0] is True, "a new watch downloads at backfill pacing"
    sources.tracks.append(mt(3))
    asyncio.run(service.sweep(1))
    assert fetcher.paces[1] is False, "an incremental sweep is steady-state"


# ---------------------------------------------------------------------------
# 5.4 identity


def test_a_reissue_wearing_a_new_source_id_is_matched_not_redownloaded(tmp_path: Path):
    sources = FakeSources([mt(1, source_id="OLD9")])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    watch, _ = asyncio.run(service.add(PLAYLIST_URL))
    key = match_key("Artist One", "Track 1")
    stored = service.db.music_watch_track(watch["id"], key)
    assert stored["source_id"] == "OLD9"

    sources.tracks = [mt(1, source_id="NEW1")]
    asyncio.run(service.sweep(watch["id"]))
    assert fetcher.seen == ["Track 1"], "only the first sweep fetched it"
    stored = service.db.music_watch_track(watch["id"], key)
    assert stored["source_id"] == "NEW1", "the reissue updates the id, not the file"


def test_a_two_second_difference_is_still_the_same_track(tmp_path: Path):
    """The identity triple is (artist, title, duration) within tolerance."""
    sources = FakeSources([mt(1, duration_seconds=180)])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    asyncio.run(service.add(PLAYLIST_URL))
    sources.tracks = [mt(1, duration_seconds=182)]
    asyncio.run(service.sweep(1))
    assert fetcher.seen == ["Track 1"], "the second sweep fetched nothing"


# ---------------------------------------------------------------------------
# 5.5 state, not a folder scan


def test_moving_a_downloaded_file_does_not_fetch_it_again(tmp_path: Path):
    sources = FakeSources([mt(1)])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    asyncio.run(service.add(PLAYLIST_URL))
    filed = music_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3"
    filed.replace(tmp_path / "somewhere else.mp3")

    asyncio.run(service.sweep(1))
    assert fetcher.seen == ["Track 1"], "only the immediate first check fetched it"
    stored = service.db.music_watch_track(1, match_key("Artist One", "Track 1"))
    assert stored["state"] == "completed", "stored state, not a folder scan, says it is owned"


# ---------------------------------------------------------------------------
# 5.6 the switch


def test_a_disabled_watch_downloads_nothing_prunes_nothing_and_stays_unchecked(tmp_path: Path):
    sources = FakeSources([mt(1), mt(2)])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    watch, _ = asyncio.run(service.add(PLAYLIST_URL))
    before = service.db.music_watch(watch["id"])["last_checked_at"]
    service.set_enabled(watch["id"], False)
    sources.tracks = [mt(2), mt(3)]  # one arrived, one left
    fetcher.seen.clear()

    report = asyncio.run(service.sweep(watch["id"]))
    assert report.error.startswith("disabled"), report.error
    assert fetcher.seen == [] and report.pruned == []
    assert service.db.music_watch(watch["id"])["last_checked_at"] == before, "frozen, not skipped"
    assert (music_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3").is_file()


def test_re_enabling_a_watch_re_syncs_it_and_keeps_its_interval(tmp_path: Path):
    sources = FakeSources([mt(1), mt(2)])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    watch, _ = asyncio.run(service.add(PLAYLIST_URL, interval_minutes=15))
    service.set_enabled(watch["id"], False)
    sources.tracks = [mt(2), mt(3)]
    service.set_enabled(watch["id"], True)
    fetcher.seen.clear()

    report = asyncio.run(service.sweep(watch["id"]))
    assert fetcher.seen == ["Track 3"], "what was added downloads"
    assert report.pruned == ["Track 1"], "what left is retired"
    assert service.db.music_watch(watch["id"])["interval_minutes"] == 15


# ---------------------------------------------------------------------------
# 6.1 the complete flag gates a prune


def test_a_partial_read_downloads_what_it_saw_and_removes_nothing(tmp_path: Path):
    sources = FakeSources([mt(1), mt(2), mt(3)])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    asyncio.run(service.add(PLAYLIST_URL))
    # A truncated read: two of three tracks, and the source says so.
    sources.tracks = [mt(2), mt(3)]
    sources.complete = False
    report = asyncio.run(service.sweep(1))
    assert report.complete is False
    assert report.pruned == [], "absent from a partial read means nothing"
    assert (music_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3").is_file()
    assert len(service.db.music_watch_tracks(1)) == 3


def test_a_failed_read_leaves_the_watch_due_for_the_next_interval(tmp_path: Path):
    sources = FakeSources([mt(1)], error="Spotify did not answer")
    service = service_with(tmp_path, sources, StubFetcher())
    watch, _ = asyncio.run(service.add(PLAYLIST_URL))
    row = service.db.music_watch(watch["id"])
    assert row["last_checked_at"] is None, "a failed read is not a check"
    assert [w["id"] for w in service.due()] == [watch["id"]], "the interval retries it"


# ---------------------------------------------------------------------------
# 6.2 the trash


def test_a_pruned_track_moves_to_the_music_trash_and_leaves_the_watch(tmp_path: Path):
    sources = FakeSources([mt(1), mt(2)])
    service = service_with(tmp_path, sources, StubFetcher())
    asyncio.run(service.add(PLAYLIST_URL))
    sources.tracks = [mt(2)]

    report = asyncio.run(service.sweep(1))
    assert report.pruned == ["Track 1"]
    filed = music_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3"
    trashed = trash_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3"
    assert not filed.exists(), "the library no longer holds it"
    assert trashed.is_file(), "and it is recoverable, not deleted"
    pruned_row = service.db.music_watch_track(1, match_key("Artist One", "Track 1"))
    assert pruned_row is None, "the watch's list shrank"
    listed = read_playlist(
        music_root(tmp_path) / "Todays Top Hits" / playlist_file_name("Today's Top Hits")
    )
    assert [e.path for e in listed] == ["02 - Track 2.mp3"]


def test_an_emptied_playlist_folder_keeps_its_file_but_the_tracks_are_gone(tmp_path: Path):
    sources = FakeSources([mt(1)])
    service = service_with(tmp_path, sources, StubFetcher())
    asyncio.run(service.add(PLAYLIST_URL))
    sources.tracks = []
    asyncio.run(service.sweep(1))
    assert music_root(tmp_path).is_dir(), "the folder the server scans never goes"
    assert not (music_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3").exists()
    # The folder itself survives: the watch's exported file lives in it, and
    # an emptied playlist is a file the server should still be able to open.
    assert (
        music_root(tmp_path) / "Todays Top Hits" / "Todays Top Hits.m3u"
    ).is_file()


# ---------------------------------------------------------------------------
# 6.3 only files Onyx downloaded


def test_a_track_the_user_already_owned_survives_leaving_the_playlist(tmp_path: Path):
    """Onyx pulled the song in; the person had owned it a minute before."""
    folder = music_root(tmp_path) / "Todays Top Hits"
    folder.mkdir(parents=True)
    owned = folder / "01 - Track 1.flac"
    owned.write_bytes(b"the person's own copy")

    sources = FakeSources([mt(1)])
    fetcher = StubFetcher()
    service = WatchService(cfg(tmp_path), DB(tmp_path / "arr.db"), sources=sources, fetcher=fetcher)
    asyncio.run(service.add(PLAYLIST_URL))
    assert fetcher.seen == [], "there was nothing to fetch"
    row = service.db.music_watch_track(1, match_key("Artist One", "Track 1"))
    assert row["state"] == "completed" and row["downloaded"] == 0

    sources.tracks = []
    asyncio.run(service.sweep(1))
    assert owned.is_file(), "the person's file stays put"
    assert not any(trash_root(tmp_path).rglob("*.flac")) if trash_root(tmp_path).exists() else True


# ---------------------------------------------------------------------------
# 6.4 shared tracks


def test_two_watches_listing_one_recording_share_a_single_file(tmp_path: Path):
    first_sources = FakeSources([mt(1)])
    fetcher = StubFetcher()
    db = DB(tmp_path / "arr.db")
    service = WatchService(cfg(tmp_path), db, sources=first_sources, fetcher=fetcher)
    asyncio.run(service.add(PLAYLIST_URL))

    other = FakeSources([mt(1)], name="Chill Hits")
    service.sources = other  # the same service, a different watch's reader
    watch, created = asyncio.run(service.add(DEEZER_URL))
    assert created
    assert fetcher.seen == ["Track 1"], "the second watch fetched nothing"
    assert watch["name"] == "Chill Hits"
    assert len(list((music_root(tmp_path)).rglob("*.mp3"))) == 1, "one file serves both"


def test_one_watch_dropping_a_shared_track_keeps_the_file(tmp_path: Path):
    first_sources = FakeSources([mt(1)])
    fetcher = StubFetcher()
    db = DB(tmp_path / "arr.db")
    service = WatchService(cfg(tmp_path), db, sources=first_sources, fetcher=fetcher)
    asyncio.run(service.add(PLAYLIST_URL))
    other = FakeSources([mt(1)], name="Chill Hits")
    service.sources = other
    second, _ = asyncio.run(service.add(DEEZER_URL))

    first_sources.tracks = []  # the first playlist drops the track
    service.sources = first_sources
    report = asyncio.run(service.sweep(1))
    assert report.pruned == ["Track 1"], "the watch's list shrinks"
    filed = music_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3"
    assert filed.is_file(), "the other watch still wants it, so the file stays"
    assert not any(trash_root(tmp_path).rglob("*.mp3")) if trash_root(tmp_path).exists() else True
    assert second["name"] == "Chill Hits"
    listed = read_playlist(
        music_root(tmp_path) / "Chill Hits" / playlist_file_name("Chill Hits")
    )
    # The file lives in the first watch's folder: the second watch's m3u
    # lists it with a relative hop.
    assert [e.path for e in listed] == ["../Todays Top Hits/01 - Track 1.mp3"]


# ---------------------------------------------------------------------------
# 6.5 trash retention


def test_a_trashed_file_inside_the_window_is_still_recoverable(tmp_path: Path):
    sources = FakeSources([mt(1)])
    service = service_with(tmp_path, sources, StubFetcher(), music_trash_days=14)
    asyncio.run(service.add(PLAYLIST_URL))
    sources.tracks = []
    asyncio.run(service.sweep(1))
    trashed = trash_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3"
    assert trashed.is_file()
    now = time.time()
    assert service.purge_trash(now=now - 3 * 86_400) == 0, "three days in: still there"
    assert trashed.is_file()


def test_a_trashed_file_past_the_window_is_deleted(tmp_path: Path):
    sources = FakeSources([mt(1)])
    service = service_with(tmp_path, sources, StubFetcher(), music_trash_days=14)
    asyncio.run(service.add(PLAYLIST_URL))
    sources.tracks = []
    asyncio.run(service.sweep(1))
    trashed = trash_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3"
    old = time.time() - 20 * 86_400
    os.utime(trashed, (old, old))
    assert service.purge_trash(now=time.time()) == 1
    assert not trashed.exists(), "the music folder no longer reports it"


def test_retention_does_not_depend_on_any_watch_being_enabled(tmp_path: Path):
    sources = FakeSources([mt(1)])
    service = service_with(tmp_path, sources, StubFetcher(), music_trash_days=14)
    asyncio.run(service.add(PLAYLIST_URL))
    sources.tracks = []
    asyncio.run(service.sweep(1))
    service.set_enabled(1, False)
    trashed = trash_root(tmp_path) / "Todays Top Hits" / "01 - Track 1.mp3"
    old = time.time() - 30 * 86_400
    os.utime(trashed, (old, old))
    assert service.purge_trash(now=time.time()) == 1, "a switched-off watch holds nothing hostage"


# ---------------------------------------------------------------------------
# the interval


def test_due_returns_only_enabled_watches_whose_interval_passed(tmp_path: Path):
    sources = FakeSources([mt(1)])
    service = service_with(tmp_path, sources, StubFetcher())
    watch, _ = asyncio.run(service.add(PLAYLIST_URL, interval_minutes=60))
    now = time.time()
    assert service.due(now=now + 30 * 60) == [], "half an interval is not a check"
    assert [w["id"] for w in service.due(now=now + 61 * 60)] == [watch["id"]]
    service.set_enabled(watch["id"], False)
    assert service.due(now=now + 90 * 60) == [], "a disabled watch is never due"


def test_a_watch_never_checked_is_due_immediately(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    service = WatchService(cfg(tmp_path), db, sources=FakeSources([]), fetcher=StubFetcher())
    db.add_music_watch(
        link_key=db.link_key("spotify", "playlist", "QQQ"),
        source="spotify",
        kind="playlist",
        ref="QQQ",
        url="https://open.spotify.com/playlist/QQQ",
        name="Manual",
        interval_minutes=60,
    )
    assert [w["id"] for w in service.due(now=time.time())] == [1]
