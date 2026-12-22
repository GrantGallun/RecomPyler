# Unit-vector rotation with angles already in radians.
import math as m


def rotate(n):
    total = 0.0
    for i in range(n):
        angle = i * 0.01
        total += m.cos(angle) + m.sin(angle)
    return total


print(rotate(65000))
