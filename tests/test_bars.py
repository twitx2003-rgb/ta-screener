from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone

import pytest

from fakes import FakeClient, FakeOhlcv
from tascreen.bars import BarsJob, merge_bars, update_all
from tascreen.config import BarsSettings, MarketSettings
from tascreen.store import Store

# Wed 2026-09-23, 22:00 UTC = 18:00 New York: the 23rd's session is complete.
AFTER_CLOSE = datetime(2026, 9, 23, 22, 0, tzinfo=timezone.utc)
# Wed 2026-09-23, 15:00 UTC = 11:00 New York: the 23rd's bar is a partial session.
DURING = datetime(2026, 9, 23, 15, 0, tzinfo=timezone.utc)
DAY = date(2026, 9, 23)


def _job(tmp_path, now=AFTER_CLOSE, **bars):
    settings = BarsSettings(**{"history": 300, "session_batch": 2, **bars})
    return BarsJob(Store(tmp_path), settings, MarketSettings(), delays=(), now=now)


def _run(job, source, symbols):
    client = FakeClient(source)
    return update_all(client, job, symbols, progress=lambda line: None), client


def test_first_fetch_takes_the_configured_history(tmp_path):
    job, source = _job(tmp_path), FakeOhlcv(DAY)
    report, _ = _run(job, source, ["NASDAQ:AAA"])
    assert report["counts"] == {"new": 1}
    stored = job.store.read_bars("NASDAQ:AAA")
    assert len(stored) == 300 and stored["timestamp"].iloc[-1].date() == DAY
    assert source.calls[0][1]["count"] == 300
    assert job.store.bars_path("NASDAQ:AAA").name == "NASDAQ_AAA.parquet"


def test_partial_session_is_not_stored(tmp_path):
    job, source = _job(tmp_path, now=DURING), FakeOhlcv(DAY)
    _run(job, source, ["NASDAQ:AAA"])
    stored = job.store.read_bars("NASDAQ:AAA")
    assert stored["timestamp"].iloc[-1].date() == date(2026, 9, 22)
    assert job.target == date(2026, 9, 22)


def test_up_to_date_symbols_are_not_called_again(tmp_path):
    job, source = _job(tmp_path), FakeOhlcv(DAY)
    _run(job, source, ["NASDAQ:AAA", "NYSE:BBB"])
    source.calls.clear()
    report, client = _run(job, source, ["NASDAQ:AAA", "NYSE:BBB"])
    assert source.calls == [] and client.sessions_opened == 0
    assert report["counts"] == {"up_to_date": 2}


def test_update_fetches_only_new_sessions_plus_the_overlap(tmp_path):
    # Stored up to Fri 2026-09-18; now it is Wed 23rd after the close: 3 new sessions.
    old = _job(tmp_path, now=datetime(2026, 9, 18, 22, 0, tzinfo=timezone.utc))
    _run(old, FakeOhlcv(date(2026, 9, 18)), ["NASDAQ:AAA"])

    job, source = _job(tmp_path), FakeOhlcv(DAY)
    report, _ = _run(job, source, ["NASDAQ:AAA"])
    assert report["counts"] == {"updated": 1}
    assert source.calls[0][1]["count"] == 3 + 5
    stored = job.store.read_bars("NASDAQ:AAA")
    assert stored["timestamp"].iloc[-1].date() == DAY and len(stored) == 303
    assert not stored["timestamp"].dt.date.duplicated().any()


def test_a_split_rescales_history_and_forces_a_full_refetch(tmp_path):
    old = _job(tmp_path, now=datetime(2026, 9, 18, 22, 0, tzinfo=timezone.utc))
    _run(old, FakeOhlcv(date(2026, 9, 18)), ["NASDAQ:AAA"])

    job, source = _job(tmp_path), FakeOhlcv(DAY)
    source.scale["NASDAQ:AAA"] = 0.25                   # a 4-for-1 split
    report, _ = _run(job, source, ["NASDAQ:AAA"])
    assert report["counts"] == {"refetched": 1}
    assert "differs" in report["refetched"]["NASDAQ:AAA"]
    assert [c[1]["count"] for c in source.calls] == [8, 300]
    stored = job.store.read_bars("NASDAQ:AAA")
    assert len(stored) == 300 and stored["close"].max() < 50       # all rescaled (unscaled >= 50)


def test_one_failing_symbol_does_not_stop_the_run(tmp_path):
    job, source = _job(tmp_path), FakeOhlcv(DAY)
    source.missing.add("NYSE:BAD")
    report, _ = _run(job, source, ["NASDAQ:AAA", "NYSE:BAD", "NYSE:CCC"])
    assert report["counts"] == {"new": 2, "failed": 1}
    assert "no data" in report["failed"]["NYSE:BAD"]
    assert job.store.read_status()["NYSE:BAD"]["status"] == "failed"
    assert job.store.read_bars("NYSE:BAD") is None


