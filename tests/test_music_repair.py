"""Offline coverage for the explicit, ownership-limited repair service.

The database and the filesystem are real; sources, artwork, lyrics and tagging
are faked.  That is enough to prove the safety properties that matter here:
adopted files and disabled watches are never touched, a failed tag leaves the
old bytes at the old path, a shared file is rewritten once, and every path
change is reflected in all affected stored rows and exported playlists.
"""

import asyncio
from pathlib import Path

from arr.config.settings import DEFAULTS, Config
from arr.core.models import DownloadState, MusicKind, MusicPlaylist, MusicSource, MusicTrack
from arr.db import DB
from arr.music.errors import MusicSourceError
from arr.music.export import read_playlist
from arr.music.repair import RepairService
from arr.music.watches import match_key


def env(tmp_path: Path) -> tuple[Config, DB]:
    values = dict(
        DEFAULTS,
        library_root=str(tmp_path / "library"),
        download_root=str(tmp_path / "library"),
        db_path=str(tmp_path / "arr.db"),
        music_write_m3u=True,
    )
    cfg = Config(values=values)
    return cfg, DB(str(tmp_path / "arr.db"))


def source_track(index: int, *, title: str | None = None) -> MusicTrack:
    return MusicTrack(
        source=MusicSource.DEEZER,
        source_id=f"S{index}",
        artist="Artist One",
        album="Old Album",
        title=title or f"Track {index}",
        track_number=index,
        duration_ms=180_000,
    )


def playlist(ref: str, name: str, tracks: list[MusicTrack]) -> MusicPlaylist:
    return MusicPlaylist(
        source=MusicSource.DEEZER,
        playlist_id=ref,
        name=name,
        kind=MusicKind.PLAYLIST,
        tracks=tracks,
        complete=True,
    )


def seed(
    cfg: Config,
    db: DB,
    *,
    name: str,
    ref: str,
    path: str,
    title: str = "Track 1",
    downloaded: bool = True,
    manual_only: bool = False,
    enabled: bool = True,
) -> int:
    watch_id, _ = db.add_music_watch(
        link_key=db.link_key("deezer", "playlist", ref),
        source="deezer",
        kind="playlist",
        ref=ref,
        url=f"https://deezer.com/playlist/{ref}",
        name=name,
        manual_only=manual_only,
    )
    if not manual_only:
        db.set_music_watch_enabled(watch_id, enabled)
    db.add_music_watch_track(
        watch_id,
        match_key=match_key("Artist One", title),
        source_id=ref,
        artist="Artist One",
        album="Old Album",
        title=title,
        duration_ms=180_000,
        state=DownloadState.COMPLETED,
        path=path,
        downloaded=downloaded,
        order_index=1,
    )
    return watch_id


