"""Keyless music sources: Spotify's embed page, Deezer's API, YouTube Music.

Covers tasks 3.1-3.4 of add-music-section: the embed reader's cursor walk and
its honest ``complete`` flag, Deezer's paginated chart and search, the pasted-link
classifier (including the personal-mix refusal), and the rule that one source
failing costs only its own results.

Spotify is read through an injected httpx session (respx is the seam);
conftest blocks curl_cffi, so no test touches the real browser-shaped client.
"""

import asyncio
import json

import httpx
import pytest
import respx

from arr.config.settings import DEFAULTS, Config
from arr.core.models import MusicKind, MusicPlaylist, MusicSource, MusicTrack
from arr.music.errors import DependencyUnavailable, MusicSourceError
from arr.music.sources import (
    DEFAULT_CHART_LIMIT,
    SPOTIFY_RAILS,
    ChartData,
    DeezerClient,
    MusicGenre,
    MusicSources,
    SpotifyClient,
    parse_link,
)

EMBED = "https://open.spotify.com/embed"
API = "https://api.deezer.com"


def cfg() -> Config:
    return Config(values=dict(DEFAULTS))


def embed_html(rows: list[dict], name: str = "Today's Top Hits", next_cursor: str = "") -> str:
    """Build the shape Spotify's embed page carries: __NEXT_DATA__ -> entity.trackList."""
    entity = {
        "type": "playlist",
        "name": name,
        "uri": "spotify:playlist:XYZ",
        "id": "XYZ",
        "title": name,
        "subtitle": "3,313,500 listeners",
        "coverArt": {
            "sources": [
                {"url": "https://i.scdn.co/small.jpg", "width": 64},
                {"url": "https://i.scdn.co/big.jpg", "width": 640},
            ]
        },
        "trackList": rows,
    }
    if next_cursor:
        entity["next"] = next_cursor
    payload = {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
    blob = json.dumps(payload)
    return f'<html><script id="__NEXT_DATA__" type="application/json">{blob}</script></html>'


def track_html(art: str, album: str = "", album_id: str = "") -> str:
    """A track's embed page: album fields plus a visualIdentity image list.

    The image list carries the album cover — the largest (640px) one is the
    art the library row should show.
    """
    entity = {
        "type": "track",
        "name": "Track 1",
        "uri": "spotify:track:TRK001",
        "id": "TRK001",
        "title": "Track 1",
        "artists": [{"name": "Artist 1"}],
        "duration": 181_000,
        "isPlayable": True,
        "visualIdentity": {
            "image": [
                {"url": "https://i.scdn.co/small.jpg", "maxWidth": 300, "maxHeight": 300},
                {"url": art, "maxWidth": 640, "maxHeight": 640},
            ]
        },
    }
    if album:
        entity["album"] = {"name": album, "id": album_id}
    elif album_id:
        entity["albumId"] = album_id
    payload = {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
    blob = json.dumps(payload)
    return f'<html><script id="__NEXT_DATA__" type="application/json">{blob}</script></html>'


def row(index: int, playable: bool = True, art: str = "") -> dict:
    """One Spotify track row: uri carries the id, subtitle is the artist line.

    ``art`` is per-track artwork, which the live embed page does not send at
    all; a row without one stays blank rather than inheriting the list's cover.
    """
    out = {
        "uri": f"spotify:track:TRK{index:03d}",
        "uid": f"spotify:track:TRK{index:03d}:{index}",
        "title": f"Track {index}",
        "subtitle": f"Artist {index}",
        "album": {"name": f"Album {index}"},
        "duration": 180_000 + index * 1000,
        "isPlayable": playable,
        "audioPreview": {"url": f"https://p.scdn.co/{index}.mp3"},
    }
    if art:
        out["albumImage"] = [{"url": art, "width": 300}]
    return out


def chart_row(index: int) -> dict:
    return {
        "id": 3_000_000_000 + index,
        "title": f"Chart {index}",
        "title_short": f"Chart {index}",
        "duration": 200 + index,
        "link": f"https://www.deezer.com/track/{3_000_000_000 + index}",
        "artist": {"name": f"Artist {index}"},
        "album": {"id": 500 + index, "title": f"Album {index}", "cover_xl": f"https://cd.al/{index}.jpg"},
        "readable": 1,
    }


def chart_card(index: int, kind: str) -> dict:
    """A Deezer chart album/playlist card: own cover and its own link."""
    ident = 200 + index
    return {
        "id": ident,
        "title": f"{kind.title()} {index}",
        "link": f"https://www.deezer.com/{kind}/{ident}",
        "cover_big": f"https://cd.al/{kind}-{index}.jpg",
    }


def deezer_chart(
    tracks: list[dict] | None = None,
    albums: list[dict] | None = None,
    playlists: list[dict] | None = None,
) -> dict:
    """The single Deezer chart response that backs all three tabs."""
    return {
        "tracks": {"data": tracks if tracks is not None else [], "total": 0},
        "albums": {"data": albums if albums is not None else [], "total": 0},
        "playlists": {"data": playlists if playlists is not None else [], "total": 0},
    }


def deezer_track(index: int) -> MusicTrack:
    """A ready-made Deezer track, for the duck-typed fake clients below."""
    return MusicTrack(
        source=MusicSource.DEEZER,
        source_id=str(3_000_000_000 + index),
        title=f"Chart {index}",
        artist=f"Artist {index}",
        duration_ms=(200 + index) * 1000,
    )


# ---------------------------------------------------------------------------
# 3.1 the Spotify embed reader


def test_spotify_playlist_maps_the_embed_shape():
    with respx.mock:
        respx.get(f"{EMBED}/playlist/XYZ").mock(
            return_value=httpx.Response(200, text=embed_html([row(1), row(2)]))
        )
        playlist = asyncio.run(
            SpotifyClient(cfg(), http=httpx.AsyncClient()).read(
                MusicKind.PLAYLIST, "XYZ", covers=False
            )
        )
    assert playlist is not None and playlist.complete is True
    assert playlist.name == "Today's Top Hits"
    assert playlist.cover == "https://i.scdn.co/big.jpg"  # the largest cover wins
    assert playlist.playlist_id == "XYZ" and playlist.source is MusicSource.SPOTIFY
    first = playlist.tracks[0]
    assert first.source_id == "TRK001"
    assert (first.title, first.artist, first.album) == ("Track 1", "Artist 1", "Album 1")
    assert first.duration_ms == 181_000  # Spotify speaks milliseconds
    assert first.url == "https://open.spotify.com/track/TRK001"
    assert [t.order for t in playlist.tracks] == [1, 2]  # the export follows this order
    assert playlist.track_count == 2, "a full read knows its length exactly"


def test_spotify_walks_cursors_and_translates_an_api_url_to_the_embed_page():
    """A credentialed-API cursor is rewritten: the embed page is the only door Onyx has."""
    first = embed_html([row(i) for i in range(1, 51)],
                       next_cursor="https://api.spotify.com/v1/playlists/XYZ/tracks?offset=50&limit=100")
    second = embed_html([row(i) for i in range(51, 61)])
    with respx.mock:
        # The offset route is registered first: respx takes the first match, and
        # a pattern with no query would otherwise answer the paged request with
        # page one again, which looks like a working walk but proves nothing.
        respx.get(f"{EMBED}/playlist/XYZ?offset=50").mock(
            return_value=httpx.Response(200, text=second)
        )
        respx.get(f"{EMBED}/playlist/XYZ").mock(return_value=httpx.Response(200, text=first))
        playlist = asyncio.run(
            SpotifyClient(cfg(), http=httpx.AsyncClient()).read(
                MusicKind.PLAYLIST, "XYZ", covers=False
            )
        )
        # respx's call list belongs to the mock, so it is read while it is live.
        requested = [str(call.request.url) for call in respx.calls]
    assert len(playlist.tracks) == 60 and playlist.complete is True
    assert requested == [f"{EMBED}/playlist/XYZ", f"{EMBED}/playlist/XYZ?offset=50"], requested
    assert playlist.track_count == 60


def test_spotify_a_full_tranche_with_no_cursor_is_reported_incomplete():
    """The embed page hands over fifty tracks and says nothing about the rest.

    Reporting that as partial is the whole point: Onyx downloads what it saw,
    and a later sweep declines to prune because "absent" meant nothing.
    """
    with respx.mock:
        respx.get(f"{EMBED}/playlist/XYZ").mock(
            return_value=httpx.Response(200, text=embed_html([row(i) for i in range(1, 51)]))
        )
        playlist = asyncio.run(
            SpotifyClient(cfg(), http=httpx.AsyncClient()).read(
                MusicKind.PLAYLIST, "XYZ", covers=False
            )
        )
    assert len(playlist.tracks) == 50
    assert playlist.complete is False
    assert playlist.track_count == 0, "a partial read claims no count, not its tranche"


def test_spotify_a_short_tranche_is_the_end_of_the_list():
    with respx.mock:
        respx.get(f"{EMBED}/playlist/XYZ").mock(
            return_value=httpx.Response(200, text=embed_html([row(i) for i in range(1, 8)]))
        )
        playlist = asyncio.run(
            SpotifyClient(cfg(), http=httpx.AsyncClient()).read(
                MusicKind.PLAYLIST, "XYZ", covers=False
            )
        )
    assert len(playlist.tracks) == 7 and playlist.complete is True


def test_spotify_a_page_without_a_track_list_explains_itself():
    with respx.mock:
        respx.get(f"{EMBED}/playlist/XYZ").mock(
            return_value=httpx.Response(200, text="<html><body>an A/B shell</body></html>")
        )
        with pytest.raises(MusicSourceError) as raised:
            asyncio.run(
                SpotifyClient(cfg(), http=httpx.AsyncClient()).read(
                    MusicKind.PLAYLIST, "XYZ"
                )
            )
    assert "track list" in raised.value.message
    assert raised.value.source == "spotify"


def test_spotify_a_refused_request_is_a_sentence_not_a_status_code():
    with respx.mock:
        respx.get(f"{EMBED}/playlist/XYZ").mock(return_value=httpx.Response(401, text="denied"))
        with pytest.raises(MusicSourceError) as raised:
            asyncio.run(
                SpotifyClient(cfg(), http=httpx.AsyncClient()).read(
                    MusicKind.PLAYLIST, "XYZ"
                )
            )
    assert "refused" in raised.value.message


def test_spotify_an_album_read_names_tracks_with_the_album():
    entity = {
        "type": "album",
        "name": "The Album",
        "trackList": [
            {"uri": "spotify:track:A1", "title": "One", "subtitle": "Artist", "duration": 200000}
        ],
    }
    html = "<script id=\"__NEXT_DATA__\">" + json.dumps(
        {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
    ) + "</script>"
    with respx.mock:
        respx.get(f"{EMBED}/album/ALB1").mock(return_value=httpx.Response(200, text=html))
        playlist = asyncio.run(
            SpotifyClient(cfg(), http=httpx.AsyncClient()).read(
                MusicKind.ALBUM, "ALB1", covers=False
            )
        )
    assert playlist.name == "The Album"
    assert playlist.tracks[0].album == "The Album"
    assert playlist.complete is True


# ---------------------------------------------------------------------------
# 3.2 the Deezer readers


def test_deezer_trending_pages_until_the_limit_is_reached():
    page_one = {
        "data": [chart_row(i) for i in range(1, 51)],
        "total": 100,
        "next": f"{API}/chart/0/tracks?index=51&limit=50",
    }
    page_two = {"data": [chart_row(i) for i in range(51, 71)], "next": ""}
    with respx.mock:
        respx.get(f"{API}/chart/0/tracks", params={"index": "1", "limit": "50"}).mock(
            return_value=httpx.Response(200, json=page_one)
        )
        respx.get(f"{API}/chart/0/tracks", params={"index": "51", "limit": "50"}).mock(
            return_value=httpx.Response(200, json=page_two)
        )
        tracks = asyncio.run(DeezerClient(cfg(), http=httpx.AsyncClient()).trending(65))
        calls = len(respx.calls)
    assert len(tracks) == 65, "pages until the requested limit, then cut"
    assert tracks[0].artist == "Artist 1" and tracks[0].album == "Album 1"
    assert tracks[0].duration_ms == 201_000  # Deezer speaks seconds
    assert tracks[0].cover == "https://cd.al/1.jpg"
    assert calls == 2, "no extra requests once the limit is met"


def test_deezer_trending_stops_at_the_end_of_its_cursor():
    with respx.mock:
        respx.get(f"{API}/chart/0/tracks").mock(
            return_value=httpx.Response(200, json={"data": [chart_row(1)], "next": ""})
        )
        tracks = asyncio.run(DeezerClient(cfg(), http=httpx.AsyncClient()).trending(50))
        calls = len(respx.calls)
    assert [t.title for t in tracks] == ["Chart 1"]
    assert calls == 1, "an exhausted cursor must not loop"


def test_deezer_search_metadata_and_an_empty_result_set():
    with respx.mock:
        respx.get(f"{API}/search/track").mock(
            return_value=httpx.Response(200, json={"data": [chart_row(7)], "next": ""})
        )
        tracks = asyncio.run(
            DeezerClient(cfg(), http=httpx.AsyncClient()).search_tracks("james fowler", 30)
        )
    assert tracks[0].source_id == "3000000007"
    assert tracks[0].url.endswith("/track/3000000007")
    with respx.mock:
        respx.get(f"{API}/search/track").mock(
            return_value=httpx.Response(200, json={"data": [], "next": ""})
        )
        empty = asyncio.run(
            DeezerClient(cfg(), http=httpx.AsyncClient()).search_tracks("zzzz nothing", 30)
        )
    assert empty == [], "no matches is empty results, not an error"


def test_deezer_playlist_read_is_complete_once_the_cursor_ends():
    """Identity comes from the collection endpoint; rows from its /tracks page."""
    identity = {
        "id": 7983699971,
        "title": "My Playlist",
        "cover_xl": "https://cd.al/playlist.jpg",
        "link": "https://www.deezer.com/playlist/7983699971",
    }
    page = {"data": [chart_row(i) for i in range(1, 4)], "next": ""}
    with respx.mock:
        respx.get(f"{API}/playlist/7983699971").mock(
            return_value=httpx.Response(200, json=identity)
        )
        respx.get(f"{API}/playlist/7983699971/tracks").mock(
            return_value=httpx.Response(200, json=page)
        )
        playlist = asyncio.run(
            DeezerClient(cfg(), http=httpx.AsyncClient()).read(MusicKind.PLAYLIST, "7983699971")
        )
        urls = [str(call.request.url) for call in respx.calls]
    assert playlist.complete is True and len(playlist.tracks) == 3
    assert playlist.name == "My Playlist"
    assert playlist.cover == "https://cd.al/playlist.jpg", "the playlist's own cover"
    assert playlist.url == "https://www.deezer.com/playlist/7983699971"
    assert playlist.track_count == 3
    assert [t.order for t in playlist.tracks] == [1, 2, 3]
    assert [t.cover for t in playlist.tracks] == [f"https://cd.al/{i}.jpg" for i in (1, 2, 3)]
    assert urls == [
        f"{API}/playlist/7983699971",
        f"{API}/playlist/7983699971/tracks?index=1&limit=100",
    ], "identity first, then the paged track list"


def test_deezer_a_search_card_is_a_pointer_not_a_read():
    """Album/playlist hits become cards: complete=False, so nothing may prune on them."""
    albums = {"data": [{"id": 1153563571, "title": "The Album",
                        "link": "https://www.deezer.com/album/1153563571",
                        "cover_big": "https://cd.al/alb.jpg"}], "next": ""}
    with respx.mock:
        respx.get(f"{API}/search/album").mock(return_value=httpx.Response(200, json=albums))
        respx.get(f"{API}/search/playlist").mock(
            return_value=httpx.Response(200, json={"data": [], "next": ""})
        )
        cards, playlists = asyncio.run(
            DeezerClient(cfg(), http=httpx.AsyncClient()).search_cards("the album", 8)
        )
    assert playlists == []
    assert cards[0].name == "The Album" and cards[0].kind is MusicKind.ALBUM
    assert cards[0].complete is False and cards[0].tracks == []
    assert cards[0].track_count == 0, "a card that reports no count claims nothing"


def test_a_deezer_card_carries_the_track_count_the_source_reports():
    """The chart card states its size without anyone opening the list behind it."""
    albums = {"data": [
        {"id": 1153563571, "title": "The Album",
         "link": "https://www.deezer.com/album/1153563571",
         "cover_big": "https://cd.al/alb.jpg", "nb_tracks": 12},
        {"id": 1153563572, "title": "Odd Card",
         "link": "https://www.deezer.com/album/1153563572",
         "cover_big": "https://cd.al/alb2.jpg", "nb_tracks": "junk"},
    ], "next": ""}
    with respx.mock:
        respx.get(f"{API}/search/album").mock(return_value=httpx.Response(200, json=albums))
        respx.get(f"{API}/search/playlist").mock(
            return_value=httpx.Response(200, json={"data": [], "next": ""})
        )
        cards, _ = asyncio.run(
            DeezerClient(cfg(), http=httpx.AsyncClient()).search_cards("the album", 8)
        )
    assert cards[0].track_count == 12
    assert cards[1].track_count == 0, "junk counts as no count, never as a crash"


def test_a_partial_deezer_read_claims_no_track_count():
    """A read that hits its page cap without the cursor ending stays partial."""
    identity = {"id": 7983699971, "title": "My Playlist", "cover_xl": "", "link": ""}
    state = {"page": 0}

    def endless_page(request):
        # Every answer names a fresh cursor, so the reader keeps paging until
        # it hits its cap: a long list that never reported its end.
        state["page"] += 1
        first = state["page"] * 100 + 1
        return httpx.Response(
            200,
            json={
                "data": [chart_row(first + i) for i in range(100)],
                "next": (
                    "https://api.deezer.com/playlist/7983699971/tracks"
                    f"?index={first + 100}&limit=100"
                ),
            },
        )

    with respx.mock:
        respx.get(f"{API}/playlist/7983699971").mock(
            return_value=httpx.Response(200, json=identity)
        )
        respx.get(f"{API}/playlist/7983699971/tracks").mock(side_effect=endless_page)
        playlist = asyncio.run(
            DeezerClient(cfg(), http=httpx.AsyncClient()).read(MusicKind.PLAYLIST, "7983699971")
        )
    assert playlist.complete is False
    assert playlist.track_count == 0, "a slice of the list is not its length"


def test_deezer_an_error_payload_becomes_the_reason_the_source_failed():
    payload = {"error": {"code": 800, "message": "Invalid API application id"}}
    with respx.mock:
        respx.get(f"{API}/playlist/1").mock(return_value=httpx.Response(200, json=payload))
        with pytest.raises(MusicSourceError) as raised:
            asyncio.run(DeezerClient(cfg(), http=httpx.AsyncClient()).read(MusicKind.PLAYLIST, "1"))
    assert "Invalid API application id" in raised.value.message


# ---------------------------------------------------------------------------
# 1.1 Deezer genres and the global / genre chart


def test_deezer_genres_pin_all_first_and_keep_the_apis_order():
    with respx.mock:
        respx.get(f"{API}/genre").mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": [
                        {"id": 132, "name": "Rock"},
                        {"id": 0, "name": "All"},  # a duplicate All is not listed twice
                        {"id": "116", "name": "R&B"},
                        {"name": "no id"},
                        "not a row",
                        {"id": 85, "name": "Pop"},
                    ]
                },
            )
        )
        genres = asyncio.run(DeezerClient(cfg(), http=httpx.AsyncClient()).genres())
    assert genres == [
        MusicGenre("0", "All"),
        MusicGenre("132", "Rock"),
        MusicGenre("116", "R&B"),
        MusicGenre("85", "Pop"),
    ]
    assert genres[0].id == "0", "the global chart is the first choice"


