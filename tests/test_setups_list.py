"""The bot's own setups watchlist: the owner's setups (what goes in), the review (what leaves
and why), one evening's refresh, the TradingView sync, the write guard and the private
message. Made-up stocks, prices and volumes only."""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from fakes import result
from synth import frame
from tascreen import setups_list
from tascreen.config import ConfigError, SetupsListSettings
from tascreen.errors import ProviderError
from tascreen.tv.mcp_client import OwnListSession, own_list_edit
from tascreen.web.data import ScanView

CFG = SetupsListSettings(id="111")


def _bars(closes, *, spread=1.0):
    rows, prev = [], closes[0]
    for c in closes:
        rows.append((prev, max(prev, c) + spread, min(prev, c) - spread, c))
        prev = c
    return frame(rows)


D = [str(t.date()) for t in _bars([1.0] * 41)["timestamp"]]      # the sessions' days (synth's calendar)
LAST, DAY = D[-1], date.fromisoformat(D[-1])


def _dm(day):
    return f"{day[8:10]}/{day[5:7]}"


def _analysis(facts, drawings=None):
    return SimpleNamespace(facts={k: {"value": v} for k, v in facts.items()}, drawings=drawings or {})


UPTREND = {"vs_sma150_pct": 8.0, "sma150.direction": "עולה"}
BARS = _bars([100.0 + i * 0.1 for i in range(41)])


# ------------------------------------------------------------------ what goes in
def test_a_hold_of_the_150_day_average_on_enough_volume_goes_in():
    facts = {**UPTREND, "sma150.support.last_result": "החזיק", "sma150.support.sessions_ago": 1,
             "sma150.support.last_volume_ratio": 1.4,
             "sma150.support.state": "ממוצע 150 יום החזיק כתמיכה: המחיר ירד אליו ב-26/02 וקפץ ממנו"}
    got = setups_list.setups_of(BARS, _analysis({**facts, "atr": 2.0, "sma150": 97.0}), CFG)
    assert [(s["kind"], s["since"], s["level"], s["n"], s["strict"]) for s in got] == [("ma150", D[-2], "ma", 150, True)]
    assert (got[0]["watch"], got[0]["atr"]) == (97.0, 2.0)            # what the open is checked against
    # volume that is not weak, or a hold of a few sessions back: only to fill the list to ten
    normal = setups_list.setups_of(BARS, _analysis({**facts, "sma150.support.last_volume_ratio": 1.0}), CFG)
    older = setups_list.setups_of(BARS, _analysis({**facts, "sma150.support.sessions_ago": 4}), CFG)
    assert [s["strict"] for s in normal + older] == [False, False]
    weak = setups_list.setups_of(BARS, _analysis({**facts, "sma150.support.last_volume_ratio": 0.8}), CFG)
    old = setups_list.setups_of(BARS, _analysis({**facts, "sma150.support.sessions_ago": 6}), CFG)
    down = setups_list.setups_of(BARS, _analysis({**facts, "sma150.direction": "יורד"}), CFG)
    assert weak == old == down == []


def test_the_20_day_average_goes_in_on_high_volume_while_it_rises():
    facts = {**UPTREND, "sma20.direction": "עולה", "sma20.support.last_result": "החזיק",
             "sma20.support.sessions_ago": 0, "sma20.support.last_volume_ratio": 1.6,
             "sma20.support.state": "ממוצע 20 יום החזיק כתמיכה: המחיר ירד אליו ב-28/02 וקפץ ממנו",
             "sma20.support.strength": "תמיכה חזקה: ממוצע 20 יום החזיק 2 פעמים ברצף, ובקפיצה האחרונה הנפח לא היה חלש"}
    got = setups_list.setups_of(BARS, _analysis(facts), CFG)
    assert got[0]["kind"] == "ma20" and got[0]["text"].endswith("(תמיכה חזקה)")
    # owner, 2026-10-06, after the study: a first hold is enough, but only on high volume
    once = {**facts, "sma20.support.strength": "ממוצע 20 יום החזיק כתמיכה"}
    assert [s["kind"] for s in setups_list.setups_of(BARS, _analysis(once), CFG)] == ["ma20"]
    strong_only = dataclasses.replace(CFG, ma20_needs_strong=True)
    assert setups_list.setups_of(BARS, _analysis(once), strong_only) == []
    assert setups_list.setups_of(BARS, _analysis({**facts, "sma20.support.last_volume_ratio": 1.4}), CFG) == []
    falling = {**facts, "sma20.direction": "יורד"}
    assert setups_list.setups_of(BARS, _analysis(falling), CFG) == []


