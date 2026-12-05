import time

from arr.core.models import DownloadState
from arr.db import DB


def test_download_add_dedupe(tmp_path):
    db = DB(tmp_path / "arr.db")
    assert db.add_download("h1", media_type="movie", title="X") is True
    assert db.add_download("h1", media_type="movie", title="X") is False
    db.close()


def test_download_state_transition(tmp_path):
    db = DB(tmp_path / "arr.db")
    db.add_download("h2", media_type="movie")
    db.set_download_state("h2", DownloadState.DOWNLOADING)
    d = db.get_download("h2")
    assert d["state"] == "downloading"
    db.close()


def test_download_prefix_and_case_insensitive(tmp_path):
    db = DB(tmp_path / "arr.db")
    db.add_download(
        "b6abea6bac7debb9bcf845983727fa6edfced29d",
        media_type="movie",
        title="Spider-Man",
    )
    # Exact match
    assert db.get_download("b6abea6bac7debb9bcf845983727fa6edfced29d") is not None
    # Case-insensitive
    assert db.get_download("B6ABEA6BAC7DEBB9BCF845983727FA6EDFCED29D") is not None
    # Prefix match (8 chars as in table)
    prefix_match = db.get_download("b6abea6b")
    assert prefix_match is not None
    assert prefix_match["title"] == "Spider-Man"
    # Case-insensitive prefix
    assert db.get_download("B6ABEA6B") is not None
    # Non-existent
    assert db.get_download("nonexistent") is None
    db.close()


def test_episode_dedupe(tmp_path):
    db = DB(tmp_path / "arr.db")
    assert db.episode_state(1, 1, 1) is None
    db.set_episode_state(1, 1, 1, "imported", infohash="h", path="/x")
    assert db.episode_state(1, 1, 1) == "imported"
    db.set_episode_state(1, 1, 1, "downloading")
    assert db.episode_state(1, 1, 1) == "downloading"
    db.close()


def test_monitored_series(tmp_path):
    db = DB(tmp_path / "arr.db")
    sid = db.add_monitored(7, "Show", "tt7", "Returning Series", None)
    assert sid >= 1
    db.set_last_checked(sid, time.time())
    rows = db.list_monitored()
    assert rows[0]["title"] == "Show"
    db.remove_monitored(sid)
    assert db.list_monitored() == []
    db.close()


def test_subtitles_table(tmp_path):
    db = DB(tmp_path / "arr.db")
    db.add_subtitle("/m/x.mkv", "en", "missing", "missing")
    rows = db.list_subtitles("/m/x.mkv")
    assert rows[0]["source"] == "missing"
    db.close()


def test_sqlite_wal_mode_and_pragmas(tmp_path):
    db_file = tmp_path / "wal_test.db"
    db = DB(db_file)
    cur = db._conn.cursor()
    journal = cur.execute("PRAGMA journal_mode;").fetchone()[0]
    synchronous = cur.execute("PRAGMA synchronous;").fetchone()[0]
    busy_timeout = cur.execute("PRAGMA busy_timeout;").fetchone()[0]
    assert journal.lower() == "wal"
    assert synchronous in (1, "NORMAL", "normal")  # 1 corresponds to NORMAL
    assert busy_timeout == 15000
    db.close()


def test_sqlite_concurrent_read_write(tmp_path):
    import threading

    db_file = tmp_path / "concurrency.db"
    errors = []

    def writer_task():
        try:
            db_w = DB(db_file)
            for i in range(50):
                db_w.add_download(f"hash_{i}", media_type="movie", title=f"Movie {i}")
            db_w.close()
        except Exception as e:
            errors.append(e)

    def reader_task():
        try:
            db_r = DB(db_file)
            for _ in range(50):
                _ = db_r.list_downloads()
            db_r.close()
        except Exception as e:
            errors.append(e)

    t1 = threading.Thread(target=writer_task)
    t2 = threading.Thread(target=reader_task)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert errors == []


