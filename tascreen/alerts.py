"""Telegram alerts on bullish chart-pattern breakouts (owner's request, 2026-09-24).

- After the close (`run.py --ci-tick`, once per session): the day's confirmed bullish
  breakouts, strongest first (the breakout day's relative volume, then how often the
  pattern reached its target in our own outcome ledger), and the patterns on the verge
  of one; the strongest few get a full analysis (analyst.yml, started through GitHub's
  API; they count toward the analyses' daily limit).
- During the session (`run.py --ci-live`): a live price crossing a forming pattern's
  breakout line; not final until the close.

Every level is the scan's. A target is the book's measure rule, never a forecast. What
was sent is recorded per session (data/alerts/<session>.json), so nothing is sent twice.
Bullish chart patterns only: no candle signals.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import math
import time
import urllib.parse
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pandas as pd

from .config import AlertsSettings
from .errors import ProviderError
from .fields import pick
from .hebrew import NY_TIME, count_he
from .market_hours import session_bounds
from .outcomes import FINAL
from .patterns.levels import invalidation
from .quotes import crossings
from .store import Store, _write_json
from .tv.data import NEWS_TOOL, OHLCV_TOOL, fetch_in_session
from .web.data import ScanView, detection_record

log = logging.getLogger(__name__)

MESSAGE_LIMIT = 4000                   # Telegram allows 4096; room for the escaping
VERGE_SHOWN = 30
DISCLAIMER = ("לא ייעוץ השקעות. היעד מחושב לפי כלל המדידה של התבנית (בדרך כלל גובה התבנית "
              "מעל קו הפריצה), והוא לא תחזית. סגירה מתחת לרמת הביטול מבטלת את התבנית.")


# ------------------------------------------------------------------ what was sent
def sent_path(store: Store, session: date) -> Path:
    return store.root / "alerts" / f"{session.isoformat()}.json"


def read_sent(store: Store, session: date) -> dict[str, Any]:
    path = sent_path(store, session)
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}


def write_sent(store: Store, session: date, data: dict[str, Any]) -> None:
    _write_json(sent_path(store, session), data)


# ------------------------------------------------------------------ the day's lists
def hit_rates(ledger: pd.DataFrame | None, min_cases: int) -> dict[str, float]:
    """Pattern -> % of its decided breakouts that reached the target (all sources), only
    for patterns with at least `min_cases` decided."""
    if ledger is None or ledger.empty:
        return {}
    out = {}
    for pattern, group in ledger.groupby("pattern"):
        decided = int(group["outcome"].isin(FINAL).sum())
        if decided >= min_cases and group["target"].notna().any():   # no target, no rate
            out[str(pattern)] = round(float((group["outcome"] == "target").sum()) / decided * 100, 1)
    return out


def proven_patterns(ledger: pd.DataFrame | None, min_cases: int, min_pct: float) -> set[str] | None:
    """The patterns worth an alert (owner, 2026-09-28: fewer breakouts, more meaningful and
    varied; wedges and flags filled the chat): at least `min_pct` of their ended bullish
    breakouts in our ledger reached the target (a failure or an expiry counts against it),
    over at least `min_cases` of them. None (no filter) without a ledger."""
    if ledger is None or ledger.empty or "direction" not in ledger.columns:
        return None
    rows = ledger.loc[(ledger["direction"] == "bullish") & ledger["outcome"].isin(FINAL)]
    out = set()
    for pattern, group in rows.groupby("pattern"):
        if len(group) >= min_cases and group["target"].notna().any() \
                and (group["outcome"] == "target").mean() * 100 >= min_pct:
            out.add(str(pattern))
    return out


def _stocks(view: ScanView) -> dict[str, dict[str, Any]]:
    cols = [c for c in ("symbol", "close", "rel_volume", "last_date") if c in view.stocks.columns]
    return {row["symbol"]: row for row in view.stocks[cols].to_dict("records")}


def _finite(x: Any) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def ran_away(price: Any, line: Any, max_above_pct: float | None) -> bool:
    """Whether a price is already more than `max_above_pct` over its breakout line (owner,
    2026-12-27: "exactly at the breakout line, not stretched"). Without a line or a limit: no."""
    return (max_above_pct is not None and _finite(price) and _finite(line) and float(line) > 0
            and float(price) > float(line) * (1 + max_above_pct / 100))


def bullish_breakouts(view: ScanView, bars_of: Callable[[str], pd.DataFrame | None], rates: dict[str, float],
                      days: int = 1, skip: tuple[str, ...] = (), max_above_pct: float | None = None) -> list[dict[str, Any]]:
    """The confirmed bullish chart-pattern breakouts of the last `days` sessions (1 = the
    scan's session only), strongest first, but the `skip` patterns. An older one counts only
    while the session's close is still above its breakout price (owner, 2026-09-30: a weak week
    left one breakout a day); `sessions_ago` says how old it is. None that closed more than
    `max_above_pct` over its line."""
    d = view.detections
    rows = d.loc[(d["family"] == "chart") & (d["status"] == "breakout") & (d["direction"] == "bullish")
                 & ~d["pattern"].isin(skip)]
    rows = rows.loc[(rows["event_day"] == view.day) if days <= 1 else (rows["age"] < days)]
    stocks = _stocks(view)
    out = []
    for row in rows.to_dict("records"):
        stock = stocks.get(row["symbol"], {})
        ago = 0 if row["event_day"] == view.day else int(row.get("age") or 0)
        if ago and not (_finite(stock.get("close")) and _finite(row["breakout_price"])
                        and float(stock["close"]) > float(row["breakout_price"])):
            continue                            # an older breakout that fell back below its line
        if ran_away(stock.get("close"), row["breakout_price"], max_above_pct):
            continue
        record = detection_record(row)
        out.append({"symbol": row["symbol"], "pattern": row["pattern"], "name": row["name_he"],
                    "breakout": row["breakout_price"], "target": row["target"],
                    "invalidation": invalidation(record, bars_of(row["symbol"])),
                    "close": stock.get("close", math.nan),
                    "rel_volume": stock.get("rel_volume", math.nan),
                    "hit_rate": rates.get(row["pattern"]), "record": record, "sessions_ago": ago})
    out.sort(key=lambda b: (b["sessions_ago"], -(b["rel_volume"] if _finite(b["rel_volume"]) else -1.0),
                            -(b["hit_rate"] if b["hit_rate"] is not None else -1.0), b["symbol"]))
    return out


def forming_bullish(view: ScanView, patterns: set[str] | None = None,
                    skip: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """Forming chart patterns that break out upward (bullish, or either way) whose stock's
    last bar is the scan's session, with the close's distance below the line. Only
    `patterns`, if given, and none of `skip`."""
    d = view.detections
    rows = d.loc[(d["family"] == "chart") & (d["status"] == "forming")
                 & d["direction"].isin(["bullish", "either"]) & ~d["pattern"].isin(skip)]
    if patterns is not None:
        rows = rows.loc[rows["pattern"].isin(patterns)]
    stocks, day = _stocks(view), view.day.isoformat()
    out = []
    for row in rows.to_dict("records"):
        stock = stocks.get(row["symbol"], {})
        close, line = stock.get("close"), row.get("trigger_up")
        if str(stock.get("last_date", ""))[:10] != day or not (_finite(close) and _finite(line)):
            continue
        gap = (float(line) / float(close) - 1) * 100
        if gap > 0:
            out.append({"symbol": row["symbol"], "pattern": row["pattern"], "name": row["name_he"],
                        "line": float(line), "close": float(close), "gap_pct": gap,
                        "target": row.get("target")})
    out.sort(key=lambda v: (v["gap_pct"], v["symbol"]))
    return out


def on_the_verge(view: ScanView, pct: float, skip: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    return [v for v in forming_bullish(view, skip=skip) if v["gap_pct"] <= pct]


def intraday_followup(view: ScanView, live: dict[str, Any]) -> list[dict[str, Any]]:
    """The crossings sent during the session, against the session's close: held (closed
    above the line) or fell back. Held ones first."""
    stocks = _stocks(view)
    d = view.detections
    names = dict(zip(zip(d["symbol"], d["pattern"]), d["name_he"]))
    out = []
    for key, info in live.items():
        symbol, _, pattern = key.partition("|")
        close, line = stocks.get(symbol, {}).get("close"), (info or {}).get("line")
        if _finite(close) and _finite(line):
            out.append({"symbol": symbol, "name": names.get((symbol, pattern), pattern),
                        "line": float(line), "close": float(close), "held": float(close) > float(line)})
    out.sort(key=lambda f: (not f["held"], f["symbol"]))
    return out


# ------------------------------------------------------------------ messages
def _price(x: Any) -> str:
    return f"{float(x):,.2f}" if _finite(x) else "-"


def _day(day: date) -> str:
    return f"{day:%d/%m/%Y}"


CHART_URL = "https://www.tradingview.com/chart/?symbol="
YAHOO_CHART_URL = "https://finance.yahoo.com/chart/"
_own_data = False            # True once the bot runs on its own market data (tascreen/market/)


def use_own_data(on: bool) -> None:
    """Where a ticker in a message leads: Yahoo's chart once TradingView is out (2026-12-22)."""
    global _own_data
    _own_data = on


