"""Where the prices come from. A source answers three questions for plain tickers ("BRK.B"):

    daily(tickers, start, end)    completed and running sessions, one bar a day, split-adjusted
    intraday(tickers, now)        today's 15-minute bars from 04:00 New York, pre-market included
    news(ticker, limit)           headlines

A bar is {"t" (unix seconds), "o", "h", "l", "c", "v"}. A daily bar's `t` is the session's
open, as in the stored history. A ticker the source does not know is simply absent.

`quotes` builds a stock's picture of today from those: the last price, the previous close, the
session so far and the pre-market. It is the same for every source.
"""
from __future__ import annotations

import logging
import math
import statistics
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..errors import ProviderError
from ..market_hours import is_trading_day, session_bounds, sessions_between
from .http import Http

log = logging.getLogger(__name__)

NY = "America/New_York"
PRE_MARKET = time(4, 0)
SETTLED_MINUTES = 15            # after the close: from here the daily bar is the session's
# A long history gets a second opinion (`same_scale`): on stocks with an overnight move of `GAP`,
# where the two sources' prices part ways by `STEP` from one day to the next and stay apart.
LONG_DAYS, GAP, STEP, MAX_STEPS = 60, 0.05, 0.02, 4


@dataclass
class Quote:
    close: float                       # the last regular-session price
    prev_close: float
    open: float
    high: float
    low: float
    volume: float
    day: date                          # the session `close` belongs to
    pre_close: float | None = None     # today's last pre-market price, None without one
    pre_volume: float | None = None    # None: the source does not know it


def ny_day(t: float) -> date:
    return datetime.fromtimestamp(t, timezone.utc).astimezone(ZoneInfo(NY)).date()


def open_ts(day: date) -> int:
    return int(session_bounds(day, NY)[0].timestamp())


