"""Run the same kernels with varied scalar and sequence representations."""


def mixed_cases():
    """Yield name, source and expected whole-call completions."""
    setup = """
ints = [i % 257 - 128 for i in range(32768)]
floats = [x * 0.25 for x in ints]
mixed = [x if i % 2 else x * 0.25 for i, x in enumerate(ints)]
late = floats.copy()
late[-5] = 7
"""
    dot = """
def kernel(a, b):
    total = 0
    for x, y in zip(a, b):
        total += x * y
    return total
"""
    blend = """
def kernel(a, b):
    total = 0.0
    for i in range(len(a)):
        total += a[i] * 0.25 + b[i] * 1.5
    return total
"""
    scale = """
def kernel(k, xs):
    total = 0.0
    for x in xs:
        total += k * x
    return total
"""
    three = """
def kernel(a, b, c):
    total = 0
    for x, y, z in zip(a, b, c):
        total += (x + y) * z
    return total
"""
    method = """
class Context:
    def kernel(self, a, b):
        total = 0
        for x, y in zip(a, b):
            total += x * y
        return total

kernel = Context().kernel
"""
    linear = """
def kernel(a, b, c):
    total = 0.0
    for x, y, z in zip(a, b, c):
        total += x * 0.25 + y * 0.5 + z * 1.5
    return total
"""
    for name, body, cases, expected in (
        ("uniform", dot, "[(ints, ints), (floats, floats)]", 32),
        ("columns", dot, "[(ints, floats), (floats, ints)]", 32),
        ("changing", dot, "[(ints, ints), (floats, ints), (ints, floats), (floats, floats)]", 32),
        ("items", dot, "[(mixed, floats), (floats, mixed)]", 32),
        ("indexed", blend, "[(mixed, mixed), (ints, mixed)]", 32),
        ("late", blend, "[(late, late), (ints, late)]", 32),
        ("scalar", scale, "[(2, floats), (0.25, ints), (0.25, mixed), (2, ints)]", 32),
        ("three", three, "[(ints, floats, ints), (floats, ints, floats)]", 32),
        ("method", method, "[(ints, floats), (floats, mixed)]", 32),
        ("linear", linear, "[(mixed, mixed, mixed), (ints, floats, mixed)]", 32),
        # Keep the historical name for comparisons with the old fallback.
        ("fallback", dot, "[(mixed, mixed)]", 32),
        ("three_items", three, "[(mixed, mixed, mixed)]", 32),
        ("custom", dot + """
class Custom(int):
    def __mul__(self, other):
        return 41
custom = mixed.copy()
custom[-5] = Custom(13)
""", "[(custom, mixed)]", 32),
    ):
        args = ", ".join(f"case[{i}]" for i in range(3 if body in (three, linear) else 2))
        yield "mixed_" + name, setup + body + f"""
cases = {cases}
out = []
for i in range(32):
    case = cases[i % len(cases)]
    out.append(kernel({args}))
print(out)
""", expected


def mixed_checks(records):
    checks = completion_checks(records, mixed_cases(), 32)
    if "mixed_custom" in checks:
        # The live method is a literal leaf. Require every pair, including
        # the overload and its suffix. Effectful methods have separate tests.
        check = checks["mixed_custom"]
        rows = records["mixed_custom"]["builds"][-1]["rows"]
        keys = ("regions", "stream_steps")
        actual = {k: sum(r.get(k, 0) for r in rows if r["name"].partition("@")[0] == "kernel")
                  for k in keys}
        expected = dict(regions=0, stream_steps=32 * 32768)
        check.update(work=actual, expected_work=expected, passed=check["passed"] and actual == expected)
    return checks


def completion_checks(records, cases, calls):
    """A missing kernel or incomplete trace cannot establish safe fallback."""
    results = {}
    for name, _, expected in cases:
        if name not in records or "error" in records[name]:
            continue
        counts = []
        for build in records[name]["builds"]:
            rows = [r for r in build["rows"] if r["name"].split("@")[0].split(".")[-1] == "kernel"]
            counts.append(rows[0]["hits"] if len(rows) == 1 and rows[0]["calls"] == calls else None)
        results[name] = dict(expected=expected, counts=counts, passed=counts[-1] == expected)
    return results
