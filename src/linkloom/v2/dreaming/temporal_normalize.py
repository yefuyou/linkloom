"""Deterministic relative-to-absolute time normalization (Spec §3.3).

Expressions resolve against the evidence episode's ``occurred_at`` (never the
import time). Without an anchor, relative expressions stay unknown; only
explicit dates resolve. Nothing is ever guessed.

Conventions:
- Weeks are Monday-based intervals ``[Monday, Sunday]``.
- A resolved value is an inclusive interval of ISO dates. A single day has
  ``valid_from == valid_to``.
- "N units ago/later" resolves to the whole calendar unit that contains the
  shifted anchor (day, Monday-based week, month, year).
- Chinese ``上周六`` / ``下周一`` / ``这周三`` select a weekday inside the
  Monday-based week that is shifted from the anchor's week.
- English ``next|last Friday`` select the nearest such weekday strictly
  after/before the anchor date, and ``this Friday`` the one inside the
  anchor's own week. ``next|last March`` select the nearest such month
  strictly after/before the anchor's month.
- The date part of the anchor timestamp is used as written (no time zone
  conversion).
"""

import calendar
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

Reason = Literal["resolved", "needs_anchor", "unsupported"]


@dataclass(frozen=True)
class Interval:
    """Inclusive ISO date interval."""

    valid_from: str
    valid_to: str


@dataclass(frozen=True)
class Normalization:
    """Outcome of one rule-based normalization attempt."""

    expression: str
    interval: Interval | None
    reason: Reason
    source: str = "rule"


@dataclass(frozen=True)
class TimeResolution:
    """A resolved valid-time interval and who produced it (``rule`` or ``model``)."""

    expression: str
    valid_from: str | None
    valid_to: str | None
    source: str
    anchor: str | None = None


