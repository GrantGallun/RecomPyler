"""Build a standalone portable Windows release bundle for RecomPyler.

Packages:
- Patched PGO CPython 3.14 runtime (`runtime/python.exe`, `python314.dll`, stdlib `Lib/`, `.pyd` extensions)
- Prebuilt `_recompyler_fork.cp314-win_amd64.pyd` + `recompyler` package in `runtime/Lib/site-packages/`
- Optional bundled `llvmlite` & `numpy` (enabled by default when present) for offline Tier-1/Tier-2/NumPy fusion
- Native C drop-in launcher `recompyler.exe` (compiled via MSVC) + `recompyler.cmd` / `python-rp.cmd`
- Examples (`examples/workload.py`), benchmark suite (`tools/bench_suite.py`), and `README.md`
- Compressed `.zip` archive in `dist/` and automated clean-environment smoke verification.

Usage:
    python tools/build_release.py [--minimal] [--no-zip] [--out-dir dist]
"""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FORK = ROOT.parent / "cpython-rp-pgo"

LAUNCHER_C = r"""
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#define Py_NO_LINK_LIB
#include <Python.h>
#include "startup_modules.h"
#include <windows.h>
#include <wchar.h>
#include <stdio.h>
#include <stdlib.h>
#include "native_run.h"

typedef int (*PyMainFn)(int, wchar_t **);

int wmain(int argc, wchar_t **argv) {
    if (rc_native_run(argc, argv, 0)) return fflush(stdout) == 0 && !ferror(stdout) ? 0 : 1;
    wchar_t exe_path[MAX_PATH * 4];
    DWORD n = GetModuleFileNameW(NULL, exe_path, MAX_PATH * 4);
    if (n == 0 || n >= MAX_PATH * 4) return 2;
    wchar_t *slash = wcsrchr(exe_path, L'\\');
    if (!slash) return 2;
    *slash = L'\0';

    wchar_t runtime_dir[MAX_PATH * 4];
    wchar_t py_exe[MAX_PATH * 4];
    wchar_t py_dll[MAX_PATH * 4];
    wchar_t entry_py[MAX_PATH * 4];
    _snwprintf(runtime_dir, MAX_PATH * 4, L"%s\\runtime", exe_path);
    _snwprintf(py_exe, MAX_PATH * 4, L"%s\\runtime\\python.exe", exe_path);
    _snwprintf(py_dll, MAX_PATH * 4, L"%s\\runtime\\python314.dll", exe_path);
    _snwprintf(entry_py, MAX_PATH * 4, L"%s\\runtime\\Lib\\site-packages\\__pycache__\\_recompyler_entry.cpython-314.pyc", exe_path);
    if (GetFileAttributesW(entry_py) == INVALID_FILE_ATTRIBUTES) {
        _snwprintf(entry_py, MAX_PATH * 4, L"%s\\runtime\\Lib\\site-packages\\_recompyler_entry.py", exe_path);
    }

    SetEnvironmentVariableW(L"PYTHON_JIT", L"0");
    SetEnvironmentVariableW(L"PYTHONHOME", runtime_dir);
    SetDllDirectoryW(runtime_dir);

    HMODULE hpy = LoadLibraryExW(py_dll, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!hpy) {
        fwprintf(stderr, L"recompyler: failed to load %s (error %lu)\n", py_dll, GetLastError());
        return 2;
    }
    PyMainFn py_main = (PyMainFn)GetProcAddress(hpy, "Py_Main");
    if (!py_main) {
        fwprintf(stderr, L"recompyler: Py_Main not found in %s\n", py_dll);
        return 2;
    }

    /* Import compiled startup modules directly from the executable. Leave
       custom module lookup and non-default optimization levels untouched. */
    const struct _frozen **frozen =
        (const struct _frozen **)GetProcAddress(hpy, "PyImport_FrozenModules");
    if (frozen && !*frozen && !GetEnvironmentVariableW(L"PYTHONPATH", NULL, 0)
            && !GetEnvironmentVariableW(L"PYTHONOPTIMIZE", NULL, 0)) {
        *frozen = startup_modules;
    }

    int new_argc = argc + 1;
    wchar_t **new_argv = (wchar_t **)malloc((size_t)(new_argc + 1) * sizeof(wchar_t *));
    if (!new_argv) return 2;
    new_argv[0] = py_exe;
    new_argv[1] = entry_py;
    for (int i = 1; i < argc; i++) new_argv[i + 1] = argv[i];
    new_argv[new_argc] = NULL;

    int rc = py_main(new_argc, new_argv);
    free(new_argv);
    return rc;
}
"""

