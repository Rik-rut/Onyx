"""Safe, recoverable music deletion.

The rules under test: a shared file stays, a file Onyx did not download stays,
an adopted membership is forgotten without touching the bytes, a deletion from
a monitored playlist is durable across sweeps, and nothing is ever deleted
outright — removals land in ``.trash/music`` with their lyrics.  Every fixture
is local: a temporary database and audio placeholders, no binaries or network.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from arr.config.settings import DEFAULTS, Config
from arr.core.models import DownloadState, MusicPlaylist, MusicSource, MusicTrack
from arr.db import DB
from arr.music.deletion import DeletionService
from arr.music.export import read_playlist, write_playlist
from arr.music.watches import WatchService, match_key
from arr.pipeline import _db
from arr.web.app import create_app


def cfg(tmp_path: Path, **over) -> Config:
    values = dict(
        DEFAULTS,
        library_root=str(tmp_path / "downloads"),
        download_root=str(tmp_path / "downloads"),
        music_write_m3u=True,
        music_trash_days=30,
    )
    values.update(over)
    return Config(values=values)


def music_root(config: Config) -> Path:
    return Path(str(config.get("library_root"))) / "music"


def trash_root(config: Config) -> Path:
    return Path(str(config.get("download_root"))) / ".trash" / "music"


def collection(
    db: DB, name: str, *, ref: str | None = None, manual: bool = False, enabled: bool = True
) -> int:
    key = ref or name
    watch_id, created = db.add_music_watch(
        link_key=f"deezer:playlist:{key}",
        source="deezer",
        kind="playlist",
        ref=key,
        url=f"https://www.deezer.com/playlist/{key}",
        name=name,
        manual_only=manual,
    )
    assert created
    if not enabled and not manual:
        db.set_music_watch_enabled(watch_id, False)
    return watch_id


def file_and_membership(
    config: Config,
    db: DB,
    watch_id: int,
    relative: str,
    *,
    key: str,
    title: str = "Song",
    artist: str = "Artist",
    downloaded: bool = True,
    lyrics: bool = True,
    order_index: int = 1,
) -> Path:
    """A filed audio placeholder (and its lyric sidecar) owned by a collection."""
    payload = music_root(config) / Path(relative.replace("\\", "/"))
    payload.parent.mkdir(parents=True, exist_ok=True)
    payload.write_bytes(b"audio")
    if lyrics:
        payload.with_suffix(".lrc").write_text("[00:00.00]hello\n", encoding="utf-8")
    db.add_music_watch_track(
        watch_id,
        match_key=key,
        source_id=f"ID-{key}",
        artist=artist,
        album="",
        title=title,
        track_number=order_index,
        duration_ms=180_000,
        state=DownloadState.COMPLETED,
        path=relative,
        order_index=order_index,
        downloaded=downloaded,
    )
    return payload


def loose_file(config: Config, relative: str, *, lyrics: bool = True) -> Path:
    payload = music_root(config) / Path(relative.replace("\\", "/"))
    payload.parent.mkdir(parents=True, exist_ok=True)
    payload.write_bytes(b"audio")
    if lyrics:
        payload.with_suffix(".lrc").write_text("[00:00.00]hello\n", encoding="utf-8")
    return payload


def export(config: Config, db: DB, watch_id: int) -> Path | None:
    watch = db.music_watch(watch_id)
    assert watch is not None
    return write_playlist(
        music_root(config),
        str(watch["name"]),
        db.music_watch_tracks(watch_id),
        str(watch["kind"]),
    )


class OneTrackSource:
    """A source that keeps naming one song, to prove a tombstone outlives it."""

    def __init__(self, track: MusicTrack, name: str) -> None:
        self.track = track
        self.name = name

    async def read(self, source, kind, ref, covers: bool = True) -> MusicPlaylist:
        return MusicPlaylist(
            source=MusicSource.DEEZER,
            playlist_id=ref,
            name=self.name,
            cover="",
            kind=kind,
            tracks=[self.track],
            complete=True,
        )


class NeverFetcher:
    """A fetcher that records any attempt to re-download a deleted song."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    async def fetch_batch(self, tracks, **kwargs):
        self.seen.extend(str(track.title) for track in tracks)
        return []


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    app = create_app(cfg(tmp_path), auth_path=tmp_path / "auth.toml")
    test_client = TestClient(app)
    test_client.post("/api/auth/login", json={"username": "admin", "password": "1234"})
    return test_client