def test_deezer_chart_parses_all_three_buckets_in_order_with_their_own_links():
    with respx.mock:
        respx.get(f"{API}/chart/0", params={"index": "1", "limit": "3"}).mock(
            return_value=httpx.Response(
                200,
                json=deezer_chart(
                    tracks=[chart_row(3), chart_row(1), chart_row(2)],
                    albums=[chart_card(1, "album"), chart_card(2, "album")],
                    playlists=[chart_card(3, "playlist")],
                ),
            )
        )
        chart = asyncio.run(DeezerClient(cfg(), http=httpx.AsyncClient()).chart("0", 3))
    assert [t.source_id for t in chart.tracks] == [
        "3000000003", "3000000001", "3000000002"
    ], "chart order is preserved, not sorted"
    assert [t.cover for t in chart.tracks] == [
        "https://cd.al/3.jpg", "https://cd.al/1.jpg", "https://cd.al/2.jpg"
    ]
    assert [c.name for c in chart.albums] == ["Album 1", "Album 2"]
    assert [c.url for c in chart.albums] == [
        "https://www.deezer.com/album/201", "https://www.deezer.com/album/202"
    ]
    assert chart.playlists[0].name == "Playlist 3"
    assert chart.playlists[0].url == "https://www.deezer.com/playlist/203"
    assert chart.playlists[0].cover == "https://cd.al/playlist-3.jpg"
    assert all(card.complete is False for card in (*chart.albums, *chart.playlists))
    assert chart.genres == [], "genres are gathered by the aggregate, not the chart reader"


