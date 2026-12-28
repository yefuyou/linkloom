"""Prompt templates and JSON schemas for internal Dreaming model calls.

They live in Python modules, not data files, so they ship with the package
without extra packaging configuration.
"""

from .schemas import (
    CANDIDATE_SCHEMA,
    CLASSIFICATIONS,
    EPISTEMIC_STATUSES,
    KINDS,
    NORMALIZE_SCHEMA,
)
from .templates import EXTRACT_PREAMBLE, NORMALIZE_PREAMBLE, SENTINEL

__all__ = [
    "CANDIDATE_SCHEMA",
    "CLASSIFICATIONS",
    "EPISTEMIC_STATUSES",
    "EXTRACT_PREAMBLE",
    "KINDS",
    "NORMALIZE_PREAMBLE",
    "NORMALIZE_SCHEMA",
    "SENTINEL",
]
