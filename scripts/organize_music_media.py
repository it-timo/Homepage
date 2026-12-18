#!/usr/bin/env python3
"""One-shot migration: move dropped music media into the catalog layout.

Moves the FLAC and PNG files that were dropped into ``assets/music/flac/`` and
``assets/music/pics/`` into ``assets/music/<album-slug>/`` using the exact
stems from each album's ``tracks.json``. Untimed lyric sources move from
``assets/music/Lyrics/`` into ``lyrics-src/<album-slug>/`` normalized to the
track stems, so the lyric-timing pipeline can match them one-to-one.

Media stays gitignored (``assets/music/**/*.flac|png|lrc``); ``lyrics-src/``
is added to .gitignore as a timing-pipeline input directory. The script is
idempotent: files already in place are skipped.
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUSIC = ROOT / "assets" / "music"
FLAC_SRC = MUSIC / "flac"
PICS_SRC = MUSIC / "pics"
LYRICS_SRC = MUSIC / "Lyrics"
LYRICS_DEST = ROOT / "lyrics-src"


def norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def stem_norm(stem: str) -> str:
    """Normalized name without the leading track number."""
    return norm(re.sub(r"^\d+[_-]", "", stem))


def match_name(name: str, candidates: dict[str, str]) -> str | None:
    """Exact normalized match, then close match (typo tolerance)."""
    target = norm(name)
    if target in candidates:
        return candidates[target]
    close = difflib.get_close_matches(target, candidates.keys(), n=1, cutoff=0.85)
    return candidates[close[0]] if close else None


def move(source: Path, destination: Path, log: list[str]) -> None:
    if destination.exists():
        log.append(f"skip (exists): {destination.relative_to(ROOT)}")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(destination))
    log.append(f"moved: {source.name} -> {destination.relative_to(ROOT)}")


def migrate_album(album_dir: Path, log: list[str], warnings: list[str]) -> None:
    metadata = json.loads((album_dir / "album.json").read_text(encoding="utf-8"))
    manifest = json.loads((album_dir / "tracks.json").read_text(encoding="utf-8"))
    title = metadata["title"]
    slug = album_dir.name

    flac_dir = FLAC_SRC / title
    pics_dir = PICS_SRC / title.replace(" ", "_")
    lyrics_dir = LYRICS_SRC / title

    # --- FLAC files: match by track number, rename to the exact manifest stem.
    if flac_dir.is_dir():
        by_number: dict[int, Path] = {}
        for path in sorted(flac_dir.glob("*.flac")):
            numbered = re.match(r"^(\d+)", path.name)
            if numbered:
                by_number[int(numbered.group(1))] = path
            else:  # e.g. bonus tracks without a track number
                move(path, album_dir / "extras" / path.name, log)
                warnings.append(f"{slug}: '{path.name}' is not in tracks.json; moved to extras/")
        for record in manifest:
            number, stem = record["track"], record["file"]
            source = by_number.pop(number, None)
            if source is None:
                warnings.append(f"{slug}: no FLAC found for track {number:02d} ({record['title']})")
                continue
            move(source, album_dir / f"{stem}.flac", log)
        for leftover in by_number.values():  # number present but no manifest entry
            move(leftover, album_dir / "extras" / leftover.name, log)
            warnings.append(f"{slug}: '{leftover.name}' is not in tracks.json; moved to extras/")

    # --- Cover and per-track artwork.
    if pics_dir.is_dir():
        stems = {stem_norm(r["file"]): r["file"] for r in manifest}
        for picture in sorted(pics_dir.glob("*.png")):
            name = picture.stem
            exact_stem = stems.get(norm(name))
            if name.endswith("_cover"):
                move(picture, album_dir / "album_cover.png", log)
            elif exact_stem is not None:
                # Exact track-stem match wins, even when the name equals the
                # album title (e.g. the "Grounded Fire" title track).
                move(picture, album_dir / f"{exact_stem}.png", log)
            elif norm(name) == norm(title):
                move(picture, album_dir / "album_cover.png", log)
            else:
                stem = match_name(name, stems)
                if stem is None:
                    warnings.append(f"{slug}: unmatched artwork '{picture.name}'")
                    continue
                move(picture, album_dir / f"{stem}.png", log)

    # --- Untimed lyric sources, normalized to track stems.
    if lyrics_dir.is_dir():
        stems = {stem_norm(r["file"]): r["file"] for r in manifest}
        dest = LYRICS_DEST / slug
        for text in sorted(lyrics_dir.glob("*.txt")):
            if text.name == "playlist.txt":
                move(text, dest / "playlist.txt", log)
                continue
            stem = match_name(text.stem, stems)
            if stem is None:
                # Extra material (not a catalogued track): keep a clean name.
                clean = re.sub(r"[^A-Za-z0-9]+", "_", text.stem).strip("_").lower()
                move(text, dest / f"{clean}.txt", log)
                warnings.append(f"{slug}: '{text.name}' is not a catalogued track; kept as {clean}.txt")
                continue
            move(text, dest / f"{stem}.txt", log)

    # --- Remove emptied source directories.
    for source_dir in (flac_dir, pics_dir, lyrics_dir):
        if source_dir.is_dir() and not any(source_dir.iterdir()):
            source_dir.rmdir()


def main() -> int:
    log: list[str] = []
    warnings: list[str] = []
    for album_dir in sorted(p for p in MUSIC.iterdir() if (p / "tracks.json").exists()):
        migrate_album(album_dir, log, warnings)
    for source_dir in (FLAC_SRC, PICS_SRC, LYRICS_SRC):
        if source_dir.is_dir() and not any(source_dir.iterdir()):
            source_dir.rmdir()

    print("\n".join(log))
    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    print(f"\n{len(log)} files moved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
