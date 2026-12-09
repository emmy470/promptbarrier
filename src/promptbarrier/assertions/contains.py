"""Check for the presence or absence of a literal substring."""


def contains_text(output: str, value: str) -> bool:
    return value in output


def excludes_text(output: str, value: str) -> bool:
    return value not in output
