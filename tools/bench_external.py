"""Compare a portable release with this Python on installed third-party packages.

Use a matching Python version and user site for both interpreters. Each generated
driver prints the complete deterministic result. The parent checks stdout bytes
on every launch and times the whole subprocess, including imports and output.
"""
import argparse
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

CASES = {
    "markdown": r'''
import markdown
doc = "\n".join(f"## Part {i}\n\nA [link](/p/{i}) and **bold**.\n\n|x|y|\n|---|---|\n|{i}|{i*i}|\n" for i in range(180))
print(markdown.markdown(doc, extensions=["tables", "toc"]))
''',
    "yaml": r'''
import yaml
config = "".join(f"job_{i}:\n  tasks: [build, test, deploy]\n  timeout: {i}\n  enabled: true\n" for i in range(300))
print(yaml.safe_dump(yaml.safe_load(config)))
''',
    "jinja2": r'''
from jinja2 import Environment
page = Environment(autoescape=True).from_string(
    "{% for row in rows|sort(attribute='id') %}<li>{{ row.id }}: {{ row.title|upper }}</li>{% endfor %}")
print(page.render(rows=[dict(id=i % 113, title=f"rock & roll <{i}>") for i in range(12000)]))
''',
    "pygments": r'''
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import PythonLexer
src = "".join(f"def fn_{i}(items):\n    return [x * {i} for x in items if x > 0]\n" for i in range(420))
print(highlight(src, PythonLexer(), HtmlFormatter()))
''',
    "networkx": r'''
import networkx as nx
graph = nx.grid_2d_graph(38, 38)
for a, b in graph.edges:
    graph[a][b]["weight"] = (sum(a) * sum(b)) % 13 + 1
for i in range(24):
    print(sorted(nx.single_source_dijkstra_path_length(graph, (i, 0)).items()))
''',
    "dateutil": r'''
from dateutil.parser import parse
for i in range(2000):
    print(parse(f"April {i%28+1}, 2025 10:{i%60:02d} pm +0500").isoformat())
''',
    "packaging": r'''
from packaging.version import Version
from packaging.specifiers import SpecifierSet
bounds = SpecifierSet(">=1.5,!=2.0.*,<4")
versions = [Version(f"{i%5}.{i%21}.{i}rc1" if i%7 else f"2.1.{i}") for i in range(9000)]
print(sorted(bounds.filter(versions, prereleases=True)))
''',
    "mpmath": r'''
import mpmath as mp
mp.mp.dps = 45
for i in range(1, 550):
    print(mp.besselj(3, mp.mpf(i)/41))
''',
    "numpy": r'''
import numpy as np
x = np.linspace(-2, 3, 100000)
for i in range(80):
    x = np.sin(x) + 0.02 * x
print(x.tobytes().hex())
''',
}

# Keep the original panel comparable. Request these additional packages
# explicitly with --cases toml bs4 pycparser, or run everything with --all.
DEFAULT_CASES = tuple(CASES)
CASES.update({
    "toml": r'''
import toml
data = "".join(f'[hosts.node{i}]\nport = {3000+i}\ntags = ["east", "test"]\nactive = true\n' for i in range(400))
print(toml.dumps(toml.loads(data)))
''',
    "bs4": r'''
from bs4 import BeautifulSoup
doc = "".join(f'<article id="p{i}"><h2>Post {i}</h2><a href="/p/{i}">read &amp; reply</a></article>' for i in range(800))
soup = BeautifulSoup(doc, "html.parser")
for link in soup.select("article > a[href]"):
    print(link["href"], link.parent.h2.get_text(), link.get_text())
''',
    "pycparser": r'''
from pycparser import c_parser, c_generator
code = "".join(f"int step{i}(int n) {{ int s = 0; for (int k=0; k<n; k++) s += k * {i}; return s; }}\n" for i in range(180))
print(c_generator.CGenerator().visit(c_parser.CParser().parse(code)))
''',
})


def launch(command, script, env, expected=None):
    start = time.perf_counter()
    p = subprocess.run([*command, str(script)], env=env, capture_output=True, timeout=60)
    ms = (time.perf_counter() - start) * 1000
    if p.returncode:
        raise RuntimeError(f"{command} exited {p.returncode}: {p.stderr.decode(errors='replace')[-800:]}")
    if expected is not None and p.stdout != expected:
        offset = next((i for i, (a, b) in enumerate(zip(expected, p.stdout)) if a != b),
                      min(len(expected), len(p.stdout)))
        raise ValueError(f"{command} output differs at byte {offset}")
    return ms, p.stdout, p.stderr.decode(errors="replace")


def wait_for_worker(cache):
    exited = time.monotonic()
    deadline = exited + 60
    while any(cache.rglob("feedback")) and not any(cache.rglob("ready")):
        if time.monotonic() >= deadline:
            raise TimeoutError("compiler did not finish in 60s")
        time.sleep(0.05)
    return time.monotonic() - exited, any(cache.rglob("ready"))


