"""Regression tests. All imports and destructive filesystem operations use scratch data."""
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import importer as importer


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.library = self.root / "library"
        self.originals = self.library / "Originals"
        self.folder = "2024/2024-12-06"
        self.destination = self.originals / self.folder
        self.catalog = {}
        self.move = self.move_all
        self.calls = []
        self.plan = {"files": [], "other_files": []}
        roots = {name: self.root / name for name in ("INPUT", "OUTPUT", "ARCHIVE", "JOBS", "LOGS")}
        for path in [*roots.values(), self.destination]:
            path.mkdir(parents=True)
        self.addCleanup(patch.stopall)
        patch.multiple(importer, **roots, MANIFEST=roots["JOBS"] / "test.json",
                       plan=self.plan, STOP=threading.Event(), RESTORE_DELETED=False,
                       DELETE_NON_ORF=False, STABILITY_SECONDS=0.001).start()
        patch.object(importer, "rpc", side_effect=self.rpc).start()

    def photo(self, path, deleted=False):
        key = str(path)
        photo = self.catalog.get(key)
        if photo is None:
            photo = {"id": len(self.catalog) + 1, "deleted": deleted, "format": "DNG",
                     "source": {"type": "file", "path": key}}
            self.catalog[key] = photo
        return photo

    def rpc(self, command, params=None):
        self.calls.append(command)
        if command == "library.info":
            return {"path": str(self.library), "persistent": True, "unsavedOps": 0}
        if command == "library.importPreview":
            return {"candidates": [{"path": path, "duplicate": "path",
                                    "existing": self.catalog[path]["id"]}
                                   for path in params["paths"] if path in self.catalog]}
        if command == "photo.inspect":
            return next(photo for photo in self.catalog.values() if photo["id"] == params["id"])
        if command == "library.import":
            if params["mode"] == "add":
                photos = [self.photo(path) for path in params["paths"]]
                if params.get("onDeleted") == "restore":
                    for photo in photos:
                        photo["deleted"] = False
                return {"imported": [photo["id"] for photo in photos]}
            return self.move(params)
        self.fail(f"Unexpected RPC: {command}")

    def entry(self, name, data=b"synthetic DNG payload"):
        source = importer.INPUT / self.folder / (name + ".ORF")
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b"synthetic camera source " + name.encode())
        entry, = importer.add_to_plan({source: importer.fingerprint(source)})
        staged = importer.OUTPUT / (name + ".dng")
        staged.write_bytes(data)
        entry.update(status="HASHED", temporary=str(staged),
                     temporary_fingerprint=importer.fingerprint(staged),
                     sha256=hashlib.sha256(data).hexdigest())
        return entry

    def move_one(self, source, destination):
        source, destination = Path(source), Path(destination)
        expected = destination / source.name
        if expected.exists():
            expected = expected.with_name(expected.stem + "-1" + expected.suffix)
        source.rename(expected)
        self.photo(expected)
        return {"from": str(source), "to": str(expected)}

    def move_all(self, params):
        return {"moved": [self.move_one(path, params["destination"]) for path in params["paths"]]}

    def run_import(self, *entries):
        importer.import_batch(self.folder, entries, self.originals)

    def test_partial_result_archives_only_verified_move(self):
        first, second = self.entry("one"), self.entry("two")

        def move_partial(params):
            return {"moved": [self.move_one(params["paths"][0], params["destination"])],
                    "failed": [{"path": params["paths"][1]}]}

        self.move = move_partial
        self.run_import(first, second)
        self.assertEqual(first["status"], "ARCHIVED")
        self.assertEqual(second["status"], "FAILED")
        self.assertTrue(Path(second["source"]).is_file())
        self.assertTrue(Path(second["temporary"]).is_file())

    def test_move_report_with_wrong_catalog_path_preserves_original(self):
        entry = self.entry("one")

        def wrong_catalog(params):
            report = self.move_all(params)
            next(iter(self.catalog.values()))["source"]["path"] = "/outside/one.dng"
            return report

        self.move = wrong_catalog
        self.run_import(entry)
        self.assertEqual(entry["status"], "FAILED")
        self.assertTrue(Path(entry["source"]).is_file())

    def test_lost_reply_and_collision_recovered_without_replay(self):
        entry = self.entry("one")
        occupied = self.destination / "one.dng"
        occupied.write_bytes(b"different DNG")
        old_move = self.move_all

        def lost_reply(params):
            old_move(params)
            raise TimeoutError("lost reply")

        self.move = lost_reply
        with self.assertLogs(level="ERROR"):
            self.run_import(entry)
        self.assertEqual(entry["status"], "FAILED")
        self.assertEqual(occupied.read_bytes(), b"different DNG")
        continuation = entry.copy()
        (recovered, pending) = importer.recover_checkpoints(
            [continuation], {entry["source"]: [(str(self.library), entry)]})
        self.assertEqual(recovered, [continuation])
        self.assertEqual(pending, [])
        self.run_import(continuation)
        self.assertEqual(continuation["status"], "ARCHIVED")
        self.assertEqual(self.calls.count("library.import"), 1)
        self.assertEqual(Path(continuation["destination"]).name, "one-1.dng")

    def test_same_raw_active_reuses_final_path_and_retains_staging(self):
        entry = self.entry("one")
        entry["raw_identity"] = "same sensor data and camera metadata"
        final = self.destination / "one.dng"
        final.write_bytes(b"renormalized RAW copy with other Adobe conversion metadata")
        self.photo(final)
        with patch.object(importer, "inspect_dng", return_value=entry["raw_identity"]):
            self.run_import(entry)
        self.assertEqual(entry["status"], "ARCHIVED")
        self.assertEqual(entry["verification"], "raw")
        self.assertNotEqual(entry["destination_sha256"], entry["sha256"])
        self.assertNotIn("library.import", self.calls)
        self.assertTrue(Path(entry["temporary"]).is_file())

    def test_deleted_record_respected_and_explicit_restore_supported(self):
        entry = self.entry("one")
        final = self.destination / "one.dng"
        final.write_bytes(Path(entry["temporary"]).read_bytes())
        self.photo(final, deleted=True)
        self.run_import(entry)
        self.assertEqual(entry["status"], "FAILED")
        self.assertTrue(Path(entry["source"]).is_file())
        with patch.object(importer, "RESTORE_DELETED", True):
            self.run_import(entry)
        self.assertEqual(entry["status"], "ARCHIVED")
        importer.rpc.assert_any_call("library.import", {
            "paths": [str(final)], "mode": "add", "onDeleted": "restore",
        })

    def test_archive_collision_never_overwrites_or_unlinks_original(self):
        entry = self.entry("one")
        target = Path(entry["archive"])
        target.parent.mkdir(parents=True)
        target.write_bytes(b"original already there")
        expected = Path(entry["source"]).read_bytes()
        self.run_import(entry)
        self.assertEqual(entry["status"], "ARCHIVED")
        self.assertEqual(target.read_bytes(), b"original already there")
        self.assertNotEqual(Path(entry["archive"]), target)
        self.assertEqual(Path(entry["archive"]).read_bytes(), expected)

    def test_archived_file_survives_crash_before_manifest_commit(self):
        entry = self.entry("one")
        self.run_import(entry)
        self.assertEqual(entry["status"], "ARCHIVED")
        checkpoint = entry | {"status": "VERIFIED"}
        self.plan["files"].clear()
        importer.reconcile_archived({entry["source"]: [(str(self.library), checkpoint)]},
                                    [str(importer.INPUT)], self.library, self.originals)
        self.assertTrue(self.plan["files"][0]["recovered_archive"])

    def test_mutated_source_and_intermediate_symlink_are_rejected(self):
        entry = self.entry("one")
        source = Path(entry["source"])
        source.write_bytes(b"changed")
        self.run_import(entry)
        self.assertEqual(entry["status"], "FAILED")
        alias = importer.INPUT / "alias"
        alias.symlink_to(source.parent, target_is_directory=True)
        self.assertEqual(importer.discover([alias / source.name]), [])
        with self.assertRaises(OSError):
            importer.fingerprint(alias / source.name)

    def test_case_and_unicode_equivalent_basenames_split_batches(self):
        batches = importer.make_batches([{"source": "/a/PhotoÉ.ORF"},
                                         {"source": "/b/photoe\u0301.orf"}])
        self.assertEqual([len(batch) for batch in batches], [1, 1])

    def test_cleanup_keeps_other_raw_and_files_in_unrelated_folders(self):
        entry = self.entry("one")
        source = Path(entry["source"])
        sidecar = source.with_suffix(".xmp")
        other_raw = source.with_suffix(".NEF")
        unrelated = importer.INPUT / "unrelated.jpg"
        for path in (sidecar, other_raw, unrelated):
            path.write_bytes(b"keep unless verified sibling accessory")
        scanned = importer.snapshot([importer.INPUT])
        self.run_import(entry)
        with patch.object(importer, "DELETE_NON_ORF", True):
            importer.cleanup_sources(scanned, [entry])
        self.assertFalse(sidecar.exists())
        self.assertTrue(other_raw.is_file())
        self.assertTrue(unrelated.is_file())

    def test_cleanup_suspended_when_a_new_original_appears(self):
        entry = self.entry("one")
        source = Path(entry["source"])
        sidecar = source.with_suffix(".xmp")
        sidecar.write_bytes(b"keep if dir changed")
        scanned = importer.snapshot([importer.INPUT])
        self.run_import(entry)
        source.with_name("arrived.ORF").write_bytes(b"new")
        with patch.object(importer, "DELETE_NON_ORF", True):
            importer.cleanup_sources(scanned, [entry])
        self.assertTrue(sidecar.is_file())

    def test_scheduler_uses_rolling_swap_growth_and_backoff(self):
        budget = importer.ConversionBudget()
        with (patch.object(importer, "memory_pressure", return_value="NORMAL"),
              patch.object(importer, "swap_used_mb", side_effect=[1000, 1300, 1600, 1600]),
              patch.object(importer.time, "monotonic", side_effect=[0, 5, 10, 41])):
            budget.update()
            budget.update()
            self.assertFalse(budget.congested)
            budget.update()
            self.assertTrue(budget.congested)
            budget.update()
            self.assertFalse(budget.congested)


if __name__ == "__main__":
    unittest.main()
