# CPython Lib/optparse.py OptionContainer.destroy.
# Release three private fields and exercise initialization on the next pass.
class Options:
    def __init__(self, a, b, c):
        self.short = a
        self.long = b
        self.defaults = c

    def destroy(self):
        del self.short
        del self.long
        del self.defaults


def process(n):
    total = 0
    for i in range(n):
        opt = Options(i, i + 1, i + 2)
        total += opt.defaults
        opt.destroy()
    return total


print(process(65000))
