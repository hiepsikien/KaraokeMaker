"""Suite (medley) compiler.

A suite is a director layer over normal chapter projects.  It concatenates the
chapter audio, shifts the already-aligned lyrics, builds a per-chapter
background timeline and hands everything to the existing renderer once.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import subprocess
import uuid
from pathlib import Path
from typing import Any

from karaoke.access import ensure_allowed, grant, grant_suite_paths
from karaoke.chapter_cards import (
    card_identity,
    collapse_at,
    ensure_chapter_cards,
    normalize_card_style,
    subtitle_text,
)
from karaoke.errors import JobError
from karaoke.media import AUDIO_SUFFIXES, IMAGE_SUFFIXES, MediaError, probe_duration, safe_title
from karaoke.pipeline import (
    normalize_edited_lines,
    normalize_export_format,
    unique_export_names,
    unique_single_export_name,
)
from karaoke.presentation import normalize_overlay_effects, normalize_presentation, normalize_typography, normalize_waveform
from karaoke.profiles import get_profile
from karaoke.project import load_project, project_from_fields, save_project

SUITE_KIND = "suite"
CHAPTER_KIND = "chapter"
SUITE_SCHEMA_VERSION = 2
SUITE_MEDIA_DIR = Path(".karaoke-media") / "suite"
SUITE_CARD_DIR = Path(".karaoke-media") / "chapter-cards"


def load_suite(path_text: str) -> tuple[dict, Path]:
    path = Path(str(path_text or "").strip()).expanduser()
    if not path.is_file():
        raise JobError(f"Không thấy file tổ khúc: {path}")
    try:
        path = ensure_allowed(path)
    except Exception as error:
        raise JobError(str(error)) from error
    project, source = load_project(path)
    if str(project.get("kind") or "") != SUITE_KIND:
        raise JobError("File này không phải tổ khúc.")
    grant_suite_paths(project)
    project["path"] = str(source)
    return project, source


def _chapter_project(entry: dict) -> tuple[dict, Path]:
    text = str(entry.get("project") or "").strip()
    if not text:
        raise JobError(f"Chương «{entry.get('label') or entry.get('title') or entry.get('id')}» chưa có project.")
    path = Path(text).expanduser()
    if not path.is_file():
        raise JobError(f"Không thấy project của chương «{entry.get('label') or path.name}».")
    try:
        path = ensure_allowed(path)
    except Exception as error:
        raise JobError(str(error)) from error
    project, source = load_project(path)
    return project, source


def _chapter_image(entry: dict, project: dict) -> Path:
    candidates = [
        str(entry.get("image") or "").strip(),
        *(str(item).strip() for item in project.get("background_images") or []),
        str(project.get("cover_image") or "").strip(),
    ]
    for text in candidates:
        if not text:
            continue
        path = Path(text).expanduser()
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
            return path.resolve()
    raise JobError(
        f"Chương «{entry.get('label') or entry.get('title') or entry.get('id')}» thiếu ảnh nền."
    )


def _chapter_audio(entry: dict, project: dict, label: str) -> Path:
    """Audio source for a chapter: inline audio, or the project's original."""
    text = str(entry.get("audio") or "").strip()
    if text:
        path = Path(text).expanduser()
        if not path.is_file() or path.suffix.lower() not in AUDIO_SUFFIXES:
            raise JobError(f"Chương «{label}» thiếu file audio hợp lệ.")
        try:
            return ensure_allowed(path)
        except Exception as error:
            raise JobError(str(error)) from error
    original = Path(str(project.get("original_audio") or "")).expanduser()
    if not original.is_file():
        raise JobError(f"Chương «{label}» thiếu audio gốc.")
    return original


def _chapter_length(entry: dict, project: dict, label: str) -> float:
    text = str(entry.get("audio") or "").strip()
    if text:
        audio = _chapter_audio(entry, project, label)
        try:
            return float(probe_duration(audio))
        except MediaError as error:
            raise JobError(str(error)) from error
    original = Path(str(project.get("original_audio") or "")).expanduser()
    instrumental = Path(str(project.get("instrumental_audio") or "")).expanduser()
    if not original.is_file():
        raise JobError(f"Chương «{label}» thiếu audio gốc.")
    if not instrumental.is_file():
        raise JobError(f"Chương «{label}» thiếu file instrumental.")
    try:
        return max(float(probe_duration(original)), float(probe_duration(instrumental)))
    except MediaError as error:
        raise JobError(str(error)) from error


