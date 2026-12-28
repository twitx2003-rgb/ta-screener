"""Why the live watch hardly ever alerts (owner, 2026-12-28; 3 alerts since 2026-10-29, none in
December). For every saved scan this replays the next session the way `run.ci_live` works: the
forming patterns near their line, today's filters one after another, and which lines the session's
price crossed. Then the same without each filter, and what became of those stocks. It changes
nothing; the owner reads the numbers and chooses.

No look-ahead in who is watched: the scan as saved that evening, the money-flow map computed from
bars up to that evening. Its limits:
- daily bars, not the watch's passes: a crossing is the day's high reaching the alert's price, so a
  few quick ones the watch would have missed are counted, and the 15-minute delay is not;
- the proven patterns come from today's ledger, and the stocks are those still followed;
- entries are at the alert's price. No costs.
"""
from __future__ import annotations

import json
import math
import statistics
from bisect import bisect_right
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from . import flow, opportunities
from .alerts import forming_bullish
from .patterns.rules import load_rules
from .store import Store
from .web.data import ScanView, _prepare

HORIZON = 10
FILTERS = ("pattern", "nearest", "flow", "stretched", "exchange")      # in ci_live's order
# what is tried: the filters that are on. "nearest" is the cap on how many stocks are watched, taken
# before the other filters (one TradingView call held 50): of the 50 nearest few are left at the end
SCENARIOS: dict[str, tuple[str, ...]] = {
    "today": FILTERS,
    "no_cap": ("pattern", "flow", "stretched", "exchange"),
    "no_cap_all_exchanges": ("pattern", "flow", "stretched"),
    "no_cap_all_patterns": ("flow", "stretched", "exchange"),
    "no_cap_no_flow": ("pattern", "stretched", "exchange"),
    "no_cap_stretched_too": ("pattern", "flow", "exchange"),
    "no_cap_strict_flow": ("pattern", "strict", "stretched", "exchange"),
}


@dataclass(frozen=True)
class Job:
    root: str
    days: tuple[date, ...]
    patterns: frozenset[str]
    flow: Any                     # config.FlowSettings
    benchmark: str
    exchanges: tuple[str, ...]
    watch_pct: float
    most: int
    min_above_pct: float
    max_above_pct: float
    min_volume: float
    volume_days: int
    min_cap: float


def outcome(bars: pd.DataFrame, n: int, line: float, entry: float) -> dict[str, Any]:
    """What an alert at `entry` on session `n` was followed by."""
    close = bars["close"].to_numpy(float)
    out: dict[str, Any] = {"fell_back": bool(close[n] < line)}          # the day ended under the line
    done = n + HORIZON < len(close)
    out["ret"] = float((close[n + HORIZON] / entry - 1) * 100) if done else None
    out["under_line"] = bool((close[n:n + HORIZON + 1] < line).any()) if done else None
    return out


def crossing(bars: pd.DataFrame, n: int, line: float, min_above_pct: float, max_above_pct: float) -> float | None:
    """The price of the alert when session `n` crossed the line, or None. A session that opened too
    far over the line alerts only if it came back to it, as the watch does."""
    first, last = line * (1 + min_above_pct / 100), line * (1 + max_above_pct / 100)
    opened, high, low = (float(bars[k].iloc[n]) for k in ("open", "high", "low"))
    if high < first or (opened > last and low > last):
        return None
    return min(max(opened, first), last)


def _days(job: Job) -> list[dict[str, Any]]:
    store, rules, cache = Store(Path(job.root)), load_rules(), {}

    def bars_of(symbol: str) -> tuple[pd.DataFrame | None, list[date]]:
        if symbol not in cache:
            bars = store.read_bars(symbol)
            cache[symbol] = (bars, [] if bars is None else list(bars["timestamp"].dt.date))
        return cache[symbol]

    def until(symbol: str, day: date) -> pd.DataFrame | None:
        bars, dates = bars_of(symbol)
        return None if bars is None else bars.iloc[:bisect_right(dates, day)]

    return [_one_day(job, store, rules, day, bars_of, until) for day in job.days]


