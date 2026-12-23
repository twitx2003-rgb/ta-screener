"""MarketClient: the TradingView client's place, filled from our own sources.

Everything above the TradingView client speaks to it through `with_session(work)` and
`session.call_tool(name, arguments)`, and reads JSON objects of known shapes. This client
answers the same calls in the same shapes, so the bars update, the live watch, the pre-market
report, the market explainer and the lists run unchanged, with their own checks:

    mcp-tv-get-ohlcv              daily bars (and the newest 1-minute bar, for the delay)
    mcp-tv-get-symbol-data-batch  a row a stock: last price, change, the pre-market
    mcp-tv-run-screener           the pre-market movers only (the universe: companies.py)
    mcp-tv-get-news               headlines
    mcp-watchlist-*               the lists (lists.py); only the bot's own can be edited

Daily-bar calls that arrive together become one request for many stocks (`_Gather`).
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, AsyncIterator, Awaitable, Callable
from zoneinfo import ZoneInfo

import pandas as pd

from ..errors import ProviderError
from ..market_hours import live_session
from ..tv.data import NEWS_TOOL, OHLCV_TOOL, SCREENER_TOOL, ToolFailed
from .lists import Lists
from .sources import NY, SETTLED_MINUTES, Quote, Source, ny_day, open_ts

log = logging.getLogger(__name__)

BATCH_TOOL = "mcp-tv-get-symbol-data-batch"
GET_LIST = "mcp-watchlist-get-watchlist"
ALL_LISTS = "mcp-watchlist-list-watchlists"
ADD = "mcp-watchlist-add-to-watchlist"
REMOVE = "mcp-watchlist-remove-from-watchlist"
GATHER_S = 0.05                 # calls this close together share a request
QUOTES_KEPT_S = 60.0            # the screener asks twice in a row (risers, fallers)


def ticker_of(symbol: str) -> str:
    return symbol.split(":", 1)[-1]


def _ok(payload: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(is_error=False, structured_content={"success": True, **payload}, content=[])


class _Gather:
    """Single-stock daily-bar calls made at the same moment, answered by one request per
    number of bars asked for."""

    def __init__(self, fetch: Callable[[list[str], int], dict[str, list[dict]]]):
        self.fetch = fetch
        self.waiting: dict[int, dict[str, asyncio.Future]] = {}
        self.task: asyncio.Task | None = None

    async def get(self, ticker: str, count: int) -> list[dict]:
        group = self.waiting.setdefault(count, {})
        if ticker not in group:
            group[ticker] = asyncio.get_running_loop().create_future()
        future = group[ticker]
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._send())
        return await future

    async def _send(self) -> None:
        await asyncio.sleep(GATHER_S)
        while self.waiting:
            count, group = self.waiting.popitem()
            try:
                got = await asyncio.to_thread(self.fetch, list(group), count)
            except Exception as exc:  # noqa: BLE001 — each waiting call raises it itself
                for future in group.values():
                    if not future.done():
                        future.set_exception(exc)
                continue
            for ticker, future in group.items():
                if not future.done():
                    future.set_result(got.get(ticker) or [])


class MarketSession:
    def __init__(self, client: "MarketClient", own_list: str = ""):
        self.client, self.own_list = client, own_list
        self._gather = _Gather(client.daily)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        args = arguments or {}
        c = self.client
        if name == OHLCV_TOOL:
            return _ok(await self._ohlcv(args))
        if name == BATCH_TOOL:
            return _ok(await asyncio.to_thread(c.rows, list(args["symbols"])))
        if name == SCREENER_TOOL:
            return _ok({"data": await asyncio.to_thread(c.movers, args)})
        if name == NEWS_TOOL:
            return _ok({"data": {"headlines": await asyncio.to_thread(
                c.headlines, str(args["symbol"]), int(args.get("limit") or 10))}})
        if name == ALL_LISTS:
            return _ok({"watchlists": await asyncio.to_thread(c.lists.all)})
        if name == GET_LIST:
            return _ok({"watchlist": await asyncio.to_thread(c.lists.get, str(args["watchlist_id"]))})
        if name in (ADD, REMOVE):
            which = str(args["watchlist_id"])
            if not self.own_list or which != self.own_list:
                raise ToolFailed(f"{name}: only the bot's own list can be edited here")
            await asyncio.to_thread(c.lists.edit, which, list(args["symbols"]), name == ADD)
            return _ok({})
        raise ToolFailed(f"{name}: not answered by the bot's own market data")

    async def _ohlcv(self, args: dict[str, Any]) -> dict[str, Any]:
        symbol, count = str(args["symbol"]), int(args["count"])
        ticker = ticker_of(symbol)
        if str(args["interval"]) == "1":
            bars = await asyncio.to_thread(self.client.source.minutes, ticker, self.client.now())
            return {"symbol": symbol, "bars": bars[-count:]}
        if str(args["interval"]) != "1D":
            raise ToolFailed(f"{OHLCV_TOOL}: interval {args['interval']!r} is not answered here")
        bars = await self._gather.get(ticker, count)
        if not bars:
            # the words TradingView used, which mark the stock as gone (tascreen/bars.py)
            raise ToolFailed(f"{OHLCV_TOOL} {symbol}: symbol_error: invalid symbol, no bars at "
                             f"{self.client.source.name}")
        return {"symbol": symbol, "bars": bars[-count:]}


class MarketClient:
    """`universe()` gives the saved universe (for the pre-market movers and the names)."""

    def __init__(self, source: Source, lists: Lists, *, universe: Callable[[], pd.DataFrame | None] = lambda: None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source, self.lists, self.now = source, lists, now
        self._universe = universe
        self._kept: tuple[float, frozenset, dict[str, Quote]] | None = None

    # ------------------------------------------------------------------- sessions
    @asynccontextmanager
    async def session(self) -> AsyncIterator[MarketSession]:
        yield MarketSession(self)

    @asynccontextmanager
    async def own_list_session(self, own_list: str, own_name: str) -> AsyncIterator[MarketSession]:
        self.lists.name_own(own_list, own_name)
        yield MarketSession(self, own_list=str(own_list))

    def with_session(self, work: Callable[[MarketSession], Awaitable[Any]]) -> Any:
        async def go():
            async with self.session() as session:
                return await work(session)
        return asyncio.run(go())

    # --------------------------------------------------------------------- answers
    def daily(self, tickers: list[str], count: int) -> dict[str, list[dict]]:
        """The last `count` daily bars; while a session runs, its unfinished bar is the last."""
        now = self.now()
        today = now.astimezone(ZoneInfo(NY)).date()
        start = today - timedelta(days=int(count * 1.5) + 12)
        got = self.source.daily(tickers, start, today)
        if live_session(now, market_tz=NY, after_close_minutes=SETTLED_MINUTES) is None:
            return got
        got = {t: [b for b in bars if ny_day(b["t"]) != today] for t, bars in got.items()}
        for ticker, q in self.source.quotes(list(got), now).items():
            if q.day == today:
                got[ticker].append({"t": open_ts(today), "o": q.open, "h": q.high, "l": q.low,
                                    "c": q.close, "v": q.volume})
        return got

    def quotes(self, tickers: list[str]) -> dict[str, Quote]:
        wanted = frozenset(tickers)
        if self._kept and self._kept[1] == wanted and time.monotonic() - self._kept[0] < QUOTES_KEPT_S:
            return self._kept[2]
        got = self.source.quotes(sorted(wanted), self.now())
        self._kept = (time.monotonic(), wanted, got)
        return got

    def _names(self) -> dict[str, str]:
        frame = self._universe()
        return {} if frame is None else dict(zip(frame["symbol"], frame["description"].fillna("")))

    def rows(self, symbols: list[str]) -> dict[str, Any]:
        quotes, names = self.quotes([ticker_of(s) for s in symbols]), self._names()
        today = self.now().astimezone(ZoneInfo(NY)).date()
        data = {s: _row(quotes[ticker_of(s)], names.get(s, ""), today) for s in symbols if ticker_of(s) in quotes}
        return {"data": data, "missing": [s for s in symbols if s not in data]}

    def movers(self, args: dict[str, Any]) -> dict[str, Any]:
        """The screener's pre-market question: the saved universe's stocks, filtered and sorted
        as asked. The universe itself is not asked here (market/companies.py)."""
        filters = dict(args.get("filters") or {})
        if "premarket_change" not in filters:
            raise ToolFailed(f"{SCREENER_TOOL}: only the pre-market movers are answered here")
        if not self.source.pre_market_volume:
            raise ToolFailed(f"{SCREENER_TOOL}: {self.source.name} has no pre-market volume")
        frame = self._universe()
        if frame is None or not len(frame):
            raise ProviderError(f"{SCREENER_TOOL}: no saved universe")
        today = self.now().astimezone(ZoneInfo(NY)).date()
        quotes = self.quotes([ticker_of(s) for s in frame["symbol"]])
        moved = [q for q in quotes.values() if q.pre_close is not None]
        if moved and all(q.pre_volume is None for q in moved):      # the backup source answered
            raise ToolFailed(f"{SCREENER_TOOL}: the answer has no pre-market volume")
        found = []
        for stock in frame.to_dict("records"):
            quote = quotes.get(ticker_of(stock["symbol"]))
            if quote is None or quote.pre_close is None:
                continue
            row = {**_row(quote, stock.get("description") or "", today), "symbol": stock["symbol"],
                   "market_cap_basic": float(stock["market_cap"]),
                   "average_volume_10d_calc": float(stock["avg_volume"])}    # over universe.avg_volume_days
            if all(_inside(row.get(k), bounds) for k, bounds in filters.items()):
                found.append(row)
        key = str(args.get("sort_by") or "premarket_change")
        found.sort(key=lambda r: r[key], reverse=args.get("sort_order") != "asc")
        return {"rows": found[:int(args.get("limit") or len(found))], "totalCount": len(found)}

    def headlines(self, symbol: str, limit: int) -> list[dict[str, Any]]:
        ticker = ticker_of(symbol)
        return [{"title": n["title"], "published": n["published"], "link": "", "provider": {"name": n["provider"]},
                 # the asked stock under its full name; the others only count (alerts.pick_headline)
                 "relatedSymbols": [{"symbol": symbol if t.replace("-", ".") == ticker else t} for t in n["tickers"]]}
                for n in self.source.news(ticker, limit) if n["title"]]


def _inside(value: Any, bounds: list) -> bool:
    low, high = bounds
    return value is not None and (low is None or value >= low) and (high is None or value <= high)


def _row(q: Quote, name: str, today: date) -> dict[str, Any]:
    """One stock's row with the column names the bot reads. The pre-market's change counts from
    the last regular close before today, before and after the open (TradingView's meaning)."""
    base = q.prev_close if q.day == today else q.close
    pre = q.pre_close
    return {"close": q.close, "open": q.open, "high": q.high, "low": q.low, "volume": q.volume,
            "change_abs": q.close - q.prev_close, "change": (q.close / q.prev_close - 1) * 100,
            "change_from_open_abs": q.close - q.open, "description": name,
            "premarket_close": pre, "premarket_volume": q.pre_volume,
            "premarket_change_abs": None if pre is None else pre - base,
            "premarket_change": None if pre is None else (pre / base - 1) * 100}
