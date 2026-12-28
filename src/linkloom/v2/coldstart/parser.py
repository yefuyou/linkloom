"""Deterministic parser for memory exports (structured, loose text, JSON).

No models and no heuristics beyond fixed alias tables and line structure:

* JSON: a top-level array (optionally inside a code fence). Each element is a
  string or an object with ``content``/``text`` and optional metadata.
* Text/Markdown: ``#`` headings choose the section, list items and paragraphs
  become items. A list item may carry metadata as
  ``content | time: .. | valid: .. | source: ..`` or as indented sub-bullets.

Anything that cannot become an item is returned as a :class:`ParseFailure`
with its raw text, so callers can preserve it.

Line numbers are 1-based and refer to the text handed to :func:`parse_export`.
For JSON they are the lines where each array element starts and ends.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import date

from ..web.chatgpt import messages
from .models import ParsedItem, ParseFailure, ParseResult

SECTION_ALIASES: dict[str, tuple[str, ...]] = {
    "Profile": (
        "profile",
        "user profile",
        "画像",
        "用户画像",
        "个人画像",
        "个人资料",
        "简介",
    ),
    "Preferences": (
        "preferences",
        "preference",
        "偏好",
        "偏好设置",
        "喜好",
        "用户偏好",
    ),
    "Projects": ("projects", "project", "项目", "项目列表", "活跃项目"),
    "Decisions": ("decisions", "decision", "决定", "决策", "决定与决策", "重要决定"),
    "Timeline": ("timeline", "时间线", "时间轴", "大事记"),
    "Ideas": ("ideas", "idea", "想法", "点子"),
}
SECTION_KIND: dict[str, str] = {
    "Profile": "profile",
    "Preferences": "preference",
    "Projects": "project_state",
    "Decisions": "code_decision",
    "Timeline": "fact",
    "Ideas": "idea",
}
UNSORTED = "Unsorted"

_ALIAS_INDEX = {
    alias: name for name, aliases in SECTION_ALIASES.items() for alias in aliases
}
_FIELD_ALIASES = {
    "content": ("content", "内容"),
    "time": ("time", "date", "when", "approx time", "时间", "大致时间", "日期"),
    "valid": (
        "still_valid",
        "still valid",
        "valid",
        "是否仍有效",
        "是否有效",
        "仍有效",
        "有效",
    ),
    "source": ("source", "source note", "来源", "来源说明", "出处"),
}
_FIELD_INDEX = {
    alias: key for key, aliases in _FIELD_ALIASES.items() for alias in aliases
}
_JSON_KEYS = {
    "content": ("content", "text", "memory", "value", "summary", "note"),
    "section": ("section", "category", "type", "kind", "topic"),
    "time": ("time", "date", "timestamp", "occurred_at", "created_at", "when"),
    "valid": ("still_valid", "valid", "is_valid", "active"),
    "source": ("source", "source_note"),
    "role": ("role", "author", "speaker"),
}
_YES = frozenset({"yes", "y", "true", "valid", "是", "有效", "仍有效", "仍然有效"})
_NO = frozenset(
    {"no", "n", "false", "invalid", "否", "无效", "已失效", "不再有效", "失效"}
)
_PLACEHOLDERS = frozenset(
    {"unknown", "n/a", "na", "none", "null", "无", "未知", "暂无", "-", "—"}
)
_DATE = re.compile(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")
_FENCES = ("```", "~~~")


def parse_valid(value: object) -> str:
    """Normalize a "still valid" value to ``yes``, ``no`` or ``unknown``."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = str(value).strip().lower().strip("。.")
    if text in _YES:
        return "yes"
    if text in _NO:
        return "no"
    return "unknown"


def parse_explicit_date(text: str, *, leading_only: bool = False) -> str | None:
    """Return an ISO date (YYYY-MM-DD) if ``text`` states a full calendar date.

    Years, months and relative phrases ("last year") yield ``None``: valid time
    is never invented. With ``leading_only`` the date must start the text.
    """
    match = _DATE.match(text.strip()) if leading_only else _DATE.search(text)
    if not match:
        return None
    try:
        return date(int(match[1]), int(match[2]), int(match[3])).isoformat()
    except ValueError:
        return None