def test_library_matches_crud_and_migration(tmp_path):
    db = DB(tmp_path / "arr.db")
    db.upsert_library_match(
        "movie",
        "Unknown Clip (2020)",
        "tt1375666",
        title="Inception",
        year=2010,
        poster="https://img.example/inception.jpg",
    )
    row = db.get_library_match("movie", "Unknown Clip (2020)")
    assert row is not None
    assert row["external_id"] == "tt1375666"
    assert row["title"] == "Inception"
    assert len(db.list_library_matches()) == 1

    db.upsert_library_match(
        "movie", "Unknown Clip (2020)", "tt0816692", title="Interstellar", year=2014
    )
    assert db.get_library_match("movie", "Unknown Clip (2020)")["external_id"] == "tt0816692"

    db.delete_library_match("movie", "Unknown Clip (2020)")
    assert db.get_library_match("movie", "Unknown Clip (2020)") is None
    db.close()


def test_music_watch_tables_round_trip_without_disturbing_older_rows(tmp_path):
    """Task 5.1: watches and their tracks arrive, and nothing older moves."""
    db = DB(tmp_path / "arr.db")
    db.add_download("AB" * 20, media_type="movie", title="In Inception (2010)")
    db.add_monitored(12, "Breaking", None, "Returning", None)
    db.upsert_library_match("tv", "Breaking (2015)", "tt1234567", title="Breaking", year=2015)

    key = db.link_key("spotify", "playlist", "XYZ")
    watch_id, created = db.add_music_watch(
        link_key=key,
        source="spotify",
        kind="playlist",
        ref="XYZ",
        url="https://open.spotify.com/playlist/XYZ",
        name="Today's Top Hits",
        cover="https://c/1.jpg",
        interval_minutes=60,
    )
    assert created and watch_id > 0
    assert db.find_music_watch(key)["name"] == "Today's Top Hits"

    again = db.add_music_watch(
        link_key=key,
        source="spotify",
        kind="playlist",
        ref="XYZ",
        url="https://open.spotify.com/embed/playlist/XYZ?si=tracking",
        name="Today's Top Hits",
        interval_minutes=60,
    )
    assert again == (watch_id, False), "a duplicate link is refused, not created"

    db.add_music_watch_track(
        watch_id,
        match_key="artist one|track one",
        source_id="TRK1",
        artist="Artist One",
        album="Album One",
        title="Track One",
        track_number=1,
        duration_ms=181_000,
        state=DownloadState.COMPLETED,
        path="downloads/music/Artist One/Album One/01 - Track One.mp3",
        order_index=1,
    )
    rows = db.music_watch_tracks(watch_id)
    assert len(rows) == 1
    assert rows[0]["state"] == "completed" and rows[0]["path"].endswith(".mp3")
    assert rows[0]["source_id"] == "TRK1"

    db.update_music_watch_track(
        watch_id,
        "artist one|track one",
        source_id="TRK9",
        state=DownloadState.FAILED,
        reason="no audio within 3s",
    )
    moved = db.music_watch_track(watch_id, "artist one|track one")
    assert moved["source_id"] == "TRK9" and moved["reason"] == "no audio within 3s"

    assert db.find_music_watch_track(watch_id, source_id="TRK9") is not None
    assert db.find_music_watch_track(watch_id, match_key="artist one|track one") is not None
    assert db.find_music_watch_track(watch_id, source_id="NOPE") is None

    assert [w["watch_id"] for w in db.watches_listing("artist one|track one")] == [watch_id]
    assert db.music_tracks_in_state("failed")[0]["playlist"] == "Today's Top Hits"

    db.set_music_watch_enabled(watch_id, False)
    frozen = db.music_watch(watch_id)
    assert frozen["enabled"] == 0 and frozen["interval_minutes"] == 60, (
        "the switch keeps the interval"
    )

    db.set_music_watch_last_checked(watch_id, time.time())
    assert db.music_watch(watch_id)["last_checked_at"] is not None

    db.set_music_watch_meta(watch_id, "", "")
    assert db.music_watch(watch_id)["name"] == "Today's Top Hits", (
        "an empty re-read cannot blank a name"
    )

    db.remove_music_watch(watch_id)
    assert db.list_music_watches() == [] and db.music_watch_tracks(watch_id) == []

    # Nothing older moved.
    assert db.get_download("AB" * 20)["title"] == "In Inception (2010)"
    assert db.list_monitored()[0]["title"] == "Breaking"
    assert db.get_library_match("tv", "Breaking (2015)")["external_id"] == "tt1234567"
    db.close()


