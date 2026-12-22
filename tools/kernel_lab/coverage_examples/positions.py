import sys
def score(rows, order):
    total = 0
    for row in rows:
        positions = order
        total += sum(row[j] * j for j in positions)
    return total

n = int(sys.argv[1])
print(score([list(range(i, i + n)) for i in range(64)] * 280, range(n)))
