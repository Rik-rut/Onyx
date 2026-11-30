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
from arr.music.errors import DependencyUnavailable
from arr.music.fetcher import Fetcher, pick_candidate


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
