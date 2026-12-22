from __future__ import annotations

import os
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from PIL import Image

from karaoke.access import grant
from karaoke.chapter_cards import (
    band_height,
    collapse_at,
    ensure_chapter_cards,
    normalize_card_style,
    render_chapter_card,
    subtitle_text,
)
from karaoke.errors import JobError
from karaoke.media import probe_duration
from karaoke.project import project_from_fields, recent_projects, save_project
from karaoke.suite import _concat_track, _save_suite_outputs, compile_suite, load_suite


def _wav(path: Path, seconds: float = 2.0) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(b"\x00\x00" * 2 * int(48000 * seconds))


def _image(path: Path, color: tuple[int, int, int]) -> None:
    Image.new("RGB", (320, 180), color).save(path)


class ChapterCardTests(unittest.TestCase):
    def test_collapse_triggers(self) -> None:
        self.assertAlmostEqual(
            collapse_at({}, chapter_start=0, chapter_end=100, first_lyric=10), 2.5
        )
        self.assertAlmostEqual(
            collapse_at({"collapse_trigger": "lyrics"}, chapter_start=0, chapter_end=100, first_lyric=10),
            10.0,
        )
        self.assertAlmostEqual(
            collapse_at({"collapse_trigger": "time", "collapse_after": 4}, chapter_start=0, chapter_end=100, first_lyric=1),
            4.0,
        )
        self.assertAlmostEqual(
            collapse_at({}, chapter_start=0, chapter_end=0.2, first_lyric=0.1), 0.2
        )

    def test_style_defaults_and_band(self) -> None:
        style = normalize_card_style({})
        self.assertEqual(style["enter_position"], "subtitle")
        self.assertEqual(style["rest_position"], "bottom_left")
        self.assertEqual(band_height(style), 0)
        self.assertGreaterEqual(band_height({**style, "rest_position": "above_lyrics"}), 64)

    def test_wrapped_subtitle_stays_inside_canvas(self) -> None:
        from karaoke.chapter_cards import subtitle_layout
        from karaoke.profiles import get_profile

        profile = get_profile("landscape_1080p")
        text = "Một tiêu đề chương rất dài cần tự động xuống dòng để không bị cắt ở mép canvas"
        for rest in ("above_lyrics", "bottom_left"):
            for size in (34, 80):
                style = normalize_card_style({"rest_position": rest, "subtitle_size": size})
                band = band_height(style)
                layout = subtitle_layout(text, style, profile, band=band)
                self.assertGreaterEqual(layout["top"], 0)
                self.assertLessEqual(layout["bottom"], band + profile.strip_rect[3])
                self.assertGreaterEqual(layout["left"], 0)
                self.assertLessEqual(layout["left"] + layout["block_width"], profile.width)
                self.assertLessEqual(len(layout["lines"]), 2)


