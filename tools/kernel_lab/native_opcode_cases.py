"""Validate opcode witnesses and time trusted, reduced standard-library workloads."""
import argparse
import dis
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import CodeType

LAB = Path(__file__).resolve().parent
# Real code objects containing the opcode. One workload may need multiple
# opcodes. Keep all its witnesses, time the workload only once.
CASES = {
    "build_set": ("traceback.py", "StackSummary.format_frame_summary", ["BUILD_SET"]),
    "set_add": ("idlelib/multicall.py", "expand_substates", ["SET_ADD"]),
    "set_update": ("_pyio.py", "<module>", ["SET_UPDATE"]),
    "dict_merge": ("functools.py", "_lru_cache_wrapper.<locals>.wrapper", ["DICT_MERGE"]),
    "dict_update": ("logging/__init__.py", "LoggerAdapter.process", ["DICT_UPDATE"]),
    "unpack_ex": ("email/utils.py", "parsedate_to_datetime", ["UNPACK_EX"]),
    "get_len": ("_pyrepl/utils.py", "is_soft_keyword_used", ["GET_LEN", "MATCH_SEQUENCE"]),
    "delete_subscr": ("argparse.py", "ArgumentParser._match_arguments_partial", ["DELETE_SUBSCR"]),
    "call_function_ex": ("functools.py", "_lru_cache_wrapper.<locals>.wrapper", ["CALL_FUNCTION_EX"]),
    "module_names": ("json/encoder.py", "<module>", ["LOAD_NAME", "STORE_NAME", "DELETE_NAME"]),
    "private_globals": ("tkinter/__init__.py", "NoDefaultRoot", ["STORE_GLOBAL", "DELETE_GLOBAL"]),
    "delete_fast": ("concurrent/futures/_base.py", "_yield_finished_futures", ["DELETE_FAST"]),
    "store_deref": ("statistics.py", "_ss", ["STORE_DEREF"]),
    "delete_deref": ("asyncio/staggered.py", "staggered_race", ["DELETE_DEREF"]),
    "class_scope": ("ctypes/__init__.py",
                    "CFUNCTYPE.<locals>.CFunctionType", ["LOAD_LOCALS", "LOAD_FROM_DICT_OR_DEREF"]),
    "annotation_scope": ("_colorize.py", "Theme.__annotate__", ["LOAD_FROM_DICT_OR_GLOBALS"]),
    "setup_annotations": ("_pyrepl/utils.py", "ColorSpan", ["SETUP_ANNOTATIONS"]),
    "load_build_class": ("ctypes/__init__.py", "CFUNCTYPE", ["LOAD_BUILD_CLASS"]),
    "load_super_attr": ("email/header.py", "_Accumulator.part_count", ["LOAD_SUPER_ATTR"]),
    "load_special": ("ensurepip/__init__.py", "_get_pip_version", ["LOAD_SPECIAL"]),
    "delete_attr": ("optparse.py", "OptionContainer.destroy", ["DELETE_ATTR"]),
    "exception_group": ("test/test_except_star.py",
                        "TestExceptStarSplitSemantics.test_nested_in_loop", ["CHECK_EG_MATCH", "CALL_INTRINSIC_2"]),
    "mapping_get": ("_collections_abc.py", "Mapping.get", ["CHECK_EXC_MATCH", "POP_EXCEPT", "PUSH_EXC_INFO"]),
    "raise_varargs": ("_collections_abc.py", "Mapping.__getitem__", ["RAISE_VARARGS"]),
    "reraise": ("fileinput.py", "FileInput.close", ["RERAISE"]),
    "with_except_start": ("contextlib.py", "ContextDecorator.__call__.<locals>.inner", ["WITH_EXCEPT_START"]),
    "cleanup_throw": ("test/test_yield_from.py",
                      "TestPEP380Operation.test_delegation_of_close_to_non_generator.<locals>.g", ["CLEANUP_THROW"]),
    "delegate": ("xml/etree/ElementPath.py",
                 "prepare_self.<locals>.select", ["GET_YIELD_FROM_ITER", "SEND", "END_SEND"]),
    "async_for": ("test/test_asyncgen.py",
                  "to_list.<locals>.iterate", ["GET_AITER", "GET_ANEXT", "END_ASYNC_FOR"]),
    "await_value": ("asyncio/runners.py", "Runner.run.<locals>._wrap_awaitable", ["GET_AWAITABLE"]),
    "match_class": ("pdb.py", "_PdbClient._ensure_valid_message", ["MATCH_CLASS"]),
    "match_keys": ("pdb.py", "_PdbClient._ensure_valid_message", ["MATCH_KEYS", "MATCH_MAPPING"]),
    "positive": ("numbers.py", "Real.real", ["CALL_INTRINSIC_1"]),
    "import_name": ("turtle.py", "<module>", ["IMPORT_NAME"]),
    "import_from": ("random.py", "<module>", ["IMPORT_FROM"]),
    "template": ("string/templatelib.py", "<module>", ["BUILD_INTERPOLATION", "BUILD_TEMPLATE"]),
    "invert": ("multiprocessing/heap.py", "Heap._roundup", ["UNARY_INVERT"]),
}


