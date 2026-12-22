"""Breaking Wall Street news from X accounts the owner chose, to the Telegram bot.

Every run (xnews.yml, every 10 minutes) reads the chosen accounts' new posts through
twitterapi.io (a paid third-party reader: 1 USD = 100,000 credits, 15 credits a call at
least, 0.15 USD per 1,000 posts; checked 2026-09-27), asks Claude once which of them
matter for Wall Street, and sends only those as a short Hebrew summary with a link.
Nothing new -> no model call; nothing important -> no message.

The API shape below is from the service's documentation (GET
/twitter/tweet/advanced_search, header X-API-Key, query + queryType + cursor; posts
under "tweets" with id, text, url, createdAt, author, isReply; X search operators
since_time: and -filter:replies). It is NOT yet confirmed
against a real answer: `run.py --x-discover ACCOUNT` prints the real keys, and every
field goes through `pick`, which fails with the keys actually present.

The key is a secret: X_API_KEY (a GitHub secret on Actions) or ~/.ta-screener/x.json on
the owner's computer; never printed. Post texts never go to the public Actions log.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, Callable

from .errors import ProviderError
from .agents import prompt as agent_prompt
from .analyst.text_rules import banned, style_warnings
from . import watchlist
from .fields import pick
from .llm import UsageLimit

log = logging.getLogger(__name__)

API = "https://api.twitterapi.io"
CREDENTIALS = Path("~/.ta-screener/x.json")
ACCOUNT = re.compile(r"^@?([A-Za-z0-9_]{1,15})$")
# Accounts per search call ("from:a OR from:b ..."): fewer calls, same posts. Every call costs
# 15 credits even when it finds nothing, and about half the bill was such empty calls (owner,
# 2026-10-06: 10 accounts a call -> 7 calls a pass), so the cleaned list fits one call.
QUERY_ACCOUNTS = 20
# Pages of up to 20 posts per call: 10 posts per account at most, as with 10 accounts and 5
# pages, so the morning's catch-up of the night is not cut shorter by the bigger groups.
MAX_PAGES = 10
OVERLAP_S = 120              # each search starts a little before the last one ended; ids dedupe
# After a gap (the night, a weekend, a stopped workflow) at most this much is read back. It
# was one hour (a night of 63 accounts flooded the chat); since `ration` sends at most two a
# round, it covers the night (03:00-07:00 Israel), so the morning digest (tascreen/digest.py)
# has the US evening's news too (owner, 2026-09-29).
MAX_LOOKBACK_S = int(4.5 * 3600)
SENT_KEPT = 2000             # post ids remembered so a post is never judged or sent twice
SUMMARY_MAX = 220            # the owner wants it short (2026-09-27): one sentence
ANALYSIS_MAX = 360           # ...and then a short analysis (owner, same day): 1-2 sentences
PHOTO_HOST = "https://pbs.twimg.com/"
BSKY_PHOTO_HOST = "https://cdn.bsky.app/"   # tascreen/bsky.py: the free source since 2026-12-22
READ_ALERT_AFTER = 3         # failed reads in a row (about 30 minutes) before the group hears of it
# The reader's balance (owner, 2026-09-28): checked once a week, a Telegram warning when low.
# twitterapi.io's low-balance e-mail: 1,000,000 credits = 10.00 USD; its price: 0.15 USD per
# 1,000 posts. GET /oapi/my/info answered recharge_credits and total_bonus_credits (live, 2026-09-28).
CREDITS_PER_USD = 100_000
USD_PER_POST = 0.15 / 1000
BALANCE_EVERY_S = 7 * 24 * 3600
TOP_UP_URL = "https://twitterapi.io/dashboard"


def account_name(raw: str) -> str:
    match = ACCOUNT.match(str(raw).strip())
    if not match:
        raise ProviderError(f"'{raw}' is not an X account name (letters, digits, _; up to 15)")
    return match.group(1)


@dataclass(frozen=True)
class Post:
    id: str
    author: str
    text: str
    url: str
    created_at: str
    is_reply: bool
    photo: str = ""              # the first attached photo's address, if any


# twitterapi.io limits how often an account with a small balance may call (2026-11-22..23: the
# second search of a pass, right after the first, failed in most passes, and the whole pass was
# lost): calls start this far apart, and a 429 is tried again after RETRY_429_S. Its short
# outages too (2026-12-18: "HTTP 503" in four passes in a row, and the group got the failure
# alert; a minute later the same search answered): a 5xx is tried again the same way.
CALL_SPACING_S = 5.5
RETRY_429_S = (6.0, 12.0)
RETRY_CODES = {429, 500, 502, 503, 504}


class XSource:
    def __init__(self, key: str, *, get: Callable[[str, dict], dict] | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.key = key.strip()
        self._get = get or self._http
        self.calls = 0
        self._sleep, self._clock, self._last = sleep, clock, None

    def _redact(self, text: str) -> str:
        return str(text).replace(self.key, "<key>") if self.key else str(text)

    def _http(self, path: str, params: dict) -> dict:
        request = urllib.request.Request(f"{API}{path}?{urllib.parse.urlencode(params)}",
                                         headers={"X-API-Key": self.key})
        for wait in (*RETRY_429_S, None):
            if self._last is not None:
                self._sleep(max(0.0, self._last + CALL_SPACING_S - self._clock()))
            self._last = self._clock()
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code in RETRY_CODES and wait is not None:
                    log.info("X reader %s: HTTP %s, again in %.0f s", path, exc.code, wait)
                    self._sleep(wait)
                    continue
                raise ProviderError(self._redact(f"X reader {path}: HTTP {exc.code}")) from None
            except (OSError, ValueError) as exc:
                raise ProviderError(self._redact(f"X reader {path}: {type(exc).__name__}: {exc}")) from None
        raise AssertionError("unreachable")

    def balance_usd(self) -> float:
        """The account's credits (paid and bonus) in USD."""
        info = self._get("/oapi/my/info", {})
        if not isinstance(info, dict):
            raise ProviderError(f"X reader balance: expected an object, got {type(info).__name__}")
        credits = (float(pick(info, ["recharge_credits"], context="X reader balance"))
                   + float(pick(info, ["total_bonus_credits"], context="X reader balance")))
        return credits / CREDITS_PER_USD

    def search_page(self, query: str, cursor: str = "") -> dict:
        self.calls += 1
        params = {"query": query, "queryType": "Latest"}
        if cursor:
            params["cursor"] = cursor
        answer = self._get("/twitter/tweet/advanced_search", params)
        if not isinstance(answer, dict):
            raise ProviderError(f"X reader: expected an object, got {type(answer).__name__}")
        if answer.get("status") == "error":
            raise ProviderError(self._redact(f"X reader: {answer.get('msg') or answer.get('message') or 'error'}"))
        return answer

    def new_posts(self, accounts: list[str], since: int, *, with_replies: bool = False) -> list[Post]:
        """Posts by these accounts since the Unix time `since`, oldest first."""
        found: dict[str, Post] = {}
        for start in range(0, len(accounts), QUERY_ACCOUNTS):
            group = accounts[start:start + QUERY_ACCOUNTS]
            query = "(" + " OR ".join(f"from:{a}" for a in group) + f") since_time:{int(since)}"
            if not with_replies:
                query += " -filter:replies"      # replies are paid for too; isReply stays checked
            cursor = ""
            for _ in range(MAX_PAGES):
                page = self.search_page(query, cursor)
                rows = pick(page, ("tweets",), context="X search") or []
                for row in rows:
                    post = to_post(row)
                    if with_replies or not post.is_reply:
                        found[post.id] = post
                # the service can offer a next page that is empty (live, 2026-09-27): each is paid
                if not rows or not page.get("has_next_page") or not page.get("next_cursor"):
                    break
                cursor = str(page["next_cursor"])
        return sorted(found.values(), key=lambda p: (len(p.id), p.id))


