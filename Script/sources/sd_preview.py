"""Read the capture date from ORF metadata without decoding the image."""
from datetime import datetime
import os
import struct

from importer import directory_fd, stat_fingerprint


def exif_capture_date(stream, size):
    header = stream.read(8192)

    def at(offset, length):
        if offset < 0 or offset + length > size:
            raise ValueError("Invalid metadata offset")
        if offset + length <= len(header):
            return header[offset:offset + length]
        stream.seek(offset)
        return stream.read(length)

    if len(header) < 8:
        return None
    endian = {b"II": "<", b"MM": ">"}.get(header[:2])
    if endian is None or struct.unpack_from(endian + "H", header, 2)[0] not in {42, 0x4F52, 0x5352}:
        return None

    def tags(offset):
        if offset < 8:
            return {}
        count, = struct.unpack(endian + "H", at(offset, 2))
        if count > 512:
            return {}
        return {tag: (kind, length, value) for tag, kind, length, value in
                struct.iter_unpack(endian + "HHI4s", at(offset + 2, count * 12))}

    root = tags(struct.unpack_from(endian + "I", header, 4)[0])
    exif = {}
    if (pointer := root.get(34665)) and pointer[:2] == (4, 1):
        try:
            exif = tags(struct.unpack(endian + "I", pointer[2])[0])
        except (ValueError, struct.error):
            pass
    for table, tag in ((exif, 36867), (exif, 36868), (root, 306)):
        field = table.get(tag)
        if field and field[0] == 2 and 19 <= field[1] <= 64:
            try:
                raw = at(struct.unpack(endian + "I", field[2])[0], field[1])
                return datetime.strptime(raw[:19].decode("ascii"), "%Y:%m:%d %H:%M:%S")
            except (ValueError, struct.error):
                continue
    return None


def capture_date(path, identity):
    try:
        with directory_fd(path.parent) as directory:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                if stat_fingerprint(os.fstat(stream.fileno())) != identity:
                    raise RuntimeError(f"L’ORF è cambiato: {path}")
                try:
                    capture = exif_capture_date(stream, identity[2])
                except (ValueError, struct.error):
                    capture = None
    except OSError:
        capture = None
    return capture


def photo_date(path, identity):
    return capture_date(path, identity) or datetime.fromtimestamp(identity[3] / 1_000_000_000)


def card_item(identifier, path, identity, jpeg=None):
    date = photo_date(path, identity)
    return {"id": identifier, "path": str(path), "name": path.name,
            "date": date.strftime("%Y-%m-%d"), "time": date.strftime("%H:%M:%S"),
            "jpegPath": str(jpeg) if jpeg else None}


def confirmed_choice(payload, available_ids):
    if not isinstance(payload, dict):
        raise ValueError("Risposta della dashboard non valida")
    mode = payload.get("mode")
    if mode == "cancel":
        return mode, set()
    ids = payload.get("ids")
    if (mode not in ("new", "replace") or not isinstance(ids, list) or not ids
            or len(ids) > len(available_ids)
            or any(type(identifier) is not int or identifier not in available_ids for identifier in ids)):
        raise ValueError("Selezione della dashboard non valida")
    selection = set(ids)
    if len(selection) != len(ids):
        raise ValueError("La selezione ha identificativi duplicati")
    return mode, selection