def test_a_pre_existing_database_gains_the_music_tables(tmp_path):
    """SCHEMA only runs on a first-ever database, so `_migrate` carries the rest."""
    path = tmp_path / "arr.db"
    db = DB(path)
    db.add_monitored(12, "Breaking", None, "Returning", None)
    db.close()

    import sqlite3

    old = sqlite3.connect(str(path))
    old.execute("DROP TABLE music_watches")
    old.execute("DROP TABLE music_watch_tracks")
    old.commit()
    old.close()

    reopened = DB(path)
    assert reopened.list_music_watches() == [], "the tables exist again, empty"
    key = reopened.link_key("deezer", "playlist", "7983699971")
    watch_id, created = reopened.add_music_watch(
        link_key=key,
        source="deezer",
        kind="playlist",
        ref="7983699971",
        url="https://www.deezer.com/playlist/7983699971",
        name="Charts",
        interval_minutes=30,
    )
    assert created and watch_id > 0
    assert reopened.list_monitored()[0]["title"] == "Breaking", "the old rows survived"
    reopened.close()


def test_the_watch_track_cover_column_is_fresh_and_migrates(tmp_path):
    """A first-ever database has the column in its schema, and a pre-cover
    database gains it through `_migrate`, the way the `downloads` columns do.
    A row recorded before the column existed reads as no artwork, and a new
    row round-trips its cover."""
    import sqlite3

    path = tmp_path / "arr.db"
    db = DB(path)
    key = db.link_key("spotify", "playlist", "COVER1")
    watch_id, created = db.add_music_watch(
        link_key=key,
        source="spotify",
        kind="playlist",
        ref="COVER1",
        url="https://open.spotify.com/playlist/COVER1",
        name="Cover Test",
        cover="https://c/playlist.jpg",
        interval_minutes=60,
    )
    assert created and watch_id > 0
    db.add_music_watch_track(
        watch_id,
        match_key="artist|one",
        source_id="TRK1",
        artist="Artist",
        album="Album",
        title="One",
        state=DownloadState.COMPLETED,
        path="Artist/Album/01 - One.mp3",
        order_index=1,
        cover="https://c/album1.jpg",
    )
    assert db.music_watch_track(watch_id, "artist|one")["cover"] == "https://c/album1.jpg"
    db.close()

    # Simulate a pre-cover database by dropping the column out of a live one,
    # then reopen: the migration adds it back, and the old row reads empty.
    old = sqlite3.connect(str(path))
    old.execute("ALTER TABLE music_watch_tracks DROP COLUMN cover")
    old.commit()
    old.close()

    reopened = DB(path)
    cols = {r["name"] for r in reopened._conn.execute("PRAGMA table_info(music_watch_tracks)")}
    assert "cover" in cols, "the additive migration ran"
    legacy = reopened.music_watch_track(watch_id, "artist|one")
    assert legacy["cover"] in (None, ""), "a pre-cover row reads as no artwork"
    reopened.add_music_watch_track(
        watch_id,
        match_key="artist|two",
        source_id="TRK2",
        artist="Artist",
        album="Album",
        title="Two",
        state=DownloadState.COMPLETED,
        path="Artist/Album/02 - Two.mp3",
        order_index=2,
        cover="https://c/album2.jpg",
    )
    assert reopened.music_watch_track(watch_id, "artist|two")["cover"] == "https://c/album2.jpg"
    reopened.close()


def test_the_watch_list_is_newest_first(tmp_path):
    """Task 11.5: a pasted playlist appears at the top of the list, not the bottom.

    created_at is a float timestamp, so the second watch is strictly newer;
    the id tie-break covers the (unreliable-in-practice) same-timestamp case.
    """
    db = DB(tmp_path / "arr.db")
    first_id, _ = db.add_music_watch(
        link_key=db.link_key("spotify", "playlist", "A"),
        source="spotify",
        kind="playlist",
        ref="A",
        url="https://open.spotify.com/playlist/A",
        name="First",
    )
    second_id, _ = db.add_music_watch(
        link_key=db.link_key("spotify", "playlist", "B"),
        source="spotify",
        kind="playlist",
        ref="B",
        url="https://open.spotify.com/playlist/B",
        name="Second",
    )
    listed = [row["id"] for row in db.list_music_watches()]
    assert listed == [second_id, first_id], "the watch just added leads the list"
    db.close()

