from __future__ import annotations

import json
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from karaoke.access import AccessError, ensure_allowed, grant
from karaoke.errors import JobError
from karaoke.gemini_models import DEFAULT_GEMINI_MODEL
from karaoke.media import safe_title
from karaoke.mix import default_mix_settings, parse_mix_settings
from karaoke.presentation import (
    normalize_overlay_effects,
    normalize_plan_objects,
    normalize_presentation,
    normalize_typography,
    normalize_waveform,
)
from karaoke.profiles import normalize_profile_id
from karaoke.chapter_cards import normalize_card_style


def _normalize_lines(lines: list[dict]) -> list[dict]:
    from karaoke.pipeline import normalize_edited_lines

    return normalize_edited_lines(lines)

PROJECT_VERSION = 3
PROJECT_SUFFIX = ".karaoke.json"
PROJECT_KINDS = frozenset({"song", "suite", "chapter"})
STATUSES = frozenset({"draft", "aligned", "exported"})


def project_filename(title: str) -> str:
    return f"{safe_title(title)}{PROJECT_SUFFIX}"


def project_path_for(output_dir: str | Path, title: str) -> Path:
    return Path(output_dir) / project_filename(title)


def is_project_path(path: Path) -> bool:
    return path.name.lower().endswith(".karaoke.json")


def _path_key(path: Path) -> str:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path.expanduser()
    # macOS may hand us NFC or NFD strings for the same file. Compare a
    # normalized spelling so «Nữ» composed/decomposed is not treated as a
    # different project.
    return unicodedata.normalize("NFC", str(resolved))


def _same_path(first: Path, second: Path) -> bool:
    """True when two spellings point at the same existing file.

    ``samefile`` handles NFC/NFD, case-insensitive volumes and symlinks. The
    normalized-string fallback is only for paths that do not both exist yet.
    """
    try:
        if first.expanduser().exists() and second.expanduser().exists():
            return first.expanduser().samefile(second.expanduser())
    except OSError:
        pass
    return _path_key(first) == _path_key(second)


def assert_project_path_available(desired: Path, previous: Path | None) -> None:
    """Refuse to overwrite another project's file when renaming/moving."""
    if not desired.is_file():
        return
    if previous is not None and _same_path(previous, desired):
        return
    raise JobError(
        f"Đã có dự án khác tại «{desired.name}». Đổi tên bài hoặc chọn thư mục xuất khác."
    )


def _optional_str(value: Any) -> str:
    return " ".join(str(value or "").split())


