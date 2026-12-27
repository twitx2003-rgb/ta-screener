"""Breakout alerts: the evening report's lists, ranking, messages and send-once rule
(made-up stocks and prices)."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from tascreen import alerts, github
from tascreen.alerts import (bullish_breakouts, evening_messages, evening_report, hit_rates,
                             on_the_verge, read_sent)
from tascreen.config import AlertsSettings
from tascreen.store import Store
from tascreen.web.data import ScanView

DAY = date(2026, 3, 20)
POINTS = json.dumps([{"date": "2026-02-02", "price": 90.0}, {"date": "2026-02-20", "price": 100.0},
                     {"date": "2026-03-06", "price": 91.0}])


def _det(symbol, pattern, status, direction, *, day=DAY, breakout=100.0, target=110.0, trigger=None):
    return {"symbol": symbol, "family": "chart", "pattern": pattern, "name_he": f"שם {pattern}",
            "status": status, "direction": direction, "event_day": day, "start": pd.Timestamp("2026-02-02"),
            "end": pd.Timestamp(day), "breakout_price": breakout, "target": target,
            "trigger_up": trigger if trigger is not None else float("nan"),
            "points_json": POINTS, "lines_json": "[]", "checks_json": "[]"}


def _view() -> ScanView:
    stocks = pd.DataFrame([
        {"symbol": "NYSE:AAA", "close": 101.0, "rel_volume": 1.2, "last_date": "2026-03-20"},
        {"symbol": "NYSE:BBB", "close": 102.0, "rel_volume": 2.5, "last_date": "2026-03-20"},
        {"symbol": "NYSE:CCC", "close": 99.0, "rel_volume": 0.8, "last_date": "2026-03-20"},
        {"symbol": "NYSE:DDD", "close": 50.0, "rel_volume": 1.0, "last_date": "2026-03-20"},
        {"symbol": "NYSE:EEE", "close": 50.0, "rel_volume": 1.0, "last_date": "2026-03-19"}])
    detections = pd.DataFrame([
        _det("NYSE:AAA", "double_bottom", "breakout", "bullish"),
        _det("NYSE:BBB", "ascending_triangle", "breakout", "bullish"),
        _det("NYSE:CCC", "double_top", "breakout", "bearish"),                    # bearish: out
        _det("NYSE:AAA", "rectangle", "breakout", "bullish", day=date(2026, 3, 19)),  # yesterday
        _det("NYSE:DDD", "rectangle", "forming", "either", trigger=50.9),          # 1.8% below
        _det("NYSE:DDD", "flag", "forming", "bullish", trigger=52.0),              # 4% below
        _det("NYSE:EEE", "rectangle", "forming", "bullish", trigger=50.5)])        # stale bar
    return ScanView(DAY, {"symbols_scanned": 5, "symbols_in_universe": 6}, stocks, detections)


def test_the_days_bullish_breakouts_strongest_first_and_the_verge():
    rates = {"double_bottom": 55.0}
    found = bullish_breakouts(_view(), lambda s: None, rates)
    assert [b["symbol"] for b in found] == ["NYSE:BBB", "NYSE:AAA"]      # volume 2.5 before 1.2
    assert found[1]["hit_rate"] == 55.0 and found[1]["invalidation"] == 90.0
    verge = on_the_verge(_view(), 2.0)
    assert [(v["symbol"], v["pattern"]) for v in verge] == [("NYSE:DDD", "rectangle")]
    assert round(verge[0]["gap_pct"], 1) == 1.8


def test_hit_rates_need_enough_decided_cases_and_a_target():
    ledger = pd.DataFrame({"pattern": ["a"] * 4 + ["b"] * 4 + ["c"] * 2,
                           "outcome": ["target", "failed", "target", "open"] * 2 + ["target"] * 2,
                           "target": [1.0] * 4 + [float("nan")] * 4 + [1.0] * 2})
    assert hit_rates(ledger, 3) == {"a": 66.7}              # b has no target, c too few cases


def test_the_messages_are_escaped_linked_and_fit_telegram():
    breakouts = bullish_breakouts(_view(), lambda s: None, {})
    breakouts[0]["name"] = "<b>x</b>"
    verge = on_the_verge(_view(), 2.0) * 80                  # long: split into messages
    messages = evening_messages(DAY, breakouts, verge, verge_pct=2.0,
                                coverage=(5, 6), analyses=["NYSE:BBB"])
    assert all(len(m) <= 4096 for m in messages) and len(messages) >= 1
    text = "\n".join(messages)
    assert "&lt;b&gt;x&lt;/b&gt;" in text and '<a href="https://www.tradingview.com/chart/?symbol=NYSE%3ABBB">BBB</a>' in text
    assert "(נסרקו 5 מתוך 6 מניות)" in text and "ניתוח מלא יגיע" in text and "ועוד 50 באתר" in text
    assert "לא ייעוץ השקעות" in messages[-1] and "(כלל המדידה)" in text
    empty = "\n".join(evening_messages(DAY, [], [], verge_pct=2.0))
    assert "אין היום פריצות שוריות" in empty and "מעקב המסחר" not in empty
    watched = "\n".join(evening_messages(DAY, [], [], verge_pct=2.0,
                                         live_summary={"passes": 78, "watched": 60, "alerts": 3,
                                                       "data_delay_min": 15.5}))
    assert "78 סבבים · 60 מניות במעקב · 3 התראות · עיכוב הנתונים כ-15.5 דק'" in watched


class _Bot:
    def __init__(self):
        self.sent = []

    def send(self, text, html=False):
        self.sent.append(text)


def test_the_report_goes_once_and_starts_the_strongest_analyses(tmp_path):
    store, bot, started = Store(tmp_path), _Bot(), []

    def dispatch(workflow, inputs):
        started.append((workflow, inputs))
        return 204 if inputs["symbol"] == "NYSE:BBB" else 403

    cfg = AlertsSettings(top_analyses=2)
    now = lambda: datetime(2026, 3, 20, 22, tzinfo=timezone.utc)
    first = evening_report(store, _view(), cfg, bot=bot, min_cases=20, dispatch=dispatch,
                           can_dispatch=True, now=now)
    assert first == {"status": "sent", "breakouts": 2, "verge": 1, "analyses": 1, "messages": 1,
                     "intraday_held": 0, "intraday_fell": 0, "charts": 0, "charts_missing": 0}
    assert started == [("analyst.yml", {"symbol": "NYSE:BBB"}), ("analyst.yml", {"symbol": "NYSE:AAA"})]
    assert "AAA" in bot.sent[-1] and "לא הצלחתי" in bot.sent[-1]     # the refused one is told
    assert read_sent(store, DAY)["evening"]["analyses"] == ["NYSE:BBB"]
    again = evening_report(store, _view(), cfg, bot=bot, min_cases=20, dispatch=dispatch,
                           can_dispatch=True, now=now)
    assert again == {"status": "already sent"} and len(started) == 2


def test_the_report_says_which_intraday_breakouts_held_at_the_close(tmp_path):
    from tascreen.alerts import write_sent

    store, bot = Store(tmp_path), _Bot()
    write_sent(store, DAY, {"live": {"NYSE:DDD|rectangle": {"line": 49.0, "price": 49.5},
                                     "NYSE:AAA|double_bottom": {"line": 105.0, "price": 105.4}}})
    result = evening_report(store, _view(), AlertsSettings(top_analyses=0), bot=bot, min_cases=20,
                            dispatch=lambda w, i: 204, can_dispatch=False)
    assert (result["intraday_held"], result["intraday_fell"]) == (1, 1)
    text = "\n".join(bot.sent)
    assert "✅ החזיקה מעל הקו" in text and "DDD</a>" in text        # closed 50.0 above 49.0
    assert "❌ חזרה מתחת לקו" in text and "AAA</a>" in text         # closed 101.0 below 105.0
    assert "live" in read_sent(store, DAY)                         # kept beside the evening entry


def test_the_near_stocks_every_pass_and_the_delay_measure():
    from tascreen.alerts import bar_age_minutes, watch_tiers

    view = _view()
    assert watch_tiers(view, 2.0, 5.0, 10) == (["NYSE:DDD"], [])          # 1.8% away: near
    assert watch_tiers(view, 1.0, 5.0, 10) == ([], ["NYSE:DDD"])
    now = datetime(2026, 3, 20, 15, 0, tzinfo=timezone.utc)
    bar = {"bars": [{"t": int(datetime(2026, 3, 20, 14, 44, tzinfo=timezone.utc).timestamp())}]}
    assert bar_age_minutes(bar, now) == 16.0 and bar_age_minutes({"bars": []}, now) is None


def test_dispatch_posts_the_workflow_and_its_inputs():
    calls = []
    status = github.dispatch("analyst.yml", {"symbol": "NYSE:BBB"}, token=" key\n",
                             post=lambda url, body, headers: calls.append((url, body, headers)) or 204)
    url, body, headers = calls[0]
    assert status == 204 and url.endswith("/repos/twitx2003-rgb/ta-screener/actions/workflows/analyst.yml/dispatches")
    assert json.loads(body) == {"ref": "main", "inputs": {"symbol": "NYSE:BBB"}}
    assert headers["Authorization"] == "Bearer key"
    assert github.dispatch("x.yml", {}, token="", post=lambda *a: 204) == 0      # no key, no call


# ------------------------------------------------------------------ during the session
def _live_setup(tmp_path):
    from scan_setup import RULES, _setup
    from tascreen.config import AlertsSettings, LiveSettings, Settings
    from tascreen.market_hours import next_sessions
    from tascreen.web.data import ScanRepository

    settings, store, day = _setup(tmp_path)     # a real scan: NASDAQ:DB's double bottom is forming
    settings = Settings(root=tmp_path, alerts=AlertsSettings(watch_pct=10.0),
                        live=LiveSettings(after_close_minutes=0))
    view = ScanRepository(store, RULES).current()
    return settings, store, view, next_sessions(day, 1)[0]


def _ohlcv(session_day, price, days_back=0):
    from datetime import datetime as dt, timedelta, timezone
    from zoneinfo import ZoneInfo

    opened = dt.combine(session_day - timedelta(days=days_back), dt.min.time(),
                        tzinfo=ZoneInfo("America/New_York")).replace(hour=9, minute=30)
    return {"success": True, "bars": [{"t": int(opened.astimezone(timezone.utc).timestamp()),
                                       "o": price, "h": price, "l": price, "c": price, "v": 1000}]}


def test_the_watch_list_and_a_crossing_told_once(tmp_path):
    from tascreen.alerts import live_crossings, live_message, live_price, watch_list
    from scan_setup import LIVE_PRICE

    settings, store, view, session = _live_setup(tmp_path)
    assert watch_list(view, 10.0, 5) == ["NASDAQ:DB"] and watch_list(view, 1.0, 5) == []
    assert live_price(_ohlcv(session, 113.0), session, "America/New_York") == 113.0
    assert live_price(_ohlcv(session, 113.0, days_back=1), session, "America/New_York") is None
    found = live_crossings(view, {"NASDAQ:DB": LIVE_PRICE}, session, {})
    assert [(c["symbol"], c["pattern"]) for c in found] == [("NASDAQ:DB", "double_bottom")]
    assert live_crossings(view, {"NASDAQ:DB": LIVE_PRICE}, session, {found[0]["key"]: {}}) == []
    assert live_crossings(view, {"NASDAQ:DB": 105.0}, session, {}) == []      # still below the line
    text = live_message(found, datetime(2026, 3, 20, 15, 40, tzinfo=timezone.utc),
                        "America/New_York")
    assert "לא סופי עד הסגירה" in text and "11:40 שעון ניו יורק" in text and "DB</a>" in text


def test_a_skipped_pattern_is_not_sent_but_stays_in_the_scan():
    """Owner, 2026-12-22: three patterns whose stocks did worse than the average one."""
    view = _view()
    every = bullish_breakouts(view, lambda s: None, {})
    gone = every[0]["pattern"]
    left = bullish_breakouts(view, lambda s: None, {}, skip=(gone,))
    names = lambda found: [(b["symbol"], b["pattern"]) for b in found]  # noqa: E731
    assert names(left) == [n for n in names(every) if n[1] != gone] and len(left) < len(every)
    verge = on_the_verge(view, 5.0)
    assert verge and not on_the_verge(view, 5.0, tuple({v["pattern"] for v in verge}))
    assert gone in set(view.detections["pattern"])


def test_the_configured_skips_are_real_patterns_everywhere(tmp_path, monkeypatch):
    import run
    from tascreen.patterns.rules import load_rules
    from tascreen.store import Store

    settings = run.load_settings()
    skip = set(settings.alerts.skip_patterns)
    assert skip and skip <= set(load_rules().chart) and skip <= set(settings.setups_list.exclude_patterns)
    store = Store(tmp_path)
    assert run._alert_patterns(settings, store) == set(load_rules().chart) - skip            # no ledger: all the rest
    monkeypatch.setattr("tascreen.alerts.proven_patterns", lambda *a: {"double_bottom", "flag"})
    assert run._alert_patterns(settings, store) == {"flag"}


def test_only_proven_patterns_a_clear_crossing_and_variety(tmp_path):
    from tascreen.alerts import live_crossings, proven_patterns, watch_list
    from scan_setup import LIVE_PRICE

    settings, store, view, session = _live_setup(tmp_path)
    ledger = pd.DataFrame({"pattern": ["double_bottom"] * 4 + ["rising_wedge"] * 4 + ["flag"] * 2,
                           "direction": ["bullish"] * 9 + ["bearish"],
                           "outcome": ["target", "target", "failed", "expired",
                                       "target", "expired", "expired", "failed", "target", "target"],
                           "target": [110.0] * 10})
    assert proven_patterns(ledger, 3, 35) == {"double_bottom"}      # a wedge 1 in 4; one bullish flag
    assert proven_patterns(None, 3, 35) is None
    assert watch_list(view, 10.0, 5, {"rising_wedge"}) == []
    assert live_crossings(view, {"NASDAQ:DB": LIVE_PRICE}, session, {}, patterns={"rising_wedge"}) == []
    line = live_crossings(view, {"NASDAQ:DB": LIVE_PRICE}, session, {})[0]["line"]
    assert live_crossings(view, {"NASDAQ:DB": line * 1.002}, session, {}, min_above_pct=0.5) == []   # a touch
    assert live_crossings(view, {"NASDAQ:DB": line * 1.01}, session, {}, min_above_pct=0.5)
    two = {"NYSE:A|double_bottom": {}, "NYSE:B|double_bottom": {}}
    assert live_crossings(view, {"NASDAQ:DB": LIVE_PRICE}, session, two, per_pattern=2) == []
    assert live_crossings(view, {"NASDAQ:DB": LIVE_PRICE}, session, two, per_pattern=3)


def test_ci_live_prices_the_watch_list_and_alerts_once(tmp_path, monkeypatch):
    import asyncio

    import run
    import tascreen.market_hours as hours
    import tascreen.notify
    from tascreen.alerts import read_sent
    from scan_setup import LIVE_PRICE

    settings, store, view, session = _live_setup(tmp_path)
    calls, sent = [], []

    class Result:
        def __init__(self, payload):
            self.is_error, self.structured_content, self.content = False, payload, []

    class Session:
        async def call_tool(self, tool, arguments):
            if tool == "mcp-tv-get-symbol-data-batch":         # the index funds (tascreen/explain.py)
                return Result({"data": {}, "missing": [], "success": True})
            calls.append((tool, arguments["symbol"]))
            return Result(_ohlcv(session, LIVE_PRICE))

    class Client:
        def with_session(self, work):
            return asyncio.run(work(Session()))

    class Bot:
        def send(self, text, html=False):
            sent.append(text)

    def bounds(day, tz):
        now = datetime.now(timezone.utc)
        return now, now + pd.Timedelta(seconds=0.3)

    monkeypatch.setattr(run, "make_tradingview", lambda s: Client())
    monkeypatch.setattr(tascreen.notify, "from_environment", lambda: Bot())
    monkeypatch.setattr(hours, "live_session", lambda now, **kw: session)
    monkeypatch.setattr(hours, "session_bounds", bounds)
    assert run.ci_live(settings, 345) == 0
    summary = json.loads((settings.log_dir / "live_summary.json").read_text(encoding="utf-8"))
    assert summary["ended"] == "the session is over" and summary["watched"] == 1
    assert summary["alerts"] == 1 and summary["calls"] >= 1 and "NASDAQ" not in json.dumps(summary)
    assert calls[0] == ("mcp-tv-get-ohlcv", "NASDAQ:DB") and len(sent) == 2
    assert "המעקב במהלך המסחר התחיל" in sent[0] and "מניה אחת במעקב" in sent[0]   # once a session
    assert "פריצה תוך כדי מסחר" in sent[1]
    assert "NASDAQ:DB|double_bottom" in read_sent(store, session)["live"]
    assert run.ci_live(settings, 345) == 0 and len(sent) == 2               # neither told twice


def test_ci_live_ends_at_once_when_the_market_is_closed(tmp_path, monkeypatch):
    import run
    import tascreen.market_hours as hours
    import tascreen.notify

    settings, store, view, session = _live_setup(tmp_path)
    monkeypatch.setattr(tascreen.notify, "from_environment", lambda: object())
    monkeypatch.setattr(hours, "live_session", lambda now, **kw: None)
    monkeypatch.setattr(hours, "next_open", lambda now, **kw: now + pd.Timedelta(hours=10))
    assert run.ci_live(settings, 345) == 0
    summary = json.loads((settings.log_dir / "live_summary.json").read_text(encoding="utf-8"))
    assert summary["ended"] == "the market is closed" and summary["passes"] == 0


# ------------------------------------------------------------------ news
def _news_payload(now):
    def row(title, hours, symbols, link="https://www.tradingview.com/news/x/"):
        return {"id": title, "title": title, "published": int(now.timestamp() - hours * 3600),
                "link": link, "provider": {"id": "p", "name": "Dow Jones Newswires"}, "urgency": 2,
                "relatedSymbols": [{"symbol": s} for s in symbols], "paywall": True}
    return {"success": True, "data": {"count": 4, "has_more": False, "offset": 0, "total_available": 4,
            "headlines": [row("Old news <b>", 60, ["NYSE:AAA"]),
                          row("Market wrap names everyone", 1, ["NYSE:AAA", "B:B", "C:C", "D:D"]),
                          row("AAA wins a big contract <script>", 5, ["NYSE:AAA"]),
                          row("AAA older story", 20, ["NYSE:AAA"])]}}


def test_the_headline_is_the_newest_about_the_stock_itself():
    from tascreen.alerts import news_line, pick_headline

    now = datetime(2026, 3, 20, 21, 0, tzinfo=timezone.utc)
    best = pick_headline(_news_payload(now), "NYSE:AAA", now)
    assert best["title"] == "AAA wins a big contract <script>" and round(best["hours"]) == 5
    line = news_line(best)
    assert line.startswith("📰 <a href=\"https://www.tradingview.com/news/x/\">AAA wins a big contract &lt;script&gt;</a>")
    assert "(Dow Jones Newswires, לפני 5 שעות)" in line
    assert pick_headline(_news_payload(now), "NYSE:ZZZ", now) is None and news_line(None) == ""
    foreign = {**best, "link": "https://evil.example/x"}
    assert "<a" not in news_line(foreign)                          # only TradingView's own links


def test_the_news_goes_under_each_breakout_and_live_crossing():
    from tascreen.alerts import live_message

    now = datetime(2026, 3, 20, 21, 0, tzinfo=timezone.utc)
    news = {"NYSE:BBB": {"title": "BBB beats estimates", "hours": 2.0, "provider": "Reuters",
                         "link": "https://www.tradingview.com/news/y/", "published": now}}
    breakouts = bullish_breakouts(_view(), lambda s: None, {})
    text = "\n".join(evening_messages(DAY, breakouts, [], verge_pct=2.0,
                                      news=news))
    assert "BBB beats estimates" in text and text.count("📰") == 1
    found = [{"symbol": "NYSE:BBB", "name": "משולש", "line": 100.0, "price": 101.0, "target": 110.0,
              "key": "k"}] * 60
    message = live_message(found, now, "America/New_York", news)
    assert len(message) <= 4096 and "BBB beats estimates" in message and "באתר." in message


def test_breakouts_of_the_last_sessions_count_while_they_hold():
    view = _view()
    view.detections["age"] = [0 if d == DAY else 1 for d in view.detections["event_day"]]
    assert [b["symbol"] for b in bullish_breakouts(view, lambda s: None, {})] == ["NYSE:BBB", "NYSE:AAA"]
    found = bullish_breakouts(view, lambda s: None, {}, days=3)
    assert [(b["symbol"], b["pattern"], b["sessions_ago"]) for b in found] == [
        ("NYSE:BBB", "ascending_triangle", 0), ("NYSE:AAA", "double_bottom", 0), ("NYSE:AAA", "rectangle", 1)]
    view.stocks.loc[view.stocks["symbol"] == "NYSE:AAA", "close"] = 99.0    # fell back below its line
    assert all(b["sessions_ago"] == 0 for b in bullish_breakouts(view, lambda s: None, {}, days=3))


# ------------------------------------------------- live prices within the daily quota
def test_a_pass_prices_its_stocks_with_one_batch_call():
    import asyncio
    from datetime import date

    from fakes import FakeBatch

    day = date(2026, 9, 23)
    source = FakeBatch(day)
    symbols = [f"NASDAQ:S{n}" for n in range(28)]
    got = alerts.fetch_live_prices(source, symbols, day, "America/New_York")
    got = asyncio.run(got)
    assert set(got["prices"]) == set(symbols) and [n for n, _ in source.calls] == ["mcp-tv-get-symbol-data-batch"]
    prev, bar = source.bars_for("NASDAQ:S3")[-2:]
    assert got["prices"]["NASDAQ:S3"] == bar["c"] and got["closes"]["NASDAQ:S3"] == pytest.approx(prev["c"])


def test_a_pass_whose_batch_call_fails_prices_only_the_nearest_one_by_one():
    import asyncio
    from datetime import date

    from fakes import FakeBatch
    from tascreen.errors import ProviderError

    class NoBatch(FakeBatch):
        async def call_tool(self, name, args):
            if name == "mcp-tv-get-symbol-data-batch":
                self.calls.append((name, args))
                raise ProviderError("scanner unavailable")
            return await super().call_tool(name, args)

    day = date(2026, 9, 23)
    source = NoBatch(day)
    got = asyncio.run(alerts.fetch_live_prices(source, [f"NASDAQ:S{n}" for n in range(28)], day, "America/New_York"))
    assert len(source.calls) == 1 + alerts.FALLBACK_SYMBOLS and set(got["prices"]) == {f"NASDAQ:S{n}" for n in range(10)}


def test_only_what_is_at_the_breakout_line_is_sent(tmp_path):
    """Owner, 2026-12-27: not stretched, exactly at the breakout line."""
    from tascreen.alerts import live_crossings, ran_away

    assert ran_away(102.1, 100.0, 2.0) and not ran_away(102.0, 100.0, 2.0) and not ran_away(130.0, 100.0, None)
    assert not ran_away(float("nan"), 100.0, 2.0) and not ran_away(130.0, None, 2.0)
    view = _view()
    every = bullish_breakouts(view, lambda s: None, {})
    over = {b["symbol"]: (b["close"] / b["breakout"] - 1) * 100 for b in every}
    limit = (min(over.values()) + max(over.values())) / 2
    near = bullish_breakouts(view, lambda s: None, {}, max_above_pct=limit)
    assert 0 < len(near) < len(every) and all(over[b["symbol"]] <= limit for b in near)
    _, _, view, session = _live_setup(tmp_path)
    line = live_crossings(view, {"NASDAQ:DB": 500.0}, session, {})[0]["line"]
    sent = lambda over: live_crossings(view, {"NASDAQ:DB": line * over}, session, {}, min_above_pct=0.5, max_above_pct=2.0)  # noqa: E731
    assert sent(1.03) == [] and len(sent(1.015)) == 1             # ran away; and back at its line, it is sent
