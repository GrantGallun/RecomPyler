"""Accumulate squared residuals over a sequence of model offsets."""
import sys


def score(n, steps, offset):
    values = [(i % 137) * 0.0625 for i in range(n)]
    error = 0.0
    for step in range(steps):
        for i in range(n):
            residual = values[i] - offset
            error += residual * residual
        offset += 0.001
    return error


if __name__ == "__main__":
    print(score(int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])))
