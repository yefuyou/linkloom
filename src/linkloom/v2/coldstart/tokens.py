"""Token counting for the L0 budget.

The spec's ruler is ``tiktoken`` ``o200k_base``. ``tiktoken`` is not a project
dependency, so when it (or its vocabulary) is unavailable the count falls back
to the UTF-8 byte length. Every o200k token covers at least one byte, so the
byte count is a deterministic, conservative upper bound.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache


@lru_cache(maxsize=1)
def _load_encoder() -> Callable[[str], list[int]] | None:
    """Return the o200k_base encoder, or None when it cannot be loaded offline."""
    try:
        import tiktoken

        return tiktoken.get_encoding("o200k_base").encode
    except Exception:  # noqa: BLE001 - missing package, missing vocab file, no network
        return None


def ruler_name() -> str:
    """Name the ruler in use: ``o200k_base`` or ``utf8-bytes``."""
    return "o200k_base" if _load_encoder() else "utf8-bytes"


def count_tokens(text: str) -> int:
    """Count tokens of ``text`` with the active ruler."""
    encode = _load_encoder()
    if encode is not None:
        return len(encode(text))
    return len(text.encode("utf-8"))


def truncate_to_tokens(text: str, limit: int, marker: str = "…") -> str:
    """Cut ``text`` at a character boundary so it fits ``limit`` tokens.

    The count is monotonic in prefix length, so a binary search finds the longest
    fitting prefix deterministically. ``marker`` is appended when text was cut.
    """
    if count_tokens(text) <= limit:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if count_tokens(text[:mid].rstrip() + marker) <= limit:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + marker if low else ""