def test_deezer_genre_chart_reads_the_genre_id_and_defaults_to_a_bounded_limit():
    with respx.mock:
        respx.get(
            f"{API}/chart/132", params={"index": "1", "limit": str(DEFAULT_CHART_LIMIT)}
        ).mock(return_value=httpx.Response(200, json=deezer_chart(tracks=[chart_row(8)])))
        chart = asyncio.run(DeezerClient(cfg(), http=httpx.AsyncClient()).chart("132"))
    assert [t.source_id for t in chart.tracks] == ["3000000008"]


def test_deezer_chart_honours_the_limit_for_each_bucket_independently():
    with respx.mock:
        respx.get(f"{API}/chart/0", params={"index": "1", "limit": "2"}).mock(
            return_value=httpx.Response(
                200,
                json=deezer_chart(
                    tracks=[chart_row(i) for i in range(1, 5)],
                    albums=[chart_card(i, "album") for i in range(1, 5)],
                    playlists=[chart_card(i, "playlist") for i in range(1, 5)],
                ),
            )
        )
        chart = asyncio.run(DeezerClient(cfg(), http=httpx.AsyncClient()).chart(0, 2))
    assert len(chart.tracks) == len(chart.albums) == len(chart.playlists) == 2
    assert [t.source_id for t in chart.tracks] == ["3000000001", "3000000002"]