def _gap_after(count: int, index: int, gap: float) -> float:
    return max(0.0, float(gap)) if index < count - 1 else 0.0


def _audio_hash(chapters: list[dict], lengths: list[float], gaps: list[float]) -> str:
    payload: list[dict[str, Any]] = [
        {"schema_version": SUITE_SCHEMA_VERSION, "sample_rate": 48000, "channels": 2}
    ]
    for chapter, length, gap in zip(chapters, lengths, gaps):
        project = chapter["project"]
        row = {"length": round(length, 4), "gap_after": round(gap, 4)}
        for key in ("original_audio", "instrumental_audio"):
            raw = str(project.get(key) or "").strip()
            path = Path(raw).expanduser()
            try:
                stat = path.stat()
                row[key] = [str(path.resolve()), stat.st_size, stat.st_mtime_ns]
            except OSError:
                row[key] = [raw, 0, 0]
        payload.append(row)
    return "sha256:" + hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _concat_track(
    inputs: list[Path],
    lengths: list[float],
    gaps: list[float],
    destination: Path,
    log,
    *,
    seamless: bool = False,
) -> None:
    if not inputs:
        raise JobError("Tổ khúc chưa có chương để ghép audio.")
    command = ["ffmpeg", "-y"]
    for path in inputs:
        command += ["-i", str(path)]
    filters: list[str] = []
    for index, (length, gap) in enumerate(zip(lengths, gaps)):
        fade = min(0.03, max(0.0, length / 4))
        # Keep attacca movements (gap = 0) seamless. Fading both sides of an
        # interior boundary would carve a 60ms dip out of a sustained note.
        if seamless:
            fade_in = fade if index == 0 or gaps[index - 1] > 0 else 0.0
            fade_out = fade if index == len(inputs) - 1 or gap > 0 else 0.0
        else:
            fade_in = fade
            fade_out = fade
        fade_out_start = max(0.0, length - fade_out)
        filter_parts = [
            f"[{index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo",
            f"atrim=0:{length:.6f}",
            "asetpts=PTS-STARTPTS",
        ]
        if fade_in > 0:
            filter_parts.append(f"afade=t=in:st=0:d={fade_in:.6f}")
        if fade_out > 0:
            filter_parts.append(f"afade=t=out:st={fade_out_start:.6f}:d={fade_out:.6f}")
        filter_parts.append(f"apad=whole_dur={length + gap:.6f}[a{index}]")
        filters.append(",".join(filter_parts))
    joined = "".join(f"[a{index}]" for index in range(len(inputs)))
    filters.append(f"{joined}concat=n={len(inputs)}:v=0:a=1[out]")
    temporary = destination.with_name(
        f".{destination.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp.wav"
    )
    command += [
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[out]",
        "-c:a",
        "pcm_s16le",
        "-ar",
        "48000",
        "-ac",
        "2",
        str(temporary),
    ]
    try:
        process = subprocess.run(command, capture_output=True, text=True)
        if process.returncode != 0:
            tail = (process.stderr or "").strip().splitlines()
            raise MediaError(tail[-1] if tail else "Không ghép được audio tổ khúc.")
        expected = sum(lengths) + sum(gaps)
        actual = float(probe_duration(temporary))
        if abs(actual - expected) > max(0.1, expected * 0.005):
            raise MediaError(
                f"Audio ghép không đúng thời lượng ({actual:.2f}s, cần {expected:.2f}s)."
            )
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    log(f"Đã ghép {len(inputs)} chương vào {destination.name}.")


