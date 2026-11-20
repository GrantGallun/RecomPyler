import ctypes
import json
from pathlib import Path
import runpy
import sys

from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext


class RuntimeBuildExt(build_ext):
    """Refresh local runtime bytecode after the standard native extension build."""

    def build_extensions(self):
        # Native artifact compatibility is computed once, offline. Runtime never
        # hashes source files or imports a compiler to decide whether to attach.
        # Include compiler/proof policy, so a corrected rewrite invalidates old
        # bodies even when their user bytecode and C runtime ABI are unchanged.
        import hashlib
        from pathlib import Path
        import sysconfig

        package = Path(__file__).resolve().parent / "src" / "recompyler"
        # The native package executes the same public initializer without a
        # second filesystem import. Compilation and marshaling are build-only.
        bootstrap = None
        if any(extension.name == "recompyler.__init__" for extension in self.extensions):
            import marshal

            initializer = package / "__init__.py"
            code = compile(initializer.read_bytes(), str(initializer), "exec", optimize=0)
            payload = marshal.dumps(code)
            bootstrap = Path(self.build_temp).resolve() / "recompyler_bootstrap.h"
            bootstrap.parent.mkdir(parents=True, exist_ok=True)
            header = "static const unsigned char recompyler_bootstrap[]={" + ",".join(map(str, payload)) + "};\n"
            if not bootstrap.exists() or bootstrap.read_text() != header:
                bootstrap.write_text(header)
        identity = hashlib.sha256()
        identity.update(b"recompyler-native-artifact-policy-v1\0")
        identity.update(sys.version.encode())
        identity.update(str(sysconfig.get_config_var("SOABI")).encode())
        for source in sorted(package.rglob("*")):
            if source.suffix in (".py", ".c", ".h", ".json"):
                identity.update(source.relative_to(package).as_posix().encode())
                identity.update(b"\0")
                identity.update(source.read_bytes().replace(b"\r\n", b"\n"))
                identity.update(b"\0")
        headers = [str(source) for source in sorted(package.rglob("*.h"))]
        for extension in self.extensions:
            extension.depends = list(dict.fromkeys([*(extension.depends or []), *headers]))
            if extension.name in ("recompyler._rploader", "recompyler.__init__"):
                extension.define_macros.extend([
                    ("RECOMPYLER_RUNTIME_STAMP", json.dumps(identity.hexdigest())),
                    ("RECOMPYLER_EXTENSION_SUFFIX", json.dumps(sysconfig.get_config_var("EXT_SUFFIX"))),
                ])
            if extension.name == "recompyler.__init__":
                extension.include_dirs.append(str(bootstrap.parent))
                extension.depends.extend([str(bootstrap), str(package / "__init__.py")])
        super().build_extensions()

    def build_extension(self, extension):
        if extension.optional:
            # First builds may use source fallback. Retaining or copying back
            # any obsolete helper after a failed rebuild would certify stale
            # runtime code with the loader's freshly computed policy stamp.
            filename = self.get_ext_filename(extension.name)
            existing = (Path(self.get_ext_fullpath(extension.name)),
                        Path(self.build_lib) / filename,
                        Path(__file__).resolve().parent / "src" / filename)
            if any(path.exists() for path in existing):
                extension.optional = False
        if extension.name not in ("recompyler._rploader", "recompyler.__init__"):
            return super().build_extension(extension)
        # Distutils ignores changed macros in its timestamp check. Rebuild these
        # small loaders on every native build, including when only a helper changed.
        previous_force, previous_compiler_force = self.force, self.compiler.force
        try:
            self.force = self.compiler.force = True
            return super().build_extension(extension)
        finally:
            self.force, self.compiler.force = previous_force, previous_compiler_force

    def run(self):
        super().run()
        if self.dry_run:
            return
        # Keep the hook self-contained so source distributions need no tools import.
        import compileall
        from pathlib import Path
        from py_compile import PycInvalidationMode

        package = Path(__file__).resolve().parent / "src" / "recompyler"
        prefix = sys.pycache_prefix
        try:
            sys.pycache_prefix = None
            if not compileall.compile_dir(
                str(package), quiet=1, force=True, optimize=[0, 1, 2],
                invalidation_mode=PycInvalidationMode.CHECKED_HASH,
                limit_sl_dest=str(package),
            ):
                raise RuntimeError("runtime bytecode precompilation failed")
        finally:
            sys.pycache_prefix = prefix


# The C halves of recompyler.monitor and recompyler.heap. Optional: without a
# compiler both fall back to the same code written in Python.
extensions=[Extension("recompyler._flat_native", ["src/recompyler/_flat_native.c"], optional=True,
                             define_macros=[("RECOMPYLER_GUARD_BUILD_SIGNATURE", json.dumps(sys.version))]),
            Extension("recompyler._monitor", ["src/recompyler/_monitor.c"], optional=True),
                   Extension("recompyler._heap", ["src/recompyler/_heap.c"], optional=True,
                             define_macros=[("RECOMPYLER_GUARD_BUILD_SIGNATURE", json.dumps(sys.version))]),
                   Extension("recompyler._structure_ops_native", ["src/recompyler/_structure_ops_native.c"], depends=["src/recompyler/structure_cache.h"], optional=True),
                   Extension("recompyler.ir._preload_native", ["src/recompyler/ir/_preload_native.c"], depends=["src/recompyler/global_cache.h"], optional=True),
                   Extension("recompyler.ir._watchers_native", ["src/recompyler/ir/_watchers_native.c"], optional=True),
                   Extension("recompyler.ir._borrowed_native", ["src/recompyler/ir/_borrowed_native.c"], optional=True),
                   Extension("recompyler.ir._deopt_native", ["src/recompyler/ir/_deopt_native.c"], optional=True),
                   Extension("recompyler.ir._entry_native", ["src/recompyler/ir/_entry_native.c"], optional=True),
                   Extension("recompyler._source_frames_native", ["src/recompyler/_source_frames_native.c"], optional=True)]

if sys.platform == "win32":
    extensions.append(Extension("recompyler._rploader", ["src/recompyler/_rploader.c"],
                                libraries=["bcrypt"], optional=True))
    if sys.version_info[:3] == (3, 14, 4):
        extensions.append(Extension("recompyler.__init__", ["src/recompyler/native_package.c"],
                                    libraries=["bcrypt"], optional=True))

# Library guards are opt-in. NumPy headers are used only when already installed.
extensions.append(Extension("recompyler.libraries._boundary_native",
                            ["src/recompyler/libraries/_boundary_native.c"],optional=True))
try:
    import numpy
except ImportError:
    pass
else:
    extensions.append(Extension("recompyler.libraries._numpy_native",
                                ["src/recompyler/libraries/_numpy_native.c"],
                                include_dirs=[numpy.get_include()],optional=True))
if hasattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative'):
    fork_build = runpy.run_path(str(Path(__file__).resolve().parent /
                                   'src/recompyler/ir/_fork_entry_build.py'))
    extensions.append(fork_build['fork_extension']())
    RuntimeBuildExt = fork_build['fork_build_class'](RuntimeBuildExt)
    for extension in extensions:
        extension.include_dirs.insert(0, str(Path(sys.base_prefix)/'PC'))
        extension.library_dirs.insert(0, str(Path(sys.executable).parent))
setup(ext_modules=extensions, cmdclass={"build_ext": RuntimeBuildExt})