def match_section(title: str) -> str | None:
    """Map a heading to a canonical section name via the alias table, or None."""
    cleaned = title.strip().strip("#*_`:： ").strip()
    cleaned = (
        cleaned.lstrip("0123456789").lstrip(".)、 ")
        if cleaned[:1].isdigit()
        else cleaned
    )
    candidates = [cleaned]
    for sep in ("/", "／", "|", "(", "（", "·"):
        candidates = [part for chunk in candidates for part in chunk.split(sep)]
    for candidate in [cleaned, *candidates]:
        key = candidate.strip().strip(")）:：*_ ").lower()
        if key in _ALIAS_INDEX:
            return _ALIAS_INDEX[key]
    return None


def _is_garbled(text: str) -> bool:
    return any(ch == "\ufffd" or (ord(ch) < 32 and ch not in "\t\n") for ch in text)


def _is_placeholder(content: str) -> bool:
    return content.strip().strip(" .。()（）").lower() in _PLACEHOLDERS


def _split_key(text: str) -> tuple[str, str] | None:
    """Split ``key: value`` when ``key`` is a known field name."""
    for sep in (":", "："):
        head, found, tail = text.partition(sep)
        if found and head.strip().lower() in _FIELD_INDEX:
            return _FIELD_INDEX[head.strip().lower()], tail.strip()
    return None


def _split_inline(text: str) -> tuple[str, dict[str, str]]:
    """Split ``content | key: value | ...`` into content and recognized fields."""
    fields: dict[str, str] = {}
    content_parts: list[str] = []
    for part in (p.strip() for p in text.split("|")):
        pair = _split_key(part)
        if pair and pair[0] != "content" and pair[0] not in fields:
            fields[pair[0]] = pair[1]
        elif pair and pair[0] == "content" and not content_parts:
            content_parts.append(pair[1])
        elif part:
            content_parts.append(part)
    return " | ".join(content_parts), fields


@dataclass
class _Builder:
    """Accumulates the lines of one list item or paragraph."""

    section: str | None
    is_list: bool
    indent: int
    lines: list[tuple[int, str]] = field(default_factory=list)
    content: list[str] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)


def _item_from(
    content: str,
    fields: dict[str, str],
    section: str | None,
    raw: str,
    start: int,
    end: int,
) -> ParsedItem:
    name = section or UNSORTED
    time_text = fields.get("time", "")
    if time_text.strip().lower() in _PLACEHOLDERS:
        time_text = ""
    source = fields.get("source", "")
    if source.strip().lower() in _PLACEHOLDERS:
        source = ""
    valid_from = parse_explicit_date(time_text) if time_text else None
    if valid_from is None and not time_text:
        valid_from = parse_explicit_date(content, leading_only=True)
    return ParsedItem(
        content=content,
        section=name,
        kind=SECTION_KIND.get(name, "fact"),
        raw=raw,
        line_start=start,
        line_end=end,
        time_text=time_text,
        still_valid=parse_valid(fields["valid"]) if "valid" in fields else "unknown",
        source_note=source,
        valid_from=valid_from,
    )


