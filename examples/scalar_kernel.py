"""A scalar recurrence for the standalone compiler and ordinary Python."""


def checksum(n: int, seed: int) -> int:
    state = seed
    for i in range(n):
        state = (state * 1664525 + i) & 0xffffffff
    return state
