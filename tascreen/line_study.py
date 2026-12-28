"""Does it earn? (owner, 2026-12-28: "prove that the method makes money", and "check what happened to
the stocks you sent"). Three questions, answered from what is saved, changing nothing:

1. `sent`: everything that was sent, month by month and kind by kind, against the S&P 500 over the
   same days: from the open after the message to the exit, the target, or 20 sessions on
   (tascreen/followup.py's own rules).
2. `nights`: how many of the followed stocks reached their exit or target on each of the last
   sessions. The follow-up said "none" on its first three evenings; here every step is counted, so
   a mistake would show: how many had levels, how many ended before, how many were sent again since.
3. `line`: the owner's rule of 2026-12-27, "exactly at the breakout line, not stretched", on every
   bullish breakout in the outcome ledger (no look-ahead): bought at the open after a close at most
   2% over the line against 2-5% and more than 5% over it, and stretched against not, 20 sessions
   on, against the average followed stock from the same open.

Its limits: the stocks are those followed today, which did well enough to be here (the average
stock carries the same luck, so the difference is fairer than the return); the money-flow filter is
not applied to the past breakouts; no costs.
"""
from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from . import followup
from .indicators import atr as atr_series
from .store import Store

SESSIONS_BACK = 90            # how far back what was sent is read
NIGHTS = 8
HORIZON = 20
SINCE = date(2026, 2, 1)      # the earlier study: the opportunities made nothing from about here
GAPS = (("line", 2.0), ("near", 5.0), ("far", math.inf))       # % over the line, at most


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 2) if values else None


# ------------------------------------------------------------------ 1. what was sent
def sent_by_month(items: list[dict[str, Any]], benchmark: pd.DataFrame | None) -> dict[str, dict[str, Any]]:
    months: dict[str, list] = defaultdict(list)
    for x in items:
        months[x["day"][:7]].append(x)
    out = {m: followup.results(part, benchmark) for m, part in sorted(months.items())}
    if items:
        out["all"] = followup.results(items, benchmark)
    return out


# ------------------------------------------------------------------ 2. the follow-up's nights
def nights(sent: list[dict[str, Any]], days: list[date], bars_of: Callable[[str], Any]) -> list[dict[str, Any]]:
    """What the evening's notice had to say on each of `days` (counts only)."""
    out = []
    for target in days:
        window = set(d.isoformat() for d in followup.sessions_until(target, followup.WINDOW + 1)[:-1])
        due = [x for x in sent if x["day"] in window]
        items = [got for x in due if (got := followup.follow(x, bars_of(x["symbol"]), target)) is not None]
        tonight = {x["symbol"] for x in sent if x["day"] == target.isoformat()}
        newest = followup.newest(items)
        ended = [x for x in newest if x["event"] and x["end"] == target]
        out.append({"day": target.isoformat(), "sent": len(due), "followed": len(items),
                    "with_exit": sum("exit" in x for x in items), "with_target": sum("target" in x for x in items),
                    "stocks": len(newest), "ended_before": sum(bool(x["event"]) and x["end"] < target for x in newest),
                    "ended_any_sending": sum(bool(x["event"]) and x["end"] == target for x in items),
                    "exits": sum(x["event"] == "exit" for x in ended), "targets": sum(x["event"] == "target" for x in ended),
                    "sent_again": sum(x["symbol"] in tonight for x in ended)})
    return out


# ------------------------------------------------------------------ 3. the line rule
def average_stock(store: Store, symbols: list[str], bars_of: Callable[[str], Any]) -> dict[date, float]:
    """day -> the average followed stock from that session's open, HORIZON sessions on, %."""
    total, count = defaultdict(float), Counter()
    for symbol in symbols:
        bars = bars_of(symbol)
        if bars is None or len(bars) <= HORIZON:
            continue
        opened, close = bars["open"].to_numpy(float), bars["close"].to_numpy(float)
        for day, r in zip(bars["timestamp"].dt.date, (close[HORIZON:] / opened[:-HORIZON] - 1) * 100):
            if math.isfinite(r):
                total[day] += r
                count[day] += 1
    return {d: float(total[d]) / n for d, n in count.items() if n >= 20}


def breakouts(ledger: pd.DataFrame, bars_of: Callable[[str], Any], average: dict[date, float], *, skip: set[str],
              max_over_50_atr: float, min_volume: float, volume_days: int) -> list[dict[str, Any]]:
    """Every bullish breakout measured: {"day", "gap", "stretched", "ret", "over", "outcome"}."""
    out = []
    rows = ledger[(ledger["direction"] == "bullish") & ~ledger["pattern"].isin(skip)]
    for symbol, part in rows.groupby("symbol"):
        bars = bars_of(symbol)
        if bars is None or len(bars) < 60:
            continue
        at = {d: i for i, d in enumerate(bars["timestamp"].dt.date)}
        opened, close, volume = (bars[k].to_numpy(float) for k in ("open", "close", "volume"))
        atr, mean50 = atr_series(bars, 14).to_numpy(float), pd.Series(close).rolling(50).mean().to_numpy(float)
        days, seen = list(at), set()
        for r in part.to_dict("records"):
            i = at.get(date.fromisoformat(str(r["breakout_day"])[:10]))
            line, closed = float(r["breakout_price"]), float(r["breakout_close"])
            if i is None or i in seen or i < 50 or i + 1 + HORIZON >= len(close) or not (line > 0 and math.isfinite(closed)):
                continue
            if np.mean(volume[max(0, i + 1 - volume_days):i + 1]) < min_volume or days[i + 1] not in average or not atr[i] > 0:
                continue
            seen.add(i)                                    # two patterns of one stock on one day: one trade
            ret = float((close[i + 1 + HORIZON] / opened[i + 1] - 1) * 100)
            out.append({"day": days[i], "gap": (closed / line - 1) * 100, "stretched": bool((close[i] - mean50[i]) / atr[i] > max_over_50_atr),
                        "ret": ret, "over": ret - average[days[i + 1]], "outcome": r["outcome"]})
    return out