def _one_day(job: Job, store: Store, rules, day: date, bars_of, until) -> dict[str, Any]:
    indicators, patterns, _ = store.read_scan(day)
    stocks, detections = _prepare(indicators, patterns, rules, day)
    # the population of today's rules (earlier scans also held smaller, thinly traded stocks)
    volume = {s: float(b["volume"].iloc[-job.volume_days:].mean()) for s in stocks["symbol"]
              if (b := until(s, day)) is not None and len(b)}
    keep = [volume.get(s, 0) >= job.min_volume and float(c or 0) >= job.min_cap
            for s, c in zip(stocks["symbol"], stocks["market_cap"])]
    stocks = stocks[keep].reset_index(drop=True)
    view = ScanView(day, {}, stocks, detections[detections["symbol"].isin(stocks["symbol"])])
    snap = flow.snapshot(stocks, lambda s: until(s, day), until(job.benchmark, day), job.flow, day)
    allowed, strict = flow.wide(snap), set(flow.passing(snap) or ())
    near = [x for x in forming_bullish(view) if x["gap_pct"] <= job.watch_pct]
    nearest = set(list(dict.fromkeys(x["symbol"] for x in near if x["pattern"] in job.patterns))[:job.most])

    def next_session(symbol: str) -> int | None:
        bars, dates = bars_of(symbol)
        n = bisect_right(dates, day)
        return n if bars is not None and 0 < n < len(dates) and dates[n - 1] == day else None

    _, market_days = bars_of(job.benchmark)
    at = bisect_right(market_days, day)
    session = market_days[at] if at < len(market_days) else None
    average = []                                  # every stock from that session's open, ten sessions on
    for symbol in stocks["symbol"]:
        n, bars = next_session(symbol), bars_of(symbol)[0]
        if n is not None and n + HORIZON < len(bars):
            average.append((float(bars["close"].iloc[n + HORIZON]) / float(bars["open"].iloc[n]) - 1) * 100)
    rows, stretched = [], {}
    for x in near:
        symbol, n = x["symbol"], next_session(x["symbol"])
        bars, dates = bars_of(symbol)
        if n is None or dates[n] != session:
            continue
        if symbol not in stretched:
            stretched[symbol] = opportunities.stretched(until(symbol, day), job.flow)
        line = x["line"] * float(bars["close"].iloc[n - 1]) / x["close"]              # a split since then
        entry = crossing(bars, n, line, job.min_above_pct, job.max_above_pct)
        rows.append({"symbol": symbol, "pattern": x["pattern"],
                     "ok": {"pattern": x["pattern"] in job.patterns, "nearest": symbol in nearest,
                            "flow": symbol in (allowed or ()), "strict": symbol in strict,
                            "stretched": not stretched[symbol],
                            "exchange": not job.exchanges or symbol.split(":")[0] in job.exchanges},
                     "crossed": entry is not None,
                     **(outcome(bars, n, line, entry) if entry is not None else {})})
    return {"day": day, "session": session, "rows": rows,
            "average": statistics.fmean(average) if average else None}


def alerts_of(day: dict[str, Any], on: tuple[str, ...], per_pattern: int) -> list[dict[str, Any]]:
    """The session's alerts with the filters `on`: a stock once, `per_pattern` of one pattern."""
    per: Counter = Counter()
    seen, out = set(), []
    for row in day["rows"]:
        if row["crossed"] and all(row["ok"][f] for f in on) and row["symbol"] not in seen \
                and per[row["pattern"]] < per_pattern:
            seen.add(row["symbol"])
            per[row["pattern"]] += 1
            out.append({**row, "session": day["session"], "average": day["average"]})
    return out


def summarise(days: list[dict[str, Any]], per_pattern: int) -> dict[str, Any]:
    days = [d for d in days if d["session"] is not None]
    if not days:
        return {"sessions": 0}
    funnel, left = {}, []
    funnel["near"] = sum(len({r["symbol"] for r in d["rows"]}) for d in days)
    for name in FILTERS:
        left.append(name)
        funnel[name] = sum(len({r["symbol"] for r in d["rows"] if all(r["ok"][f] for f in left)}) for d in days)
    out: dict[str, Any] = {"sessions": len(days), "from": min(d["session"] for d in days).isoformat(),
                           "to": max(d["session"] for d in days).isoformat(),
                           "stocks_a_day": {k: round(v / len(days), 1) for k, v in funnel.items()}, "scenarios": {}}
    for name, on in SCENARIOS.items():
        got = [a for d in days for a in alerts_of(d, on, per_pattern)]
        done = [a for a in got if a["ret"] is not None and a["average"] is not None]
        over = [a["ret"] - a["average"] for a in done]
        out["scenarios"][name] = {
            "alerts": len(got), "sessions_with": len({a["session"] for a in got}),
            "by_month": dict(sorted(Counter(f"{a['session']:%Y-%m}" for a in got).items())),
            "fell_back_same_day": sum(a["fell_back"] for a in got), "measured": len(done),
            "up_after_10": sum(a["ret"] > 0 for a in done), "beat_average_stock": sum(x > 0 for x in over),
            "closed_under_line_in_10": sum(a["under_line"] for a in done),
            "ret10_avg": round(statistics.fmean(a["ret"] for a in done), 2) if done else None,
            "ret10_median": round(statistics.median(a["ret"] for a in done), 2) if done else None,
            "over_average_stock": round(statistics.fmean(over), 2) if over else None}
    return out


