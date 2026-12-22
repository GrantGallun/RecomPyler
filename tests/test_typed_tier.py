"""Typed tier: bit-exact against CPython, including every deopt path we can force."""
import sys
import pytest



NBODY = '''
def combinations(l):
    result = []
    for x in range(len(l) - 1):
        ls = l[x + 1:]
        for y in ls:
            result.append((l[x], y))
    return result

PI = 3.14159265358979323
SOLAR_MASS = 4 * PI * PI
DAYS_PER_YEAR = 365.24
BODIES = {
    'sun': ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0], SOLAR_MASS),
    'jupiter': ([4.84143144246472090e+00, -1.16032004402742839e+00, -1.03622044471123109e-01],
                [1.66007664274403694e-03 * DAYS_PER_YEAR, 7.69901118419740425e-03 * DAYS_PER_YEAR,
                 -6.90460016972063023e-05 * DAYS_PER_YEAR], 9.54791938424326609e-04 * SOLAR_MASS),
    'saturn': ([8.34336671824457987e+00, 4.12479856412430479e+00, -4.03523417114321381e-01],
               [-2.76742510726862411e-03 * DAYS_PER_YEAR, 4.99852801234917238e-03 * DAYS_PER_YEAR,
                2.30417297573763929e-05 * DAYS_PER_YEAR], 2.85885980666130812e-04 * SOLAR_MASS),
}
SYSTEM = list(BODIES.values())
PAIRS = combinations(SYSTEM)

def advance(dt, n, bodies=SYSTEM, pairs=PAIRS):
    for i in range(n):
        for (([x1, y1, z1], v1, m1), ([x2, y2, z2], v2, m2)) in pairs:
            dx = x1 - x2
            dy = y1 - y2
            dz = z1 - z2
            mag = dt * ((dx * dx + dy * dy + dz * dz) ** (-1.5))
            b1m = m1 * mag
            b2m = m2 * mag
            v1[0] -= dx * b2m
            v1[1] -= dy * b2m
            v1[2] -= dz * b2m
            v2[0] += dx * b1m
            v2[1] += dy * b1m
            v2[2] += dz * b1m
        for (r, [vx, vy, vz], m) in bodies:
            r[0] += dt * vx
            r[1] += dt * vy
            r[2] += dt * vz
'''


def fresh():
    namespace = {}
    exec(compile(NBODY, '<nbody>', 'exec'), namespace)
    namespace['advance'](0.01, 50)     # CPython specializes: our type feedback
    return namespace


def run(mutate, compiled, dt=0.01, n=300):
    ns = fresh()
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['advance'])
    mutate(ns)
    try:
        outcome = ('ok', ns['advance'](dt, n))
    except Exception as error:
        outcome = ('raise', type(error).__name__, str(error))
    return outcome, repr(ns['SYSTEM'])


@pytest.mark.parametrize('name,mutate,dt,n', [
    ('plain', lambda ns: None, 0.01, 300),
    ('zero steps', lambda ns: None, 0.01, 0),
    ('int velocity (float guard deopt)', lambda ns: ns['SYSTEM'][1][1].__setitem__(0, 1), 0.01, 300),
    ('int position (unpack guard deopt)', lambda ns: ns['SYSTEM'][2][0].__setitem__(1, 4), 0.01, 300),
    ('shared float object', lambda ns: ns['SYSTEM'][1][1].__setitem__(1, ns['SYSTEM'][2][1][1]), 0.01, 300),
    ('int dt', lambda ns: None, 1, 30),
    ('float n raises', lambda ns: None, 0.01, 3.0),
    ('collision: 0.0 ** -1.5 raises', lambda ns: [ns['SYSTEM'][2].__setitem__(0, ns['SYSTEM'][1][0])], 0.01, 5),
    ('short list (unpack size deopt)', lambda ns: ns['SYSTEM'][1][0].pop(), 0.01, 5),
])
def test_matches_cpython(name, mutate, dt, n):
    if name == 'collision: 0.0 ** -1.5 raises':
        def mutate(ns):
            a, b = ns['SYSTEM'][1], ns['SYSTEM'][2]
            b[0][:] = a[0]
    assert run(mutate, True, dt, n) == run(mutate, False, dt, n)


SPECTRAL = '''
def eval_A(i, j):
    return 1.0 / ((i + j) * (i + j + 1) // 2 + i + 1)

def part_A_times_u(i_u):
    i, u = i_u
    partial_sum = 0
    for j, u_j in enumerate(u):
        partial_sum += eval_A(i, j) * u_j
    return partial_sum

def part_At_times_u(i_u):
    i, u = i_u
    partial_sum = 0
    for j, u_j in enumerate(u):
        partial_sum += eval_A(j, i) * u_j
    return partial_sum
'''


def spectral(compiled):
    ns = {}
    exec(compile(SPECTRAL, '<spectral>', 'exec'), ns)
    for _ in range(3):
        ns['part_A_times_u']((1, [1.0, 2, 3.5])); ns['part_At_times_u']((2, [1, 2.5]))
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['part_A_times_u']); compile_typed(ns['part_At_times_u'])
    return ns


def outcome(f, *args):
    try:
        value = f(*args)
        return ('ok', type(value).__name__, repr(value))
    except Exception as error:
        return ('raise', type(error).__name__, str(error))


@pytest.mark.parametrize('case', [
    lambda ns: [outcome(ns['part_A_times_u'], (i, [1.0] * 40)) for i in range(40)],
    lambda ns: [outcome(ns['part_At_times_u'], (i, [float(k) / 3 for k in range(25)])) for i in range(25)],
    lambda ns: outcome(ns['part_A_times_u'], (3, [])),                       # stays int 0
    lambda ns: outcome(ns['part_A_times_u'], (3, [1, 2, 3])),                # int elements
    lambda ns: outcome(ns['part_A_times_u'], (3, (1.0, 2.0))),               # tuple, not list
    lambda ns: outcome(ns['part_A_times_u'], (2 ** 40, [1.0, 2.0])),        # int overflow inside eval_A
    lambda ns: outcome(ns['part_A_times_u'], (2 ** 70, [1.0])),              # non-compact int
    lambda ns: outcome(ns['part_A_times_u'], (3, [1.0, 'x', 2.0])),          # TypeError from the interpreter
    lambda ns: outcome(ns['part_A_times_u'], (3, [float('nan'), 1.0])),
    lambda ns: outcome(ns['part_A_times_u'], (-1, [1.0, 2.0])),              # eval_A(-1, 0) divides by zero
    lambda ns: (ns.__setitem__('eval_A', lambda i, j: i - j), outcome(ns['part_A_times_u'], (3, [1.0, 2.0])))[1],
    lambda ns: (setattr(ns['eval_A'], '__code__', (lambda i, j: i * j).__code__), outcome(ns['part_A_times_u'], (3, [1.0, 2.0])))[1],
])
def test_spectral_matches_cpython(case):
    assert case(spectral(True)) == case(spectral(False))


FANNKUCH = '''
def fannkuch(n):
    count = list(range(1, n + 1))
    max_flips = 0
    m = n - 1
    r = n
    perm1 = list(range(n))
    perm = list(range(n))
    perm1_ins = perm1.insert
    perm1_pop = perm1.pop
    while 1:
        while r != 1:
            count[r - 1] = r
            r -= 1
        if perm1[0] != 0 and perm1[m] != m:
            perm = perm1[:]
            flips_count = 0
            k = perm[0]
            while k:
                perm[:k + 1] = perm[k::-1]
                flips_count += 1
                k = perm[0]
            if flips_count > max_flips:
                max_flips = flips_count
        while r != n:
            perm1_ins(r, perm1_pop(0))
            count[r] -= 1
            if count[r] > 0:
                break
            r += 1
        else:
            return max_flips
'''


def fannkuch_ns(compiled):
    ns = {}
    exec(compile(FANNKUCH, '<fannkuch>', 'exec'), ns)
    ns['fannkuch'](6)
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['fannkuch'])
    return ns


@pytest.mark.parametrize('arg', [1, 2, 3, 5, 7, 8, 0, -1, 2.0, 'x', True])
def test_fannkuch_matches_cpython(arg):
    assert outcome(fannkuch_ns(True)['fannkuch'], arg) == outcome(fannkuch_ns(False)['fannkuch'], arg)


def test_fannkuch_list_builtin_replaced():
    results = []
    for compiled in (True, False):
        ns = fannkuch_ns(compiled)
        ns['list'] = lambda it: [x for x in it]
        results.append(outcome(ns['fannkuch'], 6))
    assert results[0] == results[1]


SCALE = '''
def scale(xs, ys, k, n):
    for i in range(n):
        for j in range(3):
            xs[j] = xs[j] * k + ys[j]
'''


def scale_ns(compiled):
    ns = {}
    exec(compile(SCALE, '<scale>', 'exec'), ns)
    ns['scale']([1.0, 2.0, 3.0], [0.5, 0.25, 0.125], 1.5, 3)
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['scale'])
    return ns


def shared():
    a = 2.5
    return [a, a, a]


@pytest.mark.parametrize('make', [
    lambda: ([1.0, 2.0, 3.0], [0.5, 0.25, 0.125]),
    lambda: ([float('nan'), -0.0, 3.0], [0.0, -0.0, float('inf')]),
    lambda: (shared(), shared()),
    lambda: ([1.0, 2, 3.0], [0.5, 0.25, 0.125]),                 # int: boxed path / deopt
    lambda: ([1.0] * 40, [0.5] * 40),                            # too long to adopt
    lambda: ([1.0, 2.0], [0.5, 0.25, 0.125]),                     # IndexError from the interpreter
])
def test_adopted_lists_match_cpython(make):
    results = []
    for compiled in (True, False):
        xs, ys = make()
        same = make()
        if make is not None and len(xs) == 3 and xs[0] == 1.0 and xs[1] == 2.0:
            pass
        out = outcome(scale_ns(compiled)['scale'], xs, ys, 1.0000001, 50)
        results.append((out, repr(xs), repr(ys), [type(x) for x in xs]))
    assert results[0] == results[1]


