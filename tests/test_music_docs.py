"""Documentation contract for the music section.

MUSIC.md is the operator-facing contract (the README is the friendly
overview): a documented default that drifts from DEFAULTS is a bug, and the
media-server layout must be reproducible from the document alone.
"""

import re
from pathlib import Path

from arr.config.settings import DEFAULTS, Config

REPO = Path(__file__).resolve().parents[1]
README = (REPO / "README.md").read_text(encoding="utf-8")
MUSIC_DOC = (REPO / "MUSIC.md").read_text(encoding="utf-8")
AGENTS = (REPO / "AGENTS.md").read_text(encoding="utf-8")
DOCKERFILE = (REPO / "Dockerfile").read_text(encoding="utf-8")

MUSIC_TABLE_ROW = re.compile(r"^\|\s*`([a-z0-9_]+)`\s*\|\s*`?([^|`]*)`?\s*\|")


def documented_defaults(document: str) -> dict[str, str]:
    r"""`| \`key\` | \`value\` |` rows -> {key: documented value}."""
    found: dict[str, str] = {}
    for line in document.splitlines():
        match = MUSIC_TABLE_ROW.match(line)
        if match:
            found[match.group(1)] = match.group(2).strip().strip('"')
    return found


def music_section(document: str) -> str:
    """The whole `## Music` chapter, subsections included."""
    start = document.find("\n## Music\n")
    assert start != -1, "no Music section"
    end = document.find("\n## ", start + 1)
    return document[start:end if end != -1 else len(document)]


def test_yt_dlp_is_a_documented_runtime_requirement():
    """1.4: README, AGENTS.md and the container image all state yt-dlp."""
    assert "yt-dlp" in README
    assert "yt-dlp" in README.split("Requirements:")[1].split("Then:")[0]
    assert "yt_dlp_binary" in README

    assert "yt-dlp" in AGENTS
    # the run table carries the runtime check
    run_table = AGENTS.split("## Commands")[1].split("## Conventions")[0]
    assert "yt-dlp" in run_table
    assert "require_yt_dlp" in run_table

    assert "yt-dlp" in DOCKERFILE


def test_documented_windows_check_resolves_or_reports_the_actionable_error():
    """1.4: the documented check either resolves the binary or explains it."""
    from arr.importer.layout import require_yt_dlp
    from arr.music.errors import DependencyUnavailable

    try:
        resolved = require_yt_dlp()
    except DependencyUnavailable as exc:
        assert "yt-dlp" in str(exc)
        assert "yt_dlp_binary" in exc.hint
    else:
        assert resolved and "yt-dlp" in resolved.lower()


def test_readme_music_defaults_match_the_real_defaults():
    """4.5/5.7/6.6: every documented music default equals the value in DEFAULTS."""
    documented = documented_defaults(MUSIC_DOC)
    for key in (
        "music_enabled",
        "music_format",
        "music_write_m3u",
        "music_trash_days",
        "music_watch_interval_minutes",
        "music_delay_seconds",
        "music_backfill_delay_seconds",
        "music_backfill_concurrency",
        "music_duration_tolerance_seconds",
        "cookies_file",
        "yt_dlp_binary",
    ):
        assert key in documented, f"music docs do not document {key}"
        raw = documented[key]
        default = DEFAULTS[key]
        if isinstance(default, bool):
            assert raw == ("true" if default else "false"), key
        elif isinstance(default, str):
            assert raw == default, key
        else:
            assert float(raw) == float(default), key


def test_pacing_and_format_are_documented_where_music_is_described():
    """4.5: the format and pacing choices are explained, not just listed."""
    section = music_section(MUSIC_DOC)
    assert "no ffmpeg" in section  # best keeps native audio
    assert "ffmpeg" in section
    assert "backfill" in section.lower()
    assert "steady-state" in section
    assert "duration" in section
    # backfill really is the slower pacing
    assert float(DEFAULTS["music_backfill_delay_seconds"]) > float(
        DEFAULTS["music_delay_seconds"]
    )


def test_watch_switch_and_interval_are_documented():
    """5.7: the enable switch, what it freezes, and the interval are described."""
    watches = MUSIC_DOC.split("### Playlist watches")[1].split("### ")[0]
    assert "enable switch" in watches
    assert "interval" in watches
    assert "neither checks" in watches
    assert "last_checked_at" in watches
    assert "backfill" in watches.lower()
    assert str(DEFAULTS["music_watch_interval_minutes"]) in MUSIC_DOC


def test_trash_retention_and_prune_scope_are_documented():
    """6.6: retention window and the narrow prune scope are described."""
    watches = MUSIC_DOC.split("### Playlist watches")[1].split("### ")[0]
    assert ".trash/music" in watches
    assert str(DEFAULTS["music_trash_days"]) in MUSIC_DOC
    assert "moved" in watches and "never deleted outright" in watches
    assert "only ever runs" in watches
    assert "already" in watches  # files the user owned are left alone
    assert "complete" in watches  # partial reads do not prune


