"""Track acquisition: duration matching, the format probe, batch isolation, pacing.

Covers tasks 4.1-4.4 of add-music-section.  The audio source and the fetch are
both injected, so these tests say nothing about the network or the binaries
except where a binary's *absence* is the thing under test.
"""

import asyncio
from pathlib import Path

import pytest

from arr.config.settings import DEFAULTS, Config
from arr.core.models import MusicSource, MusicTrack
from arr.music import fetcher as fch
from arr.music.errors import DependencyUnavailable, TrackUnavailable
from arr.music.fetcher import Fetcher, pick_candidate
from arr.music.tagging import Tagger


def cfg(**over) -> Config:
    return Config(values=dict(DEFAULTS, **over))


def wanted(index: int, duration_seconds: int = 180, **over) -> MusicTrack:
    values = dict(
        source=MusicSource.DEEZER,
        source_id=f"D{index}",
        artist="Artist",
        title=f"Track {index}",
        album="Album One",
        track_number=index,
        duration_ms=duration_seconds * 1000,
    )
    values.update(over)
    return MusicTrack(**values)


def candidate(index: int, duration_ms: int, url: str = "") -> MusicTrack:
    return MusicTrack(
        source=MusicSource.YOUTUBE_MUSIC,
        source_id=f"YT{index}",
        title="whatever the stream calls it",
        artist="",
        duration_ms=duration_ms,
        url=url or f"https://www.youtube.com/watch?v=YT{index}",
    )


def found(*items: MusicTrack):
    """A stub audio search: the candidates a track gets back."""

    async def find(track: MusicTrack):
        return list(items)

    return find


def found_by_id(*items: MusicTrack):
    """A stub audio search that answers with the candidate matching the track id."""

    async def find(track: MusicTrack):
        return [c for c in items if c.source_id == f"YT{track.source_id[1:]}"]

    return find


def arrived(url: str, workdir: Path):
    """A stub fetch: the stream "arrives" as one file in the staging folder."""
    ident = url.rsplit("=", 1)[-1]
    payload = workdir / f"{ident}.mp3"
    payload.write_bytes(b"id3 fake audio")
    return True, "", payload


async def download_arrived(url: str, workdir: Path):
    return arrived(url, workdir)


def unavailable(*ids: str):
    """A stub fetch that refuses specific tracks, standing in for dead audio."""

    async def pull(url: str, workdir: Path):
        ident = url.rsplit("=", 1)[-1]
        if ident in ids:
            return False, "the stream is not available in this country", None
        return arrived(url, workdir)

    return pull


def recorder(delays: list[float]):
    """A sleeper that records the pacing asked for, without spending the time."""

    async def sleep(seconds: float) -> None:
        delays.append(round(seconds, 4))

    return sleep


def slow_arrived(hold: float):
    """A stub fetch that holds the audio source busy for a real moment.

    Pacing's concurrency cap is only observable when a fetch actually yields
    control: with an instant stub one track finishes before the next starts,
    and the semaphore would never be seen working.
    """

    async def pull(url: str, workdir: Path):
        await asyncio.sleep(hold)
        return arrived(url, workdir)

    return pull


# ---------------------------------------------------------------------------
# 4.1 duration matching


def test_the_closest_length_wins_when_several_candidates_exist():
    chosen = pick_candidate(
        wanted(1, 180),
        [candidate(1, 30_000), candidate(2, 179_500), candidate(3, 240_000)],
        tolerance_seconds=3,
    )
    assert chosen is not None and chosen.source_id == "YT2"


def test_a_candidate_outside_tolerance_is_not_used_at_all():
    """A 30s preview of a three-minute song is not that song.

    Filing it anyway would leave the library holding a wrong recording nobody
    thinks to look for, so the track stays failed instead.
    """
    assert pick_candidate(wanted(1, 180), [candidate(1, 30_000)], tolerance_seconds=3) is None


