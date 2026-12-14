#!/usr/bin/env python3
"""Font rasterization, error detection, and real OCR pipeline regressions."""

from itertools import combinations
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

import dbm_binary_font as binary
import ocr_logs

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "DBM-Retail/DBM-Core/fonts/DBMBinary.ttf"
ASCII = "".join(chr(value) for value in range(32, 127))
EVENT = ("23.45: ENCOUNTER_TIMELINE_EVENT_ADDED: fired for eventID: 12 with spellID: "
         "1234567 with spellName: A Test and duration: 31.965 (Rounded: 32) and state: 0")


def render(path: Path, lines: list[str], size: int = 24, color="white") -> Image.Image:
    font = ImageFont.truetype(str(FONT), size)
    framed = [binary.START + line + binary.END
              for line in [f"{binary.PAGE_HEADER}{len(lines)}", *lines]]
    width = max(int(font.getlength(line)) for line in framed) + 60
    image = Image.new("RGB", (width, (size + 8) * len(framed) + 40), "black")
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(framed):
        draw.text((20, 20 + index * (size + 8)), line, font=font, fill=color)
    image.save(path)
    return image


class CodeTests(unittest.TestCase):
    def test_all_ascii_and_single_double_bit_errors(self):
        for value in range(32, 127):
            bits = binary.codeword(value)
            self.assertEqual(binary.decode_word(bits), chr(value))
            for count in (1, 2):
                for indices in combinations(range(12), count):
                    damaged = list(bits)
                    for index in indices:
                        damaged[index] ^= 1
                    with self.assertRaises(binary.BinaryDecodeError):
                        binary.decode_word(tuple(damaged))

    def test_unsupported_values(self):
        for value in (0, 10, 31, 127):
            with self.assertRaises(binary.BinaryDecodeError):
                binary.decode_word(binary.codeword(value))

    def test_font_rebuild_is_reproducible(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "font.ttf"
            binary.build_font(output)
            self.assertEqual(output.read_bytes(), FONT.read_bytes())

    def test_font_declares_latin_regular_unrestricted_metadata(self):
        from fontTools.ttLib import TTFont
        with TTFont(FONT) as font:
            metadata = font["OS/2"]
            self.assertEqual(metadata.ulCodePageRange1, 1)
            self.assertEqual(metadata.ulCodePageRange2, 0)
            self.assertEqual(metadata.fsSelection, 0x40)
            self.assertEqual(metadata.fsType, 0)


class OCRCoverageTests(unittest.TestCase):
    def test_text_pipeline_retains_all_event_families_and_unknown_text(self):
        rows = [
            f"1.00: {event} fired for nameplate1: Test unit's Test spell (123)"
            for event in ocr_logs.UNIT_EVENTS
            if event != "UNIT_COMBAT"
        ] + [
            "1.00: UNIT_COMBAT fired for nameplate1: Test unit [Action:WOUND FlagText: Amount:123 SchoolMask:4]",
            "1.01: CHAT_MSG_MONSTER_EMOTE: fired: Test emote",
            "1.02: ENCOUNTER_END: event fired: 1 Test boss 14 20 1",
            "1.03: NEW_UNKNOWN_EVENT: preserve this payload",
            "unreadable continuation ???",
        ]
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "page.png").touch()
            result = subprocess.CompletedProcess([], 0, "\n".join(rows), "")
            with patch.object(ocr_logs.subprocess, "run", return_value=result) as run:
                output = ocr_logs.ocr_folder(directory, capture_format="text")
            self.assertEqual(run.call_count, 3)
            self.assertEqual(output, ["=== page.png ===", *rows])
            for filename in ocr_logs.LOG_VARIANT_FILENAMES:
                self.assertEqual(Path(directory, filename).read_text().splitlines(), output)
            issues = ocr_logs.audit_ocr_lines(output)
            self.assertEqual(len(issues), 3, issues)
            self.assertTrue(any("UNRECOGNIZED DEBUG ROW [page.png, log line" in issue
                                and "NEW_UNKNOWN_EVENT" in issue for issue in issues))
            self.assertTrue(any("WRAPPED TEXT" in issue and "unreadable continuation" in issue for issue in issues))

    def test_header_repairs_do_not_guess_payload_values(self):
        line = "2,50: unit spellcast channel start fired for target: Rouncied spell (123)"
        repaired = ocr_logs.normalize_ocr_line(line)
        self.assertIn("2.50: UNIT_SPELLCAST_CHANNEL_START fired for target:", repaired)
        chat = "2.51: CHAT_MSG_MONSTER_EMOTE: fired: unit spellcast start fired for target"
        self.assertEqual(ocr_logs.normalize_ocr_line(chat), chat)
        combat = "3.00: UNIT_COMBAT fired for target: Test [Action:W0UND FlagText: Amount:l23 SchoolMask:l6]"
        self.assertEqual(ocr_logs.normalize_ocr_line(combat), combat)
        self.assertTrue(any("MALFORMED UNIT_COMBAT PAYLOAD" in issue
                            for issue in ocr_logs.audit_ocr_lines(["=== page.png ===", combat])))
        valid = combat.replace("W0UND", "WOUND").replace("l23", "123").replace("l6", "16")
        self.assertEqual(ocr_logs.audit_ocr_lines(["=== page.png ===", valid]), [])
        malformed_cast = "3.01: UNIT_SPELLCAST_START fired for target: Test spell (l23)"
        self.assertTrue(any("MISSING/MALFORMED CAST SPELL ID" in issue
                            for issue in ocr_logs.audit_ocr_lines([malformed_cast])))

    def test_consensus_does_not_replace_shifted_unit_or_chat_rows(self):
        cast = "1.00: UNIT_SPELLCAST_START fired for target: Test spell (123)"
        emote = "2.00: CHAT_MSG_MONSTER_EMOTE: fired: Test emote"
        result = ocr_logs._consensus_pages([
            [("page.png", [cast, emote])],
            [("page.png", [emote])],
            [("page.png", [emote])],
        ])
        self.assertEqual(result, [("page.png", [cast, emote])])
        other_unit = cast.replace("target:", "nameplate1:")
        result = ocr_logs._consensus_pages([
            [("page.png", [cast, other_unit])],
            [("page.png", [other_unit])],
            [("page.png", [other_unit])],
        ])
        self.assertEqual(result, [("page.png", [cast, other_unit])])

    def test_audit_exposes_pass_only_rows_and_preserves_reviewed_cache(self):
        cast = "1.00: UNIT_SPELLCAST_START fired for target: Test spell (123)"
        emote = "2.00: CHAT_MSG_MONSTER_EMOTE: fired: Test emote"
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "page.png").touch()
            canonical = Path(directory, "log.txt")
            canonical.write_text(f"=== page.png ===\n{emote}\n")
            original = canonical.read_bytes()
            Path(directory, "log2.txt").write_text(f"=== page.png ===\n{cast}\nunknown fragment\n")
            with patch.object(ocr_logs, "ocr_folder", side_effect=AssertionError("Cache overwritten")):
                ocr_logs.process_folders([directory], capture_format="text")
            self.assertEqual(canonical.read_bytes(), original)
            report = Path(directory, "ocr_issues.txt").read_text()
            self.assertIn("OCR PASS ROW NOT MATCHED IN CANONICAL [page.png, log2.txt line 2]", report)
            self.assertIn("unknown fragment", report)
            self.assertIn("log2.txt line 3", report)

    def test_empty_baseline_is_reported_instead_of_hiding_page(self):
        pages = [[("empty.png", [])] for _ in range(3)]
        lines = ocr_logs._flatten_pages(ocr_logs._consensus_pages(pages))
        self.assertEqual(lines, ["=== empty.png ==="])
        self.assertTrue(any("EMPTY OCR PAGE [empty.png]" in issue for issue in ocr_logs.audit_ocr_lines(lines)))

    def test_tesseract_failure_is_not_an_empty_success(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "page.png").touch()
            with patch.object(ocr_logs.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "tesseract")):
                with self.assertRaises(subprocess.CalledProcessError):
                    ocr_logs.ocr_folder(directory, capture_format="text")


class RasterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "capture.png"

    def test_printable_ascii_spaces_case_and_multiline(self):
        for size in (12, 24, 36, 48):
            with self.subTest(size=size):
                lines = [ASCII, "  leading and trailing spaces  ", EVENT]
                render(self.path, lines, size)
                self.assertEqual(binary.decode_image(self.path, required=True), lines)

    def test_native_color_spans_and_lossy_capture(self):
        for color in ("yellow", "#69CCF0", "#D8B4FE", "white"):
            with self.subTest(color=color):
                image = render(self.path, [EVENT], color=color)
                jpeg = self.path.with_suffix(".jpg")
                image.save(jpeg, quality=90)
                self.assertEqual(binary.decode_image(jpeg, required=True), [EVENT])

    def test_one_pixel_locator_edge_loss_in_colored_span(self):
        image = render(self.path, [EVENT])
        draw = ImageDraw.Draw(image)
        # Only the middle span's locator tops cross the highest threshold.
        # Data cells remain untouched; prefix/suffix retain the shared baseline.
        for index in range(len(binary.START), len(binary.START) + len(EVENT)):
            x = 20 + index * 16
            draw.rectangle((x, 56, x + 1, 56), fill=(150, 150, 150))
        image.save(self.path)
        with Image.open(self.path) as source:
            body_rails = [rail for rail in binary._rails(source, 160) if rail.top >= 56]
            self.assertEqual({rail.top for rail in body_rails}, {56, 57})
            for threshold in (96, 128, 160):
                with self.subTest(threshold=threshold):
                    self.assertEqual(
                        binary._decode_threshold(source, threshold, required=True),
                        [f"{binary.PAGE_HEADER}1", EVENT],
                    )
        self.assertEqual(binary.decode_image(self.path, required=True), [EVENT])
        output = ocr_logs.ocr_folder(str(self.path.parent), capture_format="binary")
        self.assertIn(EVENT, output)

    def test_wrong_font_and_empty_capture(self):
        image = Image.new("RGB", (800, 100), "black")
        ImageDraw.Draw(image).text((20, 20), EVENT, fill="white")
        image.save(self.path)
        self.assertIsNone(binary.decode_image(self.path))
        with self.assertRaises(binary.BinaryDecodeError):
            binary.decode_image(self.path, required=True)

    def test_clipping_and_missing_prefix_are_errors(self):
        image = render(self.path, [EVENT])
        for cropped in (image.crop((0, 0, image.width - 80, image.height)),
                        image.crop((150, 0, image.width, image.height))):
            cropped.save(self.path)
            with self.assertRaises(binary.BinaryDecodeError):
                binary.decode_image(self.path, required=True)

    def test_bad_cell_is_not_repaired(self):
        image = render(self.path, ["A"])
        # Size 24: 2 pixels/cell, 16 pixels/glyph, ink starts at y=24.
        index = len(binary.START)
        x = 20 + index * 16 + 4
        y = 24 + 24 + 8
        ImageDraw.Draw(image).rectangle((x, y, x + 1, y + 1), fill="white")
        image.save(self.path)
        with self.assertRaises(binary.BinaryDecodeError):
            binary.decode_image(self.path, required=True)

    def test_pipeline_preserves_exact_binary_and_three_pass_files(self):
        render(self.path, [EVENT])
        with patch.object(ocr_logs.subprocess, "run", side_effect=AssertionError("Tesseract on binary")):
            lines = ocr_logs.ocr_folder(str(self.path.parent), capture_format="binary")
        self.assertIn(EVENT, lines)
        self.assertIn(ocr_logs.BINARY_CACHE_MARKER, lines)
        for filename in ocr_logs.LOG_VARIANT_FILENAMES:
            self.assertIn(EVENT, (self.path.parent / filename).read_text())

    def test_binary_pipeline_retains_new_events_and_unknown_rows_exactly(self):
        rows = [
            "2.00: UNIT_SPELLCAST_START fired for nameplate1: Rouncied (123)",
            "2.01: UNIT_COMBAT fired for target: Test [Action:WOUND FlagText: Amount:123 SchoolMask:16]",
            "2.02: NAME_PLATE_UNIT_REMOVED fired for nameplate1: unit unavailable",
            "2.03: UNKNOWN_NEW_ROW preserve exact ASCII",
        ]
        render(self.path, rows)
        with patch.object(ocr_logs.subprocess, "run", side_effect=AssertionError("Tesseract on binary")):
            output = ocr_logs.ocr_folder(str(self.path.parent), capture_format="binary")
        self.assertEqual(output, ["=== capture.png ===", ocr_logs.BINARY_CACHE_MARKER, *rows])

    def test_mixed_pages_use_real_english_tesseract_and_keep_binary_exact(self):
        render(self.path, [EVENT])
        text_image = Image.new("RGB", (1800, 120), "black")
        font = ImageFont.load_default(size=24)
        line = "24.00: ENCOUNTER_WARNING: spellID: 1234567 severity: 1"
        ImageDraw.Draw(text_image).text((20, 25), line, font=font, fill="white")
        text_image.save(self.path.parent / "page2.png")
        output = ocr_logs.ocr_folder(str(self.path.parent))
        self.assertIn(EVENT, output)
        self.assertTrue(any("ENCOUNTER_WARNING" in item and "1234567" in item for item in output))

    def test_failed_force_keeps_reviewed_canonical_cache(self):
        image = render(self.path, [EVENT])
        image.crop((0, 0, image.width - 50, image.height)).save(self.path)
        cache = self.path.parent / ocr_logs.LOG_FILENAME
        cache.write_text("reviewed canonical evidence\n")
        with self.assertRaises(binary.BinaryDecodeError):
            ocr_logs.process_folders([str(self.path.parent)], force=True, capture_format="binary")
        self.assertEqual(cache.read_text(), "reviewed canonical evidence\n")
        self.assertFalse((self.path.parent / "log1.txt").exists())

    def test_binary_sections_bypass_english_repairs(self):
        exact = "24.00: ENCOUNTER_WARNING: spellID: 1234567 spellName: Rouncied"
        lines = ["=== a.png ===", ocr_logs.BINARY_CACHE_MARKER, exact,
                 "=== b.png ===", "25.00: ENCOUNTER_WARNING: spellID: 1234567"]
        processed, _ = ocr_logs._postprocess_capture_lines(lines)
        self.assertEqual(processed, lines)

    def test_normalize_preserves_binary_but_still_repairs_english(self):
        exact = "24.00: ENCOUNTER_WARNING: spellID: 1234567 spellName: Rouncied"
        cache = self.path.parent / ocr_logs.LOG_FILENAME
        cache.write_text("\n".join([
            "=== binary.png ===", ocr_logs.BINARY_CACHE_MARKER, exact,
            "=== english.png ===",
            "25.00: ENCOUNTER_WARNING: spellID: 1234567 (Rouncied: 32)",
        ]) + "\n")
        with patch.object(ocr_logs, "LOG_ROOTS", (str(self.path.parent),)):
            ocr_logs.normalize_cached_logs()
        output = cache.read_text()
        self.assertIn(exact, output)
        self.assertIn("(Rounded: 32)", output)

    def test_text_mode_works_without_python_site_packages(self):
        image = Image.new("RGB", (1600, 100), "black")
        ImageDraw.Draw(image).text(
            (20, 20), "24.00: ENCOUNTER_WARNING: spellID: 1234567 severity: 1",
            font=ImageFont.load_default(size=24), fill="white",
        )
        image.save(self.path)
        result = subprocess.run([
            sys.executable, "-S", str(ROOT / "Agent Tools/ocr_logs.py"),
            "--folder", str(self.path.parent), "--capture-format", "text",
        ], capture_output=True, text=True, check=True)
        self.assertIn("done", result.stdout)
        self.assertIn("ENCOUNTER_WARNING", (self.path.parent / "log.txt").read_text())

    def test_partial_or_missing_body_row_cannot_pass_as_complete_page(self):
        image = render(self.path, ["first row", "last row"])
        # Retain the header and first row but remove all/most of the last row.
        for bottom in (80, 90):
            image.crop((0, 0, image.width, bottom)).save(self.path)
            with self.assertRaises(binary.BinaryDecodeError):
                binary.decode_image(self.path, required=True)


if __name__ == "__main__":
    unittest.main()
