"""Publish job progress to the optional macOS window."""

import json
import logging
import os
import subprocess
import tempfile
import threading
from collections import Counter
from pathlib import Path


class ImportProgress:
    def __init__(self):
        self._stream = None
        self._lock = threading.Lock()
        self._phase = None
        self._process = None
        self._decision = None

    def start(self, job_id, log_path, folders, *, with_confirmation=False):
        default_directory = Path(__file__).resolve().parent
        if default_directory.name == "sources":
            default_directory = default_directory.parent
        executable = Path(os.environ.get("LIGHTCRAFT_RUNTIME_DIR", str(default_directory))) / "LightCraft Import Progress"
        try:
            if with_confirmation:
                self._decision = tempfile.TemporaryDirectory(prefix="lightcraft-choice-")
            args = [str(executable), job_id, str(log_path), str(os.getpid())]
            if self._decision is not None:
                args.append(str(Path(self._decision.name) / "decision"))
            # Separate read/write positions; the file disappears once both handles close.
            # A closed or slow window cannot block the importer or fill a pipe.
            with tempfile.TemporaryDirectory(prefix="lightcraft-progress-") as directory:
                events = Path(directory) / "events.jsonl"
                self._stream = events.open("wb", buffering=0)
                with events.open("rb") as reader:
                    self._process = subprocess.Popen(
                        args,
                        stdin=reader,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
        except OSError:
            self.close()
            logging.warning("Progress window unavailable", exc_info=True)

        self.send(folders={key: str(path) for key, path in folders.items()})

    def confirm_card(self, volume, items, still_available, stop, *, kind="sd"):
        if self._decision is None or self._process is None:
            raise RuntimeError("Dashboard non disponibile per la conferma")
        decision = Path(self._decision.name) / "decision"
        self.phase("Importazione da scheda SD" if kind == "sd" else "Importazione da cartella")
        from sd_preview import confirmed_choice

        self.send(card={"name": volume, "items": items, "kind": kind})
        available_ids = {item["id"] for item in items}
        while not stop.is_set() and self._process.poll() is None and still_available():
            try:
                answer = decision.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                stop.wait(0.25)
                continue
            try:
                return confirmed_choice(json.loads(answer), available_ids)
            except ValueError as error:
                raise RuntimeError(str(error)) from error
        return "cancel", set()

    def send(self, **event):
        with self._lock:
            if self._stream is None:
                return
            try:
                payload = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8", errors="replace")
                if self._stream.write(payload) != len(payload):
                    raise OSError("Incomplete progress update")
            except OSError:
                self.close()
                logging.warning("Progress updates unavailable", exc_info=True)

    def phase(self, phase):
        if phase != self._phase:
            self._phase = phase
            self.send(phase=phase)

    def activity(self, operation, path, detail=None):
        self.send(activity=[operation, str(path), detail or ""])

    def checkpoint(self, files, other_files):
        if self._stream is None:
            return

        counts = Counter(entry["status"] for entry in files)
        self.send(
            total=len(files),
            archived=counts["ARCHIVED"],
            failed=counts["FAILED"],
            remaining=len(files) - counts["ARCHIVED"] - counts["FAILED"],
            hashed=counts["HASHED"],
            deleted=sum(entry["status"] == "DELETED" for entry in other_files),
        )

    def conversion(self, batch, total, signature, pid, directory):
        if self._stream is None:
            return

        outputs = [
            (name, size, mtime)
            for name, size, mtime in signature
            if name.lower().endswith(".dng") and size > 0
        ]
        latest = max(outputs, key=lambda output: output[2], default=None)
        self.send(
            batch=batch,
            visible=len(outputs),
            batchTotal=total,
            batchBytes=sum(size for _, size, _ in outputs),
            batchPID=pid,
            batchFolder=str(directory),
            batchFile=latest[0] if latest else None,
        )

    def finish(self, plan, exit_status):
        if plan.get("restore_error"):
            phase = "Ripristino di LightCraft non riuscito"
        elif plan["status"] == "FAILED":
            phase = "Importazione non riuscita"
        elif plan["status"] == "CANCELLED":
            phase = "Importazione annullata"
        elif plan["status"] == "INTERRUPTED":
            phase = "Esecuzione interrotta"
        elif exit_status != 0:
            phase = "Importazione parziale"
        elif not plan["files"]:
            phase = "Nessun ORF da importare"
        else:
            phase = "Importazione completata"

        detail = plan.get("restore_error") or plan.get("error")
        summary = {}
        if detail is None and (card := plan.get("sd")):
            template = ("%@ ORF archiviati  ·  %@ DNG sostituiti  ·  "
                        "%@ duplicati saltati  ·  %@ da verificare")
            values = [str(plan.get("archived_count", 0)), str(card.get("replaced", 0)),
                      str(len(card["skipped"])), str(len(card["attention"]))]
            summary = {"detailTemplate": template, "detailArguments": values}
            detail = template.replace("%@", "%s") % tuple(values)
        self.send(phase=phase, finished=True, success=exit_status == 0, detail=detail, **summary)
        self.close()

    def close(self):
        if self._decision is not None:
            self._decision.cleanup()
            self._decision = None
        if self._stream is not None:
            self._stream.close()
            self._stream = None
