"""A market question asked in Telegram (owner, 2026-12-10: "I asked in the group why the
market is falling and got no answer").

The bot's webhook (web/vercel/telegram.js) starts ask.yml when a message in the group is
a question about the market ("למה השוק יורד?"), or when the owner asks any question in the
private chat. This runs there: it reads what the live watch saw last (`latest.json`, the
index funds' moves and the biggest movers, written by the pre-market reports and every
pass of the session watch) and the X news desk's last hours, and the `market-explainer`
role answers in a few Hebrew sentences, as a reply to the question.

No TradingView call here: TradingView replaces its refresh token on every refresh, so a
second run that signs in beside the live watch could break the watch's sign-in. The
numbers in the answer are checked against the input, like the explainer's.

The question's text is the group's own: it is never printed (the Actions log is public).
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from . import explain
from .agents import prompt as agent_prompt

SNAPSHOT_FILE = "latest.json"           # under the store's market/ folder (data/market/ on the state repo)
QUESTION_MAX = 300
MOVERS_KEPT = 8
DAILY_LIMIT = 10


def snapshot(now: datetime, moment: str, indexes: dict[str, dict], movers: list[dict]) -> dict[str, Any]:
    """What the watch saw at `now`: the index funds' moves and the biggest movers."""
    premarket = moment == "pre-market"
    biggest = sorted(movers, key=lambda m: abs(m.get("change_pct", 0.0)), reverse=True)[:MOVERS_KEPT]
    return {"at": now.astimezone(timezone.utc).isoformat(timespec="seconds"), "moment": moment,
            "indexes": explain.moves(indexes, premarket=premarket),
            "movers": [{"symbol": m["symbol"].split(":")[-1], "name": m.get("name", ""),
                        "move_pct": round(m["change_pct"], 1)} for m in biggest]}


def save_snapshot(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def read_snapshot(*, token: str | None = None,
                  get: Callable[[str, dict[str, str]], bytes | None] | None = None) -> dict[str, Any]:
    """The watch's last snapshot from the private state repository; {} if none."""
    token = (token if token is not None else os.environ.get("STATE_REPO_TOKEN", "")).strip()
    if not token:
        return {}
    raw = (get or explain._get)(
        f"https://api.github.com/repos/{explain.STATE_REPO}/contents/data/market/{SNAPSHOT_FILE}?ref=main",
        {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json",
         "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ta-screener"})
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def clean_question(text: str) -> str:
    """One line, the bot's mention removed, at most QUESTION_MAX characters."""
    text = re.sub(r"@\w+bot\b", "", str(text), flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()[:QUESTION_MAX]


def facts(question: str, now: datetime, market_tz: str, snap: dict[str, Any],
          news: dict[str, list]) -> dict[str, Any]:
    """The explainer's input for a question. Times are New York's, like the market's."""
    tz = ZoneInfo(market_tz)
    out: dict[str, Any] = {"moment": "question", "question": question,
                           "now_new_york": now.astimezone(tz).strftime("%A %H:%M")}
    at = snap.get("at")
    try:
        seen = datetime.fromisoformat(str(at)).astimezone(tz) if at else None
    except ValueError:
        seen = None
    if seen is not None and snap.get("indexes"):
        out["indexes_seen_at_new_york"] = seen.strftime("%A %H:%M")
        out["indexes_moment"] = snap.get("moment", "")
        out["indexes"] = snap.get("indexes", {})
        out["movers"] = snap.get("movers", [])
    else:
        out["indexes"], out["movers"] = {}, []
    out["sent_news"], out["posts"] = news.get("sent", []), news.get("posts", [])
    return out


def answer(llm, data: dict[str, Any]) -> str | None:
    """The explainer's answer to the question, or None when it breaks a rule (a number not
    in the input, advice or forecast wording) or is empty."""
    user = json.dumps(data, ensure_ascii=False, indent=1)
    reply, _ = llm.complete(system=agent_prompt("market-explainer"), user=user, schema=explain.schema())
    text = re.sub(r"\s+", " ", str(reply.get("explanation_he", ""))).strip()
    return explain.checked(text, user)


def runs_today(now: datetime, runs_since: Callable[[str, datetime], list | None]) -> int | None:
    """How many questions were asked since 00:00 UTC (ask.yml's runs, this one included)."""
    runs = runs_since("ask.yml", now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0))
    return None if runs is None else len(runs)


NO_ANSWER = "לא מצאתי בחדשות של השעות האחרונות תשובה ברורה לשאלה."
LIMIT = "הבוט הגיע למכסה היומית של שאלות על השוק: {n} ביום. אפשר לשאול שוב מחר."


def handle(question: str, *, now: datetime, market_tz: str, send: Callable[[str], None],
           make_llm: Callable[[], Any], snap: dict[str, Any], news: dict[str, list],
           asked_today: int | None, daily_limit: int = DAILY_LIMIT) -> str:
    """Answers the question through `send`; returns a status word for the public log."""
    question = clean_question(question)
    if not question:
        return "empty question"
    if asked_today is not None and asked_today > daily_limit:
        send(LIMIT.format(n=daily_limit))
        return "daily limit"
    data = facts(question, now, market_tz, snap, news)
    text = answer(make_llm(), data)
    send("\n".join(part for part in ("🧭 " + (text or NO_ANSWER), index_line(data) if text else "") if part))
    return "answered" if text else "no answer"


def index_line(data: dict[str, Any]) -> str:
    """"📈 SPY -1.2% · QQQ -1.8% (11:40 ניו יורק)" from the facts given, or ""."""
    moves = data.get("indexes") or {}
    if not moves:
        return ""
    when = str(data.get("indexes_seen_at_new_york", "")).split(" ")[-1]
    return "📈 " + " · ".join(f"{t} {m:+.1f}%" for t, m in moves.items()) + (f" ({when} ניו יורק)" if when else "")


SNAPSHOT_PUSH_MINUTES = 15


def due_push(last: datetime | None, now: datetime, every_minutes: float = SNAPSHOT_PUSH_MINUTES) -> bool:
    """The session watch saves its snapshot every pass but pushes it at most this often."""
    return last is None or now - last >= timedelta(minutes=every_minutes)