class SuiteCompileTests(unittest.TestCase):
    def test_compiles_timeline_gap_and_audio(self) -> None:
        base = Path(tempfile.mkdtemp(prefix="suite-test-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        grant(base)
        chapter_paths = []
        for index in (1, 2):
            original = base / f"ch{index}.wav"
            instrumental = base / f"ch{index}-inst.wav"
            image = base / f"ch{index}.png"
            _wav(original)
            _wav(instrumental)
            _image(image, (20 * index, 30, 40))
            lines = [
                {
                    "text": f"Câu {index}",
                    "start": 0.4,
                    "end": 1.2,
                    "words": [{"text": f"Câu {index}", "start": 0.4, "end": 1.2}],
                }
            ]
            project = project_from_fields(
                {
                    "kind": "chapter",
                    "title": f"Chương {index}",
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
                lines=lines,
                status="aligned",
            )
            path = base / f"chapter{index}.karaoke.json"
            save_project(path, project)
            chapter_paths.append(path)
        suite = project_from_fields(
            {
                "kind": "suite",
                "title": "Suite Test",
                "artist": "Test",
                "cover_image": str(base / "ch1.png"),
                "output_dir": str(base),
                "output_profile": "landscape_1080p",
                "cover_duration": 1.0,
                "chapter_gap": 0.5,
                "chapters": [
                    {
                        "id": f"ch0{index}",
                        "label": f"Chương {index}",
                        "title": f"Bài {index}",
                        "image": str(base / f"ch{index}.png"),
                        "project": str(path),
                    }
                    for index, path in enumerate(chapter_paths, 1)
                ],
            },
            status="draft",
        )
        suite_path = base / "Suite Test.karaoke.json"
        save_project(suite_path, suite)
        loaded, _path = load_suite(str(suite_path))
        prepared = compile_suite(loaded, output_dir=base, log=lambda _message: None)

        self.assertEqual(len(prepared["chapters"]), 2)
        self.assertAlmostEqual(prepared["chapters"][0]["start"], 0.0)
        self.assertAlmostEqual(prepared["chapters"][0]["end"], 2.0)
        self.assertAlmostEqual(prepared["chapters"][1]["start"], 2.0)
        self.assertAlmostEqual(prepared["chapters"][1]["end"], 4.5)
        self.assertEqual(
            sum(item["frames"] for item in prepared["background_timeline"]),
            135,
        )
        self.assertAlmostEqual(probe_duration(Path(prepared["original_audio"])), 4.5, places=2)
        self.assertEqual(prepared["lines"][0]["chapter_id"], "ch01")
        self.assertTrue(prepared["lines"][0]["chapter_start"])

    def test_compiles_instrumental_only_suite(self) -> None:
        base = Path(tempfile.mkdtemp(prefix="suite-instrumental-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        grant(base)
        chapters = []
        for index in (1, 2, 3):
            audio = base / f"mov{index}.wav"
            image = base / f"mov{index}.png"
            _wav(audio, seconds=3.0)
            _image(image, (20 * index, 30, 40))
            chapters.append(
                {
                    "id": f"ch0{index}",
                    "label": f"Chương {index}",
                    "title": f"Movement {index}",
                    "image": str(image),
                    "audio": str(audio),
                }
            )
        suite = project_from_fields(
            {
                "kind": "suite",
                "instrumental_only": True,
                "title": "Violin Concerto",
                "artist": "Violin: A · Orchestra: B",
                "cover_line": "Nhạc sĩ: C",
                "cover_image": str(base / "mov1.png"),
                "output_dir": str(base),
                "output_profile": "landscape_1080p",
                "cover_duration": 1.0,
                "chapter_gap": 0.0,
                "chapter_card": {
                    "collapse_trigger": "time",
                    "collapse_after": 2.5,
                },
                "chapters": chapters,
            },
            status="draft",
        )
        suite_path = base / "Violin Concerto.karaoke.json"
        save_project(suite_path, suite)
        loaded, _path = load_suite(str(suite_path))
        prepared = compile_suite(loaded, output_dir=base, log=lambda _message: None)

        self.assertTrue(prepared["instrumental_only"])
        self.assertEqual(prepared["lines"], [])
        self.assertEqual(len(prepared["chapters"]), 3)
        self.assertAlmostEqual(prepared["chapters"][0]["start"], 0.0)
        self.assertAlmostEqual(prepared["chapters"][1]["start"], 3.0)
        self.assertAlmostEqual(prepared["chapters"][2]["start"], 6.0)
        self.assertAlmostEqual(prepared["chapters"][0]["subtitle_start"], 2.5)
        self.assertAlmostEqual(probe_duration(Path(prepared["original_audio"])), 9.0, places=2)
        self.assertEqual(prepared["original_audio"], prepared["instrumental_audio"])
        self.assertEqual(len(prepared["chapter_cards"]), 3)
        self.assertEqual(
            [round(float(item["start"]), 3) for item in prepared["background_timeline"]],
            [0.0, 3.0, 6.0],
        )

    def test_instrumental_only_requires_audio_and_image(self) -> None:
        base = Path(tempfile.mkdtemp(prefix="suite-missing-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        grant(base)
        audio = base / "ch1.wav"
        _wav(audio, seconds=1.0)
        suite = project_from_fields(
            {
                "kind": "suite",
                "instrumental_only": True,
                "title": "Thiếu media",
                "output_dir": str(base),
                "chapters": [{"id": "ch01", "label": "Chương 1", "title": "Một"}],
            },
            status="draft",
        )
        with self.assertRaises(JobError) as caught:
            compile_suite(suite, log=lambda _message: None)
        self.assertIn("thiếu file audio", str(caught.exception))

        missing_image = project_from_fields(
            {
                "kind": "suite",
                "instrumental_only": True,
                "title": "Thiếu ảnh",
                "output_dir": str(base),
                "chapters": [
                    {
                        "id": "ch01",
                        "label": "Chương 1",
                        "title": "Một",
                        "audio": str(audio),
                    }
                ],
            },
            status="draft",
        )
        with self.assertRaises(JobError) as caught:
            compile_suite(missing_image, log=lambda _message: None)
        self.assertIn("thiếu ảnh nền", str(caught.exception))

    def test_seamless_concat_skips_interior_fades(self) -> None:
        from types import SimpleNamespace

        base = Path(tempfile.mkdtemp(prefix="suite-seamless-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        inputs = [base / f"ch{index}.wav" for index in range(3)]
        for path in inputs:
            _wav(path, seconds=1.0)
        commands: list[list[str]] = []

        def fake_run(command, **_kwargs):
            commands.append(command)
            Path(command[-1]).write_bytes(b"RIFF")
            return SimpleNamespace(returncode=0, stderr="")

        def filter_graph() -> str:
            command = commands[-1]
            return command[command.index("-filter_complex") + 1]

        with mock.patch("karaoke.suite.subprocess.run", side_effect=fake_run), mock.patch(
            "karaoke.suite.probe_duration", return_value=3.0
        ):
            _concat_track(
                inputs,
                [1.0, 1.0, 1.0],
                [0.0, 0.0, 0.0],
                base / "seamless.wav",
                lambda _message: None,
                seamless=True,
            )
            seamless = filter_graph()
            _concat_track(
                inputs,
                [1.0, 1.0, 1.0],
                [0.0, 0.0, 0.0],
                base / "normal.wav",
                lambda _message: None,
            )
            normal = filter_graph()
        self.assertEqual(seamless.count("afade=t=in"), 1)
        self.assertEqual(seamless.count("afade=t=out"), 1)
        self.assertEqual(normal.count("afade=t=in"), 3)
        self.assertEqual(normal.count("afade=t=out"), 3)

    def test_instrumental_only_parses_string_flags(self) -> None:
        karaoke = project_from_fields(
            {
                "kind": "suite",
                "instrumental_only": "false",
                "title": "A",
                "chapters": [{"id": "ch01", "project": "a.karaoke.json"}],
            },
            status="draft",
        )
        instrumental = project_from_fields(
            {
                "kind": "suite",
                "instrumental_only": "true",
                "title": "B",
                "chapters": [{"id": "ch01", "audio": "b.wav"}],
            },
            status="draft",
        )
        empty = project_from_fields(
            {"kind": "suite", "instrumental_only": "true", "title": "C"},
            status="draft",
        )
        self.assertFalse(karaoke["instrumental_only"])
        self.assertTrue(karaoke["chapters"][0]["has_lyrics"])
        self.assertTrue(instrumental["instrumental_only"])
        self.assertFalse(instrumental["chapters"][0]["has_lyrics"])
        self.assertFalse(empty["instrumental_only"])

    def test_audio_hash_separates_karaoke_and_instrumental_modes(self) -> None:
        from karaoke.suite import _audio_hash

        base = Path(tempfile.mkdtemp(prefix="suite-hash-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        audio = base / "ch.wav"
        _wav(audio, seconds=1.0)
        chapters = [
            {
                "project": {
                    "original_audio": str(audio),
                    "instrumental_audio": str(audio),
                }
            }
        ]
        karaoke = _audio_hash(
            chapters, [1.0], [0.0], instrumental_only=False
        )
        instrumental = _audio_hash(
            chapters, [1.0], [0.0], instrumental_only=True
        )
        self.assertNotEqual(karaoke, instrumental)

    def test_truncated_merged_audio_rebuilds(self) -> None:
        base = Path(tempfile.mkdtemp(prefix="suite-rebuild-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        grant(base)
        chapter_paths = []
        for index in (1, 2):
            original = base / f"ch{index}.wav"
            instrumental = base / f"ch{index}-inst.wav"
            image = base / f"ch{index}.png"
            _wav(original)
            _wav(instrumental)
            _image(image, (20 * index, 30, 40))
            lines = [{"text": f"Câu {index}", "start": 0.2, "end": 1.0, "words": [{"text": "Câu", "start": 0.2, "end": 1.0}]}]
            project = project_from_fields(
                {
                    "kind": "chapter",
                    "title": f"Chương {index}",
                    "artist": "Test",
                    "original_audio": str(original),
                    "vocal_audio": str(original),
                    "instrumental_audio": str(instrumental),
                    "cover_image": str(image),
                    "background_images": [str(image)],
                    "output_dir": str(base),
                },
                lines=lines,
                status="aligned",
            )
            path = base / f"chapter{index}.karaoke.json"
            save_project(path, project)
            chapter_paths.append(path)
        suite = project_from_fields(
            {
                "kind": "suite",
                "title": "Rebuild Test",
                "artist": "Test",
                "cover_image": str(base / "ch1.png"),
                "output_dir": str(base),
                "chapters": [
                    {"id": f"ch0{index}", "label": f"Chương {index}", "title": f"Bài {index}", "image": str(base / f"ch{index}.png"), "project": str(path)}
                    for index, path in enumerate(chapter_paths, 1)
                ],
            },
            status="draft",
        )
        suite_path = base / "Rebuild Test.karaoke.json"
        save_project(suite_path, suite)
        loaded, _ = load_suite(str(suite_path))
        prepared = compile_suite(loaded, output_dir=base, log=lambda _: None)
        Path(prepared["original_audio"]).write_bytes(b"partial")
        prepared2 = compile_suite(loaded, output_dir=base, log=lambda _: None)
        self.assertAlmostEqual(probe_duration(Path(prepared2["original_audio"])), 4.0, places=2)

    def test_truncated_card_rebuilds(self) -> None:
        from karaoke.profiles import get_profile

        base = Path(tempfile.mkdtemp(prefix="suite-card-rebuild-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        grant(base)
        card = {"chapter_id": "ch01", "title": "Bài thử", "song_start": 0.0, "song_end": 0.6}
        first = ensure_chapter_cards([card], {}, get_profile("landscape_1080p"), base, lambda _: None)[0]
        path = Path(first["path"])
        path.write_bytes(b"partial")
        second = ensure_chapter_cards([card], {}, get_profile("landscape_1080p"), base, lambda _: None)[0]
        self.assertTrue(Path(second["path"]).is_file())
        self.assertGreater(path.stat().st_size, 100)
        self.assertAlmostEqual(probe_duration(path), 0.6, places=1)

    def test_picture_identity_includes_chapter_metadata(self) -> None:
        from types import SimpleNamespace
        from karaoke.background import _picture_identity

        build = SimpleNamespace(
            hash="sha256:bg",
            profile_fingerprint="profile",
            total_frames=300,
            cover_frames=30,
        )
        base = _picture_identity(build, [], chapters=[])
        chapter = _picture_identity(
            build,
            [],
            chapters=[{"id": "ch1", "start": 0, "end": 10, "subtitle_start": 2, "subtitle": "C1"}],
        )
        self.assertNotEqual(base, chapter)

    def test_subtitle_format_tolerates_index_placeholder(self) -> None:
        text = subtitle_text({"label": "Chương 1", "title": "Bài 1"}, {"subtitle_format": "{0}"})
        self.assertIn("Chương 1", text)

    def test_export_save_keeps_newer_user_metadata(self) -> None:
        base = Path(tempfile.mkdtemp(prefix="suite-save-merge-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        grant(base)
        image = base / "cover.png"
        _image(image, (10, 20, 30))
        suite = project_from_fields(
            {"kind": "suite", "title": "Old Title", "artist": "Test", "output_dir": str(base), "cover_image": str(image)},
            status="draft",
        )
        path = base / "Old Title.karaoke.json"
        save_project(path, suite)
        newer = project_from_fields({**suite, "title": "New Title"}, status="draft")
        newer_path = base / "New Title.karaoke.json"
        save_project(newer_path, newer)
        path.unlink()
        _save_suite_outputs(newer_path, {"vocal": "v.mp4"}, None)
        loaded, _ = load_suite(str(newer_path))
        self.assertEqual(loaded["title"], "New Title")
        self.assertEqual(loaded["outputs"]["vocal"], "v.mp4")

    def test_visual_cache_versions_are_bumped(self) -> None:
        from karaoke.background import PICTURE_BUILDER_VERSION
        from karaoke.chapter_cards import CHAPTER_CARD_VERSION
        from karaoke.suite import SUITE_SCHEMA_VERSION

        self.assertGreaterEqual(CHAPTER_CARD_VERSION, 3)
        self.assertGreaterEqual(PICTURE_BUILDER_VERSION, 4)
        self.assertGreaterEqual(SUITE_SCHEMA_VERSION, 2)

    def test_long_title_wraps_to_two_lines(self) -> None:
        from PIL import ImageDraw

        from karaoke.chapter_cards import _fit_wrapped_font, text_max_width
        from karaoke.profiles import get_profile

        profile = get_profile("landscape_1080p")
        draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        _font, lines = _fit_wrapped_font(
            draw,
            "Một tiêu đề chương rất dài cần được tự động xuống dòng để không tràn khung hình",
            120,
            text_max_width(profile),
        )
        self.assertLessEqual(len(lines), 2)

    def test_suite_save_keeps_project_when_target_is_a_hardlink_alias(self) -> None:
        from karaoke import server

        base = Path(tempfile.mkdtemp(prefix="suite-alias-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        target = base / "Suite.karaoke.json"
        target.write_text("{}", encoding="utf-8")
        source = base / "Suite alias.karaoke.json"
        os.link(target, source)
        existing = {
            "kind": "suite",
            "title": "Suite",
            "artist": "Test",
            "output_dir": str(base),
            "chapters": [],
        }
        body = server.ProjectFieldsRequest(project_path=str(source))
        with (
            mock.patch.object(server, "load_suite", return_value=(existing, source)),
            mock.patch.object(server, "project_from_fields", return_value=dict(existing)),
            mock.patch.object(server, "project_path_for", return_value=target),
            mock.patch.object(server, "assert_project_path_available"),
            mock.patch.object(server, "save_project", return_value=target),
            mock.patch.object(server, "ensure_allowed", side_effect=lambda path: path),
            mock.patch.object(server, "grant"),
            mock.patch.object(server, "_remember_project"),
            mock.patch.object(server, "grant_suite_paths"),
        ):
            server.save_suite(body)
        self.assertTrue(source.is_file())
        self.assertTrue(target.is_file())

    def test_drop_replaced_project_keeps_same_file_alias(self) -> None:
        from karaoke import server

        base = Path(tempfile.mkdtemp(prefix="suite-drop-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        target = base / "Suite.karaoke.json"
        target.write_text("{}", encoding="utf-8")
        alias = base / "Suite alias.karaoke.json"
        os.link(target, alias)
        server._drop_replaced_project(alias, target)
        self.assertTrue(target.is_file())
        self.assertTrue(alias.is_file())

    def test_drop_replaced_project_removes_old_file(self) -> None:
        from karaoke import server

        base = Path(tempfile.mkdtemp(prefix="suite-drop-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        old = base / "Old.karaoke.json"
        new = base / "New.karaoke.json"
        old.write_text("{}", encoding="utf-8")
        new.write_text("{}", encoding="utf-8")
        server._drop_replaced_project(old, new)
        self.assertFalse(old.exists())
        self.assertTrue(new.is_file())

    def test_recent_hides_referenced_chapter(self) -> None:
        base = Path(tempfile.mkdtemp(prefix="suite-recent-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        grant(base)
        image = base / "cover.png"
        _image(image, (10, 20, 30))
        chapter = project_from_fields(
            {"kind": "chapter", "title": "Chương", "artist": "Test", "output_dir": str(base), "cover_image": str(image)},
            status="draft",
        )
        chapter_path = base / "chapter.karaoke.json"
        save_project(chapter_path, chapter)
        suite = project_from_fields(
            {
                "kind": "suite",
                "title": "Suite",
                "artist": "Test",
                "output_dir": str(base),
                "cover_image": str(image),
                "chapters": [
                    {
                        "id": "ch01",
                        "label": "Chương 1",
                        "title": "Chương",
                        "image": str(image),
                        "project": str(chapter_path),
                    }
                ],
            },
            status="draft",
        )
        suite_path = base / "Suite.karaoke.json"
        save_project(suite_path, suite)
        cards = recent_projects([chapter_path, suite_path], limit=10)
        self.assertEqual([card["title"] for card in cards], ["Suite"])
        self.assertEqual(cards[0]["kind"], "suite")
        self.assertEqual(cards[0]["chapter_count"], 1)

    def test_chapter_card_renders_small_clip(self) -> None:
        from karaoke.profiles import get_profile

        base = Path(tempfile.mkdtemp(prefix="suite-card-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        grant(base)
        destination = base / "card.mov"
        card = {"chapter_id": "ch01", "title": "Bài thử", "song_start": 0.0, "song_end": 0.6}
        render_chapter_card(card, {}, get_profile("landscape_1080p"), destination, lambda _message: None)
        self.assertTrue(destination.is_file())
        self.assertGreater(destination.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()


class RenderBoundaryTests(unittest.TestCase):
    def test_chapter_boundary_does_not_bleed_lyrics(self) -> None:
        from karaoke.render import _display_end, _display_start, cue_at

        layouts = [
            {"start": 0.0, "end": 1.0},
            {"start": 5.0, "end": 6.0},
        ]
        self.assertAlmostEqual(_display_end(layouts, 0, {1}), 1.2)
        self.assertAlmostEqual(_display_start(layouts, 1, {1}), 5.0)
        self.assertEqual(cue_at(layouts, 2.0, {1})[0], "blank")
        self.assertEqual(cue_at(layouts, 4.0, {1})[0], "blank")

    def test_chapter_start_always_counts_down_clamped_to_chapter_start(self) -> None:
        from karaoke.render import cue_at

        layouts = [
            {"start": 0.0, "end": 1.0},
            {"start": 10.0, "end": 11.0},
            {"start": 12.0, "end": 13.0},
        ]
        starts = {1, 2}
        times = {1: 6.0, 2: 11.5}
        # No countdown before chapter 2 actually starts.
        self.assertEqual(
            cue_at(layouts, 5.9, starts, chapter_start_times=times)[0], "blank"
        )
        # Line at 10 is previewed with countdown starting at chapter start 6.
        mode, layout, number = cue_at(
            layouts, 7.0, starts, chapter_start_times=times
        )
        self.assertEqual(mode, "countdown")
        self.assertIs(layout, layouts[1])
        self.assertEqual(number, 3)
        # Short intro: chapter 3 starts at 11.5 but line starts at 12; countdown
        # begins immediately at 11.5 and never before 11.5.
        self.assertEqual(
            cue_at(layouts, 11.4, {2}, chapter_start_times=times)[0], "blank"
        )
        self.assertEqual(
            cue_at(layouts, 11.6, {2}, chapter_start_times=times)[0], "countdown"
        )
        # Without chapter context the old no-countdown fallback is unchanged.
        self.assertEqual(cue_at(layouts, 7.0, starts)[0], "blank")

    def test_chapter_start_countdown_caps_previous_line_hold(self) -> None:
        from karaoke.render import _display_end, cue_at

        layouts = [
            {"start": 0.0, "end": 1.0},
            {"start": 1.5, "end": 2.5},
        ]
        starts = {1}
        times = {1: 1.0}
        # Previous line's +0.2s hold must be capped at chapter 2 countdown start.
        self.assertAlmostEqual(
            _display_end(layouts, 0, starts, chapter_start_times=times), 1.0
        )
        mode, layout, _number = cue_at(
            layouts, 0.99, starts, chapter_start_times=times
        )
        self.assertEqual(mode, "sing")
        self.assertIs(layout, layouts[0])
        mode, layout, _number = cue_at(
            layouts, 1.0, starts, chapter_start_times=times
        )
        self.assertEqual(mode, "countdown")
        self.assertIs(layout, layouts[1])

    def test_above_lyrics_subtitle_uses_top_band(self) -> None:
        from PIL import Image

        from karaoke.profiles import get_profile
        from karaoke.render import _frame_at

        profile = get_profile("landscape_1080p")
        blank = Image.new("RGBA", (profile.width, profile.strip_rect[3] + 70), (0, 0, 0, 0))
        chapter = {
            "id": "ch01",
            "label": "Chương 1",
            "title": "Bài 1",
            "start": 0.0,
            "end": 10.0,
            "subtitle_start": 0.5,
            "subtitle_end": 10.0,
            "subtitle": "Chương 1 · Bài 1",
            "rest_position": "above_lyrics",
        }
        frame = _frame_at(
            [],
            1.0,
            blank,
            profile,
            chapters=[chapter],
            chapter_style={"rest_position": "above_lyrics", "subtitle_size": 34},
            band=70,
        )
        self.assertIsNotNone(frame.getbbox())
        self.assertEqual(frame.height, profile.strip_rect[3] + 70)

    def test_chapter_subtitle_renders_without_lyrics(self) -> None:
        from PIL import Image

        from karaoke.profiles import get_profile
        from karaoke.render import _frame_at

        profile = get_profile("landscape_1080p")
        blank = Image.new("RGBA", (profile.width, profile.strip_rect[3]), (0, 0, 0, 0))
        chapter = {
            "id": "ch01",
            "label": "Chương 1",
            "title": "Movement 1",
            "start": 0.0,
            "end": 10.0,
            "subtitle_start": 0.5,
            "subtitle_end": 10.0,
            "subtitle": "Chương 1 · Movement 1",
            "rest_position": "bottom_left",
        }
        style = {"rest_position": "bottom_left", "subtitle_size": 34}
        before = _frame_at(
            [],
            0.4,
            blank,
            profile,
            chapters=[chapter],
            chapter_style=style,
        )
        after = _frame_at(
            [],
            0.8,
            blank,
            profile,
            chapters=[chapter],
            chapter_style=style,
        )
        self.assertIsNone(before.getbbox())
        self.assertIsNotNone(after.getbbox())
