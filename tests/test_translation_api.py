from __future__ import annotations

import contextlib
import json
import shutil
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient
from PIL import Image

from karaoke import server
from karaoke.access import clear_grants, grant
from karaoke.align import _carry_line, carry_translations
from karaoke.gemini_models import DEFAULT_GEMINI_MODEL
from karaoke.media import normalize_translation_text
from karaoke.pipeline import (
    load_timing_file,
    normalize_edited_lines,
    render_job,
    resolve_export_names,
    save_timing_file,
    unique_export_names,
)
from karaoke.project import load_project, project_from_fields, save_project


@contextlib.contextmanager
def fake_module(name: str, **attributes):
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    with mock.patch.dict(sys.modules, {name: module}):
        yield module


class ImmediateThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}

    def start(self):
        if self.target is not None:
            self.target(*self.args, **self.kwargs)


def _word(text: str, start: float = 0.0, end: float = 1.0) -> list[dict]:
    return [{"text": text, "start": start, "end": end}]


def _line(text: str, start: float = 0.0, end: float = 1.0, **meta) -> dict:
    item = {"text": text, "start": start, "end": end, "words": _word(text, start, end)}
    item.update(meta)
    return item


class TranslationNormalizationTests(unittest.TestCase):
    def test_normalize_translation_text_collapses_newlines_and_clamps(self) -> None:
        self.assertEqual(
            normalize_translation_text("  Hello\n\tworld  "),
            "Hello world",
        )
        self.assertEqual(normalize_translation_text(None), "")
        self.assertEqual(normalize_translation_text(123), "123")
        self.assertEqual(len(normalize_translation_text("x" * 800)), 600)

    def test_normalize_edited_lines_and_timing_keep_clean_translation(self) -> None:
        lines = [
            _line(
                "một",
                translation_en="  First\n line\twith   spaces  ",
                kind="nlv",
                label="chant",
            ),
            _line("hai", translation_en="   "),
        ]
        cleaned = normalize_edited_lines(lines)
        self.assertEqual(cleaned[0]["translation_en"], "First line with spaces")
        self.assertEqual(cleaned[0]["kind"], "nlv")
        self.assertEqual(cleaned[0]["label"], "chant")
        self.assertFalse(cleaned[1].get("translation_en"))

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            grant(root)
            try:
                path = save_timing_file(root / "timing.json", cleaned)
                payload = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(
                    payload[0]["translation_en"], "First line with spaces"
                )
                reloaded = load_timing_file(path)
                self.assertEqual(
                    reloaded[0]["translation_en"], "First line with spaces"
                )
            finally:
                clear_grants()

    def test_project_save_load_keeps_translation(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            grant(root)
            try:
                project = project_from_fields(
                    {"title": "Dịch", "artist": "A", "output_dir": str(root)},
                    lines=[_line("một", translation_en="  One\nline ")],
                    status="aligned",
                )
                path = save_project(root / "Dịch.karaoke.json", project)
                loaded, _ = load_project(path)
                self.assertEqual(loaded["lines"][0]["translation_en"], "One line")
                public = load_project(path)[0]
                self.assertEqual(public["lines"][0]["translation_en"], "One line")
            finally:
                clear_grants()


class AlignmentMetaTests(unittest.TestCase):
    def test_carry_line_preserves_all_meta(self) -> None:
        source = {
            "text": "một hai",
            "start": 0,
            "end": 2,
            "words": [],
            "translation_en": "one two",
            "kind": "nlv",
            "label": "chant",
            "status": "matched",
            "confidence": 0.9,
            "reference_index": 3,
            "chapter_id": "ch01",
            "chapter_start": True,
        }
        carried = _carry_line(source, _word("một hai", 0.2, 1.5))
        self.assertEqual(carried["translation_en"], "one two")
        self.assertEqual(carried["kind"], "nlv")
        self.assertEqual(carried["label"], "chant")
        self.assertEqual(carried["status"], "matched")
        self.assertEqual(carried["confidence"], 0.9)
        self.assertEqual(carried["reference_index"], 3)
        self.assertEqual(carried["chapter_id"], "ch01")
        self.assertTrue(carried["chapter_start"])
        self.assertEqual(carried["start"], 0.2)

    def test_carry_translations_matches_folded_text_and_occurrences(self) -> None:
        old_lines = [
            _line("Bình Ngô đại cáo!", translation_en="Great Proclamation"),
            _line("Lặp lại", translation_en="Again one"),
            _line("Lặp lại", translation_en="Again two"),
        ]
        new_lines = [
            _line("binh ngo dai cao", kind="matched"),
            _line("Lặp lại", label="keep"),
            _line("Lặp lại"),
            _line("Câu hoàn toàn mới", kind="new"),
        ]
        carried = carry_translations(old_lines, new_lines)
        self.assertEqual(carried[0]["translation_en"], "Great Proclamation")
        self.assertEqual(carried[1]["translation_en"], "Again one")
        self.assertEqual(carried[1]["label"], "keep")
        self.assertEqual(carried[2]["translation_en"], "Again two")
        self.assertNotIn("translation_en", carried[3])
        self.assertEqual(carried[3]["kind"], "new")
        self.assertEqual(new_lines[0].get("translation_en"), None)


class RealignTranslationTests(unittest.TestCase):
    def test_realign_carries_translations_before_saving_project(self) -> None:
        base = Path(tempfile.mkdtemp(prefix="realign-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        self.addCleanup(clear_grants)
        grant(base)
        job_id = "realign-translation-test"
        old_lines = [
            _line("Bình Ngô đại cáo", translation_en="Great Proclamation"),
            _line("Lặp lại", translation_en="Again one", label="a"),
            _line("Lặp lại", translation_en="Again two", label="b"),
        ]
        new_lines = [
            _line("binh ngo dai cao", 1.0, 2.0),
            _line("Lặp lại", 2.0, 3.0),
            _line("Lặp lại", 3.0, 4.0),
            _line("Câu mới", 4.0, 5.0),
        ]
        record = {
            "id": job_id,
            "status": "editing",
            "created": 100.0,
            "started": 100.0,
            "log": [],
            "error": "",
            "outputs": None,
            "lines": old_lines,
            "duration": 0.0,
            "prepared": {
                "title": "Realign Test",
                "artist": "Test",
                "output_dir": str(base),
                "project_path": str(base / "Realign Test.karaoke.json"),
                "vocal_audio": str(base / "vocal.wav"),
            },
            "project": None,
            "background": {},
        }
        with server._lock:
            server._jobs[job_id] = record
        try:
            with (
                mock.patch.object(server, "align_job", return_value=new_lines),
                mock.patch.object(
                    server, "threading", SimpleNamespace(Thread=ImmediateThread)
                ),
            ):
                server.realign_job(
                    job_id,
                    server.AlignRequest(model_name="small", device="cpu"),
                )
            self.assertEqual(record["status"], "editing")
            self.assertEqual(record["lines"][0]["translation_en"], "Great Proclamation")
            self.assertEqual(record["lines"][1]["translation_en"], "Again one")
            self.assertEqual(record["lines"][2]["translation_en"], "Again two")
            self.assertFalse(record["lines"][3].get("translation_en"))
            project_path = Path(record["prepared"]["project_path"])
            self.assertTrue(project_path.is_file())
            saved, _ = load_project(project_path)
            self.assertEqual(saved["lines"][0]["translation_en"], "Great Proclamation")
            self.assertEqual(saved["lines"][1]["translation_en"], "Again one")
            self.assertEqual(saved["lines"][2]["translation_en"], "Again two")
            self.assertFalse(saved["lines"][3].get("translation_en"))
        finally:
            with server._lock:
                server._jobs.pop(job_id, None)


class JobApiTranslationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="job-api-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.addCleanup(clear_grants)
        grant(self.base)
        self.client = TestClient(server.app)
        self.job_id = "job-api-translation"
        record = {
            "id": self.job_id,
            "status": "editing",
            "created": 100.0,
            "started": 100.0,
            "log": [],
            "error": "",
            "outputs": None,
            "lines": [],
            "duration": 0.0,
            "prepared": {
                "title": "Job API",
                "artist": "Test",
                "output_dir": str(self.base),
                "project_path": str(self.base / "Job API.karaoke.json"),
            },
            "project": None,
            "background": {},
        }
        with server._lock:
            server._jobs[self.job_id] = record
        self.record = record

    def tearDown(self) -> None:
        with server._lock:
            server._jobs.pop(self.job_id, None)

    def test_timing_endpoint_keeps_and_normalizes_translation_en(self) -> None:
        response = self.client.post(
            f"/api/jobs/{self.job_id}/timing",
            json={
                "lines": [
                    {
                        "text": "một",
                        "start": 0,
                        "end": 1,
                        "translation_en": "  One\n line  ",
                        "words": [{"text": "một", "start": 0, "end": 1}],
                    }
                ]
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        project_path = Path(response.json()["path"])
        saved = json.loads(project_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["lines"][0]["translation_en"], "One line")
        timing_path = Path(response.json()["timing"])
        timing = json.loads(timing_path.read_text(encoding="utf-8"))
        self.assertEqual(timing[0]["translation_en"], "One line")
        self.assertEqual(self.record["lines"][0]["translation_en"], "One line")

    def test_timing_endpoint_preserves_line_meta(self) -> None:
        meta = {
            "kind": "nlv",
            "label": "chant",
            "status": "matched",
            "confidence": 0.85,
            "text_similarity": 0.9,
            "reference_index": 4,
            "heard_text": "một hai",
            "occurrence": 2,
            "supplemented": True,
            "repeated": False,
            "chapter_id": "ch02",
            "chapter_start": True,
            "uncertain": True,
        }
        line = {
            "text": "một hai",
            "start": 0,
            "end": 1,
            "translation_en": "One two",
            "words": [
                {"text": "một", "start": 0, "end": 0.5},
                {"text": "hai", "start": 0.5, "end": 1},
            ],
            **meta,
        }
        response = self.client.post(
            f"/api/jobs/{self.job_id}/timing", json={"lines": [line]}
        )
        self.assertEqual(response.status_code, 200, response.text)
        saved = json.loads(Path(response.json()["path"]).read_text(encoding="utf-8"))
        stored = saved["lines"][0]
        for key, value in meta.items():
            self.assertEqual(stored.get(key), value, key)
        self.assertEqual(stored["translation_en"], "One two")

    def test_render_endpoint_keeps_translation_en_through_line_in(self) -> None:
        captured: dict = {}

        def fake_render(prepared, lines, log, **kwargs):
            captured["lines"] = lines
            return {
                "directory": str(self.base),
                "vocal": str(self.base / "v.mp4"),
                "instrumental": str(self.base / "i.mp4"),
                "format": "mp4",
            }

        with (
            mock.patch.object(server, "render_job", side_effect=fake_render),
            mock.patch.object(
                server, "threading", SimpleNamespace(Thread=ImmediateThread)
            ),
        ):
            response = self.client.post(
                f"/api/jobs/{self.job_id}/render",
                json={
                    "lines": [
                        {
                            "text": "một",
                            "start": 0,
                            "end": 1,
                            "translation_en": "  One\n line  ",
                            "words": [{"text": "một", "start": 0, "end": 1}],
                        }
                    ]
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(captured["lines"][0]["translation_en"], "  One\n line  ")
        self.assertEqual(self.record["lines"][0]["translation_en"], "  One\n line  ")
        self.assertEqual(self.record["status"], "done")


class RenderJobSrtTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="render-srt-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.addCleanup(clear_grants)
        grant(self.base)

    def _prepare(self, subdir: str, *, lines: list[dict]) -> tuple[dict, Path]:
        root = self.base / subdir
        root.mkdir(parents=True, exist_ok=True)
        grant(root)
        for name in ("gốc.wav", "đệm.wav"):
            (root / name).write_bytes(b"not-audio")
        image = root / "ảnh.png"
        Image.new("RGB", (32, 18), (10, 20, 30)).save(image)
        prepared = {
            "title": "Bài Dịch",
            "artist": "Ai đó",
            "cover_line": "",
            "original_audio": str(root / "gốc.wav"),
            "instrumental_audio": str(root / "đệm.wav"),
            "vocal_audio": str(root / "gốc.wav"),
            "cover_image": str(image),
            "background_images": [str(image)],
            "output_dir": str(root),
            "cover_duration": 3.5,
            "image_duration": 8.0,
            "output_profile": "landscape_1080p",
            "project_path": str(root / "Bài Dịch.karaoke.json"),
        }
        return prepared, root

    def _result(self, root: Path):
        background = SimpleNamespace(
            path=root / "background.mp4",
            total_frames=300,
            fps=30,
            to_project=lambda: {"hash": "bg"},
        )
        return SimpleNamespace(
            vocal=root / "v.mp4",
            instrumental=root / "i.mp4",
            background=background,
        )

    def test_render_job_writes_srt_with_cover_offset_and_max_end(self) -> None:
        lines = [_line("một", translation_en="  One\n line ")]
        prepared, root = self._prepare("co-srt", lines=lines)
        srt_mock = mock.Mock(side_effect=lambda path, lines, **kwargs: path)
        with (
            mock.patch("karaoke.pipeline.render_videos", return_value=self._result(root)),
            fake_module("karaoke.srt", write_english_srt=srt_mock),
        ):
            outputs = render_job(prepared, lines, lambda _message: None)
        self.assertIn("srt", outputs)
        self.assertTrue(outputs["srt"].endswith(".en.srt"))
        srt_mock.assert_called_once()
        args, kwargs = srt_mock.call_args
        self.assertEqual(args[1][0]["translation_en"], "One line")
        self.assertAlmostEqual(kwargs["offset"], 3.5)
        self.assertAlmostEqual(kwargs["max_end"], 10.0)
        saved, _ = load_project(Path(outputs["project"]))
        self.assertEqual(saved["lines"][0]["translation_en"], "One line")
        self.assertEqual(saved["outputs"]["srt"], outputs["srt"])

    def test_render_job_srt_offset_uses_actual_background_cover_frames(self) -> None:
        lines = [_line("một", translation_en="One")]
        prepared, root = self._prepare("odd-cover", lines=lines)
        prepared["cover_duration"] = 0.51
        background = SimpleNamespace(
            path=root / "background.mp4",
            total_frames=300,
            cover_frames=16,
            fps=30,
            to_project=lambda: {"hash": "bg"},
        )
        result = SimpleNamespace(
            vocal=root / "v.mp4",
            instrumental=root / "i.mp4",
            background=background,
        )
        srt_mock = mock.Mock(side_effect=lambda path, lines, **kwargs: path)
        with (
            mock.patch("karaoke.pipeline.render_videos", return_value=result),
            fake_module("karaoke.srt", write_english_srt=srt_mock),
        ):
            render_job(prepared, lines, lambda _message: None)
        _args, kwargs = srt_mock.call_args
        self.assertAlmostEqual(kwargs["offset"], 16.0 / 30.0)
        self.assertAlmostEqual(kwargs["max_end"], 10.0)

    def test_render_job_skips_srt_without_translation(self) -> None:
        lines = [_line("một")]
        prepared, root = self._prepare("no-srt", lines=lines)
        srt_mock = mock.Mock()
        with (
            mock.patch("karaoke.pipeline.render_videos", return_value=self._result(root)),
            fake_module("karaoke.srt", write_english_srt=srt_mock),
        ):
            outputs = render_job(prepared, lines, lambda _message: None)
        self.assertNotIn("srt", outputs)
        srt_mock.assert_not_called()

    def test_render_job_does_not_fail_when_srt_write_errors(self) -> None:
        lines = [_line("một", translation_en="One")]
        prepared, root = self._prepare("srt-error", lines=lines)
        srt_mock = mock.Mock(side_effect=OSError("disk full"))
        logs: list[str] = []
        with (
            mock.patch("karaoke.pipeline.render_videos", return_value=self._result(root)),
            fake_module("karaoke.srt", write_english_srt=srt_mock),
        ):
            outputs = render_job(prepared, lines, logs.append)
        self.assertIn("vocal", outputs)
        self.assertIn("instrumental", outputs)
        self.assertNotIn("srt", outputs)
        self.assertTrue(any(".srt" in item for item in logs))


class ExportNamingTests(unittest.TestCase):
    def test_srt_name_avoids_existing_subtitle_and_profile_collisions(self) -> None:
        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 20, 15, 30, 0, tzinfo=tz or timezone.utc)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with mock.patch("karaoke.pipeline.datetime", FixedDateTime):
                names = resolve_export_names(root, "Bài", "mp4", "landscape_1080p")
                self.assertEqual(names["srt_name"], "Bài 20261220-153000.en.srt")
                self.assertTrue(names["vocal"].endswith(" (có giọng) 20261220-153000.mp4"))
                # Existing subtitle alone forces a new suffix.
                (root / names["srt_name"]).write_text("old", encoding="utf-8")
                next_names = resolve_export_names(root, "Bài", "mp4", "landscape_1080p")
                self.assertEqual(
                    next_names["srt_name"], "Bài 20261220-153000-2.en.srt"
                )
                self.assertIn("20261220-153000-2", next_names["vocal"])

                portrait = resolve_export_names(root, "Bài", "mp4", "portrait_1080x1920")
                square = resolve_export_names(root, "Bài", "mp4", "square_1080")
                self.assertNotEqual(portrait["vocal"], square["vocal"])
                self.assertNotEqual(portrait["srt_name"], square["srt_name"])
                vocal, instrumental = unique_export_names(root, "Bài", "mp4")
                self.assertNotEqual(vocal, instrumental)

            single = resolve_export_names(
                root, "Bài", "mp4", "landscape_1080p", single_output=True
            )
            self.assertTrue(single["single"].startswith("Bài "))
            self.assertTrue(single["srt_name"].endswith(".en.srt"))


class TranslateEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(server.app)

    def test_rejects_model_outside_allowlist(self) -> None:
        translate = mock.Mock(return_value=["A"])
        with fake_module(
            "karaoke.translate", translate_lines_english=translate
        ):
            response = self.client.post(
                "/api/translate/lines",
                json={"texts": ["một"], "model": "model-la-không-cho-phép"},
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Model", response.json()["detail"])
        translate.assert_not_called()

    def test_validates_request_limits(self) -> None:
        with fake_module("karaoke.translate", translate_lines_english=mock.Mock()):
            too_many = self.client.post(
                "/api/translate/lines",
                json={"texts": ["x"] * 201, "model": ""},
            )
            too_long = self.client.post(
                "/api/translate/lines",
                json={"texts": ["x" * 20001], "model": ""},
            )
        self.assertEqual(too_many.status_code, 400)
        self.assertEqual(too_long.status_code, 400)
        self.assertIn("200", too_many.json()["detail"])

    def test_empty_texts_returns_empty_list(self) -> None:
        translate = mock.Mock(return_value=[])
        with fake_module(
            "karaoke.translate", translate_lines_english=translate
        ):
            response = self.client.post(
                "/api/translate/lines", json={"texts": [], "model": ""}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"translations": []})
        translate.assert_not_called()

    def test_translates_with_default_model(self) -> None:
        translate = mock.Mock(return_value=["Hello", "World"])
        with fake_module(
            "karaoke.translate", translate_lines_english=translate
        ):
            response = self.client.post(
                "/api/translate/lines",
                json={"texts": ["Xin chào", "Thế giới"], "model": ""},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"translations": ["Hello", "World"]}
        )
        translate.assert_called_once_with(
            ["Xin chào", "Thế giới"], model=DEFAULT_GEMINI_MODEL
        )

    def test_translate_error_is_sanitized_vietnamese(self) -> None:
        translate = mock.Mock(side_effect=RuntimeError("secret stack detail 42"))
        with (
            mock.patch.object(server.traceback, "print_exc"),
            fake_module("karaoke.translate", translate_lines_english=translate),
        ):
            response = self.client.post(
                "/api/translate/lines",
                json={"texts": ["một"], "model": ""},
            )
        self.assertEqual(response.status_code, 502)
        detail = response.json()["detail"]
        self.assertIn("dịch", detail.lower())
        self.assertNotIn("secret", detail)
        self.assertNotIn("42", detail)

    def test_wrong_translation_count_is_rejected(self) -> None:
        translate = mock.Mock(return_value=["Only one"])
        with fake_module(
            "karaoke.translate", translate_lines_english=translate
        ):
            response = self.client.post(
                "/api/translate/lines",
                json={"texts": ["một", "hai"], "model": ""},
            )
        self.assertEqual(response.status_code, 502)
        self.assertIn("dịch", response.json()["detail"].lower())


class SuiteApiLyricsFlagTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="suite-api-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.addCleanup(clear_grants)
        grant(self.base)
        self.client = TestClient(server.app)

    def test_chapter_info_refresh_reads_latest_lines_and_translations(self) -> None:
        image = self.base / "first.png"
        Image.new("RGB", (32, 18), (1, 2, 3)).save(image)
        first = project_from_fields(
            {
                "kind": "chapter",
                "title": "Chương cũ",
                "artist": "Test",
                "output_dir": str(self.base),
                "cover_image": str(image),
                "background_images": [str(image)],
            },
            lines=[_line("một", translation_en="One"), _line("hai")],
            status="aligned",
        )
        path = save_project(self.base / "Chapter.karaoke.json", first)
        info = self.client.post(
            "/api/suites/chapter-info", json={"path": str(path)}
        )
        self.assertEqual(info.status_code, 200, info.text)
        self.assertEqual(info.json()["line_count"], 2)
        self.assertEqual(info.json()["translated_count"], 1)

        image2 = self.base / "second.png"
        Image.new("RGB", (32, 18), (4, 5, 6)).save(image2)
        second = project_from_fields(
            {
                "kind": "chapter",
                "title": "Chương mới",
                "artist": "Test",
                "output_dir": str(self.base),
                "cover_image": str(image2),
                "background_images": [str(image2)],
            },
            lines=[
                _line("một", translation_en="One"),
                _line("hai", translation_en="Two"),
                _line("ba"),
            ],
            status="aligned",
        )
        save_project(path, second)
        refreshed = self.client.post(
            "/api/suites/chapter-info", json={"path": str(path)}
        )
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        data = refreshed.json()
        self.assertEqual(data["line_count"], 3)
        self.assertEqual(data["translated_count"], 2)
        self.assertEqual(data["title"], "Chương mới")
        self.assertEqual(data["background_images"], [str(image2)])

    def test_create_and_save_keep_has_lyrics_and_derive_instrumental_only(self) -> None:
        image = self.base / "img.png"
        Image.new("RGB", (32, 18), (1, 2, 3)).save(image)
        response = self.client.post(
            "/api/suites",
            json={
                "title": "Suite API",
                "artist": "Test",
                "output_dir": str(self.base),
                "cover_image": str(image),
                "instrumental_only": True,
                "chapters": [
                    {
                        "id": "ch01",
                        "label": "Chương 1",
                        "image": str(image),
                        "has_lyrics": True,
                        "project": str(self.base / "chapter.karaoke.json"),
                    },
                    {
                        "id": "ch02",
                        "label": "Chương 2",
                        "image": str(image),
                        "has_lyrics": False,
                        "audio": str(self.base / "audio.wav"),
                        "project": str(self.base / "chapter.karaoke.json"),
                    },
                ],
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        created = response.json()
        self.assertFalse(created["instrumental_only"])
        self.assertEqual(
            [chapter["has_lyrics"] for chapter in created["chapters"]],
            [True, False],
        )
        suite_path = Path(created["path"])
        saved, _ = load_project(suite_path)
        self.assertEqual(
            [chapter["has_lyrics"] for chapter in saved["chapters"]],
            [True, False],
        )

        response = self.client.post(
            "/api/suites/save",
            json={
                "project_path": str(suite_path),
                "title": "Suite API",
                "output_dir": str(self.base),
                "chapters": [
                    {
                        "id": "ch01",
                        "label": "Chương 1",
                        "image": str(image),
                        "has_lyrics": False,
                        "audio": str(self.base / "audio.wav"),
                        "project": str(self.base / "chapter.karaoke.json"),
                    }
                ],
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()
        self.assertTrue(updated["instrumental_only"])
        self.assertEqual(updated["chapters"][0]["has_lyrics"], False)
        self.assertEqual(updated["chapters"][0]["project"], str(self.base / "chapter.karaoke.json"))


if __name__ == "__main__":
    unittest.main()
