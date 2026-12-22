"""Score the absolute deviations of a list of readings from an offset."""
import sys


def measure(n, offset):
    data = [(i % 103) * 0.25 for i in range(n)]
    residuals = [-abs(x - offset) for x in data]
    total = 0.0
    for value in residuals:
        total += value * (value + 1.0)
    return total


if __name__ == "__main__":
    print(measure(int(sys.argv[1]), float(sys.argv[2])))
