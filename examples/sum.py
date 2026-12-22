"""Example for repeated launches with recompyler run --native."""
import sys
n = int(sys.argv[1])
s = 0
for i in range(n):
    s += (i*i) % 47
print(s)
