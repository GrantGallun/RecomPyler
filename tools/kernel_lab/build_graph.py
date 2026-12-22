"""Build the experimental packed graph extension outside the source tree."""
from pathlib import Path

from Cython.Build import cythonize
from setuptools import Extension, setup


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    build = root / ".cache" / "kernel_lab"
    ext = Extension("_rp_graph", [str(Path(__file__).with_name("packed_graph.pyx"))],
                    language="c++")
    setup(
        name="recompyler-kernel-lab",
        packages=[],
        ext_modules=cythonize([ext], build_dir=str(build / "cython"), language_level=3),
        script_args=["build_ext", "--build-lib", str(build / "lib"),
                     "--build-temp", str(build / "obj")],
    )
