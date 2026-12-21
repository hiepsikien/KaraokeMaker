import struct
import subprocess
import tempfile
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from karaoke.background import BackgroundBuild, PICTURE_BUILDER_VERSION, _picture_identity
from karaoke.cues import display_windows
from karaoke.presentation import (
    DEFAULT_TYPOGRAPHY,
    normalize_typography,
    presentation_hash,
)
from karaoke.profiles import get_profile
from karaoke.render import (
    BAR_PADDING_Y,
    _bottom_subtitle_reserve,
    _draw_countdown,
    _draw_strip,
    _fit_lyric_font_size,
    _fit_translation_layout,
    _frame_at,
    _render_text_pair,
    _translation_min_size,
)


def make_line(text="một hai", start=0.0, end=1.0, translation=None):
    words = []
    parts = text.split()
    step = (end - start) / max(1, len(parts))
    for index, part in enumerate(parts):
        words.append(
            {
                "text": part,
                "start": start + index * step,
                "end": start + (index + 1) * step,
            }
        )
    line = {"text": text, "start": start, "end": end, "words": words}
    if translation is not None:
        line["translation_en"] = translation
    return line


def color_bbox(image: Image.Image, rgb: tuple[int, int, int], tolerance: int = 20):
    """Bounding box of opaque-ish pixels close to one color."""
    pixels = image.convert("RGBA")
    width, height = pixels.size
    data = pixels.load()
    xs: list[int] = []
    ys: list[int] = []
    for y in range(height):
        for x in range(width):
            r, g, b, a = data[x, y]
            if a > 40 and all(abs(v - target) <= tolerance for v, target in zip((r, g, b), rgb)):
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def color_count(image: Image.Image, rgb: tuple[int, int, int], tolerance: int = 20) -> int:
    pixels = image.convert("RGBA")
    data = pixels.load()
    count = 0
    for y in range(pixels.height):
        for x in range(pixels.width):
            r, g, b, a = data[x, y]
            if a > 40 and all(abs(v - target) <= tolerance for v, target in zip((r, g, b), rgb)):
                count += 1
    return count


class TypographyTranslationTests(unittest.TestCase):
    def test_translation_typography_defaults_and_normalization(self):
        self.assertIsNone(DEFAULT_TYPOGRAPHY["translation_size"])
        self.assertEqual(DEFAULT_TYPOGRAPHY["translation_color"], "#e8e0d2")
        default = normalize_typography(None)
        self.assertIsNone(default["translation_size"])
        self.assertEqual(default["translation_color"], "#e8e0d2")
        custom = normalize_typography(
            {"translation_size": 48, "translation_color": "#aabbcc"}
        )
        self.assertEqual(custom["translation_size"], 48)
        self.assertEqual(custom["translation_color"], "#aabbcc")
        clamped = normalize_typography(
            {"translation_size": 999, "translation_color": "not-a-color"}
        )
        self.assertEqual(clamped["translation_size"], 160)
        self.assertEqual(clamped["translation_color"], "#e8e0d2")
        tiny = normalize_typography({"translation_size": 1})
        self.assertEqual(tiny["translation_size"], 12)

    def test_presentation_hash_changes_with_translation_fields(self):
        base = presentation_hash({}, {})
        self.assertEqual(base, presentation_hash({}, normalize_typography({})))
        self.assertNotEqual(
            base,
            presentation_hash({}, {"translation_color": "#ff0000"}),
        )
        self.assertNotEqual(
            base,
            presentation_hash({}, {"translation_size": 44}),
        )


