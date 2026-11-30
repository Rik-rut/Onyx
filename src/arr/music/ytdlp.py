"""The ``yt-dlp`` binary: how Onyx drives it, and what it gives back.

Like Transmission and ffmpeg, yt-dlp is an external program resolved at run
time (``bin/`` next to the repo, then PATH, then a configured override), never
a Python dependency.  Everything here is a subprocess call: a *flat* read that
lists a playlist or a search without touching a stream, and the audio fetch
itself.  A missing binary raises :class:`arr.music.errors.DependencyUnavailable`
naming it, which the web layer turns into a plain sentence.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

from ..config.settings import Config
from ..importer.layout import require_yt_dlp
from .errors import DependencyUnavailable, TrackUnavailable

__all__ = ["flat_entries", "fetch_audio", "fetch_clip", "stream_probe", "binary"]

# A single yt-dlp call should never hang a request for longer than this.
YTDLP_TIMEOUT = 240.0

# How much of a recording a preview plays. Long enough to tell one version of a
# song from another, short enough that a byte range, not the file, is the ask.
PREVIEW_SECONDS = 30


def binary(cfg: Config) -> str:
    """Resolve the executable, naming it in the error when it is absent."""
    return require_yt_dlp(cfg)


def _run_sync(exe: str, args: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(
        [exe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


async def run(
    cfg: Config, args: list[str], timeout: float = YTDLP_TIMEOUT
) -> subprocess.CompletedProcess:
    """Run one yt-dlp call off the event loop.

    Raises :class:`DependencyUnavailable` when the binary is missing and
    :class:`TrackUnavailable` when it ran too long, so a wedged YouTube never
    holds up a watch sweep.
    """
    try:
        exe = binary(cfg)
    except DependencyUnavailable:
        raise
    try:
        return await asyncio.to_thread(_run_sync, exe, args, timeout)
    except FileNotFoundError:
        raise DependencyUnavailable(
            f"the yt-dlp binary at {exe!r} could not be run", binary="yt-dlp",
            hint="check the path, or clear music.yt_dlp_binary to search PATH again",
        ) from None
    except subprocess.TimeoutExpired:
        raise TrackUnavailable(
            "yt-dlp timed out on this track", reason="stream blocked or offline"
        ) from None


# ---------------------------------------------------------------------------
# flat reads: list a playlist / a search without downloading anything


FLAT_ARGS = ["--skip-download", "--flat-playlist", "-J", "--no-warnings"]


def _entries_of(payload: str) -> list[dict]:
    """Read yt-dlp's JSON envelope.

    A playlist gives ``{"entries": [...]}``; a single video gives the item
    itself.  Anything that is not JSON (a warning banner, an empty stdout)
    reads as "no entries" rather than an error.
    """
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, ValueError):
        return []
    if isinstance(data, dict):
        entries = data.get("entries")
        if isinstance(entries, list):
            return [e for e in entries if isinstance(e, dict)]
        return [data] if data.get("id") else []
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


async def flat_entries(
    cfg: Config, target: str, limit: int = 0, timeout: float = 90.0
) -> list[dict]:
    """List a YouTube Music playlist or a ``ytsearch`` query.

    ``target`` is a URL or a search spec like ``ytsearch12:<query>``.  Entries
    carry ``id``, ``title``, ``duration`` (seconds), ``channel`` and thumbnails
    — enough to match a duration without reading a single stream.
    """
    args = [*FLAT_ARGS, "--playlist-end", str(max(1, limit or 50)), target]
    proc = await run(cfg, args, timeout=timeout)
    if proc.returncode != 0 and not proc.stdout.strip():
        return []
    return _entries_of(proc.stdout)


# ---------------------------------------------------------------------------
# the audio itself


BOT_BLOCKED = ("sign in to confirm", "confirm you're not a bot", "age-restricted")


def _cookie_args(cfg: Config) -> list[str]:
    """Cookies recover a signed-in session when YouTube bot-blocks Onyx.

    The key is ``cookies_file``: the one the config template and the README
    document, and the one a person looks for when the bot-block message names
    it.
    """
    path = (cfg.get("cookies_file") or "").strip()
    if path and Path(path).expanduser().is_file():
        return ["--cookies", str(Path(path).expanduser())]
    return []


def _format_args(cfg: Config) -> list[str]:
    """``best`` takes the best stream of any kind; ``320`` normalizes to 320k mp3."""
    if (cfg.get("music_format") or "best").strip().lower() == "320":
        # --audio-format needs ffmpeg, which the caller has already required.
        return ["-f", "bestaudio/best", "--audio-format", "mp3", "--audio-quality", "320K"]
    return ["-f", "bestaudio/best"]


async def fetch_audio(
    cfg: Config,
    url: str,
    workdir: Path,
    *,
    out_name: str = "%(id)s.%(ext)s",
    to_mp3: bool = False,
    timeout: float = YTDLP_TIMEOUT,
    track_id: str = "",
) -> tuple[bool, str, Path | None]:
    """Fetch one track's audio into ``workdir``.

    Returns ``(ok, error, file)``: yt-dlp writes into a directory Onyx owns,
    so the payload is whatever appears there rather than something Onyx has
    to name.  ``error`` names the cause when nothing came down.

    The output template names the file after the recording's own id (``%(id)s``)
    — the same value passed as ``track_id`` — so every track in a batch writes
    its own staging file and a concurrent fetch of another track cannot be
    mistaken for this one's payload.  The old ``%(track_id)s`` template
    rendered as ``NA.<ext>`` for YouTube Music streams, where that field is
    not filled in, so a shared staging folder filled with one name and every
    later track read as "already downloaded".  When ``track_id`` is given, a
    clean exit that left no *new* file reuses an earlier attempt's file
    instead of failing: yt-dlp exits zero when the target already exists
    rather than re-downloading it, so a retry of the same recording would
    otherwise read as "success, no file".
    """
    workdir.mkdir(parents=True, exist_ok=True)
    # A leftover NA.* file from the old output template would otherwise be
    # read as "the file is already there" and block the download: delete it
    # before the fetch, so the fresh-file check only sees what this run wrote.
    for stale in workdir.glob("NA.*"):
        if stale.is_file():
            stale.unlink()
    before = {p.name for p in workdir.iterdir()}
    args = [
        "--no-playlist",
        "--no-warnings",
        "--no-progress",
        "--newline",
        "--socket-timeout",
        "20",
        "--retries",
        "2",
        "--paths",
        str(workdir),
        "--output",
        out_name,
        *_format_args(cfg),
        *(["--audio-format", "mp3"] if to_mp3 else []),
        *_cookie_args(cfg),
        url,
    ]
    try:
        proc = await run(cfg, args, timeout=timeout)
    except TrackUnavailable as exc:
        return False, str(exc), None
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        lowered = stderr.lower()
        if any(marker in lowered for marker in BOT_BLOCKED):
            return (
                False,
                "YouTube refused the request as a bot; set cookies_file "
                "to a Netscape cookies file from a signed-in session",
                None,
            )
        if "unsupported url" in lowered:
            return False, "yt-dlp has no extractor for this link", None
        if "is not a video" in lowered or "unable to download" in lowered:
            return False, "the stream could not be downloaded", None
        return False, (stderr.splitlines()[-1] if stderr else "yt-dlp failed"), None
    fresh = [
        p
        for p in workdir.iterdir()
        if p.is_file() and p.name not in before and p.suffix.lower() not in {".part", ".ytdl"}
    ]
    if not fresh:
        # A clean exit that left no new file is not always a failure: yt-dlp
        # exits zero when the output already exists, so a retry of the same
        # recording finds the earlier attempt's file.  When we know the
        # recording's id, that file *is* the payload.
        if track_id:
            existing = [
                p
                for p in workdir.iterdir()
                if p.is_file()
                and p.stem == track_id
                and p.suffix.lower() not in {".part", ".ytdl"}
            ]
            if existing:
                return True, "", max(existing, key=lambda p: p.stat().st_mtime)
        return False, "yt-dlp reported success but left no file", None
    return True, "", max(fresh, key=lambda p: p.stat().st_mtime)


async def fetch_clip(
    cfg: Config,
    url: str,
    workdir: Path,
    *,
    out_name: str = "%(track_id)s.%(ext)s",
    seconds: int = PREVIEW_SECONDS,
    timeout: float = 120.0,
) -> tuple[bool, str, Path | None]:
    """Cut the first ``seconds`` of one stream, for a preview a person can hear.

    A section that starts at zero is the fast path: yt-dlp asks the CDN for a
    byte range instead of pulling the whole recording, which is what makes a
    preview cheap enough to offer on a row.  The name is Onyx's own, so the
    same clip can be reused without asking the source twice.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in workdir.iterdir()}
    args = [
        "--no-playlist",
        "--no-warnings",
        "--no-progress",
        "--newline",
        "--socket-timeout",
        "20",
        "--retries",
        "2",
        "--force-overwrites",
        "--paths",
        str(workdir),
        "--output",
        out_name,
        "--download-sections",
        f"*0:00-{seconds // 60:02d}:{seconds % 60:02d}",
        *_format_args(cfg),
        *_cookie_args(cfg),
        url,
    ]
    try:
        proc = await run(cfg, args, timeout=timeout)
    except TrackUnavailable as exc:
        return False, str(exc), None
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        lowered = stderr.lower()
        if any(marker in lowered for marker in BOT_BLOCKED):
            return (
                False,
                "YouTube refused the request as a bot; set cookies_file "
                "to a Netscape cookies file from a signed-in session",
                None,
            )
        return False, (stderr.splitlines()[-1] if stderr else "yt-dlp failed"), None
    fresh = [
        p
        for p in workdir.iterdir()
        if p.is_file() and p.name not in before and p.suffix.lower() not in {".part", ".ytdl"}
    ]
    if not fresh:
        return False, "yt-dlp reported success but left no clip", None
    return True, "", max(fresh, key=lambda p: p.stat().st_mtime)


async def stream_probe(cfg: Config, url: str, timeout: float = 60.0) -> dict[str, Any]:
    """Read one stream's metadata without downloading it.

    Used to confirm a candidate is really audio of the length the source
    claimed.  An empty dict means "could not look", which is not a verdict.
    """
    args = ["--skip-download", "--no-playlist", "--no-warnings", "-J", url]
    proc = await run(cfg, args, timeout=timeout)
    if proc.returncode != 0:
        return {}
    entries = _entries_of(proc.stdout)
    return entries[0] if entries else {}
