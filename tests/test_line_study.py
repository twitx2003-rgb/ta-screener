"""The study of what was sent and of the breakout-line rule, on made-up bars."""
from __future__ import annotations

import json
from datetime import date

import pandas as pd
import pytest

from tascreen import followup, line_study
from test_followup import bars


def test_the_nights_count_every_step():
    target = date(2026, 12, 17)
    before, last = followup.sessions_until(target, 4)[0], followup.sessions_until(target, 2)[0]
    sent = [{"id": "1", "kind": "opp", "day": before.isoformat(), "symbol": "X:A", "pattern": None, "exit": 95.0},
            {"id": "2", "kind": "pick", "day": before.isoformat(), "symbol": "X:B", "pattern": "flag", "exit": 90.0, "target": 105.0},
            {"id": "3", "kind": "opp", "day": before.isoformat(), "symbol": "X:C", "pattern": None, "exit": 95.0},
            {"id": "4", "kind": "opp", "day": before.isoformat(), "symbol": "X:NONE", "pattern": None, "exit": 95.0},
            {"id": "5", "kind": "opp", "day": target.isoformat(), "symbol": "X:C", "pattern": None, "exit": 80.0}]
    prices = {"X:A": bars(100, 99, 94, 93), "X:B": bars(100, 101, 102, (103, 106, 102, 104)), "X:C": bars(100, 99, 98, 90)}
    first, second = line_study.nights(sent, [last, target], prices.get)
    assert (first["exits"], first["targets"], first["ended_before"]) == (1, 0, 0)
    assert (second["exits"], second["targets"], second["ended_before"], second["sent_again"]) == (1, 1, 1, 1)
    assert (second["sent"], second["followed"], second["with_exit"], second["with_target"], second["stocks"]) == (4, 3, 3, 1, 3)


def test_a_breakout_is_measured_from_the_next_open_against_the_average_stock():
    closes = [100 + (i % 2) for i in range(80)] + [103] + [103 + i * 0.5 for i in range(1, 31)]
    one = bars(*closes)
    days = list(one["timestamp"].dt.date)
    row = {"symbol": "X:A", "pattern": "flag", "direction": "bullish", "breakout_day": days[80].isoformat(), "breakout_price": 102.0,
           "breakout_close": 103.0, "outcome": "target"}
    ledger = pd.DataFrame([row, {**row, "pattern": "pennant"}, {**row, "pattern": "bad"}, {**row, "direction": "bearish"},
                           {**row, "breakout_day": days[100].isoformat()}])                       # the last: not 20 sessions yet
    want = (closes[101] / closes[81] - 1) * 100
    found = line_study.breakouts(ledger, lambda s: one, dict.fromkeys(days, 1.0), skip={"bad"}, max_over_50_atr=3.0, min_volume=1e5, volume_days=30)
    assert len(found) == 1 and found[0]["ret"] == pytest.approx(want) and found[0]["over"] == pytest.approx(want - 1)
    assert found[0]["gap"] == pytest.approx(0.98, abs=0.01) and found[0]["stretched"] is False
    assert line_study.breakouts(ledger, lambda s: one, dict.fromkeys(days, 1.0), skip=set(), max_over_50_atr=3.0, min_volume=1e7, volume_days=30) == []
    rows = [{**found[0], "gap": g, "stretched": s} for g, s in ((1, False), (2.0, False), (3, False), (9, False), (1, True))]
    table = line_study.table(rows)
    assert {k: v["n"] for k, v in table.items()} == {"line": 2, "near": 1, "far": 1, "stretched": 1} and table["line"]["target"] == 2


def test_the_average_stock_needs_many_and_the_log_gets_no_returns():
    class None_:
        pass

    one = bars(*range(100, 140))
    many = [f"X:{i}" for i in range(20)]
    average = line_study.average_stock(None_, many, lambda s: one)
    day = one["timestamp"].iloc[0].date()
    assert average[day] == pytest.approx((119 / 100 - 1) * 100) or average[day] == pytest.approx((120 / 100 - 1) * 100)
    assert line_study.average_stock(None_, many[:5], lambda s: one) == {}
    kind = {"n": 3, "pct": 1.234, "market": 0.777, "up": 2, "target": 1, "exit": 0}
    group = {"n": 4, "beat_average": 1, "decided": 2, "target": 1, "ret": 2.345, "median": 2.111, "over": 0.999}
    report = {"status": "ok", "until": "2026-12-24", "messages": 3, "measured": 3, "sent": {"2026-12": {"opp": kind}, "all": {"opp": kind}},
              "nights": [], "line": {"from": "2024-01-02", "all": {"line": group}, "recent": {"line": group}}}
    log = json.dumps(line_study.public(report))
    assert "1.234" not in log and "2.345" not in log and "0.999" not in log and '"n": 4' in log
    text = line_study.message(report)
    assert "+1.2%" in text and "+2.3%" in text and "12/2026" in text and "הכלל שלך" in text