def to_post(row: dict) -> Post:
    context = "X post"
    author = pick(row, ("author",), context=context)
    name = pick(author, ("userName", "username", "screen_name"), context="X post author")
    post_id = str(pick(row, ("id",), context=context))
    url = pick(row, ("url", "twitterUrl"), context=context, allow_null=True) or \
        f"https://x.com/{name}/status/{post_id}"
    return Post(id=post_id, author=str(name), text=str(pick(row, ("text",), context=context)),
                url=str(url), created_at=str(pick(row, ("createdAt",), context=context, allow_null=True) or ""),
                is_reply=bool(pick(row, ("isReply",), context=context, allow_null=True)), photo=first_photo(row))


def first_photo(row: dict) -> str:
    """The first photo attached to a post, or "". Checked live (2026-09-27): media sit in
    extendedEntities.media[], each with `type` ("photo", "video", "animated_gif") and
    `media_url_https` on pbs.twimg.com. A post without media has no such list, which is
    not an error; a video's still frame is not taken."""
    media = (row.get("extendedEntities") or {}).get("media") if isinstance(row.get("extendedEntities"), dict) else None
    for item in media if isinstance(media, list) else []:
        if isinstance(item, dict) and item.get("type") == "photo":
            url = str(item.get("media_url_https") or "")
            if url.startswith(PHOTO_HOST):
                return url
    return ""


# --- the owner's key -------------------------------------------------------------------

def key_from_environment() -> str | None:
    if os.environ.get("X_API_KEY"):
        return os.environ["X_API_KEY"].strip()
    try:
        return json.loads(CREDENTIALS.expanduser().read_text(encoding="utf-8"))["key"].strip()
    except (OSError, ValueError, KeyError, AttributeError):
        return None


def save_key(key: str) -> Path:
    path = CREDENTIALS.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"key": key.strip()}), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


# --- what the last runs saw --------------------------------------------------------------

def load_state(path: Path) -> dict[str, Any]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


# --- Claude picks what matters ------------------------------------------------------------

# tascreen/agents/news-screener.md, with news-deduper.md: one call does both jobs
SYSTEM = agent_prompt("news-screener", "news-deduper")
# Stories sent this recently are shown to the deduper. It was two hours, and the channel got
# the same story twice 2-3 hours apart from two accounts, with different figures (2026-09-29).
# Twelve hours covers a whole US session plus its evening, so a story sent at the open is
# still known when a second account repeats it late at night.
SENT_WINDOW_S = 24 * 3600   # owner, 2026-11-14: a running story repeated over days
SENT_SHOWN_MAX = 40          # the newest this many go into the prompt (about 40 x 250 chars)
SENT_RECENT_KEPT = 100       # rows kept in the state file (the explainer reads them too)
RECENT_WINDOW_S = 3 * 3600   # posts kept this long for the market explainer (tascreen/explain.py)
RECENT_MAX = 300
# Every pick for the morning digest (owner, 2026-09-29): sent, held back by `ration`, and
# the updates rated 2 that are never sent ("interesting, not necessarily sent"), from a
# session's open to 10:00 the next day, and over a weekend from Friday's open to Monday
DAY_LOG_S = 4 * 24 * 3600
DAY_LOG_MAX = 1500
DIGEST_FROM = 2
# The owner wants few, hand-picked stories (2026-09-28: 29 went out in 90 minutes): a round
# sends at most `max_per_round`, the most important first, and the regular ones (below 5)
# share a budget that refills through the news hours, so the evening is not left empty.
# A story rated 5 (market-moving now) is never held back by the budget.
NEWS_HOURS = 20              # 07:00-03:00 Israel time (.github/xnews.sh)
URGENT = 5


TICKER = re.compile(r"(?<![A-Za-z])[A-Z]{1,5}(?![A-Za-z])")
NOT_COMPANIES = {"AI", "CPI", "PCE", "GDP", "ISM", "PMI", "ADP", "ETF", "IPO", "SEC", "FDA", "FOMC", "ECB",
                 "BOJ", "US", "USA", "UK", "EU", "IMF", "OPEC", "LNG", "S", "P", "Q", "CEO", "CFO", "EPS"}


def names_company(pick_: dict) -> bool:
    """The story names a company by its ticker (owner, 2026-10-01: more company updates):
    a capitalised 1-5 letter word that is not an economic or agency abbreviation."""
    return any(t not in NOT_COMPANIES for t in TICKER.findall(str(pick_.get("summary_he", ""))))


def ration(picks: list[tuple["Post", dict]], budget: dict, stamp: int, day: str, *,
           max_per_round: int, daily_max: int) -> tuple[list[tuple["Post", dict]], dict, int]:
    """(the picks to send, most important first; the budget after them; how many were held
    back). The budget is a token per regular story, refilled at `daily_max` per NEWS_HOURS
    up to `max_per_round`, and at most `daily_max` regular stories a day. A story rated 5
    needs no token but uses one if there is one; more sources rank a story higher."""
    rate = daily_max / (NEWS_HOURS * 3600)
    tokens = float(budget.get("tokens", max_per_round))
    tokens = min(float(max_per_round), tokens + max(0, stamp - int(budget.get("at", stamp))) * rate)
    sent_today = int(budget.get("sent", 0)) if budget.get("day") == day else 0
    order = sorted(range(len(picks)), key=lambda i: (-picks[i][1]["importance"], not names_company(picks[i][1]),
                                                     -len(picks[i][1]["sources"]), i))
    ranked = [picks[i] for i in order]
    urgent = [pk for pk in ranked if pk[1]["importance"] >= URGENT][:max_per_round]
    tokens = max(0.0, tokens - len(urgent))
    room = max(0, min(max_per_round - len(urgent), int(tokens), daily_max - sent_today))
    regular = [pk for pk in ranked if pk[1]["importance"] < URGENT][:room]
    tokens -= len(regular)
    after = {"tokens": round(tokens, 4), "at": stamp, "day": day, "sent": sent_today + len(regular)}
    return urgent + regular, after, len(picks) - len(urgent) - len(regular)


