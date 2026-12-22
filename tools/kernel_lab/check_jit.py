"""Compare foreground JIT policies on unmodified package workloads.

The filter experiment runs two temporary copies of the same portable runner
via PYTHONPATH. No installed files or user caches are modified.
"""
import argparse
import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory

from bench import launch, original, wait_for_worker


GATE = """        if jit_mode == "auto" and policy == "auto" and code.co_filename != script:
            parts = os.path.normcase(code.co_filename).split(os.sep)
            if "site-packages" in parts or "dist-packages" in parts:
                from recompyler._run_cache_worker import _dependency_candidate
                observation = (code, (trigger_entry,), code._co_code_adaptive)
                if not _dependency_candidate(observation):
                    if show_stats:
                        print("[lab] deferred", code.co_name, file=sys.stderr)
                    return
"""


def overlay(launcher, root, filtered):
    site = launcher.parent / "runtime" / "Lib" / "site-packages"
    source = (site / "_recompyler_run.py").read_text(encoding="utf-8")
    anchor = "        jit_attempted.add(key)\n        compiling = True\n        installed = False"
    location = "_ROOT = os.path.dirname(os.path.abspath(__file__))"
    if source.count(anchor) != 1 or source.count(location) != 1:
        raise RuntimeError("portable runner changed, review the experiment before using it")
    source = source.replace(location, f"_ROOT = {str(site)!r}")
    if "def _defer_dependency(" in source:
        if not filtered:
            source = source.replace("if _defer_dependency(code, trigger_entry, script, jit_mode, policy):",
                                    "if False:")
    elif filtered:
        source = source.replace(anchor, GATE + anchor)
    path = root / ("filter" if filtered else "control")
    path.mkdir()
    (path / "_recompyler_run.py").write_text(source, encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--filter", action="store_true", help="compare temporary runner copies")
    args = parser.parse_args()
    exe = args.launcher.resolve(strict=True)
    with TemporaryDirectory(prefix="rp-jit-") as temp:
        root = Path(temp)
        env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0")
        env.pop("PYTHONPATH", None)
        native = [str(exe), "run", "--stats"]
        stock = [sys.executable]
        if args.filter:
            paths = [overlay(exe, root, flag) for flag in (False, True)]
            groups = [("control", native), ("filtered", native)]
            orders = [(0, 1), (1, 0)] * 2
        else:
            groups = [("stock", stock), ("auto", native), ("off", native + ["--no-jit"])]
            orders = [(0, 1, 2), (2, 1, 0), (1, 2, 0), (0, 2, 1)]
        for name in ("yaml", "networkx"):
            script = root / f"{name}_probe.py"
            script.write_text(original(name, True), encoding="utf-8")
            _, expected, _ = launch(stock, script, env)
            samples = {label: [] for label, _ in groups}
            for i, order in enumerate(orders):
                for side in order:
                    label, command = groups[side]
                    cache = root / f"{name}-{label}-{i}"
                    run_env = dict(env, RECOMPYLER_LIBRARY_CACHE=str(cache))
                    if args.filter:
                        run_env["PYTHONPATH"] = str(paths[side])
                    ms, _, stats = launch(command, script, run_env, expected)
                    wait_for_worker(cache)
                    samples[label].append(ms)
                    print(name, label, round(ms, 2), stats.strip().replace("\n", " "), flush=True)
            print(name, {k: round(median(v), 2) for k, v in samples.items()}, flush=True)


if __name__ == "__main__":
    main()