def test_a_two_second_difference_is_inside_the_window():
    """Radio edits and fade-outs make sources disagree by a second or two."""
    chosen = pick_candidate(wanted(1, 180), [candidate(1, 182_000)], tolerance_seconds=3)
    assert chosen is not None and chosen.source_id == "YT1"


def test_a_track_with_no_stated_length_takes_the_top_hit():
    """Nothing to match against: a zero would otherwise reject every candidate."""
    chosen = pick_candidate(wanted(1, 0), [candidate(7, 999_000)], tolerance_seconds=3)
    assert chosen is not None and chosen.source_id == "YT7"


def test_a_wrong_length_is_recorded_failed_and_nothing_is_filed(tmp_path: Path):
    result = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(1, 30_000)),
            download=download_arrived,
        ).fetch_one(wanted(1, 180), staging=tmp_path / "staging", library_root=tmp_path / "library")
    )
    assert result.ok is False
    assert "no audio within" in result.reason and "180s" in result.reason
    assert not list((tmp_path / "library").rglob("*.mp3")), "the wrong recording was not filed"


def test_the_fetched_file_lands_in_the_artist_album_layout(tmp_path: Path):
    """The wanted track's own metadata names the file, never the stream's title."""
    library = tmp_path / "library"
    result = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
        ).fetch_one(
            wanted(
                3,
                180,
                artist="Kali Zaythet",
                title="Don't Say You Love Me: 04",
                album="Re: Rewind",
            ),
            staging=tmp_path / "staging",
            library_root=library,
        )
    )
    assert result.ok, result.reason
    assert result.path is not None
    assert result.path.parent.name == "Re - Rewind", "colons become ' - '"
    assert result.path.parent.parent.name == "Kali Zaythet"
    assert result.path.name == "03 - Don't Say You Love Me - 04.mp3"
    assert result.path.parent.parent.parent.name == "music", "filed under the music root"
    assert result.source_id == "YT1" and result.duration_ms == 180_000


# ---------------------------------------------------------------------------
# 4.2 format and the binaries it depends on


def test_the_default_format_needs_no_ffmpeg(tmp_path: Path, monkeypatch):
    """`best` keeps the source's native audio, so ffmpeg stays optional."""
    monkeypatch.setattr("arr.importer.layout._find_ffmpeg", lambda: None)
    result = asyncio.run(
        Fetcher(
            cfg(music_format="best"),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
        ).fetch_one(wanted(1, 180), staging=tmp_path / "staging", library_root=tmp_path / "library")
    )
    assert result.ok, result.reason


def test_the_compressed_format_without_ffmpeg_is_the_actionable_error(tmp_path: Path, monkeypatch):
    """"320" is an ffmpeg job: say so before the stream arrives, not after."""
    monkeypatch.setattr("arr.importer.layout._find_ffmpeg", lambda: None)
    staging = tmp_path / "staging"
    fetcher = Fetcher(
        cfg(music_format="320"),
        candidates=found(candidate(1, 180_000)),
        download=download_arrived,
    )
    with pytest.raises(DependencyUnavailable) as raised:
        asyncio.run(
            fetcher.fetch_one(
                wanted(1, 180), staging=staging, library_root=tmp_path / "library"
            )
        )
    assert "ffmpeg" in raised.value.message and raised.value.hint
    assert not staging.exists() or not list(staging.rglob("*.mp3")), "nothing was fetched"


def test_a_missing_yt_dlp_names_the_binary_instead_of_a_stack_trace(tmp_path: Path, monkeypatch):
    """The audio source *is* the binary, so its absence is a sentence to read."""
    monkeypatch.setattr("arr.importer.layout._find_yt_dlp", lambda cfg=None: None)
    result = asyncio.run(
        Fetcher(cfg()).fetch_one(
            wanted(1, 180), staging=tmp_path / "staging", library_root=tmp_path / "library"
        )
    )
    assert result.ok is False
    assert "yt-dlp" in result.reason


