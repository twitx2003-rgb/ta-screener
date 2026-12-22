"""The change of source, one careful night at a time.

While `prices.source` is "auto" and TradingView still feeds the bot, every nightly run also
fetches the last sessions from our own source and compares them with the bars TradingView just
gave (`compare`); nothing of it is sent. After `prices.good_nights` good nights in a row, of
different sessions, `data/prices.json` says "market", and from the next run on
`run.make_tradingview` hands out our client instead (`active`). The first nightly run after
that fetches every stock's whole history from the new source, so no series mixes two sources
and the holes TradingView's quota left are closed.

The way back: `prices.source: "tradingview"` in config.yaml.

A good night: at least `MIN_COVERAGE` of the stocks answered; at least `MIN_SAME` of the
compared days have open, high, low and close within `TOLERANCE_PCT`, and `MIN_SAME_CLOSE` the
close; the volumes' middle ratio is inside `VOLUME_RATIO` (a source that sees one exchange only
would show a few percent of the market's volume); the patterns found on a sample of stocks
agree (`MIN_SAME_PATTERNS`); and the source is Alpaca, not its backup: Yahoo has no pre-market
volume, which the pre-market report needs.
"""
from __future__ import annotations

import json
import logging
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from ..store import Store, _write_json
from .sources import Source, WithBackup, ny_day

log = logging.getLogger(__name__)

SESSIONS = 8                    # the last sessions compared
TOLERANCE_PCT = 0.05            # the nightly update's own tolerance (bars.overlap_tolerance_pct)
MIN_COVERAGE, MIN_SAME, MIN_SAME_CLOSE, MIN_SAME_PATTERNS = 0.98, 0.93, 0.98, 0.90
VOLUME_RATIO = (0.90, 1.15)
SAMPLE = 40                     # stocks whose patterns are compared
KEEP_NIGHTS = 30


def path(root: Path) -> Path:
    return Path(root) / "prices.json"


def read(root: Path) -> dict[str, Any]:
    p = path(root)
    try:
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def active(setting: str, root: Path) -> str:
    """"market" or "tradingview": who feeds the bot now."""
    if setting != "auto":
        return setting
    return "market" if read(root).get("active") == "market" else "tradingview"


def compare(stored: dict[str, pd.DataFrame], fresh: dict[str, list[dict]]) -> dict[str, Any]:
    """`stored`: symbol -> TradingView's bars; `fresh`: ticker -> our source's daily bars."""
    days = same = same_close = answered = 0
    ratios = []
    for symbol, frame in stored.items():
        ours = {ny_day(b["t"]): b for b in fresh.get(symbol.split(":")[-1]) or []}
        tail = frame.tail(SESSIONS)
        both = [(row, ours[row.timestamp.date()]) for row in tail.itertuples() if row.timestamp.date() in ours]
        if not both or both[-1][0].timestamp != tail["timestamp"].iloc[-1]:
            continue                                     # the newest session itself is missing
        answered += 1
        for row, bar in both:
            off = {k: abs(bar[k[0]] - getattr(row, k)) / getattr(row, k) * 100
                   for k in ("open", "high", "low", "close")}
            days += 1
            same += max(off.values()) <= TOLERANCE_PCT
            same_close += off["close"] <= TOLERANCE_PCT
            if row.volume > 0:
                ratios.append(bar["v"] / row.volume)
    share = lambda n: round(n / days, 4) if days else 0.0  # noqa: E731
    return {"stocks": len(stored), "coverage": round(answered / len(stored), 4) if stored else 0.0,
            "days": days, "same": share(same), "same_close": share(same_close),
            "volume_ratio": round(statistics.median(ratios), 3) if ratios else 0.0}


