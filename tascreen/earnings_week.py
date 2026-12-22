"""The week's earnings calendar (owner, 2026-12-09: "a weekly calendar: which companies report
this week").

On Sunday in Israel (SEND_FROM..SEND_UNTIL) the group gets the coming Monday-Friday reports of
the big companies (at least MIN_CAP_USD), day by day, before the open or after the close.
Source: Finnhub's calendar (FINNHUB_API_KEY, its free plan), for the companies of our own
universe, which has the names and the market caps the calendar lacks. Nasdaq's public calendar,
used until 2026-12-22, stopped answering and the week of 2026-12-21 went without one. Vendor
numbers are never logged: the message goes out, and the record keeps only the week's Monday. The
xnews loop calls `run` every pass; it is a no-op when not due.
"""
from __future__ import annotations

import html
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

ISRAEL = ZoneInfo("Asia/Jerusalem")
SEND_FROM, SEND_UNTIL = 9, 15            # Sunday, Israel time
MIN_CAP_USD = 10e9
PER_DAY = 10
HE_DAYS = ["שני", "שלישי", "רביעי", "חמישי", "שישי"]
WHEN_HE = {"bmo": "לפני הפתיחה", "amc": "אחרי הסגירה"}


def coming_monday(now: datetime) -> date:
    """The Monday of the week the message is about: on Sunday (Israel), tomorrow."""
    local = now.astimezone(ISRAEL).date()
    return local + timedelta(days=(7 - local.weekday()) % 7 or 7)


def due(now: datetime, record: dict[str, Any]) -> bool:
    local = now.astimezone(ISRAEL)
    return (local.weekday() == 6 and SEND_FROM <= local.hour < SEND_UNTIL
            and record.get("week") != coming_monday(now).isoformat())


def biggest(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The day's reports from companies of at least MIN_CAP_USD, the largest first."""
    big = [r for r in rows if r["cap"] >= MIN_CAP_USD]
    out, names = [], set()
    for r in sorted(big, key=lambda r: r["cap"], reverse=True):
        name = r["name"].strip().lower()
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
            when = WHEN_HE.get(r["when"], "")
            name = html.escape(r["name"][:30])
            lines.append(f"• <b>{html.escape(r['symbol'])}</b> {name}" + (f" — {when}" if when else ""))
        lines.append("")
    if not any(rows for _, rows in days):
        lines.append("השבוע לא מתוכננים דוחות של חברות גדולות.")
    return "\n".join(lines).strip()


def day_rows(finnhub: Any, universe: Any) -> Callable[[date], list[dict[str, Any]]]:
    """fetch(day): the day's reports by companies of our universe, [{"symbol", "name", "cap", "when"}]."""
    ours = {str(s).split(":")[-1]: (name if isinstance(name, str) else "", float(cap)) for s, name, cap in
            zip(universe["symbol"], universe["description"], universe["market_cap"]) if cap == cap}

    def fetch(day: date) -> list[dict[str, Any]]:
        return [{"symbol": r["ticker"], "name": ours[r["ticker"]][0], "cap": ours[r["ticker"]][1], "when": r["when"]}
                for r in finnhub.reports(day) if r["ticker"] in ours]

    return fetch


def run(*, now: datetime, record_path: Path, send: Callable[[str], None],
        fetch: Callable[[date], list[dict[str, Any]]], force: bool = False) -> dict[str, Any]:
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