def _pattern(key="flag", breakout=100.0):
    return {"pat_1": {"type": "pattern", "family": "chart", "pattern": key, "status": "breakout",
                      "direction": "bullish", "breakout": breakout, "breakout_day": "2025-02-20",
                      "lines": [{"x1": "2025-02-03", "y1": breakout, "x2": "2025-02-14", "y2": breakout}]}}


RETEST = {**UPTREND, "pat_1.name": "דגל", "pat_1.target": 120.0, "pat_1.sessions_since_breakout": 7,
          "pat_1.state": "המחיר מעל קו הפריצה",
          "pat_1.retest": "המחיר חזר לבדוק את קו הפריצה ב-27/02, החזיק מעליו וקפץ בנפח מעט מעל הממוצע (פי 1.3)",
          "pat_1.retest_sessions_ago": 1, "pat_1.retest_volume_ratio": 1.3}


def test_a_breakout_retest_that_held_goes_in_first_and_follows_its_line():
    facts = {**RETEST, "sma150.support.last_result": "החזיק", "sma150.support.sessions_ago": 0,
             "sma150.support.last_volume_ratio": 2.0, "sma150.support.state": "ממוצע 150 יום החזיק כתמיכה"}
    got = setups_list.setups_of(BARS, _analysis(facts, _pattern()), CFG)
    assert [s["kind"] for s in got] == ["retest", "ma150"]           # the retest is the better one
    best = got[0]
    assert best["pattern"] == "flag" and best["target"] == 120.0 and best["text"].endswith("(תבנית דגל)")
    assert (best["level"], best["line"], best["slope"], best["line_day"]) == ("line", 100.0, 0.0, LAST)


def test_a_weak_market_lets_in_only_the_150_day_holds():
    facts = {**RETEST, "sma150.support.last_result": "החזיק", "sma150.support.sessions_ago": 0,
             "sma150.support.last_volume_ratio": 2.0, "sma150.support.state": "ממוצע 150 יום החזיק כתמיכה"}
    assert [s["kind"] for s in setups_list.setups_of(BARS, _analysis(facts, _pattern()), CFG)] == ["retest", "ma150"]
    weak = setups_list.setups_of(BARS, _analysis(facts, _pattern()), CFG, weak_market=True)
    assert [s["kind"] for s in weak] == ["ma150"]


def test_an_entry_the_tightened_rules_no_longer_take_leaves():
    thin20 = {**_ma_entry(), "volume": 1.3}
    kept, events = _review([thin20], _view([_stock("NYSE:AAA", 100.0)]), FLAT)
    assert len(kept) == 1 and events == []                   # without the rule, it stays
    kept, events = setups_list.review([thin20, {**_line_entry(), "pattern": "rising_wedge"}],
                                      _view([_stock("NYSE:AAA", 100.0)]), lambda s: FLAT, break_atr=0.5,
                                      keep_sessions=10, qualify=lambda e: setups_list.qualifies(e, CFG))
    assert kept == [] and [e["reason"] for e in events] == ["redefined", "redefined"]
    assert setups_list.qualifies({**_ma_entry(), "volume": 1.6}, CFG)


def test_wedges_are_left_out():
    """Owner, 2026-10-05: "without wedges"."""
    for key in ("rising_wedge", "falling_wedge"):
        assert setups_list.setups_of(BARS, _analysis(RETEST, _pattern(key)), CFG) == []