def test_a_symbol_tradingview_no_longer_knows_is_gone_not_failed(tmp_path):
    job, source = _job(tmp_path), FakeOhlcv(DAY)
    source.gone.add("NYSE:OLD")
    report, _ = _run(job, source, ["NASDAQ:AAA", "NYSE:OLD"])
    assert report["counts"] == {"new": 1, "gone": 1}
    assert report["failed"] == {} and "invalid symbol" in report["gone"]["NYSE:OLD"]


def test_a_symbol_that_stopped_trading_is_kept_but_flagged_stale(tmp_path):
    job, source = _job(tmp_path), FakeOhlcv(date(2026, 9, 16))   # halted after the 16th
    report, _ = _run(job, source, ["NASDAQ:OLD"])
    assert report["counts"] == {"stale": 1}
    assert "older than 2026-09-23" in report["stale"]["NASDAQ:OLD"]


def test_one_session_per_batch(tmp_path):
    job, source = _job(tmp_path, session_batch=2), FakeOhlcv(DAY)
    _, client = _run(job, source, ["A:1", "A:2", "A:3", "A:4", "A:5"])
    assert client.sessions_opened == 3


def test_concurrency_keeps_every_result(tmp_path):
    job, source = _job(tmp_path, concurrency=3, session_batch=10), FakeOhlcv(DAY)
    report, _ = _run(job, source, [f"A:{i}" for i in range(7)])
    assert report["counts"] == {"new": 7}


def test_merge_needs_an_overlap(tmp_path):
    job = _job(tmp_path)
    source = FakeOhlcv(DAY)
    a = asyncio.run(job._fetch(source, "A:1", 300)).iloc[:100]
    b = asyncio.run(job._fetch(source, "A:1", 300)).iloc[200:]
    merged, reason = merge_bars(a, b, 0.05)
    assert merged is None and "no overlapping" in reason


def test_merge_keeps_a_stored_day_the_answer_left_out(tmp_path):
    whole = asyncio.run(_job(tmp_path)._fetch(FakeOhlcv(DAY), "A:1", 300))
    stored, fresh = whole.iloc[:-1], whole.iloc[-6:].drop(whole.index[-2])
    merged, _ = merge_bars(stored, fresh, 0.05)
    assert merged["timestamp"].tolist() == whole["timestamp"].tolist()


def test_audit_separates_market_wide_closures_from_single_symbol_gaps(tmp_path):
    job, source = _job(tmp_path), FakeOhlcv(DAY)
    symbols = ["A:1", "A:2", "A:3"]
    _run(job, source, symbols)
    closed, halted = date(2026, 9, 10), date(2026, 9, 15)
    for symbol in symbols:                              # every symbol lacks `closed`
        frame = job.store.read_bars(symbol)
        drop = frame["timestamp"].dt.date.eq(closed)
        if symbol == "A:3":
            drop |= frame["timestamp"].dt.date.eq(halted)
        job.store.write_bars(symbol, frame[~drop].reset_index(drop=True))

    from tascreen.bars import audit_bars
    report = audit_bars(job.store, symbols + ["A:NONE"], DAY, min_spanning=2)
    assert report["market_wide_missing_days"] == [closed.isoformat()]
    assert report["symbols_with_gaps"] == {"A:3": [halted.isoformat()]}
    assert report["absent"] == ["A:NONE"] and report["behind_target"] == []
    assert report["bars_on_non_trading_days"] == {}
    # too few symbols span the day for it to count as market-wide
    assert audit_bars(job.store, symbols, DAY)["market_wide_missing_days"] == []


def test_sparse_series_are_reported(tmp_path):
    job, source = _job(tmp_path), FakeOhlcv(DAY)
    _run(job, source, ["A:1"])
    frame = job.store.read_bars("A:1")
    job.store.write_bars("A:1", frame.iloc[::3].reset_index(drop=True))    # every third bar
    from tascreen.bars import audit_bars, coverage
    assert coverage(list(frame["timestamp"].dt.date)) == pytest.approx(1.0)
    report = audit_bars(job.store, ["A:1"], DAY)
    assert 0.3 < report["sparse_series"]["A:1"] < 0.37


@pytest.mark.parametrize("value", [100, 10_000])
def test_history_bounds(value):
    from tascreen.errors import ConfigError

    with pytest.raises(ConfigError):
        BarsSettings(history=value)


class _FlakyClient(FakeClient):
    """Sessions whose number is in `broken` fail to open (as seen from GitHub's runners)."""

    def __init__(self, session, broken):
        super().__init__(session)
        self.broken = set(broken)

    def with_session(self, work):
        self.sessions_opened += 1
        if self.sessions_opened in self.broken:
            from tascreen.errors import ProviderError
            raise ProviderError("could not open a TradingView session")
        return asyncio.run(work(self.session))