def clean(bar: dict[str, Any]) -> dict[str, float] | None:
    """The bar with plain numbers, or None when a price is missing or not a price."""
    try:
        out = {k: float(bar[k]) for k in ("o", "h", "l", "c")}
        out["v"] = float(bar.get("v") or 0.0)
        out["t"] = int(bar["t"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(out[k]) and out[k] > 0 for k in ("o", "h", "l", "c")):
        return None
    # late corrections can leave the open or close a hair outside the range
    out["h"], out["l"] = max(out["h"], out["o"], out["c"]), min(out["l"], out["o"], out["c"])
    return out


def by_day(bars: list[dict[str, Any]]) -> list[dict[str, float]]:
    """Daily bars, oldest first, one a trading day, stamped with the session's open."""
    days: dict[date, dict[str, float]] = {}
    for raw in bars:
        bar = clean(raw)
        if bar is None:
            continue
        day = ny_day(bar["t"])
        if is_trading_day(day):
            days[day] = {**bar, "t": open_ts(day)}
    return [days[d] for d in sorted(days)]


def same_scale(bars: list[dict[str, float]], other: list[dict[str, float]]) -> tuple[list[dict[str, float]], int]:
    """(`bars` with the corporate actions its source left out, how many). Where two sources of
    the same stock part ways from one day to the next, one of them adjusted the older prices
    and the other did not; the one that clearly moved less overnight did. Found on 2026-12-22: a
    company that turned its receipts into shares, two to one, had a false +102% at Alpaca, and
    its strength rating rose with it. More than `MAX_STEPS` such days: not the same series,
    nothing is changed."""
    theirs = {b["t"]: b for b in other}
    at = [i for i, b in enumerate(bars) if b["t"] in theirs]
    ratio = [bars[i]["c"] / theirs[bars[i]["t"]]["c"] for i in at]
    steps = []
    for k in range(1, len(at)):
        step = ratio[k] / ratio[k - 1]
        # one odd price parts them for a day only: the days around must agree on the step
        stays = statistics.median(ratio[k:k + 3]) / statistics.median(ratio[max(0, k - 3):k])
        if abs(step - 1) > STEP and abs(stays - 1) > STEP:
            now, before = bars[at[k]], bars[at[k - 1]]
            ours = abs(math.log(now["o"] / before["c"]))
            their = abs(math.log(theirs[now["t"]]["o"] / theirs[before["t"]]["c"]))
            steps.append((at[k], stays if ours - their > STEP / 2 else None))
    missed = [(i, step) for i, step in steps if step is not None]
    if not missed or len(steps) > MAX_STEPS:
        return bars, 0
    out = [dict(b) for b in bars]
    for i, step in missed:
        for b in out[:i]:
            b.update({k: b[k] * step for k in "ohlc"}, v=b["v"] / step)
    return out, len(missed)


class Source:
    name = "?"
    pre_market_volume = False

    def daily(self, tickers: list[str], start: date, end: date) -> dict[str, list[dict]]:
        raise NotImplementedError

    def intraday(self, tickers: list[str], now: datetime) -> dict[str, list[dict]]:
        raise NotImplementedError

    def news(self, ticker: str, limit: int) -> list[dict[str, Any]]:
        raise NotImplementedError

    # -------------------------------------------------------------- the same for all
    def quotes(self, tickers: list[str], now: datetime) -> dict[str, Quote]:
        today = now.astimezone(ZoneInfo(NY)).date()
        daily = self.daily(tickers, today - timedelta(days=16), today)
        running: dict[str, list[dict]] = {}
        if is_trading_day(today):
            opens, closes = session_bounds(today, NY)
            pre = datetime.combine(today, PRE_MARKET, ZoneInfo(NY))
            if pre <= now < closes + timedelta(minutes=SETTLED_MINUTES):
                running = self.intraday(tickers, now)
        out = {}
        for ticker in tickers:
            quote = _quote(daily.get(ticker) or [], running.get(ticker) or [], today,
                           settled=not running, volume_known=self.pre_market_volume)
            if quote is not None:
                out[ticker] = quote
        return out


def _quote(daily: list[dict], running: list[dict], today: date, *, settled: bool,
           volume_known: bool) -> Quote | None:
    past = [b for b in daily if settled or ny_day(b["t"]) != today]
    pre, session = [], []
    if running and is_trading_day(today):
        opens, closes = (x.timestamp() for x in session_bounds(today, NY))
        bars = [b for b in (clean(b) for b in running) if b is not None]
        pre = [b for b in bars if ny_day(b["t"]) == today and b["t"] < opens]
        session = [b for b in bars if opens <= b["t"] < closes]
    if session:
        if not past:
            return None
        last = {"o": session[0]["o"], "h": max(b["h"] for b in session), "l": min(b["l"] for b in session),
                "c": session[-1]["c"], "v": sum(b["v"] for b in session)}
        day, previous = today, past[-1]["c"]
    else:
        if len(past) < 2:
            return None
        last, day, previous = past[-1], ny_day(past[-1]["t"]), past[-2]["c"]
    return Quote(close=last["c"], prev_close=previous, open=last["o"], high=last["h"], low=last["l"],
                 volume=last["v"], day=day, pre_close=pre[-1]["c"] if pre else None,
                 pre_volume=sum(b["v"] for b in pre) if pre and volume_known else None)


# ------------------------------------------------------------------------- Alpaca
class Alpaca(Source):
    """Alpaca's market data, free "Basic" plan: bars of the whole US market (feed "sip"), many
    stocks a request, all but the latest 15 minutes, 200 requests a minute. Prices adjusted for
    splits and spin-offs, like the history TradingView gave, not for dividends
    (docs.alpaca.markets, read 2026-12-22)."""

    name = "alpaca"
    pre_market_volume = True
    BARS = "https://data.alpaca.markets/v2/stocks/bars"
    NEWS = "https://data.alpaca.markets/v1beta1/news"
    PER_REQUEST = 200                  # stocks in one address
    PAGE = 10000                       # bars in one answer, at most

    def __init__(self, key: str, secret: str, *, delay_minutes: int = 16, http: Http | None = None):
        self.delay = timedelta(minutes=delay_minutes)
        self.http = http or Http("alpaca", spacing_s=0.32, headers={
            "APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})

    def _bars(self, tickers: list[str], timeframe: str, start: datetime, end: datetime) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for at in range(0, len(tickers), self.PER_REQUEST):
            chunk = tickers[at:at + self.PER_REQUEST]
            page = None
            while chunk:
                params = {"symbols": ",".join(chunk), "timeframe": timeframe, "start": _iso(start),
                          "end": _iso(end), "adjustment": "split,spin-off", "feed": "sip", "limit": self.PAGE, "sort": "asc"}
                if page:
                    params["page_token"] = page
                try:
                    answer = self.http.json(self.BARS, params)
                except ProviderError as exc:
                    bad = [t for t in chunk if f"invalid symbol: {t}" in str(exc)]
                    if not bad:
                        raise
                    chunk, page = [t for t in chunk if t not in bad], None      # asked again without it
                    continue
                if not isinstance(answer, dict) or not isinstance(answer.get("bars"), dict):
                    raise ProviderError("alpaca: the answer has no 'bars'")
                for ticker, bars in answer["bars"].items():
                    out.setdefault(ticker, []).extend({**b, "t": _unix(b["t"])} for b in bars or [])
                page = answer.get("next_page_token")
                if not page:
                    break
        return out

    def daily(self, tickers, start, end):
        latest = datetime.now(timezone.utc) - self.delay
        until = min(datetime.combine(end + timedelta(days=1), time(0), ZoneInfo(NY)), latest)
        got = self._bars(tickers, "1Day", datetime.combine(start, time(0), ZoneInfo(NY)), until)
        return {t: rows for t, bars in got.items() if (rows := by_day(bars))}

    def intraday(self, tickers, now):
        start = datetime.combine(now.astimezone(ZoneInfo(NY)).date(), PRE_MARKET, ZoneInfo(NY))
        end = now - self.delay
        return self._bars(tickers, "15Min", start, end) if end > start else {}

    def minutes(self, ticker: str, now: datetime) -> list[dict]:
        end = now - self.delay
        return self._bars([ticker], "1Min", end - timedelta(minutes=45), end).get(ticker) or []

    def news(self, ticker, limit):
        answer = self.http.json(self.NEWS, {"symbols": ticker, "limit": limit, "sort": "desc"})
        return [{"title": str(n.get("headline") or ""), "published": _unix(n["created_at"]),
                 "provider": str(n.get("source") or ""), "tickers": list(n.get("symbols") or [])}
                for n in (answer or {}).get("news") or [] if n.get("created_at")]


def _iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unix(text: str) -> int:
    return int(datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp())


# -------------------------------------------------------------------------- Yahoo
class Yahoo(Source):
    """Yahoo's chart endpoint, one stock a request: the backup. It is not an official API and
    can change or refuse at any time. Its pre-market bars carry no volume (checked 2026-12-22).
    Against the stored TradingView bars, 60 stocks and about 440 sessions each: 55 the same
    within 0.05% on practically every price, the rest splits or a few highs and lows."""

    name = "yahoo"
    CHART = "https://query1.finance.yahoo.com/v8/finance/chart/"
    SEARCH = "https://query1.finance.yahoo.com/v1/finance/search"
    WORKERS = 6

    def __init__(self, http: Http | None = None):
        self.http = http or Http("yahoo", spacing_s=0.05)
        self._empty: dict[str, list[date]] = {}              # the days without prices in the last daily answer
        self._before: dict[str, tuple[date, float]] = {}     # the day of the last intraday chart, the close before it

    def _chart(self, ticker: str, params: dict[str, Any]) -> list[dict]:
        try:
            answer = self.http.json(self.CHART + ticker.replace(".", "-"), params)
        except ProviderError as exc:
            if getattr(exc, "status", None) in (400, 404, 422):
                return []                                  # Yahoo does not know this ticker
            raise
        try:
            result = answer["chart"]["result"][0]
            stamps, quote = result.get("timestamp") or [], result["indicators"]["quote"][0]
        except (KeyError, IndexError, TypeError):
            return []
        if not stamps or not quote:
            return []
        if before := (result.get("meta") or {}).get("previousClose"):          # intraday charts only
            self._before[ticker] = ny_day(stamps[-1]), float(before)
        columns = [quote.get(k) or [None] * len(stamps) for k in ("open", "high", "low", "close", "volume")]
        return [dict(zip("tohlcv", row)) for row in zip(stamps, *columns)]

    def _many(self, tickers: list[str], params: dict[str, Any]) -> dict[str, list[dict]]:
        with ThreadPoolExecutor(self.WORKERS) as pool:
            rows = pool.map(lambda t: (t, self._chart(t, params)), tickers)
            return {t: bars for t, bars in rows if bars}

    def daily(self, tickers, start, end):
        midnight = lambda d: int(datetime.combine(d, time(0), ZoneInfo(NY)).timestamp())  # noqa: E731
        got = self._many(tickers, {"period1": midnight(start), "period2": midnight(end + timedelta(days=1)),
                                   "interval": "1d", "events": "split"})
        self._empty.update({t: [ny_day(b["t"]) for b in bars if clean(b) is None] for t, bars in got.items()})
        return {t: rows for t, bars in got.items() if (rows := by_day(bars))}

    def quotes(self, tickers, now):
        """Yahoo can leave the last session's daily bar empty while the next one runs (2026-12-23,
        every stock asked), and the close of the day before it would silently stand in. The close
        before is then the one Yahoo states beside its chart of the day; a stock without it is
        left out, never counted from the wrong day."""
        got, today, doubtful = super().quotes(tickers, now), now.astimezone(ZoneInfo(NY)).date(), []
        for ticker, quote in got.items():
            newest = max((d for d in self._empty.get(ticker, ()) if d < today), default=None)
            if newest and sessions_between(newest, quote.day) <= 1:            # right before the quote, or after it
                doubtful.append(ticker)
        if late := [t for t in doubtful if t not in self._before]:
            self.intraday(late, now)
        for ticker in doubtful:
            day, before = self._before.get(ticker, (None, 0.0))
            if day == got[ticker].day and before > 0:
                got[ticker] = replace(got[ticker], prev_close=before)
            else:
                del got[ticker]
        return got

    def intraday(self, tickers, now):
        return self._many(tickers, {"range": "1d", "interval": "15m", "includePrePost": "true"})

    def minutes(self, ticker: str, now: datetime) -> list[dict]:
        return [b for b in self._chart(ticker, {"range": "1d", "interval": "1m", "includePrePost": "true"})
                if clean(b)]

    def news(self, ticker, limit):
        answer = self.http.json(self.SEARCH, {"q": ticker, "quotesCount": 0, "newsCount": limit})
        return [{"title": str(n.get("title") or ""), "published": int(n["providerPublishTime"]),
                 "provider": str(n.get("publisher") or ""), "tickers": list(n.get("relatedTickers") or [])}
                for n in (answer or {}).get("news") or [] if n.get("providerPublishTime")]


# -------------------------------------------------------------------------- both
class WithBackup(Source):
    """The first source; the second when the first fails outright, and as a second opinion on
    long histories (`same_scale`). A stock's stored
    history never mixes silently: the nightly update compares the overlapping days and
    fetches the whole history again when they differ (tascreen/bars.py)."""

    def __init__(self, first: Source, second: Source):
        self.first, self.second = first, second
        self.used_backup = 0
        self.rescaled: dict[str, int] = {}       # ticker -> corporate actions the first left out

    @property
    def name(self) -> str:
        return self.first.name

    @property
    def pre_market_volume(self) -> bool:
        return self.first.pre_market_volume

    def _try(self, what: str, *args):
        try:
            return getattr(self.first, what)(*args)
        except (ProviderError, OSError, TimeoutError) as exc:
            log.warning("%s %s failed (%s); asking %s", self.first.name, what, type(exc).__name__, self.second.name)
            self.used_backup += 1
            return getattr(self.second, what)(*args)

    def daily(self, tickers, start, end):
        failed = self.used_backup
        got = self._try("daily", tickers, start, end)
        if (end - start).days < LONG_DAYS or self.used_backup > failed:
            return got
        doubtful = [t for t, bars in got.items()
                    if any(abs(b["o"] / a["c"] - 1) >= GAP for a, b in zip(bars, bars[1:]))]
        try:
            others = self.second.daily(doubtful, start, end) if doubtful else {}
        except (ProviderError, OSError, TimeoutError) as exc:
            log.warning("no second opinion on %d histories (%s)", len(doubtful), type(exc).__name__)
            return got
        for ticker, other in others.items():
            got[ticker], missed = same_scale(got[ticker], other)
            if missed:
                self.rescaled[ticker] = missed
                log.info("%s: %d corporate action(s) taken from %s", ticker, missed, self.second.name)
        return got

    def intraday(self, tickers, now):
        return self._try("intraday", tickers, now)

    def minutes(self, ticker, now):
        return self._try("minutes", ticker, now)

    def news(self, ticker, limit):
        return self._try("news", ticker, limit)

    def quotes(self, tickers, now):
        return self._try("quotes", tickers, now)       # whole, so one quote never mixes the two


def from_environment(env: dict[str, str], delay_minutes: int = 16) -> Source:
    """Alpaca (with Yahoo behind it) when its two keys are set, else Yahoo alone."""
    key, secret = (str(env.get(k) or "").strip() for k in ("ALPACA_API_KEY_ID", "ALPACA_API_SECRET_KEY"))
    backup = Yahoo()
    return WithBackup(Alpaca(key, secret, delay_minutes=delay_minutes), backup) if key and secret else backup
