"""Format-aware tagging, artwork, and container normalization.

Every fixture here is generated in-process: a few bytes that mutagen accepts
as a minimal MP3/FLAC/Ogg stream, fake JPEG/PNG magic, and a fake ffmpeg
runner.  No test touches a network, a codec, or a real binary.
"""

from __future__ import annotations

import base64
import struct
from pathlib import Path

import httpx
import pytest
from mutagen.flac import FLAC, Picture
from mutagen.id3 import ID3
from mutagen.mp4 import MP4Cover
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from arr.config.settings import DEFAULTS, Config
from arr.core.models import MusicTrack
from arr.music import tagging
from arr.music.errors import DependencyUnavailable, TrackUnavailable
from arr.music.tagging import Tagger, fetch_artwork, read_embedded_artwork


def cfg(**over) -> Config:
    return Config(values=dict(DEFAULTS, **over))


def track(**over) -> MusicTrack:
    values = dict(
        source_id="D1",
        artist="Wanted Artist",
        title="Wanted Title",
        album="Wanted Album",
        track_number=3,
        duration_ms=180_000,
    )
    values.update(over)
    return MusicTrack(**values)


def jpeg_bytes() -> bytes:
    return b"\xff\xd8\xff" + b"a tiny JPEG, honest"


def png_bytes() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"a tiny PNG, honest"


def webp_bytes() -> bytes:
    return b"RIFF" + struct.pack("<I", 16) + b"WEBP" + b"VP8X fake webp data"


def tiny_mp3(path: Path) -> Path:
    path.write_bytes(b"not a real MPEG frame, but ID3 can still be attached")
    return path


def tiny_flac(path: Path) -> Path:
    """A FLAC stream with only its mandatory STREAMINFO block."""
    packed = (44100 << 44) | ((2 - 1) << 41) | ((16 - 1) << 36)
    streaminfo = (
        struct.pack(">HH", 4096, 4096)
        + b"\x00" * 6
        + packed.to_bytes(8, "big")
        + b"\x00" * 16
    )
    path.write_bytes(b"fLaC" + bytes([0x80]) + len(streaminfo).to_bytes(3, "big") + streaminfo)
    return path


def _ogg_pages(packets: list[bytes], serial: int = 42) -> bytes:
    out = b""
    for i, packet in enumerate(packets):
        page = tagging_OggPage(packet, i, serial, i == 0, i == len(packets) - 1)
        out += page
    return out


def tagging_OggPage(packet: bytes, sequence: int, serial: int, first: bool, last: bool) -> bytes:
    from mutagen.ogg import OggPage

    page = OggPage.from_packets([packet], sequence=sequence)[0]
    page.serial = serial
    page.sequence = sequence
    page.first = first
    page.last = last
    return page.write()


def tiny_opus(path: Path) -> Path:
    head = (
        b"OpusHead"
        + bytes([1, 2])
        + struct.pack("<H", 0)
        + struct.pack("<I", 48000)
        + struct.pack("<h", 0)
        + bytes([0])
    )
    tags = b"OpusTags" + struct.pack("<I", 4) + b"onyx" + struct.pack("<I", 0)
    path.write_bytes(_ogg_pages([head, tags]))
    return path


def tiny_vorbis(path: Path) -> Path:
    ident = (
        b"\x01vorbis"
        + struct.pack("<I", 0)
        + bytes([2])
        + struct.pack("<I", 48000)
        + struct.pack("<i", 0)
        + struct.pack("<i", 128000)
        + struct.pack("<i", 0)
        + bytes([0xB8, 1])
    )
    comment = b"\x03vorbis" + struct.pack("<I", 4) + b"onyx" + struct.pack("<I", 0) + bytes([1])
    setup = b"\x05vorbis" + b"\x00" * 4
    path.write_bytes(_ogg_pages([ident, comment, setup]))
    return path


def jpeg_response(content: bytes = b"", mime: str = "image/jpeg", status: int = 200):
    return httpx.Response(
        status,
        content=content or jpeg_bytes(),
        headers={"content-type": mime},
        request=httpx.Request("GET", "https://img.test/cover.jpg"),
    )


class FakeClient:
    """A sync artwork HTTP client that records the call and returns one answer."""

    def __init__(self, response=None, exc: Exception | None = None) -> None:
        self.response = response
        self.exc = exc
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs) -> httpx.Response:
        self.calls.append((url, kwargs))
        if self.exc is not None:
            raise self.exc
        return self.response


class RecordingMP4(dict):
    instances: list[RecordingMP4] = []

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        self.saved = False
        RecordingMP4.instances.append(self)

    def save(self) -> None:
        self.saved = True


# ---------------------------------------------------------------------------
# 2.1 source-owned text tags and embedded pictures


