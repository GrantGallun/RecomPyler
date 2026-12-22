# CPython Lib/_pyrepl/utils.py, three-token syntax recognition.
# Feed integer token kinds after lexical classification.
def recognize(tokens):
    match tokens:
        case (1, 1, 11):
            return 1
        case _:
            return 0


def count(n):
    hits = 0
    for i in range(n):
        hits += recognize((1, i % 3, 11))
    return hits


print(count(100000))
