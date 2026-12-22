"""Midpoint integral of 1 / (1 + x*x) from zero to a supplied upper bound."""
import sys


def profile(x):
    return 1.0 / (1.0 + x * x)


def sample(i, width):
    return profile((i + 0.5) * width)


def integrate(n, upper):
    width = upper / n
    total = 0.0
    for i in range(n):
        total += sample(i, width)
    return total * width


if __name__ == "__main__":
    print(integrate(int(sys.argv[1]), float(sys.argv[2])))