def schema() -> dict:
    return {
        "type": "object",
        "properties": {"picks": {"type": "array", "items": {
            "type": "object",
            "properties": {"post_id": {"type": "string"},
                           "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                           "summary_he": {"type": "string"},
                           "analysis_he": {"type": "string"},
                           "same_story_as": {"type": "string"},
                           "repeat_of_sent": {"type": "boolean"},
                           "earnings_of": {"type": "string"},
                           "headline_he": {"type": "string"},
                           "topic": {"type": "string"}},
            "required": ["post_id", "importance", "summary_he", "analysis_he", "same_story_as",
                         "repeat_of_sent", "earnings_of", "headline_he", "topic"],
            "additionalProperties": False}}},
        "required": ["picks"],
        "additionalProperties": False,
    }


def user_prompt(posts: list[Post], already_sent: list[dict] | None = None,
                holdings: list[str] | None = None) -> str:
    data: dict[str, Any] = {"already_sent": already_sent or [],
                            "posts": [{"post_id": p.id, "author": p.author, "time": p.created_at, "text": p.text}
                                      for p in posts]}
    if holdings:
        data = {"investor_holdings": list(holdings), **data}
    return json.dumps(data, ensure_ascii=False, indent=1)


WEEKEND_NOTE = ("It is the weekend and US markets are closed: rate 4 or 5 only what is dramatic, "
                "or what the investor needs to know before the coming trading week (events, data "
                "and earnings due, big news from the weekend).")


# One running story is not news every hour (owner, 2026-11-14: "avoid duplicating news with
# the same meaning"; one company's story went out more than thirty times in three days):
# the model gives each pick a `topic`, and a topic sent within TOPIC_GAP_S, or already
# TOPIC_DAILY_MAX times in a day, waits for the morning digest unless the pick is a 5.
TOPIC = re.compile(r"^[a-z0-9]+(-[a-z0-9]+){0,5}$")
TOPIC_GAP_S = 4 * 3600
TOPIC_DAILY_MAX = 3
HEADLINE_MAX = 60


def topic_gate(picks: list[tuple["Post", dict]], sent_recent: list[dict],
               stamp: int) -> tuple[list[tuple["Post", dict]], int]:
    """(the picks whose topic may go out now, most important first; how many wait). A pick
    rated 5 always passes; inside one round a topic goes out once."""
    last: dict[str, int] = {}
    today: dict[str, int] = {}
    for r in sent_recent:
        t = str(r.get("topic") or "")
        if t and stamp - int(r.get("at", 0)) <= 24 * 3600:
            last[t] = max(last.get(t, 0), int(r["at"]))
            today[t] = today.get(t, 0) + 1
    kept, held = [], 0
    for post, pick_ in sorted(picks, key=lambda pk: -pk[1]["importance"]):
        t = pick_.get("topic") or ""
        if t and pick_["importance"] < URGENT and (
                stamp - last.get(t, 0) < TOPIC_GAP_S or today.get(t, 0) >= TOPIC_DAILY_MAX):
            held += 1
            continue
        if t:
            last[t], today[t] = stamp, today.get(t, 0) + 1
        kept.append((post, pick_))
    order = {id(pk[1]): n for n, pk in enumerate(picks)}
    return sorted(kept, key=lambda pk: order[id(pk[1])]), held


# One company is not the whole market (owner, 2026-12-09: "too much on one company, Nvidia;
# I gave you many accounts for a wider sample"): a busy name gets many topics (its results,
# China, a deal, its chips), and each passed the topic gate. Now a company's stories are
# limited too: COMPANY_DAILY_MAX a day, COMPANY_GAP_S apart, one a round; a 5 always passes.
# The company is the first ticker of the headline, else of the summary.
COMPANY_GAP_S = 3 * 3600
COMPANY_DAILY_MAX = 2


def main_company(pick_: dict) -> str:
    """The story's company: the first ticker in the headline, else in the summary ('' if none)."""
    for field in ("headline_he", "summary_he"):
        for t in TICKER.findall(str(pick_.get(field, ""))):
            if t not in NOT_COMPANIES:
                return t
    return ""


def company_gate(picks: list[tuple["Post", dict]], sent_recent: list[dict],
                 stamp: int) -> tuple[list[tuple["Post", dict]], int]:
    """(the picks whose company may go out now, in their order; how many wait). A pick rated
    5 always passes; inside one round a company goes out once."""
    last: dict[str, int] = {}
    today: dict[str, int] = {}
    for r in sent_recent:
        c = main_company(r)
        if c and stamp - int(r.get("at", 0)) <= 24 * 3600:
            last[c] = max(last.get(c, 0), int(r["at"]))
            today[c] = today.get(c, 0) + 1
    kept, held = [], 0
    for post, pick_ in sorted(picks, key=lambda pk: -pk[1]["importance"]):
        c = main_company(pick_)
        if c and pick_["importance"] < URGENT and (
                stamp - last.get(c, 0) < COMPANY_GAP_S or today.get(c, 0) >= COMPANY_DAILY_MAX):
            held += 1
            continue
        if c:
            last[c], today[c] = stamp, today.get(c, 0) + 1
        kept.append((post, pick_))
    order = {id(pk[1]): n for n, pk in enumerate(picks)}
    return sorted(kept, key=lambda pk: order[id(pk[1])]), held


def is_night(now: datetime, start: str, end: str, tz: str = "Asia/Jerusalem") -> bool:
    """Between `start` and `end` ("22:00", "07:00") in Israel (owner, 2026-11-14: fewer
    messages at night)."""
    local = now.astimezone(ZoneInfo(tz)).strftime("%H:%M")
    return (start <= local or local < end) if start > end else (start <= local < end)


def is_weekend(now: datetime) -> bool:
    """Saturday or Sunday in New York (the owner, 2026-09-28: on weekends only the dramatic
    and what matters for the coming week)."""
    return now.astimezone(ZoneInfo("America/New_York")).weekday() >= 5


