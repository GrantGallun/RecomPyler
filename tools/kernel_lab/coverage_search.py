"""Find missed native execution in trusted deterministic scripts.

Generate experimental rewrites, never edit inputs. Output agreement on
samples is evidence for a compiler improvement, not proof of equivalence.
"""
import argparse
import ast
from dataclasses import dataclass
from difflib import unified_diff
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

if __package__:
    from .coverage_audit import audit, check_run
else:
    from coverage_audit import audit, check_run


@dataclass(frozen=True)
class Edit:
    rule: str
    line: int
    function: str
    start: int
    end: int
    replacement: str


class Source:
    """AST columns are offsets into UTF-8, including on Windows."""
    def __init__(self, source):
        self.raw = source.encode()
        self.lines = [0]
        self.lines.extend(i+1 for i, b in enumerate(self.raw) if b == 10)
        self.tree = ast.parse(source)
        self.parent = {child: n for n in ast.walk(self.tree) for child in ast.iter_child_nodes(n)}

    def span(self, node):
        return self.lines[node.lineno-1]+node.col_offset, self.lines[node.end_lineno-1]+node.end_col_offset

    def text(self, node):
        a, b = self.span(node)
        return self.raw[a:b].decode()

    def owner(self, node):
        while node in self.parent:
            node = self.parent[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node
            if isinstance(node, (ast.Lambda, ast.ClassDef)):
                return None

    def replace(self, edits):
        data = self.raw
        limit = len(data)
        for edit in sorted(edits, key=lambda e: -e.start):
            if edit.end > limit:
                return None
            data = data[:edit.start] + edit.replacement.encode() + data[edit.end:]
            limit = edit.start
        return data.decode()

    def proposals(self, functions):
        for node in ast.walk(self.tree):
            if not isinstance(node, (ast.Assign, ast.Call, ast.For, ast.AugAssign)):
                continue
            fn = self.owner(node)
            if not fn:
                continue
            line = min([fn.lineno] + [d.lineno for d in fn.decorator_list])
            key = functions.get((fn.name, line))
            if key is None:
                continue
            start, end = self.span(node)
            for rule, replacement, last in self.alternatives(node, fn):
                yield Edit(rule, node.lineno, key, start, last or end, replacement)

    def alternatives(self, node, fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            name = node.func.id
            args = node.args
            if name == "range" and len(args) in (2, 3):
                if len(args) == 3 and self.text(args[2]) != "1":
                    return
                bounds = args[1:2] if self.text(args[0]) == "0" else args[:2]
                if len(bounds) < len(args):
                    yield "canonical range", "range(" + ", ".join(map(self.text, bounds)) + ")", None
            if name in ("sum", "min", "max", "any", "all", "tuple", "set") and len(args) == 1:
                value = args[0]
                if isinstance(value, (ast.GeneratorExp, ast.ListComp)):
                    text = self.text(value)[1:-1]
                    if isinstance(value, ast.ListComp):
                        yield "stream comprehension", f"{name}({text})", None
                    else:
                        yield "materialize comprehension", f"{name}([{text}])", None
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            if isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
                op = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}[type(node.op)]
                x = node.target.id
                yield "explicit accumulator", f"{x} = {x} {op} ({self.text(node.value)})", None
        if isinstance(node, ast.For) and len(node.body) == 1 and not node.orelse:
            stmt = node.body[0]
            if (isinstance(node.target, ast.Name) and isinstance(stmt, ast.AugAssign)
                    and isinstance(stmt.target, ast.Name) and isinstance(stmt.op, ast.Add)
                    and stmt.target.id != node.target.id and not isinstance(fn, ast.AsyncFunctionDef)):
                x, total = node.target.id, stmt.target.id
                if any(isinstance(n, ast.Name) and n.id == x and n.lineno > node.end_lineno
                       for n in ast.walk(fn)):
                    return
                if any(isinstance(n, (ast.Await, ast.Yield, ast.NamedExpr, ast.Call))
                       or isinstance(n, ast.Name) and n.id == total for n in ast.walk(stmt.value)):
                    return
                it, term = self.text(node.iter), self.text(stmt.value)
                reduction = it if term == x else f"{term} for {x} in {it}"
                yield "reduce iterator", f"{total} += sum({reduction})", None
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)):
            return
        name = node.targets[0].id
        if any(isinstance(n, (ast.Call, ast.Await, ast.Yield, ast.NamedExpr, ast.Lambda))
               for n in ast.walk(node.value)):
            return
        # Only immediate reads, one syntactic definition, no closure references.
        parent = self.parent[node]
        body = getattr(parent, "body", None)
        if not isinstance(body, list) or node not in body or body[-1] is node:
            return
        use = body[body.index(node)+1]
        if not isinstance(use, (ast.Assign, ast.AugAssign, ast.Return, ast.For, ast.Expr)):
            return
        expr = use.iter if isinstance(use, ast.For) else use.value
        if not expr:
            return
        allowed = set(ast.walk(expr))
        reads = [n for n in ast.walk(fn) if isinstance(n, ast.Name)
                 and n.id == name and n is not node.targets[0]]
        if not (1 <= len(reads) <= 3) or any(
                n not in allowed or not isinstance(n.ctx, ast.Load) or self.owner(n) is not fn for n in reads):
            return
        for nested in allowed:
            if isinstance(nested, (ast.Lambda, ast.NamedExpr)):
                return
            if isinstance(nested, (ast.ListComp, ast.GeneratorExp, ast.SetComp, ast.DictComp)):
                # Only the outermost iterable executes in the caller's scope.
                deferred = set(ast.walk(nested)) - set(ast.walk(nested.generators[0].iter))
                if deferred.intersection(reads):
                    return
        begin, end = self.span(use)
        data = self.raw[begin:end]
        for read in sorted(reads, key=self.span, reverse=True):
            a, b = self.span(read)
            data = data[:a-begin] + b"(" + self.text(node.value).encode() + b")" + data[b-begin:]
        yield "inline adjacent value", data.decode(), end


