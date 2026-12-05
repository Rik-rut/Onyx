"""Folder-first Music Library: tree rows, identity, and embedded-art covers."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import pytest
from starlette.testclient import TestClient

from arr import pipeline
from arr.config.settings import DEFAULTS, Config
from arr.web.app import create_app

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00"


def make_cfg(tmp_path: Path) -> Config:
    values = dict(
        DEFAULTS,
        download_root=str(tmp_path / "downloads"),
        library_root=str(tmp_path / "downloads"),
    )
    return Config(values=values)


@pytest.fixture
def test_cfg(tmp_path: Path) -> Config:
    return make_cfg(tmp_path)


@pytest.fixture
def client(test_cfg: Config, tmp_path: Path) -> TestClient:
    client = TestClient(create_app(test_cfg, auth_path=tmp_path / "auth.toml"))
    client.post("/api/auth/login", json={"username": "admin", "password": "1234"})
    return client


@pytest.fixture(autouse=True)
def _no_real_daemon():
    with patch("arr.pipeline.ensure_daemon", return_value=None):
        yield


def music_root(cfg: Config) -> Path:
    return Path(str(cfg.get("library_root"))) / "music"


def add_track(
    cfg: Config,
    *,
    relative: str,
    watch_name: str = "Road Trip",
    kind: str = "playlist",
    manual: bool = False,
    cover: str = "https://src.example/cover.jpg",
    track_cover: str = "",
    artist: str = "Aurora",
    album: str = "",
    title: str = "Woken",
) -> int:
    """A collection (a watch or a manual one-shot) with one filed track."""
    payload = music_root(cfg) / relative
    payload.parent.mkdir(parents=True, exist_ok=True)
    payload.write_bytes(b"y" * 256)
    db = pipeline._db(cfg)
    watch_id, _ = db.add_music_watch(
        link_key=f"{kind}:{watch_name}",
        source="deezer",
        kind=kind,
        ref=watch_name,
        url=f"https://src.example/{kind}/{watch_name}",
        name=watch_name,
        cover=cover,
        manual_only=manual,
    )
    db.add_music_watch_track(
        watch_id,
        match_key=f"{artist}::{title}",
        source_id="TRK1",
        artist=artist,
        album=album,
        title=title,
        track_number=1,
        duration_ms=210_000,
        state="completed",
        path=relative,
        cover=track_cover,
    )
    db.close()
    return watch_id


def write_loose(cfg: Config, relative: str) -> Path:
    """A file on disk with no collection row claiming it."""
    payload = music_root(cfg) / relative
    payload.parent.mkdir(parents=True, exist_ok=True)
    payload.write_bytes(b"z" * 256)
    return payload


def test_manual_collection_song_has_identity_and_embedded_cover(
    client: TestClient, test_cfg: Config
) -> None:
    """A manual one-shot is a collection now, and its picture is served locally.

    The row is read from the watch tables (so the manual collection is not a
    nameless folder scan), and the artwork tagged into the audio file wins over
    the source URL.  A file nobody claims is still parsed from its
    ``<Artist> - <Title>`` filename rather than the old numeric rule.
    """
    relative = "Road Trip/Aurora - Woken.m4a"
    add_track(test_cfg, relative=relative, manual=True, artist="Aurora", title="Woken")
    loose = "Dusty/Muse - Hysteria.mp3"
    write_loose(test_cfg, loose)

    def artwork(path: Path) -> tuple[bytes, str]:
        return (JPEG, "image/jpeg") if "Woken" in path.name else (b"", "")

    with patch("arr.web.routes.library.read_embedded_artwork", side_effect=artwork, create=True):
        rows = client.get("/api/library").json()["music"]

    row = next(r for r in rows if r["path"] == relative)
    assert row["artist"] == "Aurora" and row["title"] == "Woken"
    assert row["watch_id"] != 0, "the manual collection owns this row"
    assert row["cover"] == "/api/library/music/cover?path=" + quote(relative, safe="")

    loose_row = next(r for r in rows if r["path"] == loose)
    assert loose_row["artist"] == "Muse" and loose_row["title"] == "Hysteria"
    assert loose_row["cover"] == ""


def test_cover_endpoint_rejects_a_path_outside_music_root(
    client: TestClient, test_cfg: Config, tmp_path: Path
) -> None:
    """The cover route only ever reads a tagged file under the music root."""
    root = Path(str(test_cfg.get("library_root")))
    root.mkdir(parents=True, exist_ok=True)
    victim = root / "secret.txt"
    victim.write_bytes(b"not a record")

    with patch(
        "arr.web.routes.library.read_embedded_artwork",
        return_value=(JPEG, "image/jpeg"),
        create=True,
    ):
        outside = client.get("/api/library/music/cover", params={"path": "../secret.txt"})
        assert outside.status_code == 404
        absolute = client.get("/api/library/music/cover", params={"path": str(victim)})
        assert absolute.status_code == 404

    good = write_loose(test_cfg, "Aurora - Woken.m4a")
    with patch(
        "arr.web.routes.library.read_embedded_artwork",
        return_value=(JPEG, "image/jpeg"),
        create=True,
    ):
        resp = client.get("/api/library/music/cover", params={"path": "Aurora - Woken.m4a"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/jpeg")
    assert resp.content == JPEG
    assert good.exists()


def test_stream_endpoint_serves_an_owned_audio_file(
    client: TestClient, test_cfg: Config
) -> None:
    """Playback of a downloaded track is a local file response, seekable."""
    payload = write_loose(test_cfg, "Aurora/Singles/03 - Woken.m4a")
    resp = client.get(
        "/api/library/music/stream", params={"path": "Aurora/Singles/03 - Woken.m4a"}
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("audio/mp4")
    assert resp.headers.get("accept-ranges") == "bytes"
    assert resp.content == payload.read_bytes()

    partial = client.get(
        "/api/library/music/stream",
        params={"path": "Aurora/Singles/03 - Woken.m4a"},
        headers={"Range": "bytes=0-9"},
    )
    assert partial.status_code == 206
    assert partial.content == b"z" * 10


def test_stream_endpoint_refuses_traversals_and_non_audio(
    client: TestClient, test_cfg: Config
) -> None:
    """Only real audio files under the music root are ever streamed."""
    root = Path(str(test_cfg.get("library_root")))
    root.mkdir(parents=True, exist_ok=True)
    victim = root / "secret.txt"
    victim.write_bytes(b"not a record")

    outside = client.get("/api/library/music/stream", params={"path": "../secret.txt"})
    assert outside.status_code == 404
    absolute = client.get("/api/library/music/stream", params={"path": str(victim)})
    assert absolute.status_code == 404

    write_loose(test_cfg, "notes.txt")
    wrong = client.get("/api/library/music/stream", params={"path": "notes.txt"})
    assert wrong.status_code == 404, "a file that is not audio is not streamed"


def test_root_tree_groups_playlists_and_loose_songs(
    client: TestClient, test_cfg: Config
) -> None:
    """The root lists one group per top-level folder plus root-level songs."""
    road_watch = add_track(
        test_cfg, relative="Road Trip/Aurora - Woken.m4a", watch_name="Road Trip"
    )
    add_track(test_cfg, relative="Chill Mix/Bjork - Human.m4a", watch_name="Chill Mix")
    write_loose(test_cfg, "Stray.mp3")

    data = client.get("/api/library/music").json()
    assert data["folder"] == ""
    assert data["breadcrumb"] == [{"name": "Music", "path": ""}]
    assert [f["name"] for f in data["folders"]] == ["Chill Mix", "Road Trip"]
    road = next(f for f in data["folders"] if f["name"] == "Road Trip")
    assert road["path"] == "Road Trip"
    assert road["song_count"] == 1
    assert road["kind"] == "playlist"
    assert road["cover"] == "https://src.example/cover.jpg"
    assert road["watch_id"] == road_watch
    assert [s["path"] for s in data["songs"]] == ["Stray.mp3"]


def test_folder_drilldown_returns_nested_folders(
    client: TestClient, test_cfg: Config
) -> None:
    """Opening a folder shows only its own songs and its immediate children."""
    write_loose(test_cfg, "Aurora/Singles/01 - Woken.webm")
    write_loose(test_cfg, "Aurora/Deep/02 - Runaway.webm")
    write_loose(test_cfg, "Aurora/Stray.mp3")

    data = client.get("/api/library/music", params={"folder": "Aurora"}).json()
    assert data["folder"] == "Aurora"
    assert data["breadcrumb"] == [
        {"name": "Music", "path": ""},
        {"name": "Aurora", "path": "Aurora"},
    ]
    assert [f["name"] for f in data["folders"]] == ["Deep", "Singles"]
    assert [f["song_count"] for f in data["folders"]] == [1, 1]
    assert all(f["kind"] == "folder" for f in data["folders"])
    assert all(f["watch_id"] == 0 for f in data["folders"])
    assert [s["path"] for s in data["songs"]] == ["Aurora/Stray.mp3"]

    nested = client.get("/api/library/music", params={"folder": "Aurora/Singles"}).json()
    assert nested["breadcrumb"][-1] == {"name": "Singles", "path": "Aurora/Singles"}
    assert nested["folders"] == []
    assert [s["path"] for s in nested["songs"]] == ["Aurora/Singles/01 - Woken.webm"]


def test_added_at_comes_from_the_watch_track_or_the_file_mtime(
    client: TestClient, test_cfg: Config
) -> None:
    """The Added column is backed by real timestamps, not an empty placeholder."""
    watched = "Road Trip/Aurora - Woken.m4a"
    watch_id = add_track(test_cfg, relative=watched, watch_name="Road Trip")
    db = pipeline._db(test_cfg)
    db._conn.execute(
        "UPDATE music_watch_tracks SET created_at=? WHERE watch_id=?",
        (1_700_000_000.0, watch_id),
    )
    db._conn.commit()
    db.close()

    loose_path = "Stray.mp3"
    loose = write_loose(test_cfg, loose_path)
    mtime = loose.stat().st_mtime

    rows = client.get("/api/library").json()["music"]
    assert next(row for row in rows if row["path"] == watched)["added_at"] == 1_700_000_000.0
    assert next(row for row in rows if row["path"] == loose_path)["added_at"] == mtime

    tree = client.get("/api/library/music").json()
    assert tree["songs"][0]["added_at"] == mtime
    folder = client.get("/api/library/music", params={"folder": "Road Trip"}).json()
    assert folder["songs"][0]["added_at"] == 1_700_000_000.0


def test_folder_tiles_carry_the_real_watch_id(
    client: TestClient, test_cfg: Config
) -> None:
    """A folder identifies the collection it is for, so a delete targets it
    rather than whichever track happened to be listed first."""
    road_watch = add_track(
        test_cfg, relative="Road Trip/Aurora - Woken.m4a", watch_name="Road Trip"
    )
    add_track(test_cfg, relative="Chill Mix/Bjork - Human.m4a", watch_name="Chill Mix")
    write_loose(test_cfg, "Aurora/Stray.mp3")

    data = client.get("/api/library/music").json()
    folders = {folder["name"]: folder for folder in data["folders"]}
    assert folders["Road Trip"]["watch_id"] == road_watch
    assert folders["Chill Mix"]["watch_id"] != road_watch
    assert folders["Aurora"]["watch_id"] == 0

    drilldown = client.get("/api/library/music", params={"folder": "Chill Mix"}).json()
    assert drilldown["songs"][0]["watch_id"] == folders["Chill Mix"]["watch_id"]
