"""Compare the heap planning passes against a previous local package.

Run in a fresh process with the standard interpreter, matching _heap extension
and PYTHONPATH=src. Use a trusted package directory from an earlier build of
the same checked heap IR. No generated code is executed during the comparison.
"""
import argparse
import gc
import importlib
import importlib.util
from pathlib import Path
from statistics import geometric_mean, median
import sys
from time import perf_counter_ns

from recompyler import heap


def load_previous(folder, name):
    spec = importlib.util.spec_from_file_location("recompyler._previous_" + name,
                                                  folder / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def plan(fn, source_only):
    gc.collect()
    gc.disable()
    try:
        start = perf_counter_ns()
        region = heap.Region(fn, ahead_of_time=source_only())
        program = region.program_for((4,))
        elapsed = (perf_counter_ns() - start) / 1e6
    finally:
        gc.enable()
    if program is None:
        raise RuntimeError((fn.__name__, region.problem))
    return elapsed, (program.source, program.scalar_report, program.numeric_report)


def compare(fn, source_only, versions, pairs):
    samples = [[], []]
    expected = None
    for pair in range(pairs + 2):
        for side in (pair % 2, 1 - pair % 2):
            for name, module in versions[side].items():
                setattr(heap, "_" + name, module)
            elapsed, result = plan(fn, source_only)
            if expected is None:
                expected = result
            if expected != result:
                raise RuntimeError(f"{fn.__name__} source or decision report mismatch")
            if pair >= 2:
                samples[side].append(elapsed)
    before, after = map(median, samples)
    wins = sum(a > b for a, b in zip(*samples))
    print(f"{fn.__name__:22} {before:8.3f} -> {after:8.3f} ms "
          f"{before/after:.3f}x {wins}/{pairs}", flush=True)
    return before / after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True, help="old recompyler package directory")
    parser.add_argument("--pairs", type=int, default=20)
    options = parser.parse_args()
    if options.pairs < 1:
        parser.error("positive pair count required")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
    import test_scalar_fields as fields
    import test_scalar_fresh as fresh
    import test_scalar_identity as identity

    cases = (identity.loops, fields.local_alias, fields.distinct_call,
             fields.recursive_local_use, fields.shared_child, fresh.two_fresh_calls,
             fresh.consume_chain, fresh.triple_sum)
    passes = ("escape", "scalar", "numeric_versions")
    versions = [{n: load_previous(options.previous, n) for n in passes},
                {n: importlib.import_module("recompyler." + n) for n in passes}]
    ratios = [compare(fn, fields.SourceOnly, versions, options.pairs) for fn in cases]
    print(f"geometric mean {geometric_mean(ratios):.3f}x")


if __name__ == "__main__":
    main()