def triage(posts: list[Post], llm, min_importance: int, note: str = "", *,
           already_sent: list[dict] | None = None, holdings: list[str] | None = None,
           counts: dict[str, int] | None = None) -> tuple[list[tuple[Post, dict]], int]:
    """(the picks at or above `min_importance`, in post order; how many answers were rejected).
    A post marked as the same story as another is folded into it (its account becomes a
    source of the main one); a repeat of a story sent within SENT_WINDOW_S is dropped.
    `counts` gets "merged", "repeats" and "style_slips" (Hebrew style warnings)."""
    if not posts:
        return [], 0
    user = (note + "\n\n" if note else "") + user_prompt(posts, already_sent, holdings)
    answer, _ = llm.complete(system=SYSTEM, user=user, schema=schema())
    by_id = {p.id: p for p in posts}
    picks: dict[str, dict] = {}
    rejected = 0
    same: dict[str, str] = {}
    repeats: set[str] = set()
    for item in answer.get("picks") or []:
        if not isinstance(item, dict):
            rejected += 1
            continue
        post_id, summary = str(item.get("post_id", "")), str(item.get("summary_he", "")).strip()
        try:
            importance = int(item.get("importance", 0))
        except (TypeError, ValueError):
            importance = 0
        if post_id not in by_id or not summary or not 1 <= importance <= 5:
            rejected += 1                  # an invented post, or an empty or broken answer
            continue
        main = str(item.get("same_story_as") or "")
        if main and main != post_id and main in by_id:
            same[post_id] = main
            continue
        if item.get("repeat_of_sent") is True:
            repeats.add(post_id)
            continue
        if importance >= min_importance:
            analysis = str(item.get("analysis_he", "")).strip()
            if banned(analysis):             # advice or forecast wording: the news goes without it
                analysis = ""
            earnings = str(item.get("earnings_of") or "").strip().lstrip("$").upper()
            topic = str(item.get("topic") or "").strip().lower()
            headline = str(item.get("headline_he") or "").strip().rstrip(".:")
            picks[post_id] = {"importance": importance, "summary_he": summary[:SUMMARY_MAX],
                              "analysis_he": analysis[:ANALYSIS_MAX], "sources": [],
                              "earnings_of": earnings if EARNINGS_TICKER.match(earnings) else "",
                              "headline_he": headline if len(headline) <= HEADLINE_MAX else "",
                              "topic": topic if TOPIC.match(topic) else ""}
            if counts is not None:           # style slips are counted, never a reason to drop
                slips = len(style_warnings(summary)) + len(style_warnings(analysis))
                counts["style_slips"] = counts.get("style_slips", 0) + slips
    merged = 0
    for dup, main in same.items():          # a chain (a -> b -> c) ends at its last main post
        seen = {dup}
        while main in same and main not in seen:
            seen.add(main)
            main = same[main]
        if main in picks:
            picks[main]["sources"].append((by_id[dup].author, by_id[dup].url))
            merged += 1
    if counts is not None:
        counts["merged"] = counts.get("merged", 0) + merged
        counts["repeats"] = counts.get("repeats", 0) + len(repeats)
    return [(p, picks[p.id]) for p in posts if p.id in picks], rejected


RLM = "\u200f"   # right-to-left mark: Telegram sets a line's direction by its first letter


def item(post: Post, pick_: dict, *, with_image: bool = False) -> str:
    """One pick in Telegram HTML: mark, the sentence in bold (the headline) and a link to
    the post; then the short analysis, and under a photo the line that says what the
    picture shows. No account name (owner, 2026-10-20: the author is not shown; the link
    still leads to the post). Each line opens with RLM, so a line whose first word is a
    ticker or a Latin name still reads right to left (2026-10-20: six lines in a week
    opened that way, and Telegram set them left to right)."""
    mark = {5: "🔴", 4: "🟠"}.get(pick_["importance"], "🔵")
    link = f'<a href="{html.escape(post.url, quote=True)}">↗</a>'
    if pick_.get("headline_he"):             # owner, 2026-11-14: a short bold title over the line
        text = (f"{RLM}{mark} <b>{html.escape(pick_['headline_he'])}</b>\n"
                f"{RLM}{html.escape(pick_['summary_he'])} {link}")
    else:
        text = f"{RLM}{mark} <b>{html.escape(pick_['summary_he'])}</b> {link}"
    if pick_.get("move_he"):
        text += f"\n{RLM}{html.escape(pick_['move_he'])}"
    if pick_.get("analysis_he"):
        text += f"\n{RLM}💡 {html.escape(pick_['analysis_he'])}"
    if with_image and pick_.get("image_he"):
        text += f"\n{RLM}📊 {html.escape(pick_['image_he'])}"
    return text


# --- what a picture shows ------------------------------------------------------------------

IMAGE_SYSTEM = agent_prompt("chart-reader")   # tascreen/agents/chart-reader.md

IMAGES_MAX = 4               # pictures per model call
IMAGE_BYTES_MAX = 5 * 1024 * 1024
IMAGE_MAX = 260
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")


def image_schema() -> dict:
    return {
        "type": "object",
        "properties": {"images": {"type": "array", "items": {
            "type": "object",
            "properties": {"post_id": {"type": "string"}, "image_he": {"type": "string"}},
            "required": ["post_id", "image_he"],
            "additionalProperties": False}}},
        "required": ["images"],
        "additionalProperties": False,
    }


def fetch_image(url: str) -> tuple[str, bytes] | None:
    """(media type, bytes) of a picture on pbs.twimg.com (X) or cdn.bsky.app (Bluesky), or None."""
    if not url.startswith((PHOTO_HOST, BSKY_PHOTO_HOST)):
        return None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ta-screener"}),
                                    timeout=20) as response:
            media = response.headers.get_content_type()
            data = response.read(IMAGE_BYTES_MAX + 1)
    except (OSError, ValueError):
        return None
    return (media, data) if media in IMAGE_TYPES and 0 < len(data) <= IMAGE_BYTES_MAX else None


def explain_images(picks: list[tuple[Post, dict]], llm,
                   fetch: Callable[[str], tuple[str, bytes] | None] = fetch_image) -> int:
    """Adds `image_he` to the picks whose photo is a chart or table (one model call for up
    to IMAGES_MAX pictures). Returns how many got one."""
    chosen, images = [], []
    for post, pick_ in picks:
        if post.photo and not pick_.get("image_he") and len(chosen) < IMAGES_MAX:
            got = fetch(post.photo)
            if got is not None:
                chosen.append((post, pick_))
                images.append(got)
    if not chosen:
        return 0
    listing = json.dumps([{"image": n + 1, "post_id": p.id, "author": p.author, "text": p.text}
                          for n, (p, _) in enumerate(chosen)], ensure_ascii=False, indent=1)
    answer, _ = llm.complete_with_images(system=IMAGE_SYSTEM, user=listing, images=images,
                                         schema=image_schema())
    by_id = {p.id: k for p, k in chosen}
    done = 0
    for entry in answer.get("images") or []:
        if not isinstance(entry, dict):
            continue
        pick_ = by_id.get(str(entry.get("post_id", "")))
        text = str(entry.get("image_he", "")).strip()
        if pick_ is not None and text:
            pick_["image_he"] = text[:IMAGE_MAX]
            done += 1
    return done


# --- a large company's results: the breakdown picture and the stock's move ------------------

EARNINGS_SYSTEM = agent_prompt("earnings-visual-picker")   # tascreen/agents/earnings-visual-picker.md
EARNINGS_TICKER = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")
EARNINGS_LOOKBACK_S = 12 * 3600   # posts about the report: the last 12 hours
EARNINGS_TEXTS_MAX = 15           # posts whose text is read for the stock's move
MOVE_SESSIONS = {"after_hours": "אחרי שעות המסחר", "premarket": "בטרום המסחר", "regular": "במסחר"}
_PCT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s?%")


def caps_by_ticker(universe) -> dict[str, float]:
    """{"NVDA": market cap in USD} from a universe frame (symbol "NASDAQ:NVDA", market_cap)."""
    if universe is None or getattr(universe, "empty", True):
        return {}
    return {str(sym).split(":")[-1]: float(cap) for sym, cap in zip(universe["symbol"], universe["market_cap"])
            if cap == cap}


