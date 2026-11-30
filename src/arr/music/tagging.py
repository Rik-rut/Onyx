"""Source-owned tags, album art, and taggable containers.

The audio file yt-dlp hands us is only a carrier: its own title/artist come
from the recording on the audio source, which is frequently a re-upload with
a completely different identity from the release the person selected.  This
module writes the **wanted** track's identity into the file and embeds that
track's own cover, before the file is filed in the library.

Everything external is injectable.  ``runner`` stands in for ffmpeg so tests
can check a WebM-to-Ogg stream copy or an image conversion without a real
binary; ``fetch_artwork`` returns ``(b"", "")`` for unavailable art so the
caller can tag the audio anyway.  Art is never substituted from a playlist
cover: the only source considered is the one URL handed to ``fetch_artwork``.
"""

from __future__ import annotations

import base64
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

import httpx
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, TRCK, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from ..config.settings import Config
from ..core.models import MusicTrack
from ..importer.layout import require_ffmpeg
from .errors import DependencyUnavailable, TrackUnavailable

__all__ = ["Tagger", "fetch_artwork", "read_embedded_artwork"]

Runner = Callable[[Sequence[str]], tuple[int, bytes, bytes]]

MAX_ARTWORK_BYTES = 8 * 1024 * 1024
ARTWORK_HEADERS = {"User-Agent": "Onyx/1.0 (keyless music discovery; album artwork)"}
EMBEDDED_MIMES = {"image/jpeg", "image/png"}
RECOGNIZED_MIMES = EMBEDDED_MIMES | {"image/webp", "image/gif", "image/bmp"}
# Containers yt-dlp delivers that mutagen cannot write tags into.  They are
# remuxed with a stream copy — never re-encoded — into Ogg/Opus, which carries
# the same audio and does support tags and a picture block.
UNTAGGABLE_EXTS = {".webm", ".mka", ".mkv", ".mov", ".avi", ".wmv", ".ts", ".m4v"}


def _default_runner(args: Sequence[str]) -> tuple[int, bytes, bytes]:
    """Run an ffmpeg command off the caller's stack, returning its streams."""
    proc = subprocess.run(list(args), capture_output=True, timeout=120)
    return proc.returncode, proc.stdout or b"", proc.stderr or b""