def list_place() -> str:
    """Where the bot's setups list is, for a message about it."""
    return "של הבוט" if _own_data else "בטריידינגוויו"


def delay_note() -> str:
    """How old the session's prices are. Our own source holds back the latest quarter of an hour."""
    return "המחירים באיחור של כרבע שעה." if _own_data else "מחירי TradingView עשויים להיות מעוכבים."


def _link(symbol: str) -> str:
    """The ticker, linked to its chart (the site was removed, 2026-09-27)."""
    plain = symbol.split(":")[-1]
    url = YAHOO_CHART_URL + urllib.parse.quote(plain.replace(".", "-"), safe="") if _own_data \
        else CHART_URL + urllib.parse.quote(symbol, safe="")
    return f'<a href="{url}">{html.escape(plain)}</a>'


def _pack(blocks: list[str]) -> list[str]:
    """Blocks joined into messages under Telegram's size limit (a block is never split)."""
    messages, current = [], ""
    for block in blocks:
        joined = f"{current}\n\n{block}" if current else block
        if len(joined) > MESSAGE_LIMIT and current:
            messages.append(current)
            joined = block
        current = joined
    return messages + ([current] if current else [])


def breakout_block(n: int, b: dict[str, Any], headline: dict | None = None,
                   limit: int | None = None) -> str:
    """One confirmed breakout's lines (the report's list and each chart's caption). With
    `limit`, the news and then the levels line go before a character is cut."""
    volume = f" · נפח פי {float(b['rel_volume']):.1f} מהממוצע" if _finite(b["rel_volume"]) else ""
    levels = []
    if _finite(b["target"]):
        levels.append(f"יעד {_price(b['target'])} (כלל המדידה)")
    if _finite(b["invalidation"]):
        levels.append(f"ביטול {_price(b['invalidation'])}")
    if b["hit_rate"] is not None and _finite(b["target"]):
        levels.append(f"בעבר {b['hit_rate']:g}% מהפריצות שלה הגיעו ליעד")
    head = (f"{n}. {_link(b['symbol'])} · {html.escape(str(b['name']))}\n"
            f"פריצה {_price(b['breakout'])} · סגירה {_price(b['close'])}{volume}")
    extras = [f"\n{' · '.join(levels)}" if levels else "", f"\n{news_line(headline)}" if headline else ""]
    while limit is not None and len(head + "".join(extras)) > limit and any(extras):
        extras[max(i for i, e in enumerate(extras) if e)] = ""
    return head + "".join(extras)