def earnings_schema() -> dict:
    return {
        "type": "object",
        "properties": {"breakdown_post_id": {"type": "string"}, "breakdown_he": {"type": "string"},
                       "move_pct": {"type": ["number", "null"]}, "move_session": {"type": "string"},
                       "move_post_id": {"type": "string"}},
        "required": ["breakdown_post_id", "breakdown_he", "move_pct", "move_session", "move_post_id"],
        "additionalProperties": False,
    }


def stated_pct(text: str, value: float) -> bool:
    """The post's text writes this percentage (6.2 matches "+6.2%", "6.2 %", "-6.2%")."""
    return any(abs(float(m) - abs(value)) <= 0.051 for m in _PCT.findall(text))


def move_line(ticker: str, pct: float, session: str) -> str:
    arrow, verb = ("📈", "עולה") if pct > 0 else ("📉", "יורדת")
    return f"{arrow} מניית {ticker} {verb} ב-{abs(pct):g}% {MOVE_SESSIONS[session]}"


def earnings_visuals(picks: list[tuple[Post, dict]], source: "XSource", llm, *, caps: dict[str, float],
                     min_cap: float, stamp: int, preferred: tuple | list = (),
                     fetch: Callable[[str], tuple[str, bytes] | None] = fetch_image,
                     lookback_s: int = 0) -> dict[str, int]:
    """For each pick that reports the results of a company worth at least `min_cap` (owner,
    2026-10-28: "a picture of how the financial numbers break down, and the stock's move"):
    one X search for recent posts with pictures about its ticker, and one model call that
    picks the picture showing the quarter's breakdown and reads the stock's move from a
    post that states it. Sets `earnings_photo` (the picture's address), `image_he` and
    `move_he` on the pick. A move is kept only when its number is written in that post.
    Returns counts: searched, posts read, model calls, photos, moves."""
    out = {"searched": 0, "read": 0, "calls": 0, "photos": 0, "moves": 0}
    first = {a.lower() for a in preferred}
    for _post, pick_ in picks:
        ticker = pick_.get("earnings_of") or ""
        if not ticker or caps.get(ticker, 0.0) < min_cap:
            continue
        query = f"${ticker.split('.')[0]} filter:images -filter:replies since_time:{stamp - (lookback_s or EARNINGS_LOOKBACK_S)}"
        page = source.search_page(query)
        out["searched"] += 1
        rows = page.get("tweets") if isinstance(page.get("tweets"), list) else []
        out["read"] += len(rows)
        posts: list[Post] = []
        for row in rows:
            try:
                posts.append(to_post(row))
            except ProviderError:
                continue
        posts.sort(key=lambda q: q.author.lower() not in first)       # trusted accounts first, stable
        shown, images = [], []
        for q in posts:
            image = None
            if q.photo and len(images) < IMAGES_MAX:
                got = fetch(q.photo)
                if got is not None:
                    images.append(got)
                    image = len(images)
            if image is not None or len(shown) < EARNINGS_TEXTS_MAX:
                shown.append((q, image))
        if not shown:
            continue
        listing = json.dumps({"ticker": ticker, "story_he": pick_["summary_he"],
                              "posts": [{"post_id": q.id, "author": q.author, "text": q.text, "image": n}
                                        for q, n in shown]}, ensure_ascii=False, indent=1)
        answer, _ = llm.complete_with_images(system=EARNINGS_SYSTEM, user=listing, images=images,
                                             schema=earnings_schema())
        out["calls"] += 1
        by_id = {q.id: (q, n) for q, n in shown}
        chosen = by_id.get(str(answer.get("breakdown_post_id") or ""))
        about = str(answer.get("breakdown_he") or "").strip()
        if chosen and chosen[1] is not None and about:
            pick_["earnings_photo"] = chosen[0].photo
            pick_["image_he"] = about[:IMAGE_MAX]
            out["photos"] += 1
        said = by_id.get(str(answer.get("move_post_id") or ""))
        pct, session = answer.get("move_pct"), str(answer.get("move_session") or "")
        if said and isinstance(pct, (int, float)) and pct and session in MOVE_SESSIONS \
                and stated_pct(said[0].text, float(pct)):
            pick_["move_he"] = move_line(ticker, float(pct), session)
            out["moves"] += 1
    return out


CALL_SYSTEM = agent_prompt("earnings-call-summarizer")   # tascreen/agents/earnings-call-summarizer.md
CALL_POSTS_MAX = 40               # posts read for one call's summary
CALL_LOOKBACK_MAX_S = 26 * 3600   # never further back than this
CALL_POINTS_MAX = 5


def call_schema() -> dict:
    return {
        "type": "object",
        "properties": {"headline_he": {"type": "string"}, "guidance_he": {"type": "string"},
                       "points_he": {"type": "array", "items": {"type": "string"}},
                       "move_pct": {"type": ["number", "null"]}, "move_session": {"type": "string"},
                       "move_post_id": {"type": "string"}},
        "required": ["headline_he", "guidance_he", "points_he", "move_pct", "move_session", "move_post_id"],
        "additionalProperties": False,
    }


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


def grounded(line: str, posts_text: str) -> bool:
    """Every number in the line is written in the posts (owner's rule for the news: never a
    number the sources do not give), and the line carries no advice wording."""
    return _numbers(line) <= _numbers(posts_text) and not banned(line)


def call_summary(ticker: str, source: "XSource", llm, *, since: int, preferred: tuple | list = ()) -> dict | None:
    """The earnings call's summary from the X posts about `ticker` since `since` (owner,
    2026-11-03: "the investor call"): {headline_he, guidance_he, points_he, move_he}, every line
    checked against the posts (`grounded`); None when the posts do not cover the call."""
    base = ticker.split(".")[0]
    page = source.search_page(f"${base} -filter:replies since_time:{since}")
    rows = page.get("tweets") if isinstance(page.get("tweets"), list) else []
    posts: list[Post] = []
    for row in rows:
        try:
            posts.append(to_post(row))
        except ProviderError:
            continue
    first = {a.lower() for a in preferred}
    posts.sort(key=lambda q: q.author.lower() not in first)
    posts = posts[:CALL_POSTS_MAX]
    if not posts:
        return None
    listing = json.dumps({"ticker": base, "posts": [{"post_id": q.id, "author": q.author, "text": q.text}
                                                    for q in posts]}, ensure_ascii=False, indent=1)
    answer, _ = llm.complete(system=CALL_SYSTEM, user=listing, schema=call_schema())
    text = "\n".join(q.text for q in posts)
    headline = str(answer.get("headline_he") or "").strip()
    if not headline or not grounded(headline, text):
        return None
    guidance = str(answer.get("guidance_he") or "").strip()
    points = [str(x).strip() for x in answer.get("points_he") or [] if str(x).strip()]
    out = {"ticker": base, "headline_he": headline,
           "guidance_he": guidance if guidance and grounded(guidance, text) else "",
           "points_he": [x for x in points if grounded(x, text)][:CALL_POINTS_MAX], "move_he": ""}
    said = {q.id: q for q in posts}.get(str(answer.get("move_post_id") or ""))
    pct, session = answer.get("move_pct"), str(answer.get("move_session") or "")
    if said and isinstance(pct, (int, float)) and pct and session in MOVE_SESSIONS and stated_pct(said.text, float(pct)):
        out["move_he"] = move_line(base, float(pct), session)
    return out