def function_keys(rows):
    result = {}
    for row in rows:
        name, _, line = row["name"].split("#")[0].rpartition("@")
        if line.isdigit() and row["remaining_ms"] > 0:
            result[name.split(".")[-1], int(line)] = row["name"]
    return result


def proposals(source, rows, budget):
    code = Source(source)
    cost = {r["name"]: r["remaining_ms"] for r in rows}
    edits = sorted(code.proposals(function_keys(rows)), key=lambda e: -cost[e.function])
    # Interacting changes can unlock a plan even when neither works alone.
    seen = {code.raw}
    for edit in edits:
        group = [edit]
        variant = code.replace(group)
        if variant and variant.encode() not in seen:
            yield group, variant
            seen.add(variant.encode())
            if len(seen) > budget:
                return
    for edit in edits:
        try:
            intermediate = Source(code.replace([edit]))
        except SyntaxError:
            continue  # A failed experiment must not stop the remaining search.
        for other in intermediate.proposals(function_keys(rows)):
            if other.function != edit.function or other.rule == edit.rule:
                continue
            variant = intermediate.replace([other])
            if variant.encode() not in seen:
                yield [edit, other], variant
                seen.add(variant.encode())
                if len(seen) > budget:
                    return


WORK = ("hits", "regions", "fused", "stream_steps", "slice_views", "shared_views", "scan_steps", "projections")
FAILURES = (OSError, ValueError, RuntimeError, SyntaxError, subprocess.TimeoutExpired)


def work(record, function):
    # Edits can change subsequent line numbers and code-object ordinals.
    qualname = function.rsplit("@", 1)[0]
    rows = [r for r in record["builds"][0]["rows"] if r["name"].rsplit("@", 1)[0] == qualname]
    if len(rows) != 1:
        raise ValueError(f"ambiguous or missing function {qualname}")
    return {k: rows[0].get(k, 0) for k in WORK}


def environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    return dict(env, PYTHONHASHSEED="0", PYTHON_JIT="0", PYTHONDONTWRITEBYTECODE="1")


def validate(script, argv, launcher, args, tmp, reference):
    options = SimpleNamespace(args=argv, timeout=args.timeout, samples=args.screen, explain=True)
    result = audit(script, [launcher], options, tmp)
    if result["stdout_sha256"] != sha256(reference).hexdigest():
        raise ValueError("candidate output differs from original stock Python")
    return result


def decision(before, after, stock, gain):
    wins = sum(x > y for x, y in zip(before, after))
    ratio = median(before)/median(after)
    vs_stock = median(stock)/median(after)
    passed = ratio >= gain and vs_stock > 1 and 4*wins >= 3*len(before)
    return dict(passed=passed, wins=wins, speedup=ratio, vs_stock=vs_stock,
                original_ms=before, candidate_ms=after, stock_ms=stock)


