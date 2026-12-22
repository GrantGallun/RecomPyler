"""Move the same arithmetic between Python scopes and test actual entries."""
from textwrap import indent


def entry_cases():
    """Yield name, source and required counter for two independent backends."""
    for kind, iterator, argument, counter in (
        ("range", "range(n)", "500000", "regions"),
        ("sequence", "n", "list(range(500000))", "hits"),
    ):
        body = f"""    total = 0
    for i in {iterator}:
        total += i * i
    return total
"""
        plain = "def score(n):\n" + body
        method = "def score(self, n):\n" + body
        forms = {
            "plain": (plain, "score(data)"),
            "nested": ("def outer(n):\n" + indent(plain, "    ") + "    return score(n)\n",
                       "outer(data)"),
            "static": ("class C:\n    @staticmethod\n" + indent(plain, "    "), "C.score(data)"),
            "method": ("class C:\n" + indent(method, "    "), "C().score(data)"),
            "bound": ("class C:\n" + indent(method, "    ") + "f = C().score\n", "f(data)"),
            "context": ("def score(n, ctx):\n" + body, "score(data, object())"),
        }
        if kind == "range":
            forms.update(
                keyword=("def score(*, n):\n" + body, "score(n=data)"),
                varargs=("def score(n, *args, **kw):\n" + body, "score(data, 1, x=2)"),
                handled=("def score(n):\n    try:\n" + indent(body, "    ")
                         + "    finally:\n        pass\n", "score(data)"),
                capture=("def make(zero):\n" + indent(plain.replace("total = 0", "total = zero"), "    ")
                         + "    return score\n", "make(0)(data)"),
            )
        for form, (source, call) in forms.items():
            yield f"entry_{kind}_{form}", f"{source}data = {argument}\nprint({call})\n", counter


    # Keep the same sum across a native function and two partial regions.
    for name, setup, finish, counter in (
        ("plain", "", "return total", "hits"),
        ("events", "events = []\n    events.append(n)\n    ", "return (total, events)[0]", "regions"),
        ("format", "", "return float.fromhex(total.hex())", "regions"),
    ):
        yield "entry_float_" + name, f"""def score(n):
    {setup}total = 0.0
    for i in range(n):
        total += i * 0.125 + 1.0 / (i + 1)
    {finish}
print(score(500000).hex())
""", counter


def entry_checks(records):
    checks = {}
    outputs = {}
    for name, _, required in entry_cases():
        if name not in records or "error" in records[name]:
            continue
        record = records[name]
        family = "float" if name.startswith("entry_float_") else "integer"
        outputs.setdefault(family, set()).add(record["stdout_sha256"])
        stats = []
        for build in record["builds"]:
            rows = [r for r in build["rows"] if r["name"].split("@")[0].split(".")[-1] == "score"]
            stats.append({field: sum(r[field] for r in rows) for field in ("hits", "regions")})
        checks[name] = dict(required=required, counts=stats,
                            passed=stats[-1][required] == 1 and sum(stats[-1].values()) == 1)
    if any(len(values) > 1 for values in outputs.values()):
        for check in checks.values():
            check["passed"] = False
    return checks


def probe_stencils(codes, execute):
    """Test admission independently of runtime discovery in a disposable job.

    Sample each executed function once. Use the session's first-argument
    convention but remove the loop requirement. Never install a plan.
    """
    import sys
    from _recompyler_run import _find_function
    from recompyler._stencil_compile import compile_stencil_with_feedback

    results = {}
    bindings = {}
    mon = sys.monitoring
    tool = 4

    def enter(code, offset):
        name = codes[id(code)]
        try:
            frame = sys._getframe(1)
            fn = _find_function(code, bindings, frame)
            if fn is None:
                results[name] = "unresolved"
            else:
                arg = frame.f_locals.get(code.co_varnames[0]) if code.co_argcount else None
                plan = compile_stencil_with_feedback(fn, arg0=arg, require_loop=False)
                results[name] = "plan" if plan is not None else "declined"
        except Exception as exc:
            results[name] = "error " + type(exc).__name__
        return mon.DISABLE

    mon.use_tool_id(tool, "offline stencil admission")
    try:
        mon.register_callback(tool, mon.events.PY_START, enter)
        for code in codes.objects:
            if code.co_flags & 1:
                mon.set_local_events(tool, code, mon.events.PY_START)
        execute()
    finally:
        mon.clear_tool_id(tool)
        mon.free_tool_id(tool)
    return results