def test_same_list_twice_matches_cpython():
    results = []
    for compiled in (True, False):
        xs = [1.0, 2.0, 3.0]
        out = outcome(scale_ns(compiled)['scale'], xs, xs, 0.5, 20)
        results.append((out, repr(xs)))
    assert results[0] == results[1]


ROTATE = '''
def rotate(xs, k, n):
    pop = xs.pop
    ins = xs.insert
    total = 0
    for i in range(n):
        ins(k, pop(0))
        xs[0] = xs[0] + 1
        total += xs[k]
        if xs[1] > 100:
            xs[1] = 0
    return total
'''


def rotate_ns(compiled):
    ns = {}
    exec(compile(ROTATE, '<rotate>', 'exec'), ns)
    ns['rotate']([1, 2, 3, 4], 2, 5)
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['rotate'])
    return ns


@pytest.mark.parametrize('make,k', [
    (lambda: [1, 2, 3, 4, 5], 3),
    (lambda: [1, 2, 3, 4, 5], -2),
    (lambda: [2 ** 40, -7, 3, 2 ** 61, 5], 2),       # big but compact-or-not ints
    (lambda: [2 ** 70, 1, 2, 3], 1),                  # non-compact: not adopted
    (lambda: [1, 2.5, 3, 4], 2),                      # float inside: not adopted
    (lambda: list(range(40)), 7),                     # capacity too large to adopt
    (lambda: [1, 2], 9),                              # insert past the end
    (lambda: [255, 256, 257, -5, -6], 2),             # around the small-int cache edges
])
def test_int_lists_match_cpython(make, k):
    results = []
    for compiled in (True, False):
        xs = make()
        out = outcome(rotate_ns(compiled)['rotate'], xs, k, 300)
        results.append((out, repr(xs), [type(x) for x in xs]))
    assert results[0] == results[1]


PARTIAL = '''
def p1(data, *, scale=1.0, **opts):
    cfg = {'k': 2, **opts}
    total = 0.0
    for x in data:
        total += x * scale
    label = 'sum=%r' % total
    return total, cfg['k'], label

def p2(xs):
    try:
        s = 0
        for x in xs:
            s += x * x
    except TypeError:
        return -1
    return s

def p3(xs):
    seen = {}
    s = 0.0
    for x in xs:
        s += x
        seen[x] = 1
    return s, len(seen)

def p4(xs, limit):
    out = []
    t = 0
    for x in xs:
        t += x
        if t > limit:
            out.append(t)       # rare branch through an unsupported call
            t = 0
    return t, out
'''


def partial_ns(compiled):
    ns = {}
    exec(compile(PARTIAL, '<partial>', 'exec'), ns)
    ns['p1']([1.0, 2.0], scale=0.5); ns['p2']([1, 2]); ns['p3']([1.0]); ns['p4']([1, 2, 3], 4)
    if compiled:
        from recompyler.ir.typed import compile_typed
        from recompyler.ir.builder import UnsupportedBytecode
        for name in ('p1', 'p2', 'p3', 'p4'):
            try:
                compile_typed(ns[name])
            except UnsupportedBytecode:
                pass
    return ns


@pytest.mark.parametrize('call', [
    lambda ns: outcome(lambda: ns['p1']([float(i) for i in range(5000)], scale=0.5, extra=1)),
    lambda ns: outcome(lambda: ns['p1']([1.0, 2, 3.5, -0.0])),
    lambda ns: outcome(lambda: ns['p1']([1.0, 'x'])),
    lambda ns: outcome(lambda: ns['p2'](list(range(5000)))),
    lambda ns: outcome(lambda: ns['p2']([1, 2, 'x'])),
    lambda ns: outcome(lambda: ns['p2']([2 ** 40, 2 ** 40])),
    lambda ns: outcome(lambda: ns['p3']([float(i % 7) for i in range(3000)])),
    lambda ns: outcome(lambda: ns['p4'](list(range(4000)), 1000)),
    lambda ns: outcome(lambda: ns['p4']([1, 2, 'x'], 1000)),
])
def test_partial_matches_cpython(call):
    assert call(partial_ns(True)) == call(partial_ns(False))


SYNC = '''
import sys
LOG = []

def poke(n):
    if n == 3:
        sys._getframe(1).f_locals['total'] = 100.0     # PEP 667 write-through into the caller
    return n

def s1(n):
    total = 0.0
    for i in range(n):
        total += poke(i)
    return total

def helper(x):
    return x * 2

def rebinder(x):
    global helper
    if x == 5:
        helper = lambda y: -y
    return 0

def s2(n):
    t = 0
    for i in range(n):
        t += helper(i) + rebinder(i)
    return t

def grow(xs, k):
    if k == 2:
        xs.append(9.0)
    return 0.0

def s3(xs, n):
    for k in range(n):
        xs[0] = xs[0] * 0.5 + grow(xs, k)
    return xs

def boom(i):
    if i == 7:
        raise ValueError('boom %d' % i)
    return i

def s4(n):
    acc = 0
    try:
        for i in range(n):
            acc += boom(i)
    except ValueError as error:
        return acc, str(error), error.__traceback__.tb_next.tb_frame.f_code.co_name, error.__traceback__.tb_lineno
    return acc

class Noisy:
    def __init__(self, tag): self.tag = tag
    def __del__(self): LOG.append(self.tag)

def s5(n):
    keep = None
    for i in range(n):
        keep = Noisy(i)
        LOG.append(('made', i))
    return len(LOG)

class P:
    def __init__(self, x): self.x = x; self.hits = 0

def s6(points, label):
    out = 0.0
    names = ()
    for p in points:
        p.hits += 1
        out += p.x * 2.0
        if p.x > 1.5:
            names = names + (label + str(p.x),)
        if label in ('a', 'b'):
            out += 1.0
    return out, names, [p.hits for p in points], sorted(points, key=lambda q: -q.x)[0].x

def s7(xs):
    total = 0
    for x in xs:
        total += int(x, base=16)
    return total
'''


def sync_ns(compiled):
    ns = {'__name__': 'syncmod'}
    exec(compile(SYNC, '<sync>', 'exec'), ns)
    for name, call in [('s1', lambda f: f(2)), ('s2', lambda f: f(2)), ('s3', lambda f: f([1.0, 2.0], 1)),
                       ('s4', lambda f: f(3)), ('s5', lambda f: f(2)), ('s6', lambda f: f([ns['P'](1.0)], 'a')),
                       ('s7', lambda f: f(['a', 'ff']))]:
        call(ns[name])
    del ns['LOG'][:]
    ns['helper'] = lambda x: x * 2 if False else x * 2
    if compiled:
        from recompyler.ir.typed import compile_typed
        from recompyler.ir.builder import UnsupportedBytecode
        for name in ('s1', 's2', 's3', 's4', 's5', 's6', 's7'):
            try:
                compile_typed(ns[name])
            except UnsupportedBytecode:
                pass
    return ns


@pytest.mark.parametrize('call', [
    lambda ns: outcome(ns['s1'], 10),
    lambda ns: outcome(ns['s2'], 10),
    lambda ns: outcome(ns['s3'], [1.0, 2.0, 3.0], 6),
    lambda ns: outcome(ns['s4'], 20),
    lambda ns: (outcome(ns['s5'], 5), list(ns['LOG'])),
    lambda ns: outcome(ns['s6'], [ns['P'](1.0), ns['P'](2.0), ns['P'](3.0)], 'a'),
    lambda ns: outcome(ns['s6'], [ns['P'](1.0), ns['P'](2.0)], 'z'),
    lambda ns: outcome(ns['s7'], ['1', 'a', 'ff', '10']),
    lambda ns: outcome(ns['s7'], ['1', 'zz']),
])
def test_sync_points_match_cpython(call):
    assert call(sync_ns(True)) == call(sync_ns(False))


def test_frame_writes_share_boxing_and_reload_changed_locals():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip("requires fork native frames")

    def transform(x, y, text, observe):
        a = x + 7
        b = y * 2.5
        label = text.strip()
        observe()
        a += 3
        b -= 1.25
        observe()
        return a + b, label

    def exercise(change):
        seen = []

        def observe():
            frame = sys._getframe(1)
            seen.append((frame.f_locals['a'], frame.f_locals['b'], frame.f_locals['label']))
            if change and len(seen) == 1:
                frame.f_locals[change] = {'a': -0.5, 'b': 9, 'label': 'Δ'}[change]

        return transform(1000, 2.0, ' sample ', observe), seen

    for _ in range(60):
        exercise(None)
    cases = (None, 'a', 'b', 'label')
    expected = [exercise(change) for change in cases]
    entries = typed.compile_typed(transform)
    try:
        assert [exercise(change) for change in cases] == expected
        module = entries[0][2].module

        def callees(name):
            return [op.callee for block in module.globals[name].blocks
                    for op in block.instructions if op.opname == 'call']

        calls = callees('body')
        for name in ('typed_publish_frame', 'typed_reload_frame'):
            assert calls.count(module.globals[name]) >= 2
            assert 'noinline' in module.globals[name].attributes
        for name in ('typed_frame_i64', 'typed_frame_f64', 'typed_frame_vstr', 'typed_replace_local'):
            assert module.globals[name] in callees('typed_publish_frame')
        for name in ('typed_reload_i64', 'typed_take_local'):
            assert module.globals[name] in callees('typed_reload_frame')
        # Each generic call has one implementation, even when its arguments
        # decide at run time whether a frame sync is necessary.
        assert calls.count(module.globals['PyObject_Vectorcall']) == 2
    finally:
        typed._HANDLES.pop(transform).close()


