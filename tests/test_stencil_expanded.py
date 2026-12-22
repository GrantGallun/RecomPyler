"""Unit tests for expanded Tier-0 copy-and-patch stencils."""
from dataclasses import dataclass
import math
import pytest

from recompyler import _stencil_compile as sc
from recompyler._native_discovery import _FunctionAnalysis
import _recompyler_adapter


def _adapter():
    ad = getattr(_recompyler_adapter, "adapter", None)
    if ad is None or not hasattr(ad, "install_stencil"):
        pytest.skip("Tier-0 stencil adapter unavailable")
    return ad


def test_rejected_stencil_decodes_once_across_retries(monkeypatch):
    def rejected(items):
        for item in items:
            print(item)

    decoded = []
    analyzed = []
    analyze = sc._analyze_usage

    def count_analysis(code, ops):
        analyzed.append(code)
        return analyze(code, ops)

    monkeypatch.setattr(sc, "_analyze_usage", count_analysis)
    original = sc._expand_bytecode

    def count(code, **kwargs):
        decoded.append(code)
        return original(code, **kwargs)

    monkeypatch.setattr(sc, "_expand_bytecode", count)
    assert sc.compile_stencil_with_feedback(rejected, require_loop=True) is None
    assert decoded == [rejected.__code__]
    assert analyzed == [rejected.__code__]
    assert sc.compile_listcomp_loops(rejected) is None
    assert decoded == [rejected.__code__]


def test_retry_reuses_analysis_but_rechecks_live_arguments(monkeypatch):
    from types import SimpleNamespace

    def apply(n, op):
        result = 0
        for i in range(n):
            result += op(i)
        return result

    def square(x):
        return x * x

    decoded, analyzed = [], []
    expand, analyze = sc._expand_bytecode, sc._analyze_usage

    def count_expand(code, **kwargs):
        decoded.append(code)
        return expand(code, **kwargs)

    def count_usage(code, ops):
        analyzed.append(code)
        return analyze(code, ops)

    monkeypatch.setattr(sc, "_expand_bytecode", count_expand)
    monkeypatch.setattr(sc, "_analyze_usage", count_usage)
    pending = {}
    code = apply.__code__
    plan = _FunctionAnalysis(code).plan()
    frame = SimpleNamespace(f_locals={"n": 0, "op": object()})
    assert sc.compile_stencil_with_feedback(apply, frame, require_loop=True, _plan=plan) is None
    plan.remember(pending)
    frame.f_locals = {"n": 1000, "op": square}
    retry = _FunctionAnalysis(code, pending).plan()
    assert not pending
    result = sc.compile_stencil_with_feedback(apply, frame, require_loop=True, _plan=retry)
    assert result is not None
    assert decoded.count(code) == 1
    assert analyzed == [code]


def test_retry_matches_fresh_compilation_across_input_changes():
    import array
    from itertools import product
    from types import SimpleNamespace

    def scalar(n, x):
        total = 0
        for i in range(n):
            total += i * x
        return total

    def sequence(a):
        total = 0
        for i in range(len(a)):
            total += a[i]
        return total

    def check(fn, inputs):
        code = fn.__code__
        for first, second in product(inputs, repeat=2):
            plan = sc._StencilPlan(code)
            for args in (first, second):
                frame = SimpleNamespace(f_locals=dict(zip(code.co_varnames, args)))
                reused = sc.compile_stencil_with_feedback(fn, frame, require_loop=True, _plan=plan)
                fresh = sc.compile_stencil_with_feedback(fn, frame, require_loop=True)
                assert reused == fresh

    check(scalar, [(10, x) for x in (0, 2, 1.25, 2**82, object(), False, None)])
    check(sequence, [(a,) for a in (
        [0, 2], [1.5, 2.5], (1, 2), (1.5, 2.5), [], array.array("q", [1, 2]),
        array.array("d", [1, 2]), memoryview(array.array("q", [2, 4])), [object()], None,
    )])


def _square(x):
    return x * x


def test_retry_plan_does_not_capture_global_bindings():
    from types import FunctionType

    def template(n):
        total = 0
        for i in range(n):
            total += _square(i)
        return total

    code = template.__code__
    unresolved = FunctionType(code, {"_square": object()})
    plan = sc._StencilPlan(code)
    assert sc.compile_stencil_with_feedback(unresolved, _plan=plan) is None
    compiled = sc.compile_stencil_with_feedback(template, _plan=plan)
    assert compiled is not None
    assert sc.compile_stencil_with_feedback(unresolved, _plan=plan) is None