# ---------------------------------------------------------------------------
# 4.3 per-track failure isolation


def test_one_unavailable_track_does_not_stop_the_batch(tmp_path: Path):
    library = tmp_path / "library"
    results = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found_by_id(*[candidate(i, 180_000) for i in range(1, 5)]),
            download=unavailable("YT3"),
            sleeper=recorder([]),  # pacing is not what this test is about
        ).fetch_batch(
            [wanted(i, 180) for i in range(1, 5)],
            staging=tmp_path / "staging",
            library_root=library,
        )
    )
    assert [r.ok for r in results] == [True, True, False, True], results
    assert "not available in this country" in results[2].reason
    assert results[2].path is None, "the failed track stays eligible, with its reason"
    assert len(list(library.rglob("*.mp3"))) == 3, "the batch still finished"


def test_a_track_that_raises_cannot_abort_its_siblings(tmp_path: Path):
    library = tmp_path / "library"

    async def explode(url: str, workdir: Path):
        if url.endswith("YT2"):
            raise RuntimeError("socket read timeout")
        return arrived(url, workdir)

    results = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found_by_id(*[candidate(i, 180_000) for i in range(1, 4)]),
            download=explode,
            sleeper=recorder([]),
        ).fetch_batch(
            [wanted(i, 180) for i in range(1, 4)],
            staging=tmp_path / "staging",
            library_root=library,
        )
    )
    assert [r.ok for r in results] == [True, False, True], results
    assert "socket read timeout" in results[1].reason
    assert len(list(library.rglob("*.mp3"))) == 2


# ---------------------------------------------------------------------------
# 4.4 two paces


def test_a_first_sweep_uses_the_backfill_delay_and_concurrency(tmp_path: Path):
    library = tmp_path / "library"
    delays: list[float] = []
    fetcher = Fetcher(
        cfg(),
        candidates=found_by_id(*[candidate(i, 180_000) for i in range(1, 5)]),
        download=slow_arrived(0.02),
        sleeper=recorder(delays),
    )
    asyncio.run(
        fetcher.fetch_batch(
            [wanted(i, 180) for i in range(1, 5)],
            staging=tmp_path / "staging",
            library_root=library,
            backfill=True,
        )
    )
    assert delays == [6.0, 12.0, 18.0], "tracks start music_backfill_delay_seconds apart"
    assert fetcher.peak_in_flight == 2, "no more than music_backfill_concurrency in flight"


def test_a_later_sweep_uses_the_steady_pace_one_at_a_time(tmp_path: Path):
    library = tmp_path / "library"
    delays: list[float] = []
    fetcher = Fetcher(
        cfg(),
        candidates=found_by_id(*[candidate(i, 180_000) for i in range(1, 4)]),
        download=slow_arrived(0.01),
        sleeper=recorder(delays),
    )
    asyncio.run(
        fetcher.fetch_batch(
            [wanted(i, 180) for i in range(1, 4)],
            staging=tmp_path / "staging",
            library_root=library,
            backfill=False,
        )
    )
    assert delays == [2.0, 4.0], "steady sweeps use music_delay_seconds"
    assert fetcher.peak_in_flight == 1, "a steady sweep never piles on the source"


def test_backfill_pacing_is_the_conservative_of_the_two():
    fetcher = Fetcher(cfg())
    backfill = fetcher.pacing(backfill=True)
    steady = fetcher.pacing(backfill=False)
    assert backfill[0] > steady[0], (backfill, steady)
    assert backfill[1] > steady[1] == 1


def test_an_empty_batch_fetches_nothing(tmp_path: Path):
    delays: list[float] = []
    fetcher = Fetcher(cfg(), download=download_arrived, sleeper=recorder(delays))
    fetched = asyncio.run(
        fetcher.fetch_batch([], staging=tmp_path / "s", library_root=tmp_path / "l")
    )
    assert fetched == []
    assert delays == []


