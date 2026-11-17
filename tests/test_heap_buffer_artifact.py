"""The interim heap artifact can load without NumPy or the Python heap runtime."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import textwrap

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("value", [None, 0, 1, "memoryview"])
def test_buffer_abi_requires_literal_bool(tmp_path, value):
    from recompyler import heap
    with pytest.raises(TypeError, match="buffer_abi must be a bool"):
        heap.build_regions([], tmp_path, buffer_abi=value)


@pytest.fixture(scope="module")
def artifact(tmp_path_factory):
    from bench.libs.programs import manifest
    from recompyler import heap

    folder = tmp_path_factory.mktemp("heap-buffer-artifact")
    function = manifest("train")["nbody"].prepare()
    expected = function()
    region = heap.lift_region(function)
    assert region() == expected
    assert region.compiled_calls == 1, region.problem
    section = heap.build_regions(
        [(("run", function.__code__.co_firstlineno), function, region)],
        folder, buffer_abi=True)
    assert section["buffer_abi"] == "memoryview-v1"
    assert section["prepared"]["manifest"]["buffer_abi"] == "memoryview-v1"
    export = sorted(set(section["functions"][0]["exports"].values()))
    bits = [[struct.pack("=d", value).hex() for value in row] for row in expected]
    return folder, section, export, bits, function


def test_canonical_nbody_buffer_artifact_runs_without_numpy_or_heap(artifact):
    folder, section, export, bits, _ = artifact
    script = textwrap.dedent("""
        import importlib, json, struct, sys
        sys.path[:0] = sys.argv[1:3]
        name, export, expected = sys.argv[3], sys.argv[4], json.loads(sys.argv[5])
        forbidden = {'numpy', 'numba', 'llvmlite', 'recompyler.heap',
                     'recompyler.lift', 'recompyler._pycc'}
        class Forbidden:
            def find_spec(self, name, path=None, target=None):
                if name in forbidden or name.split('.')[0] in forbidden:
                    raise AssertionError('forbidden heap artifact import: ' + name)
        sys.meta_path.insert(0, Forbidden())
        compiles = []
        def audit(event, args):
            if event == 'compile':
                compiles.append(args[1])
                raise AssertionError('runtime source compilation: ' + str(args[1]))
        sys.addaudithook(audit)
        from recompyler import _rploader
        native = importlib.import_module(name)
        runs = [getattr(native, symbol) for symbol in json.loads(export)]
        completed = 0
        for run in runs:
            F, I, top, status = _rploader.heap_buffers(8)
            run(F, I, top, status)
            assert status[0] == 2, (status.tolist(), top.tolist())
            for _ in range(3):
                F, I, top, status = _rploader.heap_buffers(1 << 18)
                handle = run(F, I, top, status)
                assert status[0] == 0, (status.tolist(), top.tolist())
                # The test decodes nbody's existing nested-list arena layout.
                rows = []
                for index in range(I[handle]):
                    child = I[I[handle + 2] + index]
                    start, count = I[child + 2], I[child]
                    rows.append([struct.pack('=d', value).hex()
                                 for value in F[start:start + count]])
                assert rows == expected, (rows, expected)
                completed += 1
        assert not compiles
        assert not forbidden.intersection(sys.modules)
        print(json.dumps({'completed': completed, 'variants': len(runs),
                          'compile_calls': len(compiles),
                          'forbidden_imports': [], 'exact_bits': True}))
    """)
    options = {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name == "nt" else {}
    child = subprocess.run(
        [sys.executable, "-I", "-S", "-c", script, str(ROOT / "src"), str(folder),
         section["module"], json.dumps(export), json.dumps(bits)],
        capture_output=True, text=True, timeout=45, **options)
    assert child.returncode == 0, child.stdout + child.stderr
    assert json.loads(child.stdout) == dict(completed=3 * len(export), variants=len(export), compile_calls=0,
                                          forbidden_imports=[], exact_bits=True)


@pytest.mark.parametrize("marker", [None, "array", "memoryview-v2"])
def test_prepared_index_authenticates_buffer_abi_marker(artifact, marker):
    from copy import deepcopy
    from recompyler import _prepared as pc

    _, section, _, _, _ = artifact
    def opened(candidate):
        snapshot = dict(mode="standalone", functions=[], plan=dict(aot_regions=candidate))
        return pc.open_index(candidate, candidate["functions"][0], plan_snapshot=snapshot)
    assert opened(section) is not None, pc.last_miss()
    changed = deepcopy(section)
    if marker is None:
        changed.pop("buffer_abi")
    else:
        changed["buffer_abi"] = marker
    assert opened(changed) is None
    assert pc.last_miss()["reason"] == "artifact"


@pytest.mark.parametrize("fault", ["short", "dtype", "readonly", "strided", "dimensions"])
def test_buffer_signature_declines_other_array_layouts(fault):
    from numba import types
    from recompyler import heap
    arrays = [types.float64[::1], types.int64[::1], types.int64[::1], types.uint8[::1]]
    if fault == "short": arrays.pop()
    elif fault == "dtype": arrays[0] = types.int64[::1]
    elif fault == "readonly": arrays[0] = types.Array(types.float64, 1, "C", readonly=True)
    elif fault == "strided": arrays[0] = types.float64[:]
    else: arrays[0] = types.float64[:, ::1]
    with pytest.raises(heap.Unsupported, match="four writable contiguous heap arrays"):
        heap._buffer_signature(types.int64(*arrays))


def test_buffer_signature_preserves_scalar_arguments_and_result():
    from numba import types
    from recompyler import heap
    result = types.Tuple((types.int64, types.float64))
    signature = result(types.float64[::1], types.int64[::1], types.int64[::1],
                       types.uint8[::1], types.int64, types.float64)
    converted = heap._buffer_signature(signature)
    assert converted.return_type == result
    assert converted.args[4:] == signature.args[4:]
    assert all(type(kind) is types.MemoryView for kind in converted.args[:4])


def test_buffer_artifact_remains_usable_by_existing_prepared_runtime(artifact):
    from recompyler import heap, _prepared as pc
    _, section, _, bits, function = artifact
    snapshot = dict(mode="standalone", functions=[], plan=dict(aot_regions=section))
    index = pc.open_index(section, section["functions"][0], plan_snapshot=snapshot)
    assert index is not None, pc.last_miss()
    region = heap.lift_region(function, index.exports, prepared=index, prepared_only=True)
    result = region()
    assert [[struct.pack("=d", value).hex() for value in row] for row in result] == bits
    assert region.aot_calls == region.compiled_calls == region.prepared_hits == 1, region.problem
    assert region.fallback_calls == 0


def test_region_selects_native_buffers_for_buffer_program():
    from types import SimpleNamespace
    from recompyler import heap

    def original():
        return 1
    region = heap.lift_region(original)
    program = SimpleNamespace(buffer_abi="memoryview-v1")
    buffers = region.arrays(program)
    assert all(type(value) is memoryview for value in buffers)
    assert region.arrays(program) is buffers
    buffers[0][3] = -0.0
    assert buffers[1][3] == -(1 << 63)
    region.slots *= 2
    grown = region.arrays(program)
    assert len(grown[0]) == region.slots
    assert grown is not buffers
    # Legacy/JIT bodies still require actual NumPy arrays, including after a
    # buffer artifact was the latest successful specialization.
    legacy = region.arrays(SimpleNamespace())
    assert type(legacy[0]).__module__ == "numpy"
    assert all(type(value) is memoryview for value in region.arrays(program))


def test_prepared_buffer_index_and_region_use_no_numpy(artifact, monkeypatch):
    import builtins
    from recompyler import heap, _prepared as pc

    _, section, _, bits, function = artifact
    snapshot = dict(mode="standalone", functions=[], plan=dict(aot_regions=section))
    old_import = builtins.__import__
    def guarded_import(name, *args, **kwargs):
        assert name.split(".")[0] not in {"numpy", "numba", "llvmlite"}, name
        return old_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded_import)
    index = pc.open_index(section, section["functions"][0], plan_snapshot=snapshot)
    assert index is not None, pc.last_miss()
    programs = index.bind(function)
    assert programs and all(p.buffer_abi == "memoryview-v1" for p in programs)
    region = heap.lift_region(function, index.exports, prepared=index, prepared_only=True)
    region.slots = 8  # Exercise normal exhaustion/growth and retry too.
    for _ in range(3):
        result = region()
        assert [[struct.pack("=d", value).hex() for value in row] for row in result] == bits
        assert all(type(v) is float for row in result for v in row)
    assert all(type(value) is memoryview for value in region._arrays)
    assert region.aot_calls == region.compiled_calls == 3, region.problem
    assert region.fallback_calls == 0


def _buffer_mutate(left, right, count):
    for _ in range(count):
        left.append(right[0] + 0.25)
    right[0] += 0.5
    return left


@pytest.fixture(scope="module")
def mutable_artifact(tmp_path_factory):
    from recompyler import heap
    folder = tmp_path_factory.mktemp("heap-buffer-mutable")
    region = heap.lift_region(_buffer_mutate)
    values = [1.0]
    assert region(values, values, 2) is values
    assert region.compiled_calls == 1, region.problem
    section = heap.build_regions(
        [(("_buffer_mutate", _buffer_mutate.__code__.co_firstlineno), _buffer_mutate, region)],
        folder, buffer_abi=True)
    return section


@pytest.mark.parametrize("native", [False, True])
def test_buffer_region_preserves_aliases_growth_and_failure(mutable_artifact, monkeypatch, native):
    import builtins
    from recompyler import heap, _prepared as pc
    section = mutable_artifact
    snapshot = dict(mode="standalone", functions=[], plan=dict(aot_regions=section))
    index = pc.open_index(section, section["functions"][0], plan_snapshot=snapshot)
    assert index is not None, pc.last_miss()
    old_import = builtins.__import__
    def guarded_import(name, *args, **kwargs):
        assert name.split(".")[0] not in {"numpy", "numba", "llvmlite"}, name
        return old_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr(heap, "NATIVE", native)
    region = heap.lift_region(_buffer_mutate, index.exports, prepared=index, prepared_only=True)
    region.slots = 8
    for count in (1, 1000, 0):
        expected, actual = [1.0], [1.0]
        _buffer_mutate(expected, expected, count)
        assert region(actual, actual, count) is actual
        assert actual == expected
        assert all(type(item) is float for item in actual)
    assert region.compiled_calls == region.aot_calls == 3, region.problem
    # A declined source operation must leave the original inputs unchanged,
    # then raise the original exception through the normal fallback.
    left, right = [1.0], []
    with pytest.raises(IndexError):
        region(left, right, 1)
    assert left == [1.0] and right == []
    assert region.fallback_calls == 1


def test_python_buffer_index_uses_stamp_without_legacy_key_rebuild(artifact, monkeypatch):
    from recompyler import _prepared as pc, _rploader
    _, section, _, _, function = artifact
    assert section["prepared"]["build_key"] == {"native_buffer_stamp": _rploader.build_stamp()}
    def forbidden():
        raise AssertionError("legacy compatibility key rebuilt on buffer path")
    monkeypatch.setattr(pc, "compiler_key", forbidden)
    monkeypatch.setattr(pc, "runtime_key", forbidden)
    snapshot = dict(mode="standalone", functions=[], plan=dict(aot_regions=section))
    index = pc.open_index(section, section["functions"][0], plan_snapshot=snapshot)
    assert index is not None and index.bind(function), pc.last_miss()


def test_buffer_index_stamp_mismatch_installs_nothing(artifact, monkeypatch):
    from recompyler import _prepared as pc
    _, section, _, _, _ = artifact
    monkeypatch.setattr(pc, "native_buffer_key", lambda: {"native_buffer_stamp": "0" * 64})
    snapshot = dict(mode="standalone", functions=[], plan=dict(aot_regions=section))
    assert pc.open_index(section, section["functions"][0], plan_snapshot=snapshot) is None
    assert pc.last_miss()["reason"] == "runtime"


def _numpy_discard(value):
    _buffer_np.sqrt(value)
    return value


def test_discarded_numpy_operation_retains_numpy_abi_key(monkeypatch, tmp_path):
    import numpy as np
    from recompyler import heap
    monkeypatch.setitem(globals(), "_buffer_np", np)
    region = heap.lift_region(_numpy_discard)
    assert region(4.0) == 4.0 and region.compiled_calls == 1, region.problem
    assert region.latest.numpy_used is True
    assert not heap._buffer_stamp_compatible(region.latest)



def test_fresh_buffer_prepared_runtime_needs_no_numpy_compiler_or_metadata(artifact):
    folder, section, _, bits, _ = artifact
    section_file = folder / "region-section.json"
    section_file.write_text(json.dumps(section))
    script = textwrap.dedent("""
        import json, pathlib, struct, sys
        sys.path[:0] = sys.argv[1:3]
        from bench.libs.programs import manifest
        function = manifest('train')['nbody'].prepare()
        section = json.loads(pathlib.Path(sys.argv[3]).read_text())
        expected = json.loads(sys.argv[4])
        forbidden = {'numpy', 'numba', 'llvmlite', 'importlib.metadata',
                     'recompyler.facts', 'recompyler.escape', 'recompyler.scalar',
                     'recompyler.numeric_versions', 'recompyler.provenance', 'recompyler._text_owners'}
        class Forbidden:
            def find_spec(self, name, path=None, target=None):
                if name in forbidden or name.split('.')[0] in forbidden:
                    raise AssertionError('forbidden prepared runtime import: ' + name)
        sys.meta_path.insert(0, Forbidden())
        startup_compiles, compiles = [], []
        runtime_ready = False
        def audit(event, args):
            if event == 'compile':
                if not runtime_ready:
                    startup_compiles.append((str(args[1]), sys._getframe(1).f_code.co_filename))
                else:
                    compiles.append(str(args[1]))
                    raise AssertionError('index/load/work compilation: ' + str(args[1]))
        sys.addaudithook(audit)
        from recompyler import heap, _prepared as pc
        runtime_ready = True
        # Interim limitation, not S106a acceptance: heap's analysis imports
        # generate stdlib dataclass/namedtuple methods despite prebuilt bytecode.
        generators = {sys.modules['dataclasses'].__file__, sys.modules['collections'].__file__}
        assert all(name == '<string>' and caller in generators
                   for name, caller in startup_compiles), startup_compiles
        snapshot = dict(mode='standalone', functions=[], plan=dict(aot_regions=section))
        index = pc.open_index(section, section['functions'][0], plan_snapshot=snapshot)
        assert index is not None, pc.last_miss()
        region = heap.lift_region(function, index.exports, prepared=index, prepared_only=True)
        for _ in range(3):
            rows = region()
            assert [[struct.pack('=d', v).hex() for v in row] for row in rows] == expected
        assert region.aot_calls == region.compiled_calls == 3 and region.fallback_calls == 0, (
            region.aot_calls, region.compiled_calls, region.fallback_calls, region.problem, index.reasons)
        assert not forbidden.intersection(sys.modules)
        assert not compiles
        print(json.dumps(dict(native_completions=region.aot_calls,
                              compile_calls=len(compiles), startup_compile_calls=len(startup_compiles),
                              forbidden_imports=[])))
    """)
    options = {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name == "nt" else {}
    child = subprocess.run(
        [sys.executable, "-I", "-c", script, str(ROOT / "src"), str(ROOT),
         str(section_file), json.dumps(bits)], capture_output=True, text=True, timeout=45, **options)
    assert child.returncode == 0, child.stdout + child.stderr
    (folder / "fresh-runtime-counters.json").write_text(child.stdout)
    observed = json.loads(child.stdout)
    observed.pop("startup_compile_calls")  # Kept in child diagnostics; not hidden in load/work count.
    assert observed == dict(native_completions=3, compile_calls=0, forbidden_imports=[])


def _buffer_identity(value):
    return value


@pytest.mark.parametrize("kind", ["scalar", "ndarray", "tuple", "list", "array"])
def test_numpy_or_unclassified_boundary_kinds_keep_legacy_keys(kind):
    import array
    import numpy as np
    from recompyler import heap
    values = dict(scalar=np.float64(4.0), ndarray=np.array([4.0]),
                  tuple=(np.float64(4.0),), list=[np.float64(4.0)], array=array.array("d", [4.0]))
    value = values[kind]
    region = heap.lift_region(_buffer_identity)
    region(value)
    assert region.compiled_calls == 1, region.problem
    assert not heap._buffer_stamp_compatible(region.latest)


def test_prepared_runtime_import_defers_analysis_codegen():
    script = textwrap.dedent("""
        import sys
        sys.path.insert(0, sys.argv[1])
        forbidden = {'recompyler.facts', 'recompyler.escape', 'recompyler.scalar',
                     'recompyler.numeric_versions', 'recompyler.provenance',
                     'recompyler._text_owners', 'inspect', 'numpy', 'numba', 'llvmlite'}
        class Forbidden:
            def find_spec(self, name, path=None, target=None):
                if name in forbidden or name.split('.')[0] in forbidden:
                    raise AssertionError('unused analysis import: ' + name)
        sys.meta_path.insert(0, Forbidden())
        stdlib_compiles = []
        def audit(event, args):
            if event == 'compile':
                generator = sys._getframe(1).f_code
                owner = sys._getframe(2).f_globals.get('__name__')
                # Remaining stdlib import-time records are explicit. Package
                # source compilation and analysis class generation are forbidden.
                assert (args[1] == '<string>' and generator.co_name == 'namedtuple'
                        and owner in {'functools', 'platform'}), (args[1], generator.co_filename, owner)
                stdlib_compiles.append(owner)
        sys.addaudithook(audit)
        from recompyler import heap, _prepared
        assert heap.Region and _prepared.open_index
        assert not forbidden.intersection(sys.modules)
        print('prepared-import: no analysis; stdlib records=' + str(len(stdlib_compiles)))
    """)
    options = {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name == "nt" else {}
    child = subprocess.run([sys.executable, "-I", "-c", script, str(ROOT / "src")],
                           capture_output=True, text=True, timeout=30, **options)
    assert child.returncode == 0, child.stdout + child.stderr
    assert child.stdout.strip().startswith('prepared-import: no analysis; stdlib records=')
