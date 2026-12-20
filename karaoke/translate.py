"""Gemini-powered Vietnamese → English lyric translation.

Only the lyric *text* is sent to Google Gemini; audio is never sent.  Calls
are split into small batches and are atomic: the caller receives a result
only when every batch succeeds with exactly the expected number of lines.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable

import requests

from karaoke import gemini_client
from karaoke.director import DirectorError, GeminiHTTPError
from karaoke.gemini_client import TranslationError
from karaoke.gemini_models import DEFAULT_GEMINI_MODEL, TEXT_MODELS

__all__ = [
    "TranslationError",
    "MAX_LINES",
    "MAX_CHARS",
    "BATCH_MAX_LINES",
    "BATCH_MAX_CHARS",
    "MAX_OUTPUT_TOKENS",
    "REQUEST_TIMEOUT",
    "PRIVACY_NOTE",
    "translate_lines_english",
    "build_prompt",
    "build_request",
    "generate_content",
    "gemini_api_key",
]

MAX_LINES = 200
MAX_CHARS = 20000
BATCH_MAX_LINES = 40
BATCH_MAX_CHARS = 6000
MAX_OUTPUT_TOKENS = 16384
REQUEST_TIMEOUT = 90
MAX_BATCH_ATTEMPTS = 2
PRIVACY_NOTE = "Chỉ gửi text lời bài hát lên Google Gemini; không gửi audio."

_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "translations": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
        }
    },
    "required": ["translations"],
}


def build_prompt(texts: list[str]) -> str:
    """Build a single-batch translation prompt with strict ordering rules."""
    count = len(texts)
    numbered = "\n".join(f"{index + 1}. {text}" for index, text in enumerate(texts))
    return (
        "Bạn là dịch giả chuyên làm phụ đề karaoke Việt → Anh.\n"
        "Dịch từng câu tiếng Việt dưới đây sang tiếng Anh.\n"
        "Yêu cầu:\n"
        "- Dịch tự nhiên, ngắn gọn, phù hợp phụ đề karaoke.\n"
        "- Giữ đúng thứ tự và đúng số câu: mỗi câu tiếng Việt tương ứng đúng một câu tiếng Anh.\n"
        "- Giữ nguyên tên riêng và địa danh (ví dụ: Nam Kỳ, Tây Tiến, Đại Cáo Bình Ngô).\n"
        "- Không thêm chú thích, không giải thích, không gộp câu, không tách câu.\n"
        '- Chỉ trả về JSON đúng dạng {"translations": ["...", "..."]} '
        f"với đúng {count} phần tử theo đúng thứ tự.\n\n"
        f"Danh sách {count} câu:\n{numbered}"
    )


def build_request(texts: list[str]) -> dict:
    """Build the Gemini generateContent payload for one batch."""
    return {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": build_prompt(texts)}],
            }
        ],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": _RESPONSE_SCHEMA,
            "temperature": 0,
            "maxOutputTokens": MAX_OUTPUT_TOKENS,
        },
    }


def generate_content(model: str, payload: dict, api_key: str) -> dict:
    """Patchable network boundary for one Gemini request."""
    return gemini_client.post_generate(model, payload, api_key, timeout=REQUEST_TIMEOUT)


def gemini_api_key() -> str:
    """Patchable API-key lookup with translation-specific messaging."""
    return gemini_client.api_key(purpose="dịch lời")


def _batch_items(items: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    batches: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    current_chars = 0
    for index, text in items:
        if current and (
            len(current) >= BATCH_MAX_LINES
            or current_chars + len(text) > BATCH_MAX_CHARS
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append((index, text))
        current_chars += len(text)
    if current:
        batches.append(current)
    return batches


def _parse_translations(raw: str, expected: int, batch_number: int) -> list[str]:
    stripped = str(raw or "").strip()
    if not stripped:
        raise TranslationError(
            f"Gemini trả về rỗng khi dịch lời (batch {batch_number}); chưa ghi đè bản dịch cũ."
        )
    try:
        parsed = json.loads(stripped, parse_int=float)
    except json.JSONDecodeError:
        parsed = None
        json_failed = True
    else:
        json_failed = False

    if not json_failed:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("translations"), list):
            raise TranslationError(
                "Gemini trả JSON sai định dạng khi dịch lời "
                f"(batch {batch_number}); cần object có mảng 'translations'. "
                "Chưa ghi đè bản dịch cũ."
            )
        values = parsed["translations"]
    else:
        # Fallback for models that ignore responseSchema/responseMimeType and
        # answer with one translated sentence per line.
        values = [line.strip() for line in stripped.splitlines() if line.strip()]

    if len(values) != expected:
        raise TranslationError(
            f"Gemini trả về {len(values)} câu nhưng cần đúng {expected} câu "
            f"(batch {batch_number}); chưa ghi đè bản dịch cũ."
        )
    translations: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise TranslationError(
                f"Gemini trả về bản dịch không phải chuỗi (batch {batch_number}); "
                "chưa ghi đè bản dịch cũ."
            )
        translations.append(" ".join(value.split()))
    return translations


def _request_batch(
    model: str,
    texts: list[str],
    api_key: str,
    batch_number: int,
    log: Callable[[str], Any] | None,
) -> list[str]:
    payload = build_request(texts)
    last_error: Exception | None = None
    for attempt in range(MAX_BATCH_ATTEMPTS):
        try:
            data = generate_content(model, payload, api_key)
            break
        except GeminiHTTPError as error:
            retryable = (
                bool(error.transient)
                or error.status == 429
                or (error.status is not None and error.status >= 500)
            )
            last_error = error
            if retryable and attempt + 1 < MAX_BATCH_ATTEMPTS:
                delay = error.retry_after if error.retry_after is not None else 0.5
                try:
                    delay = max(0.0, min(2.0, float(delay)))
                except (TypeError, ValueError):
                    delay = 0.5
                if log:
                    log(f"Gemini tạm lỗi khi dịch lời; thử lại batch {batch_number} sau {delay:.1f}s.")
                if delay > 0:
                    time.sleep(delay)
                continue
            raise TranslationError(str(error)) from error
        except DirectorError as error:
            raise TranslationError(str(error)) from error
        except requests.RequestException as error:
            last_error = error
            if attempt + 1 < MAX_BATCH_ATTEMPTS:
                if log:
                    log(f"Lỗi mạng khi dịch lời; thử lại batch {batch_number} sau 0.5s.")
                time.sleep(0.5)
                continue
            raise TranslationError(
                f"Không gọi được Gemini để dịch lời (batch {batch_number}): {error}"
            ) from error
        except Exception as error:
            raise TranslationError(
                f"Không gọi được Gemini để dịch lời (batch {batch_number}): {error}"
            ) from error
    else:  # pragma: no cover - loop always returns/raises
        raise TranslationError(str(last_error or "Không gọi được Gemini để dịch lời."))

    if not isinstance(data, dict):
        raise TranslationError(
            f"Gemini trả về dữ liệu không đúng định dạng khi dịch lời (batch {batch_number})."
        )
    try:
        raw = gemini_client.extract_text(data, "dịch lời")
    except DirectorError as error:
        raise TranslationError(str(error)) from error
    return _parse_translations(raw, len(texts), batch_number)


def translate_lines_english(
    texts: list[str],
    *,
    model: str = DEFAULT_GEMINI_MODEL,
    log=None,
) -> list[str]:
    """Dịch từng dòng lời Việt sang tiếng Anh; trả về đúng số dòng.

    The request is atomic: if any batch fails, raises :class:`TranslationError`
    and never returns a partial result.  Only text is sent to Gemini.
    """
    if not isinstance(texts, (list, tuple)):
        raise TranslationError("Danh sách câu cần dịch phải là một mảng chuỗi.")
    model_text = str(model or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    if model_text not in TEXT_MODELS:
        allowed = ", ".join(sorted(TEXT_MODELS))
        raise TranslationError(
            f"Model Gemini không hợp lệ để dịch lời: {model_text!r}. Chỉ chấp nhận: {allowed}."
        )
    if len(texts) == 0:
        return []
    raw_texts = ["" if item is None else str(item) for item in texts]
    if len(raw_texts) > MAX_LINES:
        raise TranslationError(
            f"Yêu cầu dịch quá giới hạn: tối đa {MAX_LINES} câu mỗi lần (nhận {len(raw_texts)} câu)."
        )
    total_chars = sum(len(text) for text in raw_texts)
    if total_chars > MAX_CHARS:
        raise TranslationError(
            f"Yêu cầu dịch quá giới hạn: tối đa {MAX_CHARS} ký tự mỗi lần (nhận {total_chars} ký tự)."
        )

    results = [""] * len(raw_texts)
    items: list[tuple[int, str]] = []
    for index, text in enumerate(raw_texts):
        cleaned = " ".join(text.split())
        if cleaned:
            items.append((index, cleaned))
    if not items:
        return results

    if log:
        log("Đang dịch lời tiếng Anh bằng Gemini (chỉ gửi text lời, không gửi audio).")
    api_key = gemini_api_key()
    batches = _batch_items(items)
    for batch_number, batch in enumerate(batches, start=1):
        batch_texts = [text for _index, text in batch]
        if log and len(batches) > 1:
            log(f"Đang dịch lời batch {batch_number}/{len(batches)} ({len(batch_texts)} câu).")
        translations = _request_batch(model_text, batch_texts, api_key, batch_number, log)
        for (index, _text), translation in zip(batch, translations):
            results[index] = translation
    return results
