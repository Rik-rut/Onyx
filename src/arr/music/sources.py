"""Keyless music sources: Spotify's embed page, Deezer's API, YouTube Music.

No keys, no accounts, no login.  Spotify's authenticated API answers 401 without a
token, so Onyx reads Spotify's public **embed** page instead; Deezer answers on its
public JSON API; YouTube Music is read through the yt-dlp binary.  Every reader
returns :class:`arr.core.models.MusicPlaylist` / ``MusicTrack`` and says honestly
whether it saw the whole list — ``complete`` is what makes a later prune safe.

Each call is isolated: a source that is down or blocked costs its own entry in the
returned ``errors`` map, never the whole rail.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote

from ..config.settings import Config
from ..core.models import MusicKind, MusicPlaylist, MusicSource, MusicTrack
from ..indexers.base import HttpClient
from . import ytdlp
from .errors import DependencyUnavailable, MusicSourceError, TrackUnavailable

# ---------------------------------------------------------------------------
# pasted links


SPOTIFY_MIX = re.compile(r"open\.spotify\.com/user/[^/]+/(playlist|show|episode)/")
SPOTIFY_LINK = re.compile(
    r"open\.spotify\.com/(?:intl(?:-[a-z-]+)?/)?(track|album|playlist|artist)/([A-Za-z0-9]+)"
)
DEEZER_LINK = re.compile(
    r"(?:api\.)?deezer\.com/(?:[a-z]{2}/)?(track|album|playlist|artist)/(\d+)"
)
YOUTUBE_PLAYLIST = re.compile(r"(?:music\.|www\.)youtube\.com/playlist\?list=([A-Za-z0-9_\-\.]+)")
YOUTUBE_CHANNEL = re.compile(
    r"(?:music\.|www\.)youtube\.com/(channel|user|artist)/([A-Za-z0-9_\-\.]+)"
)
YOUTUBE_WATCH = re.compile(
    r"(?:music\.|www\.)youtube\.com/(watch\?v=|shorts/|embed/)([A-Za-z0-9_\-]{11})"
)

MIX_REFUSAL = (
    "Spotify personal mixes (Discover Weekly, Release Radar, Daily Mix) are computed "
    "for one account and cannot be read without a key, so Onyx would be downloading "
    "a stranger's version of your mix. Paste one of the playlists inside it, or a "
    "Spotify editorial playlist instead."
)


@dataclass
class ParsedLink:
    """What a pasted link means: which source, which kind, which id."""

    source: MusicSource
    kind: MusicKind
    ref: str
    url: str = ""


def parse_link(url: str) -> ParsedLink | None:
    """Classify a pasted link, or ``None`` when Onyx has no reader for it.

    A Spotify *personal mix* raises instead of returning ``None``: it looks
    exactly like a playlist link, and the reason it is refused is worth telling
    the user rather than letting them believe the link was simply unrecognized.
    """
    text = (url or "").strip()
    if not text:
        return None
    if (m := SPOTIFY_MIX.search(text)):
        raise MusicSourceError("spotify", MIX_REFUSAL)
    if (m := SPOTIFY_LINK.search(text)):
        return ParsedLink(MusicSource.SPOTIFY, MusicKind(m.group(1)), m.group(2), text)
    if (m := DEEZER_LINK.search(text)):
        return ParsedLink(MusicSource.DEEZER, MusicKind(m.group(1)), m.group(2), text)
    if (m := YOUTUBE_PLAYLIST.search(text)):
        return ParsedLink(MusicSource.YOUTUBE_MUSIC, MusicKind.PLAYLIST, m.group(1), text)
    if (m := YOUTUBE_CHANNEL.search(text)):
        return ParsedLink(MusicSource.YOUTUBE_MUSIC, MusicKind.ARTIST, m.group(2), text)
    if (m := YOUTUBE_WATCH.search(text)):
        return ParsedLink(MusicSource.YOUTUBE_MUSIC, MusicKind.TRACK, m.group(2), text)
    return None


# ---------------------------------------------------------------------------
# the one HTTP shape both HTTP sources need


class Session(Protocol):  # local import-free protocol, satisfied by httpx and curl_cffi
    """``get`` a URL and read ``status_code`` / ``text`` off the response.

    ``arr.indexers.base.HttpClient`` (httpx, and therefore ``respx``-testable)
    satisfies it, as does a thin curl_cffi wrapper.  Neither client reaches for
    a transport itself so that tests can inject either.
    """

    async def get(self, url: str, *, timeout: float = ...) -> Any: ...


class CurlSession:
    """A browser-shaped GET, for the pages that insist on browser headers.

    Spotify serves its embed page to browsers; a bare httpx request gets an
    A/B shell with no track list.  ``curl_cffi`` is already a declared
    dependency (the scrapers use it), and the call is threaded so the event
    loop is not blocked by a synchronous client.
    """

    def __init__(self, impersonate: str = "chrome") -> None:
        self._impersonate = impersonate
        self._session: Any = None  # curl_cffi's Session, built lazily on first use

    async def get(self, url: str, *, timeout: float = 12.0) -> Any:
        from curl_cffi import requests as curl_requests

        if self._session is None:
            self._session = curl_requests.Session(impersonate=self._impersonate)
        return await asyncio.to_thread(self._session.get, url, timeout=timeout)


# ---------------------------------------------------------------------------
# catalogue-shape helpers


def _ms(value: Any, *, seconds: bool = False) -> int:
    """Milliseconds out, with the unit stated by the caller.

    Deezer and YouTube report seconds, Spotify reports milliseconds — so the
    unit is passed in rather than guessed from the magnitude, which is how a
    three-minute track and a fifty-hour one get confused.
    """
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return 0
    return number * 1000 if seconds else number


def _id(value: Any) -> str:
    """A catalogue id, which arrives as an int from some sources and a str from others."""
    if value is None:
        return ""
    return value.strip() if isinstance(value, str) else str(value)


def _text(value: Any) -> str:
    """Read a field that may be a string, a nested artist object, or a list of them."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("name", "title", "text", "artist"):
            inner = value.get(key)
            if isinstance(inner, str):
                return inner.strip()
        return ""
    if isinstance(value, list):
        for item in value:
            inner = _text(item)
            if inner:
                return inner
    return ""