def evening_messages(day: date, breakouts: list[dict], verge: list[dict], *,
                     verge_pct: float, coverage: tuple[int, int] | None = None,
                     analyses: list[str] | None = None,
                     intraday: list[dict] | None = None,
                     live_summary: dict[str, Any] | None = None,
                     news: dict[str, dict] | None = None) -> list[str]:
    head = f"<b>🚀 פריצות שוריות · {_day(day)}</b>\nאחרי הסגירה, מהחזקה לחלשה (לפי הנפח ביום הפריצה)."
    if coverage and coverage[0] < coverage[1]:
        head += f"\n(נסרקו {coverage[0]:,} מתוך {count_he(coverage[1], 'מניה אחת', 'מניות', sep=True)})"
    blocks = [head]
    if not breakouts:
        blocks.append("אין היום פריצות שוריות מאושרות של תבניות גרף.")
    for n, b in enumerate(breakouts, 1):
        blocks.append(breakout_block(n, b, (news or {}).get(b["symbol"])))
    if analyses:
        blocks.append("📊 ניתוח מלא יגיע בהודעות נפרדות: "
                      + ", ".join(html.escape(s.split(":")[-1]) for s in analyses))
    if intraday:
        lines = ["<b>⚡ הפריצות מהמסחר של היום, בסגירה</b>"]
        for f in intraday:
            mark = "✅ החזיקה מעל הקו" if f["held"] else "❌ חזרה מתחת לקו"
            lines.append(f"{mark}: {_link(f['symbol'])} · {html.escape(str(f['name']))} · "
                         f"קו {_price(f['line'])} · סגירה {_price(f['close'])}")
        blocks.append("\n".join(lines))
    lines = [f"<b>⏳ על סף פריצה</b> (הסגירה עד {verge_pct:g}% מתחת לקו הפריצה)"]
    if not verge:
        lines.append("אין היום.")
    for n, v in enumerate(verge[:VERGE_SHOWN], 1):
        lines.append(f"{n}. {_link(v['symbol'])} · {html.escape(str(v['name']))} · "
                     f"קו {_price(v['line'])} · סגירה {_price(v['close'])} ({v['gap_pct']:.1f}% מתחת)")
    if len(verge) > VERGE_SHOWN:
        lines.append(f"ועוד {len(verge) - VERGE_SHOWN} באתר.")
    blocks.append("\n".join(lines))
    if live_summary and live_summary.get("passes"):
        delay = live_summary.get("data_delay_min")
        blocks.append(f"🔎 מעקב המסחר היום: {count_he(live_summary['passes'], 'סבב אחד', 'סבבים')} · "
                      f"{count_he(live_summary.get('watched', 0), 'מניה אחת', 'מניות')} במעקב · "
                      f"{count_he(live_summary.get('alerts', 0), 'התראה אחת', 'התראות')}"
                      + (f" · עיכוב הנתונים כ-{float(delay):g} דק'" if _finite(delay) else ""))
    blocks.append(f"<i>{html.escape(DISCLAIMER)}</i>")
    return _pack(blocks)


