#!/usr/bin/env python3

import ctypes
import os
import queue
import stat
import struct
import tempfile
import unicodedata
import sys
import json
import time
import uuid
import socket
import hashlib
import logging
import subprocess
import fcntl
import re
import threading
import signal
from collections import deque

from pathlib import Path
from contextlib import contextmanager

from dng import inspect_dng
from importer_progress import ImportProgress
from datetime import datetime
from collections import defaultdict
from concurrent.futures import (
    ThreadPoolExecutor,
    wait,
    FIRST_COMPLETED
)

# ==========================================
# CONFIGURATION
# ==========================================

BASE = Path(os.environ.get("LIGHTCRAFT_PROJECT_ROOT", str(Path.home() / "Pictures/LightCraft")))
VERSION = "0.5.6.1"

INPUT = BASE / "ORF"
OUTPUT = BASE / "DNG"
ARCHIVE = BASE / "IMPORTED"
JOBS = BASE / "Jobs"
LOGS = BASE / "Logs"

CONVERTER = (
    "/Applications/Adobe DNG Converter.app"
    "/Contents/MacOS/Adobe DNG Converter"
)

APP = "LightCraft"
HOST = "127.0.0.1"
PORT = 7980
EXPECTED_LIBRARY = os.environ.get("LIGHTCRAFT_EXPECTED_LIBRARY")

BATCH_SIZE = 50
ADOBE_WORKERS = 1
ADOBE_MP = True
ADOBE_PREVIEW = 0

MEMORY_CHECK_INTERVAL = 5
TELEMETRY_INTERVAL = 15
WATCHDOG_SECONDS = 300
WATCHDOG_ABORT_SECONDS = 900

MAX_READY_BATCHES = 3
MAX_SWAP_GROWTH_MB = 512
PRESSURE_WAIT_TIMEOUT = 600
HASH_WORKERS = 4
STABILITY_SECONDS = 6

DELETE_NON_ORF = os.environ.get("LIGHTCRAFT_DELETE_NON_ORF") == "1"
RESTORE_DELETED = os.environ.get("LIGHTCRAFT_RESTORE_DELETED", "0") == "1"
STOP = threading.Event()

JOB_ID = (
    datetime.now().strftime("%Y%m%d-%H%M%S")
    + "-" + uuid.uuid4().hex[:8]
)

WORK = OUTPUT / JOB_ID
MANIFEST = JOBS / f"{JOB_ID}.json"

log = logging.info

plan = {
    "job_id": JOB_ID,
    "status": "PLANNING",
    "files": [],
    "other_files": []
}

control_session = False
progress = ImportProgress()

# ==========================================
# MANIFEST
# ==========================================


def save_manifest():
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=JOBS,
                                     prefix=f".{JOB_ID}-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(plan, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, MANIFEST)
        finally:
            temporary.unlink(missing_ok=True)
    progress.checkpoint(plan["files"], plan["other_files"])


def fail(entry, reason):
    entry["status"] = "FAILED"
    entry["error"] = str(reason)
    progress.activity("Errore", entry["relative"], str(reason))

    log(
        "FAILED: %s - %s",
        entry["source"],
        reason
    )



def inside(path, root):
    try:
        relative = path.relative_to(root)
        if not path.is_absolute() or ".." in relative.parts:
            return False
        path.resolve().relative_to(root)
        return path.resolve() == path
    except (ValueError, OSError, RuntimeError):
        return False


def name_key(name):
    return unicodedata.normalize("NFD", name).casefold()


@contextmanager
def directory_fd(path, create=False):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Unsafe directory: {path}")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:]:
            if create:
                try:
                    os.mkdir(component, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def stat_fingerprint(info):
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Expected a regular file")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def fingerprint(path):
    with directory_fd(path.parent) as fd:
        return stat_fingerprint(os.stat(path.name, dir_fd=fd, follow_symlinks=False))


def sha256(path):
    with directory_fd(path.parent) as fd:
        handle = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(handle, "rb") as stream:
            before = stat_fingerprint(os.fstat(stream.fileno()))
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            if stat_fingerprint(os.fstat(stream.fileno())) != before:
                raise RuntimeError(f"File changed while hashing: {path}")
            return digest.hexdigest()


def rename_at(source_fd, source, target_fd, target, flags):
    rename = ctypes.CDLL(None, use_errno=True).renameatx_np
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                       ctypes.c_char_p, ctypes.c_uint]
    if rename(source_fd, os.fsencode(source), target_fd, os.fsencode(target), flags):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def exclusive_rename(source_fd, source, target_fd, target):
    rename_at(source_fd, source, target_fd, target, 4)  # RENAME_EXCL


# ==========================================
# LIGHTCRAFT CONTROL
# ==========================================

def app_running():
    result = subprocess.run(
        [
            "/usr/bin/osascript",
            "-e",
            'application "LightCraft" is running'
        ],
        capture_output=True,
        text=True,
        timeout=15
    )

    return result.stdout.strip() == "true"


def port_open():
    try:
        with socket.create_connection(
            (HOST, PORT),
            timeout=2
        ):
            return True

    except OSError:
        return False


def wait_until(condition, seconds=60):
    deadline = time.monotonic() + seconds

    while time.monotonic() < deadline:
        if condition():
            return True

        time.sleep(1)

    return False


def quit_app():
    if not app_running():
        return

    log("Closing LightCraft")

    subprocess.run(
        [
            "/usr/bin/osascript",
            "-e", "with timeout of 30 seconds",
            "-e", 'tell application "LightCraft" to quit',
            "-e", "end timeout"
        ],
        check=True,
        timeout=45
    )

    if not wait_until(
        lambda: not app_running(),
        45
    ):
        raise RuntimeError(
            "LightCraft did not close"
        )


