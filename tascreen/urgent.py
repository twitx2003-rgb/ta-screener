"""Urgent news without Claude (owner, 2026-12-28: on 2026-12-25 the subscription's usage limit was
reached and for 14 hours no news came, and nobody was told).

While Claude cannot read the posts, a post goes out as it is, in English, only when its own words
say that something that moves Wall Street has happened. Plain rules, so few and strict: an event
that happened (not "may", "expected", "why", a question), at most one story a pass, one of a kind
in KIND_GAP_S, DAILY_MAX a day. Claude's own choice, when it is back, takes everything else.
"""
from __future__ import annotations

import re
from typing import Any

from .watchlist import mentions

FRESH_S = 3600               # a post waiting longer than this is not sent any more
KIND_GAP_S = 3 * 3600        # ten accounts tell one event: one story of a kind
DAILY_MAX = 6
TITLE = "דחוף, באנגלית (עוד בלי סיכום)"

# ten billion dollars and up: a smaller deal is not urgent for the whole market
_MONEY = r"\$\s?(?:\d{2,}(?:[.,]\d+)*\s?(?:billion|bn|b)|[\d.]+\s?(?:trillion|tn))\b"
# the first that fits is the post's kind
KINDS: tuple[tuple[str, re.Pattern[str]], ...] = tuple((name, re.compile(rule, re.I | re.S)) for name, rule in (
    ("halt", r"\btrading (?:is |was |has been )?(?:halted|suspended)\b|\bcircuit breakers? (?:is |are |was |were )?triggered\b"),
    ("fed", r"\b(?:fed|federal reserve|fomc)\b.{0,40}\b(?:cuts?|raises?|hikes?|lowers?|holds?|keeps?|leaves?)\b.{0,40}\brates?\b"),
    ("market", r"\b(?:stocks|wall street|nasdaq|s&p 500|dow|stock futures)\b.{0,30}\b(?:plunges?|plummets?|crash(?:es)?|tumbles?|nosedives?|soars?|surges?)\b"),
    ("data", r"\b(?:cpi|inflation|payrolls|jobs report|unemployment rate|gdp|employers)\b.{0,60}\b(?:rose|fell|rises|falls|jumps|jumped|slows|slowed|eases|eased|cools|cooled|climbs|climbed|adds|added|accelerates|accelerated)\b.{0,80}\d"),
    ("bankruptcy", r"\bfile[sd]? for (?:chapter 11|bankruptcy)\b"),
    ("deal", rf"\b(?:to|agrees? to|agreed to|will) (?:buy|acquire)\b(?! back).{{0,120}}{_MONEY}|{_MONEY}.{{0,60}}\b(?:takeover|acquisition|merger) (?:of|with)\b"),
    ("tariffs", r"\b(?:announces?|announced|imposes?|imposed|signs?|signed|suspends?|suspended|strikes? down|struck down)\b.{0,60}\btariffs?\b"),
    ("war", r"\bdeclare[sd]? war\b|\b(?:launche[sd]|carried out|begins?|began)\b.{0,40}\b(?:air ?strikes?|missiles?|strikes on|invasion)\b|\bcloses? the strait of hormuz\b"),
))
# a rumor, a forecast, an opinion, a story about the past
_NOT_YET = re.compile(r"\?|\b(?:(?-i:may)|might|could|would|should|if|whether|expect(?:s|ed)?|forecasts?|predicts?|likely|unlikely|poll|"
                      r"survey|analysts?|strategists?|economists? (?:say|see)|opinion|column|why|how|what|history|anniversary|"
                      r"years? ago|last year|considers?|considering|weighs?|weighing|in talks|exploring|plans? to|bets?|ahead of)\b", re.I)


_THAN_EXPECTED = re.compile(r"\b(?:than|as|versus|vs\.?) (?:was |were )?(?:expected|forecast|economists expected|analysts expected)\b", re.I)


def kind(text: str) -> str | None:
    """What happened, by the post's own words; None when it is not surely urgent."""
    text = " ".join((text or "").split())
    if _NOT_YET.search(_THAN_EXPECTED.sub("", text)):
        return None
    return next((name for name, rule in KINDS if rule.search(text)), None)


# worth asking Claude at once instead of at the next round: wider than `kind`, as Claude still judges it
_HOT = re.compile(r"^\W*(?:breaking|just in|alert|exclusive)\b|\b(?:halted|recalls?|resigns?|steps down|ousted|bankruptcy|chapter 11|"
                  r"guidance|outlook|beats?|misses|tops estimates|acquires?|acquisition|merger|takeover|to buy|fda|tariffs?|sanctions?|"
                  r"rate (?:cut|hike|decision)|cpi|payrolls|plunges?|soars?|surges?|tumbles?|crash(?:es)?|missiles?|air ?strikes?|ceasefire)\b", re.I)


def hot(text: str, holdings: list[str] | tuple = ()) -> bool:
    """Whether a waiting post should be judged now (xnews.run_once)."""
    return kind(text) is not None or bool(_HOT.search(text or "")) or bool(holdings and mentions(text, list(holdings)))


def choose(rows: list[dict[str, Any]], record: dict[str, Any], stamp: int, day: str) -> tuple[dict | None, dict]:
    """(the waiting post to send now, or None; the record after it). `rows`: xnews's waiting posts;
    `record`: {"day", "sent", "kinds": {kind: when it last went}}."""
    sent = int(record.get("sent", 0)) if record.get("day") == day else 0
    kinds = {k: int(at) for k, at in (record.get("kinds") or {}).items() if stamp - int(at) < KIND_GAP_S}
    after = {"day": day, "sent": sent, "kinds": kinds}
    if sent >= DAILY_MAX:
        return None, after
    order = [name for name, _ in KINDS]
    found = [(order.index(what), -int(row.get("added", 0)), n) for n, row in enumerate(rows)
             if stamp - int(row.get("added", 0)) <= FRESH_S and (what := kind(str(row.get("text", "")))) and what not in kinds]
    if not found:
        return None, after
    which, _, n = min(found)
    return rows[n], {"day": day, "sent": sent + 1, "kinds": {**kinds, order[which]: stamp}}