# ------------------------------------------------------------------ the evening report
def evening_report(store: Store, view: ScanView, cfg: AlertsSettings, *, bot: Any, min_cases: int,
                   dispatch: Callable[[str, dict[str, str]], int],
                   can_dispatch: bool, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                   live_summary: dict[str, Any] | None = None,
                   news_of: Callable[[list[str]], dict[str, dict]] | None = None,
                   images: bool = False, to_png: Callable[[str], bytes] | None = None,
                   note: str = "") -> dict[str, Any]:
    """Send the session's report once, then (with `images`) each breakout's pattern chart
    in albums; start the full analyses of the strongest few. Returns counts for the
    public log (no symbols, no prices)."""
    sent = read_sent(store, view.day)
    if sent.get("evening"):
        return {"status": "already sent"}
    breakouts = bullish_breakouts(view, store.read_bars, hit_rates(store.read_ledger(), min_cases),
                                  skip=cfg.skip_patterns, max_above_pct=cfg.max_above_pct)
    verge = on_the_verge(view, cfg.verge_pct, cfg.skip_patterns)
    chosen = [b["symbol"] for b in breakouts[:cfg.top_analyses]] if can_dispatch else []
    summary = view.summary or {}
    coverage = ((int(summary["symbols_scanned"]), int(summary["symbols_in_universe"]))
                if summary.get("symbols_scanned") and summary.get("symbols_in_universe") else None)
    intraday = intraday_followup(view, sent.get("live") or {})
    news = news_of([b["symbol"] for b in breakouts]) if news_of and breakouts else {}
    messages = evening_messages(view.day, breakouts, verge,
                                verge_pct=cfg.verge_pct, coverage=coverage, analyses=chosen,
                                intraday=intraday, live_summary=live_summary, news=news)
    if note:                                        # e.g. the research team could not run
        messages = [f"{html.escape(note)}\n\n{messages[0]}", *messages[1:]]
    for message in messages:
        bot.send(message, html=True)
    photos, no_chart = ([], 0)
    if images and breakouts:
        photos, no_chart = breakout_photos(breakouts, store.read_bars, news,
                                           to_png or default_png)
        try:
            bot.send_album(photos)
        except (ProviderError, OSError) as exc:          # the report itself went out
            import logging
            logging.getLogger(__name__).warning("breakout charts not sent: %s", type(exc).__name__)
            no_chart, photos = no_chart + len(photos), []
    started = [s for s in chosen if dispatch("analyst.yml", {"symbol": s}) == 204]
    if len(started) < len(chosen):
        missed = [s.split(":")[-1] for s in chosen if s not in started]
        bot.send(f"לא הצלחתי להפעיל ניתוח מלא עבור: {', '.join(missed)}")
    write_sent(store, view.day, {**sent, "evening": {
        "sent_at": now().isoformat(timespec="seconds"), "messages": len(messages),
        "breakouts": [b["symbol"] for b in breakouts], "verge": len(verge), "analyses": started}})
    return {"status": "sent", "breakouts": len(breakouts), "verge": len(verge),
            "analyses": len(started), "messages": len(messages),
            "intraday_held": sum(f["held"] for f in intraday), "intraday_fell": sum(not f["held"] for f in intraday),
            "charts": len(photos), "charts_missing": no_chart}


# ------------------------------------------------------------------ during the session
def watch_list(view: ScanView, watch_pct: float, max_symbols: int,
               patterns: set[str] | None = None) -> list[str]:
    """The stocks to price during the session: a forming bullish pattern's line at most
    `watch_pct` above the last close, nearest first, at most `max_symbols` stocks."""
    out: list[str] = []
    for item in forming_bullish(view, patterns):
        if item["gap_pct"] <= watch_pct and item["symbol"] not in out:
            out.append(item["symbol"])
    return out[:max_symbols]


