from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from karaoke.access import AccessError, ensure_allowed, grant, grant_project_paths, grant_suite_paths
from karaoke.align import AlignError, WhisperFailed, align_lyrics
from karaoke.approach_b import align_with_gemini_lines
from karaoke.errors import JobError
from karaoke.gemini_models import AUDIO_MODELS as GEMINI_AUDIO_MODELS, DEFAULT_GEMINI_MODEL
from karaoke.lyrics import extract_sung_lines
from karaoke.media import (
    AUDIO_SUFFIXES,
    IMAGE_SUFFIXES,
    LINE_META_KEYS,
    MediaError,
    normalize_translation_text,
    probe_duration,
    safe_title,
    write_timing,
)
from karaoke.background import BackgroundRef, render_videos
from karaoke.presentation import normalize_presentation
from karaoke.profiles import get_profile, normalize_profile_id

EXPORT_FORMATS = frozenset({"mp4", "mov", "mkv"})
WHISPER_MODELS = frozenset({"tiny", "base", "small", "medium", "large-v2", "large"})
ALIGN_STRATEGIES = frozenset({"whisper", "gemini_lines"})


def _existing_file(path_text: str, label: str, suffixes: set[str]) -> Path:
    path = Path(path_text).expanduser()
    if not path.is_file():
        raise JobError(f"Không thấy {label}: {path}")
    if path.suffix.lower() not in suffixes:
        raise JobError(f"{label} không phải định dạng hỗ trợ: {path.name}")
    try:
        return ensure_allowed(path)
    except AccessError as error:
        raise JobError(str(error)) from error


