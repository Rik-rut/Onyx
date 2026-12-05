"""Errors raised by the music section.

Music never touches Transmission, so these stay separate from
:mod:`arr.transmission.errors` even though ``DependencyUnavailable`` mirrors
that daemon-missing shape: a missing external binary is reported with an
actionable hint instead of a stack trace.
"""

from __future__ import annotations


class MusicError(Exception):
    """Base class for music failures; carries an optional actionable hint.

    ``message`` is the sentence meant for a person, kept separate from
    ``str(exc)`` because the source-prefixed form is for logs, and the bare
    sentence is what a view shows next to a failed row.
    """

    hint: str = ""
    message: str = ""


class DependencyUnavailable(MusicError):
    """An external binary the music section needs is not installed."""

    def __init__(self, msg: str, binary: str = "yt-dlp", hint: str = "") -> None:
        super().__init__(msg)
        self.message = msg
        self.binary = binary
        self.hint = hint or (
            f"Install {binary} so it is on PATH, or point the `{binary}_binary` "
            "setting in config.toml at the executable."
        )


class MusicSourceError(MusicError):
    """A keyless source (Spotify embed, Deezer API) failed or answered oddly.

    Source failures are isolated: the section renders the sources that answered
    and contributes nothing for the failed one.
    """

    def __init__(self, source: str, msg: str = "") -> None:
        super().__init__(f"{source}: {msg}" if msg else source)
        self.source = source
        self.message = msg or source


class TrackUnavailable(MusicError):
    """One track of a batch could not be fetched; the batch keeps going.

    The reason is recorded on the watch's track row so the track stays eligible
    for a later attempt.
    """

    def __init__(self, msg: str, reason: str = "") -> None:
        super().__init__(msg)
        self.reason = reason or msg
