import sys
def score(data, starts, width):
    total = 0
    for i in starts:
        window = data[i:i+width]
        total += max(window) - min(window)
    return total

width = int(sys.argv[1])
print(score([(i * 37) % 199 for i in range(1024)], list(range(512))*200, width))
