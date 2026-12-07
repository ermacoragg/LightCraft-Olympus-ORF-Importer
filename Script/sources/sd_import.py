#!/usr/bin/env python3
"""Read an SD card after confirmation in the LightCraft Importer dashboard."""
import collections
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import time
from contextlib import contextmanager

import importer as i
from sd_preview import card_item, photo_date


def is_card(info, has_dcim):
    if (info.get("VirtualOrPhysical") == "Virtual" or info.get("DiskImage")
            or info.get("APFSVolumeRole") == "Backup"
            or "Backup" in (info.get("APFSVolumeRoles") or ())):
        return False
    bus = str(info.get("BusProtocol", "")).casefold()
    if bus in {"disk image", "network", "virtual interface"}:
        return False
    description = " ".join(str(info.get(key, "")) for key in
                           ("BusProtocol", "MediaName", "IORegistryEntryName", "DeviceTreePath"))
    if re.search(r"\b(?:sd|sdhc|sdxc|microsd|secure digital|card reader)\b", description, re.I):
        return True
    if info.get("Internal") is not False or bus not in {"usb", "thunderbolt"}:
        return False
    filesystem = str(info.get("FilesystemType", "")).casefold()
    return bool(has_dcim or ((info.get("RemovableMedia") or info.get("Removable"))
                            and filesystem in {"msdos", "exfat"}))


def same_mount(volume, device):
    try:
        info = volume.lstat()
        return stat.S_ISDIR(info.st_mode) and info.st_dev == device and volume.is_mount()
    except OSError:
        return False


def card_files(volume, device):
    result = {}
    for folder, dirs, names in os.walk(volume, followlinks=False):
        root = Path(folder)
        dirs[:] = [name for name in sorted(dirs) if not name.startswith(".")
                   and same_device(root / name, device, stat.S_ISDIR)]
        for name in sorted(names):
            source = root / name
            if name.startswith(".") or source.suffix.casefold() != ".orf":
                continue
            if same_device(source, device, stat.S_ISREG):
                result[source] = i.fingerprint(source)
    return result


def card_jpegs(candidates, device):
    by_folder = {}
    for folder in dict.fromkeys(path.parent for path in candidates):
        jpeg_names = collections.defaultdict(list)
        for option in folder.iterdir():
            if (not option.name.startswith(".") and option.suffix.casefold() in {".jpg", ".jpeg"}
                    and same_device(option, device, stat.S_ISREG)):
                jpeg_names[i.name_key(option.stem)].append(option)
        by_folder[folder] = {stem: paths[0] for stem, paths in jpeg_names.items() if len(paths) == 1}
    return {path: matched for path in candidates
            if (matched := by_folder[path.parent].get(i.name_key(path.stem))) is not None}


def same_device(path, device, kind):
    try:
        info = path.lstat()
        return info.st_dev == device and kind(info.st_mode)
    except OSError:
        return False