def test_id3_tags_come_from_the_wanted_track(tmp_path: Path):
    path = tiny_mp3(tmp_path / "song.mp3")
    result = Tagger(cfg()).tag(
        path,
        track(artist="Kali Zaythet", title="Don't: Stop", album="Re: Rewind", track_number=7),
    )
    assert result == path
    tags = ID3(result)
    assert tags["TIT2"].text == ["Don't: Stop"]
    assert tags["TPE1"].text == ["Kali Zaythet"]
    assert tags["TALB"].text == ["Re: Rewind"]
    assert tags["TRCK"].text == ["7"]


def test_flac_tags_and_jpeg_picture(tmp_path: Path):
    path = tiny_flac(tmp_path / "song.flac")
    Tagger(cfg()).tag(path, track(), artwork=jpeg_bytes(), artwork_mime="image/jpeg")
    audio = FLAC(path)
    assert audio["title"] == ["Wanted Title"]
    assert audio["artist"] == ["Wanted Artist"]
    assert audio["album"] == ["Wanted Album"]
    assert audio["tracknumber"] == ["3"]
    pictures = audio.pictures
    assert len(pictures) == 1
    assert pictures[0].mime == "image/jpeg"
    assert pictures[0].data == jpeg_bytes()


def test_ogg_opus_tags_and_png_picture(tmp_path: Path):
    path = tiny_opus(tmp_path / "song.opus")
    Tagger(cfg()).tag(path, track(), artwork=png_bytes(), artwork_mime="image/png")
    audio = OggOpus(path)
    assert audio["title"] == ["Wanted Title"]
    assert audio["artist"] == ["Wanted Artist"]
    assert audio["album"] == ["Wanted Album"]
    blocks = audio.tags.get("metadata_block_picture", [])
    assert len(blocks) == 1
    picture = Picture(base64.b64decode(blocks[0]))
    assert picture.mime == "image/png"
    assert picture.data == png_bytes()


def test_ogg_vorbis_tags_and_picture(tmp_path: Path):
    path = tiny_vorbis(tmp_path / "song.ogg")
    Tagger(cfg()).tag(path, track(track_number=11), artwork=jpeg_bytes(), artwork_mime="image/jpeg")
    audio = OggVorbis(path)
    assert audio["title"] == ["Wanted Title"]
    assert audio["tracknumber"] == ["11"]
    assert len(audio.tags.get("metadata_block_picture", [])) == 1


def test_mp4_tags_and_cover_atom(tmp_path: Path, monkeypatch):
    RecordingMP4.instances = []
    monkeypatch.setattr(tagging, "MP4", RecordingMP4)
    path = tiny_mp3(tmp_path / "song.m4a")
    Tagger(cfg()).tag(path, track(track_number=4), artwork=png_bytes(), artwork_mime="image/png")
    created = RecordingMP4.instances
    assert len(created) == 1 and created[0].saved
    assert created[0]["\xa9nam"] == ["Wanted Title"]
    assert created[0]["\xa9ART"] == ["Wanted Artist"]
    assert created[0]["\xa9alb"] == ["Wanted Album"]
    assert created[0]["trkn"] == [(4, 0)]
    cover = created[0]["covr"][0]
    assert isinstance(cover, MP4Cover)
    assert cover.imageformat == MP4Cover.FORMAT_PNG
    assert bytes(cover) == png_bytes()


def test_jpeg_and_png_are_embedded_without_a_converter(tmp_path: Path):
    calls: list[list[str]] = []

    def runner(args):
        calls.append(list(args))
        return 0, b"", b""

    path = tiny_mp3(tmp_path / "song.mp3")
    Tagger(cfg(), runner=runner).tag(path, track(), artwork=jpeg_bytes(), artwork_mime="image/jpeg")
    other = tiny_mp3(path.with_name("other.mp3"))
    Tagger(cfg(), runner=runner).tag(other, track(), artwork=png_bytes(), artwork_mime="image/png")
    assert calls == [], "JPEG/PNG need no ffmpeg at all"
    assert ID3(path).getall("APIC")[0].mime == "image/jpeg"
    assert ID3(path.with_name("other.mp3")).getall("APIC")[0].mime == "image/png"


def test_no_artwork_argument_embeds_no_picture(tmp_path: Path):
    """There is no playlist-cover fallback: no art in means no art on disk."""
    path = tiny_mp3(tmp_path / "song.mp3")
    Tagger(cfg()).tag(path, track())
    assert ID3(path).getall("APIC") == []
    assert ID3(path)["TIT2"].text == ["Wanted Title"]


