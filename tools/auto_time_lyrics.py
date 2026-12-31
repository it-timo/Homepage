#!/usr/bin/env python3
"""Auto-draft lyric timing with Whisper word timestamps (optional deps).

Decodes a track's FLAC, transcribes it with faster-whisper, then aligns each
clean lyric line (from ``lyrics-clean/``) to the matching stretch of
transcription words. Unmatched lines are interpolated between matched
anchors. The result is written as a draft ``.lrc`` into ``lyrics-draft/`` —
NEVER directly into ``assets/music/`` — so a human still owns the final file.

Correction workflow: open the tap-sync UI (``python3 tools/tap_sync.py``);
it loads the draft as the starting point, you tap corrections, and saving
writes the final ``.lrc`` into ``assets/music/<album>/``.

Requires the optional venv::

    python3 -m venv tools/.venv
    tools/.venv/bin/pip install faster-whisper soundfile
    tools/.venv/bin/python tools/auto_time_lyrics.py --album grounded-fire

Usage:
    tools/.venv/bin/python tools/auto_time_lyrics.py                 # all untimed tracks
    tools/.venv/bin/python tools/auto_time_lyrics.py --stem 06_No_More_Careful
    python3 tools/auto_time_lyrics.py --promote --album grounded-fire --stem 06_No_More_Careful
    tools/.venv/bin/python tools/auto_time_lyrics.py --model medium --language de
"""

from __future__ import annotations

import argparse
import difflib
import errno
import json
import os
import re
import sys
import tempfile
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUSIC = ROOT / "assets" / "music"
LYRICS_CLEAN = ROOT / "lyrics-clean"
LYRICS_DRAFT = ROOT / "lyrics-draft"

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Similarity below this => line considered unmatched (interpolated later).
# Calibrated: real Whisper near-misses score >= 0.66; spurious short-line
# matches (e.g. "phantom line" vs "and final line") score ~0.51.
MATCH_THRESHOLD = 0.58
# Minimum shared content words (stopwords excluded) for a match, so short
# lines cannot latch onto unrelated windows that happen to share "the/line".
MIN_CONTENT_OVERLAP = 2
# How far ahead of the previous anchor the search may jump (words).
MAX_SKIP_WORDS = 60

PUNCT_RE = re.compile(r"[^0-9a-zäöüßäöü\s]+")
STOPWORDS = frozenset(
    "a an the and or but i you it its is are was were be been am do does did "
    "don t s of to in on at by for with from as so no not all this that these "
    "those there here my your his her our their me him us we they he she what "
    "when where who why how just only very more most some any can will would "
    "could should now then than up down out over under again once".split()
)


def normalize(text: str) -> str:
    """Lowercase, drop punctuation, collapse whitespace — for matching only."""
    text = text.replace("’", "'").replace("‘", "'")
    text = unicodedata.normalize("NFKD", text)
    text = PUNCT_RE.sub(" ", text.lower())
    return " ".join(text.split())


def lrc_timestamp(seconds: float) -> str:
    total_cs = max(0, round(seconds * 100))
    minutes, rest = divmod(total_cs, 6000)
    secs, cs = divmod(rest, 100)
    return f"[{minutes:02d}:{secs:02d}.{cs:02d}]"


def decode_flac(path: Path):
    """Decode FLAC to mono float32 at 16 kHz — the sample rate Whisper expects.

    Passing 48 kHz audio directly makes faster-whisper stretch time ~3x and
    hallucinate, so resample here (simple averaging low-pass + linear
    interpolation; good enough for alignment, exact timing comes from tap-sync).
    """
    import numpy as np
    import soundfile as sf

    data, samplerate = sf.read(path, dtype="float32", always_2d=True)
    mono = data.mean(axis=1)

    target = 16000
    if samplerate != target:
        # 3-tap moving average approximates a low-pass before decimation.
        kernel = np.ones(3, dtype=np.float32) / 3.0
        smoothed = np.convolve(mono, kernel, mode="same").astype(np.float32)
        n = int(round(len(smoothed) * target / samplerate))
        x_old = np.arange(len(smoothed), dtype=np.float32)
        x_new = np.linspace(0, len(smoothed) - 1, n, dtype=np.float32)
        mono = np.interp(x_new, x_old, smoothed).astype(np.float32)
        samplerate = target
    return mono, samplerate


def transcribe(audio, samplerate: int, model_name: str, language: str | None):
    from faster_whisper import WhisperModel

    model = WhisperModel(model_name, device="auto", compute_type="auto")
    segments, _info = model.transcribe(
        audio,
        language=language,
        word_timestamps=True,
        # Silero VAD is tuned for spoken speech and strips out sung vocals
        # over music (e.g. reducing a 4:48 track to 4 words).
        vad_filter=False,
    )
    words: list[tuple[str, float, float]] = []
    for segment in segments:
        for word in segment.words or []:
            text = word.word.strip()
            if text:
                words.append((text, word.start, word.end))
    return words