def rpc(command, params=None, timeout=75):
    request = {
        "id": 1,
        "method": "engine.execute",
        "params": {
            "command": command,
            "params": params or {}
        }
    }

    with socket.create_connection(
        (HOST, PORT),
        timeout=5
    ) as connection:

        connection.settimeout(timeout)

        connection.sendall(
            (
                json.dumps(request)
                + "\n"
            ).encode("utf-8")
        )

        with connection.makefile("rb") as stream:
            line = stream.readline(
                32 * 1024 * 1024
            )

    if not line:
        raise RuntimeError("Empty API response")

    response = json.loads(line)

    if command == "library.import":
        log("RPC %s: %s", command, json.dumps(response))

    if response.get("id") != 1:
        raise RuntimeError("Unexpected RPC response")

    if not response.get("ok"):
        raise RuntimeError(str(response))

    return response["result"]


def verified_listener():
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", f"-iTCP:{PORT}", "-sTCP:LISTEN", "-Fpn"],
        capture_output=True, text=True, timeout=10,
    )
    lines = result.stdout.splitlines()
    pids = {line[1:] for line in lines if line.startswith("p")}
    addresses = {line[1:] for line in lines if line.startswith("n")}
    if len(pids) != 1 or addresses != {f"{HOST}:{PORT}"}:
        raise RuntimeError("Unexpected LightCraft listener or bind address")
    pid = pids.pop()
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", "-a", "-p", pid, "-d", "txt", "-Fn"],
        capture_output=True, text=True, timeout=10, check=True,
    )
    if f"n/Applications/LightCraft.app/Contents/MacOS/LightCraft" not in result.stdout.splitlines():
        raise RuntimeError("Control listener is not the installed LightCraft executable")


def start_control():
    global control_session

    if port_open():
        verified_listener()

        # Verify that the listener responds
        # to the LightCraft protocol.

        info = rpc("library.info", timeout=15)
        if EXPECTED_LIBRARY and info.get("path") != EXPECTED_LIBRARY:
            raise RuntimeError("The Control Mode session has a different library open")

        control_session = True
        log("Control Mode already active")
        return

    quit_app()

    control_session = True

    subprocess.run(
        [
            "/usr/bin/open",
            "-a", APP,
            "--args",
            "--control", str(PORT),
            *(["--library", EXPECTED_LIBRARY] if EXPECTED_LIBRARY else []),
        ],
        check=True
    )

    if not wait_until(port_open, 90):
        raise RuntimeError(
            "Control Mode unavailable"
        )

    verified_listener()
    log("Control Mode active")


def restore_standard():
    if not control_session:
        return

    if port_open():
        verified_listener()
    quit_app()

    if not wait_until(
        lambda: not port_open(),
        45
    ):
        raise RuntimeError(
            "Control port still active"
        )

    subprocess.run(
        ["/usr/bin/open", "-a", APP],
        check=True
    )

    if not wait_until(app_running, 45):
        raise RuntimeError(
            "LightCraft restart failed"
        )

    time.sleep(3)

    if port_open():
        raise RuntimeError(
            "Control port active after restart"
        )

    log("Standard Mode restored")


# ==========================================
# PHASE 1 - DISCOVERY
# ==========================================

def discover(arguments):
    discovered = set()

    for argument in arguments:
        item = Path(os.path.abspath(argument))

        if item.is_symlink():
            continue

        if not inside(item, INPUT):
            continue

        if item.is_file():
            discovered.add(item)

        elif item.is_dir():

            for root, dirs, files in os.walk(
                item,
                followlinks=False
            ):

                dirs[:] = [
                    name for name in dirs
                    if not (Path(root) / name).is_symlink()
                ]

                for name in files:
                    path = Path(root) / name

                    if (
                        path.is_file()
                        and not path.is_symlink()
                        and inside(path, INPUT)
                    ):
                        discovered.add(path)

    return sorted(discovered)



def snapshot(arguments):
    result = {}
    for path in discover(arguments):
        try:
            result[path] = fingerprint(path)
        except OSError:
            log("DISCOVERY CHANGED: %s", path)
    return result


def settled_snapshot(arguments):
    previous = snapshot(arguments)
    for _ in range(5):
        if STOP.wait(STABILITY_SECONDS):
            return {}
        current = snapshot(arguments)
        if current == previous:
            return current
        previous = current
    log("DISCOVERY: still changing, deferring unstable input")
    return {}


def add_to_plan(current, *, layout=None):
    entries = []
    for source, identity in current.items():
        relative = (layout or {}).get(source, source.relative_to(INPUT))
        if source.suffix.lower() != ".orf":
            continue
        entry = {
            "source": str(source), "relative": str(relative),
            "archive": str(ARCHIVE / relative), "fingerprint": identity,
            "temporary": None, "destination": None, "sha256": None, "status": "READY",
        }
        plan["files"].append(entry)
        if identity[2]:
            entries.append(entry)
        else:
            fail(entry, "Empty ORF")
    save_manifest()
    return entries


def load_checkpoints():
    records = defaultdict(list)
    for manifest_path in sorted(JOBS.glob("*.json"), reverse=True):
        if manifest_path == MANIFEST or manifest_path.is_symlink():
            continue
        try:
            previous = json.loads(manifest_path.read_text(encoding="utf-8"))
            for entry in previous["files"]:
                if entry.get("sha256") and (entry.get("temporary") or entry.get("destination")):
                    records[entry["source"]].append((previous.get("library"), entry))
        except (OSError, ValueError, TypeError, KeyError):
            log("RECOVERY: unreadable manifest %s", manifest_path)
    return records


# ==========================================
# PHASE 3 - BATCH PLANNING
# ==========================================