def test_the_candidate_query_ignores_the_album():
    """The album is the most re-issue-prone part of a name, and it narrows a
    stream search to nothing more often than it sharpens it."""
    assert fch.candidate_query(wanted(1, 180)) == "Artist Track 1"


# ---------------------------------------------------------------------------
# 10.3 hearing a row before buying it


def cut_arrived(url: str, workdir: Path, *, out_stem: str, seconds: int):
    """A stub clip cut: the first seconds of one stream, under a name Onyx chose."""

    payload = workdir / f"{out_stem}.webm"
    payload.write_bytes(b"clip" * seconds)
    return True, "", payload


async def clip_arrived(url: str, workdir: Path, *, out_stem: str, seconds: int):
    return cut_arrived(url, workdir, out_stem=out_stem, seconds=seconds)


def test_a_preview_uses_the_candidate_the_download_would_pick(tmp_path: Path):
    """Same search, same duration tolerance.

    A preview of a different recording is worse than no preview: it sounds like
    a promise the library is not going to keep, and the point of a preview is
    answering "is this the version I want".
    """
    clip_dir = tmp_path / "downloads" / ".preview" / "music"
    fetcher = Fetcher(
        cfg(),
        candidates=found(candidate(9, 60_000), candidate(7, 180_000)),
        download=download_arrived,
        clip=clip_arrived,
    )
    preview = asyncio.run(fetcher.preview(wanted(1, 180), clip_dir=clip_dir))
    assert preview.ok, preview.reason
    assert preview.source_id == "YT7", "the closest length, exactly as fetch_one chooses"
    assert preview.seconds == 30, "short enough that a byte range is the ask"
    assert preview.path is not None and preview.path.parent == clip_dir
    assert preview.path.read_bytes().startswith(b"clip"), "the clip is the payload"
    # Nothing was filed: the library does not exist, let alone hold a
    # thirty-second fragment of a song the person has not bought yet.
    assert not (tmp_path / "downloads" / "music").exists()


def test_a_second_preview_of_the_same_recording_reuses_the_clip(tmp_path: Path):
    """One clip per recording, cached by the name Onyx gave it."""
    clip_dir = tmp_path / "preview"
    cut_urls: list[str] = []

    async def cut(url: str, workdir: Path, *, out_stem: str, seconds: int):
        cut_urls.append(url)
        return cut_arrived(url, workdir, out_stem=out_stem, seconds=seconds)

    fetcher = Fetcher(
        cfg(),
        candidates=found_by_id(*[candidate(i, 180_000) for i in range(1, 4)]),
        clip=cut,
    )
    first = asyncio.run(fetcher.preview(wanted(1, 180), clip_dir=clip_dir))
    second = asyncio.run(fetcher.preview(wanted(1, 180), clip_dir=clip_dir))
    assert first.ok and second.ok
    assert second.path == first.path, "the same file, not a second request"
    assert len(cut_urls) == 1, "a cached clip is the whole answer"


def test_a_refused_clip_is_a_reason_and_keeps_the_row_downloadable(tmp_path: Path):
    """A preview the source refuses costs that row's preview, nothing else."""
    clip_dir = tmp_path / "preview"

    async def cut_no(url: str, workdir: Path, *, out_stem: str, seconds: int):
        return False, "YouTube refused the request as a bot", None

    preview = asyncio.run(
        Fetcher(cfg(), candidates=found(candidate(1, 180_000)), clip=cut_no).preview(
            wanted(1, 180), clip_dir=clip_dir
        )
    )
    assert not preview.ok and preview.path is None
    assert "bot" in preview.reason