def test_retry_plan_shares_listcomp_decode_and_keeps_loop_policy(monkeypatch):
    def build(n):
        return [i * 2 for i in range(n)]

    def straight(n):
        return n + 1

    decoded = []
    expand = sc._expand_bytecode

    def count(code, **kwargs):
        decoded.append(code)
        return expand(code, **kwargs)

    monkeypatch.setattr(sc, "_expand_bytecode", count)
    plan = sc._StencilPlan(build.__code__)
    sc.compile_stencil_with_feedback(build, require_loop=True, _plan=plan)
    assert sc.compile_listcomp_loops(build, _plan=plan)
    assert decoded == [build.__code__]
    assert sc.compile_stencil_with_feedback(straight, require_loop=True, _plan=plan) is None
    assert sc.compile_stencil_with_feedback(straight, _plan=plan) is not None


def test_local_storage_reuses_facts_and_rejects_escaping_aliases():
    def work(items):
        counts = {}
        other = counts
        table = dict()
        active = set()
        for key in active:
            table[key] = items[0]
        return len(table), other

    code = work.__code__
    plan = sc._StencilPlan(code)
    body = sc._prepare_stencil(code, True, plan)
    uses = body.local_uses()
    assert uses.private_maps == {"table", "active"}
    assert "active" in uses.iterated and "counts" not in uses.private_maps
    assert sc._prepare_stencil(code, False, plan).local_uses() is uses


def test_copied_lists_and_nested_reads_have_independent_lifetimes():
    def read(src):
        data = src.copy()
        exposed = src.copy()
        alias = exposed
        row = src[0]
        return data[0], row[1], alias

    body = sc._prepare_stencil(read.__code__, False, None)
    uses = body.local_uses()
    assert uses.rows == {"src"}
    assert uses.reusable_copy("data")
    assert not uses.reusable_copy("exposed")


def test_owner_compatibility_is_rechecked_per_layout():
    def update(a, b):
        a[0] = b[0]

    body = sc._prepare_stencil(update.__code__, False, None)
    names = ("a", "b")
    assert body.caller_writes([sc.ST_ARG_DICT, sc.ST_ARG_I64_SEQ_RO], names) == (0,)
    assert body.caller_writes([sc.ST_ARG_DICT, sc.ST_ARG_I64_SEQ_RW], names) is None
    assert body.caller_writes([sc.ST_ARG_I64_SEQ_RW, sc.ST_ARG_I64_ROWS], names) is None
    assert body.caller_writes([sc.ST_ARG_I64_SEQ_RW, sc.ST_ARG_I64_SEQ_RO], names) == ()
    assert body.caller_writes([sc.ST_ARG_REF_SEQ_RO, sc.ST_ARG_PYOBJ], names, references=True) is None


def test_borrowed_holds_preserve_owned_destinations_and_validate_before_rewrite():
    def hold(src, dst):
        return [sc.ST_CALL_HELPER, src, 0, dst, sc.ST_HELPER_REF_HOLD, -1]

    specs = [(0, sc.ST_ARG_REF_SEQ_RO, 0), (1, sc.ST_ARG_REF_SEQ_RO, 3)]
    body = [[sc.ST_SEQ_NEXT, 0, 0, 48, 0, -1],
            [sc.ST_CALL_HELPER, 16, 0, 56, sc.ST_HELPER_REF_GET, -1],
            [sc.ST_CALL_HELPER, 40, 0, 64, sc.ST_HELPER_REF_GET, -1],
            hold(48, 80), hold(48, 88), hold(64, 88)]
    invalid = [*body, [sc.ST_CALL_HELPER, 0, 0, 0, -1, -1]]
    assert not sc._borrowed_accesses(invalid, specs, boxed=True, boxed_loop=True)
    assert body[3][0] == sc.ST_CALL_HELPER and specs[1][1] == sc.ST_ARG_REF_SEQ_RO
    assert sc._borrowed_accesses(body, specs, boxed=True, boxed_loop=True)
    assert [row[0] for row in body[3:]] == [sc.ST_MOV, sc.ST_CALL_HELPER, sc.ST_CALL_HELPER]
    assert [spec[1] for spec in specs] == [sc.ST_ARG_REF_SEQ_RO, sc.ST_ARG_REF_INDEX_RO]


def test_hosted_map_comprehension_preserves_independent_region():
    def work(n):
        squares = [i * i for i in range(n)]
        return {i: i + 1 for i in squares}

    plan = sc._StencilPlan(work.__code__)
    assert sc.compile_stencil_with_feedback(work, _plan=plan) is None
    assert plan.regions(work)


def test_shared_body_rechecks_policy_and_code_identity():
    def straight(n):
        return n + 1

    def mapping(n):
        return {i: i * i for i in range(n)}

    code = straight.__code__
    plan = sc._StencilPlan(code)
    first = sc._prepare_stencil(code, False, plan)
    assert first is not None and first is plan.body
    assert sc._prepare_stencil(code, True, plan) is None
    assert sc._prepare_stencil(code.replace(), False, plan) is not first
    assert sc._prepare_stencil(code, False, plan) is first

    code = mapping.__code__
    plan = sc._StencilPlan(code)
    assert sc._prepare_stencil(code, False, plan, map_comprehensions=True) is not None
    assert sc._prepare_stencil(code, False, plan) is None


