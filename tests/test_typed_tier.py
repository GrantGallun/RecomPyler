"""Typed tier: bit-exact against CPython, including every deopt path we can force."""
import sys
import pytest

pytestmark = pytest.mark.skipif(not sys._jit.is_enabled(), reason='frame entry needs PYTHON_JIT=1')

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
