"""Run a script with the compiled versions a saved profile recommended."""

import ast
import builtins
import functools
import json
from pathlib import Path
import sys
import tokenize
import types

USE = "__recompyler_use__"
# Stand-ins for the iterable of a loop whose body does nothing (_QuietLoops).
EACH, EACH_CALL, EACH_ASYNC, EACH_CALL_ASYNC = ("__recompyler_each__", "__recompyler_each_call__",
                                                "__recompyler_each_async__", "__recompyler_each_call_async__")


def recommended(plan, force=False):
    """(function name, line) pairs the profile marked as worth compiling.

    Empty when the profile found that loading the compiler would cost more than the
    recommended functions save, unless ``force``.
    """
    data = json.loads(Path(plan).read_text(encoding="utf-8"))
    if not force and not data.get("plan", {}).get("worth_running", False):
        return set()
    rows = data.get("functions") or data.get("hotspots") or []
    picks = set()
    for row in rows:
        candidate = row.get("candidate", row)
        if candidate.get("status") == "verified" and candidate.get("recommended"):
            picks.add((row["function"], row["line"]))
    return picks


def regional(plan):
    """The (function name, line) pairs the profile verified as whole regions."""
    data = json.loads(Path(plan).read_text(encoding="utf-8"))
    return {(row["function"], row["line"]) for row in data.get("functions") or []
            if row.get("candidate", {}).get("engine") == "region"}


def batch_pays(data, ratios, picks):
    """Whether the run pays off once batch sites count: the time the batch functions'
    calls would save at their best measured ratio, plus what the single-call plan
    saves, must exceed the start-up cost. Assumes the calls go through the sites."""
    plan = data.get("plan", {})
    saving = plan.get("saving_s", 0.0) if picks else 0.0
    for row in data.get("functions") or []:
        key = row["function"], row["line"]
        if key in ratios:
            python_s = row["calls"] * (row["candidate"].get("python_us_per_call") or 0) / 1e6
            saving += python_s * (1 - 1 / max(ratios[key].values()))
    return saving > plan.get("startup_s", 0.0)


class _Mark(ast.NodeTransformer):
    """Decorate the chosen definitions, wherever they are, with the swap-in hook."""

    def __init__(self, picks):
        self.picks, self.found = picks, set()

    def visit_FunctionDef(self, node):
        self.generic_visit(node)
        key = node.name, node.lineno
        if key in self.picks and not node.decorator_list:
            self.found.add(key)
            node.decorator_list = [ast.copy_location(ast.Name(id=USE, ctx=ast.Load()), node)]
        return node

    # A coroutine function is swapped in the same way; its stand-in returns a coroutine.
    visit_AsyncFunctionDef = visit_FunctionDef


class _QuietLoops(ast.NodeTransformer):
    """Route the iterable of each loop whose body is only ``pass`` through a stand-in.
    A generator the profile compiled as a region can then run all at once there: no
    Python code runs between its values, so nothing it reads can change meanwhile.
    The generator function itself is left in place, so everywhere else it runs as
    Python does, at no cost."""

    def visit_For(self, node, single=EACH, call=EACH_CALL):
        self.generic_visit(node)
        if node.orelse or not isinstance(node.target, ast.Name) or not all(
                isinstance(statement, ast.Pass) for statement in node.body):
            return node
        iterable = node.iter
        if isinstance(iterable, ast.Call):
            node.iter = ast.copy_location(ast.Call(func=ast.Name(id=call, ctx=ast.Load()),
                                                   args=[iterable.func, *iterable.args],
                                                   keywords=iterable.keywords), iterable)
        else:
            node.iter = ast.copy_location(ast.Call(func=ast.Name(id=single, ctx=ast.Load()), args=[iterable],
                                                   keywords=[]), iterable)
        return node

    def visit_AsyncFor(self, node):
        return self.visit_For(node, EACH_ASYNC, EACH_CALL_ASYNC)


