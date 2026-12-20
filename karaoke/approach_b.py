"""Approach B: Gemini line-level + lyrics matching + Whisper word-level.

Whisper runs once before Gemini. Gemini supplies coarse line windows; matching
is deterministic; words are fitted inside each matched line. Missing or
uncertain lines are left unsung instead of being forced.
"""

from __future__ import annotations

import math
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from karaoke.align import (
    AlignError,
    _align_tokens,
    _fold_token,
    _line_from_words,
    _plausible_heard,
    _vocal_rms,
    _word_dict,
    reconcile_lyrics_with_transcript,
    transcribe_whisper,
)
from karaoke.gemini_lines import (
    GeminiBudget,
    GeminiLineError,
    plan_chunks,
    transcribe_lines,
    transcribe_lines_chunked,
)
from karaoke.gemini_models import DEFAULT_GEMINI_MODEL
from karaoke.line_match import match_lines
from karaoke.lyrics import extract_sung_lines
from karaoke.media import probe_duration
from karaoke.voiced import clip_for_whisper, voiced_spans

PAD = 0.8
SNAP_SHIFT = 0.20
MIN_WORD_COVERAGE = 0.5


def _words(segments: list[dict]) -> list[dict]:
    result: list[dict] = []
    for segment in segments or []:
        for word in segment.get("words") or []:
            text = " ".join(str(word.get("text") or "").split())
            if not text:
                continue
            try:
                start = float(word["start"])
                end = float(word["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if end <= start:
                end = start + 0.08
            result.append({"text": text, "start": start, "end": end})
    result.sort(key=lambda item: item["start"])
    return result


def _mid(word: dict) -> float:
    return (float(word["start"]) + float(word["end"])) / 2.0


def _window_coverage(words: list[dict], lines: list[dict]) -> float:
    """Fraction of heard words that fall inside a Gemini line window."""
    if not words:
        return 1.0
    windows = [(float(line["start"]), float(line["end"])) for line in lines]
    covered = 0
    for word in words:
        mid = _mid(word)
        if any(start - 1.0 <= mid <= end + 1.0 for start, end in windows):
            covered += 1
    return covered / len(words)


def _voice_threshold(levels: list[float]) -> float:
    peak = max(levels) if levels else 0.0
    return max(80.0, peak * 0.12)


def _region_has_missing_lyrics(
    start: float,
    end: float,
    whisper_words: list[dict],
    gemini_lines: list[dict],
    levels: list[float],
    hop: float,
) -> bool:
    """True when a chunk window has singing but no Gemini line covers it."""
    region = [word for word in whisper_words if start <= _mid(word) <= end]
    if len(region) >= 3:
        covered = sum(
            1
            for word in region
            if any(
                float(line["start"]) - 1.0 <= _mid(word) <= float(line["end"]) + 1.0
                for line in gemini_lines
            )
        )
        return covered / len(region) < 0.6
    if not levels:
        return False
    # Whisper may miss a quiet verse; RMS is the fallback signal.
    return _voiced_ratio(
        levels, hop, start, end, _voice_threshold(levels)
    ) >= 0.2


def _window_limit(line: dict) -> float:
    """Longest plausible window for one lyric line.

    Gemini sometimes loses its place on a long song and returns one 40–50s
    window for a short line. That window swallows several other lines, and
    counting its words as "covered" hides the dropped verse from the coverage
    check. 2.5s per word with a 12s floor still allows a slow, held ballad line.
    """
    words = max(1, len(str(line.get("text") or "").split()))
    return max(12.0, 2.5 * words + 4.0)


def _window_is_implausible(line: dict) -> bool:
    if str(line.get("status") or "matched") not in {"matched", "repeat"}:
        return False
    try:
        start = float(line.get("start"))
        end = float(line.get("end"))
    except (TypeError, ValueError):
        return True
    if end <= start:
        return True
    return end - start > _window_limit(line)


def _trusted_windows(gemini_lines: list[dict]) -> list[dict]:
    """Drop mis-timed windows so their span cannot fake lyric coverage."""
    return [line for line in gemini_lines if not _window_is_implausible(line)]


def _is_sung_run(
    run_start: float | None,
    run_end: float,
    run_count: int,
    min_seconds: float,
    min_words: int,
    levels_hop: tuple[list[float], float] | None,
) -> bool:
    if run_start is None or run_count < min_words or run_end - run_start < min_seconds:
        return False
    if not levels_hop:
        return True
    levels, hop = levels_hop
    if not levels or hop <= 0:
        return True
    return (
        _voiced_ratio(levels, hop, run_start, run_end, _voice_threshold(levels))
        >= 0.2
    )


def _uncovered_run(
    whisper_words: list[dict],
    gemini_lines: list[dict],
    *,
    min_seconds: float = 6.0,
    min_words: int = 5,
    levels_hop: tuple[list[float], float] | None = None,
) -> bool:
    """True when Whisper hears a sustained region that no Gemini line covers.

    Global word coverage can still look healthy when Gemini loses its place
    and shifts one block 30-50s late: the shifted windows cover other singing
    while the real region is left completely uncovered. Look for a contiguous
    uncovered run instead of averaging over the whole song.

    When ``levels_hop`` is given, ignore runs in silent stretches where
    Whisper tends to hallucinate during instrumental breaks.
    """
    if not whisper_words or not gemini_lines:
        return False
    windows = [
        (float(line["start"]) - 1.0, float(line["end"]) + 1.0)
        for line in gemini_lines
    ]
    run_start: float | None = None
    run_end = 0.0
    run_count = 0
    for word in sorted(whisper_words, key=lambda item: float(item["start"])):
        start = float(word["start"])
        end = float(word["end"])
        mid = (start + end) / 2.0
        if any(left <= mid <= right for left, right in windows):
            if _is_sung_run(
                run_start,
                run_end,
                run_count,
                min_seconds,
                min_words,
                levels_hop,
            ):
                return True
            run_start = None
            run_end = 0.0
            run_count = 0
            continue
        if run_start is None:
            run_start = start
        run_end = max(run_end, end)
        run_count += 1
    return _is_sung_run(
        run_start, run_end, run_count, min_seconds, min_words, levels_hop
    )


def _chunk_reason(
    gemini_lines: list[dict],
    whisper_words: list[dict],
    references: list[str],
    duration: float,
    *,
    levels_hop: tuple[list[float], float] | None = None,
) -> str:
    """Return why a full-song answer should be redone in chunks, or ``""``."""
    if not gemini_lines:
        return "Gemini không trả câu nào"
    trusted = _trusted_windows(gemini_lines)
    if len(trusted) < len(gemini_lines):
        return f"{len(gemini_lines) - len(trusted)} cửa sổ thời gian bất thường"
    first = min(float(item["start"]) for item in trusted)
    covered = (
        max(float(item["end"]) for item in trusted) - first
    ) / max(1.0, duration)
    line_ratio = len(trusted) / max(1, len(references))
    late_start = bool(whisper_words) and first > whisper_words[0]["start"] + 8.0
    word_cov = _window_coverage(whisper_words, trusted)
    if covered < 0.55:
        return f"chỉ phủ {covered * 100:.0f}% độ dài bài"
    if line_ratio < 0.8 and word_cov < 0.75:
        return (
            f"chỉ có {len(trusted)}/{len(references)} câu và "
            f"{word_cov * 100:.0f}% từ Whisper"
        )
    if late_start:
        return "bắt đầu trễ hơn 8 giây"
    if word_cov < 0.55:
        return f"chỉ phủ {word_cov * 100:.0f}% từ Whisper"
    if _uncovered_run(whisper_words, trusted, levels_hop=levels_hop):
        return "có đoạn hát liên tục không nằm trong cửa sổ nào"
    return ""


def _needs_chunk(
    gemini_lines: list[dict],
    whisper_words: list[dict],
    references: list[str],
    duration: float,
    *,
    levels_hop: tuple[list[float], float] | None = None,
) -> bool:
    return bool(
        _chunk_reason(
            gemini_lines,
            whisper_words,
            references,
            duration,
            levels_hop=levels_hop,
        )
    )


def _snap_time(moment: float, levels: list[float], hop: float, threshold: float) -> float:
    if not levels:
        return moment
    index = max(0, min(len(levels) - 1, int(round(moment / hop))))
    limit = max(1, int(SNAP_SHIFT / hop))
    best = None
    best_distance = None
    for distance in range(0, limit + 1):
        for candidate in (index - distance, index + distance):
            if 0 <= candidate < len(levels) and levels[candidate] >= threshold:
                best = candidate
                best_distance = distance
                break
        if best is not None:
            break
    if best is None:
        return moment
    return best * hop


def _spread(tokens: list[str], start: float, end: float) -> list[dict]:
    if not tokens:
        return []
    if end <= start:
        end = start + 0.08 * len(tokens)
    step = (end - start) / len(tokens)
    return [
        _word_dict(token, start + step * index, start + step * (index + 1))
        for index, token in enumerate(tokens)
    ]


def _words_for_line(
    text: str,
    start: float,
    end: float,
    heard: list[dict],
    levels: list[float],
    hop: float,
    threshold: float,
) -> list[dict]:
    tokens = text.split()
    if not tokens:
        return []
    if not heard:
        return _spread(tokens, start, end)
    pairs = _align_tokens(tokens, [word["text"] for word in heard])
    times: list[tuple[float, float] | None] = [None] * len(tokens)
    for position, (heard_index, _score) in enumerate(pairs):
        if heard_index is None:
            continue
        word = heard[heard_index]
        times[position] = (word["start"], word["end"])

    first = next((index for index, value in enumerate(times) if value is not None), None)
    if first is None:
        return _spread(tokens, start, end)
    if first > 0:
        for offset, item in enumerate(_spread(tokens[:first], start, times[first][0])):
            times[offset] = (item["start"], item["end"])
    last = max(index for index, value in enumerate(times) if value is not None)
    if last < len(tokens) - 1:
        for offset, item in enumerate(_spread(tokens[last + 1 :], times[last][1], end)):
            times[last + 1 + offset] = (item["start"], item["end"])

    index = first
    while index < last:
        if times[index + 1] is not None:
            index += 1
            continue
        gap_end = index + 1
        while times[gap_end] is None:
            gap_end += 1
        for offset, item in enumerate(
            _spread(tokens[index + 1 : gap_end], times[index][1], times[gap_end][0])
        ):
            times[index + 1 + offset] = (item["start"], item["end"])
        index = gap_end

    result: list[dict] = []
    previous_end = start
    for token, time in zip(tokens, times):
        if time is None:
            continue
        # Snap first, then enforce order. Snapping a start can move it back by up
        # to SNAP_SHIFT; clamping before the snap could leave overlapping words.
        word_start = _snap_time(min(max(time[0], start), end), levels, hop, threshold)
        word_end = _snap_time(min(max(time[1], start), end), levels, hop, threshold)
        word_start = max(start, previous_end, word_start)
        if word_start > end - 0.08:
            word_start = max(start, end - 0.08)
        word_end = max(word_end, word_start + 0.08)
        if word_end > end:
            word_end = end if end > word_start else word_start + 0.08
        result.append(_word_dict(token, word_start, word_end))
        previous_end = word_end
    return result or _spread(tokens, start, end)


def _line_confidence(line: dict, words: list[dict], ref: str) -> float:
    base = float(line.get("confidence") or 0.0)
    coverage = min(1.0, len(words) / max(1, len(ref.split())))
    return max(0.0, min(1.0, 0.7 * base + 0.3 * coverage))


def _apply_window_boundaries(lines: list[dict]) -> None:
    """Blend Gemini line boundaries with word boundaries without moving lines.

    Ends are adjusted first. A Gemini end may extend a held note, but only if it
    stays before the next word start. Then starts may use the Gemini start when
    it fills a real gap after the previous adjusted end. This fixes the easy-song
    case where the first Whisper word starts about 0.2s late.
    """
    lines.sort(key=lambda item: (float(item["start"]), float(item["end"])))
    word_starts = [float(item["start"]) for item in lines]
    for index, line in enumerate(lines):
        word_end = float(line["end"])
        gemini_end = line.pop("window_end", None)
        next_word_start = word_starts[index + 1] if index + 1 < len(lines) else None
        if (
            gemini_end is not None
            and float(gemini_end) > word_end + 0.10
            and (next_word_start is None or float(gemini_end) <= next_word_start - 0.02)
        ):
            line["end"] = float(gemini_end)

    previous_end = 0.0
    for line in lines:
        word_start = float(line["start"])
        gemini_start = line.pop("window_start", None)
        start = word_start
        early = word_start - float(gemini_start) if gemini_start is not None else 0.0
        if (
            gemini_start is not None
            and 0.10 < early <= 0.35
            and float(gemini_start) >= previous_end + 0.02
        ):
            start = float(gemini_start)
        line["start"] = max(start, previous_end)
        previous_end = float(line["end"])


def _cut_overlaps(lines: list[dict]) -> None:
    lines.sort(key=lambda item: (float(item["start"]), float(item["end"])))
    for index in range(1, len(lines)):
        previous = lines[index - 1]
        current = lines[index]
        if float(current["start"]) >= float(previous["end"]):
            continue
        midpoint = (float(previous["end"]) + float(current["start"])) / 2.0
        previous["end"] = max(float(previous["start"]) + 0.08, midpoint)
        current["start"] = min(float(current["end"]) - 0.08, midpoint)
        for word in previous.get("words") or []:
            word["end"] = min(float(word["end"]), float(previous["end"]))
        for word in current.get("words") or []:
            word["start"] = max(float(word["start"]), float(current["start"]))


def _plausible_extra(text: str) -> bool:
    """Reject ASR noise that is not a pronounceable Latin/Vietnamese word."""
    if not _plausible_heard(text):
        return False
    folded = "".join(
        char
        for char in unicodedata.normalize("NFD", text.casefold())
        if char.isalpha() and not unicodedata.combining(char)
    )
    return len(folded) >= 2 and any(char in "aeiouy" for char in folded)


def _voiced_ratio(
    levels: list[float],
    hop: float,
    start: float,
    end: float,
    threshold: float,
) -> float:
    if not levels or hop <= 0:
        return 1.0
    first = max(0, int(start / hop))
    last = min(len(levels), int(end / hop) + 1)
    if last <= first:
        return 0.0
    voiced = sum(1 for level in levels[first:last] if level >= threshold)
    return voiced / (last - first)


def _build_from_match(
    references: list[str],
    match: dict,
    whisper_words: list[dict],
    vocal_path: Path,
    log=None,
    levels_hop: tuple[list[float], float] | None = None,
) -> list[dict]:
    def note(message: str) -> None:
        if log is not None:
            log(message)

    levels, hop = levels_hop if levels_hop is not None else _vocal_rms(vocal_path)
    peak = max(levels) if levels else 0.0
    threshold = max(80.0, peak * 0.12)
    used: set[int] = set()
    lines: list[dict] = []
    dropped_extras = 0

    planned: list[tuple[float, dict, str, int]] = []
    for item in match.get("matched", []) + match.get("repeat", []):
        ref_index = item.get("reference_index")
        if ref_index is None or not 0 <= int(ref_index) < len(references):
            continue
        planned.append(
            (float(item["start"]), item, references[int(ref_index)], int(ref_index))
        )
    planned.sort(key=lambda entry: (entry[0], float(entry[1]["end"])))

    # Pass 1: every matched line claims the words inside its Gemini window.
    # Overlapping windows must not let an earlier line steal a later line's core
    # words through the padded fallback below.
    claims: list[tuple[float, float, dict, str, int, list[int]]] = []
    for start, item, ref, ref_index in planned:
        end = float(item["end"])
        core = [
            index
            for index, word in enumerate(whisper_words)
            if index not in used and start <= _mid(word) <= end
        ]
        for index in core:
            used.add(index)
        claims.append((start, end, item, ref, ref_index, core))

    # Pass 2: after all cores are claimed, pad only lines that are still short.
    for start, end, item, ref, ref_index, core in claims:
        if len(core) < max(1, int(len(ref.split()) * MIN_WORD_COVERAGE)):
            for index, word in enumerate(whisper_words):
                if index in used:
                    continue
                if start - PAD <= _mid(word) <= end + PAD:
                    core.append(index)
                    used.add(index)
            core.sort()

    for start, end, item, ref, ref_index, core in claims:
        heard = [whisper_words[index] for index in core]
        words = _words_for_line(ref, start, end, heard, levels, hop, threshold)
        line_start = words[0]["start"] if words else start
        line_end = words[-1]["end"] if words else end
        confidence = _line_confidence(item, words, ref)
        line = _line_from_words(ref, words or _spread(ref.split(), start, end), uncertain=confidence < 0.7)
        line.update(
            {
                "reference_index": ref_index,
                "heard_text": item.get("heard_text", ""),
                "confidence": confidence,
                "text_similarity": item.get("text_similarity", 0.0),
                "status": item.get("status", "matched"),
                "window_start": start,
                "window_end": end,
            }
        )
        if item.get("status") == "repeat":
            line["repeated"] = True
            line["occurrence"] = item.get("occurrence", 1)
        if line_start < line_end:
            line["start"] = line_start
            line["end"] = line_end
        lines.append(line)

    for item in match.get("extra", []):
        start = float(item["start"])
        end = float(item["end"])
        text = " ".join(str(item.get("text") or "").split())
        core = [
            index
            for index, word in enumerate(whisper_words)
            if index not in used and start <= _mid(word) <= end
        ]
        for index in core:
            used.add(index)
        heard = [whisper_words[index] for index in sorted(core)]
        words = heard or _spread(text.split(), start, end)
        # Keep the saved text identical to the word list, otherwise
        # normalize_edited_lines rebuilds it from words and the line changes.
        spoken = " ".join(str(word["text"]) for word in words).strip()
        kind = item.get("kind", "extra")
        if kind != "nlv":
            dropped_extras += 1
            continue
        voiced = _voiced_ratio(levels, hop, start, end, threshold)
        if not spoken or voiced < 0.5 or not _plausible_extra(spoken):
            dropped_extras += 1
            continue
        line = _line_from_words(spoken, words, uncertain=False)
        line["status"] = "extra"
        line["kind"] = "nlv"
        line["label"] = "chant" if (end - start) >= 2.5 and voiced >= 0.6 else "adlib"
        lines.append(line)

    _apply_window_boundaries(lines)
    _cut_overlaps(lines)
    unsung = match.get("unsung") or []
    if unsung:
        note(f"{len(unsung)} câu không đủ tin cậy nên bỏ trống.")
    if dropped_extras:
        note(f"Bỏ {dropped_extras} đoạn hát nghi vấn (không đủ rõ để thành câu).")
    return lines


def align_with_gemini_lines(
    vocal_path: Path,
    lyrics: str,
    language: str,
    model_name: str,
    device: str,
    log,
    *,
    no_speech_threshold: float | None = None,
    whisper_retry: bool = True,
    gemini_model: str = DEFAULT_GEMINI_MODEL,
    gemini_start: float | None = None,
    gemini_end: float | None = None,
    use_cache: bool = True,
    whisper_engine: str = "auto",
    whisper_vad: str = "off",
    gemini_workers: int = 3,
    align_parallel: bool = True,
) -> list[dict]:
    """Run Approach B. Falls back to reconcile if Gemini/matching is unusable."""
    references = extract_sung_lines(lyrics)
    if not references:
        raise AlignError("Chưa có lời đã nhập để ghép chữ.")

    try:
        duration = probe_duration(vocal_path)
    except Exception:
        duration = 0.0
    try:
        levels, hop = _vocal_rms(vocal_path)
    except Exception:
        levels, hop = [], 0.03
    clip = None
    if whisper_vad == "rms" and levels and duration > 0:
        # Merging 1.5s gaps keeps the clip list short; long lists make
        # mlx-whisper slower (upstream #1285). clip_for_whisper rejects
        # fragmented/mostly-voiced songs and falls back to the full file.
        clip = clip_for_whisper(voiced_spans(levels, hop, min_gap=1.5), duration)

    def whisper_log(message: str) -> None:
        log(f"[Whisper] {message}")

    def gemini_log(message: str) -> None:
        log(f"[Gemini] {message}")

    def run_whisper():
        return transcribe_whisper(
            vocal_path,
            language,
            model_name,
            device,
            whisper_log,
            no_speech_threshold=no_speech_threshold,
            whisper_retry=whisper_retry,
            clip_timestamps=clip,
            engine=whisper_engine,
            vad=whisper_vad == "silero",
        )

    def run_gemini_full():
        return transcribe_lines(
            vocal_path,
            lyrics,
            language=language,
            model=gemini_model,
            start=gemini_start,
            end=gemini_end,
            log=gemini_log,
            use_cache=use_cache,
            budget=GeminiBudget(4),
        )

    def config_error(error: Exception) -> bool:
        return bool(getattr(error, "config", False))

    segments = None
    gemini_lines = None
    if align_parallel and gemini_start is None and gemini_end is None:
        executor = ThreadPoolExecutor(max_workers=2)
        gemini_future = None

        def consume(future) -> None:
            try:
                future.exception()
            except Exception:
                pass

        try:
            whisper_future = executor.submit(run_whisper)
            gemini_future = executor.submit(run_gemini_full)
            gemini_future.add_done_callback(consume)
            segments = whisper_future.result()
            try:
                gemini_lines = gemini_future.result()
            except GeminiLineError as error:
                if config_error(error):
                    log(f"Gemini full-song lỗi cấu hình ({error}); dùng Whisper fallback.")
                    return reconcile_lyrics_with_transcript(references, segments)
                log(f"Gemini full-song lỗi tạm thời ({error}); thử chunk.")
                gemini_lines = None
        finally:
            if gemini_future is not None and not gemini_future.done():
                gemini_future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
    else:
        segments = run_whisper()
        try:
            gemini_lines = run_gemini_full()
        except GeminiLineError as error:
            if config_error(error):
                log(f"Gemini full-song lỗi cấu hình ({error}); dùng Whisper fallback.")
                return reconcile_lyrics_with_transcript(references, segments)
            if gemini_start is not None or gemini_end is not None:
                log(f"Gemini line pass lỗi ({error}); dùng Whisper fallback.")
                return reconcile_lyrics_with_transcript(references, segments)
            log(f"Gemini full-song lỗi tạm thời ({error}); thử chunk.")
            gemini_lines = None

    whisper_words = _words(segments)
    failures: list[tuple[int, str]] = []
    chunks: list[tuple[float, float]] = []
    try:
        if gemini_start is None and gemini_end is None and gemini_lines is not None:
            reason = _chunk_reason(
                gemini_lines,
                whisper_words,
                references,
                duration,
                levels_hop=(levels, hop),
            )
            if reason:
                log(f"Gemini full-song chưa phủ đủ ({reason}); chạy lại theo chunk.")
                gemini_lines = None

        if gemini_lines is None:
            chunks = plan_chunks(vocal_path, levels_hop=(levels, hop)) if duration > 0 else []
            chunk_result = transcribe_lines_chunked(
                vocal_path,
                lyrics,
                language=language,
                model=gemini_model,
                log=gemini_log,
                use_cache=use_cache,
                workers=gemini_workers,
                chunks=chunks or None,
            )
            if isinstance(chunk_result, tuple):
                gemini_lines, failures = chunk_result
            else:  # compatibility with older mocks/tests
                gemini_lines, failures = chunk_result, []
            if not gemini_lines:
                log("Gemini chunk không trả câu nào; dùng Whisper fallback.")
                return reconcile_lyrics_with_transcript(references, segments)
            if failures:
                log(f"{len(failures)} chunk Gemini lỗi; kiểm tra vùng lời.")

        match = match_lines(references, gemini_lines, whisper_words)
        global_coverage = _window_coverage(whisper_words, gemini_lines)
        needs_region_check = bool(failures) or (
            bool(match.get("unsung")) and global_coverage < 0.8
        )
        if chunks and needs_region_check:
            if any(
                _region_has_missing_lyrics(
                    start, end, whisper_words, gemini_lines, levels, hop
                )
                for start, end in chunks
            ):
                log("Có vùng có lời nhưng Gemini bỏ trống; dùng Whisper fallback.")
                return reconcile_lyrics_with_transcript(references, segments)
        if not match.get("matched") and not match.get("repeat"):
            log("Gemini không khớp được câu nào; dùng Whisper fallback.")
            return reconcile_lyrics_with_transcript(references, segments)
        matched_count = len(match.get("matched", [])) + len(match.get("repeat", []))
        if matched_count < len(references) * 0.6:
            log(
                f"Chỉ ghép được {matched_count}/{len(references)} câu. "
                "Kiểm tra lời nhập và audio; các câu còn lại sẽ để trống."
            )

        lines = _build_from_match(
            references,
            match,
            whisper_words,
            vocal_path,
            log,
            levels_hop=(levels, hop),
        )
        if not lines:
            log("Không dựng được dòng nào từ kết quả Gemini; dùng Whisper fallback.")
            return reconcile_lyrics_with_transcript(references, segments)
    except GeminiLineError as error:
        log(f"Gemini line pass lỗi ({error}). Dùng Whisper fallback.")
        return reconcile_lyrics_with_transcript(references, segments)
    except Exception as error:
        # Matching/word-fit errors must not bubble up to align_job: that would
        # run Whisper a second time. Reuse the transcript already in memory.
        log(f"Approach B lỗi ({error}); dùng Whisper fallback.")
        return reconcile_lyrics_with_transcript(references, segments)

    log(
        f"Approach B xong: {len(match.get('matched', []))} câu khớp, "
        f"{len(match.get('repeat', []))} lặp, {len(match.get('unsung', []))} bỏ trống."
    )
    return lines