def _cover(value: Any) -> str:
    """The largest cover URL in the shapes sources use (string, list, or ``sources[]``)."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("cover_big", "cover_xl", "picture_big", "url", "sources"):
            inner = _cover(value.get(key))
            if inner:
                return inner
        return ""
    if isinstance(value, list):
        sized: list[tuple[int, str]] = []
        for item in value:
            if isinstance(item, str):
                sized.append((0, item))
            elif isinstance(item, dict) and isinstance(item.get("url"), str):
                sized.append((int(item.get("width") or item.get("maxWidth") or 0), item["url"]))
        return max(sized)[1] if sized else ""
    return ""


def _fill_covers(tracks: list[MusicTrack], cover: str) -> list[MusicTrack]:
    """Give every track artwork, falling back to the list the track belongs to.

    A Spotify playlist read carries the playlist's own art but no per-track art
    at all, so an unfilled read renders a rail of initials.  The parent cover is
    the honest fallback: it is the artwork of the album or playlist the track
    came from, which is what a person scanning the rail is looking for.
    """
    if not cover:
        return tracks
    for track in tracks:
        if not track.cover:
            track.cover = cover
    return tracks


def _numbered(tracks: list[MusicTrack]) -> list[MusicTrack]:
    """Stamp playlist order onto each track; the exported m3u follows this order."""
    for index, track in enumerate(tracks, start=1):
        track.order = index
    return tracks


def _int_or_none(value: Any) -> int | None:
    """A catalogue track number, or ``None`` rather than a silent zero."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Spotify


# Spotify offers no keyless "trending" endpoint, so its editorial catalog rails
# stand in.  These ids are Spotify's own public playlists; one that goes dead
# simply contributes nothing.
SPOTIFY_RAILS: tuple[tuple[str, str], ...] = (
    ("37i9dQZF1DXcBWIGoYBM5M", "Today's Top Hits"),
    ("37i9dQZF1DX0XUsuxWHRQd", "RapCaviar"),
    ("37i9dQZF1DX4WYpdgoIcn6", "Chill Hits"),
    ("37i9dQZF1DXdPec7aLTmlC", "Happy Hits!"),
    ("37i9dQZF1DX4sWSpwq3LiO", "Peaceful Piano"),
    ("37i9dQZF1DX6J5NfMJS675", "TECHNO BUNKER"),
)

EMBED_BASE = "https://open.spotify.com/embed"
SPOTIFY_API = "https://api.spotify.com/v1"
# The embed page hands over one tranche of fifty tracks and does not say how
# many exist.  A full tranche is therefore reported *partial*: Onyx downloads
# everything it saw and simply does not prune on the strength of it.
SPOTIFY_TRANCHE = 50