def test_deezer_chart_skips_malformed_rows_without_losing_the_good_ones():
    with respx.mock:
        respx.get(f"{API}/chart/0", params={"index": "1", "limit": "5"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "tracks": {"data": [None, {}, "junk", chart_row(2), chart_row(1)], "total": 5},
                    "albums": {"data": [{"title": "no id"}, chart_card(1, "album")], "total": 2},
                    "playlists": {"data": [{"id": 9}], "total": 1},  # no title: not a card
                },
            )
        )
        chart = asyncio.run(DeezerClient(cfg(), http=httpx.AsyncClient()).chart(0, 5))
    assert [t.source_id for t in chart.tracks] == ["3000000002", "3000000001"]
    assert [c.name for c in chart.albums] == ["Album 1"]
    assert chart.playlists == []


def test_deezer_genres_and_chart_explain_empty_and_non_json_payloads():
    client = DeezerClient(cfg(), http=httpx.AsyncClient())
    with respx.mock:
        respx.get(f"{API}/genre").mock(return_value=httpx.Response(200, text="not json"))
        with pytest.raises(MusicSourceError) as raised:
            asyncio.run(client.genres())
    assert raised.value.source == "deezer" and "JSON" in raised.value.message

    for payload in ({}, {"data": []}, {"data": "not a list"}, {"data": [{"name": "no id"}]}):
        with respx.mock:
            respx.get(f"{API}/genre").mock(return_value=httpx.Response(200, json=payload))
            with pytest.raises(MusicSourceError):
                asyncio.run(client.genres())

    with respx.mock:
        respx.get(f"{API}/chart/0").mock(
            return_value=httpx.Response(200, json={"error": {"message": "quota exceeded"}})
        )
        with pytest.raises(MusicSourceError) as raised:
            asyncio.run(client.chart("0"))
    assert "quota exceeded" in raised.value.message
    with respx.mock:
        respx.get(f"{API}/chart/0").mock(return_value=httpx.Response(200, json={}))
        with pytest.raises(MusicSourceError):
            asyncio.run(client.chart("0"))


class ChartClient:
    """A Deezer stand-in for aggregate isolation: each half can fail separately."""

    def __init__(self, *, chart_fails: bool = False, genres_fail: bool = False) -> None:
        self.chart_fails = chart_fails
        self.genres_fail = genres_fail

    async def chart(self, genre="0", limit=0):  # noqa: ANN001 - duck-typed client
        if self.chart_fails:
            raise MusicSourceError("deezer", "chart is down")
        return ChartData(tracks=[deezer_track(1)])

    async def genres(self):  # noqa: ANN001 - duck-typed client
        if self.genres_fail:
            raise MusicSourceError("deezer", "genres are down")
        return [MusicGenre("0", "All"), MusicGenre("132", "Rock")]


def test_charts_keeps_genres_when_the_chart_fails_and_reports_the_error():
    music = MusicSources(
        cfg(), spotify=Silent(), deezer=ChartClient(chart_fails=True), youtube=Silent()
    )
    data, errors = asyncio.run(music.charts("songs"))
    assert data.tracks == []
    assert data.genres[0] == MusicGenre("0", "All")
    assert errors == {"deezer": "chart is down"}


