"""The app's data of the night (tascreen/appdata.py), from a synthetic scan."""
from __future__ import annotations

import json

from scan_setup import RULES, _setup
from tascreen import appdata, setups_list
from tascreen.web.data import ScanRepository


def _files(tmp_path):
    settings, store, day = _setup(tmp_path)
    return store, ScanRepository(store, RULES).current(), day


def test_every_file_of_the_night(tmp_path):
    store, view, day = _files(tmp_path)
    files = appdata.build(store, view, benchmark="AMEX:SPY", break_atr=0.5)
    assert {"snapshot.json", "symbols.json", "stocks/H.json", "stocks/D.json"} == set(files)
    snapshot = json.loads(files["snapshot.json"])
    assert snapshot["day"] == day.isoformat() and len(snapshot["sessions"]) == appdata.SESSIONS_AHEAD + 1
    assert snapshot["sessions"][0][0] < snapshot["sessions"][0][1] and snapshot["list"]["entries"] == [] and snapshot["flow"] is None
    hs = json.loads(files["stocks/H.json"])["HS"]
    assert len(hs["days"]) == len(hs["closes"]) == appdata.CLOSES and hs["close"] == hs["closes"][-1]
    assert hs["low"] <= hs["close"] <= hs["high"] and set(hs["averages"]) == {"20", "50", "150"}
    assert any(p["name"] and p["line"] for p in hs["patterns"] + json.loads(files["stocks/D.json"])["DB"]["patterns"])
    assert [t for t, _ in json.loads(files["symbols.json"])] == ["DB", "HS"]


def test_the_exit_of_a_listed_stock(tmp_path, monkeypatch):
    store, view, day = _files(tmp_path)
    entry = {"symbol": "NASDAQ:DB", "kind": "opp", "text": "t", "since": day.isoformat(), "watch": 100.0, "atr": 2.0, "target": 120.0, "from_lists": True}
    monkeypatch.setattr(setups_list, "read", lambda root: {"day": day.isoformat(), "entries": [entry, {**entry, "symbol": "NYSE:HS", "level": "none", "kind": "flow"}],
                                                           "events": [{"symbol": "NYSE:X", "what": "removed", "reason": "fell_back"}, {"symbol": "NYSE:Y", "what": "added"}]})
    got = appdata.bot_list(store, view, 0.5)
    db, hs = sorted(got["entries"], key=lambda e: e["ticker"])
    assert (db["level"], db["exit"], db["target"], db["mine"]) == (100.0, 99.0, 120.0, True) and len(db["spark"]) == appdata.SPARK
    assert "level" not in hs and "exit" not in hs and [x["ticker"] for x in got["left"]] == ["X"] and got["left"][0]["reason"]


def test_shards():
    assert [appdata.shard(t) for t in ("NVLT", "brk.b", "9X")] == ["N", "B", "0"]


def test_the_ones_at_their_line_come_first_and_a_waiting_one_has_no_exit(tmp_path, monkeypatch):
    store, view, day = _files(tmp_path)
    close = float(store.read_bars("NASDAQ:DB")["close"].iloc[-1])
    entry = {"kind": "line", "level": "line", "text": "t", "since": "2026-01-02", "atr": 2.0, "from_lists": False}
    monkeypatch.setattr(setups_list, "read", lambda root: {"day": day.isoformat(), "entries": [
        {**entry, "symbol": "NYSE:HS", "since": day.isoformat(), "watch": 1.0}, {**entry, "symbol": "NASDAQ:DB", "watch": close * 1.01, "broke": False}]})
    db, hs = appdata.bot_list(store, view, 0.5)["entries"]
    assert db["ticker"] == "DB" and db["at_line"] is True and db["from_line"] < 0 and "exit" not in db
    assert "at_line" not in hs and hs["exit"] == 0.0


def test_every_listed_stock_has_its_analysis(tmp_path):
    store, view, day = _files(tmp_path)
    symbols = ["NASDAQ:DB", "NYSE:HS", "NYSE:NONE", "NASDAQ:DB"]
    found, charts = appdata.analyses(store, view, symbols, lambda svg: svg.encode())
    assert set(found) == {"DB", "HS"} and len(charts) == 2
    db = found["DB"]
    assert db["day"] == day.isoformat() and db["parts"][0]["part"] == "headline" and {"up", "down"} & {p["part"] for p in db["parts"]}
    assert all(p["text"] and p["title"] for p in db["parts"]) and b"<svg" in charts[db["image"]]

    def broken(svg):
        raise OSError("no tool")

    found, charts = appdata.analyses(store, view, symbols[:1], broken)
    assert found["DB"]["parts"] and "image" not in found["DB"] and charts == {}          # the words come anyway