class _TextParser:
    """Line scanner for Markdown / plain-text exports."""

    def __init__(self) -> None:
        self.items: list[ParsedItem] = []
        self.failures: list[ParseFailure] = []
        self.warnings: list[str] = []
        self.placeholders = 0
        self.structured = False
        self._section: str | None = None
        self._current: _Builder | None = None
        self._in_fence = False

    def run(self, lines: list[str]) -> None:
        for number, line in enumerate(lines, start=1):
            self._line(number, line.rstrip())
        self._flush()
        if self._in_fence:
            self.warnings.append("unclosed code fence; content was still parsed")
        if self.structured:
            self._demote_preamble()

    def _line(self, number: int, line: str) -> None:
        stripped = line.strip()
        if stripped.startswith(_FENCES):
            self._flush()
            self._in_fence = not self._in_fence
            return
        if not stripped or set(stripped) <= set("-*_=") and len(stripped) >= 3:
            self._flush()
            return
        title = self._heading(stripped)
        if title is not None:
            self._flush()
            known = match_section(title)
            self.structured = self.structured or known is not None
            self._section = known or title.strip("#*_` :：")[:60] or UNSORTED
            return
        indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())
        bullet = self._bullet(line.expandtabs(4).lstrip())
        cur = self._current
        if bullet is not None:
            if cur is not None and cur.is_list and indent > cur.indent:
                self._nested(cur, number, line, bullet)
                return
            self._flush()
            self._current = _Builder(self._section, True, indent)
            self._add(number, line, bullet)
        elif cur is not None:
            self._add(number, line, stripped)
        else:
            self._current = _Builder(self._section, False, indent)
            self._add(number, line, stripped)

    @staticmethod
    def _heading(stripped: str) -> str | None:
        if stripped.startswith("#"):
            hashes = len(stripped) - len(stripped.lstrip("#"))
            if hashes <= 6 and stripped[hashes : hashes + 1] == " ":
                return stripped[hashes:].strip()
            return None
        core = stripped.strip("*_ ").rstrip(":：").strip().lower()
        return stripped if len(stripped) <= 40 and core in _ALIAS_INDEX else None

    @staticmethod
    def _bullet(text: str) -> str | None:
        if text[:2] in ("- ", "* ", "+ ", "• "):
            return text[2:].strip()
        digits = len(text) - len(text.lstrip("0123456789"))
        if 0 < digits <= 3 and text[digits : digits + 2] in (". ", ") "):
            return text[digits + 2 :].strip()
        return None

    def _nested(self, cur: _Builder, number: int, line: str, bullet: str) -> None:
        pair = _split_key(bullet)
        cur.lines.append((number, line))
        if pair and pair[0] != "content":
            cur.fields.setdefault(pair[0], pair[1])
        else:
            cur.content.append(pair[1] if pair else bullet)

    def _add(self, number: int, line: str, text: str) -> None:
        cur = self._current
        assert cur is not None
        cur.lines.append((number, line))
        if len(cur.lines) == 1 and cur.is_list:
            content, fields = _split_inline(text)
            cur.content.append(content)
            cur.fields.update(fields)
        else:
            cur.content.append(text)

    def _flush(self) -> None:
        cur, self._current = self._current, None
        if cur is None or not cur.lines:
            return
        start, end = cur.lines[0][0], cur.lines[-1][0]
        raw = "\n".join(text for _, text in cur.lines)
        content = " ".join(part for part in cur.content if part).strip()
        if _is_garbled(raw):
            self.failures.append(
                ParseFailure(
                    raw, start, end, "garbled text (control or replacement characters)"
                )
            )
        elif not content and cur.fields:
            self.failures.append(
                ParseFailure(raw, start, end, "missing content (metadata only)")
            )
        elif not content or _is_placeholder(content):
            self.placeholders += 1
        else:
            self.items.append(
                _item_from(content, cur.fields, cur.section, raw, start, end)
            )

    def _demote_preamble(self) -> None:
        """In a structured export, text before the first section is chat noise: keep it raw."""
        kept: list[ParsedItem] = []
        for item in self.items:
            if item.section == UNSORTED:
                self.failures.append(
                    ParseFailure(
                        item.raw,
                        item.line_start,
                        item.line_end,
                        "text outside any section",
                    )
                )
            else:
                kept.append(item)
        self.items = kept
        self.failures.sort(key=lambda f: f.line_start)


def _unfence(text: str) -> str:
    """Blank out code-fence marker lines, preserving line numbers."""
    return "\n".join(
        "" if line.strip().startswith(_FENCES) else line for line in text.split("\n")
    )


def _array_elements(plain: str, bracket: int) -> list[tuple[object, int, int]]:
    """Decode the array opening at ``plain[bracket]`` into ``(value, start, end)`` per element."""
    decoder = json.JSONDecoder()
    elements: list[tuple[object, int, int]] = []
    pos = bracket + 1
    while True:
        while plain[pos].isspace() or plain[pos] == ",":
            pos += 1
        if plain[pos] == "]":
            return elements
        obj, end = decoder.raw_decode(plain, pos)
        elements.append((obj, pos, end))
        pos = end


def _sole_list_member(plain: str, brace: int) -> int | None:
    """Offset of the only list-valued member of the object at ``plain[brace]``, else None."""
    decoder = json.JSONDecoder()
    found: list[int] = []
    pos = brace + 1
    while True:
        while plain[pos].isspace() or plain[pos] == ",":
            pos += 1
        if plain[pos] == "}":
            break
        _key, pos = decoder.raw_decode(plain, pos)
        while plain[pos].isspace() or plain[pos] == ":":
            pos += 1
        value, end = decoder.raw_decode(plain, pos)
        if isinstance(value, list):
            found.append(pos)
        pos = end
    return found[0] if len(found) == 1 else None