def watch_tiers(view: ScanView, verge_pct: float, watch_pct: float,
                max_symbols: int, patterns: set[str] | None = None) -> tuple[list[str], list[str]]:
    """The watch list split in two: stocks whose nearest line is within `verge_pct`
    (priced every pass) and the rest (priced every few passes: they need a bigger move)."""
    nearest: dict[str, float] = {}
    for item in forming_bullish(view, patterns):
        nearest.setdefault(item["symbol"], item["gap_pct"])      # sorted: the nearest first
    watched = watch_list(view, watch_pct, max_symbols, patterns)
    return ([s for s in watched if nearest[s] <= verge_pct],
            [s for s in watched if nearest[s] > verge_pct])


def bar_age_minutes(payload: dict[str, Any], now: datetime) -> float | None:
    """How old the newest 1-minute bar is: about 1 with real-time data, about 15 or more
    with delayed data. Measures TradingView's delay during the session."""
    bars = pick(payload, ["bars"], context=f"{OHLCV_TOOL} 1-minute bars") or []
    if not bars:
        return None
    opened = datetime.fromtimestamp(int(pick(bars[-1], ["t"], context=OHLCV_TOOL)), timezone.utc)
    return round((now - opened).total_seconds() / 60, 1)


def previous_close(payload: dict[str, Any]) -> float | None:
    """The bar before the newest one's close (with a price of today, the last close)."""
    bars = pick(payload, ["bars"], context=f"{OHLCV_TOOL} last close") or []
    if len(bars) < 2:
        return None
    close = float(pick(bars[-2], ["c"], context=OHLCV_TOOL))
    return close if math.isfinite(close) and close > 0 else None


def live_price(payload: dict[str, Any], session_day: date, market_tz: str) -> float | None:
    """The price in a get-ohlcv answer: the newest bar's close, if that bar is today's
    session (before the open the newest bar is yesterday's: no price)."""
    bars = pick(payload, ["bars"], context=f"{OHLCV_TOOL} live price") or []
    if not bars:
        return None
    last = bars[-1]
    opened = datetime.fromtimestamp(int(pick(last, ["t"], context=OHLCV_TOOL)), timezone.utc)
    if opened.astimezone(ZoneInfo(market_tz)).date() != session_day:
        return None
    price = float(pick(last, ["c"], context=OHLCV_TOOL))
    return price if math.isfinite(price) and price > 0 else None


FALLBACK_SYMBOLS = 10          # a pass whose batch call failed prices this many one by one


async def fetch_live_prices(session: Any, symbols: list[str], session_day: date, market_tz: str, *,
                            concurrency: int = 1, measure_delay: bool = False,
                            batch: bool = True) -> dict[str, Any]:
    """One pass: the watched stocks' prices. Once the session has opened, from batch rows
    (`get-symbol-data-batch`, 50 symbols a call: during the session `close` is the live
    price and close minus `change_abs` the previous close; owner's quota, 2026-10-20: one
    call a stock a pass spent about 1300 of the account's ~1000 calls a day). Stocks the
    batch did not answer, or every stock without `batch`, get one get-ohlcv call (2 daily
    bars) each; when the batch call itself failed, only the first FALLBACK_SYMBOLS (the
    nearest to their lines come first). With `measure_delay`, one more call (the first
    stock's newest 1-minute bar) shows how delayed TradingView's data is."""
    from .bars import batch_rows

    gate = asyncio.Semaphore(concurrency)
    prices: dict[str, float] = {}
    closes: dict[str, float] = {}
    seconds: list[float] = []
    failed = 0
    delay = None
    one_by_one = list(symbols)
    if batch and symbols and datetime.now(timezone.utc) >= session_bounds(session_day, market_tz)[0]:
        started = time.monotonic()
        try:
            rows = await batch_rows(session, list(symbols), ())
        except (ProviderError, OSError, TimeoutError, ValueError) as exc:
            log.info("live batch prices failed: %s", type(exc).__name__)
            one_by_one = list(symbols)[:FALLBACK_SYMBOLS]
            failed += 1
        else:
            seconds.append(time.monotonic() - started)
            for symbol, row in rows.items():
                try:
                    price = float(pick(row, ["close"], context=f"batch {symbol}"))
                    change = float(pick(row, ["change_abs"], context=f"batch {symbol}"))
                except (ProviderError, TypeError, ValueError):
                    continue
                if math.isfinite(price) and price > 0:
                    prices[symbol] = price
                    if math.isfinite(change) and price - change > 0:
                        closes[symbol] = price - change
            one_by_one = [s for s in symbols if s not in prices]
    if measure_delay and symbols:
        try:
            payload = await fetch_in_session(session, OHLCV_TOOL,
                                             {"symbol": symbols[0], "interval": "1", "count": 1})
            delay = bar_age_minutes(payload, datetime.now(timezone.utc))
        except (ProviderError, OSError, TimeoutError, ValueError):
            delay = None

    async def one(symbol: str) -> None:
        nonlocal failed
        async with gate:
            started = time.monotonic()
            try:
                payload = await fetch_in_session(session, OHLCV_TOOL,
                                                 {"symbol": symbol, "interval": "1D", "count": 2})
                price = live_price(payload, session_day, market_tz)
            except (ProviderError, OSError, TimeoutError, ValueError):
                failed += 1
                return
            seconds.append(time.monotonic() - started)
            if price is not None:
                prices[symbol] = price
                close = previous_close(payload)
                if close is not None:
                    closes[symbol] = close

    await asyncio.gather(*(one(s) for s in one_by_one))
    return {"prices": prices, "closes": closes, "seconds": seconds, "failed": failed, "delay_min": delay}


