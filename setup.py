import json
import sys

from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext


class RuntimeBuildExt(build_ext):
    """Refresh local runtime bytecode after the standard native extension build."""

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
                   Extension("recompyler._structure_ops_native", ["src/recompyler/_structure_ops_native.c"], optional=True),
                   Extension("recompyler.ir._preload_native", ["src/recompyler/ir/_preload_native.c"], optional=True),
                   Extension("recompyler.ir._watchers_native", ["src/recompyler/ir/_watchers_native.c"], optional=True),
                   Extension("recompyler.ir._borrowed_native", ["src/recompyler/ir/_borrowed_native.c"], optional=True),
                   Extension("recompyler.ir._deopt_native", ["src/recompyler/ir/_deopt_native.c"], optional=True),
                   Extension("recompyler.ir._entry_native", ["src/recompyler/ir/_entry_native.c"], optional=True),
                   Extension("recompyler._source_frames_native", ["src/recompyler/_source_frames_native.c"], optional=True)]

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
setup(ext_modules=extensions, cmdclass={"build_ext": RuntimeBuildExt})
