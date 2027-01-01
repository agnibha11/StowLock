"""Recovery codes: a random second key for a drive, kept by its owner."""
import secrets

# No 0, 1, I, O or U, which are easy to misread. 31 is prime, which lets the
# last character catch every single typing mistake and swapped neighbours.
LETTERS = "23456789ABCDEFGHJKLMNPQRSTVWXYZ"
LENGTH = 25  # 24 random characters are about 118 bits


def _check(body):
    return LETTERS[sum(n * LETTERS.index(c) for n, c in enumerate(body, 1)) % len(LETTERS)]


def new():
    body = "".join(secrets.choice(LETTERS) for _ in range(LENGTH - 1))
    return pretty(body + _check(body))


def pretty(code):
    return "-".join(code[at:at + 5] for at in range(0, LENGTH, 5))


def parse(text):
    """The code without spaces and dashes. Mistakes are found without using up a try."""
    code = "".join(c for c in str(text).upper() if not c.isspace() and c != "-")
    if len(code) != LENGTH or any(c not in LETTERS for c in code) or _check(code[:-1]) != code[-1]:
        raise ValueError("this is not a complete recovery code. Check it for typing mistakes")
    return code
