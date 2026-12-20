"""Unit tests for the thread-safe in-memory LibrarySnapshot & LibraryCache."""

from __future__ import annotations

import threading
from pathlib import Path

from arr.config.settings import DEFAULTS, Config
from arr.metadata.posters import PosterResolver
from arr.pipeline import _db
from arr.web.library_cache import build_snapshot, get_library_cache


def make_cfg(tmp_path: Path) -> Config:
    return Config(
        values=dict(
            DEFAULTS,
            download_root=str(tmp_path / "downloads"),
            library_root=str(tmp_path / "downloads"),
        )
    )


def test_snapshot_indexes_movies_shows_episodes_and_alt_titles(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    movie_dir = Path(cfg.get("library_root")) / "movies" / "Inception (2010)"
    movie_dir.mkdir(parents=True)
    movie_file = movie_dir / "Inception (2010).mkv"
    movie_file.write_bytes(b"x" * 256)

    show_dir = Path(cfg.get("library_root")) / "tv-shows" / "Attack on Titan (2013)" / "Season 01"
    show_dir.mkdir(parents=True)
    ep1 = show_dir / "Attack on Titan - S01E01.mkv"
    ep1.write_bytes(b"y" * 128)

    db = _db(cfg)
    db.add_download(
        "aa" * 20,
        media_type="movie",
        title="Inception",
        year=2010,
        imdb_id="tt1375666",
        state="imported",
    )
    db.set_download_state(
        "aa" * 20,
        "imported",
        destination_path=str(movie_file),
        content_path=str(movie_dir),
    )
    db.add_download(
        "bb" * 20,
        media_type="movie",
        title="Dune Part Two",
        year=2024,
        imdb_id="tt15239678",
        state="downloading",
    )
    db.add_monitored(
        tmdb_id=42, title="Attack on Titan", imdb_id="tt2560140", status="Ended", quality=None
    )
    db.set_episode_state(42, 1, 1, "imported", path=str(ep1))
    db.close()

    PosterResolver(cfg).set_cached("movie:tt1375666", "https://img.example/inception.jpg")

    snap = build_snapshot(cfg, live_torrents={"aa" * 20: {"hashString": "aa" * 20}})
    assert len(snap.movies) == 1
    assert snap.movies[0]["poster"] == "https://img.example/inception.jpg"
    assert snap.movies[0]["seeding"] is True

    assert len(snap.shows) == 1
    assert snap.shows[0]["tmdb_id"] == 42
    assert snap.shows[0]["episodes_count"] == 1

    # O(1) availability checks
    avail_movie = snap.availability(
        media_type="movie", title="Inception", year=2010, imdb_id="tt1375666"
    )
    assert avail_movie["in_library"] is True
    assert avail_movie["status"] == "available"

    queued_movie = snap.availability(
        media_type="movie", title="Dune Part Two", year=2024, imdb_id="tt15239678"
    )
    assert queued_movie["in_library"] is False
    assert queued_movie["status"] == "queued"

    avail_show_alt = snap.availability(
        media_type="tv",
        title="Shingeki no Kyojin",
        alt_titles=("Attack on Titan",),
        season=1,
        episode=1,
    )
    assert avail_show_alt["in_library"] is True
    assert avail_show_alt["status"] == "available"
    assert avail_show_alt["monitored"] is True

    missing_ep = snap.availability(
        media_type="tv",
        title="Attack on Titan",
        season=1,
        episode=2,
    )
    assert missing_ep["in_library"] is False
    assert missing_ep["status"] == "monitored"


def test_library_cache_concurrent_refresh_and_reads(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    cache = get_library_cache(cfg)
    cache.invalidate()
    errors: list[Exception] = []

    def writer() -> None:
        try:
            for _ in range(10):
                cache.refresh(cfg)
        except Exception as exc:
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(20):
                snap = cache.get_snapshot()
                if snap is not None:
                    _ = snap.with_live_torrents({})
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert cache.get_snapshot() is not None


def test_annotate_availability_uses_snapshot_without_disk_fallback(tmp_path: Path) -> None:
    from unittest.mock import patch

    from arr.web.routes.search import annotate_availability

    cfg = make_cfg(tmp_path)
    movie_dir = Path(cfg.get("library_root")) / "movies" / "Inception (2010)"
    movie_dir.mkdir(parents=True)
    (movie_dir / "Inception (2010).mkv").write_bytes(b"x" * 64)

    cache = get_library_cache(cfg)
    cache.refresh(cfg)

    with patch(
        "arr.web.routes.search.check_media_availability",
        side_effect=AssertionError("should not hit disk"),
    ):
        annotated = annotate_availability(
            cfg,
            [{"imdb_id": "tt1375666", "title": "Inception", "year": 2010}],
            "movie",
        )
    assert annotated[0]["in_library"] is True
    assert annotated[0]["library_status"] == "available"


def test_library_cache_remove_entry_updates_snapshot_in_place(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    for show_name in ("Alpha (2020)", "Beta (2021)"):
        season = Path(cfg.get("library_root")) / "tv-shows" / show_name / "Season 01"
        season.mkdir(parents=True)
        (season / f"{show_name[:4]} - S01E01.mkv").write_bytes(b"a" * 64)

    cache = get_library_cache(cfg)
    cache.invalidate()
    snap = cache.refresh(cfg)
    assert [s["name"] for s in snap.shows] == ["Alpha (2020)", "Beta (2021)"]

    updated = cache.remove_entry("tv", "Alpha (2020)", Path(cfg.get("library_root")))
    assert updated is not None
    assert [s["name"] for s in updated.shows] == ["Beta (2021)"]
    assert updated.availability(media_type="tv", title="Alpha")["in_library"] is False
    assert updated.availability(media_type="tv", title="Beta")["in_library"] is True


def test_music_artwork_index_avoids_repeat_mutagen_reads(tmp_path: Path) -> None:
    """Repeat /api/library calls reuse cached (mtime_ns, size) artwork presence."""
    from unittest.mock import patch

    from arr.web.routes import library as lib_routes

    cfg = Config(
        values=dict(
            DEFAULTS,
            cache_dir=str(tmp_path / "cache"),
            download_root=str(tmp_path / "downloads"),
            library_root=str(tmp_path / "downloads"),
        )
    )
    track = Path(cfg.get("library_root")) / "music" / "Mix" / "Artist - Song.mp3"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"fake-audio-data")

    calls = 0
    real_fn = lib_routes._DEFAULT_READ_EMBEDDED_ARTWORK

    def counting_reader(path: Path) -> tuple[bytes, str]:
        nonlocal calls
        calls += 1
        return real_fn(path)

    with (
        patch.object(lib_routes, "read_embedded_artwork", counting_reader),
        patch.object(lib_routes, "_DEFAULT_READ_EMBEDDED_ARTWORK", counting_reader),
    ):
        first = lib_routes._music_rows(cfg)
        second = lib_routes._music_rows(cfg)

    assert len(first) == 1 and len(second) == 1
    assert calls == 1  # second call hit the persistent artwork index with 0 file parses


def test_snapshot_deduplicates_duplicate_show_folders_and_unions_episodes(tmp_path: Path) -> None:
    """Two folders for the same show must yield one Library card and union ALL episodes."""
    cfg = make_cfg(tmp_path)
    tv = Path(cfg.get("library_root")) / "tv-shows"
    # Alphabetically FIRST: yearless folder with only 2 episodes.
    no_year_s1 = tv / "The Mentalist" / "Season 01"
    no_year_s1.mkdir(parents=True)
    (no_year_s1 / "The Mentalist - S01E02.mkv").write_bytes(b"e2")
    (no_year_s1 / "The Mentalist - S01E12.mkv").write_bytes(b"e12")

    # Alphabetically SECOND: year-tagged folder with 3 other episodes across 2 seasons.
    with_year_s1 = tv / "The Mentalist (2008)" / "Season 01"
    with_year_s2 = tv / "The Mentalist (2008)" / "Season 02"
    with_year_s1.mkdir(parents=True)
    with_year_s2.mkdir(parents=True)
    (with_year_s1 / "The Mentalist - S01E01.mkv").write_bytes(b"e1")
    (with_year_s1 / "The Mentalist - S01E03.mkv").write_bytes(b"e3")
    (with_year_s2 / "The Mentalist - S02E01.mkv").write_bytes(b"s2e1")

    db = _db(cfg)
    db.add_monitored(116, "The Mentalist", "tt1196946", "Ended", None)
    for s, e in ((1, 1), (1, 2), (1, 3), (1, 12), (2, 1), (2, 2)):
        db.set_episode_state(116, s, e, "imported")
    db.close()

    snap = build_snapshot(cfg)
    assert len(snap.shows) == 1
    show = snap.shows[0]
    assert show["name"] == "The Mentalist (2008)"
    assert show["year"] == 2008
    assert show["seasons_count"] == 2
    assert show["episodes_count"] == 5
    assert show["missing"] == ["s02e02"]

    avail = snap.availability(media_type="tv", title="The Mentalist", year=2008, tmdb_id=116)
    assert avail["in_library"] is True
    assert avail["available_seasons"] == {"1": [1, 2, 3, 12], "2": [1]}


def test_snapshot_deduplicates_duplicate_movie_folders_and_keeps_distinct_years(
    tmp_path: Path,
) -> None:
    cfg = make_cfg(tmp_path)
    movies = Path(cfg.get("library_root")) / "movies"
    for folder, fname, size in (
        ("Inception", "Inception.mkv", 100),
        ("Inception (2010)", "Inception (2010).mkv", 200),
        ("Dune (1984)", "Dune (1984).mkv", 150),
        ("Dune (2021)", "Dune (2021).mkv", 250),
    ):
        d = movies / folder
        d.mkdir(parents=True)
        (d / fname).write_bytes(b"x" * size)

    snap = build_snapshot(cfg)
    assert sorted((m["name"], m["year"]) for m in snap.movies) == [
        ("Dune (1984)", 1984),
        ("Dune (2021)", 2021),
        ("Inception (2010)", 2010),
    ]


