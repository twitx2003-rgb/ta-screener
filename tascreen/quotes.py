"""Crossings: a chart pattern still forming whose breakout level for the next session
(`trigger_up` / `trigger_down`, computed by the scan) a live price has passed.

A price in the session is not a close. Patterns are confirmed only by a session's close, in
the nightly scan; a crossing is told as not final until then (run.py --ci-live).
"""
from __future__ import annotations

import math
from datetime import date
from functools import lru_cache

import pandas as pd

from .market_hours import next_sessions


@lru_cache(maxsize=512)
def _next_session(day: date) -> date:
    return next_sessions(day, 1)[0]


def crossings(stocks: pd.DataFrame, detections: pd.DataFrame, prices: dict[str, float],
              quote_session: date) -> pd.DataFrame:
    """Forming chart patterns whose next-session breakout level the live price has passed.

    Only stocks whose last bar is the session right before `quote_session` count:
    the trigger levels were computed for exactly that next session."""
    columns = ["symbol", "pattern", "direction", "level", "price"]
    if detections.empty or "trigger_up" not in detections.columns:
        return pd.DataFrame(columns=columns)
    last = dict(zip(stocks["symbol"], stocks["last_date"]))
    forming = detections.loc[(detections["status"] == "forming") & (detections["family"] == "chart")]
    rows = []
    for d in forming.itertuples(index=False):
        price = prices.get(d.symbol)
        last_day = last.get(d.symbol)
        if price is None or not math.isfinite(price) or not last_day:
            continue
        if _next_session(date.fromisoformat(last_day)) != quote_session:
            continue
        if math.isfinite(d.trigger_up) and price > d.trigger_up:
            rows.append((d.symbol, d.pattern, "bullish", d.trigger_up, price))
        elif math.isfinite(d.trigger_down) and price < d.trigger_down:
            rows.append((d.symbol, d.pattern, "bearish", d.trigger_down, price))
    return pd.DataFrame(rows, columns=columns)
