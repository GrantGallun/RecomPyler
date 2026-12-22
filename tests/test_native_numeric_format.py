import runpy
from pathlib import Path
import pytest

plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("conv", ["s", "r", "a"])
def test_convert_scalar_snapshot(conv):
    assert plan(f"def fmt(n): return f'{{n!{conv}}} / {{n*0.5!s}} / {{True!r}}'\nprint(fmt(-17))")


def test_percent_s():
    assert plan("def fmt(n): return 'number=%s' % (n,)\nprint(fmt(5))")


@pytest.mark.parametrize("expr", ["f'{n!s:.2f}'", "f'{n!s:>10}'", "f'{[n]!r}'"])
def test_conversion_needing_string_semantics_declines(expr):
    assert not plan(f"def fmt(n): return {expr}\nprint(fmt(5))")
