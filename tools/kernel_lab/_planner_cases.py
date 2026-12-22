"""Fixed source fixtures for comparing whole-job stencil planner costs."""


def chain(steps):
    body = "\n".join(f"        a = a * 0.{998-j} + 0.00{j+1}" for j in range(steps))
    return f"""
def process(n):
    a = 0.01
    for i in range(n):
{body}
    return a

def run():
    return process(250000).hex()
"""


def update(body):
    return f"""
from array import array
from hashlib import sha256

{body}

def run():
    x = array("d", [-0.5, 0.25, 0.125, -0.0]) * 5000
    y = array("d", [0.375, 1.0, -2.0, 0.0]) * 5000
    repeat(0.35, x, y, 100)
    return sha256(y).hexdigest()
"""


WORKLOADS = {
    "pressure": """
def process(n):
    x = 19.0
    for i in range(n):
        a = i * 1.5
        b = i * 2.5
        c = i * 3.5
        d = i * 4.5
        x += a
        x += b
        x += c
        x += d
    return x

def run():
    return process(2000000).hex()
""",
    "vector": update("""
def blend(alpha, x, y):
    for i in range(len(x)):
        y[i] = (x[i] - y[i]) * alpha + y[i]

def repeat(alpha, x, y, count):
    # The changing factor keeps each vector call independent of batching.
    for j in range(count * 4):
        blend(alpha + j * 0.00001, x, y)
"""),
    "copies": update("""
def repeat(alpha, x, y, count):
    length = len(x)
    for j in range(count):
        factor = alpha
        for i in range(length):
            old = y[i]
            term = x[i] * factor
            y[i] = old + term
"""),
    "short": chain(4),
    "long": chain(18),
    "repeat_load": """
from array import array

def reduce(x):
    s = 0.0
    for i in range(len(x)):
        s += (x[i] * x[i] + x[i]) * (x[i] * x[i] + x[i])
    return s

def run():
    return reduce(array("d", [0.125, -0.2, 1.0, -0.5]) * 300000).hex()
""",
    "tuple_reuse": """
def reduce(xs):
    total = 0
    for i in range(len(xs)):
        total += xs[i]
    return total

def run():
    xs = tuple(range(12000))
    s = 0
    for _ in range(250):
        s += reduce(xs)
    return s
""",
    "nested": update("""
def repeat(alpha, x, y, count):
    for j in range(count):
        for i in range(len(x)):
            y[i] = alpha * x[i] + y[i]
"""),
    "calls": update("""
def apply(alpha, x, y):
    for i in range(len(x)):
        y[i] = alpha * x[i] + y[i]

def repeat(alpha, x, y, count):
    for j in range(count):
        apply(alpha, x, y)
"""),
}