def test_a_preview_needs_a_candidate_within_the_tolerance(tmp_path: Path):
    """An unconfirmed recording cuts nothing: the reason is the answer."""
    clip_dir = tmp_path / "preview"
    cut_urls: list[str] = []

    async def cut(url: str, workdir: Path, *, out_stem: str, seconds: int):
        cut_urls.append(url)
        return cut_arrived(url, workdir, out_stem=out_stem, seconds=seconds)

    preview = asyncio.run(
        Fetcher(cfg(), candidates=found(candidate(1, 90_000)), clip=cut).preview(
            wanted(1, 180), clip_dir=clip_dir
        )
    )
    assert not preview.ok and "no audio within" in preview.reason
    assert cut_urls == [], "nothing is cut when the length does not confirm"
    assert not clip_dir.exists() or list(clip_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# 2.3 tagging before import; the final extension names the file


class RecordingTagger:
    """A tagger that records the track it was given and can rewrite the path."""

    def __init__(self, error: Exception | None = None, rewrite=None) -> None:
        self.calls: list[tuple[Path, MusicTrack, bytes, str]] = []
        self.error = error
        self.rewrite = rewrite

    def tag(self, path: Path, track: MusicTrack, artwork=None, artwork_mime="") -> Path:
        self.calls.append((path, track, artwork or b"", artwork_mime or ""))
        if self.error is not None:
            raise self.error
        return self.rewrite(path) if self.rewrite else path


class FakeLyrics:
    """A lyrics client with a scripted answer and a call log."""

    def __init__(self, text: str = "", error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[MusicTrack] = []

    async def fetch(self, track: MusicTrack) -> str:
        self.calls.append(track)
        if self.error is not None:
            raise self.error
        return self.text


def no_lyrics() -> FakeLyrics:
    return FakeLyrics("")


def jpeg_bytes() -> bytes:
    return b"\xff\xd8\xff" + b"a tiny JPEG"


def test_the_wanted_track_supplies_the_tags_not_the_youtube_candidate(tmp_path: Path):
    """The stream is a carrier; its own title must never become the file's identity."""
    wanted_track = wanted(
        1, 180, artist="Wanted Artist", title="Wanted Title", album="Wanted Album"
    )
    recorder = RecordingTagger()
    result = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
            tagger=recorder,
            lyrics=no_lyrics(),
        ).fetch_one(
            wanted_track,
            staging=tmp_path / "staging",
            library_root=tmp_path / "library",
        )
    )
    assert result.ok, result.reason
    assert len(recorder.calls) == 1
    tagged = recorder.calls[0][1]
    assert tagged is wanted_track
    assert (tagged.artist, tagged.title, tagged.album) == (
        "Wanted Artist",
        "Wanted Title",
        "Wanted Album",
    )
    assert tagged.artist != candidate(1, 180_000).artist


def test_the_wanted_tracks_own_cover_is_fetched_and_tagged(tmp_path: Path):
    urls: list[str] = []

    async def art(url: str, config):
        urls.append(url)
        return jpeg_bytes(), "image/jpeg"

    recorder = RecordingTagger()
    result = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
            tagger=recorder,
            artwork_fetcher=art,
            lyrics=no_lyrics(),
        ).fetch_one(
            wanted(1, 180, cover="https://img.test/own-cover.jpg"),
            staging=tmp_path / "staging",
            library_root=tmp_path / "library",
        )
    )
    assert result.ok, result.reason
    assert urls == ["https://img.test/own-cover.jpg"]
    assert recorder.calls[0][2:] == (jpeg_bytes(), "image/jpeg")


def test_no_cover_means_no_artwork_fetch_and_no_fallback(tmp_path: Path):
    urls: list[str] = []

    async def art(url: str, config):
        urls.append(url)
        return jpeg_bytes(), "image/jpeg"

    recorder = RecordingTagger()
    asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
            tagger=recorder,
            artwork_fetcher=art,
            lyrics=no_lyrics(),
        ).fetch_one(
            wanted(1, 180),
            staging=tmp_path / "staging",
            library_root=tmp_path / "library",
        )
    )
    assert urls == []
    assert recorder.calls[0][2] == b"", "no playlist cover is substituted"