def content_words(text: str) -> set[str]:
    """Normalized words minus stopwords — used to reject spurious matches."""
    return {w for w in normalize(text).split() if w not in STOPWORDS}


def align_lines(lines: list[str], words: list[tuple[str, float, float]]) -> list[float | None]:
    """Monotonic greedy alignment of lyric lines to transcript word windows.

    A line matches the best-scoring window when the ratio clears
    MATCH_THRESHOLD *and* the window shares at least MIN_CONTENT_OVERLAP
    content words with the line (short lines otherwise latch onto unrelated
    windows that happen to share filler like "the" or "line").
    """
    word_texts = [normalize(w[0]) for w in words]
    word_content = [content_words(wt) for wt in word_texts]

    times: list[float | None] = [None] * len(lines)
    prev_j = 0  # first transcript word index the next line may use
    for i, line in enumerate(lines):
        line_norm = normalize(line)
        if not line_norm:
            continue
        line_content = content_words(line)
        min_overlap = min(MIN_CONTENT_OVERLAP, max(1, len(line_content)))
        best_score = 0.0
        best_j = -1
        line_words = len(line_norm.split())
        upper = min(len(words), prev_j + MAX_SKIP_WORDS)
        for k in (line_words - 1, line_words, line_words + 1):
            if k < 1:
                continue
            for j in range(prev_j, upper - k + 1):
                window = " ".join(word_texts[j:j + k])
                score = difflib.SequenceMatcher(None, line_norm, window).ratio()
                if score <= best_score:
                    continue
                # Require real content overlap, not just shared filler.
                window_content: set[str] = set()
                for wc in word_content[j:j + k]:
                    window_content |= wc
                if len(line_content & window_content) >= min_overlap:
                    best_score, best_j = score, j
        if best_score >= MATCH_THRESHOLD and best_j >= prev_j:
            times[i] = words[best_j][1]
            prev_j = best_j + 1
    return times


def fill_gaps(times: list[float | None], duration: float) -> list[float]:
    """Interpolate unmatched lines between matched anchors (default 2.5s/line)."""
    n = len(times)
    out = list(times)
    for i in range(n):
        if out[i] is not None:
            continue
        before = next((j for j in range(i - 1, -1, -1) if out[j] is not None), None)
        after = next((j for j in range(i + 1, n) if out[j] is not None), None)
        if before is not None and after is not None:
            span = (out[after] - out[before]) / (after - before)
            out[i] = out[before] + span * (i - before)
        elif before is not None:
            out[i] = out[before] + 2.5 * (i - before)
        elif after is not None:
            out[i] = max(0.0, out[after] - 2.5 * (after - i))
        else:
            out[i] = 0.0
    return [min(max(0.0, t), max(duration, 0.0)) for t in out]


def process_track(slug: str, stem: str, model_name: str, language: str | None) -> dict:
    from build_music_catalog import flac_duration

    album_dir = MUSIC / slug
    manifest = json.loads((album_dir / "tracks.json").read_text(encoding="utf-8"))
    record = next((r for r in manifest if r["file"] == stem), None)
    if record is None:
        return {"slug": slug, "stem": stem, "status": "not-in-manifest"}
    album_title = json.loads((album_dir / "album.json").read_text(encoding="utf-8"))["title"]

    clean = LYRICS_CLEAN / slug / f"{stem}.txt"
    if not clean.is_file():
        return {"slug": slug, "stem": stem, "status": "no-clean-lyrics"}
    lines = [ln for ln in clean.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return {"slug": slug, "stem": stem, "status": "no-clean-lyrics"}

    flac = album_dir / f"{stem}.flac"
    if not flac.is_file():
        return {"slug": slug, "stem": stem, "status": "no-flac"}
    duration = flac_duration(flac)
    if duration is None:
        return {"slug": slug, "stem": stem, "status": "invalid-flac-duration"}

    audio, samplerate = decode_flac(flac)
    words = transcribe(audio, samplerate, model_name, language)
    times = align_lines(lines, words)
    matched = sum(1 for t in times if t is not None)
    if not matched:
        return {"slug": slug, "stem": stem, "status": "no-aligned-lines"}
    times = fill_gaps(times, duration)

    body = [f"[ti:{record['title']}]", f"[al:{album_title}]", "[offset:0]"]
    body += [f"{lrc_timestamp(t)}{text}" for t, text in zip(times, lines)]
    dest = LYRICS_DRAFT / slug / f"{stem}.lrc"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(body) + "\n", encoding="utf-8")
    return {
        "slug": slug,
        "stem": stem,
        "status": "ok",
        "lines": len(lines),
        "matched": matched,
        "path": str(dest.relative_to(ROOT)),
    }