def call_message(summary: dict) -> str:
    """The call's summary as one Telegram HTML message."""
    e = html.escape
    lines = [f"🎙️ <b>עיקרי שיחת המשקיעים · {e(summary['ticker'])}</b>", f"<b>{e(summary['headline_he'])}</b>"]
    if summary.get("move_he"):
        lines.append(e(summary["move_he"]))
    if summary.get("guidance_he"):
        lines.append(f"🔭 <b>תחזית:</b> {e(summary['guidance_he'])}")
    lines += [f"• {e(x)}" for x in summary.get("points_he") or []]
    lines.append("<i>סיכום מתוך פוסטים ב-X בזמן השיחה. לא ייעוץ השקעות.</i>")
    return "\n".join(lines)


def before_close(now: datetime, market_tz: str = "America/New_York") -> bool:
    """A trading weekday before 16:00 New York: the evening's earnings are still to come."""
    local = now.astimezone(ZoneInfo(market_tz))
    return local.weekday() < 5 and local.hour < 16


def message(picks: list[tuple[Post, dict]]) -> str:
    """One Telegram HTML message for these picks (Telegram allows 4096 characters)."""
    parts = [item(post, pick_) for post, pick_ in picks]
    # whole items only: a cut inside a tag makes Telegram refuse the HTML
    for shown in range(len(parts), 0, -1):
        rest = len(parts) - shown
        text = "\n\n".join(parts[:shown]) + (f"\n\n(ועוד {rest})" if rest else "")
        if len(text) <= 4000:
            return text
    return parts[0][:3900]


CAPTION_MAX = 1024           # Telegram's limit for a photo's caption


def story_symbol(pick_: dict, bars_dir: Path) -> str | None:
    """The first stock the story names that has stored bars ("NVDA" -> "NASDAQ:NVDA")."""
    from .analyst import find_symbol
    from .errors import ConfigError

    for ticker in TICKER.findall(str(pick_.get("summary_he", ""))):
        if ticker in NOT_COMPANIES:
            continue
        try:
            return find_symbol(bars_dir, ticker)
        except ConfigError:
            continue
    return None


def card_png(post: Post, pick_: dict, *, data_dir: Path, now: datetime,
             tz: str = "Asia/Jerusalem") -> bytes:
    """A picture drawn for a story that came without one (tascreen/news_card.py), with the
    named stock's recent candles when its bars are stored."""
    import tempfile

    from . import news_card
    from .store import Store

    chart = None
    symbol = story_symbol(pick_, data_dir / "bars") if (data_dir / "bars").exists() else None
    if symbol:
        bars = Store(data_dir).read_bars(symbol)
        chart = news_card.stock_chart(bars, symbol) if bars is not None else None
    when = now.astimezone(ZoneInfo(tz)).strftime("%H:%M · %d/%m")
    with tempfile.TemporaryDirectory(prefix="news-card-", ignore_cleanup_errors=True) as folder:
        png = news_card.to_png(Path(folder), f"news-{post.id}", headline=pick_["summary_he"],
                               why=pick_.get("analysis_he", ""), author=post.author,
                               importance=int(pick_["importance"]), when=when, chart=chart)
        return png.read_bytes()


def deliver(picks: list[tuple[Post, dict]], send: Callable[[str], None],
            send_photo: Callable[[str, str], None] | None, *,
            picture: Callable[[Post, dict], bytes | None] | None = None,
            send_png: Callable[[bytes, str], None] | None = None,
            send_album: Callable[[list[tuple[bytes | str, str]]], None] | None = None) -> int:
    """A round's picks in one message (owner, 2026-10-01: "two stories in a round go in one
    message, not two"), each with the post's own photo where it has one; `picture` (a card
    drawn by tascreen/news_card.py) is optional and run.py no longer passes it (owner,
    2026-10-20: a post without a photo goes without a picture). A lone pick goes
    as its picture with its text as the caption; two or more go as one album whose first
    picture carries the whole text (or each its own, when the whole is over Telegram's 1024).
    A photo Telegram cannot fetch is replaced by a drawn one; with no picture at all the text
    goes alone. Returns how many pictures went."""
    def drawn(post: Post, pick_: dict) -> bytes | None:
        if picture is None:
            return None
        try:
            return picture(post, pick_)
        except Exception as exc:  # noqa: BLE001 — a card never blocks the news
            log.warning("news card for %s failed: %s", post.id, type(exc).__name__)
            return None

    texts = [item(post, pick_, with_image=True) for post, pick_ in picks]
    if len(picks) == 1:
        (post, pick_), text = picks[0], texts[0]
        if len(text) <= CAPTION_MAX:
            if post.photo and send_photo is not None:
                try:
                    send_photo(post.photo, text)
                    return 1
                except ProviderError:
                    pass                     # Telegram could not fetch it: a drawn one instead
            png = drawn(post, pick_) if send_png is not None else None
            if png is not None:
                try:
                    send_png(png, text)
                    return 1
                except ProviderError:
                    pass
        send(message(picks))
        return 0
    whole = "\n\n".join(texts)
    if send_album is not None:
        def album(own_only: bool) -> list[tuple[bytes | str, str]] | None:
            shots = []
            for (post, pick_), text in zip(picks, texts):
                shot = post.photo if post.photo and send_photo is not None and not own_only else drawn(post, pick_)
                if shot is not None:
                    shots.append((shot, text))
            if not shots:
                return None
            if len(whole) <= CAPTION_MAX:
                return [(shots[0][0], whole)] + [(shot, "") for shot, _ in shots[1:]]
            if len(shots) == len(picks) and all(len(text) <= CAPTION_MAX for _, text in shots):
                return shots
            return None

        first = album(own_only=False)
        fetched = first is not None and any(isinstance(shot, str) for shot, _ in first)
        for shots in [first] + ([album(own_only=True)] if fetched else []):
            if not shots:
                continue
            try:
                send_album(shots)
                return len(shots)
            except ProviderError:
                continue                     # a photo Telegram could not fetch: drawn ones
    send(whole if len(whole) <= 4000 else message(picks))
    return 0


# --- one run ------------------------------------------------------------------------------

PENDING_MAX = 300            # posts waiting for Claude, at most (the newest are kept)
PENDING_MAX_AGE_S = 3 * 3600  # older than this is no longer breaking news: dropped unjudged
LIMIT_PAUSE_S = 3600         # after the subscription's usage limit, no model call for an hour


def _post_row(post: Post, added: int) -> dict:
    return {"id": post.id, "author": post.author, "text": post.text, "url": post.url,
            "created_at": post.created_at, "photo": post.photo, "added": added}


def _row_post(row: dict) -> Post:
    return Post(id=str(row["id"]), author=str(row["author"]), text=str(row["text"]), url=str(row["url"]),
                created_at=str(row.get("created_at", "")), is_reply=False, photo=str(row.get("photo", "")))


