"""Cross-check executed operations against program routes on one release.

Run only with trusted, pinned sources. No downloads. A witness means that
stock executed a site in a program, never that the compiler emitted the
operation. Keep whole-program, reduced and generated evidence separate.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

LAB = Path(__file__).resolve().parent
ROOT = LAB.parents[1]


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return sha256(data).hexdigest()


def index(rows, targets):
    """Group by program, keeping failed and successful observations separate."""
    from native_coverage_loop import resident_history

    result = {}
    for group in sorted({row["group"] for row in rows.values()}):
        table = {op: [] for op in targets}
        programs = {}
        for name, row in rows.items():
            if row["group"] != group:
                continue
            programs[name] = row
            for field in ("sites", "operations"):
                for counts in row[field].values():
                    for op in counts:
                        names = table.setdefault(op, [])
                        if name not in names:
                            names.append(name)
        summary = {}
        for op, names in sorted(table.items()):
            summary[op] = dict(
                observed=sorted(names),
                reused=sorted(n for n in names if resident_history(programs[n]["routes"])),
                bare=sorted(n for n in names if programs[n]["bare"]),
            )
        result[group] = dict(
            programs=len(programs),
            operations=summary,
            unobserved=sorted(op for op in targets if not table[op]),
            without_reuse=sorted(op for op in targets if not summary[op]["reused"]),
            without_bare=sorted(op for op in targets if not summary[op]["bare"]),
        )
    return result


def sources(args):
    from whole51 import source

    for name, spec in read(LAB / "native-work-159.json")["cases"].items():
        yield "panel", name, args.fixtures / (name + ".py"), spec["source_sha256"], spec["stdout_sha256"]
    for batch in ("whole51", "whole46"):
        for name, spec in read(LAB / (batch + ".json")).items():
            path = source(name, spec, getattr(args, batch), False)
            yield "upstream", batch + "." + name, path, spec["sha256"], None


def check_release(folder):
    """Reject stale or locally instrumented launchers and runtime files."""
    archive, = (folder / "final").glob("*.zip")
    expected = read(folder / "source-state.json")["archive"]
    if digest(archive.read_bytes()) != expected:
        raise ValueError("Release archive changed")
    with ZipFile(archive) as z:
        for member in z.infolist():
            if not member.is_dir() and z.read(member) != (archive.parent / member.filename).read_bytes():
                raise ValueError(f"Changed release member {member.filename}")
    return archive.with_suffix("") / "recompyler.exe", expected


def combinations():
    """Change one computation or driver while keeping the interface constant."""
    from textwrap import indent

    bodies = {
        "arithmetic": "return x + 3",
        "invert": "return ~x",
        "delete": "y = x + 3\ndel x\nreturn y",
        "unpack": "a, *b = [x, 2, 3]\nreturn a + b[-1]",
        "sequence": "match [x]:\n    case [v]:\n        return v + 3",
        "mapping": "match {1: x}:\n    case {1: v}:\n        return v + 3",
        "slice": "a = list(range(x + 2))\nreturn sum(a[1:-1])",
        "rows": "a = [tuple(range(i, i + 3)) for i in range(x)]\nreturn len(a)",
    }
    drivers = {
        "call": "print(f(n))",
        "loop": "s = 0\nfor i in range(n):\n    s += f(i)\nprint(s)",
        "inline": "print(sum(f(i) for i in range(n)))",
        "generator": "def values(m):\n    for i in range(m):\n        yield f(i)\nprint(sum(values(n)))",
    }
    for op, body in bodies.items():
        for context, driver in drivers.items():
            for mode, binding in (("fixed", "n = 7"), ("variable", "import sys\nn = int(sys.argv[1])")):
                program = f"def f(x):\n{indent(body, '    ')}\n{binding}\n{driver}\n"
                yield mode, op, context, program


def challenge(exe, bare, root):
    """Keep the code and process fixed while inputs change after publication."""
    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import patch
    from native_opcode_panel import profile
    from recompyler.engine import NativeEngine
    from semantic_routes import options

    for mode, op, context, program in combinations():
        name = f"{mode}.{op}.{context}"
        with TemporaryDirectory(dir=root) as work:
            path = Path(work) / "test.py"
            path.write_bytes(program.encode("ascii"))
            inputs = [["7"], ["11"], ["4"], ["13"]] if mode == "variable" else [[]] * 4
            operations = {}
            output = StringIO()
            with patch.object(sys, "argv", [str(path), *inputs[0]]), redirect_stdout(output):
                sites = profile(compile(program, str(path), "exec"), operations=operations)
            stock_env = options(path.parent / "stock")
            answers = []
            for argv in inputs:
                ref = subprocess.run([sys.executable, "-I", "-B", path, *argv], env=stock_env,
                                     capture_output=True, timeout=15, check=True)
                if ref.stderr or not ref.stdout:
                    raise ValueError(f"Unexpected stock output in {name}")
                answers.append(ref.stdout)
            if answers[0].decode().splitlines() != output.getvalue().splitlines():
                raise ValueError(f"Profile disagrees with stock in {name}")
            solo = bare_start(bare, path, inputs[0], digest(answers[0]), path.parent)
            routes = []
            with NativeEngine(exe, env=options(path.parent / "worker")) as engine:
                for argv, answer in zip(inputs, answers, strict=True):
                    r = engine.run(path, argv, timeout=15)
                    if r.returncode or r.stderr or r.stdout != answer:
                        raise ValueError(f"{name} {argv} expected {answer!r}, got {r!r}")
                    routes.append(r.route)
            yield name, dict(group=mode, source_sha256=digest(path.read_bytes()), sites=sites,
                             operations=operations, routes=routes, bare=solo, inputs=inputs,
                             answers=[a.decode().strip() for a in answers])


def bare_start(bare, path, argv, expected, root):
    from semantic_routes import options

    solo = subprocess.run([bare, "run", "--native", "--stats", path, *argv],
                          env=options(root / "empty"), cwd=root, capture_output=True, timeout=150)
    if solo.returncode:
        if solo.returncode != 2 or solo.stdout or b"failed to load" not in solo.stderr:
            raise ValueError(f"Unexpected EXE-only error for {path}: {solo.stderr[-300:]!r}")
    elif (digest(solo.stdout) != expected or b"mode=native-cold" not in solo.stderr
          or b"frontend=source" not in solo.stderr):
        raise ValueError(f"Invalid bare launch for {path}")
    return not solo.returncode


def observe(exe, bare, path, expected, root):
    from native_coverage_loop import measure
    from semantic_routes import options

    def run(cmd, subdir):
        return subprocess.run(cmd, env=options(root / subdir), cwd=root, capture_output=True, timeout=150)

    sites = root / "sites.json"
    profiled = run([sys.executable, "-I", "-B", LAB / "native_opcode_panel.py",
                    "--profile", path, sites], "profile")
    if not expected:
        stock = run([sys.executable, "-I", "-B", path], "stock")
        if stock.returncode or stock.stderr or not stock.stdout:
            raise ValueError(f"Unstable reference {path}")
        expected = digest(stock.stdout)
    if profiled.returncode or profiled.stderr or digest(profiled.stdout) != expected:
        raise ValueError(f"Profile mismatch for {path}: {profiled.stderr[-300:]!r}")
    executed, operands = read(sites)
    solo = bare_start(bare, path, [], expected, root)
    sample = measure(exe, path, profiled.stdout, options(root / "worker"), 1)
    return dict(stdout_sha256=expected, sites=executed, operations=operands,
                bare=solo, **sample)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("release", "fixtures", "whole51", "whole46", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 14):
        parser.error("Use stock CPython 3.14")
    if args.output.exists():
        parser.error("Choose a new report path")
    sys.path[:0] = [str(LAB), str(ROOT / "src")]
    from semantic_routes import options
    targets = set(read(ROOT / "docs/native-bytecode-evidence.json")["stdlib"])
    exe, archive = check_release(args.release.resolve())
    items = list(sources(args))
    audit = {n.split(".", 1)[1]: str(p) for _, n, p, _, _ in items if n.startswith("whole46.")}
    rows = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        bare = root / "only" / "runner.exe"
        bare.parent.mkdir()
        shutil.copy2(exe, bare)
        details = json.loads(subprocess.check_output(
            [sys.executable, "-I", "-B", LAB / "whole46.py", "--inspect", exe],
            input=json.dumps(audit).encode(), env=options(root / "planner"), timeout=90))
        for group, name, path, sha, expected in items:
            data = path.read_bytes()
            if name in rows or digest(data) != sha:
                raise ValueError(f"Duplicate or changed input {name}")
            with TemporaryDirectory(dir=root) as work:
                script = Path(work) / path.name
                script.write_bytes(data)
                row = observe(exe, bare, script, expected, Path(work))
            if name.startswith("whole46."):
                row["closed_plan"] = details[name.split(".", 1)[1]]
            rows[name] = dict(group=group, source_sha256=sha, **row)
            if len(rows) % 20 == 0:
                print(f"Checked {len(rows)} programs", flush=True)
        rows.update(challenge(exe, bare, root))
    groups = index(rows, targets)
    for group, result in groups.items():
        print(group, result["programs"], "programs. Unobserved", result["unobserved"])
    report = dict(archive=archive, stock=sys.version, targets=sorted(targets), groups=groups, rows=rows)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