ENTRY_PY = """\
\"\"\"Zero-overhead CLI fast path for the standalone RecomPyler launcher.\"\"\"
import os
import sys

_SUBCOMMANDS = frozenset(("run", "session", "tune", "profile", "compile", "map", "benchmark", "doctor", "cache"))
_FAST_FLAGS = frozenset(("--jit", "--no-jit", "--fast", "--strict-np-reduce", "--stats", "--native"))


def _fast_main():
    args = sys.argv[1:]
    if args and not args[0].startswith("-") and args[0] not in _SUBCOMMANDS and os.path.isfile(args[0]):
        args = ["run", *args]
    if len(args) >= 2 and args[0] == "run":
        jit_mode = "auto"
        show_stats = False
        fast_mode = False
        native = os.environ.get("RECOMPYLER_NATIVE_RUN") == "1"
        strict_np = False
        idx = 1
        while idx < len(args) and args[idx] in _FAST_FLAGS:
            fl = args[idx]
            if fl == "--jit":
                jit_mode = "eager"
            elif fl == "--no-jit":
                jit_mode = "off"
            elif fl == "--fast":
                fast_mode = True
            elif fl == "--strict-np-reduce":
                strict_np = True
            elif fl == "--stats":
                show_stats = True
            elif fl == "--native":
                native = True
            idx += 1
        if idx < len(args) and not args[idx].startswith("-") and os.path.isfile(args[idx]):
            if fast_mode:
                os.environ["RECOMPYLER_FAST"] = "1"
            if strict_np:
                os.environ["RECOMPYLER_STRICT_NP_REDUCE"] = "1"
            from _recompyler_adapter import adapter
            from _recompyler_run import run
            if (native and jit_mode == "auto" and not fast_mode and not strict_np
                    and not os.environ.get("PYTHONPATH")
                    and os.environ.get("RECOMPYLER_STENCIL_CACHE") != "0"
                    and adapter.plan_pending()):
                try:
                    from _native_run import prepare
                    prepared = prepare(adapter, args[idx], bytes.fromhex("@NATIVE_ABI@"))
                except Exception:
                    prepared = False
                if show_stats:
                    print("[recompyler] native_plan=" + ("saved" if prepared else "unavailable"), file=sys.stderr)
                if prepared and adapter.launch_prepared():
                    return 0
            report = None
            if (jit_mode != "off" and os.environ.get("RECOMPYLER_ARRAY_LOOPS") == "1"
                    and os.environ.get("RECOMPYLER_IMPORT_PACK") != "0"):
                import _imp
                if _imp.is_frozen("_recompyler_imports"):
                    from _recompyler_imports import install, report
                    install()
            result = run(adapter, args[idx], args[idx + 1:], None, jit=jit_mode, stats=show_stats)
            if show_stats and report is not None:
                report()
            return result
    from recompyler.__main__ import main
    return main()


raise SystemExit(_fast_main())
"""


def _read_version():
    sys.path.insert(0, str(ROOT / "src"))
    from recompyler import __version__
    return __version__