def test_the_extension_after_tagging_chooses_the_destination(tmp_path: Path):
    """A remux from WebM to Ogg must be filed as .ogg, not as the old suffix."""
    library = tmp_path / "library"

    def to_ogg(path: Path) -> Path:
        out = path.with_suffix(".ogg")
        out.write_bytes(b"remuxed audio")
        return out

    result = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
            tagger=RecordingTagger(rewrite=to_ogg),
            lyrics=no_lyrics(),
        ).fetch_one(
            wanted(1, 180),
            staging=tmp_path / "staging",
            library_root=library,
        )
    )
    assert result.ok, result.reason
    assert result.path is not None and result.path.suffix == ".ogg"
    assert result.path.name == "01 - Track 1.ogg"
    assert list(library.rglob("*.mp3")) == [], "the pre-remux name was never imported"
    assert list(library.rglob("*.ogg")) == [result.path]


def test_playlist_tracks_use_the_artist_title_layout(tmp_path: Path):
    """Playlist files are flat and carry the artist; singles keep the album tree."""
    library = tmp_path / "library"
    result = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(3, 180_000)),
            download=download_arrived,
            tagger=RecordingTagger(),
            lyrics=no_lyrics(),
        ).fetch_one(
            wanted(3, 180, artist="AC/DC", title="Thunder: Struck", album="Back In Black"),
            staging=tmp_path / "staging",
            library_root=library,
            folder="Today's Top Hits",
        )
    )
    assert result.ok, result.reason
    assert result.path is not None
    assert result.path.parent.name == "Todays Top Hits"
    assert result.path.name == "ACDC - Thunder - Struck.mp3"
    assert "03 - " not in result.path.name, "playlist position is not a filename prefix"
    assert result.path.parent.parent.name == "music"


def test_a_single_track_still_uses_the_numbered_album_layout(tmp_path: Path):
    library = tmp_path / "library"
    result = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(3, 180_000)),
            download=download_arrived,
            tagger=RecordingTagger(),
            lyrics=no_lyrics(),
        ).fetch_one(
            wanted(3, 180, artist="AC/DC", title="Thunder: Struck", album="Back In Black"),
            staging=tmp_path / "staging",
            library_root=library,
        )
    )
    assert result.ok, result.reason
    assert result.path is not None and result.path.name == "03 - Thunder - Struck.mp3"
    assert result.path.parent.name == "Back In Black"
    assert result.path.parent.parent.name == "ACDC"


def test_a_tagging_failure_is_isolated_and_imports_nothing(tmp_path: Path):
    library = tmp_path / "library"

    class SelectiveTagger:
        def __init__(self) -> None:
            self.tagged: list[MusicTrack] = []

        def tag(self, path: Path, track: MusicTrack, artwork=None, artwork_mime="") -> Path:
            self.tagged.append(track)
            if track.source_id == "D2":
                raise TrackUnavailable("no supported tagging path")
            return path

    results = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found_by_id(*[candidate(i, 180_000) for i in range(1, 4)]),
            download=download_arrived,
            tagger=SelectiveTagger(),
            lyrics=no_lyrics(),
            sleeper=recorder([]),
        ).fetch_batch(
            [wanted(i, 180) for i in range(1, 4)],
            staging=tmp_path / "staging",
            library_root=library,
        )
    )
    assert [r.ok for r in results] == [True, False, True], results
    assert "no supported tagging path" in results[1].reason
    assert results[1].path is None
    assert len(list(library.rglob("*.mp3"))) == 2


