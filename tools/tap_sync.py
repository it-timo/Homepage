#!/usr/bin/env python3
"""Zero-dependency tap-sync server for lyric timing.

Serves a browser UI (``tools/tap_sync.html``) that plays a track's FLAC and
lets you tap the space bar at the start of every lyric line, then writes the
resulting ``.lrc`` file straight into ``assets/music/<album-slug>/``.

Only the Python standard library is used. FLAC seeking in the browser needs
HTTP Range support, so media is served by a small Range-capable handler
instead of ``SimpleHTTPRequestHandler``.

Endpoints:
    GET  /                     the tap-sync UI
    GET  /api/state            albums/tracks with duration + timed status
    GET  /api/lyrics           clean lyric lines for one track
    GET  /api/lrc              existing .lrc text for one track (correction)
    POST /api/save             {album, stem, times:[s,...]} -> write .lrc
    GET  /media/...            Range-capable FLAC/PNG from assets/music/

Usage: ``python3 tools/tap_sync.py [--port 8090]`` then open the printed URL.
"""

from __future__ import annotations

import argparse
import json
import math
import mimetypes
import re
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_music_catalog import flac_duration  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MUSIC = ROOT / "assets" / "music"
LYRICS_CLEAN = ROOT / "lyrics-clean"
LYRICS_DRAFT = ROOT / "lyrics-draft"
UI_FILE = Path(__file__).resolve().parent / "tap_sync.html"

TIMESTAMP_RE = re.compile(r"^\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")


def load_albums() -> list[dict]:
    """Album + track metadata with duration and timed status."""
    albums = []
    for album_dir in sorted(p for p in MUSIC.iterdir() if (p / "tracks.json").exists()):
        meta = json.loads((album_dir / "album.json").read_text(encoding="utf-8"))
        manifest = json.loads((album_dir / "tracks.json").read_text(encoding="utf-8"))
        tracks = []
        for record in manifest:
            stem = record["file"]
            flac = album_dir / f"{stem}.flac"
            lrc = album_dir / f"{stem}.lrc"
            clean = LYRICS_CLEAN / album_dir.name / f"{stem}.txt"
            lyrics_lines = (
                len(clean.read_text(encoding="utf-8").splitlines()) if clean.is_file() else 0
            )
            lrc_lines = 0
            if lrc.is_file():
                lrc_lines = sum(
                    1 for ln in lrc.read_text(encoding="utf-8").splitlines()
                    if TIMESTAMP_RE.match(ln) and ln[TIMESTAMP_RE.match(ln).end():].strip()
                )
            tracks.append({
                "n": record["track"],
                "title": record["title"],
                "stem": stem,
                "duration": flac_duration(flac) if flac.is_file() else None,
                "audio": f"/media/{album_dir.name}/{stem}.flac",
                "cover": f"/media/{album_dir.name}/{stem}.png",
                "lyrics_lines": lyrics_lines,
                "lrc_lines": lrc_lines,
                "timed": lrc_lines > 0 and lrc_lines == lyrics_lines and lyrics_lines > 0,
            })
        albums.append({
            "slug": album_dir.name,
            "title": meta["title"],
            "cover": f"/media/{album_dir.name}/{meta.get('cover', 'album_cover.png')}",
            "tracks": tracks,
        })
    return albums


def track_path(root: Path, slug: str, stem: str, suffix: str) -> Path | None:
    path = (root / slug / f"{stem}.{suffix}").resolve()
    return path if path.is_relative_to(root.resolve()) else None


def track_metadata(slug: str, stem: str) -> tuple[dict, dict] | None:
    if not all(isinstance(part, str) and part not in {"", ".", ".."} and "\0" not in part
               and Path(part).name == part for part in (slug, stem)):
        return None
    album_dir = MUSIC / slug
    if not album_dir.resolve().is_relative_to(MUSIC.resolve()):
        return None
    manifest = album_dir / "tracks.json"
    if not manifest.is_file():
        return None
    tracks = json.loads(manifest.read_text(encoding="utf-8"))
    track = next((record for record in tracks if record["file"] == stem), None)
    if track is None:
        return None
    album = json.loads((album_dir / "album.json").read_text(encoding="utf-8"))
    return album, track


def clean_lyrics(slug: str, stem: str) -> list[str] | None:
    path = track_path(LYRICS_CLEAN, slug, stem, "txt")
    if path is None or not path.is_file():
        return None
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def lrc_timestamp(seconds: float) -> str:
    """Format as [mm:ss.cc] (centiseconds; the site parser accepts 1-3 digits)."""
    total_cs = max(0, round(seconds * 100))
    minutes, rest = divmod(total_cs, 6000)
    secs, cs = divmod(rest, 100)
    return f"[{minutes:02d}:{secs:02d}.{cs:02d}]"