def test_charts_keeps_the_chart_when_the_genre_list_fails():
    music = MusicSources(
        cfg(), spotify=Silent(), deezer=ChartClient(genres_fail=True), youtube=Silent()
    )
    data, errors = asyncio.run(music.charts("albums", "132", 5))
    assert [t.source_id for t in data.tracks] == ["3000000001"]
    assert data.genres == [], "a failed genre list contributes no choices"
    assert errors == {"deezer": "genres are down"}


# ---------------------------------------------------------------------------
# 3.3 the pasted-link classifier


@pytest.mark.parametrize(
    "url, source, kind, ref",
    [
        (
            "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
            "spotify", "playlist", "37i9dQZF1DXcBWIGoYBM5M",
        ),
        (
            "https://open.spotify.com/intl-de/album/1153563571",
            "spotify", "album", "1153563571",
        ),
        (
            "https://open.spotify.com/artist/6Jg7BFjrZMtjoNVtdjtrel",
            "spotify", "artist", "6Jg7BFjrZMtjoNVtdjtrel",
        ),
        ("http://www.deezer.com/playlist/7983699971", "deezer", "playlist", "7983699971"),
        (
            "https://www.deezer.com/en/album/1153563571",
            "deezer", "album", "1153563571",
        ),
        (
            "https://music.youtube.com/playlist?list=RDAMVMq_2zG9z0o",
            "youtube_music", "playlist", "RDAMVMq_2zG9z0o",
        ),
        ("https://www.youtube.com/watch?v=DIoJzAXugBI", "youtube_music", "track", "DIoJzAXugBI"),
    ],
)
def test_pasted_links_route_to_the_handler_for_their_kind(url, source, kind, ref):
    link = parse_link(url)
    assert link is not None
    assert (link.source.value, link.kind.value, link.ref) == (source, kind, ref)


def test_a_personal_spotify_mix_is_refused_with_an_explanation_rather_than_fetched():
    """A mix looks exactly like a playlist, and the reason is worth telling.

    "Not recognized" would leave the user thinking the link was junk; the
    refusal says Onyx would be downloading a stranger's mix.
    """
    with pytest.raises(MusicSourceError) as raised:
        parse_link("https://open.spotify.com/user/bibd010/playlist/37i9dQZF1DXcBWIGoYBM5M")
    assert "personal" in raised.value.message and "key" in raised.value.message
    assert raised.value.source == "spotify"


def test_a_link_onyx_cannot_read_is_none_rather_than_a_guess():
    assert parse_link("https://example.com/song.mp3") is None
    assert parse_link("james fowler") is None
    assert parse_link("") is None


def test_an_unreadable_track_link_is_a_refusal_with_a_reason_not_a_crash():
    """A bare track URL is a link the embed reader cannot list: the page is a
    player, not a track list.  ``resolve`` hands the reader's sentence back as
    a named refusal so the route can say why, instead of raising into a bare
    500 that tells a person nothing."""
    music = MusicSources(
        cfg(),
        spotify=Boom("Spotify's page carried no track list"),
        deezer=Calm(),
        youtube=Silent(),
    )
    playlist, errors = asyncio.run(music.resolve("https://open.spotify.com/track/TRK001"))
    assert playlist is None
    assert errors == {"spotify": "Spotify's page carried no track list"}


# ---------------------------------------------------------------------------
# 3.4 failure isolation


class Boom:
    """A client whose every read raises: a source that is down or blocked."""

    def __init__(self, message: str = "connection reset") -> None:
        self.message = message

    def _fail(self):
        raise MusicSourceError("spotify", self.message)

    async def read(self, kind, ref, covers: bool = True):  # noqa: ANN001 - duck-typed client
        self._fail()

    async def trending(self, limit: int = 0):
        self._fail()

    async def search_tracks(self, query, limit: int = 0):
        self._fail()

    async def search_cards(self, query, limit: int = 0):
        self._fail()

    async def _page(self, url: str) -> str:  # used by the best-effort Spotify search path
        self._fail()


class Calm:
    """A client that answers, to prove the other sources' results survive."""

    async def trending(self, limit: int = 0):
        return [deezer_track(1)]

    async def search_tracks(self, query, limit: int = 0):
        return [deezer_track(1)]

    async def search_cards(self, query, limit: int = 0):
        return [], []

    async def read(self, kind, ref, covers: bool = True):
        return None


class Silent:
    """A source that answers with nothing (YouTube Music's unreadable feed)."""

    async def trending(self, limit: int = 0):
        return []

    async def search_tracks(self, query, limit: int = 0):
        return []

    async def search_cards(self, query, limit: int = 0):
        return [], []

    async def read(self, kind, ref, covers: bool = True):
        return None

    async def _page(self, url: str) -> str:
        # Spotify's search page as an A/B shell: a page, but no track list.
        return "<html><body>nothing</body></html>"


def test_one_source_failing_leaves_the_other_sources_results_intact():
    """Task 3.4: the failed source contributes an empty set and one error line."""
    music = MusicSources(cfg(), spotify=Boom(), deezer=Calm(), youtube=Silent())
    tracks, errors = asyncio.run(music.trending(40))
    assert [t.source_id for t in tracks] == ["3000000001"], "the answering source is intact"
    assert errors == {"spotify": "connection reset"}, errors


def test_a_rail_still_loads_when_every_source_is_quiet():
    music = MusicSources(cfg(), spotify=Silent(), deezer=Silent(), youtube=Silent())
    tracks, errors = asyncio.run(music.trending(40))
    assert tracks == [] and errors == {}


def test_search_reports_no_results_without_failing_the_page():
    """A query nothing can match is "no results", not an exception."""
    music = MusicSources(cfg(), spotify=Silent(), deezer=Silent(), youtube=Silent())
    buckets, errors = asyncio.run(music.search("zzzz nothing", 30))
    assert (buckets.tracks, buckets.albums, buckets.playlists) == ([], [], [])
    assert errors == {}


def test_search_reports_what_failed_when_nothing_answered():
    """An empty search is never an exception; the reasons ride along in ``errors``.

    Spotify is absent from the map on purpose: it has no keyless search API,
    only an A/B-gated page, so a refusal there reads as "nothing" rather than
    a failure to explain.  Whether "empty + every source failed" deserves a
    500 is the route's call, made from this map.
    """
    music = MusicSources(cfg(), spotify=Boom(), deezer=Boom("timed out"), youtube=Boom("gone"))
    buckets, errors = asyncio.run(music.search("anything", 30))
    assert (buckets.tracks, buckets.albums, buckets.playlists) == ([], [], [])
    assert errors["deezer"] == "timed out"
    assert errors["youtube_music"] == "gone"
    assert "spotify" not in errors, "the search page is best-effort, not a failed source"


