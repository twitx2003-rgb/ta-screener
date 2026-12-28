"""The bot's own market data (tascreen/market/): sources, the client in TradingView's place, the
lists, the universe, and the change of source. Offline; every value is synthetic."""
from __future__ import annotations

import base64
import io
import json
import re
import urllib.error
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import run
from fakes import trading_days
from tascreen import alerts, explain, premarket, setups_list, watchlist
from tascreen.bars import BarsJob, update_all
from tascreen.config import BarsSettings, ConfigError, MarketSettings, PricesSettings, UniverseSettings, load_settings
from tascreen.contracts import UNIVERSE
from tascreen.errors import ProviderError
from tascreen.market import companies, lists, shadow
from tascreen.market.client import MarketClient
from tascreen.market.http import Http
from tascreen.market.sources import Alpaca, Source, WithBackup, Yahoo, from_environment, open_ts, same_scale
from tascreen.store import Store
from tascreen.tv.data import QuotaExhausted, RateLimited, ToolFailed, quota_back, quota_spent

NY = ZoneInfo("America/New_York")
LAST = date(2026, 11, 30)            # a Monday
TODAY = date(2026, 12, 1)


def ny(hour: int, minute: int = 0, day: date = TODAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY).astimezone(timezone.utc)


class FakeSource(Source):
    """Daily bars up to `last`; `running` adds today's 15-minute bars."""

    name = "alpaca"
    pre_market_volume = True

    def __init__(self, tickers, last=LAST, days=800, scale=1.0):
        self.tickers, self.last, self.days, self.scale = set(tickers), last, days, scale
        self.running: dict[str, list[dict]] = {}
        self.asked: list[tuple[int, date]] = []
        self.volume = 1.0

    def price(self, ticker, day):
        return (50.0 + sum(map(ord, ticker)) % 50 + day.toordinal() % 20) * self.scale

    def daily(self, tickers, start, end):
        self.asked.append((len(tickers), start))
        out = {}
        for t in tickers:
            if t in self.tickers:
                out[t] = [{"t": open_ts(d), "o": self.price(t, d) - 0.5, "h": self.price(t, d) + 1,
                           "l": self.price(t, d) - 1, "c": self.price(t, d), "v": 2e6 * self.volume}
                          for d in trading_days(self.last, self.days) if start <= d <= end]
        return out

    def intraday(self, tickers, now):
        return {t: self.running[t] for t in tickers if t in self.running}

    def minutes(self, ticker, now):
        return [{"t": int((now - timedelta(minutes=16)).timestamp()), "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]

    def news(self, ticker, limit):
        return [{"title": "AAA wins a contract", "published": int((ny(10) - timedelta(hours=1)).timestamp()),
                 "provider": "Wire", "tickers": [ticker, "ZZZ"]}]


def history(closes, volume=1000.0):
    days = trading_days(LAST, len(closes))
    return [{"t": open_ts(d), "o": c, "h": c + 1, "l": c - 1, "c": c, "v": volume} for d, c in zip(days, closes)]


def test_a_corporate_action_one_source_left_out():
    right = history([100, 101, 102, 101, 100, 101, 102, 103])
    # two receipts became one share before the fifth day: the older prices are half
    missed = history([50, 50.5, 51, 50.5, 100, 101, 102, 103])
    got, n = same_scale(missed, right)
    assert n == 1 and [b["c"] for b in got] == [b["c"] for b in right]
    assert [b["v"] for b in got] == [500.0] * 4 + [1000.0] * 4 and missed[0]["c"] == 50     # a copy
    assert same_scale(right, missed) == (right, 0)              # the other one is the one that missed it
    assert same_scale(right, right) == (right, 0) and same_scale(right, []) == (right, 0)
    odd = history([100, 101, 102, 60, 100, 101, 102, 103])      # one odd close is not a corporate action
    assert same_scale(odd, right) == (odd, 0) and same_scale(right, odd) == (right, 0)
    late = [dict(b) for b in right]
    late[-1]["c"] *= 1.05                                       # the newest close alone, still being corrected
    assert same_scale(late, right) == (late, 0) and same_scale(right, late) == (right, 0)
    twice = history([25, 25.25, 25.5, 25.25, 50, 50.5, 51, 103])     # two of them, the last on the newest day
    assert [round(b["c"], 6) for b in same_scale(twice, right)[0]] == [b["c"] for b in right]
    other = history([100 * (3 if i % 6 < 3 else 1) for i in range(40)])      # another company's prices
    flat = history([100 + i % 3 for i in range(40)])
    assert same_scale(other, flat) == (other, 0)


def test_only_a_long_history_gets_a_second_opinion():
    class Fixed(FakeSource):
        def __init__(self, closes, name):
            super().__init__(["AAA"])
            self.rows, self.name = history(closes), name

        def daily(self, tickers, start, end):
            self.asked.append((tuple(tickers), start))
            return {"AAA": self.rows} if "AAA" in tickers else {}

    right, missed = [100, 101, 102, 101, 100, 101], [50, 50.5, 51, 50.5, 100, 101]
    first, second = Fixed(missed, "alpaca"), Fixed(right, "yahoo")
    both = WithBackup(first, second)
    assert both.daily(["AAA"], LAST - timedelta(days=16), LAST)["AAA"][0]["c"] == 50 and not second.asked
    assert both.daily(["AAA"], LAST - timedelta(days=900), LAST)["AAA"][0]["c"] == 100
    assert both.rescaled == {"AAA": 1} and not both.used_backup
    calm = WithBackup(Fixed(right, "alpaca"), quiet := Fixed(right, "yahoo"))
    calm.daily(["AAA"], LAST - timedelta(days=900), LAST)
    assert not quiet.asked                                       # no overnight jump: nothing to ask

    class Down(Fixed):
        def daily(self, *a):
            raise ToolFailed("429")

    alone = WithBackup(Fixed(missed, "alpaca"), Down(right, "yahoo"))
    assert alone.daily(["AAA"], LAST - timedelta(days=900), LAST)["AAA"][0]["c"] == 50


def fifteen(hour, minute, close, volume=1000.0, day=TODAY):
    return {"t": int(ny(hour, minute, day).timestamp()), "o": close, "h": close + 0.2, "l": close - 0.2,
            "c": close, "v": volume}


def universe_frame(symbols, cap=1e10):
    rows = [{**{k: None for k in UNIVERSE.columns}, "symbol": s, "exchange": s.split(":")[0], "ticker": s.split(":")[1],
             "description": f"Company {s}", "subtype": "common", "sector": "Synthetic", "industry": "Testing",
             "currency": "USD", "market_cap": cap, "close": 10.0, "volume": 1e6, "avg_volume": 2e6,
             "tv_rsi": 50.0, "tv_ema50": 1.0, "tv_ema200": 1.0, "tv_rating": 0.1} for s in symbols]
    return pd.DataFrame(rows, columns=list(UNIVERSE.columns))


def client(source, root, now=ny(17), universe=None):
    return MarketClient(source, lists.Lists(root), universe=lambda: universe, now=lambda: now)


# ------------------------------------------------------------------------- HTTP
def http_error(code, body=b"", headers=None):
    return urllib.error.HTTPError("https://x.example/secret-in-url", code, "no", headers or {}, io.BytesIO(body))


def test_http_retries_waits_and_never_shows_a_key():
    answers, waits = [http_error(429, headers={"Retry-After": "33"}), http_error(503), b'{"a": 1}'], []

    def opener(url, headers):
        assert headers["Key"] == "SECRET"
        one = answers.pop(0)
        if isinstance(one, Exception):
            raise one
        return one

    http = Http("src", headers={"Key": "SECRET"}, opener=opener, sleep=waits.append)
    assert http.json("https://x.example/path", {"q": 1}) == {"a": 1}
    assert waits == [33.0, 8.0]

    answers[:] = [http_error(403, b"subscription does not permit")]
    with pytest.raises(ToolFailed) as caught:
        http.json("https://x.example/path")
    assert caught.value.status == 403 and "SECRET" not in str(caught.value) and "/path" in str(caught.value)
    answers[:] = [http_error(429)] * 3
    with pytest.raises(RateLimited):
        http.json("https://x.example/path")


# ---------------------------------------------------------------------- sources
def alpaca_with(answer):
    calls = []

    def opener(url, headers):
        params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        calls.append(params)
        got = answer(params)
        if isinstance(got, Exception):
            raise got
        return json.dumps(got).encode()

    return Alpaca("id", "key", http=Http("alpaca", opener=opener, sleep=lambda s: None)), calls


def test_alpaca_reads_every_page_whole_market_split_adjusted():
    bar = {"o": 10, "h": 11, "l": 9, "c": 10.5, "v": 100}

    def answer(params):
        if "page_token" in params:
            return {"bars": {"BRK.B": [{**bar, "t": "2026-11-30T05:00:00Z"}]}, "next_page_token": None}
        return {"bars": {"AAA": [{**bar, "t": "2026-11-27T05:00:00Z"}, {**bar, "t": "2026-11-28T05:00:00Z"},
                                 {**bar, "t": "2026-11-30T05:00:00Z"}]}, "next_page_token": "p2"}

    source, calls = alpaca_with(answer)
    got = source.daily(["AAA", "BRK.B", "NONE"], date(2026, 11, 20), LAST)
    assert calls[0]["feed"] == "sip" and calls[0]["adjustment"] == "split,spin-off" and calls[0]["timeframe"] == "1Day"
    assert calls[1]["page_token"] == "p2" and set(got) == {"AAA", "BRK.B"}
    # a Saturday's stray bar is dropped; the stamp is the session's open, as in the stored bars
    assert [b["t"] for b in got["AAA"]] == [open_ts(date(2026, 11, 27)), open_ts(LAST)]


def test_alpaca_drops_a_symbol_it_calls_invalid_and_never_asks_for_the_last_minutes():
    def answer(params):
        if "BAD" in params["symbols"].split(","):
            return http_error(400, b'{"message":"invalid symbol: BAD"}')
        return {"bars": {"AAA": [{"t": "2026-12-01T14:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}}

    source, calls = alpaca_with(answer)
    assert set(source.intraday(["AAA", "BAD"], ny(10))) == {"AAA"}
    assert calls[-1]["symbols"] == "AAA" and calls[-1]["end"] == "2026-12-01T14:44:00Z"
    assert calls[-1]["start"] == "2026-12-01T09:00:00Z"              # 04:00 New York
    assert source.intraday(["AAA"], ny(4, 10)) == {}                 # nothing old enough yet


def test_yahoo_reads_a_chart_and_skips_empty_and_unknown():
    stamps = [open_ts(date(2026, 11, 27)), open_ts(LAST), int(ny(15, 59, LAST).timestamp()) + 86400 * 5]
    good = {"chart": {"result": [{"timestamp": stamps, "indicators": {"quote": [{
        "open": [10, 11, None], "high": [12, 12, None], "low": [9, 10, None], "close": [11, 11.5, None],
        "volume": [100, 200, None]}]}}]}}
    asked = []

    def opener(url, headers):
        asked.append(url)
        if "NONE" in url:
            raise http_error(404)
        return json.dumps(good).encode()

    got = Yahoo(Http("yahoo", opener=opener, sleep=lambda s: None)).daily(["BRK.B", "NONE"], date(2026, 11, 20), LAST)
    assert set(got) == {"BRK.B"} and any("/BRK-B?" in u for u in asked)
    assert [(b["c"], b["v"]) for b in got["BRK.B"]] == [(11.0, 100.0), (11.5, 200.0)]


def test_yahoos_empty_day_never_shifts_the_close_before():
    """2026-12-23: Yahoo's daily bar of yesterday was empty all through the next session."""
    friday = date(2026, 11, 27)
    daily = {friday: 10.0, LAST: None, TODAY: 13.0}                          # LAST is the empty one

    def quotes(now):
        def opener(url, headers):
            rows, meta = [(open_ts(d), c) for d, c in daily.items()], {}
            if "interval=1d" not in url:                                     # the chart of the day
                rows = [(int(min(now, ny(15, 45)).timestamp()), 13.0)]
                meta = {} if "NEW" in url else {"previousClose": 12.0}
            prices = {k: [c for _, c in rows] for k in ("open", "high", "low", "close", "volume")}
            return json.dumps({"chart": {"result": [{"meta": meta, "timestamp": [t for t, _ in rows],
                                                     "indicators": {"quote": [prices]}}]}}).encode()

        return Yahoo(Http("yahoo", opener=opener, sleep=lambda s: None)).quotes(["AAA", "NEW"], now)

    for now in (ny(11), ny(17)):                                             # the session, and after it
        got = quotes(now)
        assert set(got) == {"AAA"}                                           # NEW: no close before, no quote
        assert (got["AAA"].close, got["AAA"].prev_close, got["AAA"].day) == (13.0, 12.0, TODAY)
    del daily[TODAY]
    assert quotes(ny(8)) == {}                                               # Friday is not "yesterday"
    daily.update({friday: None, LAST: 12.0, TODAY: 13.0})
    assert quotes(ny(11))["AAA"].prev_close == 12.0                          # an older empty day changes nothing


def test_quotes_before_during_and_after_the_session():
    source = FakeSource(["AAA"])
    last, before = source.price("AAA", LAST), source.price("AAA", date(2026, 11, 27))

    source.running = {"AAA": [fifteen(7, 0, 90.0, 400), fifteen(7, 15, 91.0, 600)]}
    q = source.quotes(["AAA", "NONE"], ny(8))["AAA"]
    assert (q.close, q.prev_close, q.day) == (last, before, LAST)
    assert q.pre_close == 91.0 and q.pre_volume == 1000.0

    source.running["AAA"] += [fifteen(9, 30, 92.0), fifteen(9, 45, 95.0), fifteen(16, 0, 99.0)]
    q = source.quotes(["AAA"], ny(10, 5))["AAA"]
    assert (q.open, q.close, q.prev_close, q.day) == (92.0, 95.0, last, TODAY)      # 16:00 is after hours
    assert q.high == 95.2 and q.low == 91.8 and q.volume == 2000.0 and q.pre_close == 91.0

    source.last = TODAY                                            # settled: the daily bar itself
    q = source.quotes(["AAA"], ny(17))["AAA"]
    assert (q.close, q.prev_close, q.day, q.pre_close) == (source.price("AAA", TODAY), last, TODAY, None)


def test_the_backup_answers_only_when_the_first_fails():
    class Broken(FakeSource):
        def daily(self, *a):
            raise ToolFailed("403")

    both = WithBackup(Broken(["AAA"]), FakeSource(["AAA"]))
    assert both.daily(["AAA"], date(2026, 11, 20), LAST)["AAA"] and both.used_backup == 1
    fine = WithBackup(FakeSource(["AAA"]), Broken(["AAA"]))
    assert fine.daily(["AAA"], date(2026, 11, 20), LAST) and fine.used_backup == 0
    assert isinstance(from_environment({}), Yahoo) and from_environment(
        {"ALPACA_API_KEY_ID": "a", "ALPACA_API_SECRET_KEY": "b"}).name == "alpaca"


# ----------------------------------------------------- the client in TradingView's place
def job(store, now=ny(17, day=LAST), **changes):
    bars = BarsSettings(batch=False, concurrency=200, session_batch=200, history=600)
    return BarsJob(store, bars, MarketSettings(), (0,), now=now, **changes)


def test_the_nightly_update_runs_on_it_with_one_request_for_many_stocks(tmp_path):
    store, symbols = Store(tmp_path), [f"NASDAQ:S{i}" for i in range(30)]
    source = FakeSource([s.split(":")[1] for s in symbols])
    c = client(source, tmp_path, now=ny(17, day=LAST))
    report = update_all(c, job(store), [*symbols, "NYSE:GONE"], progress=lambda s: None)
    assert report["counts"] == {"new": 30, "gone": 1}
    assert [n for n, _ in source.asked] == [31] and len(store.read_bars(symbols[0])) == 600

    source.last = TODAY
    c.now = lambda: ny(17)
    report = update_all(c, job(store, now=ny(17)), symbols, progress=lambda s: None)
    assert report["counts"] == {"updated": 30} and store.read_bars(symbols[0])["timestamp"].iloc[-1].date() == TODAY


def test_a_full_analysis_has_the_day_that_just_ended(tmp_path, monkeypatch):
    """2026-12-23: the evening's analyses start before the night's bars are saved."""
    store, symbols, _ = stored_universe(tmp_path)                                # bars to LAST
    settings = load_settings()
    object.__setattr__(settings.paths, "data", str(tmp_path))
    source = FakeSource([s.split(":")[1] for s in symbols], last=TODAY)
    monkeypatch.setattr(run, "make_market", lambda *a: client(source, tmp_path))
    last = lambda now: run._newest_bars(settings, store, symbols[0], now)["timestamp"].iloc[-1].date()  # noqa: E731

    assert last(ny(11)) == LAST and not source.asked                             # the session still runs
    assert last(ny(17)) == TODAY and len(source.asked) == 1
    assert last(ny(18)) == TODAY and len(source.asked) == 1                      # nothing is missing now
    assert run._newest_bars(settings, store, "NYSE:NONE", ny(17)) is None

    def broken(*a):
        raise ProviderError("503")

    monkeypatch.setattr(run, "make_market", broken)
    assert last(ny(17, day=date(2026, 12, 2))) == TODAY                          # what is stored still answers


def test_a_split_and_the_change_of_source_fetch_the_whole_history_again(tmp_path):
    store, source = Store(tmp_path), FakeSource(["AAA", "NEWER"])
    c = client(source, tmp_path, now=ny(17, day=LAST))
    symbols = ["NYSE:AAA", "NYSE:NEWER"]
    update_all(c, job(store), symbols, progress=lambda s: None)
    source.scale, source.last = 0.5, TODAY
    c.now = lambda: ny(17)
    assert update_all(c, job(store, now=ny(17)), symbols, progress=lambda s: None)["counts"] == {"refetched": 2}

    # the night after the change: stocks already up to date are fetched again too, whole
    source.scale = 0.5001
    report = update_all(c, job(store, now=ny(17), refetch=True), symbols, progress=lambda s: None)
    assert report["counts"] == {"refetched": 2} and report["calls"] == 2
    assert store.read_bars("NYSE:AAA")["close"].iloc[-1] == pytest.approx(source.price("AAA", TODAY))
    # a source that knows much less of a stock does not cost it its history
    source.days = 100
    report = update_all(c, job(store, now=ny(17), refetch=True), symbols, progress=lambda s: None)
    assert report["counts"] == {"up_to_date": 2} and len(store.read_bars("NYSE:AAA")) == 600


def test_the_live_watch_prices_and_draws_from_it(tmp_path, monkeypatch):
    now = ny(11)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(alerts, "datetime", Clock)
    source = FakeSource(["AAA", "BBB"])
    source.running = {t: [fifteen(9, 30, 80.0), fifteen(10, 30, 84.0)] for t in ("AAA", "BBB")}
    c = client(source, tmp_path, now=now)
    got = c.with_session(lambda s: alerts.fetch_live_prices(
        s, ["NASDAQ:AAA", "NYSE:BBB", "NYSE:NONE"], TODAY, "America/New_York", measure_delay=True))
    assert got["prices"] == {"NASDAQ:AAA": 84.0, "NYSE:BBB": 84.0}
    assert got["closes"]["NASDAQ:AAA"] == pytest.approx(source.price("AAA", LAST)) and got["delay_min"] == 16.0
    bars = c.with_session(lambda s: alerts.fetch_bars(s, ["NASDAQ:AAA"], TODAY))["NASDAQ:AAA"]
    assert bars["timestamp"].iloc[-1].date() == TODAY and bars["close"].iloc[-1] == 84.0 and len(bars) == 260
    news = c.with_session(lambda s: alerts.fetch_news(s, ["NASDAQ:AAA"], ny(10)))
    assert news["NASDAQ:AAA"]["title"] == "AAA wins a contract"
    assert "Wire" in alerts.news_line(news["NASDAQ:AAA"])


def test_the_pre_market_report_and_the_index_funds(tmp_path, monkeypatch):
    symbols = ["NASDAQ:UP", "NYSE:DOWN", "NYSE:THIN", "NYSE:CALM"]
    source = FakeSource([s.split(":")[1] for s in symbols] + ["SPY", "QQQ", "IWM", "DIA"])
    close = {t: source.price(t, LAST) for t in source.tickers}
    source.running = {"UP": [fifteen(7, 0, close["UP"] * 1.08, 500000)],
                      "DOWN": [fifteen(7, 0, close["DOWN"] * 0.93, 500000)],
                      "THIN": [fifteen(7, 0, close["THIN"] * 1.20, 100)],
                      "CALM": [fifteen(7, 0, close["CALM"] * 1.01, 900000)],
                      "SPY": [fifteen(7, 0, close["SPY"] * 1.02, 1)]}
    c = client(source, tmp_path, now=ny(8), universe=universe_frame(symbols))
    cfg = UniverseSettings(min_avg_volume=1e6)
    got = c.with_session(lambda s: premarket.fetch_movers(s, cfg, (0,), min_pct=4, min_volume=300000))
    assert [m["symbol"] for m in got["up"]] == ["NASDAQ:UP"] and [m["symbol"] for m in got["down"]] == ["NYSE:DOWN"]
    assert got["up"][0]["change_pct"] == pytest.approx(8.0) and got["up"][0]["name"] == "Company NASDAQ:UP"
    assert got["stale"] == 0 and len(source.asked) == 1                     # one set of prices for both sides
    indexes = c.with_session(lambda s: explain.fetch_indexes(s, (0,)))
    assert explain.moves(indexes, premarket=True) == {"SPY": 2.0}
    monkeypatch.setattr(run, "make_tradingview", lambda *a, **k: c)
    monkeypatch.setattr(run, "_target", lambda s: LAST)
    checked = run._passes_check(load_settings(), symbols, ny(8))            # prices.yml: counts, nothing sent
    assert (checked["up"], checked["down"], checked["index_line"]) == (1, 1, True)
    assert checked["live_prices"] == checked["live_asked"] == 4 and checked["report_letters"] > 100
    assert all(isinstance(v, (int, float)) for v in checked.values())

    source.pre_market_volume = False                                        # Yahoo: refuse, never "no movers"
    with pytest.raises(ToolFailed):
        client(source, tmp_path, now=ny(8), universe=universe_frame(symbols)).with_session(
            lambda s: premarket.fetch_movers(s, cfg, (0,), min_pct=4, min_volume=300000))


def test_only_the_bots_own_list_can_be_edited(tmp_path):
    lists.save_snapshot(tmp_path, {"watchlists": [
        {"id": 1, "name": "mine", "symbols": ["###TECH", "NASDAQ:AAA", "NYSE:BBB"]},
        {"id": 9, "name": "bot", "symbols": ["NYSE:OLD"]}]}, exclude={"9"})
    c = client(FakeSource([]), tmp_path)
    assert c.with_session(lambda s: watchlist.fetch(s, "1", (0,))) == ("mine", ["NASDAQ:AAA", "NYSE:BBB"])

    async def sync(which, wanted, managed):
        async with c.own_list_session("9", "bot list") as s:
            return await setups_list.sync(s, which, wanted, managed, (0,))

    import asyncio
    assert asyncio.run(sync("9", ["NYSE:X", "NYSE:Y"], []))["added"] == 2
    assert asyncio.run(sync("9", ["NYSE:Y"], ["NYSE:X", "NYSE:Y"])) == {"added": 0, "removed": 1, "others": 0}
    assert json.loads(lists.bot_path(tmp_path).read_text())["symbols"] == ["NYSE:Y"]
    with pytest.raises(ToolFailed):
        asyncio.run(sync("1", ["NYSE:X"], []))
    payload = c.with_session(lambda s: s.call_tool(setups_list.LISTS, {})).structured_content
    assert setups_list.owner_symbols(payload, exclude={"9"}, exchanges=("NASDAQ",)) == ["NASDAQ:AAA"]


# --------------------------------------------------------------- the owner's messages
@pytest.mark.parametrize("text, expected", [
    ("רשימה", ("show", [])), ("הרשימות?", ("show", [])), ("הוסף NVDA", ("add", ["NVDA"])),
    ("הוסף nvda, amd brk-b", ("add", ["NVDA", "AMD", "BRK.B"])), ("+ $tsla", ("add", ["TSLA"])),
    ("הסר NASDAQ:NVDA", ("remove", ["NASDAQ:NVDA"])), ("תמחק AMD", ("remove", ["AMD"])),
    ("הוסף את אנבידיה", ("help", [])), ("שלום", ("help", [])), ("הוסף " + "A " * 31, ("help", []))])
def test_the_owners_words(text, expected):
    assert lists.command(text) == expected


def test_the_owners_edits():
    known = {"NVDA": "NASDAQ:NVDA", "KO": "NYSE:KO"}.get
    text, changed = lists.answer("הוסף NVDA KO QQQQ", [], "7", resolve=known)
    assert changed == [{"id": "7", "name": "הרשימה שלי", "symbols": ["NASDAQ:NVDA", "NYSE:KO"]}]
    assert "NVDA, KO" in text and "QQQQ" in text
    other = {"id": "8", "name": "more", "symbols": ["NASDAQ:NVDA"]}
    text, after = lists.answer("הסר NVDA", [*changed, other], "7", resolve=known)
    assert [one["symbols"] for one in after] == [["NYSE:KO"], []] and changed[0]["symbols"][0] == "NASDAQ:NVDA"
    assert lists.answer("הסר ZZZ", after, "7", resolve=known)[1] is None
    shown, none = lists.answer("רשימה", after, "7", resolve=known, bot_symbols=["NASDAQ:AMD"])
    assert none is None and "KO" in shown and "AMD" in shown
    said, empty = lists.answer("מחק הכל", after, "7", resolve=known)               # the whole of it, by the owner's word
    assert empty == [{"id": "7", "name": "הרשימה שלי", "symbols": []}] and "(1 " in said
    assert lists.answer("תמחק את כל המניות", empty, "7", resolve=known)[1] is None  # empty already
    three = [{"id": i, "name": n, "symbols": ["NYSE:KO"]} for i, n in enumerate(["Blue Ideas", "Long-term", "Old", ""])]
    said, left = lists.answer("מחק הכל חוץ מ: blue ideas, Longterms", three, "7", resolve=known)
    assert left == three[:2] and "Blue Ideas, Long-term" in said and "2 " in said
    said, left = lists.answer("מחק הכל חוץ מ Blue Ideas, Garden", three, "7", resolve=known)
    assert left is None and "Garden" in said                                       # a name it does not know: nothing goes
    assert lists.answer("מחק הכל חוץ מ: old", three[2:3], "7", resolve=known)[1] is None
    assert lists.command("מחק ALL") == ("remove", ["ALL"])                          # a stock's name, not "everything"


class FakeGitHub:
    def __init__(self, files):
        self.files, self.branches, self.calls, self.before_save = files, {"main"}, [], []

    def __call__(self, method, url, token, body=None):
        self.calls.append((method, url))
        if method == "GET" and "/git/ref/" in url:
            return 200, {"object": {"sha": "abc"}}
        if method == "POST":
            self.branches.add(body["ref"].split("/")[-1])
            return 201, {}
        if method == "PUT":
            if self.before_save:
                self.before_save.pop()()
                return 409, None
            if body["branch"] not in self.branches:
                return 404, None
            self.files[(body["branch"], "lists.json")] = json.loads(base64.b64decode(body["content"]))
            return 200, {}
        path, branch = re.search(r"/contents/(.+)\?ref=(.+)$", url).groups()
        if (branch, path) not in self.files:
            return 404, None
        return 200, {"sha": "v1", "content": base64.b64encode(json.dumps(self.files[(branch, path)]).encode()).decode()}


def test_a_list_message_end_to_end(tmp_path, monkeypatch, capsys):
    import tascreen.notify

    github = FakeGitHub({("main", "data/lists.json"): {"lists": [{"id": "170201612", "name": "שלי", "symbols": ["NYSE:KO"]}]},
                         ("main", "data/prices.json"): {"active": "tradingview"}})
    said = []
    monkeypatch.setattr(lists, "remote_from_environment", lambda: lists.Remote("t", github))
    monkeypatch.setattr(companies, "directory", lambda **k: {"NVDA": ("NASDAQ:NVDA", "x")})
    monkeypatch.setattr(tascreen.notify.Telegram, "send", lambda self, text, **k: said.append((self.chat_id, text)))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:x")
    monkeypatch.setenv("TELEGRAM_OWNER_GROUP_ID", "-77")
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"inputs": {"text": "הוסף NVDA"}}), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    settings = load_settings()
    object.__setattr__(settings.prices, "source", "auto")

    saved_now = lambda: github.files[("lists", "lists.json")]["lists"][0]["symbols"]  # noqa: E731
    assert run.ci_list(settings) == 0 and "טריידינגוויו" in said[-1][1]          # before the change of source
    github.files[("main", "data/prices.json")]["active"] = "market"
    monkeypatch.setenv("LISTS_ADDED", str(tmp_path / "added.json"))
    assert run.ci_list(settings) == 0 and said[-1][0] == "-77" and "NVDA" in said[-1][1]
    saved = github.files[("lists", "lists.json")]["lists"]
    assert saved == [{"id": "170201612", "name": "שלי", "symbols": ["NYSE:KO", "NASDAQ:NVDA"]}]
    assert json.loads((tmp_path / "added.json").read_text()) == {"NASDAQ:NVDA": "x"}         # its analysis is next
    event.write_text(json.dumps({"inputs": {"text": "הסר KO"}}), encoding="utf-8")      # another edit saved in between stays
    monkeypatch.setattr("time.sleep", lambda s: None)
    github.before_save.append(lambda: github.files[("lists", "lists.json")]["lists"][0]["symbols"].insert(0, "NASDAQ:AMD"))
    assert run.ci_list(settings) == 0 and saved_now() == ["NASDAQ:AMD", "NASDAQ:NVDA"]
    # from the app: a ticker it did not know, into its list, beside a section and a flag that stay
    mine = github.files[("lists", "lists.json")]
    mine["flags"], mine["lists"][0]["symbols"] = {"NASDAQ:AMD": "red"}, ["###Chips", "NASDAQ:AMD"]
    told = len(said)
    event.write_text(json.dumps({"inputs": {"text": json.dumps({"list": "170201612", "add": ["NVDA"], "analyse": ["NASDAQ:AMD"]})}}), encoding="utf-8")
    assert run.ci_list(settings) == 0 and saved_now() == ["###Chips", "NASDAQ:AMD", "NASDAQ:NVDA"] and len(said) == told
    assert github.files[("lists", "lists.json")]["flags"] == {"NASDAQ:AMD": "red"}
    assert set(json.loads((tmp_path / "added.json").read_text())) == {"NASDAQ:NVDA", "NASDAQ:AMD"}
    event.write_text(json.dumps({"inputs": {"text": json.dumps({"list": "170201612", "add": ["ZZZZ"]})}}), encoding="utf-8")
    assert run.ci_list(settings) == 0 and "ZZZZ" in said[-1][1] and said[-1][0] == "app"
    assert lists.Lists(tmp_path, lists.Remote("t", github)).owners()[0]["symbols"] == ["NASDAQ:AMD", "NASDAQ:NVDA"]
    printed = capsys.readouterr().out
    assert "list: changed" in printed and "NVDA" not in printed               # the log is public
    assert lists.Lists(tmp_path, lists.Remote("t", github)).get("170201612")["symbols"][-1] == "NASDAQ:NVDA"


# ------------------------------------------------------------------------ the universe
def test_market_caps_are_carried_by_the_price(tmp_path):
    store, source = Store(tmp_path), FakeSource(["BIG", "GREW", "FELL", *(f"S{i}" for i in range(8))], days=120)
    old = date(2026, 9, 1)
    same = [f"NYSE:S{i}" for i in range(8)]
    first = universe_frame(["NYSE:BIG", "NYSE:GREW", "NYSE:FELL", "NYSE:GONE", *same], cap=5e9)
    store.write_universe(old, first, {})
    real = source.price
    factor = {"BIG": 1.0, "GREW": 2.0, "FELL": 0.4}
    source.price = lambda t, d: 100.0 * (factor.get(t, 1.0) if d > old else 1.0)
    frame, summary = companies.refresh(store, source, 4e9, now=ny(17))
    caps = dict(zip(frame["symbol"], frame["market_cap"]))
    assert caps == {"NYSE:GREW": pytest.approx(1e10), **{s: pytest.approx(5e9) for s in ["NYSE:BIG", *same]}}
    assert frame["sector"].eq("Synthetic").all() and frame["avg_volume"].eq(2e6).all()
    assert summary["out"] == 2 and summary["kept"] == 10 and frame["tv_rsi"].isna().all()
    # a day later the new caps are the base: nothing is carried twice
    store.write_universe(TODAY, frame, summary)
    again, _ = companies.refresh(store, source, 4e9, now=ny(17))
    assert again["market_cap"].tolist() == frame["market_cap"].tolist()
    source.price = real


def test_the_average_volume_is_over_the_sessions_asked_for(tmp_path):
    """Owner, 2026-12-23: 30 sessions instead of 10, so that a quiet fortnight does not drop a stock."""
    store = Store(tmp_path)
    first = universe_frame(["NYSE:QUIET"], cap=8e9).rename(columns={"avg_volume": "avg_volume_10d"})
    store.universe_dir.mkdir(parents=True)
    first.to_parquet(store.universe_dir / "2026-09-20.parquet", index=False)       # a file of the old kind
    assert store.latest_universe()[1]["avg_volume"].tolist() == [2e6]

    class Quiet(FakeSource):
        def daily(self, tickers, start, end):
            out = super().daily(tickers, start, end)
            for bar in out["QUIET"][-10:]:
                bar["v"] = 0.5e6                      # the last two weeks: a quarter of the usual
            return out

    source = Quiet(["QUIET"], days=120)
    volume = {n: companies.refresh(store, source, 5e9, now=ny(17), volume_days=n)[0]["avg_volume"].iloc[0]
              for n in (10, 30)}
    assert volume == {10: 0.5e6, 30: pytest.approx(1.5e6)}
    assert min(start for _, start in source.asked) <= TODAY - timedelta(days=50)     # enough days for 30 sessions
    store.write_universe(TODAY, companies.refresh(store, source, 5e9, now=ny(17), volume_days=30)[0], {})
    assert list(pd.read_parquet(store.universe_dir / f"{TODAY.isoformat()}.parquet").columns) == list(UNIVERSE.columns)


def test_a_refresh_that_loses_the_universe_is_refused(tmp_path):
    store = Store(tmp_path)
    store.write_universe(date(2026, 9, 1), universe_frame([f"NYSE:S{i}" for i in range(10)]), {})
    with pytest.raises(ProviderError, match="refused"):
        companies.refresh(store, FakeSource(["S1", "S2"]), 5e9, now=ny(17))


def test_new_listings_only_in_dollars_and_each_looked_up_once(tmp_path):
    store = Store(tmp_path)
    store.write_universe(date(2026, 9, 1), universe_frame(["NYSE:BIG"]), {})
    asked = []
    answers = {"IPO": {"currency": "USD", "marketCapitalization": 9000, "finnhubIndustry": "Tech", "name": "Ipo Inc"},
               "ADR": {"currency": "TWD", "marketCapitalization": 9e9}, "TINY": {"currency": "USD", "marketCapitalization": 5}}

    def opener(url, headers):
        assert headers["X-Finnhub-Token"] == "K" and "K" not in url
        if "calendar" in url:
            return b'{"earningsCalendar": []}'
        asked.append(url.split("symbol=")[1])
        return json.dumps(answers[asked[-1]]).encode()

    finnhub = companies.Finnhub("K", Http("finnhub", headers={"X-Finnhub-Token": "K"}, opener=opener))
    listed = {"BIG": ("NYSE:BIG", "Big"), "IPO": ("NASDAQ:IPO", "Ipo Inc. Common Stock"), "ADR": ("NYSE:ADR", "Adr"),
              "TINY": ("AMEX:TINY", "Tiny"), "IPOW": ("NASDAQ:IPOW", "Ipo Inc. Warrant")}
    source = FakeSource(["BIG", "IPO"])
    frame, summary = companies.refresh(store, source, 5e9, finnhub=finnhub, now=ny(17), listed=listed)
    assert sorted(asked) == ["ADR", "IPO", "TINY"] and summary["new_listings"] == 1
    assert set(frame["symbol"]) == {"NYSE:BIG", "NASDAQ:IPO"}
    companies.refresh(store, source, 5e9, finnhub=finnhub, now=ny(17), listed=listed)
    assert len(asked) == 3


def test_the_day_of_the_next_report_moves_on(tmp_path):
    """TODAY is after the close: this morning's report is behind, this evening's is not."""
    names = ["NYSE:PAST", "NYSE:FAR", "NYSE:MORN", "NYSE:EVE", "NYSE:SOON", "NYSE:NONE"]
    far, soon = (TODAY + timedelta(days=60)).isoformat(), TODAY + timedelta(days=1)
    rows = universe_frame(names).assign(next_earnings=["2026-01-02", far, TODAY.isoformat(), None, far, None])
    asked = []

    def opener(url, headers):
        day = url.split("from=")[1][:10]
        asked.append(day)
        assert f"to={day}" in url
        reports = {TODAY.isoformat(): [("MORN", "bmo"), ("EVE", "amc")], soon.isoformat(): [("SOON", "bmo"), ("OTHER", "")]}
        return json.dumps({"earningsCalendar": [{"symbol": s, "hour": h, "date": day} for s, h in reports.get(day, [])]}).encode()

    finnhub = companies.Finnhub("K", Http("finnhub", opener=opener))
    def after(source):
        days = companies.next_reports(rows, source, TODAY)["next_earnings"]
        return {name: None if pd.isna(day) else day for name, day in zip(names, days)}

    assert after(finnhub) == {"NYSE:PAST": None, "NYSE:FAR": far, "NYSE:MORN": TODAY.isoformat(), "NYSE:EVE": TODAY.isoformat(),
                   "NYSE:SOON": soon.isoformat(), "NYSE:NONE": None}
    assert len(asked) == 10 and all(date.fromisoformat(d).weekday() < 5 for d in asked)
    # no calendar: a day that passed is still cleared, the rest stays
    down = companies.Finnhub("K", Http("finnhub", opener=lambda *a: b"[]"))
    for source in (None, down):
        assert after(source)["NYSE:PAST"] is None and after(source)["NYSE:SOON"] == far


def test_the_symbol_directory():
    pad = "".join(f"P{i}|Pad|Q|N|N|100|N|N\n" for i in range(1000))
    files = {"nasdaqlisted.txt": "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
             "AAA|Aaa Inc|Q|N|N|100|N|N\nZTEST|Test|Q|Y|N|100|N|N\nQQQ|Fund|G|N|N|100|Y|N\n" + pad + "File Creation Time: 1|||||||",
             "otherlisted.txt": "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"
             "BRK.B|Berkshire|N|BRK.B|N|100|N|BRK.B\nSPY|Fund|P|SPY|Y|100|N|SPY\n"}
    get = lambda url: files[url.rsplit("/", 1)[1]]  # noqa: E731
    found = companies.directory(get)
    assert found["AAA"][0] == "NASDAQ:AAA" and found["BRK.B"][0] == "NYSE:BRK.B"
    assert not {"ZTEST", "QQQ", "SPY"} & set(found) and companies.directory(get, funds=True)["SPY"][0] == "AMEX:SPY"


# ------------------------------------------------------------------ the change of source
def stored_universe(tmp_path, n=6, last=LAST):
    store, symbols = Store(tmp_path), [f"NASDAQ:S{i}" for i in range(n)]
    tv = FakeSource([s.split(":")[1] for s in symbols], last=last)
    update_all(client(tv, tmp_path, now=ny(17, day=last)), job(store, now=ny(17, day=last)), symbols, progress=lambda s: None)
    return store, symbols, tv


def detect(bars, symbol):
    return {(symbol, round(float(bars["close"].iloc[-1]), 2))}


def test_the_source_changes_after_three_good_nights_in_a_row(tmp_path):
    days = trading_days(TODAY, 5)
    for i, day in enumerate(days):
        store, symbols, tv = stored_universe(tmp_path, last=day)
        source = FakeSource([s.split(":")[1] for s in symbols], last=day)
        if i == 1:
            source.scale = 1.01                                      # a night that disagrees starts the count again
        got = shadow.night(store, source, symbols, day, good_nights=3, detect=detect)
        assert got["good"] is (i != 1) and shadow.night(
            store, source, symbols, day, good_nights=3, detect=detect)["status"] == (
            "switched" if i == 4 else "compared already")
        assert shadow.active("auto", store.root) == ("market" if i == 4 else "tradingview"), i
    assert got["status"] == "switched" and shadow.refetch_due(store.root)
    shadow.refetched(store.root)
    assert not shadow.refetch_due(store.root) and shadow.active("auto", store.root) == "market"
    assert shadow.active("tradingview", store.root) == "tradingview"          # the way back
    assert not re.search(r"S\d", json.dumps(got))                             # counts only: a public log


@pytest.mark.parametrize("scale, listed, status", [
    (1.0, True, "switched"), (1.01, True, "the comparison is not good enough"),
    (1.0, False, "the owner's lists were not read"), (1.0, "spent", "switched"),
    (1.0, "spent, none kept", "the owner's lists were not read")])
def test_the_change_by_hand(tmp_path, monkeypatch, capsys, scale, listed, status):
    store, symbols, _ = stored_universe(tmp_path)
    settings = load_settings()
    object.__setattr__(settings.prices, "source", "auto")
    object.__setattr__(settings.paths, "data", str(tmp_path))
    object.__setattr__(settings.paths, "logs", str(tmp_path / "logs"))
    object.__setattr__(settings.flow, "enabled", False)
    source = FakeSource([s.split(":")[1] for s in symbols], last=LAST)
    source.scale = scale
    bots = settings.setups_list.id
    payload = {"watchlists": [{"id": bots, "name": "bot", "symbols": ["NASDAQ:S1", "NASDAQ:HAND"]}]
               + ([{"id": "9", "name": "mine", "symbols": ["NASDAQ:S2"]}] if listed else [])}

    class Old:
        def with_session(self, work):
            if str(listed).startswith("spent"):
                quota_spent(datetime.now(timezone.utc) + timedelta(hours=9))     # as a real answer does
                raise QuotaExhausted("no calls left today")
            return payload

    if listed == "spent":                                            # as last kept by the live watch and the night
        watchlist.write(tmp_path, {"id": "9", "name": "mine", "symbols": ["NASDAQ:S2"], "day": "2026-11-30"})
        setups_list.write(tmp_path, {"entries": [{"symbol": "NASDAQ:S1"}], "managed": ["NASDAQ:S1", "NASDAQ:OLD"]})
    frame = pd.DataFrame({"symbol": symbols})
    monkeypatch.setattr(run, "make_tradingview", lambda *a, **k: Old())
    monkeypatch.setattr(run, "make_market", lambda *a: client(source, tmp_path))
    monkeypatch.setattr(run, "usable_universe", lambda *a, **k: (LAST, frame))
    monkeypatch.setattr(run, "_target", lambda s: LAST)
    monkeypatch.setattr(run, "_pattern_keys", detect)
    monkeypatch.setattr(run, "update", lambda s, limit: shadow.refetched(tmp_path) or 0)
    monkeypatch.setattr(Store, "scan_days", lambda self: [LAST])
    monkeypatch.setattr(Store, "read_scan", lambda self, day: (None, None, {"detections": 3}))
    try:
        code = run.switch_now(settings)
    finally:
        alerts.use_own_data(False)
    text = capsys.readouterr().out
    out = json.loads(text)
    assert quota_back() is None                          # or our own source would not be asked either
    assert out["status"] == status and (code == 0) is (status == "switched"), out
    assert shadow.active("auto", tmp_path) == ("market" if code == 0 else "tradingview")
    assert "NASDAQ" not in text                                      # counts only: a public log
    if code == 0:
        kept = lists.Lists(tmp_path)
        assert kept.get(bots)["symbols"] == ["NASDAQ:S1"] + ["NASDAQ:HAND"] * (listed is True)
        assert kept.owners()[0]["id"] == "9" and shadow.read(tmp_path)["lists_pending"] is (listed == "spent")
    if listed == "spent":
        # the next night: the rest of his lists, and what he had added to the bot's by hand
        listed = True
        payload["watchlists"][0]["symbols"].append("NASDAQ:OLD")     # the bot's own, no longer wanted
        payload["watchlists"].append({"id": "10", "name": "more", "symbols": ["NYSE:M"]})
        remote = FakeRemote({"lists": [{"id": "9", "name": "mine", "symbols": ["NASDAQ:EDITED"]}]})
        monkeypatch.setattr(lists, "remote_from_environment", lambda: remote)
        assert run._import_lists(settings, store) == {"status": "imported", "lists": 2}
        assert remote.data == {"lists": [{"id": "9", "name": "mine", "symbols": ["NASDAQ:EDITED"]},
                                         {"id": "10", "name": "more", "symbols": ["NYSE:M"]}]}
        assert lists.Lists(tmp_path).get(bots)["symbols"] == ["NASDAQ:S1", "NASDAQ:HAND"]
        assert not shadow.read(tmp_path)["lists_pending"] and shadow.active("auto", tmp_path) == "market"
    # the same work once more, after a fix: only once the source is ours
    capsys.readouterr()
    monkeypatch.setattr(lists, "remote_from_environment", lambda: None)
    assert run.refetch_now(settings) == (0 if code == 0 else 1)
    assert json.loads(capsys.readouterr().out)["status"] == ("done" if code == 0 else "not done")
    assert not shadow.refetch_due(tmp_path)


class FakeRemote:
    def __init__(self, data):
        self.data = data

    def read(self, *a):
        return json.loads(json.dumps(self.data)), "v1"

    def write(self, data, version):
        assert version == "v1"
        self.data = data


def test_what_makes_a_night_not_good(tmp_path):
    store, symbols, _ = stored_universe(tmp_path)
    names = [s.split(":")[1] for s in symbols]

    def night(source):
        shadow.path(store.root).unlink(missing_ok=True)
        return shadow.night(store, source, symbols, LAST, good_nights=1, detect=detect)

    assert night(FakeSource(names))["good"]
    one_exchange = FakeSource(names)
    one_exchange.volume = 0.03                                      # a few percent of the market's volume
    assert not night(one_exchange)["good"]
    assert not night(FakeSource(names[:4]))["good"]                 # stocks missing
    assert not night(FakeSource(names, last=date(2026, 11, 27)))["good"]     # tonight's session missing

    class Refused(FakeSource):
        def daily(self, *a):
            raise ToolFailed("403")

    backup = FakeSource(names)
    backup.name = "yahoo"
    got = night(WithBackup(Refused(names), backup))                 # the free plan refused, the backup answered
    assert got["source"] == "yahoo" and got["same"] == 1.0 and not got["good"]


def test_the_settings_follow_the_source(tmp_path, monkeypatch):
    settings = load_settings()
    object.__setattr__(settings.paths, "data", str(tmp_path))
    assert settings.prices.source == "market"               # said in config.yaml: the news loop has no state file
    object.__setattr__(settings.prices, "source", "auto")
    assert run.with_feed(settings) is settings
    shadow.path(tmp_path).write_text(json.dumps({"active": "market", "refetch": True}), encoding="utf-8")
    try:
        own = run.with_feed(settings)
        assert own.bars.batch is False and own.bars.max_calls == 0 and own.alerts.live_interval_minutes == 5
        assert isinstance(run.make_market(own), MarketClient)
        assert setups_list.message({"events": [{"symbol": "NYSE:A", "what": "removed", "reason": "stale"}]}).startswith(
            "📋 <b>רשימת הסטאפים של הבוט עודכנה")
        assert alerts._link("NYSE:BRK.B") == '<a href="https://finance.yahoo.com/chart/BRK-B">BRK.B</a>'
    finally:
        alerts.use_own_data(False)
    assert "tradingview.com" in alerts._link("NYSE:BRK.B")


def test_the_tick_compares_and_a_failure_never_fails_the_night(tmp_path, monkeypatch):
    settings = load_settings()
    object.__setattr__(settings.prices, "source", "auto")
    object.__setattr__(settings.paths, "data", str(tmp_path / "data"))
    object.__setattr__(settings.paths, "logs", str(tmp_path / "logs"))
    for section, key in (("flow", "enabled"), ("alerts", "enabled"), ("setups_list", "enabled"), ("research", "enabled")):
        object.__setattr__(getattr(settings, section), key, False)
    monkeypatch.setattr(run, "_market_snapshot", lambda *a: "off")
    monkeypatch.setattr(run, "update", lambda *a, **k: 0)
    monkeypatch.setattr(run, "_prices_night", lambda *a: 1 / 0)
    run.ci_tick(settings, None, 1)
    summary = json.loads((tmp_path / "logs" / "ci_summary.json").read_text())
    assert summary["prices"] == {"status": "failed", "error": "ZeroDivisionError"} and "failed_steps" not in summary


@pytest.mark.parametrize("bad", [{"source": "x"}, {"good_nights": 0}, {"delay_minutes": 5}])
def test_bad_settings_are_refused(bad):
    with pytest.raises(ConfigError):
        PricesSettings(**bad)


def test_public_workflows_never_print_the_owners_message():
    from pathlib import Path

    text = (Path(run.__file__).parent / ".github" / "workflows" / "lists.yml").read_text(encoding="utf-8")
    assert "inputs.text" not in text and "github.event" not in text
