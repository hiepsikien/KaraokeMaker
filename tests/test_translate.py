import json
import re
import unittest
from unittest.mock import patch

from karaoke import gemini_client, translate
from karaoke.director import DirectorError, GeminiHTTPError
from karaoke.gemini_client import TranslationError
from karaoke.gemini_models import DEFAULT_GEMINI_MODEL, TEXT_MODELS


def gemini_json_response(payload: dict) -> dict:
    return {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {"parts": [{"text": json.dumps(payload, ensure_ascii=False)}]},
            }
        ]
    }


def gemini_text_response(text: str) -> dict:
    return {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {"parts": [{"text": text}]},
            }
        ]
    }


def prompt_lines(prompt: str) -> list[str]:
    return re.findall(r"^\d+\. (.*)$", prompt, flags=re.MULTILINE)


class TranslateTests(unittest.TestCase):
    def test_text_models_exported(self):
        self.assertIn(DEFAULT_GEMINI_MODEL, TEXT_MODELS)

    def test_empty_texts_returns_empty_without_api_call(self):
        with patch("karaoke.translate.gemini_api_key") as key, patch(
            "karaoke.translate.generate_content"
        ) as generate:
            self.assertEqual(
                translate.translate_lines_english([], model=DEFAULT_GEMINI_MODEL), []
            )
        key.assert_not_called()
        generate.assert_not_called()

    def test_invalid_model_is_rejected_before_api(self):
        with patch("karaoke.translate.gemini_api_key") as key, patch(
            "karaoke.translate.generate_content"
        ) as generate:
            with self.assertRaises(TranslationError) as caught:
                translate.translate_lines_english(["xin chào"], model="not-a-model")
        key.assert_not_called()
        generate.assert_not_called()
        self.assertIn("không hợp lệ", str(caught.exception))

    def test_batches_by_line_count_and_preserves_order(self):
        calls: list[list[str]] = []

        def fake(model, payload, api_key):
            prompt = payload["contents"][0]["parts"][0]["text"]
            lines = prompt_lines(prompt)
            calls.append(lines)
            return gemini_json_response(
                {"translations": [f"EN:{line}" for line in lines]}
            )

        texts = [f"câu {index}" for index in range(95)]
        with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
            "karaoke.translate.generate_content", side_effect=fake
        ):
            result = translate.translate_lines_english(texts, log=lambda _m: None)
        self.assertEqual(len(result), 95)
        self.assertEqual(result[0], "EN:câu 0")
        self.assertEqual(result[-1], "EN:câu 94")
        self.assertEqual([len(batch) for batch in calls], [40, 40, 15])

    def test_batches_by_character_budget(self):
        calls: list[int] = []

        def fake(model, payload, api_key):
            lines = prompt_lines(payload["contents"][0]["parts"][0]["text"])
            calls.append(sum(len(line) for line in lines))
            return gemini_json_response({"translations": ["ok"] * len(lines)})

        texts = [("x" * 1000) for _ in range(15)]
        with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
            "karaoke.translate.generate_content", side_effect=fake
        ):
            result = translate.translate_lines_english(texts)
        self.assertEqual(result, ["ok"] * 15)
        self.assertTrue(all(total <= translate.BATCH_MAX_CHARS for total in calls))
        self.assertGreater(len(calls), 1)

    def test_atomic_failure_raises_and_never_returns_partial(self):
        calls = {"count": 0}

        def fake(model, payload, api_key):
            calls["count"] += 1
            if calls["count"] == 1:
                lines = prompt_lines(payload["contents"][0]["parts"][0]["text"])
                return gemini_json_response({"translations": ["ok"] * len(lines)})
            raise GeminiHTTPError("Gemini tạm lỗi (503).", status=503, transient=True)

        texts = [f"câu {index}" for index in range(50)]
        with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
            "karaoke.translate.generate_content", side_effect=fake
        ), patch("karaoke.translate.time.sleep"):
            with self.assertRaises(TranslationError) as caught:
                translate.translate_lines_english(texts)
        self.assertEqual(calls["count"], 3)  # batch 1 once, batch 2 retried once
        self.assertIn("503", str(caught.exception))

    def test_transient_failure_is_retried_once(self):
        calls = {"count": 0}

        def fake(model, payload, api_key):
            calls["count"] += 1
            if calls["count"] == 1:
                raise GeminiHTTPError("Gemini tạm lỗi (429).", status=429, transient=True)
            return gemini_json_response({"translations": ["hello"]})

        with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
            "karaoke.translate.generate_content", side_effect=fake
        ), patch("karaoke.translate.time.sleep"), patch("builtins.print"):
            result = translate.translate_lines_english(["xin chào"])
        self.assertEqual(result, ["hello"])
        self.assertEqual(calls["count"], 2)

    def test_non_transient_error_is_not_retried(self):
        calls = {"count": 0}

        def fake(model, payload, api_key):
            calls["count"] += 1
            raise GeminiHTTPError("Gemini trả lỗi 400.", status=400, transient=False)

        with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
            "karaoke.translate.generate_content", side_effect=fake
        ):
            with self.assertRaises(TranslationError):
                translate.translate_lines_english(["xin chào"])
        self.assertEqual(calls["count"], 1)

    def test_plain_text_fallback_splits_lines(self):
        def fake(model, payload, api_key):
            return gemini_text_response("Hello\n\n  World  \n")

        with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
            "karaoke.translate.generate_content", side_effect=fake
        ):
            result = translate.translate_lines_english(["xin chào", "thế giới"])
        self.assertEqual(result, ["Hello", "World"])

    def test_json_and_plain_text_wrong_count_raise(self):
        for response in (
            gemini_json_response({"translations": ["only one"]}),
            gemini_text_response("only one\n"),
            gemini_json_response({"translation": ["wrong key"]}),
        ):
            with self.subTest(response=response):
                with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
                    "karaoke.translate.generate_content", return_value=response
                ):
                    with self.assertRaises(TranslationError) as caught:
                        translate.translate_lines_english(["a", "b"])
                self.assertIn("ghi đè", str(caught.exception))

    def test_request_shape_and_prompt_rules(self):
        seen = {}

        def fake(model, payload, api_key):
            seen["model"] = model
            seen["payload"] = payload
            return gemini_json_response({"translations": ["French cannons in Nam Kỳ!"]})

        with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
            "karaoke.translate.generate_content", side_effect=fake
        ):
            translate.translate_lines_english(["Đạn pháo Pháp đã nổ ở Nam Kỳ!"])
        self.assertEqual(seen["model"], DEFAULT_GEMINI_MODEL)
        config = seen["payload"]["generationConfig"]
        self.assertEqual(config["temperature"], 0)
        self.assertEqual(config["responseMimeType"], "application/json")
        self.assertIn("translations", config["responseSchema"]["properties"])
        self.assertGreaterEqual(config["maxOutputTokens"], 8192)
        prompt = seen["payload"]["contents"][0]["parts"][0]["text"]
        self.assertIn("1. Đạn pháo Pháp đã nổ ở Nam Kỳ!", prompt)
        self.assertIn("Giữ nguyên tên riêng", prompt)
        self.assertIn("Không thêm chú thích", prompt)
        parts = seen["payload"]["contents"][0]["parts"]
        self.assertFalse(any("inline_data" in part for part in parts))

    def test_limits_reject_too_many_lines_and_chars(self):
        with patch("karaoke.translate.gemini_api_key") as key, patch(
            "karaoke.translate.generate_content"
        ) as generate:
            with self.assertRaises(TranslationError):
                translate.translate_lines_english(["a"] * (translate.MAX_LINES + 1))
            with self.assertRaises(TranslationError):
                translate.translate_lines_english(["a" * 100] * 201)
            with self.assertRaises(TranslationError):
                translate.translate_lines_english(["x" * 1000] * 21)
        key.assert_not_called()
        generate.assert_not_called()

    def test_missing_key_error_mentions_translation_not_image(self):
        with patch(
            "karaoke.director._api_key",
            side_effect=DirectorError(
                "Chưa có GEMINI_API_KEY. ... trước khi phân tích ảnh (xem .env.example)."
            ),
        ):
            with self.assertRaises(TranslationError) as caught:
                gemini_client.api_key(purpose="dịch lời")
        message = str(caught.exception)
        self.assertIn("GEMINI_API_KEY", message)
        self.assertIn("dịch lời", message)
        self.assertNotIn("phân tích ảnh", message)

    def test_missing_key_through_translate_has_context(self):
        with patch(
            "karaoke.director._api_key",
            side_effect=DirectorError("... trước khi phân tích ảnh ..."),
        ):
            with self.assertRaises(TranslationError) as caught:
                translate.translate_lines_english(["xin chào"])
        self.assertIn("dịch lời", str(caught.exception))
        self.assertNotIn("phân tích ảnh", str(caught.exception))

    def test_blank_entries_are_preserved_without_api_call(self):
        calls = []

        def fake(model, payload, api_key):
            lines = prompt_lines(payload["contents"][0]["parts"][0]["text"])
            calls.append(lines)
            return gemini_json_response({"translations": ["Hello"] * len(lines)})

        with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
            "karaoke.translate.generate_content", side_effect=fake
        ):
            result = translate.translate_lines_english(["xin chào", "   ", "tạm biệt"])
        self.assertEqual(result, ["Hello", "", "Hello"])
        self.assertEqual(calls, [["xin chào", "tạm biệt"]])

    def test_log_mentions_text_only_privacy(self):
        logs: list[str] = []

        def fake(model, payload, api_key):
            return gemini_json_response({"translations": ["Hello"]})

        with patch("karaoke.translate.gemini_api_key", return_value="key"), patch(
            "karaoke.translate.generate_content", side_effect=fake
        ):
            translate.translate_lines_english(["xin chào"], log=logs.append)
        self.assertTrue(any("không gửi audio" in line for line in logs), logs)
        self.assertIn("PRIVACY_NOTE", dir(translate))


