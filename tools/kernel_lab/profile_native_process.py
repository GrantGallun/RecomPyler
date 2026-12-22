"""Time a trusted deterministic Windows script through process exit.

Run with stock Python. Every round starts with empty compiler caches. The
cached launch uses the first one's cache after any trainers exit. Optionally
compare a separate cache seeded with just the shared stencil recipes.
Use a script that can run repeatedly in an empty temporary working directory.
"""
import argparse
import ctypes
from hashlib import file_digest
import itertools
import json
from pathlib import Path
from shutil import copyfile
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from time import perf_counter_ns, sleep


class Accounting(ctypes.Structure):
    _fields_ = [
        ("user", ctypes.c_int64), ("kernel", ctypes.c_int64),
        ("period_user", ctypes.c_int64), ("period_kernel", ctypes.c_int64),
        ("faults", ctypes.c_uint32), ("total", ctypes.c_uint32),
        ("active", ctypes.c_uint32), ("terminated", ctypes.c_uint32),
    ]


class ProcessTree:
    """Account for detached trainers without changing process priorities or limits."""

    def __init__(self):
        self.api = api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.restype = api.GetCurrentProcess.restype = ctypes.c_void_p
        self.job = ctypes.c_void_p(api.CreateJobObjectW(None, None))
        if not self.job or not api.AssignProcessToJobObject(self.job, ctypes.c_void_p(api.GetCurrentProcess())):
            raise ctypes.WinError(ctypes.get_last_error())

    def wait(self, start):
        stats = Accounting()
        while True:
            if not self.api.QueryInformationJobObject(self.job, 1, ctypes.byref(stats), ctypes.sizeof(stats), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if stats.active == 1:  # Only this driver remains.
                return (perf_counter_ns() - start) / 1e6
            if perf_counter_ns() - start > 90_000_000_000:
                raise TimeoutError("descendants still running after 90 seconds")
            sleep(0.01)


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def observe(tree, command, env, work):
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        start = perf_counter_ns()
        result = subprocess.run(command, env=env, cwd=work, stdin=subprocess.DEVNULL,
                                stdout=stdout, stderr=stderr, timeout=90)
        end = perf_counter_ns()
        tail = tree.wait(end)
        stdout.seek(0)
        stderr.seek(0)
        if result.returncode:
            raise RuntimeError(f"{command[0]} exited {result.returncode}, stderr {stderr.read(500)!r}")
        files = {str(p.relative_to(work)): digest(p) for p in work.rglob("*") if p.is_file()}
        return {"process_ms": (end - start) / 1e6, "tail_ms": tail,
                "stdout": file_digest(stdout, "sha256").hexdigest(),
                "stderr": file_digest(stderr, "sha256").hexdigest(), "files": files}


def copy_recipes(source, target):
    """Seed a private control before either repeat can modify its cache."""
    root = Path(source["RECOMPYLER_LIBRARY_CACHE"])
    destination = Path(target["RECOMPYLER_LIBRARY_CACHE"])
    count = 0
    for path in root.glob("shared-stencils-*/*/*.rps"):
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"Unexpected recipe path {path}")
        copy = destination / path.relative_to(root)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copyfile(path, copy)
        count += 1
    return count


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from verify_native_release import environment

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--recipes-only", action="store_true",
                        help="also time a repeat with shared recipes but no trained pack or script cache")
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("script", type=Path)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if sys.platform != "win32" or args.rounds < 1:
        parser.error("use Windows and a positive round count")
    if args.output.exists():
        parser.error("choose a new output file")
    launcher = args.launcher.resolve(strict=True)
    script = args.script.resolve(strict=True)
    commands = {"stock": [sys.executable], "bundled": [launcher.parent / "runtime/python.exe"],
                "cold": [launcher, "run", "--native"] if args.native else [launcher]}
    orders = itertools.cycle(itertools.permutations(commands))
    tree = ProcessTree()
    rows = []
    for index in range(args.rounds):
        with TemporaryDirectory() as folder:
            row = {}
            work = Path(folder) / "work"
            for lane in next(orders):
                env = environment(Path(folder) / lane)
                phases = (lane,)
                if lane == "cold":
                    phases = ("cold", "cached")
                    if args.recipes_only:
                        phases = ("cold", "recipes", "cached") if index % 2 else ("cold", "cached", "recipes")
                        recipes = environment(Path(folder) / "recipes")
                for phase in phases:
                    work.mkdir()
                    current = recipes if phase == "recipes" else env
                    row[phase] = observe(tree, [*commands[lane], script, *args.args], current, work)
                    if phase == "cold" and args.recipes_only:
                        row[phase]["recipes_copied"] = copy_recipes(env, recipes)
                    # Preserve outputs until the comparison and use the same
                    # empty working path on every launch in this round.
                    work.rename(Path(folder) / ("output-" + phase))
            for phase, sample in row.items():
                for field in ("stdout", "stderr", "files"):
                    if sample[field] != row["stock"][field]:
                        raise RuntimeError(f"round {len(rows) + 1} {phase} differs from stock on {field}")
            rows.append(row)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({"launcher": str(launcher), "python": sys.executable, "native": args.native,
                   "script": str(script), "source_sha256": digest(script),
                   "args": args.args, "samples": rows}, stream, indent=2)
    stock = median(r["stock"]["process_ms"] for r in rows)
    if args.recipes_only:
        print("Shared recipes copied per round", [row["cold"]["recipes_copied"] for row in rows])
    for phase in ("stock", "bundled", "cold", "cached", "recipes"):
        if phase not in rows[0]:
            continue
        elapsed = median(r[phase]["process_ms"] for r in rows)
        tail = median(r[phase]["tail_ms"] for r in rows)
        print(f"{phase:8} {elapsed:8.2f} ms  {stock / elapsed:.3f}x  post-exit wait {tail:.2f} ms")


if __name__ == "__main__":
    main()
