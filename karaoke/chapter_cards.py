"""Chapter title cards and persistent chapter subtitles for suite projects.

The suite is a director layer over normal chapter projects.  It owns the
chapter title animation and the small subtitle that stays on screen after the
title collapses.  This module deliberately has no dependency on
``karaoke.project`` or ``karaoke.suite`` so it can be imported from project
normalisation and rendering without cycles.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from karaoke.media import MediaError, load_font, probe_duration
from karaoke.profiles import RenderProfile

CHAPTER_CARD_VERSION = 3
CARD_CODEC = "qtrle"

DEFAULT_CHAPTER_CARD: dict[str, Any] = {
    "enter_position": "subtitle",
    "rest_position": "bottom_left",
    "collapse_trigger": "lyrics_or_time",
    "collapse_after": 2.5,
    "collapse_duration": 0.65,
    "fade_in": 0.35,
    "title_size": 120,
    "subtitle_size": 34,
    "subtitle_format": "{label} · {title}",
    "title_color": "#fff4dc",
    "subtitle_color": "#e8e0d2",
    "shadow": True,
    "stroke": 0,
}

ENTER_POSITIONS = ("subtitle", "center")
REST_POSITIONS = ("bottom_left", "above_lyrics")
COLLAPSE_TRIGGERS = ("lyrics_or_time", "lyrics", "time")


def _number(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(number):
        return float(default)
    return max(low, min(high, number))


def _int(value: Any, default: int, low: int, high: int) -> int:
    return int(round(_number(value, default, low, high)))


def _bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().casefold()
        if text in {"true", "1", "yes", "on"}:
            return True
        if text in {"false", "0", "no", "off"}:
            return False
    return default


def _color(value: Any, default: str) -> str:
    text = str(value or "").strip()
    return text if text.startswith("#") and len(text) in {4, 5, 7, 9} else default


def _choice(value: Any, options: tuple[str, ...], default: str) -> str:
    text = str(value or "").strip()
    return text if text in options else default


def normalize_card_style(payload: Any) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    merged = {**DEFAULT_CHAPTER_CARD, **data}
    return {
        "enter_position": _choice(merged.get("enter_position"), ENTER_POSITIONS, "subtitle"),
        "rest_position": _choice(merged.get("rest_position"), REST_POSITIONS, "bottom_left"),
        "collapse_trigger": _choice(
            merged.get("collapse_trigger"), COLLAPSE_TRIGGERS, "lyrics_or_time"
        ),
        "collapse_after": _number(merged.get("collapse_after"), 2.5, 0.0, 120.0),
        "collapse_duration": _number(merged.get("collapse_duration"), 0.65, 0.05, 3.0),
        "fade_in": _number(merged.get("fade_in"), 0.35, 0.0, 3.0),
        "title_size": _int(merged.get("title_size"), 120, 36, 240),
        "subtitle_size": _int(merged.get("subtitle_size"), 34, 18, 80),
        "subtitle_format": " ".join(str(merged.get("subtitle_format") or "{label} · {title}").split())[:160]
        or "{label} · {title}",
        "title_color": _color(merged.get("title_color"), "#fff4dc"),
        "subtitle_color": _color(merged.get("subtitle_color"), "#e8e0d2"),
        "shadow": _bool(merged.get("shadow"), True),
        "stroke": _int(merged.get("stroke"), 0, 0, 12),
    }


def subtitle_text(chapter: dict, style: dict | None = None) -> str:
    style = normalize_card_style(style or {})
    label = " ".join(str(chapter.get("label") or "").split())
    title = " ".join(str(chapter.get("title") or "").split())
    try:
        text = style["subtitle_format"].format(label=label, title=title)
    except (KeyError, ValueError, IndexError, AttributeError):
        text = f"{label} · {title}" if label and title else (label or title)
    return " ".join(text.split())


def collapse_at(
    style: dict | None,
    *,
    chapter_start: float,
    chapter_end: float,
    first_lyric: float | None,
) -> float:
    """Return the song time when the big title has finished collapsing."""
    style = normalize_card_style(style or {})
    trigger = style["collapse_trigger"]
    after = float(style["collapse_after"])
    start = max(0.0, float(chapter_start))
    end = max(start, float(chapter_end))
    by_time = start + after
    if trigger == "time":
        target = by_time
    elif trigger == "lyrics":
        target = float(first_lyric) if first_lyric is not None else by_time
    else:
        target = min(float(first_lyric), by_time) if first_lyric is not None else by_time
    minimum = start + float(style["fade_in"]) + 0.2
    target = max(target, minimum)
    return min(target, end)


def band_height(style: dict | None) -> int:
    style = normalize_card_style(style or {})
    if style["rest_position"] != "above_lyrics":
        return 0
    line_height = int(round(float(style["subtitle_size"]) * 1.4)) + 8
    return max(line_height * 2 + 36, 64)


def card_identity(
    chapter: dict,
    style: dict | None,
    profile: RenderProfile,
    *,
    start: float,
    duration: float,
) -> str:
    style = normalize_card_style(style or {})
    payload = {
        "version": CHAPTER_CARD_VERSION,
        "label": " ".join(str(chapter.get("label") or "").split()),
        "title": " ".join(str(chapter.get("title") or "").split()),
        "style": style,
        "profile": {
            "id": profile.id,
            "width": profile.width,
            "height": profile.height,
            "fps": profile.fps,
        },
        "start": round(float(start), 3),
        "duration": round(float(duration), 3),
    }
    return "sha256:" + hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def card_path(cache_dir: Path, identity: str) -> Path:
    digest = identity.removeprefix("sha256:")[:32]
    return Path(cache_dir) / f"card-{digest}.mov"


def _ease(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: float) -> list[str]:
    words = str(text or "").split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    broken: list[str] = []
    for line in lines:
        remaining = line
        while draw.textlength(remaining, font=font) > max_width and len(remaining) > 1:
            split = len(remaining)
            while split > 1 and draw.textlength(remaining[:split], font=font) > max_width:
                split -= 1
            broken.append(remaining[:split] + "-")
            remaining = remaining[split:]
        broken.append(remaining)
    return broken


def _fit_wrapped_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    size: int,
    max_width: float,
    max_lines: int = 2,
):
    size = max(12, int(size))
    while size > 14:
        font = load_font(size)
        lines = _wrap_text(draw, text, font, max_width)
        widest = max((draw.textlength(line, font=font) for line in lines), default=0)
        if len(lines) <= max_lines and widest <= max_width:
            return font, lines
        size = max(14, int(size * 0.9))
    font = load_font(size)
    lines = _wrap_text(draw, text, font, max_width)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip() + "…"
    return font, lines


def text_max_width(profile: RenderProfile) -> float:
    safe = max(0, profile.safe_left) + max(0, profile.safe_right)
    return max(80.0, min(profile.width * 0.86, profile.width - 96) - safe)


def _draw_centered(
    draw: ImageDraw.ImageDraw,
    text: str,
    *,
    center_x: float,
    center_y: float,
    font,
    fill: tuple[int, int, int, int],
    shadow: bool,
    stroke: int,
    alpha: float = 1.0,
    lines: list[str] | None = None,
) -> None:
    lines = [line for line in (lines or [text]) if line]
    if not lines:
        return
    color = (fill[0], fill[1], fill[2], int(max(0, min(255, fill[3] * alpha))))
    if len(lines) == 1:
        line = lines[0]
        box = draw.textbbox((0, 0), line, font=font, stroke_width=stroke)
        width = box[2] - box[0]
        height = box[3] - box[1]
        x = center_x - width / 2
        y = center_y - height / 2 - box[1]
        if shadow:
            draw.text(
                (x + 2, y + 3),
                line,
                font=font,
                fill=(0, 0, 0, int(160 * alpha)),
                stroke_width=stroke,
                stroke_fill=(0, 0, 0, int(160 * alpha)),
            )
        draw.text(
            (x, y),
            line,
            font=font,
            fill=color,
            stroke_width=stroke,
            stroke_fill=(0, 0, 0, int(170 * alpha)) if stroke else None,
        )
        return
    metrics = font.getmetrics()
    line_height = metrics[0] + metrics[1] + 8
    total_height = line_height * len(lines)
    start_y = center_y - total_height / 2
    for index, line in enumerate(lines):
        box = draw.textbbox((0, 0), line, font=font, stroke_width=stroke)
        width = box[2] - box[0]
        x = center_x - width / 2
        y = start_y + index * line_height - box[1]
        if shadow:
            draw.text(
                (x + 2, y + 3),
                line,
                font=font,
                fill=(0, 0, 0, int(160 * alpha)),
                stroke_width=stroke,
                stroke_fill=(0, 0, 0, int(160 * alpha)),
            )
        draw.text(
            (x, y),
            line,
            font=font,
            fill=color,
            stroke_width=stroke,
            stroke_fill=(0, 0, 0, int(170 * alpha)) if stroke else None,
        )


def subtitle_layout(
    text: str,
    style: dict | None,
    profile: RenderProfile,
    *,
    band: int,
) -> dict:
    """Return the one shared layout used by cards and persistent subtitles."""
    style = normalize_card_style(style or {})
    draw = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))
    font, lines = _fit_wrapped_font(draw, text, int(style["subtitle_size"]), text_max_width(profile))
    metrics = font.getmetrics()
    line_height = metrics[0] + metrics[1] + 8
    block_width = max((draw.textlength(line, font=font) for line in lines), default=0.0)
    block_height = line_height * len(lines)
    if style["rest_position"] == "bottom_left":
        align = "left"
        left = max(float(profile.safe_left) + 48.0, 48.0)
        bottom = float(band + profile.strip_rect[3] - 18)
        top = bottom - block_height
        center_x = left + block_width / 2
    else:
        align = "center"
        center_x = profile.width / 2
        bottom = float(band - 28)
        top = bottom - block_height
        left = center_x - block_width / 2
    return {
        "text": text,
        "font": font,
        "lines": lines,
        "line_height": line_height,
        "block_width": block_width,
        "block_height": block_height,
        "align": align,
        "left": left,
        "center_x": center_x,
        "top": top,
        "bottom": bottom,
    }


def draw_text_block(
    draw: ImageDraw.ImageDraw,
    layout: dict,
    *,
    top: float | None = None,
    fill: tuple[int, int, int, int],
    shadow: bool,
    stroke: int,
    alpha: float = 1.0,
) -> None:
    lines = layout.get("lines") or []
    if not lines:
        return
    font = layout["font"]
    line_height = float(layout["line_height"])
    first_top = float(layout["top"] if top is None else top)
    align = layout.get("align") or "center"
    color = (fill[0], fill[1], fill[2], int(max(0, min(255, fill[3] * alpha))))
    for index, line in enumerate(lines):
        box = draw.textbbox((0, 0), line, font=font, stroke_width=stroke)
        width = box[2] - box[0]
        if align == "left":
            x = float(layout["left"])
        else:
            x = float(layout["center_x"]) - width / 2
        y = first_top + index * line_height - box[1]
        if shadow:
            draw.text(
                (x + 2, y + 3),
                line,
                font=font,
                fill=(0, 0, 0, int(160 * alpha)),
                stroke_width=stroke,
                stroke_fill=(0, 0, 0, int(160 * alpha)),
            )
        draw.text(
            (x, y),
            line,
            font=font,
            fill=color,
            stroke_width=stroke,
            stroke_fill=(0, 0, 0, int(170 * alpha)) if stroke else None,
        )


def render_chapter_card(
    card: dict,
    style: dict | None,
    profile: RenderProfile,
    destination: Path,
    log,
) -> Path:
    """Render a short transparent title-card clip.

    The clip contains the title only.  The persistent subtitle is drawn by
    ``render.py`` into the text layer, so this clip ends exactly when the
    subtitle starts.
    """
    style = normalize_card_style(style or {})
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    duration = max(0.0, float(card.get("song_end", 0)) - float(card.get("song_start", 0)))
    if duration <= 0.02:
        raise MediaError("Chapter card có thời lượng không hợp lệ.")
    fps = max(1, int(profile.fps))
    frames = max(1, int(math.ceil(duration * fps)))
    width, height = profile.width, profile.height
    title = " ".join(str(card.get("title") or "").split())
    label = " ".join(str(card.get("label") or "").split())
    title_text = title or label

    strip_top = profile.strip_rect[1]
    strip_height = profile.strip_rect[3]
    enter_size = int(style["title_size"])
    rest_size = int(style["subtitle_size"])
    max_width = text_max_width(profile)
    if style["enter_position"] == "center":
        enter_x = width / 2
        enter_y = height * 0.42
    else:
        enter_x = width / 2
        enter_y = strip_top - enter_size * 0.9
    subtitle = subtitle_text(card, style) or title_text

    fade_in = min(max(0.0, float(style["fade_in"])), duration)
    collapse_duration = min(max(0.05, float(style["collapse_duration"])), duration)
    collapse_start = max(0.0, duration - collapse_duration)
    band = band_height(style)
    subtitle_layout_value = subtitle_layout(subtitle, style, profile, band=band)
    temporary = destination.with_name(
        f".{destination.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp.mov"
    )
    command = [
        "ffmpeg",
        "-y",
        "-f",
        "rawvideo",
        "-pixel_format",
        "rgba",
        "-video_size",
        f"{width}x{height}",
        "-framerate",
        str(fps),
        "-i",
        "pipe:0",
        "-c:v",
        CARD_CODEC,
        "-pix_fmt",
        "argb",
        "-an",
        str(temporary),
    ]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    assert process.stdin is not None
    assert process.stderr is not None
    code = -1
    error = ""
    try:
        for index in range(frames):
            frame_progress = index / max(1, frames - 1)
            t = frame_progress * duration
            alpha = 1.0
            if fade_in > 0 and t < fade_in:
                alpha = t / fade_in
            progress = 0.0 if t <= collapse_start else (t - collapse_start) / collapse_duration
            progress = max(0.0, min(1.0, progress))
            image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            draw = ImageDraw.Draw(image)
            title_enter_font, title_enter_lines = _fit_wrapped_font(draw, title_text, enter_size, max_width)
            title_rest_font, title_rest_lines = _fit_wrapped_font(draw, title_text, rest_size, max_width)
            title_metrics = title_rest_font.getmetrics()
            title_line_height = title_metrics[0] + title_metrics[1] + 8
            title_block_height = title_line_height * len(title_rest_lines)
            title_block_width = max(
                (draw.textlength(line, font=title_rest_font) for line in title_rest_lines),
                default=0.0,
            )
            if style["rest_position"] == "bottom_left":
                title_rest_x = max(float(profile.safe_left) + 48.0, 48.0) + title_block_width / 2
                title_rest_y = strip_top + strip_height - title_block_height / 2 - 18
            else:
                title_rest_x = width / 2
                title_rest_y = strip_top - title_block_height / 2 - 28
            eased = _ease(progress)
            if progress <= 0:
                font = title_enter_font
                title_lines = title_enter_lines
                title_x, title_y = enter_x, enter_y
            else:
                size = int(round(title_enter_font.size + (title_rest_font.size - title_enter_font.size) * eased))
                font = load_font(size)
                title_lines = title_rest_lines
                title_x = enter_x + (title_rest_x - enter_x) * eased
                title_y = enter_y + (title_rest_y - enter_y) * eased
            if progress < 1.0:
                _draw_centered(
                    draw,
                    title_text,
                    center_x=title_x,
                    center_y=title_y,
                    font=font,
                    fill=_hex_rgba(style["title_color"]),
                    shadow=bool(style["shadow"]),
                    stroke=int(style["stroke"]),
                    alpha=alpha,
                    lines=title_lines,
                )
            else:
                draw_text_block(
                    draw,
                    subtitle_layout_value,
                    top=subtitle_layout_value["top"] + strip_top - band,
                    fill=_hex_rgba(style["subtitle_color"]),
                    shadow=bool(style["shadow"]),
                    stroke=int(style["stroke"]),
                    alpha=alpha,
                )
            process.stdin.write(image.tobytes())
            if index % 48 == 0:
                log(f"Vẽ title chương {card.get('chapter_id') or ''} {index + 1}/{frames}.")
        process.stdin.close()
        error = process.stderr.read().decode("utf-8", "replace").strip()
        code = process.wait()
    except BrokenPipeError:
        pass
    except Exception as exc:
        error = str(exc)
    finally:
        try:
            process.stdin.close()
        except Exception:
            pass
        if process.poll() is None:
            process.kill()
        try:
            code = process.wait(timeout=5)
        except Exception:
            code = -1
        try:
            stderr_text = process.stderr.read().decode("utf-8", "replace").strip()
            if stderr_text:
                error = stderr_text if not error else error
        except Exception:
            pass
        process.stderr.close()
    try:
        if code != 0 or not temporary.is_file():
            raise MediaError(error or "Không tạo được title card chương.")
        actual = float(probe_duration(temporary))
        if abs(actual - duration) > max(0.2, duration * 0.1):
            raise MediaError(
                f"Title card không đúng thời lượng ({actual:.2f}s, cần {duration:.2f}s)."
            )
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def _hex_rgba(value: str, alpha: int = 255) -> tuple[int, int, int, int]:
    text = str(value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) == 4:
        text = text[:3] + text[3] * 2
    if len(text) not in {6, 8}:
        text = "fff4dc"
    try:
        red = int(text[0:2], 16)
        green = int(text[2:4], 16)
        blue = int(text[4:6], 16)
        resolved_alpha = int(text[6:8], 16) if len(text) == 8 else alpha
    except ValueError:
        red, green, blue, resolved_alpha = 255, 244, 220, alpha
    return red, green, blue, resolved_alpha


@lru_cache(maxsize=128)
def _cached_subtitle_layout(text: str, style_key: tuple, profile: RenderProfile, band: int) -> dict:
    return subtitle_layout(text, dict(style_key), profile, band=band)


def _subtitle_layout_cached(text: str, style: dict, profile: RenderProfile, band: int) -> dict:
    key = tuple(sorted((key, str(value)) for key, value in style.items()))
    return _cached_subtitle_layout(text, key, profile, band)


def draw_subtitle(
    canvas: Image.Image,
    chapter: dict,
    style: dict | None,
    profile: RenderProfile,
    *,
    band: int,
) -> None:
    """Draw the persistent chapter subtitle onto an existing text canvas."""
    style = normalize_card_style(style or {})
    text = str(chapter.get("subtitle") or "").strip() or subtitle_text(chapter, style)
    if not text:
        return
    draw = ImageDraw.Draw(canvas)
    layout = _subtitle_layout_cached(text, style, profile, band)
    draw_text_block(
        draw,
        layout,
        fill=_hex_rgba(style["subtitle_color"]),
        shadow=bool(style["shadow"]),
        stroke=int(style["stroke"]),
    )


def ensure_chapter_cards(
    cards: list[dict],
    style: dict | None,
    profile: RenderProfile,
    cache_dir: Path,
    log,
) -> list[dict]:
    resolved: list[dict] = []
    cache_dir = Path(cache_dir)
    make = shutil.which("ffmpeg") is not None
    for card in cards:
        item = dict(card)
        identity = str(item.get("card_hash") or "")
        if not identity:
            identity = card_identity(
                item,
                style,
                profile,
                start=float(item.get("song_start") or 0),
                duration=float(item.get("song_end") or 0) - float(item.get("song_start") or 0),
            )
            item["card_hash"] = identity
        path = card_path(cache_dir, identity)
        expected = max(0.0, float(item.get("song_end") or 0) - float(item.get("song_start") or 0))
        if path.is_file() and path.stat().st_size > 0:
            try:
                actual = float(probe_duration(path))
                valid = abs(actual - expected) <= max(0.2, expected * 0.1)
            except MediaError:
                valid = False
            if valid:
                item["path"] = str(path)
                resolved.append(item)
                continue
            path.unlink(missing_ok=True)
        if not make:
            raise MediaError("Chưa có ffmpeg để dựng title card chương.")
        render_chapter_card(item, style, profile, path, log)
        item["path"] = str(path)
        resolved.append(item)
    return resolved
