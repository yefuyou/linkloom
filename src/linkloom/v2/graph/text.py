"""Deterministic wording rules: does a record state a usable method, or only an intent?

A method needs evidence in the text itself: a concrete way of doing something
(用/采用/改成/方法是/参数/步骤, or a tried-and-worked report). A sentence that
only says someone wants, hopes or plans to do something is an intent and is
never presented as a reusable method.
"""

import re

SENTENCE_END = re.compile(r"(?<=[。！？!?；;\n])|(?<=[.])(?=\s)")
INTENT = re.compile(r"想要|想做|想让|想把|想|希望|打算|计划|准备|期待|要做|要把|要让|考虑")
# Method evidence. A marker preceded by an intent word ("想用") is not evidence.
_BEFORE = r"(?<!想)(?<!想要)(?<!希望)(?<!打算)(?<!计划)(?<!准备)(?<!考虑)"
METHOD = re.compile(
    "|".join(
        [
            _BEFORE + r"(?<![没无有应作费使不信利享试])用(?![户途处心于])",
            _BEFORE + r"(?:采用|改成|改用|换成|调成|设成|设置为|设为)",
            r"(?:方法|做法|办法|诀窍|技巧)(?:是|就是)",
            r"(?<!没)(?<!还没)试过",
            r"(?<![无没])有效",
            r"参数|步骤|公式",
        ]
    )
)
LEADING_FILLER = re.compile(r"^[\s，,：:、用了过着的就是]+")
STOP_CHARS = set(
    "的了是在和与及也都就把被我你他她它们这那有不对为以并或用需要可会能从到上下中里个一其而之但如果么什还已将让很更最该每各则又只"
)
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
TOKEN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+|[A-Za-z][A-Za-z0-9_\-]{2,}")
SENTENCE_CHARS = 200


def sentences(text: str) -> list[str]:
    """Non-empty sentences in order, whitespace collapsed."""
    pieces = [" ".join(p.split()) for p in SENTENCE_END.split(text or "")]
    return [p for p in pieces if p]


def method_sentence(text: str) -> str | None:
    """The first sentence that actually states a method, or None."""
    for sentence in sentences(text):
        if METHOD.search(sentence):
            return sentence[:SENTENCE_CHARS]
    return None


def is_intent_only(text: str) -> bool:
    """Wants or plans something and states no method anywhere."""
    return bool(INTENT.search(text or "")) and method_sentence(text) is None


def key_sentence(text: str) -> str:
    """Method sentence if any, else the opening sentences (up to a limit): the gist."""
    found = method_sentence(text)
    if found:
        return found
    gist = ""
    for sentence in sentences(text):
        if gist and len(gist) + len(sentence) > SENTENCE_CHARS:
            break
        gist += sentence
    return gist[:SENTENCE_CHARS]


def window(content: str, key: str, limit: int) -> str:
    """At most ``limit`` characters of ``content`` that include ``key`` when present."""
    flat = " ".join((content or "").split())
    if len(flat) <= limit:
        return flat
    at = flat.find(key) if key else -1
    start = max(0, min(at, len(flat) - limit)) if at > 0 else 0
    end = start + limit
    return ("…" if start else "") + flat[start : end - 1] + ("…" if end < len(flat) else flat[end - 1 : end])


def _bigrams(text: str) -> set[str]:
    return {run[i : i + 2] for run in CJK.findall(text) for i in range(len(run) - 1)}


def method_topic(sentence: str, other_text: str) -> str:
    """The short phrase naming what the method is about, from the sentence itself.

    Prefers a stretch of the method sentence that the other record does not
    contain, so the phrase says what is new about the method.
    """
    match = METHOD.search(sentence)
    clause = LEADING_FILLER.sub("", sentence[match.end() :] if match else sentence)
    other = _bigrams(other_text)
    folded = other_text.casefold()
    for token in TOKEN.findall(clause):
        if token[0].isascii():
            if token.casefold() not in folded:
                return token
            continue
        piece: list[str] = []
        for char in token + " ":
            if char in STOP_CHARS or char == " ":
                word = "".join(piece)
                piece = []
                if len(word) >= 2 and not _bigrams(word) & other:
                    return word[:4]
            else:
                piece.append(char)
    return clause[:6].strip("，。 ")


def target_phrase(target_text: str, terms: list[str]) -> str:
    """Join shared terms that sit next to each other in the target text."""
    spans = []
    for term in terms:
        at = target_text.casefold().find(term.casefold())
        if at >= 0:
            spans.append((at, at + len(term)))
    if not spans:
        return ""
    spans.sort()
    merged = [list(spans[0])]
    for start, end in spans[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    best = max(merged, key=lambda s: (s[1] - s[0], -s[0]))
    return target_text[best[0] : best[1]][:8]
