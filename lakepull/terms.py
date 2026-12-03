"""Plain-language explanations of technical terms, kept in terms.json so a web UI can reuse them."""

import json
import re
from functools import cache
from importlib import resources


@cache
def load() -> list[dict]:
    """Each entry: term, pattern (regex that finds the term in a report), meaning."""
    return json.loads(resources.files("lakepull").joinpath("terms.json").read_text(encoding="utf-8"))


def used_in(text: str) -> list[dict]:
    """The terms that actually appear in `text`, in file order."""
    return [t for t in load() if re.search(t["pattern"], text, re.I)]