def test_a_fresh_breakout_needs_high_volume_and_to_stay_above_its_line():
    facts = {**UPTREND, "pat_1.name": "דגל", "pat_1.target": 120.0, "pat_1.sessions_since_breakout": 1,
             "pat_1.state": "המחיר מעל קו הפריצה", "pat_1.breakout_volume_ratio": 1.8,
             "pat_1.breakout_volume": "גבוה, פי 1.8 מהממוצע"}
    got = setups_list.setups_of(BARS, _analysis(facts, _pattern()), CFG)
    assert got[0]["kind"] == "breakout" and got[0]["text"] == f"פריצה מתבנית דגל ב-{_dm(D[-2])} בנפח גבוה, פי 1.8 מהממוצע"
    assert got[0]["strict"] and got[0]["watch"] == 100.0             # the flat line, tomorrow
    normal = {**facts, "pat_1.breakout_volume_ratio": 1.2}             # only to fill the list
    assert [s["strict"] for s in setups_list.setups_of(BARS, _analysis(normal, _pattern()), CFG)] == [False]
    thin = {**facts, "pat_1.breakout_volume_ratio": 0.9}
    back = {**facts, "pat_1.state": "המחיר חזר אל תוך התבנית: הפריצה מוטלת בספק"}
    assert setups_list.setups_of(BARS, _analysis(thin, _pattern()), CFG) == []
    assert setups_list.setups_of(BARS, _analysis(back, _pattern()), CFG) == []


def test_the_analyst_finds_a_strong_20_day_support_in_real_bars(tmp_path):
    from test_support import _uptrend_with_pullbacks
    from tascreen.analyst.facts import analyse
    from tascreen.store import Store

    bars = _uptrend_with_pullbacks(8, 1_600_000.0)
    got = setups_list.setups_of(bars, analyse(bars, "TEST:SYN"), CFG)
    assert "ma20" in [s["kind"] for s in got]
    Store(tmp_path).write_bars("NYSE:SYN", bars.assign(symbol="NYSE:SYN"))
    found, counts = setups_list.find_setups(tmp_path, ["NYSE:SYN", "NYSE:NOBARS"], CFG, workers=1)
    assert "NYSE:SYN" in found and counts["analysed"] == 2 and not any(k.startswith("error") for k in counts)


# ------------------------------------------------------------------ what leaves
def _view(stocks, day=DAY):
    return ScanView(day, {}, pd.DataFrame(stocks), pd.DataFrame(columns=["symbol"]))


def _stock(symbol, close, day=DAY):
    return {"symbol": symbol, "close": close, "last_date": day.isoformat()}


def _review(entries, view, bars):
    return setups_list.review(entries, view, lambda s: bars, break_atr=0.5, keep_sessions=10)


FLAT = _bars([100.0] * 41)                 # the averages at 100, a session's range about 2


def _ma_entry(since=D[-3], symbol="NYSE:AAA"):
    return {"symbol": symbol, "kind": "ma20", "level": "ma", "n": 20, "since": since, "volume": 1.5,
            "text": "x", "added": since}


def _line_entry(line=100.0, slope=0.0, target=None, since=D[-3]):
    return {"symbol": "NYSE:AAA", "kind": "retest", "level": "line", "line": line, "slope": slope,
            "line_day": D[-3], "since": since, "target": target, "volume": 1.3, "text": "x", "added": since}


def test_a_close_through_the_average_takes_it_out():
    kept, events = _review([_ma_entry()], _view([_stock("NYSE:AAA", 98.5)]), FLAT)
    assert kept == [] and events[0]["reason"] == "fell_ma"
    kept, events = _review([_ma_entry()], _view([_stock("NYSE:AAA", 99.5)]), FLAT)   # inside the tolerance
    assert len(kept) == 1 and events == []


def test_a_rising_line_is_followed_session_by_session():
    # two sessions on, a line rising 1 a session stands at 102: a close of 100.5 is through it
    assert setups_list.level_now(_line_entry(slope=1.0), FLAT) == 102.0
    kept, events = _review([_line_entry(slope=1.0)], _view([_stock("NYSE:AAA", 100.5)]), FLAT)
    assert events[0]["reason"] == "fell_back"


def test_a_target_reached_or_a_setup_gone_stale_leaves():
    peak = _bars([100.0] * 39 + [106.0, 103.0])
    kept, events = _review([_line_entry(target=105.0)], _view([_stock("NYSE:AAA", 103.0)]), peak)
    assert events[0]["reason"] == "target"
    kept, events = _review([_ma_entry(since=D[-15])], _view([_stock("NYSE:AAA", 100.0)]), FLAT)
    assert events[0]["reason"] == "stale"


