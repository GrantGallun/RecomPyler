# Real.real projects the numeric value with unary plus.
def real_sum(n):
    total = 0
    for i in range(n):
        total += +(i % 23)
    return total


print(real_sum(250000))
