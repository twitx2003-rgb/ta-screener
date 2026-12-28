"""The owner's own price alerts, and all of their lists in the live watch. Made-up stocks."""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import date, datetime, timedelta, timezone

import pytest

import run
from tascreen import alerts, notify, price_alerts, watchlist
from tascreen.errors import ProviderError
from tascreen.market import lists
from tascreen.store import Store

DAY = date(2026, 12, 29)


class Branch:
    """lists.Remote's read and write over dictionaries; `moves`: writes another edit comes before."""

    def __init__(self, files, moves=0, broken=False):
        self.files, self.moves, self.broken = files, moves, broken

    def read(self, branch="lists", path="lists.json"):
        if self.broken:
            raise ProviderError("no answer")
        return self.files.get((branch, path)), "v"

    def write(self, data, sha, path="lists.json", message=""):
        if self.moves:
            self.moves -= 1
            raise lists.Moved("409")
        self.files[("lists", path)] = data


class Bot:
    def __init__(self):
        self.said = []

    def send(self, text, html=False):
        self.said.append(text)


def alert(n, symbol, price, side):
    return {"id": f"p{n}", "symbol": symbol, "price": price, "side": side, "made": "2026-12-28T10:00:00Z"}


ALERTS = [alert(1, "NASDAQ:AAA", 50.0, "up"), alert(2, "NASDAQ:AAA", 40.0, "down"), alert(3, "NYSE:BBB", 10.0, "down")]


def test_an_alert_is_reached_at_its_price_or_past_it():
    ids = lambda prices: [a["id"] for a in price_alerts.reached(ALERTS, prices)]  # noqa: E731
    assert ids({"NASDAQ:AAA": 49.99}) == [] and ids({"NASDAQ:AAA": 50.0}) == ["p1"] and ids({"NASDAQ:AAA": 39.0, "NYSE:BBB": 9.5}) == ["p2", "p3"]
    assert price_alerts.clean({"alerts": [*ALERTS, {"id": "x"}, {**ALERTS[0], "price": "abc"}, {**ALERTS[0], "side": "?"}]}) == ALERTS
    assert price_alerts.clean(None) == price_alerts.clean({"alerts": None}) == []
    text = price_alerts.message(ALERTS[1], 39.5)
    assert "AAA ירדה ל-39.50" in text and "40.00" in text and "NASDAQ" not in text


def test_the_told_ones_leave_the_file_whatever_came_in_between():
    files = {("lists", price_alerts.FILE): {"alerts": list(ALERTS), "more": 1}}
    book = price_alerts.Book(Branch(files, moves=2))
    assert [a["id"] for a in book.read()] == ["p1", "p2", "p3"]
    assert book.remove(["p1"]) and files[("lists", price_alerts.FILE)] == {"alerts": ALERTS[1:], "more": 1}
    book.read()
    book.remote.broken = True
    assert book.read() == ALERTS[1:] and book.remove(["p2"]) is False           # GitHub is away: the last ones read
    assert price_alerts.Book(None).read() == []


def test_an_alert_is_told_once_even_when_it_cannot_be_taken_off(tmp_path, monkeypatch):
    bot, store = Bot(), Store(tmp_path)
    monkeypatch.setattr(notify, "owner_from_environment", lambda: bot)
    book, sent = price_alerts.Book(Branch({}, broken=True)), {}
    for _ in range(2):
        run._price_alerts(None, book, ALERTS, {"NASDAQ:AAA": 51.0}, store, DAY, sent)
    assert len(bot.said) == 1 and sent["price_alerts"] == ["p1"]
    assert alerts.read_sent(store, DAY)["price_alerts"] == ["p1"]


def test_a_send_that_failed_is_tried_again_and_old_prices_do_not_count(tmp_path, monkeypatch):
    class Down:
        def send(self, text, html=False):
            raise ProviderError("the app did not take it")

    files, store, sent = {("lists", price_alerts.FILE): {"alerts": list(ALERTS)}}, Store(tmp_path), {}
    book, prices = price_alerts.Book(Branch(files)), {"NASDAQ:AAA": 51.0}
    monkeypatch.setattr(notify, "owner_from_environment", lambda: Down())
    assert run._price_alerts(None, book, ALERTS, prices, store, DAY, sent) == 0
    monkeypatch.setattr(notify, "owner_from_environment", lambda: Bot())
    assert run._price_alerts(None, book, ALERTS, prices, store, DAY, sent) == 1
    assert [a["id"] for a in files[("lists", price_alerts.FILE)]["alerts"]] == ["p2", "p3"]
    at = datetime(2026, 12, 28, 10, 10, tzinfo=timezone.utc)                   # ten minutes after they were made
    assert price_alerts.settled(ALERTS, at) == [] and price_alerts.settled(ALERTS, at + timedelta(minutes=6)) == ALERTS


