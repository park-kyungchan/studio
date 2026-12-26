import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

from studio import parse as parsemod


def _parse_events(path: Path, ext: str, stem: str, sep: str | None = None) -> list[dict]:
    bf = tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False)
    try:
        parsemod._child_parse(path, ext, stem, bf, sep=sep)
        bf.seek(0)
        return [json.loads(ln) for ln in bf if ln.strip()]
    finally:
        bf.close()
        os.unlink(bf.name)


class IntakeBreakTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="studio_breaks_")
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    # studio/parse.py:155,181 — breaks README.md:27 promise that unquoted thousands amounts like "185,000" are never guessed as comma-separated CSV
    def test_01_csv_detect_sep_splits_korean_won_and_suffixed_amounts(self):
        cases = [
            ("won", "김가나 185,000원\n이다라 92,500원\n"),
            ("won_with_space", "김가나 185,000 원\n이다라 92,500 원\n"),
            ("parens", "김가나 (185,000)\n이다라 (92,500)\n"),
            ("trailing_space", "김가나 185,000 \n이다라 92,500 \n"),
            ("quoted_name_and_won", '"김가나",185,000원\n"이다라",92,500원\n'),
        ]
        for label, body in cases:
            with self.subTest(label=label):
                self.assertIsNone(
                    parsemod._detect_csv_sep(body),
                    f"expected None (ask user via --sep) instead of splitting {body!r} on ','",
                )
                p = self.root / f"{label}.csv"
                p.write_text(body, encoding="utf-8")
                evs = _parse_events(p, ".csv", label)
                done = evs[-1]
                self.assertEqual(done["kind"], "csv")
                self.assertEqual(done["read_status"], "partial (separator unknown)")
                self.assertEqual(done["extracted_text"].splitlines(), body.splitlines())

    # studio/parse.py:150,154 — breaks README.md:28 promise that .txt files are stored verbatim line by line with 1-based line numbers
    def test_04_collect_lines_splits_unicode_line_sep_and_control_breaks(self):
        for label, sep in [
            ("line_separator", "\u2028"),
            ("paragraph_separator", "\u2029"),
            ("vertical_tab", "\x0b"),
            ("form_feed", "\x0c"),
        ]:
            with self.subTest(label=label):
                content = f"[김가나] [오전 9:10] 첫부분{sep}둘째부분\n[이다라] [오전 9:11] 네\n"
                p = self.root / f"{label}.txt"
                p.write_text(content, encoding="utf-8")
                done = _parse_events(p, ".txt", label)[-1]
                self.assertEqual(done["kind"], "text")
                self.assertEqual(
                    done["extracted_text"],
                    content.rstrip("\n"),
                    f"{label} character {sep!r} was dropped and replaced by '\\n', shifting line numbers",
                )

    # studio/parse.py:125,128 — breaks README.md:28 promise that damaged EXIF marks place_status as unchecked
    def test_05_inspect_exif_reports_absent_for_damaged_exif_subifd(self):
        ifd0_entry = struct.pack("<HHII", 0x8769, 4, 1, 5000)  # Exif SubIFD pointer past end of TIFF payload
        tiff = b"II" + struct.pack("<HI", 42, 8) + struct.pack("<H", 1) + ifd0_entry + struct.pack("<I", 0)
        app1 = b"Exif\x00\x00" + tiff
        p = self.root / "damaged_subifd.jpg"
        p.write_bytes(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9")
        _taken, place_status = parsemod._inspect_exif(p, ".jpg")
        self.assertEqual(
            place_status,
            "unchecked",
            "truncated/damaged Exif SubIFD pointer must mark place_status as 'unchecked', not 'absent'",
        )


if __name__ == "__main__":
    unittest.main()
