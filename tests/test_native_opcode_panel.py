import runpy
from pathlib import Path


def test_first_execution_excludes_unused_bodies_and_dead_sites():
    profile = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/kernel_lab/native_opcode_panel.py"))["profile"]
    calls = profile(compile("""def unused():
    yield 1
def work(x):
    if x < 0:
        raise ValueError
    return x + 1
work(4)
""", "<sample>", "exec"))
    assert "work" in calls and "unused" not in calls
    assert "BINARY_OP" in calls["work"] and "RAISE_VARARGS" not in calls["work"]



def test_separate_operands_at_executed_binary_sites():
    panel = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/kernel_lab/native_opcode_panel.py"))
    ops = {}
    sites = panel["profile"](compile("""def calc(i):
    if i < 0:
        return i // 2
    return (i + 1.25) % 9.75
for j in range(50):
    calc(j)
""", "<sample>", "exec"), operations=ops)
    assert sites["calc"]["BINARY_OP"] == 2
    assert ops["calc"]["BINARY_OP %"] == ops["calc"]["BINARY_OP +"] == 1
    assert "BINARY_OP //" not in ops["calc"]


def test_rank_distinguishes_body_rejection_from_earlier_veto():
    rank = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/kernel_lab/native_opcode_panel.py"))["rank"]
    app = {"resident": False, "sites": {"f": {"BINARY_OP": 2, "STORE_GLOBAL": 1}},
           "operations": {"f": {"BINARY_OP %": 1}}, "planner": {"body_failure": {"opcode": "BINARY_OP"}}}
    rows = {"a": app, "b": dict(app, planner={"rejection": {"stage": "driver"}}),
            "c": dict(app, resident=True)}
    timing = {"panel.a": {"after_warm_ms": 5}, "panel.b": {"after_warm_ms": 12}}
    result = rank(rows, {"BINARY_OP %": 2, "STORE_GLOBAL": 2}, timing)
    assert result["rejected"] == [{"op": "BINARY_OP", "apps": ["a"], "repeat_ms": 5}]
    assert result["exclusive"] == [
        {"op": op, "apps": ["a", "b"], "repeat_ms": 17} for op in ("BINARY_OP %", "STORE_GLOBAL")]