def test_a_stock_the_bot_no_longer_follows_leaves_and_a_data_gap_keeps():
    kept, events = _review([_ma_entry()], _view([_stock("NYSE:OTHER", 50.0)]), FLAT)
    assert kept == [] and events[0]["reason"] == "unfollowed"
    gap = _view([_stock("NYSE:AAA", 90.0, day=date.fromisoformat(D[-2]))])
    stale = FLAT.iloc[:-1]                                    # no bar of the session either
    assert _review([_ma_entry()], gap, stale) == ([_ma_entry()], [])


def test_the_oldest_leave_first_when_the_list_is_full():
    entries = [_ma_entry(since=d, symbol=s) for s, d in (("NYSE:A1", D[-9]), ("NYSE:A2", D[-3]), ("NYSE:A3", D[-6]))]
    kept, gone = setups_list.cap(entries, 2)
    assert [e["symbol"] for e in kept] == ["NYSE:A2", "NYSE:A3"] and gone[0]["reason"] == "room"


# ------------------------------------------------------------------ the owner's lists
def test_the_owners_lists_give_their_us_stocks_but_not_this_list():
    payload = {"watchlists": [
        {"id": 111, "name": "the bot's", "symbols": ["NYSE:BOT"]},
        {"id": 5, "name": "mine", "symbols": ["###SECTION", "NASDAQ:AAA", "TVC:DXY", "BINANCE:BTCUSDT", "AMEX:ETF"]},
        {"id": 6, "name": "more", "symbols": ["NASDAQ:AAA", "NYSE:BBB"]}]}
    got = setups_list.owner_symbols(payload, exclude={"111"}, exchanges=("NASDAQ", "NYSE", "AMEX"))
    assert got == ["AMEX:ETF", "NASDAQ:AAA", "NYSE:BBB"]


def test_an_owners_stock_counts_only_with_enough_volume_and_a_bar_of_the_session():
    busy = FLAT.assign(volume=1_500_000.0)
    assert setups_list.liquid(busy, 1e6, DAY)
    assert not setups_list.liquid(FLAT.assign(volume=400_000.0), 1e6, DAY)
    assert not setups_list.liquid(busy.iloc[:-1], 1e6, DAY)                 # stale
    assert not setups_list.liquid(None, 1e6, DAY)
    quiet = busy.copy()                                       # two quiet weeks do not drop it (2026-12-23)
    quiet.loc[quiet.index[-10:], "volume"] = 600_000.0
    assert not setups_list.liquid(quiet, 1e6, DAY) and setups_list.liquid(quiet, 1e6, DAY, days=30)


def test_an_owners_stock_is_followed_and_reviewed_from_its_own_bars():
    view = _view([_stock("NYSE:SCAN", 50.0)])                 # the scan does not have NYSE:AAA
    kept, events = setups_list.review([_ma_entry()], view, lambda s: FLAT, break_atr=0.5,
                                      keep_sessions=10, extra=["NYSE:AAA"])
    assert len(kept) == 1 and events == [] and kept[0]["watch"] == 100.0
    falling = _bars([100.0] * 40 + [97.0])                    # its own bar closes through the average
    kept, events = setups_list.review([_ma_entry()], view, lambda s: falling, break_atr=0.5,
                                      keep_sessions=10, extra=["NYSE:AAA"])
    assert events[0]["reason"] == "fell_ma"
    state = setups_list.refresh({"version": setups_list.VERSION}, {"NYSE:AAA": _ma_entry(since=LAST)}, view,
                                lambda s: FLAT, CFG, break_atr=0.5, extra=["NYSE:AAA"])
    assert state["entries"][0]["from_lists"] and state["events"][0]["from_lists"]
    assert "(ממוצע 20 · מהרשימות שלך)" in setups_list.message(state)
    # out again: the event still says so, or the public deck would show it (deck.bot_list)
    broken = _view([_stock("NYSE:AAA", 90.0)])
    after = setups_list.refresh(state, {}, broken, lambda s: FLAT, CFG, break_atr=0.5, extra=["NYSE:AAA"])
    assert [(e["what"], e["from_lists"]) for e in after["events"]] == [("removed", True)]
    at_open = {**state, "entries": [{**state["entries"][0], "watch": 100.0, "atr": 2.0}]}
    opened = setups_list.open_review(at_open, {"NYSE:AAA": 50.0}, CFG, break_atr=0.5, day=LAST)
    assert [(e["what"], e["from_lists"]) for e in opened["events"]] == [("removed", True)]