def test_status_marks_only_the_failing_source_offline():
    music = MusicSources(cfg(), spotify=Boom(), deezer=Calm(), youtube=Silent())
    state = asyncio.run(music.status())
    assert state["spotify"]["status"] == "offline"
    assert "connection reset" in state["spotify"]["detail"]
    assert state["deezer"]["status"] == "online"
    assert state["youtube_music"]["status"] == "empty", "answered, but nothing to show"


def test_music_can_be_switched_off_without_probing_anything():
    music = MusicSources(
        Config(values=dict(DEFAULTS, music_enabled=False)),
        spotify=Boom(),
        deezer=Calm(),
        youtube=Silent(),
    )
    state = asyncio.run(music.status())
    assert {name: value["status"] for name, value in state.items()} == {
        "spotify": "disabled",
        "deezer": "disabled",
        "youtube_music": "disabled",
    }


# ---------------------------------------------------------------------------
# 1.3 artwork belongs to the track, never to its playlist


def test_spotify_rows_keep_only_their_own_art_not_the_playlist_cover():
    """A list's art stays on the playlist object; an artless row stays blank.

    Copying the playlist cover onto every row was the bug: a playlist spanning
    several albums showed the same picture for each song.  Blank is honest —
    the UI shows initials until that row's own page answers.
    """
    own = "https://i.scdn.co/own.jpg"
    with respx.mock:
        respx.get(f"{EMBED}/playlist/XYZ").mock(
            return_value=httpx.Response(200, text=embed_html([row(1), row(2, art=own)]))
        )
        respx.get(f"{EMBED}/track/TRK001").mock(
            return_value=httpx.Response(403, text="denied")
        )
        respx.get(f"{EMBED}/track/TRK002").mock(
            return_value=httpx.Response(403, text="denied")
        )
        playlist = asyncio.run(
            SpotifyClient(cfg(), http=httpx.AsyncClient()).read(MusicKind.PLAYLIST, "XYZ")
        )
    assert playlist is not None
    assert playlist.cover == "https://i.scdn.co/big.jpg", "the playlist keeps its own art"
    assert playlist.tracks[0].cover == "", "no art of its own: initials, not the list's cover"
    assert playlist.tracks[1].cover == own, "a row's own art is never overwritten"


def test_spotify_rows_get_their_albums_metadata_from_their_own_pages():
    """Each row's own page supplies its album, album id and cover, not the list's.

    A page that refuses costs that row alone: its text metadata stays and its
    cover stays blank, which is what the initials fallback is for.
    """
    with respx.mock:
        respx.get(f"{EMBED}/playlist/XYZ").mock(
            return_value=httpx.Response(200, text=embed_html([row(1), row(2)]))
        )
        respx.get(f"{EMBED}/track/TRK001").mock(
            return_value=httpx.Response(
                200,
                text=track_html("https://i.scdn.co/album-1.jpg", "Album One", "ALB001"),
            )
        )
        respx.get(f"{EMBED}/track/TRK002").mock(return_value=httpx.Response(403, text="denied"))
        playlist = asyncio.run(
            SpotifyClient(cfg(), http=httpx.AsyncClient()).read(MusicKind.PLAYLIST, "XYZ")
        )
    assert playlist is not None
    # The 640px image wins over the 300px one: the row shows the album, sharp.
    first = playlist.tracks[0]
    assert first.cover == "https://i.scdn.co/album-1.jpg"
    # The row already named its album, so only the missing id is filled in.
    assert (first.album, first.album_id) == ("Album 1", "ALB001")
    second = playlist.tracks[1]
    assert second.cover == "", "a refusal does not substitute the playlist cover"
    assert (second.album, second.album_id) == ("Album 2", "")


def test_a_read_without_enrichment_does_not_read_the_rows_own_pages():
    """A rail that only needs a name and a list does not pay for per-row lookups."""
    with respx.mock:
        respx.get(f"{EMBED}/playlist/XYZ").mock(
            return_value=httpx.Response(200, text=embed_html([row(1), row(2)]))
        )
        respx.get(f"{EMBED}/track/TRK001").mock(
            return_value=httpx.Response(200, text=track_html("https://i.scdn.co/album-1.jpg"))
        )
        playlist = asyncio.run(
            SpotifyClient(cfg(), http=httpx.AsyncClient()).read(
                MusicKind.PLAYLIST, "XYZ", covers=False
            )
        )
        requested = [str(call.request.url) for call in respx.calls]
    assert playlist is not None
    assert requested == [f"{EMBED}/playlist/XYZ"], "no per-track page was read"
    assert [track.cover for track in playlist.tracks] == ["", ""], "initials-friendly blanks"
    assert playlist.cover == "https://i.scdn.co/big.jpg", "the playlist still has its own art"


class GateSession:
    """A session that records how many track pages are open at the same time."""

    def __init__(self, count: int) -> None:
        self.pages = {
            f"{EMBED}/playlist/XYZ": embed_html([row(i) for i in range(1, count + 1)])
        }
        for index in range(1, count + 1):
            self.pages[f"{EMBED}/track/TRK{index:03d}"] = track_html(
                f"https://i.scdn.co/album-{index}.jpg", f"Album {index}", f"ALB{index:03d}"
            )
        self.active = 0
        self.peak = 0

    async def get(self, url: str, *, timeout: float = 12.0):  # noqa: ANN001
        if url.startswith(f"{EMBED}/track/"):
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0)
            self.active -= 1
        return httpx.Response(200, text=self.pages[url])


def test_spotify_enrichment_is_bounded_to_eight_parallel_page_reads():
    """Bounded concurrency: enough pages to be quick, few enough not to be refused."""
    session = GateSession(20)
    playlist = asyncio.run(
        SpotifyClient(cfg(), http=session).read(MusicKind.PLAYLIST, "XYZ")
    )
    assert playlist is not None
    assert 1 < session.peak <= 8, f"peak concurrency was {session.peak}"
    assert all(track.cover for track in playlist.tracks)


