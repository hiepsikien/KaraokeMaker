from __future__ import annotations

import copy
import math
import threading
import unicodedata
import wave
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

import numpy as np

from karaoke.lyrics import extract_sung_lines, normalize_token
from karaoke.media import MediaError, is_pcm16_wav, normalize_translation_text, pcm16_wav, probe_duration
from karaoke.voiced import clip_for_whisper, voiced_spans
from karaoke.whisper_backend import load_whisper_model

_WHISPER_LOCK = threading.Lock()


class AlignError(RuntimeError):
    pass


class WhisperFailed(AlignError):
    """Whisper itself failed; retrying the whole job would only load it again."""


def _word_dict(text: str, start: float, end: float) -> dict:
    if end <= start:
        end = start + 0.08
    return {"text": text, "start": float(start), "end": float(end)}


def _word_value(word, key: str):
    if isinstance(word, dict):
        return word.get(key)
    return getattr(word, key, None)


def _words_from_segment(segment) -> list[dict]:
    raw_words = segment.get("words") if isinstance(segment, dict) else getattr(segment, "words", None)
    words = []
    for word in raw_words or []:
        text = str(_word_value(word, "word") or "").strip()
        start = _word_value(word, "start")
        end = _word_value(word, "end")
        if not text or start is None or end is None:
            continue
        words.append(_word_dict(text, float(start), float(end)))
    if words:
        return words
    text = str(
        (segment.get("text") if isinstance(segment, dict) else getattr(segment, "text", ""))
        or ""
    ).strip()
    if not text:
        return []
    start = segment.get("start") if isinstance(segment, dict) else getattr(segment, "start", 0)
    end = segment.get("end") if isinstance(segment, dict) else getattr(segment, "end", 0)
    return [_word_dict(text, float(start or 0), float(end or 0))]


def _line_from_words(
    text: str,
    words: list[dict],
    uncertain: bool = False,
    supplemented: bool = False,
) -> dict:
    line = {
        "text": text,
        "start": words[0]["start"],
        "end": words[-1]["end"],
        "words": words,
    }
    if uncertain:
        line["uncertain"] = True
    if supplemented:
        line["supplemented"] = True
    return line


def _carry_line(source: dict, words: list[dict]) -> dict:
    line = _line_from_words(
        source["text"],
        words,
        uncertain=bool(source.get("uncertain")),
        supplemented=bool(source.get("supplemented")),
    )
    for key, value in source.items():
        if key in {"text", "start", "end", "words"}:
            continue
        line[key] = copy.deepcopy(value)
    return line


def _translation_key(text: str) -> str:
    tokens = str(text or "").split()
    return " ".join(_fold_token(token).replace("đ", "d") for token in tokens)


def carry_translations(old_lines: list[dict], new_lines: list[dict]) -> list[dict]:
    """Copy translations from old lines to new lines matched by folded text.

    Repeated lines are consumed in occurrence order. A new line whose text did
    not exist before is left without a translation instead of inheriting a
    mismatched one.
    """
    buckets: dict[str, list[str]] = {}
    for line in old_lines or []:
        if not isinstance(line, dict):
            continue
        key = _translation_key(line.get("text", ""))
        buckets.setdefault(key, []).append(
            normalize_translation_text(line.get("translation_en", ""))
        )
    cursor: dict[str, int] = {}
    result: list[dict] = []
    for line in new_lines or []:
        item = copy.deepcopy(line)
        key = _translation_key(item.get("text", ""))
        index = cursor.get(key, 0)
        values = buckets.get(key, [])
        translation = values[index] if index < len(values) else ""
        cursor[key] = index + 1
        if translation:
            item["translation_en"] = translation
        else:
            item.pop("translation_en", None)
        result.append(item)
    return result


_GAP_LIMIT = 1.5
_SHORT_WORD = 0.28
_LONG_WORD = 2.4


