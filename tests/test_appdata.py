"""The app's data of the night (tascreen/appdata.py), from a synthetic scan."""
from __future__ import annotations

import json

import synth
from scan_setup import RULES, _setup
from tascreen import appdata, setups_list
from tascreen.web.data import ScanRepository


def _files(tmp_path):
    settings, store, day = _setup(tmp_path)
    return store, ScanRepository(store, RULES).current(), day


def test_every_file_of_the_night(tmp_path):
    store, view, day = _files(tmp_path)
    files = appdata.build(store, view, benchmark="AMEX:SPY", break_atr=0.5)
    assert {"snapshot.json", "symbols.json", "quotes.json", "stocks/H.json", "stocks/D.json"} == set(files)
    snapshot = json.loads(files["snapshot.json"])
    assert snapshot["day"] == day.isoformat() and len(snapshot["sessions"]) == appdata.SESSIONS_AHEAD + 1
    assert snapshot["sessions"][0][0] < snapshot["sessions"][0][1] and snapshot["list"]["entries"] == [] and snapshot["flow"] is None
    hs = json.loads(files["stocks/H.json"])["HS"]
    assert len(hs["days"]) == len(hs["closes"]) == appdata.CLOSES and hs["close"] == hs["closes"][-1]
    assert hs["low"] <= hs["close"] <= hs["high"] and set(hs["averages"]) == {"20", "50", "150"}
    assert any(p["name"] and p["line"] for p in hs["patterns"] + json.loads(files["stocks/D.json"])["DB"]["patterns"])
    assert [t for t, _ in json.loads(files["symbols.json"])] == ["DB", "HS"]
    assert json.loads(files["quotes.json"])["HS"] == [hs["close"], hs["change"]]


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


def test_an_added_stock_gets_its_analysis_at_once(tmp_path, monkeypatch, capsys):
    import run
    from tascreen import alerts, appfeed
    from tascreen.bars import BarsJob
    from tascreen.config import load_settings

    wrote, bars = {}, synth.from_knots([(0, 60), (90, 90), (130, 80), (259, 110)], noise=0.5, wiggle=0.5)

    class Branch:
        def read(self, path, at):
            return {"OLD": {"day": "2026-01-02", "parts": []}}

        def write(self, files, change):
            wrote.update(files, **change("head"))

    def update(self, session, symbol):
        if symbol == "NYSE:NONE":
            raise OSError("no such stock")
        self.store.write_bars(symbol, bars.assign(symbol=symbol))

    monkeypatch.setattr(appfeed, "from_environment", lambda: type("Feed", (), {"branch": Branch()})())
    monkeypatch.setattr(run, "make_market", lambda settings: type("Client", (), {"with_session": lambda self, work: work(None)})())
    monkeypatch.setattr(BarsJob, "update_symbol", update)
    monkeypatch.setattr(BarsJob, "target", bars["timestamp"].iloc[-1].date(), raising=False)
    monkeypatch.setattr(alerts, "default_png", lambda svg: svg.encode())
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    (tmp_path / "added.json").write_text(json.dumps({"NASDAQ:TINY": "Tiny Works", "NYSE:NONE": ""}), encoding="utf-8")
    assert run.app_added(load_settings(), str(tmp_path / "added.json")) == 0
    found = json.loads(wrote["analyses.json"])
    assert set(found) == {"OLD", "TINY"} and found["TINY"]["parts"] and found["TINY"]["image"] in wrote
    assert found["TINY"]["stock"]["name"] == "Tiny Works" and len(found["TINY"]["stock"]["closes"]) > 100     # its screen too
    out = capsys.readouterr().out
    assert "added: 2 analyses=1 charts=1" in out and "TINY" not in out                                       # the log is public


def test_the_analyses_are_saved_some_at_a_time():
    import pytest

    from tascreen.errors import ProviderError

    waits, sizes, refuse = [], [], [2]

    class Branch:
        now = {"T0": {"image": "img/0.png"}, "GONE": {"day": "x"}}

        def head(self):
            return "head"

        def read(self, path, at):
            return self.now

        def write(self, files, change):
            if len(sizes) == 1 and refuse[0]:                  # GitHub had enough for a while
                refuse[0] -= 1
                raise ProviderError("the app's branch: GitHub 403")
            sizes.append(len(files))
            self.now = json.loads(change("head")["analyses.json"])

    branch, found = Branch(), {f"T{i}": {"image": f"img/{i}.png"} for i in range(120)}
    found["BARE"] = {"day": "x"}
    pictures = {x["image"]: b"png" for x in found.values() if "image" in x}
    assert appdata.save_analyses(branch, found, pictures, waits.append) == 119          # one was there already
    assert sizes == [50, 50, 19] and waits == [60, 60, 120, 60] and branch.now == found  # GONE left at the end
    sizes[:], refuse[0], branch.now = [], 9, {"GONE": {"day": "x"}}
    with pytest.raises(ProviderError):
        appdata.save_analyses(branch, found, pictures, waits.append)
    assert len(branch.now) == 52 and "T0" in branch.now                                  # what was saved stays