# ------------------------------------------------------------------ one evening
def test_an_old_list_is_replaced_and_a_breakout_whose_retest_held_is_renewed():
    view = _view([_stock("NYSE:AAA", 100.0), _stock("NYSE:OLD", 50.0), _stock("NYSE:NEW", 20.0)])
    old = {"version": 1, "managed": ["NYSE:GONE"],
           "entries": [{"symbol": "NYSE:OLD", "kind": "setup"}, {"symbol": "NYSE:AAA", "kind": "breakout"}]}
    found = {"NYSE:AAA": {**_line_entry(), "kind": "breakout"}}
    first = setups_list.refresh(old, found, view, lambda s: FLAT, CFG, break_atr=0.5)
    assert first["version"] == setups_list.VERSION
    assert [(e["symbol"], e["what"], e.get("reason")) for e in first["events"]] == [
        ("NYSE:OLD", "removed", "redefined"), ("NYSE:AAA", "added", None)]
    renewed = {"NYSE:AAA": {**_line_entry(since=LAST), "kind": "retest"},
               "NYSE:NEW": _ma_entry(since=LAST, symbol="NYSE:NEW")}
    second = setups_list.refresh(first, renewed, view, lambda s: FLAT, CFG, break_atr=0.5)
    assert sorted((e["symbol"], e["what"]) for e in second["events"]) == [("NYSE:AAA", "renewed"), ("NYSE:NEW", "added")]
    assert second["managed"] == ["NYSE:AAA", "NYSE:GONE", "NYSE:NEW"]
    assert {e["symbol"]: e["kind"] for e in second["entries"]} == {"NYSE:AAA": "retest", "NYSE:NEW": "ma20"}
    assert second["entries"][0]["added"] == LAST                        # the day it first went in


def test_a_stock_out_by_one_setup_and_in_by_another_the_same_night_never_left():
    view = _view([_stock("NYSE:AAA", 100.0), _stock("NYSE:BBB", 100.0), _stock("NYSE:CCC", 100.0)])
    entries = [{**_ma_entry(symbol=f"NYSE:{s}"), "added": D[-5]} for s in ("AAA", "BBB", "CCC")]
    found = {"NYSE:AAA": {**_line_entry(since=LAST), "kind": "breakout", "strict": True},
             "NYSE:CCC": {**_ma_entry(since=LAST, symbol="NYSE:CCC"), "strict": False}}
    state = setups_list.refresh({"version": setups_list.VERSION, "entries": entries}, found, view, lambda s: FLAT,
                                dataclasses.replace(CFG, min_size=1), break_atr=0.5, trending=set())
    assert [(e["symbol"], e["what"]) for e in state["events"]] == [
        ("NYSE:BBB", "removed"), ("NYSE:CCC", "removed"), ("NYSE:AAA", "renewed")]
    assert [(e["symbol"], e["kind"], e["added"]) for e in state["entries"]] == [("NYSE:AAA", "breakout", D[-5])]
    assert "NYSE:AAA" not in str([e for e in state["events"] if e["what"] == "removed"])


def _found(symbol, since, *, strict, volume=1.5, kind="ma150", watch=95.0):
    return {"kind": kind, "text": f"setup {symbol}", "volume": volume, "since": since, "strict": strict,
            "level": "ma", "n": 150, "watch": watch, "atr": 2.0}


def test_a_short_list_is_filled_to_ten_best_first_and_the_rest_wait_for_the_open():
    view = _view([_stock(f"NYSE:S{i:02d}", 100.0) for i in range(16)])
    found = {f"NYSE:S{i:02d}": _found(f"NYSE:S{i:02d}", D[-1], strict=i < 3) for i in range(3)}
    found.update({f"NYSE:S{i:02d}": _found(f"NYSE:S{i:02d}", D[-1 - i % 5], strict=False, volume=0.9 + i / 100)
                  for i in range(3, 16)})
    state = setups_list.refresh({"version": setups_list.VERSION}, found, view, lambda s: FLAT, CFG, break_atr=0.5)
    assert len(state["entries"]) == 10
    filled = [e for e in state["entries"] if e.get("filled")]
    assert len(filled) == 7 and all(not e["strict"] for e in filled)
    assert [e["what"] for e in state["events"]].count("filled") == 7
    # the newest of the filling ones went first; the others wait in the pool
    assert max(e["since"] for e in filled) == D[-1] and len(state["pool"]) == 6
    assert all(c["symbol"] not in {e["symbol"] for e in state["entries"]} for c in state["pool"])
    full = setups_list.refresh({"version": setups_list.VERSION}, {k: {**v, "strict": True} for k, v in found.items()},
                               view, lambda s: FLAT, CFG, break_atr=0.5)
    assert len(full["entries"]) == 16 and not any(e.get("filled") for e in full["entries"])


