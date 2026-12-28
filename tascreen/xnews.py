"""Breaking Wall Street news from the news outlets the owner follows, to the Telegram bot.

Every run (xnews.yml, every 10 minutes) reads the accounts' new posts (tascreen/bsky.py: Bluesky's
free public API), asks Claude once which of them matter for Wall Street, and sends only those as
a short Hebrew summary with a link. Nothing new -> no model call; nothing important -> no message.

Until 2026-12-19 the posts came from X through twitterapi.io, a paid reader that shut down for
good. What needed its search went with it: the picture of a large company's results, the
summary of its investor call (both last in commit 13b9f57). The module, its state and the
workflow keep the name "xnews". Post texts never go to the public Actions log.
"""
from __future__ import annotations

import html
import json
import logging
import re
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, Callable

from .errors import ProviderError
from .agents import prompt as agent_prompt
from .analyst.text_rules import banned, style_warnings
from . import urgent, watchlist
from .bsky import PHOTO_HOST
from .llm import UsageLimit

log = logging.getLogger(__name__)

OVERLAP_S = 120              # each read starts a little before the last one ended; ids dedupe
# After a gap (the night, a weekend, a stopped workflow) at most this much is read back. It
# was one hour (a night of 63 accounts flooded the chat); since `ration` sends at most two a
# round, it covers the night (03:00-07:00 Israel), so the morning digest (tascreen/digest.py)
# has the US evening's news too (owner, 2026-09-29).
MAX_LOOKBACK_S = int(4.5 * 3600)
SENT_KEPT = 2000             # post ids remembered so a post is never judged or sent twice
SUMMARY_MAX = 220            # the owner wants it short (2026-09-27): one sentence
ANALYSIS_MAX = 360           # ...and then a short analysis (owner, same day): 1-2 sentences
READ_ALERT_AFTER = 6         # failed reads in a row (about 30 minutes) before the group hears of it