def make_batches(entries):

    batches = []
    batch_names = []

    for entry in entries:

        stem = name_key(Path(entry["source"]).stem)

        assigned = False

        for index, batch in enumerate(batches):

            if (
                len(batch) < BATCH_SIZE
                and stem not in batch_names[index]
            ):

                batch.append(entry)
                batch_names[index].add(stem)

                assigned = True
                break

        if not assigned:

            batches.append([entry])
            batch_names.append({stem})

    log(
        "GLOBAL PLAN: %d files, %d batches, %d Adobe workers",
        len(entries),
        len(batches),
        ADOBE_WORKERS
    )

    for index, batch in enumerate(batches, start=1):

        log(
            "BATCH PLAN %d: %d files",
            index,
            len(batch)
        )

    return batches


# ==========================================
# PHASE 4 - ADOBE PARALLEL CONVERSION
# ==========================================

def stop_adobe(process):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)
    except ProcessLookupError:
        process.wait()
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def convert_batch(index, entries):
    temporary = WORK / f"batch-{index:05d}"
    with directory_fd(WORK, create=True) as fd:
        os.mkdir(temporary.name, dir_fd=fd)

    results = []
    eligible = []
    for entry in entries:
        try:
            if not source_matches(entry):
                raise RuntimeError("ORF changed before conversion")
            eligible.append(entry)
        except (OSError, RuntimeError) as error:
            results.append({"source": entry["source"], "error": str(error)})
    if not eligible or STOP.is_set():
        return results

    command = [CONVERTER]
    if ADOBE_MP:
        command.append("-mp")
    command.extend(["-c", f"-p{ADOBE_PREVIEW}", "-d", str(temporary)])
    command.extend(entry["source"] for entry in eligible)
    adobe_log = LOGS / f"adobe-{JOB_ID}-{index:05d}.log"

    started = time.monotonic()
    signature = ()
    previous_count = 0
    last_progress = last_report = started
    aborted = False

    with adobe_log.open("x") as stream:
        process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        log("ADOBE BATCH %d START: pid=%d files=%d mp=%s p%d",
            index, process.pid, len(eligible), ADOBE_MP, ADOBE_PREVIEW)
        try:
            progress.conversion(index, len(eligible), signature, process.pid, temporary)
            while process.poll() is None:
                if STOP.wait(1):
                    aborted = True
                    break
                now = time.monotonic()
                current = output_signature(temporary)
                if current != signature:
                    last_progress = now
                    signature = current
                    progress.conversion(index, len(eligible), signature, process.pid, temporary)
                idle = now - last_progress
                if now - last_report >= TELEMETRY_INTERVAL:
                    log("ADOBE BATCH %d: pid=%d visible=%d validated=0 bytes=%d elapsed=%.0fs "
                        "visible_window_per_min=%.1f visible_total_per_min=%.1f idle=%.0fs",
                        index, process.pid, len(current), sum(info[1] for info in current),
                        now - started, (len(current) - previous_count) * 60 / (now - last_report),
                        len(current) * 60 / max(now - started, 1), idle)
                    if idle >= WATCHDOG_SECONDS:
                        progress.activity(
                            "Adobe in attesa", temporary, f"PID {process.pid} · {idle:.0f} s senza attività"
                        )
                        log("WATCHDOG WARNING: batch=%d pid=%d idle=%.0fs", index, process.pid, idle)
                    last_report, previous_count = now, len(current)
                if idle >= WATCHDOG_ABORT_SECONDS or now - started >= 1800:
                    progress.activity("Timeout Adobe", temporary, f"PID {process.pid}")
                    aborted = True
                    break
        finally:
            try:
                stop_adobe(process)
            finally:
                progress.send(batch=index, batchFinished=True)

    outputs = defaultdict(list)
    for path in temporary.iterdir():
        if path.suffix.casefold() == ".dng" and not path.is_symlink() and path.is_file():
            outputs[name_key(path.stem)].append(path)

    log("ADOBE BATCH %d END: pid=%d visible=%d bytes=%d elapsed=%.1fs exit=%d interrupted=%s",
        index, process.pid, sum(map(len, outputs.values())),
        sum(info[1] for info in output_signature(temporary)), time.monotonic() - started,
        process.returncode, aborted)
    for entry in eligible:
        matches = outputs[name_key(Path(entry["source"]).stem)]
        result = {"source": entry["source"]}
        if process.returncode == 0 and not aborted and len(matches) == 1:
            result["temporary"] = str(matches[0])
        else:
            result["error"] = "Conversion interrupted or unverified"
        results.append(result)
    return results


# ==========================================
# PHASE 5 - PARALLEL HASHING
# ==========================================

def hash_entry(entry):
    try:
        temporary = Path(entry["temporary"])
        if not inside(temporary, OUTPUT):
            raise RuntimeError("Unsafe Adobe output")
        before = fingerprint(temporary)
        if not source_matches(entry):
            raise RuntimeError("Original ORF changed during conversion")
        entry["raw_identity"] = inspect_dng(temporary, identity=True)
        entry["sha256"] = sha256(temporary)
        if fingerprint(temporary) != before:
            raise RuntimeError("DNG changed during validation")
        entry["temporary_fingerprint"] = before
        entry["status"] = "HASHED"
        return entry
    except (OSError, RuntimeError, ValueError, KeyError, struct.error) as error:
        fail(entry, error)
        return None


def parallel_hash(entries):
    with ThreadPoolExecutor(
        max_workers=HASH_WORKERS
    ) as executor:

        results = list(
            executor.map(hash_entry, entries)
        )

    save_manifest()

    return [
        entry for entry in results
        if entry is not None
    ]


# ==========================================
# PHASE 6 - BULK IMPORT
# ==========================================

def require_library(library):
    current = rpc("library.info")
    if (current.get("path") != str(library) or current.get("persistent") is not True
            or current.get("unsavedOps") != 0 or current.get("unsavedError")):
        raise RuntimeError("Library changed or catalog writes are not confirmed")