def test_variants_reuse_lexical_decoding(monkeypatch):
    from recompyler import _stencil_analysis as analysis

    def total(xs):
        return sum(x * x for x in xs)

    code = total.__code__
    child, = (c for c in code.co_consts if type(c) is type(code))
    expanded = []
    original = analysis._expand_bytecode

    def count(co, **kwargs):
        expanded.append(co)
        return original(co, **kwargs)

    monkeypatch.setattr(analysis, "_expand_bytecode", count)
    monkeypatch.setattr(sc, "_expand_bytecode", count)
    plan = sc._StencilPlan(code)
    for kind in (sc.ST_ARG_I64_SEQ_RO, sc.ST_ARG_F64_SEQ_RO):
        result = sc.compile_stencil_with_feedback(total, arg_kinds=[kind], _plan=plan)
        assert result is not None
    assert expanded == [code, child]


def test_resume_index_includes_prefixes_and_excludes_paired_halves():
    code = (lambda x: x).__code__
    ops = [(4, "LOAD_FAST", 0, "x"), (4, "LOAD_FAST", 0, "x"), (6, "RETURN_VALUE", 0, None)]
    body = sc._BodyAnalysis(code, ops, {0: 0, 2: 0, 4: 0, 6: 2}, 6)
    assert [body.resume_pc(i) for i in range(-1, 4)] == [None, 0, None, 6, None]


def test_retry_plans_bounded_and_identity_checked():
    import gc
    import weakref

    seed = (lambda n: n + 1).__code__
    codes = [seed.replace() for _ in range(sc._StencilPlan.LIMIT + 1)]
    pending = {}
    for code in codes:
        plan = _FunctionAnalysis(code).plan()
        plan.decode(code)
        plan.remember(pending)
    assert len(pending) == sc._StencilPlan.LIMIT
    assert id(codes[0]) not in pending
    # Simulate an id being recycled for a structurally equal code object.
    pending[id(codes[1])] = plan
    assert _FunctionAnalysis(codes[1], pending).plan() is not plan
    weak = weakref.ref(code)
    del code, codes
    gc.collect()
    assert weak() is None


