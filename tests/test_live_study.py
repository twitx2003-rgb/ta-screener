"""What blocks the live alerts (tascreen/live_study.py): made-up stocks and prices."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date

import pandas as pd
import pytest

from scan_setup import _setup
from tascreen import live_study
from tascreen.market_hours import next_sessions
from tascreen.store import Store


def _bars(*days):
    """(open, high, low, close) a day."""
    return pd.DataFrame([dict(zip(("open", "high", "low", "close"), d)) for d in days])


@pytest.mark.parametrize("day, price", [
    ((99, 100.2, 98, 100), None),                    # a touch is not a crossing
    ((99, 101, 98, 100.8), 100.5),                   # through the line in the session
    ((101, 103, 100.5, 102), 101),                   # opened just over it
    ((105, 107, 104, 106), None),                    # ran away: never back at the line
    ((105, 107, 101, 106), 102),                     # ...or back to it
])
def test_when_a_session_alerts(day, price):
    got = live_study.crossing(_bars(day), 0, 100.0, 0.5, 2.0)
    assert got is None if price is None else got == pytest.approx(price)


def test_what_became_of_an_alert():
    bars = _bars(*[(100, 103, 99, 102)] * 5, (100, 101, 98, 99), *[(100, 112, 99, 110)] * 10)
    got = live_study.outcome(bars, 0, 100.0, 100.0)
    assert got == {"fell_back": False, "ret": pytest.approx(10.0), "under_line": True}
    assert live_study.outcome(bars, 10, 100.0, 100.0)["ret"] is None                 # not ten sessions yet
    day = {"day": date(2026, 1, 5), "session": date(2026, 1, 6), "average": 0.5, "rows": [{**_row("A:1"), **got}]}
    json.dumps(live_study.summarise([day], per_pattern=2))                            # 2026-12-28: numpy's numbers did not


def _row(symbol, pattern="flag", crossed=True, ret=1.0, **off):
    ok = {f: True for f in (*live_study.FILTERS, "strict")} | off
    return {"symbol": symbol, "pattern": pattern, "ok": ok, "crossed": crossed, "fell_back": False, "ret": ret,
            "under_line": False}


def test_each_filter_is_taken_off_alone():
    day = {"day": date(2026, 1, 5), "session": date(2026, 1, 6), "average": 0.5, "rows": [
        _row("A:1"), _row("A:1", "wedge"), _row("A:2", nearest=False), _row("A:3", nearest=False, exchange=False),
        _row("A:4", flow=False), _row("A:5", crossed=False)]}
    got = live_study.summarise([day], per_pattern=2)
    assert {k: v["alerts"] for k, v in got["scenarios"].items()} == {
        "today": 1, "no_cap": 2, "no_cap_all_exchanges": 2, "no_cap_all_patterns": 2, "no_cap_no_flow": 2,
        "no_cap_stretched_too": 2, "no_cap_strict_flow": 2}
    assert live_study.summarise([day], per_pattern=9)["scenarios"]["no_cap_all_exchanges"]["alerts"] == 3
    assert got["stocks_a_day"] == {"near": 5, "pattern": 5, "nearest": 3, "flow": 2, "stretched": 2, "exchange": 2}
    assert got["scenarios"]["today"]["beat_average_stock"] == 1


def test_the_public_part_has_counts_and_no_returns():
    day = {"day": date(2026, 1, 5), "session": date(2026, 1, 6), "average": 0.5, "rows": [_row("A:1", ret=1.23)]}
    report = live_study.summarise([day], 2)
    text = json.dumps(live_study.public(report))
    assert "1.23" not in text and "ret10" not in text and "A:1" not in text
    assert "+1.2%" in live_study.message(report) and "A:1" not in live_study.message(report)
    assert live_study.message(live_study.summarise([], 2))


def test_a_saved_scan_is_replayed_against_the_next_session(tmp_path):
    """The double bottom still forming on the scan's day crosses its line the day after."""
    settings, store, day = _setup(tmp_path)
    symbol = "NASDAQ:DB"
    bars = store.read_bars(symbol)
    close = float(bars["close"].iloc[-1])
    line = live_study.forming_bullish(_view(store, day))[0]["line"]
    after = bars.iloc[-1:].copy()
    after["timestamp"] = after["timestamp"] + (pd.Timestamp(next_sessions(day, 1)[0]) - pd.Timestamp(day))
    after[["open", "high", "low", "close"]] = [close, line * 1.012, close * 0.99, line * 1.01]
    for name, frame in ((symbol, bars), (settings.flow.benchmark, bars.assign(symbol=settings.flow.benchmark))):
        store.write_bars(name, pd.concat([frame, after.assign(symbol=name)], ignore_index=True))
    settings = replace(settings, alerts=replace(settings.alerts, watch_pct=15.0),
                       universe=replace(settings.universe, min_avg_volume=0.0))
    got = live_study.run(settings, {"double_bottom"}, workers=1)
    assert got["sessions"] == 1 and got["stocks_a_day"]["pattern"] == 1
    assert got["scenarios"]["no_cap_no_flow"]["alerts"] == 1
    assert got["scenarios"]["no_cap_no_flow"]["fell_back_same_day"] == 0
    assert got["scenarios"]["today"]["alerts"] == 0          # too few bars for the money-flow map


def _view(store: Store, day: date):
    from tascreen.patterns.rules import load_rules
    from tascreen.web.data import ScanRepository

    view = ScanRepository(store, load_rules()).current()
    assert view.day == day
    return view
