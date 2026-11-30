"""Best-effort LRCLIB sidecars.

Lyrics are a companion, not part of the audio: a missing match, an
instrumental, a rate limit or a timeout all mean "no sidecar" and nothing
else.  LRCLIB asks its users to request sequentially, so requests are paced
and serialized by the fetcher; the client itself adds the 300 ms spacing
between consecutive calls.

The HTTP session is injectable, which keeps the whole module testable with a
fake that returns ``httpx.Response`` objects — no network, no fixture files.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx

from ..config.settings import Config
from ..core.models import MusicTrack

__all__ = ["LyricsClient", "write_sidecar"]

LRCLIB_API = "https://lrclib.net/api/get"
USER_AGENT = "Onyx/1.0 (keyless music discovery; LRCLIB lyrics sidecars)"
REQUEST_SPACING_SECONDS = 0.3
RETRY_AFTER_CAP_SECONDS = 5.0
REQUEST_TIMEOUT_SECONDS = 10.0


def _retry_after(response: httpx.Response) -> float:
    """A bounded wait from Retry-After; a malformed header is one second."""
    raw = response.headers.get("retry-after", "")
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return 1.0
    return max(0.0, min(seconds, RETRY_AFTER_CAP_SECONDS))


class LyricsClient:
    """Look up one track's lyrics at LRCLIB, preferring synced over plain."""

    def __init__(
        self,
        cfg: Config | None = None,
        *,
        client: Any | None = None,
        sleeper: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.cfg = cfg
        self._client = client
        self.sleep = sleeper or asyncio.sleep
        self._requested = False

    async def fetch(self, track: MusicTrack) -> str:
        """Matching lyrics text, or ``""`` for every kind of failure."""
        params = {
            "track_name": track.title or "",
            "artist_name": track.artist or "",
            "album_name": track.album or "",
        }
        if track.duration_ms:
            params["duration"] = str(round(track.duration_ms / 1000))
        retry_waited = False
        try:
            for attempt in range(2):
                # A Retry-After wait already spaces the next request; only
                # add the ordinary 300 ms when the last call was not throttled.
                if self._requested and not retry_waited:
                    await self.sleep(REQUEST_SPACING_SECONDS)
                retry_waited = False
                self._requested = True
                response = await self._get(params)
                if response is None or response.status_code == 404:
                    return ""
                if response.status_code in (429, 503):
                    if attempt:
                        return ""
                    await self.sleep(_retry_after(response))
                    retry_waited = True
                    continue
                if not 200 <= response.status_code < 300:
                    return ""
                try:
                    payload = response.json()
                except Exception:
                    return ""
                if not isinstance(payload, dict) or payload.get("instrumental"):
                    return ""
                text = payload.get("syncedLyrics") or payload.get("plainLyrics") or ""
                return str(text).strip()
        except Exception:
            return ""
        return ""

    async def _get(self, params: dict[str, str]) -> httpx.Response | None:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        try:
            if self._client is not None:
                return await self._client.get(
                    LRCLIB_API, params=params, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS
                )
            async with httpx.AsyncClient() as client:
                return await client.get(
                    LRCLIB_API, params=params, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS
                )
        except Exception:
            return None


def write_sidecar(audio_path: Path, lyrics: str) -> Path | None:
    """Write ``<audio stem>.lrc`` beside an imported track, never an empty one."""
    text = (lyrics or "").strip()
    if not text:
        return None
    sidecar = Path(audio_path).with_suffix(".lrc")
    try:
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text(text + "\n", encoding="utf-8")
    except Exception:
        return None
    return sidecar
