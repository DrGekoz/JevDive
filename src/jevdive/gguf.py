"""GGUF files, read far enough to say whether a model file is complete.

A model downloads over HTTP and resumes with a Range request, so a file on disk can be
a stub, a half-written part, or an HTML error page someone renamed. llama-server only
says "failed to load model" for all three, minutes after the load started and with
nothing useful on stderr (JevDive runs it with stderr on DEVNULL). This module reads
the GGUF header, its metadata and every tensor description - the small part of the
file - and adds up the tensor sizes it describes, which gives the exact number of
bytes the file must contain. A short file is reported before anything is launched.

Only the header region is read: tensors are described by offset and type, so the
weights themselves are never touched.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

GGUF_MAGIC = b"GGUF"
DEFAULT_ALIGNMENT = 32

# ggml_type -> (elements per block, bytes per block). The block formats are the
# quantised ones; 4 and 5 were removed from ggml and never appear in a file.
GGML_TYPES: dict[int, tuple[int, int]] = {
    0: (1, 4),  # F32
    1: (1, 2),  # F16
    2: (32, 18),  # Q4_0
    3: (32, 20),  # Q4_1
    6: (32, 22),  # Q5_0
    7: (32, 24),  # Q5_1
    8: (32, 34),  # Q8_0
    9: (32, 36),  # Q8_1
    10: (256, 84),  # Q2_K
    11: (256, 110),  # Q3_K
    12: (256, 144),  # Q4_K
    13: (256, 176),  # Q5_K
    14: (256, 210),  # Q6_K
    15: (256, 292),  # Q8_K
    16: (256, 66),  # IQ2_XXS
    17: (256, 74),  # IQ2_XS
    18: (256, 98),  # IQ3_XXS
    19: (256, 50),  # IQ1_S
    20: (32, 18),  # IQ4_NL
    21: (256, 110),  # IQ3_S
    22: (256, 82),  # IQ2_S
    23: (256, 136),  # IQ4_XS
    24: (1, 1),  # I8
    25: (1, 2),  # I16
    26: (1, 4),  # I32
    27: (1, 8),  # I64
    28: (1, 8),  # F64
    29: (256, 56),  # IQ1_M
    30: (1, 2),  # BF16
}

# metadata value type -> fixed byte width (0 means variable: string or array)
_SCALAR_WIDTHS = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


class GgufError(Exception):
    """The file is not a readable GGUF."""


_CACHE: dict[tuple[str, int, int], "GgufInfo"] = {}  # header verdicts, keyed by path, mtime and size


@dataclass
class GgufInfo:
    """What the header says the file is, and how long it must therefore be."""

    path: str
    bytes: int = 0
    version: int = 0
    tensor_count: int = 0
    kv_count: int = 0
    data_offset: int = 0
    required_bytes: int = 0
    checked: bool = True  # False when a tensor's type is unknown, so sizes were not summed
    problem: str = ""

    @property
    def ok(self) -> bool:
        return not self.problem

    def to_wire(self) -> dict:
        return {
            "path": self.path,
            "bytes": self.bytes,
            "version": self.version,
            "tensors": self.tensor_count,
            "required_bytes": self.required_bytes,
            "checked": self.checked,
            "ok": self.ok,
            "problem": self.problem,
        }


class _Reader:
    """Big-endian-free little-endian reads over an open file, bounded to the header."""

    def __init__(self, handle) -> None:
        self.handle = handle

    def exact(self, count: int) -> bytes:
        chunk = self.handle.read(count)
        if len(chunk) != count:
            raise GgufError(f"the header ends after {self.handle.tell()} bytes")
        return chunk

    def u32(self) -> int:
        return struct.unpack("<I", self.exact(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.exact(8))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.exact(4))[0]

    def text(self) -> str:
        length = self.u64()
        if length > 1 << 20:
            raise GgufError(f"a {length}-byte string is not a name")
        return self.exact(int(length)).decode("utf-8", "replace")

    def skip(self, count: int) -> None:
        if count < 0:
            raise GgufError("a negative field length")
        self.handle.seek(count, 1)


def _skip_value(reader: _Reader, type_id: int) -> int | None:
    """Skip one metadata value; return an alignment override when the key is general.alignment."""
    width = _SCALAR_WIDTHS.get(type_id)
    if width is not None:
        reader.skip(width)
        return None
    if type_id == 8:  # string
        length = reader.u64()
        if length > 1 << 26:
            raise GgufError(f"a {length}-byte metadata string")
        reader.skip(int(length))
        return None
    if type_id == 9:  # array
        item_type = reader.u32()
        count = reader.u64()
        if count > 1 << 32:
            raise GgufError(f"an array of {count} items")
        item_width = _SCALAR_WIDTHS.get(item_type)
        if item_width is not None:
            reader.skip(int(count) * item_width)
            return None
        if item_type == 8:
            for _ in range(int(count)):
                length = reader.u64()
                reader.skip(int(length))
            return None
        raise GgufError(f"an array of unsupported type {item_type}")
    raise GgufError(f"metadata type {type_id} is not one GGUF defines")


def inspect(path: str | Path) -> GgufInfo:
    """Read a GGUF's header and say whether the file holds everything it describes."""
    p = Path(path)
    info = GgufInfo(path=str(p))
    try:
        stat = p.stat()
        info.bytes = stat.st_size
    except OSError as error:
        info.problem = f"cannot be read: {error}"
        return info
    key = (str(p), stat.st_mtime_ns, stat.st_size)
    cached = _CACHE.get(key)
    if cached is not None:
        return _copy(cached)
    result = _read(p, info)
    _CACHE[key] = result
    for stale in [k for k in _CACHE if k[0] == key[0] and k != key]:
        del _CACHE[stale]  # one entry per file: a redownload or a delete replaces the old verdict
    return _copy(result)