def test_an_untaggable_container_without_ffmpeg_is_never_imported(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr("arr.importer.layout._find_ffmpeg", lambda: None)

    async def webm_arrived(url: str, workdir: Path):
        payload = workdir / f"{url.rsplit('=', 1)[-1]}.webm"
        payload.write_bytes(b"fake webm audio")
        return True, "", payload

    library = tmp_path / "library"
    result = asyncio.run(
        Fetcher(
            cfg(music_format="best"),
            candidates=found(candidate(1, 180_000)),
            download=webm_arrived,
            lyrics=no_lyrics(),
        ).fetch_one(
            wanted(1, 180),
            staging=tmp_path / "staging",
            library_root=library,
        )
    )
    assert not result.ok and result.path is None
    assert "ffmpeg" in result.reason
    assert list(library.rglob("*")) == [], "an untagged file is not filed"


def test_best_keeps_the_native_container_without_touching_ffmpeg(tmp_path: Path):
    calls: list[list[str]] = []

    def runner(args):
        calls.append(list(args))
        return 0, b"", b""

    result = asyncio.run(
        Fetcher(
            cfg(music_format="best"),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
            tagger=Tagger(cfg(), runner=runner),
            lyrics=no_lyrics(),
        ).fetch_one(
            wanted(1, 180),
            staging=tmp_path / "staging",
            library_root=tmp_path / "library",
        )
    )
    assert result.ok, result.reason
    assert result.path is not None and result.path.suffix == ".mp3"
    assert calls == [], "`best` never re-encodes or remuxes a taggable stream"


def test_320_keeps_the_mp3_path_when_ffmpeg_is_available(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("arr.importer.layout._find_ffmpeg", lambda: "ffmpeg")
    result = asyncio.run(
        Fetcher(
            cfg(music_format="320"),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
            tagger=RecordingTagger(),
            lyrics=no_lyrics(),
        ).fetch_one(
            wanted(1, 180),
            staging=tmp_path / "staging",
            library_root=tmp_path / "library",
        )
    )
    assert result.ok, result.reason
    assert result.path is not None and result.path.suffix == ".mp3"


# ---------------------------------------------------------------------------
# 3.2 lyrics sidecars after import


def test_a_sidecar_is_written_beside_the_imported_track(tmp_path: Path):
    lyrics = FakeLyrics("[00:01.00]the first line")
    result = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
            tagger=RecordingTagger(),
            lyrics=lyrics,
        ).fetch_one(
            wanted(1, 180),
            staging=tmp_path / "staging",
            library_root=tmp_path / "library",
        )
    )
    assert result.ok and result.path is not None
    sidecar = result.path.with_suffix(".lrc")
    assert sidecar.exists()
    assert sidecar.read_text(encoding="utf-8").strip() == "[00:01.00]the first line"
    assert lyrics.calls and lyrics.calls[0].source_id == "D1"


def test_missing_or_failed_lyrics_leave_the_download_successful(tmp_path: Path):
    for lyrics in (FakeLyrics(""), FakeLyrics(error=RuntimeError("LRCLIB is down"))):
        library = tmp_path / "library"
        result = asyncio.run(
            Fetcher(
                cfg(),
                candidates=found(candidate(1, 180_000)),
                download=download_arrived,
                tagger=RecordingTagger(),
                lyrics=lyrics,
            ).fetch_one(
                wanted(1, 180),
                staging=tmp_path / "staging",
                library_root=library,
            )
        )
        assert result.ok, result.reason
        assert list(library.rglob("*.lrc")) == []


def test_a_failed_sidecar_write_does_not_fail_the_audio(tmp_path: Path, monkeypatch):
    def cannot_write(*args, **kwargs):
        raise OSError("read-only library")

    monkeypatch.setattr("arr.music.fetcher.write_sidecar", cannot_write)
    result = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
            tagger=RecordingTagger(),
            lyrics=FakeLyrics("words"),
        ).fetch_one(
            wanted(1, 180),
            staging=tmp_path / "staging",
            library_root=tmp_path / "library",
        )
    )
    assert result.ok and result.path is not None and result.path.exists()


