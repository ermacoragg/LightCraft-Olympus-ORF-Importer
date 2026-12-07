"""SD gallery metadata, JPEG pairing and confirmation payload regressions."""
from datetime import datetime
import io
from pathlib import Path
import struct
import tempfile
import unittest

from sd_import import card_files, card_jpegs
from sd_preview import confirmed_choice, exif_capture_date


def orf_header(capture, modified, *, endian="<", exif_offset=80):
    data = bytearray(256)
    data[:2] = b"II" if endian == "<" else b"MM"
    struct.pack_into(endian + "HI", data, 2, 0x4F52, 8)
    struct.pack_into(endian + "H", data, 8, 2)
    struct.pack_into(endian + "HHII", data, 10, 306, 2, 20, 200)
    struct.pack_into(endian + "HHII", data, 22, 34665, 4, 1, exif_offset)
    struct.pack_into(endian + "H", data, 80, 1)
    struct.pack_into(endian + "HHII", data, 82, 36867, 2, 20, 160)
    data[160:180] = capture + b"\0"
    data[200:220] = modified + b"\0"
    return data


class SDPreviewTests(unittest.TestCase):
    def test_prefers_capture_date_to_camera_file_timestamp(self):
        for endian in ("<", ">"):
            header = orf_header(b"2026:02:12 11:20:30", b"2026:12:06 10:00:00", endian=endian)
            self.assertEqual(exif_capture_date(io.BytesIO(header), len(header)),
                             datetime(2026, 2, 12, 11, 20, 30))

    def test_invalid_exif_pointer_falls_back_to_tiff_date(self):
        header = orf_header(b"2026:02:12 11:20:30", b"2026:12:06 10:00:00", exif_offset=9999)
        self.assertEqual(exif_capture_date(io.BytesIO(header), len(header)),
                         datetime(2026, 12, 6, 10, 0, 0))
        self.assertIsNone(exif_capture_date(io.BytesIO(b""), 0))

    def test_jpeg_pairing_in_same_directory_and_rejects_ambiguity(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            first = root / "100OMSYS"
            second = root / "101OMSYS"
            first.mkdir()
            second.mkdir()
            paths = [first / "p100.ORF", second / "p100.ORF", first / "P100.JPG",
                     first / "P101.ORF", first / "P101.JPG", first / "P101.jpeg", first / "P102.ORF"]
            for path in paths:
                path.write_bytes(b"fixture")
            (first / "P102.jpg").symlink_to(first / "P100.JPG")
            device = root.stat().st_dev
            self.assertEqual(card_jpegs(card_files(root, device), device),
                             {first / "p100.ORF": first / "P100.JPG"})

    def test_returns_exact_subset_for_both_policies(self):
        for mode in ("new", "replace"):
            self.assertEqual(confirmed_choice({"mode": mode, "ids": [8, 2]}, {2, 4, 8}),
                             (mode, {2, 8}))
        self.assertEqual(confirmed_choice({"mode": "cancel", "ids": []}, {0}), ("cancel", set()))

    def test_rejects_empty_outside_duplicate_and_non_integer_selections(self):
        for selection in ([], [20], [3, 3], [True], ["3"], [3, "an actual path"]):
            with self.assertRaises(ValueError):
                confirmed_choice({"mode": "new", "ids": selection}, {1, 3})


if __name__ == "__main__":
    unittest.main()