class FakeResponse:
    def __init__(self, status: int, payload: dict):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)
        self.headers = {}

    def json(self):
        return self._payload


class GeminiClientTests(unittest.TestCase):
    def test_post_generate_drops_schema_on_400_fallback(self):
        seen_bodies: list[dict] = []

        def fake_post(url, headers, json, timeout):
            seen_bodies.append(json)
            if len(seen_bodies) == 1:
                return FakeResponse(400, {"error": {"message": "responseSchema unsupported"}})
            return FakeResponse(
                200,
                {
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {"parts": [{"text": '{"translations": ["Hello"]}'}]},
                        }
                    ]
                },
            )

        from karaoke import director

        payload = translate.build_request(["xin chào"])
        with patch("karaoke.director.requests.post", side_effect=fake_post):
            data = gemini_client.post_generate("gemini-3.8-flash", payload, "key", timeout=60)
        self.assertEqual(len(seen_bodies), 2)
        self.assertIn("responseSchema", seen_bodies[0]["generationConfig"])
        self.assertNotIn("responseSchema", seen_bodies[1]["generationConfig"])
        self.assertIn("translations", gemini_client.extract_text(data, "dịch lời"))

    def test_blocked_payload_message_uses_translation_context(self):
        blocked = {
            "promptFeedback": {"blockReason": "SAFETY"},
            "candidates": [],
        }
        with self.assertRaises(TranslationError) as caught:
            gemini_client.extract_text(blocked, "dịch lời")
        self.assertIn("Gemini chặn nội dung", str(caught.exception))
        self.assertNotIn("ảnh", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