def test_media_server_contract_is_reproducible_from_the_document():
    """7.6: a reader can reproduce the layout from the README alone."""
    contract = MUSIC_DOC.split("### The media-server contract")[1].split("### ")[0]
    for token in (
        "<Playlist Name>.m3u",
        "music root",
        "relative to the `.m3u`",
        "#EXTM3U",
        "#EXTINF",
        "read-only",
        "server API",
        "no credentials",
    ):
        assert token in contract, f"contract omits {token!r}"
    assert "scanner" in contract  # the server's own scanner does the importing

    # The layout block spells out both music layouts and the m3u location.
    layout = MUSIC_DOC.split("## Library layout")[1].split("## Music")[0]
    assert "music/<Playlist Name>/<Artist> - <Title>" in layout
    assert "music/<Playlist Name>/<Playlist Name>.m3u" in layout
    assert "music/<Artist>/<Album>/NN - <Title>" in layout
    assert "music/<Playlist Name>/<Artist> - <Title>.lrc" in layout


def test_visibility_and_preview_are_documented_where_music_is_described(tmp_path: Path):
    """10.9: the chapter says where a finished track appears and what a
    preview costs, and every surface it names is one the server actually
    serves, reached with no credential the install did not already have.
    """
    section = music_section(MUSIC_DOC)
    for token in (
        "`Music` filter",
        "/library?kind=music",
        "own labelled group",
        "watch and track state",
        "destination",
        "no infohash",
        ".preview/music",
    ):
        assert token in section, f"the music chapter omits {token!r}"

    # Prose that drifts from the code is a bug: the documented clip length
    # is the one the fetcher cuts to, and the documented folder is the one
    # the route writes into.
    from arr.music.ytdlp import PREVIEW_SECONDS
    from arr.web.routes.music import _preview_root

    cfg = Config(
        values=dict(
            DEFAULTS,
            download_root=str(tmp_path / "downloads"),
            library_root=str(tmp_path / "downloads"),
        )
    )
    assert f"{PREVIEW_SECONDS} seconds" in section
    assert _preview_root(cfg) == tmp_path / "downloads" / ".preview" / "music"

    # A documented route that is not served is a dead link in the manual.
    # The schema is the honest place to read what the app answers to: the
    # routers are included as a group, so `app.routes` alone would not show
    # their paths.
    from arr.web.app import create_app

    app = create_app(cfg, auth_path=tmp_path / "auth.toml")
    served = set(app.openapi()["paths"])
    for path in (
        "/api/library",
        "/api/queue",
        "/api/queue/music",
        "/api/music/preview",
        "/api/music/preview/clip/{token}",
    ):
        assert path in served, f"README documents {path}, which the app does not serve"

    # Nothing new to configure and nothing new to authenticate: the clip
    # comes from the binary every music download already needs, at a length
    # that is not a setting, so the app stays zero-config.
    assert "No key, no account, no token" in section
    assert PREVIEW_SECONDS == 30
    assert not any(key.startswith("music_preview") for key in DEFAULTS)
    assert "music_preview" not in documented_defaults(README)
    assert "music_preview" not in (REPO / "AGENTS.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# shared manual/monitored collections, tags, lyrics, repair (task 4.6)


def test_artist_title_layout_and_one_shot_exports_are_documented():
    assert "<Artist> - <Title>.<ext>" in music_section(MUSIC_DOC)
    watches = MUSIC_DOC.split("### Playlist watches")[1].split("### ")[0]
    for token in (
        "One-shot",
        "manual_only=1",
        "never scheduled",
        "never pruned",
        "repeat download",
        "Monitor",
        "promotes",
        "already watched",
    ):
        assert token in watches, f"the playlist-watch section omits {token!r}"
    assert "manual collection" in watches
    assert "share a single file" in watches


def test_tagging_lyrics_and_remux_are_documented():
    section = music_section(MUSIC_DOC)
    for token in (
        "mutagen",
        "LRCLIB",
        ".lrc",
        "stream copy",
        "no re-encoding",
        "album art",
        "best-effort",
        "no key, no account",
    ):
        assert token in section, f"the music chapter omits {token!r}"
    for token in ("mutagen", "LRCLIB", ".lrc", "stream-copy", "manual_only"):
        assert token in AGENTS, f"AGENTS.md omits {token!r}"


def test_explicit_repair_and_no_automatic_migration_are_documented():
    section = music_section(MUSIC_DOC)
    for token in (
        "automatic migration",
        "user-confirmed",
        "repair",
        "pre-existing file",
        "reports each track",
    ):
        assert token in section, f"the music chapter omits {token!r}"
    assert "never migrated automatically" in AGENTS
    assert "explicit, user-confirmed repair action" in AGENTS


def test_metadata_lyrics_and_tagging_add_no_required_config():
    # LRCLIB keyless lookup and mutagen are a Python dependency and a free
    # endpoint; the ffmpeg remux reuses the binary the MP3 path already needs.
    assert not any(
        key.startswith(("music_lyric", "music_tag", "music_lrclib")) for key in DEFAULTS
    )
    documented = documented_defaults(MUSIC_DOC)
    assert "LRCLIB" in MUSIC_DOC and "no key" in MUSIC_DOC
    assert "mutagen" in MUSIC_DOC and "Python dependency" in AGENTS
    assert not any(key.startswith(("lyrics", "tagging", "lrclib")) for key in documented)