def _concat_audio(
    chapters: list[dict],
    lengths: list[float],
    gaps: list[float],
    output_dir: Path,
    log,
    *,
    instrumental_only: bool = False,
) -> tuple[Path, Path, dict]:
    media_dir = output_dir / SUITE_MEDIA_DIR
    media_dir.mkdir(parents=True, exist_ok=True)
    digest = _audio_hash(chapters, lengths, gaps).removeprefix("sha256:")[:24]
    original = media_dir / f"merged-original-{digest}.wav"
    instrumental = original if instrumental_only else media_dir / f"merged-instrumental-{digest}.wav"
    manifest_path = media_dir / f"manifest-{digest}.json"
    manifest: dict[str, Any] = {
        "schema_version": SUITE_SCHEMA_VERSION,
        "audio_hash": "sha256:" + digest,
        "original": str(original),
        "instrumental": str(instrumental),
        "instrumental_only": bool(instrumental_only),
        "chapters": [],
    }
    expected = sum(lengths) + sum(gaps)
    cached_manifest: dict | None = None
    if original.is_file() and instrumental.is_file() and manifest_path.is_file():
        try:
            cached = json.loads(manifest_path.read_text(encoding="utf-8"))
            if int(cached.get("schema_version") or 0) == SUITE_SCHEMA_VERSION:
                cached_manifest = cached
        except (OSError, json.JSONDecodeError):
            cached_manifest = None
    if cached_manifest is not None:
        try:
            original_ok = abs(float(probe_duration(original)) - expected) <= max(0.1, expected * 0.005)
            instrumental_ok = (
                True
                if instrumental_only
                else abs(float(probe_duration(instrumental)) - expected) <= max(0.1, expected * 0.005)
            )
        except MediaError:
            original_ok = instrumental_ok = False
        if original_ok and instrumental_ok:
            return original, instrumental, cached_manifest
    # A partial/corrupt WAV must never be reused. Drop both before rebuilding.
    original.unlink(missing_ok=True)
    if not instrumental_only:
        instrumental.unlink(missing_ok=True)

    _concat_track(
        [Path(str(chapter["project"]["original_audio"])).expanduser() for chapter in chapters],
        lengths,
        gaps,
        original,
        log,
        seamless=instrumental_only,
    )
    if not instrumental_only:
        _concat_track(
            [Path(str(chapter["project"]["instrumental_audio"])).expanduser() for chapter in chapters],
            lengths,
            gaps,
            instrumental,
            log,
        )
    offset = 0.0
    for index, (chapter, length, gap) in enumerate(zip(chapters, lengths, gaps)):
        manifest["chapters"].append(
            {
                "id": chapter.get("id") or f"ch{index + 1:02d}",
                "label": chapter.get("label") or "",
                "audio_start": round(offset, 4),
                "audio_end": round(offset + length, 4),
                "gap_after": round(gap, 4),
            }
        )
        offset += length + gap
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return original, instrumental, manifest


def _shift_lines(lines: list[dict], offset: float) -> list[dict]:
    shifted: list[dict] = []
    for line in lines:
        item = copy.deepcopy(line)
        item["start"] = float(item.get("start") or 0) + offset
        item["end"] = float(item.get("end") or 0) + offset
        words = []
        for word in item.get("words") or []:
            word_item = copy.deepcopy(word)
            word_item["start"] = float(word_item.get("start") or 0) + offset
            word_item["end"] = float(word_item.get("end") or 0) + offset
            words.append(word_item)
        item["words"] = words
        shifted.append(item)
    return shifted


def validate_suite(suite: dict) -> list[str]:
    errors: list[str] = []
    chapters = suite.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        return ["Tổ khúc chưa có chương nào."]
    instrumental_only = bool(suite.get("instrumental_only"))
    for index, entry in enumerate(chapters):
        if not isinstance(entry, dict):
            errors.append(f"Chương {index + 1} không hợp lệ.")
            continue
        label = str(entry.get("label") or entry.get("title") or f"Chương {index + 1}")
        if instrumental_only:
            if not str(entry.get("audio") or "").strip():
                errors.append(f"Chương «{label}» thiếu file audio.")
                continue
            try:
                _chapter_length(entry, {}, label)
                _chapter_image(entry, {})
            except JobError as error:
                errors.append(str(error))
                continue
            continue
        try:
            project, _path = _chapter_project(entry)
        except JobError as error:
            errors.append(str(error))
            continue
        try:
            length = _chapter_length(entry, project, label)
            _chapter_image(entry, project)
        except JobError as error:
            errors.append(str(error))
            continue
        lines = project.get("lines") or []
        if not lines:
            errors.append(f"Chương «{label}» chưa căn lời.")
            continue
        previous_end = None
        for line in lines:
            try:
                start = float(line.get("start") or 0)
                end = float(line.get("end") or 0)
            except (TypeError, ValueError):
                errors.append(f"Chương «{label}» có timing không hợp lệ.")
                break
            text = " ".join(str(line.get("text") or "").split())[:60]
            if start < -0.01 or end <= start:
                errors.append(f"Chương «{label}» có timing âm/không hợp lệ: {text}")
                break
            if end > length + 0.35:
                errors.append(
                    f"Chương «{label}» có câu vượt quá thời lượng ({end:.2f}s > {length:.2f}s): {text}"
                )
                break
            if previous_end is not None and start < previous_end - 0.35:
                errors.append(f"Chương «{label}» có câu chồng thời gian: {text}")
                break
            previous_end = end
            for word in line.get("words") or []:
                try:
                    word_start = float(word.get("start") or 0)
                    word_end = float(word.get("end") or 0)
                except (TypeError, ValueError):
                    errors.append(f"Chương «{label}» có timing từ không hợp lệ: {text}")
                    break
                if word_start < -0.01 or word_end <= word_start or word_end > length + 0.35:
                    errors.append(f"Chương «{label}» có timing từ không hợp lệ: {text}")
                    break
            else:
                continue
            break
    return errors


