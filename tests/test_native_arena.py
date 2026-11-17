"""Native arena memoryviews own zeroed storage and use the existing buffer ABI."""

import gc
import os
from pathlib import Path
import struct
import subprocess
import sys
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_native_heap_buffers_is_available():
    from recompyler import _rploader
    assert callable(getattr(_rploader, "heap_buffers", None)), "native heap_buffers is missing"


@pytest.fixture
def heap_buffers():
    from recompyler import _rploader
    return _rploader.heap_buffers


@pytest.mark.parametrize("slots", [1, 8, 1000])
def test_heap_buffers_have_writable_contiguous_formats_and_zero_initialization(heap_buffers, slots):
    found = heap_buffers(slots)
    assert type(found) is tuple
    assert len(found) == 4
    for view, format, itemsize, count in zip(found, ("d", "q", "q", "B"),
                                            (8, 8, 8, 1), (slots, slots, 4, 1)):
        assert type(view) is memoryview
        assert view.format == format
        assert view.itemsize == itemsize
        assert view.shape == (count,)
        assert view.strides == (itemsize,)
        assert view.ndim == 1
        assert view.nbytes == count * itemsize
        assert view.c_contiguous and view.contiguous
        assert not view.readonly
        assert view.tobytes() == bytes(count * itemsize)


def test_float_and_int_views_alias_exact_signed_zero_and_nan_payload_bits(heap_buffers):
    floats, ints, top, status = heap_buffers(5)
    bit_patterns = (0x0000000000000000, 0x8000000000000000, 0x7ff8000000000042,
                    0x3ff0000000000000, 0xfff0000000000000)
    for index, bits in enumerate(bit_patterns):
        ints[index] = bits if bits < 1 << 63 else bits - (1 << 64)
        assert struct.pack("=d", floats[index]) == struct.pack("=Q", bits)
    floats[0] = -0.0
    assert ints[0] == -(1 << 63)
    floats[1] = struct.unpack("=d", struct.pack("=Q", 0x7ff8000000000084))[0]
    assert ints[1] == 0x7ff8000000000084
    assert top.tolist() == [0, 0, 0, 0]
    assert status.tolist() == [0]
    top[0], top[3], status[0] = 17, -7, 255
    assert top.tolist() == [17, 0, 0, -7]
    assert status.tolist() == [255]
    assert ints[0] == -(1 << 63)


def test_int_view_retains_allocation_after_tuple_and_float_view_die(heap_buffers):
    bundle = heap_buffers(16)
    floats, ints = bundle[:2]
    floats[0] = 6.25
    floats.release()
    del bundle, floats
    gc.collect()
    for value in range(128):
        replacement = heap_buffers(16)
        replacement[1][0] = value
    assert ints[0] == 0x4019000000000000
    ints[1] = 0x3ff0000000000000
    assert ints.cast("B").cast("d")[1] == 1.0
    tail = ints[1:]
    ints.release()
    del ints
    gc.collect()
    assert tail[0] == 0x3ff0000000000000
    tail[1] = -17
    assert tail[1] == -17


class IntSubclass(int):
    pass


@pytest.mark.parametrize("slots", [None, True, False, 1.0, "4", b"4", IntSubclass(4)])
def test_heap_buffers_refuse_nonexact_integer_sizes(heap_buffers, slots):
    with pytest.raises(TypeError):
        heap_buffers(slots)


@pytest.mark.parametrize("slots", [0, -1, -100])
def test_heap_buffers_refuse_nonpositive_sizes(heap_buffers, slots):
    with pytest.raises(ValueError):
        heap_buffers(slots)


@pytest.mark.parametrize("slots", [sys.maxsize // 8 + 1, sys.maxsize, 1 << 200])
def test_heap_buffers_reject_byte_size_overflow_before_allocation(heap_buffers, slots):
    with pytest.raises(OverflowError):
        heap_buffers(slots)


def arena_kernel(floats, ints, top, status):
    floats[0] = -0.0
    floats[1] = 3.25
    ints[2] = 4607182418800017408
    top[0] = len(floats)
    top[1] = ints[0]
    top[2] = ints[1]
    top[3] = -7
    status[0] = 9
    return floats[2], ints[1], top[0], status[0]


def test_real_offline_memoryview_kernel_uses_native_arena_without_compiler_imports(tmp_path):
    from numba import types
    from recompyler._pycc import CC

    cc = CC("rc_native_arena_probe")
    cc.output_dir = str(tmp_path)
    cc.use_numpy = False
    signature = types.Tuple((types.float64, types.int64, types.int64, types.uint8))(
        types.MemoryView(types.float64, 1, "C"), types.MemoryView(types.int64, 1, "C"),
        types.MemoryView(types.int64, 1, "C"), types.MemoryView(types.uint8, 1, "C"))
    cc.export("update", signature)(arena_kernel)
    cc.compile()
    source = textwrap.dedent("""
        import sys
        sys.path[:0] = sys.argv[1:]
        forbidden = {"numpy", "numba", "llvmlite"}
        class BlockCompiler:
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in forbidden:
                    raise AssertionError("forbidden native arena import: " + name)
        sys.meta_path.insert(0, BlockCompiler())
        compiles = []
        def audit(event, args):
            if event == "compile":
                compiles.append(args[1])
                raise AssertionError("cached arena source compilation: " + str(args[1]))
        sys.addaudithook(audit)
        from recompyler import _rploader
        import rc_native_arena_probe as artifact
        floats, ints, top, status = _rploader.heap_buffers(8)
        assert artifact.update(floats, ints, top, status) == (1.0, 4614500768194494464, 8, 9)
        assert floats[1:3].tolist() == [3.25, 1.0]
        assert ints[0] == -9223372036854775808
        assert top.tolist() == [8, -9223372036854775808, 4614500768194494464, -7]
        assert status.tolist() == [9]
        assert not compiles
        assert not forbidden.intersection(sys.modules)
        print("native-arena-buffer-abi-exact")
    """)
    options = {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name == "nt" else {}
    child = subprocess.run([sys.executable, "-B", "-I", "-S", "-c", source,
                            str(ROOT / "src"), str(tmp_path)], capture_output=True,
                           text=True, timeout=30, **options)
    assert child.returncode == 0, child.stdout + child.stderr
    assert child.stdout.strip() == "native-arena-buffer-abi-exact"
