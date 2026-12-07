"""Inspect classic TIFF DNGs from Adobe without rendering their previews."""
import hashlib
import struct

# RAW interpretation and capture identity tags, excluding software-generated
# previews, offsets and conversion metadata.
CAMERA_TAGS = {
    271, 272, 274, 50708, 50721, 50722, 50723, 50724, 50725, 50726,
    50727, 50728, 50729, 50730, 50731, 50732, 50735, 50778, 50779,
    50781, 50827, 50936, 50964, 50965, 50966, 50967, 50972,
    50973, 50974, 51041, 51111, 51112,
}
RAW_TAGS = {
    256, 257, 258, 259, 262, 266, 274, 277, 278, 284, 317, 322, 323,
    33421, 33422, 339, 50710, 50711, 50712, 50713, 50714, 50715, 50716,
    50717, 50718, 50719, 50720, 50733, 50734, 50738, 50739, 50829,
    50830, 50972, 50973, 51008, 51009, 51022, 51125,
}
TYPE_WIDTH = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1,
              8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}

def inspect_dng(path, identity=False):
    """Check TIFF/DNG headers, RAW IFD and the bounds of all RAW strips/tiles."""
    size = path.stat().st_size
    with path.open("rb") as stream:
        header = stream.read(8)
        endian = {b"II": "<", b"MM": ">"}[header[:2]]
        magic, first = struct.unpack(endian + "HI", header[2:])
        if magic != 42:
            raise ValueError("Invalid TIFF header")
        pending, visited, raw = [first], set(), []
        payload = hashlib.sha256()
        metadata = {}
        dng_version = False
        while pending:
            offset = pending.pop()
            if not offset or offset in visited:
                continue
            if len(visited) >= 64 or not 8 <= offset < size:
                raise ValueError("Invalid TIFF directory")
            visited.add(offset)
            stream.seek(offset)
            count, = struct.unpack(endian + "H", stream.read(2))
            if count > 512:
                raise ValueError("Invalid TIFF directory size")
            records = stream.read(12 * count)
            next_ifd, = struct.unpack(endian + "I", stream.read(4))
            pending.append(next_ifd)
            tags = {}
            camera_tags, raw_tags = {}, {}
            for tag, kind, n, data in struct.iter_unpack(endian + "HHI4s", records):
                if tag == 50706:
                    dng_version = True
                if identity and tag in CAMERA_TAGS | RAW_TAGS:
                    width = TYPE_WIDTH[kind]
                    value_size = n * width
                    if not 0 < value_size <= min(size, 4_000_000):
                        raise ValueError("Invalid RAW metadata size")
                    if value_size > 4:
                        pointer, = struct.unpack(endian + "I", data)
                        if pointer + value_size > size:
                            raise ValueError("RAW metadata outside file")
                        stream.seek(pointer)
                        value = stream.read(value_size)
                    else:
                        value = data[:value_size]
                    if tag in CAMERA_TAGS:
                        camera_tags[tag] = value
                    if tag in RAW_TAGS:
                        raw_tags[tag] = value
                if tag not in {259, 262, 273, 279, 324, 325, 330}:
                    continue
                fmt = {3: "H", 4: "I", 13: "I"}[kind]
                length = n * struct.calcsize(fmt)
                if length > min(size, 1_000_000):
                    raise ValueError("Invalid TIFF tag size")
                if length > 4:
                    pointer, = struct.unpack(endian + "I", data)
                    if pointer + length > size:
                        raise ValueError("TIFF tag outside file")
                    stream.seek(pointer)
                    data = stream.read(length)
                tags[tag] = struct.unpack(endian + fmt * n, data[:length])
            if offset == first:
                metadata.update(camera_tags)
            pending.extend(tags.get(330, ()))
            if tags.get(262) not in {(32803,), (34892,)}:
                continue
            offsets = tags.get(324, tags.get(273, ()))
            lengths = tags.get(325, tags.get(279, ()))
            if not offsets or len(offsets) != len(lengths) or any(
                start < 8 or length <= 0 or start + length > size
                for start, length in zip(offsets, lengths)
            ):
                raise ValueError("RAW payload outside file")
            raw.extend(tags.get(259, ()))
            if identity:
                payload.update(repr((endian, sorted(raw_tags.items()), lengths)).encode())
                for start, length in zip(offsets, lengths):
                    stream.seek(start)
                    for chunk_size in [1_048_576] * (length // 1_048_576) + [length % 1_048_576]:
                        payload.update(stream.read(chunk_size))

        if not dng_version or not raw:
            raise ValueError("DNG RAW IFD missing")
        if identity:
            if not (50708 in metadata and (50781 in metadata or 50827 in metadata)):
                raise ValueError("DNG camera or original identity missing")
            payload.update(repr(sorted(metadata.items())).encode())
            return payload.hexdigest()
        return raw