def catalog_records(paths):
    if not paths:
        return {}
    result = rpc("library.importPreview", {"paths": sorted(str(path) for path in paths)})
    if result.get("scanLimited"):
        raise RuntimeError("Catalog lookup incomplete")
    matches = {}
    requested = set(paths)
    for candidate in result["candidates"]:
        path = Path(candidate["path"])
        photo_id = candidate.get("existing")
        if (path not in requested or candidate.get("duplicate") != "path"
                or type(photo_id) is not int):
            continue
        photo = rpc("photo.inspect", {"id": photo_id})
        if (photo.get("id") == photo_id and photo.get("source") == {"type": "file", "path": str(path)}
                and type(photo.get("deleted")) is bool and photo.get("format") == "DNG"):
            matches[path] = photo
    return matches


def valid_destination(path, folder):
    return path.parent == folder and path.suffix.casefold() == ".dng" and inside(path, folder)


def source_matches(entry):
    source = Path(entry["source"])
    return inside(source, INPUT) and fingerprint(source) == entry["fingerprint"]


def verify_existing(entry, path, staged):
    """Match the full checkpoint, or independently compare the Adobe RAW data."""
    before = fingerprint(path)
    digest = sha256(path)
    if entry["sha256"] == digest:
        match = "sha256"
    elif staged and entry.get("raw_identity"):
        try:
            if inspect_dng(path, identity=True) != entry["raw_identity"]:
                return None
        except (ValueError, KeyError, struct.error):
            return None
        match = "raw"
    else:
        return None
    if fingerprint(path) != before:
        raise RuntimeError("Library DNG changed during verification")
    return digest, before, match


def mark_verified(entry, path, photo, proof, transfer):
    entry.update(status="VERIFIED", destination=str(path), catalog_id=photo["id"],
                 destination_sha256=proof[0], destination_fingerprint=proof[1],
                 verification=proof[2], transfer=transfer)
    entry.pop("error", None)


def import_batch(folder, entries, originals):
    library = originals.parent
    destination = originals / folder
    if not inside(destination, originals):
        raise RuntimeError("Unsafe library destination")
    with directory_fd(destination, create=True):
        pass
    require_library(library)
    progress.phase("Riconciliazione con il catalogo…")
    progress.activity("Destinazione", destination, f"{len(entries)} ORF")

    files = {name_key(path.name): path for path in destination.iterdir()}
    pending = {}
    existing = {}
    for entry in entries:
        try:
            if not source_matches(entry):
                raise RuntimeError("Original ORF changed")
            temporary = Path(entry["temporary"]) if entry.get("temporary") else None
            if temporary is not None and not inside(temporary, OUTPUT):
                raise RuntimeError("Unsafe staged DNG")
            staged = temporary is not None and temporary.is_file()
            if staged and fingerprint(temporary) != entry["temporary_fingerprint"]:
                raise RuntimeError("Staged DNG changed")
            expected = destination / (temporary.name if temporary else Path(entry["relative"]).with_suffix(".dng").name)
            recorded = Path(entry["destination"]) if entry.get("destination") else expected
            paths = [files.get(name_key(expected.name), expected)]
            if valid_destination(recorded, destination):
                paths.insert(0, recorded)
            if not staged:
                # The app can suffix a taken name before the reply reaches us.
                pattern = re.compile(re.escape(name_key(expected.stem)) + r"-\d+\.dng$")
                paths.extend(path for key, path in files.items() if pattern.fullmatch(key))
            collision = False
            for path in dict.fromkeys(paths):
                if not os.path.lexists(path):
                    continue
                if not valid_destination(path, destination) or not path.is_file():
                    raise RuntimeError("Unsafe library DNG collision")
                proof = verify_existing(entry, path, staged)
                if proof:
                    if str(entry["source"]) in existing:
                        raise RuntimeError("More than one library DNG matches")
                    existing[entry["source"]] = (entry, path, proof, staged)
                collision = True
            if entry["source"] in existing:
                continue
            if not staged:
                raise RuntimeError("No matching staged or library DNG")
            if collision:
                log("DNG NAME COLLISION: LightCraft will allocate a free name for %s", expected)
            entry.update(destination=str(expected), status="IMPORTING")
            pending[str(temporary)] = entry
        except (OSError, ValueError, RuntimeError, KeyError, struct.error) as error:
            existing.pop(entry["source"], None)
            fail(entry, error)

    # A prior crash, a retry, or an earlier conversion can leave a verified
    # physical copy. The catalog query also detects deleted records.
    prior_records = catalog_records({path for _, path, _, _ in existing.values()})
    restore_paths = []
    reused = {}
    for entry, path, proof, staged in existing.values():
        photo = prior_records.get(path)
        if photo is None:
            # A matching file is already in its final location. Add the final
            # path itself, so a failed/deduplicated import keeps both copies.
            entry.update(destination=str(path), destination_sha256=proof[0],
                         destination_fingerprint=proof[1], verification=proof[2],
                         status="IMPORTING_EXISTING")
            reused[str(path)] = (entry, path, proof, staged)
        elif photo["deleted"] and not RESTORE_DELETED:
            fail(entry, "Exact RAW is in Recently Deleted; restore disabled")
        else:
            if photo["deleted"]:
                restore_paths.append(str(path))
            reused[str(path)] = (entry, path, proof, staged)

    if STOP.is_set():
        return
    save_manifest()
    if restore_paths or reused or pending:
        progress.phase("Importazione in LightCraft…")
    if restore_paths:
        require_library(library)
        # Re-add only the final paths just verified. photo.restore is gated by
        # the current UI selection in LightCraft 0.22, even with explicit IDs.
        rpc("library.import", {"paths": list(dict.fromkeys(restore_paths)),
                               "mode": "add", "onDeleted": "restore"})

    add_paths = [path for path, (entry, _, _, _) in reused.items()
                 if entry["status"] == "IMPORTING_EXISTING"]
    if add_paths:
        require_library(library)
        rpc("library.import", {"paths": add_paths, "mode": "add", "onDeleted": "skip"})

    report = {}
    if pending and not STOP.is_set():
        require_library(library)
        started = time.monotonic()
        try:
            report = rpc("library.import", {
                "paths": list(pending), "mode": "move", "destination": str(destination),
                "organize": "flat", "onDeleted": "skip",
            })
        except (OSError, RuntimeError, ValueError):
            # The outcome of a dispatched call can be unknown. Never replay it here.
            logging.exception("IMPORT RESPONSE UNKNOWN: reconciling on disk and in catalog")
        log("LIGHTCRAFT BULK: %d requested, %.1fs", len(pending), time.monotonic() - started)

    progress.phase("Verifica dei DNG nella libreria…")
    moved = {row["from"]: Path(row["to"]) for row in report.get("moved", [])
             if isinstance(row, dict) and isinstance(row.get("from"), str)
             and isinstance(row.get("to"), str)}
    all_verified = list(reused.values())
    for source, entry in pending.items():
        path = moved.get(source, Path(entry["destination"]))
        try:
            if os.path.lexists(source) or not valid_destination(path, destination):
                raise RuntimeError("Move unconfirmed; original and staged files preserved")
            proof = verify_existing(entry, path, False)
            if not proof:
                raise RuntimeError("Moved DNG missing or SHA-256 mismatch")
            all_verified.append((entry, path, proof, False))
        except (OSError, RuntimeError) as error:
            fail(entry, error)

    if STOP.is_set():
        save_manifest()
        return
    records = catalog_records({path for _, path, _, _ in all_verified})
    require_library(library)
    reused_entries = {entry["source"] for entry, _, _, _ in reused.values()}
    for entry, path, proof, staged in all_verified:
        photo = records.get(path)
        if photo and not photo["deleted"]:
            transfer = "existing" if entry["source"] in reused_entries else "moved"
            mark_verified(entry, path, photo, proof, transfer)
            if not staged:
                entry["staging_absent"] = True
        else:
            fail(entry, "Active catalog record for the exact library path was not confirmed")
    save_manifest()

    progress.phase("Archiviazione degli ORF…")
    for entry, _, _, _ in all_verified:
        if entry["status"] == "VERIFIED" and not STOP.is_set():
            archive_entry(entry)
    save_manifest()


