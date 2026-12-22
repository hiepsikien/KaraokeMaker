import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from karaoke.cues import display_windows
from karaoke.srt import format_srt_timestamp, sanitize_srt_text, write_english_srt


def line(text, start, end, translation="", **meta):
    item = {
        "text": text,
        "start": start,
        "end": end,
        "words": [{"text": text, "start": start, "end": end}],
    }
    if translation:
        item["translation_en"] = translation
    item.update(meta)
    return item


class CueWindowTests(unittest.TestCase):
    def test_consecutive_lines_join_at_previous_end(self):
        lines = [line("một", 0.0, 2.0), line("hai", 2.5, 4.0)]
        windows = display_windows(lines)
        self.assertEqual(windows[0], (0.0, 2.0))
        self.assertEqual(windows[1][0], 2.0)
        self.assertAlmostEqual(windows[1][1], 4.7)

    def test_display_start_uses_previous_end_when_gap_is_small(self):
        lines = [line("một", 0.0, 3.0), line("hai", 2.2, 4.0)]
        windows = display_windows(lines)
        self.assertEqual(windows[0], (0.0, 3.0))
        self.assertEqual(windows[1][0], 3.0)

    def test_long_gap_stays_blank_then_previews_line_during_countdown(self):
        lines = [line("một", 0.0, 2.0), line("hai", 20.0, 21.0)]
        windows = display_windows(lines)
        self.assertEqual(windows[0], (0.0, 2.2))
        # The upcoming line (and its English subtitle) is shown during the
        # 5-second countdown before its start time.
        self.assertEqual(windows[1], (15.0, 21.7))

    def test_chapter_start_uses_own_start_and_previous_end_capped(self):
        lines = [
            line("một", 0.0, 1.0),
            line("hai", 5.0, 6.0, chapter_start=True),
            line("ba", 6.2, 7.0),
        ]
        windows = display_windows(lines)
        self.assertEqual(windows[0], (0.0, 1.2))
        self.assertEqual(windows[1][0], 5.0)
        self.assertEqual(windows[1][1], 6.0)
        self.assertEqual(windows[2][0], 6.0)
        self.assertAlmostEqual(windows[2][1], 7.7)

    def test_last_line_extends_point_seven_seconds(self):
        windows = display_windows([line("một", 0.0, 2.0), line("hai", 2.5, 4.0)])
        self.assertAlmostEqual(windows[-1][1], 4.7)


class SrtWriterTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def test_no_translations_creates_no_file_and_returns_none(self):
        destination = self.root / "out" / "song.en.srt"
        result = write_english_srt(destination, [line("một", 0.0, 2.0)])
        self.assertIsNone(result)
        self.assertFalse(destination.exists())
        self.assertFalse(destination.parent.exists())
        self.assertIsNone(write_english_srt(self.root / "x.srt", []))

    def test_writes_formatted_entries_with_cover_offset_and_clamp(self):
        destination = self.root / "sub" / "song.en.srt"
        lines = [
            line("một", 0.0, 2.0, translation="One"),
            line("hai", 2.5, 4.0, translation="Two"),
        ]
        result = write_english_srt(destination, lines, offset=5.0, max_end=9.2)
        self.assertEqual(result, destination)
        content = destination.read_text(encoding="utf-8")
        expected = (
            "1\n"
            "00:00:05,000 --> 00:00:07,000\n"
            "One\n"
            "\n"
            "2\n"
            "00:00:07,000 --> 00:00:09,200\n"
            "Two\n"
        )
        self.assertEqual(content, expected)
        self.assertNotIn("\r\n", content)
        self.assertTrue(content.endswith("Two\n"))

    def test_offset_and_max_end_clamp_last_line_and_drop_empty_entries(self):
        destination = self.root / "song.en.srt"
        lines = [
            line("một", 0.0, 2.0, translation="One"),
            line("hai", 20.0, 21.0, translation="Too late"),
        ]
        # The countdown preview starts at 20-5=15; with +5 offset it starts 20,
        # which is past max_end=19 so the entry is dropped.
        result = write_english_srt(destination, lines, offset=5.0, max_end=19.0)
        self.assertIsNotNone(result)
        content = destination.read_text(encoding="utf-8")
        self.assertIn("One", content)
        self.assertNotIn("Too late", content)
        self.assertEqual(content.count("-->"), 1)
        # Last line itself is clamped to max_end when it still starts earlier.
        # With start=10 the countdown begins at 5 (gap from line 1 end 2 is 8s),
        # so the final entry is 10s -> 16.5s after the +5 offset and clamp.
        lines[1]["start"] = 10.0
        lines[1]["end"] = 11.0
        result = write_english_srt(destination, lines, offset=5.0, max_end=16.5)
        content = destination.read_text(encoding="utf-8")
        self.assertIn("00:00:10,000 --> 00:00:16,500", content)
        self.assertNotIn("16,700", content)

    def test_negative_start_is_clamped_to_zero(self):
        destination = self.root / "song.en.srt"
        lines = [line("một", -1.0, 1.0, translation="One")]
        write_english_srt(destination, lines, offset=0.0)
        content = destination.read_text(encoding="utf-8")
        self.assertIn("00:00:00,000 --> 00:00:01,700", content)

    def test_only_translated_lines_and_sanitized_text(self):
        destination = self.root / "song.en.srt"
        lines = [
            line("một", 0.0, 1.0),
            line(
                "hai",
                1.0,
                2.0,
                translation="Hello\n  world\n\nwith --> arrow",
            ),
            line("ba", 2.0, 3.0, translation="  "),
            line("bốn", 3.0, 4.0, translation="Four"),
        ]
        write_english_srt(destination, lines)
        content = destination.read_text(encoding="utf-8")
        blocks = content.strip().split("\n\n")
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0].splitlines()[0], "1")
        self.assertEqual(blocks[0].splitlines()[2], "Hello world with → arrow")
        self.assertIn("00:00:01,000 --> 00:00:02,000", blocks[0])
        self.assertEqual(blocks[1].splitlines()[0], "2")
        self.assertIn("00:00:03,000 --> 00:00:04,700", blocks[1])
        # No stray arrow marker sequence from the text.
        self.assertNotIn("Hello\n", content)

    def test_chapter_start_and_offsets_match_renderer_windows(self):
        destination = self.root / "suite.en.srt"
        lines = [
            line("một", 50.0, 51.0, translation="One", chapter_start=True, chapter_id="ch01"),
            line("hai", 55.0, 56.0, translation="Two", chapter_start=True, chapter_id="ch02"),
        ]
        ranges = [
            {"id": "ch01", "start": 48.0},
            {"id": "ch02", "start": 53.0},
        ]
        write_english_srt(
            destination, lines, offset=5.0, max_end=62.0, chapter_ranges=ranges
        )
        content = destination.read_text(encoding="utf-8")
        # ch01 starts at 48 (line at 50) and ch02 at 53 (line at 55).
        self.assertIn("00:00:53,000 --> 00:00:56,200", content)
        self.assertIn("00:00:58,000 --> 00:01:01,700", content)

    def test_chapter_start_countdown_is_clamped_to_chapter_start_in_srt(self):
        lines = [
            line(
                "một",
                11.0,
                12.0,
                translation="One",
                chapter_start=True,
                chapter_id="ch01",
            )
        ]
        ranges = [{"id": "ch01", "start": 10.0}]
        windows = display_windows(lines, chapter_ranges=ranges)
        # Line at 11 belongs to chapter starting at 10; a full 5s countdown
        # would start at 6, so it must clamp to 10.
        self.assertEqual(windows[0][0], 10.0)
        self.assertAlmostEqual(windows[0][1], 12.7)

    def test_chapter_start_countdown_does_not_overlap_previous_line(self):
        lines = [
            line("một", 0.0, 1.0, translation="One", chapter_id="ch01"),
            line(
                "hai",
                1.5,
                2.5,
                translation="Two",
                chapter_start=True,
                chapter_id="ch02",
            ),
        ]
        ranges = [
            {"id": "ch01", "start": 0.0, "end": 1.0},
            {"id": "ch02", "start": 1.0, "end": 4.0},
        ]
        windows = display_windows(lines, chapter_ranges=ranges)
        # Previous line normally holds +0.2s (to 1.2), but chapter 2 countdown
        # starts at 1.0; cap the previous line at 1.0 so windows do not overlap.
        self.assertEqual(windows[0], (0.0, 1.0))
        self.assertEqual(windows[1][0], 1.0)
        self.assertAlmostEqual(windows[1][1], 3.2)

        destination = self.root / "boundary.en.srt"
        write_english_srt(destination, lines, chapter_ranges=ranges)
        content = destination.read_text(encoding="utf-8")
        self.assertIn("00:00:00,000 --> 00:00:01,000", content)
        self.assertIn("00:00:01,000 --> 00:00:03,200", content)

    def test_timestamp_and_sanitize_helpers(self):
        self.assertEqual(format_srt_timestamp(0), "00:00:00,000")
        self.assertEqual(format_srt_timestamp(3661.2346), "01:01:01,235")
        self.assertEqual(format_srt_timestamp(-3), "00:00:00,000")
        self.assertEqual(sanitize_srt_text("a --> b\nc"), "a → b c")

    def test_io_error_raises_and_cleans_temp_file(self):
        destination = self.root / "song.en.srt"
        lines = [line("một", 0.0, 1.0, translation="One")]
        with patch("karaoke.srt.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                write_english_srt(destination, lines)
        self.assertFalse(destination.exists())
        leftovers = list(self.root.glob(".*.tmp"))
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
