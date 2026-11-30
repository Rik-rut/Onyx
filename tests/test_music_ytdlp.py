"""The yt-dlp fetch itself: what a clean exit means when the file is already there.

Covers task 11.1 of add-music-section.  yt-dlp exits zero without
re-downloading when the output file already exists, so a retry of a recording
whose earlier attempt already wrote its staging file must reuse that file —
not read as "reported success but left no file", which is what a person met
when re-downloading a track that was already on disk.
"""

import asyncio
from pathlib import Path

from arr.config.settings import DEFAULTS, Config
from arr.music import ytdlp


def cfg() -> Config:
    return Config(values=dict(DEFAULTS))


class _CleanExit:
    """A yt-dlp run that did whatever it does and said nothing more."""

    returncode = 0
    stdout = ""
    stderr = ""


def _stub_clean_exit(monkeypatch, on_run=None):
    """Point fetch_audio's subprocess at a clean exit.

    ``on_run`` runs before the exit, for the case under test where yt-dlp
    *does* write something.
    """

    async def fake_run(config, args, timeout=0):
        if on_run is not None:
            on_run()
        return _CleanExit()

    monkeypatch.setattr("arr.music.ytdlp.run", fake_run)


def test_a_retry_reuses_the_staging_file_the_earlier_attempt_wrote(tmp_path: Path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    existing = staging / "vid1.m4a"
    existing.write_bytes(b"audio")
    _stub_clean_exit(monkeypatch)

    ok, error, payload = asyncio.run(
        ytdlp.fetch_audio(cfg(), "https://www.youtube.com/watch?v=vid1", staging, track_id="vid1")
    )

    assert ok is True
    assert error == ""
    assert payload == existing, "the earlier attempt's file is the payload"


def test_a_retry_without_a_known_id_still_reports_the_missing_file(tmp_path: Path, monkeypatch):
    """No id means Onyx cannot tell a skip from a vanish, so it still says so."""
    staging = tmp_path / "staging"
    staging.mkdir()
    _stub_clean_exit(monkeypatch)

    ok, error, payload = asyncio.run(
        ytdlp.fetch_audio(cfg(), "https://www.youtube.com/watch?v=vid2", staging)
    )

    assert ok is False
    assert payload is None
    assert "left no file" in error


def test_a_fresh_download_beats_the_reuse(tmp_path: Path, monkeypatch):
    """The reuse only kicks in when nothing new appeared."""
    staging = tmp_path / "staging"
    staging.mkdir()
    stale = staging / "vid4.mp3"
    stale.write_bytes(b"old")

    def on_run():
        (staging / "vid4.m4a").write_bytes(b"fresh")

    _stub_clean_exit(monkeypatch, on_run=on_run)

    ok, error, payload = asyncio.run(
        ytdlp.fetch_audio(cfg(), "https://www.youtube.com/watch?v=vid4", staging, track_id="vid4")
    )

    assert ok is True
    assert payload == staging / "vid4.m4a", "the fresh file, not the stale one"


def test_the_reuse_ignores_partial_and_temporary_files(tmp_path: Path, monkeypatch):
    """A .part or .ytdl is a download that never finished; it is not the payload."""
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "vid5.m4a.part").write_bytes(b"half")
    (staging / "vid5.ytdl").write_bytes(b"cookie jar")
    _stub_clean_exit(monkeypatch)

    ok, error, payload = asyncio.run(
        ytdlp.fetch_audio(cfg(), "https://www.youtube.com/watch?v=vid5", staging, track_id="vid5")
    )

    assert ok is False
    assert payload is None
    assert "left no file" in error