def archive_entry(entry):
    source = Path(entry["source"])
    target = Path(entry["archive"])
    try:
        if entry["status"] != "VERIFIED" or not inside(source, INPUT) or not inside(target, ARCHIVE):
            raise RuntimeError("Unsafe or unverified archive operation")
        if fingerprint(Path(entry["destination"])) != entry["destination_fingerprint"]:
            raise RuntimeError("Verified library DNG changed")
        with directory_fd(source.parent) as source_fd, directory_fd(target.parent, create=True) as target_fd:
            expected = entry["fingerprint"]
            if stat_fingerprint(os.stat(source.name, dir_fd=source_fd, follow_symlinks=False)) != expected:
                raise RuntimeError("Original ORF changed")
            for suffix in range(1000):
                name = target.name if suffix == 0 else f"{target.stem}__{suffix}{target.suffix}"
                try:
                    if suffix:
                        entry["archive"] = str(target.with_name(name))
                        save_manifest()
                    exclusive_rename(source_fd, source.name, target_fd, name)
                    break
                except FileExistsError:
                    continue
            else:
                raise RuntimeError("No free archive name")
            archived = stat_fingerprint(os.stat(name, dir_fd=target_fd, follow_symlinks=False))
            if archived != expected:
                exclusive_rename(target_fd, name, source_fd, source.name)
                raise RuntimeError("Original changed during archive move")
            entry["status"] = "ARCHIVED"
            progress.activity("Archiviato", Path(entry["archive"]).relative_to(ARCHIVE))
            log("ARCHIVED: %s", entry["archive"])
    except (OSError, RuntimeError) as error:
        fail(entry, error)


# Other RAW formats and DNGs can themselves be the only original.
OTHER_RAW = {".3fr", ".arw", ".cr2", ".cr3", ".dcr", ".dng", ".erf", ".fff",
             ".iiq", ".kdc", ".mos", ".mrw", ".nef", ".nrw", ".orf", ".pef",
             ".raf", ".raw", ".rw2", ".rwl", ".sr2", ".srf", ".srw", ".x3f"}


def cleanup_sources(current, entries):
    if not DELETE_NON_ORF or STOP.is_set():
        return
    groups = defaultdict(list)
    for entry in entries:
        groups[Path(entry["source"]).parent].append(entry)
    for folder, items in groups.items():
        if any(entry["status"] != "ARCHIVED" for entry in items):
            continue
        candidates = {path: identity for path, identity in current.items()
                      if path.parent == folder and path.suffix.casefold() != ".orf"}
        # A file-only trigger cannot authorize cleaning siblings it never saw.
        if not candidates:
            continue
        try:
            with directory_fd(folder) as fd:
                expected = {path.name: identity for path, identity in candidates.items()}

                def files_present():
                    result = {}
                    for name in os.listdir(fd):
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode):
                            continue
                        result[name] = stat_fingerprint(info)
                    return result

                if files_present() != expected or STOP.wait(STABILITY_SECONDS) or files_present() != expected:
                    continue
                for path, identity in candidates.items():
                    if (STOP.is_set() or path.name.startswith(".lightcraft-cleanup-")
                            or path.suffix.casefold() in OTHER_RAW):
                        continue
                    if files_present() != expected:
                        break
                    quarantine = f".lightcraft-cleanup-{uuid.uuid4().hex}"
                    exclusive_rename(fd, path.name, fd, quarantine)
                    if stat_fingerprint(os.stat(quarantine, dir_fd=fd, follow_symlinks=False)) != identity:
                        exclusive_rename(fd, quarantine, fd, path.name)
                        break
                    os.unlink(quarantine, dir_fd=fd)
                    del expected[path.name]
                    plan["other_files"].append({"path": str(path), "fingerprint": identity,
                                                "status": "DELETED"})
                    progress.activity("Pulizia", path.relative_to(INPUT))
                    log("DELETED: %s", path)
        except OSError:
            logging.exception("Non-ORF cleanup suspended for %s", folder)
    save_manifest()


