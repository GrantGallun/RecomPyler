"""Walk a directed graph with two edges per vertex and checksum discovery order."""
import sys


def traverse(n):
    if n <= 0:
        return 0
    seen = set()
    stack = [0]
    checksum = 0
    while len(stack):
        v = stack.pop()
        if v in seen:
            continue
        seen.add(v)
        checksum = (checksum * 31 + v) & 0x7fffffff
        stack.append((v + 1) % n)
        stack.append((v * 3 + 1) % n)
    return checksum


if __name__ == "__main__":
    print(traverse(int(sys.argv[1])))