def live_crossings(view: ScanView, prices: dict[str, float], session_day: date,
                   already: dict[str, Any], *, patterns: set[str] | None = None,
                   min_above_pct: float = 0.0, per_pattern: int | None = None,
                   max_above_pct: float | None = None) -> list[dict[str, Any]]:
    """Forming patterns whose breakout line the live price is above, not sent yet today.
    Only `patterns` (None: all); the price at least `min_above_pct` above the line (a touch
    is not a breakout: it is looked at again next pass); at most `per_pattern` of one
    pattern a session, counting `already` (variety), the farthest above the line first. One
    already more than `max_above_pct` over its line is not sent; if it comes back to the line, it is."""
    found = crossings(view.stocks, view.detections, prices, session_day)
    found = found.loc[found["direction"] == "bullish"].reset_index(drop=True)
    found = found.loc[(found["price"] / found["level"]).sort_values(ascending=False, kind="stable").index]
    d = view.detections
    out, seen = [], set(already)
    per = Counter(k.partition("|")[2] for k in already)
    for row in found.itertuples(index=False):
        key = f"{row.symbol}|{row.pattern}"
        if key in seen or (patterns is not None and row.pattern not in patterns):
            continue
        if row.price < row.level * (1 + min_above_pct / 100) or ran_away(row.price, row.level, max_above_pct):
            continue
        if per_pattern is not None and per[row.pattern] >= per_pattern:
            continue
        seen.add(key)
        per[row.pattern] += 1
        match = d.loc[(d["symbol"] == row.symbol) & (d["pattern"] == row.pattern)
                      & (d["status"] == "forming")]
        first = match.iloc[0] if len(match) else None
        out.append({"key": key, "symbol": row.symbol, "pattern": row.pattern,
                    "name": first["name_he"] if first is not None else row.pattern,
                    "line": float(row.level), "price": float(row.price),
                    "target": float(first["target"]) if first is not None and _finite(first["target"]) else math.nan,
                    "record": detection_record(first.to_dict()) if first is not None else None})
    out.sort(key=lambda c: -(c["price"] / c["line"]))
    return out


def watch_started_message(near: int, far: int, cfg: AlertsSettings) -> str:
    """Sent once a session when the live watch starts, so a quiet day is not a doubt."""
    return (f"🔎 <b>המעקב במהלך המסחר התחיל</b>\n"
            f"{count_he(near + far, 'מניה אחת', 'מניות')} במעקב: "
            f"{count_he(near, 'אחת', 'מניות')} עד {cfg.verge_pct:g}% מקו הפריצה "
            f"(כל {count_he(cfg.live_interval_minutes, 'דקה', 'דקות')}), "
            f"{count_he(far, 'אחת רחוקה', 'רחוקות')} יותר "
            f"(כל {count_he(cfg.live_interval_minutes * cfg.far_every, 'דקה', 'דקות')}).\n"
            f"תגיע הודעה רק כשמניה חוצה את קו הפריצה ועדיין קרובה אליו (עד {cfg.max_above_pct:g}% מעליו).")


def live_message(found: list[dict[str, Any]], at: datetime, market_tz: str,
                 news: dict[str, dict] | None = None) -> str:
    head = [f"<b>⚡ פריצה תוך כדי מסחר · {at.astimezone(ZoneInfo(market_tz)):%H:%M} {NY_TIME}</b>",
            f"לא סופי עד הסגירה. {delay_note()}", ""]
    tail = ["", f"<i>{html.escape('לא ייעוץ השקעות. פריצה מאושרת רק בסגירה.')}</i>"]
    items: list[str] = []
    for n, c in enumerate(found, 1):
        above = (c["price"] / c["line"] - 1) * 100
        target = f" · יעד {_price(c['target'])} (כלל המדידה)" if _finite(c["target"]) else ""
        headline = news_line((news or {}).get(c["symbol"]))
        item = (f"{n}. {_link(c['symbol'])} · {html.escape(str(c['name']))} · "
                f"קו {_price(c['line'])} · מחיר {_price(c['price'])} (+{above:.1f}% מעל){target}"
                + (f"\n{headline}" if headline else ""))
        if len("\n".join(head + items + [item] + tail)) > MESSAGE_LIMIT - 40:      # never cut a tag
            items.append(f"ועוד {len(found) - n + 1} באתר.")
            break
        items.append(item)
    return "\n".join(head + items + tail)


