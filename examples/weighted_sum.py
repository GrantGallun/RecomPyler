"""Read packed binary64 values and weights, and compute a weighted sum."""


def main(values: list[float], weights: list[float], bias: float) -> float:
    return weighted_sum(values, weights) + bias


def weighted_sum(values: list[float], weights: list[float]) -> float:
    total = 0.0
    for i in range(len(values)):
        total += values[i] * weights[i]
    return total
