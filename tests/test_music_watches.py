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
    MusicKind,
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
        self.covers_seen: list[bool] = []
        self.enriched: list[str] = []
        # A fake "source page" lookup: enrichment fills the wanted track's
        # album/cover, exactly like MusicSources.enrich does in production.
        self.enrich_metadata: dict[str, tuple[str, str]] = {}

    async def read(self, source, kind, ref, covers: bool = True):
        self.reads += 1
        self.covers_seen.append(covers)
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

    async def enrich(self, source, track):
        self.enriched.append(track.title)
        album, cover = self.enrich_metadata.get(track.title, ("", ""))
        if album:
            track.album = album
        if cover:
            track.cover = cover


class StubFetcher:
    """A fetcher that files tracks where the library layout says they go."""

    def __init__(
        self, fail: tuple[str, ...] = (), *, source_id: str = ""
    ) -> None:
        self.fail = fail
        self.source_id = source_id  # a duration-matched YouTube candidate id
        self.seen: list[str] = []
        self.paces: list[bool] = []

    async def fetch_batch(
        self,
        tracks,
        *,
        staging,
        library_root,
        backfill=False,
        folder=None,
        on_start=None,
        on_finish=None,
    ):
        from arr.importer.layout import playlist_track_dest, track_dest

        self.seen.extend(t.title for t in tracks)
        self.paces.append(backfill)
        out = []
        for index, track in enumerate(tracks):
            if on_start is not None:
                on_start(index, track)
            if track.title in self.fail:
                result = Fetched(
                    reason=(
                        f"no audio within 3s of the expected 180s for "
                        f"{track.artist} - {track.title}"
                    ),
                    source_id=track.source_id,
                    duration_ms=track.duration_ms,
                )
            else:
                if folder:
                    dest = playlist_track_dest(
                        library_root, folder, track.artist, track.title, ".mp3"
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
                result = Fetched(
                    ok=True,
                    path=dest,
                    source_id=self.source_id or track.source_id,
                    duration_ms=track.duration_ms,
                )
            out.append(result)
            if on_finish is not None:
                on_finish(index, track, result)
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
    assert (music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3").is_file()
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
    filed = music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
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
    assert (music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3").is_file()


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
    assert (music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3").is_file()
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
    filed = music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
    trashed = trash_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
    assert not filed.exists(), "the library no longer holds it"
    assert trashed.is_file(), "and it is recoverable, not deleted"
    pruned_row = service.db.music_watch_track(1, match_key("Artist One", "Track 1"))
    assert pruned_row is None, "the watch's list shrank"
    listed = read_playlist(
        music_root(tmp_path) / "Todays Top Hits" / playlist_file_name("Today's Top Hits")
    )
    assert [e.path for e in listed] == ["Artist One - Track 2.mp3"]


def test_an_emptied_playlist_folder_keeps_its_file_but_the_tracks_are_gone(tmp_path: Path):
    sources = FakeSources([mt(1)])
    service = service_with(tmp_path, sources, StubFetcher())
    asyncio.run(service.add(PLAYLIST_URL))
    sources.tracks = []
    asyncio.run(service.sweep(1))
    assert music_root(tmp_path).is_dir(), "the folder the server scans never goes"
    assert not (music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3").exists()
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
    owned = folder / "Artist One - Track 1.flac"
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
    filed = music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
    assert filed.is_file(), "the other watch still wants it, so the file stays"
    assert not any(trash_root(tmp_path).rglob("*.mp3")) if trash_root(tmp_path).exists() else True
    assert second["name"] == "Chill Hits"
    listed = read_playlist(
        music_root(tmp_path) / "Chill Hits" / playlist_file_name("Chill Hits")
    )
    # The file lives in the first watch's folder: the second watch's m3u
    # lists it with a relative hop.
    assert [e.path for e in listed] == ["../Todays Top Hits/Artist One - Track 1.mp3"]


# ---------------------------------------------------------------------------
# 6.5 trash retention


def test_a_trashed_file_inside_the_window_is_still_recoverable(tmp_path: Path):
    sources = FakeSources([mt(1)])
    service = service_with(tmp_path, sources, StubFetcher(), music_trash_days=14)
    asyncio.run(service.add(PLAYLIST_URL))
    sources.tracks = []
    asyncio.run(service.sweep(1))
    trashed = trash_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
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
    trashed = trash_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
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
    trashed = trash_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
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


# ---------------------------------------------------------------------------
# 4.1/4.2 manual collections and canonical metadata
# ---------------------------------------------------------------------------


def manual_playlist(
    ref: str,
    tracks: list[MusicTrack],
    *,
    name: str = "Manual Mix",
    source: MusicSource = MusicSource.SPOTIFY,
    kind: MusicKind = MusicKind.PLAYLIST,
    complete: bool = True,
) -> MusicPlaylist:
    """A collection as the route hands it to ``download_manual``."""
    return MusicPlaylist(
        source=source,
        playlist_id=ref,
        name=name,
        url=f"https://open.spotify.com/playlist/{ref}",
        kind=kind,
        tracks=tracks,
        complete=complete,
    )


def test_sweep_reads_without_covers_and_enriches_only_tracks_it_will_download(
    tmp_path: Path,
):
    sources = FakeSources([mt(1, cover=""), mt(2, cover="")])
    sources.enrich_metadata = {
        "Track 1": ("Real Album 1", "https://c/real1.jpg"),
        "Track 2": ("Real Album 2", "https://c/real2.jpg"),
    }
    service, db = build(tmp_path)
    service.sources = sources
    watch, _ = asyncio.run(service.add(PLAYLIST_URL))
    # ``add`` reads once for the list's name, then the first sweep reads
    # again; both deliberately skip artwork.
    assert sources.covers_seen == [False, False]
    assert sources.enriched == ["Track 1", "Track 2"]

    sources.enriched.clear()
    asyncio.run(service.sweep(watch["id"]))
    assert sources.covers_seen == [False, False, False]
    assert all(covers is False for covers in sources.covers_seen), (
        "every read, including unchanged ones, skips artwork"
    )
    assert sources.enriched == [], "an unchanged row is never re-enriched"

    sources.tracks.append(mt(3, cover=""))
    sources.enriched.clear()
    asyncio.run(service.sweep(watch["id"]))
    assert sources.enriched == ["Track 3"], "only the new track is enriched"
    assert db.music_watch_track(watch["id"], match_key("Artist One", "Track 1"))[
        "cover"
    ] == "https://c/real1.jpg"


def test_the_youtube_candidate_cannot_replace_the_wanted_track_metadata(
    tmp_path: Path,
):
    wanted = mt(1, artist="Wanted Artist", cover="")
    sources = FakeSources([wanted])
    sources.enrich_metadata = {"Track 1": ("Wanted Album", "https://c/wanted.jpg")}
    database = DB(tmp_path / "arr.db")
    service = WatchService(
        cfg(tmp_path),
        database,
        sources=sources,
        fetcher=StubFetcher(source_id="YOUTUBE-OPUS-CANDIDATE"),
    )
    asyncio.run(service.add(PLAYLIST_URL))
    row = database.music_watch_track(1, match_key("Wanted Artist", "Track 1"))
    assert row["source_id"] == "YOUTUBE-OPUS-CANDIDATE", "the audio candidate is recorded"
    assert row["artist"] == "Wanted Artist", "but its metadata is not authoritative"
    assert row["album"] == "Wanted Album"
    assert row["cover"] == "https://c/wanted.jpg"


def test_a_manual_download_creates_a_non_monitored_collection_with_an_m3u(
    tmp_path: Path,
):
    service, db = build(tmp_path)
    report = asyncio.run(
        service.download_manual(manual_playlist("MANUAL1", [mt(1), mt(2)]))
    )
    watch = db.find_music_watch(db.link_key("spotify", "playlist", "MANUAL1"))
    assert watch is not None
    assert watch["manual_only"] == 1 and watch["enabled"] == 0
    assert watch["last_checked_at"] is None, "a one-shot download is not a check"
    assert db.list_music_watches() == [], "manual rows are not watches"
    assert len(db.list_music_watches(include_manual=True)) == 1
    assert service.due() == [], "and they are never scheduled"
    assert report.downloaded == ["Track 1", "Track 2"]
    assert report.pruned == [] and report.checked_at == 0.0

    exported = music_root(tmp_path) / "Manual Mix" / "Manual Mix.m3u"
    assert exported.is_file()
    assert [e.path for e in read_playlist(exported)] == [
        "Artist One - Track 1.mp3",
        "Artist One - Track 2.mp3",
    ]


def test_a_manual_download_never_prunes_even_on_a_complete_reread(tmp_path: Path):
    service, db = build(tmp_path)
    asyncio.run(service.download_manual(manual_playlist("MANUAL1", [mt(1), mt(2)])))
    filed = music_root(tmp_path) / "Manual Mix" / "Artist One - Track 1.mp3"
    assert filed.is_file()

    report = asyncio.run(service.download_manual(manual_playlist("MANUAL1", [])))
    assert report.pruned == []
    assert filed.is_file(), "a manual collection has no subscription to leave"
    assert len(db.music_watch_tracks(1)) == 2
    assert db.music_watch(1)["last_checked_at"] is None


def test_repeating_a_manual_download_reuses_the_collection_and_its_files(
    tmp_path: Path,
):
    service, db = build(tmp_path)
    playlist = manual_playlist("MANUAL1", [mt(1), mt(2)])
    asyncio.run(service.download_manual(playlist))
    service.fetcher.seen.clear()
    report = asyncio.run(service.download_manual(playlist))

    assert report.downloaded == []
    assert service.fetcher.seen == [], "accounted files are not fetched again"
    assert len(db.list_music_watches(include_manual=True)) == 1
    assert len(db.music_watch_tracks(1)) == 2
    assert db.music_watch(1)["manual_only"] == 1
    assert db.music_watch(1)["last_checked_at"] is None


def test_manual_download_does_not_change_an_existing_watch_settings(tmp_path: Path):
    service, db = build(tmp_path, [mt(1)])
    watch, _ = asyncio.run(service.add(PLAYLIST_URL, interval_minutes=15))
    before = db.music_watch(watch["id"])
    service.fetcher.seen.clear()

    asyncio.run(
        service.download_manual(
            manual_playlist("XYZ", [mt(1), mt(2)], name="Today's Top Hits")
        )
    )
    after = db.music_watch(watch["id"])
    assert after["manual_only"] == 0 and after["enabled"] == 1
    assert after["interval_minutes"] == before["interval_minutes"] == 15
    assert after["last_checked_at"] == before["last_checked_at"]
    assert len(db.music_watch_tracks(watch["id"])) == 2, "the new track joins it"


def test_promoting_a_manual_collection_keeps_members_and_starts_a_sweep(
    tmp_path: Path,
):
    sources = FakeSources([mt(1), mt(2)])
    service, db = build(tmp_path)
    service.sources = sources
    asyncio.run(service.download_manual(manual_playlist("MANUAL1", [mt(1), mt(2)])))
    assert db.music_watch_track(1, match_key("Artist One", "Track 1")) is not None

    sources.tracks.append(mt(3))
    report = asyncio.run(service.promote(1, 30))
    watch = db.music_watch(1)
    assert watch["manual_only"] == 0 and watch["enabled"] == 1
    assert watch["interval_minutes"] == 30
    assert watch["last_checked_at"] is not None
    assert report.downloaded == ["Track 3"] and report.backfill is True
    assert len(db.music_watch_tracks(1)) == 3, "every member survived promotion"
    assert [w["id"] for w in db.list_music_watches()] == [1], "now a real watch"
    assert [w["id"] for w in service.due(now=time.time() + 31 * 60)] == [1]


def test_a_partial_manual_batch_records_failures_and_exports_what_arrived(
    tmp_path: Path,
):
    service, db = build(tmp_path, fail=("Track 2",))
    report = asyncio.run(
        service.download_manual(manual_playlist("MANUAL1", [mt(1), mt(2), mt(3)]))
    )
    assert report.downloaded == ["Track 1", "Track 3"]
    assert [title for title, _ in report.failed] == ["Track 2"]
    assert len(db.music_watch_tracks(1)) == 3, "the failed track remains a member"
    assert db.music_watch_track(1, match_key("Artist One", "Track 2"))["state"] == "failed"
    entries = read_playlist(music_root(tmp_path) / "Manual Mix" / "Manual Mix.m3u")
    assert [e.path for e in entries] == [
        "Artist One - Track 1.mp3",
        "Artist One - Track 3.mp3",
    ]


def test_a_pre_existing_sanitized_artist_title_file_is_adopted(tmp_path: Path):
    folder = music_root(tmp_path) / "Todays Top Hits"
    folder.mkdir(parents=True)
    owned = folder / "Artist One - Why - Now.flac"
    owned.write_bytes(b"the person's own copy")

    sources = FakeSources([mt(1, title="Why: Now?")])
    service, db = build(tmp_path)
    service.sources = sources
    asyncio.run(service.add(PLAYLIST_URL))
    assert service.fetcher.seen == [], "the existing file is not re-downloaded"
    row = db.music_watch_track(1, match_key("Artist One", "Why: Now?"))
    assert row["downloaded"] == 0 and row["path"] == "Todays Top Hits/Artist One - Why - Now.flac"


# ---------------------------------------------------------------------------
# 4.5 shared ownership, disabled watches, and sidecars
# ---------------------------------------------------------------------------


def test_a_manual_collection_shares_a_watch_file_and_protects_it(tmp_path: Path):
    first = FakeSources([mt(1)])
    db = DB(tmp_path / "arr.db")
    service = WatchService(cfg(tmp_path), db, sources=first, fetcher=StubFetcher())
    asyncio.run(service.add(PLAYLIST_URL))

    report = asyncio.run(service.download_manual(manual_playlist("MANUAL1", [mt(1)])))
    assert report.reused == ["Track 1"]
    assert len(list(music_root(tmp_path).rglob("*.mp3"))) == 1, "one file serves both"
    for name in ("Todays Top Hits", "Manual Mix"):
        entries = read_playlist(music_root(tmp_path) / name / f"{name}.m3u")
        assert len(entries) == 1
        assert (music_root(tmp_path) / name / entries[0].path).is_file(), (
            "both exports resolve the shared file from their own folder"
        )

    first.tracks = []
    service.sources = first
    asyncio.run(service.sweep(1))
    shared = music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
    assert shared.is_file(), "the manual reference keeps it"
    assert not trash_root(tmp_path).exists() or not any(trash_root(tmp_path).rglob("*.mp3"))


def test_a_disabled_watch_does_not_protect_a_file_another_watch_drops(
    tmp_path: Path,
):
    first = FakeSources([mt(1)])
    db = DB(tmp_path / "arr.db")
    service = WatchService(cfg(tmp_path), db, sources=first, fetcher=StubFetcher())
    asyncio.run(service.add(PLAYLIST_URL))
    second = FakeSources([mt(1)], name="Chill Hits")
    service.sources = second
    asyncio.run(service.add(DEEZER_URL))  # adopts the first watch's file
    service.set_enabled(1, False)

    second.tracks = []
    service.sources = second
    asyncio.run(service.sweep(2))
    filed = music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
    assert not filed.exists(), "a frozen watch does not reserve the file"
    assert (trash_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3").is_file()


def test_a_trashed_track_takes_its_lyrics_sidecar_with_it(tmp_path: Path):
    sources = FakeSources([mt(1)])
    service = service_with(tmp_path, sources, StubFetcher())
    asyncio.run(service.add(PLAYLIST_URL))
    filed = music_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.mp3"
    lyrics = filed.with_suffix(".lrc")
    lyrics.write_text("[00:00.00]hello\n", encoding="utf-8")

    sources.tracks = []
    asyncio.run(service.sweep(1))
    assert not lyrics.exists(), "no orphaned sidecar in the scanned library"
    trashed = trash_root(tmp_path) / "Todays Top Hits" / "Artist One - Track 1.lrc"
    assert trashed.read_text(encoding="utf-8") == "[00:00.00]hello\n"


def test_a_file_outside_the_music_root_is_never_moved_to_trash(tmp_path: Path):
    service = service_with(tmp_path, FakeSources([]), StubFetcher())
    outside = tmp_path / "elsewhere" / "Artist One - Track 1.mp3"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"audio")
    sidecar = outside.with_suffix(".lrc")
    sidecar.write_text("lyrics", encoding="utf-8")

    assert service._to_trash(outside) == outside
    assert outside.is_file() and sidecar.is_file()
    assert not trash_root(tmp_path).exists() or not any(trash_root(tmp_path).rglob("*"))


# ---------------------------------------------------------------------------
# polish-music-queue-and-playlists 1.1: the queue-view state helpers
#
# These move only the recorded state of a membership row: a dismissed row, a
# stranded row, or a failed row back to the queue.  None of them may touch a
# file, an ``.m3u``, or remove a membership.


def test_the_queue_hidden_column_is_added_by_the_migration(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    columns = {
        row["name"] for row in db._conn.execute("PRAGMA table_info(music_watch_tracks)")
    }
    assert "queue_hidden" in columns, "the additive queue-view column is migrated in"


def _watch(db: DB, ref: str) -> int:
    watch_id, _created = db.add_music_watch(
        link_key=f"k{ref}", source="deezer", kind="playlist", ref=ref, url="u", name=f"N{ref}"
    )
    return watch_id


def test_settled_tracks_hide_without_losing_membership_and_requeue_brings_them_back(
    tmp_path: Path,
):
    db = DB(tmp_path / "arr.db")
    watch_id = _watch(db, "1")
    db.add_music_watch_track(
        watch_id, match_key="done", title="Done", state="completed", path="a/b.mp3"
    )
    db.add_music_watch_track(
        watch_id, match_key="bad", title="Bad", state="failed", reason="no audio"
    )
    db.add_music_watch_track(watch_id, match_key="work", title="Work", state="queued")

    # "Clear done" hides the settled rows only; the in-flight row stays visible.
    assert db.hide_settled_music_queue_tracks(watch_id) == 2
    assert db.music_watch_track(watch_id, "done")["queue_hidden"] == 1
    assert db.music_watch_track(watch_id, "bad")["queue_hidden"] == 1
    assert db.music_watch_track(watch_id, "work")["queue_hidden"] == 0
    # Hiding never removes membership, a path, or a tombstone.
    assert db.music_watch_track(watch_id, "done")["path"] == "a/b.mp3"
    assert len(db.music_watch_tracks(watch_id)) == 3

    # A retry returns the failed track to the queue and un-hides it.
    assert db.requeue_failed_music_tracks(watch_id) == 1
    bad = db.music_watch_track(watch_id, "bad")
    assert bad["state"] == "queued" and bad["reason"] == "" and bad["queue_hidden"] == 0


def test_reset_stale_in_flight_tracks_fails_only_stranded_rows(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    watch_id = _watch(db, "2")
    db.add_music_watch_track(watch_id, match_key="a", title="A", state="downloading")
    db.add_music_watch_track(
        watch_id, match_key="b", title="B", state="completed", path="x.mp3"
    )
    db.add_music_watch_track(watch_id, match_key="c", title="C", state="failed", reason="old")

    assert db.reset_stale_in_flight_music_tracks() == 1
    assert db.music_watch_track(watch_id, "a")["state"] == "failed"
    assert db.music_watch_track(watch_id, "a")["reason"] == "Interrupted by server restart"
    # Completed and already-failed rows are left exactly as they were.
    assert db.music_watch_track(watch_id, "b")["state"] == "completed"
    assert db.music_watch_track(watch_id, "c")["reason"] == "old"


def test_requeue_can_target_a_single_track_or_every_failure(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    watch_id = _watch(db, "3")
    db.add_music_watch_track(watch_id, match_key="one", title="One", state="failed", reason="r1")
    db.add_music_watch_track(watch_id, match_key="two", title="Two", state="failed", reason="r2")

    # A named track is requeued on its own.
    assert db.requeue_failed_music_tracks(watch_id, match_key="one") == 1
    assert db.music_watch_track(watch_id, "one")["state"] == "queued"
    assert db.music_watch_track(watch_id, "two")["state"] == "failed"
    # A bulk requeue catches the rest.
    assert db.requeue_failed_music_tracks(watch_id) == 1
    assert db.music_watch_track(watch_id, "two")["state"] == "queued"


# ---------------------------------------------------------------------------
# polish-music-queue-and-playlists 1.2: live per-track state during a sweep
#
# ``_sync`` must persist every track it is about to fetch as QUEUED before the
# first download lands, then move each track DOWNLOADING -> COMPLETED/FAILED as
# its fetch runs, so ``/ws/queue`` can stream progress without waiting for the
# whole batch.


def test_a_sweep_queues_every_track_up_front_then_settles_each_live(tmp_path: Path):
    from arr.importer.layout import playlist_track_dest

    db = DB(tmp_path / "arr.db")
    queued_at_start: list[str] = []
    downloading_seen: set[str] = set()

    class PeekingFetcher:
        """Observes the rows _sync persisted, then drives the live callbacks."""

        async def fetch_batch(
            self,
            tracks,
            *,
            staging,
            library_root,
            backfill=False,
            folder=None,
            on_start=None,
            on_finish=None,
        ):
            # Before any download: every track _sync is about to fetch is
            # already recorded as queued.
            for watch in db.list_music_watches():
                for row in db.music_watch_tracks(int(watch["id"])):
                    queued_at_start.append(str(row["state"]))
            out = []
            for index, track in enumerate(tracks):
                if on_start is not None:
                    on_start(index, track)
                # The start callback moved this track to downloading live.
                for watch in db.list_music_watches():
                    for row in db.music_watch_tracks(int(watch["id"])):
                        if str(row["state"]) == "downloading":
                            downloading_seen.add(str(row["match_key"]))
                dest = playlist_track_dest(
                    library_root, folder or "x", track.artist, track.title, ".mp3"
                )
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"audio")
                result = Fetched(
                    ok=True,
                    path=dest,
                    source_id=track.source_id,
                    duration_ms=track.duration_ms,
                )
                out.append(result)
                if on_finish is not None:
                    on_finish(index, track, result)
            return out

    sources = FakeSources([mt(1), mt(2)])
    service = WatchService(cfg(tmp_path), db, sources=sources, fetcher=PeekingFetcher())
    asyncio.run(service.add(PLAYLIST_URL))

    # Up front: both tracks were queued before the first download began.
    assert queued_at_start and set(queued_at_start) == {"queued"}
    # Live: each track passed through downloading as its fetch ran.
    assert downloading_seen == {
        match_key("Artist One", "Track 1"),
        match_key("Artist One", "Track 2"),
    }
    # Settled: the sweep ended with both tracks completed.
    states = {str(row["state"]) for row in db.music_watch_tracks(1)}
    assert states == {"completed"}