def confirm(original, candidate, argv, launcher, args, reference, records):
    # Fresh samples separate from ranking. Rotate stock and both native
    # launches so each occupies each position over a six-round cycle.
    env = environment()
    prefix = [launcher, "session", "--native", "--stats", "--repeat", "1"]
    commands = [[*prefix, original, *argv], [*prefix, candidate, *argv],
                [sys.executable, original, *argv]]
    samples = [[], [], []]
    for i in range(args.pairs):
        for j in range(3):
            side = (i + (-j if i % 2 else j)) % 3
            proc, ms = check_run(commands[side], env, args.timeout, reference)
            if side < 2:
                rows = records[side]["builds"][0]["rows"]
                for field, counter in (("hits", "stencil_hits"), ("regions", "region_hits")):
                    m = re.search(rb"^\[recompyler\] job=1 .*\b" + counter.encode() + rb"=(\d+)", proc.stderr, re.M)
                    if not m or int(m[1]) != sum(r[field] for r in rows):
                        raise ValueError("native work changed during confirmation")
            samples[side].append(ms)
    return decision(*samples, args.min_gain)


def search(script, launcher, args, tmp):
    original = tmp / "original.py"
    candidate = tmp / "candidate.py"
    source = script.read_text(encoding="utf-8-sig")
    original.write_text(source, encoding="utf8")
    references = []
    for argv in args.inputs:
        output = check_run([sys.executable, script, *argv], environment(), args.timeout)[0].stdout
        if not output.strip():
            raise ValueError("print a deterministic result before using the search")
        references.append(output)
    baseline = validate(original, args.inputs[0], launcher, args, tmp, references[0])
    rows = baseline["builds"][0]["rows"]
    report = dict(version=1, script=str(script), sha256=sha256(script.read_bytes()).hexdigest(),
                  warning="Sampled stdout agreement only. Review changes before use.",
                  launcher=str(launcher), launcher_sha256=sha256(launcher.read_bytes()).hexdigest(),
                  inputs=args.inputs, min_gain=args.min_gain,
                  reference_sha256=[sha256(s).hexdigest() for s in references],
                  baseline=baseline, candidates=[], selected=None)
    options = []
    for group, text in proposals(source, rows, args.budget):
        fn = group[0].function
        label = ", ".join(f"{e.rule} at {e.line}" for e in group)
        entry = dict(function=fn, change=label, status="rejected", confirmation=[])
        report["candidates"].append(entry)
        print(f"Trying {fn} {label}", flush=True)
        try:
            compile(text, str(candidate), "exec")
            candidate.write_text(text, encoding="utf8")
            trial = validate(candidate, args.inputs[0], launcher, args, tmp, references[0])
            before, after = work(baseline, fn), work(trial, fn)
            ratio = median(baseline["builds"][0]["process"])/median(trial["builds"][0]["process"])
            entry.update(before=before, after=after, screening_speedup=ratio,
                         diff="".join(unified_diff(source.splitlines(True), text.splitlines(True),
                                                  "a/"+script.name, "b/"+script.name)))
            if not any(after[k] > before[k] for k in WORK):
                entry["reason"] = "no additional measured native work"
                continue
            entry["status"] = "unconfirmed"
            options.append((ratio, entry, text, trial))
        except FAILURES as exc:
            entry["reason"] = str(exc)
    # Hold out later input sets until the ranking is fixed.
    for _, entry, text, trial in sorted(options, key=lambda t: -t[0])[:args.finalists]:
        candidate.write_text(text, encoding="utf8")
        entry["status"] = "rejected"
        try:
            for i, (argv, ref) in enumerate(zip(args.inputs, references)):
                base = baseline if not i else validate(original, argv, launcher, args, tmp, ref)
                test = trial if not i else validate(candidate, argv, launcher, args, tmp, ref)
                before, after = work(base, entry["function"]), work(test, entry["function"])
                if not any(after[k] > before[k] for k in WORK):
                    raise ValueError(f"input {i+1} did not gain native work")
                result = confirm(original, candidate, argv, launcher, args, ref, (base, test))
                entry["confirmation"].append(result)
                if not result["passed"]:
                    raise ValueError(f"input {i+1} failed the speed or paired win threshold")
            entry["status"] = "confirmed on sampled inputs"
            if report["selected"] is None:
                report["selected"] = report["candidates"].index(entry)
                (args.output / "candidate.py").write_text(text, encoding="utf8")
                (args.output / "candidate.diff").write_text(entry["diff"], encoding="utf8")
        except FAILURES as exc:
            entry["reason"] = str(exc)
    return report