def bodies(code):
    yield code
    for item in code.co_consts:
        if isinstance(item, CodeType):
            yield from bodies(item)


def witnesses(lib, filename, function, ops):
    # Never import or execute files from the supplied reference tree.
    data = (lib / filename).read_bytes()
    lines = {op: set() for op in ops}
    for code in bodies(compile(data, filename, "exec")):
        if code.co_qualname == function:
            for inst in dis.get_instructions(code):
                if inst.opname in lines:
                    # Synthetic cleanup instructions may lack source positions.
                    lines[inst.opname].add(inst.positions.lineno or code.co_firstlineno)
    if not all(lines.values()):
        raise ValueError(f"Missing opcode in {filename} {function}: {lines}")
    return dict(file=filename, function=function, sha256=sha256(data).hexdigest(),
                lines={op: sorted(found) for op, found in lines.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lib", type=Path, default=Path(sys.base_prefix) / "Lib")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--steady", type=int, default=3)
    parser.add_argument("--case", dest="cases", choices=CASES, action="append")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 14) or min(args.rounds, args.steady) < 1:
        parser.error("use stock CPython 3.14 and positive rounds and steady counts")
    sys.path[:0] = [str(LAB), str(LAB.parents[1] / "src")]
    from native_coverage_loop import measure, summarize
    from semantic_routes import options
    builds = {}
    for side, folder in (("before", args.baseline), ("after", args.candidate)):
        exe, = (folder.resolve(strict=True) / "final").glob("*/recompyler.exe")
        builds[side] = exe
    if builds["before"] == builds["after"]:
        parser.error("choose distinct releases")
    rows = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for case in args.cases or CASES:
            file, function, ops = CASES[case]
            source = witnesses(args.lib, file, function, ops)
            script = root / (case + ".py")
            script.write_bytes((LAB / "opcode_examples" / script.name).read_bytes())
            sites = root / "sites.json"
            env = options(root / "stock")
            stock = subprocess.run([sys.executable, "-I", "-B", script], capture_output=True,
                                   timeout=60, env=env, check=True)
            probe = subprocess.run([sys.executable, "-I", "-B", LAB / "native_opcode_panel.py",
                                    "--profile", script, sites], capture_output=True, env=env,
                                   timeout=60, check=True)
            executed, _ = json.loads(sites.read_bytes())
            if not stock.stdout or stock.stderr or probe.stderr or probe.stdout != stock.stdout:
                raise ValueError(f"Unstable output for {case}")
            if any(not any(op in counts for counts in executed.values()) for op in ops):
                raise ValueError(f"Missing executed opcode for {case} {ops}")
            result = rows[case] = dict(before=[], after=[], reference=source, executed=executed,
                                       source_sha256=sha256(script.read_bytes()).hexdigest(),
                                       stdout_sha256=sha256(stock.stdout).hexdigest())
            for trial in range(args.rounds):
                for side in (reversed(builds) if trial % 2 else builds):
                    with TemporaryDirectory(dir=root) as scratch:
                        result[side].append(measure(builds[side], script, stock.stdout,
                                                    options(Path(scratch)), args.steady))
            summary = summarize(rows)
            print(case, result["after_resident"], *(round(result[f"{s}_{p}_ms"], 3)
                  for p in ("cold", "warm") for s in builds), flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(dict(rows=rows, summary=summary, settings=vars(args),
                                           builds=builds, python=sys.version), indent=2, default=str))
    return int(bool(summary["remaining"] or summary["lost"]))


if __name__ == "__main__":
    raise SystemExit(main())