def run_script(script, script_args, plan, force=False):
    """Run ``script`` as ``__main__`` with recommended functions compiled.

    The source on disk is not changed. Each chosen function is lifted on its first
    call, when the helpers it uses exist; if it cannot be, Python runs it as before.
    Returns the per-function call counts.
    """
    picks = recommended(plan, force)
    data = json.loads(Path(plan).read_text(encoding="utf-8"))
    if not picks and not _batch_candidates(data):
        return _run_plain(script, script_args)
    from .batch import Batches, Sites, plan_ratios

    ratios = plan_ratios(data)
    if not picks and not force and not batch_pays(data, ratios, picks):
        return _run_plain(script, script_args)

    section = data.get("plan", {}).get("aot")
    built = {(item["function"], item["line"]): item for item in section["functions"]} if section else {}
    regions = regional(plan)
    region_section = json.loads(Path(plan).read_text(encoding="utf-8")).get("plan", {}).get("aot_regions")
    region_exports = {(item["function"], item["line"]): item["exports"]
                      for item in region_section["functions"]} if region_section else {}
    extension = {}
    with tokenize.open(script) as handle:
        source = handle.read()
    tree = ast.parse(source, str(script))
    sites = Sites({name for name, _ in ratios})
    tree = sites.visit(tree)
    ratios = {key: value for key, value in ratios.items() if key[0] in {name for name, _ in sites.found}}
    if ratios and not force and not batch_pays(data, ratios, picks):
        ratios = {}
    if not picks and not ratios:
        # No accepted sites remain. Execute the original source so each rejected
        # site costs nothing and the script receives no unused runtime hooks.
        return _run_plain(script, script_args)
    batches = Batches(ratios)
    marker = _Mark(picks | set(ratios))
    tree = marker.visit(tree)
    if any(row.get("generator") for row in data.get("functions") or []
           if (row["function"], row["line"]) in picks & regions):
        tree = ast.fix_missing_locations(_QuietLoops().visit(tree))
    code = compile(tree, str(script), "exec")
    used = []
    # Generator functions compiled as regions, by code object: (state, prepare).
    generators = {}

    def generator_values(found, args):
        state, prepare = found
        if state["lifted"] is None and not state["failed"]:
            try:
                prepare()
            except Exception:
                state["failed"] = True
        return None if state["lifted"] is None else state["lifted"].values(args)

    def each(value, method="__iter__"):
        found = generators.get(getattr(getattr(type(value), method, None), "__code__", None))
        if found is None:
            return value
        values = generator_values(found, (value,))
        if values is None:
            return value
        if method == "__aiter__":
            from .heap import _replay

            return _replay(values)
        return iter(values)

    def each_call(function, *args, **kwargs):
        found = None if kwargs else generators.get(getattr(function, "__code__", None))
        if found is None:
            return function(*args, **kwargs)
        given = (function.__self__, *args) if isinstance(function, types.MethodType) else args
        values = generator_values(found, given)
        if values is None:
            return function(*args)
        if function.__code__.co_flags & 0x200:
            from .heap import _replay

            return _replay(values)
        return iter(values)

    def use(fn):
        key = fn.__name__, fn.__code__.co_firstlineno
        state = {"lifted": None, "failed": False, "ahead_of_time": False, "region": key in regions}
        if key not in picks:
            # Only batch sites use this function compiled; single calls stay in Python
            # and pay nothing, so the function itself is kept, just registered.
            return batches.mark(fn)
        entry = None if state["region"] else built.get(key)

        def prepare():
            # The ahead-of-time module first: it needs no Numba. If the function or
            # its constants changed since the build, compile it the usual way.
            if entry is not None:
                from .aot import AotLifted, load

                if "module" not in extension:
                    extension["module"] = load(section)
                if extension["module"] is not None:
                    try:
                        state["lifted"], state["ahead_of_time"] = AotLifted(fn, entry, extension["module"]), True
                        return
                    except Exception:
                        pass
            if state["region"]:
                from .heap import lift_region

                exports, built_ahead = region_exports.get(key), {}
                if exports:
                    from .aot import load

                    if "regions" not in extension:
                        extension["regions"] = load(region_section)
                    if extension["regions"] is not None:
                        built_ahead = {digest: getattr(extension["regions"], name)
                                       for digest, name in exports.items()}
                state["lifted"] = lift_region(fn, built_ahead)
                state["ahead_of_time"] = bool(built_ahead)
                return
            from .lift import lift

            state["lifted"] = lift(fn)

        if state["region"] and fn.__code__.co_flags & 0x220:
            # A generator stays as it is; loops that do nothing with its values run
            # its compiled version (_QuietLoops).
            generators[fn.__code__] = state, prepare
            used.append((fn.__qualname__, state))
            return fn

        @functools.wraps(fn)
        def fast(*args, **kwargs):
            if state["lifted"] is None and not state["failed"]:
                try:
                    prepare()
                except Exception:
                    state["failed"] = True
            if state["lifted"] is None:
                return fn(*args, **kwargs)
            return state["lifted"](*args, **kwargs)

        fast.__recompyler_original__ = fn
        fast.__recompyler_lifted__ = lambda: state["lifted"]
        used.append((fn.__qualname__, state))
        return fast

    module = types.ModuleType("__main__")
    module.__dict__.update({"__file__": str(script), "__builtins__": builtins, USE: use, **batches.namespace(),
                            EACH: each, EACH_CALL: each_call, EACH_ASYNC: lambda value: each(value, "__aiter__"),
                            EACH_CALL_ASYNC: each_call})
    saved = sys.modules.get("__main__"), sys.argv, sys.path[:]
    sys.modules["__main__"], sys.argv = module, [str(script), *script_args]
    sys.path.insert(0, str(script.parent))
    exit_code = None
    undo = batches.intercept() if ratios else (lambda: None)
    try:
        exec(code, module.__dict__)
    except SystemExit as exc:
        exit_code = exc.code
    finally:
        undo()
        sys.modules["__main__"], sys.argv = saved[0], saved[1]
        sys.path[:] = saved[2]
    report = []
    for name, state in used:
        lifted = state["lifted"]
        report.append({"function": name, "compiled_calls": lifted.compiled_calls if lifted else 0,
                       "fallback_calls": lifted.fallback_calls if lifted else 0, "lifted": lifted is not None,
                       "ahead_of_time": state["ahead_of_time"], "region": state["region"]})
    missing = sorted(picks - marker.found)
    return {"script": str(script), "functions": report, "not_found": [f"{name}:{line}" for name, line in missing],
            "batches": batches.used, "batch_failures": {f"{name}:{line}": why for (name, line), why in batches.failed.items()},
            "exit_code": exit_code}