def test_the_open_takes_out_what_opened_under_its_level_and_refills_from_the_pool():
    entries = [{**_found("NYSE:A", D[-1], strict=True), "symbol": "NYSE:A"},
               {**_found("NYSE:B", D[-1], strict=True), "symbol": "NYSE:B"}]
    pool = [{**_found("NYSE:C", D[-2], strict=False, watch=50.0), "symbol": "NYSE:C"},
            {**_found("NYSE:D", D[-2], strict=False, watch=50.0), "symbol": "NYSE:D"}]
    state = {"version": setups_list.VERSION, "entries": entries, "pool": pool, "managed": ["NYSE:A", "NYSE:B"]}
    cfg = dataclasses.replace(CFG, min_size=2)
    # A opens at 93.5, more than half an ATR (2) under its 95: out; C is above its 50: in; D has no price
    got = setups_list.open_review(state, {"NYSE:A": 93.5, "NYSE:B": 94.5, "NYSE:C": 51.0}, cfg,
                                  break_atr=0.5, day=LAST)
    assert [e["symbol"] for e in got["entries"]] == ["NYSE:B", "NYSE:C"] and got["open_day"] == LAST
    assert [(e["symbol"], e["what"], e.get("reason")) for e in got["events"]] == [
        ("NYSE:A", "removed", "opened_below"), ("NYSE:C", "filled", None)]
    assert [c["symbol"] for c in got["pool"]] == ["NYSE:D"] and "NYSE:C" in got["managed"]
    text = setups_list.message(got, at_open=True)
    assert text.startswith("📋 <b>רשימת הסטאפים בטריידינגוויו עודכנה בפתיחת המסחר</b>")
    assert "• A: נפתחה מתחת לרמה שלה: התמיכה נשברה בפתיחה" in text


def test_a_newer_version_keeps_the_entries_and_adds_the_new_ones():
    view = _view([_stock("NYSE:AAA", 100.0), _stock("NYSE:NEW", 20.0)])
    v2 = {"version": 2, "entries": [_ma_entry()], "managed": ["NYSE:AAA"]}
    got = setups_list.refresh(v2, {"NYSE:NEW": _ma_entry(since=LAST, symbol="NYSE:NEW")}, view,
                              lambda s: FLAT, CFG, break_atr=0.5)
    assert [(e["symbol"], e["what"]) for e in got["events"]] == [("NYSE:NEW", "added")]
    assert {e["symbol"] for e in got["entries"]} == {"NYSE:AAA", "NYSE:NEW"} and got["adopt"] is False


def test_the_message_tells_what_changed():
    state = {"entries": [{"symbol": "NYSE:AAA", "kind": "retest"}, {"symbol": "NYSE:BBB", "kind": "ma150"}],
             "events": [{"symbol": "NYSE:BBB", "kind": "ma150", "what": "added", "text": "ממוצע 150 יום החזיק כתמיכה"},
                        {"symbol": "NYSE:AAA", "kind": "retest", "what": "renewed", "text": "החזיק מעל קו הפריצה"},
                        {"symbol": "NYSE:CCC", "kind": "ma20", "what": "removed", "reason": "fell_ma"}]}
    text = setups_list.message(state)
    assert "• BBB (ממוצע 150): ממוצע 150 יום החזיק כתמיכה" in text
    assert "<b>התחדשו:</b>" in text and "• CCC: נסגרה מתחת לממוצע: התמיכה נשברה" in text
    assert text.endswith("ברשימה עכשיו: 2 מניות (1 בדיקה אחרי פריצה, 1 ממוצע 150).")
    assert setups_list.message({"entries": [], "events": []}) is None


# ------------------------------------------------------------------ TradingView
class FakeSession:
    def __init__(self, symbols):
        self.symbols, self.calls = list(symbols), []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return result({"watchlist": {"id": 111, "name": setups_list.NAME, "symbols": self.symbols}})