class TapSyncHandler(BaseHTTPRequestHandler):
    server_version = "TapSync/1.0"

    # --- helpers ---------------------------------------------------------
    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")

    def _media_path(self, rel: str) -> Path | None:
        """Resolve /media/<album>/<file> inside assets/music, blocking traversal."""
        candidate = (MUSIC / rel).resolve()
        if not candidate.is_relative_to(MUSIC.resolve()):
            return None
        if not candidate.is_file():
            return None
        if candidate.suffix.lower() not in {".flac", ".png", ".lrc", ".jpg", ".jpeg"}:
            return None
        return candidate

    def _serve_media(self, rel: str) -> None:
        path = self._media_path(rel)
        if path is None:
            self._send(404, b"Not found", "text/plain; charset=utf-8")
            return
        size = path.stat().st_size
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix.lower() == ".flac":
            ctype = "audio/flac"
        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if range_header:
            m = re.match(r"bytes=(\d*)-(\d*)", range_header)
            if m:
                raw_start, raw_end = m.group(1), m.group(2)
                if raw_start:
                    start = int(raw_start)
                    end = int(raw_end) if raw_end else size - 1
                elif raw_end:  # suffix range: bytes=-N
                    start = max(0, size - int(raw_end))
                end = min(end, size - 1)
                if start > end or start >= size:
                    self._send(416, b"", ctype, {"Content-Range": f"bytes */{size}"})
                    return
                status = 206
        length = end - start + 1
        extra = {"Accept-Ranges": "bytes"}
        if status == 206:
            extra["Content-Range"] = f"bytes {start}-{end}/{size}"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command == "HEAD":
            return
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    # --- verbs -----------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == "/":
            self._send(200, UI_FILE.read_bytes(), "text/html; charset=utf-8")
            return
        if parsed.path == "/api/state":
            self._json(200, load_albums())
            return
        if parsed.path == "/api/lyrics":
            slug = query.get("album", [""])[0]
            stem = query.get("stem", [""])[0]
            lines = clean_lyrics(slug, stem) if track_metadata(slug, stem) else None
            if lines is None:
                self._json(404, {"error": "no clean lyrics; run tools/extract_lyrics.py"})
            else:
                self._json(200, {"lines": lines})
            return
        if parsed.path == "/api/lrc":
            slug = query.get("album", [""])[0]
            stem = query.get("stem", [""])[0]
            if track_metadata(slug, stem) is None:
                self._json(404, {"error": "unknown track"})
                return
            lrc = track_path(MUSIC, slug, stem, "lrc")
            draft = track_path(LYRICS_DRAFT, slug, stem, "lrc")
            if lrc is not None and lrc.is_file():
                self._json(200, {"text": lrc.read_text(encoding="utf-8"), "source": "final"})
            elif draft is not None and draft.is_file():
                # Auto-draft from tools/auto_time_lyrics.py: load as a
                # correction starting point; saving writes the final .lrc.
                self._json(200, {"text": draft.read_text(encoding="utf-8"), "source": "draft"})
            else:
                self._json(200, {"text": "", "source": "none"})
            return
        if parsed.path.startswith("/media/"):
            self._serve_media(parsed.path[len("/media/"):])
            return
        self._send(404, b"Not found", "text/plain; charset=utf-8")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/save":
            self._send(404, b"Not found", "text/plain; charset=utf-8")
            return
        try:
            if self.headers.get_content_type() != "application/json":
                raise ValueError("expected application/json")
            origin = self.headers.get("Origin")
            if origin and origin != f"http://{self.headers.get('Host')}":
                raise ValueError("expected a same-origin request")
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 64 * 1024:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            slug = payload["album"]
            stem = payload["stem"]
            times = payload["times"]
            if not isinstance(times, list) or not all(
                type(t) in (int, float) and 0 <= t < 60_000 and math.isfinite(t)
                for t in times
            ):
                raise ValueError("invalid timestamps")
            if any(before > after for before, after in zip(times, times[1:])):
                raise ValueError("timestamps must be in line order")
        except (ValueError, KeyError, TypeError) as exc:
            self._json(400, {"error": f"bad request: {exc}"})
            return

        metadata = track_metadata(slug, stem)
        if metadata is None:
            self._json(400, {"error": "unknown track"})
            return
        album, track = metadata
        lines = clean_lyrics(slug, stem)
        if not lines:
            self._json(400, {"error": "no clean lyrics"})
            return
        if len(times) != len(lines):
            self._json(400, {"error": f"expected {len(lines)} times, got {len(times)}"})
            return

        dest = track_path(MUSIC, slug, stem, "lrc")
        if dest is None:
            self._json(400, {"error": "invalid lyrics destination"})
            return

        body = [f"[ti:{track['title']}]", f"[al:{album['title']}]", "[offset:0]"]
        body += [f"{lrc_timestamp(t)}{text}" for t, text in zip(times, lines)]
        temp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=dest.parent, delete=False
            ) as output:
                temp = Path(output.name)
                output.write("\n".join(body) + "\n")
            temp.chmod(0o644)
            temp.replace(dest)
        except OSError:
            self._json(500, {"error": "could not write final lyrics"})
            return
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        self._json(200, {"ok": True, "path": str(dest.relative_to(ROOT)), "lines": len(lines)})

    def log_message(self, fmt: str, *args) -> None:
        pass  # audio Range requests would flood the console during tapping


def main() -> int:
    parser = argparse.ArgumentParser(description="Tap-sync lyric timing server")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    if not UI_FILE.is_file():
        print(f"ERROR: missing UI file {UI_FILE}", file=sys.stderr)
        return 1

    server = ThreadingHTTPServer((args.host, args.port), TapSyncHandler)
    print(f"Tap-sync running at http://{args.host}:{args.port}/")
    print("Controls: Space=tap line start, Backspace=undo, ←/→=select, "
          "Enter=re-tap, [ ]=nudge ±0.1s, P=play/pause, R=restart line, S=save")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
