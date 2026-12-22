"""Shared display-window timing for lyrics (renderer and SRT export).

The renderer shows each line from :func:`display_start` to
:func:`display_end`.  Long gaps stay blank (with optional countdown/interlude
handled by the renderer), consecutive lines join the moment the previous note
finishes, chapter starts always appear at their own start, and the final line
holds for an extra 0.7s.  SRT export must use the exact same windows so
subtitles line up with what is on screen.
"""

from __future__ import annotations

# Keep in sync with web/src/lib/cue.ts (LONG_GAP_SECONDS, COUNTDOWN_SECONDS).
LONG_GAP = 8.0
COUNTDOWN = 5.0
LAST_LINE_HOLD = 0.7
CHAPTER_END_HOLD = 0.2


def display_start(
    layouts: list[dict],
    index: int,
    chapter_starts: set[int] | None = None,
) -> float:
    """Show the next line the moment the previous note finishes. Long gaps stay blank."""
    layout = layouts[index]
    if chapter_starts and index in chapter_starts:
        return layout["start"]
    previous_end = layouts[index - 1]["end"] if index else 0.0
    if index == 0 or layout["start"] - previous_end >= LONG_GAP:
        return layout["start"]
    return previous_end


def display_end(
    layouts: list[dict],
    index: int,
    chapter_starts: set[int] | None = None,
    *,
    chapter_start_times: dict[int, float] | None = None,
) -> float:
    layout = layouts[index]
    if index + 1 >= len(layouts):
        return layout["end"] + LAST_LINE_HOLD
    if chapter_starts and index + 1 in chapter_starts:
        end = min(layout["end"] + CHAPTER_END_HOLD, layouts[index + 1]["start"])
        if chapter_start_times and index + 1 in chapter_start_times:
            next_start = layouts[index + 1]["start"]
            next_countdown_start = max(
                float(chapter_start_times[index + 1]), next_start - COUNTDOWN
            )
            end = min(end, next_countdown_start)
        return end
    if layouts[index + 1]["start"] - layout["end"] >= LONG_GAP:
        return layout["end"] + CHAPTER_END_HOLD
    return min(layout["end"], display_start(layouts, index + 1, chapter_starts))


def chapter_starts_for(lines: list[dict]) -> set[int]:
    """Indices of lines carrying the ``chapter_start`` meta flag."""
    return {
        index for index, line in enumerate(lines) if bool(line.get("chapter_start"))
    }


def display_windows(
    lines: list[dict],
    chapter_starts: set[int] | None = None,
    *,
    chapter_ranges: list[dict] | None = None,
) -> list[tuple[float, float]]:
    """Return ``(display_start, display_end)`` for every line, matching the renderer.

    Lines preceded by a long gap are previewed during the countdown, including
    their static English translation, so the window starts ``COUNTDOWN`` seconds
    before the lyric. Chapter-start lines always count down (when chapter ranges
    are supplied to provide the chapter start time), clamped to the chapter start
    so they never bleed into the previous chapter.
    """
    if not lines:
        return []
    starts = chapter_starts_for(lines) if chapter_starts is None else chapter_starts
    layouts = [
        {
            "start": float(line.get("start") or 0.0),
            "end": float(line.get("end") or 0.0),
        }
        for line in lines
    ]
    chapter_start_times: dict[int, float] = {}
    if chapter_ranges:
        starts_by_id = {
            str(chapter.get("id") or ""): float(chapter.get("start") or 0)
            for chapter in chapter_ranges
            if isinstance(chapter, dict)
        }
        for index, line in enumerate(lines):
            if index in starts:
                chapter_id = str(line.get("chapter_id") or "")
                if chapter_id in starts_by_id:
                    chapter_start_times[index] = starts_by_id[chapter_id]
    windows: list[tuple[float, float]] = []
    for index, layout in enumerate(layouts):
        start = display_start(layouts, index, starts)
        end = display_end(
            layouts,
            index,
            starts,
            chapter_start_times=chapter_start_times,
        )
        previous_end = layouts[index - 1]["end"] if index else 0.0
        is_chapter_start = bool(starts and index in starts)
        if is_chapter_start:
            if index in chapter_start_times:
                start = max(
                    0.0,
                    max(chapter_start_times[index], layout["start"] - COUNTDOWN),
                )
        elif layout["start"] - previous_end >= LONG_GAP:
            start = max(0.0, layout["start"] - COUNTDOWN)
        windows.append((start, end))
    return windows