def test_the_live_watch_tells_a_price_alert_on_a_stock_that_is_on_no_list(tmp_path, monkeypatch):
    import json

    import tascreen.market_hours as hours
    from scan_setup import LIVE_PRICE
    from test_alerts import _live_setup

    settings, store, view, session = _live_setup(tmp_path)
    made, bot = {**ALERTS[0], "symbol": "NYSE:ELSE", "price": LIVE_PRICE - 1}, Bot()
    files, asked = {("lists", price_alerts.FILE): {"alerts": [made]}}, []

    class Session:
        async def call_tool(self, tool, arguments):
            raise ProviderError("only the prices are here")

    class Client:
        def with_session(self, work):
            return asyncio.run(work(Session()))

    async def prices(session_, watch, day, tz, **kw):
        asked.append(list(watch))
        return {"prices": dict.fromkeys(watch, LIVE_PRICE), "seconds": [0.1], "failed": 0, "delay_min": None}

    def bounds(day, tz):
        now = datetime.now(timezone.utc)
        return now, now + timedelta(seconds=0.3)

    monkeypatch.setattr(run, "make_tradingview", lambda s: Client())
    monkeypatch.setattr(run, "_session_move", lambda *a, **k: None)
    monkeypatch.setattr(alerts, "fetch_live_prices", prices)
    monkeypatch.setattr(price_alerts, "remote_from_environment", lambda: Branch(files))
    monkeypatch.setattr(notify, "from_environment", lambda: Bot())
    monkeypatch.setattr(notify, "owner_from_environment", lambda: bot)
    monkeypatch.setattr(hours, "live_session", lambda now, **kw: session)
    monkeypatch.setattr(hours, "session_bounds", bounds)
    assert run.ci_live(settings, 345) == 0
    summary = json.loads((settings.log_dir / "live_summary.json").read_text(encoding="utf-8"))
    assert "NYSE:ELSE" in asked[0] and summary["price_alerts"] == 1 and "ELSE" not in json.dumps(summary)
    assert len([x for x in bot.said if "ELSE עלתה ל" in x]) == 1 and files[("lists", price_alerts.FILE)]["alerts"] == []


def test_every_list_of_the_owner_is_followed(tmp_path, monkeypatch):
    from tascreen.config import Settings, WatchlistSettings

    settings = dataclasses.replace(Settings(root=tmp_path), watchlist=WatchlistSettings(id="1"))
    store = Store(settings.data_dir)
    files = {("lists", "lists.json"): {"lists": [{"id": "1", "symbols": ["NASDAQ:AAA", "###Chips", "NYSE:BRK.B"]},
                                                 {"id": "2", "symbols": ["NASDAQ:AAA", "AMEX:FND", "CME_MINI:ES1!", "BITSTAMP:BTCUSD"]}]}}
    monkeypatch.setattr(lists, "remote_from_environment", lambda: Branch(files))
    monkeypatch.setattr(run, "_feed", lambda s: "market")
    assert run._holdings(settings, store, None, DAY) == ["NASDAQ:AAA", "NYSE:BRK.B", "AMEX:FND"]
    assert run._saved_holdings(settings) == ["AAA", "BRK.B", "FND"]            # the news desk reads what was kept
    files[("lists", "lists.json")] = {"lists": []}
    assert run._holdings(settings, store, None, DAY) == []                     # an edit during the session counts


@pytest.mark.parametrize("text, found", [("AI spending is up NOW", []), ("$AI and $NOW jump", ["AI", "NOW"]), ("NVDX jumps", ["NVDX"]),
                                         ("Fed keeps rates ON hold", [])])
def test_a_ticker_that_is_a_word_counts_only_as_a_cashtag(text, found):
    assert watchlist.mentions(text, ["AI", "NOW", "ON", "NVDX"]) == found
