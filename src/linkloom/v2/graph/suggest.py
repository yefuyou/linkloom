"""Deterministic, explainable link suggestions. No model calls.

Two records are related when they share distinctive terms. Terms are ASCII
words and runs of CJK characters split at common function characters. The
score is the cosine of IDF-weighted bigram/word vectors, and the reason text
quotes the longest shared terms so a person can judge it at a glance.
"""

import hashlib
import math
import re
import sqlite3
from collections import Counter, defaultdict
from itertools import combinations
from typing import Any

from . import store as dt
from .queries import load_items, side, sort_time
from .text import method_topic, target_phrase

CROSS_THRESHOLD = 0.12
SAME_PROJECT_THRESHOLD = 0.22
METHOD_THRESHOLD = 0.06  # a stated method needs less overlap, but still distinctive terms
PER_NODE_LIMIT = 3
TOTAL_LIMIT = 200
MAX_TEXT_CHARS = 800
MAX_DOC_FREQ = 200
MENTION_SCORE = 0.6
FINGERPRINT_KEY = "suggest_fingerprint"

CJK = r"\u3400-\u4dbf\u4e00-\u9fff"
STOP_CHARS = set(
    "的了是在和与及也都就把被我你他她它们这那有不对为以并或用需要可会能从到上下中里个一其而之但如果么什还已将让很更最该每各每则又只"
)
WORD = re.compile(r"[a-z0-9][a-z0-9_]{2,}")
SEGMENT = re.compile(f"[{CJK}]+")
STOP_WORDS = frozenset(
    [
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "use",
        "used",
        "using",
        "are",
        "was",
        "has",
        "have",
        "not",
        "but",
        "you",
        "your",
        "can",
        "will",
    ]
)


def _segments(text: str) -> list[str]:
    """CJK runs of length >= 2 with function characters acting as separators."""
    out = []
    for run in SEGMENT.findall(text):
        piece = []
        for char in run + " ":
            if char in STOP_CHARS or char == " ":
                if len(piece) >= 2:
                    out.append("".join(piece))
                piece = []
            else:
                piece.append(char)
    return out


def _words(text: str) -> set[str]:
    return {w for w in WORD.findall(text) if w not in STOP_WORDS and not w.isdigit()}


class _Doc:
    def __init__(self, item: dict[str, Any]) -> None:
        raw = f"{item['subject']} {item['text']}"[:MAX_TEXT_CHARS].casefold()
        self.item = item
        self.segments = _segments(raw)
        self.words = _words(raw)
        self.tokens = {
            s[i : i + 2] for s in self.segments for i in range(len(s) - 1)
        } | self.words
        self.raw = raw


def _shared_terms(a: _Doc, b: _Doc) -> list[str]:
    """Longest shared substrings of CJK segments, plus shared ASCII words."""
    terms: list[str] = sorted(a.words & b.words, key=lambda w: (-len(w), w))
    for seg in a.segments:
        i = 0
        while i < len(seg) - 1:
            best = 0
            for j in range(len(seg), i + 1, -1):
                if any(seg[i:j] in other for other in b.segments):
                    best = j - i
                    break
            if best:
                term = seg[i : i + best]
                if term not in terms:
                    terms.append(term)
                i += best
            else:
                i += 1
    return terms


def _reason(a: dict, b: dict, terms: list[str], cross: bool) -> str:
    shown = "".join(f"『{t}』" for t in terms[:3])
    types = {a["type"], b["type"]}
    if not cross:
        return f"同一个项目里的两条记录都提到{shown}，可能是同一件事的不同侧面"
    if "inspiration" in types:
        return f"一条灵感和另一个项目的记录都涉及{shown}，也许能互相借鉴"
    return f"两个项目的记录都谈到{shown}，可能有关联，你来看看值不值得连起来"


def _method_pair(a: dict, b: dict) -> tuple[dict, dict] | None:
    """(method side, target side). Only a side whose own words state a method qualifies."""
    if a["method"] and b["method"]:
        older = a if sort_time(a["time"]) <= sort_time(b["time"]) else b
        return (older, b if older is a else a)
    if a["method"]:
        return a, b
    if b["method"]:
        return b, a
    return None


def _method_reason(src: dict, dst: dict, terms: list[str]) -> str:
    topic = method_topic(src["method"], f"{dst['subject']} {dst['text']}") or "有效"
    phrase = target_phrase(dst["text"], terms) or (terms[0] if terms else "这件事")
    return f"{src['project_name']}里记录了一个{topic}的做法，也许可以用到{dst['project_name']}的{phrase}上"


def _fingerprint(projects: dict, items: list[dict]) -> str:
    digest = hashlib.sha256()
    for item in sorted(items, key=lambda i: i["gid"]):
        digest.update(
            f"{item['gid']}\0{item['text']}\0{item['subject']}\0{item['project_name']}\n".encode()
        )
    return digest.hexdigest()