def test_sync_adds_what_is_missing_and_removes_only_its_own():
    session = FakeSession(["NYSE:KEEP", "NYSE:OWNER", "NYSE:GONE"])
    counts = asyncio.run(setups_list.sync(session, "111", ["NYSE:KEEP", "NYSE:NEW"],
                                          ["NYSE:KEEP", "NYSE:GONE"], delays=()))
    assert counts == {"added": 1, "removed": 1, "others": 1}               # the one put there by hand
    assert session.calls[1] == (setups_list.ADD, {"watchlist_id": "111", "symbols": ["NYSE:NEW"]})
    assert session.calls[2] == (setups_list.REMOVE, {"watchlist_id": "111", "symbols": ["NYSE:GONE"]})


def test_the_first_sync_of_a_new_version_adopts_what_is_on_the_list():
    session = FakeSession(["NYSE:KEEP", "NYSE:PUT_BY_HAND_EARLIER"])
    counts = asyncio.run(setups_list.sync(session, "111", ["NYSE:KEEP"], [], delays=(), adopt=True))
    assert counts == {"added": 0, "removed": 1, "others": 0}
    assert session.calls[1] == (setups_list.REMOVE, {"watchlist_id": "111", "symbols": ["NYSE:PUT_BY_HAND_EARLIER"]})
    view = _view([_stock("NYSE:KEEP", 100.0)])
    first = setups_list.refresh({"version": 1}, {}, view, lambda s: FLAT, CFG, break_atr=0.5)
    again = setups_list.refresh({**first, "adopt": False}, {}, view, lambda s: FLAT, CFG, break_atr=0.5)
    assert first["adopt"] is True and again["adopt"] is False


def test_only_the_bots_own_list_can_be_edited():
    assert own_list_edit("mcp-watchlist-add-to-watchlist", {"watchlist_id": "111"}, "111", "n")
    assert own_list_edit("mcp-watchlist-remove-from-watchlist", {"watchlist_id": 111}, "111", "n")
    assert not own_list_edit("mcp-watchlist-add-to-watchlist", {"watchlist_id": "222"}, "111", "n")
    assert not own_list_edit("mcp-watchlist-add-to-watchlist", {"watchlist_id": ""}, "", "n")
    assert not own_list_edit("mcp-watchlist-delete-watchlist", {"watchlist_id": "111"}, "111", "n")
    assert not own_list_edit("mcp-watchlist-update-watchlist", {"watchlist_id": "111"}, "111", "n")
    assert not own_list_edit("mcp-tv-create-alert", {}, "111", "n")
    assert own_list_edit("mcp-watchlist-create-watchlist", {"name": "n"}, "", "n")
    assert not own_list_edit("mcp-watchlist-create-watchlist", {"name": "n"}, "111", "n")
    assert not own_list_edit("mcp-watchlist-create-watchlist", {"name": "other"}, "", "n")

    session = OwnListSession(FakeSession([]), "111", "n")
    with pytest.raises(ProviderError):
        asyncio.run(session.call_tool("mcp-watchlist-add-to-watchlist", {"watchlist_id": "222", "symbols": []}))
    with pytest.raises(ProviderError):
        asyncio.run(session.call_tool("mcp-watchlist-delete-watchlist", {"watchlist_id": "111"}))
    asyncio.run(session.call_tool("mcp-watchlist-get-watchlist", {"watchlist_id": "999"}))   # reads pass


def test_the_owners_own_list_is_never_the_bots(tmp_path):
    import run
    from tascreen.config import Settings, WatchlistSettings
    from tascreen.store import Store

    settings = dataclasses.replace(Settings(root=tmp_path), watchlist=WatchlistSettings(id="111"),
                                   setups_list=SetupsListSettings(id="111"))
    got = run._setups_list(settings, Store(settings.data_dir), DAY)
    assert got["status"].startswith("refused")


def test_settings_are_checked():
    with pytest.raises(ConfigError):
        SetupsListSettings(id="abc")
    with pytest.raises(ConfigError):
        SetupsListSettings(max_size=0)
    with pytest.raises(ConfigError):
        SetupsListSettings(min_bounce_volume=0.1)
    assert SetupsListSettings(exclude_patterns=["rising_wedge"]).exclude_patterns == ("rising_wedge",)


