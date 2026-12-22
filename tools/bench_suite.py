"""Reproducible 3-tier benchmark suite for RecomPyler.

Checks the printed result on every launch and measures both kernel and
whole-process time. Use the fork for a source comparison, or stock Python
with --launcher for an end-to-end comparison against a portable release.

Usage:
    python tools/bench_suite.py
    python tools/bench_suite.py --launcher path/to/recompyler.exe --pairs 8
"""
import argparse
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

WORKLOADS = {
    "01_nbody": '''\
from math import sqrt

class Body:
    def __init__(self, x, y, z, vx, vy, vz, mass):
        self.x = x; self.y = y; self.z = z
        self.vx = vx; self.vy = vy; self.vz = vz
        self.mass = mass

def make_bodies():
    pi = 3.14159265358979323
    solar = 4.0 * pi * pi
    days = 365.24
    return [
        Body(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, solar),
        Body(4.84143144246472090e+00, -1.16032004402742839e+00, -1.03622044471123109e-01,
             1.66007664274403694e-03 * days, 7.69901118419740425e-03 * days, -6.90460016972063023e-05 * days,
             9.54791938424326609e-04 * solar),
        Body(8.34336671824457987e+00, 4.12479856412430479e+00, -4.03523417114321381e-01,
             -2.76742510726862411e-03 * days, 4.99852801234917238e-03 * days, 2.30417297573763929e-05 * days,
             2.85885980666130812e-04 * solar),
        Body(1.28943695621391310e+01, -1.51111514016986312e+01, -2.23307578892655734e-01,
             2.96460137564761618e-03 * days, 2.37847173959480950e-03 * days, -2.96589568540237556e-05 * days,
             4.36624404335156298e-05 * solar),
        Body(1.53796971148509165e+01, -2.59193146099879641e+01, 1.79258772950371181e-01,
             2.68067772490389322e-03 * days, 1.62824170038242295e-03 * days, -9.51592254519715870e-05 * days,
             5.15138902046611451e-05 * solar),
    ]

def advance(bodies, dt, steps):
    n = len(bodies)
    for _ in range(steps):
        for i in range(n):
            b1 = bodies[i]
            for j in range(i + 1, n):
                b2 = bodies[j]
                dx = b1.x - b2.x
                dy = b1.y - b2.y
                dz = b1.z - b2.z
                d2 = dx * dx + dy * dy + dz * dz
                mag = dt / (d2 * sqrt(d2))
                b1.vx = b1.vx - dx * b2.mass * mag
                b1.vy = b1.vy - dy * b2.mass * mag
                b1.vz = b1.vz - dz * b2.mass * mag
                b2.vx = b2.vx + dx * b1.mass * mag
                b2.vy = b2.vy + dy * b1.mass * mag
                b2.vz = b2.vz + dz * b1.mass * mag
        for i in range(n):
            b = bodies[i]
            b.x = b.x + dt * b.vx
            b.y = b.y + dt * b.vy
            b.z = b.z + dt * b.vz

def energy(bodies):
    e = 0.0
    n = len(bodies)
    for i in range(n):
        b1 = bodies[i]
        e += 0.5 * b1.mass * (b1.vx * b1.vx + b1.vy * b1.vy + b1.vz * b1.vz)
        for j in range(i + 1, n):
            b2 = bodies[j]
            dx = b1.x - b2.x
            dy = b1.y - b2.y
            dz = b1.z - b2.z
            e -= (b1.mass * b2.mass) / sqrt(dx * dx + dy * dy + dz * dz)
    return e

def run():
    bodies = make_bodies()
    advance(bodies, 0.01, 25000)
    return f"{energy(bodies):.9f}"
''',
    "02_spectral_norm": '''\
from math import sqrt

def eval_A(i, j):
    ij = i + j
    return 1.0 / (ij * (ij + 1) // 2 + i + 1)

def mult_Av(u, out):
    n = len(u)
    for i in range(n):
        s = 0.0
        for j in range(n):
            s += eval_A(i, j) * u[j]
        out[i] = s

def mult_Atv(u, out):
    n = len(u)
    for i in range(n):
        s = 0.0
        for j in range(n):
            s += eval_A(j, i) * u[j]
        out[i] = s

def run():
    n = 160
    u = [1.0] * n
    v = [0.0] * n
    tmp = [0.0] * n
    for _ in range(10):
        mult_Av(u, tmp)
        mult_Atv(tmp, v)
        mult_Av(v, tmp)
        mult_Atv(tmp, u)
    vBv = 0.0
    vv = 0.0
    for i in range(n):
        vBv += u[i] * v[i]
        vv += v[i] * v[i]
    return f"{sqrt(vBv / vv):.9f}"
''',
    "03_fannkuch": '''\
def fannkuch(n):
    perm = list(range(n))
    perm1 = list(range(n))
    count = [0] * n
    max_flips = 0
    checksum = 0
    perm_count = 0
    r = n
    while True:
        while r != 1:
            count[r - 1] = r
            r -= 1
        for i in range(n):
            perm[i] = perm1[i]
        flips = 0
        k = perm[0]
        while k != 0:
            i = 0
            j = k
            while i < j:
                t = perm[i]
                perm[i] = perm[j]
                perm[j] = t
                i += 1
                j -= 1
            flips += 1
            k = perm[0]
        if flips > max_flips:
            max_flips = flips
        if (perm_count & 1) == 0:
            checksum += flips
        else:
            checksum -= flips
        while True:
            if r == n:
                return checksum, max_flips
            p0 = perm1[0]
            i = 0
            while i < r:
                j = i + 1
                perm1[i] = perm1[j]
                i = j
            perm1[r] = p0
            count[r] -= 1
            if count[r] > 0:
                break
            r += 1
        perm_count += 1

def run():
    c, m = fannkuch(9)
    return f"{c}:{m}"
''',
    "04_mandelbrot": '''\
def mandel_count(w, h, max_iter):
    total = 0
    inv_w = 3.0 / w
    inv_h = 2.0 / h
    for py in range(h):
        ci = py * inv_h - 1.0
        for px in range(w):
            cr = px * inv_w - 2.0
            zr = 0.0
            zi = 0.0
            it = 0
            while it < max_iter:
                zr2 = zr * zr
                zi2 = zi * zi
                if zr2 + zi2 > 4.0:
                    break
                zi = 2.0 * zr * zi + ci
                zr = zr2 - zi2 + cr
                it += 1
            total += it
    return total

def run():
    return str(mandel_count(240, 180, 80))
''',
    "05_dijkstra": '''\
def build_graph(n):
    adj_to = []
    adj_w = []
    for i in range(n):
        to = []
        w = []
        for k in range(1, 7):
            j = (i * 13 + k * 7 + 3) % n
            if j != i:
                to.append(j)
                w.append((i + j * k) % 29 + 1)
        adj_to.append(to)
        adj_w.append(w)
    return adj_to, adj_w

def dijkstra(n, adj_to, adj_w, src):
    INF = 1000000000
    dist = [INF] * n
    dist[src] = 0
    h_d = [0]
    h_u = [src]
    h_len = 1
    while h_len > 0:
        d = h_d[0]
        u = h_u[0]
        h_len -= 1
        if h_len > 0:
            h_d[0] = h_d[h_len]
            h_u[0] = h_u[h_len]
            idx = 0
            while True:
                l = (idx << 1) + 1
                if l >= h_len:
                    break
                r = l + 1
                sm = r if (r < h_len and h_d[r] < h_d[l]) else l
                if h_d[sm] < h_d[idx]:
                    td = h_d[idx]; h_d[idx] = h_d[sm]; h_d[sm] = td
                    tu = h_u[idx]; h_u[idx] = h_u[sm]; h_u[sm] = tu
                    idx = sm
                else:
                    break
        if d > dist[u]:
            continue
        tos = adj_to[u]
        ws = adj_w[u]
        for k in range(len(tos)):
            v = tos[k]
            nd = d + ws[k]
            if nd < dist[v]:
                dist[v] = nd
                if h_len < len(h_d):
                    h_d[h_len] = nd
                    h_u[h_len] = v
                else:
                    h_d.append(nd)
                    h_u.append(v)
                idx = h_len
                h_len += 1
                while idx > 0:
                    p = (idx - 1) >> 1
                    if h_d[idx] < h_d[p]:
                        td = h_d[idx]; h_d[idx] = h_d[p]; h_d[p] = td
                        tu = h_u[idx]; h_u[idx] = h_u[p]; h_u[p] = tu
                        idx = p
                    else:
                        break
    s = 0
    for i in range(n):
        if dist[i] < INF:
            s += dist[i]
    return s

def run():
    n = 1500
    adj_to, adj_w = build_graph(n)
    total = 0
    for src in range(0, 40, 4):
        total += dijkstra(n, adj_to, adj_w, src)
    return str(total)
''',
    "06_text_lexer": '''\
def scan_json_tokens(text):
    lbrace = 0
    rbrace = 0
    colon = 0
    comma = 0
    digits = 0
    quotes = 0
    alpha = 0
    for c in text:
        o = ord(c)
        if o == 123:
            lbrace += 1
        elif o == 125:
            rbrace += 1
        elif o == 58:
            colon += 1
        elif o == 44:
            comma += 1
        elif o == 34:
            quotes += 1
        elif 48 <= o <= 57:
            digits += 1
        elif (65 <= o <= 90) or (97 <= o <= 122):
            alpha += 1
    return lbrace + rbrace * 3 + colon * 5 + comma * 7 + digits * 11 + quotes * 13 + alpha * 17

def run():
    chunk = '{"id":12345,"name":"alpha_beta","score":98.76,"tags":["x","y","z"],"ok":true}\\n'
    text = chunk * 4000
    s = 0
    for _ in range(5):
        s += scan_json_tokens(text)
    return str(s)
''',
    "07_monte_carlo": '''\
def mc_pi(n, seed):
    s = seed
    inside = 0
    scale = 1.0 / 4294967296.0
    for _ in range(n):
        s ^= (s << 13) & 0xFFFFFFFF
        s ^= (s >> 17)
        s ^= (s << 5) & 0xFFFFFFFF
        x = s * scale
        s ^= (s << 13) & 0xFFFFFFFF
        s ^= (s >> 17)
        s ^= (s << 5) & 0xFFFFFFFF
        y = s * scale
        if x * x + y * y <= 1.0:
            inside += 1
    return 4.0 * inside / n

def run():
    return f"{mc_pi(400000, 2463534242):.6f}"
''',
    "08_word_score": '''\
def score_words(words, counts, weights):
    total = 0.0
    for w in words:
        if w in counts:
            counts[w] = counts[w] + 1
        else:
            counts[w] = 1
        total += weights[w]
    return total

def run():
    vocab = [f"tok_{i}" for i in range(400)]
    weights = {w: (i % 17) * 0.125 + 0.05 for i, w in enumerate(vocab)}
    words = [vocab[(i * 73 + 11) % len(vocab)] for i in range(40000)]
    counts = {}
    s = 0.0
    for _ in range(5):
        s += score_words(words, counts, weights)
    return f"{s:.4f}:{counts['tok_0']}"
''',
    "09_recursion": '''\
import array

def fib(n):
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)

def tak(x, y, z):
    if y < x:
        return tak(tak(x - 1, y, z), tak(y - 1, z, x), tak(z - 1, x, y))
    return z

def bsearch(arr, target, lo, hi):
    if lo > hi:
        return -1
    mid = (lo + hi) >> 1
    v = arr[mid]
    if v == target:
        return mid
    if v < target:
        return bsearch(arr, target, mid + 1, hi)
    return bsearch(arr, target, lo, mid - 1)

def run():
    a = array.array("q", [i * 3 for i in range(4096)])
    f = fib(30)
    t = tak(18, 12, 6)
    s = 0
    for q in range(0, 12000, 3):
        s += bsearch(a, q, 0, len(a) - 1)
    return f"{f}:{t}:{s}"
''',
    "10_ray_oop": '''\
from math import sqrt

class Vec3:
    def __init__(self, x, y, z):
        self.x = x; self.y = y; self.z = z

    def norm2(self):
        return self.x * self.x + self.y * self.y + self.z * self.z

class Sphere:
    def __init__(self, cx, cy, cz, r):
        self.cx = cx; self.cy = cy; self.cz = cz; self.r2 = r * r

def trace_rays(dirs, spheres):
    hits = 0
    total_t = 0.0
    for d in dirs:
        dlen = sqrt(d.norm2())
        dx = d.x / dlen; dy = d.y / dlen; dz = d.z / dlen
        best = 1e9
        for sp in spheres:
            ocx = -sp.cx; ocy = -sp.cy; ocz = -sp.cz
            b = ocx * dx + ocy * dy + ocz * dz
            c = ocx * ocx + ocy * ocy + ocz * ocz - sp.r2
            disc = b * b - c
            if disc > 0.0:
                t = -b - sqrt(disc)
                if 0.0 < t < best:
                    best = t
        if best < 1e8:
            hits += 1
            total_t += best
    return hits, total_t

def run():
    dirs = [Vec3((i % 80 - 40) * 0.025, (i // 80 - 30) * 0.025, 1.0) for i in range(4800)]
    spheres = [Sphere((k - 4) * 0.7, ((k % 3) - 1) * 0.6, 3.0 + k * 0.4, 0.55) for k in range(10)]
    h, t = trace_rays(dirs, spheres)
    return f"{h}:{t:.4f}"
''',
    "11_dict_int_dp": '''\
def collatz_memo(limit):
    memo = {1: 0}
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
    return total

def run():
    return str(collatz_memo(60000))
''',
    "12_array_math": '''\
import array
from math import exp

def saxpy(alpha, x, y):
    for i in range(len(x)):
        y[i] = alpha * x[i] + y[i]

def conv1d(src, dst, k0, k1, k2):
    n = len(src) - 1
    for i in range(1, n):
        dst[i] = k0 * src[i - 1] + k1 * src[i] + k2 * src[i + 1]

def softmax_sum(x, out):
    mx = x[0]
    n = len(x)
    for i in range(1, n):
        v = x[i]
        if v > mx:
            mx = v
    s = 0.0
    for i in range(n):
        e = exp(x[i] - mx)
        out[i] = e
        s += e
    inv = 1.0 / s
    chk = 0.0
    for i in range(n):
        v = out[i] * inv
        out[i] = v
        chk += v * i
    return chk

def run():
    n = 20000
    x = array.array("d", [(i % 97) * 0.01 - 0.5 for i in range(n)])
    y = array.array("d", [(i % 53) * 0.02 for i in range(n)])
    z = array.array("d", [0.0] * n)
    for _ in range(100):
        saxpy(0.35, x, y)
    for _ in range(40):
        conv1d(y, z, 0.25, 0.5, 0.25)
    chk = 0.0
    for _ in range(15):
        chk += softmax_sum(x, z)
    return f"{y[123]:.4f}:{z[123]:.6f}:{chk:.4f}"
''',
}


