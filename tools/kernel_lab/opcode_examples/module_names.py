# CPython Lib/json/encoder.py builds an escape table and deletes its loop index.
# Use integer code points and offsets instead of rendered escape strings.
escapes = {}
for i in range(30000):
    escapes[i] = i + 32
del i
print(len(escapes))
