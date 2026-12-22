"""Build with --entry main. Helpers may be defined in either order."""


def main(n: int, seed: int) -> int:
    state = seed
    for i in range(n):
        state = step(state, i)
    return state


def step(state: int, i: int) -> int:
    return (state * 1664525 + i) & 0xffffffff