def test_lyrics_requests_are_serialized_across_a_batch(tmp_path: Path):
    class TrackingLyrics:
        def __init__(self) -> None:
            self.active = 0
            self.peak = 0

        async def fetch(self, track: MusicTrack) -> str:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            return ""

    lyrics = TrackingLyrics()
    results = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found_by_id(*[candidate(i, 180_000) for i in range(1, 4)]),
            download=download_arrived,
            tagger=RecordingTagger(),
            lyrics=lyrics,
            sleeper=recorder([]),
        ).fetch_batch(
            [wanted(i, 180) for i in range(1, 4)],
            staging=tmp_path / "staging",
            library_root=tmp_path / "library",
            backfill=True,
        )
    )
    assert all(r.ok for r in results), results
    assert lyrics.peak == 1, "one LRCLIB request at a time, even at backfill concurrency"


# ---------------------------------------------------------------------------
# polish-music-queue-and-playlists 1.2: per-track progress callbacks
#
# ``fetch_batch`` may be handed ``on_start`` / ``on_finish`` observers so a live
# view can stream a track's state as it runs.  They must fire for every track â€”
# including one that fails â€” and never change the batch's outcome.


def test_fetch_batch_announces_each_track_as_it_starts_and_settles(tmp_path: Path):
    starts: list[tuple[int, str]] = []
    finishes: list[tuple[int, str, bool]] = []

    def on_start(index: int, track: MusicTrack) -> None:
        starts.append((index, track.title))

    def on_finish(index: int, track: MusicTrack, result) -> None:
        finishes.append((index, track.title, result.ok))

    fetcher = Fetcher(
        cfg(),
        candidates=found(candidate(1, 180_000)),
        download=download_arrived,
    )
    results = asyncio.run(
        fetcher.fetch_batch(
            [wanted(1), wanted(2)],
            staging=tmp_path / "s",
            library_root=tmp_path / "l",
            on_start=on_start,
            on_finish=on_finish,
        )
    )
    assert len(results) == 2 and all(r.ok for r in results)
    # Every track announced its start and settled with a result, in batch order.
    assert sorted(starts) == [(0, "Track 1"), (1, "Track 2")]
    assert sorted(finishes) == [(0, "Track 1", True), (1, "Track 2", True)]


def test_a_track_that_cannot_be_matched_still_reports_its_failure(tmp_path: Path):
    seen: list[tuple[int, bool, str]] = []

    def on_finish(index: int, track: MusicTrack, result) -> None:
        seen.append((index, result.ok, result.reason))

    fetcher = Fetcher(
        cfg(),
        # A 30s candidate cannot stand in for a 180s track: no match, no download.
        candidates=found(candidate(1, 30_000)),
        download=download_arrived,
    )
    results = asyncio.run(
        fetcher.fetch_batch(
            [wanted(1)],
            staging=tmp_path / "s",
            library_root=tmp_path / "l",
            on_finish=on_finish,
        )
    )
    assert results[0].ok is False
    assert seen and seen[0][0] == 0 and seen[0][1] is False
    assert "no audio within" in seen[0][2]


def test_callbacks_are_optional_and_async_observers_are_awaited(tmp_path: Path):
    order: list[str] = []

    async def on_start(index: int, track: MusicTrack) -> None:
        order.append(f"start:{track.title}")

    async def on_finish(index: int, track: MusicTrack, result) -> None:
        order.append(f"finish:{track.title}:{result.ok}")

    fetcher = Fetcher(
        cfg(),
        candidates=found(candidate(1, 180_000)),
        download=download_arrived,
    )
    results = asyncio.run(
        fetcher.fetch_batch(
            [wanted(1)],
            staging=tmp_path / "s",
            library_root=tmp_path / "l",
            on_start=on_start,
            on_finish=on_finish,
        )
    )
    assert results[0].ok is True
    # An async observer is awaited, so the batch never races ahead of it.
    assert order == ["start:Track 1", "finish:Track 1:True"]
    # With no callbacks at all the batch is unchanged.
    plain = asyncio.run(
        Fetcher(
            cfg(),
            candidates=found(candidate(1, 180_000)),
            download=download_arrived,
        ).fetch_batch(
            [wanted(1)], staging=tmp_path / "s2", library_root=tmp_path / "l2"
        )
    )
    assert plain[0].ok is True
