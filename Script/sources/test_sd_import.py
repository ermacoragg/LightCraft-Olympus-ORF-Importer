"""SD selection policy and filesystem replacement tests on temporary data."""
from datetime import datetime
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import importer as i
import sd_import as sd


class SDTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name).resolve()
        self.library = base / "library"
        self.originals = self.library / "Originals"
        self.card = base / "card"
        self.originals.mkdir(parents=True)
        self.card.mkdir()
        roots = {key: base / value for key, value in
                 {"INPUT": "inbox", "OUTPUT": "output", "ARCHIVE": "archive", "JOBS": "jobs"}.items()}
        for path in roots.values():
            path.mkdir()
        self.addCleanup(patch.stopall)
        patch.multiple(i, **roots, MANIFEST=roots["JOBS"] / "test.json",
                       STOP=threading.Event(), EXPECTED_LIBRARY=str(self.library),
                       plan={"files": [], "other_files": []}).start()
        self.raw = self.card / "DCIM" / "P100.ORF"
        self.raw.parent.mkdir()
        self.raw.write_bytes(b"ORF one")

    def test_folder_watch_reports_only_new_or_changed_orfs(self):
        state = self.card.parent / "watch-state.json"

        def observed():
            return sd.watched_snapshot(self.card, sd.card_files(self.card, self.card.stat().st_dev), state)

        self.assertEqual(list(observed()), [self.raw])
        self.assertEqual(observed(), {})
        newcomer = self.card / "new.ORF"
        newcomer.write_bytes(b"new")
        self.assertEqual(list(observed()), [newcomer])
        self.assertEqual(observed(), {})
        self.raw.write_bytes(b"changed")
        self.assertEqual(list(observed()), [self.raw])
        self.raw.unlink()
        self.assertEqual(observed(), {})
        self.assertNotIn(str(self.raw.relative_to(self.card)), state.read_text())

    def test_manual_folder_checks_source_and_requests_shared_gallery(self):
        with patch.object(sd, "select_source", return_value=0) as handler:
            self.assertEqual(sd.folder(self.card), 0)
        args, keywords = handler.call_args
        self.assertEqual(args[:3], (self.card, self.card.stat().st_dev, self.card.name))
        self.assertTrue(args[3]())
        self.assertEqual(keywords["kind"], "folder")
        self.assertTrue(keywords["show_empty"])

    def test_device_classification(self):
        self.assertTrue(sd.is_card({"BusProtocol": "Secure Digital", "Internal": True}, False))
        self.assertTrue(sd.is_card({"BusProtocol": "USB", "Internal": False, "Removable": True,
                                    "FilesystemType": "exfat"}, False))
        self.assertTrue(sd.is_card({"BusProtocol": "USB", "Internal": False}, True))
        self.assertFalse(sd.is_card({"BusProtocol": "USB", "Internal": False,
                                     "RemovableMediaOrExternalDevice": True}, False))
        self.assertFalse(sd.is_card({"BusProtocol": "Disk Image", "VirtualOrPhysical": "Virtual"}, True))
        self.assertFalse(sd.is_card({"BusProtocol": "USB", "Internal": False,
                                     "APFSVolumeRoles": ["Backup"]}, True))

    def test_scan_skips_symlinks_and_other_formats(self):
        (self.card / "alias.ORF").symlink_to(self.raw)
        (self.card / "nested").symlink_to(self.raw.parent, target_is_directory=True)
        (self.card / "image.jpg").write_bytes(b"accessory")
        self.assertEqual(list(sd.card_files(self.card, self.card.stat().st_dev)), [self.raw])

    def test_copy_retains_card_source_and_refuses_existing_target(self):
        target = i.INPUT / "DCIM" / self.raw.name
        sd.copy_checked(self.raw, target, i.fingerprint(self.raw))
        self.assertEqual(target.read_bytes(), self.raw.read_bytes())
        identity = i.fingerprint(target)
        with self.assertRaises(FileExistsError):
            sd.copy_checked(self.raw, target, i.fingerprint(self.raw))
        self.assertEqual(identity, i.fingerprint(target))
        self.assertEqual(self.raw.read_bytes(), b"ORF one")

    def mock_pipeline(self, batches, recovered, library_state, *, import_entries):
        for batch in batches:
            for entry in batch:
                entry["status"] = "ARCHIVED"

    def test_new_only_skips_exact_orf_and_copies_different_content(self):
        renamed = self.card / "renamed.ORF"
        renamed.write_bytes(self.raw.read_bytes())
        new = self.card / self.raw.name
        new.write_bytes(b"ORF two")
        prior = {"catalog_id": 25, "destination": str(self.originals / "old.dng")}
        with (patch.object(sd, "same_mount", return_value=True),
              patch.object(sd, "archive_index", return_value={i.sha256(self.raw): [prior]}),
              patch.object(sd, "known_candidates", return_value=[(prior, True)]),
              patch.object(i, "initialize_library", return_value=(self.library, self.originals)),
              patch.object(i, "execute_pipeline", side_effect=self.mock_pipeline) as pipeline):
            sd.process_card(self.card, self.card.stat().st_dev,
                            {p: i.fingerprint(p) for p in (self.raw, renamed, new)}, "new")
        self.assertEqual(len(i.plan["sd"]["skipped"]), 2)
        self.assertEqual((i.INPUT / new.name).read_bytes(), b"ORF two")
        self.assertFalse((i.INPUT / "DCIM").exists())
        self.assertEqual(i.plan["status"], "COMPLETED")
        pipeline.assert_called_once()

    def test_replace_declines_deleted_or_ambiguous_match(self):
        entry = {"destination": str(self.originals / "old.dng"), "catalog_id": 25}
        with (patch.object(sd, "same_mount", return_value=True),
              patch.object(sd, "archive_index", return_value={i.sha256(self.raw): [entry]}),
              patch.object(sd, "known_candidates", return_value=[(entry, False)]),
              patch.object(i, "initialize_library", return_value=(self.library, self.originals)),
              patch.object(i, "execute_pipeline") as pipeline):
            sd.process_card(self.card, self.card.stat().st_dev,
                            {self.raw: i.fingerprint(self.raw)}, "replace")
        self.assertEqual(i.plan["sd"]["attention"], ["DCIM/P100.ORF"])
        self.assertEqual(i.plan["status"], "PARTIAL")
        pipeline.assert_not_called()

    def test_sd_uses_capture_date_and_manual_folder_keeps_its_tree(self):
        for kind, relative in (("sd", Path("2024/2024-12-06/P100.ORF")),
                               ("folder", Path("DCIM/P100.ORF"))):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(dir=i.INPUT.parent) as inbox:
                plan = {"files": [], "other_files": []}
                with (patch.object(i, "INPUT", Path(inbox)),
                      patch.object(i, "plan", plan),
                      patch.object(sd, "photo_date", return_value=datetime(2024, 12, 6, 9, 15)),
                      patch.object(i, "execute_pipeline", side_effect=self.mock_pipeline)):
                    sd.process_card(self.card, self.card.stat().st_dev,
                                    {self.raw: i.fingerprint(self.raw)}, "new",
                                    kind=kind, available=lambda: True)
                entry, = plan["files"]
                self.assertEqual(Path(entry["source"]), Path(inbox) / "DCIM/P100.ORF")
                self.assertEqual(Path(entry["relative"]), relative)
                self.assertEqual(Path(entry["archive"]), i.ARCHIVE / relative)

    def replacement(self):
        source = i.INPUT / self.raw.name
        source.write_bytes(self.raw.read_bytes())
        installed = self.originals / "old.dng"
        installed.write_bytes(b"old DNG")
        staged = i.OUTPUT / "new.dng"
        staged.write_bytes(b"new DNG")
        entry = {"source": str(source), "fingerprint": i.fingerprint(source),
                 "temporary": str(staged), "temporary_fingerprint": i.fingerprint(staged),
                 "sha256": i.sha256(staged), "sd_replaces": {"destination": str(installed), "catalog_id": 5}}
        return entry, installed, staged

    def test_replacement_retains_old_dng_and_catalog_id(self):
        entry, installed, staged = self.replacement()
        photo = {"id": 5, "deleted": False}
        before = (i.sha256(installed), i.fingerprint(installed), "raw")
        after = (i.sha256(staged), i.fingerprint(staged), "sha256")
        def verify(entry, path, staged):
            return before if path.read_bytes() == b"old DNG" else (after[0], i.fingerprint(path), after[2])
        with (patch.object(i, "require_library"), patch.object(sd, "exact_photo", return_value=photo),
              patch.object(i, "verify_existing", side_effect=verify),
              patch.object(sd, "photo_after_reload", return_value=photo)):
            sd.replace_dng(entry, self.originals)
        self.assertEqual(installed.read_bytes(), b"new DNG")
        self.assertEqual(Path(entry["replacement_backup"]).read_bytes(), b"old DNG")
        self.assertEqual(staged.read_bytes(), b"new DNG")
        self.assertEqual(entry["catalog_id"], 5)
        self.assertEqual(entry["transfer"], "replaced")

    def test_failed_reload_rolls_back_original_path(self):
        entry, installed, staged = self.replacement()
        photo = {"id": 5, "deleted": False, "content_hash": "old"}
        def verify(entry, path, staged):
            return i.sha256(path), i.fingerprint(path), "raw"
        with (patch.object(i, "require_library"), patch.object(sd, "exact_photo", return_value=photo),
              patch.object(i, "verify_existing", side_effect=verify),
              patch.object(sd, "photo_after_reload", side_effect=RuntimeError("reload failed"))):
            with self.assertRaisesRegex(RuntimeError, "reload failed"):
                sd.replace_dng(entry, self.originals)
        self.assertEqual(installed.read_bytes(), b"old DNG")
        self.assertEqual(staged.read_bytes(), b"new DNG")
        self.assertEqual(Path(entry["source"]).read_bytes(), b"ORF one")


if __name__ == "__main__":
    unittest.main()