def _copy(info: GgufInfo) -> GgufInfo:
    return GgufInfo(**vars(info))


def _read(p: Path, info: GgufInfo) -> GgufInfo:
    try:
        with p.open("rb") as handle:
            reader = _Reader(handle)
            magic = reader.exact(4)
            if magic != GGUF_MAGIC:
                shown = magic.decode("latin-1", "replace")
                info.problem = f"is not a GGUF file (it starts with {shown!r})"
                return info
            info.version = reader.u32()
            if info.version < 2:
                info.problem = f"is GGUF version {info.version}, which llama.cpp cannot load"
                return info
            info.tensor_count = int(reader.u64())
            info.kv_count = int(reader.u64())
            alignment = DEFAULT_ALIGNMENT
            for _ in range(info.kv_count):
                key = reader.text()
                type_id = reader.u32()
                if key == "general.alignment":
                    if type_id != 4:
                        raise GgufError("general.alignment is not a uint32")
                    alignment = reader.u32() or DEFAULT_ALIGNMENT
                else:
                    _skip_value(reader, type_id)
            end_of_tensors = 0
            for _ in range(info.tensor_count):
                reader.text()  # tensor name
                dims = reader.u32()
                count = 1
                for _ in range(int(dims)):
                    count *= int(reader.u64())
                type_id = reader.u32()
                offset = int(reader.u64())
                block = GGML_TYPES.get(type_id)
                if block is None:
                    info.checked = False  # a type this module does not know: sizes stay unverified
                    end_of_tensors = max(end_of_tensors, offset)
                    continue
                per_block, bytes_per_block = block
                if count % per_block:
                    info.problem = f"tensor {offset} has {count} elements, not a multiple of its block of {per_block}"
                    return info
                end_of_tensors = max(end_of_tensors, offset + (count // per_block) * bytes_per_block)
            position = handle.tell()
        info.data_offset = -(-position // alignment) * alignment
        info.required_bytes = info.data_offset + end_of_tensors
    except GgufError as error:
        info.problem = str(error)
        return info
    except OSError as error:
        info.problem = f"cannot be read: {error}"
        return info
    if info.checked and info.bytes < info.required_bytes:
        missing = info.required_bytes - info.bytes
        info.problem = (
            f"is cut short: {info.bytes:,} of {info.required_bytes:,} bytes "
            f"({missing // (1 << 20)} MB missing)"
        )
    return info


def check_file(path: str | Path) -> GgufInfo:
    """Same as inspect(), phrased for a start attempt."""
    return inspect(path)


def describe(info: GgufInfo) -> str:
    """One line for the doctor and the status row."""
    if info.problem:
        return f"{Path(info.path).name}: {info.problem}"
    size = f"{info.bytes / 1e9:.2f} GB"
    note = "" if info.checked else " (tensor types not all known: length not verified)"
    return f"{Path(info.path).name}: GGUF v{info.version}, {info.tensor_count} tensors, {size}{note}"
