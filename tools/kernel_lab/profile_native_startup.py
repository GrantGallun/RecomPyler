"""Trace one empty-cache request per worker in a disposable Windows release.

Requires a matching checkout, the PGO fork and MSVC. The small probe is
deliberately fixed so no application code can interfere with stderr markers.
Use compare_native_latency.py and unmodified releases for speed comparisons.
"""
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import build_release as build


# Buffer the marks until leaving the worker or entering Python in the child.
# All three processes use the Windows performance counter.
PROBES = r"""
static LARGE_INTEGER ticks[32];
static const char *labels[32];
static unsigned used;
static void mark(const char *name) {
    if (used < 32) {
        labels[used] = name;
        QueryPerformanceCounter(&ticks[used++]);
    }
}
static void report_marks(void) {
    LARGE_INTEGER freq;
    QueryPerformanceFrequency(&freq);
    for (unsigned i = 0; i < used; i++)
        fprintf(stderr, "RPCLOCK %s %.9f\n", labels[i],
                (double)ticks[i].QuadPart / freq.QuadPart);
    used = 0;
}
"""

STAGES = ("start", "request", "worker.main", "worker.ready", "worker.dispatch",
          "worker.child", "worker.create", "worker.created", "child.main",
          "child.load", "child.loaded", "child.pymain", "child.entry", "end")


def before(source, anchor, statements):
    if source.count(anchor) != 1:
        raise ValueError(f"Expected one launcher location for {anchor!r}")
    return source.replace(anchor, statements + "\n    " + anchor)


def instrument(folder):
    lib = folder / "runtime/Lib"
    entry = lib / "site-packages/_recompyler_entry.py"
    code = entry.read_text(encoding="utf-8")
    abi = re.search(r'bytes.fromhex\("([0-9a-f]+)"\)', code)
    if not abi or bytes.fromhex(abi[1]) != build._native_abi(lib):
        raise ValueError("Use a portable release built from this checkout")
    for header, anchors in {
        "native_child.h": [("if (!CreateProcessW", "create"), ("HANDLE waits", "created")],
        "native_engine.h": [("int got = rc_receive", "ready"),
                            ("DWORD attrs = GetFile", "dispatch"),
                            ("int captured = rc_child", "child")],
    }.items():
        source = (TOOLS / header).read_text(encoding="utf-8")
        for anchor, label in anchors:
            source = before(source, anchor, f'mark("{label}");')
        (folder / header).write_text(source, encoding="utf-8")
    include = '#include "native_engine.h"'
    launcher = before(build.LAUNCHER_C, include, PROBES)
    launcher = launcher.replace(include, f'#include "{folder.as_posix()}/native_engine.h"')
    launcher = before(launcher, "if (rc_native_run", 'mark("main"); atexit(report_marks);')
    launcher = before(launcher, "HMODULE hpy", 'mark("load");')
    launcher = before(launcher, "PyMainFn py_main", 'mark("loaded");')
    launcher = before(launcher, "int rc = py_main", 'mark("pymain"); report_marks();')
    entry.write_text("import time, sys; print('RPCLOCK entry', time.perf_counter(), "
                     "file=sys.stderr)\n" + code, encoding="utf-8")
    subprocess.run([folder / "runtime/python.exe", "-I", "-B", "-m", "py_compile", entry],
                   check=True)
    with patch.object(build, "LAUNCHER_C", launcher):
        if not build._compile_launcher(folder / "recompyler.exe", build.DEFAULT_FORK):
            raise RuntimeError("MSVC required to instrument the launcher")


def sample(folder, client, cache, detached):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RECOMPYLER", "_RECOMPYLER", "PYTHON"))}
    env.update(RECOMPYLER_LIBRARY_CACHE=str(cache), PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1")
    if detached:
        env["RECOMPYLER_ENGINE_CONSOLE"] = "0"
    # Use the actual wire protocol without a timer thread in the timed region.
    start = perf_counter()
    with subprocess.Popen([folder / "recompyler.exe", "engine"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as worker:
        request = perf_counter()
        worker.stdin.write(client["_request"](folder / "measure.py", ["7"], None))
        worker.stdin.flush()
        result = client["_receive"](worker.stdout)
        end = perf_counter()
        worker.stdin.close()
        diagnostics = worker.stderr.read()
    if worker.returncode or result[:2] != (0, b"49\r\n") or result.route != "child":
        raise RuntimeError((worker.returncode, diagnostics, result))
    marks = dict(start=start, request=request, end=end)
    for prefix, data in (("worker", diagnostics), ("child", result.stderr)):
        for name, value in re.findall(r"RPCLOCK (\w+) ([0-9.]+)", data.decode()):
            # The worker emits ready again when waiting for the next request.
            marks.setdefault(prefix + "." + name, float(value))
    if missing := set(STAGES) - marks.keys():
        raise RuntimeError(f"Missing startup events {missing}")
    return marks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True, help="unpacked release or final directory")
    parser.add_argument("--samples", type=int, default=80)
    parser.add_argument("--compare-console", action="store_true",
                        help="pair the default with the existing pipe-only worker setting")
    parser.add_argument("--output", type=Path, help="new JSON file for raw timestamps")
    args = parser.parse_args()
    if args.samples < 1 or (args.output and args.output.exists()):
        parser.error("use a positive sample count and an unused output path")
    src = args.candidate.resolve()
    if not (src / "recompyler.exe").is_file():
        exe, = src.glob("*/recompyler.exe")
        src = exe.parent
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "probe"
        shutil.copytree(src, folder)
        instrument(folder)
        client = runpy.run_path(str(folder / "runtime/Lib/site-packages/recompyler/engine.py"))
        (folder / "measure.py").write_text("import sys\nn = int(sys.argv[1])\nprint(n*n)\n")
        modes = ["default", "pipe"] if args.compare_console else ["default"]
        rows = {mode: [] for mode in modes}
        for i in range(args.samples):
            for mode in (modes[::-1] if i % 2 else modes):
                cache = Path(tmp) / f"cache-{i}-{mode}"
                rows[mode].append(sample(folder, client, cache, mode == "pipe"))
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(rows, stream)
    print(f"{args.samples} samples per mode, median milliseconds")
    print("Worker readiness can overlap request start. Negative gaps denote overlap.")
    print(f"{'From':18} {'To':18}   default" +
          ("      pipe     saved   pipe wins" if args.compare_console else ""))
    for a, b in [("request", "child.entry"), ("request", "end"), *zip(STAGES, STAGES[1:])]:
        def elapsed(mode):
            return [1000 * (row[b] - row[a]) for row in rows[mode]]

        first = elapsed("default")
        line = f"{a:18} {b:18} {median(first):9.4f}"
        if args.compare_console:
            second = elapsed("pipe")
            saved = [x - y for x, y in zip(first, second)]
            line += f" {median(second):9.4f} {median(saved):9.4f} {sum(x > 0 for x in saved):7}"
        print(line)


if __name__ == "__main__":
    main()
