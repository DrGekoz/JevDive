"""The GGUF header check: a file must hold everything its header describes."""

from __future__ import annotations

import struct

from conftest import build_gguf
from jevdive import gguf


def test_a_header_with_no_tensors_is_a_complete_file(tmp_path):
    path = tmp_path / "tiny.gguf"
    path.write_bytes(build_gguf())
    info = gguf.inspect(path)
    assert info.ok and info.version == 3 and info.tensor_count == 0
    assert info.required_bytes == 32 and info.bytes == 32


def test_a_file_cut_short_of_its_tensors_says_how_much_is_missing(tmp_path):
    path = tmp_path / "short.gguf"
    missing = 3584  # Q4_K: 32 blocks of 256 elements x 144 bytes = 4608 bytes of tensor data
    path.write_bytes(build_gguf(("token_embd.weight", (256, 32), 12), truncate=missing))
    info = gguf.inspect(path)
    assert not info.ok and "is cut short" in info.problem
    assert info.required_bytes - info.bytes == missing
    assert gguf.describe(info).endswith(info.problem)


def test_a_complete_file_with_tensors_is_accepted(tmp_path):
    path = tmp_path / "whole.gguf"
    path.write_bytes(build_gguf(("blk.0.attn_q.weight", (256, 32), 12)))
    info = gguf.inspect(path)
    assert info.ok and info.checked and info.tensor_count == 1
    assert info.bytes == info.required_bytes


def test_a_file_that_is_not_a_gguf_is_named_by_what_it_starts_with(tmp_path):
    path = tmp_path / "not.gguf"
    path.write_bytes(b"<!doctype html><html>rate limited</html>")
    info = gguf.inspect(path)
    assert not info.ok and "is not a GGUF file" in info.problem and "<!do" in info.problem


def test_a_version_llama_cpp_cannot_load_is_refused(tmp_path):
    path = tmp_path / "v1.gguf"
    path.write_bytes(build_gguf(version=1))
    info = gguf.inspect(path)
    assert not info.ok and "version 1" in info.problem


def test_an_unknown_tensor_type_leaves_the_length_unverified(tmp_path):
    head = bytearray(b"GGUF")
    head += struct.pack("<I", 3)
    head += struct.pack("<Q", 1) + struct.pack("<Q", 0)
    head += struct.pack("<Q", 5) + b"blk.0"
    head += struct.pack("<I", 1) + struct.pack("<Q", 256)
    head += struct.pack("<I", 40) + struct.pack("<Q", 0)  # a ggml type this module does not know
    path = tmp_path / "unknown.gguf"
    path.write_bytes(bytes(head).ljust(64, b"\0"))
    info = gguf.inspect(path)
    assert info.ok and info.checked is False
    assert "length not verified" in gguf.describe(info)


def test_a_header_that_stops_mid_tensor_list_is_refused(tmp_path):
    head = bytearray(b"GGUF")
    head += struct.pack("<I", 3)
    head += struct.pack("<Q", 4) + struct.pack("<Q", 0)  # claims four tensors, describes none
    path = tmp_path / "lying.gguf"
    path.write_bytes(bytes(head).ljust(64, b"\0"))
    info = gguf.inspect(path)
    assert not info.ok and "the header ends after" in info.problem


def test_a_missing_file_is_reported_not_raised(tmp_path):
    assert gguf.inspect(tmp_path / "gone.gguf").problem.startswith("cannot be read")


def test_the_verdict_is_cached_and_a_redownload_replaces_it(tmp_path):
    path = tmp_path / "redo.gguf"
    path.write_bytes(build_gguf(("blk.0", (256,), 14), truncate=128))
    first = gguf.inspect(path)
    assert not first.ok
    again = gguf.inspect(path)
    assert again.problem == first.problem and again is not first  # a copy, so callers cannot corrupt the cache
    path.write_bytes(build_gguf(("blk.0", (256,), 14)))  # the download finished
    third = gguf.inspect(path)
    assert third.ok and third.bytes == third.required_bytes


def test_describe_names_the_file_and_its_shape(tmp_path):
    path = tmp_path / "kev-4b.gguf"
    path.write_bytes(build_gguf(("blk.0", (256,), 14)))
    line = gguf.describe(gguf.inspect(path))
    assert line.startswith("kev-4b.gguf: GGUF v3, 1 tensors,")
