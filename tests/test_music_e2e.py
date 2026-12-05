"""One watch, end to end: a real read, a real fetch, a real layout, a real
``.m3u``, and a prune that moves the retired file to trash.

Covers task 9.1 of add-music-section.  Only the two seams that stand in for the
outside world are faked: the keyless source read and the stream ``yt-dlp``
would pull.  Everything between them — candidate matching, pacing, the import,
the database, the export, the trash move — is the shipped code, which is what
makes this the test that says the pieces fit together.
"""

import asyncio
from pathlib import Path

from arr.config.settings import DEFAULTS, Config
from arr.core.models import MusicKind, MusicPlaylist, MusicSource, MusicTrack
from arr.db import DB
from arr.music.export import playlist_file_name, read_playlist
from arr.music.fetcher import Fetcher
from arr.music.watches import DONE_STATES, WatchService

MIX_URL = "https://open.spotify.com/playlist/XYZ"
START = 1_700_000_000.0


def make_cfg(tmp_path: Path, **over) -> Config:
    values = dict(
        DEFAULTS,
        library_root=str(tmp_path / "library"),
        download_root=str(tmp_path / "library"),
        music_format="best",
        music_delay_seconds=0.0,
        music_backfill_delay_seconds=0.0,
        music_write_m3u=True,
    )
    values.update(over)
    return Config(values=values)


def mt(index: int, title: str | None = None) -> MusicTrack:
    return MusicTrack(
        source=MusicSource.SPOTIFY,
        source_id=f"TRK{index}",
        artist="Artist One",
        album="Album One",
        title=title or f"Track {index}",
        track_number=index,
        duration_ms=180_000,
        order=index,
    )


class ScriptedSources:
    """A reader whose playlist can change between sweeps."""

    def __init__(self, tracks: list[MusicTrack] | None = None) -> None:
        self.tracks = list(tracks if tracks is not None else [])
        self.reads = 0

    async def read(
        self, source: str, kind: MusicKind, ref: str, covers: bool = True
    ) -> MusicPlaylist:
        self.reads += 1
        return MusicPlaylist(
            source=MusicSource(source),
            playlist_id=ref,
            name="Weekly Mix",
            cover="https://c/1.jpg",
            kind=kind,
            tracks=list(self.tracks),
            complete=True,
        )


class Clock:
    """A clock the test can advance, so "checked" has a value to compare."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


async def audio_for(wanted: MusicTrack) -> list[MusicTrack]:
    """The stream that would be found: same length, YouTube Music's own id."""
    return [
        wanted.model_copy(
            update={
                "source": MusicSource.YOUTUBE_MUSIC,
                "source_id": f"YT{wanted.source_id}",
                "url": f"https://music.example/{wanted.source_id}",
            }
        )
    ]


async def pull(url: str, workdir: Path) -> tuple[bool, str, Path | None]:
    """The stream yt-dlp would have written into the staging folder."""
    workdir.mkdir(parents=True, exist_ok=True)
    payload = workdir / f"{url.rsplit('/', 1)[-1]}.m4a"
    payload.write_bytes(b"audio")
    return True, "", payload


async def no_sleep(_seconds: float) -> None:
    """Pacing is real code here; only the waiting is skipped."""


class NoopTagger:
    """The audio fixture is not a real container; only paths are under test."""

    def tag(self, path: Path, track, artwork: bytes, mime: str) -> Path:
        return path


class NoLyrics:
    async def fetch(self, track) -> str:
        return ""


def no_art(url: str, cfg: Config) -> tuple[bytes, str]:
    return b"", ""


def service_with(tmp_path: Path, sources: ScriptedSources, clock: Clock) -> WatchService:
    """A watch service whose fetcher is real, down to the import and the layout."""
    cfg = make_cfg(tmp_path)
    return WatchService(
        cfg,
        DB(tmp_path / "arr.db"),
        sources=sources,  # type: ignore[arg-type]
        fetcher=Fetcher(
            cfg=cfg,
            candidates=audio_for,
            download=pull,
            sleeper=no_sleep,
            tagger=NoopTagger(),  # type: ignore[arg-type]
            lyrics=NoLyrics(),  # type: ignore[arg-type]
            artwork_fetcher=no_art,
        ),
        clock=clock,
    )


def test_a_watch_files_its_list_then_retires_what_left(tmp_path: Path) -> None:
    """Add → two files and an ordered ``.m3u``; grow → one more; drop → trash."""
    sources = ScriptedSources([mt(1), mt(2)])
    clock = Clock()
    service = service_with(tmp_path, sources, clock)

    watch, created = asyncio.run(service.add(MIX_URL))
    assert created is True
    music_root = service.music_root
    # A watch files its tracks flat in the folder the playlist is named for.
    first = music_root / "Weekly Mix" / "Artist One - Track 1.m4a"
    second = music_root / "Weekly Mix" / "Artist One - Track 2.m4a"
    assert first.is_file() and second.is_file()
    assert not service.staging_root.exists() or not list(service.staging_root.glob("*.m4a"))
    # Stored state, not a folder scan, is what says a track is on disk.
    rows = service.db.music_watch_tracks(int(watch["id"]))
    assert len(rows) == 2
    assert {row["state"] for row in rows} <= DONE_STATES
    # Onyx filed these files itself, so it may retire them later.
    assert all(row["downloaded"] == 1 for row in rows)
    assert all(str(row["path"]).startswith("Weekly Mix/") for row in rows)

    # The m3u sits inside the same folder, so its entries are siblings.
    exported = music_root / "Weekly Mix" / playlist_file_name(watch["name"], watch["kind"])
    assert exported.is_file()
    raw = exported.read_bytes()
    # The media-server contract: UTF-8 without BOM, LF endings, relative paths.
    assert raw.startswith(b"#EXTM3U\n")
    assert b"\r" not in raw
    entries = read_playlist(exported)
    assert [entry.title for entry in entries] == [
        "Artist One - Track 1",
        "Artist One - Track 2",
    ]
    assert [entry.duration_seconds for entry in entries] == [180, 180]
    assert entries[0].path == "Artist One - Track 1.m4a"

    # The playlist grew: only the new track is fetched, and the file follows.
    sources.tracks = [mt(1), mt(2), mt(3)]
    grown = asyncio.run(service.sweep(int(watch["id"])))
    assert grown.downloaded == ["Track 3"]
    assert grown.backfill is False
    entries = read_playlist(exported)
    assert [entry.title for entry in entries] == [
        "Artist One - Track 1",
        "Artist One - Track 2",
        "Artist One - Track 3",
    ]

    # The playlist dropped track 2: the file leaves the scanned folder for the
    # trash, and the exported file no longer names it.
    sources.tracks = [mt(1), mt(3)]
    clock.now = START + 3 * 86_400
    dropped = asyncio.run(service.sweep(int(watch["id"])))
    assert dropped.pruned == ["Track 2"]
    assert not second.exists()
    assert (service.trash_root / "Weekly Mix" / "Artist One - Track 2.m4a").is_file()
    entries = read_playlist(exported)
    assert [entry.title for entry in entries] == [
        "Artist One - Track 1",
        "Artist One - Track 3",
    ]
    assert "Track 2" not in exported.read_text(encoding="utf-8")
    # The remaining files were never touched by the prune.
    third = music_root / "Weekly Mix" / "Artist One - Track 3.m4a"
    assert first.is_file() and third.is_file()
