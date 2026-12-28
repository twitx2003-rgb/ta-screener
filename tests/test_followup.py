"""What became of the stocks the group was sent (tascreen/followup.py): made-up stocks and prices."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pandas as pd
import pytest

from tascreen import alerts, followup
from tascreen.market_hours import is_trading_day
from tascreen.store import Store

TARGET = date(2026, 12, 17)                 # a Thursday; the week's last session is the 18th
NAMES = {"flag": "דגל"}


def bars(*rows, end: date = TARGET) -> pd.DataFrame:
    """Daily bars ending on `end`: (open, high, low, close) or a close alone."""
    days, at = [], end
    while len(days) < len(rows):
        if is_trading_day(at):
            days.append(at)
        at -= timedelta(days=1)
    rows = [r if isinstance(r, tuple) else (r, r + 1, r - 1, r) for r in rows]
    return pd.DataFrame({"timestamp": pd.to_datetime([f"{d}T14:30:00Z" for d in days[::-1]]),
                         **{k: [float(r[i]) for r in rows] for i, k in enumerate(("open", "high", "low", "close"))},
                         "volume": 1e6})


def ago(n: int) -> date:
    return followup.sessions_until(TARGET, n + 1)[0]


class Bot:
    def __init__(self):
        self.said = []

    def send(self, text, html=False):
        assert html
        self.said.append(text)


@pytest.fixture
def world(tmp_path):
    """A store whose bars are a dict, and a night whose evening report went out."""
    store = Store(tmp_path)
    prices: dict[str, pd.DataFrame] = {}
    store.read_bars = prices.get
    alerts.write_sent(store, TARGET, {"evening": {"picks": []}})
    return store, prices


def test_the_exit_is_a_close_under_it_and_the_target_a_high(world):
    item = {"kind": "opp", "day": ago(3).isoformat(), "symbol": "NASDAQ:A", "exit": 95.0, "target": 110.0}
    dipped = bars(100, (100, 101, 90, 96), (97, 99, 96, 98), (98, 99, 97, 99))         # under it in the session only
    got = followup.follow(item, dipped, TARGET)
    assert got["event"] is None and got["entry"] == 100 and got["last"] == 99 and got["sessions"] == 3
    fell = bars(100, 99, (98, 111, 94, 94.9), 120)                                      # both in one session: the exit
    got = followup.follow(item, fell, TARGET)
    assert got["event"] == "exit" and got["end"] == ago(1) and got["last"] == 94.9 and got["pct"] == pytest.approx(-4.14, abs=0.01)
    ran = followup.follow(item, bars(100, 101, (102, 110, 101, 108), 90), TARGET)
    assert ran["event"] == "target" and ran["end"] == ago(1) and ran["last"] == 108
    assert followup.follow(item, bars(100, 101), TARGET) is None                         # its day is not in the bars
    assert followup.follow({**item, "day": TARGET.isoformat()}, fell, TARGET) is None    # no session since


def test_a_split_since_it_was_sent_moves_the_levels():
    after = bars(50, 50.5, 47, 47)                                                       # 2 for 1: sent at 100, exit 95
    day = ago(3).isoformat()
    for basis in ({"close": 100.0}, {"average": 100.0, "n": 1}, {"scale": 0.5}):
        got = followup.follow({"kind": "opp", "day": day, "symbol": "X:A", "exit": 95.0, **basis}, after, TARGET)
        assert got["exit"] == 47.5 and got["event"] == "exit" and got["end"] == ago(1), basis
    alert = {"kind": "live", "day": day, "symbol": "X:A", "price": 100.0}
    assert followup.follow(alert, after, TARGET) is None                                 # its price is not of these bars
    assert followup.follow({**alert, "price": 50.5}, after, TARGET)["entry"] == 50.5     # an alert counts from its price


def test_what_was_sent_is_read_with_its_levels(world, monkeypatch):
    store, _ = world
    day = ago(2)
    alerts.write_sent(store, day, {
        "opportunities": {"NASDAQ:OPP": {"n": 20, "average": 50.0, "atr": 1.0, "stop": 49.5, "rs": 90}},
        "live": {"NASDAQ:HELD|flag": {"at": "x", "price": 20.0, "line": 19.5},
                 "NASDAQ:BACK|flag": {"at": "x", "price": 10.0, "line": 9.9}},
        "holding_live": {"NASDAQ:MINE|flag": {"price": 5.0}}})                           # the owner's own: never here
    ledger = pd.DataFrame({"symbol": ["NASDAQ:HELD", "NASDAQ:OLD"], "pattern": "flag", "direction": "bullish",
                           "start_day": ["2026-11-20", "2026-11-23"], "breakout_day": [day.isoformat(), "2026-12-01"],
                           "invalidation": [18.0, 30.0], "target": [25.0, 44.0], "scale": 1.0})
    monkeypatch.setattr(store, "read_ledger", lambda: ledger)
    (store.root / "research").mkdir()
    (store.root / "research" / "picks.json").write_text(json.dumps([
        {"day": day.isoformat(), "symbol": "NASDAQ:NEW", "pattern": "flag", "start": "2026-12-01", "close": 9.0,
         "exit": 8.0, "target": 12.0},
        {"day": day.isoformat(), "symbol": "NASDAQ:OLD", "pattern": "flag", "start": "2026-11-23"},
        {"day": "2026-10-01", "symbol": "NASDAQ:LONGAGO", "pattern": "flag", "start": "2026-09-01"}]), encoding="utf-8")
    got = {x["symbol"]: x for x in followup.sent(store, [day])}
    assert set(got) == {"NASDAQ:OPP", "NASDAQ:HELD", "NASDAQ:BACK", "NASDAQ:NEW", "NASDAQ:OLD"}
    assert got["NASDAQ:OPP"]["exit"] == 49.5 and "target" not in got["NASDAQ:OPP"]
    assert (got["NASDAQ:HELD"]["exit"], got["NASDAQ:HELD"]["target"]) == (18.0, 25.0)    # confirmed at the close
    assert "exit" not in got["NASDAQ:BACK"] and got["NASDAQ:BACK"]["price"] == 10.0
    assert (got["NASDAQ:NEW"]["exit"], got["NASDAQ:NEW"]["close"]) == (8.0, 9.0)
    assert (got["NASDAQ:OLD"]["exit"], got["NASDAQ:OLD"]["target"]) == (30.0, 44.0)      # from the ledger


def opp(store, day: date, symbol: str, stop: float) -> None:
    record = alerts.read_sent(store, day)
    record.setdefault("opportunities", {})[symbol] = {"n": 20, "average": None, "stop": stop, "close": None}
    alerts.write_sent(store, day, record)


def test_each_end_is_told_once_and_the_first_night_tells_only_its_own(world):
    store, prices = world
    opp(store, ago(3), "NASDAQ:BEFORE", 95.0)
    opp(store, ago(3), "NASDAQ:TONIGHT", 95.0)
    opp(store, ago(3), "NASDAQ:HOLDS", 95.0)
    prices |= {"NASDAQ:BEFORE": bars(100, 99, 94, 93), "NASDAQ:TONIGHT": bars(100, 99, 98, 94),
               "NASDAQ:HOLDS": bars(100, 101, 102, 103)}
    bot, pushed = Bot(), []
    push = lambda path, what: pushed.append(path.name)                                   # noqa: E731
    got = followup.run_notice(store, TARGET, bot, NAMES, push)
    assert got == {"status": "sent", "followed": 3, "with_exit": 3, "with_target": 0, "ended": 2, "sent_again": 0,
                   "exits": 1, "targets": 0} and pushed == ["followup.json"]
    assert len(bot.said) == 1 and "TONIGHT" in bot.said[0] and "BEFORE" not in bot.said[0] and "HOLDS" not in bot.said[0]
    assert "-5.1%" in bot.said[0] and "היציאה הייתה 95.00" in bot.said[0]                # from the next open, 99
    assert followup.run_notice(store, TARGET, bot, NAMES) == {"status": "already done"}

    friday = date(2026, 12, 18)
    assert followup.run_notice(store, friday, bot, NAMES)["status"] == "waiting for the evening report"
    alerts.write_sent(store, friday, {"evening": {"picks": []}})
    prices["NASDAQ:TONIGHT"] = bars(100, 99, 98, 94, 90, end=friday)
    prices["NASDAQ:HOLDS"] = bars(100, 101, 102, 103, 94, end=friday)
    got = followup.run_notice(store, friday, bot, NAMES)
    assert got["exits"] == 1 and "HOLDS" in bot.said[1] and "TONIGHT" not in bot.said[1]
    quiet = date(2026, 12, 21)
    alerts.write_sent(store, quiet, {"evening": {"picks": []}})
    assert followup.run_notice(store, quiet, bot, NAMES)["status"] == "nothing ended" and len(bot.said) == 2


def test_a_failed_message_is_tried_again(world):
    store, prices = world
    opp(store, ago(1), "NASDAQ:A", 95.0)
    prices["NASDAQ:A"] = bars(100, 94)

    class Down:
        def send(self, text, html=False):
            raise OSError("telegram down")

    with pytest.raises(OSError):
        followup.run_notice(store, TARGET, Down(), NAMES)
    assert not followup.path(store.root).exists()
    bot = Bot()
    assert followup.run_notice(store, TARGET, bot, NAMES)["exits"] == 1 and len(bot.said) == 1


def test_a_stock_sent_again_is_held_to_its_newest_levels_and_counted_once(world):
    store, prices = world
    opp(store, ago(3), "NASDAQ:A", 99.5)                      # its first exit was reached the next day...
    opp(store, ago(2), "NASDAQ:A", 90.0)                      # ...and a newer message moved it
    opp(store, ago(3), "NASDAQ:B", 95.0)
    prices |= {"NASDAQ:A": bars(100, 99, 98, 97), "NASDAQ:B": bars(100, 100, 100, 94)}
    items = followup.followed(store, TARGET)
    assert len(items) == 3 and [x["symbol"] for x in followup.ended(items, {}, TARGET)] == ["NASDAQ:B"]
    assert [x["day"] for x in followup.newest(items) if x["symbol"] == "NASDAQ:A"] == [ago(2).isoformat()]
    table = followup.results(items, bars(200, 200, 200, 200))
    assert table["opp"]["n"] == 2 and table["opp"]["exit"] == 2                          # A by its first message
    opp(store, TARGET, "NASDAQ:B", 80.0)                                                 # sent again tonight
    assert followup.run_notice(store, TARGET, Bot(), NAMES)["status"] == "nothing ended"


def test_the_notice_names_the_pattern_and_the_target():
    base = {"entry": 10.0, "last": 12.5, "pct": 25.0, "end": TARGET, "first": ago(3), "sessions": 4}
    items = [{**base, "id": "b", "kind": "live", "day": "2026-12-14", "symbol": "NASDAQ:WIN", "pattern": "flag",
              "event": "target", "target": 12.0},
             *({**base, "id": str(i), "kind": "opp", "day": "2026-12-11", "symbol": f"NASDAQ:L{i}", "pattern": None,
                "event": "exit", "exit": 9.0, "pct": -i} for i in range(25))]
    text = followup.notice(TARGET, items, NAMES)
    assert text.count("WIN</a>") == 1 and "התראה מהמסחר מ-14/12 (דגל): היעד 12.00, סגירה 12.50 · +25.0%" in text
    assert text.index("הגיעו ליעד") < text.index("נסגרו מתחת") and "ועוד 5." in text and "לא ייעוץ השקעות" in text


def test_the_week_against_the_index(world):
    store, prices = world
    for symbol, closes in {"NASDAQ:UP": (100, 100, 105, 110), "NASDAQ:OUT": (100, 100, 94, 120)}.items():
        opp(store, ago(3), symbol, 95.0)
        prices[symbol] = bars(*closes)
    index = bars(200, 200, 202, 204)
    items = followup.followed(store, TARGET)
    table = followup.results(items, index)
    # UP from 100 to 110 while the index made 2%; OUT left at 94 after a session of 1%, its later rise not counted
    assert table == {"opp": {"n": 2, "pct": pytest.approx(2.0), "market": pytest.approx(1.5), "up": 1, "target": 0, "exit": 1}}
    text = followup.weekly_message(TARGET, items, table)
    assert "בממוצע +2.0% · מדד S&amp;P 500 באותם ימים +1.5%" in text and "1 מתוך 2 בעלייה · אחת נסגרה מתחת ליציאה" in text
    assert "עדיין מעל נקודת היציאה (1):</b> UP" in text and "הכי חזקות" not in text      # too few for a best and a worst
    assert followup.results(items, None) == {} and "None" not in text


def test_an_alert_is_compared_from_its_own_session():
    index = {ago(1): (100.0, 102.0), TARGET: (103.0, 104.04)}
    x = {"kind": "live", "day": ago(1).isoformat(), "first": TARGET, "end": TARGET}
    assert followup._market(x, index) == pytest.approx(2.0)                              # its session's close to today's
    assert followup._market({**x, "kind": "pick"}, index) == pytest.approx(1.0097, abs=0.001)
    assert followup._market({**x, "kind": "pick"}, {}) is None


def test_the_weekly_summary_goes_once_after_the_last_session(tmp_path, monkeypatch):
    import run
    import tascreen.notify
    from tascreen import research

    settings, store, bot = run.load_settings(), Store(tmp_path), Bot()
    friday = date(2026, 12, 18)
    prices = {"NASDAQ:A": bars(100, 101, 103, end=friday), settings.flow.benchmark: bars(50, 50, 49, end=friday)}
    store.read_bars = prices.get
    monkeypatch.setattr(tascreen.notify, "from_environment", lambda: bot)
    opp(store, date(2026, 12, 16), "NASDAQ:A", 90.0)
    assert run._weekly_summary(settings, store, TARGET) == {"status": "not due"}
    assert run._weekly_summary(settings, store, friday)["status"] == "waiting for the evening report"
    alerts.write_sent(store, friday, {"evening": {"picks": []}})
    got = run._weekly_summary(settings, store, friday)
    assert got == {"status": "sent", "followed": 1} and "סיכום שבועי" in bot.said[0] and len(bot.said) == 1
    assert run._weekly_summary(settings, store, friday) == {"status": "already sent"}
    # a holiday Friday: Thursday closes the week; the research team's own review joins the message
    thursday = date(2026, 12, 24)
    alerts.write_sent(store, thursday, {"evening": {"picks": []}})
    opp(store, date(2026, 12, 22), "NASDAQ:A", 90.0)
    prices |= {"NASDAQ:A": bars(100, 101, 103, end=thursday), settings.flow.benchmark: bars(50, 50, 49, end=thursday)}
    monkeypatch.setattr("tascreen.llm.ClaudeCodeLLM", lambda **k: None)
    monkeypatch.setattr(research, "read_picks", lambda store: [{"day": "2026-12-01"}])
    monkeypatch.setattr(research, "weekly_review", lambda *a: {
        "counts": {"picks": 4, "decided": 2, "target": 1, "failed": 1}, "baseline": {}, "lessons": 3, "summary_he": "מילה."})
    got = run._weekly_summary(settings, store, thursday)
    assert got["lessons"] == 3 and len(bot.said) == 2 and "צוות המחקר" in bot.said[1] and "S&amp;P 500" in bot.said[1]
    from tascreen.errors import ProviderError

    def down(*a):
        raise ProviderError("no answer")

    monkeypatch.setattr(research, "weekly_review", down)
    followup.write(store.root, {})
    got = run._weekly_summary(settings, store, thursday)
    assert got["review_error"] == "ProviderError" and "S&amp;P 500" in bot.said[2]        # the results go without it


def test_a_pick_is_saved_with_the_levels_it_is_held_to(tmp_path):
    from tascreen import research

    store = Store(tmp_path)
    pick = {"candidate": {"symbol": "NASDAQ:A", "pattern": "flag", "kind": "breakout", "close": 10.0, "target": 12.0,
                          "invalidation": 9.0, "record": None}, "conviction": 7, "scores": {}, "why_he": "x"}
    research.record_picks(store, TARGET, {"picks": [pick]})
    saved = research.read_picks(store)[0]
    assert (saved["close"], saved["target"], saved["exit"]) == (10.0, 12.0, 9.0)