def table(found: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The groups: at the line and not stretched (the rule), and the ones it leaves out."""
    def group(x: dict[str, Any]) -> str:
        if x["stretched"]:
            return "stretched"
        return next(name for name, most in GAPS if x["gap"] <= most)

    parts: dict[str, list] = {name: [] for name in ("line", "near", "far", "stretched")}
    for x in found:
        parts[group(x)].append(x)
    out = {}
    for name, part in parts.items():
        decided = [x for x in part if x["outcome"] in ("target", "failed")]
        out[name] = {"n": len(part), "beat_average": sum(x["over"] > 0 for x in part), "decided": len(decided),
                     "target": sum(x["outcome"] == "target" for x in decided), "ret": _mean([x["ret"] for x in part]),
                     "median": round(statistics.median(x["ret"] for x in part), 2) if part else None, "over": _mean([x["over"] for x in part])}
    return out


# ------------------------------------------------------------------ the run, and what is told
def run(settings) -> dict[str, Any]:
    store, cache = Store(settings.data_dir), {}

    def bars_of(symbol: str) -> pd.DataFrame | None:
        if symbol not in cache:
            cache[symbol] = store.read_bars(symbol)
        return cache[symbol]

    benchmark = bars_of(settings.flow.benchmark)
    if benchmark is None or benchmark.empty:
        return {"status": "no benchmark"}
    target = benchmark["timestamp"].iloc[-1].date()
    days = followup.sessions_until(target, SESSIONS_BACK)
    sent = followup.sent(store, days)
    items = [got for x in sent if (got := followup.follow(x, bars_of(x["symbol"]), target)) is not None]
    out: dict[str, Any] = {"status": "ok", "until": target.isoformat(), "messages": len(sent), "measured": len(items),
                           "sent": sent_by_month(items, benchmark), "nights": nights(sent, days[-NIGHTS:], bars_of)}
    found, ledger = store.latest_universe(), store.read_ledger()
    if found is not None and ledger is not None and not ledger.empty:
        average = average_stock(store, list(found[1]["symbol"]), bars_of)
        rows = breakouts(ledger, bars_of, average, skip=set(settings.alerts.skip_patterns), min_volume=settings.universe.min_avg_volume,
                         max_over_50_atr=settings.flow.opp_max_over_50_atr, volume_days=settings.universe.avg_volume_days)
        if rows:
            out["line"] = {"from": min(x["day"] for x in rows).isoformat(), "all": table(rows),
                           "recent": table([x for x in rows if x["day"] >= SINCE])}
    return out


COUNTS = ("n", "up", "target", "exit", "beat_average", "decided")


def public(report: dict[str, Any]) -> dict[str, Any]:
    """For the public log: counts and dates, no returns."""
    counts = lambda rows: {k: {c: v for c, v in r.items() if c in COUNTS} for k, r in rows.items()}  # noqa: E731
    out = {**report, "sent": {m: counts(rows) for m, rows in (report.get("sent") or {}).items()}}
    if "line" in report:
        out["line"] = {"from": report["line"]["from"], "all": counts(report["line"]["all"]), "recent": counts(report["line"]["recent"])}
    return out


NAMES = {"line": "עד 2% מעל הקו, לא מתוחה (הכלל שלך)", "near": "2%-5% מעל הקו", "far": "יותר מ-5% מעל הקו", "stretched": "מתוחה"}


def _signed(x: float | None) -> str:
    return "אין" if x is None else f"{x:+.1f}%"


def message(report: dict[str, Any]) -> str:
    """The owner's message in the app (HTML)."""
    if report.get("status") != "ok":
        return "<b>האם השיטה מרוויחה</b>\nאין עדיין נתונים לבדיקה."
    lines = ["<b>האם השיטה מרוויחה: בדיקה על העבר</b>", "\n<b>מה ששלחנו, מול מדד S&amp;P 500 באותם ימים</b>"]
    for month, rows in report["sent"].items():
        if rows:
            lines.append("<b>בסך הכול</b>" if month == "all" else f"<b>{month[5:]}/{month[:4]}</b>")
            lines += [f"• {followup.KINDS_HE[k]}: {r['n']} מניות, {_signed(r['pct'])} בממוצע, המדד {_signed(r['market'])}" for k, r in rows.items()]
    for key, head in (("all", f"הפריצות מאז {report['line']['from'][:7]}" if "line" in report else ""), ("recent", "רק מפברואר 2026")):
        if "line" in report:
            lines.append(f"\n<b>קו הפריצה, {head}: 20 ימי מסחר אחרי הקנייה</b>")
            lines += [f"• {NAMES[k]}: {r['n']} פריצות, {_signed(r['ret'])} בממוצע, מול המניה הממוצעת {_signed(r['over'])}"
                      for k, r in report["line"][key].items() if r["n"]]
    lines.append("\nבלי עמלות, ובלי מסנן זרימת הכסף על הפריצות מהעבר. תוצאות העבר לא מבטיחות כלום. לא ייעוץ השקעות.")
    return "\n".join(lines)


def save(root: Path, report: dict[str, Any]) -> None:
    (Path(root) / "line_study.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