def file_at(cfg: Config, stored: str, content: bytes = b"original") -> Path:
    path = Path(str(cfg.get("library_root"))) / "music" / stored.replace("\\", "/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def leftovers(folder: Path) -> list[Path]:
    return list(folder.glob(".repair-*"))


class FakeSources:
    """A reader whose per-collection reads can fail, with an observable enrich."""

    def __init__(
        self,
        playlists: dict[str, MusicPlaylist],
        *,
        fail: tuple[str, ...] = (),
    ) -> None:
        self.playlists = playlists
        self.fail = set(fail)
        self.reads: list[tuple[str, str, str, bool]] = []
        self.enriched: list[str] = []

    async def read(
        self, source: str, kind: MusicKind, ref: str, covers: bool = True
    ) -> MusicPlaylist | None:
        self.reads.append((source, str(getattr(kind, "value", kind)), ref, covers))
        if ref in self.fail:
            raise MusicSourceError(source, "offline")
        return self.playlists.get(ref)

    async def enrich(self, source: str, track: MusicTrack) -> None:
        self.enriched.append(track.title)
        track.album = "Fresh Album"
        track.album_id = "ALB1"
        track.cover = "https://art/cover.jpg"


class StubTagger:
    """Record what the service asked to tag; optionally refuse or remux."""

    def __init__(self, *, fail: bool = False, remux: bool = False) -> None:
        self.fail = fail
        self.remux = remux
        self.calls: list[dict] = []

    def tag(self, path: Path, track: MusicTrack, artwork: bytes, mime: str) -> Path:
        path = Path(path)
        self.calls.append(
            {
                "path": path,
                "title": track.title,
                "album": track.album,
                "art": bytes(artwork or b""),
            }
        )
        if self.fail:
            raise RuntimeError("tagger refused this file")
        data = path.read_bytes() + b"-tagged"
        if self.remux:
            out = path.with_suffix(".ogg")
            out.write_bytes(data)
            return out
        path.write_bytes(data)
        return path


class StubLyrics:
    def __init__(self, text: str = "", *, fail: bool = False) -> None:
        self.text = text
        self.fail = fail
        self.calls: list[str] = []

    async def fetch(self, track: MusicTrack) -> str:
        self.calls.append(track.title)
        if self.fail:
            raise RuntimeError("LRCLIB is offline")
        return self.text


def no_art(url: str, cfg: Config) -> tuple[bytes, str]:
    return b"", ""


def with_art(url: str, cfg: Config) -> tuple[bytes, str]:
    return b"image", "image/jpeg"


def service(
    cfg: Config,
    db: DB,
    sources: FakeSources,
    tagger: StubTagger,
    *,
    lyrics: StubLyrics | None = None,
    art=no_art,
) -> RepairService:
    return RepairService(
        cfg,
        db,
        sources,  # type: ignore[arg-type]
        tagger,  # type: ignore[arg-type]
        artwork_fetcher=art,
        lyrics=lyrics,
    )


# ---------------------------------------------------------------------------
# ownership and frozen state


def test_an_adopted_file_is_skipped_and_left_exactly_as_it_was(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Old Mix", ref="1", path="Old Mix/user-file.mp3", downloaded=False)
    old = file_at(cfg, "Old Mix/user-file.mp3", b"the person's own file")
    sources = FakeSources({"1": playlist("1", "Old Mix", [source_track(1)])})
    tagger = StubTagger()

    report = asyncio.run(service(cfg, db, sources, tagger).repair())
    assert (report.repaired, report.skipped, report.failed) == (0, 1, 0)
    assert report.results[0]["status"] == "skipped"
    assert "adopted" in report.results[0]["reason"]
    assert old.read_bytes() == b"the person's own file"
    assert tagger.calls == []


def test_a_disabled_watch_is_frozen_even_when_it_owns_the_file(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Frozen Mix", ref="1", path="Frozen Mix/old.mp3", enabled=False)
    old = file_at(cfg, "Frozen Mix/old.mp3")
    sources = FakeSources({"1": playlist("1", "Frozen Mix", [source_track(1)])})
    tagger = StubTagger()

    report = asyncio.run(service(cfg, db, sources, tagger).repair())
    assert (report.repaired, report.skipped, report.failed) == (0, 1, 0)
    assert "disabled watch" in report.results[0]["reason"]
    assert old.read_bytes() == b"original"
    assert tagger.calls == [] and sources.reads == [], "a frozen watch is not even re-read"


def test_a_manual_collection_is_eligible_despite_being_unmonitored(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="One Shot", ref="1", path="One Shot/old.mp3", manual_only=True)
    file_at(cfg, "One Shot/old.mp3")
    sources = FakeSources({"1": playlist("1", "One Shot", [source_track(1)])})
    tagger = StubTagger()

    report = asyncio.run(service(cfg, db, sources, tagger).repair())
    assert (report.repaired, report.skipped, report.failed) == (1, 0, 0)
    assert (
        Path(str(cfg.get("library_root")))
        / "music"
        / "One Shot"
        / "Artist One - Track 1.mp3"
    ).is_file()


# ---------------------------------------------------------------------------
# rollback paths


def test_a_destination_collision_leaves_both_files_untouched(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Old Mix", ref="1", path="Old Mix/old.mp3")
    old = file_at(cfg, "Old Mix/old.mp3", b"original")
    other = file_at(cfg, "Old Mix/Artist One - Track 1.mp3", b"unrelated file")
    sources = FakeSources({"1": playlist("1", "Old Mix", [source_track(1)])})
    tagger = StubTagger()

    report = asyncio.run(service(cfg, db, sources, tagger).repair())
    assert (report.repaired, report.skipped, report.failed) == (0, 0, 1)
    assert "collision" in report.results[0]["reason"]
    assert old.read_bytes() == b"original"
    assert other.read_bytes() == b"unrelated file"
    assert leftovers(other.parent) == [], "working files were cleaned up"


def test_a_tagging_failure_rolls_back_to_the_original_path(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Old Mix", ref="1", path="Old Mix/old.mp3")
    old = file_at(cfg, "Old Mix/old.mp3", b"original")
    sources = FakeSources({"1": playlist("1", "Old Mix", [source_track(1)])})
    tagger = StubTagger(fail=True)

    report = asyncio.run(service(cfg, db, sources, tagger).repair())
    assert (report.repaired, report.skipped, report.failed) == (0, 0, 1)
    assert "tagger refused" in report.results[0]["reason"]
    assert old.read_bytes() == b"original"
    assert not old.with_name("Artist One - Track 1.mp3").exists()
    assert leftovers(old.parent) == []


def test_a_source_failure_is_reported_per_track_without_stopping_other_collections(
    tmp_path: Path,
) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Dead Mix", ref="1", path="Dead Mix/old.mp3")
    seed(cfg, db, name="Live Mix", ref="2", path="Live Mix/old.mp3")
    file_at(cfg, "Dead Mix/old.mp3")
    file_at(cfg, "Live Mix/old.mp3")
    sources = FakeSources(
        {
            "2": playlist("2", "Live Mix", [source_track(2, title="Track 1")]),
        },
        fail=("1",),
    )
    tagger = StubTagger()

    report = asyncio.run(service(cfg, db, sources, tagger).repair())
    assert (report.repaired, report.skipped, report.failed) == (1, 0, 1)
    assert any(
        row["status"] == "failed" and "offline" in row["reason"] for row in report.results
    )
    root = Path(str(cfg.get("library_root"))) / "music"
    assert (root / "Live Mix" / "Artist One - Track 1.mp3").is_file()
    assert (root / "Dead Mix" / "old.mp3").is_file()


# ---------------------------------------------------------------------------
# source matching and companions


def test_only_matched_tracks_are_enriched_and_the_fresh_metadata_is_tagged(
    tmp_path: Path,
) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Old Mix", ref="1", path="Old Mix/old.mp3")
    file_at(cfg, "Old Mix/old.mp3")
    sources = FakeSources(
        {
            "1": playlist(
                "1",
                "Old Mix",
                [source_track(1), source_track(9, title="Not On Disk")],
            )
        }
    )
    tagger = StubTagger()

    report = asyncio.run(service(cfg, db, sources, tagger, art=with_art).repair())
    assert report.repaired == 1
    assert sources.enriched == ["Track 1"], "an unmatched source row costs no lookup"
    assert tagger.calls[0]["album"] == "Fresh Album"
    assert tagger.calls[0]["art"] == b"image"
    assert tagger.calls[0]["title"] == "Track 1"


def test_a_row_that_left_the_source_is_skipped(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Old Mix", ref="1", path="Old Mix/old.mp3")
    old = file_at(cfg, "Old Mix/old.mp3")
    sources = FakeSources({"1": playlist("1", "Old Mix", [source_track(5)])})
    tagger = StubTagger()

    report = asyncio.run(service(cfg, db, sources, tagger).repair())
    assert (report.repaired, report.skipped, report.failed) == (0, 1, 0)
    assert "no longer listed" in report.results[0]["reason"]
    assert old.read_bytes() == b"original"
    assert sources.enriched == []


def test_an_existing_sidecar_moves_with_the_audio_without_a_lookup(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Old Mix", ref="1", path="Old Mix/old.mp3")
    old = file_at(cfg, "Old Mix/old.mp3")
    sidecar = old.with_suffix(".lrc")
    sidecar.write_text("[00:00.00]old lyrics\n", encoding="utf-8")
    sources = FakeSources({"1": playlist("1", "Old Mix", [source_track(1)])})
    lyrics = StubLyrics(text="[00:00.00]new lyrics", fail=True)

    report = asyncio.run(service(cfg, db, sources, StubTagger(), lyrics=lyrics).repair())
    assert report.repaired == 1
    moved = old.with_name("Artist One - Track 1.lrc")
    assert moved.read_text(encoding="utf-8") == "[00:00.00]old lyrics\n"
    assert not sidecar.exists()
    assert lyrics.calls == [], "a person's own lyrics are never replaced"


def test_a_missing_sidecar_is_fetched_best_effort(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Old Mix", ref="1", path="Old Mix/old.mp3")
    file_at(cfg, "Old Mix/old.mp3")
    sources = FakeSources({"1": playlist("1", "Old Mix", [source_track(1)])})
    lyrics = StubLyrics(text="[00:01.00]hello")

    report = asyncio.run(service(cfg, db, sources, StubTagger(), lyrics=lyrics).repair())
    assert report.repaired == 1
    new = Path(str(cfg.get("library_root"))) / "music" / "Old Mix" / "Artist One - Track 1.lrc"
    assert new.read_text(encoding="utf-8") == "[00:01.00]hello\n"
    assert lyrics.calls == ["Track 1"]


def test_lyrics_failure_does_not_fail_a_successful_audio_repair(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Old Mix", ref="1", path="Old Mix/old.mp3")
    file_at(cfg, "Old Mix/old.mp3")
    sources = FakeSources({"1": playlist("1", "Old Mix", [source_track(1)])})
    lyrics = StubLyrics(fail=True)

    report = asyncio.run(service(cfg, db, sources, StubTagger(), lyrics=lyrics).repair())
    assert report.failed == 0 and report.repaired == 1
    assert not (
        Path(str(cfg.get("library_root"))) / "music" / "Old Mix" / "Artist One - Track 1.lrc"
    ).exists()


# ---------------------------------------------------------------------------
# shared files and idempotence


def test_a_shared_file_is_repaired_once_and_every_export_is_updated(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    watched = seed(cfg, db, name="Weekly Mix", ref="1", path="Weekly Mix/old.mp3")
    manual = seed(
        cfg,
        db,
        name="One Shot",
        ref="2",
        path="Weekly Mix/old.mp3",
        manual_only=True,
    )
    old = file_at(cfg, "Weekly Mix/old.mp3")
    sources = FakeSources(
        {
            "1": playlist("1", "Weekly Mix", [source_track(1)]),
            "2": playlist("2", "One Shot", [source_track(2, title="Track 1")]),
        }
    )
    tagger = StubTagger()

    report = asyncio.run(service(cfg, db, sources, tagger).repair())
    assert (report.repaired, report.skipped, report.failed) == (2, 0, 0)
    assert len(tagger.calls) == 1, "one physical file, rewritten once"
    assert all(read[3] is False for read in sources.reads), "repair reads without covers"
    renamed = old.with_name("Artist One - Track 1.mp3")
    assert renamed.is_file() and not old.exists()
    assert renamed.read_bytes() == b"original-tagged"

    stored = "Weekly Mix/Artist One - Track 1.mp3"
    assert db.music_watch_track(watched, match_key("Artist One", "Track 1"))["path"] == stored
    assert db.music_watch_track(manual, match_key("Artist One", "Track 1"))["path"] == stored
    root = Path(str(cfg.get("library_root"))) / "music"
    watch_m3u = root / "Weekly Mix" / "Weekly Mix.m3u"
    manual_m3u = root / "One Shot" / "One Shot.m3u"
    assert [entry.path for entry in read_playlist(watch_m3u)] == [stored.split("/", 1)[1]]
    assert [entry.path for entry in read_playlist(manual_m3u)] == ["../" + stored]


def test_a_shared_path_with_a_disabled_watch_stays_frozen(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Frozen Mix", ref="1", path="Weekly Mix/old.mp3", enabled=False)
    seed(cfg, db, name="One Shot", ref="2", path="Weekly Mix/old.mp3", manual_only=True)
    old = file_at(cfg, "Weekly Mix/old.mp3")
    sources = FakeSources({"2": playlist("2", "One Shot", [source_track(2, title="Track 1")])})
    tagger = StubTagger()

    report = asyncio.run(service(cfg, db, sources, tagger).repair())
    assert report.repaired == 0 and report.skipped == 2
    assert old.read_bytes() == b"original"
    assert tagger.calls == []


def test_a_second_run_does_not_duplicate_files_or_drift_the_path(tmp_path: Path) -> None:
    cfg, db = env(tmp_path)
    seed(cfg, db, name="Old Mix", ref="1", path="Old Mix/old.mp3")
    file_at(cfg, "Old Mix/old.mp3")
    sources = FakeSources({"1": playlist("1", "Old Mix", [source_track(1)])})
    tagger = StubTagger()
    repair = service(cfg, db, sources, tagger)

    first = asyncio.run(repair.repair())
    renamed = Path(str(cfg.get("library_root"))) / "music" / "Old Mix" / "Artist One - Track 1.mp3"
    second = asyncio.run(repair.repair())
    assert first.repaired == 1 and second.repaired == 1
    assert len(tagger.calls) == 2, "a rerun re-tags in place rather than duplicating a file"
    assert [p for p in renamed.parent.iterdir() if p.is_file() and p.suffix == ".mp3"] == [
        renamed
    ]
    assert leftovers(renamed.parent) == []
    stored = db.music_watch_tracks(1)[0]["path"]
    assert stored == "Old Mix/Artist One - Track 1.mp3"
    m3u = renamed.parent / "Old Mix.m3u"
    assert [entry.path for entry in read_playlist(m3u)] == ["Artist One - Track 1.mp3"]
