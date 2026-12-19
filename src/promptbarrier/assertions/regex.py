"""Search output text with Python regular expressions."""

import re


def matches_regex(output: str, pattern: str) -> bool:
    return re.search(pattern, output) is not None


def excludes_regex(output: str, pattern: str) -> bool:
    return re.search(pattern, output) is None
