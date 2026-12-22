"""Observe the installed CPython 3.14 standard library separately from timings.

Use stock CPython with its test package installed. The disposable child
uses -I -S -B -X frozen_modules=off.
No modules are loaded from the supplied benchmark reference tree.
"""
import sys


def exercise():
    # Select the standard library's pure Python fallback for lru_cache.
    import _functools
    del _functools._lru_cache_wrapper
    import functools
    functools.lru_cache(maxsize=0)(lambda **kwargs: kwargs)(a=1)

    import traceback
    summary = traceback.FrameSummary("sample.py", 1, "f", line="return a + b",
                                     colno=7, end_lineno=1, end_colno=12)
    traceback.StackSummary().format_frame_summary(summary)

    import idlelib.multicall
    import _pyio
    import logging
    logging.LoggerAdapter(None, {"id": 1}, merge_extra=True).process("test", {"extra": {"x": 2}})
    import email.utils
    email.utils.parsedate_to_datetime("Wed, 02 Oct 2002 08:00:00 EST")
    import _pyrepl.utils
    _pyrepl.utils.is_soft_keyword_used(None, None, None)

    import argparse
    parser = argparse.ArgumentParser()
    action = parser.add_argument("input", nargs="?")
    parser._match_arguments_partial([action], "O")
    import json.encoder
    import tkinter
    tkinter.NoDefaultRoot()
    from concurrent.futures import Future, as_completed
    ready = Future()
    ready.set_result(1)
    list(as_completed([ready]))
    import statistics
    statistics._ss([1, 2, 3])

    import asyncio.staggered
    asyncio.run(asyncio.staggered.staggered_race([], None))
    import ctypes
    ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint)
    import _colorize
    _colorize.Theme.__annotations__
    import email.header
    email.header._Accumulator().part_count()
    import ensurepip
    ensurepip.version()
    import optparse
    optparse.OptionParser().destroy()

    from test.test_except_star import TestExceptStarSplitSemantics
    TestExceptStarSplitSemantics().test_nested_in_loop()
    from _collections_abc import Mapping
    Mapping.get({}, "absent")
    try:
        Mapping.__getitem__({}, "absent")
    except KeyError:
        pass

    import fileinput

    def fail():
        raise OSError("simulated close failure")

    inputs = fileinput.FileInput(files=())
    inputs.nextfile = fail
    try:
        inputs.close()
    except OSError:
        pass
    finally:
        del inputs.nextfile

    import contextlib

    @contextlib.contextmanager
    def guard():
        with contextlib.suppress(ValueError):
            yield

    @guard()
    def suppressed():
        raise ValueError

    suppressed()
    from test.test_yield_from import TestPEP380Operation
    TestPEP380Operation().test_delegation_of_close_to_non_generator()
    from xml.etree import ElementPath
    list(ElementPath.prepare_self(None, None)(None, range(3)))
    from test.test_asyncgen import to_list

    async def values():
        yield 2

    to_list(values())

    class Ready:
        def __await__(self):
            yield from ()
            return 12

    asyncio.run(Ready())
    import pdb
    pdb._PdbClient._ensure_valid_message(None, {"reply": "test"})
    import numbers
    numbers.Real.real.fget(2)
    import turtle
    turtle.Vec2D(1, 0).rotate(90)
    import random
    random.Random(7).expovariate()
    import string.templatelib
    from multiprocessing.heap import Heap
    Heap._roundup(123, 8)


def observe():
    if (sys.version_info[:2] != (3, 14) or not sys.flags.isolated or not sys.flags.no_site
            or sys._xoptions.get("frozen_modules") != "off"):
        raise SystemExit("Run stock py -3.14 -I -S -B -X frozen_modules=off in a fresh process")
    # Restrict callbacks to the requested code objects. The caller passes
    # module-relative path and qualified name pairs from the case registry.
    wanted = set(sys.argv[2:])
    hits = {}
    mon = sys.monitoring
    tool = 3
    mon.use_tool_id(tool, "stdlib-reference")

    def start(code, offset):
        filename = code.co_filename.replace(chr(92), "/").split("/Lib/")[-1]
        key = filename + "@" + code.co_qualname
        if key in wanted:
            hits[code] = key, set()
            mon.set_local_events(tool, code, mon.events.INSTRUCTION)
        return mon.DISABLE

    def record(code, offset):
        hits[code][1].add(offset)
        return mon.DISABLE

    mon.register_callback(tool, mon.events.PY_START, start)
    mon.register_callback(tool, mon.events.INSTRUCTION, record)
    mon.set_events(tool, mon.events.PY_START)
    try:
        exercise()
    finally:
        mon.set_events(tool, 0)
        for code in hits:
            mon.set_local_events(tool, code, 0)
        mon.free_tool_id(tool)
    import dis
    import json
    report = {}
    for code, (key, offsets) in hits.items():
        ops = report.setdefault(key, {})
        for inst in dis.get_instructions(code):
            if inst.offset in offsets:
                ops.setdefault(inst.opname, []).append(inst.offset)
    print(json.dumps(report))


def verify():
    import argparse
    import json
    from pathlib import Path
    import subprocess

    from native_opcode_cases import CASES, witnesses

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    options = parser.parse_args()
    library = Path(sys.base_prefix) / "Lib"
    sites = [f + "@" + q for f, q, _ in CASES.values()]
    observed = subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "frozen_modules=off",
                               __file__, "--observe", *sites], check=True, stdout=subprocess.PIPE,
                              timeout=60)
    executed = json.loads(observed.stdout)
    rows = {}
    for case, (file, qualname, ops) in CASES.items():
        source = witnesses(library, file, qualname, ops)
        offsets = executed.get(file + "@" + qualname, {})
        source["executed_offsets"] = {key: offsets[key] for key in ops if offsets.get(key)}
        if missing := set(ops) - source["executed_offsets"].keys():
            raise ValueError(f"{case} did not execute {sorted(missing)}")
        if set(ops) & rows.keys():
            raise ValueError(f"Duplicate opcode in {case}")
        for op in ops:
            rows[op] = dict(case=case, file=file, function=qualname, lines=source["lines"][op],
                            offsets=offsets[op], sha256=source["sha256"])
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(dict(python=sys.version, opcodes=rows), indent=2), "utf8")
    print(f"Observed {len(rows)} opcodes in {len(CASES)} cases")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--observe"]:
        observe()
    else:
        import os
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        verify()
