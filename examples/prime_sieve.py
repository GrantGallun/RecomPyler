"""Sum the primes below a limit. Only the final scalar leaves the program."""


def main(limit: int) -> int:
    composite = [0] * limit
    p = 2
    while p * p < limit:
        if composite[p] == 0:
            mark(composite, p)
        p += 1

    primes = []
    for i in range(2, limit):
        if composite[i] == 0:
            primes.append(i)
    return total(primes)


def mark(composite: list[int], p: int) -> None:
    i = p * p
    while i < len(composite):
        composite[i] = 1
        i += p


def total(values: list[int]) -> int:
    result = 0
    for item in values:
        result += item
    return result
