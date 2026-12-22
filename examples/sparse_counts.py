"""Count sparse integer keys, then checksum the counts in first-seen order."""
import sys


def record(counts, key):
    counts[key] = counts.get(key, 0) + 1


def main(n):
    counts = {}
    for i in range(n):
        key = ((i * 7919) % 4093 - 2046) * 1000003
        record(counts, key)
    checksum = 0
    for key, count in counts.items():
        checksum = (checksum * 31 + key * count) & 0x7fffffff
    return checksum


if __name__ == "__main__":
    print(main(int(sys.argv[1])))