def _find_vcvars():
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Auxiliary\Build\vcvars64.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"),
        Path(r"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def _native_abi():
    digest = sha256(b"recompyler-native-run-v2")
    sources = [ROOT / "tools" / name for name in
               ("build_release.py", "_native_run.py", "native_run.h", "native_simd.h", "native_float.cpp")]
    sources.extend(ROOT / "src/recompyler" / name for name in
                   ("_instruction_stream.py", "_storage.py", "_element_graph.py"))
    sources.extend(sorted((ROOT / "src/recompyler").glob("_stencil*.py")))
    sources.extend(sorted((ROOT / "src/recompyler/ir").glob("_typed_stencil*.h")))
    for path in sources:
        digest.update(sha256(path.read_bytes().replace(b"\r\n", b"\n")).digest())
    return digest.digest()


def _compile_launcher(out_exe: Path, fork_dir: Path):
    vcvars = _find_vcvars()
    if vcvars is None:
        print("  [warn] MSVC vcvars64.bat not found; skipping native recompyler.exe (recompyler.cmd still created)")
        return False
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([
            str(fork_dir / "PCbuild/amd64/python.exe"), "-I", "-S",
            str(ROOT / "tools/freeze_launcher.py"), str(out_exe.parent / "runtime/Lib"),
            str(Path(tmp) / "startup_modules.h"),
        ], check=True)
        src = Path(tmp) / "recompyler_launcher.c"
        (Path(tmp) / "native_abi.h").write_text(
            "static const unsigned char rc_native_abi[32] = {" +
            ",".join(map(str, _native_abi())) + "};\n", encoding="ascii")
        src.write_text(LAUNCHER_C, encoding="utf-8")
        manifest = Path(tmp) / "launcher.manifest"
        manifest.write_text(
            '<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">'
            '<application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>'
            '<longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>'
            '</windowsSettings></application></assembly>', encoding="utf-8",
        )
        cmd = (f'call "{vcvars}" >nul && cl.exe /nologo /O2 /MT /std:c++17 '
               f'"{ROOT / "tools/native_float.cpp"}" '
               f'/I"{fork_dir / "Include"}" /I"{fork_dir / "PC"}" "{src}" /Fe:"{out_exe}" '
               f'/I"{ROOT / "tools"}" /I"{ROOT / "src/recompyler/ir"}" /I"{tmp}" '
               f'/link bcrypt.lib /SUBSYSTEM:CONSOLE /MANIFEST:EMBED /MANIFESTINPUT:"{manifest}"')
        res = subprocess.run(f'cmd.exe /d /s /c "{cmd}"', shell=True, cwd=tmp, capture_output=True, text=True)
        if res.returncode != 0:
            print(f"  [warn] cl.exe failed ({res.returncode}): {res.stdout}\n{res.stderr}")
            return False
    return out_exe.is_file()


def _copy_pkg_from_site(pkg_name: str, dest_site: Path, py_exe: Path):
    res = subprocess.run(
        [str(py_exe), "-c", f"import {pkg_name}, pathlib; print(pathlib.Path({pkg_name}.__file__).parent)"],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        return False
    pkg_dir = Path(res.stdout.strip())
    if not pkg_dir.is_dir():
        return False
    target = dest_site / pkg_dir.name
    shutil.copytree(
        pkg_dir, target,
        # numpy.testing is a public module used by downstream programs.
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "tests"),
    )
    # Also copy companion `.libs` directory if present (e.g. numpy.libs on Windows!)
    libs_dir = pkg_dir.parent / f"{pkg_dir.name}.libs"
    if libs_dir.is_dir():
        shutil.copytree(libs_dir, dest_site / libs_dir.name)
    # Copy dist-info metadata if present
    for di in pkg_dir.parent.glob(f"{pkg_dir.name}-*.dist-info"):
        shutil.copytree(di, dest_site / di.name)
    return True


def _check_warm_cache(runtime_dir, env):
    # Cold stencils can pass even when signature validation prevents every
    # warm entry from being published. Check the packaged adapter directly.
    subprocess.run([str((runtime_dir / "python.exe").resolve()), "-B", "-s", "-c",
                    "from recompyler.ir import typed_loader\n"
                    "if typed_loader._runtime() is None:\n"
                    "    raise SystemExit('portable warm cache unavailable')"],
                   cwd=runtime_dir, env={**env, "PYTHON_JIT": "0"}, check=True, timeout=30)


def build_release(fork_dir: Path, out_dir: Path, *, minimal=False, make_zip=True):
    version = _read_version()
    pcbuild = fork_dir / "PCbuild" / "amd64"
    py_exe = pcbuild / "python.exe"
    if not py_exe.is_file():
        raise FileNotFoundError(f"Patched CPython fork not found at {py_exe}")

    # 1. Ensure _recompyler_fork extension is freshly built against the PGO fork
    print("[1/6] Ensuring _recompyler_fork native adapter is up to date...")
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHON_JIT="0")
    subprocess.run([str(py_exe), str(ROOT / "tools" / "build_ir_fork_entry.py"),
                    "--portable-guards"], cwd=ROOT, env=env, check=True)
    pyd_src = ROOT / ".cache" / "ir-fork-entry" / "lib" / "_recompyler_fork.cp314-win_amd64.pyd"
    stamp_src = pyd_src.with_name(pyd_src.name + ".stamp")
    if not pyd_src.is_file():
        raise FileNotFoundError(f"Built adapter not found at {pyd_src}")

    bundle_name = f"recompyler-{version}-win-amd64"
    bundle_dir = out_dir / bundle_name
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    runtime_dir = bundle_dir / "runtime"
    dlls_dir = runtime_dir / "DLLs"
    site_dir = runtime_dir / "Lib" / "site-packages"
    dlls_dir.mkdir(parents=True)

    # 2. Copy patched CPython 3.14 runtime binaries & stdlib
    print(f"[2/6] Copying patched CPython 3.14 runtime into {runtime_dir}...")
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python314.dll",
                 "vcruntime140.dll", "vcruntime140_1.dll", "libffi-8.dll",
                 "zlib1.dll", "sqlite3.dll", "libcrypto-3.dll", "libssl-3.dll"):
        src = pcbuild / name
        if src.is_file():
            shutil.copy2(src, runtime_dir / name)

    for ext in pcbuild.glob("*.pyd"):
        if not ext.name.startswith("_test"):
            shutil.copy2(ext, dlls_dir / ext.name)

    shutil.copytree(
        fork_dir / "Lib",
        runtime_dir / "Lib",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "*.pyo", "test", "idlelib", "tkinter",
            "turtledemo", "ensurepip", "venv",
        ),
    )
    site_dir.mkdir(parents=True, exist_ok=True)

    # 3. Copy RecomPyler package & prebuilt native adapter into site-packages
    print("[3/6] Installing RecomPyler and native adapter into bundled site-packages...")
    shutil.copytree(
        ROOT / "src" / "recompyler",
        site_dir / "recompyler",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.obj", "*.lib", "*.exp"),
    )
    shutil.copy2(ROOT / "src" / "_recompyler_adapter.py", site_dir / "_recompyler_adapter.py")
    shutil.copy2(ROOT / "src" / "_recompyler_run.py", site_dir / "_recompyler_run.py")
    shutil.copy2(ROOT / "tools/_native_run.py", site_dir / "_native_run.py")
    (site_dir / "_recompyler_entry.py").write_text(
        ENTRY_PY.replace("@NATIVE_ABI@", _native_abi().hex()), encoding="utf-8")
    shutil.copy2(pyd_src, site_dir / pyd_src.name)
    if stamp_src.is_file():
        shutil.copy2(stamp_src, site_dir / stamp_src.name)

    # ZIP timestamps have two-second precision. Some extractors replace
    # them entirely. Validate the compiler and its cold dependencies by
    # content so relocation does not cause a full recompile on first use.
    lib = runtime_dir / "Lib"
    subprocess.run(
        [str(py_exe), "-I", "-m", "compileall", "-q", "-f",
         "--invalidation-mode", "checked-hash", "-s", str(lib),
         *(str(lib / f"{name}.py") for name in ("opcode", "_opcode_metadata", "struct", "types")),
         str(site_dir / "_recompyler_entry.py"),
         str(site_dir / "_recompyler_adapter.py"),
         str(site_dir / "_recompyler_run.py"),
         str(site_dir / "_native_run.py"),
         str(site_dir / "recompyler")],
        check=True,
    )

    # copytree includes the developer's optional extensions. Override the
    # two tied to the interpreter signature without changing the checkout.
    for name in ("_heap", "_flat_native"):
        guard = pyd_src.parent / "recompyler" / (name + ".cp314-win_amd64.pyd")
        shutil.copy2(guard, site_dir / "recompyler" / guard.name)
    subprocess.run([str(runtime_dir / "python.exe"), "-I", "-B", "-c",
                    "from recompyler import _heap, _flat_native\n"
                    "assert _heap._canonical_builtin('len') is len\n"
                    "assert _heap._canonical_builtin('float') is float"], check=True)

    if not minimal:
        for pkg in ("llvmlite", "numpy"):
            if _copy_pkg_from_site(pkg, site_dir, py_exe):
                print(f"      bundled optional package: {pkg}")

    # 4. Build native launcher + batch helpers + docs/examples
    print("[4/6] Building native recompyler.exe launcher and docs...")
    has_exe = _compile_launcher(bundle_dir / "recompyler.exe", fork_dir)
    (bundle_dir / "recompyler.cmd").write_text(
        '@echo off\r\n'
        'setlocal\r\n'
        'set "PYTHON_JIT=0"\r\n'
        'set "PYTHONHOME=%~dp0runtime"\r\n'
        '"%~dp0runtime\\python.exe" "%~dp0runtime\\Lib\\site-packages\\_recompyler_entry.py" %*\r\n',
        encoding="utf-8",
    )
    (bundle_dir / "python-rp.cmd").write_text(
        '@echo off\r\n'
        'setlocal\r\n'
        'set "PYTHON_JIT=0"\r\n'
        'set "PYTHONHOME=%~dp0runtime"\r\n'
        '"%~dp0runtime\\python.exe" %*\r\n',
        encoding="utf-8",
    )
    shutil.copy2(ROOT / "README.md", bundle_dir / "README.md")
    (bundle_dir / "docs").mkdir(exist_ok=True)
    for guide in ("NATIVE-RUN-2026-12-14.md", "STANDALONE-2026-12-14.md"):
        shutil.copy2(ROOT / "docs" / guide, bundle_dir / "docs" / guide)
    ex_dir = bundle_dir / "examples"
    ex_dir.mkdir(exist_ok=True)
    for ex_name in ("workload.py", "sum.py", "prime_sieve.py", "linked_checksum.py",
                    "integral.py", "sparse_counts.py", "graph_walk.py", "particle.py", "particle_cloud.py",
                    "particle_batch.py", "squared_error.py", "deviations.py", "text_scan.py"):
        src_ex = ROOT / "examples" / ex_name
        if src_ex.is_file():
            shutil.copy2(src_ex, ex_dir / ex_name)
    if (ROOT / "tools" / "bench_suite.py").is_file():
        shutil.copy2(ROOT / "tools" / "bench_suite.py", ex_dir / "bench_suite.py")

    # 5. Clean-environment end-to-end smoke test of the standalone bundle!
    print("[5/6] Verifying standalone bundle in clean environment (no PYTHONPATH)...")
    launcher = bundle_dir / ("recompyler.exe" if has_exe else "recompyler.cmd")
    clean_env = {
        k: v for k, v in os.environ.items()
        if k.upper() not in ("PYTHONPATH", "PYTHONHOME", "PYTHONOPTIMIZE",
                             "RECOMPYLER_LIBRARY_CACHE", "RECOMPYLER_CACHE", "RECOMPYLER_NATIVE_RUN",
                             "RECOMPYLER_STENCIL_CACHE")
    }
    clean_env["PYTHONNOUSERSITE"] = "1"
    _check_warm_cache(runtime_dir, clean_env)
    with tempfile.TemporaryDirectory() as tmp:
        clean_env["RECOMPYLER_LIBRARY_CACHE"] = str(Path(tmp) / "cache")
        doc = subprocess.run([str(launcher), "doctor"], env=clean_env, capture_output=True, text=True, check=True)
        print("      --- recompyler doctor ---")
        for line in doc.stdout.splitlines():
            print("     ", line)

        smoke = Path(tmp) / "smoke.py"
        smoke.write_text(
            "import array, math\n"
            "def f_gen(a, t):\n"
            "    return sum(x * x for x in a if x > t)\n"
            "arr = array.array('d', [math.sin(i * 0.01) * 5.0 for i in range(5000)])\n"
            "print(f'{f_gen(arr, 1.0):.6f}')\n",
            encoding="utf-8",
        )
        r1 = subprocess.run([str(launcher), "run", "--stats", str(smoke)], env=clean_env, capture_output=True, text=True, check=True)
        print("      smoke run stdout:", r1.stdout.strip())
        print("      smoke run stderr:", r1.stderr.strip())
        assert "stencils=1(f_gen)" in r1.stderr, f"expected stencil hit, got: {r1.stderr}"

        # The packaged runtime must resolve module names and forward stdin.
        formatted = subprocess.run([launcher.resolve(), "run", "--stats", "-m", "json.tool", "--compact"],
                                   env=clean_env, cwd=tmp, input=b'{"answer": 42}',
                                   capture_output=True, check=True, timeout=30)
        assert formatted.stdout.strip() == b'{"answer":42}', formatted
        print("      module launch OK")

        # Shorthand `recompyler smoke.py`
        r2 = subprocess.run([str(launcher), str(smoke)], env=clean_env, capture_output=True, text=True, check=True)
        assert r2.stdout == r1.stdout, "shorthand output mismatch"
        session = subprocess.run([str(launcher), "session", "--jobs", "-", str(smoke)],
                                 input="[]\n[]\n", env=clean_env, capture_output=True,
                                 text=True, check=True, timeout=30)
        assert session.stdout == r1.stdout * 2, "session output mismatch"
        if has_exe:
            # An isolated copy cannot load the bundled interpreter. Require
            # an actual warm hit, including growth of both private lists.
            numeric = Path(tmp) / "numeric.py"
            numeric.write_bytes((ROOT / "examples/prime_sieve.py").read_bytes() +
                                b"\nimport sys\nprint(main(int(sys.argv[1])))\n")
            isolated = Path(tmp) / "only-launcher.exe"
            shutil.copy2(launcher, isolated)
            for program, size, expected in ((launcher, "10", "17"), (isolated, "1000000", "37550402023")):
                proc = subprocess.run([program, "run", "--native", "--stats", numeric, size],
                                      env=clean_env, capture_output=True, text=True, timeout=30)
                assert proc.returncode == 0 and proc.stdout.strip() == expected, proc.stderr
                if program == isolated:
                    assert "mode=native-run" in proc.stderr, proc.stderr
            particles = ROOT / "examples/particle_batch.py"
            particle_args = ["2049", "3", "0.01"]
            expected = subprocess.check_output([sys.executable, particles, *particle_args],
                                               env=clean_env, text=True, timeout=30)
            for program, simd in ((launcher, "0"), (isolated, "1")):
                proc = subprocess.run([program, "run", "--native", "--stats", particles, *particle_args],
                                      env=dict(clean_env, RECOMPYLER_STENCIL_SIMD=simd),
                                      capture_output=True, text=True, timeout=30)
                assert proc.returncode == 0 and proc.stdout == expected, proc.stderr
                assert ("simd_loops=0 " if simd == "0" else "simd_loops=4 ") in proc.stderr, proc.stderr
            print("      native-run: isolated launcher passed, including SIMD and ordered sum")
        # A background python.exe can publish a pack beyond MAX_PATH. The
        # foreground launcher must see it on hosts that support long paths.
        if has_exe:
            check = Path(tmp) / "check_imports.py"
            check.write_text(
                "import os, sys, encodings.utf_8, encodings.utf_8_sig, _recompyler_run as runner\n"
                "assert os.path.isfile(runner.__file__) and os.path.isfile(runner._WORKER)\n"
                "assert '日本'.encode('shift_jis').decode('shift_jis') == '日本'\n"
                "assert os.path.isfile(encodings.__file__)\n"
                "assert os.path.dirname(encodings.__file__) in encodings.__path__\n"
                "from recompyler._instruction_stream import opcode as decoder\n"
                "import opcode\n"
                "assert (decoder is opcode) == (sys.argv[1] == 'disk')\n"
                "for key, value in vars(decoder).items():\n"
                "    if not key.startswith('__'): assert value == getattr(opcode, key), key\n"
                "for mod in (runner, encodings, encodings.utf_8, encodings.utf_8_sig):\n"
                "    assert (mod.__spec__.origin == 'frozen') == (sys.argv[1] == 'embedded')\n",
                encoding="utf-8",
            )
            for mode, env in (("embedded", clean_env), ("disk", dict(clean_env, PYTHONPATH=tmp))):
                subprocess.run([str(launcher), str(check), mode], env=env, check=True, timeout=30)
            if (site_dir / "numpy").is_dir():
                check.write_text(
                    "import numpy as np, sys, os\n"
                    "assert os.path.isfile(np.version.__file__)\n"
                    "assert np.arange(5).sum() == 10\n"
                    "np.testing.assert_array_equal(np.arange(3), [0, 1, 2])\n"
                    "print(np.__version__)\n", encoding="utf-8")
                for enabled in ("0", "1"):
                    settings = dict(clean_env, RECOMPYLER_ARRAY_LOOPS="1",
                                    RECOMPYLER_IMPORT_PACK=enabled, PYTHONDONTWRITEBYTECODE="1")
                    result = subprocess.run([str(launcher), "run", "--stats", str(check)],
                                            env=settings, capture_output=True, text=True,
                                            check=True, timeout=30)
                    if enabled == "1":
                        assert "numpy_imports=" in result.stderr and "numpy_imports=0" not in result.stderr
                        assert result.stdout == baseline
                    else:
                        assert "import_pack=" not in result.stderr
                        baseline = result.stdout
            probe = Path(tmp) / "read_cache.py"
            probe.write_text("import os, sys\nprint(os.path.getsize(sys.argv[1]))\n", encoding="utf-8")
            long_file = Path(tmp) / ("cache" * 24) / ("entry" * 24) / "pack"
            try:
                long_file.parent.mkdir(parents=True)
                long_file.write_bytes(b"ok")
            except OSError as error:
                if error.winerror not in (3, 206):
                    raise
            else:
                read = subprocess.run([str(launcher), str(probe), str(long_file)], env=clean_env,
                                      capture_output=True, text=True, check=True)
                assert read.stdout.strip() == "2", "launcher could not read the long cache path"
        # Workers remove their feedback files after releasing the cache lease.
        # Let both smoke invocations finish before Windows removes their cache.
        cache = Path(clean_env["RECOMPYLER_LIBRARY_CACHE"])
        deadline = time.monotonic() + 45
        while any(cache.rglob("feedback")):
            if time.monotonic() >= deadline:
                raise TimeoutError("smoke-test cache worker did not finish")
            time.sleep(0.05)

    # 6. Optional zip archive
    zip_path = None
    if make_zip:
        print("[6/6] Packaging portable zip archive...")
        zip_path = out_dir / f"{bundle_name}.zip"
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for item in sorted(bundle_dir.rglob("*")):
                if item.is_file():
                    zf.write(item, item.relative_to(out_dir))
        size_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"      created {zip_path} ({size_mb:.1f} MiB)")
    else:
        print("[6/6] Skipping zip (--no-zip).")

    print(f"Release ready: {bundle_dir}")
    return bundle_dir, zip_path


def main():
    p = argparse.ArgumentParser(description="Build standalone portable Windows release for RecomPyler.")
    p.add_argument("--fork-dir", type=Path, default=DEFAULT_FORK)
    p.add_argument("--out-dir", type=Path, default=ROOT / "dist")
    p.add_argument("--minimal", action="store_true", help="skip bundling optional llvmlite/numpy packages")
    p.add_argument("--no-zip", action="store_true", help="skip creating .zip archive")
    args = p.parse_args()
    build_release(args.fork_dir.resolve(), args.out_dir.resolve(), minimal=args.minimal, make_zip=not args.no_zip)


if __name__ == "__main__":
    main()