def compare_first(name, reference, launcher, pairs, root, *, compiler_times=False):
    """Compare fresh launches against an older release or stock Python."""
    script = root / f"{name}_run.py"
    script.write_text(CASES[name], encoding="utf-8")
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0")
    env.pop("PYTHONPATH", None)
    stock = [sys.executable]
    _, expected, _ = launch(stock, script, env)
    commands = (stock if reference is None else [str(reference), "run"], [str(launcher), "run"])
    times = [[], []]
    compiler = [[], []]
    if compiler_times:
        for command in commands:
            command.append("--stats")
    wins = 0
    for i in range(pairs):
        for side in (i % 2, 1 - i % 2):
            cache = root / f"{name}-{i}-{side}"
            env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
            elapsed, _, stderr = launch(commands[side], script, env, expected)
            times[side].append(elapsed)
            wait_for_worker(cache)
            if compiler_times:
                line = next((s for s in stderr.splitlines() if s.startswith("[recompyler] mode=cold ")), None)
                if line is None:
                    raise RuntimeError(f"expected cold launch, got {stderr[-500:]}")
                # A launch with no compiler work omits the compile field.
                value = next((s[8:] for s in line.split() if s.startswith("compile=")), "0ms")
                compiler[side].append(float(value.removesuffix("ms")))
        wins += times[0][-1] > times[1][-1]
    before, after = map(statistics.median, times)
    detail = ""
    if compiler_times:
        old_ms, new_ms = map(statistics.median, compiler)
        detail = f" {old_ms:9.2f} {new_ms:9.2f}"
    print(f"{name:12} {before:9.2f} {after:9.2f} {before / after:6.3f}x {wins:2}/{pairs}{detail}", flush=True)
    return before / after


def benchmark(name, launcher, pairs, root):
    script = root / f"{name}_run.py"
    script.write_text(CASES[name], encoding="utf-8")
    cache = root / name
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0", RECOMPYLER_LIBRARY_CACHE=str(cache))
    env.pop("PYTHONPATH", None)
    stock = [sys.executable]
    native = [str(launcher), "run"]
    _, expected, _ = launch(stock, script, env)
    cold = launch(native, script, env, expected)[0]
    wait, published = wait_for_worker(cache)
    _, _, stats = launch([*native, "--stats"], script, env, expected)
    mode = next((word[5:] for word in stats.split() if word.startswith("mode=")), "unknown")
    if mode == "unknown" or (mode == "cold" and (published or any(cache.rglob("feedback")))):
        raise RuntimeError(f"unstable cache state: {stats}")
    times = [[], []]
    wins = 0
    for i in range(pairs):
        for side in (i % 2, 1 - i % 2):
            times[side].append(launch(native if side else stock, script, env, expected)[0])
        wins += times[0][-1] > times[1][-1]
    base, repeat = map(statistics.median, times)
    ready = f"{wait:.1f}s" if published else "-"
    print(f"{name:12} {base:8.2f} {cold:8.2f} {repeat:8.2f} {base / repeat:6.3f}x "
          f"{wins:2}/{pairs} {ready:>6} {mode}", flush=True)
    return base / repeat


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cold-against", type=Path, metavar="OLD_EXE",
                      help="compare two releases on fresh caches for every pair")
    mode.add_argument("--cold-stock", action="store_true",
                      help="compare fresh launches with stock Python for every pair")
    parser.add_argument("--compiler-times", action="store_true",
                        help="with --cold-against, also report median compiler ms using --stats")
    parser.add_argument("--pairs", type=int, default=8)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--cases", nargs="+", choices=CASES, default=DEFAULT_CASES)
    group.add_argument("--all", action="store_true", help="also run toml, bs4 and pycparser")
    args = parser.parse_args()
    if args.all:
        args.cases = list(CASES)
    if args.compiler_times and not args.cold_against:
        parser.error("--compiler-times requires --cold-against")
    if args.pairs < 1 or len(set(args.cases)) != len(args.cases):
        parser.error("supply a positive pair count and distinct cases")
    policy = os.environ.get("RECOMPYLER_DEPENDENCIES", "auto")
    cold = args.cold_against is not None or args.cold_stock
    reference = args.cold_against.resolve() if args.cold_against else None
    if cold:
        print(f"{reference or sys.executable} vs {args.launcher}, dependencies={policy}")
        label = "Stock" if args.cold_stock else "Old"
        extra = "  Old comp  New comp" if args.compiler_times else ""
        print(f"Case         {label:>9}       New   Ratio  Wins{extra}")
    else:
        print(f"Python {sys.version.split()[0]} vs {args.launcher}, dependencies={policy}")
        print("Case            Stock    First   Repeat   Ratio  Wins   Wait Mode")
    results = []
    with tempfile.TemporaryDirectory(prefix="rp-ext-") as tmp:
        for name in args.cases:
            try:
                if cold:
                    results.append(compare_first(name, reference, args.launcher.resolve(),
                                                 args.pairs, Path(tmp), compiler_times=args.compiler_times))
                else:
                    results.append(benchmark(name, args.launcher.resolve(), args.pairs, Path(tmp)))
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
                print(f"{name} FAILED: {error}", flush=True)
    if len(results) != len(args.cases):
        raise SystemExit(1)
    label = "First" if cold else "Repeat"
    print(f"{label} geomean {statistics.geometric_mean(results):.3f}x")


if __name__ == "__main__":
    main()