def parse_timestamp(value: str | None) -> datetime | None:
    """Parse an ISO 8601 timestamp or date. Missing or invalid input gives None."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def is_expired(valid_to: str | None, now: datetime) -> bool:
    """Return True if ``valid_to`` lies before ``now``.

    A bare date is valid through the end of that day. Unparsable or missing
    values never expire.
    """
    if not valid_to:
        return False
    stamp = valid_to.strip()
    if len(stamp) == 10:
        try:
            return date.fromisoformat(stamp) < now.date()
        except ValueError:
            return False
    end = parse_timestamp(stamp)
    if end is None:
        return False
    if end.tzinfo is None:
        end = end.replace(tzinfo=now.tzinfo)
    if now.tzinfo is None:
        return end.replace(tzinfo=None) < now
    return end < now


# --- helpers ---------------------------------------------------------------

_ZH_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}  # fmt: skip
_EN_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12,
}  # fmt: skip
_ZH_NUM = r"\d+|[零〇一二两三四五六七八九十]{1,3}"
_EN_NUM = r"\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"

_EN_WEEKDAYS = {
    "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2,
    "wed": 2, "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4,
    "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
}  # fmt: skip
_EN_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10,
    "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}  # fmt: skip
_ZH_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_ZH_WEEKDAYS |= {str(i + 1): i for i in range(6)} | {"7": 6}


def _canonical(expression: str) -> str:
    text = unicodedata.normalize("NFKC", expression).strip().casefold()
    text = re.sub(r"\s+", " ", text)
    return text.strip(" .,;!?。，；！？")


def _zh_int(token: str) -> int:
    if token.isdigit():
        return int(token)
    if "十" in token:
        tens, _, ones = token.partition("十")
        return (_ZH_DIGITS[tens] if tens else 1) * 10 + (
            _ZH_DIGITS[ones] if ones else 0
        )
    if len(token) == 1:
        return _ZH_DIGITS[token]
    raise ValueError(token)


def _en_int(token: str) -> int:
    return int(token) if token.isdigit() else _EN_NUMBERS[token]


def _day(value: date) -> Interval:
    iso = value.isoformat()
    return Interval(iso, iso)


def _week_of(value: date) -> Interval:
    monday = value - timedelta(days=value.weekday())
    return Interval(monday.isoformat(), (monday + timedelta(days=6)).isoformat())


def _month_of(year: int, month: int) -> Interval:
    last = calendar.monthrange(year, month)[1]
    return Interval(f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{last:02d}")


def _year_of(year: int) -> Interval:
    return Interval(f"{year:04d}-01-01", f"{year:04d}-12-31")


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _shifted(unit: str, anchor: date, amount: int) -> Interval:
    """The calendar ``unit`` containing ``anchor`` shifted by ``amount`` units."""
    if unit == "day":
        return _day(anchor + timedelta(days=amount))
    if unit == "week":
        return _week_of(anchor + timedelta(days=7 * amount))
    if unit == "month":
        return _month_of(*_shift_month(anchor.year, anchor.month, amount))
    return _year_of(anchor.year + amount)


def _weekday_in_week(anchor: date, week_shift: int, weekday: int) -> Interval:
    monday = anchor - timedelta(days=anchor.weekday()) + timedelta(weeks=week_shift)
    return _day(monday + timedelta(days=weekday))


def _nearest_weekday(anchor: date, direction: str, weekday: int) -> Interval:
    if direction == "this":
        return _weekday_in_week(anchor, 0, weekday)
    if direction == "next":
        return _day(anchor + timedelta(days=(weekday - anchor.weekday()) % 7 or 7))
    return _day(anchor - timedelta(days=(anchor.weekday() - weekday) % 7 or 7))


def _nearest_month(anchor: date, direction: str, month: int) -> Interval:
    if direction == "this":
        year = anchor.year
    elif direction == "next":
        year = anchor.year if month > anchor.month else anchor.year + 1
    else:
        year = anchor.year if month < anchor.month else anchor.year - 1
    return _month_of(year, month)


# --- rule table ------------------------------------------------------------

Handler = Callable[[re.Match[str], date], Interval]


@dataclass(frozen=True)
class _Rule:
    pattern: re.Pattern[str]
    handler: Handler
    needs_anchor: bool = True


def _rule(pattern: str, handler: Handler, *, needs_anchor: bool = True) -> _Rule:
    return _Rule(re.compile(pattern), handler, needs_anchor)


_ZH_DAY_WORDS = {
    "大前天": -3, "前天": -2, "昨天": -1, "昨日": -1, "今天": 0, "今日": 0,
    "明天": 1, "明日": 1, "后天": 2, "大后天": 3,
}  # fmt: skip
_EN_DAY_WORDS = {
    "day before yesterday": -2, "yesterday": -1, "today": 0, "tomorrow": 1,
    "day after tomorrow": 2,
}  # fmt: skip
_ZH_WEEK_SHIFT = {"上上": -2, "上": -1, "这": 0, "本": 0, "下": 1, "下下": 2}
_ZH_MONTH_WORDS = {
    "上上个月": -2, "上个月": -1, "上月": -1, "这个月": 0, "这月": 0, "本月": 0,
    "当月": 0, "下个月": 1, "下月": 1, "下下个月": 2,
}  # fmt: skip
_ZH_YEAR_WORDS = {
    "大前年": -3,
    "前年": -2,
    "去年": -1,
    "今年": 0,
    "本年": 0,
    "明年": 1,
    "后年": 2,
}
_EN_DIRECTION = {"last": -1, "this": 0, "next": 1}
_ZH_UNITS = {
    "天": "day", "日": "day", "周": "week", "星期": "week", "礼拜": "week",
    "月": "month", "年": "year",
}  # fmt: skip
_EN_UNITS = {"day": "day", "week": "week", "month": "month", "year": "year"}


def _alt(words: dict) -> str:
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


def _abs_date(m: re.Match[str], _: date) -> Interval:
    return _day(date(int(m["y"]), int(m["m"]), int(m["d"])))


def _abs_month(m: re.Match[str], _: date) -> Interval:
    if not 1 <= int(m["m"]) <= 12:
        raise ValueError(m["m"])
    return _month_of(int(m["y"]), int(m["m"]))


def _abs_year(m: re.Match[str], _: date) -> Interval:
    return _year_of(int(m["y"]))


def _zh_offset(m: re.Match[str], anchor: date) -> Interval:
    amount = _zh_int(m["n"])
    sign = -1 if m["dir"] in ("前", "之前", "以前") else 1
    return _shifted(_ZH_UNITS[m["unit"]], anchor, sign * amount)


def _en_ago(m: re.Match[str], anchor: date) -> Interval:
    return _shifted(_EN_UNITS[m["unit"]], anchor, -_en_int(m["n"]))


def _en_ahead(m: re.Match[str], anchor: date) -> Interval:
    return _shifted(_EN_UNITS[m["unit"]], anchor, _en_int(m["n"]))


def _zh_year_month(m: re.Match[str], anchor: date) -> Interval:
    month = _zh_int(m["m"])
    if not 1 <= month <= 12:
        raise ValueError(month)
    return _month_of(anchor.year + _ZH_YEAR_WORDS[m["y"]], month)


_RULES: tuple[_Rule, ...] = (
    # Explicit dates need no anchor.
    _rule(r"(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})", _abs_date, needs_anchor=False),
    _rule(
        r"(?P<y>\d{4})年(?P<m>\d{1,2})月(?P<d>\d{1,2})[日号]",
        _abs_date,
        needs_anchor=False,
    ),
    _rule(r"(?P<y>\d{4})-(?P<m>\d{1,2})", _abs_month, needs_anchor=False),
    _rule(r"(?P<y>\d{4})年(?P<m>\d{1,2})月", _abs_month, needs_anchor=False),
    _rule(r"(?P<y>\d{4})年", _abs_year, needs_anchor=False),
    _rule(
        rf"(?P<month>{_alt(_EN_MONTHS)}) (?P<y>\d{{4}})",
        lambda m, _: _month_of(int(m["y"]), _EN_MONTHS[m["month"]]),
        needs_anchor=False,
    ),
    # Chinese day words and offsets.
    _rule(
        rf"(?P<w>{_alt(_ZH_DAY_WORDS)})",
        lambda m, a: _day(a + timedelta(days=_ZH_DAY_WORDS[m["w"]])),
    ),
    _rule(
        rf"(?P<n>{_ZH_NUM})个?(?P<unit>天|日|周|星期|礼拜|月|年)(?P<dir>之前|以前|前|之后|以后|后)",
        _zh_offset,
    ),
    # Chinese weeks and weekdays.
    _rule(
        rf"(?P<rel>{_alt(_ZH_WEEK_SHIFT)})个?(?:周|星期|礼拜)",
        lambda m, a: _week_of(a + timedelta(weeks=_ZH_WEEK_SHIFT[m["rel"]])),
    ),
    _rule(
        rf"(?P<rel>{_alt(_ZH_WEEK_SHIFT)})个?(?:周|星期|礼拜)(?P<wd>[一二三四五六日天1-7])",
        lambda m, a: _weekday_in_week(
            a, _ZH_WEEK_SHIFT[m["rel"]], _ZH_WEEKDAYS[m["wd"]]
        ),
    ),
    # Chinese months and years.
    _rule(
        rf"(?P<w>{_alt(_ZH_MONTH_WORDS)})",
        lambda m, a: _shifted("month", a, _ZH_MONTH_WORDS[m["w"]]),
    ),
    _rule(
        rf"(?P<w>{_alt(_ZH_YEAR_WORDS)})",
        lambda m, a: _year_of(a.year + _ZH_YEAR_WORDS[m["w"]]),
    ),
    _rule(
        rf"(?P<y>{_alt(_ZH_YEAR_WORDS)})(?P<m>\d{{1,2}}|[零〇一二两三四五六七八九十]{{1,3}})月份?",
        _zh_year_month,
    ),
    # English.
    _rule(
        rf"(?P<w>{_alt(_EN_DAY_WORDS)})",
        lambda m, a: _day(a + timedelta(days=_EN_DAY_WORDS[m["w"]])),
    ),
    _rule(rf"(?P<n>{_EN_NUM}) (?P<unit>day|week|month|year)s? ago", _en_ago),
    _rule(rf"in (?P<n>{_EN_NUM}) (?P<unit>day|week|month|year)s?", _en_ahead),
    _rule(
        rf"(?P<n>{_EN_NUM}) (?P<unit>day|week|month|year)s? (?:from now|later|hence)",
        _en_ahead,
    ),
    _rule(
        r"(?P<dir>last|this|next) (?P<unit>week|month|year)",
        lambda m, a: _shifted(_EN_UNITS[m["unit"]], a, _EN_DIRECTION[m["dir"]]),
    ),
    _rule(
        rf"(?P<dir>last|this|next) (?P<wd>{_alt(_EN_WEEKDAYS)})",
        lambda m, a: _nearest_weekday(a, m["dir"], _EN_WEEKDAYS[m["wd"]]),
    ),
    _rule(
        rf"(?P<dir>last|this|next) (?P<month>{_alt(_EN_MONTHS)})",
        lambda m, a: _nearest_month(a, m["dir"], _EN_MONTHS[m["month"]]),
    ),
)


def normalize_expression(
    expression: str, anchor: datetime | date | None
) -> Normalization:
    """Resolve ``expression`` against ``anchor`` using deterministic rules.

    The result reason is ``resolved``, ``needs_anchor`` (relative expression
    without an anchor: keep valid time unknown) or ``unsupported`` (no rule
    matches, or the text names an impossible date).
    """
    text = _canonical(expression)
    anchor_date = anchor.date() if isinstance(anchor, datetime) else anchor
    for rule in _RULES:
        match = rule.pattern.fullmatch(text)
        if not match:
            continue
        if rule.needs_anchor and anchor_date is None:
            return Normalization(expression, None, "needs_anchor")
        try:
            interval = rule.handler(match, anchor_date or date.min)
        except (ValueError, OverflowError, KeyError):
            return Normalization(expression, None, "unsupported")
        return Normalization(expression, interval, "resolved")
    return Normalization(expression, None, "unsupported")
