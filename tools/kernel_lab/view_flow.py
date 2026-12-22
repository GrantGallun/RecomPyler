"""Cross product of equivalent slice producers and consumers for the coverage auditor."""
from textwrap import indent

# All forms in a family must print exactly the same result on stock Python.
# Keep the matrix independent of the native bytecode matcher.
def flow_cases():
    for family, expr in (("windowsum", "sum({s})"), ("windowspan", "max({s}) - min({s})"),
                         ("windowlen", "len({s})"), ("windowtruth", "all({s})")):
        for form in ("direct", "named"):
            src = "data[i:i + width]"
            stmt = ""
            if form == "named":
                stmt, src = f"window = {src}\n", "window"
            yield family, form, stmt + "total += " + expr.format(s=src), expr.count("{s}"), 0
    for form, begin, left, right in (
        ("slices", "", "data[i:i + width]", "data[i + 1:i + end]"),
        ("strided", "", "data[i:i + width:1]", "data[i + 1:i + end:1]"),
    ):
        yield "windowdot", form, (begin + f"for a, b in zip({left}, {right}):\n    total += a * b"), 2, 1
    for form, begin, stream in (
        ("loop", "", "data[i:i + width]"),
        ("namedloop", "window = data[i:i + width]\n", "window"),
        ("stridedloop", "", "data[i:i + width:1]"),
    ):
        yield "windowsum", form, begin + f"for x in {stream}:\n    total += x", 1, 1
    for form, begin, stream, value in (
        ("loop", "", "row[1:]", "(row[0], x)"),
        ("namedloop", "window = row[1:]\n", "window", "(row[0], x)"),
        ("zip", "", "zip(row[:-1], row[1:])", "x"),
    ):
        family = "neighbors" if form == "zip" else "windowpairs"
        yield family, form, begin + f"for x in {stream}:\n    out.append({value})", 2 if form == "zip" else 1, 1
    yield "neighbors", "strided", "for x in zip(row[:-1:1], row[1::1]):\n    out.append(x)", 2, 1


def matrix():
    for family, form, stmt, lanes, loop in flow_cases():
        pairs = family in ("windowpairs", "neighbors")
        n = 8192 if pairs else 65536
        width = 64
        if pairs:
            script = f"""
def project(rows):
    out = []
    for row in rows:
{indent(stmt, '        ')}
    return len(out), hash(tuple(out))
print(project([list(range(i, i+{width + 1})) for i in range(64)] * {n//64}))
"""
        else:
            script = f"""
def score(data, starts, width, end):
    total = 0
    for i in starts:
{indent(stmt, '        ')}
    return total
print(score([(k * 37 + 9) % 251 + 1 for k in range(1024)], list(range(512))*{n//512}, {width}, {width+1}))
"""
        named = form.startswith("named")
        yield f"variant_{family}_{form}", script, dict(
            regions=n-1, slice_views=0 if named else lanes*(n-1),
            shared_views=n-1 if family == "windowspan" else 0,
            bound_views=n-1 if named else 0, stream_steps=loop*width*(n-1))


def check_flow(records):
    """Return every missing or excess operation, even if the output agrees."""
    result = {}
    for name, _, expected in matrix():
        if name not in records or "error" in records[name]:
            continue
        rows = records[name]["builds"][-1]["rows"]
        actual = {k: sum(row.get(k, 0) for row in rows) for k in expected}
        result[name] = dict(expected=expected, actual=actual, passed=expected == actual)
    return result
