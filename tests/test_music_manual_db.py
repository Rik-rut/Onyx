"""The additive ``manual_only`` column and the queries that respect it.

A one-shot download must never masquerade as a watch: the schema change is
additive, old rows stay real watches, and only the paths that explicitly ask
for manual collections see them.
"""

import sqlite3
from pathlib import Path

from arr.core.models import DownloadState
from arr.db import DB


def add(db: DB, key: str, *, manual_only: bool = False, name: str = "Charts") -> int:
    watch_id, created = db.add_music_watch(
        link_key=db.link_key("spotify", "playlist", key),
        source="spotify",
        kind="playlist",
        ref=key,
        url=f"https://open.spotify.com/playlist/{key}",
        name=name,
        interval_minutes=60,
        manual_only=manual_only,
    )
    assert created
    return watch_id


def test_a_fresh_database_has_the_column_and_defaults_to_a_real_watch(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    cols = {row["name"] for row in db._conn.execute("PRAGMA table_info(music_watches)")}
    assert "manual_only" in cols

    watch_id = add(db, "REAL")
    assert db.music_watch(watch_id)["manual_only"] == 0
    assert db.music_watch(watch_id)["enabled"] == 1
    db.close()


def test_existing_rows_survive_the_additive_migration_as_watches(tmp_path: Path):
    path = tmp_path / "old.db"
    # A database written before the manual collection existed: both music
    # tables, but no manual_only column and one established watch.
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE music_watches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            link_key TEXT UNIQUE NOT NULL,
            source TEXT NOT NULL,
            kind TEXT NOT NULL,
            ref TEXT NOT NULL,
            url TEXT NOT NULL,
            name TEXT NOT NULL,
            cover TEXT,
            enabled INTEGER NOT NULL DEFAULT 1,
            interval_minutes INTEGER NOT NULL,
            last_checked_at REAL,
            created_at REAL NOT NULL
        );
        CREATE TABLE music_watch_tracks (
            watch_id INTEGER NOT NULL,
            match_key TEXT NOT NULL,
            source_id TEXT,
            artist TEXT,
            album TEXT,
            title TEXT,
            track_number INTEGER,
            duration_ms INTEGER,
            state TEXT NOT NULL,
            path TEXT,
            downloaded INTEGER NOT NULL DEFAULT 1,
            order_index INTEGER NOT NULL DEFAULT 0,
            reason TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (watch_id, match_key)
        );
        INSERT INTO music_watches
            (link_key, source, kind, ref, url, name, enabled, interval_minutes, created_at)
            VALUES ('spotify:playlist:OLD', 'spotify', 'playlist', 'OLD', 'u',
                    'Old Watch', 1, 60, 1.0);
        INSERT INTO music_watch_tracks
            (watch_id, match_key, state, path, downloaded, created_at, updated_at)
            VALUES (1, 'a|old', 'completed', 'Old/Artist - Old.mp3', 1, 1.0, 1.0);
        """
    )
    conn.commit()
    conn.close()

    db = DB(path)
    watch = db.music_watch(1)
    assert watch["manual_only"] == 0, "an existing row does not become manual"
    assert watch["enabled"] == 1 and watch["interval_minutes"] == 60
    assert [w["id"] for w in db.list_music_watches()] == [1]
    assert len(db.music_watch_tracks(1)) == 1
    db.close()


def test_manual_rows_are_hidden_from_watch_lists_and_state_views(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    real = add(db, "REAL")
    manual = add(db, "MANUAL", manual_only=True, name="Manual Mix")
    row = db.music_watch(manual)
    assert row["manual_only"] == 1 and row["enabled"] == 0
    assert row["last_checked_at"] is None

    db.add_music_watch_track(
        real,
        match_key="a|real",
        artist="A",
        title="Real",
        state=DownloadState.COMPLETED,
        path="A/Artist - Real.mp3",
    )
    db.add_music_watch_track(
        manual,
        match_key="a|manual",
        artist="A",
        title="Manual",
        state=DownloadState.COMPLETED,
        path="A/Artist - Manual.mp3",
    )
    assert [w["id"] for w in db.list_music_watches()] == [real]
    assert {w["id"] for w in db.list_music_watches(include_manual=True)} == {real, manual}
    assert [t["match_key"] for t in db.music_tracks_in_state("completed")] == ["a|real"]
    assert len(db.music_tracks_in_state("completed", include_manual=True)) == 2
    db.close()


def test_promotion_preserves_membership_and_clears_the_check(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    watch_id = add(db, "MANUAL", manual_only=True)
    db.add_music_watch_track(watch_id, match_key="a|one", state=DownloadState.COMPLETED)
    db.add_music_watch_track(watch_id, match_key="a|two", state=DownloadState.FAILED)
    db.set_music_watch_last_checked(watch_id, 1.0)

    db.promote_music_watch(watch_id, 30)
    watch = db.music_watch(watch_id)
    assert watch["manual_only"] == 0 and watch["enabled"] == 1
    assert watch["interval_minutes"] == 30
    assert watch["last_checked_at"] is None, "promotion starts a full backfill"
    assert {t["match_key"] for t in db.music_watch_tracks(watch_id)} == {"a|one", "a|two"}
    assert [w["id"] for w in db.list_music_watches()] == [watch_id]
    db.close()


def test_watches_listing_sees_manual_disabled_and_enabled_collections(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    real = add(db, "REAL")
    manual = add(db, "MANUAL", manual_only=True)
    frozen = add(db, "FROZEN")
    db.set_music_watch_enabled(frozen, False)
    for watch_id in (real, manual, frozen):
        db.add_music_watch_track(
            watch_id,
            match_key="a|shared",
            state=DownloadState.COMPLETED,
            path="A/Artist - Shared.mp3",
        )
    listing = {row["watch_id"]: row for row in db.watches_listing("a|shared")}
    assert set(listing) == {real, manual, frozen}
    assert listing[real]["enabled"] == 1 and listing[real]["manual_only"] == 0
    assert listing[manual]["enabled"] == 0 and listing[manual]["manual_only"] == 1
    assert listing[frozen]["enabled"] == 0 and listing[frozen]["manual_only"] == 0
    db.close()