@pytest.mark.parametrize("width", [2, 66])
def test_callback_frame_keeps_live_edits_across_two_sites(width):
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip("requires fork native frames")
    # Cross both the packed mask and private helper signature limits.
    namespace = {}
    fields = ''.join(f'    v{i} = n + {i}\n' for i in range(width))
    exec("def apply(n, observer, token):\n" + fields + """
    value = n * 3
    saved = token
    observer()
    value += 2
    observer()
    return saved, value, v0
""", namespace)
    apply = namespace["apply"]
    first, second = object(), object()

    def run(change):
        seen = []

        def observer():
            local = sys._getframe(1).f_locals
            seen.append((local["saved"], local["value"], local["v0"]))
            if len(seen) == 1:
                local["saved"] = second
                local["value"] = change
            else:
                local["v0"] = -1

        return apply(900, observer, first), seen

    for _ in range(50):
        run(3000)
    changes = (3000, 1 << 90, 0.25)
    expected = [run(change) for change in changes]
    entries = typed.compile_typed(apply)
    try:
        assert [run(change) for change in changes] == expected
        module = entries[0][2].module
        for name in ("typed_publish_frame", "typed_reload_frame"):
            assert (name in module.globals) == (width == 2)
    finally:
        typed._HANDLES.pop(apply).close()


def test_generic_lookup_resident_equality_runs_once_with_live_locals():
    from collections import defaultdict
    from recompyler.ir import typed

    def lookup(items, x):
        state = x + 70
        value = items[3]
        return state, value

    def contains(items, x):
        state = x + 70
        value = 3 in items
        return state, value

    events = []

    class Key:
        def __hash__(self):
            return 3

        def __eq__(self, other):
            frame = sys._getframe(1)
            events.append(frame.f_locals.get('state'))
            frame.f_locals['state'] = 333
            return True

    def factory():
        events.append('missing')
        return 12

    for fn in (lookup, contains):
        # Exercise generic C API lowering independently of adaptive opcodes.
        typed.compile_typed(fn, _feedback={id(fn.__code__): {}})
        try:
            rows = [{Key(): 7}, defaultdict(factory, {Key(): 7})]
            if fn is contains:
                rows.extend(({Key()}, frozenset({Key()})))
            for items in rows:
                events.clear()
                assert fn(items, 1000) == (333, 7 if fn is lookup else True)
                assert events == [1070]
            events.clear()
            assert fn(defaultdict(factory), 1000) == (1070, 12 if fn is lookup else False)
            assert events == (['missing'] if fn is lookup else [])
        finally:
            typed._HANDLES.pop(fn).close()


def test_typed_callback_checks_share_arity_and_preserve_frame():
    from recompyler.ir import typed

    def request(first, second, third, x):
        state = x + 70
        a = first(3)
        b = second(3)
        c = third(3, 4)
        return state, a, b, c

    events = []

    class Key:
        def __eq__(self, other):
            caller = sys._getframe(1)
            events.append(caller.f_locals.get('state'))
            caller.f_locals['state'] = 444
            return True

        def __hash__(self):
            return 3

    def exercise():
        events.clear()
        results = []
        for method in ([Key()].count, (Key(),).index, {Key()}.add, {Key(): 7}.get):
            results.append(request(abs, method, max, 1000))
        return results, events.copy()

    for _ in range(80):
        request(abs, [4].count, max, 1000)
    expected = exercise()
    entries = typed.compile_typed(request)
    try:
        assert exercise() == expected
        module = entries[0][2].module
        calls = [op.callee for block in module.globals['body'].blocks
                 for op in block.instructions if op.opname == 'call']
        assert calls.count(module.globals['typed_callable_1']) == 2
        assert calls.count(module.globals['typed_callable_2']) == 1
    finally:
        typed._HANDLES.pop(request).close()


def test_typed_call_releases_last_bound_method_with_frame_visible():
    import weakref
    from recompyler.ir import typed

    def invoke(factory, x):
        state = x + 1
        result = factory()(1)
        return state, result

    mapping = {1: 2}
    refs = []
    events = []

    def make():
        def released(ref):
            frame = sys._getframe(1)
            events.append(frame.f_locals.get('state'))
            frame.f_locals['state'] = 777

        method = mapping.get
        refs.append(weakref.ref(method, released))
        return method

    for _ in range(80):
        assert invoke(make, 1000) == (777, 2)
    events.clear()
    typed.compile_typed(invoke)
    try:
        assert invoke(make, 1000) == (777, 2)
        assert events == [1001]
        assert refs[-1]() is None
    finally:
        typed._HANDLES.pop(invoke).close()


def test_generic_call_reloads_iterator_and_propagates_failure_once():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip("requires fork native frames")

    def traverse(items, visit):
        total = 0
        for item in items:
            total += visit(item)
        return total

    def exercise(mode):
        events = []
        it = iter([1001, 1002, 1003, 1004])

        def visit(x):
            frame = sys._getframe(1)
            events.append((x, frame.f_locals['total']))
            if x == 1002:
                if mode == 'advance':
                    events.append(next(it))
                elif mode == 'raise':
                    raise ValueError(x)
                elif mode == 'replace':
                    frame.f_locals['total'] = -(1 << 80)
            return x

        try:
            result = traverse(it, visit)
        except ValueError as exc:
            result = exc.args
        return result, events, list(it)

    for _ in range(64):
        exercise('normal')
    modes = ('normal', 'advance', 'raise', 'replace', 'normal')
    expected = [exercise(mode) for mode in modes]
    entries = typed.compile_typed(traverse)
    try:
        assert [exercise(mode) for mode in modes] == expected
        assert any('PyObject_Vectorcall' in entry.module.globals for _, _, entry in entries)
    finally:
        typed._HANDLES.pop(traverse).close()


COVER = '''
from fractions import Fraction

def c1(n):
    k = 3
    def add(x):
        return x + k
    total = 0
    for i in range(n):
        total += add(i)
        if i == 5:
            k = 10          # cell rebinding seen by the closure
    return total, k

def c2(items, width):
    out = []
    for name, value in items.items():
        out.append(f"{name!r:>{width}}={value:.3f}|{value}")
    return "".join(out)

def gen(n, bad):
    for i in range(n):
        if i == bad:
            raise KeyError(i)
        yield i * i

def c3(n, bad):
    s = 0
    try:
        for v in gen(n, bad):
            s += v
    except KeyError as e:
        return 'err', e.args, s
    return s

def pair(i):
    return i, -i

def c4(xs, ys):
    t = 0
    for a, b in zip(xs, ys):
        p, q = pair(a)
        t += p * b + q
    return t, -Fraction(t, 7)

def c5(*args, **kw):
    def inner(*a, **k):
        return len(a), sorted(k)
    r = inner(*args, **kw)
    first = args[0] if args else None
    return r, first
'''


def cover_ns(compiled):
    ns = {'__name__': 'covermod'}
    exec(compile(COVER, '<cover>', 'exec'), ns)
    ns['c1'](3); ns['c2']({'a': 1.0}, 3); ns['c3'](3, 99); ns['c4']([1], [2]); ns['c5'](1, x=2)
    if compiled:
        from recompyler.ir.typed import compile_typed
        from recompyler.ir.builder import UnsupportedBytecode
        for name in ('c1', 'c2', 'c3', 'c4', 'c5'):
            try:
                compile_typed(ns[name])
            except UnsupportedBytecode:
                pass
    return ns


@pytest.mark.parametrize('call', [
    lambda ns: outcome(ns['c1'], 12),
    lambda ns: outcome(ns['c2'], {'alpha': 1.5, 'b': -2.25, 'gamma': 1e300}, 8),
    lambda ns: outcome(ns['c2'], {'x': 'notnum'}, 3),
    lambda ns: outcome(ns['c3'], 50, 99),
    lambda ns: outcome(ns['c3'], 50, 17),
    lambda ns: outcome(ns['c4'], list(range(100)), list(range(100, 0, -1))),
    lambda ns: outcome(ns['c4'], [1, 2.5, 'x'], [1, 2, 3]),
    lambda ns: outcome(lambda: ns['c5'](1, 2, 3, z=1, a=2)),
    lambda ns: outcome(ns['c5']),
])
def test_coverage_matches_cpython(call):
    assert call(cover_ns(True)) == call(cover_ns(False))


def test_typed_generator_publishes_frame_and_resumes():
    import dis
    import sys
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    def exchange(value):
        sent = yield value
        try:
            yield sent
        except LookupError:
            yield sys.exception()
        finally:
            closed.append('closed')

    closed = []
    marker = float('123.25')
    with pytest.raises(typed.UnsupportedBytecode, match='generator installation is opt-in'):
        typed.compile_typed(exchange)
    entries = typed.compile_typed(exchange, generators=True)
    assert {event for event, _, _ in entries} == {1, 2}
    gen = exchange(marker)
    assert next(gen) is marker
    expected = next(i.offset for i in dis.get_instructions(exchange) if i.opname == 'YIELD_VALUE')
    assert gen.gi_frame.f_lasti == expected + 2
    assert gen.gi_frame.f_locals['value'] is marker

    sent = object()
    assert gen.send(sent) is sent
    assert gen.gi_frame.f_locals['sent'] is sent
    thrown = LookupError('injected')
    assert gen.throw(thrown) is thrown
    gen.close()
    assert closed == ['closed']


def test_typed_generator_yield_from_preserves_delegate_and_return_value():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    def delegate(source):
        return (yield from source)

    class Source:
        def __iter__(self):
            return self

        def __next__(self):
            return self.send(None)

        def send(self, value):
            if value is None:
                return 'ready'
            raise StopIteration(value)

    typed.compile_typed(delegate, generators=True)
    source = Source()
    gen = delegate(source)
    assert next(gen) == 'ready'
    assert gen.gi_yieldfrom is source
    value = object()
    with pytest.raises(StopIteration) as stopped:
        gen.send(value)
    assert stopped.value.value is value
    assert gen.gi_yieldfrom is None