def run(settings, patterns: set[str], workers: int = 4) -> dict[str, Any]:
    cfg, uni = settings.alerts, settings.universe
    job = Job(root=str(settings.data_dir), days=(), patterns=frozenset(patterns), flow=settings.flow,
              benchmark=settings.flow.benchmark, exchanges=tuple(uni.pick_exchanges), watch_pct=cfg.watch_pct,
              most=cfg.live_max_symbols, min_above_pct=cfg.live_min_above_pct, max_above_pct=cfg.max_above_pct,
              min_volume=uni.min_avg_volume, volume_days=uni.avg_volume_days, min_cap=uni.min_market_cap)
    days = Store(settings.data_dir).scan_days()
    parts = [replace(job, days=tuple(days[k::workers])) for k in range(workers) if days[k::workers]]
    if len(parts) <= 1:
        got = [d for part in parts for d in _days(part)]
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            got = [d for part in pool.map(_days, parts) for d in part]
    return summarise(sorted(got, key=lambda d: d["day"]), cfg.live_per_pattern)


# ------------------------------------------------------------------ what is told
NAMES = {"today": "כמו היום", "no_cap": "בלי ההגבלה ל-50 הקרובות", "no_cap_all_exchanges": "וגם כל הבורסות",
         "no_cap_all_patterns": "וגם כל התבניות", "no_cap_no_flow": "ובלי מסנן זרימת הכסף",
         "no_cap_stretched_too": "וגם מניות מתוחות", "no_cap_strict_flow": "ועם זרימת כסף מחמירה"}
AVERAGES = ("ret10_avg", "ret10_median", "over_average_stock")


def public(report: dict[str, Any]) -> dict[str, Any]:
    """For the public log: counts and dates, no returns."""
    return {**report, "scenarios": {name: {k: v for k, v in s.items() if k not in AVERAGES}
                                    for name, s in (report.get("scenarios") or {}).items()}}


def _signed(value: float | None) -> str:
    return "אין" if value is None or not math.isfinite(value) else f"{value:+.1f}%"


def message(report: dict[str, Any]) -> str:
    """The owner's message in the app (HTML)."""
    if not report.get("sessions"):
        return "<b>בדיקת ההתראות החיות</b>\nאין עדיין סריקות שמורות לבדיקה."
    lines = ["<b>בדיקת ההתראות החיות: מה חוסם אותן</b>",
             f"{report['sessions']} ימי מסחר, מ-{report['from'][8:]}.{report['from'][5:7]} עד {report['to'][8:]}.{report['to'][5:7]}."]
    for name, s in report["scenarios"].items():
        part = f"\n<b>{NAMES[name]}</b>\n• התראות: {s['alerts']}, ב-{s['sessions_with']} ימים"
        if s["measured"]:
            part += (f"\n• עלו אחרי 10 ימי מסחר: {s['up_after_10']} מתוך {s['measured']}"
                     f"\n• תשואה ממוצעת: {_signed(s['ret10_avg'])}, מול המניה הממוצעת: {_signed(s['over_average_stock'])}"
                     f"\n• נסגרו חזרה מתחת לקו: {s['closed_under_line_in_10']} מתוך {s['measured']}")
        lines.append(part)
    lines.append("\nזו בדיקה על העבר, בלי עמלות. שום מסנן לא שונה. לא ייעוץ השקעות.")
    return "\n".join(lines)


def save(root: Path, report: dict[str, Any]) -> None:
    path = root / "live_study.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