def test_enrich_fills_one_tracks_metadata_from_its_own_page():
    track = MusicTrack(source=MusicSource.SPOTIFY, source_id="TRK001", title="Track 1")
    music = MusicSources(cfg(), spotify=SpotifyClient(cfg(), http=httpx.AsyncClient()),
                         deezer=Silent(), youtube=Silent())
    with respx.mock:
        respx.get(f"{EMBED}/track/TRK001").mock(
            return_value=httpx.Response(
                200, text=track_html("https://i.scdn.co/album-1.jpg", "Album One", "ALB001")
            )
        )
        asyncio.run(music.enrich("spotify", track))
    assert (track.album, track.album_id, track.cover) == (
        "Album One", "ALB001", "https://i.scdn.co/album-1.jpg"
    )


class Exploding:
    """A client whose enrichment fails in one of the expected best-effort ways."""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    async def enrich(self, track: MusicTrack) -> None:
        raise self.exc


@pytest.mark.parametrize(
    "failure",
    [MusicSourceError("spotify", "refused"), DependencyUnavailable("no binary")],
)
def test_enrich_swallows_source_and_binary_failures(failure):
    track = MusicTrack(source=MusicSource.SPOTIFY, source_id="TRK001", title="Track 1")
    music = MusicSources(cfg(), spotify=Exploding(failure), deezer=Silent(), youtube=Silent())
    asyncio.run(music.enrich("spotify", track))  # must not raise
    assert (track.album, track.album_id, track.cover) == ("", "", "")


def test_enrich_ignores_an_unknown_source():
    track = MusicTrack(source=MusicSource.SPOTIFY, source_id="TRK001")
    music = MusicSources(cfg(), spotify=Exploding(RuntimeError("boom")),
                         deezer=Silent(), youtube=Silent())
    asyncio.run(music.enrich("nowhere", track))