def pattern_agreement(symbols: list[str], bars_of: Callable[[str], pd.DataFrame | None],
                      fresh: dict[str, list[dict]], detect: Callable[[pd.DataFrame, str], set]) -> float | None:
    """The share of (stock, pattern) pairs found on both, over those found on either: the same
    days of the same stocks, once on TradingView's bars and once on ours."""
    from ..tv.data import bars_frame

    both = either = 0
    for symbol in symbols:
        old, new = bars_of(symbol), fresh.get(symbol.split(":")[-1]) or []
        if old is None or not new:
            continue
        new = bars_frame({"bars": new}, symbol)
        common = set(old["timestamp"].dt.date) & set(new["timestamp"].dt.date)
        a, b = (detect(f[f["timestamp"].dt.date.isin(common)].reset_index(drop=True), symbol) for f in (old, new))
        both, either = both + len(a & b), either + len(a | b)
    return round(both / either, 4) if either else None


def good(report: dict[str, Any]) -> bool:
    patterns = report.get("same_patterns")
    return (report["source"] == "alpaca" and report["coverage"] >= MIN_COVERAGE and report["same"] >= MIN_SAME
            and report["same_close"] >= MIN_SAME_CLOSE
            and VOLUME_RATIO[0] <= report["volume_ratio"] <= VOLUME_RATIO[1]
            and (patterns is None or patterns >= MIN_SAME_PATTERNS))


def measure(store: Store, source: Source, symbols: list[str], session: date,
            detect: Callable[[pd.DataFrame, str], set]) -> dict[str, Any] | None:
    """The comparison itself; None when no stored bars reach `session`. Counts and shares only."""
    stored = {}
    for symbol in symbols:
        frame = store.read_bars(symbol)
        if frame is not None and len(frame) and frame["timestamp"].iloc[-1].date() == session:
            stored[symbol] = frame
    if not stored:
        return None
    fresh = source.daily([s.split(":")[-1] for s in stored], session - timedelta(days=16), session)
    report = {"session": session.isoformat(), **compare(stored, fresh)}
    sample = sorted(stored)[:: max(1, len(stored) // SAMPLE)][:SAMPLE]
    long = source.daily([s.split(":")[-1] for s in sample], session - timedelta(days=900), session)
    report["same_patterns"] = pattern_agreement(sample, stored.get, long, detect)
    backup = isinstance(source, WithBackup) and source.used_backup
    report["source"] = source.second.name if backup else source.name
    report["good"] = good(report)
    return report


def switch(root: Path, now: datetime | None = None, **more: Any) -> None:
    """From the next run on the bot's own sources feed it; its first bars run fetches it all."""
    _write_json(path(root), {**read(root), **more, "active": "market", "refetch": True,
                             "since": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")})


def night(store: Store, source: Source, symbols: list[str], session: date, *, good_nights: int,
          detect: Callable[[pd.DataFrame, str], set], now: datetime | None = None) -> dict[str, Any]:
    """One night's comparison, recorded; may switch the source for the next run. Counts and
    shares only: the summary goes to the public log."""
    state = read(store.root)
    if state.get("active") == "market":
        return {"status": "switched", "since": state.get("since")}
    if any(n.get("session") == session.isoformat() for n in state.get("nights") or []):
        return {"status": "compared already"}
    report = measure(store, source, symbols, session, detect)
    if report is None:
        return {"status": "no bars of the session"}
    nights = ([*(state.get("nights") or []), report])[-KEEP_NIGHTS:]
    _write_json(path(store.root), {**state, "active": "tradingview", "nights": nights})
    row = 0
    for one in reversed(nights):
        if not one.get("good"):
            break
        row += 1
    if row >= good_nights:
        switch(store.root, now)
    return {"status": "switched" if row >= good_nights else "compared", **report, "good_in_a_row": row}


def lists_imported(root: Path) -> None:
    _write_json(path(root), {**read(root), "lists_pending": False})


def refetch_due(root: Path) -> bool:
    return bool(read(root).get("refetch"))


def refetch(root: Path) -> None:
    _write_json(path(root), {**read(root), "refetch": True})


def refetched(root: Path) -> None:
    _write_json(path(root), {**read(root), "refetch": False})