def _merge_effects(chapters: list[dict], suite: dict) -> list[dict]:
    merged: dict[str, dict] = {}
    for chapter in chapters:
        for effect in chapter["project"].get("background_effects") or []:
            if not isinstance(effect, dict):
                continue
            key = str(effect.get("image_path") or "").strip()
            if key:
                merged[key] = dict(effect)
    for effect in suite.get("background_effects") or []:
        if not isinstance(effect, dict):
            continue
        key = str(effect.get("image_path") or "").strip()
        if key:
            merged[key] = dict(effect)
    return list(merged.values())


def compile_suite(
    suite: dict,
    *,
    output_dir: Path | None = None,
    profile_id: str | None = None,
    log,
) -> dict:
    """Build the flat prepared payload consumed by render_videos."""
    errors = validate_suite(suite)
    if errors:
        raise JobError(errors[0] if len(errors) == 1 else "Tổ khúc còn lỗi:\n" + "\n".join(errors))

    raw_chapters = list(suite.get("chapters") or [])
    instrumental_only = bool(suite.get("instrumental_only"))
    chapters: list[dict] = []
    for index, entry in enumerate(raw_chapters):
        label = " ".join(str(entry.get("label") or "").split()) or f"Chương {index + 1}"
        if instrumental_only:
            audio = _chapter_audio(entry, {}, label)
            image_path = _chapter_image(entry, {})
            title = (
                " ".join(str(entry.get("title") or "").split())
                or Path(audio).stem
            )
            project_path = None
            project = {
                "original_audio": str(audio),
                "instrumental_audio": str(audio),
                "lines": [],
                "background_images": [str(image_path)],
                "cover_image": str(image_path),
                "background_effects": [],
            }
        else:
            project, project_path = _chapter_project(entry)
            image_path = _chapter_image(entry, project)
            title = " ".join(str(entry.get("title") or "").split()) or str(project.get("title") or "")
        chapters.append(
            {
                **entry,
                "id": str(entry.get("id") or f"ch{index + 1:02d}"),
                "label": label,
                "title": title,
                "project": project,
                "project_path": str(project_path or ""),
                "image_path": image_path,
                "length": _chapter_length(entry, project, label),
            }
        )

    output_text = str(output_dir or suite.get("output_dir") or "").strip()
    if not output_text:
        raise JobError("Hãy chọn thư mục xuất cho tổ khúc.")
    output = Path(output_text).expanduser()
    try:
        output = ensure_allowed(output)
    except Exception as error:
        raise JobError(str(error)) from error
    output.mkdir(parents=True, exist_ok=True)
    grant(output)

    profile = get_profile(profile_id or suite.get("output_profile"))
    profile_id = profile.id
    gap = max(0.0, float(suite.get("chapter_gap") or 0))
    gaps = [_gap_after(len(chapters), index, gap) for index in range(len(chapters))]
    lengths = [float(chapter["length"]) for chapter in chapters]
    original, instrumental, _manifest = _concat_audio(
        chapters, lengths, gaps, output, log, instrumental_only=instrumental_only
    )

    cover_text = str(suite.get("cover_image") or "").strip()
    cover = Path(cover_text).expanduser() if cover_text else None
    if cover is None or not cover.is_file():
        cover = chapters[0]["image_path"]
    if cover is None or not cover.is_file():
        raise JobError("Tổ khúc thiếu ảnh cover.")

    style = normalize_card_style(suite.get("chapter_card"))
    song_frames = max(1, int(math.ceil((sum(lengths) + sum(gaps)) * profile.fps)))
    audio_start = 0.0
    timeline: list[dict] = []
    chapter_ranges: list[dict] = []
    chapter_cards: list[dict] = []
    lines: list[dict] = []
    background_images: list[Path] = []

    for index, (chapter, length, gap_after) in enumerate(zip(chapters, lengths, gaps)):
        visual_start = audio_start - (gaps[index - 1] if index else 0.0)
        visual_end = audio_start + length
        start_frame = int(round(visual_start * profile.fps))
        end_frame = song_frames if index == len(chapters) - 1 else int(round(visual_end * profile.fps))
        frames = max(1, end_frame - start_frame)
        timeline.append(
            {
                "chapter_id": chapter["id"],
                "image": str(chapter["image_path"]),
                "start": round(visual_start, 6),
                "end": round(visual_end, 6),
                "frames": frames,
            }
        )
        background_images.append(Path(chapter["image_path"]))
        project_lines = sorted(
            list(chapter["project"].get("lines") or []),
            key=lambda item: float(item.get("start") or 0),
        )
        shifted = _shift_lines(project_lines, audio_start)
        first_lyric = None
        if shifted:
            first_lyric = min(float(line.get("start") or 0) for line in shifted)
            shifted[0]["chapter_start"] = True
        for line in shifted:
            line["chapter_id"] = chapter["id"]
        lines.extend(shifted)
        collapse = collapse_at(
            style,
            chapter_start=visual_start,
            chapter_end=visual_end,
            first_lyric=first_lyric,
        )
        subtitle = subtitle_text(chapter, style)
        chapter_ranges.append(
            {
                "id": chapter["id"],
                "label": chapter["label"],
                "title": chapter["title"],
                "start": round(visual_start, 6),
                "end": round(visual_end, 6),
                "subtitle_start": round(collapse, 6),
                "subtitle_end": round(visual_end, 6),
                "subtitle": subtitle,
                "rest_position": style["rest_position"],
            }
        )
        card = {
            "chapter_id": chapter["id"],
            "label": chapter["label"],
            "title": chapter["title"],
            "song_start": round(visual_start, 6),
            "song_end": round(collapse, 6),
            "picture_start": round(float(suite.get("cover_duration") or 0) + visual_start, 6),
            "picture_end": round(float(suite.get("cover_duration") or 0) + collapse, 6),
            "card_hash": card_identity(
                chapter,
                style,
                profile,
                start=visual_start,
                duration=max(0.01, collapse - visual_start),
            ),
        }
        chapter_cards.append(card)
        audio_start += length + gap_after

    if lines:
        lines = normalize_edited_lines(lines)
    presentation = normalize_presentation(suite.get("presentation"))
    typography = normalize_typography(suite.get("typography"))
    waveform = normalize_waveform(suite.get("waveform"))
    overlay_effects = normalize_overlay_effects(suite.get("overlay_effects"))
    prepared = {
        "kind": SUITE_KIND,
        "instrumental_only": instrumental_only,
        "title": str(suite.get("title") or ""),
        "artist": str(suite.get("artist") or ""),
        "cover_line": str(suite.get("cover_line") or ""),
        "lyrics": "",
        "original_audio": str(original),
        "instrumental_audio": str(instrumental),
        "background_images": [str(path) for path in background_images],
        "background_effects": _merge_effects(chapters, suite),
        "overlay_effects": overlay_effects,
        "waveform": waveform,
        "presentation": presentation,
        "typography": typography,
        "output_profile": profile_id,
        "cover_image": str(cover),
        "output_dir": str(output),
        "cover_duration": float(suite.get("cover_duration") or 0),
        "image_duration": float(suite.get("image_duration") or 8),
        "background_timeline": timeline,
        "chapters": chapter_ranges,
        "chapter_cards": chapter_cards,
        "chapter_card_style": style,
        "lines": lines,
    }
    return prepared


