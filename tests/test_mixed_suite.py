from __future__ import annotations

import contextlib
import json
import shutil
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from karaoke.access import clear_grants, grant
from karaoke.errors import JobError
from karaoke.project import (
    _chapters_list,
    _normalize_chapter,
    load_project,
    project_from_fields,
    public_project,
    save_project,
)
from karaoke.suite import (
    _audio_hash,
    _concat_audio,
    _concat_track,
    _seamless_boundaries,
    compile_suite,
    load_suite,
    render_suite_job,
    validate_suite,
)


def _wav(path: Path, seconds: float = 2.0) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(b"\x00\x00" * 2 * int(48000 * seconds))


def _image(path: Path, color: tuple[int, int, int]) -> None:
    Image.new("RGB", (320, 180), color).save(path)


@contextlib.contextmanager
def fake_srt_module(module_mock):
    """Patch ``karaoke.srt.write_english_srt`` even before Agent B creates the file."""
    fake = types.ModuleType("karaoke.srt")
    fake.write_english_srt = module_mock
    with mock.patch.dict(sys.modules, {"karaoke.srt": fake}):
        yield fake


def _chapter_project(base: Path, index: int = 1, *, title: str = "Chương", translation: str = "") -> tuple[Path, Path, Path, Path]:
    original = base / f"ch{index}.wav"
    instrumental = base / f"ch{index}-inst.wav"
    image = base / f"ch{index}.png"
    _wav(original, 2.0)
    _wav(instrumental, 2.0)
    _image(image, (20 * index, 30, 40))
    line = {
        "text": f"Câu {index}",
        "start": 0.4,
        "end": 1.2,
        "words": [{"text": f"Câu {index}", "start": 0.4, "end": 1.2}],
    }
    if translation:
        line["translation_en"] = translation
    project = project_from_fields(
        {
            "kind": "chapter",
            "title": title,
            "artist": "Test",
            "original_audio": str(original),
            "vocal_audio": str(original),
            "instrumental_audio": str(instrumental),
            "cover_image": str(image),
            "background_images": [str(image)],
            "output_dir": str(base),
            "output_profile": "landscape_1080p",
            "cover_duration": 1.0,
            "image_duration": 8.0,
        },
        lines=[line],
        status="aligned",
    )
    path = base / f"chapter{index}.karaoke.json"
    save_project(path, project)
    return path, original, instrumental, image


def _mixed_suite(base: Path, *, gap: float = 0.5, with_translation: bool = False) -> tuple[dict, Path, Path, Path]:
    chapter_path, _original, _instrumental, chapter_image = _chapter_project(
        base,
        1,
        title="Bài có lời",
        translation="Line one" if with_translation else "",
    )
    interlude_audio = base / "interlude.wav"
    interlude_image = base / "interlude.png"
    _wav(interlude_audio, 2.0)
    _image(interlude_image, (90, 90, 90))
    # A stale audio path on the lyrics chapter and a stale project on the
    # instrumental chapter must both be ignored.
    stale_audio = base / "stale.wav"
    _wav(stale_audio, 5.0)
    suite = project_from_fields(
        {
            "kind": "suite",
            "title": "Mixed Suite",
            "artist": "Test",
            "cover_image": str(chapter_image),
            "output_dir": str(base),
            "output_profile": "landscape_1080p",
            "cover_duration": 1.0,
            "chapter_gap": gap,
            "chapter_card": {"collapse_after": 1.0},
            "chapters": [
                {
                    "id": "ch01",
                    "label": "Chương 1",
                    "title": "Bài có lời",
                    "image": str(chapter_image),
                    "has_lyrics": True,
                    "project": str(chapter_path),
                    "audio": str(stale_audio),
                },
                {
                    "id": "ch02",
                    "label": "Chương 2",
                    "title": "Khúc dạo",
                    "image": str(interlude_image),
                    "has_lyrics": False,
                    "project": str(chapter_path),
                    "audio": str(interlude_audio),
                },
            ],
        },
        status="draft",
    )
    suite_path = base / "Mixed Suite.karaoke.json"
    save_project(suite_path, suite)
    return suite, suite_path, interlude_audio, interlude_image


