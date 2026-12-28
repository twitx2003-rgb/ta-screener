"""When the keys the workflows live on expire (2026-12-22). A GitHub key made with a limited life
dies silently: the state repository can no longer be read or saved, and every run fails. GitHub
says when in an answer's header, Vercel in its token endpoint. Only days are returned.

Since 2026-12-28 the nightly run looks every night (`check`) and the owner hears in the app 30, 14,
7, 3 and 1 days before, once each. Claude's key does not tell its end: `claude setup-token` makes one
for a year, so its end is counted from the day the bot first saw it."""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

GITHUB = "https://api.github.com/rate_limit"
VERCEL = "https://api.vercel.com/v5/user/tokens/current"
HEADER = "github-authentication-token-expiration"
KEYS = {"STATE_REPO_TOKEN": GITHUB, "GH_DISPATCH_TOKEN": GITHUB, "VERCEL_TOKEN": VERCEL}


def _get(url: str, token: str) -> tuple[int, dict[str, str], Any]:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": "ta-screener"})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.status, {k.lower(): v for k, v in answer.headers.items()}, json.loads(answer.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, {}, None


def days_left(env: dict[str, str], now: datetime | None = None,
              get: Callable[[str, str], tuple[int, dict[str, str], Any]] = _get) -> dict[str, int | str]:
    """{key's name: whole days left, "no end", "refused" or "unknown"} for the keys that are set."""
    now = now or datetime.now(timezone.utc)
    out: dict[str, int | str] = {}
    for name, url in KEYS.items():
        token = (env.get(name) or "").strip()
        if not token:
            continue
        try:
            status, headers, body = get(url, token)
        except (OSError, ValueError):
            out[name] = "unknown"
            continue
        if status in (401, 403):
            out[name] = "refused"
        elif url == GITHUB:
            text = headers.get(HEADER)
            out[name] = "no end" if not text else (_day(text) - now).days
        else:
            ends = ((body or {}).get("token") or {}).get("expiresAt")
            out[name] = "no end" if not ends else (datetime.fromtimestamp(ends / 1000, timezone.utc) - now).days
    return out


def _day(text: str) -> datetime:
    """GitHub writes "2026-12-31 10:00:00 UTC" or "... +0200"."""
    text = text.strip().replace(" UTC", " +0000")
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S %z")


# ------------------------------------------------------------------ the nightly look
CLAUDE = "CLAUDE_CODE_OAUTH_TOKEN"
CLAUDE_FROM = date(2026, 9, 24)      # the first run on GitHub with it (docs/NOTES.md, stage 0)
CLAUDE_LIFE = timedelta(days=365)
LEVELS = (1, 3, 7, 14, 30)           # days before the end on which the owner hears of it
REFUSED_NIGHTS = 2                   # one refusal can be the site's own trouble
WHAT = {
    "STATE_REPO_TOKEN": ("המפתח של שמירת הנתונים", "הבוט והאפליקציה יפסיקו לעבוד", "https://github.com/settings/personal-access-tokens"),
    "GH_DISPATCH_TOKEN": ("המפתח שמפעיל את הריצות", "הדוח היומי, המעקב החי והחדשות יפסיקו", "https://github.com/settings/personal-access-tokens"),
    "VERCEL_TOKEN": ("המפתח של Vercel", "עדכונים לאפליקציה לא יעלו", "https://vercel.com/account/settings/tokens"),
    CLAUDE: ("המפתח של Claude", "הסיכומים של החדשות והמחקר של הערב יפסיקו", ""),
}


def _claude_days(token: str, record: dict[str, Any], today: date) -> tuple[int, dict[str, Any]]:
    """Days to the end of Claude's key, and what to remember of it: a mark that changes when the
    key does (a few characters of its hash, never the key)."""
    mark = hashlib.sha256(token.encode()).hexdigest()[:10]
    if record.get("mark") == mark:
        since = date.fromisoformat(record["since"])
    else:                                 # the first look ever, or a new key
        since = today if record.get("mark") else CLAUDE_FROM
    return (since + CLAUDE_LIFE - today).days, {"mark": mark, "since": since.isoformat()}


def warning(name: str, days: int | None, today: date) -> str:
    """The owner's message: `days` to the end, or None for a key that is refused."""
    who, then, where = WHAT[name]
    if days is None or days < 0:
        head, body = f"🔑 {who} כבר לא עובד", f"{then} עד שיוחלף."
    else:
        when = "היום" if days == 0 else "מחר" if days == 1 else f"בעוד {days} ימים"
        ends = today + timedelta(days=days)
        head = f"🔑 {who} פג {when}"
        body = f"התאריך: {ends.day}.{ends.month}.{ends.year}. אם לא יוחלף, {then}."
    link = f"\nמחדשים כאן: {where}" if where else ""
    return f"{head}\n{body}\nשם המפתח: {name}. אפשר לכתוב ל-Claude Code \"לחדש מפתח\" ולקבל את השלבים.{link}"


def check(env: dict[str, str], record: dict[str, Any], tell: Callable[[str], None], now: datetime | None = None,
          get: Callable[[str, str], tuple[int, dict[str, str], Any]] = _get) -> tuple[dict[str, Any], dict[str, int]]:
    """(the record after tonight, counts for the public log). Each key is told of once at each of
    LEVELS, and once when it is refused; a message that did not go is tried again the next night."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).date()
    left: dict[str, int | str] = days_left(env, now, get)
    after = {k: dict(v) for k, v in record.items() if isinstance(v, dict)}
    token = (env.get(CLAUDE) or "").strip()
    if token:
        left[CLAUDE], known = _claude_days(token, after.get(CLAUDE, {}), today)
        if after.get(CLAUDE, {}).get("mark") not in (None, known["mark"]):
            after[CLAUDE] = {}
        after.setdefault(CLAUDE, {}).update(known)
    counts = {"checked": len(left), "told": 0, "unsent": 0, "unknown": sum(v == "unknown" for v in left.values())}
    for name, value in left.items():
        mine = after.setdefault(name, {})
        if value == "unknown":
            continue
        mine["refused"] = int(mine.get("refused", 0)) + 1 if value == "refused" else 0
        if value == "refused":
            level, days = (0, None) if mine["refused"] >= REFUSED_NIGHTS else (None, None)
        elif value == "no end":
            level, days = None, None
        else:
            days = int(value)
            level = 0 if days < 0 else next((n for n in LEVELS if days <= n), None)
        if level is None:
            if value != "refused":
                mine.pop("told", None)               # a long life ahead: renewed
            continue
        if mine.get("told") is not None and mine["told"] <= level:
            continue
        try:
            tell(warning(name, days, today))
        except Exception:  # noqa: BLE001 - tomorrow again, and never a reason to fail the night
            counts["unsent"] += 1
            continue
        mine["told"] = level
        counts["told"] += 1
    return after, counts