def _dict_list(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _strip_tags(text: str) -> str:
    return " ".join(re.sub(r"\[[^\]]*\]", " ", str(text)).split())


def normalize_edited_lines(lines: list[dict]) -> list[dict]:
    cleaned: list[dict] = []
    for line in lines:
        words: list[dict] = []
        for word in line.get("words") or []:
            text = _strip_tags(word.get("text", ""))
            if not text:
                continue
            try:
                start = float(word.get("start", 0))
                end = float(word.get("end", 0))
            except (TypeError, ValueError) as error:
                raise JobError("Thời gian từng chữ phải là số giây.") from error
            if start < 0:
                start = 0.0
            if end <= start:
                end = start + 0.08
            words.append({"text": text, "start": start, "end": end})
        if not words:
            continue
        words.sort(key=lambda item: item["start"])
        cleaned_line = {
            "text": " ".join(word["text"] for word in words),
            "start": words[0]["start"],
            "end": words[-1]["end"],
            "words": words,
        }
        for key in LINE_META_KEYS:
            if key not in line or line[key] is None:
                continue
            if key == "translation_en":
                value = normalize_translation_text(line[key])
                if value:
                    cleaned_line[key] = value
            else:
                cleaned_line[key] = line[key]
        cleaned.append(cleaned_line)
    if not cleaned:
        raise JobError("Không còn chữ nào để xuất.")
    # Cue timing reads the previous line by position, so lines must be in time order.
    cleaned.sort(key=lambda item: item["start"])
    return cleaned


def audio_consent_receipt(vocal: Path, gemini_model: str) -> dict:
    """Receipt for sending the vocal stem (and lyrics text) to Gemini."""
    digest = hashlib.sha256()
    with Path(vocal).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return {
        "vocal_path": str(vocal),
        "vocal_hash": "sha256:" + digest.hexdigest(),
        "model": gemini_model,
        "prompt_version": "align_lines_v1",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def prepare_job(payload: dict, log) -> dict:
    title = " ".join(str(payload.get("title", "")).split())
    artist = " ".join(str(payload.get("artist", "")).split())
    cover_line = " ".join(str(payload.get("cover_line", "")).split())
    if not title:
        raise JobError("Hãy nhập tên bài hát.")
    if not artist:
        raise JobError("Hãy nhập tác giả.")

    lyrics = str(payload.get("lyrics", ""))
    sung = extract_sung_lines(lyrics)
    if not sung:
        raise JobError("Hãy nhập lời. Các dòng [ghi chú] sẽ được bỏ qua.")

    original = _existing_file(payload.get("original_audio", ""), "audio gốc", AUDIO_SUFFIXES)
    vocal = _existing_file(payload.get("vocal_audio", ""), "file vocal", AUDIO_SUFFIXES)
    instrumental = _existing_file(payload.get("instrumental_audio", ""), "file instrumental", AUDIO_SUFFIXES)

    backgrounds = [_existing_file(item, "ảnh nền", IMAGE_SUFFIXES) for item in payload.get("background_images") or []]
    cover_text = str(payload.get("cover_image") or "").strip()
    cover = _existing_file(cover_text, "ảnh bìa", IMAGE_SUFFIXES) if cover_text else None
    if cover is None and not backgrounds:
        raise JobError("Hãy chọn ít nhất một ảnh bìa hoặc ảnh nền.")
    if cover is None:
        cover = backgrounds[0]
    if not backgrounds:
        backgrounds = [cover]

    output_dir = Path(str(payload.get("output_dir", "")).strip()).expanduser()
    if not str(output_dir):
        raise JobError("Hãy chọn thư mục xuất.")
    try:
        output_dir = ensure_allowed(output_dir)
    except AccessError as error:
        raise JobError(str(error)) from error
    output_dir.mkdir(parents=True, exist_ok=True)
    grant(output_dir)

    try:
        cover_duration = float(payload.get("cover_duration", 5))
        image_duration = float(payload.get("image_duration", 8))
    except (TypeError, ValueError) as error:
        raise JobError("Thời lượng phải là số giây.") from error
    if cover_duration < 0 or image_duration <= 0:
        raise JobError("Thời lượng ảnh phải lớn hơn 0. Thời lượng bìa có thể bằng 0.")

    language = str(payload.get("language") or "vi").strip() or "vi"
    output_profile = normalize_profile_id(payload.get("output_profile"))
    align = align_options(payload)
    consent_receipt = None
    if align["align_strategy"] == "gemini_lines" and align["google_audio_consent"]:
        existing_receipt = payload.get("audio_consent_receipt")
        consent_receipt = (
            dict(existing_receipt) if isinstance(existing_receipt, dict) else None
        )
        if not (
            consent_receipt
            and str(consent_receipt.get("vocal_path") or "") == str(vocal)
            and str(consent_receipt.get("model") or "") == align["gemini_model"]
        ):
            try:
                consent_receipt = audio_consent_receipt(vocal, align["gemini_model"])
            except OSError as error:
                raise JobError(f"Không đọc được file vocal để ghi consent: {error}") from error

    try:
        original_length = probe_duration(original)
        vocal_length = probe_duration(vocal)
        instrumental_length = probe_duration(instrumental)
    except MediaError as error:
        raise JobError(str(error)) from error
    log(
        "Thời lượng: "
        f"gốc {original_length:.1f}s, vocal {vocal_length:.1f}s, instrumental {instrumental_length:.1f}s."
    )
    if abs(vocal_length - instrumental_length) > 1.5:
        log("Vocal và instrumental lệch nhau hơn 1,5 giây. Vẫn tiếp tục với file bạn đã chọn.")

    presentation = normalize_presentation(payload.get("presentation"))
    outro_image = str(presentation.get("outro", {}).get("image") or "").strip()
    if outro_image:
        try:
            outro_path = ensure_allowed(Path(outro_image))
        except AccessError as error:
            raise JobError(str(error)) from error
        if not outro_path.is_file() or outro_path.suffix.lower() not in IMAGE_SUFFIXES:
            raise JobError(f"Không thấy ảnh trang kết: {outro_image}")
        grant(outro_path)
        presentation["outro"]["image"] = str(outro_path)

    return {
        "title": title,
        "artist": artist,
        "cover_line": cover_line,
        "lyrics": lyrics,
        "original_audio": str(original),
        "vocal_audio": str(vocal),
        "instrumental_audio": str(instrumental),
        "background_images": [str(path) for path in backgrounds],
        "background_effects": _dict_list(payload.get("background_effects")),
        "overlay_effects": list(payload.get("overlay_effects") or []),
        "waveform": dict(payload.get("waveform") or {}),
        "presentation": presentation,
        "typography": dict(payload.get("typography") or {}),
        "output_profile": output_profile,
        "cover_image": str(cover),
        "output_dir": str(output_dir),
        "cover_duration": cover_duration,
        "image_duration": image_duration,
        "language": language,
        "model_name": align["model_name"],
        "device": align["device"],
        "no_speech_threshold": align["no_speech_threshold"],
        "whisper_retry": align["whisper_retry"],
        "align_strategy": align["align_strategy"],
        "gemini_model": align["gemini_model"],
        "google_audio_consent": align["google_audio_consent"],
        "whisper_engine": align["whisper_engine"],
        "whisper_vad": align["whisper_vad"],
        "gemini_chunk_workers": align["gemini_chunk_workers"],
        "align_parallel": align["align_parallel"],
        "audio_consent_receipt": consent_receipt,
        "vocal_duration": vocal_length,
    }


def load_timing_file(path: Path) -> list[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise JobError(f"Không đọc được file thời gian: {error}") from error
    if not isinstance(payload, list):
        raise JobError("File thời gian phải là danh sách các câu.")
    return normalize_edited_lines(payload)


def save_timing_file(path: Path, lines: list[dict]) -> Path:
    cleaned = normalize_edited_lines(lines)
    try:
        path = ensure_allowed(path)
    except AccessError as error:
        raise JobError(str(error)) from error
    path.parent.mkdir(parents=True, exist_ok=True)
    grant(path.parent)
    write_timing(path, cleaned)
    return path


def timing_path_for(prepared: dict) -> Path:
    stored = str(prepared.get("timing_path") or "").strip()
    if stored:
        return Path(stored)
    project_path = str(prepared.get("project_path") or "").strip()
    if project_path:
        path = Path(project_path)
        # Keep a sibling legacy timing.json next to the project for compatibility.
        stem = path.name
        if stem.endswith(".karaoke.json"):
            stem = stem[: -len(".karaoke.json")]
        elif stem.endswith(".karaoke"):
            stem = stem[: -len(".karaoke")]
        else:
            stem = path.stem
        return path.parent / f"{stem} timing.json"
    return Path(prepared["output_dir"]) / f"{safe_title(prepared['title'])} timing.json"


def _optional_existing(raw: str, label: str, suffixes: set[str]) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    return str(_existing_file(text, label, suffixes))


def open_saved(payload: dict) -> tuple[dict, list[dict]]:
    """Rebuild an editing session from a saved timing file. Whisper is not used."""
    timing = _existing_file(payload.get("timing_path", ""), "file thời gian", {".json"})
    vocal = _existing_file(payload.get("vocal_audio", ""), "file vocal", AUDIO_SUFFIXES)
    lines = load_timing_file(timing)
    title = " ".join(str(payload.get("title", "")).split())
    if not title:
        title = timing.stem[: -len(" timing")] if timing.stem.endswith(" timing") else timing.stem
    artist = " ".join(str(payload.get("artist", "")).split())
    output_dir = Path(str(payload.get("output_dir") or timing.parent).strip()).expanduser()
    try:
        output_dir = ensure_allowed(output_dir)
    except AccessError as error:
        raise JobError(str(error)) from error
    output_dir.mkdir(parents=True, exist_ok=True)
    grant(output_dir)

    try:
        vocal_length = probe_duration(vocal)
    except MediaError as error:
        raise JobError(str(error)) from error
    prepared = {
        "title": title,
        "artist": artist,
        "cover_line": " ".join(str(payload.get("cover_line", "")).split()),
        "lyrics": "\n".join(line["text"] for line in lines),
        "original_audio": _optional_existing(payload.get("original_audio", ""), "audio gốc", AUDIO_SUFFIXES),
        "vocal_audio": str(vocal),
        "instrumental_audio": _optional_existing(
            payload.get("instrumental_audio", ""), "file instrumental", AUDIO_SUFFIXES
        ),
        "background_images": [
            _optional_existing(item, "ảnh nền", IMAGE_SUFFIXES)
            for item in payload.get("background_images") or []
            if str(item).strip()
        ],
        "background_effects": _dict_list(payload.get("background_effects")),
        "overlay_effects": list(payload.get("overlay_effects") or []),
        "waveform": dict(payload.get("waveform") or {}),
        "presentation": dict(payload.get("presentation") or {}),
        "typography": dict(payload.get("typography") or {}),
        "background_render": (
            dict(payload["background_render"])
            if isinstance(payload.get("background_render"), dict)
            else None
        ),
        "output_profile": normalize_profile_id(payload.get("output_profile")),
        "cover_image": _optional_existing(payload.get("cover_image", ""), "ảnh bìa", IMAGE_SUFFIXES),
        "output_dir": str(output_dir),
        "cover_duration": float(payload.get("cover_duration") or 0),
        "image_duration": float(payload.get("image_duration") or 8),
        "language": "vi",
        "model_name": "small",
        "device": "cpu",
        "align_strategy": "gemini_lines",
        "gemini_model": DEFAULT_GEMINI_MODEL,
        "google_audio_consent": False,
        "vocal_duration": vocal_length,
        "timing_path": str(timing),
    }
    return prepared, lines


def open_project_file(path_text: str) -> tuple[dict, list[dict], dict]:
    """Open a .karaoke.json project (or migrate legacy timing.json). Returns prepared, lines, project."""
    from karaoke.project import load_project, prepared_from_project, project_path_for, save_project

    path = Path(str(path_text or "").strip()).expanduser()
    if not path.is_file():
        raise JobError(f"Không thấy file dự án: {path}")
    try:
        path = ensure_allowed(path)
    except AccessError as error:
        raise JobError(str(error)) from error

    project, source_path = load_project(path)
    grant(source_path.parent)
    # Opening a project file is an explicit user choice — trust its stored media paths.
    grant_project_paths(project)
    if str(project.get("kind") or "") == "suite":
        grant_suite_paths(project)

    # Legacy timing.json list → write a real project file beside it on first open.
    from karaoke.project import is_project_path

    if not is_project_path(source_path) and project.get("lines"):
        target = project_path_for(project["output_dir"] or source_path.parent, project["title"] or "karaoke")
        project["path"] = str(target)
        save_project(target, project)
        source_path = target
        project["path"] = str(target)
        grant_project_paths(project)

    prepared = prepared_from_project(project)
    prepared["project_path"] = str(source_path)
    if str(source_path).endswith(" timing.json"):
        prepared["timing_path"] = str(source_path)

    vocal_text = prepared.get("vocal_audio") or ""
    if vocal_text:
        vocal = _existing_file(vocal_text, "file vocal", AUDIO_SUFFIXES)
        prepared["vocal_audio"] = str(vocal)
        try:
            prepared["vocal_duration"] = probe_duration(vocal)
        except MediaError as error:
            raise JobError(str(error)) from error
    else:
        prepared["vocal_duration"] = 0.0

    for key, label, suffixes in (
        ("original_audio", "audio gốc", AUDIO_SUFFIXES),
        ("instrumental_audio", "file instrumental", AUDIO_SUFFIXES),
        ("cover_image", "ảnh bìa", IMAGE_SUFFIXES),
    ):
        if prepared.get(key):
            try:
                prepared[key] = _optional_existing(prepared[key], label, suffixes)
            except JobError:
                prepared[key] = ""

    backgrounds = []
    for item in prepared.get("background_images") or []:
        if not str(item).strip():
            continue
        try:
            backgrounds.append(_optional_existing(item, "ảnh nền", IMAGE_SUFFIXES))
        except JobError:
            continue
    prepared["background_images"] = backgrounds

    output_dir = Path(str(prepared.get("output_dir") or source_path.parent).strip()).expanduser()
    try:
        output_dir = ensure_allowed(output_dir)
    except AccessError as error:
        raise JobError(str(error)) from error
    output_dir.mkdir(parents=True, exist_ok=True)
    grant(output_dir)
    prepared["output_dir"] = str(output_dir)

    lines = list(project.get("lines") or [])
    if lines:
        lines = normalize_edited_lines(lines)
    project["path"] = str(source_path)
    # Keep the project payload aligned with paths the session can actually use.
    for key in ("original_audio", "vocal_audio", "instrumental_audio", "cover_image", "output_dir"):
        project[key] = prepared.get(key) or ""
    project["background_images"] = list(prepared.get("background_images") or [])
    project["background_effects"] = _dict_list(prepared.get("background_effects"))
    project["output_profile"] = prepared.get("output_profile") or "landscape_1080p"
    return prepared, lines, project


def whisper_options(payload: dict, *, strict: bool = True) -> dict:
    model_name = str(payload.get("model_name") or "small").strip() or "small"
    device = str(payload.get("device") or "cpu").strip() or "cpu"
    if device not in {"cpu", "mps"}:
        device = "cpu"
    if model_name not in WHISPER_MODELS:
        if strict:
            raise JobError("Model Whisper không hợp lệ.")
        model_name = "small"
    raw_threshold = payload.get("no_speech_threshold")
    if raw_threshold is None or raw_threshold == "":
        no_speech_threshold = None
    else:
        try:
            no_speech_threshold = float(raw_threshold)
        except (TypeError, ValueError) as error:
            if strict:
                raise JobError("Ngưỡng không-lời phải là số từ 0 đến 1, hoặc để trống.") from error
            no_speech_threshold = None
        if no_speech_threshold is not None and not 0 <= no_speech_threshold <= 1:
            if strict:
                raise JobError("Ngưỡng không-lời phải từ 0 đến 1.")
            no_speech_threshold = None
    retry = payload.get("whisper_retry", True)
    if isinstance(retry, str):
        whisper_retry = retry.strip().lower() not in {"0", "false", "no"}
    else:
        whisper_retry = bool(retry)
    return {
        "model_name": model_name,
        "device": device,
        "no_speech_threshold": no_speech_threshold,
        "whisper_retry": whisper_retry,
    }


def align_options(payload: dict, *, strict: bool = True) -> dict:
    result = whisper_options(payload, strict=strict)
    strategy = str(payload.get("align_strategy") or "gemini_lines").strip().lower() or "gemini_lines"
    if strategy not in ALIGN_STRATEGIES:
        if strict:
            raise JobError("Chiến lược căn lời không hợp lệ.")
        strategy = "gemini_lines"
    gemini_model = str(payload.get("gemini_model") or DEFAULT_GEMINI_MODEL).strip()
    if gemini_model not in GEMINI_AUDIO_MODELS:
        if strict:
            raise JobError("Model Gemini cho audio không hợp lệ.")
        gemini_model = DEFAULT_GEMINI_MODEL
    consent = payload.get("google_audio_consent", False)
    if isinstance(consent, str):
        consent = consent.strip().lower() not in {"0", "false", "no", ""}
    else:
        consent = bool(consent)
    engine = str(payload.get("whisper_engine") or "auto").strip().lower()
    if engine not in {"auto", "mlx", "stable"}:
        engine = "auto"
    vad = str(payload.get("whisper_vad") or "off").strip().lower()
    if vad not in {"off", "rms", "silero"}:
        vad = "off"
    raw_workers = payload.get("gemini_chunk_workers") or 3
    try:
        workers = max(1, min(3, int(raw_workers)))
    except (TypeError, ValueError):
        workers = 3
    parallel = payload.get("align_parallel", True)
    if parallel is None:
        parallel = True
    if isinstance(parallel, str):
        parallel = parallel.strip().lower() not in {"0", "false", "no", ""}
    else:
        parallel = bool(parallel)
    result.update(
        {
            "align_strategy": strategy,
            "gemini_model": gemini_model,
            "google_audio_consent": consent,
            "whisper_engine": engine,
            "whisper_vad": vad,
            "gemini_chunk_workers": workers,
            "align_parallel": parallel,
        }
    )
    return result


def apply_env_overrides(prepared: dict) -> dict:
    """Apply benchmark/runtime env overrides without persisting them in projects."""
    runtime = dict(prepared)
    engine = os.environ.get("KARAOKE_WHISPER_ENGINE")
    if engine and engine.strip().lower() in {"auto", "mlx", "stable"}:
        runtime["whisper_engine"] = engine.strip().lower()
    vad = os.environ.get("KARAOKE_WHISPER_VAD")
    if vad and vad.strip().lower() in {"off", "rms", "silero"}:
        runtime["whisper_vad"] = vad.strip().lower()
    workers = os.environ.get("KARAOKE_GEMINI_WORKERS")
    if workers:
        try:
            runtime["gemini_chunk_workers"] = max(1, min(3, int(workers)))
        except (TypeError, ValueError):
            pass
    parallel = os.environ.get("KARAOKE_ALIGN_PARALLEL")
    if parallel is not None:
        runtime["align_parallel"] = parallel.strip().lower() not in {
            "0",
            "false",
            "no",
            "",
        }
    return runtime


def align_job(prepared: dict, log) -> list[dict]:
    try:
        runtime = apply_env_overrides(prepared)
        strategy = str(runtime.get("align_strategy") or "gemini_lines").strip().lower()
        if strategy == "gemini_lines":
            if not runtime.get("google_audio_consent"):
                log("Chưa đồng ý gửi audio lên Gemini; dùng Whisper fallback.")
            else:
                try:
                    return align_with_gemini_lines(
                        Path(prepared["vocal_audio"]),
                        prepared["lyrics"],
                        prepared["language"],
                        prepared["model_name"],
                        prepared["device"],
                        log,
                        no_speech_threshold=prepared.get("no_speech_threshold"),
                        whisper_retry=prepared.get("whisper_retry", True),
                        gemini_model=prepared.get("gemini_model") or DEFAULT_GEMINI_MODEL,
                        whisper_engine=runtime.get("whisper_engine") or "auto",
                        whisper_vad=runtime.get("whisper_vad") or "off",
                        gemini_workers=int(runtime.get("gemini_chunk_workers") or 3),
                        align_parallel=bool(runtime.get("align_parallel", True)),
                    )
                except WhisperFailed:
                    raise
                except Exception as error:
                    log(f"Approach B lỗi ({error}); dùng Whisper fallback.")
        return align_lyrics(
            Path(prepared["vocal_audio"]),
            prepared["lyrics"],
            prepared["language"],
            prepared["model_name"],
            prepared["device"],
            log,
            no_speech_threshold=prepared.get("no_speech_threshold"),
            whisper_retry=prepared.get("whisper_retry", True),
            engine=runtime.get("whisper_engine") or "auto",
            whisper_vad=runtime.get("whisper_vad") or "off",
        )
    except AlignError as error:
        raise JobError(str(error)) from error
    except Exception as error:
        raise JobError(f"Căn lời thất bại: {error}") from error


def _present_file(raw) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(text).expanduser()
    return path if path.is_file() else None


def export_gaps(prepared: dict) -> list[str]:
    """Files still required before a video can be built. Editing can proceed without them."""
    gaps: list[str] = []
    if _present_file(prepared.get("original_audio")) is None:
        gaps.append("audio gốc")
    if _present_file(prepared.get("instrumental_audio")) is None:
        gaps.append("file instrumental")
    cover = _present_file(prepared.get("cover_image"))
    images = [path for path in (prepared.get("background_images") or []) if _present_file(path)]
    if cover is None and not images:
        gaps.append("ảnh bìa hoặc ảnh nền")
    return gaps


def _images_for_render(prepared: dict) -> tuple[Path, list[Path]]:
    cover = _present_file(prepared.get("cover_image"))
    images = [path for path in (prepared.get("background_images") or []) if _present_file(path)]
    if cover is None and images:
        cover = images[0]
    if cover is not None and not images:
        images = [cover]
    if cover is None:
        raise JobError("Chưa xuất được vì còn thiếu ảnh bìa hoặc ảnh nền. Hãy bổ sung file trong phần khai báo.")
    return cover, images


def normalize_export_format(raw: str | None) -> str:
    fmt = str(raw or "mp4").strip().lower().lstrip(".")
    if fmt not in EXPORT_FORMATS:
        raise JobError("Định dạng xuất chỉ hỗ trợ mp4, mov hoặc mkv.")
    return fmt


def resolve_export_names(
    output_dir: Path,
    stem: str,
    fmt: str,
    profile_id: str = "",
    *,
    single_output: bool = False,
) -> dict:
    """Resolve collision-free video names and the shared ``.en.srt`` name.

    The suffix checks both the video filenames and the subtitle file, so two
    profiles or a previous English subtitle with the same timestamp never
    overwrite one another.
    """
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    ext = f".{fmt}"
    label = {
        "portrait_1080x1920": " (dọc)",
        "square_1080": " (vuông)",
        "portrait_4x5": " (4x5)",
    }.get(normalize_profile_id(profile_id), "")
    for index in range(0, 50):
        suffix = stamp if index == 0 else f"{stamp}-{index + 1}"
        srt_name = f"{stem}{label} {suffix}.en.srt"
        if single_output:
            single_name = f"{stem}{label} {suffix}{ext}"
            candidates = [single_name, srt_name]
            if not any((output_dir / name).exists() for name in candidates):
                return {
                    "vocal": "",
                    "instrumental": "",
                    "single": single_name,
                    "srt_name": srt_name,
                }
            continue
        vocal_name = f"{stem}{label} (có giọng) {suffix}{ext}"
        instrumental_name = f"{stem}{label} (không lời) {suffix}{ext}"
        candidates = [vocal_name, instrumental_name, srt_name]
        if not any((output_dir / name).exists() for name in candidates):
            return {
                "vocal": vocal_name,
                "instrumental": instrumental_name,
                "single": "",
                "srt_name": srt_name,
            }
    raise JobError("Không tạo được tên file xuất mới. Thử lại sau một giây.")


def unique_export_names(
    output_dir: Path,
    stem: str,
    fmt: str,
    profile_id: str = "",
) -> tuple[str, str]:
    """Build video filenames with a timestamp suffix so re-exports never overwrite."""
    names = resolve_export_names(output_dir, stem, fmt, profile_id)
    return names["vocal"], names["instrumental"]


def unique_single_export_name(
    output_dir: Path,
    stem: str,
    fmt: str,
    profile_id: str = "",
) -> str:
    """Filename for an instrumental-only video (no vocal/instrumental pair)."""
    names = resolve_export_names(
        output_dir, stem, fmt, profile_id, single_output=True
    )
    return names["single"]


def write_translated_srt(
    destination: Path,
    lines: list[dict],
    *,
    offset: float = 0.0,
    max_end: float | None = None,
    chapter_ranges: list[dict] | None = None,
    log=None,
) -> Path | None:
    """Write the shared English ``.en.srt`` after video export; never fail the video."""
    if not any(
        normalize_translation_text(line.get("translation_en", ""))
        for line in lines or []
        if isinstance(line, dict)
    ):
        return None
    try:
        from karaoke.srt import write_english_srt

        extra = {}
        if chapter_ranges is not None:
            extra["chapter_ranges"] = chapter_ranges
        written = write_english_srt(
            destination,
            lines,
            offset=float(offset or 0.0),
            max_end=max_end,
            **extra,
        )
    except Exception as error:
        if log is not None:
            log(f"Không ghi được phụ đề tiếng Anh .srt: {error}")
        return None
    if not written:
        return None
    if isinstance(written, (str, Path)):
        return Path(written)
    try:
        return destination if destination.is_file() else None
    except OSError:
        return None


def background_cover_seconds(background, fallback: float = 0.0) -> float:
    """Actual cover duration in the rendered video (frames rounded to fps)."""
    try:
        fallback_value = float(fallback or 0.0)
    except (TypeError, ValueError):
        fallback_value = 0.0
    if background is None:
        return fallback_value
    cover_frames = getattr(background, "cover_frames", None)
    if cover_frames is None:
        return fallback_value
    try:
        frames = float(cover_frames)
        fps = float(getattr(background, "fps", 0) or 0)
    except (TypeError, ValueError):
        return fallback_value
    if frames < 0 or fps <= 0:
        return fallback_value
    return frames / fps


def _background_max_end(background, fallback_fps: float | None = None) -> float | None:
    if background is None:
        return None
    total_frames = getattr(background, "total_frames", None)
    fps = getattr(background, "fps", None)
    try:
        total = float(total_frames)
    except (TypeError, ValueError):
        return None
    try:
        rate = float(fps)
    except (TypeError, ValueError):
        rate = 0.0
    if rate <= 0 and fallback_fps:
        try:
            rate = float(fallback_fps)
        except (TypeError, ValueError):
            rate = 0.0
    if total <= 0 or rate <= 0:
        return None
    return total / rate


def render_job(
    prepared: dict,
    lines: list[dict],
    log,
    *,
    export_options: dict | None = None,
    progress=None,
) -> dict:
    from karaoke.project import sync_project_file

    options = export_options or {}
    lines = normalize_edited_lines(lines)
    gaps = export_gaps(prepared)
    if gaps:
        raise JobError(
            "Chưa xuất được vì còn thiếu " + ", ".join(gaps) + ". Hãy bổ sung file trong phần khai báo."
        )

    fmt = normalize_export_format(options.get("format"))
    output_text = str(options.get("output_dir") or prepared.get("output_dir") or "").strip()
    if not output_text:
        raise JobError("Hãy chọn thư mục xuất.")
    output_dir = Path(output_text).expanduser()
    try:
        output_dir = ensure_allowed(output_dir)
    except AccessError as error:
        raise JobError(str(error)) from error
    output_dir.mkdir(parents=True, exist_ok=True)
    grant(output_dir)
    prepared["output_dir"] = str(output_dir)

    title = prepared["title"]
    stem = safe_title(title)
    profile_id = normalize_profile_id(prepared.get("output_profile"))
    prepared["output_profile"] = profile_id
    names = resolve_export_names(output_dir, stem, fmt, profile_id)
    vocal_name = names["vocal"]
    instrumental_name = names["instrumental"]
    srt_name = names["srt_name"]
    cover, images = _images_for_render(prepared)
    try:
        timing_path = save_timing_file(timing_path_for(prepared), lines)
        log(f"Đã lưu thời gian từng chữ vào {timing_path}.")
        prepared["timing_path"] = str(timing_path)
        log(f"Xuất {fmt.upper()} vào {output_dir} — {vocal_name}")
        background_ref = BackgroundRef.from_project(prepared.get("background_render"), output_dir)
        result = render_videos(
            lines=lines,
            title=title,
            artist=prepared["artist"],
            cover_line=prepared["cover_line"],
            cover_photo=cover,
            background_images=images,
            original_audio=Path(prepared["original_audio"]),
            instrumental_audio=Path(prepared["instrumental_audio"]),
            output_dir=output_dir,
            vocal_name=vocal_name,
            instrumental_name=instrumental_name,
            cover_duration=float(prepared["cover_duration"]),
            image_duration=float(prepared["image_duration"]),
            background_effects=prepared.get("background_effects") or [],
            overlay_effects=prepared.get("overlay_effects") or [],
            waveform=prepared.get("waveform") or {},
            presentation=prepared.get("presentation") or {},
            typography=prepared.get("typography") or {},
            output_profile=profile_id,
            background=background_ref,
            rebuild_background=bool(options.get("rebuild_background")),
            progress=progress,
            log=log,
        )
        background = None
        if isinstance(result, tuple):
            # Compatibility with older/test mocks.
            vocal_out, instrumental_out = result
            background_path = None
        else:
            vocal_out, instrumental_out = result.vocal, result.instrumental
            background = result.background
            to_project = getattr(background, "to_project", None)
            if callable(to_project):
                prepared["background_render"] = to_project()
            background_path = getattr(background, "path", None)
    except (MediaError, JobError):
        raise
    except Exception as error:
        raise JobError(f"Dựng video thất bại: {error}") from error
    log("Xong hai video.")
    outputs = {
        "directory": str(output_dir),
        "vocal": str(vocal_out),
        "instrumental": str(instrumental_out),
        "timing": str(timing_path),
        "format": fmt,
    }
    if background_path is not None:
        outputs["background"] = str(background_path)
    srt_path = write_translated_srt(
        output_dir / srt_name,
        lines,
        offset=background_cover_seconds(
            background, float(prepared.get("cover_duration") or 0.0)
        ),
        max_end=_background_max_end(background, get_profile(profile_id).fps),
        log=log,
    )
    if srt_path is not None:
        outputs["srt"] = str(srt_path)
    try:
        project_path = sync_project_file(prepared, lines=lines, status="exported", outputs=outputs)
        outputs["project"] = str(project_path)
        log(f"Đã lưu dự án {project_path.name}.")
    except JobError as error:
        log(f"Video xong nhưng chưa ghi được file dự án: {error}")
    return outputs


def run_job(payload: dict, log) -> dict:
    prepared = prepare_job(payload, log)
    lines = align_job(prepared, log)
    return render_job(prepared, lines, log)
