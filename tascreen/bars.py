"""Daily bars for every symbol in the universe, from `get-ohlcv`, kept up to date.

Per symbol (data/bars/<EXCHANGE_TICKER>.parquet):

- first time: `bars.history` bars;
- afterwards: only the sessions since the stored last bar, plus `bars.overlap`
  bars already stored. Those overlapping bars must match what is stored
  (open/high/low/close within `overlap_tolerance_pct`). TradingView's prices
  are split-adjusted only, so a split rescales every past bar: a mismatch means
  the stored history is stale, and the full history is fetched again;
- a symbol whose stored bars already reach the last completed session is not
  called at all, so an interrupted run resumes where it stopped.

Today's bar is dropped until the session has closed (`market.session_close`).
Every frame is checked (`bars_frame`: order, duplicates, OHLC sanity, contract).
One symbol failing is recorded and the run goes on; a sign-in problem stops it.

Calls go through one MCP session per `bars.session_batch` symbols (a session per
call would pay a connection and handshake each time; access tokens last 900 s,
so sessions are not kept open indefinitely).

The daily quota (2026-10-19: about 1000 tool calls a day for the whole account, see
tv/data.py) cannot pay one call per symbol every night, so a symbol one session behind
gets its new bar from `get-symbol-data-batch`, `BATCH_SIZE` symbols a call (`bars.batch`),
between the close and the next open: close, high, low and volume as they are, the open as
close minus `change_from_open_abs`, and the previous close (close minus `change_abs`) must
match the stored last close within `overlap_tolerance_pct`, or the symbol goes the
`get-ohlcv` way (a split shows there). Every night `bars.batch_checks` of them are also
fetched with `get-ohlcv`; if the two disagree, the batch rows are not used that night.

Since 2026-11-18 the account has 50 calls a day (tv/data.py), and the owner chose to stay
on them (2026-11-20). With `bars.batch_gaps` the batch also brings the newest bar to a
symbol several sessions behind: the sessions between stay a hole (data/bars/holes.json)
until a `get-ohlcv` call fills it, `bars.repair_calls` a run, the stocks the bot follows
closely first. `bars.max_calls` caps the other `get-ohlcv` calls of a run.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable

import pandas as pd

from .config import BarsSettings, MarketSettings
from .contracts import BARS
from .errors import ContractError, ProviderError
from .fields import pick
from .market_hours import (drop_incomplete_session, is_trading_day, last_completed_session, live_session,
                           session_bounds, sessions_between)
from .store import Store
from .tv.data import OHLCV_TOOL, QuotaExhausted, RateLimited, bars_frame, fetch_in_session, quota_back

log = logging.getLogger(__name__)

PRICE_COLUMNS = ["open", "high", "low", "close"]


def merge_bars(stored: pd.DataFrame, fresh: pd.DataFrame,
               tolerance_pct: float) -> tuple[pd.DataFrame | None, str]:
    """Append `fresh` to `stored` if their overlapping days agree.

    Returns (merged, "") or (None, reason). Volume is not compared: late prints
    revise it after the close. Fresh values replace stored ones on overlap; a stored day
    that `fresh` leaves out stays (the backup source can miss a day, 2026-12-23).
    """
    stored_days = stored["timestamp"].dt.date
    fresh_days = fresh["timestamp"].dt.date
    common = sorted(set(stored_days) & set(fresh_days))
    if not common:
        return None, "no overlapping bar to check against"
    a = stored[stored_days.isin(common)].set_index(stored_days[stored_days.isin(common)])
    b = fresh[fresh_days.isin(common)].set_index(fresh_days[fresh_days.isin(common)])
    rel = ((b[PRICE_COLUMNS] - a[PRICE_COLUMNS]).abs() / a[PRICE_COLUMNS]).max(axis=1) * 100
    worst = rel.idxmax()
    if rel.max() > tolerance_pct:
        return None, (f"overlapping bar {worst} differs by {rel.max():.3f}% "
                      "(split or revised history)")
    merged = pd.concat([stored[~stored_days.isin(fresh_days)], fresh]).sort_values("timestamp", ignore_index=True)
    return BARS.validate(merged), ""


@dataclass
class SymbolResult:
    symbol: str
    status: str                  # new | updated | refetched | up_to_date | stale | gone | failed | deferred
    last_date: str | None = None
    rows: int = 0
    calls: int = 0
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"status": self.status, "last_date": self.last_date, "rows": self.rows,
                "calls": self.calls, "note": self.note}


BATCH_TOOL = "mcp-tv-get-symbol-data-batch"
BATCH_COLUMNS = ["close", "high", "low", "volume", "change_abs", "change_from_open_abs"]
BATCH_SIZE = 50
# A symbol further behind than this is not brought by the batch: a stale or halted listing,
# whose row may be an old session's (bars.batch_gaps)
MAX_GAP_SESSIONS = 15
VOLUME_TOLERANCE_PCT = 3.0      # late prints revise the volume after the close
MAX_BROKEN_SESSIONS = 3        # in a row; then the rest of the run is deferred to the next one
# Before the 2nd and 3rd try of a batch whose session broke (2026-10-08: TradingView answered
# 502/503 for hours, and three sessions failing back to back gave the run up within 30 s).
BROKEN_PAUSES_S = (120, 600)


@dataclass
class BarsJob:
    store: Store
    bars: BarsSettings
    market: MarketSettings
    delays: tuple[float, ...]
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    # No new fetch starts after this moment (the live loop's nightly update stops
    # before the next open); the rest are reported as "deferred".
    stop_at: datetime | None = None
    # Fetch every stock's whole history again (the night after the source changed,
    # tascreen/market/shadow.py: a series must never mix two sources).
    refetch: bool = False

    @property
    def target(self) -> date:
        return last_completed_session(self.now, market_tz=self.market.timezone,
                                      session_close=self.market.session_close)

    async def _fetch(self, session, symbol: str, count: int) -> pd.DataFrame:
        payload = await fetch_in_session(session, OHLCV_TOOL,
                                         {"symbol": symbol, "interval": "1D", "count": count},
                                         delays=self.delays)
        frame, _dropped = drop_incomplete_session(
            bars_frame(payload, symbol), market_tz=self.market.timezone,
            session_close=self.market.session_close, now=self.now)
        if frame.empty:
            raise ProviderError(f"{OHLCV_TOOL} {symbol}: no completed session in the answer")
        return frame

    async def update_symbol(self, session, symbol: str) -> SymbolResult:
        target = self.target
        result = SymbolResult(symbol, "failed")
        try:
            stored = self.store.read_bars(symbol)
            again = None
            if stored is not None and self.refetch:
                again = await self._fetch(session, symbol, max(self.bars.history, len(stored)))
                result.calls = 1
                if len(again) < 0.8 * len(stored) or again["timestamp"].iloc[-1].date() < \
                        stored["timestamp"].iloc[-1].date():
                    log.info("%s: the new source knows less of its history; kept as it was", symbol)
                    again = None
            if again is not None:
                merged, result.status, result.note = again, "refetched", "the source changed"
            elif stored is not None and stored["timestamp"].iloc[-1].date() >= target:
                result.status = "up_to_date"
                merged = stored
            elif stored is None:
                merged = await self._fetch(session, symbol, self.bars.history)
                result.calls, result.status = 1, "new"
            else:
                last = stored["timestamp"].iloc[-1].date()
                count = sessions_between(last, target) + self.bars.overlap
                fresh = await self._fetch(session, symbol, count)
                result.calls = 1
                merged, reason = merge_bars(stored, fresh, self.bars.overlap_tolerance_pct)
                if merged is None:
                    log.info("%s: %s; fetching the full history again", symbol, reason)
                    merged = await self._fetch(session, symbol, self.bars.history)
                    result.calls, result.status, result.note = 2, "refetched", reason
                else:
                    result.status = "updated"
            if result.status != "up_to_date":
                self.store.write_bars(symbol, merged)
            result.last_date = merged["timestamp"].iloc[-1].date().isoformat()
            result.rows = len(merged)
            if merged["timestamp"].iloc[-1].date() < target:
                # e.g. a halted or delisted stock: kept, but flagged
                result.note = (result.note + "; " if result.note else "") + \
                    f"newest bar {result.last_date} is older than {target.isoformat()}"
                result.status = "stale"
        except (QuotaExhausted, RateLimited) as exc:
            # TradingView's limits (the daily quota, the per-minute one, the cooldown) are not
            # a data failure: the symbol waits for the next run (2026-11-18: 242 "failed")
            result.status, result.note = "deferred", str(exc)[:200]
        except (ProviderError, ContractError) as exc:
            # TradingView no longer knows the symbol (2026-10-07: three in a saved universe
            # while the screener answered 429): a delisting or a new ticker, not worth a
            # retry, so it is "gone" and does not leave the update incomplete
            gone = "symbol_error" in str(exc) and "invalid symbol" in str(exc)
            result.status, result.note = ("gone" if gone else "failed"), str(exc)[:500]
            log.warning("%s: %s", symbol, result.note)
        return result

    async def run_batch(self, session, symbols: list[str]) -> list[SymbolResult]:
        gate = asyncio.Semaphore(self.bars.concurrency)

        async def one(symbol: str) -> SymbolResult:
            async with gate:
                if self.stop_at is not None and datetime.now(timezone.utc) >= self.stop_at:
                    return SymbolResult(symbol, "deferred", note="stopped at the deadline")
                if quota_back() is not None:
                    return SymbolResult(symbol, "deferred", note="TradingView's daily quota is spent")
                result = await self.update_symbol(session, symbol)
                if result.calls and self.bars.min_interval_s:
                    await asyncio.sleep(self.bars.min_interval_s)
                return result

        return list(await asyncio.gather(*(one(s) for s in symbols)))


def batch_bar(row: dict[str, Any], symbol: str, day: date, market_tz: str) -> tuple[pd.DataFrame, float]:
    """(the session's bar from a batch row, as a one-row frame in the BARS layout; the
    previous close the row implies)."""
    context = f"{BATCH_TOOL} {symbol}"
    close, high, low, volume, change_abs, from_open = (
        float(pick(row, [k], context=context)) for k in BATCH_COLUMNS)
    opened = session_bounds(day, market_tz)[0]
    bar = {"t": int(opened.timestamp()), "o": close - from_open, "h": high, "l": low, "c": close, "v": volume}
    return bars_frame({"bars": [bar]}, symbol), close - change_abs


async def batch_rows(session, symbols: list[str], delays: tuple[float, ...],
                     pause: float = 0.0) -> dict[str, dict]:
    """symbol -> its batch row, `BATCH_SIZE` symbols a call ({"data": {symbol: {column:
    value}}, "missing": [...]}, confirmed live 2026-09-28: tascreen/explain.py)."""
    rows: dict[str, dict] = {}
    for start in range(0, len(symbols), BATCH_SIZE):
        chunk = symbols[start:start + BATCH_SIZE]
        if start and pause:
            await asyncio.sleep(pause)
        payload = await fetch_in_session(session, BATCH_TOOL, {"symbols": chunk, "columns": BATCH_COLUMNS},
                                         delays=delays)
        data = pick(payload, ["data"], context=BATCH_TOOL)
        if isinstance(data, dict):
            rows.update({s: r for s, r in data.items() if s in chunk and isinstance(r, dict)})
    return rows


def _agrees(a: pd.Series, b: pd.Series, tolerance_pct: float) -> bool:
    prices = all(abs(a[c] - b[c]) <= tolerance_pct / 100 * abs(b[c]) for c in PRICE_COLUMNS)
    return prices and abs(a["volume"] - b["volume"]) <= VOLUME_TOLERANCE_PCT / 100 * max(abs(b["volume"]), 1.0)


def batch_update(client: Any, job: BarsJob, symbols: list[str]) -> tuple[dict[str, SymbolResult], dict]:
    """The new session's bar for every symbol one session behind, from batch rows (see the
    module's docstring). Returns (symbol -> result for the symbols written, a note for
    the report). Any failure leaves the symbols to the `get-ohlcv` way."""
    target, tz = job.target, job.market.timezone
    if not job.bars.batch or live_session(job.now, market_tz=tz, after_close_minutes=15) is not None:
        return {}, {"used": False, "why": "off, or a session is running"}
    stored, behind = {}, []
    for symbol in symbols:
        frame = job.store.read_bars(symbol)
        if frame is None or not len(frame):
            continue
        gap = sessions_between(frame["timestamp"].iloc[-1].date(), target)
        if gap == 1 or (1 < gap <= MAX_GAP_SESSIONS and job.bars.batch_gaps):
            stored[symbol] = frame
            behind.append(symbol)
    if not behind:
        return {}, {"used": False, "why": "no symbol one session behind"}
    n_checks = job.bars.batch_checks
    checks = behind[:: max(1, len(behind) // n_checks)][:n_checks]

    async def work(session):
        rows = await batch_rows(session, behind, job.delays, job.bars.min_interval_s)
        direct = {}
        for symbol in checks:
            fresh = await job._fetch(session, symbol, 2)
            direct[symbol] = fresh[fresh["timestamp"].dt.date == target]
        return rows, direct

    try:
        rows, direct = client.with_session(work)
    except (QuotaExhausted, RateLimited) as exc:
        # not a reason for one call per symbol (about 1000, the whole daily quota; 2026-11-17):
        # the symbols one session behind wait for the next run
        log.warning("batch bars rate limited: %s; %d symbols deferred", type(exc).__name__, len(behind))
        note = f"batch rate limited: {str(exc)[:150]}"
        return ({s: SymbolResult(s, "deferred", note=note) for s in behind},
                {"used": False, "why": type(exc).__name__})
    except (ProviderError, ContractError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("batch bars not used: %s", type(exc).__name__)
        return {}, {"used": False, "why": type(exc).__name__}
    for symbol, frame in direct.items():
        try:
            bar = batch_bar(rows[symbol], symbol, target, tz)[0].iloc[0] if symbol in rows else None
        except (ProviderError, ContractError, TypeError, ValueError):
            bar = None
        if bar is None or frame.empty or not _agrees(bar, frame.iloc[0], job.bars.overlap_tolerance_pct):
            log.warning("batch bars not used: %s's batch row disagrees with its daily bar", symbol)
            return {}, {"used": False, "why": "cross-check failed", "calls": len(direct)}
    out: dict[str, SymbolResult] = {}
    mismatched = 0
    holes = job.store.read_holes()
    for symbol in behind:
        if symbol not in rows:
            continue
        try:
            frame, previous = batch_bar(rows[symbol], symbol, target, tz)
            skipped = sessions_skipped(stored[symbol]["timestamp"].iloc[-1].date(), target)
            last = float(stored[symbol]["close"].iloc[-1])
            if not skipped and abs(previous - last) > job.bars.overlap_tolerance_pct / 100 * abs(last):
                mismatched += 1                  # a split or a revised close: get-ohlcv decides
                continue
            merged = BARS.validate(pd.concat([stored[symbol], frame], ignore_index=True))
        except (ProviderError, ContractError, TypeError, ValueError) as exc:
            log.info("%s: batch row not used (%s)", symbol, type(exc).__name__)
            continue
        job.store.write_bars(symbol, merged)
        note = "batch"
        if skipped:
            holes[symbol] = sorted(set(holes.get(symbol, [])) | {d.isoformat() for d in skipped})
            note = f"batch, {len(skipped)} sessions left a hole"
        out[symbol] = SymbolResult(symbol, "updated", merged["timestamp"].iloc[-1].date().isoformat(),
                                   len(merged), note=note)
    job.store.write_holes(holes)
    calls = -(-len(behind) // BATCH_SIZE) + len(checks)
    gaps = sum(1 for r in out.values() if "hole" in r.note)
    return out, {"used": True, "symbols": len(out), "previous_close_mismatch": mismatched, "calls": calls,
                 "new_holes": gaps}


def sessions_skipped(last: date, target: date) -> list[date]:
    """The trading sessions after `last` and before `target`."""
    out, day = [], last + timedelta(days=1)
    while day < target:
        if is_trading_day(day):
            out.append(day)
        day += timedelta(days=1)
    return out


def repair_holes(client: Any, job: BarsJob, order: list[str]) -> dict[str, str]:
    """Fill the holes the batch left (data/bars/holes.json), `bars.repair_calls` get-ohlcv
    calls at most, in `order`. A hole is tried once: one TradingView does not have stays.
    Returns symbol -> what happened."""
    holes = job.store.read_holes()
    if not holes or not job.bars.repair_calls:
        return {}
    rank: dict[str, int] = {}
    for i, s in enumerate(order):
        rank.setdefault(s, i)                 # a priority symbol keeps its first place
    todo = sorted(holes, key=lambda s: (rank.get(s, len(rank)), s))
    done: dict[str, str] = {}
    calls = 0

    async def work(session):
        nonlocal calls
        for symbol in todo:
            if calls >= job.bars.repair_calls or quota_back() is not None:
                break
            stored = job.store.read_bars(symbol)
            if stored is None or not holes.get(symbol):
                holes.pop(symbol, None)
                continue
            first = min(date.fromisoformat(d) for d in holes[symbol])
            count = sessions_between(first, job.target) + 1 + job.bars.overlap
            try:
                fresh = await job._fetch(session, symbol, count)
                calls += 1
                merged, reason = merge_bars(stored, fresh, job.bars.overlap_tolerance_pct)
                if merged is None:
                    log.info("%s: %s; fetching the full history again", symbol, reason)
                    merged = await job._fetch(session, symbol, job.bars.history)
                    calls += 1
                job.store.write_bars(symbol, merged)
                done[symbol] = "filled"
            except (QuotaExhausted, RateLimited):
                break
            except (ProviderError, ContractError) as exc:
                done[symbol] = f"not filled: {str(exc)[:120]}"
            holes.pop(symbol, None)
            if job.bars.min_interval_s:
                await asyncio.sleep(job.bars.min_interval_s)

    try:
        client.with_session(work)
    except (ProviderError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("holes not filled: %s", type(exc).__name__)
    job.store.write_holes(holes)
    return done


def update_all(client: Any, job: BarsJob, symbols: Iterable[str], *,
               progress: Callable[[str], None] = print,
               wait: Callable[[float], None] = time.sleep,
               priority: Iterable[str] = ()) -> dict[str, Any]:
    """Update every symbol, one MCP session per batch. Saves status after each batch.
    `priority`: the symbols whose holes are filled first."""
    symbols = list(symbols)
    singles = 0                  # get-ohlcv calls for symbols the batch did not bring
    status = job.store.read_status()
    results: list[SymbolResult] = []
    started = time.monotonic()
    by_batch, batch_note = batch_update(client, job, symbols)
    calls = int(batch_note.get("calls", 0))
    broken = 0                   # sessions in a row that failed to open or died

    def late(seconds: float = 0) -> bool:
        return job.stop_at is not None and \
            datetime.now(timezone.utc) + timedelta(seconds=seconds) >= job.stop_at

    for start in range(0, len(symbols), job.bars.session_batch):
        batch = symbols[start:start + job.bars.session_batch]
        while True:
            # sorted again on a retry: a session that died mid-batch kept what it fetched
            done, need = [], []
            for symbol in batch:
                if symbol in by_batch:
                    done.append(by_batch[symbol])
                    continue
                last, rows = _stored_tail(job, symbol)
                if last is not None and date.fromisoformat(last) >= job.target and not job.refetch:
                    done.append(SymbolResult(symbol, "up_to_date", last, rows))
                else:
                    need.append(symbol)
            if need and late():
                done += [SymbolResult(s, "deferred", note="stopped at the deadline") for s in need]
            elif need and quota_back() is not None:
                done += [SymbolResult(s, "deferred", note="TradingView's daily quota is spent") for s in need]
            elif need and broken >= MAX_BROKEN_SESSIONS:
                done += [SymbolResult(s, "deferred", note="TradingView sessions kept failing")
                         for s in need]
            elif need and job.bars.max_calls and singles >= job.bars.max_calls:
                done += [SymbolResult(s, "held", note="kept for a later run (bars.max_calls)") for s in need]
            elif need:
                if job.bars.max_calls:
                    room = job.bars.max_calls - singles
                    done += [SymbolResult(s, "held", note="kept for a later run (bars.max_calls)")
                             for s in need[room:]]
                    need = need[:room]
                # A session that cannot open, or dies mid-batch (seen from GitHub's runners),
                # is tried again after a pause; past the tries it costs this batch only, and
                # the symbols are fetched by the next run.
                try:
                    got = client.with_session(lambda session, need=need: job.run_batch(session, need))
                    done += got
                    singles += sum(r.calls for r in got)
                    broken = 0
                except (ProviderError, OSError, TimeoutError, ExceptionGroup) as exc:
                    broken += 1
                    note = f"session failed: {type(exc).__name__}: {str(exc)[:200]}"
                    log.warning("bars for %s..%s: %s", need[0], need[-1], note)
                    pause = BROKEN_PAUSES_S[min(broken, len(BROKEN_PAUSES_S)) - 1]
                    if broken < MAX_BROKEN_SESSIONS and not late(pause):
                        progress(f"  TradingView session failed; the same {len(need)} symbols "
                                 f"again in {pause / 60:.0f} min")
                        wait(pause)
                        continue
                    done += [SymbolResult(s, "failed", note=note) for s in need]
            break
        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for r in done:
            status[r.symbol] = {**r.as_dict(), "checked_at": checked_at}
        job.store.write_status(status)
        results += done
        calls += sum(r.calls for r in done)
        elapsed = time.monotonic() - started
        per_call = elapsed / calls if calls else 0.0
        remaining = len(symbols) - len(results)
        progress(f"  {len(results)}/{len(symbols)} symbols, {calls} calls, "
                 f"{per_call:.2f} s/call, about {remaining * per_call / 60:.0f} min left "
                 "if the rest need one call each")

    repaired: dict[str, str] = {}
    if job.bars.repair_calls and quota_back() is None and not late():
        repaired = repair_holes(client, job, [*priority, *symbols])
        calls += sum(1 for v in repaired.values() if v == "filled")
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    elapsed = time.monotonic() - started
    return {
        "target_session": job.target.isoformat(),
        "symbols": len(symbols),
        "calls": calls,
        "seconds": round(elapsed, 1),
        "seconds_per_call": round(elapsed / calls, 2) if calls else None,
        "counts": counts,
        "failed": {r.symbol: r.note for r in results if r.status == "failed"},
        "gone": {r.symbol: r.note for r in results if r.status == "gone"},
        "stale": {r.symbol: r.note for r in results if r.status == "stale"},
        "refetched": {r.symbol: r.note for r in results if r.status == "refetched"},
        "deferred": sum(r.status == "deferred" for r in results),
        "batch": batch_note,
        "holes_filled": repaired,
        "holes_left": len(job.store.read_holes()),
        "quota_spent": quota_back() is not None,
    }


def coverage(days: list[date]) -> float:
    """Bars held / trading sessions between the first and the last bar.

    Live: a few thinly traded share classes and recently uplisted stocks came back
    with 600 bars spread over many years (coverage 0.2-0.9) — TradingView serves
    some listings from a sparser feed. Patterns on such series are meaningless.
    """
    if len(days) < 2:
        return 1.0
    return len(days) / (sessions_between(days[0], days[-1]) + 1)


def missing_sessions(days: list[date]) -> list[date]:
    """Scheduled trading days between the first and last bar that have no bar."""
    have, out = set(days), []
    day = days[0]
    while day < days[-1]:
        day += timedelta(days=1)
        if is_trading_day(day) and day not in have:
            out.append(day)
    return out


def audit_bars(store: Store, symbols: Iterable[str], target: date,
               market_wide_share: float = 0.5, min_spanning: int = 20) -> dict[str, Any]:
    """Stored bars against the trading calendar.

    - a day missing for most symbols that span it is a closure the calendar does
      not know (or a data outage) — add it to market_hours.UNSCHEDULED_CLOSURES;
    - a day missing for a few symbols is a halt or a data hole;
    - a bar on a non-trading day means the calendar or the data is wrong.
    """
    per_symbol: dict[str, list[date]] = {}
    off_calendar: dict[str, list[str]] = {}
    spans: list[tuple[date, date]] = []
    behind, absent, rows = [], [], []
    sparse: dict[str, float] = {}
    for symbol in symbols:
        stored = store.read_bars(symbol)
        if stored is None:
            absent.append(symbol)
            continue
        days = list(stored["timestamp"].dt.date)
        rows.append(len(days))
        spans.append((days[0], days[-1]))
        share = coverage(days)
        if share < 0.95:
            sparse[symbol] = round(share, 3)
        if days[-1] < target:
            behind.append(symbol)
        gaps = missing_sessions(days)
        if gaps:
            per_symbol[symbol] = gaps
        extra = [d.isoformat() for d in days if not is_trading_day(d)]
        if extra:
            off_calendar[symbol] = extra

    missing_count: dict[date, int] = {}
    for gaps in per_symbol.values():
        for day in gaps:
            missing_count[day] = missing_count.get(day, 0) + 1
    # A day only counts as market-wide if enough symbols span it: a single sparse
    # series reaching back years would otherwise make each of its holes "100%".
    min_spanning = max(min_spanning, int(0.05 * len(spans)))
    market_wide = set()
    for day, n in missing_count.items():
        spanning = sum(1 for first, last in spans if first <= day <= last)
        if spanning >= min_spanning and n / spanning >= market_wide_share:
            market_wide.add(day)
    return {
        "target_session": target.isoformat(),
        "symbols_checked": len(spans),
        "absent": absent,
        "behind_target": behind,
        "market_wide_missing_days": sorted(d.isoformat() for d in market_wide),
        "symbols_with_gaps": {s: [d.isoformat() for d in g if d not in market_wide]
                              for s, g in per_symbol.items() if set(g) - market_wide},
        "bars_on_non_trading_days": off_calendar,
        "sparse_series": dict(sorted(sparse.items(), key=lambda kv: kv[1])),
        "rows_min": min(rows) if rows else 0,
        "rows_max": max(rows) if rows else 0,
    }


def _stored_tail(job: BarsJob, symbol: str) -> tuple[str | None, int]:
    stored = job.store.read_bars(symbol)
    if stored is None:
        return None, 0
    return stored["timestamp"].iloc[-1].date().isoformat(), len(stored)