def test_typed_generator_expression_uses_live_closure_and_matching_globals(monkeypatch):
    import types
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    from recompyler.ir import _fork_entry_native, fork_entry

    namespace = {'offset': 2.5}
    exec('def make(values, scale): return (x * scale + offset for x in values)', namespace)
    make = namespace['make']
    assert list(make([2.0, 4.0], 0.5)) == [3.5, 4.5]

    handles = []
    install = _fork_entry_native.install

    def count_entries(function, code, entries, observed, provider, count, *options):
        handle = install(function, code, entries, observed, provider, True, *options)
        handles.append((code, handle))
        return handle

    monkeypatch.setattr(_fork_entry_native, 'install', count_entries)
    typed.compile_typed(make, generators=True)
    nested = next(handle for code, handle in handles if code.co_name == '<genexpr>')
    other = types.FunctionType(make.__code__, {'offset': 100.0})
    assert list(other([2.0, 4.0], 0.5)) == [101.0, 102.0]
    assert fork_entry.stats(nested)['calls'] == 0
    assert list(make([2.0, 4.0], 0.5)) == [3.5, 4.5]
    assert list(make([2.0, 4.0], 1.5)) == [5.5, 8.5]
    stats = fork_entry.stats(nested)
    assert (stats['start'], stats['resume'], stats['yield']) == (2, 4, 4)


def test_typed_generator_tuple_delegation_suspends_natively(monkeypatch):
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    from recompyler.ir import _fork_entry_native, fork_entry

    def delegate(values):
        yield from values

    install = _fork_entry_native.install

    def count_entries(function, code, entries, observed, provider, count, *options):
        return install(function, code, entries, observed, provider, True, *options)

    monkeypatch.setattr(_fork_entry_native, 'install', count_entries)
    typed.compile_typed(delegate, generators=True)
    a, b = object(), object()
    gen = delegate((a, b))
    assert next(gen) is a
    assert type(gen.gi_yieldfrom) is type(iter(()))
    assert next(gen) is b
    assert list(gen) == []
    assert fork_entry.stats(typed._HANDLES[delegate])['yield'] == 2


def test_typed_generator_preserves_a_captured_argument_cell():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    def capture(value):
        yield value
        value = yield value
        yield lambda: value

    typed.compile_typed(capture, generators=True)
    original, replacement = object(), object()
    gen = capture(original)
    assert next(gen) is original
    assert next(gen) is original
    read = gen.send(replacement)
    assert read() is replacement
    assert gen.gi_frame.f_locals['value'] is replacement


def test_typed_generator_releases_dynamic_code_and_globals():
    import gc
    import weakref
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    def compile_dynamic():
        namespace = {'marker': object()}
        exec('def selected(): yield marker', namespace)
        selected = namespace['selected']
        assert typed.compile_typed(selected, generators=True)
        assert next(selected()) is namespace['marker']
        return weakref.ref(selected), weakref.ref(selected.__code__)

    function_ref, code_ref = compile_dynamic()
    gc.collect()
    assert function_ref() is None
    assert code_ref() is None


def test_typed_generator_declines_an_interpreted_method_stack():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    class Box:
        def method(self, value):
            return value

    def selected(box):
        return box.method((yield 9))

    gen = selected(Box())
    assert next(gen) == 9
    typed.compile_typed(selected, generators=True)
    value = object()
    with pytest.raises(StopIteration) as done:
        gen.send(value)
    assert done.value.value is value


def test_typed_difflib_rebind_keeps_small_integer_dicts_native(monkeypatch):
    import difflib
    import dis
    import random
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork loop entries')

    rng = random.Random(3)
    words = [''.join(rng.choice('abcdefgh') for _ in range(rng.randint(2, 9)))
             for _ in range(700)]

    def ratio():
        return difflib.SequenceMatcher(None, words[:600], words[100:700]).ratio()

    expected = ratio()
    for _ in range(30):
        assert ratio() == expected
    function = difflib.SequenceMatcher.find_longest_match
    rebind = next(i.offset for i in dis.get_instructions(function)
                  if i.opname == 'STORE_FAST' and i.argval == 'j2lenget')
    def with_colliding_key():
        calls = []

        class Collision:
            def __hash__(self):
                return hash('x')

            def __eq__(self, other):
                caller = sys._getframe(1)
                calls.append((other, caller.f_locals['i']))
                return False

        matcher = difflib.SequenceMatcher(None, ['x'] * 20, [Collision()])
        return matcher.find_longest_match(0, 20, 0, 1), calls

    expected_callbacks = with_colliding_key()
    monkeypatch.setattr(typed, '_DEOPT_TRACE', None)
    monkeypatch.setattr(typed, '_DEOPT_TRACE_ADDRESS', 0)
    trace = typed.trace_deopts()
    typed.compile_typed(function)
    try:
        assert ratio() == expected
        assert trace[rebind] == 0
        assert with_colliding_key() == expected_callbacks
    finally:
        typed._HANDLES.pop(function).close()


def test_typed_dict_item_loop_runs_without_frame_sync(monkeypatch):
    import dis
    from recompyler.ir import typed

    def total(mapping):
        result = 0
        for key, value in mapping.items():
            result += key + value
        return result

    mapping = dict(enumerate(range(40, 60)))
    del mapping[3]
    expected = total(mapping)
    for _ in range(30):
        assert total(mapping) == expected
    monkeypatch.setattr(typed, '_SYNC_TRACE', None)
    monkeypatch.setattr(typed, '_SYNC_TRACE_ADDRESS', 0)
    trace = typed.trace_syncs()
    typed.compile_typed(total)
    try:
        assert total(mapping) == expected
        iteration = next(i.offset for i in dis.get_instructions(total) if i.opname == 'FOR_ITER')
        assert iteration not in trace
    finally:
        typed._HANDLES.pop(total).close()


def test_typed_dict_item_loop_preserves_mutation_and_finalizer_order():
    from recompyler.ir import typed

    def visit(mapping, change):
        for key, value in mapping.items():
            change(key)
            value = None

    def exercise(mode):
        events = []

        class Value:
            def __del__(self):
                events.append('finalize')

        mapping = {1: Value(), 2: 0}

        def change(key):
            events.append(key)
            if key == 1:
                del mapping[key]
                if mode == 'same size':
                    mapping[3] = 0

        try:
            visit(mapping, change)
        except RuntimeError as error:
            events.append(str(error))
        return events

    for _ in range(30):
        visit({1: 2}, lambda key: None)
    expected = {mode: exercise(mode) for mode in ('same size', 'smaller')}
    typed.compile_typed(visit)
    try:
        assert {mode: exercise(mode) for mode in expected} == expected
    finally:
        typed._HANDLES.pop(visit).close()


def test_typed_method_rebind_exposes_new_local_to_weakref_callback():
    import sys
    import weakref
    from recompyler.ir import typed

    def replace(receiver, watch):
        method = receiver.get
        watch(method)
        method = None
        return method

    def exercise():
        events = []
        refs = []

        def watch(method):
            def released(ref):
                events.append(sys._getframe(1).f_locals['method'])

            refs.append(weakref.ref(method, released))

        assert replace({}, watch) is None
        assert refs[0]() is None
        return events

    for _ in range(30):
        replace({}, lambda method: None)
    assert exercise() == [None]
    typed.compile_typed(replace)
    try:
        assert exercise() == [None]
    finally:
        typed._HANDLES.pop(replace).close()


def test_typed_dict_lookup_handles_unbound_descriptor_and_sparse_table(monkeypatch):
    import dis
    from recompyler.ir import typed

    def invoke(descriptor, mapping):
        return descriptor(mapping, 3)

    def lookup(mapping):
        return mapping.get(3)

    dense = {3: 4}
    sparse = dict.fromkeys(range(100), 4)
    for key in range(100):
        if key != 3:
            del sparse[key]

    for _ in range(20):
        assert invoke(dict.get, dense) == lookup(dense) == 4
    typed.compile_typed(invoke)
    try:
        assert invoke(dict.get, dense) == 4
    finally:
        typed._HANDLES.pop(invoke).close()

    monkeypatch.setattr(typed, '_SYNC_TRACE', None)
    monkeypatch.setattr(typed, '_SYNC_TRACE_ADDRESS', 0)
    trace = typed.trace_syncs()
    typed.compile_typed(lookup)
    try:
        call = next(i.offset for i in dis.get_instructions(lookup) if i.opname == 'CALL')
        assert lookup(dense) == 4
        assert call not in trace
        assert lookup(sparse) == 4
        assert trace[call][0] == 1
    finally:
        typed._HANDLES.pop(lookup).close()



def test_typed_list_tail_move_preserves_order_and_fallbacks(monkeypatch):
    from recompyler.ir import typed

    def move(chunks, line, width):
        used = 0
        while chunks:
            length = len(chunks[-1])
            if used + length > width:
                break
            line.append(chunks.pop())
            used += length
        return used

    items = ['prefix', '長' * 300, 'a', 'bc', 'def', 'g']
    for _ in range(40):
        assert move(items.copy(), [], 310) == 307

    events = []

    class Source(list):
        def __getitem__(self, index):
            events.append(('get', index))
            return super().__getitem__(index)

        def pop(self):
            events.append('pop')
            return super().pop()

    class Target(list):
        def append(self, item):
            events.append(('append', item))
            super().append(item)

    def exercise(source, destination, width):
        events.clear()
        result = move(source, destination, width)
        return result, type(result), list(source), list(destination), events.copy()

    def scenarios():
        return [
            exercise(items.copy(), [], 310),
            exercise(['é', ''], [], 1),
            exercise(Source(['a', 'bc']), Target(), 2),
            exercise(['a', 'bc'], Target(), 3),
        ]

    expected = scenarios()
    entries = typed.compile_typed(move)
    try:
        assert scenarios() == expected
        line = []
        chunks = [None]
        with pytest.raises(TypeError):
            move(chunks, line, 5)
        assert chunks == [None] and not line
        with monkeypatch.context() as patch:
            def replace_len(value):
                events.append(('len', value))
                return 3

            patch.setitem(move.__globals__, 'len', replace_len)
            assert exercise(['a', 'bc'], [], 4) == (3, int, ['a'], ['bc'], [('len', 'bc'), ('len', 'a')])
        if typed._on_fork():
            assert any(event == 4 for event, _, _ in entries)
    finally:
        typed._HANDLES.pop(move).close()


