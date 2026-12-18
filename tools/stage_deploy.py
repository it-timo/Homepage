#!/usr/bin/env python3
"""Stage music media for manual server deployment.

The site publishes FLAC audio, PNG covers and LRC lyrics straight from
`assets/music/`; those files stay out of Git. This script copies the files
the server needs into `deploy-staging/` (mirroring the site layout) and
prints manual-upload instructions — nothing is transferred automatically.

Usage:
    python3 tools/stage_deploy.py                 # stage every album
    python3 tools/stage_deploy.py --album core-override
    python3 tools/stage_deploy.py --dry-run       # report only, copy nothing
    python3 tools/stage_deploy.py --clean         # wipe deploy-staging first

Exit code is 1 when a required media file (FLAC/PNG/album cover) is missing;
missing LRC files are warnings only (lyrics pipeline may still be pending).
Use --require-lyrics to require finalized LRCs for the selected albums.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MUSIC = ROOT / "assets" / "music"
STAGING = ROOT / "deploy-staging"
STAGING_MUSIC = STAGING / "assets" / "music"

EXTENSIONS = ("flac", "png", "lrc")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n} GB"


def load_album(album_dir: Path) -> list[dict]:
    manifest = album_dir / "tracks.json"
    if not manifest.exists():
        return []
    tracks = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(tracks, list):
        raise ValueError(f"{manifest}: expected a list of tracks")
    return tracks


def stage_file(src: Path, dst: Path, dry_run: bool) -> None:
    if dst.exists() and src.stat().st_size == dst.stat().st_size and sha256(src) == sha256(dst):
        return  # already staged and identical
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--album", action="append", help="album slug (repeatable); default: all")
    parser.add_argument("--dry-run", action="store_true", help="report without copying")
    parser.add_argument("--clean", action="store_true", help="remove deploy-staging/ before staging")
    parser.add_argument("--require-lyrics", action="store_true", help="fail if any selected track lacks a final LRC")
    args = parser.parse_args()

    album_dirs = sorted(d for d in MUSIC.iterdir() if (d / "tracks.json").is_file())
    if args.album:
        wanted = set(args.album)
        album_dirs = [d for d in album_dirs if d.name in wanted]
        missing_albums = wanted - {d.name for d in album_dirs}
        for name in sorted(missing_albums):
            print(f"error: no such album directory: assets/music/{name}", file=sys.stderr)
        if missing_albums:
            return 1
    if not album_dirs:
        print("nothing to stage (no album directories found)", file=sys.stderr)
        return 1

    sources: list[Path] = []
    problems: list[str] = []
    warnings: list[str] = []

    for album_dir in album_dirs:
        album_slug = album_dir.name
        tracks = load_album(album_dir)
        if not tracks:
            problems.append(f"{album_slug}: tracks.json has no tracks")
            continue

        metadata = json.loads((album_dir / "album.json").read_text(encoding="utf-8"))
        cover_src = album_dir / metadata["cover"]
        if cover_src.is_file():
            sources.append(cover_src)
        else:
            problems.append(f"{album_slug}: {cover_src.name} missing")

        for entry in tracks:
            stem = entry.get("file")
            number = entry.get("track")
            if not stem:
                problems.append(f"{album_slug} track {number}: tracks.json entry without 'file'")
                continue
            for ext in EXTENSIONS:
                src = album_dir / f"{stem}.{ext}"
                if not src.is_file() or (ext == "lrc" and not src.stat().st_size):
                    if ext == "lrc" and not args.require_lyrics:
                        warnings.append(
                            f"{album_slug}/{stem}.lrc missing — lyrics not finalized yet "
                            "(review and save with tap-sync)"
                        )
                    else:
                        problems.append(f"{album_slug}/{stem}.{ext} missing")
                    continue
                sources.append(src)

    for line in warnings:
        print(f"  warning: {line}")
    for line in problems:
        print(f"  ERROR:   {line}", file=sys.stderr)
    if problems:
        return 1

    if args.clean and STAGING.exists():
        if args.dry_run:
            print(f"would clean {STAGING.relative_to(ROOT)}/")
        else:
            shutil.rmtree(STAGING)
            print(f"cleaned {STAGING.relative_to(ROOT)}/")

    if not args.dry_run:
        manifest_lines = []
        for src in sources:
            dst = STAGING_MUSIC / src.relative_to(MUSIC)
            stage_file(src, dst, dry_run=False)
            manifest_lines.append(f"{sha256(dst)}  {dst.relative_to(STAGING)}")
        STAGING.mkdir(parents=True, exist_ok=True)
        (STAGING / "MANIFEST.txt").write_text(
            "# Staged media for manual upload — verify after upload, e.g.:\n"
            "#   sha256sum -c MANIFEST.txt (run from the corresponding root)\n"
            + "\n".join(manifest_lines) + "\n",
            encoding="utf-8",
        )

    # ---- report ----------------------------------------------------------
    verb = "would stage" if args.dry_run else "staged"
    staged_bytes = sum(src.stat().st_size for src in sources)
    print(f"\n{verb}: {len(sources)} files ({human_size(staged_bytes)}) -> {STAGING.relative_to(ROOT)}/\n")

    print("\nManual upload instructions:")
    print("  1. Connect to the server (SFTP client, SSH, or your panel's file manager).")
    print("  2. Upload the files listed in MANIFEST.txt from deploy-staging/assets/music/")
    print("     to the website's assets/music/ directory (same names, same files).")
    print("     Example — upload deploy-staging/assets/music/core-override/ to")
    print("     <site-root>/assets/music/core-override/ on the server.")
    print("  3. After uploading, verify checksums against deploy-staging/MANIFEST.txt.")
    print("  4. Hard-refresh the site (Ctrl+Shift+R) to bypass cached media.")
    print("\nNo SSH/automation is performed — deployment stays manual by design.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
