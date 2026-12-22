"""English subtitle (``.en.srt``) writer matching the renderer's cue windows."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from karaoke.cues import display_windows

__all__ = ["write_english_srt", "format_srt_timestamp", "sanitize_srt_text"]


def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as ``HH:MM:SS,mmm``."""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        value = 0.0
    total_ms = max(0, int(round(value * 1000.0)))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def sanitize_srt_text(value: object) -> str:
    """Collapse to one safe line: no blank lines, no ``-->`` sequence."""
    text = " ".join(str(value or "").split())
    return text.replace("-->", "→")


def write_english_srt(
    path: Path,
    lines: list[dict],
    offset: float = 0.0,
    max_end: float | None = None,
    chapter_ranges: list[dict] | None = None,
) -> Path | None:
    """Write static English translations as an SRT using renderer cue windows.

    Returns the written path, or ``None`` when no line has a translation.
    Raises ``OSError`` on write failures so callers can decide to log/ignore.
    """
    if not isinstance(lines, list):
        return None
    try:
        shift = float(offset or 0.0)
    except (TypeError, ValueError):
        shift = 0.0
    limit = None
    if max_end is not None:
        try:
            limit = float(max_end)
        except (TypeError, ValueError):
            limit = None

    windows = display_windows(lines, chapter_ranges=chapter_ranges)
    entries: list[tuple[float, float, str]] = []
    for line, (window_start, window_end) in zip(lines, windows):
        if not isinstance(line, dict):
            continue
        text = sanitize_srt_text(line.get("translation_en"))
        if not text:
            continue
        start = max(0.0, float(window_start) + shift)
        end = float(window_end) + shift
        if limit is not None:
            end = min(end, limit)
        if end <= start:
            continue
        entries.append((start, end, text))

    if not entries:
        return None

    blocks: list[str] = []
    for index, (start, end, text) in enumerate(entries, start=1):
        blocks.append(
            f"{index}\n"
            f"{format_srt_timestamp(start)} --> {format_srt_timestamp(end)}\n"
            f"{text}\n"
        )
    content = "\n".join(blocks)
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=str(destination.parent),
        prefix=f".{destination.name}.",
        suffix=".tmp",
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(content)
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return destination