def _waiting(line=100.0, close_day=D[-1], **more):
    verge = [{"symbol": "NYSE:AAA", "pattern": "flag", "name": "דגל", "line": line, "target": 120.0}]
    return {**setups_list.line_setups(close_day, verge, None, lambda s: FLAT)["NYSE:AAA"], "symbol": "NYSE:AAA", "added": close_day, **more}


def test_a_stock_under_its_breakout_line_waits_there():
    verge = [{"symbol": s, "pattern": "flag", "name": "דגל", "line": 100.0, "target": None} for s in ("NYSE:AAA", "NYSE:BBB", "NYSE:AAA")]
    assert set(setups_list.line_setups(D[-1], verge, {"NYSE:AAA"}, lambda s: FLAT)) == {"NYSE:AAA"}      # the filter's only, once
    at = lambda close, e=None: setups_list.review([e or _waiting()], _view([_stock("NYSE:AAA", close)]), lambda s: FLAT,  # noqa: E731
                                                  break_atr=0.5, keep_sessions=10, leave_above_pct=5.0)
    kept, _ = at(98.2)                                   # under the line by more than the exit: it only waits
    assert kept and kept[0]["broke"] is False
    broke, _ = at(101.0)
    assert broke[0]["broke"] is True
    assert at(98.2, broke[0])[1][0]["reason"] == "fell_back"      # after a breakout the exit holds
    assert at(94.0)[1][0]["reason"] == "away" and at(105.5)[1][0]["reason"] == "ran"


def test_nothing_goes_in_far_over_its_line_and_the_open_leaves_a_waiting_one():
    assert setups_list.near_line(_waiting(), 101.9, 2.0) and not setups_list.near_line(_waiting(), 102.1, 2.0)
    assert setups_list.near_line({"level": "ma"}, 200.0, 2.0)
    cfg = SetupsListSettings(min_size=0)
    state = {"entries": [_waiting(atr=2.0)], "pool": []}
    assert setups_list.open_review(state, {"NYSE:AAA": 98.2}, cfg, break_atr=0.5, day=D[-1])["entries"]
    broke = {"entries": [_waiting(atr=2.0, broke=True)], "pool": []}
    assert not setups_list.open_review(broke, {"NYSE:AAA": 98.2}, cfg, break_atr=0.5, day=D[-1])["entries"]


def test_one_setup_a_stock_the_lines_first():
    e = lambda kind, level="none", **more: {"kind": kind, "level": level, "strict": True, **more}  # noqa: E731
    got = setups_list.merge_found({"A": e("retest", "line"), "B": e("ma20", "ma"), "C": e("ma20", "ma", strict=False), "D": e("ma20", "ma", strict=False)},
                                  {"A": e("alert", "line"), "E": e("alert", "line"), "F": e("flow")},
                                  {s: e("line", "line") for s in "ABE"}, {s: e("opp", "ma") for s in "CF"})
    assert {s: x["kind"] for s, x in got.items()} == {"A": "retest", "B": "line", "C": "opp", "D": "ma20", "E": "alert", "F": "opp"}


def test_a_stock_still_at_its_line_is_not_news_every_night():
    cfg = SetupsListSettings(min_size=0)
    tonight = {k: v for k, v in _waiting().items() if k not in ("symbol", "added")}
    state = {"version": setups_list.VERSION, "entries": [_waiting(close_day=D[-3])]}
    new = setups_list.refresh(state, {"NYSE:AAA": tonight}, _view([_stock("NYSE:AAA", 99.0)]), lambda s: FLAT, cfg, break_atr=0.5)
    assert new["events"] == [] and new["entries"][0]["since"] == D[-3]


def test_a_pick_stands_on_its_line():
    picks = [{"day": D[-1], "symbol": "NYSE:AAA", "pattern": "flag", "kind": "verge", "line": 100.0}, {"day": D[-1], "symbol": "NYSE:OLD", "pattern": "flag", "kind": "verge"}]
    got = setups_list.sent_setups(D[-1], picks=picks, live={}, leaders=[], allowed=None)
    assert got["NYSE:AAA"]["watch"] == 100.0 and got["NYSE:AAA"]["broke"] is False and got["NYSE:OLD"]["level"] == "none"