def cleanup_workspace():
    if not WORK.exists():
        return

    # Remove empty directories only.
    # Preserve unverified DNGs for recovery.

    for root, dirs, files in os.walk(
        WORK,
        topdown=False
    ):
        try:
            Path(root).rmdir()
        except OSError:
            pass






def memory_pressure():

    try:

        result = subprocess.run(
            [
                "/usr/sbin/sysctl",
                "-n",
                "kern.memorystatus_vm_pressure_level"
            ],
            capture_output=True,
            text=True,
            timeout=5
        )

        level = int(result.stdout.strip())

        return {
            1: "NORMAL",
            2: "WARNING",
            4: "CRITICAL"
        }.get(level, "UNKNOWN")

    except Exception:

        return "UNKNOWN"


def swap_used_mb():

    try:

        result = subprocess.run(
            [
                "/usr/sbin/sysctl",
                "-n",
                "vm.swapusage"
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
            env={**os.environ, "LC_ALL": "C"}
        )

        match = re.search(
            r"used\s*=\s*(\d+(?:[.,]\d+)?)\s*([KMGT])",
            result.stdout
        )

        if not match:
            return None

        value = float(
            match.group(1).replace(",", ".")
        )

        unit = match.group(2)

        factors = {
            "K": 1 / 1024,
            "M": 1,
            "G": 1024,
            "T": 1024 * 1024
        }

        return value * factors[unit]

    except Exception:
        return None


class ConversionBudget:
    """Use the benchmark limit, with a temporary pause under memory pressure."""

    def __init__(self):
        self.last_sample = float("-inf")
        self.last_report = float("-inf")
        self.last_state = None
        self.swap_samples = deque()
        self.blocked_until = 0
        self.congested = False
        self.limit = ADOBE_WORKERS

    def update(self):
        now = time.monotonic()
        if now - self.last_sample < MEMORY_CHECK_INTERVAL:
            return
        self.last_sample = now
        pressure, swap = memory_pressure(), swap_used_mb()
        while self.swap_samples and self.swap_samples[0][0] < now - 60:
            self.swap_samples.popleft()
        growth = 0
        if swap is not None:
            self.swap_samples.append((now, swap))
            growth = swap - min(value for _, value in self.swap_samples)
        if pressure in {"WARNING", "CRITICAL"} or growth > MAX_SWAP_GROWTH_MB:
            self.blocked_until = now + 30
            self.swap_samples.clear()
        self.limit = 1 if pressure == "UNKNOWN" or swap is None else ADOBE_WORKERS
        self.congested = now < self.blocked_until
        state = (pressure, self.limit, self.congested)
        if state != self.last_state or now - self.last_report >= 60:
            log("SCHEDULER: pressure=%s swap_mb=%s growth_60s_mb=%.1f limit=%d paused=%s",
                pressure, swap, growth, self.limit, self.congested)
            self.last_state, self.last_report = state, now


def output_signature(directory):

    result = []

    for file in directory.glob("*"):

        try:

            if file.is_symlink() or file.suffix.casefold() != ".dng" or not file.is_file():
                continue

            info = file.stat()

            result.append(
                (
                    file.name,
                    info.st_size,
                    info.st_mtime_ns
                )
            )

        except OSError:

            continue

    return tuple(sorted(result))



def initialize_library():

    progress.phase("Apertura di LightCraft in modalità Control…")
    start_control()

    library_info = rpc("library.info")

    library = Path(library_info["path"])

    if EXPECTED_LIBRARY and library != Path(EXPECTED_LIBRARY):
        raise RuntimeError("Unexpected LightCraft library")
    if not library.is_dir():
        raise RuntimeError("Invalid library path")

    require_library(library)

    originals = library / "Originals"
    if not inside(originals, library):
        raise RuntimeError("Unsafe library Originals directory")

    for forbidden in (
        INPUT, OUTPUT, ARCHIVE
    ):

        if (
            inside(originals, forbidden)
            or inside(forbidden, originals)
        ):
            raise RuntimeError("Unsafe library location")

    with directory_fd(originals, create=True):
        pass

    plan["library"] = str(library)
    progress.send(folders={"Libreria": str(originals)})
    save_manifest()

    return library, originals


def consume_batch(results, entries):

    lookup = {
        entry["source"]: entry
        for entry in entries
    }

    converted = []

    for result in results:

        entry = lookup[result["source"]]

        if result.get("error"):

            fail(entry, result["error"])
            continue

        entry["temporary"] = result["temporary"]
        entry["status"] = "CONVERTED"

        converted.append(entry)

    save_manifest()

    return parallel_hash(converted)


def import_grouped(entries, library, originals):

    groups = defaultdict(list)

    for entry in entries:

        folder = str(
            Path(entry["relative"]).parent
        )

        groups[folder].append(entry)

    for folder, items in groups.items():

        if STOP.is_set():
            break

        import_batch(
            folder,
            items,
            originals
        )




def recover_checkpoints(entries, records):

    def recover_one(entry):
        for library, old in records.get(entry["source"], []):
            if old.get("fingerprint") != entry["fingerprint"]:
                continue
            try:
                temporary = Path(old["temporary"]) if old.get("temporary") else None
                if temporary is not None and not inside(temporary, OUTPUT):
                    continue
                if temporary is not None and temporary.is_file():
                    before = fingerprint(temporary)
                    if sha256(temporary) != old["sha256"]:
                        continue
                    identity = inspect_dng(temporary, identity=True)
                    if fingerprint(temporary) != before:
                        continue
                    entry.update(temporary=str(temporary), sha256=old["sha256"], raw_identity=identity,
                                 temporary_fingerprint=before, status="HASHED")
                    if old.get("destination"):
                        entry["destination"] = old["destination"]
                    return True
                if old.get("destination") and library:
                    destination = Path(old["destination"])
                    folder = Path(library) / "Originals" / Path(entry["relative"]).parent
                    if not inside(folder, Path(library)) or not valid_destination(destination, folder):
                        continue
                    alternatives = [destination]
                    if folder.is_dir():
                        pattern = re.compile(re.escape(name_key(destination.stem)) + r"-\d+\.dng$")
                        alternatives.extend(path for path in folder.iterdir()
                                            if pattern.fullmatch(name_key(path.name)))
                    if not any(path.is_file() and valid_destination(path, folder)
                               and sha256(path) == old["sha256"] for path in alternatives):
                        continue
                    entry.update(temporary=old.get("temporary"), sha256=old["sha256"],
                                 destination=old["destination"], checkpoint_library=library,
                                 status="RECOVERING")
                    return True
            except (OSError, RuntimeError, ValueError, KeyError, struct.error):
                continue
        return False

    with ThreadPoolExecutor(max_workers=HASH_WORKERS) as executor:
        matches = list(executor.map(recover_one, entries))
    recovered, pending = [], []
    for entry, matched in zip(entries, matches):
        (recovered if matched else pending).append(entry)
        if matched:
            progress.activity("Checkpoint recuperato", entry["relative"])
    log("RECOVERY: %d checkpoints and %d pending conversions", len(recovered), len(pending))
    save_manifest()
    return recovered, pending


def reconcile_archived(records, arguments, library, originals):
    recovered = []
    roots = [Path(os.path.abspath(argument)) for argument in arguments]
    for source, history in records.items():
        path = Path(source)
        if os.path.lexists(path) or not inside(path, INPUT):
            continue
        if not any(path == root or inside(path, root) for root in roots):
            continue
        for previous_library, entry in history:
            if entry.get("status") == "ARCHIVED":
                break
            if (previous_library != str(library) or not entry.get("catalog_id")
                    or not entry.get("destination_sha256") or not entry.get("archive")):
                continue
            target, destination = Path(entry["archive"]), Path(entry["destination"])
            folder = originals / path.relative_to(INPUT).parent
            try:
                if (inside(target, ARCHIVE) and valid_destination(destination, folder)
                        and fingerprint(target) == entry["fingerprint"]
                        and sha256(destination) == entry["destination_sha256"]):
                    recovered.append(entry.copy())
                    break
            except OSError:
                continue
    for offset in range(0, len(recovered), BATCH_SIZE):
        chunk = recovered[offset:offset + BATCH_SIZE]
        photos = catalog_records({Path(entry["destination"]) for entry in chunk})
        require_library(library)
        for entry in chunk:
            photo = photos.get(Path(entry["destination"]))
            if photo and not photo["deleted"] and photo["id"] == entry["catalog_id"]:
                entry.update(status="ARCHIVED", recovered_archive=True)
                entry.pop("error", None)
                plan["files"].append(entry)
                progress.activity("Archivio riconciliato", entry["relative"])
    save_manifest()


def produce_batches(batches, ready, slots):
    """Own conversion submissions, including while the catalog writer is busy."""
    pending = deque(batches)
    budget = ConversionBudget()
    blocked_since = None
    active = {}
    last_queue = None
    try:
        with ThreadPoolExecutor(max_workers=ADOBE_WORKERS) as executor:
            while (pending or active) and not STOP.is_set():
                budget.update()
                for future in list(active):
                    if future.done():
                        index, entries = active.pop(future)
                        try:
                            result = future.result()
                        except Exception as error:
                            logging.exception("Adobe batch %d failed", index)
                            result = [{"source": entry["source"], "error": str(error)} for entry in entries]
                        ready.put((index, entries, result))

                while (pending and not budget.congested and len(active) < budget.limit
                       and slots.acquire(blocking=False)):
                    index, entries = pending.popleft()
                    active[executor.submit(convert_batch, index, entries)] = (index, entries)

                queue_state = (len(pending), ready.qsize(), budget.limit, budget.congested)
                if queue_state != last_queue:
                    last_queue = queue_state
                    progress.send(queued=queue_state[0], ready=queue_state[1], slots=queue_state[2],
                                  paused=queue_state[3])

                if pending and not active and budget.congested:
                    blocked_since = blocked_since or time.monotonic()
                    if time.monotonic() - blocked_since > PRESSURE_WAIT_TIMEOUT:
                        raise RuntimeError("Memory pressure timeout; unconverted ORFs preserved")
                else:
                    blocked_since = None

                if active:
                    wait(tuple(active), timeout=1, return_when=FIRST_COMPLETED)
                elif pending:
                    STOP.wait(1)
    except Exception as error:
        ready.put(error)
    finally:
        ready.put(None)


def execute_pipeline(batches, recovered, library_state, *, import_entries=import_grouped):
    if not batches and not recovered:
        return library_state
    ready = queue.Queue()
    slots = threading.BoundedSemaphore(MAX_READY_BATCHES)
    index_offset = plan.get("batch_count", 0)
    plan["batch_count"] = index_offset + len(batches)
    plan["status"] = "PROCESSING"
    progress.phase("Preparazione dei lotti…")
    progress.send(batchCount=plan["batch_count"], recoveredCount=len(recovered))
    save_manifest()
    producer = threading.Thread(target=produce_batches,
                                args=(enumerate(batches, start=index_offset + 1), ready, slots))
    started = time.monotonic()
    validated = moved = archived = 0
    producer.start()

    def consume(index, entries, results):
        nonlocal library_state, validated, moved, archived
        if results is None:
            progress.phase("Verifica dei checkpoint DNG…")
            hashed = entries
        else:
            progress.phase("Controllo RAW e SHA-256 dei DNG…")
            hashed = consume_batch(results, entries)
        validated += sum(bool(entry.get("temporary_fingerprint")) for entry in hashed)
        if hashed and not STOP.is_set():
            if library_state is None:
                library_state = initialize_library()
            library, originals = library_state
            eligible = []
            for entry in hashed:
                if entry.get("checkpoint_library", str(library)) != str(library):
                    fail(entry, "Checkpoint belongs to another library")
                else:
                    eligible.append(entry)
            import_entries(eligible, library, originals)
        timestamps = time.monotonic() - started
        moved += sum(entry.get("transfer") == "moved" for entry in entries)
        archived += sum(entry["status"] == "ARCHIVED" for entry in entries)
        log("PROGRESS: batch=%d validated=%d moved=%d archived=%d queued=%d "
            "elapsed=%.1fs validated_per_min=%.1f", index, validated, moved, archived,
            ready.qsize(), timestamps, validated * 60 / max(timestamps, 1))
        save_manifest()

    try:
        for offset in range(0, len(recovered), BATCH_SIZE):
            if STOP.is_set():
                break
            consume(0, recovered[offset:offset + BATCH_SIZE], None)
        while not STOP.is_set():
            progress.phase("Conversione Adobe in corso…")
            item = ready.get()
            if item is None:
                break
            if isinstance(item, Exception):
                raise item
            try:
                consume(*item)
            finally:
                slots.release()
    except BaseException:
        STOP.set()
        raise
    finally:
        producer.join()
    return library_state


def run(arguments):
    started = time.monotonic()
    arguments = arguments or [str(INPUT)]
    log("========== START v%s %s ==========", VERSION, JOB_ID)
    plan["configuration"] = {
        "batch_size": BATCH_SIZE, "adobe_workers": ADOBE_WORKERS, "adobe_mp": ADOBE_MP,
        "adobe_preview": ADOBE_PREVIEW, "delete_non_orf": DELETE_NON_ORF,
        "restore_deleted": RESTORE_DELETED,
    }
    progress.phase("Lettura dei job precedenti…")
    records = load_checkpoints()
    progress.phase("Ricerca ORF e controllo di stabilità…")
    current = settled_snapshot(arguments)
    seen = set()
    library_state = None
    initial_sources = 0

    while current and not STOP.is_set():
        new = {path: identity for path, identity in current.items()
               if (path, tuple(identity)) not in seen}
        seen.update((path, tuple(identity)) for path, identity in current.items())
        entries = add_to_plan(new)
        if not entries:
            break
        initial_sources += len(entries)
        progress.phase("Ricerca dei checkpoint DNG…")
        recovered, pending = recover_checkpoints(entries, records)
        if pending and not Path(CONVERTER).is_file():
            raise RuntimeError("Adobe DNG Converter not installed")
        library_state = execute_pipeline(make_batches(pending), recovered, library_state)
        progress.phase("Pulizia e ricerca di nuovi ORF…")
        cleanup_sources(current, entries)
        observed = snapshot(arguments)
        if STOP.is_set() or not any(
            path.suffix.casefold() == ".orf" and (path, tuple(identity)) not in seen
            for path, identity in observed.items()
        ):
            break
        current = settled_snapshot(arguments)

    if not STOP.is_set() and any(
        entry.get("status") in {"VERIFIED", "FAILED"} and entry.get("catalog_id")
        and not os.path.lexists(source)
        and any(inside(Path(source), Path(os.path.abspath(arg))) for arg in arguments)
        for source, history in records.items() for _, entry in history[:1]
    ):
        library_state = library_state or initialize_library()
        reconcile_archived(records, arguments, *library_state)

    progress.phase("Salvataggio del riepilogo…")
    cleanup_workspace()
    remaining = snapshot(arguments) if not STOP.is_set() else {}
    archived = sum(entry["status"] == "ARCHIVED" for entry in plan["files"])
    total = len(plan["files"])
    plan.update(status="INTERRUPTED" if STOP.is_set() else "COMPLETED"
                if archived == total and not any(p.suffix.casefold() == ".orf" for p in remaining)
                else "PARTIAL", elapsed_seconds=round(time.monotonic() - started, 2),
                archived_count=archived)
    save_manifest()
    log("SUMMARY: %d/%d archived, %d ORF processed, status=%s, %.1fs",
        archived, total, initial_sources, plan["status"], plan["elapsed_seconds"])


def main(job=run, *, progress_started=False):
    for directory in (INPUT, OUTPUT, ARCHIVE, JOBS, LOGS):
        with directory_fd(directory, create=True):
            pass
    logging.basicConfig(filename=LOGS / "conversion.log", level=logging.INFO,
                        format="%(asctime)s - %(message)s")
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, lambda *_: STOP.set())

    if not progress_started:
        progress.start(
            JOB_ID,
            LOGS / "conversion.log",
            {"ORF": INPUT, "Staging": WORK, "Archivio": ARCHIVE},
        )
    progress.phase("Attesa del turno di importazione…")
    status = 0
    lock_path = LOGS / ".importer-v5.lock"
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            job(sys.argv[1:])
            if plan["status"] != "COMPLETED":
                status = 1
        except Exception as error:
            logging.exception("FATAL WORKFLOW ERROR")
            plan.update(status="FAILED", error=str(error))
            status = 1
        finally:
            try:
                if control_session:
                    progress.phase("Ripristino di LightCraft in modalità normale…")
                restore_standard()
            except Exception as error:
                logging.exception("STANDARD MODE RESTORE FAILED")
                plan["restore_error"] = str(error)
                status = 1
            plan["exit_status"] = status
            save_manifest()
            log("========== END v%s %s ==========", VERSION, JOB_ID)
    progress.finish(plan, status)
    return status


if __name__ == "__main__":
    sys.exit(main())