def test_typed_side_exit_preserves_false_stack_word():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip("requires fork native frames")

    def round_is_over(acted, bets):
        over = acted[0] and acted[1] and bets[0] == bets[1]
        return 17 if over else 23

    for _ in range(200):
        assert round_is_over([True, True], [1, 1]) == 17
        assert round_is_over([False, True], [1, 1]) == 23
    typed.compile_typed(round_is_over)
    assert round_is_over([False, True], [1, 1]) == 23
    assert round_is_over([True, True], [1, 1]) == 17


def test_typed_readonly_list_loop_skips_shadow_adoption():
    from llvmlite import binding
    from recompyler.ir import typed

    def dot(a, b):
        s = 0.0
        for i in range(len(a)):
            s += a[i] * b[i]
        return s

    xs = [float(i) * 0.25 for i in range(64)]
    ys = [float(i) * 0.5 for i in range(64)]
    expected = dot(xs, ys)
    for _ in range(10):
        assert dot(xs, ys) == expected
    entries = typed.compile_typed(dot)
    try:
        assert dot(xs, ys) == expected
        # Tuple fallback and non-float element must still deopt cleanly.
        assert dot(tuple(xs), tuple(ys)) == expected
        assert dot([1, 2, 3], [4.0, 5.0, 6.0]) == 32.0
        with pytest.raises(IndexError):
            dot([1.0, 2.0], [1.0])
        binding.initialize_native_target()
        binding.initialize_native_asmprinter()
        tm = binding.Target.from_default_triple().create_target_machine(opt=3)
        asm = tm.emit_assembly(entries[0][2].native_module)
        body = asm[asm.index('body:'):]
        assert 'typed_adopt' not in body
        assert '__chkstk' not in body
    finally:
        typed._HANDLES.pop(dot).close()


def test_typed_nonneg_index_preserves_negative_wrap_and_bounds():
    from recompyler.ir import typed

    def indexed(lst, idx):
        total = lst[0] + lst[-1]
        for i in range(len(lst)):
            total += lst[i]
        return total + lst[idx]

    data = [1.5, 2.5, 3.5, 4.5]
    expected = {k: indexed(data, k) for k in range(-len(data), len(data))}
    for _ in range(10):
        indexed(data, 1)
    typed.compile_typed(indexed)
    try:
        for k, want in expected.items():
            assert indexed(data, k) == want
        for bad in (-5, 4):
            with pytest.raises(IndexError):
                indexed(data, bad)
    finally:
        typed._HANDLES.pop(indexed).close()


def test_typed_unboxed_list_pop_deopts_before_mutation_and_avoids_memmove():
    from llvmlite import binding
    from recompyler.ir import typed

    def pop_plus_one(lst):
        pop = lst.pop
        return pop(0) + 1

    for _ in range(10):
        assert pop_plus_one([10, 20, 30]) == 11
    entries = typed.compile_typed(pop_plus_one)
    try:
        assert pop_plus_one([10, 20, 30]) == 11
        # Non-compact int must deopt BEFORE mutating and pop only once.
        big = [1 << 40, 2, 3]
        assert pop_plus_one(big) == (1 << 40) + 1
        assert big == [2, 3]
        # Non-int element must pop once and raise TypeError on + 1.
        mixed = ['x', 2, 3]
        with pytest.raises(TypeError):
            pop_plus_one(mixed)
        assert mixed == [2, 3]
        binding.initialize_native_target()
        binding.initialize_native_asmprinter()
        tm = binding.Target.from_default_triple().create_target_machine(opt=3)
        asm = tm.emit_assembly(entries[0][2].native_module)
        assert 'memmove' not in asm
    finally:
        typed._HANDLES.pop(pop_plus_one).close()


def test_typed_float_modulo_and_minmax_abs_bit_exact():
    import math
    import struct
    from recompyler.ir import typed

    def bits(x):
        return struct.unpack('!Q', struct.pack('!d', x))[0]

    def fmod_fn(x, y):
        return x % y

    def minmax_abs_f(a, b, c):
        return min(a, b, c), max(a, b, c), abs(a)

    def minmax_abs_i(a, b):
        return min(a, b), max(a, b), abs(a)

    for _ in range(10):
        fmod_fn(3.5, 1.0)
        minmax_abs_f(1.0, 2.0, 3.0)
        minmax_abs_i(1, 2)

    typed.compile_typed(fmod_fn)
    typed.compile_typed(minmax_abs_f)
    typed.compile_typed(minmax_abs_i)
    try:
        fvals = [0.0, -0.0, 1.0, -1.0, 3.0, -3.0, 1e-17, -1e-17, 5e-324, -5e-324,
                 math.pi, -math.pi, float('inf'), float('-inf'), float('nan')]
        for x in fvals:
            for y in fvals:
                if y == 0.0:
                    with pytest.raises(ZeroDivisionError):
                        fmod_fn(x, y)
                else:
                    want = x % y
                    got = fmod_fn(x, y)
                    if math.isnan(want):
                        assert math.isnan(got)
                    else:
                        assert bits(got) == bits(want)
        mm_vals = [0.0, -0.0, 1.0, -1.0, float('inf'), float('-inf'), float('nan')]
        for a in mm_vals:
            for b in mm_vals:
                for c in mm_vals:
                    want = (min(a, b, c), max(a, b, c), abs(a))
                    got = minmax_abs_f(a, b, c)
                    for w, g in zip(want, got):
                        if math.isnan(w):
                            assert math.isnan(g)
                        else:
                            assert bits(g) == bits(w)
        for a in (0, 1, -1, -(1 << 63), (1 << 63) - 1, -(1 << 70)):
            for b in (0, 1, -1, -(1 << 63), (1 << 63) - 1, 1 << 70):
                assert minmax_abs_i(a, b) == (min(a, b), max(a, b), abs(a))
    finally:
        for fn in (fmod_fn, minmax_abs_f, minmax_abs_i):
            typed._HANDLES.pop(fn).close()