def test_invalid_artwork_is_skipped_but_text_tags_survive(tmp_path: Path):
    path = tiny_mp3(tmp_path / "song.mp3")
    Tagger(cfg()).tag(path, track(), artwork=b"definitely not an image", artwork_mime="image/jpeg")
    tags = ID3(path)
    assert tags["TIT2"].text == ["Wanted Title"]
    assert tags.getall("APIC") == []


# ---------------------------------------------------------------------------
# 2.2 artwork validation, conversion, and lossless container remux


def test_fetch_artwork_returns_valid_jpeg_with_a_descriptive_user_agent():
    client = FakeClient(jpeg_response())
    data, mime = fetch_artwork("https://img.test/cover.jpg", cfg(), client=client)
    assert data == jpeg_bytes() and mime == "image/jpeg"
    url, kwargs = client.calls[0]
    assert url == "https://img.test/cover.jpg"
    assert "Onyx" in kwargs["headers"]["User-Agent"]
    assert kwargs["follow_redirects"] is True


@pytest.mark.parametrize(
    "response",
    [
        jpeg_response(status=404),
        jpeg_response(content=b"<html>not an image</html>"),
        jpeg_response(mime="text/html"),
    ],
)
def test_fetch_artwork_rejects_unusable_responses(response):
    data, mime = fetch_artwork("https://img.test/cover.jpg", cfg(), client=FakeClient(response))
    assert (data, mime) == (b"", "")


def test_fetch_artwork_rejects_oversized_images(monkeypatch):
    monkeypatch.setattr(tagging, "MAX_ARTWORK_BYTES", 8)
    data, mime = fetch_artwork(
        "https://img.test/cover.jpg", cfg(), client=FakeClient(jpeg_response())
    )
    assert (data, mime) == (b"", "")


def test_fetch_artwork_returns_nothing_for_a_broken_request():
    data, mime = fetch_artwork(
        "https://img.test/cover.jpg", cfg(), client=FakeClient(exc=httpx.ConnectError("down"))
    )
    assert (data, mime) == (b"", "")


def test_webp_cover_is_converted_to_jpeg_with_the_injected_runner(tmp_path: Path):
    calls: list[list[str]] = []

    def runner(args):
        calls.append(list(args))
        Path(args[-1]).write_bytes(jpeg_bytes())
        return 0, b"", b""

    path = tiny_mp3(tmp_path / "song.mp3")
    Tagger(cfg(), runner=runner, ffmpeg_binary="ffmpeg").tag(
        path, track(), artwork=webp_bytes(), artwork_mime="image/webp"
    )
    assert len(calls) == 1
    assert any(str(arg).endswith("cover.webp") for arg in calls[0])
    assert "ffmpeg" in calls[0][0]
    apic = ID3(path).getall("APIC")[0]
    assert apic.mime == "image/jpeg" and apic.data == jpeg_bytes()