def low_balance_message(usd: float, daily_read_cap: int) -> str:
    days = int(usd / (daily_read_cap * USD_PER_POST))
    return (f"💳 <b>היתרה לקריאת הציוצים נמוכה: נשארו {usd:.2f} דולר.</b>\n"
            f"גם בקצב הכי גבוה ({daily_read_cap:,} ציוצים ביום) זה מספיק לעוד {days} ימים לפחות. "
            f"כשהיתרה תיגמר, החדשות יפסיקו להגיע.\n"
            f'<a href="{TOP_UP_URL}">להטענה</a>')


def check_balance(source: XSource, balance: dict, stamp: int, send: Callable[[str], None], *,
                  low_usd: float, daily_read_cap: int) -> tuple[dict, bool | None]:
    """Once every BALANCE_EVERY_S: the reader's balance, and a warning below `low_usd`.
    (the state's "balance" entry after it; True/False = low or not, None = not checked).
    A failed check is tried again next run; the amount never reaches the public log."""
    if low_usd <= 0 or stamp - int(balance.get("checked", 0)) < BALANCE_EVERY_S:
        return balance, None
    try:
        usd = source.balance_usd()
    except ProviderError:
        return balance, None
    if usd < low_usd:
        send(low_balance_message(usd, daily_read_cap))
    return {"checked": stamp}, usd < low_usd