def _next_data(html: str) -> dict[str, Any]:
    """Pull the JSON blob out of Spotify's ``__NEXT_DATA__`` script tag."""
    start = html.find('id="__NEXT_DATA__"')
    if start < 0:
        return {}
    open_tag = html.find(">", start)
    close = html.find("</script>", open_tag)
    if open_tag < 0 or close < 0:
        return {}
    try:
        data = json.loads(html[open_tag + 1 : close])
    except (json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _walk_for_entity(payload: Any) -> dict[str, Any]:
    """Find the object carrying the track list, wherever the page hangs it.

    Spotify moves this between page types (playlist, album, artist), so Onyx
    looks for *a* node with a track list rather than one hardcoded path — the
    difference between a reader that survives a redesign and one that breaks
    silently into "no results".
    """
    stack = [payload]
    seen = 0
    while stack and seen < 4000:
        node = stack.pop()
        seen += 1
        if isinstance(node, dict):
            if any(
                isinstance(node.get(key), list)
                for key in ("trackList", "tracks", "topTracks", "items")
            ):
                return node
            stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            stack.extend(v for v in node if isinstance(v, (dict, list)))
    return {}


def _walk_for_visual(payload: Any) -> dict[str, Any]:
    """Find the object carrying a ``visualIdentity``, wherever the page hangs it.

    A track's embed page hangs its entity in the same place as a playlist's,
    but the entity names no track list, so :func:`_walk_for_entity` finds
    nothing on it.  The cover is what Onyx wants from the page, so the walker
    asks for the node that carries it.
    """
    stack = [payload]
    seen = 0
    while stack and seen < 4000:
        node = stack.pop()
        seen += 1
        if isinstance(node, dict):
            if isinstance(node.get("visualIdentity"), dict):
                return node
            stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            stack.extend(v for v in node if isinstance(v, (dict, list)))
    return {}


def _cursor_from(payload: Any) -> str:
    """A pagination cursor anywhere in the payload, rewritten to a readable URL.

    ``api.spotify.com`` cursors point at the credentialed API; the embed page
    is the only door Onyx has, so the cursor is rewritten to the equivalent
    embed offset.  Which door a page used is Spotify's business, not Onyx's.
    """
    found = ""
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key in ("next", "next_uri", "nextPage", "nextTracks"):
                value = node.get(key)
                if isinstance(value, str) and value:
                    found = value
                    break
            stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            stack.extend(v for v in node if isinstance(v, (dict, list)))
    if not found:
        return ""
    if found.startswith(SPOTIFY_API):
        path = found[len(SPOTIFY_API) :].split("?", 1)[0].strip("/")
        parts = path.split("/")
        if len(parts) >= 2 and parts[0] in {"playlists", "albums", "artists"}:
            # The API pluralizes its collections; the embed page does not, so
            # the cursor is rewritten to the door Onyx can actually open.
            kind = parts[0][: -1]
            offset = re.search(r"[?&]offset=(\d+)", found)
            tail = f"?offset={offset.group(1)}" if offset else ""
            return f"{EMBED_BASE}/{kind}/{parts[1]}{tail}"
    return found if found.startswith("http") else ""


def _spotify_tracks(entity: dict[str, Any], album: str = "") -> list[MusicTrack]:
    """Turn one Spotify tranche into tracks, dropping rows that are not tracks.

    Spotify's row ``subtitle`` *is* the artist line and its ``uri`` carries the
    track id — both of which the download path needs.
    """
    rows = (
        entity.get("trackList")
        or entity.get("tracks")
        or entity.get("topTracks")
        or entity.get("items")
        or []
    )
    out: list[MusicTrack] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        uri = _text(row.get("uri"))
        if not uri.startswith("spotify:track:"):
            continue
        out.append(
            MusicTrack(
                source=MusicSource.SPOTIFY,
                source_id=uri.split(":")[-1],
                title=_text(row.get("title") or row.get("name")),
                artist=_text(row.get("subtitle") or row.get("artist")),
                album=_text(row.get("album")) or album,
                album_id=_text(row.get("albumId")),
                duration_ms=_ms(row.get("duration") or row.get("duration_ms")),
                cover=_cover(
                    row.get("albumImage")
                    or row.get("coverArt")
                    or row.get("images")
                    or row.get("custom_artwork_url")
                    or (row.get("album") or {}).get("images")
                ),
                url=f"https://open.spotify.com/track/{uri.split(':')[-1]}",
            )
        )
    return out


@dataclass
class SpotifyClient:
    """Read Spotify playlists, albums and artists off the public embed page."""

    cfg: Config
    http: Session | None = None

    def _session(self) -> Session:
        return self.http or CurlSession()

    async def _page(self, url: str) -> str:
        try:
            response = await self._session().get(
                url, timeout=float(self.cfg.get("http_timeout") or 12)
            )
        except Exception as exc:  # a source that is down costs this source alone
            raise MusicSourceError("spotify", f"Spotify did not answer: {exc}") from None
        status = getattr(response, "status_code", 0)
        if status in {401, 403}:
            raise MusicSourceError(
                "spotify",
                "Spotify refused the request: it serves the embed page to clients "
                "that look like a browser, and this one did not",
            )
        if status != 200:
            raise MusicSourceError("spotify", f"Spotify answered HTTP {status}")
        return getattr(response, "text", "") or ""

    async def _track_cover(self, track_id: str) -> str:
        """The album cover from one track's embed page, ``""`` when it has none.

        A playlist page names its tracks without their art, and the library
        wants the album a track belongs to, not the list it was pasted from,
        so each row's own page is the door.  Any failure — a shell page, a
        refused request, a network blip — leaves the row without art and the
        caller's fallback does the rest.
        """
        try:
            payload = _next_data(await self._page(f"{EMBED_BASE}/track/{track_id}"))
        except MusicSourceError:
            return ""
        entity = _walk_for_visual(payload)
        if not entity:
            return ""
        visual = entity.get("visualIdentity")
        if not isinstance(visual, dict):
            return ""
        return _cover(visual.get("image"))

    async def _fill_track_covers(self, tracks: list[MusicTrack]) -> None:
        """Give every artless row its album's cover, eight pages at a time.

        Eight at a time: the embed page is a browser's door, and a flood of
        parallel requests is what makes a site start refusing them.
        """
        gate = asyncio.Semaphore(8)

        async def one(track: MusicTrack) -> None:
            if track.cover:
                return
            async with gate:
                track.cover = await self._track_cover(track.source_id)

        await asyncio.gather(*(one(t) for t in tracks))

    async def read(
        self, kind: MusicKind, ref: str, covers: bool = True
    ) -> MusicPlaylist | None:
        """Read one playlist / album / artist, paging while a cursor advances.

        Paging is real when the page offers a cursor.  When it hands over a
        full fifty-track tranche and no way forward the read is marked
        ``complete=False`` — Onyx downloads what it saw, and a later sweep
        declines to prune because "absent" meant nothing.

        ``covers`` switches the per-track enrichment on and off: a read the
        person is about to download (a sweep, a pasted link) pays for each
        row's album cover, while a rail that only needs a name and a list
        does not.
        """
        url = f"{EMBED_BASE}/{kind.value}/{ref}"
        name = subtitle = cover = ""
        tracks: list[MusicTrack] = []
        seen: set[str] = set()
        complete = False
        for _page_no in range(40):
            if not url:
                break
            payload = _next_data(await self._page(url))
            entity = _walk_for_entity(payload)
            if not entity:
                if not tracks:
                    raise MusicSourceError(
                        "spotify",
                        "Spotify's page carried no track list (an A/B shell or a "
                        "region-restricted link: Onyx reads the public embed page)",
                    )
                complete = True  # paged to the end of what the cursor offered
                break
            name = name or _text(entity.get("name") or entity.get("title"))
            subtitle = subtitle or _text(entity.get("description") or entity.get("subtitle"))
            cover = cover or _cover(entity.get("coverArt") or entity.get("images"))
            tranche = _spotify_tracks(
                entity, album=name if kind is MusicKind.ALBUM else ""
            )
            if not tranche:
                complete = True
                break
            tracks.extend(t for t in tranche if t.source_id not in seen)
            seen.update(t.source_id for t in tranche)
            if len(tranche) < SPOTIFY_TRANCHE:
                complete = True  # a short tranche is the end of the list
                break
            cursor = _cursor_from(payload)
            if not cursor or cursor == url:
                complete = False  # a full tranche with no way forward: partial, honestly
                break
            url = cursor
        if not tracks:
            return None
        # The list page names its tracks without their art, so each row's own
        # embed page is read for it: the album the track belongs to.  A page
        # that will not answer costs that row alone — it then inherits the
        # list's own cover rather than rendering as a rail of initials.
        if covers:
            await self._fill_track_covers(tracks)
        _fill_covers(tracks, cover)
        return MusicPlaylist(
            source=MusicSource.SPOTIFY,
            playlist_id=ref,
            name=name or f"Spotify {kind.value} {ref}",
            cover=cover,
            url=f"https://open.spotify.com/{kind.value}/{ref}",
            kind=kind,
            tracks=_numbered(tracks),
            complete=complete,
        )


# ---------------------------------------------------------------------------
# Deezer


DEEZER_API = "https://api.deezer.com"


@dataclass
class DeezerClient:
    """Deezer answers on its public JSON API, including a cursor that pages for real."""

    cfg: Config
    http: Session | None = None

    def _session(self) -> Session:
        # Deezer answers a plain httpx request, so Onyx gets HttpClient's
        # throttling and retry-on-429 for free.  (Spotify needs browser
        # headers; Deezer does not.)
        return self.http or HttpClient(self.cfg)

    async def _json(self, url: str) -> dict[str, Any]:
        try:
            response = await self._session().get(
                url, timeout=float(self.cfg.get("http_timeout") or 12)
            )
        except Exception as exc:
            raise MusicSourceError("deezer", f"Deezer did not answer: {exc}") from None
        status = getattr(response, "status_code", 0)
        if status != 200:
            raise MusicSourceError("deezer", f"Deezer answered HTTP {status}")
        try:
            data = json.loads(getattr(response, "text", "") or "")
        except (json.JSONDecodeError, ValueError):
            raise MusicSourceError("deezer", "Deezer sent a response that is not JSON") from None
        if not isinstance(data, dict):
            return {}
        error = data.get("error")
        if isinstance(error, dict) or (isinstance(error, list) and error):
            # Deezer buries the reason inside the error object; a bare
            # "Deezer refused" would send the user off looking in the wrong
            # place when the API has already said what is wrong.
            inner = error if isinstance(error, dict) else (error[0] if error else {})
            message = _text(inner.get("message") or inner.get("error_msg")) or "Deezer refused"
            raise MusicSourceError("deezer", f"Deezer: {message}")
        return data

    async def _paged(self, url: str, cap: int = 0) -> tuple[list[dict], bool]:
        """Follow Deezer's own ``next`` cursor to the end of a list.

        Deezer is the source that can page for real, so reads here end
        ``complete=True`` and a later prune is safe.
        """
        limit = cap or 200
        rows: list[dict] = []
        next_url: str = url
        seen: set[str] = set()
        while next_url and len(rows) < limit:
            data = await self._json(next_url)
            batch = data.get("data")
            if not isinstance(batch, list) or not batch:
                return rows, True
            rows.extend(r for r in batch if isinstance(r, dict))
            cursor = _text(data.get("next")) or _text((data.get("pagination") or {}).get("next"))
            if not cursor or cursor in seen:
                return rows, True
            seen.add(cursor)
            next_url = cursor if cursor.startswith("http") else f"{DEEZER_API}{cursor}"
        return rows, len(rows) < limit

    def _track(self, row: dict) -> MusicTrack:
        album = row.get("album") or {}
        return MusicTrack(
            source=MusicSource.DEEZER,
            source_id=_id(row.get("id")),
            title=_text(row.get("title_short") or row.get("title")),
            artist=_text(row.get("artist_name") or row.get("artist")),
            album=_text(album.get("title") or row.get("album_name")),
            album_id=_id(album.get("id")),
            track_number=_int_or_none(row.get("track_number")),
            duration_ms=_ms(row.get("duration"), seconds=True),
            cover=_cover(album.get("cover_xl") or album.get("cover_big") or row.get("cover_big")),
            url=_text(row.get("link")),
        )

    async def trending(self, limit: int = 0) -> list[MusicTrack]:
        """The Deezer chart, paged until the requested limit."""
        cap = limit or 50
        rows, _ = await self._paged(f"{DEEZER_API}/chart/0/tracks?index=1&limit=50", cap)
        return _numbered([self._track(row) for row in rows[:cap]])

    async def search_tracks(self, query: str, limit: int = 0) -> list[MusicTrack]:
        """A keyless text search over Deezer's catalog."""
        cap = limit or 30
        rows, _ = await self._paged(
            f"{DEEZER_API}/search/track?limit=50&query={quote(query)}", cap
        )
        return _numbered([self._track(row) for row in rows[:cap]])

    async def search_cards(
        self, query: str, limit: int = 0
    ) -> tuple[list[MusicPlaylist], list[MusicPlaylist]]:
        """Album and playlist hits as cards, opened later by the download path."""
        cap = limit or 12
        album_search = f"{DEEZER_API}/search/album?limit=50&query={quote(query)}"
        albums, _ = await self._paged(album_search, cap)
        playlist_search = f"{DEEZER_API}/search/playlist?limit=50&query={quote(query)}"
        playlists, _ = await self._paged(playlist_search, cap)
        return (
            [self._card(row, MusicKind.ALBUM) for row in albums[:cap]],
            [self._card(row, MusicKind.PLAYLIST) for row in playlists[:cap]],
        )

    def _card(self, row: dict, kind: MusicKind) -> MusicPlaylist:
        """A search hit that stands for an album or playlist rather than a track.

        ``complete=False``: a card is a *pointer* to a list, not a read of it,
        and nothing may prune on the strength of a search snippet.
        """
        return MusicPlaylist(
            source=MusicSource.DEEZER,
            playlist_id=_id(row.get("id")),
            name=_text(row.get("title")),
            cover=_cover(row.get("cover_big") or row.get("picture_big") or row.get("cover")),
            url=_text(row.get("link")),
            kind=kind,
            complete=False,
        )

    async def read(
        self, kind: MusicKind, ref: str, covers: bool = True
    ) -> MusicPlaylist | None:
        """Read a Deezer playlist, album or artist (an artist fans out to its albums).

        ``covers`` is accepted for the shared reader shape: Deezer's rows carry
        their own art, so there is nothing to enrich.
        """
        if kind is MusicKind.ARTIST:
            return await self._artist(ref)
        if kind is MusicKind.TRACK:
            rows, _ = await self._paged(f"{DEEZER_API}/track/{ref}")
            if not rows:
                return None
            track = self._track(rows[0])
            return MusicPlaylist(
                source=MusicSource.DEEZER,
                playlist_id=ref,
                name=track.title,
                cover=track.cover,
                url=track.url,
                kind=MusicKind.TRACK,
                tracks=[track],
                complete=True,
            )
        path = kind.value  # "playlist" | "album"
        rows, complete = await self._paged(f"{DEEZER_API}/{path}/{ref}?index=1&limit=100")
        if not rows:
            return None
        head = rows[0]
        album = head.get("album") or {}
        name = _text(head.get("title")) if kind is MusicKind.PLAYLIST else _text(album.get("title"))
        return MusicPlaylist(
            source=MusicSource.DEEZER,
            playlist_id=ref,
            name=name or f"Deezer {path} {ref}",
            cover=_cover(
                (head.get("playlist") or {}).get("cover_xl")
                or album.get("cover_xl")
                or head.get("cover_big")
            ),
            url=f"https://www.deezer.com/{path}/{ref}",
            kind=kind,
            tracks=_numbered([self._track(row) for row in rows]),
            complete=complete,
        )

    async def _artist(self, ref: str) -> MusicPlaylist | None:
        """An artist link means their discography: albums, newest first."""
        albums, complete = await self._paged(f"{DEEZER_API}/artist/{ref}/albums?index=1&limit=50")
        if not albums:
            return None
        tracks: list[MusicTrack] = []
        cover = ""
        for album in albums:
            album_id = _id(album.get("id"))
            if not album_id:
                continue
            rows, ok = await self._paged(f"{DEEZER_API}/album/{album_id}?index=1&limit=100")
            complete = complete and ok
            cover = cover or _cover(album.get("cover_xl") or album.get("cover"))
            tracks.extend(self._track(row) for row in rows)
        if not tracks:
            return None
        # An artist's discography is read album by album; a track whose own
        # album art is missing still gets the first cover this read found.
        _fill_covers(tracks, cover)
        return MusicPlaylist(
            source=MusicSource.DEEZER,
            playlist_id=ref,
            name=_text(tracks[0].artist if tracks else "") or f"Deezer artist {ref}",
            cover=cover,
            url=f"https://www.deezer.com/artist/{ref}",
            kind=MusicKind.ARTIST,
            tracks=_numbered(tracks),
            complete=complete,
        )


# ---------------------------------------------------------------------------
# YouTube Music


@dataclass
class YouTubeClient:
    """YouTube Music through the yt-dlp binary: flat reads touch no stream."""

    cfg: Config

    async def trending(self, limit: int = 0) -> list[MusicTrack]:
        """YouTube Music's feed, when its extractor can read it at all.

        There is no keyless chart endpoint here, so an unreadable feed reads as
        "nothing" rather than an error: the rail still shows the sources that
        do answer.
        """
        cap = limit or 30
        try:
            entries = await ytdlp.flat_entries(
                self.cfg, "https://music.youtube.com/feed/hot", limit=cap
            )
        except (DependencyUnavailable, TrackUnavailable):
            return []
        return _numbered([self._track(e) for e in entries[:cap]])

    async def search_tracks(self, query: str, limit: int = 0) -> list[MusicTrack]:
        cap = limit or 12
        entries = await ytdlp.flat_entries(self.cfg, f"ytsearch{cap}:{query}", limit=cap)
        return _numbered([self._track(e) for e in entries[:cap]])

    async def search_cards(
        self, query: str, limit: int = 0
    ) -> tuple[list[MusicPlaylist], list[MusicPlaylist]]:
        """Album and playlist hits from the same flat search: YouTube says which kind it matched."""
        cap = limit or 8
        albums: list[MusicPlaylist] = []
        playlists: list[MusicPlaylist] = []
        searches = (
            ("ytsearchalbum:", albums, MusicKind.ALBUM),
            ("ytsearchplaylist:", playlists, MusicKind.PLAYLIST),
        )
        for prefix, bucket, kind in searches:
            entries = await ytdlp.flat_entries(self.cfg, f"{prefix}{cap}:{query}", limit=cap)
            for entry in entries[:cap]:
                track = self._track(entry)
                bucket.append(
                    MusicPlaylist(
                        source=MusicSource.YOUTUBE_MUSIC,
                        playlist_id=track.source_id,
                        name=track.title,
                        cover=track.cover,
                        url=track.url,
                        kind=kind,
                        complete=False,
                    )
                )
        return albums, playlists

    async def read(
        self, kind: MusicKind, ref: str, covers: bool = True
    ) -> MusicPlaylist | None:
        """Read a playlist / artist / track off YouTube Music with a flat playlist read.

        ``covers`` is accepted for the shared reader shape: the flat entries
        carry their own thumbnails, so there is nothing to enrich.
        """
        cap = 200
        if kind is MusicKind.PLAYLIST:
            target = f"https://music.youtube.com/playlist?list={ref}"
        elif kind is MusicKind.ARTIST:
            target = f"https://music.youtube.com/channel/{ref}/featured"
        else:
            target = f"https://www.youtube.com/watch?v={ref}"
        entries = await ytdlp.flat_entries(self.cfg, target, limit=cap)
        tracks = [self._track(e) for e in entries]
        if not tracks:
            return None
        # A flat playlist read gives thumbnails per entry, but not always to every
        # entry: the first one this read found is the fallback for the rest.
        _fill_covers(tracks, tracks[0].cover)
        return MusicPlaylist(
            source=MusicSource.YOUTUBE_MUSIC,
            playlist_id=ref,
            name=tracks[0].album or f"YouTube Music {kind.value} {ref}",
            cover=tracks[0].cover,
            url=(
                f"https://music.youtube.com/playlist?list={ref}"
                if kind is MusicKind.PLAYLIST
                else f"https://www.youtube.com/watch?v={ref}"
            ),
            kind=kind,
            tracks=_numbered(tracks),
            # --flat-playlist reads the whole list rather than a tranche, so
            # this read is complete and a prune against it is safe.
            complete=True,
        )

    def _track(self, entry: dict) -> MusicTrack:
        thumbnails = entry.get("thumbnails") or []
        cover = ""
        if isinstance(thumbnails, list):
            usable = [t for t in thumbnails if isinstance(t, dict) and t.get("url")]
            if usable:
                cover = _text(usable[-1].get("url"))
        identifier = _id(entry.get("id"))
        return MusicTrack(
            source=MusicSource.YOUTUBE_MUSIC,
            source_id=identifier,
            title=_text(entry.get("title")),
            artist=_text(entry.get("channel") or entry.get("uploader")),
            duration_ms=_ms(entry.get("duration"), seconds=True),
            cover=cover,
            url=_text(entry.get("url")) or f"https://www.youtube.com/watch?v={identifier}",
        )


# ---------------------------------------------------------------------------
# the aggregate the web layer and the watch sweeper both use


SOURCE_LABELS = {"spotify": "Spotify", "deezer": "Deezer", "youtube_music": "YouTube Music"}
SOURCE_NAMES = tuple(SOURCE_LABELS)


@dataclass
class SearchBuckets:
    """Search results split the way the spec groups them: tracks, albums, playlists."""

    tracks: list[MusicTrack] = field(default_factory=list)
    albums: list[MusicPlaylist] = field(default_factory=list)
    playlists: list[MusicPlaylist] = field(default_factory=list)


@dataclass
class MusicSources:
    """Discovery across the keyless sources, with each one's failure kept its own.

    The point of this class is the isolation: one source being down costs one
    line of text, never the rail.  Callers get ``(results, errors)`` so the UI
    can say "Deezer is offline" while still showing Spotify.  A source is never
    asked for a credential, and none is configured: the toggles that exist
    (`music_enabled`) switch the section, not individual sites.
    """

    cfg: Config
    spotify: SpotifyClient | None = None
    deezer: DeezerClient | None = None
    youtube: YouTubeClient | None = None

    def __post_init__(self) -> None:
        self.spotify = self.spotify or SpotifyClient(self.cfg)
        self.deezer = self.deezer or DeezerClient(self.cfg)
        self.youtube = self.youtube or YouTubeClient(self.cfg)

    def _client(self, name: str) -> Any:
        """The client for a source name.

        ``__post_init__`` fills the optional fields in — the pattern the rest of
        the codebase uses for injectable clients — and this accessor reaches them
        in one place instead of repeating ``or`` at every call site.
        """
        return {"spotify": self.spotify, "deezer": self.deezer, "youtube_music": self.youtube}[name]

    async def _gather(
        self, jobs: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, BaseException]]:
        """Run source jobs concurrently and split what came back.

        The isolation lives here: a source that raises lands in ``failures``
        and contributes no results, so one dead site never takes a rail with it.
        """
        done = await asyncio.gather(*jobs.values(), return_exceptions=True)
        results: dict[str, Any] = {}
        failures: dict[str, BaseException] = {}
        for name, outcome in zip(jobs, done):
            if isinstance(outcome, BaseException):
                failures[name] = outcome
            else:
                results[name] = outcome
        return results, failures

    @staticmethod
    def _errors(failures: dict[str, BaseException]) -> dict[str, str]:
        """One plain sentence per failed source, for the view to show inline."""
        return {
            name: (_text(getattr(exc, "message", "")) or str(exc) or "offline")
            for name, exc in failures.items()
        }

    async def trending(self, limit: int = 0) -> tuple[list[MusicTrack], dict[str, str]]:
        """Aggregate the charts source by source, in a stable order.

        Tracks are concatenated per source rather than interleaved so the UI
        can attribute every row to the chart it came from.
        """
        cap = limit or 40
        jobs = {
            "spotify": self._rails(cap),
            "deezer": self._client("deezer").trending(cap),
            "youtube_music": self._client("youtube_music").trending(cap),
        }
        results, failures = await self._gather(jobs)
        out: list[MusicTrack] = []
        for name in jobs:
            out.extend(results.get(name) or [])
        return out, self._errors(failures)

    async def _rails(self, limit: int) -> list[MusicTrack]:
        """Spotify's editorial rails stand in for a trending chart it will not offer keylessly.

        The rows interleave one at a time across the rails, deduplicated.  The
        embed page gives no per-track art, so every row of a rail inherits that
        rail's playlist cover — a chart of thirty identical covers from one
        list reads as broken, so the interleave is what keeps the chart varied.
        """
        client = self._client("spotify")
        outcomes = await asyncio.gather(
            *(
                client.read(MusicKind.PLAYLIST, playlist_id, covers=False)
                for playlist_id, _label in SPOTIFY_RAILS
            ),
            return_exceptions=True,
        )
        failed = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
        if failed and len(failed) == len(outcomes):
            # Every rail refused is the source being down, not the rails being
            # empty: cost it its own error line, not a silent empty chart.
            raise failed[0]
        rails: list[list[MusicTrack]] = [
            outcome.tracks
            for outcome in outcomes
            if isinstance(outcome, MusicPlaylist) and outcome.tracks
        ]
        seen: set[str] = set()
        out: list[MusicTrack] = []
        depth = 0
        while len(out) < limit and any(depth < len(rail) for rail in rails):
            for rail in rails:
                if depth >= len(rail):
                    continue
                track = rail[depth]
                if track.source_id in seen:
                    continue  # listed in two rails: the first row stands
                seen.add(track.source_id)
                out.append(track)
                if len(out) >= limit:
                    break
            depth += 1
        return out

    async def read(
        self, source: str, kind: MusicKind, ref: str, covers: bool = True
    ) -> MusicPlaylist | None:
        """Read one playlist / album / artist / track, by source, kind and id.

        The single door the watch sweeper, the download endpoint and the
        pasted-link path all go through.  Transport detail is folded into a
        :class:`MusicSourceError` naming the source, because the caller shows
        this text to a person.
        """
        if source not in SOURCE_LABELS:
            raise MusicSourceError(source, "Onyx has no music reader for this source")
        try:
            return await self._client(source).read(kind, ref, covers=covers)
        except MusicSourceError:
            raise
        except DependencyUnavailable:
            raise
        except Exception as exc:  # a transport detail is not a sentence to show raw
            raise MusicSourceError(source, f"{SOURCE_LABELS[source]}: {exc}") from None

    async def search(self, query: str, limit: int = 0) -> tuple[SearchBuckets, dict[str, str]]:
        """Search the sources, split into tracks / albums / playlists as the view groups them.

        A query nothing can match is never an exception: the view says "no
        results for music" and the rest of the page survives, with whatever
        reasons the sources gave alongside it.  Only when *every* source failed
        is an empty result worth more than "nothing matched", and that is the
        caller's call to make from ``errors`` — not something to raise here.
        """
        cap = limit or 30
        card_cap = max(4, cap // 2)
        track_jobs = {
            "spotify": self._rails_search(query, cap),
            "deezer": self._client("deezer").search_tracks(query, cap),
            "youtube_music": self._client("youtube_music").search_tracks(query, cap),
        }
        card_jobs = {
            "deezer": self._client("deezer").search_cards(query, card_cap),
            "youtube_music": self._client("youtube_music").search_cards(query, card_cap),
        }
        (tracks, track_failures), (cards, card_failures) = await asyncio.gather(
            self._gather(track_jobs), self._gather(card_jobs)
        )
        buckets = SearchBuckets()
        for result in tracks.values():
            buckets.tracks.extend(result)
        for result in cards.values():
            albums, playlists = result
            buckets.albums.extend(albums)
            buckets.playlists.extend(playlists)
        return buckets, {**self._errors(track_failures), **self._errors(card_failures)}

    async def _rails_search(self, query: str, limit: int) -> list[MusicTrack]:
        """Spotify's search page is best-effort: it is A/B-gated like the rest.

        A refusal here costs Spotify's own results and produces no error line
        either: unlike Deezer, Spotify has no keyless search API to fail loudly
        against, so "nothing" is the honest report.
        """
        url = f"https://open.spotify.com/search/{quote(query)}"
        try:
            payload = _next_data(await self._client("spotify")._page(url))
        except MusicSourceError:
            return []
        return _spotify_tracks(_walk_for_entity(payload))[:limit]

    async def curated(self, limit: int = 0) -> tuple[list[MusicPlaylist], dict[str, str]]:
        """The curated playlist rail: Spotify's editorial charts, as cards."""
        cap = max(1, limit or len(SPOTIFY_RAILS))
        out: list[MusicPlaylist] = []
        errors: dict[str, str] = {}
        for playlist_id, label in SPOTIFY_RAILS[:cap]:
            try:
                playlist = await self._client("spotify").read(
                    MusicKind.PLAYLIST, playlist_id, covers=False
                )
            except MusicSourceError as exc:
                errors.setdefault("spotify", _text(exc.message) or "offline")
                continue
            if playlist is None:
                continue
            playlist.name = playlist.name or label
            out.append(playlist)
        if not out and errors:
            raise MusicSourceError("spotify", errors["spotify"])
        return out, errors

    async def resolve(self, url: str) -> tuple[MusicPlaylist | None, dict[str, str]]:
        """Open a pasted link directly instead of searching for its text.

        ``parse_link`` raises for a personal mix rather than returning ``None``:
        the caller shows that explanation verbatim, which is the point of the
        refusal (design.md: a mix would otherwise download a stranger's list).
        """
        link = parse_link(url)
        if link is None:
            return None, {}
        try:
            return await self.read(link.source.value, link.kind, link.ref), {}
        except MusicSourceError as exc:
            # A link the reader cannot open (a bare track URL, a region-locked
            # list) is a refusal with a reason, not a crash: the caller turns
            # it into a named HTTP error instead of a bare 500.
            return None, {link.source.value: _text(exc.message) or str(exc)}

    async def status(self) -> dict[str, dict[str, str]]:
        """Probe each source once, for the Settings page.

        ``music_enabled`` is the only switch there is, so "disabled" here means
        the section is off, not that a site was turned off.
        """
        if not self.cfg.get("music_enabled"):
            off = {"status": "disabled", "detail": "music is switched off"}
            return {name: dict(off) for name in SOURCE_NAMES}
        probes = {
            # A probe wants a yes/no from the site, not each row's album cover.
            "spotify": self._client("spotify").read(
                MusicKind.PLAYLIST, SPOTIFY_RAILS[0][0], covers=False
            ),
            "deezer": self._client("deezer").trending(1),
            "youtube_music": self._client("youtube_music").trending(1),
        }
        out: dict[str, dict[str, str]] = {}
        for name, coro in probes.items():
            try:
                result = await coro
            except (MusicSourceError, DependencyUnavailable, TrackUnavailable) as exc:
                out[name] = {
                    "status": "offline",
                    "detail": _text(getattr(exc, "message", "")) or str(exc),
                }
            except Exception as exc:  # never leak a transport detail to the page
                out[name] = {"status": "offline", "detail": f"{type(exc).__name__}: {exc}"}
            else:
                out[name] = {
                    "status": "online" if result else "empty",
                    "detail": "" if result else "answered, but returned nothing",
                }
        return out