@dataclass(frozen=True)
class Post:
    id: str
    author: str
    text: str
    url: str
    created_at: str
    photo: str = ""              # the first attached photo's address, if any
    thumb: str = ""              # else what the post shows: its link card's picture, its video's frame

    @property
    def picture(self) -> str:
        return self.photo or self.thumb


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
                           "headline_he": {"type": "string"},
                           "topic": {"type": "string"}},
            "required": ["post_id", "importance", "summary_he", "analysis_he", "same_story_as",
                         "repeat_of_sent", "headline_he", "topic"],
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
            topic = str(item.get("topic") or "").strip().lower()
            headline = str(item.get("headline_he") or "").strip().rstrip(".:")
            picks[post_id] = {"importance": importance, "summary_he": summary[:SUMMARY_MAX],
                              "analysis_he": analysis[:ANALYSIS_MAX], "sources": [],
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
    if pick_.get("analysis_he"):
        text += f"\n{RLM}💡 {html.escape(pick_['analysis_he'])}"
    if with_image and pick_.get("image_he"):
        text += f"\n{RLM}📊 {html.escape(pick_['image_he'])}"
    return text


APP_FROM = 3                 # the app shows the picks from this importance up, sent to the group or not


def for_app(state: dict[str, Any], since: int) -> list[dict[str, Any]]:
    """The day log's picks since `since`, for the owner's app (appfeed.Feed.fill)."""
    out = []
    for r in state.get("day_log") or []:
        if not isinstance(r, dict) or int(r.get("at", 0)) < since or r.get("importance", 0) < APP_FROM \
                or not (r.get("url") and r.get("summary_he")):
            continue
        post = Post(id=str(r.get("id", "")), author=str(r.get("author", "")), text="", url=str(r["url"]), created_at="")
        out.append({"at": datetime.fromtimestamp(int(r["at"]), timezone.utc), "url": post.url, "html": item(post, r),
                    "images": [str(r["picture"])] if r.get("picture") else []})
    return out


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
    """(media type, bytes) of a post's picture, or None."""
    if not url.startswith(PHOTO_HOST):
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


def deliver(picks: list[tuple[Post, dict]], send: Callable[[str], None],
            send_photo: Callable[[str, str], None] | None) -> int:
    """Each pick on its own, with the picture its post went up with (owner, 2026-12-28; until then a
    round went as one album for Telegram, and when its text was over a caption's 1024 characters
    the pictures were dropped). In the app a story then keeps its own picture and its own
    notification. A post without a picture goes as text. A failure on the first pick raises, so the
    round is tried again; a later one does not, or the first would go twice (the app gets what is
    missing from the day log: `for_app`). Returns how many pictures went."""
    pictures = 0
    for n, (post, pick_) in enumerate(picks):
        text = item(post, pick_, with_image=True)
        try:
            if post.picture and send_photo is not None:
                try:
                    send_photo(post.picture, text)
                    pictures += 1
                    continue
                except ProviderError:
                    pass                     # Telegram could not fetch it
            send(text)
        except ProviderError:
            if n == 0:
                raise
            log.warning("a story of the round was not sent")
    return pictures


# --- one run ------------------------------------------------------------------------------

PENDING_MAX = 300            # posts waiting for Claude, at most (the newest are kept)
PENDING_MAX_AGE_S = 3 * 3600  # older than this is no longer breaking news: dropped unjudged
LIMIT_PAUSE_S = 3600         # after the subscription's usage limit, no model call for an hour
AWAY_TELL_S = 3600           # Claude has not answered for this long: the owner hears of it, once

# owner, 2026-12-28: on 2026-12-25 the limit stopped the news for 14 hours, and nobody was told
AWAY_TEXT = {
    "limit": ("⚠️ החדשות: נגמרה מכסת השימוש של Claude\n"
              "עד שהיא מתחדשת אין סיכומים בעברית. רק ידיעה דחופה באמת תגיע, באנגלית. "
              "אין מה לעשות, אודיע כשזה חוזר."),
    "failed": ("⚠️ החדשות: Claude לא עונה כבר שעה\n"
               "בינתיים אין סיכומים בעברית. רק ידיעה דחופה באמת תגיע, באנגלית. "
               "אם זה נמשך יותר מיום, כנראה צריך לחדש את מפתח הכניסה של Claude."),
}


def back_text(seconds: int) -> str:
    hours = max(1, round(seconds / 3600))
    after = {1: "שעה", 2: "שעתיים"}.get(hours, f"{hours} שעות")
    return f"✅ החדשות חזרו לעבוד כרגיל\nהסיכומים בעברית חזרו אחרי {after}."


def _post_row(post: Post, added: int) -> dict:
    return {"id": post.id, "author": post.author, "text": post.text, "url": post.url,
            "created_at": post.created_at, "photo": post.photo, "thumb": post.thumb, "added": added}


def _row_post(row: dict) -> Post:
    return Post(id=str(row["id"]), author=str(row["author"]), text=str(row["text"]), url=str(row["url"]),
                created_at=str(row.get("created_at", "")), photo=str(row.get("photo", "")),
                thumb=str(row.get("thumb", "")))


def run_once(*, accounts: list[str], source: Any, llm_factory: Callable[[], Any], send: Callable[[str], None],
             state_path: Path, now: datetime, min_importance: int, daily_read_cap: int,
             weekend_min_importance: int = 4,
             llm_daily_cap: int = 45, llm_min_interval_s: int = 1200,
             max_per_round: int = 2, daily_max: int = 12,
             holdings: list[str] | tuple = (), send_private: Callable[..., None] | None = None,
             send_photo: Callable[[str, str], None] | None = None,
             fetch: Callable[[str], tuple[str, bytes] | None] = fetch_image,
             night_hours: tuple[str, str] | None = None, night_min_importance: int = 5,
             night_max_per_round: int = 1,
             llm_evening_reserve: int = 0, first_lookback_s: int = 900, hot_interval_s: int | None = None,
             hot_daily_max: int = 0, tell: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Read, pick, send, remember. Returns counts only (safe for the public log).

    Posts are read every run, but Claude is asked at most every `llm_min_interval_s`
    and `llm_daily_cap` times a day (the subscription is shared with the chart
    analyses); the posts in between wait in the state's "pending" list and are
    judged together. Of the picks, only the best few go out (`ration`). The state is saved
    only after the message went out, so a failed send is retried by the next run and a sent
    post is never sent again. While Claude cannot read (the usage limit, a failure, the day's
    calls used up) an urgent post goes as it is (tascreen/urgent.py); `tell` (the owner) hears
    once when Claude has been away for an hour, and once when it is back."""
    state = load_state(state_path)
    stamp = int(now.timestamp())
    day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    reads = state.get("reads") if isinstance(state.get("reads"), dict) else {}
    if reads.get("day") != day:
        reads = {"day": day, "posts": 0}
    model = state.get("llm") if isinstance(state.get("llm"), dict) else {}
    if model.get("day") != day:
        model = {**{k: v for k, v in model.items() if k.startswith("away_")},
                 "day": day, "calls": 0, "last": model.get("last", 0), "paused_until": model.get("paused_until", 0)}
    budget = state.get("budget") if isinstance(state.get("budget"), dict) else {}
    summary: dict[str, Any] = {"accounts": len(accounts), "read": 0, "new": 0, "waiting": 0,
                               "judged": 0, "sent": 0, "rejected": 0, "calls": 0,
                               "claude_today": model["calls"]}
    if not accounts:
        summary["status"] = "no accounts"
        return summary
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
            posts = source.new_posts(accounts, since - OVERLAP_S)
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
    urgent_record = state.get("urgent") if isinstance(state.get("urgent"), dict) else {}

    def away(why: str) -> None:
        model.setdefault("away_since", stamp)
        model["away_why"] = why

    def told(text: str) -> bool:
        if tell is None:
            return False
        try:
            tell(text)
        except ProviderError as exc:         # the next pass tries again
            log.warning("the owner was not told: %s", type(exc).__name__)
            return False
        return True

    status, back_after = "ok", None
    mine: list[tuple[Post, dict]] = []
    # owner, 2026-11-03: the cap ran out at 20:09 UTC on 2026-11-02, as the evening's earnings came
    # out; `llm_evening_reserve` calls are kept for after the close
    cap_now = llm_daily_cap - (llm_evening_reserve if before_close(now) else 0)
    waited = stamp - int(model.get("last", 0))
    # owner, 2026-12-28: news sooner. A post whose own words look important, or that names a stock
    # of the owner's, does not wait for the round: it is judged after `hot_interval_s`. The day's
    # calls stay the same `llm_daily_cap`; at most `hot_daily_max` of them go this way
    hot = (hot_interval_s is not None and hot_interval_s <= waited < llm_min_interval_s and int(model.get("hot", 0)) < hot_daily_max
           and any(urgent.hot(str(r.get("text", "")), holdings) for r in pending))
    due = (pending and model["calls"] < cap_now and stamp >= int(model.get("paused_until", 0))
           and (waited >= llm_min_interval_s or hot))
    if due and hot:
        model["hot"] = int(model.get("hot", 0)) + 1
        summary["hot"] = 1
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
            away("limit")
            picks, status = [], "claude limit"
        except ProviderError as exc:          # Claude failed: the posts wait for the next try
            model["calls"] += 1
            model["last"] = stamp
            away("failed")
            picks, status = [], "claude failed"
            summary["judge_error"] = type(exc).__name__
        else:
            model["calls"] += 1
            model["last"] = stamp
            if model.get("away_told"):
                back_after = stamp - int(model.get("away_since", stamp))
            for k in ("away_since", "away_why", "away_told"):
                model.pop(k, None)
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
                                   "picture": p.picture, "sent": p.id in chosen} for p, k in every])[-DAY_LOG_MAX:]
        if send_photo is not None and any(p.photo for p, _ in picks):
            try:                             # a second look, at the pictures: never blocks the news
                summary["explained"] = explain_images(picks, llm, fetch)
                model["calls"] += 1
            except UsageLimit:
                model["paused_until"] = stamp + LIMIT_PAUSE_S
                away("limit")
            except ProviderError as exc:
                summary["explain_error"] = type(exc).__name__
        if mine and send_private is not None:
            try:                             # the private chat never blocks the group's news
                shown = [p.picture for p, _ in mine if p.picture]
                send_private(watchlist.NEWS_HEAD + "\n\n" + message(mine), *([shown] if shown else []))
                summary["holding_news"] = len(mine)
            except ProviderError as exc:     # 2026-10-28: "bot was blocked by the user" (403)
                summary["private_error"] = type(exc).__name__
        if picks:                            # a failed send raises: the state is not saved, the next pass retries
            summary["photos"] = deliver(picks, send, send_photo)
            sent_recent += [{"at": stamp, "author": p.author, "summary_he": k["summary_he"],
                             "headline_he": k.get("headline_he", ""),
                             "topic": k.get("topic", "")} for p, k in picks]
        summary["sent"] = len(picks)
    elif pending and model["calls"] >= cap_now:
        status = "claude daily cap" if model["calls"] >= llm_daily_cap else "claude kept for the evening"
    if model.get("away_since") or (pending and model["calls"] >= cap_now):
        row, urgent_record = urgent.choose(pending, urgent_record, stamp, day)
        if row is not None:                  # like the picks: a failed send raises, the next pass retries
            post = _row_post(row)
            raw = {"importance": 5, "headline_he": urgent.TITLE, "summary_he": " ".join(post.text.split())[:600],
                   "analysis_he": "", "sources": [], "topic": ""}
            deliver([(post, raw)], send, send_photo)
            pending = [r for r in pending if r["id"] != row["id"]]      # and Claude is told it went
            sent_recent.append({"at": stamp, "author": post.author, "summary_he": raw["summary_he"],
                                "headline_he": "", "topic": ""})
            day_log = (day_log + [{"at": stamp, "id": post.id, "author": post.author, "url": post.url,
                                   "time": post.created_at, "picture": post.picture, "sent": True, **raw}])[-DAY_LOG_MAX:]
            summary["urgent"] = 1
    if (status in ("claude limit", "claude failed") and not model.get("away_told")
            and stamp - int(model.get("away_since", stamp)) >= AWAY_TELL_S and told(AWAY_TEXT[model["away_why"]])):
        model["away_told"] = True
        summary["claude_away"] = "told"
    if back_after is not None and told(back_text(back_after)):
        summary["claude_back"] = "told"
    summary["waiting"] = len(pending)
    summary["claude_today"] = model["calls"]
    save_state(state_path, {"since": since, "seen": seen, "pending": pending, "reads": reads, "llm": model,
                            "budget": budget, "sent_recent": sent_recent[-SENT_RECENT_KEPT:],
                            "recent": recent, "day_log": day_log, "urgent": urgent_record,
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