def promote(album: str, stem: str) -> int:
    """Publish one explicitly selected draft without replacing a final file."""
    manifest = next(
        (path for path in MUSIC.glob("*/tracks.json") if path.parent.name == album),
        None,
    )
    if manifest is None or not any(
        record["file"] == stem
        for record in json.loads(manifest.read_text(encoding="utf-8"))
    ):
        print("ERROR: unknown album or track", file=sys.stderr)
        return 1
    draft = LYRICS_DRAFT / album / f"{stem}.lrc"
    dest = MUSIC / album / draft.name
    if not draft.is_file():
        print(f"ERROR: draft not found: {draft.relative_to(ROOT)}", file=sys.stderr)
        return 1
    if not dest.parent.is_dir():
        print(f"ERROR: destination directory not found: {dest.parent.relative_to(ROOT)}", file=sys.stderr)
        return 1
    if os.path.lexists(dest):
        label = "destination must not be a symlink" if dest.is_symlink() else "final lyrics already exist"
        print(f"ERROR: {label}: {dest.relative_to(ROOT)}", file=sys.stderr)
        return 1
    raw = draft.read_text(encoding="utf-8").encode("utf-8")
    tmp_path: Path | None = None
    status = 1
    try:
        tmp = tempfile.NamedTemporaryFile(
            mode="wb", dir=dest.parent, prefix=".promote-", delete=False
        )
        tmp_path = Path(tmp.name)
        with tmp:
            tmp.write(raw)
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            os.fsync(tmp.fileno())
        os.link(tmp_path, dest)
        status = 0
    except FileExistsError:
        print(f"ERROR: final lyrics already exist: {dest.relative_to(ROOT)}", file=sys.stderr)
        status = 1
    except OSError as exc:
        print(f"ERROR: failed to promote draft: {exc}", file=sys.stderr)
        status = 1
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError as exc:
                print(f"ERROR: failed to remove temporary file {tmp_path.name}: {exc}", file=sys.stderr)
                status = 1
    if status != 0:
        return status
    try:
        dir_fd = os.open(dest.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.EBADF, errno.EACCES):
            print(f"ERROR: failed to sync directory {dest.parent.relative_to(ROOT)}: {exc}", file=sys.stderr)
            return 1
    print(f"promoted {draft.relative_to(ROOT)} -> {dest.relative_to(ROOT)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-draft lyric timing (Whisper)")
    parser.add_argument("--album", help="album slug (default: all)")
    parser.add_argument("--stem", help="single track stem (default: all untimed)")
    parser.add_argument("--model", default="small", help="faster-whisper model (default: small)")
    parser.add_argument("--language", default=None, help="force language, e.g. en or de")
    parser.add_argument("--promote", action="store_true",
                        help="publish one reviewed draft selected by --album and --stem")
    args = parser.parse_args()

    if args.promote:
        if not args.album or not args.stem:
            parser.error("--promote requires --album and --stem")
        return promote(args.album, args.stem)

    try:
        import faster_whisper  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError as exc:
        print(
            "ERROR: optional deps missing. Install into the project venv:\n"
            "  python3 -m venv tools/.venv\n"
            "  tools/.venv/bin/pip install faster-whisper soundfile\n"
            f"(import failed: {exc})\n"
            "Then run: tools/.venv/bin/python tools/auto_time_lyrics.py ...\n"
            "No deps? Use the tap-sync tool instead: python3 tools/tap_sync.py",
            file=sys.stderr,
        )
        return 1

    targets: list[tuple[str, str]] = []
    for album_dir in sorted(p for p in MUSIC.iterdir() if (p / "tracks.json").exists()):
        slug = album_dir.name
        if args.album and slug != args.album:
            continue
        manifest = json.loads((album_dir / "tracks.json").read_text(encoding="utf-8"))
        for record in manifest:
            stem = record["file"]
            if args.stem and stem != args.stem:
                continue
            lrc = album_dir / f"{stem}.lrc"
            if lrc.is_file() and not args.stem:
                continue  # already timed; --stem overrides for re-drafting
            targets.append((slug, stem))

    if not targets:
        print("Nothing to do (all tracks timed, or no match).")
        return 0

    failures = 0
    for slug, stem in targets:
        print(f"[{slug}/{stem}] transcribing + aligning ...", flush=True)
        result = process_track(slug, stem, args.model, args.language)
        if result["status"] == "ok":
            print(f"  -> {result['path']} "
                  f"({result['matched']}/{result['lines']} lines matched)")
        else:
            failures += 1
            print(f"  -> skipped: {result['status']}", file=sys.stderr)
    print("Drafts are in lyrics-draft/. Review with: python3 tools/tap_sync.py "
          "(drafts load automatically; Save writes final lyrics).")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
