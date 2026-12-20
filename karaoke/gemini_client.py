"""Public Gemini client helpers shared by text-only features.

This module wraps the low-level request plumbing in :mod:`karaoke.director`
without exposing private names (or image-analysis error wording) to callers
such as lyric translation.  ``director`` keeps its original behaviour.
"""

from __future__ import annotations

import json

from karaoke import director
from karaoke.director import DirectorError, GeminiHTTPError

__all__ = [
    "DirectorError",
    "GeminiHTTPError",
    "TranslationError",
    "api_key",
    "post_generate",
    "extract_text",
    "extract_json_payload",
]


class TranslationError(DirectorError):
    """A clear, user-facing failure while translating lyrics."""


def api_key(*, purpose: str = "dịch lời") -> str:
    """Return the configured Gemini API key with a context-appropriate error."""
    try:
        return director._api_key()
    except DirectorError as error:
        raise TranslationError(
            "Chưa có GEMINI_API_KEY. Nhập trong Cài đặt, hoặc đặt GEMINI_API_KEY trong .env "
            f"trước khi {purpose} bằng Gemini (xem .env.example)."
        ) from error


def post_generate(model: str, payload: dict, api_key: str, *, timeout: int = 90) -> dict:
    """POST a generateContent request, including the legacy 400 schema retry."""
    return director._post_generate(model, payload, api_key, timeout=timeout)


def _raw_response_text(data: dict, purpose: str) -> str:
    feedback = data.get("promptFeedback")
    if isinstance(feedback, dict) and feedback.get("blockReason"):
        reason = feedback["blockReason"]
        raise TranslationError(
            f"Gemini chặn nội dung ({purpose}): {reason}. Hãy thử lại với nội dung khác."
        )
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise TranslationError(
            f"Gemini không trả về kết quả ({purpose}); có thể nội dung đã bị chặn an toàn."
        )
    candidate = candidates[0] if isinstance(candidates[0], dict) else {}
    reason = str(candidate.get("finishReason") or "")
    if reason in director._BLOCK_REASONS:
        raise TranslationError(
            f"Gemini chặn nội dung ({purpose}): {reason}. Hãy thử lại với nội dung khác."
        )
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    texts: list[str] = []
    for part in parts or []:
        if not isinstance(part, dict) or part.get("thought") is True:
            continue
        text = part.get("text")
        if isinstance(text, str):
            texts.append(text)
    raw = director._strip_code_fence("".join(texts))
    if not raw:
        suffix = f" ({reason})" if reason else ""
        raise TranslationError(f"Gemini trả về rỗng ({purpose}){suffix}. Hãy thử lại.")
    return raw


def extract_text(data: dict, purpose: str = "dịch lời") -> str:
    """Return the concatenated plain text of the first Gemini candidate."""
    return _raw_response_text(data, purpose)


def extract_json_payload(data: dict, purpose: str = "dịch lời") -> dict:
    """Parse the first candidate as a JSON object with translation-safe errors."""
    raw = _raw_response_text(data, purpose)
    candidate = (data.get("candidates") or [{}])[0]
    reason = str(candidate.get("finishReason") or "") if isinstance(candidate, dict) else ""
    try:
        parsed = json.loads(raw, parse_int=float)
    except json.JSONDecodeError as error:
        if reason.upper().endswith("MAX_TOKENS"):
            raise TranslationError(
                f"Gemini bị cắt do MAX_TOKENS ({purpose}). Hãy thử lại hoặc giảm số câu mỗi lần."
            ) from error
        raise TranslationError(
            f"Gemini trả JSON không hợp lệ ({purpose})"
            f"{f' ({reason})' if reason else ''}: {error.msg}."
        ) from error
    if not isinstance(parsed, dict):
        raise TranslationError(f"Gemini trả JSON không phải object ({purpose}).")
    return parsed
