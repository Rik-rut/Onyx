"""LRCLIB lookup and `.lrc` sidecars, entirely offline.

The HTTP session and the sleeper are both injected: a fake answers with
``httpx.Response`` objects and a recorder collects the pace.  Nothing here
resolves lrclib.net or writes outside tmp_path.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from arr.config.settings import DEFAULTS, Config
from arr.core.models import MusicTrack
from arr.music.lyrics import LRCLIB_API, LyricsClient, write_sidecar


def cfg() -> Config:
    return Config(values=dict(DEFAULTS))


def track(**over) -> MusicTrack:
    values = dict(
        source_id="D1",
        artist="Wanted Artist",
        title="Wanted Title",
        album="Wanted Album",
        duration_ms=181_000,
    )
    values.update(over)
    return MusicTrack(**values)


def response(status: int, payload=None, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        json=payload if payload is not None else {},
        headers=headers or {},
        request=httpx.Request("GET", LRCLIB_API),
    )


class FakeClient:
    """An async HTTP client with scripted answers and a call log."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, dict, dict]] = []

    async def get(self, url, *, params, headers, timeout):
        self.calls.append((url, dict(params), dict(headers)))
        answer = self.answers.pop(0) if self.answers else response(404)
        if isinstance(answer, Exception):
            raise answer
        return answer


def recorder() -> tuple[list[float], object]:
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(round(seconds, 4))

    return delays, sleep


def run(client: FakeClient, sleeper, wanted: MusicTrack | None = None) -> str:
    return asyncio.run(
        LyricsClient(cfg(), client=client, sleeper=sleeper).fetch(wanted or track())
    )


# ---------------------------------------------------------------------------
# 3.1 matching and selection


def test_synced_lyrics_win_over_plain():
    delays, sleep = recorder()
    client = FakeClient(
        response(
            200,
            {
                "syncedLyrics": "[00:01.00]synced line",
                "plainLyrics": "plain line",
                "instrumental": False,
            },
        )
    )
    assert run(client, sleep) == "[00:01.00]synced line"


def test_plain_lyrics_are_the_fallback():
    delays, sleep = recorder()
    client = FakeClient(response(200, {"syncedLyrics": "", "plainLyrics": "plain line"}))
    assert run(client, sleep) == "plain line"


def test_a_structured_signature_and_user_agent_are_sent():
    delays, sleep = recorder()
    client = FakeClient(response(200, {"plainLyrics": "words"}))
    run(client, sleep)
    url, params, headers = client.calls[0]
    assert url == LRCLIB_API
    assert params == {
        "track_name": "Wanted Title",
        "artist_name": "Wanted Artist",
        "album_name": "Wanted Album",
        "duration": "181",
    }
    assert "Onyx" in headers["User-Agent"]


def test_no_duration_is_not_sent_as_zero():
    delays, sleep = recorder()
    client = FakeClient(response(200, {"plainLyrics": "words"}))
    run(client, sleep, track(duration_ms=0))
    assert "duration" not in client.calls[0][1]


def test_404_instrumental_and_empty_all_mean_no_lyrics():
    for answer in (
        response(404),
        response(200, {"instrumental": True, "plainLyrics": "should be ignored"}),
        response(200, {"syncedLyrics": "", "plainLyrics": "   "}),
    ):
        delays, sleep = recorder()
        assert run(FakeClient(answer), sleep) == ""


def test_a_timeout_returns_no_lyrics():
    delays, sleep = recorder()
    client = FakeClient(httpx.TimeoutException("lrclib is slow"))
    assert run(client, sleep) == ""


def test_a_server_error_returns_no_lyrics():
    delays, sleep = recorder()
    assert run(FakeClient(response(500)), sleep) == ""


# ---------------------------------------------------------------------------
# 3.1 throttling and pacing


def test_429_with_retry_after_is_retried_once_then_answered():
    delays, sleep = recorder()
    client = FakeClient(
        response(429, headers={"retry-after": "2"}),
        response(200, {"syncedLyrics": "[00:01.00]late but found"}),
    )
    assert run(client, sleep) == "[00:01.00]late but found"
    assert len(client.calls) == 2
    assert delays == [2.0], "Retry-After replaces the ordinary spacing"


def test_retry_after_is_capped_to_a_few_seconds():
    delays, sleep = recorder()
    client = FakeClient(
        response(503, headers={"retry-after": "600"}),
        response(200, {"plainLyrics": "found"}),
    )
    assert run(client, sleep) == "found"
    assert delays == [5.0]


def test_a_malformed_retry_after_is_one_second():
    delays, sleep = recorder()
    client = FakeClient(
        response(429, headers={"retry-after": "soon"}),
        response(200, {"plainLyrics": "found"}),
    )
    assert run(client, sleep) == "found"
    assert delays == [1.0]


def test_persistent_throttling_returns_no_lyrics():
    delays, sleep = recorder()
    client = FakeClient(response(503), response(503))
    assert run(client, sleep) == ""
    assert len(client.calls) == 2


def test_requests_are_spaced_by_300ms():
    delays, sleep = recorder()
    answers = FakeClient(
        response(200, {"plainLyrics": "one"}), response(200, {"plainLyrics": "two"})
    )
    client = LyricsClient(cfg(), client=answers, sleeper=sleep)
    assert asyncio.run(client.fetch(track())) == "one"
    assert asyncio.run(client.fetch(track())) == "two"
    assert delays == [0.3]


# ---------------------------------------------------------------------------
# 3.2 sidecars


def test_sidecar_uses_the_audio_stem_and_never_an_empty_file(tmp_path: Path):
    audio = tmp_path / "music" / "Wanted Artist - Wanted Title.mp3"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"audio")
    sidecar = write_sidecar(audio, "[00:01.00]a line\n")
    assert sidecar == audio.with_suffix(".lrc")
    assert sidecar is not None and sidecar.read_text(encoding="utf-8").strip() == "[00:01.00]a line"
    assert write_sidecar(audio, "   ") is None
    assert not audio.with_suffix(".lrc").read_text(encoding="utf-8").startswith("   ")


def test_a_failed_sidecar_write_returns_none(tmp_path: Path, monkeypatch):
    def cannot_write(self, *args, **kwargs):
        raise OSError("read-only library")

    monkeypatch.setattr(Path, "write_text", cannot_write)
    audio = tmp_path / "song.flac"
    assert write_sidecar(audio, "words") is None


@pytest.mark.parametrize("suffix", [".mp3", ".m4a", ".flac", ".opus", ".ogg"])
def test_sidecar_suffix_is_independent_of_the_audio_format(tmp_path: Path, suffix: str):
    audio = tmp_path / f"song{suffix}"
    sidecar = write_sidecar(audio, "words")
    assert sidecar == tmp_path / "song.lrc"