class TranslationRenderTests(unittest.TestCase):
    def setUp(self):
        self.profile = get_profile("landscape_1080p")
        self.lyric_color = (255, 0, 0, 255)
        self.sung_color = (0, 0, 255, 255)
        self.translation_color = (0, 255, 0, 255)

    def test_without_translation_layout_and_pixels_match_previous_render(self):
        plain = make_line("một hai")
        empty = make_line("một hai", translation="   ")
        layout_plain = _render_text_pair(
            plain, self.profile, 56, lyric_color=self.lyric_color, sung_color=self.sung_color
        )
        layout_empty = _render_text_pair(
            empty, self.profile, 56, lyric_color=self.lyric_color, sung_color=self.sung_color
        )
        self.assertEqual(layout_plain["white"].size, layout_empty["white"].size)
        self.assertEqual(layout_plain["white"].tobytes(), layout_empty["white"].tobytes())
        self.assertEqual(layout_plain["gold"].tobytes(), layout_empty["gold"].tobytes())
        self.assertNotIn("translation", layout_plain)
        self.assertNotIn("translation", layout_empty)
        strip_plain = _draw_strip(layout_plain, 0.5, self.profile)
        strip_empty = _draw_strip(layout_empty, 0.5, self.profile)
        self.assertEqual(strip_plain.tobytes(), strip_empty.tobytes())
        # No English color anywhere when there is no translation.
        self.assertIsNone(color_bbox(strip_plain, (0, 255, 0)))

    def test_translation_is_static_below_vietnamese_and_not_gold_filled(self):
        line = make_line("một hai", translation="One two")
        layout = _render_text_pair(
            line,
            self.profile,
            56,
            lyric_color=self.lyric_color,
            sung_color=self.sung_color,
            translation_color=self.translation_color,
            shadow=False,
        )
        self.assertIn("translation", layout)
        early = _draw_strip(layout, 0.0, self.profile)
        late = _draw_strip(layout, 1.0, self.profile)
        vi_early = color_bbox(early, (255, 0, 0))
        vi_late = color_bbox(late, (0, 0, 255))
        en_early = color_bbox(early, (0, 255, 0))
        en_late = color_bbox(late, (0, 255, 0))
        self.assertIsNotNone(vi_early)
        self.assertIsNotNone(vi_late)
        self.assertIsNotNone(en_early)
        self.assertIsNotNone(en_late)
        # English sits below the Vietnamese text and never becomes sung/gold.
        self.assertGreaterEqual(en_early[1], vi_early[3] - 2)
        self.assertEqual(en_early, en_late)
        self.assertEqual(
            color_count(early, (0, 255, 0)),
            color_count(late, (0, 255, 0)),
        )
        # The bar is taller than the Vietnamese-only bar.
        plain_layout = _render_text_pair(
            make_line("một hai"), self.profile, 56, lyric_color=self.lyric_color
        )
        plain_strip = _draw_strip(plain_layout, 0.0, self.profile)
        self.assertEqual(
            color_count(early, (8, 6, 4), tolerance=2) > color_count(
                plain_strip, (8, 6, 4), tolerance=2
            ),
            True,
        )

    def test_long_english_wraps_and_shrinks_without_changing_vietnamese_font(self):
        long_vi_words = " ".join(f"chữ{index}" for index in range(30))
        plain = make_line(long_vi_words)
        translated = make_line(long_vi_words, translation=" ".join(["translated"] * 40))
        size_plain = _fit_lyric_font_size([plain], self.profile)
        size_translated = _fit_lyric_font_size([translated], self.profile)
        self.assertEqual(size_plain, size_translated)
        layout_plain = _render_text_pair(plain, self.profile, size_plain)
        layout = _render_text_pair(translated, self.profile, size_plain)
        self.assertEqual(layout["white"].size, layout_plain["white"].size)
        self.assertEqual(layout["white"].tobytes(), layout_plain["white"].tobytes())
        self.assertEqual(layout["boxes"], layout_plain["boxes"])
        translation = layout["translation"]
        total_height = (
            layout["white"].height
            + layout["translation_gap"]
            + translation.height
            + BAR_PADDING_Y
        )
        self.assertLessEqual(total_height, self.profile.strip_rect[3])
        self.assertLess(translation.height, layout["translation_gap"] + 200)
        strip = _draw_strip(layout, 0.5, self.profile)
        self.assertEqual(strip.height, self.profile.strip_rect[3])
        # English is at most two rendered rows; check its image height is bounded.
        self.assertLessEqual(
            translation.height,
            2 * (layout["white"].height) + 20,
        )

    def test_long_translation_keeps_readable_floor_and_ellipsis(self):
        floor = _translation_min_size(56)
        self.assertGreaterEqual(floor, 20)
        for word_count in (40, 80):
            text = " ".join(["translated"] * word_count)
            fitted = _fit_translation_layout(
                text,
                self.profile,
                vietnamese_size=56,
                max_height=150,
                row_gap=10,
                stroke=0,
            )
            self.assertGreaterEqual(int(getattr(fitted["font"], "size", 0)), floor)
            self.assertLessEqual(fitted["height"], 150)
            self.assertLessEqual(len(fitted["rows"]), 2)
            self.assertTrue(fitted["truncated"])
            self.assertTrue(fitted["rows"][-1].endswith("…"))
        custom = _fit_translation_layout(
            " ".join(["translated"] * 80),
            self.profile,
            vietnamese_size=56,
            max_height=150,
            row_gap=10,
            stroke=0,
            base_size=16,
        )
        self.assertGreaterEqual(int(getattr(custom["font"], "size", 0)), 16)
        self.assertLessEqual(custom["height"], 150)
        self.assertTrue(custom["truncated"])

    def test_translation_size_override_sets_base_english_size(self):
        line = make_line("một", translation="Hello")
        default = _render_text_pair(line, self.profile, 56)
        larger = _render_text_pair(
            line, self.profile, 56, translation_size=64, shadow=False
        )
        smaller = _render_text_pair(
            line, self.profile, 56, translation_size=20, shadow=False
        )
        self.assertGreater(larger["translation"].height, default["translation"].height)
        self.assertLess(smaller["translation"].height, default["translation"].height)

    def test_translation_color_override_is_used(self):
        line = make_line("một", translation="Hello")
        layout = _render_text_pair(
            line,
            self.profile,
            56,
            translation_color=(200, 100, 50, 255),
            shadow=False,
        )
        strip = _draw_strip(layout, 0.0, self.profile)
        self.assertIsNotNone(color_bbox(strip, (200, 100, 50)))

    def test_countdown_shows_translation_with_the_lyric(self):
        line = make_line("một hai", start=20.0, end=21.0, translation="One two")
        layout = _render_text_pair(
            line,
            self.profile,
            56,
            lyric_color=self.lyric_color,
            sung_color=self.sung_color,
            translation_color=self.translation_color,
            shadow=False,
        )
        strip = _draw_strip(layout, 20.0, self.profile)
        self.assertIsNotNone(color_bbox(strip, (0, 255, 0)))
        countdown = _draw_countdown(
            layout,
            3,
            self.profile,
            sung_color=self.sung_color,
            bar_color=(8, 6, 4, 196),
        )
        # The upcoming Vietnamese line is previewed during countdown; its
        # English subtitle must appear at the same time.
        self.assertIsNotNone(color_bbox(countdown, (0, 255, 0)))
        blank = Image.new("RGBA", (self.profile.width, self.profile.strip_rect[3]), (0, 0, 0, 0))
        frame = _frame_at(
            [layout],
            17.0,
            blank,
            self.profile,
            lyric_color=self.lyric_color,
            sung_color=self.sung_color,
            bar_color=(8, 6, 4, 196),
        )
        self.assertIsNotNone(color_bbox(frame, (0, 255, 0)))

    def test_interlude_stays_without_translation(self):
        line = make_line("một", start=0.0, end=1.0, translation="One")
        layout = _render_text_pair(
            line,
            self.profile,
            56,
            lyric_color=self.lyric_color,
            translation_color=self.translation_color,
        )
        blank = Image.new("RGBA", (self.profile.width, self.profile.strip_rect[3]), (0, 0, 0, 0))
        frame = _frame_at(
            [layout],
            10.0,
            blank,
            self.profile,
            interludes=[
                {
                    "start": 5.0,
                    "end": 15.0,
                    "text": "Nhạc dạo",
                    "next_line": "One",
                    "show_next_line": True,
                }
            ],
            lyric_color=self.lyric_color,
            bar_color=(8, 6, 4, 196),
        )
        self.assertIsNone(color_bbox(frame, (0, 255, 0)))

    def test_bottom_left_subtitle_reserve_keeps_translation_bar_above_subtitle(self):
        chapter = {
            "id": "ch01",
            "label": "Chương 1",
            "title": "Bài 1",
            "start": 0.0,
            "end": 10.0,
            "subtitle_start": 0.5,
            "subtitle_end": 10.0,
            "subtitle": "Chương 1 · Bài 1",
            "rest_position": "bottom_left",
        }
        style = {"rest_position": "bottom_left", "subtitle_size": 34}
        reserve = _bottom_subtitle_reserve(chapter, style, self.profile, 0)
        self.assertGreater(reserve, 0)
        line = make_line("một hai", start=1.0, end=3.0, translation="One two")
        layout = _render_text_pair(
            line,
            self.profile,
            56,
            lyric_color=self.lyric_color,
            translation_color=self.translation_color,
            shadow=False,
            reserved_bottom=reserve,
        )
        content = layout["white"].height + layout["translation_gap"] + layout["translation"].height
        self.assertLessEqual(content + BAR_PADDING_Y, self.profile.strip_rect[3] - reserve)
        strip = _draw_strip(
            layout, 1.5, self.profile, bar_color=(8, 6, 4, 196), reserved_bottom=reserve
        )
        # Bar pixels (exact bar color) must stop above the reserved subtitle band.
        pixels = strip.load()
        bar_ys = [
            y
            for y in range(strip.height)
            for x in range(0, strip.width, 8)
            if pixels[x, y] == (8, 6, 4, 196)
        ]
        self.assertTrue(bar_ys)
        self.assertLess(max(bar_ys), self.profile.strip_rect[3] - reserve + 1)
        # The subtitle is still painted (on top) by _frame_at.
        blank = Image.new("RGBA", (self.profile.width, self.profile.strip_rect[3]), (0, 0, 0, 0))
        frame = _frame_at(
            [layout],
            1.5,
            blank,
            self.profile,
            chapters=[chapter],
            chapter_style={**style, "subtitle_color": "#ffcc00"},
            lyric_color=self.lyric_color,
            bar_color=(8, 6, 4, 196),
        )
        self.assertIsNotNone(color_bbox(frame, (255, 204, 0)))

    def test_above_lyrics_band_keeps_its_height(self):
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
        style = {"rest_position": "above_lyrics", "subtitle_size": 34}
        band = 70
        line = make_line("một", start=1.0, end=3.0, translation="One")
        layout = _render_text_pair(
            line,
            self.profile,
            56,
            lyric_color=self.lyric_color,
            translation_color=self.translation_color,
        )
        blank = Image.new("RGBA", (self.profile.width, self.profile.strip_rect[3] + band), (0, 0, 0, 0))
        frame = _frame_at(
            [layout],
            1.5,
            blank,
            self.profile,
            chapters=[chapter],
            chapter_style=style,
            lyric_color=self.lyric_color,
            band=band,
        )
        self.assertEqual(frame.height, self.profile.strip_rect[3] + band)
        # Translation still appears below the Vietnamese text inside the strip.
        self.assertIsNotNone(color_bbox(frame, (0, 255, 0)))

    def test_picture_identity_changes_with_translation_and_typography(self):
        build = BackgroundBuild(
            path=__import__("pathlib").Path("bg.mp4"),
            hash="sha256:" + "a" * 64,
            profile_id="landscape_1080p",
            profile_fingerprint="b" * 64,
            width=1920,
            height=1080,
            fps=30,
            total_frames=30,
            cover_frames=0,
            song_frames=30,
            image_frames=30,
        )
        base_lines = [make_line("một hai")]
        translated = [make_line("một hai", translation="One two")]
        changed = [make_line("một hai", translation="One two!")]
        first = _picture_identity(build, base_lines)
        second = _picture_identity(build, translated)
        third = _picture_identity(build, changed)
        self.assertNotEqual(first, second)
        self.assertNotEqual(second, third)
        self.assertNotEqual(
            second,
            _picture_identity(
                build,
                translated,
                typography={"translation_color": "#ff0000"},
            ),
        )
        self.assertGreaterEqual(PICTURE_BUILDER_VERSION, 5)

    def test_display_windows_shared_with_srt_renderer(self):
        lines = [
            make_line("một", start=0.0, end=1.0, translation="One"),
            make_line("hai", start=1.2, end=2.0, translation="Two"),
        ]
        layouts = [
            {
                "white": Image.new("RGBA", (1, 1)),
                "gold": Image.new("RGBA", (1, 1)),
                "boxes": [],
                "words": line["words"],
                "start": line["start"],
                "end": line["end"],
            }
            for line in lines
        ]
        windows = display_windows(lines)
        self.assertAlmostEqual(windows[0][0], 0.0)
        self.assertAlmostEqual(windows[0][1], 1.0)
        self.assertAlmostEqual(windows[1][0], 1.0)
        self.assertAlmostEqual(windows[1][1], 2.7)
        # Renderer cue_at uses the same window: line 2 (index 1) is visible at 1.3.
        blank = Image.new("RGBA", (self.profile.width, self.profile.strip_rect[3]), (0, 0, 0, 0))
        frame = _frame_at(
            layouts,
            1.3,
            blank,
            self.profile,
            lyric_color=self.lyric_color,
            bar_color=(8, 6, 4, 196),
        )
        self.assertIsNotNone(frame.getbbox())
        self.assertIsNone(
            _frame_at(
                layouts,
                2.9,
                blank,
                self.profile,
                bar_color=(8, 6, 4, 196),
            ).getbbox()
        )


class TranslationVideoIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.image = self.root / "bg.png"
        Image.new("RGB", (320, 180), (0, 0, 0)).save(self.image)
        self.audio = self.root / "audio.wav"
        with wave.open(str(self.audio), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(8000)
            count = int(1.0 * 8000)
            handle.writeframes(b"".join(struct.pack("<h", 0) for _ in range(count)))
        self.profile = replace(
            get_profile("landscape_1080p"),
            width=320,
            height=180,
            fps=10,
            strip_rect=(0, 60, 320, 120),
            lyric_font_size=20,
            max_lyric_width=280,
            lyric_row_gap=4,
            cover_title_size=24,
            cover_artist_size=16,
            cover_line_size=12,
            cover_max_width=280,
        )

    def tearDown(self):
        self.folder.cleanup()

    def test_render_videos_draws_translation_in_output_frame(self):
        from karaoke.background import render_videos

        lines = [
            {
                "text": "xin chào",
                "translation_en": "Hello world",
                "start": 0.1,
                "end": 0.8,
                "words": [
                    {"text": "xin", "start": 0.1, "end": 0.4},
                    {"text": "chào", "start": 0.4, "end": 0.8},
                ],
            }
        ]
        with patch("karaoke.background.get_profile", return_value=self.profile):
            result = render_videos(
                lines=lines,
                title="Bài",
                artist="Tác giả",
                cover_line="",
                cover_photo=self.image,
                background_images=[self.image],
                original_audio=self.audio,
                instrumental_audio=self.audio,
                output_dir=self.root,
                vocal_name="vocal.mp4",
                instrumental_name="inst.mp4",
                cover_duration=0.2,
                image_duration=0.5,
                background_effects=[],
                typography={
                    "lyric_color": "#ff0000",
                    "sung_color": "#0000ff",
                    "translation_color": "#00ff00",
                    "bar_opacity": 0,
                    "shadow": False,
                },
                output_profile="landscape_1080p",
                log=lambda _message: None,
            )
        frame_path = self.root / "frame.png"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                "0.7",
                "-i",
                str(result.vocal),
                "-frames:v",
                "1",
                str(frame_path),
            ],
            check=True,
            capture_output=True,
        )
        with Image.open(frame_path) as opened:
            frame = opened.convert("RGB")
        pixels = frame.load()
        green_rows = []
        for y in range(self.profile.height):
            for x in range(self.profile.width):
                r, g, b = pixels[x, y]
                if g > 120 and g > r + 60 and g > b + 60:
                    green_rows.append(y)
                    break
        self.assertTrue(green_rows, "translation pixels were not drawn")
        self.assertGreaterEqual(min(green_rows), self.profile.strip_rect[1])


if __name__ == "__main__":
    unittest.main()