def _bool_value(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().casefold()
        if text in {"true", "1", "yes", "on"}:
            return True
        if text in {"false", "0", "no", "off", ""}:
            return False
    return default


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _dict_list(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _effects_list(value: Any) -> list[dict]:
    """Keep stored effects UI-safe even if a project JSON is hand-edited.

    The frontend reads ``effect_plan.items``; a missing plan or non-list items
    used to crash the AI panel. Normalise the shape on load/save instead.
    """
    effects: list[dict] = []
    for item in _dict_list(value):
        effect = dict(item)
        plan = effect.get("effect_plan")
        plan = dict(plan) if isinstance(plan, dict) else {}
        plan = normalize_plan_objects(plan)
        items = plan.get("items")
        plan["items"] = (
            [entry for entry in items if isinstance(entry, dict)]
            if isinstance(items, list)
            else []
        )
        effect["effect_plan"] = plan
        effects.append(effect)
    return effects


def _normalize_kind(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in PROJECT_KINDS else "song"


def _normalize_chapter(
    value: Any,
    index: int = 0,
    *,
    legacy_instrumental_only: bool = False,
) -> dict:
    data = value if isinstance(value, dict) else {}
    identifier = " ".join(str(data.get("id") or f"ch{index + 1:02d}").split())[:80]
    project = str(data.get("project") or "").strip()
    has_lyrics_raw = data.get("has_lyrics")
    if has_lyrics_raw is not None:
        # Explicit values always win over the legacy suite-level flag.
        has_lyrics = _bool_value(has_lyrics_raw)
    elif legacy_instrumental_only:
        # Old instrumental-only suites rendered every chapter from its audio
        # file even if a stray project path was still stored on the chapter.
        has_lyrics = False
    else:
        has_lyrics = bool(project)
    return {
        "id": identifier or f"ch{index + 1:02d}",
        "label": " ".join(str(data.get("label") or "").split())[:80],
        "title": " ".join(str(data.get("title") or "").split())[:200],
        "image": str(data.get("image") or "").strip(),
        "has_lyrics": has_lyrics,
        "project": project,
        # An audio-only chapter needs no project, lyrics or vocal stem.
        "audio": str(data.get("audio") or "").strip(),
    }


def _chapters_list(value: Any, *, legacy_instrumental_only: bool = False) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [
        _normalize_chapter(
            item,
            index,
            legacy_instrumental_only=legacy_instrumental_only,
        )
        for index, item in enumerate(value)
        if isinstance(item, dict)
    ]


def _suite_instrumental_only(chapters: list[dict]) -> bool:
    return bool(chapters) and not any(bool(chapter.get("has_lyrics")) for chapter in chapters)


def empty_project() -> dict:
    return {
        "version": PROJECT_VERSION,
        "kind": "song",
        "parent_suite": "",
        "instrumental_only": False,
        "status": "draft",
        "title": "",
        "artist": "",
        "cover_line": "",
        "lyrics": "",
        "original_audio": "",
        "vocal_audio": "",
        "instrumental_audio": "",
        "cover_image": "",
        "background_images": [],
        "background_effects": [],
        "overlay_effects": [],
        "waveform": normalize_waveform({}),
        "presentation": normalize_presentation({}),
        "typography": normalize_typography({}),
        "background_render": None,
        "output_profile": "landscape_1080p",
        "output_dir": "",
        "cover_duration": 5.0,
        "image_duration": 8.0,
        "chapter_gap": 0.0,
        "chapter_card": normalize_card_style({}),
        "chapters": [],
        "language": "vi",
        "model_name": "small",
        "device": "cpu",
        "no_speech_threshold": None,
        "whisper_retry": True,
        "align_strategy": "gemini_lines",
        "gemini_model": DEFAULT_GEMINI_MODEL,
        "google_audio_consent": False,
        "whisper_engine": "auto",
        "whisper_vad": "off",
        "gemini_chunk_workers": 3,
        "align_parallel": True,
        "audio_consent_receipt": None,
        "lines": [],
        "outputs": None,
        "restore": {
            "instrumental_stem": "",
            **default_mix_settings(),
        },
    }


def restore_from_payload(payload: dict) -> dict:
    raw = payload.get("restore")
    data = raw if isinstance(raw, dict) else {}
    # Mix numbers may also be sent at the top level by the restore form.
    merged = {**data}
    for key in ("high_hz", "low_hz", "high_volume", "low_volume"):
        if key in payload and key not in data:
            merged[key] = payload[key]
    try:
        settings = parse_mix_settings(merged)
    except JobError:
        settings = default_mix_settings()
    stem = str(data.get("instrumental_stem") or "").strip()
    return {"instrumental_stem": stem, **settings}


def project_from_fields(payload: dict, *, lines: list[dict] | None = None, status: str = "draft") -> dict:
    project = empty_project()
    kind = _normalize_kind(payload.get("kind"))
    project["kind"] = kind
    project["parent_suite"] = str(payload.get("parent_suite") or "").strip()
    legacy_instrumental_only = _bool_value(payload.get("instrumental_only"))
    project["instrumental_only"] = legacy_instrumental_only
    project["title"] = _optional_str(payload.get("title"))
    project["artist"] = _optional_str(payload.get("artist"))
    project["cover_line"] = _optional_str(payload.get("cover_line"))
    project["lyrics"] = str(payload.get("lyrics") or "")
    project["original_audio"] = str(payload.get("original_audio") or "").strip()
    project["vocal_audio"] = str(payload.get("vocal_audio") or "").strip()
    project["instrumental_audio"] = str(payload.get("instrumental_audio") or "").strip()
    project["cover_image"] = str(payload.get("cover_image") or "").strip()
    project["background_images"] = _string_list(payload.get("background_images"))
    project["background_effects"] = _effects_list(payload.get("background_effects"))
    project["overlay_effects"] = normalize_overlay_effects(payload.get("overlay_effects"))
    project["waveform"] = normalize_waveform(payload.get("waveform"))
    project["presentation"] = normalize_presentation(payload.get("presentation"))
    project["typography"] = normalize_typography(payload.get("typography"))
    raw_background = payload.get("background_render")
    project["background_render"] = dict(raw_background) if isinstance(raw_background, dict) else None
    project["output_profile"] = normalize_profile_id(payload.get("output_profile"))
    project["output_dir"] = str(payload.get("output_dir") or "").strip()
    try:
        project["cover_duration"] = float(payload.get("cover_duration", 5))
        project["image_duration"] = float(payload.get("image_duration", 8))
        project["chapter_gap"] = float(payload.get("chapter_gap", 0))
    except (TypeError, ValueError) as error:
        raise JobError("Thời lượng phải là số giây.") from error
    project["chapter_gap"] = max(0.0, min(30.0, project["chapter_gap"]))
    project["chapter_card"] = normalize_card_style(payload.get("chapter_card"))
    project["chapters"] = _chapters_list(
        payload.get("chapters"),
        legacy_instrumental_only=legacy_instrumental_only,
    )
    if kind == "suite":
        # Derive the legacy suite-level flag from per-chapter data; never trust
        # a stale client value once chapters exist.
        project["instrumental_only"] = _suite_instrumental_only(project["chapters"])
    project["language"] = str(payload.get("language") or "vi").strip() or "vi"
    from karaoke.pipeline import align_options

    # Saving/loading must never fail because an older project stores a model
    # that is no longer allowed. New job requests still validate strictly.
    project.update(align_options(payload, strict=False))
    receipt = payload.get("audio_consent_receipt")
    project["audio_consent_receipt"] = dict(receipt) if isinstance(receipt, dict) else None
    if status not in STATUSES:
        raise JobError("Trạng thái dự án không hợp lệ.")
    project["status"] = status
    if lines is not None:
        project["lines"] = _normalize_lines(lines) if lines else []
        if project["lines"] and not project["lyrics"].strip():
            project["lyrics"] = "\n".join(line["text"] for line in project["lines"])
    elif isinstance(payload.get("lines"), list) and payload["lines"]:
        project["lines"] = _normalize_lines(payload["lines"])
    if isinstance(payload.get("outputs"), dict):
        project["outputs"] = payload["outputs"]
    project["restore"] = restore_from_payload(payload)
    return project


def public_project(project: dict, path: Path | None = None) -> dict:
    kind = _normalize_kind(project.get("kind"))
    legacy_instrumental_only = _bool_value(project.get("instrumental_only"))
    chapters = _chapters_list(
        project.get("chapters"),
        legacy_instrumental_only=legacy_instrumental_only,
    )
    instrumental_only = (
        _suite_instrumental_only(chapters) if kind == "suite" else legacy_instrumental_only
    )
    data = {
        "version": int(project.get("version") or PROJECT_VERSION),
        "kind": kind,
        "parent_suite": str(project.get("parent_suite") or "").strip(),
        "instrumental_only": instrumental_only,
        "status": project.get("status") or "draft",
        "title": project.get("title") or "",
        "artist": project.get("artist") or "",
        "cover_line": project.get("cover_line") or "",
        "lyrics": project.get("lyrics") or "",
        "original_audio": project.get("original_audio") or "",
        "vocal_audio": project.get("vocal_audio") or "",
        "instrumental_audio": project.get("instrumental_audio") or "",
        "cover_image": project.get("cover_image") or "",
        "background_images": list(project.get("background_images") or []),
        "background_effects": _effects_list(project.get("background_effects")),
        "overlay_effects": normalize_overlay_effects(project.get("overlay_effects")),
        "waveform": normalize_waveform(project.get("waveform")),
        "presentation": normalize_presentation(project.get("presentation")),
        "typography": normalize_typography(project.get("typography")),
        "background_render": (
            dict(project["background_render"])
            if isinstance(project.get("background_render"), dict)
            else None
        ),
        "output_profile": normalize_profile_id(project.get("output_profile")),
        "output_dir": project.get("output_dir") or "",
        "cover_duration": float(project.get("cover_duration") or 0),
        "image_duration": float(project.get("image_duration") or 8),
        "chapter_gap": float(project.get("chapter_gap") or 0),
        "chapter_card": normalize_card_style(project.get("chapter_card")),
        "chapters": chapters,
        "language": project.get("language") or "vi",
        "model_name": project.get("model_name") or "small",
        "device": project.get("device") or "cpu",
        "no_speech_threshold": project.get("no_speech_threshold"),
        "whisper_retry": bool(project.get("whisper_retry", True)),
        "align_strategy": project.get("align_strategy") or "gemini_lines",
        "gemini_model": project.get("gemini_model") or DEFAULT_GEMINI_MODEL,
        "google_audio_consent": bool(project.get("google_audio_consent", False)),
        "whisper_engine": project.get("whisper_engine") or "auto",
        "whisper_vad": project.get("whisper_vad") or "off",
        "gemini_chunk_workers": int(project.get("gemini_chunk_workers") or 3),
        "align_parallel": bool(project.get("align_parallel", True)),
        "audio_consent_receipt": (
            dict(project["audio_consent_receipt"])
            if isinstance(project.get("audio_consent_receipt"), dict)
            else None
        ),
        "lines": list(project.get("lines") or []),
        "outputs": project.get("outputs"),
        "restore": restore_from_payload(project),
        "path": str(path) if path else str(project.get("path") or ""),
    }
    return data


def save_project(path: Path, project: dict) -> Path:
    try:
        path = ensure_allowed(path)
    except AccessError as error:
        raise JobError(str(error)) from error
    path.parent.mkdir(parents=True, exist_ok=True)
    grant(path.parent)
    payload = public_project(project, path)
    payload.pop("path", None)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _migrate_timing_list(lines: list, path: Path) -> dict:
    project = empty_project()
    project["status"] = "aligned"
    project["lines"] = _normalize_lines(lines)
    project["lyrics"] = "\n".join(line["text"] for line in project["lines"])
    stem = path.stem
    if stem.endswith(" timing"):
        project["title"] = stem[: -len(" timing")]
    else:
        project["title"] = stem
    project["output_dir"] = str(path.parent)
    return project


def load_project(path: Path) -> tuple[dict, Path]:
    """Load a .karaoke.json project, or migrate a legacy timing.json list."""
    try:
        path = ensure_allowed(path)
    except AccessError as error:
        raise JobError(str(error)) from error
    if not path.is_file():
        raise JobError(f"Không thấy file dự án: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise JobError(f"Không đọc được file dự án: {error}") from error

    if isinstance(payload, list):
        project = _migrate_timing_list(payload, path)
        project["path"] = str(path)
        return project, path

    if not isinstance(payload, dict):
        raise JobError("File dự án không đúng định dạng.")

    lines = payload.get("lines")
    if lines is None and isinstance(payload.get("timing"), list):
        lines = payload["timing"]

    status = str(payload.get("status") or "").strip()
    if status not in STATUSES:
        status = "aligned" if lines else "draft"

    project = project_from_fields(payload, lines=lines if isinstance(lines, list) else None, status=status)
    if not project["output_dir"]:
        project["output_dir"] = str(path.parent)
    if not project["title"]:
        stem = path.stem
        if stem.endswith(".karaoke"):
            project["title"] = stem[: -len(".karaoke")]
        elif stem.endswith(" timing"):
            project["title"] = stem[: -len(" timing")]
        else:
            project["title"] = stem
    project["path"] = str(path)
    return project, path


def recent_projects(paths: list[Path], limit: int = 12) -> list[dict]:
    """Return compact dashboard cards for existing project files, newest first.

    Chapter projects referenced by a suite are hidden from the dashboard; the
    suite card is the entry point and chapters are edited from inside it.
    """
    loaded: list[tuple[float, Path, Path, dict]] = []
    seen: set[tuple[int, int]] = set()
    for raw in paths or []:
        try:
            path = Path(raw).expanduser()
        except (TypeError, ValueError):
            continue
        try:
            if not path.is_file():
                continue
            resolved = path.resolve()
            info = path.stat()
            identity = (int(info.st_dev), int(info.st_ino))
        except OSError:
            continue
        if identity in seen:
            continue
        seen.add(identity)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        loaded.append((info.st_mtime, resolved, path, data))

    suite_chapters: set[str] = set()
    for _mtime, _resolved, _path, data in loaded:
        if _normalize_kind(data.get("kind")) != "suite":
            continue
        for chapter in data.get("chapters") or []:
            if not isinstance(chapter, dict):
                continue
            project_text = str(chapter.get("project") or "").strip()
            if project_text:
                suite_chapters.add(_path_key(Path(project_text)))

    entries: list[tuple[float, dict]] = []
    for mtime, resolved, path, data in loaded:
        kind = _normalize_kind(data.get("kind"))
        if kind == "chapter" or _path_key(resolved) in suite_chapters:
            continue
        title = str(data.get("title") or "").strip()
        if not title:
            stem = path.stem
            if stem.endswith(".karaoke"):
                title = stem[: -len(".karaoke")]
            elif stem.endswith(" timing"):
                title = stem[: -len(" timing")]
            else:
                title = stem
        raw_status = str(data.get("status") or "").strip()
        chapters = _chapters_list(data.get("chapters"))
        entries.append(
            (
                mtime,
                {
                    "path": str(resolved),
                    "title": title,
                    "artist": str(data.get("artist") or "").strip(),
                    "kind": kind,
                    "status": raw_status if raw_status in STATUSES else "draft",
                    "updated": datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(),
                    "output_profile": normalize_profile_id(data.get("output_profile")),
                    "cover_image": str(data.get("cover_image") or "").strip(),
                    "chapter_count": len(chapters) if kind == "suite" else 0,
                },
            )
        )
    entries.sort(key=lambda entry: (-entry[0], entry[1]["path"]))
    try:
        cap = max(0, int(limit))
    except (TypeError, ValueError):
        cap = 0
    return [item for _mtime, item in entries[:cap]]


def resolve_project_path(payload: dict, prepared: dict | None = None) -> Path:
    """Preferred path from current title + output_dir; fall back to stored project_path."""
    data = {**(prepared or {}), **payload}
    output_dir = str(data.get("output_dir") or "").strip()
    title = str(data.get("title") or "").strip()
    if output_dir and title:
        return project_path_for(output_dir, title)
    stored = str(data.get("project_path") or "").strip()
    if stored:
        return Path(stored)
    raise JobError("Chưa biết nơi lưu file dự án.")


def prepared_from_project(project: dict) -> dict:
    """Build a job prepared dict from a project. Missing export files stay empty strings."""
    lines = list(project.get("lines") or [])
    lyrics = str(project.get("lyrics") or "")
    if not lyrics.strip() and lines:
        lyrics = "\n".join(line.get("text", "") for line in lines)
    return {
        "title": project.get("title") or "",
        "artist": project.get("artist") or "",
        "kind": _normalize_kind(project.get("kind")),
        "parent_suite": str(project.get("parent_suite") or "").strip(),
        "cover_line": project.get("cover_line") or "",
        "lyrics": lyrics,
        "original_audio": str(project.get("original_audio") or "").strip(),
        "vocal_audio": str(project.get("vocal_audio") or "").strip(),
        "instrumental_audio": str(project.get("instrumental_audio") or "").strip(),
        "background_images": list(project.get("background_images") or []),
        "background_effects": _effects_list(project.get("background_effects")),
        "overlay_effects": normalize_overlay_effects(project.get("overlay_effects")),
        "waveform": normalize_waveform(project.get("waveform")),
        "presentation": normalize_presentation(project.get("presentation")),
        "typography": normalize_typography(project.get("typography")),
        "background_render": (
            dict(project["background_render"])
            if isinstance(project.get("background_render"), dict)
            else None
        ),
        "output_profile": normalize_profile_id(project.get("output_profile")),
        "cover_image": str(project.get("cover_image") or "").strip(),
        "output_dir": str(project.get("output_dir") or "").strip(),
        "cover_duration": float(project.get("cover_duration") or 0),
        "image_duration": float(project.get("image_duration") or 8),
        "chapter_gap": float(project.get("chapter_gap") or 0),
        "chapter_card": normalize_card_style(project.get("chapter_card")),
        "chapters": _chapters_list(
            project.get("chapters"),
            legacy_instrumental_only=_bool_value(project.get("instrumental_only")),
        ),
        "language": project.get("language") or "vi",
        "model_name": project.get("model_name") or "small",
        "device": project.get("device") or "cpu",
        "no_speech_threshold": project.get("no_speech_threshold"),
        "whisper_retry": bool(project.get("whisper_retry", True)),
        "align_strategy": project.get("align_strategy") or "gemini_lines",
        "gemini_model": project.get("gemini_model") or DEFAULT_GEMINI_MODEL,
        "google_audio_consent": bool(project.get("google_audio_consent", False)),
        "whisper_engine": project.get("whisper_engine") or "auto",
        "whisper_vad": project.get("whisper_vad") or "off",
        "gemini_chunk_workers": int(project.get("gemini_chunk_workers") or 3),
        "align_parallel": bool(project.get("align_parallel", True)),
        "audio_consent_receipt": (
            dict(project["audio_consent_receipt"])
            if isinstance(project.get("audio_consent_receipt"), dict)
            else None
        ),
        "project_path": str(project.get("path") or ""),
        "timing_path": str(project.get("timing_path") or ""),
        "restore": restore_from_payload(project),
    }


def sync_project_file(
    prepared: dict,
    *,
    lines: list[dict] | None = None,
    status: str | None = None,
    outputs: dict | None = None,
) -> Path:
    """Write/update the project file from the current prepared session.

    When title or output_dir change, writes to the new path and removes the old file.
    """
    desired = resolve_project_path({}, prepared)
    stored = str(prepared.get("project_path") or "").strip()
    previous = Path(stored) if stored else None
    assert_project_path_available(desired, previous)
    existing: dict = {}
    source: Path | None = None
    for candidate in (previous, desired):
        if candidate is None or not candidate.is_file():
            continue
        try:
            existing, source = load_project(candidate)
            break
        except JobError:
            existing = {}
            source = candidate
            break
    payload = {**existing, **prepared}
    if lines is not None:
        payload["lines"] = lines
    elif existing.get("lines"):
        payload["lines"] = existing["lines"]
    if status is None:
        next_status = existing.get("status") or ("aligned" if payload.get("lines") else "draft")
    elif status == "aligned" and existing.get("status") == "exported":
        # Saving timing after export should not downgrade the project status.
        next_status = "exported"
    else:
        next_status = status
    if next_status not in STATUSES:
        next_status = "draft"
    project = project_from_fields(payload, lines=payload.get("lines"), status=next_status)
    if outputs is not None:
        project["outputs"] = outputs
    elif existing.get("outputs"):
        project["outputs"] = existing["outputs"]
    saved = save_project(desired, project)
    if source is not None:
        try:
            if not _same_path(source, saved) and source.is_file():
                source.unlink()
        except OSError:
            pass
    prepared["project_path"] = str(saved)
    return saved
