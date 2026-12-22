# CPython Lib/tkinter/__init__.py, NoDefaultRoot.
# Disable the default and rebind before deletion to make each reset idempotent.
def reset(n):
    global supported, root
    for i in range(n):
        supported = False
        root = None
        del root
    return supported


print(reset(150000))