def _json_elements(plain: str) -> list[tuple[object, int, int]] | None:
    """Return ``(value, start_offset, end_offset)`` per exported element.

    A top-level array yields its elements. An object with exactly one list-valued
    member (``{"memories": [...]}``) yields that list's elements. Any other value
    is a single element.
    """
    start = len(plain) - len(plain.lstrip())
    try:
        value = json.loads(plain)
    except json.JSONDecodeError:
        return None
    if isinstance(value, list):
        return _array_elements(plain, start)
    if isinstance(value, dict):
        inner = _sole_list_member(plain, start)
        if inner is not None:
            return _array_elements(plain, inner)
    return [(value, start, len(plain.rstrip()))]


def _pick(obj: dict[str, object], names: tuple[str, ...]) -> object | None:
    lowered = {str(k).lower(): v for k, v in obj.items()}
    for name in names:
        value = lowered.get(name)
        if value not in (None, ""):
            return value
    return None


def _json_item(obj: object, raw: str, start: int, end: int) -> ParsedItem | str:
    """Convert one JSON element to an item, or return the failure reason."""
    if isinstance(obj, str):
        content, meta = obj.strip(), {}
    elif isinstance(obj, dict):
        picked = _pick(obj, _JSON_KEYS["content"])
        content = picked.strip() if isinstance(picked, str) else ""
        meta = {
            k: _pick(obj, names) for k, names in _JSON_KEYS.items() if k != "content"
        }
    else:
        return f"unsupported JSON element ({type(obj).__name__})"
    if not content:
        return "missing content"
    if _is_garbled(content):
        return "garbled text (control or replacement characters)"
    if _is_placeholder(content):
        return "placeholder"
    section = match_section(str(meta["section"])) if meta.get("section") else None
    label = section or (
        str(meta["section"]).strip()[:60] if meta.get("section") else None
    )
    fields = {
        key: str(meta[key]) for key in ("time", "source") if meta.get(key) is not None
    }
    if meta.get("valid") is not None:
        fields["valid"] = parse_valid(meta["valid"])
    item = _item_from(content, fields, label, raw, start, end)
    if meta.get("role") is not None:
        note = f"claimed role: {meta['role']} (not trusted)"
        item = replace(item, notes=(note,))
    return item


def _parse_json(plain: str) -> ParseResult | None:
    elements = _json_elements(plain)
    if elements is None:
        return None
    items: list[ParsedItem] = []
    failures: list[ParseFailure] = []
    placeholders = 0
    for obj, begin, end in elements:
        start_line = plain.count("\n", 0, begin) + 1
        end_line = plain.count("\n", 0, end) + 1
        raw = plain[begin:end]
        if isinstance(obj, dict) and isinstance(obj.get("mapping"), dict):
            try:
                records = list(messages([obj]))
            except (AttributeError, TypeError, ValueError, OverflowError, OSError):
                records = []
            if records:
                for record in records:
                    fields = {
                        "content": record.text,
                        "role": record.role,
                        "time": record.date,
                        "source": record.title,
                    }
                    item = _json_item(fields, record.text, start_line, end_line)
                    if isinstance(item, ParsedItem):
                        items.append(item)
                    elif item == "placeholder":
                        placeholders += 1
                    else:
                        failures.append(
                            ParseFailure(record.text, start_line, end_line, item)
                        )
                continue
        result = _json_item(obj, raw, start_line, end_line)
        if isinstance(result, ParsedItem):
            items.append(result)
        elif result == "placeholder":
            placeholders += 1
        else:
            failures.append(ParseFailure(raw, start_line, end_line, result))
    return ParseResult(tuple(items), tuple(failures), (), "json", placeholders)


def parse_export(text: str) -> ParseResult:
    """Parse an export into items and failures. Pure and deterministic."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    plain = _unfence(text)
    probe = plain.strip()
    warnings: list[str] = []
    if probe[:1] in ("[", "{"):
        parsed = _parse_json(plain)
        if parsed is not None:
            return parsed
        if probe[:2] in ("[{", '["') or probe[:1] == "{":
            warnings.append("looks like JSON but is invalid; parsed as plain text")
    scanner = _TextParser()
    scanner.run(text.split("\n"))
    warnings.extend(scanner.warnings)
    if scanner.placeholders:
        warnings.append(
            f"skipped {scanner.placeholders} empty placeholder item(s) (unknown/none)"
        )
    if not scanner.items and not scanner.failures:
        warnings.append("no importable items found")
    return ParseResult(
        tuple(scanner.items),
        tuple(scanner.failures),
        tuple(warnings),
        "structured" if scanner.structured else "loose",
        scanner.placeholders,
    )