# ---------------------------------------------------------------------------
# the deletion service


def test_delete_song_keeps_a_shared_file(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    owner = collection(db, "Road Trip", ref="A")
    other = collection(db, "Chill Mix", ref="B")
    relative = "Shared/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    file_and_membership(config, db, owner, relative, key=key)
    file_and_membership(config, db, other, relative, key=key, title="Song")
    owner_m3u = export(config, db, owner)
    other_m3u = export(config, db, other)

    result = DeletionService(config, db).delete_song(
        relative, watch_id=owner, match_key=key, confirm=True
    )

    assert result["deleted"] is True
    assert result["trashed"] == []
    assert result["kept_shared"] == [relative]
    payload = music_root(config) / relative
    assert payload.is_file() and payload.with_suffix(".lrc").is_file()
    assert not trash_root(config).exists(), "a shared file is never moved to trash"
    assert db.music_watch_tracks(owner) == []
    assert len(db.music_watch_tracks(other)) == 1
    tombstone = db.find_music_watch_track(owner, match_key=key)
    assert tombstone is not None and tombstone["deleted"] == 1
    assert [int(r["watch_id"]) for r in db.path_references(relative)] == [other]
    assert not any("Artist - Song" in e.path for e in read_playlist(owner_m3u))
    assert any("Artist - Song" in e.path for e in read_playlist(other_m3u))
    db.close()


def test_path_only_deletion_refuses_when_a_collection_lists_the_file(tmp_path: Path):
    """A path alone must never turn every protector into the deletion target."""
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    owner = collection(db, "Road Trip", ref="A")
    other = collection(db, "Chill Mix", ref="B")
    relative = "Shared/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    payload = file_and_membership(config, db, owner, relative, key=key)
    file_and_membership(config, db, other, relative, key=key, title="Song")

    result = DeletionService(config, db).delete_song(relative, confirm=True)

    assert result["deleted"] is False
    assert result["trashed"] == [] and result["kept_shared"] == []
    assert "watch_id" in result["reason"]
    assert payload.is_file() and not trash_root(config).exists()
    assert len(db.path_references(relative)) == 2
    for watch_id in (owner, other):
        row = db.find_music_watch_track(watch_id, match_key=key)
        assert row is not None and row["deleted"] == 0
    db.close()


def test_path_only_with_a_match_key_also_refuses(tmp_path: Path):
    """A match key is not collection-scoped, so it cannot name an owner either."""
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    relative = "Shared/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    for ref in ("A", "B"):
        file_and_membership(config, db, collection(db, ref, ref=ref), relative, key=key)

    result = DeletionService(config, db).delete_song(relative, match_key=key, confirm=True)

    assert result["deleted"] is False and result["trashed"] == []
    assert len(db.path_references(relative)) == 2
    assert (music_root(config) / relative).is_file()
    db.close()


def test_manual_collection_protects_a_shared_file(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    owner = collection(db, "Road Trip", ref="A")
    protector = collection(db, "Saved For Later", ref="B", manual=True)
    relative = "Shared/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    payload = file_and_membership(config, db, owner, relative, key=key)
    file_and_membership(config, db, protector, relative, key=key, title="Song")
    protector_m3u = export(config, db, protector)

    result = DeletionService(config, db).delete_song(
        relative, watch_id=owner, match_key=key, confirm=True
    )

    assert result["deleted"] is True and result["kept_shared"] == [relative]
    assert result["trashed"] == [] and payload.is_file()
    assert int(db.music_watch(protector)["manual_only"]) == 1
    assert len(db.music_watch_tracks(protector)) == 1
    assert [int(r["watch_id"]) for r in db.path_references(relative)] == [protector]
    assert any("Artist - Song" in e.path for e in read_playlist(protector_m3u))
    db.close()


def test_disabled_watch_protects_a_shared_file(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    owner = collection(db, "Road Trip", ref="A")
    protector = collection(db, "Frozen", ref="B", enabled=False)
    relative = "Shared/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    payload = file_and_membership(config, db, owner, relative, key=key)
    file_and_membership(config, db, protector, relative, key=key, title="Song")
    protector_m3u = export(config, db, protector)

    result = DeletionService(config, db).delete_song(
        relative, watch_id=owner, match_key=key, confirm=True
    )

    assert result["deleted"] is True and result["kept_shared"] == [relative]
    assert result["trashed"] == [] and payload.is_file()
    watch = db.music_watch(protector)
    assert int(watch["enabled"]) == 0 and int(watch["manual_only"]) == 0
    assert len(db.music_watch_tracks(protector)) == 1
    assert [int(r["watch_id"]) for r in db.path_references(relative)] == [protector]
    assert any("Artist - Song" in e.path for e in read_playlist(protector_m3u))
    db.close()


def test_deleting_from_a_disabled_watch_rewrites_its_playlist(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    watch_id = collection(db, "Road Trip", ref="A", enabled=False)
    relative = "Road Trip/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    file_and_membership(config, db, watch_id, relative, key=key)
    playlist = export(config, db, watch_id)
    assert playlist is not None and any(
        "Artist - Song" in e.path for e in read_playlist(playlist)
    )

    result = DeletionService(config, db).delete_song(
        relative, watch_id=watch_id, match_key=key, confirm=True
    )

    assert result["deleted"] is True and result["trashed"] == [relative]
    assert not any("Artist - Song" in e.path for e in read_playlist(playlist))
    db.close()


def test_deleted_song_stays_deleted_after_sweep(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    watch_id = collection(db, "Road Trip")
    relative = "Road Trip/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    payload = file_and_membership(config, db, watch_id, relative, key=key)

    result = DeletionService(config, db).delete_song(
        relative, watch_id=watch_id, match_key=key, confirm=True
    )
    assert result["deleted"] is True
    assert not payload.exists() and (trash_root(config) / relative).is_file()

    track = MusicTrack(
        source=MusicSource.DEEZER,
        source_id="ID-" + key,
        artist="Artist",
        album="",
        title="Song",
        track_number=1,
        duration_ms=180_000,
        order=1,
    )
    fetcher = NeverFetcher()
    watcher = WatchService(
        config, db, sources=OneTrackSource(track, "Road Trip"), fetcher=fetcher
    )
    report = asyncio.run(watcher.sweep(watch_id))

    assert fetcher.seen == [], "the source still names it, but a tombstone wins"
    assert report.downloaded == [] and report.reused == []
    assert db.music_watch_tracks(watch_id) == []
    tombstone = db.find_music_watch_track(watch_id, match_key=key)
    assert tombstone is not None and tombstone["deleted"] == 1
    assert not payload.exists(), "the sweep did not bring the file back"
    db.close()


def test_delete_song_leaves_adopted_file_on_disk(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    watch_id = collection(db, "Road Trip")
    relative = "Road Trip/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    payload = file_and_membership(config, db, watch_id, relative, key=key, downloaded=False)

    result = DeletionService(config, db).delete_song(
        relative, watch_id=watch_id, match_key=key, confirm=True
    )

    assert result["deleted"] is True
    assert result["left_on_disk"] == [relative]
    assert result["trashed"] == [] and result["kept_shared"] == []
    assert payload.is_file() and payload.with_suffix(".lrc").is_file()
    assert not trash_root(config).exists()
    assert db.music_watch_tracks(watch_id) == []
    assert db.find_music_watch_track(watch_id, match_key=key)["deleted"] == 1
    assert db.path_references(relative) == []
    db.close()


def test_failed_move_does_not_forget_the_membership_or_rewrite_the_playlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A refusal on disk must not leave the collection half-deleted."""
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    watch_id = collection(db, "Road Trip", ref="A")
    relative = "Road Trip/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    payload = file_and_membership(config, db, watch_id, relative, key=key)
    playlist = export(config, db, watch_id)
    assert playlist is not None and any(
        "Artist - Song" in entry.path for entry in read_playlist(playlist)
    )

    def boom(*args, **kwargs):
        raise OSError("disk is full")

    monkeypatch.setattr("arr.music.deletion.move_to_trash", boom)
    result = DeletionService(config, db).delete_song(
        relative, watch_id=watch_id, match_key=key, confirm=True
    )

    assert result["deleted"] is False
    assert result["trashed"] == [] and "disk is full" in result["reason"]
    assert payload.is_file() and payload.with_suffix(".lrc").is_file()
    assert not trash_root(config).exists()
    assert len(db.music_watch_tracks(watch_id)) == 1
    row = db.find_music_watch_track(watch_id, match_key=key)
    assert row is not None and row["deleted"] == 0
    assert len(db.path_references(relative)) == 1
    assert any("Artist - Song" in entry.path for entry in read_playlist(playlist))
    db.close()


def test_a_directory_target_is_refused_without_touching_membership(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    watch_id = collection(db, "Road Trip", ref="A")
    relative = "Road Trip/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    payload = file_and_membership(config, db, watch_id, relative, key=key)
    payload.unlink()
    payload.mkdir()
    playlist = export(config, db, watch_id)
    assert playlist is not None
    before = playlist.read_text(encoding="utf-8")

    result = DeletionService(config, db).delete_song(
        relative, watch_id=watch_id, match_key=key, confirm=True
    )

    assert result["deleted"] is False and result["trashed"] == []
    assert "not a music file" in result["reason"]
    assert payload.is_dir() and not trash_root(config).exists()
    assert len(db.music_watch_tracks(watch_id)) == 1
    row = db.find_music_watch_track(watch_id, match_key=key)
    assert row is not None and row["deleted"] == 0
    assert playlist.read_text(encoding="utf-8") == before
    db.close()


def test_delete_collection_stops_monitoring_and_trashes_unshared_files(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    doomed = collection(db, "Road Trip", ref="A")
    keeper = collection(db, "Chill Mix", ref="B")
    shared = "Shared/Artist - Shared.mp3"
    only = "Road Trip/Artist - Only.mp3"
    shared_file = file_and_membership(
        config, db, doomed, shared, key=match_key("Artist", "Shared"), title="Shared"
    )
    file_and_membership(
        config, db, keeper, shared, key=match_key("Artist", "Shared"), title="Shared"
    )
    only_file = file_and_membership(
        config, db, doomed, only, key=match_key("Artist", "Only"), title="Only"
    )
    doomed_m3u = export(config, db, doomed)
    keeper_m3u = export(config, db, keeper)

    result = DeletionService(config, db).delete_collection(doomed, confirm=True)

    assert result["deleted"] is True
    assert shared in result["kept_shared"]
    assert only in result["trashed"]
    assert not only_file.exists() and (trash_root(config) / only).is_file()
    assert shared_file.is_file() and not (trash_root(config) / shared).exists()
    assert doomed_m3u is not None and not doomed_m3u.exists()
    assert (trash_root(config) / "Road Trip" / "Road Trip.m3u").is_file()
    assert keeper_m3u is not None and keeper_m3u.is_file()
    assert any("Artist - Shared" in e.path for e in read_playlist(keeper_m3u))
    assert db.music_watch(doomed) is None
    assert db.music_watch_tracks(doomed) == []
    assert [int(w["id"]) for w in db.list_music_watches()] == [keeper]
    db.close()


def test_delete_endpoints_refuse_without_confirm(tmp_path: Path, client: TestClient):
    endpoints = [
        ("/api/library/music/song/delete", {"path": "Loose/Artist - Song.mp3"}),
        ("/api/library/music/collection/delete", {"watch_id": 1}),
    ]
    for url, body in endpoints:
        assert client.post(url, json=body).status_code == 422
        assert client.post(url, json={**body, "confirm": False}).status_code == 422
    assert not trash_root(cfg(tmp_path)).exists(), "a refusal changes nothing on disk"


# ---------------------------------------------------------------------------
# the rest of the contract, kept honest by a few extra local fixtures


def test_service_refuses_without_confirmation(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    watch_id = collection(db, "Road Trip")
    relative = "Road Trip/Artist - Song.mp3"
    payload = file_and_membership(
        config, db, watch_id, relative, key=match_key("Artist", "Song")
    )
    service = DeletionService(config, db)

    song = service.delete_song(relative, watch_id=watch_id, confirm=False)
    assert song["deleted"] is False and song["trashed"] == []
    assert "confirm" in song["reason"].lower()
    assert len(db.music_watch_tracks(watch_id)) == 1

    whole = service.delete_collection(watch_id, confirm=False)
    assert whole["deleted"] is False and db.music_watch(watch_id) is not None
    assert payload.is_file() and not trash_root(config).exists()
    db.close()


def test_a_loose_song_with_no_membership_is_trashed_recoverably(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    relative = "Artist - Loose.mp3"
    payload = loose_file(config, relative)

    result = DeletionService(config, db).delete_song(relative, confirm=True)

    assert result["deleted"] is True
    assert result["trashed"] == [relative]
    assert not payload.exists() and payload.with_suffix(".lrc").exists() is False
    moved = trash_root(config) / relative
    assert moved.is_file() and moved.with_suffix(".lrc").is_file()
    db.close()


def test_a_path_outside_the_music_root_is_refused(tmp_path: Path):
    config = cfg(tmp_path)
    db = DB(tmp_path / "arr.db")
    victim = tmp_path / "elsewhere" / "Artist - Private.mp3"
    victim.parent.mkdir(parents=True)
    victim.write_bytes(b"audio")

    result = DeletionService(config, db).delete_song(str(victim), confirm=True)

    assert result["deleted"] is False and result["trashed"] == []
    assert victim.is_file() and not trash_root(config).exists()
    db.close()


def test_song_endpoint_refuses_path_only_for_a_listed_file(
    tmp_path: Path, client: TestClient
):
    config = cfg(tmp_path)
    db = _db(config)
    relative = "Shared/Artist - Song.mp3"
    key = match_key("Artist", "Song")
    for ref, name in (("A", "Road Trip"), ("B", "Chill Mix")):
        file_and_membership(
            config, db, collection(db, name, ref=ref), relative, key=key
        )
    payload = music_root(config) / relative

    response = client.post(
        "/api/library/music/song/delete", json={"path": relative, "confirm": True}
    )

    assert response.status_code == 200
    result = response.json()
    assert result["deleted"] is False and result["trashed"] == []
    assert "watch_id" in result["reason"]
    assert payload.is_file() and len(db.path_references(relative)) == 2
    db.close()


def test_delete_endpoints_carry_out_song_and_collection_deletion(
    tmp_path: Path, client: TestClient
):
    config = cfg(tmp_path)
    db = _db(config)
    loose = "Artist - Loose.mp3"
    loose_file(config, loose)

    song = client.post(
        "/api/library/music/song/delete", json={"path": loose, "confirm": True}
    )
    assert song.status_code == 200
    assert song.json()["trashed"] == [loose]
    assert not (music_root(config) / loose).exists()
    assert (trash_root(config) / loose).is_file()

    watch_id = collection(db, "Road Trip", ref="A")
    relative = "Road Trip/Artist - Only.mp3"
    filed = file_and_membership(
        config, db, watch_id, relative, key=match_key("Artist", "Only")
    )
    deleted = client.post(
        "/api/library/music/collection/delete",
        json={"watch_id": watch_id, "confirm": True},
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert not filed.exists() and (trash_root(config) / relative).is_file()
    assert db.music_watch(watch_id) is None
    db.close()
