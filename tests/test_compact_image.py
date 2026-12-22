"""Compact cache images preserve virtual offsets, protection boundaries and fixups."""
import ctypes
import struct
import sys

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
    reason="requires the Windows fork adapter",
)


def test_split_storage_has_the_same_loaded_bytes_as_padded_images():
    from _recompyler_adapter import adapter

    text = b"header00" + struct.pack("<QQ", 4104, 5) + b"\0"
    data = struct.pack("<QQ", 9, 7)
    padded = text.ljust(4096, b"\0") + data
    local = struct.pack("<II", 8, 4096)
    extern = struct.pack("<IIII", 16, 0, 4104, 1)
    for image in (padded, (text, data)):
        entry, owner = adapter.map_cache_image(4096, 3, image, local, extern, (100,))
        base = entry - 3
        expected = bytearray(padded)
        struct.pack_into("<QQ", expected, 8, base + 4104, 105)
        struct.pack_into("<QQ", expected, 4096, base + 9, (107 - base) % (1 << 64))
        assert ctypes.string_at(base, len(expected)) == expected
        del owner


@pytest.mark.parametrize("extent,offset,image", [
    (4096, 0, (b"", b"")),
    (4096, 8, (bytes(8), b"x")),
    (4096, 0, (bytes(4097), b"")),
    (8192, 0, (bytes(4096), b"")),
    (4097, 0, (bytes(4096), b"")),
    (4096, 0, (b"x", None)),
    (4096, 0, (b"x",)),
    (4096, 0, b"x"),
    (4096, 0, (bytearray(8), b"")),
])
def test_invalid_segment_metadata_is_rejected(extent, offset, image):
    from _recompyler_adapter import adapter

    with pytest.raises(ValueError, match="layout"):
        adapter.map_cache_image(extent, offset, image, b"", b"", ())


@pytest.mark.parametrize("where", [9, 17, 4095, 4097, 2**32 - 1])
@pytest.mark.parametrize("external", [True, False])
def test_fixups_cannot_reach_padding_or_cross_a_boundary(where, external):
    from _recompyler_adapter import adapter

    image = (bytes(16), bytes(8))
    local = b"" if external else struct.pack("<I", where)
    symbolic = struct.pack("<II", where, 0) if external else b""
    with pytest.raises(ValueError, match="fixup"):
        adapter.map_cache_image(4096, 0, image, local, symbolic, (1,))


def test_unsealed_buffer_is_verified_before_reuse():
    from _sha2 import sha256
    from recompyler._stencil_cache import _verified_payload

    class Reader:
        def stencil_recipe(self, blob, key, writing):
            assert not writing
            return blob

    data = bytes(range(256)) * 257
    record = sha256(data).digest() + data
    reader = Reader()
    body = _verified_payload(reader, record, b"")
    assert body.readonly and body.obj is record and body == data
    for malformed in (None, b"", record[:32], record[:-1], record[:32] + data[::-1]):
        assert _verified_payload(reader, malformed, b"") is None