def _typical_duration(words: list[dict]) -> float:
    durations = [word["end"] - word["start"] for word in words]
    healthy = [item for item in durations if _SHORT_WORD <= item <= _LONG_WORD]
    if not healthy:
        return 0.4
    healthy.sort()
    return healthy[len(healthy) // 2]


def repair_stretched_words(words: list[dict]) -> tuple[list[dict], int]:
    """Pull words that were parked across a long instrumental gap back onto the sung phrase."""
    if not words:
        return [], 0
    repaired: list[dict] = [dict(words[0])]
    moved = 0
    for source in words[1:]:
        word = dict(source)
        previous = repaired[-1]
        gap = word["start"] - previous["end"]
        duration = word["end"] - word["start"]
        if gap > _GAP_LIMIT:
            typical = _typical_duration(repaired)
            if duration < _SHORT_WORD or duration > _LONG_WORD:
                duration = max(typical, _SHORT_WORD)
            word["start"] = previous["end"] + 0.06
            word["end"] = word["start"] + duration
            moved += 1
        repaired.append(_word_dict(word["text"], word["start"], word["end"]))
    return repaired, moved


def _loosen_packed(words: list[dict], limit: float | None = None) -> list[dict]:
    """Give packed words enough time for the gold sweep to follow the voice."""
    if len(words) < 2:
        return words
    floor = 0.42
    start = words[0]["start"]
    durations = [max(word["end"] - word["start"], floor) for word in words]
    if limit is not None:
        available = limit - start
        if available < 0.12 * len(words):
            return words
        total = sum(durations)
        if total > available:
            scale = available / total
            durations = [item * scale for item in durations]
    cursor = start
    loosened: list[dict] = []
    for word, duration in zip(words, durations):
        loosened.append(_word_dict(word["text"], cursor, cursor + duration))
        cursor += duration
    return loosened


def _vocal_rms(vocal_path: Path, hop: float = 0.03) -> tuple[list[float], float]:
    try:
        with pcm16_wav(vocal_path) as wav_path:
            with wave.open(str(wav_path), "rb") as handle:
                channels = handle.getnchannels()
                width = handle.getsampwidth()
                rate = handle.getframerate()
                frames = handle.readframes(handle.getnframes())
    except MediaError as error:
        raise AlignError(str(error)) from error
    if width != 2 or rate <= 0 or channels <= 0:
        raise AlignError("File vocal không phải WAV 16-bit.")
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float64)
    if channels > 1:
        usable = (samples.size // channels) * channels
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    hop_count = max(1, int(hop * rate))
    window_count = max(0, samples.size // hop_count - 1)
    if window_count == 0:
        return [], hop
    windowed = samples[: window_count * hop_count].reshape(window_count, hop_count)
    levels = np.sqrt(np.mean(windowed * windowed, axis=1))
    return levels.tolist(), hop


def _voice_bounds(levels: list[float], hop: float, origin: float, limit: float) -> tuple[float, float, float] | None:
    """Return the sung phrase that contains this line, stopping at a real silence."""
    if not levels:
        return None
    start_index = max(0, int((origin - 0.25) / hop))
    end_index = min(len(levels) - 1, int(limit / hop))
    if end_index <= start_index:
        return None
    window = levels[start_index : end_index + 1]
    peak = max(window)
    if peak < 80:
        return None
    threshold = peak * 0.12
    active = [index for index, level in enumerate(window) if level >= threshold]
    if not active:
        return None
    runs: list[tuple[int, int]] = []
    run_start = previous = active[0]
    for index in active[1:]:
        if (index - previous) * hop > 0.55:
            runs.append((run_start, previous))
            run_start = index
        previous = index
    runs.append((run_start, previous))
    origin_index = int(origin / hop) - start_index
    chosen = runs[0]
    for run in runs:
        if run[0] - 4 <= origin_index <= run[1] + 8:
            chosen = run
            break
    finish = chosen[1]
    for run in runs:
        if run[0] > finish and (run[0] - finish) * hop < 0.7:
            finish = run[1]
    return (start_index + chosen[0]) * hop, (start_index + finish + 1) * hop, threshold


def _place_into_span(words: list[dict], start: float, end: float) -> list[dict]:
    """Put every word of the line inside the time the voice is actually singing."""
    span = max(0.12 * len(words), end - start)
    weights: list[float] = []
    for word in words:
        duration = word["end"] - word["start"]
        inside = start - 0.2 <= word["start"] <= end + 0.2 and 0.08 <= duration <= 1.6
        weights.append(duration if inside else -1.0)
    known = [item for item in weights if item > 0]
    typical = sorted(known)[len(known) // 2] if known else span / len(words)
    weights = [item if item > 0 else typical for item in weights]
    scale = span / sum(weights)
    cursor = start
    placed: list[dict] = []
    for word, weight in zip(words, weights):
        duration = max(0.08, weight * scale)
        placed.append(_word_dict(word["text"], cursor, cursor + duration))
        cursor += duration
    if placed:
        placed[-1]["end"] = start + span
    return placed


def _absorb_voiced_gaps(words: list[dict], levels: list[float], hop: float, threshold: float) -> list[dict]:
    """A gap that is still loud is the singer holding the previous word."""
    adjusted = [dict(word) for word in words]
    for index in range(1, len(adjusted)):
        gap_start = adjusted[index - 1]["end"]
        gap_end = adjusted[index]["start"]
        if gap_end - gap_start < 0.45:
            continue
        first = max(0, int(gap_start / hop))
        last = min(len(levels), int(gap_end / hop))
        if last <= first:
            continue
        voiced = sum(1 for level in levels[first:last] if level >= threshold)
        if voiced / (last - first) >= 0.55:
            adjusted[index - 1]["end"] = gap_end
    return [_word_dict(word["text"], word["start"], word["end"]) for word in adjusted]


def fit_lines_to_voice(lines: list[dict], vocal_path: Path, log=None) -> list[dict]:
    """Keep each lyric on screen for the note that is actually being sung."""

    def note(message: str) -> None:
        if log is not None:
            log(message)

    if not is_pcm16_wav(vocal_path):
        note(f"{vocal_path.name} không phải WAV 16-bit. Đang chuyển tạm để đo tiếng hát.")
    levels, hop = _vocal_rms(vocal_path)
    fitted: list[dict] = []
    quiet = 0
    short = 0
    for index, line in enumerate(lines):
        words = line.get("words") or []
        if not words:
            continue
        next_start = lines[index + 1]["start"] if index + 1 < len(lines) else words[0]["start"] + 12
        bounds = _voice_bounds(levels, hop, words[0]["start"], min(next_start - 0.04, words[0]["start"] + 12))
        if bounds is None:
            quiet += 1
            fitted.append(line)
            continue
        active_start, active_end, threshold = bounds
        if fitted:
            active_start = max(active_start, fitted[-1]["end"])
        if active_end - active_start < 0.18 * len(words):
            short += 1
            fitted.append(line)
            continue
        outside = any(word["start"] > active_end + 0.25 for word in words)
        word_span = words[-1]["end"] - words[0]["start"]
        active_span = active_end - active_start
        if outside or word_span > active_span * 1.45:
            words = _place_into_span(words, active_start, active_end)
        else:
            words = _absorb_voiced_gaps(words, levels, hop, threshold)
            if active_end > words[-1]["end"] + 0.22:
                words[-1] = _word_dict(words[-1]["text"], words[-1]["start"], min(active_end, words[-1]["end"] + 2.5))
        fitted.append(_carry_line(line, words))
    parts: list[str] = []
    if quiet:
        parts.append(f"{quiet} câu vì không thấy đoạn hát đủ lớn")
    if short:
        parts.append(f"{short} câu vì đoạn hát ngắn hơn số chữ")
    if parts:
        note("Giữ nguyên " + ", ".join(parts) + ".")
    return fitted


def loosen_against_next_line(lines: list[dict]) -> list[dict]:
    loosened: list[dict] = []
    for index, line in enumerate(lines):
        words = line["words"]
        if line.get("repaired") and index + 1 < len(lines):
            words = _loosen_packed(words, lines[index + 1]["start"] - 0.08)
        elif line.get("repaired"):
            words = _loosen_packed(words)
        if words:
            loosened.append(_carry_line(line, words))
    return loosened


def _match_lines(lines: list[str], timed_words: list[dict]) -> list[dict]:
    cursor = 0
    matched: list[dict] = []
    for line in lines:
        tokens = line.split()
        words: list[dict] = []
        for token in tokens:
            if cursor < len(timed_words):
                source = timed_words[cursor]
                cursor += 1
                words.append(_word_dict(token, source["start"], source["end"]))
            elif words:
                tail = words[-1]
                words.append(_word_dict(token, tail["end"], tail["end"] + 0.12))
            else:
                words.append(_word_dict(token, 0.0, 0.12))
        if words:
            matched.append(_line_from_words(line, words, uncertain=True))
    return matched


def _spread_tokens(tokens: list[str], start: float, end: float) -> list[dict]:
    """Place the user's words evenly across the time Whisper gave the line."""
    if not tokens:
        return []
    if end <= start:
        end = start + 0.12 * len(tokens)
    span = (end - start) / len(tokens)
    return [
        _word_dict(token, start + span * index, start + span * (index + 1))
        for index, token in enumerate(tokens)
    ]


def _segments_match_lines(lines: list[str], segments) -> list[dict] | None:
    if len(segments) != len(lines):
        return None
    matched: list[dict] = []
    for line, segment in zip(lines, segments):
        words = _words_from_segment(segment)
        tokens = line.split()
        uncertain = False
        if len(words) == len(tokens) and all(
            normalize_token(word["text"]) == normalize_token(token)
            for word, token in zip(words, tokens)
        ):
            words = [
                _word_dict(token, word["start"], word["end"])
                for token, word in zip(tokens, words)
            ]
        elif len(words) == len(tokens):
            words = [
                _word_dict(token, word["start"], word["end"])
                for token, word in zip(tokens, words)
            ]
            uncertain = True
        else:
            if not words:
                return None
            words = _spread_tokens(tokens, words[0]["start"], words[-1]["end"])
            uncertain = True
        if not words:
            return None
        matched.append(_line_from_words(line, words, uncertain=uncertain))
    return matched


def _fold_token(text: str) -> str:
    folded = unicodedata.normalize("NFD", normalize_token(text))
    return "".join(char for char in folded if unicodedata.category(char) != "Mn")


@lru_cache(maxsize=65536)
def _folded_similarity(left: str, right: str) -> float:
    """Likeness of two tone-folded syllables, 0 to 1."""
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if len(left) >= 2 and len(right) >= 2 and (left in right or right in left):
        shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
        if len(shorter) / len(longer) >= 0.75:
            return 0.85
    return SequenceMatcher(None, left, right).ratio()


# A pair scores 2 * likeness - 1, so a misheard syllable that is at least 35% alike
# still beats leaving both words unpaired.
_SKIP = -0.15
_SURE = 0.72
_CLUSTER_GAP = 6.0


def _align_tokens(typed: list[str], heard: list[str]) -> list[tuple[int | None, float]]:
    """Pair every typed syllable with a heard one, in song order, across the whole song."""
    rows = len(typed)
    cols = len(heard)
    previous = [col * _SKIP for col in range(cols + 1)]
    moves: list[bytearray] = []
    for row in range(1, rows + 1):
        current = [row * _SKIP] + [0.0] * cols
        move = bytearray(cols + 1)
        move[0] = 1
        token = typed[row - 1]
        for col in range(1, cols + 1):
            pair = previous[col - 1] + 2 * _folded_similarity(token, heard[col - 1]) - 1
            skip_typed = previous[col] + _SKIP
            skip_heard = current[col - 1] + _SKIP
            if pair >= skip_typed and pair >= skip_heard:
                current[col] = pair
            elif skip_typed >= skip_heard:
                current[col] = skip_typed
                move[col] = 1
            else:
                current[col] = skip_heard
                move[col] = 2
        moves.append(move)
        previous = current

    pairs: list[tuple[int | None, float]] = [(None, 0.0)] * rows
    row, col = rows, cols
    while row > 0:
        step = moves[row - 1][col] if col > 0 else 1
        if step == 0:
            pairs[row - 1] = (col - 1, _folded_similarity(typed[row - 1], heard[col - 1]))
            row -= 1
            col -= 1
        elif step == 1:
            row -= 1
        else:
            col -= 1
    return pairs


def _trusted(anchors: list[tuple[int, int, float]], token_count: int) -> bool:
    """A few pairs borrowed from a neighbour's tail are not this line being sung."""
    if len(anchors) < max(1, math.ceil(token_count * 0.4)):
        return False
    return any(score >= _SURE for _position, _heard, score in anchors)


_LONGEST_WORD = 4.0


def _held_long(word: dict) -> bool:
    return word["end"] - word["start"] > _LONGEST_WORD


def _plausible_heard(text: str) -> bool:
    """Drop Whisper's hallucinations in a non-Latin script. Long held words are judged after pairing."""
    for char in text:
        if char.isalpha() and "LATIN" not in unicodedata.name(char, ""):
            return False
    return True


def _after_previous(line: dict, previous_end: float) -> dict:
    """Keep a line from starting before the line above it ends."""
    if line["start"] >= previous_end:
        return line
    start = previous_end + 0.02
    if line["end"] - start < 0.08 * len(line["words"]):
        flagged = dict(line)
        flagged["uncertain"] = True
        return flagged
    span = max(1e-6, line["end"] - line["start"])
    scale = (line["end"] - start) / span
    words = [
        _word_dict(word["text"], start + (word["start"] - line["start"]) * scale, start + (word["end"] - line["start"]) * scale)
        for word in line["words"]
    ]
    return _carry_line(line, words)


def _main_cluster(anchors: list[tuple[int, int, float]], flat: list[dict]) -> list[tuple[int, int, float]]:
    """A line sung in one place. Pairs far from the rest are dropped, not stretched across."""
    if len(anchors) < 2:
        return anchors
    clusters: list[list[tuple[int, int, float]]] = [[anchors[0]]]
    for anchor in anchors[1:]:
        last = clusters[-1][-1]
        if flat[anchor[1]]["start"] - flat[last[1]]["end"] > _CLUSTER_GAP:
            clusters.append([anchor])
        else:
            clusters[-1].append(anchor)
    return max(clusters, key=lambda cluster: (sum(item[2] for item in cluster), len(cluster)))


def _words_from_anchors(tokens: list[str], anchors: list[tuple[int, int, float]], flat: list[dict]) -> list[dict]:
    """Paired syllables keep the heard time. Unpaired ones fill in between their neighbours."""
    times: list[tuple[float, float] | None] = [None] * len(tokens)
    for position, heard_index, _score in anchors:
        start, end = flat[heard_index]["start"], flat[heard_index]["end"]
        if position == 0 and end - start > _LONGEST_WORD:
            # Whisper stretches an opening word back over the silence before it.
            start = end - _LONGEST_WORD
        times[position] = (start, end)

    first_position, first_heard, _ = anchors[0]
    last_position, last_heard, _ = anchors[-1]
    if first_position > 0:
        count = first_position
        floor = flat[first_heard - 1]["end"] if first_heard > 0 else 0.0
        end = flat[first_heard]["start"]
        start = max(floor, end - 0.3 * count)
        span = max(end - start, 0.08 * count)
        for offset, item in enumerate(_spread_tokens(tokens[:count], end - span, end)):
            times[offset] = (item["start"], item["end"])
    if last_position < len(tokens) - 1:
        count = len(tokens) - 1 - last_position
        start = flat[last_heard]["end"]
        ceiling = flat[last_heard + 1]["start"] if last_heard + 1 < len(flat) else start + 0.3 * count
        end = min(ceiling, start + 0.3 * count)
        span = max(end - start, 0.08 * count)
        for offset, item in enumerate(_spread_tokens(tokens[last_position + 1 :], start, start + span)):
            times[last_position + 1 + offset] = (item["start"], item["end"])

    index = first_position
    while index < last_position:
        if times[index + 1] is not None:
            index += 1
            continue
        gap_end = index + 1
        while times[gap_end] is None:
            gap_end += 1
        start = times[index][1]
        end = times[gap_end][0]
        count = gap_end - index - 1
        span = max(end - start, 0.08 * count)
        for offset, item in enumerate(_spread_tokens(tokens[index + 1 : gap_end], start, start + span)):
            times[index + 1 + offset] = (item["start"], item["end"])
        index = gap_end

    return [_word_dict(token, *time) for token, time in zip(tokens, times) if time is not None]


def _fit_unheard_spans(durations: list[float], previous_end: float, next_start: float | None) -> list[tuple[float, float]]:
    """Estimated spans for unmatched lines. A following match is a hard end."""
    between = 0.15
    count = len(durations)
    if next_start is None:
        cursor = previous_end + 0.4
        spans: list[tuple[float, float]] = []
        for duration in durations:
            spans.append((cursor, cursor + duration))
            cursor += duration + between
        return spans

    lead = 0.15
    tail = 0.2
    window_start = previous_end + lead
    window_end = next_start - tail
    if window_end - window_start < 0.05 * count:
        window_start = previous_end
        window_end = next_start
    available = window_end - window_start
    if available <= 0:
        available = 0.05 * count
        window_end = next_start
        window_start = window_end - available
    gaps = between * max(0, count - 1)
    total = sum(durations) + gaps
    fitted = list(durations)
    if total > available and total > 0:
        scale = available / total
        fitted = [item * scale for item in durations]
        between *= scale
        total = available
    cursor = max(window_start, window_end - total)
    spans = []
    for duration in fitted:
        end = min(cursor + duration, next_start)
        if end <= cursor:
            end = next_start
            cursor = end - max(duration, 1e-3)
        spans.append((cursor, end))
        cursor = end + between
    return spans


def _place_unheard(lines: list[str], placed: list[dict | None]) -> list[dict]:
    """Keep lyric lines Whisper did not match, just before the next line that did match."""
    index = 0
    while index < len(lines):
        if placed[index] is not None:
            index += 1
            continue
        run_end = index
        while run_end < len(lines) and placed[run_end] is None:
            run_end += 1
        previous_end = placed[index - 1]["end"] if index and placed[index - 1] is not None else 0.0
        next_start = placed[run_end]["start"] if run_end < len(lines) and placed[run_end] is not None else None
        durations = [max(0.35 * max(1, len(lines[item].split())), 0.8) for item in range(index, run_end)]
        spans = _fit_unheard_spans(durations, previous_end, next_start)
        for offset, (start, end) in enumerate(spans):
            tokens = lines[index + offset].split()
            placed[index + offset] = _line_from_words(
                lines[index + offset],
                _spread_tokens(tokens, start, end),
                uncertain=True,
            )
        index = run_end
    return [line for line in placed if line is not None]


def _supplement_unmatched(segments: list[dict], used: set[int]) -> list[dict]:
    """Heard phrases that the typed lyrics never claimed: backing vocals, tags, endings.

    Kept even when Whisper wrote them without tone marks; the user fixes the text in the editor.
    """
    extras: list[dict] = []
    for segment in segments:
        words = segment["words"]
        unused = [word for word in words if word["id"] not in used and not _held_long(word)]
        if not unused:
            continue
        duration = unused[-1]["end"] - unused[0]["start"]
        if len(unused) < 2 and duration < 1.2:
            continue
        if len(unused) / len(words) < 0.6:
            continue
        text = " ".join(word["text"] for word in unused)
        extras.append(_line_from_words(text, [_word_dict(word["text"], word["start"], word["end"]) for word in unused], uncertain=True, supplemented=True))
    return extras


def _echoes(extra: dict, line: dict) -> bool:
    """Most of the heard syllables pair with the typed line's: the same phrase, misheard."""
    heard = [_fold_token(word["text"]) for word in extra["words"]]
    typed = [_fold_token(word["text"]) for word in line["words"]]
    paired = sum(1 for index, score in _align_tokens(heard, typed) if index is not None and score >= 0.5)
    # A short ad-lib like "anh ơi" shares a syllable with almost any line, so it must repeat in full.
    needed = len(heard) if len(heard) <= 2 else math.ceil(len(heard) * 0.5)
    return len(heard) > 0 and paired >= needed


def _drop_covered_supplements(extras: list[dict], lyric_lines: list[dict]) -> list[dict]:
    """Drop a heard line that sits on a typed line and repeats it. Different words there are a backing part."""
    kept: list[dict] = []
    for extra in extras:
        duration = extra["end"] - extra["start"]
        if duration <= 0:
            continue
        covered = False
        for line in lyric_lines:
            overlap = min(extra["end"], line["end"]) - max(extra["start"], line["start"])
            if overlap > 0 and overlap / duration >= 0.5 and _echoes(extra, line):
                covered = True
                break
        if not covered:
            kept.append(extra)
    return kept


def reconcile_lyrics_with_transcript(lines: list[str], segments: list[dict]) -> list[dict]:
    """Time the typed lyrics from what Whisper heard, and keep heard lines the lyrics omitted.

    The whole song is aligned at once, syllable by syllable, so a misheard line still takes
    the time it was sung. A long silence before the first real match is left empty instead
    of pulling the verse back to the start of the file.
    """
    flat: list[dict] = []
    heard_segments: list[dict] = []
    for segment in segments:
        words = []
        for word in segment.get("words") or []:
            text = " ".join(str(word.get("text", "")).split())
            if not text or not _plausible_heard(text):
                continue
            heard = _word_dict(text, float(word["start"]), float(word["end"]))
            heard["id"] = len(flat)
            flat.append(heard)
            words.append(heard)
        if words:
            heard_segments.append({"words": words})
    if not flat:
        raise AlignError("Whisper không nghe thấy lời nào trong file vocal.")

    typed_tokens: list[str] = []
    owners: list[tuple[int, int]] = []
    for line_index, line in enumerate(lines):
        for position, token in enumerate(line.split()):
            typed_tokens.append(_fold_token(token))
            owners.append((line_index, position))
    pairs = _align_tokens(typed_tokens, [_fold_token(word["text"]) for word in flat])

    anchors_by_line: list[list[tuple[int, int, float]]] = [[] for _ in lines]
    for (line_index, position), (heard_index, score) in zip(owners, pairs):
        if heard_index is None:
            continue
        if _held_long(flat[heard_index]) and score < _SURE:
            # One word held for many seconds is a hallucination unless it is clearly the typed word.
            continue
        anchors_by_line[line_index].append((position, heard_index, score))

    if not any(score >= _SURE for _heard, score in pairs if _heard is not None):
        raise AlignError(
            "Whisper có nghe thấy tiếng hát, nhưng không khớp câu nào với lời đã nhập. Hãy kiểm tra lời và file vocal."
        )

    placed: list[dict | None] = [None] * len(lines)
    used: set[int] = set()
    for line_index, line in enumerate(lines):
        tokens = line.split()
        anchors = _main_cluster(anchors_by_line[line_index], flat)
        if not tokens or not anchors or not _trusted(anchors, len(tokens)):
            continue
        words = _words_from_anchors(tokens, anchors, flat)
        confidence = sum(score for _position, _heard, score in anchors) / len(tokens)
        placed[line_index] = _line_from_words(line, words, uncertain=confidence < 0.75)
        used.update(heard_index for _position, heard_index, _score in anchors)

    if not any(item is not None for item in placed):
        raise AlignError(
            "Whisper có nghe thấy tiếng hát, nhưng không khớp câu nào với lời đã nhập. Hãy kiểm tra lời và file vocal."
        )

    lyric_lines = _place_unheard(lines, placed)
    for index in range(1, len(lyric_lines)):
        lyric_lines[index] = _after_previous(lyric_lines[index], lyric_lines[index - 1]["end"])
    extras = _drop_covered_supplements(_supplement_unmatched(heard_segments, used), lyric_lines)
    combined = lyric_lines + extras
    combined.sort(key=lambda item: (item["start"], 1 if item.get("supplemented") else 0))
    return combined


def _allow_mps_alignment() -> None:
    """Whisper's DTW casts the matrix to float64. MPS cannot do that in place."""
    import whisper.timing as timing

    if getattr(timing.dtw, "_karaoke_mps_safe", False):
        return

    original = timing.dtw

    def dtw(x):
        device_type = getattr(getattr(x, "device", None), "type", None)
        if device_type == "mps":
            x = x.detach().float().cpu()
        return original(x)

    dtw._karaoke_mps_safe = True
    timing.dtw = dtw


def _log_model_cache(model_name: str, log) -> None:
    import os

    import whisper

    url = whisper._MODELS.get(model_name)
    if not url:
        return
    cached = os.path.join(os.path.expanduser("~"), ".cache", "whisper", os.path.basename(url))
    if os.path.isfile(cached):
        log(f"Đã có model {model_name} trên máy.")
        return
    log(f"Chưa có model {model_name}. Đang tải về trước khi ghép chữ.")


def lines_from_transcript(segments: list[dict]) -> list[dict]:
    """Keep Whisper's own words and timestamps. Typed lyrics are not applied here."""
    lines: list[dict] = []
    for segment in segments:
        words = [
            _word_dict(word["text"], word["start"], word["end"])
            for word in segment.get("words") or []
            if str(word.get("text", "")).strip()
        ]
        if not words:
            continue
        text = " ".join(word["text"] for word in words)
        lines.append(_line_from_words(text, words))
    if not lines:
        raise AlignError("Whisper không nghe thấy lời nào trong file vocal.")
    return lines


def transcribe_whisper(
    vocal_path: Path,
    language: str,
    model_name: str,
    device: str,
    log,
    no_speech_threshold: float | None = None,
    whisper_retry: bool = True,
    clip_timestamps: list[float] | None = None,
    engine: str = "auto",
    vad: bool = False,
) -> list[dict]:
    """Run Whisper once and return heard segments with word timestamps."""
    temperature = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0) if whisper_retry else 0.0
    if whisper_retry:
        log("Nếu một câu bị lặp, Whisper sẽ thử lại với nhiệt độ cao hơn.")
    else:
        log("Khóa nhiệt độ 0: không thử lại khi câu bị lặp.")
    if no_speech_threshold is None:
        log("Không lọc đoạn Whisper cho là không có lời.")
    else:
        log(f"Lọc đoạn không lời với ngưỡng {no_speech_threshold:.2f}.")
    transcribe_options = {
        "language": language or None,
        "verbose": None,
        "word_timestamps": True,
        "temperature": temperature,
        "condition_on_previous_text": False,
        "no_speech_threshold": no_speech_threshold,
        "regroup": True,
    }
    if clip_timestamps:
        transcribe_options["clip_timestamps"] = clip_timestamps
    if vad:
        transcribe_options["vad"] = True

    with _WHISPER_LOCK:
        try:
            model, backend = load_whisper_model(model_name, device, engine, log)
        except Exception as error:
            if device != "cpu":
                log(f"Không tải được model trên {device} ({error}). Chuyển sang CPU.")
                try:
                    model, backend = load_whisper_model(
                        model_name, "cpu", engine, log
                    )
                except Exception as cpu_error:
                    raise WhisperFailed(
                        f"Không tải được model căn lời: {cpu_error}"
                    ) from cpu_error
            else:
                raise WhisperFailed(
                    f"Không tải được model căn lời: {error}"
                ) from error
        if backend == "stable":
            _log_model_cache(model_name, log)
            _allow_mps_alignment()
        else:
            log(f"Dùng MLX Whisper cho model {model_name}.")
        log("Đang nghe vocal bằng Whisper để lấy mốc thời gian.")

        def run(current_model):
            return current_model.transcribe(str(vocal_path), **transcribe_options)

        def load_stable_with_cpu(*, force_cpu: bool = False):
            target = "cpu" if force_cpu else device
            try:
                return load_whisper_model(model_name, target, "stable", log)[0]
            except Exception as error:
                if target == "cpu":
                    raise WhisperFailed(f"Không tải được model căn lời: {error}") from error
                log(f"Không tải được model stable trên {target} ({error}). Chuyển CPU.")
                try:
                    return load_whisper_model(model_name, "cpu", "stable", log)[0]
                except Exception as cpu_error:
                    raise WhisperFailed(
                        f"Không tải được model căn lời: {cpu_error}"
                    ) from cpu_error

        try:
            result = run(model)
        except Exception as error:
            if backend == "mlx":
                log(f"MLX Whisper lỗi ({error}); fallback stable_whisper.")
                model = load_stable_with_cpu()
                backend = "stable"
                _allow_mps_alignment()
                try:
                    result = run(model)
                except Exception as stable_error:
                    raise WhisperFailed(f"Nghe vocal thất bại: {stable_error}") from stable_error
            elif device == "cpu":
                raise WhisperFailed(f"Nghe vocal thất bại: {error}") from error
            else:
                log(f"GPU Apple không nghe được ({error}). Đang nghe lại trên CPU.")
                model = load_stable_with_cpu(force_cpu=True)
                try:
                    result = run(model)
                except Exception as cpu_error:
                    raise WhisperFailed(f"Nghe vocal thất bại: {cpu_error}") from cpu_error

    if result is None:
        raise WhisperFailed("Whisper không trả về lời nghe được.")

    heard_segments = []
    for segment in result.segments or []:
        words = _words_from_segment(segment)
        if words:
            heard_segments.append({"words": words})
    return heard_segments


def align_lyrics(
    vocal_path: Path,
    lyrics: str,
    language: str,
    model_name: str,
    device: str,
    log,
    no_speech_threshold: float | None = None,
    whisper_retry: bool = True,
    engine: str = "auto",
    whisper_vad: str = "off",
) -> list[dict]:
    typed = extract_sung_lines(lyrics)
    if typed:
        log(
            f"Lời đã nhập có {len(typed)} câu. "
            "Chỗ khớp sẽ hiện lời này; đoạn chỉ nghe được sẽ được thêm như câu bổ sung."
        )
    clip = None
    if whisper_vad == "rms":
        try:
            duration = probe_duration(vocal_path)
            levels, hop = _vocal_rms(vocal_path)
            clip = clip_for_whisper(voiced_spans(levels, hop, min_gap=1.5), duration)
        except Exception:
            clip = None
    heard_segments = transcribe_whisper(
        vocal_path,
        language,
        model_name,
        device,
        log,
        no_speech_threshold=no_speech_threshold,
        whisper_retry=whisper_retry,
        engine=engine,
        vad=whisper_vad == "silero",
        clip_timestamps=clip,
    )
    if typed:
        matched = reconcile_lyrics_with_transcript(typed, heard_segments)
        added = sum(1 for line in matched if line.get("supplemented"))
        if added:
            log(f"Đã thêm {added} câu Whisper nghe được nhưng không có trong lời đã nhập.")
    else:
        matched = lines_from_transcript(heard_segments)
        log("Chưa có lời đã nhập, nên giữ nguyên chữ Whisper nghe được.")

    log(
        f"Căn xong. Câu đầu lúc {matched[0]['start']:.1f}s, "
        f"câu cuối lúc {matched[-1]['end']:.1f}s."
    )
    return matched
