"""Tombstones and path references: the database half of safe music deletion.

A deleted membership row is kept, not erased, so a later sweep can skip it;
a path lookup must still see every *other* collection that lists a file,
including manual one-shots and disabled watches.  Everything here is a local
database fixture: no network, no files on disk.
"""

import sqlite3
from pathlib import Path

from arr.core.models import DownloadState
from arr.db import DB


def watch(
    db: DB, key: str, *, name: str = "P", manual_only: bool = False, enabled: bool = True
) -> int:
    watch_id, created = db.add_music_watch(
        link_key=f"deezer:playlist:{key}",
        source="deezer",
        kind="playlist",
        ref=key,
        url=f"https://www.deezer.com/playlist/{key}",
        name=name,
        manual_only=manual_only,
    )
    assert created
    if not enabled:
        db.set_music_watch_enabled(watch_id, False)
    return watch_id


def test_fresh_database_has_additive_deleted_column_defaulting_to_zero(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    cols = {row["name"] for row in db._conn.execute("PRAGMA table_info(music_watch_tracks)")}
    assert "deleted" in cols

    watch_id = watch(db, "fresh")
    db.add_music_watch_track(
        watch_id,
        match_key="a|live",
        title="Live",
        path="P/A - Live.mp3",
        state=DownloadState.COMPLETED,
    )
    row = db.find_music_watch_track(watch_id, match_key="a|live")
    assert row is not None and row["deleted"] == 0
    assert db.music_watch_tracks(watch_id)[0]["deleted"] == 0
    assert len(db.path_references("P/A - Live.mp3")) == 1
    db.close()


def test_tombstone_hides_row_from_lists_but_sweeps_can_still_see_it(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    watch_id = watch(db, "x:y:1", manual_only=True)
    db.add_music_watch_track(
        watch_id, match_key="a|t", title="T", path="P/A - T.mp3",
        state=DownloadState.COMPLETED,
    )

    db.mark_music_watch_track_deleted(watch_id, "a|t")

    assert db.music_watch_tracks(watch_id) == []
    tombstone = db.find_music_watch_track(watch_id, match_key="a|t")
    assert tombstone is not None and tombstone["deleted"] == 1
    assert db.watches_listing("a|t") == []
    assert db.path_references("P/A - T.mp3") == []

    # A row inserted as a tombstone behaves the same way as one tombstoned later.
    db.add_music_watch_track(
        watch_id, match_key="a|u", path="P/A - U.mp3", deleted=True
    )
    assert db.music_watch_tracks(watch_id) == []
    inserted = db.find_music_watch_track(watch_id, match_key="a|u")
    assert inserted is not None and inserted["deleted"] == 1
    assert db.path_references("P/A - U.mp3") == []

    # A source list that still names the deleted song must not resurrect it.
    db.add_music_watch_track(
        watch_id, match_key="a|t", title="T again", path="P/A - T.mp3"
    )
    again = db.find_music_watch_track(watch_id, match_key="a|t")
    assert again is not None and again["deleted"] == 1
    assert db.music_watch_tracks(watch_id) == []
    assert db.path_references("P/A - T.mp3") == []
    db.close()


def test_existing_rows_survive_the_additive_deleted_migration(tmp_path: Path):
    path = tmp_path / "old.db"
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
            cover TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (watch_id, match_key)
        );
        INSERT INTO music_watches
            (link_key, source, kind, ref, url, name, enabled, interval_minutes, created_at)
            VALUES ('deezer:playlist:OLD', 'deezer', 'playlist', 'OLD', 'u',
                    'Old Watch', 1, 60, 1.0);
        INSERT INTO music_watch_tracks
            (watch_id, match_key, state, path, downloaded, created_at, updated_at)
            VALUES (1, 'a|old', 'completed', 'Old/Artist - Old.mp3', 1, 1.0, 1.0);
        """
    )
    conn.commit()
    conn.close()

    db = DB(path)
    cols = {row["name"] for row in db._conn.execute("PRAGMA table_info(music_watch_tracks)")}
    assert "deleted" in cols
    rows = db.music_watch_tracks(1)
    assert len(rows) == 1 and rows[0]["deleted"] == 0
    assert rows[0]["path"] == "Old/Artist - Old.mp3"
    # An old row is a live row, so it still protects its path from deletion.
    assert len(db.path_references("Old/Artist - Old.mp3")) == 1
    db.close()


def test_path_references_include_manual_and_disabled_watches(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    manual = watch(db, "manual", name="P", manual_only=True)
    disabled = watch(db, "disabled", name="P", enabled=False)
    unrelated = watch(db, "unrelated", name="Other")
    for watch_id in (manual, disabled):
        db.add_music_watch_track(
            watch_id,
            match_key="a|shared",
            title="T",
            path="P/A - T.mp3",
            state=DownloadState.COMPLETED,
            downloaded=watch_id == disabled,
        )
    db.add_music_watch_track(
        unrelated, match_key="a|other", path="Other/B - U.mp3",
        state=DownloadState.COMPLETED,
    )

    refs = db.path_references("P/A - T.mp3")
    assert len(refs) == 2
    by_watch = {int(r["watch_id"]): r for r in refs}
    assert set(by_watch) == {manual, disabled}
    assert {int(r["manual_only"]) for r in refs} == {0, 1}
    # A manual collection starts disabled, so both refs on this path are off;
    # the fields still report each watch's own state faithfully.
    assert {int(r["enabled"]) for r in refs} == {0}
    assert {int(r["downloaded"]) for r in refs} == {0, 1}
    assert {r["watch_name"] for r in refs} == {"P"}
    assert {r["kind"] for r in refs} == {"playlist"}
    assert {r["match_key"] for r in refs} == {"a|shared"}
    assert all(
        set(r) == {
            "watch_id", "match_key", "downloaded", "manual_only",
            "enabled", "watch_name", "kind",
        }
        for r in refs
    )
    live = db.path_references("Other/B - U.mp3")
    assert len(live) == 1 and live[0]["enabled"] == 1 and live[0]["manual_only"] == 0
    assert db.path_references("P/A - Missing.mp3") == []
    db.close()


def test_path_references_normalizes_windows_and_case(tmp_path: Path):
    db = DB(tmp_path / "arr.db")
    watch_id = watch(db, "win", name="P")
    db.add_music_watch_track(
        watch_id, match_key="a|win", path=r"P\Sub\A - T.mp3",
        state=DownloadState.COMPLETED,
    )

    for candidate in (r"P\Sub\A - T.mp3", "P/Sub/A - T.mp3", "p/sub/a - t.mp3"):
        refs = db.path_references(candidate)
        assert [int(r["watch_id"]) for r in refs] == [watch_id], candidate
    assert db.path_references("P/Sub/Other - T.mp3") == []
    db.close()
