#!/usr/bin/env python3
"""Extract clean sung-lyric lines from the untimed sources in ``lyrics-src/``.

The raw sources (kept from the song-writing process) mix production material
with actual lyrics: a ``### TRACK`` header, Tempo/Vibe/Prompt bullets, AI
commentary in German prose, section markers (``[Intro – ...]``), sound-design
notes (``[Massive Snare Roll...]``, backtick-quoted), and voice direction
parentheticals (``(Whispered)``, ``(Low spoken voice, ...)``).

This extractor keeps only the lines that are sung, and writes them to
``lyrics-clean/<album-slug>/<stem>.txt`` — one line per lyric line, which is
exactly the granularity the timing pipeline (auto-draft + tap-sync) needs.

Rules derived from surveying all 39 catalogued sources + the bonus track:

* The lyric region starts at the first whole-line bracketed line (verified:
  always the real first section marker; everything before is preamble).
* Dropped inside the region:
  - whole-line ``[...]`` lines (section markers + sound-design notes),
  - backtick-quoted notes like `` `[Drums cut completely]` ``,
  - markdown-decorated lines (``## [...]``, ``**...**``, ``*`` bullets, ``-``
    dashes, ``>`` quotes, ``1.`` list items),
  - whole-line parenthetical *directions* (keyword blocklist below) — while
    whole-line parenthetical *lyrics* (backing-vocal lines such as
    ``(Sometimes… it was just… me.)``) are kept, parentheses intact.
* Inline voice tags are stripped from the line start, in both notations:
  bracket prefixes (``[Spoken Male] Mind and heart.``) and parenthetical
  prefixes (``(Male) text``, ``(Female Lead, Male Echo) text``,
  ``(Male+Female Screaming) text``). The site displays plain lyric text; the
  duet attribution lives in the source file. Trailing backing-vocal
  parentheses inside the line (``... I'll return. (I'll return)``) are kept.

Usage: ``python3 tools/extract_lyrics.py`` (idempotent; rewrites clean files).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUSIC = ROOT / "assets" / "music"
LYRICS_SRC = ROOT / "lyrics-src"
LYRICS_CLEAN = ROOT / "lyrics-clean"

BRACKET_ONLY = re.compile(r"^\s*\[[^\]]+\]\s*$")
PAREN_ONLY = re.compile(r"^\s*\(([^)]*)\)\s*$")
# A bracket or parenthetical prefix followed by lyric text on the same line,
# e.g. "[Spoken Male] Mind and heart." or "(Male Voice - Whispered) text".
INLINE_PREFIX = re.compile(r"^\s*(?:\[(?P<bracket>[^\]]+)\]|\((?P<paren>[^)]*)\))\s*(?P<rest>\S.*)$")
# Prefix content that identifies a voice direction (vs. sung content).
VOICE_DIR = re.compile(
    r"\b(?:male|female|both|choir|kids?|child|voice[s]?|vocal[s]?|spoken|spoke|whisper\w*|"
    r"shout\w*|scream\w*|lead|echo|fading|fades?|layered|layers?|intimate|detached|"
    r"confident|sensual|low|high|deep|soft|loud|calm|quiet)\b",
    re.IGNORECASE,
)
MD_NOISE = re.compile(r"^\s*(?:#{1,6}\s|\*{1,3}\s|`{1,3}|>\s|-\s|\d+[.)]\s)")
# Keywords that mark a whole-line parenthetical as performance direction
# rather than sung content. Kept specific to avoid eating lyric lines.
DIRECTION_WORDS = re.compile(
    r"\b(?:voice|spoken|spoke|whisper|whispered|chanted|chant|pushed|push|lifted|lift|"
    r"resonance|delivery|tempo|loop|loops|synchronized|synchronised|overdrive|screaming|"
    r"shouting|tension|microphone|mic\b|grounded|unbitter|nackt|ehrlich|breath|breathing|"
    r"smiling|smile|relaxed|intimate|detached|confident|sensual|vulnerable|peaceful|"
    r"clarity|inevitable|massive|immense|physical|absolute|final|definitive|thesis|"
    r"calculation|arrival|integration|presence|authority|chest-voice|head-voice|"
    r"half-smile|glitch|chop|beat|drums?|synth|percussion|pulse|groove|bass|snare|"
    r"sidechain|hum\b|chords?|layers?|texture|stomp|thump|fades?|drops?|expands?|"
    r"widen|thin|returns?|continues?|peaks?|BPM|male|female|both|voice[s]?)\b",
    re.IGNORECASE,
)


def is_direction(paren_content: str) -> bool:
    """True when a whole-line parenthetical is a performance direction."""
    return bool(DIRECTION_WORDS.search(paren_content))


def extract(source_text: str) -> tuple[list[str], list[str]]:
    """Return (sung_lines, warnings) for one raw source file."""
    lines = source_text.replace("\r\n", "\n").split("\n")
    warnings: list[str] = []

    start = next((i for i, ln in enumerate(lines) if BRACKET_ONLY.match(ln)), None)
    if start is None:
        return [], ["no section marker found; file skipped entirely"]

    sung: list[str] = []
    for raw in lines[start:]:
        line = raw.strip()
        if not line:
            continue
        if BRACKET_ONLY.match(line):
            continue  # section marker or sound-design note
        if MD_NOISE.match(line):
            continue  # markdown-decorated production note
        paren = PAREN_ONLY.match(line)
        if paren:
            content = paren.group(1).strip()
            if not content:
                continue
            if is_direction(content):
                continue  # whole-line direction
            sung.append(line)  # backing-vocal lyric line, keep parentheses
            continue
        prefix = INLINE_PREFIX.match(line)
        if prefix:
            tag = (prefix.group("bracket") or prefix.group("paren") or "").strip()
            if VOICE_DIR.search(tag):
                line = prefix.group("rest").strip()  # drop the voice direction
            else:
                sung.append(line)  # e.g. a bracketed title line that is sung
                continue
        sung.append(line)

    if not sung:
        warnings.append("no sung lines extracted")
    return sung, warnings


def main() -> int:
    total_files = 0
    total_lines = 0
    all_warnings: list[str] = []

    for album_dir in sorted(p for p in MUSIC.iterdir() if (p / "tracks.json").exists()):
        slug = album_dir.name
        manifest = json.loads((album_dir / "tracks.json").read_text(encoding="utf-8"))
        stems = {record["file"] for record in manifest}
        src_dir = LYRICS_SRC / slug
        if not src_dir.is_dir():
            all_warnings.append(f"{slug}: no lyrics-src directory")
            continue

        for text in sorted(src_dir.glob("*.txt")):
            if text.name == "playlist.txt":
                continue  # album notes, not a song
            if text.stem not in stems:
                all_warnings.append(
                    f"{slug}/{text.name}: not a catalogued track stem; skipped "
                    "(bonus material stays out of the pipeline)"
                )
                continue
            sung, warnings = extract(text.read_text(encoding="utf-8"))
            for warning in warnings:
                all_warnings.append(f"{slug}/{text.name}: {warning}")
            dest = LYRICS_CLEAN / slug / f"{text.stem}.txt"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("\n".join(sung) + "\n", encoding="utf-8")
            total_files += 1
            total_lines += len(sung)

    for warning in all_warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    print(f"Extracted {total_files} lyric files, {total_lines} sung lines -> {LYRICS_CLEAN.relative_to(ROOT)}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
