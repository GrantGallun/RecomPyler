import runpy
from pathlib import Path

import pytest

plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("name", ["pi", "tau", "e"])
@pytest.mark.parametrize("direct", [False, True])
def test_exact_builtin_math_constants(name, direct):
    header, value = (f"from math import {name}", name) if direct else ("import math", "math." + name)
    assert plan(f"{header}\ndef f(n): return {value} / n\nprint(f(6).hex())")


@pytest.mark.parametrize("s", [
    "import math\nmath.pi = 2.0\nprint(math.pi)",
    "import math\nprint(math.nan)",
    "import math\nprint(math.pi())",
    "from math import pi as p\nprint(p)",
])
def test_dynamic_or_unproved_constants(s):
    assert not plan(s)