class SuiteMigrationTests(unittest.TestCase):
    def test_legacy_instrumental_only_wins_even_with_stray_project(self) -> None:
        chapter = _normalize_chapter(
            {"id": "ch01", "project": "/tmp/x.karaoke.json", "audio": "/tmp/a.wav"},
            legacy_instrumental_only=True,
        )
        self.assertFalse(chapter["has_lyrics"])
        chapters = _chapters_list(
            [{"id": "ch01", "project": "/tmp/x.karaoke.json"}],
            legacy_instrumental_only=True,
        )
        self.assertFalse(chapters[0]["has_lyrics"])

    def test_legacy_karaoke_infers_from_project(self) -> None:
        with_project = _normalize_chapter(
            {"id": "ch01", "project": "/tmp/x.karaoke.json"},
            legacy_instrumental_only=False,
        )
        without_project = _normalize_chapter(
            {"id": "ch02", "audio": "/tmp/a.wav"},
            legacy_instrumental_only=False,
        )
        self.assertTrue(with_project["has_lyrics"])
        self.assertFalse(without_project["has_lyrics"])

    def test_explicit_has_lyrics_overrides_legacy_rules(self) -> None:
        explicit_false = _normalize_chapter(
            {"id": "ch01", "has_lyrics": "false", "project": "/tmp/x.karaoke.json"},
            legacy_instrumental_only=False,
        )
        explicit_true = _normalize_chapter(
            {"id": "ch02", "has_lyrics": "true", "audio": "/tmp/a.wav"},
            legacy_instrumental_only=True,
        )
        self.assertFalse(explicit_false["has_lyrics"])
        self.assertTrue(explicit_true["has_lyrics"])

    def test_suite_derives_instrumental_only_from_chapters(self) -> None:
        legacy = project_from_fields(
            {
                "kind": "suite",
                "title": "Cũ",
                "instrumental_only": True,
                "chapters": [
                    {"id": "ch01", "project": "/tmp/x.karaoke.json", "audio": "/tmp/a.wav"}
                ],
            },
            status="draft",
        )
        self.assertFalse(legacy["chapters"][0]["has_lyrics"])
        self.assertTrue(legacy["instrumental_only"])

        mixed = project_from_fields(
            {
                "kind": "suite",
                "title": "Trộn",
                # Client value must be ignored when chapters carry has_lyrics.
                "instrumental_only": True,
                "chapters": [
                    {"id": "ch01", "has_lyrics": True, "project": "/tmp/x.karaoke.json"},
                    {"id": "ch02", "has_lyrics": False, "audio": "/tmp/a.wav"},
                ],
            },
            status="draft",
        )
        self.assertFalse(mixed["instrumental_only"])
        self.assertEqual([ch["has_lyrics"] for ch in mixed["chapters"]], [True, False])
        public = public_project(mixed)
        self.assertEqual([ch["has_lyrics"] for ch in public["chapters"]], [True, False])
        self.assertFalse(public["instrumental_only"])

        empty = project_from_fields(
            {"kind": "suite", "title": "Rỗng", "instrumental_only": True},
            status="draft",
        )
        self.assertFalse(empty["instrumental_only"])


class MixedSuiteCompileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="mixed-suite-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.addCleanup(clear_grants)
        grant(self.base)

    def test_compiles_mixed_suite_lines_timeline_and_audio(self) -> None:
        _suite, suite_path, _audio, _image_path = _mixed_suite(
            self.base, gap=0.5, with_translation=True
        )
        loaded, _ = load_suite(str(suite_path))
        prepared = compile_suite(loaded, output_dir=self.base, log=lambda _message: None)

        self.assertTrue(prepared["has_any_lyrics"])
        self.assertFalse(prepared["instrumental_only"])
        self.assertEqual(len(prepared["chapters"]), 2)
        self.assertAlmostEqual(prepared["chapters"][0]["start"], 0.0)
        self.assertAlmostEqual(prepared["chapters"][0]["end"], 2.0)
        self.assertAlmostEqual(prepared["chapters"][1]["start"], 2.0)
        self.assertAlmostEqual(prepared["chapters"][1]["end"], 4.5)
        self.assertEqual([ch["has_lyrics"] for ch in prepared["chapters"]], [True, False])
        self.assertEqual(len(prepared["lines"]), 1)
        self.assertEqual(prepared["lines"][0]["text"], "Câu 1")
        self.assertEqual(prepared["lines"][0]["translation_en"], "Line one")
        self.assertAlmostEqual(prepared["lines"][0]["start"], 0.4)
        self.assertEqual(prepared["lines"][0]["chapter_id"], "ch01")
        self.assertNotEqual(prepared["original_audio"], prepared["instrumental_audio"])
        self.assertEqual(len(prepared["chapter_cards"]), 2)
        # No-lyrics chapter has first_lyric=None, so its title collapses by time.
        self.assertAlmostEqual(prepared["chapters"][1]["subtitle_start"], 3.0)

    def test_no_lyrics_chapter_falls_back_to_project_image(self) -> None:
        chapter_path, _original, _instrumental, project_image = _chapter_project(self.base, 1)
        audio = self.base / "interlude.wav"
        _wav(audio, 2.0)
        suite = project_from_fields(
            {
                "kind": "suite",
                "title": "Fallback ảnh",
                "output_dir": str(self.base),
                "chapters": [
                    {
                        "id": "ch01",
                        "label": "Chương 1",
                        "title": "Khúc dạo",
                        "has_lyrics": False,
                        "project": str(chapter_path),
                        "audio": str(audio),
                        "image": "",
                    }
                ],
            },
            status="draft",
        )
        self.assertEqual(validate_suite(suite), [])
        prepared = compile_suite(suite, output_dir=self.base, log=lambda _message: None)
        self.assertEqual(
            Path(prepared["background_images"][0]).resolve(), project_image.resolve()
        )
        self.assertEqual(
            Path(prepared["background_timeline"][0]["image"]).resolve(),
            project_image.resolve(),
        )
        self.assertFalse(prepared["chapters"][0]["has_lyrics"])

    def test_mixed_audio_tracks_use_chapter_types(self) -> None:
        chapter_path, original, instrumental, chapter_image = _chapter_project(self.base, 1)
        interlude = self.base / "interlude.wav"
        _wav(interlude, 2.0)
        chapters = [
            {
                "id": "ch01",
                "label": "Chương 1",
                "has_lyrics": True,
                "project": {
                    "original_audio": str(original),
                    "instrumental_audio": str(instrumental),
                },
            },
            {
                "id": "ch02",
                "label": "Chương 2",
                "has_lyrics": False,
                "project": {
                    "original_audio": str(interlude),
                    "instrumental_audio": str(interlude),
                },
            },
        ]
        calls: list[list[Path]] = []

        def fake_concat(inputs, lengths, gaps, destination, log, **kwargs):
            calls.append(list(inputs))
            destination.write_bytes(b"RIFF")

        with mock.patch("karaoke.suite._concat_track", side_effect=fake_concat):
            original_out, instrumental_out, manifest = _concat_audio(
                chapters,
                [2.0, 2.0],
                [0.0, 0.0],
                self.base,
                lambda _message: None,
                has_any_lyrics=True,
            )
        self.assertNotEqual(original_out, instrumental_out)
        self.assertEqual(
            calls[0],
            [Path(str(original)), Path(str(interlude))],
        )
        self.assertEqual(
            calls[1],
            [Path(str(instrumental)), Path(str(interlude))],
        )
        self.assertTrue(manifest["has_any_lyrics"])
        self.assertFalse(manifest["single_track"])
        self.assertEqual([row["has_lyrics"] for row in manifest["chapters"]], [True, False])

    def test_all_instrumental_suite_uses_single_track(self) -> None:
        audio = self.base / "mov.wav"
        image = self.base / "mov.png"
        _wav(audio, 1.0)
        _image(image, (1, 2, 3))
        suite = project_from_fields(
            {
                "kind": "suite",
                "title": "Toàn nhạc",
                "output_dir": str(self.base),
                "cover_image": str(image),
                "chapter_gap": 0.0,
                "chapters": [
                    {
                        "id": "ch01",
                        "label": "Chương 1",
                        "has_lyrics": False,
                        "image": str(image),
                        "audio": str(audio),
                    }
                ],
            },
            status="draft",
        )
        self.assertTrue(suite["instrumental_only"])
        prepared = compile_suite(suite, output_dir=self.base, log=lambda _message: None)
        self.assertFalse(prepared["has_any_lyrics"])
        self.assertTrue(prepared["instrumental_only"])
        self.assertEqual(prepared["original_audio"], prepared["instrumental_audio"])
        self.assertEqual(prepared["lines"], [])

    def test_validate_reports_chapter_label_and_kind(self) -> None:
        audio = self.base / "audio.wav"
        image = self.base / "img.png"
        _wav(audio, 1.0)
        _image(image, (1, 2, 3))

        missing_project = project_from_fields(
            {
                "kind": "suite",
                "title": "Lỗi",
                "output_dir": str(self.base),
                "chapters": [
                    {
                        "id": "ch01",
                        "label": "Chương lời",
                        "has_lyrics": True,
                        "image": str(image),
                    }
                ],
            },
            status="draft",
        )
        errors = validate_suite(missing_project)
        self.assertEqual(len(errors), 1)
        self.assertIn("Chương lời", errors[0])
        self.assertIn("có lời", errors[0])
        self.assertIn("project", errors[0])

        missing_audio = project_from_fields(
            {
                "kind": "suite",
                "title": "Lỗi",
                "output_dir": str(self.base),
                "chapters": [
                    {
                        "id": "ch02",
                        "label": "Chương nhạc",
                        "has_lyrics": False,
                        "image": str(image),
                    }
                ],
            },
            status="draft",
        )
        errors = validate_suite(missing_audio)
        self.assertIn("Chương nhạc", errors[0])
        self.assertIn("không lời", errors[0])
        self.assertIn("thiếu file audio", errors[0])

        missing_image = project_from_fields(
            {
                "kind": "suite",
                "title": "Lỗi",
                "output_dir": str(self.base),
                "chapters": [
                    {
                        "id": "ch03",
                        "label": "Chương nhạc 2",
                        "has_lyrics": False,
                        "audio": str(audio),
                    }
                ],
            },
            status="draft",
        )
        errors = validate_suite(missing_image)
        self.assertIn("Chương nhạc 2", errors[0])
        self.assertIn("không lời", errors[0])
        self.assertIn("thiếu ảnh nền", errors[0])

        # No-lyrics chapter with a stray project is still invalid without audio.
        stray_project = project_from_fields(
            {
                "kind": "suite",
                "title": "Lỗi",
                "output_dir": str(self.base),
                "chapters": [
                    {
                        "id": "ch04",
                        "label": "Chương nhạc 3",
                        "has_lyrics": False,
                        "image": str(image),
                        "project": str(self.base / "chapter1.karaoke.json"),
                    }
                ],
            },
            status="draft",
        )
        errors = validate_suite(stray_project)
        self.assertIn("thiếu file audio", errors[0])

    def test_validate_requires_lines_and_instrumental_for_lyrics_chapter(self) -> None:
        original = self.base / "orig.wav"
        image = self.base / "img.png"
        _wav(original, 1.0)
        _image(image, (1, 2, 3))
        project = project_from_fields(
            {
                "kind": "chapter",
                "title": "Thiếu",
                "artist": "Test",
                "original_audio": str(original),
                "cover_image": str(image),
                "background_images": [str(image)],
                "output_dir": str(self.base),
            },
            lines=None,
            status="aligned",
        )
        path = self.base / "missing.karaoke.json"
        save_project(path, project)
        suite = project_from_fields(
            {
                "kind": "suite",
                "title": "Lỗi",
                "output_dir": str(self.base),
                "chapters": [
                    {
                        "id": "ch01",
                        "label": "Chương lời",
                        "has_lyrics": True,
                        "image": str(image),
                        "project": str(path),
                    }
                ],
            },
            status="draft",
        )
        errors = validate_suite(suite)
        self.assertIn("Chương lời", errors[0])
        self.assertIn("có lời", errors[0])
        self.assertIn("thiếu file instrumental", errors[0])

        # Adding an instrumental but still no lines reports "chưa căn lời".
        instrumental = self.base / "inst.wav"
        _wav(instrumental, 1.0)
        project["instrumental_audio"] = str(instrumental)
        save_project(path, project)
        errors = validate_suite(suite)
        self.assertIn("Chương lời", errors[0])
        self.assertIn("có lời", errors[0])
        self.assertIn("chưa căn lời", errors[0])


class AudioHashAndBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="mixed-hash-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.addCleanup(clear_grants)
        grant(self.base)

    def test_audio_hash_includes_mode_and_has_lyrics(self) -> None:
        audio = self.base / "ch.wav"
        _wav(audio, 1.0)
        base_chapter = {
            "has_lyrics": True,
            "project": {
                "original_audio": str(audio),
                "instrumental_audio": str(audio),
            },
        }
        no_lyrics_chapter = {
            "has_lyrics": False,
            "project": {
                "original_audio": str(audio),
                "instrumental_audio": str(audio),
            },
        }
        two_track = _audio_hash(
            [base_chapter], [1.0], [0.0], has_any_lyrics=True
        )
        single_track = _audio_hash(
            [base_chapter], [1.0], [0.0], has_any_lyrics=False
        )
        switched = _audio_hash(
            [no_lyrics_chapter], [1.0], [0.0], has_any_lyrics=True
        )
        self.assertNotEqual(two_track, single_track)
        self.assertNotEqual(two_track, switched)
        self.assertNotEqual(single_track, switched)

    def test_manifest_cache_rejects_wrong_mode(self) -> None:
        audio = self.base / "ch.wav"
        _wav(audio, 1.0)
        chapters = [
            {
                "id": "ch01",
                "has_lyrics": True,
                "project": {
                    "original_audio": str(audio),
                    "instrumental_audio": str(audio),
                },
            }
        ]
        lengths = [1.0]
        gaps = [0.0]
        digest = _audio_hash(
            chapters, lengths, gaps, has_any_lyrics=True
        ).removeprefix("sha256:")[:24]
        media_dir = self.base / ".karaoke-media" / "suite"
        media_dir.mkdir(parents=True, exist_ok=True)
        original = media_dir / f"merged-original-{digest}.wav"
        instrumental = media_dir / f"merged-instrumental-{digest}.wav"
        original.write_bytes(b"RIFF")
        instrumental.write_bytes(b"RIFF")
        manifest_path = media_dir / f"manifest-{digest}.json"
        # Correct hash filename but manifest says single track: must rebuild.
        manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "single_track": True,
                    "has_any_lyrics": False,
                    "chapters": [{"has_lyrics": False}],
                }
            ),
            encoding="utf-8",
        )
        calls: list[str] = []

        def fake_concat(inputs, lengths, gaps, destination, log, **kwargs):
            calls.append(destination.name)
            destination.write_bytes(b"RIFF")

        with mock.patch("karaoke.suite._concat_track", side_effect=fake_concat):
            _concat_audio(
                chapters,
                lengths,
                gaps,
                self.base,
                lambda _message: None,
                has_any_lyrics=True,
            )
        self.assertEqual(len(calls), 2)

    def test_seamless_boundaries_follow_chapter_types_and_gap(self) -> None:
        chapters = [
            {"has_lyrics": False},
            {"has_lyrics": False},
            {"has_lyrics": True},
            {"has_lyrics": False},
            {"has_lyrics": False},
        ]
        self.assertEqual(
            _seamless_boundaries(chapters, [0.0, 0.0, 0.0, 0.0]),
            [True, False, False, True],
        )
        self.assertEqual(
            _seamless_boundaries(chapters, [0.5, 0.0, 0.0, 0.0]),
            [False, False, False, True],
        )
        # Old behaviours: all-instrumental seamless at gap 0, all-karaoke fades.
        self.assertEqual(
            _seamless_boundaries(
                [{"has_lyrics": False}, {"has_lyrics": False}], [0.0]
            ),
            [True],
        )
        self.assertEqual(
            _seamless_boundaries(
                [{"has_lyrics": True}, {"has_lyrics": True}], [0.0]
            ),
            [False],
        )

    def test_concat_track_fades_per_boundary_list(self) -> None:
        base = self.base
        inputs = [base / f"ch{index}.wav" for index in range(4)]
        for path in inputs:
            _wav(path, seconds=1.0)
        commands: list[list[str]] = []

        def fake_run(command, **_kwargs):
            commands.append(command)
            Path(command[-1]).write_bytes(b"RIFF")
            return SimpleNamespace(returncode=0, stderr="")

        with mock.patch("karaoke.suite.subprocess.run", side_effect=fake_run), mock.patch(
            "karaoke.suite.probe_duration", return_value=4.0
        ):
            _concat_track(
                inputs,
                [1.0, 1.0, 1.0, 1.0],
                [0.0, 0.0, 0.0, 0.0],
                base / "mixed.wav",
                lambda _message: None,
                seamless=[True, False, True],
            )
        graph = commands[-1][commands[-1].index("-filter_complex") + 1]
        parts = graph.split(";")
        by_input = {}
        for part in parts:
            if part.startswith("[") and "]" in part:
                source, rest = part.split("]", 1)
                by_input[source + "]"] = rest
        # Boundary 0 seamless: input 0 no fade-out, input 1 no fade-in.
        self.assertNotIn("afade=t=out", by_input["[0:a]"])
        self.assertIn("afade=t=in", by_input["[0:a]"])
        self.assertNotIn("afade=t=in", by_input["[1:a]"])
        self.assertIn("afade=t=out", by_input["[1:a]"])
        # Boundary 1 not seamless: input 2 fades in.
        self.assertIn("afade=t=in", by_input["[2:a]"])
        # Boundary 2 seamless: input 2 no fade-out, input 3 no fade-in.
        self.assertNotIn("afade=t=out", by_input["[2:a]"])
        self.assertNotIn("afade=t=in", by_input["[3:a]"])
        self.assertIn("afade=t=out", by_input["[3:a]"])


class RenderSuiteJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="render-suite-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.addCleanup(clear_grants)
        grant(self.base)
        self.image = self.base / "cover.png"
        _image(self.image, (10, 20, 30))
        self.audio = self.base / "audio.wav"
        _wav(self.audio, 1.0)
        suite = project_from_fields(
            {
                "kind": "suite",
                "title": "Suite Render",
                "artist": "Test",
                "cover_image": str(self.image),
                "output_dir": str(self.base),
                "output_profile": "landscape_1080p",
                "chapters": [],
            },
            status="draft",
        )
        self.suite_path = self.base / "Suite Render.karaoke.json"
        save_project(self.suite_path, suite)

    def _prepared(self, *, has_any_lyrics: bool, lines: list[dict] | None = None) -> dict:
        return {
            "kind": "suite",
            "instrumental_only": not has_any_lyrics,
            "has_any_lyrics": has_any_lyrics,
            "title": "Suite Render",
            "artist": "Test",
            "cover_line": "",
            "lyrics": "",
            "original_audio": str(self.audio),
            "instrumental_audio": str(self.audio),
            "background_images": [str(self.image)],
            "background_effects": [],
            "overlay_effects": [],
            "waveform": {},
            "presentation": {},
            "typography": {},
            "output_profile": "landscape_1080p",
            "cover_image": str(self.image),
            "output_dir": str(self.base),
            "cover_duration": 1.0,
            "image_duration": 8.0,
            "background_timeline": [],
            "chapters": [],
            "chapter_cards": [],
            "chapter_card_style": {},
            "lines": lines or [],
        }

    def _result(self, *, single: bool, **kwargs):
        output = self.base
        background = SimpleNamespace(
            path=self.base / "background.mp4",
            total_frames=300,
            fps=30,
            to_project=lambda: {"hash": "bg"},
        )
        if single:
            name = kwargs.get("single_name") or "Suite Render 20260101-120000.mp4"
            return SimpleNamespace(
                vocal=output / name,
                instrumental=output / name,
                single=output / name,
                background=background,
            )
        return SimpleNamespace(
            vocal=output / kwargs["vocal_name"],
            instrumental=output / kwargs["instrumental_name"],
            single=None,
            background=background,
        )

    def test_mixed_suite_renders_two_videos(self) -> None:
        lines = [
            {
                "text": "Câu 1",
                "translation_en": "Line one",
                "start": 1.4,
                "end": 2.0,
                "words": [{"text": "Câu 1", "start": 1.4, "end": 2.0}],
            }
        ]
        prepared = self._prepared(has_any_lyrics=True, lines=lines)
        captured: dict = {}

        def fake_render(**kwargs):
            captured.update(kwargs)
            return self._result(single=False, **kwargs)

        srt_mock = mock.Mock(side_effect=lambda path, lines, **kwargs: path)
        with (
            mock.patch("karaoke.suite.compile_suite", return_value=prepared),
            mock.patch("karaoke.suite.ensure_chapter_cards", return_value=[]),
            mock.patch("karaoke.background.render_videos", side_effect=fake_render),
            fake_srt_module(srt_mock),
        ):
            outputs = render_suite_job(str(self.suite_path), lambda _message: None)
        self.assertFalse(captured.get("single_output"))
        self.assertTrue(captured["vocal_name"])
        self.assertTrue(captured["instrumental_name"])
        self.assertNotIn("single_name", captured)
        self.assertTrue(outputs["vocal"].endswith(captured["vocal_name"]))
        self.assertTrue(outputs["instrumental"].endswith(captured["instrumental_name"]))
        self.assertIn("srt", outputs)
        srt_mock.assert_called_once()
        args, kwargs = srt_mock.call_args
        self.assertEqual(kwargs["offset"], 1.0)
        self.assertAlmostEqual(kwargs["max_end"], 10.0)
        self.assertTrue(str(args[0]).endswith(".en.srt"))
        loaded, _ = load_suite(str(self.suite_path))
        self.assertEqual(loaded["outputs"]["srt"], outputs["srt"])

    def test_suite_srt_offset_uses_background_cover_frames(self) -> None:
        lines = [
            {
                "text": "Câu 1",
                "translation_en": "Line one",
                "start": 0.2,
                "end": 0.8,
                "words": [{"text": "Câu 1", "start": 0.2, "end": 0.8}],
            }
        ]
        prepared = self._prepared(has_any_lyrics=True, lines=lines)
        prepared["cover_duration"] = 0.51

        def fake_render(**kwargs):
            background = SimpleNamespace(
                path=self.base / "background.mp4",
                total_frames=300,
                cover_frames=16,
                fps=30,
                to_project=lambda: {"hash": "bg"},
            )
            return SimpleNamespace(
                vocal=self.base / kwargs["vocal_name"],
                instrumental=self.base / kwargs["instrumental_name"],
                single=None,
                background=background,
            )

        srt_mock = mock.Mock(side_effect=lambda path, lines, **kwargs: path)
        with (
            mock.patch("karaoke.suite.compile_suite", return_value=prepared),
            mock.patch("karaoke.suite.ensure_chapter_cards", return_value=[]),
            mock.patch("karaoke.background.render_videos", side_effect=fake_render),
            fake_srt_module(srt_mock),
        ):
            render_suite_job(str(self.suite_path), lambda _message: None)
        _args, kwargs = srt_mock.call_args
        self.assertAlmostEqual(kwargs["offset"], 16.0 / 30.0)
        self.assertAlmostEqual(kwargs["max_end"], 10.0)

    def test_no_lyrics_suite_renders_single_video_without_srt(self) -> None:
        prepared = self._prepared(has_any_lyrics=False)
        captured: dict = {}

        def fake_render(**kwargs):
            captured.update(kwargs)
            return self._result(single=True, **kwargs)

        srt_mock = mock.Mock()
        with (
            mock.patch("karaoke.suite.compile_suite", return_value=prepared),
            mock.patch("karaoke.suite.ensure_chapter_cards", return_value=[]),
            mock.patch("karaoke.background.render_videos", side_effect=fake_render),
            fake_srt_module(srt_mock),
        ):
            outputs = render_suite_job(str(self.suite_path), lambda _message: None)
        self.assertTrue(captured.get("single_output"))
        self.assertTrue(captured.get("single_name"))
        self.assertEqual(captured.get("vocal_name"), "")
        self.assertEqual(captured.get("instrumental_name"), "")
        self.assertNotIn("srt", outputs)
        self.assertEqual(outputs["single"], outputs["instrumental"])
        srt_mock.assert_not_called()

    def test_srt_write_error_does_not_fail_suite_video(self) -> None:
        lines = [
            {
                "text": "Câu 1",
                "translation_en": "Line one",
                "start": 1.4,
                "end": 2.0,
                "words": [{"text": "Câu 1", "start": 1.4, "end": 2.0}],
            }
        ]
        prepared = self._prepared(has_any_lyrics=True, lines=lines)
        srt_mock = mock.Mock(side_effect=OSError("disk full"))
        with (
            mock.patch("karaoke.suite.compile_suite", return_value=prepared),
            mock.patch("karaoke.suite.ensure_chapter_cards", return_value=[]),
            mock.patch(
                "karaoke.background.render_videos",
                side_effect=lambda **kwargs: self._result(single=False, **kwargs),
            ),
            fake_srt_module(srt_mock),
        ):
            outputs = render_suite_job(str(self.suite_path), lambda _message: None)
        self.assertIn("vocal", outputs)
        self.assertIn("instrumental", outputs)
        self.assertNotIn("srt", outputs)


if __name__ == "__main__":
    unittest.main()