def _batch_candidates(data):
    """Whether any function in the profile could be used at batch sites (batch.plan_ratios)."""
    for row in data.get("functions") or []:
        candidate = row.get("candidate", {})
        ratios = candidate.get("batch_backends") or {}
        if candidate.get("status") == "verified" and ratios and max(ratios.values()) >= 1.05:
            return True
    return False


def _run_plain(script, script_args):
    """run_script when the plan uses nothing: the script runs as ``python script`` would
    run it, compiled straight from its source with no rewriting and no hooks."""
    with tokenize.open(script) as handle:
        source = handle.read()
    code = compile(source, str(script), "exec")
    module = types.ModuleType("__main__")
    module.__dict__.update({"__file__": str(script), "__builtins__": builtins})
    saved = sys.modules.get("__main__"), sys.argv, sys.path[:]
    sys.modules["__main__"], sys.argv = module, [str(script), *script_args]
    sys.path.insert(0, str(script.parent))
    exit_code = None
    try:
        exec(code, module.__dict__)
    except SystemExit as exc:
        exit_code = exc.code
    finally:
        sys.modules["__main__"], sys.argv = saved[0], saved[1]
        sys.path[:] = saved[2]
    return {"script": str(script), "functions": [], "not_found": [], "batches": {}, "batch_failures": {},
            "exit_code": exit_code}


def print_run(report):
    print(f"\nRecomPyler run — {report['script']}", file=sys.stderr)
    for row in report["functions"]:
        how = ("compiled as one region" if row.get("region") else "compiled") + (
            " ahead of time" if row.get("ahead_of_time") else "")
        state = how if row["lifted"] else "ran in Python"
        print(f"  {row['function']}: {state}, {row['compiled_calls']:,} compiled calls, "
              f"{row['fallback_calls']:,} handed back to Python", file=sys.stderr)
    for name, stats in report.get("batches", {}).items():
        where = ", ".join(f"{backend} x{count}" for backend, count in stats["backends"].items())
        print(f"  {name}: {stats['rows']:,} calls in {stats['batches']:,} batches ({where}), "
              f"{stats['fallback']:,} handed back to Python", file=sys.stderr)
    for name, why in report.get("batch_failures", {}).items():
        print(f"  {name}: batch sites ran in Python ({why})", file=sys.stderr)
    for name in report["not_found"]:
        print(f"  {name}: in the plan but not found in the script; it may have changed", file=sys.stderr)
    if not report["functions"] and not report["not_found"] and not report.get("batches"):
        print("  The plan recommends nothing for this script, so it ran in plain Python.", file=sys.stderr)
