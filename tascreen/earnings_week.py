"""The week's earnings calendar (owner, 2026-12-09: "a weekly calendar: which companies report
this week").

On Sunday in Israel (SEND_FROM..SEND_UNTIL) the group gets the coming Monday-Friday reports of
the big companies (at least MIN_CAP_USD), day by day, before the open or after the close.
Source: Nasdaq's public earnings calendar (no key), not TradingView, whose daily call quota is
spent on bars. Nasdaq refuses some HTTP clients, so `requests` is used (httpx and urllib get
403). Vendor numbers are never stored or logged: the message goes out, and the record keeps
only the week's Monday. The xnews loop calls `run` every pass; it is a no-op when not due.
"""
from __future__ import annotations

import html
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

URL = "https://api.nasdaq.com/api/calendar/earnings?date={day}"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com/",
}
ISRAEL = ZoneInfo("Asia/Jerusalem")
SEND_FROM, SEND_UNTIL = 9, 15            # Sunday, Israel time
MIN_CAP_USD = 10e9
PER_DAY = 10
HE_DAYS = ["שני", "שלישי", "רביעי", "חמישי", "שישי"]
WHEN_HE = {"time-pre-market": "לפני הפתיחה", "time-after-hours": "אחרי הסגירה"}


def coming_monday(now: datetime) -> date:
    """The Monday of the week the message is about: on Sunday (Israel), tomorrow."""
    local = now.astimezone(ISRAEL).date()
    return local + timedelta(days=(7 - local.weekday()) % 7 or 7)


def due(now: datetime, record: dict[str, Any]) -> bool:
    local = now.astimezone(ISRAEL)
    return (local.weekday() == 6 and SEND_FROM <= local.hour < SEND_UNTIL
            and record.get("week") != coming_monday(now).isoformat())


def market_cap(text: Any) -> float:
    try:
        return float(re.sub(r"[^\d.]", "", str(text or "")) or 0)
    except ValueError:
        return 0.0


def biggest(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The day's reports from companies of at least MIN_CAP_USD, the largest first."""
    big = [r for r in rows if market_cap(r.get("marketCap")) >= MIN_CAP_USD and r.get("symbol")]
    out, names = [], set()
    for r in sorted(big, key=lambda r: market_cap(r.get("marketCap")), reverse=True):
        name = str(r.get("name", "")).strip().lower()
        if name and name in names:          # one company, two share classes (e.g. A and B)
            continue
        names.add(name)
        out.append(r)
    return out[:PER_DAY]


def message(monday: date, days: list[tuple[date, list[dict[str, Any]]]]) -> str:
    lines = [f"🗓 <b>דוחות רבעוניים השבוע</b> ({monday:%d.%m}–{monday + timedelta(days=4):%d.%m})",
             "<i>חברות בשווי של 10 מיליארד דולר ומעלה</i>", ""]
    for day, rows in days:
        if not rows:
            continue
        lines.append(f"<b>יום {HE_DAYS[day.weekday()]} {day:%d.%m}</b>")
        for r in rows:
            when = WHEN_HE.get(str(r.get("time", "")), "")
            name = html.escape(str(r.get("name", ""))[:30])
            lines.append(f"• <b>{html.escape(str(r['symbol']))}</b> {name}" + (f" — {when}" if when else ""))
        lines.append("")
    if not any(rows for _, rows in days):
        lines.append("השבוע לא מתוכננים דוחות של חברות גדולות.")
    return "\n".join(lines).strip()


def nasdaq_day(day: date) -> list[dict[str, Any]]:
    import requests

    resp = requests.get(URL.format(day=day.isoformat()), headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return (resp.json().get("data") or {}).get("rows") or []


def run(*, now: datetime, record_path: Path, send: Callable[[str], None],
        fetch: Callable[[date], list[dict[str, Any]]] = nasdaq_day, force: bool = False) -> dict[str, Any]:
    """Send the week's calendar if due (or `force`); counts only in the return (public log)."""
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    if not force and not due(now, record):
        return {"status": "not due"}
    monday = coming_monday(now)
    record_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        days = [(monday + timedelta(days=i), biggest(fetch(monday + timedelta(days=i)))) for i in range(5)]
        send(message(monday, days))
    except Exception as exc:  # noqa: BLE001 - the loop retries next pass; the group hears once a week
        first = record.get("error_week") != monday.isoformat()
        record_path.write_text(json.dumps({**record, "error_week": monday.isoformat()}), encoding="utf-8")
        return {"status": "error" if first else "retrying", "error": type(exc).__name__}
    record_path.write_text(json.dumps({"week": monday.isoformat()}), encoding="utf-8")
    return {"status": "sent", "companies": sum(len(rows) for _, rows in days)}