def test_a_failed_session_is_tried_again_after_a_pause(tmp_path):
    job = _job(tmp_path, session_batch=2)
    client = _FlakyClient(FakeOhlcv(DAY), broken={2})
    waits = []
    report = update_all(client, job, ["A:1", "A:2", "A:3", "A:4", "A:5"], progress=lambda l: None,
                        wait=waits.append)
    assert report["counts"] == {"new": 5}
    assert waits == [120] and client.sessions_opened == 4


def test_no_pause_runs_past_the_deadline(tmp_path):
    from datetime import datetime, timedelta, timezone

    job = _job(tmp_path, session_batch=2)
    job.stop_at = datetime.now(timezone.utc) + timedelta(seconds=60)
    client = _FlakyClient(FakeOhlcv(DAY), broken={2})
    waits = []
    report = update_all(client, job, ["A:1", "A:2", "A:3", "A:4", "A:5"], progress=lambda l: None,
                        wait=waits.append)
    assert report["counts"] == {"new": 3, "failed": 2} and waits == []
    assert "session failed" in report["failed"]["A:3"]


def test_sessions_that_keep_failing_defer_the_rest(tmp_path):
    job = _job(tmp_path, session_batch=1)
    client = _FlakyClient(FakeOhlcv(DAY), broken={1, 2, 3, 4, 5})
    waits = []
    report = update_all(client, job, [f"A:{i}" for i in range(6)], progress=lambda l: None,
                        wait=waits.append)
    assert report["counts"] == {"failed": 1, "deferred": 5}
    assert client.sessions_opened == 3 and waits == [120, 600]   # no more knocking after three


# ------------------------------------------------ the daily quota: batch rows
PREV_CLOSE = datetime(2026, 9, 22, 22, 0, tzinfo=timezone.utc)      # Tuesday's session complete


def _stored_until_tuesday(tmp_path, symbols):
    from fakes import FakeBatch

    update_all(FakeClient(FakeBatch(date(2026, 9, 22))), _job(tmp_path, now=PREV_CLOSE), symbols,
               progress=lambda l: None)
    return FakeBatch(DAY)


def test_a_symbol_one_session_behind_gets_its_bar_from_a_batch_row(tmp_path):
    symbols = [f"NASDAQ:S{n}" for n in range(60)]
    source = _stored_until_tuesday(tmp_path, symbols)
    job = _job(tmp_path)
    report = update_all(FakeClient(source), job, symbols, progress=lambda l: None)
    assert report["counts"] == {"updated": 60} and report["batch"]["symbols"] == 60
    tools = [name for name, _ in source.calls]
    assert tools.count("mcp-tv-get-symbol-data-batch") == 2 and tools.count("mcp-tv-get-ohlcv") == 3
    stored = job.store.read_bars("NASDAQ:S7").iloc[-1]
    expected = source.bars_for("NASDAQ:S7")[-1]
    assert stored["timestamp"].date() == DAY
    assert [stored[c] for c in ("open", "high", "low", "close", "volume")] == pytest.approx(
        [expected[k] for k in ("o", "h", "l", "c", "v")])


def test_a_split_since_the_last_bar_goes_the_ohlcv_way(tmp_path):
    symbols = ["NASDAQ:AAA", "NASDAQ:BBB", "NASDAQ:CCC", "NASDAQ:DDD"]
    source = _stored_until_tuesday(tmp_path, symbols)
    source.scale["NASDAQ:DDD"] = 0.5                       # a 2-for-1 split: every past price halves
    report = update_all(FakeClient(source), _job(tmp_path), symbols, progress=lambda l: None)
    assert report["counts"] == {"updated": 3, "refetched": 1} and report["batch"]["previous_close_mismatch"] == 1


def test_batch_rows_that_disagree_with_the_daily_bars_are_not_used(tmp_path):
    symbols = ["NASDAQ:AAA", "NASDAQ:BBB", "NASDAQ:CCC"]
    source = _stored_until_tuesday(tmp_path, symbols)
    source.wrong = set(symbols)
    report = update_all(FakeClient(source), _job(tmp_path), symbols, progress=lambda l: None)
    assert report["batch"]["why"] == "cross-check failed" and report["counts"] == {"updated": 3}
    tools = [name for name, _ in source.calls]
    assert tools.count("mcp-tv-get-symbol-data-batch") == 1 and tools.count("mcp-tv-get-ohlcv") == 6


def test_the_spent_daily_quota_defers_the_rest_without_another_call(tmp_path):
    from fakes import FakeBatch
    from tascreen.tv.data import quota_back

    source = FakeBatch(DAY)
    source.quota_after = 2
    job = _job(tmp_path, session_batch=2)
    report = update_all(FakeClient(source), job, [f"NASDAQ:S{n}" for n in range(6)], progress=lambda l: None)
    assert report["counts"] == {"new": 2, "deferred": 4} and report["quota_spent"] and quota_back() is not None
    assert len(source.calls) == 3                          # the one refused call, then none