def candidates(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """All scored candidate pairs, strongest first. Pure function of the items."""
    docs = [_Doc(i) for i in items if not i["is_hub"] and not i["readonly"]]
    df: Counter[str] = Counter(t for d in docs for t in d.tokens)
    n = max(len(docs), 1)
    idf = {t: math.log(1 + n / c) for t, c in df.items()}
    norm = [math.sqrt(sum(idf[t] ** 2 for t in d.tokens)) or 1.0 for d in docs]
    postings: dict[str, list[int]] = defaultdict(list)
    for index, doc in enumerate(docs):
        for token in doc.tokens:
            if df[token] <= MAX_DOC_FREQ:
                postings[token].append(index)
    pairs: set[tuple[int, int]] = set()
    for members in postings.values():
        pairs.update(combinations(members, 2))
    found = []
    for i, j in sorted(pairs):
        a, b = docs[i], docs[j]
        shared = a.tokens & b.tokens
        score = sum(idf[t] ** 2 for t in shared) / (norm[i] * norm[j])
        cross = a.item["project_id"] != b.item["project_id"]
        if a.item["kind"] == b.item["kind"] == "project_state":
            continue  # progress notes of two projects are rarely reusable knowledge
        pair = _method_pair(a.item, b.item) if cross else None
        if score < (
            METHOD_THRESHOLD
            if pair
            else CROSS_THRESHOLD
            if cross
            else SAME_PROJECT_THRESHOLD
        ):
            continue
        terms = _shared_terms(a, b)
        distinctive = (
            any(len(t) >= 3 for t in terms)
            or len([t for t in terms if len(t) >= 2]) >= 2
        )
        if not distinctive:
            continue
        if cross and a.item["subject"] and a.item["subject"] == b.item["subject"]:
            score += 0.1
        found.append(
            {
                "a": a.item,
                "b": b.item,
                "score": score + (0.1 if pair else 0),
                "terms": terms[:5],
                "relation": "reuse" if pair else "related",
                "reason": _method_reason(*pair, terms)
                if pair
                else _reason(a.item, b.item, terms, cross),
                "method_gid": pair[0]["gid"] if pair else None,
                "method_text": pair[0]["method"] if pair else None,
                "target_project_id": pair[1]["project_id"] if pair else None,
            }
        )
    # Projects named inside another project's records.
    hubs = [i for i in items if i["is_hub"] and not i["readonly"]]
    for hub in hubs:
        name = hub["text"].casefold().strip()
        if len(name) < 2:
            continue
        for doc in docs:
            if doc.item["project_id"] != hub["project_id"] and name in doc.raw:
                found.append(
                    {
                        "a": hub,
                        "b": doc.item,
                        "score": MENTION_SCORE,
                        "terms": [hub["text"]],
                        "relation": "mention",
                        "reason": f"这条记录提到了『{hub['text']}』，可能与这个项目有关",
                    }
                )
    found.sort(key=lambda c: (-c["score"], c["a"]["gid"], c["b"]["gid"]))
    return found


def refresh(conn: sqlite3.Connection, *, force: bool = False) -> int:
    """Persist new suggestions for the current memory; return how many were added.

    Idempotent. Pairs already stored in any state (suggested, confirmed or
    ignored) are never touched, so decisions are never reversed.
    """
    dt.ensure_tables(conn)
    projects, items = load_items(conn)
    fingerprint = _fingerprint(projects, items)
    if not force and dt.get_meta(conn, FINGERPRINT_KEY) == fingerprint:
        return 0
    known = {
        (r["a_project_id"], r["a_ref"], r["b_project_id"], r["b_ref"])
        for r in dt.all_links(conn)
    }
    taken: Counter[str] = Counter()
    for row in dt.all_links(conn):
        if row["status"] != "ignored" and row["relation"] != "mention":
            taken[dt.gid(row["a_project_id"], row["a_ref"])] += 1
            taken[dt.gid(row["b_project_id"], row["b_ref"])] += 1
    added = 0
    with dt.tx(conn):
        for cand in candidates(items):
            a_key, b_key = dt.canonical(
                (cand["a"]["project_id"], cand["a"]["ref"]),
                (cand["b"]["project_id"], cand["b"]["ref"]),
            )
            if (*a_key, *b_key) in known:
                continue
            limited = cand["relation"] != "mention"
            if limited and (
                taken[cand["a"]["gid"]] >= PER_NODE_LIMIT
                or taken[cand["b"]["gid"]] >= PER_NODE_LIMIT
            ):
                continue
            if added >= TOTAL_LIMIT:
                break
            first, second = (
                (cand["a"], cand["b"])
                if (cand["a"]["project_id"], cand["a"]["ref"]) == a_key
                else (cand["b"], cand["a"])
            )
            if dt.insert_suggestion(
                conn,
                a_key,
                b_key,
                relation=cand["relation"],
                reason=cand["reason"],
                score=cand["score"],
                evidence={
                    "a": side(first),
                    "b": side(second),
                    "terms": cand["terms"],
                    "method_gid": cand.get("method_gid"),
                    "method_text": cand.get("method_text"),
                    "target_project_id": cand.get("target_project_id"),
                },
            ):
                added += 1
                taken[cand["a"]["gid"]] += 1
                taken[cand["b"]["gid"]] += 1
        dt.set_meta(conn, FINGERPRINT_KEY, fingerprint)
    return added