def _sniff_image(data: bytes) -> str:
    """Recognize an image by its bytes, not by an untrusted Content-Type."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:2] == b"BM":
        return "bmp"
    return ""


def fetch_artwork(url: str, cfg: Config, *, client: Any | None = None) -> tuple[bytes, str]:
    """Download one track's own cover, or return an empty result.

    A cover is decoration: a failed, oversized, mislabelled or unsupported
    response is simply "no artwork", never a reason to fail the audio or a
    licence to fall back to a different image.  The MIME is kept so the tagger
    can decide whether it can embed the bytes directly.
    """
    if not url or not url.strip():
        return b"", ""
    timeout = float((cfg.get("artwork_timeout_seconds") if cfg else None) or 15.0)
    try:
        if client is not None:
            res = client.get(
                url, headers=ARTWORK_HEADERS, timeout=timeout, follow_redirects=True
            )
        else:
            res = httpx.get(url, headers=ARTWORK_HEADERS, timeout=timeout, follow_redirects=True)
    except Exception:
        return b"", ""
    if not 200 <= res.status_code < 300:
        return b"", ""
    data = res.content
    if not data or len(data) > MAX_ARTWORK_BYTES:
        return b"", ""
    mime = str(res.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if mime not in RECOGNIZED_MIMES or not _sniff_image(data):
        return b"", ""
    return data, mime


def _picture_result(data: bytes, mime: str) -> tuple[bytes, str]:
    """Return an embedded picture with a MIME that matches its actual bytes."""
    payload = bytes(data)
    if not payload:
        return b"", ""
    sniffed = _sniff_image(payload)
    if sniffed:
        return payload, "image/jpeg" if sniffed == "jpg" else f"image/{sniffed}"
    declared = str(mime or "").split(";", 1)[0].strip().lower()
    return (payload, declared) if declared in RECOGNIZED_MIMES else (b"", "")


def read_embedded_artwork(path: Path) -> tuple[bytes, str]:
    """Read the picture tagged into an audio file, or ``(b"", "")``.

    This is the read side of :meth:`Tagger._embed_picture`: the same four
    containers the tagger writes are understood here — ID3/APIC for MP3, FLAC
    picture blocks, MP4's ``covr`` atom, and the base64 picture block carried
    by Ogg Opus/Vorbis.  A missing, unreadable or untagged file is simply "no
    artwork", never an error for the Library trying to show a cover.
    """
    target = Path(path)
    suffix = target.suffix.lower()
    try:
        if suffix == ".mp3":
            for apic in ID3(target).getall("APIC"):
                return _picture_result(apic.data, apic.mime)
        elif suffix in {".m4a", ".mp4", ".m4b"}:
            covers = cast("dict[str, Any]", MP4(target).tags or {}).get("covr", [])
            for cover in covers:
                fmt = getattr(cover, "imageformat", None)
                if fmt == MP4Cover.FORMAT_PNG:
                    mime = "image/png"
                elif fmt == MP4Cover.FORMAT_JPEG:
                    mime = "image/jpeg"
                else:
                    mime = ""
                return _picture_result(bytes(cover), mime)
        elif suffix == ".flac":
            for picture in FLAC(target).pictures:
                return _picture_result(picture.data, picture.mime)
        elif suffix in {".opus", ".ogg", ".oga"}:
            # Opus and Vorbis keep the same picture block in a text field; a
            # .ogg may hold either codec, so try both before giving up.
            readers = (OggOpus,) if suffix == ".opus" else (OggOpus, OggVorbis)
            for reader in readers:
                try:
                    audio = reader(target)
                except Exception:
                    continue
                for block in cast("dict[str, Any]", audio.tags or {}).get(
                    "metadata_block_picture", []
                ):
                    try:
                        picture = Picture(base64.b64decode(block))
                    except Exception:
                        continue
                    return _picture_result(picture.data, picture.mime)
    except Exception:
        return b"", ""
    return b"", ""


class Tagger:
    """Write a wanted track's identity (and optionally its cover) to audio.

    ``runner`` and ``ffmpeg_binary`` are constructor seams: a test can pass a
    fake runner that writes an Ogg file and a placeholder binary name, proving
    the remux uses a stream copy without invoking a real ffmpeg.
    """

    def __init__(
        self,
        cfg: Config | None = None,
        *,
        runner: Runner | None = None,
        ffmpeg_binary: str = "",
    ) -> None:
        self.cfg = cfg
        self.runner = runner or _default_runner
        self.ffmpeg_binary = ffmpeg_binary

    def tag(
        self,
        path: Path,
        track: MusicTrack,
        artwork: bytes | None = None,
        artwork_mime: str = "",
    ) -> Path:
        """Tag one audio file in place; return its final path.

        The returned path can differ from ``path`` when an untaggable container
        was remuxed.  The caller must use it both for the import and for the
        extension it picks the library destination with.
        """
        target = Path(path)
        if target.suffix.lower() in UNTAGGABLE_EXTS:
            target = self._remux(target)
        tag_obj, kind = self._open(target)
        self._write_text(tag_obj, kind, track)
        if artwork:
            try:
                data, mime = self._usable_artwork(artwork, artwork_mime)
            except (DependencyUnavailable, TrackUnavailable):
                data, mime = b"", ""
            if data:
                try:
                    self._embed_picture(tag_obj, kind, data, mime)
                except Exception:
                    pass  # a picture is optional; the text tags are not
        try:
            # A newly created ID3 has no filename bound to it; pass this one.
            if kind == "id3" and not getattr(tag_obj, "filename", None):
                tag_obj.save(target)
            else:
                tag_obj.save()
        except Exception as exc:
            raise TrackUnavailable(f"could not write tags to {target.name}: {exc}") from exc
        return target

    # ------------------------------------------------------------------
    # containers

    def _ffmpeg(self) -> str:
        """A real binary, or the injected stand-in a fake runner understands."""
        return self.ffmpeg_binary or require_ffmpeg(self.cfg)

    def _remux(self, path: Path) -> Path:
        """Copy an untaggable audio stream into Ogg/Opus without re-encoding."""
        exe = self._ffmpeg()
        out = path.with_suffix(".ogg")
        rc, _, stderr = self.runner(
            [exe, "-y", "-i", str(path), "-map", "0:a:0", "-c", "copy", str(out)]
        )
        if rc != 0 or not out.exists() or not out.stat().st_size:
            detail = (stderr or b"").decode("utf-8", "replace").strip().splitlines()
            raise TrackUnavailable(
                "ffmpeg could not remux this audio into a taggable Ogg container"
                + (f": {detail[-1]}" if detail else "")
            )
        return out

    def _open(self, path: Path) -> tuple[Any, str]:
        """Pick mutagen's tag object for this container, or say why it cannot."""
        suffix = path.suffix.lower()
        try:
            if suffix == ".mp3":
                try:
                    return ID3(path), "id3"
                except ID3NoHeaderError:
                    return ID3(), "id3"  # a fresh tag is written on save()
            if suffix in {".m4a", ".mp4", ".m4b"}:
                return MP4(path), "mp4"
            if suffix == ".flac":
                return FLAC(path), "vorbis"
            if suffix == ".opus":
                return OggOpus(path), "vorbis"
            if suffix in {".ogg", ".oga"}:
                try:
                    return OggOpus(path), "vorbis"
                except Exception:
                    return OggVorbis(path), "vorbis"
        except Exception as exc:
            raise TrackUnavailable(
                f"{suffix or path.name} is not a readable audio container: {exc}"
            ) from exc
        raise TrackUnavailable(
            f"{suffix or path.name} has no supported tagging path; "
            "music_format = '320' normalizes it to MP3"
        )

    # ------------------------------------------------------------------
    # tags and pictures

    def _write_text(self, tag_obj: Any, kind: str, track: MusicTrack) -> None:
        number = max(1, int(track.track_number or 1))
        if kind == "id3":
            tag_obj.setall("TIT2", [TIT2(encoding=3, text=track.title or "")])
            tag_obj.setall("TPE1", [TPE1(encoding=3, text=track.artist or "")])
            tag_obj.setall("TALB", [TALB(encoding=3, text=track.album or "")])
            tag_obj.setall("TRCK", [TRCK(encoding=3, text=str(number))])
        elif kind == "mp4":
            tag_obj["\xa9nam"] = [track.title or ""]
            tag_obj["\xa9ART"] = [track.artist or ""]
            tag_obj["\xa9alb"] = [track.album or ""]
            tag_obj["trkn"] = [(number, 0)]
        else:
            tag_obj["title"] = [track.title or ""]
            tag_obj["artist"] = [track.artist or ""]
            tag_obj["album"] = [track.album or ""]
            tag_obj["tracknumber"] = [str(number)]

    def _usable_artwork(self, data: bytes, mime: str) -> tuple[bytes, str]:
        """Return directly embeddable JPEG/PNG bytes, converting if necessary."""
        fmt = _sniff_image(data)
        if not fmt:
            raise TrackUnavailable("artwork bytes are not a recognized image")
        if fmt == "jpg":
            return data, "image/jpeg"
        if fmt == "png":
            return data, "image/png"
        return self._convert_artwork(data, fmt)

    def _convert_artwork(self, data: bytes, fmt: str) -> tuple[bytes, str]:
        """Turn a decoded-but-unsupported image into the JPEG that tags accept."""
        exe = self._ffmpeg()
        with tempfile.TemporaryDirectory() as workdir:
            src = Path(workdir) / f"cover.{fmt}"
            dst = Path(workdir) / "cover.jpg"
            src.write_bytes(data)
            rc, _, stderr = self.runner([exe, "-y", "-i", str(src), "-frames:v", "1", str(dst)])
            if rc != 0 or not dst.exists() or not dst.stat().st_size:
                detail = (stderr or b"").decode("utf-8", "replace").strip().splitlines()
                raise TrackUnavailable(
                    "ffmpeg could not convert the cover art to JPEG"
                    + (f": {detail[-1]}" if detail else "")
                )
            return dst.read_bytes(), "image/jpeg"

    def _embed_picture(self, tag_obj: Any, kind: str, data: bytes, mime: str) -> None:
        if kind == "id3":
            tag_obj.delall("APIC")
            tag_obj.add(APIC(encoding=3, mime=mime, type=3, desc="", data=data))
        elif kind == "mp4":
            imageformat = MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG
            tag_obj["covr"] = [MP4Cover(data, imageformat=imageformat)]
        else:
            picture = Picture()
            picture.mime = mime
            picture.type = 3
            picture.data = data
            if hasattr(tag_obj, "add_picture"):
                # FLAC keeps pictures as metadata blocks, not as a text field.
                tag_obj.clear_pictures()
                tag_obj.add_picture(picture)
            else:
                # Ogg Vorbis/Opus carry the same block base64-encoded in a tag.
                tag_obj["metadata_block_picture"] = [
                    base64.b64encode(picture.write()).decode("ascii")
                ]