# ------------------------------------------------------------------ news
NEWS_MAX_AGE_HOURS = 48
NEWS_MAX_RELATED = 3         # a headline naming many stocks is about something else


def pick_headline(payload: dict[str, Any], symbol: str, now: datetime) -> dict[str, Any] | None:
    """The newest headline about `symbol` itself (it names at most NEWS_MAX_RELATED stocks)
    from the last NEWS_MAX_AGE_HOURS, from a get-news answer; None when there is none.
    Shape (live, 2026-09-25): {data: {headlines: [{title, published (unix), link,
    provider: {name}, relatedSymbols: [{symbol}], urgency, ...}]}}."""
    data = pick(payload, ["data"], context=NEWS_TOOL)
    best = None
    for row in pick(data, ["headlines"], context=NEWS_TOOL) or []:
        related = [pick(r, ["symbol"], context=NEWS_TOOL) for r in (row.get("relatedSymbols") or [])]
        if symbol not in related or len(related) > NEWS_MAX_RELATED:
            continue
        published = datetime.fromtimestamp(int(pick(row, ["published"], context=NEWS_TOOL)), timezone.utc)
        hours = (now - published).total_seconds() / 3600
        if not 0 <= hours <= NEWS_MAX_AGE_HOURS:
            continue
        if best is None or published > best["published"]:
            provider = row.get("provider") or {}
            best = {"title": str(pick(row, ["title"], context=NEWS_TOOL)).strip(), "published": published,
                    "hours": hours, "provider": str(provider.get("name") or "").strip(),
                    "link": str(row.get("link") or "")}
    return best if best and best["title"] else None


async def fetch_news(session: Any, symbols: list[str], now: datetime) -> dict[str, dict[str, Any]]:
    """The headline for each symbol (English: TradingView had none in Hebrew). A failed
    call means no headline, never a failed report."""
    out: dict[str, dict[str, Any]] = {}
    for symbol in dict.fromkeys(symbols):
        try:
            payload = await fetch_in_session(session, NEWS_TOOL, {"symbol": symbol, "lang": "en", "limit": 10})
            headline = pick_headline(payload, symbol, now)
        except (ProviderError, OSError, TimeoutError, ValueError):
            continue
        if headline:
            out[symbol] = headline
    return out


def news_line(headline: dict[str, Any] | None) -> str:
    """One line under an alert: the headline as published (no interpretation), its
    source and age, linked to TradingView's story page."""
    if not headline:
        return ""
    title = headline["title"] if len(headline["title"]) <= 140 else headline["title"][:137] + "..."
    hours = headline["hours"]
    age = "לפני פחות משעה" if hours < 1 else f"לפני {count_he(round(hours), 'שעה', 'שעות', 'שעתיים')}"
    source = f"{headline['provider']}, " if headline["provider"] else ""
    text = html.escape(title)
    if headline["link"].startswith("https://www.tradingview.com/"):
        text = f'<a href="{html.escape(headline["link"])}">{text}</a>'
    return f"📰 {text} ({html.escape(source)}{age})"


# ------------------------------------------------------------------ pattern charts
# The owner's request (2026-09-25): every bullish breakout with a chart of its pattern and
# the breakout marked; the channels' renderer draws exactly that.
BREAKOUT_DRAWINGS = ["pattern_lines", "pivots", "confirm_line", "breakout", "target", "failure", "volume"]
CROSSING_DRAWINGS = ["pattern_lines", "pivots", "confirm_line", "trigger", "volume"]
CAPTION_LIMIT = 1000                  # Telegram's caption limit is 1024