def test_typed_pow2_floordiv_mod_unbox_int_and_bitmask_locals():
    from recompyler.ir import typed

    def pow2_ops(x):
        return x // 2, x % 2, x // 4, x % 4, x // 8, x % 8

    def sum_signed_ints(lst):
        total = 0
        for i in range(len(lst)):
            total += lst[i]
        return total

    def maybe_unbound(flag):
        if flag:
            x = 1.5
        return x

    for _ in range(10):
        pow2_ops(7)
        sum_signed_ints([0, 1, -1, 5])
        maybe_unbound(True)

    typed.compile_typed(pow2_ops)
    typed.compile_typed(sum_signed_ints)
    typed.compile_typed(maybe_unbound)
    try:
        for x in (0, 1, -1, 2, -2, 3, -3, 7, -7, 8, -8, -9, (1 << 30) - 1, -((1 << 30) - 1),
                  -(1 << 63), (1 << 63) - 1):
            assert pow2_ops(x) == (x // 2, x % 2, x // 4, x % 4, x // 8, x % 8)
        edge_ints = [0, int('0'), 1, -1, 256, -5, (1 << 30) - 1, -((1 << 30) - 1)]
        assert sum_signed_ints(edge_ints) == sum(edge_ints)
        # Non-compact ints (>= 2**30) must deopt cleanly and stay exact.
        big_ints = [0, 1 << 30, -(1 << 30), 1 << 70]
        assert sum_signed_ints(big_ints) == sum(big_ints)
        assert maybe_unbound(True) == 1.5
        with pytest.raises(UnboundLocalError):
            maybe_unbound(False)
    finally:
        for fn in (pow2_ops, sum_signed_ints, maybe_unbound):
            typed._HANDLES.pop(fn).close()


def test_typed_contiguous_buffers_array_bytes_bytearray():
    import array
    from recompyler.ir import typed

    def dot_d(a, b):
        s = 0.0
        for i in range(len(a)):
            s += a[i] * b[i]
        return s

    def saxpy_d(alpha, x, y):
        for i in range(len(x)):
            y[i] = alpha * x[i] + y[i]

    def sum_buf(buf):
        s = 0
        for i in range(len(buf)):
            s += buf[i]
        return s

    def write_buf(buf, delta):
        for i in range(len(buf)):
            buf[i] = buf[i] + delta

    def neg_idx_buf(buf, idx):
        return buf[idx] + buf[-1]

    ad = array.array('d', [1.25, -2.5, 3.75, 4.0])
    bd = array.array('d', [2.0, 4.0, -1.0, 0.5])
    aq = array.array('q', [-10, 0, 1 << 40, -(1 << 45)])
    ai = array.array('i', [-100, 0, 42, (1 << 31) - 1])
    ab = array.array('B', [0, 1, 127, 255])
    bs = bytes([5, 10, 200, 255])
    ba = bytearray([1, 2, 3, 250])

    for _ in range(10):
        dot_d(ad, bd)
        saxpy_d(0.5, ad, array.array('d', bd))
        sum_buf(aq)
        write_buf(array.array('q', [1, 2]), 1)
        neg_idx_buf(aq, 0)

    for fn in (dot_d, saxpy_d, sum_buf, write_buf, neg_idx_buf):
        typed.compile_typed(fn)
    try:
        assert dot_d(ad, bd) == sum(x * y for x, y in zip(ad, bd))
        y = array.array('d', bd)
        saxpy_d(0.5, ad, y)
        assert list(y) == [0.5 * x + y0 for x, y0 in zip(ad, bd)]

        for buf in (aq, ai, ab, bs, ba):
            assert sum_buf(buf) == sum(buf)
            assert neg_idx_buf(buf, -2) == buf[-2] + buf[-1]
        # Unsupported array typecode ('h') must deopt cleanly.
        ah = array.array('h', [-3, 7, 11])
        assert sum_buf(ah) == 15

        wq = array.array('q', [10, -20, 30])
        write_buf(wq, 5)
        assert list(wq) == [15, -15, 35]
        wi = array.array('i', [10, -20, 30])
        write_buf(wi, -5)
        assert list(wi) == [5, -25, 25]
        wb = array.array('B', [1, 2, 3])
        write_buf(wb, 2)
        assert list(wb) == [3, 4, 5]
        wba = bytearray([10, 20, 30])
        write_buf(wba, 5)
        assert list(wba) == [15, 25, 35]

        # Out-of-range writes and out-of-bounds reads must raise exact exceptions.
        with pytest.raises(ValueError):
            write_buf(bytearray([250]), 10)
        with pytest.raises(ValueError):
            write_buf(bytearray([0]), -1)
        with pytest.raises(OverflowError):
            write_buf(array.array('B', [250]), 10)
        with pytest.raises(OverflowError):
            write_buf(array.array('i', [(1 << 31) - 1]), 1)
        with pytest.raises(IndexError):
            neg_idx_buf(bs, 99)
    finally:
        for fn in (dot_d, saxpy_d, sum_buf, write_buf, neg_idx_buf):
            typed._HANDLES.pop(fn).close()


def test_typed_len_sqrt_casts_bitwise_and_2digit_ints():
    import array
    import math
    import struct
    from math import sqrt
    from recompyler.ir import typed

    def bits(x):
        return struct.unpack('!Q', struct.pack('!d', x))[0]

    def all_lens(a, b, c, d, e, f, g, h, k):
        return len(a) + len(b) + len(c) + len(d) + len(e) + len(f) + len(g) + len(h) + len(k)

    def sqrt_fn(x):
        return sqrt(x)

    def cast_fn(i, f):
        return float(i) + float(int(f))

    def bitwise_fn(a, b, s):
        return (a & b), (a | b), (a ^ b), (~a), (a << s), (a >> s)

    def xorshift(seed, n):
        x = seed
        acc = 0
        for _ in range(n):
            x ^= (x << 13) & 0xffffffff
            x ^= x >> 17
            x ^= (x << 5) & 0xffffffff
            acc += x
        return acc

    def set_and(a, b):
        return a & b

    sample = ([1], (1, 2), 'abc', b'abcd', bytearray(5), {1: 1, 2: 2}, {1, 2, 3}, frozenset({1}), array.array('d', [1.0, 2.0]))
    for _ in range(10):
        all_lens(*sample)
        sqrt_fn(4.0)
        cast_fn(3, 2.75)
        bitwise_fn(0x12345678, 0x0f0f0f0f, 3)
        xorshift(2463534242, 20)
        set_and({1, 2}, {2, 3})

    want_xor = xorshift(2463534242, 500)
    deopts = typed.trace_deopts()
    for fn in (all_lens, sqrt_fn, cast_fn, bitwise_fn, xorshift, set_and):
        typed.compile_typed(fn)
    try:
        assert all_lens(*sample) == sum(len(x) for x in sample)
        assert xorshift(2463534242, 500) == want_xor
        assert not deopts, f'unexpected deopts: {dict(deopts)}'

        # sqrt bit-exactness + ValueError on negative inputs
        for x in (0.0, -0.0, 1.0, 2.0, 1e-300, 1e300, float('inf'), float('nan')):
            got = sqrt_fn(x)
            want = math.sqrt(x)
            if math.isnan(want):
                assert math.isnan(got)
            else:
                assert bits(got) == bits(want)
        for bad in (-1.0, -1e-300, float('-inf')):
            with pytest.raises(ValueError):
                sqrt_fn(bad)

        # float()/int() casts including i64 boundaries and NaN/inf deopt
        assert cast_fn(1 << 40, -3.9) == float(1 << 40) + float(int(-3.9))
        assert cast_fn(-5, float(-(1 << 63))) == -5.0 + float(-(1 << 63))
        assert cast_fn(0, float(1 << 63)) == float(1 << 63)
        with pytest.raises(ValueError):
            cast_fn(0, float('nan'))
        with pytest.raises(OverflowError):
            cast_fn(0, float('inf'))

        # Bitwise ops including 2-digit ints, overflow deopt, large right-shift, negative shift ValueError
        for a in (0, 1, -1, 2463534242, (1 << 59) - 1, -((1 << 59) - 1), 1 << 70):
            for b in (0, -1, 0xffffffff, 0x5555555555):
                for s in (0, 1, 5, 31, 62, 64, 100):
                    assert bitwise_fn(a, b, s) == (a & b, a | b, a ^ b, ~a, a << s, a >> s)
        with pytest.raises(ValueError):
            bitwise_fn(10, 5, -1)
        # set & set must remain generic and exact.
        assert set_and({1, 2, 3}, {2, 3, 4}) == {2, 3}
    finally:
        typed._DEOPT_TRACE = None
        for fn in (all_lens, sqrt_fn, cast_fn, bitwise_fn, xorshift, set_and):
            typed._HANDLES.pop(fn).close()


def test_typed_virtual_range_shapes_and_midloop_deopt():
    from recompyler.ir import typed

    def sum_range1(n):
        s = 0
        for i in range(n):
            s += i
        return s

    def sum_range2(a, b):
        s = 0
        for i in range(a, b):
            s += i
        return s

    def sum_range3(a, b, step):
        s = 0
        for i in range(a, b, step):
            s += i
        return s

    def sum_with_deopt(xs):
        # Mid-loop deopt when hitting a non-int/non-float must materialize exact range_iterator.
        s = 0
        for i in range(0, len(xs), 2):
            s += xs[i]
        return s

    for _ in range(10):
        sum_range1(10)
        sum_range2(2, 10)
        sum_range3(0, 10, 2)
        sum_with_deopt([1, 2, 3, 4, 5, 6])

    for fn in (sum_range1, sum_range2, sum_range3, sum_with_deopt):
        typed.compile_typed(fn)
    try:
        for n in (-5, 0, 1, 17, 100):
            assert sum_range1(n) == sum(range(n))
        with pytest.raises(TypeError):
            sum_range1(3.5)

        for a, b in ((0, 0), (5, 2), (-5, 5), (3, 19)):
            assert sum_range2(a, b) == sum(range(a, b))

        for a, b, st in ((0, 10, 1), (0, 10, 3), (0, 9, 3), (10, 0, -1), (10, 0, -3), (5, 5, -2), (-10, 10, 4)):
            assert sum_range3(a, b, st) == sum(range(a, b, st))
        with pytest.raises(ValueError):
            sum_range3(0, 10, 0)
        # >32-bit range arguments must deopt cleanly to CPython longrange.
        big = 1 << 35
        assert sum_range2(big, big + 5) == sum(range(big, big + 5))

        # Mid-loop deopt on huge int inside list must continue from the exact next index.
        mixed = [10, 0, 20, 0, 1 << 70, 0, 30, 0, 40]
        assert sum_with_deopt(mixed) == 10 + 20 + (1 << 70) + 30 + 40
    finally:
        for fn in (sum_range1, sum_range2, sum_range3, sum_with_deopt):
            typed._HANDLES.pop(fn).close()


def test_typed_math_library_bytes_iter_ord_and_dict_subscr():
    import array
    import math
    import struct
    from math import atan2, ceil, cos, exp, fabs, floor, log, sin, trunc
    from recompyler.ir import typed

    def bits(x):
        return struct.unpack('!Q', struct.pack('!d', x))[0]

    def math_all(x, y):
        return (fabs(x), sin(x), cos(x), exp(x), log(y), atan2(y, x),
                floor(x), ceil(x), trunc(x))

    def fnv_iter(data):
        h = 2166136261
        for b in data:
            h = ((h ^ b) * 16777619) & 0xffffffff
        return h

    def ord_sum(chars):
        s = 0
        for c in chars:
            s += ord(c)
        return s

    def dict_vals(keys, fdict, idict):
        fs = 0.0
        isum = 0
        for k in keys:
            fs += fdict[k]
            isum += idict[k]
        return fs, isum

    for _ in range(10):
        math_all(0.5, 2.0)
        fnv_iter(b'hello world')
        ord_sum(['a', 'b', 'c'])
        dict_vals(['a', 'b'], {'a': 1.5, 'b': 2.5}, {'a': 10, 'b': 20})

    deopts = typed.trace_deopts()
    for fn in (math_all, fnv_iter, ord_sum, dict_vals):
        typed.compile_typed(fn)
    try:
        for x in (-2.75, -0.0, 0.0, 0.5, 1.25, 3.0):
            for y in (0.25, 1.0, 2.5):
                got = math_all(x, y)
                want = (fabs(x), sin(x), cos(x), exp(x), log(y), atan2(y, x),
                        floor(x), ceil(x), trunc(x))
                for g, w in zip(got[:6], want[:6]):
                    assert bits(g) == bits(w)
                assert got[6:] == want[6:]
        assert fnv_iter(b'recompyler') == fnv_iter(bytearray(b'recompyler'))
        assert ord_sum(['A', 'z', '0', '~']) == sum(ord(c) for c in ('A', 'z', '0', '~'))
        assert dict_vals(['a', 'b', 'a'], {'a': 1.5, 'b': 2.5}, {'a': 10, 'b': 20}) == (5.5, 40)
        assert not deopts, f'unexpected hot deopts: {dict(deopts)}'

        # Domain/range errors and non-ASCII/missing-key fallbacks must match CPython exactly.
        with pytest.raises(ValueError):
            math_all(0.5, 0.0)
        with pytest.raises(ValueError):
            math_all(0.5, -1.0)
        with pytest.raises(OverflowError):
            math_all(1000.0, 2.0)
        with pytest.raises(ValueError):
            math_all(float('inf'), 2.0)
        with pytest.raises(ValueError):
            math_all(float('nan'), 2.0)

        assert fnv_iter(b'') == 2166136261
        assert fnv_iter(bytearray()) == 2166136261
        assert ord_sum(['A', '\xe9', '\u03b1', '\U0001f600']) == sum(ord(c) for c in ('A', '\xe9', '\u03b1', '\U0001f600'))
        with pytest.raises(TypeError):
            ord_sum(['ab'])
        with pytest.raises(KeyError):
            dict_vals(['missing'], {'a': 1.0}, {'a': 1})
    finally:
        typed._DEOPT_TRACE = None
        for fn in (math_all, fnv_iter, ord_sum, dict_vals):
            typed._HANDLES.pop(fn).close()


def test_typed_inline_dict_probe_contains_and_store():
    from recompyler.ir import typed

    def word_tally(words, counts, weights):
        total = 0.0
        for w in words:
            if w in counts:
                counts[w] = counts[w] + 1
            else:
                counts[w] = 1
            if w not in weights:
                weights[w] = 0.5
            else:
                weights[w] = weights[w] + 0.25
            total += weights[w]
        return total

    # Include >300 keys to exercise both i8 (log2_size < 8) and i16 (log2_size >= 8) index tables,
    # deletions (DKIX_DUMMY), non-interned strings, shared floats, and non-ASCII keys.
    warm_w = [f'k_{i}' for i in range(40)]
    for _ in range(10):
        word_tally(warm_w, {'k_0': 1}, {'k_0': 1.0})

    typed.compile_typed(word_tally)
    try:
        # Large dict (>300 entries) with deletions (dummy slots) and non-interned keys
        keys = [f'item_{i}' for i in range(350)]
        counts_rp = {f'item_{i}': i for i in range(350)}
        weights_rp = {f'item_{i}': float(i) * 0.5 for i in range(350)}
        for i in range(0, 100, 2):
            del counts_rp[f'item_{i}']
            del weights_rp[f'item_{i}']
        shared_f = 3.25
        weights_rp['item_1'] = shared_f  # shared float must not be mutated in place
        counts_py = dict(counts_rp)
        weights_py = dict(weights_rp)

        probe = [f'item_{i % 360}' for i in range(500)] + ['caf\xe9', 'caf\xe9', '\U0001f600']
        got = word_tally(probe, counts_rp, weights_rp)
        # Reference pure Python computation
        want = 0.0
        for w in probe:
            counts_py[w] = counts_py[w] + 1 if w in counts_py else 1
            weights_py[w] = weights_py[w] + 0.25 if w in weights_py else 0.5
            want += weights_py[w]
        assert got == want
        assert counts_rp == counts_py
        assert weights_rp == weights_py
        assert shared_f == 3.25
    finally:
        typed._HANDLES.pop(word_tally).close()


def test_typed_str_loops_vchar_and_ord_subscr():
    from recompyler.ir import typed

    def scan_csv(text):
        commas = 0
        digits = 0
        for c in text:
            if c == ',':
                commas += 1
            elif '0' <= c <= '9':
                digits += 1
        return commas, digits

    def hash_str_idx(text):
        h = 2166136261
        for i in range(len(text)):
            h = ((h ^ ord(text[i])) * 16777619) & 0xffffffff
        return h

    def last_char_or_none(text):
        last = None
        for c in text:
            if c == 'Z':
                return c
            last = c
        return last

    for _ in range(10):
        scan_csv('12,34,ab')
        hash_str_idx('hello')
        last_char_or_none('abcZ')

    for fn in (scan_csv, hash_str_idx, last_char_or_none):
        typed.compile_typed(fn)
    try:
        for s in ('', '1234,abcd,5678,90', 'a,1,\xe9,\U0001f600,9'):
            assert scan_csv(s) == (s.count(','), sum('0' <= c <= '9' for c in s))
            want_h = 2166136261
            for ch in s:
                want_h = ((want_h ^ ord(ch)) * 16777619) & 0xffffffff
            assert hash_str_idx(s) == want_h
        # VCHAR returned / stored into mixed local must box to exact 1-char str.
        res = last_char_or_none('abZcd')
        assert type(res) is str and res == 'Z'
        res2 = last_char_or_none('xyz')
        assert type(res2) is str and res2 == 'z'
    finally:
        for fn in (scan_csv, hash_str_idx, last_char_or_none):
            typed._HANDLES.pop(fn).close()


def test_typed_instance_attrs_and_float32_array():
    import array
    from recompyler.ir import typed

    class Body:
        def __init__(self, x, vx, tag):
            self.x = x
            self.vx = vx
            self.tag = tag

    def advance(bodies, dt, n):
        total_tag = 0
        for _ in range(n):
            for b in bodies:
                b.x = b.x + b.vx * dt
                b.tag = b.tag + 1
                total_tag += b.tag
        return total_tag

    def f32_kernel(a, x, y):
        for i in range(len(x)):
            y[i] = a * x[i] + y[i]
        s = 0.0
        for i in range(len(x)):
            s += x[i] * y[i]
        return s

    for _ in range(15):
        advance([Body(1.0, 0.5, 0)], 0.1, 3)
        f32_kernel(0.5, array.array('f', [1.0, 2.0]), array.array('f', [3.0, 4.0]))

    typed.compile_typed(advance)
    typed.compile_typed(f32_kernel)
    try:
        shared_x = 1.5
        b1 = Body(shared_x, 0.25, 10)
        b2 = Body(2.0, -0.5, 20)
        got_t = advance([b1, b2], 0.5, 4)
        assert shared_x == 1.5  # shared float must not be overwritten in place
        assert b1.x == 1.5 + 4 * 0.25 * 0.5
        assert b2.x == 2.0 - 4 * 0.5 * 0.5
        assert b1.tag == 14 and b2.tag == 24
        assert got_t == (11 + 12 + 13 + 14) + (21 + 22 + 23 + 24)

        # Managed __dict__ creation, deleted attribute, and dynamic property must all deopt cleanly.
        b_dict = Body(1.0, 2.0, 0)
        _ = b_dict.__dict__
        advance([b_dict], 0.5, 2)
        assert b_dict.x == 3.0 and b_dict.tag == 2

        b_del = Body(1.0, 2.0, 0)
        del b_del.vx
        with pytest.raises(AttributeError):
            advance([b_del], 0.5, 1)

        # float32 array exactness
        xf = array.array('f', [float(i) * 0.25 for i in range(64)])
        yf_rp = array.array('f', [float(i) * 0.5 for i in range(64)])
        yf_py = array.array('f', yf_rp)
        for i in range(len(xf)):
            yf_py[i] = 0.75 * xf[i] + yf_py[i]
        want_dot = sum(xf[i] * yf_py[i] for i in range(len(xf)))
        assert f32_kernel(0.75, xf, yf_rp) == want_dot
        assert yf_rp.tobytes() == yf_py.tobytes()
    finally:
        for fn in (advance, f32_kernel):
            typed._HANDLES.pop(fn).close()


def test_typed_simd_stripmining_exactness_and_overflow_fallback():
    import array
    from recompyler.ir import typed

    def sum_with_i(buf):
        s = 0
        i = -1
        for i in range(len(buf)):
            s += buf[i]
        return s, i

    def dot_arr(a, b):
        s = 0.0
        for i in range(len(a)):
            s += a[i] * b[i]
        return s

    def saxpy_arr(alpha, x, y):
        for i in range(len(x)):
            y[i] = alpha * x[i] + y[i]

    for _ in range(10):
        sum_with_i(array.array('q', range(300)))
        dot_arr(array.array('d', [1.0] * 300), array.array('d', [2.0] * 300))
        saxpy_arr(0.5, array.array('d', [1.0] * 300), array.array('d', [2.0] * 300))

    for fn in (sum_with_i, dot_arr, saxpy_arr):
        typed.compile_typed(fn)
    try:
        # Exact int sums across array('q'/'i'/'B'), bytes, bytearray + post-loop i value
        for buf in (
            array.array('q', range(-400, 600)),
            array.array('i', range(-300, 300)),
            array.array('B', [i & 255 for i in range(600)]),
            bytes(i & 255 for i in range(600)),
            bytearray(i & 255 for i in range(600)),
            array.array('q', []),
        ):
            want_i = len(buf) - 1 if len(buf) else -1
            assert sum_with_i(buf) == (sum(buf), want_i)

        # Large values (>= 2**53) and true i64 overflow to Python bigint must fall back cleanly!
        near_big = array.array('q', [1 << 55] * 300)
        assert sum_with_i(near_big) == ((1 << 55) * 300, 299)
        overflow_arr = array.array('q', [1 << 62] * 300)
        assert sum_with_i(overflow_arr) == ((1 << 62) * 300, 299)

        # Bit-exact float64 dot product (including aliasing a is b and short-b IndexError)
        ad = array.array('d', [float(i) * 0.123456789 for i in range(600)])
        bd = array.array('d', [float(i) * 0.987654321 for i in range(600)])
        want_dot = 0.0
        for i in range(len(ad)):
            want_dot += ad[i] * bd[i]
        assert dot_arr(ad, bd) == want_dot
        want_self = 0.0
        for i in range(len(ad)):
            want_self += ad[i] * ad[i]
        assert dot_arr(ad, ad) == want_self
        with pytest.raises(IndexError):
            dot_arr(ad, array.array('d', [1.0] * 10))

        # Bit-exact saxpy (disjoint AND aliased x is y AND short-y IndexError)
        y_rp = array.array('d', bd)
        y_py = array.array('d', bd)
        for i in range(len(ad)):
            y_py[i] = 0.3333333333333333 * ad[i] + y_py[i]
        saxpy_arr(0.3333333333333333, ad, y_rp)
        assert y_rp.tobytes() == y_py.tobytes()

        alias_rp = array.array('d', ad)
        alias_py = array.array('d', ad)
        for i in range(len(alias_py)):
            alias_py[i] = 0.5 * alias_py[i] + alias_py[i]
        saxpy_arr(0.5, alias_rp, alias_rp)
        assert alias_rp.tobytes() == alias_py.tobytes()
        with pytest.raises(IndexError):
            saxpy_arr(0.5, ad, array.array('d', [1.0] * 10))
    finally:
        for fn in (sum_with_i, dot_arr, saxpy_arr):
            typed._HANDLES.pop(fn).close()


from math import sqrt as _mod_sqrt


def _mod_sq(v):
    return v * v


def _mod_dist2d(x, y):
    return _mod_sqrt(_mod_sq(x) + _mod_sq(y))


def _mod_sum_dists(xs, ys):
    s = 0.0
    for i in range(len(xs)):
        s += _mod_dist2d(xs[i], ys[i])
    return s


def _mod_fib(n):
    if n < 2:
        return n
    return _mod_fib(n - 1) + _mod_fib(n - 2)


def _mod_tak(x, y, z):
    if y < x:
        return _mod_tak(_mod_tak(x - 1, y, z), _mod_tak(y - 1, z, x), _mod_tak(z - 1, x, y))
    return z


def _mod_bsearch(arr, target, lo, hi):
    if lo > hi:
        return -1
    mid = (lo + hi) >> 1
    v = arr[mid]
    if v == target:
        return mid
    if v < target:
        return _mod_bsearch(arr, target, mid + 1, hi)
    return _mod_bsearch(arr, target, lo, mid - 1)


class _ModVec3:
    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z

    def norm(self):
        return (self.x * self.x + self.y * self.y + self.z * self.z) ** 0.5

    def dot(self, other):
        return self.x * other.x + self.y * other.y + self.z * other.z


class _ModBody:
    def __init__(self, x, y, vx, vy):
        self.x = x
        self.y = y
        self.vx = vx
        self.vy = vy

    def step(self, dt):
        self.x = self.x + self.vx * dt
        return self.x


def _mod_vec_work(vs):
    s = 0.0
    n = len(vs)
    for i in range(n - 1):
        a = vs[i]
        b = vs[i + 1]
        s += a.norm() + a.dot(b)
    return s


def _mod_step_all(bs, dt, steps):
    s = 0.0
    for _ in range(steps):
        for b in bs:
            s += b.step(dt)
    return s


def test_typed_multilevel_pure_inlining():
    import array
    from recompyler.ir import typed

    xs = array.array('d', [float(i) * 0.25 for i in range(60)])
    ys = array.array('d', [float(i) * 0.5 + 1.0 for i in range(60)])
    for _ in range(10):
        want = _mod_sum_dists(xs, ys)

    plan = typed.Plan(_mod_sum_dists)
    assert any(d[0] == 'inline' for d in plan.calls.values())

    typed.compile_typed(_mod_sum_dists)
    try:
        assert _mod_sum_dists(xs, ys) == want
        assert _mod_sum_dists(list(xs), list(ys)) == want
        # Global rebind of a nested callee must deopt cleanly and use the new binding.
        orig_sq = globals()['_mod_sq']
        try:
            globals()['_mod_sq'] = lambda v: v * v + 1.0
            want_rebound = 0.0
            for i in range(len(xs)):
                want_rebound += _mod_sqrt((xs[i] * xs[i] + 1.0) + (ys[i] * ys[i] + 1.0))
            assert _mod_sum_dists(xs, ys) == want_rebound
        finally:
            globals()['_mod_sq'] = orig_sq
    finally:
        typed._HANDLES.pop(_mod_sum_dists).close()


def test_typed_direct_self_recursion():
    import array
    from recompyler.ir import typed

    arr = array.array('q', [i * 3 for i in range(128)])
    for _ in range(10):
        _mod_fib(10)
        _mod_tak(8, 4, 2)
        _mod_bsearch(arr, 150, 0, len(arr) - 1)

    for fn in (_mod_fib, _mod_tak, _mod_bsearch):
        typed.compile_typed(fn)
    try:
        assert _mod_fib(24) == 46368
        assert _mod_tak(18, 12, 6) == 7
        assert _mod_bsearch(arr, 150, 0, len(arr) - 1) == 50
        assert _mod_bsearch(arr, 151, 0, len(arr) - 1) == -1
        # Exact RecursionError on deep recursion.
        with pytest.raises(RecursionError):
            _mod_fib(2000)
        # Global rebind of the recursive function must deopt cleanly.
        orig_fib = globals()['_mod_fib']
        try:
            globals()['_mod_fib'] = lambda n: 100 + n
            assert orig_fib(5) == (100 + 4) + (100 + 3)
        finally:
            globals()['_mod_fib'] = orig_fib
    finally:
        for fn in (_mod_fib, _mod_tak, _mod_bsearch):
            typed._HANDLES.pop(fn).close()


def test_typed_user_class_method_inlining():
    from recompyler.ir import typed

    vs = [_ModVec3(float(i), float(i) + 1.0, float(i) + 2.0) for i in range(30)]
    bs = [_ModBody(float(i), 0.0, 0.5, -0.25) for i in range(20)]
    for _ in range(10):
        _mod_vec_work(vs)
        _mod_step_all([_ModBody(0.0, 0.0, 1.0, 0.0)], 0.1, 10)

    want_vec = _mod_vec_work(vs)
    bs_py = [_ModBody(b.x, b.y, b.vx, b.vy) for b in bs]
    want_step = _mod_step_all(bs_py, 0.25, 15)

    for fn in (_mod_vec_work, _mod_step_all):
        typed.compile_typed(fn)
    try:
        assert _mod_vec_work(vs) == want_vec
        bs_rp = [_ModBody(b.x, b.y, b.vx, b.vy) for b in bs]
        assert _mod_step_all(bs_rp, 0.25, 15) == want_step
        assert [b.x for b in bs_rp] == [b.x for b in bs_py]

        # Instance method shadowing must deopt cleanly.
        shadow = _ModBody(1.0, 2.0, 3.0, 4.0)
        shadow.step = lambda dt: 42.0 + dt
        assert _mod_step_all([shadow], 0.5, 2) == 85.0

        # Subclass method override must deopt cleanly.
        class _SubBody(_ModBody):
            def step(self, dt):
                self.x = self.x - self.vx * dt
                return self.x

        sub = _SubBody(10.0, 0.0, 2.0, 0.0)
        assert _mod_step_all([sub], 0.5, 2) == 9.0 + 8.0
        assert sub.x == 8.0
    finally:
        for fn in (_mod_vec_work, _mod_step_all):
            typed._HANDLES.pop(fn).close()


def test_typed_native_cache_recursion_and_methods(tmp_path):
    import array
    import sys
    from recompyler.ir import typed, typed_cache, typed_loader

    if not typed._on_fork():
        pytest.skip('native cache requires fork runtime')

    xs = array.array('d', [float(i) * 0.25 for i in range(40)])
    ys = array.array('d', [float(i) * 0.5 + 1.0 for i in range(40)])
    arr = array.array('q', [i * 2 for i in range(64)])
    vs = [_ModVec3(float(i), float(i) + 1.0, float(i) + 2.0) for i in range(20)]
    bs = [_ModBody(float(i), 0.0, 0.5, -0.25) for i in range(10)]
    for _ in range(10):
        _mod_sum_dists(xs, ys)
        _mod_fib(10)
        _mod_bsearch(arr, 40, 0, len(arr) - 1)
        _mod_vec_work(vs)
        _mod_step_all([_ModBody(0.0, 0.0, 1.0, 0.0)], 0.1, 10)

    cache_dir = tmp_path / 'native-cache'
    targets = (_mod_sum_dists, _mod_fib, _mod_bsearch, _mod_vec_work, _mod_step_all)
    for fn in targets:
        typed_cache.UNCACHEABLE.clear()
        typed_cache.CACHE_STATS.clear()
        typed.compile_typed(fn, install=False, cache=cache_dir)
        assert not typed_cache.UNCACHEABLE, f'{fn.__name__} uncacheable: {typed_cache.UNCACHEABLE}'
        assert typed_cache.CACHE_STATS['written'] == 1
        typed_cache.CACHE_STATS.clear()
        typed.compile_typed(fn, cache=cache_dir, cache_only=True)
        try:
            assert typed_cache.CACHE_STATS['hit'] == 1
        finally:
            typed._HANDLES.pop(fn).close()

    mod = sys.modules[__name__]
    published = typed_cache.publish_module(mod, cache_dir)
    assert published >= len(targets)
    with typed_loader.install_module(mod, cache_dir) as session:
        assert session.stats['registered'] >= len(targets)
        assert _mod_fib(20) == 6765
        assert _mod_bsearch(arr, 40, 0, len(arr) - 1) == 20
        assert _mod_sum_dists(xs, ys) > 0.0
        assert _mod_vec_work(vs) > 0.0
        assert _mod_step_all(bs, 0.1, 5) > 0.0
        assert session.stats['loaded'] >= len(targets)
        assert session.stats['rejected'] == 0


def test_typed_dict_int_inline_probe_and_insert():
    from recompyler.ir import typed

    def collatz_memo(limit):
        memo = {1: 0, -1: 99}
        total = 0
        for n in range(1, limit):
            x = n
            steps = 0
            while x not in memo:
                if (x & 1) == 0:
                    x >>= 1
                else:
                    x = 3 * x + 1
                steps += 1
            d = steps + memo[x]
            memo[n] = d
            total += d
        return total + memo[-1]

    def lookup_int(d, k):
        if k in d:
            return d[k]
        return -1

    want = collatz_memo(600)
    for _ in range(10):
        lookup_int({1: 10, 2: 20}, 1)

    typed.compile_typed(collatz_memo)
    typed.compile_typed(lookup_int)
    try:
        assert collatz_memo(600) == want
        # Exact Python dict equality semantics: 1 == True == 1.0 and custom __eq__.
        assert lookup_int({True: 77}, 1) == 77
        assert lookup_int({1.0: 88}, 1) == 88
        assert lookup_int({-1: 55}, -1) == 55
        assert lookup_int({1: 10}, 2) == -1
    finally:
        for fn in (collatz_memo, lookup_int):
            typed._HANDLES.pop(fn).close()


def test_typed_list_swap_shadow_propagation():
    from recompyler.ir import typed

    def copy_and_reverse(n):
        a = list(range(n))
        b = list(range(n))
        total = 0
        for _ in range(20):
            for i in range(n):
                a[i] = b[i]
            i = 0
            j = n - 1
            while i < j:
                t = a[i]
                a[i] = a[j]
                a[j] = t
                i += 1
                j -= 1
            total += a[0] + a[n - 1]
        return total

    want = copy_and_reverse(32)
    counts = typed.trace_deopts()
    typed.compile_typed(copy_and_reverse)
    try:
        assert copy_and_reverse(32) == want
        assert not counts, f'unexpected shadow-list deopts: {counts}'
    finally:
        typed._HANDLES.pop(copy_and_reverse).close()
        typed._DEOPT_TRACE = None