def replay(script, launcher, args, tmp):
    """A fix must accelerate the original, without running any saved patch."""
    prior = json.loads(args.recheck.read_text(encoding="utf8"))
    if prior["sha256"] != sha256(script.read_bytes()).hexdigest():
        raise ValueError("original script has changed")
    if prior["selected"] is None:
        raise ValueError("previous search did not confirm a candidate")
    best = prior["candidates"][prior["selected"]]
    fields = [k for k in WORK if best["after"][k] > best["before"][k]]
    if args.inputs != prior["inputs"]:
        raise ValueError("supply the same arguments used for the search")
    previous = args.previous.resolve(strict=True)
    if prior["launcher_sha256"] != sha256(previous.read_bytes()).hexdigest():
        raise ValueError("previous launcher differs from the searched build")
    results = []
    for i, argv in enumerate(args.inputs):
        options = SimpleNamespace(args=argv, timeout=args.timeout, samples=args.pairs, explain=True)
        test = audit(script, [previous, launcher], options, tmp)
        if test["stdout_sha256"] != prior["reference_sha256"][i]:
            raise ValueError("original stock output has changed")
        old, new = test["builds"]
        before, after = (work({"builds": [build]}, best["function"]) for build in (old, new))
        gain = decision(old["process"], new["process"], test["stock_process"], args.min_gain)
        hit = any(after[k] > before[k] for k in fields)
        results.append(dict(input=argv, work_gained=hit, before=before, after=after,
                            timing=gain, passed=gain["passed"] and hit))
        print(f"Input {i+1}  {gain['speedup']:.2f}x vs previous  {gain['vs_stock']:.2f}x vs stock  "
              f"{gain['wins']}/{args.pairs} wins  work gained={hit}")
    return dict(version=1, script=str(script), launcher=str(launcher), previous=str(previous),
                change=best["change"], function=best["function"], results=results,
                passed=all(r["passed"] for r in results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("script", type=Path, help="trusted self-contained script with deterministic stdout")
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="new directory for report and candidate")
    parser.add_argument("--inputs", type=Path, help="JSON arrays of argv strings, first for search, rest for validation")
    parser.add_argument("--recheck", type=Path, help="verify the original against a previous search report")
    parser.add_argument("--previous", type=Path, help="previous launcher for --recheck")
    parser.add_argument("--budget", type=int, default=12)
    parser.add_argument("--finalists", type=int, default=2)
    parser.add_argument("--screen", type=int, default=2)
    parser.add_argument("--pairs", type=int, default=8)
    parser.add_argument("--min-gain", type=float, default=1.10)
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()
    if bool(args.recheck) != bool(args.previous):
        parser.error("--recheck and --previous are required together")
    if (min(args.budget, args.finalists, args.screen) < 1 or args.pairs < 4
            or not 1 < args.min_gain < float("inf") or not 0 < args.timeout < float("inf")):
        parser.error("use positive limits, at least four pairs and a speedup threshold above 1")
    try:
        args.inputs = json.loads(args.inputs.read_text(encoding="utf8")) if args.inputs else [[]]
        if not (isinstance(args.inputs, list) and args.inputs and all(
                isinstance(argv, list) and all(isinstance(x, str) for x in argv) for argv in args.inputs)):
            parser.error("expected a nonempty list of argument lists")
        script = args.script.resolve(strict=True)
        launcher = args.launcher.resolve(strict=True)
        args.output.mkdir(parents=True, exist_ok=False)
        with TemporaryDirectory() as tmp:
            report = (replay if args.recheck else search)(script, launcher, args, Path(tmp))
        (args.output / "report.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf8")
    except (*FAILURES, KeyError, IndexError, TypeError) as exc:
        parser.error(str(exc))
    if args.recheck:
        return 0 if report["passed"] else 1
    if report["selected"] is None:
        print("No candidate cleared validation. See report.json for misses.")
    else:
        best = report["candidates"][report["selected"]]
        print("Review candidate", best["change"])
        for i, result in enumerate(best["confirmation"], 1):
            print(f"Input {i}  {result['speedup']:.2f}x vs original  {result['vs_stock']:.2f}x vs stock  "
                  f"{result['wins']}/{args.pairs} wins")


if __name__ == "__main__":
    raise SystemExit(main())