def default_png(svg: str) -> bytes:
    import tempfile

    from .analyst.png import svg_to_png

    with tempfile.TemporaryDirectory(prefix="ta-alert-", ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "chart.svg"
        path.write_text(svg, encoding="utf-8")
        return svg_to_png(path, Path(folder) / "chart.png").read_bytes()


def pattern_chart(bars: pd.DataFrame, record: dict[str, Any], *, live_price: float | None = None,
                  live_bar: dict[str, Any] | None = None) -> str:
    from .chart_svg import render

    drawings = CROSSING_DRAWINGS if live_price is not None else BREAKOUT_DRAWINGS
    symbol = str(record.get("symbol", ""))
    return render(bars, record, drawings, "", seed=f"alert-{symbol}", title=symbol, live_price=live_price,
                  live_bar=live_bar)


def split_today(bars: pd.DataFrame | None, day: date) -> tuple[pd.DataFrame | None, dict[str, Any] | None]:
    """The finished sessions, and the session `day`'s bar so far (None if there is none):
    the live picture draws that bar as the breaking candle, never as a close."""
    if bars is None or bars.empty:
        return bars, None
    today = bars["timestamp"].dt.date == day
    if not today.any():
        return bars, None
    row = bars.loc[today].iloc[-1]
    return (bars.loc[~today].reset_index(drop=True),
            {"open": float(row["open"]), "high": float(row["high"]), "low": float(row["low"]),
             "date": day})


def _photo(bars: pd.DataFrame | None, record: dict | None, caption: str, to_png: Callable[[str], bytes],
           live_price: float | None = None, live_bar: dict | None = None) -> tuple[bytes, str] | None:
    """A chart and its caption; None if it cannot be drawn (the text still goes out)."""
    if bars is None or bars.empty or not record:
        return None
    try:
        return to_png(pattern_chart(bars, record, live_price=live_price, live_bar=live_bar)), caption
    except Exception as exc:                        # a picture is never worth a lost alert
        import logging
        logging.getLogger(__name__).warning("chart for %s failed: %s", record.get("symbol"),
                                            type(exc).__name__)
        return None


def breakout_photos(breakouts: list[dict], bars_of: Callable[[str], pd.DataFrame | None],
                    news: dict[str, dict] | None = None,
                    to_png: Callable[[str], bytes] = default_png) -> tuple[list[tuple[bytes, str]], int]:
    """The confirmed breakouts' charts (strongest first) with their report lines as captions."""
    photos, failed = [], 0
    for n, b in enumerate(breakouts, 1):
        caption = breakout_block(n, b, (news or {}).get(b["symbol"]), limit=CAPTION_LIMIT)
        photo = _photo(bars_of(b["symbol"]), b.get("record"), caption, to_png)
        if photo is None:
            failed += 1
        else:
            photos.append(photo)
    return photos, failed


def crossing_caption(c: dict[str, Any], at: datetime, market_tz: str,
                     headline: dict | None = None) -> str:
    above = (c["price"] / c["line"] - 1) * 100
    target = f" · יעד {_price(c['target'])} (כלל המדידה)" if _finite(c["target"]) else ""
    lines = [f"<b>⚡ פריצה תוך כדי מסחר · {at.astimezone(ZoneInfo(market_tz)):%H:%M} {NY_TIME}</b>",
             f"{_link(c['symbol'])} · {html.escape(str(c['name']))} · קו {_price(c['line'])} · "
             f"מחיר {_price(c['price'])} (+{above:.1f}% מעל){target}"]
    news = news_line(headline)
    if news and len("\n".join(lines + [news])) < CAPTION_LIMIT - 80:
        lines.append(news)
    lines.append(f"<i>{html.escape(f'לא סופי עד הסגירה. {delay_note()} לא ייעוץ השקעות.')}</i>")
    return "\n".join(lines)


def crossing_photos(found: list[dict], bars_of: Callable[[str], pd.DataFrame | None], at: datetime,
                    market_tz: str, news: dict[str, dict] | None = None,
                    to_png: Callable[[str], bytes] = default_png,
                    day: date | None = None) -> list[tuple[bytes, str]]:
    """Each live crossing's forming pattern, its breakout line, the session `day`'s candle so
    far (when `bars_of` has it: `fetch_bars`; default: `at`'s day) and the live price."""
    day = day or at.astimezone(ZoneInfo(market_tz)).date()
    photos = []
    for c in found:
        caption = crossing_caption(c, at, market_tz, (news or {}).get(c["symbol"]))
        bars, live_bar = split_today(bars_of(c["symbol"]), day)
        photo = _photo(bars, c.get("record"), caption, to_png, live_price=c["price"], live_bar=live_bar)
        if photo is not None:
            photos.append(photo)
    return photos


async def fetch_bars(session: Any, symbols: list[str], day: date, count: int = 260) -> dict[str, pd.DataFrame]:
    """Daily bars for the live watch's charts (it restores no bars): each stock's last
    `count` sessions up to the session `day`, whose unfinished bar is kept for the picture's
    breaking candle (`split_today`; nothing else reads these bars)."""
    from .tv.data import bars_frame

    out: dict[str, pd.DataFrame] = {}
    for symbol in dict.fromkeys(symbols):
        try:
            payload = await fetch_in_session(session, OHLCV_TOOL, {"symbol": symbol, "interval": "1D", "count": count})
            bars = bars_frame(payload, symbol)
        except (ProviderError, OSError, TimeoutError, ValueError):
            continue
        bars = bars.loc[bars["timestamp"].dt.date <= day].reset_index(drop=True)
        if len(bars):
            out[symbol] = bars
    return out
