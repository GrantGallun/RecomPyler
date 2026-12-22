"""Count ASCII digits and non-ASCII characters, and checksum a repeated input."""
import sys


def scan(chunk, copies):
    text = chunk * copies
    digits = 0
    non_ascii = 0
    checksum = 0
    for ch in text:
        if "0" <= ch <= "9":
            digits += 1
        code = ord(ch)
        if code >= 128:
            non_ascii += 1
        checksum = (checksum * 31 + code) & 0xffffffff
    return f"{len(text)} characters, {digits} digits, {non_ascii} non-ASCII, checksum {checksum}"


if __name__ == "__main__":
    print(scan(sys.argv[1], int(sys.argv[2])))
