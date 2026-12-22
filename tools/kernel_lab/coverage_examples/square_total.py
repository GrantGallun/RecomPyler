# Sum-of-squares exercise adapted from Greg Baker's Python Preliminaries.
# https://ggbaker.ca/732/content/python.html


def squares(limit):
    for index in range(limit):
        yield index * index


total = sum(squares(100_000))
print(total)