def test_a_cooldown_on_the_batch_defers_instead_of_a_call_per_symbol(tmp_path):
    symbols = [f"NASDAQ:S{n}" for n in range(60)]
    source = _stored_until_tuesday(tmp_path, symbols)
    source.calls.clear()
    source.quota_after = 0
    source.quota_text = ("tool_pre_invoke blocked by plugin ToolQuotaPlugin: TOOL_QUOTA_EXCEEDED - Tool call quota "
                         "exceeded (MCP cooldown is currently active. You can make another call in 7 mins, once "
                         "the cooldown is lifted.)")
    report = update_all(FakeClient(source), _job(tmp_path), symbols, progress=lambda l: None)
    assert report["counts"] == {"deferred": 60} and not report["failed"]
    assert len(source.calls) == 1                       # the batch call (no retries in _job), nothing per symbol


FRIDAY_CLOSE = datetime(2026, 9, 18, 22, 0, tzinfo=timezone.utc)


def test_with_few_calls_the_batch_brings_symbols_days_behind_and_leaves_a_hole(tmp_path):
    """2026-11-20 (50 calls a day): a symbol several sessions behind gets its newest bar from
    the batch too; the sessions between are a recorded hole, filled later, priority first."""
    from fakes import FakeBatch

    symbols = [f"NASDAQ:S{n}" for n in range(60)]
    update_all(FakeClient(FakeBatch(date(2026, 9, 18))), _job(tmp_path, now=FRIDAY_CLOSE), symbols,
               progress=lambda l: None)
    source = FakeBatch(DAY)
    job = _job(tmp_path, batch_gaps=True, batch_checks=1)
    report = update_all(FakeClient(source), job, symbols, progress=lambda l: None)
    assert report["counts"] == {"updated": 60} and report["batch"]["new_holes"] == 60
    tools = [name for name, _ in source.calls]
    assert tools.count("mcp-tv-get-symbol-data-batch") == 2 and tools.count("mcp-tv-get-ohlcv") == 1
    days = set(job.store.read_bars("NASDAQ:S9")["timestamp"].dt.date)
    assert DAY in days and date(2026, 9, 21) not in days
    assert job.store.read_holes()["NASDAQ:S9"] == ["2026-09-21", "2026-09-22"]

    source.calls.clear()
    job = _job(tmp_path, batch_gaps=True, batch_checks=1, repair_calls=2)
    report = update_all(FakeClient(source), job, symbols, progress=lambda l: None, priority=["NASDAQ:S9"])
    assert report["counts"] == {"up_to_date": 60}
    assert report["holes_filled"] == {"NASDAQ:S9": "filled", "NASDAQ:S0": "filled"} and report["holes_left"] == 58
    assert [name for name, _ in source.calls] == ["mcp-tv-get-ohlcv"] * 2
    days = set(job.store.read_bars("NASDAQ:S9")["timestamp"].dt.date)
    assert {date(2026, 9, 21), date(2026, 9, 22), DAY} <= days


def test_the_call_cap_holds_the_rest_without_leaving_the_update_incomplete(tmp_path):
    source = FakeOhlcv(DAY)
    report, _ = _run(_job(tmp_path, max_calls=3), source, [f"NASDAQ:S{n}" for n in range(6)])
    assert report["counts"] == {"new": 3, "held": 3} and report["deferred"] == 0
    assert len(source.calls) == 3


def test_on_a_day_without_a_session_the_free_calls_fill_holes(tmp_path, monkeypatch):
    import dataclasses

    import run
    from fakes import FakeBatch
    from tascreen.config import Settings

    settings = Settings(root=tmp_path)
    settings = dataclasses.replace(settings, bars=dataclasses.replace(settings.bars, idle_repair_calls=3))
    store = Store(settings.data_dir)
    for n in range(5):
        store.write_holes({**store.read_holes(), f"NASDAQ:S{n}": ["2026-09-21"]})
    source = FakeBatch(DAY)
    update_all(FakeClient(source), BarsJob(store, BarsSettings(history=300), MarketSettings(), delays=(),
                                           now=AFTER_CLOSE), [f"NASDAQ:S{n}" for n in range(5)],
               progress=lambda l: None)
    monkeypatch.setattr(run, "make_tradingview", lambda s: FakeClient(source))
    saturday = datetime(2026, 9, 26, 9, 0, tzinfo=timezone.utc)
    assert run._idle_repair(settings, store, saturday) == 3 and len(store.read_holes()) == 2
    assert run._idle_repair(settings, store, AFTER_CLOSE) == "a session day"