def test_missing_ffmpeg_keeps_text_tags_but_drops_unsupported_art(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr("arr.importer.layout._find_ffmpeg", lambda: None)
    path = tiny_mp3(tmp_path / "song.mp3")
    Tagger(cfg()).tag(path, track(), artwork=webp_bytes(), artwork_mime="image/webp")
    assert ID3(path)["TIT2"].text == ["Wanted Title"]
    assert ID3(path).getall("APIC") == []


def test_webm_is_stream_copied_to_ogg_and_tagged(tmp_path: Path):
    webm = tmp_path / "song.webm"
    webm.write_bytes(b"fake webm payload")
    calls: list[list[str]] = []

    def runner(args):
        calls.append(list(args))
        tiny_opus(Path(args[-1]))  # what an ffmpeg stream copy would produce
        return 0, b"", b""

    result = Tagger(cfg(), runner=runner, ffmpeg_binary="ffmpeg").tag(
        webm, track(), artwork=jpeg_bytes(), artwork_mime="image/jpeg"
    )
    assert result.suffix == ".ogg" and result.exists()
    assert webm.read_bytes() == b"fake webm payload", "the staging payload is left alone"
    assert calls[0][0] == "ffmpeg"
    assert "-c" in calls[0] and "copy" in calls[0]
    assert not any("libopus" in str(arg) or "b:a" in str(arg) for arg in calls[0])
    tags = OggOpus(result)
    assert tags["title"] == ["Wanted Title"]
    assert len(tags.tags.get("metadata_block_picture", [])) == 1


def test_native_taggable_container_never_invokes_ffmpeg(tmp_path: Path):
    calls: list[list[str]] = []

    def runner(args):
        calls.append(list(args))
        return 0, b"", b""

    path = tiny_opus(tmp_path / "song.opus")
    result = Tagger(cfg(), runner=runner).tag(path, track())
    assert result == path and result.suffix == ".opus"
    assert calls == [], "`best` keeps the source codec; no remux, no re-encode"


def test_missing_ffmpeg_is_an_actionable_dependency_error(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("arr.importer.layout._find_ffmpeg", lambda: None)
    webm = tmp_path / "song.webm"
    webm.write_bytes(b"fake webm")
    with pytest.raises(DependencyUnavailable) as raised:
        Tagger(cfg()).tag(webm, track())
    assert raised.value.binary == "ffmpeg"
    assert "ffmpeg" in raised.value.message and raised.value.hint


def test_remux_failure_is_a_track_error(tmp_path: Path):
    webm = tmp_path / "song.webm"
    webm.write_bytes(b"fake webm")

    def failing_runner(args):
        return 1, b"", b"ffmpeg: invalid data found"

    with pytest.raises(TrackUnavailable) as raised:
        Tagger(cfg(), runner=failing_runner, ffmpeg_binary="ffmpeg").tag(webm, track())
    assert "remux" in str(raised.value)


def test_unsupported_container_is_a_track_error(tmp_path: Path):
    path = tmp_path / "song.xyz"
    path.write_bytes(b"unknown bytes")
    with pytest.raises(TrackUnavailable) as raised:
        Tagger(cfg()).tag(path, track())
    assert "tagging path" in str(raised.value)


# ---------------------------------------------------------------------------
# 2.3 reading a picture back out of a tagged file


class CoverMP4(dict):
    """An MP4 tag stand-in; a real MP4 object exposes `tags` as its dict."""

    def __init__(self, path: Path, cover: MP4Cover) -> None:
        super().__init__(covr=[cover])
        self.path = path
        self.tags = self


def test_read_embedded_artwork_returns_png_bytes_and_mime_from_id3(tmp_path: Path):
    path = tiny_mp3(tmp_path / "song.mp3")
    Tagger(cfg()).tag(path, track(), artwork=png_bytes(), artwork_mime="image/png")
    assert read_embedded_artwork(path) == (png_bytes(), "image/png")


def test_read_embedded_artwork_returns_nothing_for_an_untagged_file(tmp_path: Path):
    path = tiny_mp3(tmp_path / "song.mp3")
    assert read_embedded_artwork(path) == (b"", "")


def test_read_embedded_artwork_reads_a_flac_picture_block(tmp_path: Path):
    path = tiny_flac(tmp_path / "song.flac")
    Tagger(cfg()).tag(path, track(), artwork=jpeg_bytes(), artwork_mime="image/jpeg")
    assert read_embedded_artwork(path) == (jpeg_bytes(), "image/jpeg")


def test_read_embedded_artwork_reads_an_ogg_opus_picture_block(tmp_path: Path):
    path = tiny_opus(tmp_path / "song.opus")
    Tagger(cfg()).tag(path, track(), artwork=png_bytes(), artwork_mime="image/png")
    assert read_embedded_artwork(path) == (png_bytes(), "image/png")


def test_read_embedded_artwork_reads_an_ogg_vorbis_picture_block(tmp_path: Path):
    path = tiny_vorbis(tmp_path / "song.ogg")
    Tagger(cfg()).tag(path, track(), artwork=jpeg_bytes(), artwork_mime="image/jpeg")
    assert read_embedded_artwork(path) == (jpeg_bytes(), "image/jpeg")


def test_read_embedded_artwork_reads_an_mp4_cover_atom(tmp_path: Path, monkeypatch):
    path = tiny_mp3(tmp_path / "song.m4a")
    cover = MP4Cover(png_bytes(), imageformat=MP4Cover.FORMAT_PNG)
    created: list[CoverMP4] = []

    def open_mp4(path_arg: Path) -> CoverMP4:
        tag = CoverMP4(path_arg, cover)
        created.append(tag)
        return tag

    monkeypatch.setattr(tagging, "MP4", open_mp4)
    assert read_embedded_artwork(path) == (png_bytes(), "image/png")
    assert created and created[0].path == path


def test_read_embedded_artwork_trusts_the_bytes_over_a_mislabelled_atom(
    tmp_path: Path, monkeypatch
):
    path = tiny_mp3(tmp_path / "song.m4a")
    cover = MP4Cover(png_bytes())  # default imageformat claims JPEG
    monkeypatch.setattr(tagging, "MP4", lambda p: CoverMP4(p, cover))
    assert read_embedded_artwork(path) == (png_bytes(), "image/png")


def test_read_embedded_artwork_of_a_missing_file_is_empty(tmp_path: Path):
    assert read_embedded_artwork(tmp_path / "missing.mp3") == (b"", "")


def test_read_embedded_artwork_of_an_unsupported_container_is_empty(tmp_path: Path):
    path = tmp_path / "song.xyz"
    path.write_bytes(b"unknown bytes")
    assert read_embedded_artwork(path) == (b"", "")