def run_once(*, accounts: list[str], source: XSource, llm_factory: Callable[[], Any], send: Callable[[str], None],
             state_path: Path, now: datetime, min_importance: int, daily_read_cap: int,
             weekend_min_importance: int = 4,
             llm_daily_cap: int = 45, llm_min_interval_s: int = 1200,
             max_per_round: int = 2, daily_max: int = 12, low_balance_usd: float = 0.0,
             holdings: list[str] | tuple = (), send_private: Callable[[str], None] | None = None,
             send_photo: Callable[[str, str], None] | None = None,
             picture: Callable[[Post, dict], bytes | None] | None = None,
             send_png: Callable[[bytes, str], None] | None = None,
             send_album: Callable[[list[tuple[bytes | str, str]]], None] | None = None,
             fetch: Callable[[str], tuple[str, bytes] | None] = fetch_image,
             market_caps: dict[str, float] | None = None, earnings_min_cap: float = 0.0,
             earnings_accounts: tuple | list = (),
             night_hours: tuple[str, str] | None = None, night_min_importance: int = 5,
             night_max_per_round: int = 1,
             llm_evening_reserve: int = 0, call_after_s: int = 0,
             first_lookback_s: int = 900, with_replies: bool = False) -> dict[str, Any]:
    """Read, pick, send, remember. Returns counts only (safe for the public log).

    Posts are read every run, but Claude is asked at most every `llm_min_interval_s`
    and `llm_daily_cap` times a day (the subscription is shared with the chart
    analyses); the posts in between wait in the state's "pending" list and are
    judged together. Of the picks, only the best few go out (`ration`). The state is saved
    only after the message went out, so a failed send is retried by the next run and a sent
    post is never sent again."""
    state = load_state(state_path)
    stamp = int(now.timestamp())
    day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    reads = state.get("reads") if isinstance(state.get("reads"), dict) else {}
    if reads.get("day") != day:
        reads = {"day": day, "posts": 0}
    model = state.get("llm") if isinstance(state.get("llm"), dict) else {}
    if model.get("day") != day:
        model = {"day": day, "calls": 0, "last": model.get("last", 0), "paused_until": model.get("paused_until", 0)}
    budget = state.get("budget") if isinstance(state.get("budget"), dict) else {}
    balance = state.get("balance") if isinstance(state.get("balance"), dict) else {}
    summary: dict[str, Any] = {"accounts": len(accounts), "read": 0, "new": 0, "waiting": 0,
                               "judged": 0, "sent": 0, "rejected": 0, "calls": 0,
                               "claude_today": model["calls"]}
    if not accounts:
        summary["status"] = "no accounts"
        return summary
    balance, low = check_balance(source, balance, stamp, send, low_usd=low_balance_usd,
                                 daily_read_cap=daily_read_cap)
    if low is not None:
        summary["balance_low"] = low
    seen = list(state.get("seen") or [])
    pending = [r for r in state.get("pending") or []
               if isinstance(r, dict) and stamp - int(r.get("added", 0)) <= PENDING_MAX_AGE_S]
    sent_recent = [r for r in state.get("sent_recent") or []
                   if isinstance(r, dict) and stamp - int(r.get("at", 0)) <= SENT_WINDOW_S]
    recent = [r for r in state.get("recent") or []
              if isinstance(r, dict) and stamp - int(r.get("added", 0)) <= RECENT_WINDOW_S]
    day_log = [r for r in state.get("day_log") or []
               if isinstance(r, dict) and stamp - int(r.get("at", 0)) <= DAY_LOG_S]
    since = max(int(state.get("since") or stamp - first_lookback_s), stamp - MAX_LOOKBACK_S)
    read_failed = False
    read_failures, read_alerted = int(state.get("read_failures") or 0), bool(state.get("read_alerted"))
    if reads["posts"] < daily_read_cap:
        try:
            posts = source.new_posts(accounts, since - OVERLAP_S, with_replies=with_replies)
        except ProviderError as exc:          # 2026-10-29: two runs died on one failed pass
            summary["read_error"] = type(exc).__name__
            read_failed, posts = True, []
        summary["calls"], summary["read"] = source.calls, len(posts)
        seen_set = set(seen)
        new = [p for p in posts if p.id not in seen_set]
        summary["new"] = len(new)
        seen = (seen + [p.id for p in new])[-SENT_KEPT:]
        pending = (pending + [_post_row(p, stamp) for p in new])[-PENDING_MAX:]
        recent = (recent + [_post_row(p, stamp) for p in new])[-RECENT_MAX:]
        reads["posts"] += len(posts)
        if not read_failed:                   # else the next pass reads the same window again
            since = stamp
        # 2026-12-19..22: the reader was gone, and every 5.5-hour run of the loop told the group
        # again. Now the failures are counted across runs: one alert when they reach
        # READ_ALERT_AFTER, the next only after a read worked again.
        failing = read_failures + 1 if read_failed else 0
        if failing >= READ_ALERT_AFTER and not read_alerted:
            summary["alert"], read_alerted = "due", True
        elif not read_failed:
            read_alerted = False
        read_failures = failing
    else:
        summary["read_status"] = "daily cap"
    status = "ok"
    mine: list[tuple[Post, dict]] = []
    # owner, 2026-11-03: the cap ran out at 20:09 UTC on 2026-11-02, as the evening's earnings came
    # out; `llm_evening_reserve` calls are kept for after the close
    cap_now = llm_daily_cap - (llm_evening_reserve if before_close(now) else 0)
    calls = [c for c in state.get("calls") or [] if isinstance(c, dict) and stamp - int(c.get("since", 0)) <= CALL_LOOKBACK_MAX_S]
    due = (pending and model["calls"] < cap_now and stamp >= int(model.get("paused_until", 0))
           and stamp - int(model.get("last", 0)) >= llm_min_interval_s)
    if due:
        try:
            llm = llm_factory()
            weekend = is_weekend(now)
            counts: dict[str, int] = {}
            already = [{"author": r["author"], "summary_he": r["summary_he"], "topic": r.get("topic", ""),
                        "minutes_ago": (stamp - int(r["at"])) // 60} for r in sent_recent[-SENT_SHOWN_MAX:]]
            threshold = max(min_importance, weekend_min_importance) if weekend else min_importance
            round_max = max_per_round
            if night_hours and is_night(now, *night_hours):
                threshold, round_max = max(threshold, night_min_importance), min(max_per_round, night_max_per_round)
                summary["night"] = True
            picks, summary["rejected"] = triage(
                [_row_post(r) for r in pending], llm, min(DIGEST_FROM, threshold),
                WEEKEND_NOTE if weekend else "", already_sent=already, holdings=list(holdings), counts=counts)
            summary.update(counts)
        except UsageLimit:
            model["paused_until"] = stamp + LIMIT_PAUSE_S
            picks, status = [], "claude limit"
        except ProviderError as exc:          # Claude failed: the posts wait for the next try
            model["calls"] += 1
            model["last"] = stamp
            picks, status = [], "claude failed"
            summary["judge_error"] = type(exc).__name__
        else:
            model["calls"] += 1
            model["last"] = stamp
            summary["judged"] = len(pending)
            pending = []
            every = picks                    # all for the digest; only the important may be sent
            picks = [pk for pk in every if pk[1]["importance"] >= threshold]
            picks, summary["same_topic_held"] = topic_gate(picks, sent_recent, stamp)
            picks, summary["same_company_held"] = company_gate(picks, sent_recent, stamp)
            picks, budget, summary["held_back"] = ration(picks, budget, stamp, day, max_per_round=round_max,
                                                         daily_max=daily_max)
            chosen = {p.id for p, _ in picks}
            # news about the owner's watchlist that the group did not get: to the private chat
            mine = [(p, k) for p, k in every if k["importance"] >= 3 and p.id not in chosen
                    and holdings and watchlist.mentions(f"{p.text} {k['summary_he']}", list(holdings))]
            day_log = (day_log + [{"at": stamp, "id": p.id, "author": p.author, "url": p.url, "time": p.created_at,
                                   "importance": k["importance"], "summary_he": k["summary_he"],
                                   "analysis_he": k["analysis_he"], "sources": [a for a, _ in k["sources"]],
                                   "headline_he": k.get("headline_he", ""), "topic": k.get("topic", ""),
                                   "sent": p.id in chosen} for p, k in every])[-DAY_LOG_MAX:]
        if picks and market_caps and earnings_min_cap > 0 and send_photo is not None:
            try:                             # a large company's results: never blocks the news
                got = earnings_visuals(picks, source, llm, caps=market_caps, min_cap=earnings_min_cap,
                                       stamp=stamp, preferred=earnings_accounts, fetch=fetch)
                model["calls"] += got["calls"]
                reads["posts"] += got["read"]
                summary.update({f"earnings_{k}": v for k, v in got.items() if v})
            except UsageLimit:
                model["paused_until"] = stamp + LIMIT_PAUSE_S
            except ProviderError as exc:
                summary["earnings_error"] = type(exc).__name__
            # the breakdown picture replaces the post's own photo
            picks = [(replace(p, photo=k["earnings_photo"]) if k.get("earnings_photo") else p, k) for p, k in picks]
            if call_after_s > 0:               # the investor call's summary, `call_after_s` later
                known = {c["ticker"] for c in calls}
                for _p, k in picks:
                    ticker = (k.get("earnings_of") or "").split(".")[0]
                    if ticker and ticker not in known and market_caps.get(k.get("earnings_of") or "", 0.0) >= earnings_min_cap:
                        calls.append({"ticker": ticker, "since": stamp - 3600, "due": stamp + call_after_s})
                        known.add(ticker)
        if send_photo is not None and any(p.photo for p, _ in picks):
            try:                             # a second look, at the pictures: never blocks the news
                summary["explained"] = explain_images(picks, llm, fetch)
                model["calls"] += 1
            except UsageLimit:
                model["paused_until"] = stamp + LIMIT_PAUSE_S
            except ProviderError as exc:
                summary["explain_error"] = type(exc).__name__
        if mine and send_private is not None:
            try:                             # the private chat never blocks the group's news
                send_private(watchlist.NEWS_HEAD + "\n\n" + message(mine))
                summary["holding_news"] = len(mine)
            except ProviderError as exc:     # 2026-10-28: "bot was blocked by the user" (403)
                summary["private_error"] = type(exc).__name__
        if picks:                            # a failed send raises: the state is not saved, the next pass retries
            summary["photos"] = deliver(picks, send, send_photo, picture=picture, send_png=send_png,
                                        send_album=send_album)
            sent_recent += [{"at": stamp, "author": p.author, "summary_he": k["summary_he"],
                             "headline_he": k.get("headline_he", ""),
                             "topic": k.get("topic", "")} for p, k in picks]
        summary["sent"] = len(picks)
    elif pending and model["calls"] >= cap_now:
        status = "claude daily cap" if model["calls"] >= llm_daily_cap else "claude kept for the evening"
    ready = [c for c in calls if stamp >= int(c["due"])]
    if ready and model["calls"] < llm_daily_cap and stamp >= int(model.get("paused_until", 0)):
        call = ready[0]                       # one a pass: the cap is shared
        calls = [c for c in calls if c is not call]
        try:
            got = call_summary(call["ticker"], source, llm_factory(), since=int(call["since"]),
                               preferred=earnings_accounts)
            model["calls"] += 1
            if got is not None:
                send(call_message(got))
                summary["call_summaries"] = 1
        except UsageLimit:
            model["paused_until"] = stamp + LIMIT_PAUSE_S
            calls.append(call)                # tried again after the pause
        except ProviderError as exc:
            summary["call_error"] = type(exc).__name__
    summary["waiting"] = len(pending)
    summary["claude_today"] = model["calls"]
    save_state(state_path, {"since": since, "seen": seen, "pending": pending, "reads": reads, "llm": model,
                            "budget": budget, "balance": balance, "sent_recent": sent_recent[-SENT_RECENT_KEPT:],
                            "recent": recent, "day_log": day_log, "calls": calls,
                            "read_failures": read_failures, "read_alerted": read_alerted})
    summary["status"] = status
    return summary


ENDED_TEXT = ("📰 תקופת החדשות הסתיימה. הבוט לא יקרא יותר חדשות. "
              "כדי להמשיך: לשנות את התאריך xnews.until בקובץ ההגדרות.")


def past_end(*, until: str, now: datetime, state_path: Path, send: Callable[[str], None]) -> bool:
    """After the `until` day (New York's date is not needed: a day late is fine) nothing
    is read; the owner is told once. No `until`: the news goes on."""
    if not until or now.astimezone(timezone.utc).date().isoformat() <= until:
        return False
    state = load_state(state_path)
    if not state.get("ended"):
        send(ENDED_TEXT)
        save_state(state_path, {**state, "ended": True, "pending": []})
    return True