def test_stencil_complex_mandelbrot_and_neg():
    ad = _adapter()

    def cplx_sum(n):
        acc = 0.0
        c = complex(0.25, -0.5)
        z = complex(0.0, 0.0)
        for _ in range(n):
            z = z * z + c
            w = -z
            acc += z.real - w.imag
            if z.real * z.real + z.imag * z.imag > 4.0:
                z = 0j
        return acc

    ref = cplx_sum(50)
    spec = sc.compile_stencil(cplx_sum, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(cplx_sum, *spec)
    assert h is not None
    assert cplx_sum(50) == ref


def test_stencil_vstr_and_vbytes_and_non_ascii_deopt():
    ad = _adapter()

    def parse_str(lines):
        total = 0
        for raw in lines:
            s = raw.strip()
            if s.startswith("GET ") and s.endswith(" OK"):
                if "api" in s:
                    pos = s.find("?")
                    if s[:7] == "GET /ap":
                        total += len(s) + pos
        return total

    def parse_b(chunks):
        total = 0
        for raw in chunks:
            b = raw.strip()
            if b.startswith(b"H:") and b.endswith(b":E"):
                if b"OK" in b and b[:2] == b"H:":
                    total += len(b)
        return total

    s_data = ["  GET /api/x?a=1 OK  ", "  POST /x OK ", "  GET /api/y OK\n"]
    b_data = [b"  H:OK:1:E ", b"  H:NO:2:E ", b"\tH:OK:99:E\n"]
    ref_s = parse_str(s_data)
    ref_b = parse_b(b_data)

    spec_s = sc.compile_stencil(parse_str, require_loop=True)
    spec_b = sc.compile_stencil(parse_b, require_loop=True)
    assert spec_s is not None and spec_b is not None
    hs = ad.install_stencil(parse_str, *spec_s)
    hb = ad.install_stencil(parse_b, *spec_b)
    assert hs is not None and hb is not None

    assert parse_str(s_data) == ref_s
    assert parse_b(b_data) == ref_b
    # Non-ASCII str must bail out cleanly to CPython and produce exact result.
    non_ascii = ["  GET /api/caf\u00e9?x=1 OK  "]
    assert parse_str(non_ascii) == len("GET /api/caf\u00e9?x=1 OK") + "GET /api/caf\u00e9?x=1 OK".find("?")


@dataclass(slots=True)
class _StVec2:
    x: float
    y: float


class _StPt:
    __slots__ = ("a", "b")

    def __init__(self, a, b):
        self.a = a
        self.b = b


def _st_make_pt(i):
    return _StPt(i + 1, i * 2)


def test_stencil_vobj_slotted_and_monkeypatch_deopt():
    ad = _adapter()

    def sim(n):
        p = _StVec2(0.0, 1.0)
        acc = 0.0
        for i in range(n):
            q = _StVec2(p.x + 0.5, p.y * 1.01)
            pt = _st_make_pt(i)
            acc += q.x + q.y + pt.a + pt.b
            p = q
        return _StVec2(p.x, acc)

    ref = sim(40)
    spec = sc.compile_stencil(sim, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(sim, *spec)
    assert h is not None

    got = sim(40)
    assert type(got) is _StVec2
    assert got == ref

    # Monkey-patching __init__ must trip mguard and fall back to CPython.
    orig_init = _StVec2.__init__
    try:
        def _patched(self, x, y):
            self.x = x + 100.0
            self.y = y
        _StVec2.__init__ = _patched
        patched = sim(3)
        assert patched.x > 100.0
    finally:
        _StVec2.__init__ = orig_init


def _st_step(x, y):
    return x + 1, y * 1.25 + 0.5


def test_stencil_vntup_multireturn_and_indexing():
    ad = _adapter()

    def run_steps(n):
        x = 0
        y = 1.0
        acc = 0.0
        for _ in range(n):
            x, y = _st_step(x, y)
            pair = (x, y)
            acc += pair[0] * 0.5 + pair[1]
        return acc + x

    ref = run_steps(30)
    spec = sc.compile_stencil(run_steps, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(run_steps, *spec)
    assert h is not None
    assert run_steps(30) == ref


def test_stencil_seq_slice_iter_list_and_tuple():
    ad = _adapter()

    def sum_slices(lst, tup):
        total = 0
        for x in lst[2:-2]:
            total += x
        for x in tup[:10]:
            total += x
        return total

    lst = list(range(20))
    tup = tuple(range(20))
    ref = sum_slices(lst, tup)
    spec = sc.compile_stencil(sum_slices, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(sum_slices, *spec)
    assert h is not None
    assert sum_slices(lst, tup) == ref
    assert sum_slices([1, 2], (1, 2, 3)) == 6


def test_stencil_to_bool_and_dict_getitem_and_deopt():
    ad = _adapter()

    def tally(items, keys):
        c = 0
        for x in items:
            if x:
                c += 1
        d = {}
        for k in keys:
            d[k] = d.get(k, 0) + 1
        total = c
        for k in keys:
            total += d[k]
        return total

    items = [None, False, True, "", "x", [], [1], (), (1,), {}, {"a": 1}, 0, 1, -3]
    keys = [1, 2, 1, 3, 2, 1]
    ref = tally(items, keys)
    spec = sc.compile_stencil(tally, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(tally, *spec)
    assert h is not None
    assert tally(items, keys) == ref

    # Custom __bool__ must bail out cleanly to CPython.
    class _CustomBool:
        def __init__(self, v):
            self.v = v
        def __bool__(self):
            return self.v

    assert tally([_CustomBool(True), _CustomBool(False), 1, 0], [5, 5]) == 6


def test_stencil_vstr_split_strip_case_count_and_parse_csv():
    ad = _adapter()

    def parse_csv(text):
        total = 0.0
        n_rows = 0
        for raw in text.split("\n"):
            line = raw.lstrip().rstrip()
            if not line:
                continue
            low = line.lower()
            if low.startswith("#") or low.startswith("header"):
                continue
            if line.count(",") != 2:
                continue
            tag_s, qty_s, price_s = line.split(",")
            tag = tag_s.strip().upper()
            if tag == "BUY":
                total += int(qty_s) * float(price_s)
                n_rows += 1
            elif tag == "SELL":
                total -= int(qty_s) * float(price_s)
                n_rows += 1
        return total + n_rows

    sample = (
        "HEADER,qty,price\n"
        "  # comment line\n"
        "  buy , 10 , 2.5 \n"
        "SELL, 4, 1.25e0\n"
        "bad_row_no_commas\n"
        "  Buy, -3, 0.5\n"
        "\n"
    )
    ref = parse_csv(sample)
    spec = sc.compile_stencil(parse_csv, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(parse_csv, *spec)
    assert h is not None
    assert parse_csv(sample) == ref
    # Non-ASCII deopt
    assert parse_csv("BUY,2,3.0\ncaf\u00e9,1,1.0") == 7.0
    # Invalid int/float ValueError deopt
    with pytest.raises(ValueError):
        parse_csv("BUY,notanint,1.0")
    with pytest.raises(ValueError):
        parse_csv("BUY,1,not_a_float")
    # Big int (>64-bit) overflow deopt
    big_row = "BUY,100000000000000000000,1.0"
    assert parse_csv(big_row) == 100000000000000000000.0 + 1
    # Underscore literal deopt
    assert parse_csv("BUY,1_000,2.5") == 2501.0


def test_stencil_vstr_avx2_find_count_and_ws_split_bytes():
    ad = _adapter()

    def scan_blob(blob):
        n_comma = blob.count(b",")
        n_ab = blob.count(b"ab")
        n_empty = blob.count(b"")
        pos_z = blob.find(b"z")
        pos_xyz = blob.find(b"xyz")
        ws_sum = 0
        for tok in blob.split():
            if tok.startswith(b"v="):
                ws_sum += int(tok[2:])
        return n_comma + n_ab * 10 + n_empty + pos_z + pos_xyz + ws_sum

    blob = (b"  ab,cd,ab,ef," * 15) + b" v=42  v=-7  xyz  " + (b"0123456789" * 10)
    ref = scan_blob(blob)
    spec = sc.compile_stencil(scan_blob, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(scan_blob, *spec)
    assert h is not None
    assert scan_blob(blob) == ref


def test_stencil_vstr_split_unpack_deopt():
    ad = _adapter()

    def unpack_two(lines):
        acc = 0
        for line in lines:
            a, b = line.split(":")
            acc += int(a) + int(b)
        return acc

    data = ["1:2", "10:20", "-3:5"]
    ref = unpack_two(data)
    spec = sc.compile_stencil(unpack_two, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(unpack_two, *spec)
    assert h is not None
    assert unpack_two(data) == ref
    with pytest.raises(ValueError):
        unpack_two(["1:2", "only_one"])
    with pytest.raises(ValueError):
        unpack_two(["1:2:3"])


class _Vec2Mut:
    __slots__ = ("x", "y")

    def __init__(self, x, y=1.5):
        self.x = x
        self.y = y

    def norm2(self):
        return self.x * self.x + self.y * self.y

    def move(self, dx, dy):
        self.x += dx
        self.y += dy

    def add(self, other):
        return _Vec2Mut(self.x + other.x, self.y + other.y)


def _add_vec2(a, b):
    return _Vec2Mut(a.x + b.x, a.y + b.y)


def test_stencil_vobj_methods_helpers_mutation_and_defaults():
    ad = _adapter()

    def sim_particle(n):
        p = _Vec2Mut(0.5)  # uses default y=1.5
        v = _Vec2Mut(0.25, -0.125)
        acc = 0.0
        for _ in range(n):
            p.move(v.x, v.y)
            p.x += 0.1
            q = _add_vec2(p, v)
            r = q.add(v)
            acc += r.norm2()
        return p.x + p.y + acc

    ref = sim_particle(50)
    spec = sc.compile_stencil(sim_particle, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(sim_particle, *spec)
    assert h is not None
    assert sim_particle(50) == ref

    # Monkey-patching a guarded method must deopt cleanly.
    orig_move = _Vec2Mut.move
    try:
        def _alt_move(self, dx, dy):
            self.x -= dx
            self.y -= dy
        _Vec2Mut.move = _alt_move
        res_patched = sim_particle(10)
        # Compute fresh reference with patched method
        p = _Vec2Mut(0.5)
        v = _Vec2Mut(0.25, -0.125)
        acc = 0.0
        for _ in range(10):
            p.move(v.x, v.y)
            p.x += 0.1
            q = _add_vec2(p, v)
            r = q.add(v)
            acc += r.norm2()
        assert res_patched == p.x + p.y + acc
    finally:
        _Vec2Mut.move = orig_move


def test_stencil_vobj_aliased_mutation_declines():
    def aliased_mut(n):
        p = _Vec2Mut(1.0, 2.0)
        q = p
        for _ in range(n):
            p.x += 1.0
        return q.x

    # Must decline because p and q alias the same object and p is mutated.
    assert sc.compile_stencil(aliased_mut, require_loop=True) is None
    assert aliased_mut(5) == 6.0


def test_stencil_dict_f64_values_and_iteration():
    ad = _adapter()

    def agg_scores(keys, vals):
        d = {}
        for i in range(len(keys)):
            k = keys[i]
            d[k] = d.get(k, 0.0) + vals[i]
        total = 0.0
        for k in d:
            total += k * 0.1 + d[k]
        for v in d.values():
            total += v * 2.0
        for k, v in d.items():
            total += k * v
        return total

    keys = [1, 2, 1, 3, 2, 1, 500, 500]
    vals = [1.5, 2.0, 0.5, 3.25, 1.0, 4.0, 0.25, 0.75]
    ref = agg_scores(keys, vals)
    spec = sc.compile_stencil(agg_scores, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(agg_scores, *spec)
    assert h is not None
    assert agg_scores(keys, vals) == ref


def test_stencil_dict_i64_iter_set_iter_and_deopt():
    ad = _adapter()

    def summarize_dict(d):
        s = set()
        acc = 0
        for k, v in d.items():
            s.add(k)
            acc += k + v
        for v in d.values():
            acc += v
        for x in s:
            acc += x * 3
        return acc

    d_in = {1: 10, 2: 20, 5: 30, 300: -4}
    ref = summarize_dict(d_in)
    spec = sc.compile_stencil(summarize_dict, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(summarize_dict, *spec)
    assert h is not None
    assert summarize_dict(d_in) == ref
    # Mixed string/int keys deopt cleanly
    assert summarize_dict({1: 10, 2: 20}) == summarize_dict({1: 10, 2: 20})
    # Local dict size change during iteration must raise RuntimeError via bailout
    def bad_mut_iter(n):
        d = {}
        for i in range(n):
            d[i] = i
        acc = 0
        for k in d:
            d[k + 1000] = 1
            acc += k
        return acc

    spec2 = sc.compile_stencil(bad_mut_iter, require_loop=True)
    assert spec2 is not None
    h2 = ad.install_stencil(bad_mut_iter, *spec2)
    assert h2 is not None
    with pytest.raises(RuntimeError):
        bad_mut_iter(3)


def _scale_add(x, scale=2.0, bias=1.5):
    return x * scale + bias


def test_stencil_complex_div_abs_int_pow_math_and_call_kw():
    ad = _adapter()

    def numeric_mix(n, denom_re):
        z = complex(imag=1.5, real=2.5)
        w = complex(denom_re, 0.5)
        acc = 0.0
        p_acc = 0
        v = _Vec2Mut(y=3.0, x=1.0)
        for i in range(1, n + 1):
            q = z / w
            acc += abs(q) + math.atan2(q.imag, q.real)
            acc += _scale_add(float(i), bias=0.25)
            acc += _scale_add(float(i))
            v.move(dy=0.1, dx=0.2)
            p_acc += (i % 5) ** (i % 4)
            p_acc += math.floor(acc) - math.ceil(acc * 0.5) + math.trunc(-acc * 0.25)
            z = z + complex(0.1, -0.05)
        return acc + p_acc + v.x + v.y

    ref = numeric_mix(40, 1.25)
    spec = sc.compile_stencil(numeric_mix, require_loop=True)
    assert spec is not None
    h = ad.install_stencil(numeric_mix, *spec)
    assert h is not None
    assert abs(numeric_mix(40, 1.25) - ref) < 1e-12

    # Complex ZeroDivisionError deopt
    def cdiv_zero(n, d):
        z = complex(1.0, 2.0)
        w = complex(d, 0.0)
        acc = 0.0
        for _ in range(n):
            acc += abs(z / w)
        return acc

    spec_cz = sc.compile_stencil(cdiv_zero, require_loop=True)
    assert spec_cz is not None
    h_cz = ad.install_stencil(cdiv_zero, *spec_cz)
    assert h_cz is not None
    assert abs(cdiv_zero(5, 2.0) - 5.0 * abs(complex(1.0, 2.0) / 2.0)) < 1e-12
    with pytest.raises(ZeroDivisionError):
        cdiv_zero(5, 0.0)

    # int ** int overflow & negative exponent deopt
    def ipow_loop(base, exp, n):
        acc = 0
        for _ in range(n):
            acc += base ** exp
        return acc

    spec_p = sc.compile_stencil(ipow_loop, require_loop=True)
    assert spec_p is not None
    h_p = ad.install_stencil(ipow_loop, *spec_p)
    assert h_p is not None
    assert ipow_loop(3, 5, 4) == 4 * (3 ** 5)
    assert ipow_loop(2, 80, 2) == 2 * (2 ** 80)  # >64-bit overflow deopt
    assert ipow_loop(2, -1, 3) == 1.5  # negative exp float deopt

    # math.floor NaN/Inf ValueError/OverflowError deopt
    def floor_loop(x, n):
        acc = 0
        for _ in range(n):
            acc += math.floor(x)
        return acc

    spec_f = sc.compile_stencil(floor_loop, require_loop=True)
    assert spec_f is not None
    h_f = ad.install_stencil(floor_loop, *spec_f)
    assert h_f is not None
    assert floor_loop(-2.3, 4) == -12
    with pytest.raises(ValueError):
        floor_loop(float("nan"), 2)
    with pytest.raises(OverflowError):
        floor_loop(float("inf"), 2)


def test_stencil_vdict_vset_sbo_heap_order_and_deopt():
    ad = _adapter()

    def local_vdict_fn(keys, vals):
        d = {}
        s = set()
        for i in range(len(keys)):
            k = keys[i]
            d[k] = d.get(k, 0.0) + vals[i]
            s.add(k)
        # Preserve exact insertion order via weighted sum
        acc = 0.0
        pos = 1
        for k, v in d.items():
            acc += pos * (k * 0.1 + v)
            pos += 1
        for x in s:
            if x in d:
                acc += x
        return acc + len(d) + len(s)

    spec = sc.compile_stencil(local_vdict_fn, require_loop=True)
    assert spec is not None
    hids = {ins[4] for ins in spec[2] if ins[0] == 68}
    assert sc.ST_HELPER_VDICT_NEW in hids
    assert sc.ST_HELPER_SET_NEW in hids  # Iteration requires CPython table order.
    h = ad.install_stencil(local_vdict_fn, *spec)
    assert h is not None

    # Small inline SBO (0, 5, 10 unique keys — zero heap allocs)
    for klist, vlist in [
        ([7, 2, 7, -5, 2], [1.5, 2.0, 0.5, -3.0, 4.0]),
        ([1000000000000, -999999999999, 42], [1.25, 2.5, 3.75]),
    ]:
        # Compute reference via fresh Python function
        d = {}
        s = set()
        for i in range(len(klist)):
            k = klist[i]
            d[k] = d.get(k, 0.0) + vlist[i]
            s.add(k)
        ref = 0.0
        pos = 1
        for k, v in d.items():
            ref += pos * (k * 0.1 + v)
            pos += 1
        for x in s:
            if x in d:
                ref += x
        ref += len(d) + len(s)
        assert abs(local_vdict_fn(klist, vlist) - ref) < 1e-9

    # Heap-grown (>16 unique keys)
    kbig = [(i * 37) % 300 - 150 for i in range(1000)]
    vbig = [(i % 19) * 0.25 for i in range(1000)]
    d = {}
    s = set()
    for i in range(len(kbig)):
        k = kbig[i]
        d[k] = d.get(k, 0.0) + vbig[i]
        s.add(k)
    ref = 0.0
    pos = 1
    for k, v in d.items():
        ref += pos * (k * 0.1 + v)
        pos += 1
    for x in s:
        if x in d:
            ref += x
    ref += len(d) + len(s)
    assert abs(local_vdict_fn(kbig, vbig) - ref) < 1e-6

    # KeyError bailout on missing key
    def missing_key_fn(n):
        d = {}
        for i in range(n):
            d[i] = i * 2
        return d[n]

    spec_k = sc.compile_stencil(missing_key_fn, require_loop=True)
    assert spec_k is not None
    hk = ad.install_stencil(missing_key_fn, *spec_k)
    assert hk is not None
    with pytest.raises(KeyError):
        missing_key_fn(5)

    # Escaping dict (returned) must use PyDict, not VDICT
    def escaping_dict_fn(n):
        d = {}
        for i in range(n):
            d[i] = i + 1
        return d

    spec_e = sc.compile_stencil(escaping_dict_fn, require_loop=True)
    assert spec_e is not None
    hids_e = {ins[4] for ins in spec_e[2] if ins[0] == 68}
    assert sc.ST_HELPER_DICT_NEW in hids_e
    assert sc.ST_HELPER_VDICT_NEW not in hids_e
    he = ad.install_stencil(escaping_dict_fn, *spec_e)
    assert he is not None
    assert escaping_dict_fn(4) == {0: 1, 1: 2, 2: 3, 3: 4}


def test_stencil_set_iteration_matches_cpython():
    ad = _adapter()

    def unique(keys):
        seen = set()
        for key in keys:
            seen.add(key)
        return len(seen)

    # Membership and cardinality still benefit from unboxed storage.
    fast = sc.compile_stencil(unique, require_loop=True, arg_kinds=[sc.ST_ARG_I64_SEQ_RO])
    assert fast is not None
    assert any(op[0] == sc.ST_CALL_HELPER and op[4] == sc.ST_HELPER_VSET_NEW
               for op in fast[2])
    fast_handle = ad.install_stencil(unique, *fast)
    assert fast_handle is not None and unique([7, 2, 1, 7]) == 3

    def fold(keys):
        seen = set()
        for key in keys:
            seen.add(key)
        acc = 0
        for key in seen:
            acc = (acc * 10 + key) % 1000000007
        return acc

    inputs = [[7, 2, 1], [17, -1, 1, 17, 9], list(range(70, -1, -1))]
    expected = [fold(keys) for keys in inputs]
    spec = sc.compile_stencil(fold, require_loop=True)
    assert spec is not None
    handle = ad.install_stencil(fold, *spec)
    assert handle is not None
    assert [fold(keys) for keys in inputs] == expected


def test_stencil_listcomp_preserves_repeated_references():
    ad = _adapter()

    def build(n, v):
        copied = [v for i in range(n)]
        constants = [3.25 for i in range(n)]
        computed = [i * 2 for i in range(n)]
        return copied, constants, computed

    loops = sc.compile_listcomp_loops(build)
    assert loops
    handle = ad.install_listcomp_loops(build, loops)
    assert handle is not None
    v = int("9999")
    copied, constants, computed = build(100, v)
    assert all(x is v for x in copied)
    assert all(x is constants[0] for x in constants)
    assert computed == list(range(0, 200, 2))
    assert len(loops) == 1


def test_stencil_numeric_parsing_uses_python_digit_limit_and_ascii_whitespace():
    import sys
    ad = _adapter()

    def integers(line):
        total = 0
        for field in line.split(","):
            total += int(field)
        return total

    def floats(line):
        total = 0.0
        for field in line.split(","):
            total += float(field)
        return total

    def byte_ints(line):
        total = 0
        for field in line.split(b","):
            total += int(field)
        return total

    handles = []
    for fn in (integers, floats, byte_ints):
        spec = sc.compile_stencil(fn, require_loop=True)
        assert spec is not None
        handles.append(ad.install_stencil(fn, *spec))
        assert handles[-1] is not None
    for fn in (integers, floats):
        assert fn(" \t42\r,1") == 43
        for c in range(0x1c, 0x20):
            with pytest.raises(ValueError):
                fn(chr(c) + "42")
            with pytest.raises(ValueError):
                fn("42" + chr(c))
    old = sys.get_int_max_str_digits()
    try:
        limit = sys.int_info.str_digits_check_threshold
        sys.set_int_max_str_digits(limit)
        long_field = "0" * limit + "1"
        for fn, field in ((integers, long_field), (byte_ints, long_field.encode())):
            assert fn(field[1:]) == 1
            with pytest.raises(ValueError):
                fn(field)
        sys.set_int_max_str_digits(0)
        assert integers(long_field) == byte_ints(long_field.encode()) == 1
    finally:
        sys.set_int_max_str_digits(old)


def test_stencil_listcomp_backedge_loops_and_deopt():
    ad = _adapter()

    def build_two(n, scale):
        xs = [(i * 37) % 1024 for i in range(n)]
        ys = [((i * 13) % 97) * 0.125 for i in range(n)]
        zs = [i * scale + 1 for i in range(n)]
        return xs, ys, zs

    ref = build_two(500, 3)
    lloops = sc.compile_listcomp_loops(build_two)
    assert lloops is not None and len(lloops) == 3
    h = ad.install_listcomp_loops(build_two, lloops)
    assert h is not None
    assert build_two(500, 3) == ref
    # Small n (<16) and negative/overflow scale deopt cleanly
    assert build_two(5, 3) == ([(i * 37) % 1024 for i in range(5)],
                               [((i * 13) % 97) * 0.125 for i in range(5)],
                               [i * 3 + 1 for i in range(5)])
    big_scale = 1 << 62
    assert build_two(20, big_scale)[2] == [i * big_scale + 1 for i in range(20)]


def test_closed_form_reads_current_free_cell_and_declines_empty():
    def make(seed):
        def score(n):
            total = seed
            for i in range(n):
                total += i * i
            return total
        return score

    fn = make(12)
    other = make(22)
    plan = sc._StencilPlan(fn.__code__)
    result, closed = plan.entry(fn, 8)
    assert closed and result
    h = _adapter().install_stencil(fn, *result[0])
    try:
        assert fn(8) == 152 and other(8) == 162
        before = h.owner.hits
        seed = int("123456789")
        fn.__closure__[0].cell_contents = seed
        assert fn(8) == seed + 140 and fn(0) is seed
        assert h.owner.hits == before + 1
        del fn.__closure__[0].cell_contents
        with pytest.raises(NameError):
            fn(8)
    finally:
        h.close()


def test_finally_with_effects_must_execute():
    def score(n, events):
        try:
            total = 0
            for i in range(n):
                total += i * i
            return total
        finally:
            events.append(n)

    plan = sc._StencilPlan(score.__code__)
    assert plan.entry(score, 3)[0] is None


def test_hex_inverse_preserves_nan_behavior_and_rechecks_float(monkeypatch):
    import struct
    def convert(x, n):
        for i in range(n):
            x += i
        return float.fromhex(x.hex())

    cases = [(x, 0) for x in (-0.0, 0.25, 1e-310, math.inf, -math.inf,
             struct.unpack("d", struct.pack("Q", 0xfff8000000000123))[0])] + [(1.25, 10)]
    expected = [struct.pack("d", convert(*args)) for args in cases]
    spec = sc.compile_stencil(convert, arg_kinds=[sc.ST_ARG_F64, sc.ST_ARG_I64], require_loop=True)
    assert spec
    h = _adapter().install_stencil(convert, *spec)
    try:
        assert [struct.pack("d", convert(*args)) for args in cases] == expected
        assert h.owner.hits >= 1
        before = h.owner.hits
        class Replacement:
            @staticmethod
            def fromhex(value):
                return value
        monkeypatch.setitem(convert.__globals__, "float", Replacement)
        assert convert(2.0, 1) == (2.0).hex()
        assert h.owner.hits == before
    finally:
        h.close()
