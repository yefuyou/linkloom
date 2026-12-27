"""The one shared deterministic reader used for synthetic answering.

Every system's injected items go through this function. It contains no model call.

Policy, identical for all systems:

1. Topic terms are the query's ``terms``; without terms, the distinct tokens of the
   question from the legacy lexical tokenizer.
2. An item is skipped if the system itself labelled it ``epistemic_status == "idea"``
   (an unconfirmed suggestion). The reader never looks at ``status`` or ``valid_to``,
   so the temporal-filter ablation measures the filter, not the reader.
3. Among the remaining items, overlap is the number of topic terms contained in the
   item text (case-folded). Items with overlap 0 are skipped.
4. The item with the largest overlap wins. Ties go to the earlier position in the
   system's injected order (its own rank).
5. If no item qualifies, the reader abstains: the answer text is empty.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from linkloom.indexing.bm25 import tokenize_for_index

from .adapters import ContextItem
from .dataset import QueryInput


@dataclass(frozen=True)
class Answer:
    text: str
    item_id: str | None

    @property
    def abstained(self) -> bool:
        return self.item_id is None


def topic_terms(query: QueryInput) -> tuple[str, ...]:
    if query.terms:
        return tuple(dict.fromkeys(query.terms))
    return tuple(dict.fromkeys(tokenize_for_index(query.question)))


def read_answer(query: QueryInput, items: Sequence[ContextItem]) -> Answer:
    terms = [t.casefold() for t in topic_terms(query)]
    best: tuple[int, int] | None = None
    chosen: ContextItem | None = None
    for position, item in enumerate(items):
        if item.metadata.get("epistemic_status") == "idea":
            continue
        text = item.text.casefold()
        overlap = sum(term in text for term in terms)
        if overlap == 0:
            continue
        key = (-overlap, position)
        if best is None or key < best:
            best, chosen = key, item
    return Answer(chosen.text, chosen.item_id) if chosen else Answer("", None)