def copy_checked(source, target, expected, digest=None):
    """Publish a verified, exclusive copy without changing the source."""
    with i.directory_fd(source.parent) as source_fd, i.directory_fd(target.parent, create=True) as target_fd:
        source_handle = os.open(source.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source_fd)
        with os.fdopen(source_handle, "rb") as stream:
            if i.stat_fingerprint(os.fstat(stream.fileno())) != expected:
                raise RuntimeError(f"File cambiato durante la preparazione: {source}")
            partial = f".{target.name}.{i.JOB_ID}.partial"
            out_fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             stat.S_IMODE(os.fstat(stream.fileno()).st_mode) | stat.S_IWUSR, dir_fd=target_fd)
            with os.fdopen(out_fd, "wb") as out:
                shutil.copyfileobj(stream, out, length=1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
            if i.stat_fingerprint(os.fstat(stream.fileno())) != expected:
                raise RuntimeError(f"File cambiato durante la copia: {source}")
        staged = target.with_name(partial)
        if i.sha256(staged) != (digest or i.sha256(source)):
            raise RuntimeError(f"Copia non verificata: {source}")
        i.exclusive_rename(target_fd, partial, target_fd, target.name)


def archive_index(library, candidates):
    sizes = {identity[2] for identity in candidates.values()}
    by_hash = collections.defaultdict(list)
    seen = set()
    for history in i.load_checkpoints().values():
        for previous_library, entry in history:
            original = entry.get("archive")
            destination = entry.get("destination")
            catalog_id = entry.get("catalog_id")
            if (previous_library != str(library) or entry["status"] != "ARCHIVED"
                    or not original or not destination or type(catalog_id) is not int):
                continue
            key = (catalog_id, original, destination)
            if key in seen:
                continue
            path = Path(original)
            if not i.inside(path, i.ARCHIVE) or not path.is_file():
                continue
            identity = i.fingerprint(path)
            if identity[2] in sizes and identity == entry.get("fingerprint"):
                seen.add(key)
                digest = i.sha256(path)
                if i.fingerprint(path) == identity:
                    by_hash[digest].append(entry)
    return by_hash


def exact_photo(path, expected_id):
    photo = i.rpc("photo.inspect", {"id": expected_id})
    if (photo.get("id") != expected_id or photo.get("source") != {"type": "file", "path": str(path)}
            or photo.get("format") != "DNG" or type(photo.get("deleted")) is not bool):
        return None
    return photo


def known_candidates(candidates, originals):
    live = {}
    for entry in candidates:
        path = Path(entry["destination"])
        catalog_id = entry["catalog_id"]
        key = (catalog_id, path)
        if key in live or not i.inside(path, originals) or path.suffix.casefold() != ".dng":
            continue
        try:
            photo = exact_photo(path, catalog_id)
        except RuntimeError as error:
            if "no such photo" not in str(error).casefold() and "unknown photo" not in str(error).casefold():
                # Treat other lookup failures as unresolved, not as permission to overwrite.
                live[key] = (entry, False)
            continue
        live[key] = (entry, photo is not None and not photo["deleted"] and path.is_file())
    return list(live.values())


def photo_after_reload(path, before):
    photo_id = before["id"]
    i.rpc("library.select", {"ids": [photo_id]})
    i.rpc("photo.reload", {"ids": [photo_id]})
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        photo = exact_photo(path, photo_id)
        if photo and not photo["deleted"] and photo["content_hash"] != before["content_hash"]:
            if any(photo.get(key) != before.get(key) for key in
                   ("develop", "history", "rating", "albums", "versions")):
                raise RuntimeError("Il ricaricamento ha cambiato le modifiche della foto")
            return photo
        time.sleep(0.25)
    raise RuntimeError("LightCraft non ha confermato il ricaricamento del DNG")


def replace_dng(entry, originals):
    installed = entry["sd_replaces"]
    path = Path(installed["destination"])
    staged = Path(entry["temporary"])
    photo_id = installed["catalog_id"]
    library = originals.parent
    if not i.inside(path, originals) or path.suffix.casefold() != ".dng":
        raise RuntimeError("Destinazione DNG fuori dalla libreria")
    if (not i.source_matches(entry) or not i.inside(staged, i.OUTPUT)
            or i.sha256(staged) != entry["sha256"]
            or i.fingerprint(staged) != entry["temporary_fingerprint"]):
        raise RuntimeError("ORF o DNG di staging cambiato")
    i.require_library(library)
    photo = exact_photo(path, photo_id)
    proof = i.verify_existing(entry, path, True)
    if not photo or photo["deleted"] or not proof:
        raise RuntimeError("Il DNG esistente non è la stessa foto RAW attiva nel catalogo")
    if proof[0] == entry["sha256"]:
        i.mark_verified(entry, path, photo, proof, "existing")
        return

    backup_root = library / "Import Backups" / i.JOB_ID
    backup = backup_root / path.relative_to(originals)
    if not i.inside(backup, library):
        raise RuntimeError("Percorso di backup non sicuro")
    copy_checked(staged, backup, entry["temporary_fingerprint"], entry["sha256"])
    new_identity = i.fingerprint(backup)
    entry.update(status="REPLACING", destination=str(path), catalog_id=photo_id,
                 replacement_backup=str(backup), previous_dng_sha256=proof[0])
    i.save_manifest()

    with i.directory_fd(path.parent) as dest_fd, i.directory_fd(backup.parent) as backup_fd:
        if i.fingerprint(path) != proof[1] or i.fingerprint(backup) != new_identity:
            raise RuntimeError("Il DNG o la copia di ripristino è cambiato")
        i.rename_at(dest_fd, path.name, backup_fd, backup.name, 2)  # RENAME_SWAP
        try:
            swapped = i.verify_existing(entry, path, False)
            if (not swapped or i.fingerprint(backup) != proof[1]
                    or i.sha256(backup) != proof[0]):
                raise RuntimeError("Sostituzione o backup non verificato")
            after = photo_after_reload(path, photo)
            i.require_library(library)
            if i.fingerprint(path) != swapped[1] or i.sha256(path) != entry["sha256"]:
                raise RuntimeError("DNG sostitutivo cambiato dopo il ricaricamento")
            i.mark_verified(entry, path, after, swapped, "replaced")
        except Exception:
            if i.fingerprint(path) == new_identity and i.fingerprint(backup) == proof[1]:
                i.rename_at(dest_fd, path.name, backup_fd, backup.name, 2)
                current = exact_photo(path, photo_id)
                if current and current["content_hash"] != photo["content_hash"]:
                    photo_after_reload(path, current)
            raise


def import_sd_entries(entries, library, originals):
    i.import_grouped([entry for entry in entries if not entry.get("sd_replaces")], library, originals)
    for entry in entries:
        if i.STOP.is_set():
            break
        if entry.get("sd_replaces"):
            i.progress.phase("Sostituzione verificata dei DNG…")
            try:
                replace_dng(entry, originals)
                i.save_manifest()
                i.archive_entry(entry)
            except (OSError, ValueError, RuntimeError, KeyError, struct.error) as error:
                i.fail(entry, error)
    i.save_manifest()


def process_card(volume, device, candidates, decision, *, detected=None, available=None, kind="sd"):
    if available is None:
        available = lambda: same_mount(volume, device)
    if not available():
        raise RuntimeError(f"Sorgente non più disponibile: {volume}")
    i.plan["sd"] = {"volume": str(volume), "decision": decision,
                    "detected": len(candidates) if detected is None else detected,
                    "selected": len(candidates), "kind": kind, "skipped": [], "attention": []}
    report = i.plan["sd"]
    i.progress.phase("Verifica degli ORF già importati…")
    i.save_manifest()
    # Read the expected library rather than writing to any library selected in the UI.
    library = Path(i.EXPECTED_LIBRARY)
    index = archive_index(library, candidates)
    library_state = None
    prepared = {}
    layout = {}
    replacements = {}
    seen_raw = set()
    # Classify using the ORF contents before copying or invoking Adobe.
    for source, identity in candidates.items():
        if i.STOP.is_set():
            break
        if not available() or i.fingerprint(source) != identity:
            raise RuntimeError(f"La sorgente o l’ORF è cambiato: {source}")
        digest = i.sha256(source)
        relative = source.relative_to(volume)
        if digest in seen_raw:
            report["skipped"].append(str(relative))
            i.progress.activity("Duplicato sulla scheda", relative)
            continue
        seen_raw.add(digest)
        prior = index.get(digest, [])
        known = []
        if prior:
            library_state = library_state or i.initialize_library()
            known = known_candidates(prior, library_state[1])
        if known and decision == "new":
            report["skipped"].append(str(relative))
            i.progress.activity("Già importato", relative)
            continue
        if known and (len(known) != 1 or not known[0][1]):
            report["attention"].append(str(relative))
            i.progress.activity("Sostituzione sospesa", relative, "Record ambiguo, eliminato o DNG assente")
            continue
        target = i.INPUT / relative
        if kind == "sd":
            date = photo_date(source, identity)
            layout[target] = Path(date.strftime("%Y"), date.date().isoformat(), source.name)
        i.progress.phase("Copia verificata degli ORF selezionati…")
        copy_checked(source, target, identity, digest)
        prepared[target] = i.fingerprint(target)
        if known:
            replacements[target] = {"catalog_id": known[0][0]["catalog_id"],
                                    "destination": known[0][0]["destination"]}
    entries = i.add_to_plan(prepared, layout=layout)
    for entry in entries:
        replacement = replacements.get(Path(entry["source"]))
        if replacement:
            entry["sd_replaces"] = replacement
    if entries and not i.STOP.is_set():
        i.save_manifest()
        i.execute_pipeline(i.make_batches(entries), [], library_state, import_entries=import_sd_entries)
    archived = sum(entry["status"] == "ARCHIVED" for entry in entries)
    report["replaced"] = sum(entry.get("transfer") == "replaced" and entry["status"] == "ARCHIVED"
                             for entry in entries)
    i.plan.update(status="INTERRUPTED" if i.STOP.is_set() else
                  "COMPLETED" if archived == len(prepared) and not report["attention"] else "PARTIAL",
                  archived_count=archived)
    i.save_manifest()
    i.log("SD SUMMARY: %d found, %d skipped, %d archived, %d replaced, %d for review",
          len(candidates), len(report["skipped"]), archived, report["replaced"], len(report["attention"]))


@contextmanager
def source_lock(source):
    key = hashlib.sha256(os.fsencode(source)).hexdigest()[:24]
    with i.directory_fd(i.LOGS, create=True) as directory:
        fd = os.open(f".selection-{key}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        with os.fdopen(fd, "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True


def watched_snapshot(source, files, state_path):
    try:
        old = json.loads(state_path.read_bytes())
        previous = old["files"] if old["source"] == str(source) else {}
        if not isinstance(previous, dict):
            previous = {}
    except (OSError, ValueError, TypeError, KeyError):
        previous = {}
    current = {str(path.relative_to(source)): identity for path, identity in files.items()}
    new = {path: identity for path, identity in files.items()
           if previous.get(str(path.relative_to(source))) != identity}
    if current != previous:
        temporary = state_path.with_name(f".{state_path.name}.{i.JOB_ID}.tmp")
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump({"source": str(source), "files": current}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, state_path)
    return new


def select_source(source, device, name, available, *, kind="sd", watcher_state=None,
                  show_empty=False):
    with source_lock(source) as locked:
        if not locked or not available():
            return 0
        candidates = card_files(source, device)
        if watcher_state is not None:
            current = watched_snapshot(source, candidates, watcher_state)
            candidates = current
        if not available():
            return 0
        if not candidates:
            if show_empty:
                i.progress.start(i.JOB_ID, i.LOGS / "conversion.log", {"Sorgente": source})
                i.progress.finish({"status": "COMPLETED", "files": []}, 0)
            return 0

        i.INPUT = i.BASE / ("SD Inbox" if kind == "sd" else "Folder Inbox") / i.JOB_ID
        i.EXPECTED_LIBRARY = str(i.BASE.with_name("LightCraft Library"))
        i.DELETE_NON_ORF = False
        i.RESTORE_DELETED = False
        i.progress.start(i.JOB_ID, i.LOGS / "conversion.log",
                         {"Scheda SD" if kind == "sd" else "Sorgente": source,
                          "ORF": i.INPUT, "Staging": i.WORK, "Archivio": i.ARCHIVE},
                         with_confirmation=True)
        i.progress.phase("Lettura delle date di scatto…")
        indexed = list(candidates.items())
        items = []
        try:
            jpegs = card_jpegs(candidates, device)
            for index, (path, identity) in enumerate(indexed):
                if i.STOP.is_set() or not available():
                    i.progress.finish({"status": "CANCELLED", "files": []}, 0)
                    return 0
                items.append(card_item(index, path, identity, jpegs.get(path)))
            decision, selection = i.progress.confirm_card(name, items, available, i.STOP, kind=kind)
        except (OSError, RuntimeError) as error:
            logging.error("%s", error)
            i.progress.finish({"status": "FAILED", "files": [], "error": str(error)}, 1)
            return 1
        if decision == "cancel":
            i.progress.finish({"status": "CANCELLED", "files": []}, 0)
            return 0
        selected = {path: identity for index, (path, identity) in enumerate(indexed)
                    if index in selection}
        return i.main(lambda _: process_card(source, device, selected, decision, detected=len(indexed),
                                             available=available, kind=kind), progress_started=True)


def mounted_card(path, device):
    if path.parent != Path("/Volumes") or not same_mount(path, device):
        return None
    raw_info = subprocess.check_output(["/usr/sbin/diskutil", "info", "-plist", str(path)],
                                       stderr=subprocess.PIPE, timeout=15)
    info = plistlib.loads(raw_info)
    has_dcim = any(item.name.casefold() == "dcim" and same_device(item, device, stat.S_ISDIR)
                   for item in path.iterdir())
    if info.get("MountPoint") == str(path) and is_card(info, has_dcim):
        return str(info.get("VolumeName") or path.name)
    return None


def folder(path, watcher_state=None):
    path = path.resolve(strict=True)
    identity = path.stat()
    if not stat.S_ISDIR(identity.st_mode):
        raise ValueError(f"Scegli una cartella: {path}")
    prohibited = [i.OUTPUT, i.ARCHIVE, i.JOBS, i.LOGS, i.BASE / "Script",
                  i.BASE / "SD Inbox", i.BASE / "Folder Inbox"]
    if any(path.is_relative_to(root) or root.is_relative_to(path) for root in prohibited):
        raise ValueError(f"Cartella interna o sovrapposta all’archivio: {path}")

    def available():
        try:
            current = path.lstat()
            return stat.S_ISDIR(current.st_mode) and (current.st_dev, current.st_ino) == (
                identity.st_dev, identity.st_ino)
        except OSError:
            return False

    return select_source(path, identity.st_dev, path.name, available, kind="folder",
                         watcher_state=watcher_state, show_empty=watcher_state is None)


def main():
    args = sys.argv[1:]
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, lambda *_: i.STOP.set())

    if args[:1] == ["--list-cards"]:
        results = []
        volumes = [Path(args[1])] if len(args) == 2 else sorted(Path("/Volumes").iterdir())
        for path in volumes:
            try:
                if path.is_symlink() or not path.is_mount():
                    continue
                device = path.stat().st_dev
                if name := mounted_card(path, device):
                    results.append({"path": str(path), "name": name, "device": device})
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
        print(json.dumps(results))
        return 0

    if len(args) == 2 and args[0] == "--folder":
        return folder(Path(args[1]))
    if len(args) == 3 and args[0] == "--watch-folder":
        return folder(Path(args[1]), Path(args[2]))
    manual_sd = args[:1] == ["--sd"]
    if manual_sd:
        args = args[1:]
    if len(args) != 2:
        return 64
    path = Path(args[0])
    device = int(args[1])
    if name := mounted_card(path, device):
        return select_source(path, device, name, lambda: same_mount(path, device),
                             show_empty=manual_sd)
    return 0


def cli():
    try:
        return main()
    except (OSError, ValueError, subprocess.SubprocessError):
        logging.exception("Impossibile leggere la sorgente")
        return 1


if __name__ == "__main__":
    sys.exit(cli())