class Counting:
    """A client that records which rows it was asked to enrich."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def enrich(self, track: MusicTrack) -> None:
        self.calls.append(track.source_id)
        track.cover = "https://i.scdn.co/enriched.jpg"


def blank_track(index: int, filled: bool = False) -> MusicTrack:
    track = MusicTrack(source=MusicSource.SPOTIFY, source_id=f"TRK{index:03d}")
    if filled:
        track.album = "Already Known"
        track.album_id = "ALBKNOWN"
        track.cover = "https://i.scdn.co/known.jpg"
    return track


def test_enrich_collection_does_not_re_enrich_a_track_that_already_has_metadata():
    """An unchanged row costs nothing on the next sweep."""
    counter = Counting()
    playlist = MusicPlaylist(
        source=MusicSource.SPOTIFY,
        tracks=[blank_track(1, filled=True), blank_track(2)],
    )
    returned = asyncio.run(
        MusicSources(cfg(), spotify=counter, deezer=Silent(), youtube=Silent()).enrich_collection(
            playlist
        )
    )
    assert returned is playlist
    assert counter.calls == ["TRK002"], "the filled row was not looked up again"
    assert playlist.tracks[0].cover == "https://i.scdn.co/known.jpg"
    assert playlist.tracks[1].cover == "https://i.scdn.co/enriched.jpg"


def test_enrich_collection_only_touches_the_visible_window():
    counter = Counting()
    playlist = MusicPlaylist(
        source=MusicSource.SPOTIFY,
        tracks=[blank_track(i) for i in range(1, 5)],
    )
    asyncio.run(
        MusicSources(cfg(), spotify=counter, deezer=Silent(), youtube=Silent())
        .enrich_collection(playlist, limit=2)
    )
    assert counter.calls == ["TRK001", "TRK002"]
    assert playlist.tracks[3].cover == "", "beyond the window: untouched"


def test_enrich_collection_defaults_to_twenty_visible_tracks():
    counter = Counting()
    playlist = MusicPlaylist(
        source=MusicSource.SPOTIFY,
        tracks=[blank_track(i) for i in range(1, 26)],
    )
    asyncio.run(
        MusicSources(cfg(), spotify=counter, deezer=Silent(), youtube=Silent())
        .enrich_collection(playlist)
    )
    assert len(counter.calls) == 20


def test_a_deezer_read_gives_every_row_its_own_album_art():
    """Deezer is the opposite case: its rows carry art, so nothing is inherited."""
    with respx.mock:
        respx.get(f"{API}/chart/0/tracks").mock(
            return_value=httpx.Response(
                200, json={"data": [chart_row(i) for i in (1, 2)], "next": ""}
            )
        )
        tracks = asyncio.run(DeezerClient(cfg(), http=httpx.AsyncClient()).trending(10))
    assert [track.cover for track in tracks] == ["https://cd.al/1.jpg", "https://cd.al/2.jpg"]


def test_a_row_with_no_art_at_any_level_stays_blank_for_the_placeholder():
    """Spotify's search page has no cover for the track or its album.

    Blank is the honest answer here, and the view's initials placeholder is what
    the spec allows for exactly this case; inventing art would promise a picture
    that belongs to no recording.
    """
    payload = {"props": {"pageProps": {"state": {"data": {"entity": {"items": [row(1), row(2)]}}}}}}
    blob = json.dumps(payload)
    html = f'<html><script id="__NEXT_DATA__" type="application/json">{blob}</script></html>'
    with respx.mock:
        respx.get("https://open.spotify.com/search/anything").mock(
            return_value=httpx.Response(200, text=html)
        )
        quiet = {"data": [], "next": ""}
        respx.get(f"{API}/search/track").mock(return_value=httpx.Response(200, json=quiet))
        respx.get(f"{API}/search/album").mock(return_value=httpx.Response(200, json=quiet))
        respx.get(f"{API}/search/playlist").mock(return_value=httpx.Response(200, json=quiet))
        music = MusicSources(
            cfg(),
            spotify=SpotifyClient(cfg(), http=httpx.AsyncClient()),
            deezer=DeezerClient(cfg(), http=httpx.AsyncClient()),
            youtube=Silent(),
        )
        buckets, _errors = asyncio.run(music.search("anything", 30))
    assert [track.source for track in buckets.tracks] == [MusicSource.SPOTIFY, MusicSource.SPOTIFY]
    assert [track.cover for track in buckets.tracks] == ["", ""]


# ---------------------------------------------------------------------------
# 11.4 the trending rail interleaves Spotify's editorial playlists


def rail_track(index: int, rail: str) -> MusicTrack:
    return MusicTrack(
        source=MusicSource.SPOTIFY,
        source_id=f"{rail}-{index}",
        title=f"{rail} Track {index}",
        artist=f"{rail} Artist {index}",
        cover=f"https://covers/{rail}.jpg",
    )


class Railed:
    """A Spotify stand-in whose editorial rails each carry their own tracks.

    The rails are keyed by the real playlist ids, so the interleave under test
    is the one that runs against the site, not a lookalike.
    """

    def __init__(self, rails: dict[str, list[MusicTrack]]) -> None:
        self.rails = rails

    async def read(self, kind, ref, covers: bool = True):  # noqa: ANN001 - duck-typed client
        tracks = self.rails.get(ref)
        if tracks is None:
            return None
        return MusicPlaylist(
            source=MusicSource.SPOTIFY,
            playlist_id=ref,
            name=ref,
            cover=f"https://covers/{ref}.jpg",
            kind=kind,
            tracks=list(tracks),
        )


def test_trending_interleaves_the_editorial_rails_deduplicated():
    """One playlist's whole tranche used to be the entire chart: one image on
    every row.  One row per rail per pass keeps the chart varied using each
    track's own cover, and a track listed in two rails keeps its first row.
    The fake rails below carry their own covers; no playlist cover is copied
    onto a row by the aggregate.
    """
    rails: dict[str, list[MusicTrack]] = {}
    for number, (rail_id, _label) in enumerate(SPOTIFY_RAILS[:3]):
        rails[rail_id] = [rail_track(i, f"r{number}") for i in range(3)]
    # Listed in two rails: it keeps the row (and cover) of the first.
    shared = MusicTrack(
        source=MusicSource.SPOTIFY,
        source_id="SHARED",
        title="Shared",
        artist="X",
        cover="https://covers/r0.jpg",
    )
    rails[SPOTIFY_RAILS[0][0]].append(shared)
    rails[SPOTIFY_RAILS[1][0]].append(shared)

    music = MusicSources(cfg(), spotify=Railed(rails), deezer=Silent(), youtube=Silent())
    tracks, errors = asyncio.run(music.trending(10))

    assert errors == {}
    first_rows = [t.source_id for t in tracks[:3]]
    assert first_rows == ["r0-0", "r1-0", "r2-0"], "one row per rail per pass"
    assert [t.source_id for t in tracks].count("SHARED") == 1, "listed twice, shown once"
    assert {t.cover for t in tracks} == {
        "https://covers/r0.jpg",
        "https://covers/r1.jpg",
        "https://covers/r2.jpg",
    }, "every rail's cover appears: the chart is not one image repeated"


def test_one_rail_down_costs_only_its_own_rows():
    """A rail that fails drops out of the chart; the others still fill it and
    the source reports no error, because the source as a whole answered."""

    class PartiallyDown(Railed):
        async def read(self, kind, ref, covers: bool = True):  # noqa: ANN001
            if ref == SPOTIFY_RAILS[1][0]:
                raise MusicSourceError("spotify", "rail down")
            return await super().read(kind, ref, covers=covers)

    music = MusicSources(
        cfg(),
        spotify=PartiallyDown({SPOTIFY_RAILS[0][0]: [rail_track(i, "a") for i in range(2)]}),
        deezer=Silent(),
        youtube=Silent(),
    )
    tracks, errors = asyncio.run(music.trending(10))

    assert errors == {}
    assert [t.source_id for t in tracks] == ["a-0", "a-1"]


def test_every_rail_down_is_the_source_failing():
    class AllDown:
        async def read(self, kind, ref, covers: bool = True):  # noqa: ANN001
            raise MusicSourceError("spotify", "connection reset")

    music = MusicSources(cfg(), spotify=AllDown(), deezer=Silent(), youtube=Silent())
    tracks, errors = asyncio.run(music.trending(10))

    assert tracks == []
    assert errors == {"spotify": "connection reset"}


# ---------------------------------------------------------------------------
# Spotify 429 regression: the embed page rate-limits, so one playlist read must
# not flood it, and a transient 429 must not become a hard failure.


def test_music_sources_read_enriches_only_visible_tracks():
    """A 98-track playlist must not cost 98 per-track Spotify page reads."""

    class CountingSpotify:
        def __init__(self) -> None:
            self.read_covers: list[bool] = []
            self.enriched: list[str] = []

        async def read(self, kind, ref, covers: bool = True):  # noqa: ANN001
            self.read_covers.append(covers)
            return MusicPlaylist(
                source=MusicSource.SPOTIFY,
                playlist_id=ref,
                name="Big Playlist",
                kind=kind,
                tracks=[
                    MusicTrack(
                        source=MusicSource.SPOTIFY,
                        source_id=f"T{i}",
                        title=f"Track {i}",
                        artist="Artist",
                    )
                    for i in range(1, 26)
                ],
            )

        async def enrich(self, track: MusicTrack) -> None:
            self.enriched.append(track.source_id)

    fake = CountingSpotify()
    music = MusicSources(cfg(), spotify=fake, deezer=Silent(), youtube=Silent())
    playlist = asyncio.run(music.read("spotify", MusicKind.PLAYLIST, "BIG"))

    assert playlist is not None and len(playlist.tracks) == 25
    assert fake.read_covers == [False], "the aggregate read must not ask for full enrichment"
    assert fake.enriched == [f"T{i}" for i in range(1, 21)], "only the first 20 visible rows"


def test_spotify_retries_a_transient_429_and_succeeds():
    """One 429 followed by a 200 loads the playlist instead of failing the route."""

    class FlakySession:
        def __init__(self) -> None:
            self.calls = 0

        async def get(self, url: str, *, timeout: float = 12.0):
            self.calls += 1
            if self.calls == 1:
                return httpx.Response(429, text="Too Many Requests", headers={"Retry-After": "0"})
            return httpx.Response(200, text=embed_html([row(1)]))

    session = FlakySession()
    delays: list[float] = []

    async def record_sleep(seconds: float) -> None:
        delays.append(seconds)

    playlist = asyncio.run(
        SpotifyClient(cfg(), http=session, sleeper=record_sleep).read(
            MusicKind.PLAYLIST, "XYZ", covers=False
        )
    )

    assert playlist is not None and len(playlist.tracks) == 1
    assert session.calls == 2, "the failed page is retried once"
    assert len(delays) == 1 and delays[0] >= 1.0, "backed off before retrying"


def test_spotify_exhausted_429_is_an_actionable_error():
    """After the retry budget, a rate limit says so rather than leaking a bare status."""

    class AlwaysLimited:
        async def get(self, url: str, *, timeout: float = 12.0):
            return httpx.Response(429, text="Too Many Requests")

    async def no_sleep(seconds: float) -> None:
        return None

    with pytest.raises(MusicSourceError) as raised:
        asyncio.run(
            SpotifyClient(cfg(), http=AlwaysLimited(), sleeper=no_sleep).read(
                MusicKind.PLAYLIST, "XYZ", covers=False
            )
        )
    assert "rate" in raised.value.message.lower()
    assert "429" in raised.value.message