def _save_suite_outputs(suite_path: str | Path, outputs: dict, background: dict | None) -> Path:
    # Reload the project after the (long) render. The user may have edited
    # chapter metadata while the job was running; only export state is ours.
    current, path = load_suite(str(suite_path))
    current["status"] = "exported"
    current["outputs"] = outputs
    if background is not None:
        current["background_render"] = background
    project = project_from_fields(current, lines=None, status="exported")
    project["path"] = str(path)
    return save_project(path, project)


def render_suite_job(
    suite_path: str,
    log,
    *,
    output_dir: str = "",
    export_format: str = "mp4",
    rebuild_background: bool = False,
    progress=None,
) -> dict:
    from karaoke.background import render_videos

    suite, path = load_suite(suite_path)
    suite["path"] = str(path)
    export_format = normalize_export_format(export_format)
    prepared = compile_suite(
        suite,
        output_dir=Path(output_dir).expanduser() if output_dir else None,
        log=log,
    )
    profile = get_profile(prepared["output_profile"])
    cards = ensure_chapter_cards(
        prepared["chapter_cards"],
        prepared["chapter_card_style"],
        profile,
        Path(prepared["output_dir"]) / SUITE_CARD_DIR,
        log,
    )
    prepared["chapter_cards"] = cards
    output = Path(prepared["output_dir"]).expanduser()
    instrumental_only = bool(prepared.get("instrumental_only"))
    if instrumental_only:
        single_name = unique_single_export_name(
            output, safe_title(prepared["title"]), export_format, prepared["output_profile"]
        )
        log(f"Xuất tổ khúc không lời vào {output} — {single_name}")
        result = render_videos(
            lines=prepared["lines"],
            title=prepared["title"],
            artist=prepared["artist"],
            cover_line=prepared["cover_line"],
            cover_photo=Path(prepared["cover_image"]),
            background_images=[Path(path) for path in prepared["background_images"]],
            original_audio=Path(prepared["original_audio"]),
            instrumental_audio=Path(prepared["instrumental_audio"]),
            output_dir=output,
            vocal_name="",
            instrumental_name="",
            cover_duration=float(prepared["cover_duration"]),
            image_duration=float(prepared["image_duration"]),
            background_effects=prepared.get("background_effects") or [],
            overlay_effects=prepared.get("overlay_effects") or [],
            waveform=prepared.get("waveform") or {},
            presentation=prepared.get("presentation") or {},
            typography=prepared.get("typography") or {},
            output_profile=prepared["output_profile"],
            background=None,
            rebuild_background=rebuild_background,
            progress=progress,
            log=log,
            background_timeline=prepared.get("background_timeline"),
            chapters=prepared.get("chapters"),
            chapter_cards=prepared.get("chapter_cards"),
            chapter_card_style=prepared.get("chapter_card_style"),
            single_output=True,
            single_name=single_name,
        )
        outputs = {
            "directory": str(output),
            "single": str(result.single or result.vocal),
            # Keep the publish queue working: a single instrumental video can be
            # uploaded under the existing "không lời" role.
            "instrumental": str(result.single or result.vocal),
            "format": export_format,
            "project": str(path),
            "background": str(result.background.path),
        }
        _save_suite_outputs(path, outputs, result.background.to_project())
        log("Xong video tổ khúc không lời.")
        return outputs

    vocal_name, instrumental_name = unique_export_names(
        output, safe_title(prepared["title"]), export_format, prepared["output_profile"]
    )
    log(f"Xuất tổ khúc vào {output} — {vocal_name}")
    result = render_videos(
        lines=prepared["lines"],
        title=prepared["title"],
        artist=prepared["artist"],
        cover_line=prepared["cover_line"],
        cover_photo=Path(prepared["cover_image"]),
        background_images=[Path(path) for path in prepared["background_images"]],
        original_audio=Path(prepared["original_audio"]),
        instrumental_audio=Path(prepared["instrumental_audio"]),
        output_dir=output,
        vocal_name=vocal_name,
        instrumental_name=instrumental_name,
        cover_duration=float(prepared["cover_duration"]),
        image_duration=float(prepared["image_duration"]),
        background_effects=prepared.get("background_effects") or [],
        overlay_effects=prepared.get("overlay_effects") or [],
        waveform=prepared.get("waveform") or {},
        presentation=prepared.get("presentation") or {},
        typography=prepared.get("typography") or {},
        output_profile=prepared["output_profile"],
        background=None,
        rebuild_background=rebuild_background,
        progress=progress,
        log=log,
        background_timeline=prepared.get("background_timeline"),
        chapters=prepared.get("chapters"),
        chapter_cards=prepared.get("chapter_cards"),
        chapter_card_style=prepared.get("chapter_card_style"),
    )
    outputs = {
        "directory": str(output),
        "vocal": str(result.vocal),
        "instrumental": str(result.instrumental),
        "format": export_format,
        "project": str(path),
        "background": str(result.background.path),
    }
    _save_suite_outputs(path, outputs, result.background.to_project())
    log("Xong hai video tổ khúc.")
    return outputs
