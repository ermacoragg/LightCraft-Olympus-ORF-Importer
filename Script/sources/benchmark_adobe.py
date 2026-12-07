#!/usr/bin/env python3
"""Compare Adobe DNG profiles on the same 50 ORFs in isolated scratch space."""
import argparse
import collections
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import struct
import subprocess
import tempfile
import time

ADOBE = "/Applications/Adobe DNG Converter.app/Contents/MacOS/Adobe DNG Converter"
PROFILES = [(1, True, 2), (2, True, 2), (3, True, 2), (3, False, 2),
            (1, False, 2), (1, True, 1), (1, True, 0)]


from dng import inspect_dng


def metric(*command):
    result = subprocess.run(command, capture_output=True, text=True, timeout=5,
                            env={**os.environ, "LC_ALL": "C"})
    return result.stdout.strip() if result.returncode == 0 else None


def measure(scratch, sources, name, count, mp, preview):
    base = scratch / name
    base.mkdir()
    processes = []
    samples = []
    expected = {}
    pressure_key = "kern.memorystatus_vm_pressure_level"
    swap_key = "vm.swapusage"
    initial_pressure = metric("/usr/sbin/sysctl", "-n", pressure_key)
    initial_swap = metric("/usr/sbin/sysctl", "-n", swap_key)
    start = time.monotonic()
    try:
        for index in range(count):
            directory = base / str(index)
            directory.mkdir()
            paths = sources[index::count]
            expected[directory] = {path.stem.casefold() for path in paths}
            with (base / f"adobe-{index}.log").open("w") as log:
                command = ["/usr/bin/time", "-lp", ADOBE]
                if mp:
                    command.append("-mp")
                command.extend(["-c", f"-p{preview}", "-d", str(directory), *map(str, paths)])
                processes.append(subprocess.Popen(command, stdout=log,
                                                  stderr=subprocess.STDOUT,
                                                  start_new_session=True))
        while any(process.poll() is None for process in processes):
            elapsed = time.monotonic() - start
            if elapsed > 900:
                raise TimeoutError(name)
            children = metric("/bin/ps", "-axo", "pid=,ppid=,%cpu=,rss=,comm=") or ""
            parents = {str(process.pid) for process in processes}
            adobe = [line.split(maxsplit=4) for line in children.splitlines() if line.strip()]
            adobe = [row for row in adobe if len(row) == 5 and row[1] in parents]
            samples.append({
                "seconds": round(elapsed, 2),
                "pressure": metric("/usr/sbin/sysctl", "-n", pressure_key),
                "swap": metric("/usr/sbin/sysctl", "-n", swap_key),
                "cpu_percent": sum(float(row[2]) for row in adobe) if adobe else None,
                "rss_kib": sum(int(row[3]) for row in adobe) if adobe else None,
                "visible": sum(len(list(d.glob("*.dng"))) for d in expected),
            })
            try:
                next(process for process in processes if process.poll() is None).wait(timeout=3)
            except (StopIteration, subprocess.TimeoutExpired):
                pass
        seconds = time.monotonic() - start
    finally:
        for process in processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()

    valid, errors, byte_count = 0, [], 0
    compressions = collections.Counter()
    for directory, names in expected.items():
        seen = set()
        for path in sorted(directory.iterdir()):
            if path.suffix.casefold() != ".dng":
                continue
            stem = path.stem.casefold()
            try:
                if stem not in names or stem in seen:
                    raise ValueError("Unexpected/duplicate DNG name")
                compressions.update(inspect_dng(path))
                byte_count += path.stat().st_size
                valid += 1
                seen.add(stem)
            except (ValueError, KeyError, OSError, struct.error) as error:
                errors.append(f"{path.name}: {error}")
        if names - seen:
            errors.append(f"Missing/invalid DNG: {len(names - seen)}")
    return {"name": name, "workers": count, "mp": mp, "preview": preview,
            "seconds": round(seconds, 3), "valid": valid, "dng_per_min": valid * 60 / seconds,
            "output_bytes": byte_count, "raw_compressions": dict(compressions),
            "exit_codes": [process.returncode for process in processes], "errors": errors,
            "pressure_start": initial_pressure, "swap_start": initial_swap,
            "pressure_end": metric("/usr/sbin/sysctl", "-n", pressure_key),
            "swap_end": metric("/usr/sbin/sysctl", "-n", swap_key), "samples": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--scratch", type=Path, default=Path("/private/tmp"))
    parser.add_argument("--profiles", help="Comma-separated worker:mp(0/1):preview triples")
    args = parser.parse_args()
    profiles = PROFILES if args.profiles is None else [
        (int(workers), bool(int(mp)), int(preview)) for workers, mp, preview in
        (item.split(":") for item in args.profiles.split(","))
    ]
    with (args.root / "Logs/.importer-v5.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        active = metric("/bin/ps", "-axo", "comm=")
        if active is None or any(line.strip() == ADOBE for line in active.splitlines()):
            raise RuntimeError("Cannot establish that Adobe is idle")
        scratch = Path(tempfile.mkdtemp(prefix="lightcraft-benchmark-", dir=args.scratch))
        print(scratch, flush=True)
        inputs = scratch / "inputs"
        inputs.mkdir()
        sources = []
        sample = []
        seen = set()
        for directory, dirs, names in os.walk(args.root / "ORF"):
            dirs[:] = sorted(d for d in dirs if not (Path(directory) / d).is_symlink())
            for name in sorted(names):
                original = Path(directory) / name
                if original.suffix.casefold() != ".orf" or original.is_symlink():
                    continue
                stem = original.stem.casefold()
                if stem not in seen and original.is_file():
                    seen.add(stem)
                    sample.append(original)
        if len(sample) < 50:
            raise RuntimeError("Need 50 distinct ORF names")
        reports = {"inputs": [], "results": []}
        for index in range(50):
            original = sample[index * (len(sample) - 1) // 49]
            target = inputs / original.name
            before = original.stat()
            shutil.copyfile(original, target)
            after = original.stat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_ino, after.st_size, after.st_mtime_ns
            ):
                raise RuntimeError(f"Unstable sample: {original}")
            with target.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            reports["inputs"].append({"name": target.name, "bytes": before.st_size, "sha256": digest})
            sources.append(target)
        for index, (workers, mp, preview) in enumerate(profiles, 1):
            name = f"{index:02d}-{workers}w-mp{int(mp)}-p{preview}"
            print(f"START {name}", flush=True)
            result = measure(scratch, sources, name, workers, mp, preview)
            reports["results"].append(result)
            (scratch / "results.json").write_text(json.dumps(reports, indent=2))
            print({key: value for key, value in result.items() if key != "samples"}, flush=True)


if __name__ == "__main__":
    main()
