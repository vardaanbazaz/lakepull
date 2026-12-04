def plural(n: int, word: str) -> str:
    """"1 record", "2 records"."""
    return f"{n} {word}{'' if n == 1 else 's'}"
