from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

from arr.core.models import DownloadState

UNTRACKED_SCHEMA = """
CREATE TABLE IF NOT EXISTS untracked_series (
    title_key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    tmdb_id INTEGER,
    created_at REAL NOT NULL
);
"""

LIBRARY_MATCHES_SCHEMA = """
CREATE TABLE IF NOT EXISTS library_matches (
    kind TEXT NOT NULL,
    entry_name TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT,
    year INTEGER,
    poster TEXT,
    updated_at REAL NOT NULL,
    PRIMARY KEY (kind, entry_name)
);
"""


def normalize_title(title: object) -> str:
    """Comparable form of a title: lower case, punctuation and spacing collapsed."""
    return re.sub(r"[^a-z0-9]+", " ", str(title or "").lower()).strip()


def _music_path_key(path: object) -> str:
    """Comparable form of a music-root-relative path.

    Stored paths come from ``Path.as_posix()`` but older rows can carry Windows
    separators, and Windows itself does not distinguish case.  Both sides of a
    lookup go through this so one file is recognised however it was recorded.
    """
    return str(path or "").replace("\\", "/").lower()


# The Queue view treats a track as *settled* once it has stopped moving: it
# was acquired, refused, or skipped, and is only worth showing as history.
# *In-flight* states are the ones a background job is still working, so they
# stay visible and are the ones a crash leaves stranded.  Plain strings, since
# that is what sqlite stores and what a state read comes back as.
MUSIC_SETTLED_STATES = ("completed", "imported", "failed", "skipped")
MUSIC_IN_FLIGHT_STATES = ("queued", "added", "downloading", "retry_pending")


SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    infohash TEXT PRIMARY KEY,
    media_type TEXT NOT NULL,
    tmdb_id INTEGER,
    title TEXT,
    season INTEGER,
    episode INTEGER,
    indexer TEXT,
    state TEXT NOT NULL,
    download_dir TEXT,
    content_path TEXT,
    destination_path TEXT,
    year INTEGER,
    imdb_id TEXT,
    episode_title TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS episodes (
    tmdb_id INTEGER NOT NULL,
    season INTEGER NOT NULL,
    episode INTEGER NOT NULL,
    state TEXT NOT NULL,
    infohash TEXT,
    path TEXT,
    PRIMARY KEY (tmdb_id, season, episode)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    infohash TEXT,
    state TEXT,
    detail TEXT,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS monitored_series (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER UNIQUE NOT NULL,
    imdb_id TEXT,
    title TEXT NOT NULL,
    status TEXT,
    quality TEXT,
    last_checked_at REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS subtitles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_path TEXT NOT NULL,
    language TEXT NOT NULL,
    source TEXT NOT NULL,
    state TEXT NOT NULL,
    subtitle_id INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS music_watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    link_key TEXT UNIQUE NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    ref TEXT NOT NULL,
    url TEXT NOT NULL,
    name TEXT NOT NULL,
    cover TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    manual_only INTEGER NOT NULL DEFAULT 0,
    interval_minutes INTEGER NOT NULL,
    last_checked_at REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS music_watch_tracks (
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
    deleted INTEGER NOT NULL DEFAULT 0,
    order_index INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    cover TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (watch_id, match_key)
);
"""

# A watched link is keyed by what it points at, not the exact string that was
# pasted: a tracking query or an `/embed/` form of the same playlist is the
# same watch, and Onyx refuses it the same way.
MUSIC_WATCHES_SCHEMA = """
CREATE TABLE IF NOT EXISTS music_watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    link_key TEXT UNIQUE NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    ref TEXT NOT NULL,
    url TEXT NOT NULL,
    name TEXT NOT NULL,
    cover TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    manual_only INTEGER NOT NULL DEFAULT 0,
    interval_minutes INTEGER NOT NULL,
    last_checked_at REAL,
    created_at REAL NOT NULL
);
"""

MUSIC_WATCH_TRACKS_SCHEMA = """
CREATE TABLE IF NOT EXISTS music_watch_tracks (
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
    deleted INTEGER NOT NULL DEFAULT 0,
    order_index INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    cover TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (watch_id, match_key)
);
"""



class DB:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=15000;")
        try:
            self._conn.execute("PRAGMA journal_mode=WAL;")
        except sqlite3.OperationalError:
            pass
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        has_downloads = False
        try:
            row = self._conn.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='downloads'"
            ).fetchone()
            has_downloads = bool(row and row[0] > 0)
        except sqlite3.OperationalError:
            pass

        if not has_downloads:
            try:
                self._conn.executescript(SCHEMA)
            except sqlite3.OperationalError:
                pass
        self._migrate()

    def _migrate(self) -> None:
        try:
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(downloads)")}
            for col, typ in (("year", "INTEGER"), ("imdb_id", "TEXT"), ("episode_title", "TEXT")):
                if col not in cols:
                    self._conn.execute(f"ALTER TABLE downloads ADD COLUMN {col} {typ}")
            self._conn.execute(UNTRACKED_SCHEMA)
            self._conn.execute(LIBRARY_MATCHES_SCHEMA)
            # An existing database predates the music section: the tables come
            # up here, not in SCHEMA, which only runs on a first-ever database.
            self._conn.execute(MUSIC_WATCHES_SCHEMA)
            self._conn.execute(MUSIC_WATCH_TRACKS_SCHEMA)
            # A one-shot manual collection is the same row as a watch, with a
            # flag that keeps it out of scheduling and pruning.  Adding it is
            # additive: every pre-existing row stays a real watch (default 0),
            # and no file on disk is touched by the migration.
            watch_cols = {
                r["name"] for r in self._conn.execute("PRAGMA table_info(music_watches)")
            }
            if "manual_only" not in watch_cols:
                self._conn.execute(
                    "ALTER TABLE music_watches ADD COLUMN "
                    "manual_only INTEGER NOT NULL DEFAULT 0"
                )
            # The per-track artwork column postdates the first music watches:
            # existing rows read as an empty cover and fall back to the
            # watch's playlist cover, which is exactly the pre-column behavior.
            track_cols = {
                r["name"] for r in self._conn.execute("PRAGMA table_info(music_watch_tracks)")
            }
            if "cover" not in track_cols:
                self._conn.execute("ALTER TABLE music_watch_tracks ADD COLUMN cover TEXT")
            # A tombstone marks a membership row as deleted without erasing it:
            # existing rows stay live (default 0), so no collection loses its
            # tracks and no file on disk is touched by the migration.
            if "deleted" not in track_cols:
                self._conn.execute(
                    "ALTER TABLE music_watch_tracks ADD COLUMN "
                    "deleted INTEGER NOT NULL DEFAULT 0"
                )
            # A settled track can be dismissed from the Queue view without
            # deleting anything: the flag is additive (default 0), so every
            # existing row stays visible and no file on disk is touched.  This
            # ALTER is the migration for every database, new or old, because
            # ``_migrate()`` runs on open no matter how the table was made.
            if "queue_hidden" not in track_cols:
                self._conn.execute(
                    "ALTER TABLE music_watch_tracks ADD COLUMN "
                    "queue_hidden INTEGER NOT NULL DEFAULT 0"
                )
            self._conn.commit()
        except sqlite3.OperationalError:
            pass

    def close(self) -> None:
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # downloads
    def add_download(self, infohash: str, **fields) -> bool:
        now = time.time()
        try:
            self._conn.execute(
                "INSERT INTO downloads (infohash, state, created_at, updated_at, media_type, "
                "tmdb_id, title, season, episode, indexer, download_dir, year, imdb_id, "
                "episode_title) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    infohash,
                    fields.get("state", DownloadState.QUEUED.value),
                    now,
                    now,
                    fields.get("media_type"),
                    fields.get("tmdb_id"),
                    fields.get("title"),
                    fields.get("season"),
                    fields.get("episode"),
                    fields.get("indexer"),
                    fields.get("download_dir"),
                    fields.get("year"),
                    fields.get("imdb_id"),
                    fields.get("episode_title"),
                ),
            )
            self._conn.commit()
            self._event(infohash, str(fields.get("state", DownloadState.QUEUED.value)), "added")
            return True
        except sqlite3.IntegrityError:
            return False

    def get_download(self, infohash: str) -> dict | None:
        h = infohash.strip()
        row = self._conn.execute(
            "SELECT * FROM downloads WHERE LOWER(infohash)=LOWER(?)", (h,)
        ).fetchone()
        if not row and len(h) >= 4:
            row = self._conn.execute(
                "SELECT * FROM downloads WHERE LOWER(infohash) LIKE LOWER(?) || '%' LIMIT 1",
                (h,),
            ).fetchone()
        return dict(row) if row else None

    def set_download_state(self, infohash: str, state: DownloadState | str, **fields) -> None:
        s = state.value if isinstance(state, DownloadState) else str(state)
        sets = ["state=?", "updated_at=?"]
        vals: list = [s, time.time()]
        for k, v in fields.items():
            sets.append(f"{k}=?")
            vals.append(v)
        vals.append(infohash)
        self._conn.execute(f"UPDATE downloads SET {', '.join(sets)} WHERE infohash=?", vals)
        self._conn.commit()
        self._event(infohash, s, "state change")

    def list_downloads(self) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM downloads ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def delete_download(self, infohash: str) -> None:
        self._conn.execute("DELETE FROM downloads WHERE infohash=?", (infohash,))
        self._conn.commit()

    def _event(self, infohash, state, detail) -> None:
        self._conn.execute(
            "INSERT INTO events (infohash, state, detail, ts) VALUES (?,?,?,?)",
            (infohash, state, detail, time.time()),
        )
        self._conn.commit()

    # episodes
    def episode_state(self, tmdb_id: int, season: int, episode: int) -> str | None:
        row = self._conn.execute(
            "SELECT state FROM episodes WHERE tmdb_id=? AND season=? AND episode=?",
            (tmdb_id, season, episode),
        ).fetchone()
        return row["state"] if row else None

    def set_episode_state(
        self,
        tmdb_id: int,
        season: int,
        episode: int,
        state: str,
        infohash: str | None = None,
        path: str | None = None,
    ) -> None:
        self._conn.execute(
            "INSERT INTO episodes (tmdb_id, season, episode, state, infohash, path) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(tmdb_id, season, episode) DO UPDATE SET state=excluded.state, "
            "infohash=excluded.infohash, path=excluded.path",
            (tmdb_id, season, episode, state, infohash, path),
        )
        self._conn.commit()

    def set_episodes_state_batch(
        self,
        rows: list[tuple[int, int, int, str, str | None, str | None]],
    ) -> None:
        """Upsert many episode states in a single SQLite transaction."""
        if not rows:
            return
        self._conn.executemany(
            "INSERT INTO episodes (tmdb_id, season, episode, state, infohash, path) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(tmdb_id, season, episode) DO UPDATE SET state=excluded.state, "
            "infohash=excluded.infohash, path=excluded.path",
            rows,
        )
        self._conn.commit()

    def episodes_for_series(self, tmdb_id: int) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM episodes WHERE tmdb_id=? ORDER BY season, episode", (tmdb_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_episode(self, tmdb_id: int, season: int, episode: int) -> None:
        self._conn.execute(
            "DELETE FROM episodes WHERE tmdb_id=? AND season=? AND episode=?",
            (tmdb_id, season, episode),
        )
        self._conn.commit()

    def delete_episodes_batch(self, keys: list[tuple[int, int, int]]) -> None:
        """Delete many episode rows in a single SQLite transaction."""
        if not keys:
            return
        self._conn.executemany(
            "DELETE FROM episodes WHERE tmdb_id=? AND season=? AND episode=?",
            keys,
        )
        self._conn.commit()

    def episodes_for_download(self, infohash: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM episodes WHERE LOWER(infohash)=LOWER(?) ORDER BY season, episode",
            (infohash,),
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_episodes_for_download(self, infohash: str) -> int:
        cur = self._conn.execute(
            "DELETE FROM episodes WHERE LOWER(infohash)=LOWER(?)", (infohash,)
        )
        self._conn.commit()
        return int(cur.rowcount or 0)

    # monitored_series
    def add_monitored(
        self,
        tmdb_id: int,
        title: str,
        imdb_id: str | None,
        status: str,
        quality: str | None,
    ) -> int:
        self._conn.execute(
            "INSERT OR IGNORE INTO monitored_series "
            "(tmdb_id, imdb_id, title, status, quality, created_at) VALUES (?,?,?,?,?,?)",
            (tmdb_id, imdb_id, title, status, quality, time.time()),
        )
        self._conn.execute(
            "DELETE FROM untracked_series WHERE title_key=?", (normalize_title(title),)
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT id FROM monitored_series WHERE tmdb_id=?", (tmdb_id,)
        ).fetchone()
        return int(row["id"])

    def list_monitored(self) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM monitored_series ORDER BY title").fetchall()
        return [dict(r) for r in rows]

    def remove_monitored(self, series_id: int) -> None:
        self._conn.execute("DELETE FROM monitored_series WHERE id=?", (series_id,))
        self._conn.commit()

    def untrack_series(self, series_id: int) -> bool:
        """Stop tracking a show and remember that choice, so a disk scan won't re-track it."""
        row = self._conn.execute(
            "SELECT * FROM monitored_series WHERE id=?", (series_id,)
        ).fetchone()
        if row is None:
            return False
        self._conn.execute(
            "INSERT OR REPLACE INTO untracked_series (title_key, title, tmdb_id, created_at) "
            "VALUES (?,?,?,?)",
            (normalize_title(row["title"]), row["title"], row["tmdb_id"], time.time()),
        )
        self._conn.execute("DELETE FROM monitored_series WHERE id=?", (series_id,))
        self._conn.commit()
        return True

    def is_untracked(self, title: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM untracked_series WHERE title_key=?", (normalize_title(title),)
        ).fetchone()
        return row is not None

    def set_last_checked(self, series_id: int, ts: float) -> None:
        self._conn.execute(
            "UPDATE monitored_series SET last_checked_at=? WHERE id=?", (ts, series_id)
        )
        self._conn.commit()

    # subtitles
    def add_subtitle(
        self,
        media_path: str,
        language: str,
        source: str,
        state: str,
        subtitle_id: int | None = None,
    ) -> None:
        self._conn.execute(
            "INSERT INTO subtitles (media_path, language, source, state, subtitle_id, "
            "created_at) VALUES (?,?,?,?,?,?)",
            (media_path, language, source, state, subtitle_id, time.time()),
        )
        self._conn.commit()

    def list_subtitles(self, media_path: str | None = None) -> list[dict]:
        if media_path:
            rows = self._conn.execute(
                "SELECT * FROM subtitles WHERE media_path=?", (media_path,)
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM subtitles ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    # library_matches
    def upsert_library_match(
        self,
        kind: str,
        entry_name: str,
        external_id: str,
        title: str | None = None,
        year: int | None = None,
        poster: str | None = None,
    ) -> None:
        self._conn.execute(
            "INSERT INTO library_matches "
            "(kind, entry_name, external_id, title, year, poster, updated_at) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(kind, entry_name) DO UPDATE SET external_id=excluded.external_id, "
            "title=excluded.title, year=excluded.year, poster=excluded.poster, "
            "updated_at=excluded.updated_at",
            (kind, entry_name, str(external_id), title, year, poster, time.time()),
        )
        self._conn.commit()

    def get_library_match(self, kind: str, entry_name: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM library_matches WHERE kind=? AND entry_name=?",
            (kind, entry_name),
        ).fetchone()
        return dict(row) if row else None

    def list_library_matches(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM library_matches ORDER BY updated_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_library_match(self, kind: str, entry_name: str) -> None:
        self._conn.execute(
            "DELETE FROM library_matches WHERE kind=? AND entry_name=?",
            (kind, entry_name),
        )
        self._conn.commit()

    # music watches
    #
    # A watch's rows are the whole answer to "is this already downloaded": the
    # sweep never scans the music folder, because a file the user moved by hand
    # is still accounted for.  `path` is only ever set by Onyx, which is what
    # makes it the permission to retire a file later.
    @staticmethod
    def link_key(source: str, kind: str, ref: str) -> str:
        """The key a pasted link resolves to, so variants cannot double-watch.

        Keyed on what the link points at, not the exact string: a tracking query
        or an `/embed/` form of the same playlist is the same watch.
        """
        return f"{source}:{kind}:{ref}"

    def find_music_watch(self, link_key: str) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM music_watches WHERE link_key=?", (link_key,)
        ).fetchone()
        return dict(row) if row else None

    def add_music_watch(
        self,
        *,
        link_key: str,
        source: str,
        kind: str,
        ref: str,
        url: str,
        name: str,
        cover: str = "",
        interval_minutes: int = 60,
        manual_only: bool = False,
    ) -> tuple[int, bool]:
        """Create a collection, reporting whether this call created it.

        The caller needs both answers — a duplicate is surfaced, not created —
        and `INSERT OR IGNORE` alone cannot say which happened.  A manual-only
        collection is never scheduled or pruned: it is stored with the same
        membership as a watch but starts disabled and unchecked, so the only
        way it starts monitoring is an explicit promotion.
        """
        created = self._conn.execute(
            "INSERT OR IGNORE INTO music_watches "
            "(link_key, source, kind, ref, url, name, cover, enabled, manual_only, "
            "interval_minutes, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                link_key,
                source,
                kind,
                ref,
                url,
                name,
                cover,
                0 if manual_only else 1,
                1 if manual_only else 0,
                interval_minutes,
                time.time(),
            ),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT id FROM music_watches WHERE link_key=?", (link_key,)
        ).fetchone()
        return int(row["id"]), created.rowcount > 0

    def music_watch(self, watch_id: int) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM music_watches WHERE id=?", (watch_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_music_watches(self, include_manual: bool = False) -> list[dict]:
        """Monitored collections, newest first.

        Manual one-shot collections are not watches: they have no interval,
        are never scheduled, and do not appear in the watch list or the
        queue/status views that use this query.  ``include_manual`` is the
        explicit opt-in for the paths that do need them (repair, ownership
        checks).

        Newest first: a watch is added because its tracks are wanted now, so
        the one just created is the one a person looks for first.  Sorting it
        to the bottom of the list made a paste land somewhere to scroll for.
        """
        sql = "SELECT * FROM music_watches"
        if not include_manual:
            sql += " WHERE manual_only=0"
        sql += " ORDER BY created_at DESC, id DESC"
        rows = self._conn.execute(sql).fetchall()
        return [dict(r) for r in rows]

    def promote_music_watch(self, watch_id: int, interval_minutes: int) -> None:
        """Turn a manual collection into a monitored one without losing tracks.

        Only the collection's own row changes: membership lives in
        ``music_watch_tracks`` and is deliberately untouched.  Clearing the
        check timestamp makes the first sweep a full backfill.
        """
        self._conn.execute(
            "UPDATE music_watches SET manual_only=0, enabled=1, interval_minutes=?, "
            "last_checked_at=NULL WHERE id=?",
            (int(interval_minutes), watch_id),
        )
        self._conn.commit()

    def set_music_watch_enabled(self, watch_id: int, enabled: bool) -> None:
        """Switch a watch without touching its interval.

        Re-enabling keeps the interval the user chose; the next check does the
        re-sync, so nothing else changes here.
        """
        self._conn.execute(
            "UPDATE music_watches SET enabled=? WHERE id=?", (1 if enabled else 0, watch_id)
        )
        self._conn.commit()

    def set_music_watch_last_checked(self, watch_id: int, ts: float) -> None:
        self._conn.execute(
            "UPDATE music_watches SET last_checked_at=? WHERE id=?", (ts, watch_id)
        )
        self._conn.commit()

    def set_music_watch_meta(self, watch_id: int, name: str, cover: str) -> None:
        """A re-read can learn a better title or cover than the paste implied."""
        self._conn.execute(
            "UPDATE music_watches SET name=COALESCE(NULLIF(?, ''), name), "
            "cover=COALESCE(NULLIF(?, ''), cover) WHERE id=?",
            (name, cover, watch_id),
        )
        self._conn.commit()

    def remove_music_watch(self, watch_id: int) -> None:
        self._conn.execute(
            "DELETE FROM music_watch_tracks WHERE watch_id=?", (watch_id,)
        )
        self._conn.execute("DELETE FROM music_watches WHERE id=?", (watch_id,))
        self._conn.commit()

    def music_watch_tracks(self, watch_id: int) -> list[dict]:
        """The watch's own account of its playlist, in the playlist's order.

        Tombstones are hidden from this list-style view: a deleted song must
        not show up in a playlist or be picked up by a sweep that walks the
        membership rows.  ``find_music_watch_track`` still sees them.
        """
        rows = self._conn.execute(
            "SELECT * FROM music_watch_tracks WHERE watch_id=? AND deleted=0 "
            "ORDER BY order_index, created_at",
            (watch_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_done_music_watch_tracks(self, done_states: tuple[str, ...]) -> list[dict]:
        """All non-deleted filed music tracks joined with their collection metadata."""
        if not done_states:
            return []
        placeholders = ",".join("?" for _ in done_states)
        rows = self._conn.execute(
            "SELECT t.*, w.name AS watch_name, w.source AS watch_source, "
            "w.cover AS watch_cover "
            "FROM music_watch_tracks t "
            "JOIN music_watches w ON w.id = t.watch_id "
            f"WHERE t.deleted = 0 AND t.path IS NOT NULL AND t.path != '' "
            f"AND t.state IN ({placeholders}) "
            "ORDER BY w.created_at DESC, w.id DESC, t.order_index, t.created_at",
            done_states,
        ).fetchall()
        return [dict(r) for r in rows]

    def add_music_watch_track(
        self,
        watch_id: int,
        *,
        match_key: str,
        source_id: str = "",
        artist: str = "",
        album: str = "",
        title: str = "",
        track_number: int | None = None,
        duration_ms: int = 0,
        state: str = DownloadState.QUEUED,
        path: str | None = None,
        order_index: int = 0,
        reason: str = "",
        downloaded: bool = True,
        cover: str = "",
        deleted: bool = False,
    ) -> None:
        """Record one track of one watch.

        ``downloaded`` is the permission to retire the file later: a track the
        person already owned is accounted for by the watch without Onyx ever
        being allowed to move it.  ``cover`` is the track's own artwork — the
        album cover the source supplied — so the library can render it
        instead of the watch's playlist cover.  ``deleted`` starts a row as a
        tombstone, so a re-added row that is already unwanted stays invisible.
        """
        previous = self._conn.execute(
            "SELECT deleted FROM music_watch_tracks WHERE watch_id=? AND match_key=?",
            (watch_id, match_key),
        ).fetchone()
        # A tombstone outlives a re-add: if a source list still names a song the
        # person deleted, replacing its row must not bring it back to life.
        is_deleted = bool(deleted) or bool(previous and previous["deleted"])
        self._conn.execute(
            "INSERT OR REPLACE INTO music_watch_tracks "
            "(watch_id, match_key, source_id, artist, album, title, track_number, "
            "duration_ms, state, path, downloaded, deleted, order_index, reason, "
            "cover, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                watch_id,
                match_key,
                source_id,
                artist,
                album,
                title,
                track_number,
                duration_ms,
                str(state),
                path,
                1 if downloaded else 0,
                1 if is_deleted else 0,
                order_index,
                reason,
                cover,
                time.time(),
                time.time(),
            ),
        )
        self._conn.commit()

    def update_music_watch_track(
        self, watch_id: int, match_key: str, **fields
    ) -> None:
        """Record what a sweep learned about one track.

        `source_id` is updatable on purpose: a re-issue gives the same recording
        a new catalogue id, and matching on the (artist, title, duration) triple
        is what keeps it from being downloaded twice.
        """
        if not fields:
            return
        columns = ", ".join(f"{key}=?" for key in fields)
        self._conn.execute(
            f"UPDATE music_watch_tracks SET {columns}, updated_at=? "
            "WHERE watch_id=? AND match_key=?",
            (*fields.values(), time.time(), watch_id, match_key),
        )
        self._conn.commit()

    def music_watch_track(
        self, watch_id: int, match_key: str
    ) -> dict | None:
        row = self._conn.execute(
            "SELECT * FROM music_watch_tracks WHERE watch_id=? AND match_key=?",
            (watch_id, match_key),
        ).fetchone()
        return dict(row) if row else None

    def find_music_watch_track(
        self, watch_id: int, *, source_id: str = "", match_key: str = ""
    ) -> dict | None:
        """Find a watch's row for a track: by catalogue id, else by identity.

        Source id wins when it matches because that is the cheapest truth.  The
        triple is the fallback that catches a re-release wearing a new id.
        Tombstones are deliberately visible here: a sweep must be able to see a
        deleted row and skip it instead of fetching the song all over again.
        """
        if source_id:
            row = self._conn.execute(
                "SELECT * FROM music_watch_tracks WHERE watch_id=? AND source_id=?",
                (watch_id, source_id),
            ).fetchone()
            if row:
                return dict(row)
        if match_key:
            row = self._conn.execute(
                "SELECT * FROM music_watch_tracks WHERE watch_id=? AND match_key=?",
                (watch_id, match_key),
            ).fetchone()
            return dict(row) if row else None
        return None

    def delete_music_watch_track(self, watch_id: int, match_key: str) -> None:
        self._conn.execute(
            "DELETE FROM music_watch_tracks WHERE watch_id=? AND match_key=?",
            (watch_id, match_key),
        )
        self._conn.commit()

    def mark_music_watch_track_deleted(self, watch_id: int, match_key: str) -> None:
        """Tombstone one membership row without deleting it.

        The row stays so a later sweep can see it and skip the source track;
        it stops counting as a listing, so it no longer protects a file and
        no longer appears in the collection's track list.  No file is touched.
        """
        self._conn.execute(
            "UPDATE music_watch_tracks SET deleted=1, updated_at=? "
            "WHERE watch_id=? AND match_key=?",
            (time.time(), watch_id, match_key),
        )
        self._conn.commit()

    def path_references(self, path: str) -> list[dict]:
        """Every live collection that lists one music-root-relative path.

        This is the ownership check for deletion: a file stays when any other
        collection still names it, whether that collection is a manual one-shot
        or a disabled watch, and even when the person already owned the file
        (``downloaded=0``).  Tombstoned rows no longer count.  Paths are
        normalized on both sides because older rows can contain Windows
        separators and Windows filenames are case-insensitive.
        """
        key = _music_path_key(path)
        if not key:
            return []
        rows = self._conn.execute(
            "SELECT t.watch_id, t.match_key, t.downloaded, t.path, w.manual_only, "
            "w.enabled, w.name AS watch_name, w.kind "
            "FROM music_watch_tracks t JOIN music_watches w ON w.id = t.watch_id "
            "WHERE t.path IS NOT NULL AND t.deleted=0 ORDER BY t.watch_id, t.match_key"
        ).fetchall()
        return [
            {
                "watch_id": row["watch_id"],
                "match_key": row["match_key"],
                "downloaded": row["downloaded"],
                "manual_only": row["manual_only"],
                "enabled": row["enabled"],
                "watch_name": row["watch_name"],
                "kind": row["kind"],
            }
            for row in rows
            if row["path"] and _music_path_key(row["path"]) == key
        ]

    def watches_listing(self, match_key: str) -> list[dict]:
        """Every collection that still lists one track, with its monitoring state.

        Three questions get answered here: a prune may only retire the file
        when no *enabled* watch and no *manual-only* collection still wants
        the track, a collection that finds the track already filed elsewhere
        reuses that path instead of fetching it again, and a manual export
        keeps its shared file even though its own switch is off.  Both kinds
        of collection must therefore be visible here; callers distinguish
        them with ``enabled`` and ``manual_only``.  A tombstoned membership is
        not a listing any more, so deleted rows are excluded.
        """
        rows = self._conn.execute(
            "SELECT t.watch_id, w.enabled, w.manual_only, t.path, t.state "
            "FROM music_watch_tracks t JOIN music_watches w ON w.id = t.watch_id "
            "WHERE t.match_key=? AND t.deleted=0 ORDER BY t.watch_id",
            (match_key,),
        ).fetchall()
        return [dict(r) for r in rows]

    def music_tracks_in_state(
        self, state: str, include_manual: bool = False
    ) -> list[dict]:
        """Tracks in one state across every watch, for retry and status views.

        Manual collections own tracks too, but they are not monitored: the
        queue/status views must not report their rows as watch work.  Pass
        ``include_manual`` when the caller deliberately wants them (repair).
        """
        sql = (
            "SELECT t.*, w.name AS playlist, w.enabled AS playlist_enabled, "
            "w.manual_only AS playlist_manual_only "
            "FROM music_watch_tracks t JOIN music_watches w ON w.id = t.watch_id "
            "WHERE t.state=?"
        )
        if not include_manual:
            sql += " AND w.manual_only=0"
        sql += " ORDER BY t.watch_id, t.order_index"
        rows = self._conn.execute(sql, (str(state),)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # queue view state: dismiss, recover, retry
    #
    # These three helpers are the Queue-view lifecycle that is not a download:
    # hiding settled rows, recovering rows a crash stranded, and returning
    # failed rows to the queue.  None of them touches a file, an ``.m3u``, or a
    # membership: they only move the recorded state.

    def hide_settled_music_queue_tracks(
        self, watch_id: int | None = None, match_key: str = ""
    ) -> int:
        """Mark settled tracks dismissed from the Queue view.

        "Clear done" is a view operation, never a library one: the row keeps
        its membership, path and tombstone state, and only ``queue_hidden``
        flips so the Queue view stops showing it.  Library files, ``.m3u``
        exports and watch memberships are untouched.  Scoped to one collection
        by ``watch_id``, to one track by ``match_key``, or to every settled row
        when neither is given.  In-flight rows are never hidden here, so a
        track still downloading stays visible however this is called.
        """
        placeholders = ", ".join("?" for _ in MUSIC_SETTLED_STATES)
        clauses = ["deleted = 0", f"state IN ({placeholders})"]
        params: list = list(MUSIC_SETTLED_STATES)
        if watch_id is not None:
            clauses.append("watch_id = ?")
            params.append(int(watch_id))
        if match_key:
            clauses.append("match_key = ?")
            params.append(match_key)
        cur = self._conn.execute(
            "UPDATE music_watch_tracks SET queue_hidden = 1, updated_at = ? "
            f"WHERE {' AND '.join(clauses)}",
            [time.time(), *params],
        )
        self._conn.commit()
        return int(cur.rowcount or 0)

    def reset_stale_in_flight_music_tracks(
        self, reason: str = "Interrupted by server restart"
    ) -> int:
        """Fail tracks a previous process left stranded mid-fetch.

        A row in an in-flight state whose fetch died with the process can never
        progress on its own, so on startup it is marked failed with a reason and
        becomes cleanly retryable instead of hanging in "Fetching" forever.
        Nothing on disk is touched: this only corrects the recorded state.
        """
        placeholders = ", ".join("?" for _ in MUSIC_IN_FLIGHT_STATES)
        cur = self._conn.execute(
            "UPDATE music_watch_tracks SET state = ?, reason = ?, updated_at = ? "
            f"WHERE deleted = 0 AND state IN ({placeholders})",
            [DownloadState.FAILED.value, reason, time.time(), *MUSIC_IN_FLIGHT_STATES],
        )
        self._conn.commit()
        return int(cur.rowcount or 0)

    def requeue_failed_music_tracks(
        self, watch_id: int | None = None, match_key: str = ""
    ) -> int:
        """Return failed track(s) to the queue so a retry job can pick them up.

        The row's reason is cleared, its state goes back to queued and
        ``queue_hidden`` is reset, so it reappears in the Queue view.  With a
        ``match_key`` the named track is requeued whatever its current state (a
        retry is only ever offered on a failed row); with only a ``watch_id``
        every failed track in that collection is requeued; with neither, every
        failed track everywhere.  No file is fetched or moved here.
        """
        clauses = ["deleted = 0"]
        params: list = []
        if watch_id is not None:
            clauses.append("watch_id = ?")
            params.append(int(watch_id))
        if match_key:
            clauses.append("match_key = ?")
            params.append(match_key)
        else:
            # A bulk requeue only touches rows that actually failed.
            clauses.append("state = ?")
            params.append(DownloadState.FAILED.value)
        cur = self._conn.execute(
            "UPDATE music_watch_tracks SET state = ?, reason = '', queue_hidden = 0, "
            f"updated_at = ? WHERE {' AND '.join(clauses)}",
            [DownloadState.QUEUED.value, time.time(), *params],
        )
        self._conn.commit()
        return int(cur.rowcount or 0)
