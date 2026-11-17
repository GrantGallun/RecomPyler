"""Native code fingerprints describe execution while surviving checkout relocation."""

import importlib.util
import os
from pathlib import Path
import struct
import subprocess
import sys
import textwrap
import types

import pytest


ROOT = Path(__file__).resolve().parents[1]


def sample(a, /, b, *, c):
    local = 17
    try:
        return a + b + c + local
    except ZeroDivisionError:
        return -5


def test_native_code_digest_is_available():
    assert importlib.util.find_spec("recompyler._rploader") is not None, "native _rploader is missing"
    from recompyler import _rploader
    assert callable(getattr(_rploader, "code_digest", None)), "native code_digest is missing"
    assert len(_rploader.code_digest(sample.__code__)) == 32


@pytest.fixture
def digest():
    from recompyler import _rploader
    return _rploader.code_digest


def relocated(code):
    consts = tuple(relocated(value) if isinstance(value, types.CodeType) else value
                   for value in code.co_consts)
    return code.replace(co_filename="Z:/fresh-clone/elsewhere.py", co_firstlineno=9000,
                        co_linetable=b"", co_consts=consts)


def test_code_digest_ignores_source_locations_in_nested_codes(digest):
    def outer(value):
        def inner(extra):
            return value + extra + 7
        return inner
    original = outer.__code__
    assert digest(original) == digest(relocated(original))


@pytest.mark.parametrize("field", [
    "co_code", "co_consts", "co_names", "co_varnames", "co_freevars", "co_cellvars",
    "co_argcount", "co_posonlyargcount", "co_kwonlyargcount", "co_flags",
    "co_stacksize", "co_nlocals", "co_exceptiontable", "co_name", "co_qualname",
])
def test_code_digest_changes_when_executable_structure_changes(digest, field):
    code = sample.__code__
    changes = {
        "co_code": {"co_code": code.co_code + bytes((9, 0))},
        "co_consts": {"co_consts": code.co_consts + (23,)},
        "co_names": {"co_names": code.co_names + ("other_global",)},
        "co_varnames": {"co_varnames": code.co_varnames[:-1] + ("renamed_local",)},
        "co_freevars": {"co_freevars": code.co_freevars + ("captured",)},
        "co_cellvars": {"co_cellvars": code.co_cellvars + ("cell",)},
        "co_argcount": {"co_argcount": code.co_argcount + 1},
        "co_posonlyargcount": {"co_posonlyargcount": code.co_posonlyargcount + 1},
        "co_kwonlyargcount": {"co_kwonlyargcount": code.co_kwonlyargcount + 1},
        "co_flags": {"co_flags": code.co_flags ^ 1},
        "co_stacksize": {"co_stacksize": code.co_stacksize + 1},
        "co_nlocals": {"co_nlocals": code.co_nlocals + 1,
                       "co_varnames": code.co_varnames + ("extra_local",)},
        "co_exceptiontable": {"co_exceptiontable": code.co_exceptiontable + b"\x80\x01\x01\x00"},
        "co_name": {"co_name": code.co_name + "_changed"},
        "co_qualname": {"co_qualname": code.co_qualname + ".changed"},
    }
    assert digest(code) != digest(code.replace(**changes[field]))


def test_nested_code_constant_changes_parent_digest(digest):
    def outer():
        def inner():
            return 7
        return inner
    code = outer.__code__
    consts = tuple(value.replace(co_consts=(None, 8)) if isinstance(value, types.CodeType)
                   else value for value in code.co_consts)
    assert digest(code) != digest(code.replace(co_consts=consts))


def nan(bits):
    return struct.unpack("<d", struct.pack("<Q", bits))[0]


@pytest.mark.parametrize("left,right", [
    (None, Ellipsis), (True, 1), (False, 0), (1, 1.0), (0.0, -0.0),
    (nan(0x7ff8000000000001), nan(0x7ff8000000000002)),
    (complex(0.0, 0.0), complex(-0.0, 0.0)),
    (complex(0.0, 0.0), complex(0.0, -0.0)),
    ("é", "e\u0301"), ("a\ud800", "a\ud801"), (b"a", "a"),
    (("ab", "c"), ("a", "bc")), ((1, 2), (2, 1)),
    (1 << 10000, -(1 << 10000)), (127, 128), (255, 256), (-128, -129),
    (frozenset({"a", "b"}), frozenset({"a", "c"})),
])
def test_constants_preserve_type_bits_and_boundaries(digest, left, right):
    code = sample.__code__
    assert digest(code.replace(co_consts=(left,))) != digest(code.replace(co_consts=(right,)))


@pytest.mark.parametrize("constant", [None, Ellipsis, False, True, 0, -1, 1 << 10000,
                                        1.25, -0.0, complex(2.0, -0.0), "a\ud800", b"bytes",
                                        (), (1, "a", (False,)), frozenset({"a", 3})])
def test_supported_constants_are_repeatable(digest, constant):
    code = sample.__code__.replace(co_consts=(constant,))
    assert isinstance(digest(code), bytes)
    assert len(digest(code)) == 32
    assert digest(code) == digest(code.replace())


class IntSubclass(int):
    pass


class IndexTrap:
    def __index__(self):
        raise AssertionError("fingerprinting invoked user code")


@pytest.mark.parametrize("constant", [[], {}, set(), bytearray(b"a"), object(),
                                        IntSubclass(7), IndexTrap(), frozenset({IndexTrap()})])
def test_unsupported_constants_decline_without_running_user_code(digest, constant):
    with pytest.raises(ValueError):
        digest(sample.__code__.replace(co_consts=(constant,)))


def test_pathological_constants_decline_with_value_error(digest):
    deep = None
    for _ in range(256):
        deep = (deep,)
    for constant in (deep, b"x" * (16 * 1024 * 1024), (None,) * 100001):
        with pytest.raises(ValueError):
            digest(sample.__code__.replace(co_consts=(constant,)))


def test_digest_is_seed_independent_and_needs_no_imports_or_source_compile():
    source = textwrap.dedent("""
        import sys
        sys.path.insert(0, sys.argv[1])
        from recompyler import _rploader
        def sample():
            return None
        code = sample.__code__.replace(co_consts=(frozenset({"alpha", "beta", "gamma", "delta", (1, "tuple"), frozenset({"inner", "two"})}),))
        marker = hash("seed-marker")
        def audit(event, args):
            if event in {"compile", "import"}:
                raise AssertionError("native fingerprint performed " + event)
        sys.addaudithook(audit)
        print(marker, _rploader.code_digest(code).hex())
    """)
    results = []
    for seed in ("11", "97"):
        options = {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name == "nt" else {}
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONDONTWRITEBYTECODE="1")
        child = subprocess.run([sys.executable, "-B", "-S", "-c", source, str(ROOT / "src")],
                               env=env, capture_output=True, text=True, timeout=30, **options)
        assert child.returncode == 0, child.stdout + child.stderr
        results.append(child.stdout.split())
    assert results[0][0] != results[1][0]
    assert results[0][1] == results[1][1]


def test_code_replace_argument_metadata_rebuild_keeps_digest(digest):
    def factory(value, /, *args, flag=False, **kwargs):
        def inner(extra, /, *, other=0):
            return value + extra + other
        return inner
    originals = [factory.__code__]
    originals.extend(value for value in factory.__code__.co_consts
                     if isinstance(value, types.CodeType))
    for original in originals:
        assert digest(original) == digest(original.replace())