def wait_ready(cache_dir, timeout=30, *, allow_uncached=False):
    # Some first-tier plans run immediately without submitting a training job.
    if allow_uncached and not any(cache_dir.rglob("feedback")) and not any(cache_dir.rglob("ready")):
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if list(cache_dir.rglob("ready")):
            return True
        time.sleep(0.1)
    raise TimeoutError(f"No cache published for {cache_dir.name} in {timeout}s")


def measure(command, runner, env, expected=None):
    start = time.perf_counter()
    result = subprocess.run([*command, str(runner)], env=env, capture_output=True,
                            text=True, check=True, timeout=90)
    wall = (time.perf_counter() - start) * 1000
    out, ms, rejected = result.stdout.strip().rsplit("|", 2)
    if expected is not None and out != expected:
        raise AssertionError(f"{runner.name}: {out!r} != {expected!r} via {command}")
    return out, float(ms), wall, int(rejected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, help="portable recompyler.exe to compare against this Python")
    parser.add_argument("--pairs", type=int, default=3, help="alternating pairs per workload")
    parser.add_argument("--allow-uncached", action="store_true",
                        help="include repeat launches when no cache build was requested, and label those rows")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    py = sys.executable
    native = [str(args.launcher.resolve())] if args.launcher else [py, "-m", "recompyler", "run"]
    with tempfile.TemporaryDirectory(prefix="recompyler-bench-") as tmp:
        work = Path(tmp)
        for name, code in WORKLOADS.items():
            (work / f"w_{name}.py").write_text(code, encoding="utf-8")
            (work / f"run_{name}.py").write_text(
                f"import sys, time, w_{name} as m\n"
                "t0 = time.perf_counter()\n"
                "res = m.run()\n"
                "dt = (time.perf_counter() - t0) * 1000\n"
                "rej = sum(f.stats['rejected'] for f in sys.meta_path "
                "if type(f).__name__ == '_TypedCacheSession')\n"
                "print(f'{res}|{dt}|{rej}')\n",
                encoding="utf-8",
            )

        env = dict(os.environ, PYTHON_JIT="0", PYTHONHASHSEED="0")
        if args.launcher:
            # Do not accidentally import the checkout into a portable release.
            env.pop("PYTHONPATH", None)
            env["PYTHONNOUSERSITE"] = "1"
        else:
            env["PYTHONPATH"] = str(SRC) + os.pathsep + str(work)
        print(f"Baseline {py} ({sys.version.split()[0]}), runner {native}, {args.pairs} pairs")
        label = "Repeat" if args.allow_uncached else "Warm"
        stages = "base/cold/" + label.lower()
        print(f"{'Workload':18s} | Compute ms ({stages}) | {label:>7s} | "
              f"Process ms ({stages}) | {label:>7s} | Rej")
        speedups = []
        for name in sorted(WORKLOADS):
            cache_dir = work / f"cache_{name}"
            cache_dir.mkdir()
            renv = dict(env, RECOMPYLER_LIBRARY_CACHE=str(cache_dir))
            runner = work / f"run_{name}.py"
            expected = measure([py], runner, renv)[0]
            cold = measure(native, runner, renv, expected)
            ready = wait_ready(cache_dir, allow_uncached=args.allow_uncached)
            samples = [[], []]
            for pair in range(args.pairs):
                for side in (pair % 2, 1 - pair % 2):
                    cmd = native if side else [py]
                    samples[side].append(measure(cmd, runner, renv, expected))
            ratios, columns = [], []
            for metric in (1, 2):
                base, warm = (statistics.median(row[metric] for row in group) for group in samples)
                ratios.append(base / warm)
                columns.append(f"{base:8.2f} / {cold[metric]:7.2f} / {warm:7.2f} | {base / warm:6.2f}x")
            speedups.append(ratios)
            rejected = max(row[3] for row in samples[1])
            note = "" if ready else "  no cache at start of repeats"
            print(f"{name:18s} | {' | '.join(columns)} | {rejected:3d}{note}", flush=True)

        compute, process = map(statistics.geometric_mean, zip(*speedups))
        print(f"{label} geomean across {len(speedups)} workloads: compute {compute:.2f}x, process {process:.2f}x")

        # Long one-shot zero-flag cold Run #1 auto-tier-up benchmark
        oneshot = work / "oneshot_long.py"
        oneshot.write_text(
            "import time, w_01_nbody as nb, w_03_fannkuch as fk, w_04_mandelbrot as mb, w_07_monte_carlo as mc\n"
            "t0 = time.perf_counter()\n"
            "bodies = nb.make_bodies(); nb.advance(bodies, 0.01, 200000)\n"
            "r1 = f'{nb.energy(bodies):.9f}'\n"
            "r2 = fk.fannkuch(9)\n"
            "r3 = mb.mandel_count(400, 300, 120)\n"
            "r4 = f'{mc.mc_pi(1500000, 2463534242):.6f}'\n"
            "print(f'{r1}|{r2}|{r3}|{r4}|{(time.perf_counter()-t0)*1000:.1f}')\n",
            encoding="utf-8",
        )
        ocache = work / "cache_oneshot"
        ocache.mkdir()
        oenv = dict(env, RECOMPYLER_LIBRARY_CACHE=str(ocache))
        rb = subprocess.run([py, str(oneshot)], env=oenv, capture_output=True, text=True, check=True).stdout.strip().split("|")
        rc = subprocess.run([*native, str(oneshot)], env=oenv, capture_output=True, text=True, check=True).stdout.strip().split("|")
        published = wait_ready(ocache, allow_uncached=args.allow_uncached)
        rw = subprocess.run([*native, str(oneshot)], env=oenv, capture_output=True, text=True, check=True).stdout.strip().split("|")
        if not rb[:-1] == rc[:-1] == rw[:-1]:
            raise AssertionError("One-shot output mismatch!")
        bm, cm, wm = float(rb[-1]), float(rc[-1]), float(rw[-1])
        print(f"\nOne-Shot Long Script (zero-flag `recompyler run`):")
        print(f"  Plain CPython 3.14  : {bm:7.1f} ms")
        print(f"  Cold #1 (Auto-JIT)  : {cm:7.1f} ms  ({bm/cm:.2f}x on cold Run #1)")
        status = "cache ready" if published else "no cache"
        print(f"  Repeat #2 ({status}) : {wm:7.1f} ms  ({bm/wm:.2f}x)")


if __name__ == "__main__":
    main()
