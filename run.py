#!/usr/bin/env python
"""Command line for ta-screener.

    .venv\\Scripts\\python.exe run.py --auth-tradingview     # once, in the browser
    .venv\\Scripts\\python.exe run.py --discover             # look at the live tools

Exit codes: 0 ok, 1 failed, 2 bad arguments.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from pathlib import Path

from tascreen.config import load_settings
from tascreen.errors import ConfigError, ScreenerError
from tascreen.logging_setup import setup_logging

log = logging.getLogger("run")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="run.py",
                                     description="Technical-analysis stock screener (personal use)")
    parser.add_argument("--config", help="Path to config.yaml")
    parser.add_argument("--auth-tradingview", action="store_true",
                        help="Sign in to TradingView's MCP server in the browser (once), then exit")
    parser.add_argument("--tradingview-token-status", action="store_true",
                        help="Show whether a TradingView sign-in is stored, when it expires and "
                             "whether it can be renewed (prints no secrets)")
    parser.add_argument("--tradingview-diagnose", action="store_true",
                        help="Show which OAuth sign-in routes TradingView's server offers")
    parser.add_argument("--tradingview-probe", metavar="URL",
                        help="Follow a TradingView sign-in URL hop by hop and report where it "
                             "is blocked")
    parser.add_argument("--tradingview-tools", action="store_true",
                        help="List the tools TradingView's MCP server offers "
                             "(full schemas saved to logs/tradingview_tools.json)")
    parser.add_argument("--tradingview-call", nargs="+", metavar=("TOOL", "KEY=VALUE"),
                        help="Call one read-only TradingView tool and print the raw result, e.g. "
                             "--tradingview-call mcp-tv-get-ohlcv symbol=NASDAQ:AAPL count=5")
    parser.add_argument("--discover", nargs="*", metavar="PROBE", default=None,
                        help="Probe the screener, its column catalogue and get-ohlcv; save the "
                             "payloads to logs/discover/ so their shapes can be mapped. "
                             "Name probes to run only those (e.g. --discover screener_top5)")
    parser.add_argument("--universe", action="store_true",
                        help="Fetch every US stock above universe.min_market_cap from "
                             "TradingView's screener -> data/universe/<date>.parquet")
    parser.add_argument("--bars", action="store_true",
                        help="Fetch or update daily bars for the newest universe -> data/bars/")
    parser.add_argument("--update", action="store_true",
                        help="--universe, --bars, then --scan (a rate-limited screener falls back "
                             "to the newest saved universe up to universe.max_age_days old)")
    parser.add_argument("--check-bars", action="store_true",
                        help="Check stored bars against the trading calendar: market-wide "
                             "missing days, per-symbol gaps, symbols behind the last session")
    parser.add_argument("--scan", action="store_true",
                        help="Indicators, candlestick and chart patterns for every symbol with "
                             "bars -> data/scans/<last session>/ (no TradingView calls)")
    parser.add_argument("--scan-symbol", metavar="SYMBOL",
                        help="Scan one symbol from stored bars and print every detection with "
                             "its rule checklist (e.g. NASDAQ:NVDA)")
    parser.add_argument("--outcomes", action="store_true",
                        help="Update the breakout ledger from the saved scans: what happened after "
                             "each chart-pattern breakout (target, failed, open) -> data/outcomes/")
    parser.add_argument("--backtest", action="store_true",
                        help="Replay the breakout ledger as trades (entry next open; exit at the "
                             "target, the invalidation close or the last tracked session): win rate, "
                             "average return, profit factor per pattern -> data/outcomes/backtest.json")
    parser.add_argument("--backfill-outcomes", action="store_true",
                        help="Find past breakouts: the chart detector on stored bars, one past "
                             "session at a time without looking ahead (hours; resumable; "
                             "--limit N for the N largest stocks) -> the outcome ledger")
    parser.add_argument("--rebuild", action="store_true",
                        help="With --outcomes: build the ledger again from every saved scan "
                             "(and the saved backfill) made with the current rules")
    parser.add_argument("--backfill-needed", action="store_true",
                        help="Print yes if the saved backfill was made with other rules than "
                             "rules.yaml (or none exists), else no (backfill.yml)")
    parser.add_argument("--ci-probe", action="store_true",
                        help="Stage-0 check on a GitHub runner: TradingView (forced token refresh, "
                             "a screener pass, --limit N get-ohlcv calls, default 300) and one "
                             "Claude call; prints counts and timings only (public logs)")
    parser.add_argument("--ci-tick", action="store_true",
                        help="GitHub Actions: do whatever is due now (the daily update after a "
                             "session closes, then the evening alerts); logs/ci_summary.json gets counts "
                             "only, for the public log")
    parser.add_argument("--max-minutes", type=float, metavar="M",
                        help="With --update/--bars/--ci-tick: stop fetching bars after M minutes "
                             "(the rest are deferred to the next run); with --ci-live: start the "
                             "continuation after M minutes (default 345)")
    parser.add_argument("--export-webhook", metavar="DIR",
                        help="Write what Vercel serves to DIR: only the Telegram bot's webhook "
                             "(the website was removed)")
    parser.add_argument("--setup-telegram", action="store_true",
                        help="Connect your private Telegram bot (made with @BotFather): asks for "
                             "its token (hidden), finds your chat, sends a test message")
    parser.add_argument("--ci-notify", metavar="STATUS",
                        help="GitHub Actions: send the owner a Telegram summary of this run "
                             "(STATUS = the job's status)")
    parser.add_argument("--ci-alert", metavar="WHAT",
                        help="GitHub Actions: tell the group that WHAT (a Hebrew name, e.g. the X "
                             "news) broke, with the run's link")
    parser.add_argument("--analyze", metavar="SYMBOL",
                        help="Technical analysis of one stock (NVDA or NASDAQ:NVDA) from its stored "
                             "bars: the facts, a chart, a Pine Script and a Hebrew text written by "
                             "Claude Code (normal terminal only) -> --out (default logs/analyses/)")
    parser.add_argument("--no-llm", action="store_true",
                        help="With --analyze: facts, chart and Pine Script only, no written analysis")
    parser.add_argument("--telegram", action="store_true",
                        help="With --analyze: also send the chart, the text and the Pine Script "
                             "to your Telegram bot")
    parser.add_argument("--out", metavar="DIR", help="With --analyze: where to write the files")
    parser.add_argument("--analyze-eval", nargs="?", const="", metavar="ROUND",
                        help="Analyse the fixed evaluation set (12 stocks in different situations) "
                             "-> logs/eval/<ROUND>/ for the review agents; nothing is sent "
                             "(normal terminal only)")
    parser.add_argument("--until", metavar="YYYY-MM-DD",
                        help="With --analyze-eval: the bars up to this day only (the day an earlier "
                             "round saw, so the rounds compare the analyst, not the market)")
    parser.add_argument("--telegram-webhook", metavar="URL",
                        help="Point the Telegram bot at the site's webhook (https://.../api/telegram/), "
                             "or 'off' to remove it")
    parser.add_argument("--ci-live", action="store_true",
                        help="GitHub Actions (live.yml): during the session, alert on prices "
                             "crossing a bullish pattern's breakout line (--max-minutes, then "
                             "the job starts its continuation)")
    parser.add_argument("--research-dry", action="store_true",
                        help="The research team on the newest scan -> Telegram as a trial (nothing "
                             "recorded); run.yml input research_dry, or a normal terminal")
    parser.add_argument("--digest", action="store_true",
                        help="The morning digest (10:00 Israel time) if it is due; the X news loop runs it")
    parser.add_argument("--earnings-week", action="store_true",
                        help="The week's earnings calendar on Sunday morning if due; the X news loop runs it")
    parser.add_argument("--earnings-week-now", action="store_true",
                        help="Send the coming week's earnings calendar now (normal terminal or a dispatch)")
    parser.add_argument("--digest-now", action="store_true",
                        help="The morning digest now, due or not (a trial; it still counts as today's)")
    parser.add_argument("--digest-trial", action="store_true",
                        help="The morning digest now, to the owner's private chat, not recorded "
                             "(xnews.yml input digest_trial)")
    parser.add_argument("--ensure-live", action="store_true",
                        help="GitHub Actions (xnews.yml): start live.yml if it should be running "
                             "(a trading day, 07:20-15:50 New York) and is not")
    parser.add_argument("--ensure-nightly", action="store_true",
                        help="GitHub Actions (xnews.yml): start run.yml if no run of it since the "
                             "session's close succeeded (18:30-07:00 New York; at most 3 failures)")
    parser.add_argument("--keep-schedules", action="store_true",
                        help="GitHub Actions (xnews.yml, Sundays): turn the scheduled workflows on again, "
                             "before GitHub turns them off after 60 quiet days")
    parser.add_argument("--reports", action="store_true",
                        help="what companies reported since the last pass (tascreen/reports.py); counts to the log")
    parser.add_argument("--reports-check", action="store_true",
                        help="whether Finnhub's calendar and the SEC answer (tascreen/reports.py): counts only")
    parser.add_argument("--line-study", action="store_true",
                        help="what was sent, month by month, and the breakout-line rule on the past "
                             "(tascreen/line_study.py) -> the owner's app, counts to the log")
    parser.add_argument("--live-study", action="store_true",
                        help="What blocks the live breakout alerts: the saved scans replayed with and without "
                             "each filter (tascreen/live_study.py) -> the owner's app, counts to the log")
    parser.add_argument("--check-keys", action="store_true",
                        help="GitHub Actions (run.yml): tell the owner before a key the workflows use expires")
    parser.add_argument("--ci-premarket", action="store_true",
                        help="GitHub Actions (premarket.yml): the pre-market report when a slot "
                             "(07:30, 08:30, 09:15 New York) is due; one status line")
    parser.add_argument("--ci-analyze", metavar="SYMBOL",
                        help="GitHub Actions (analyst.yml): one requested analysis sent to Telegram, "
                             "kept under --archive, within --daily-limit")
    parser.add_argument("--app-data", action="store_true",
                        help="GitHub Actions: save the night's data for the owner's app (app.yml)")
    parser.add_argument("--ci-list", action="store_true",
                        help="GitHub Actions (lists.yml): the owner's message about his own lists")
    parser.add_argument("--app-added", metavar="FILE",
                        help="GitHub Actions (lists.yml): the analysis of the stocks the owner has just added")
    parser.add_argument("--switch-now", action="store_true",
                        help="GitHub Actions (switch.yml): move to our own price sources today")
    parser.add_argument("--refetch-now", action="store_true",
                        help="GitHub Actions (switch.yml, again): every history once more from our own sources")
    parser.add_argument("--prices-check", action="store_true",
                        help="GitHub Actions (prices.yml): can our own price sources feed the bot? Counts only")
    parser.add_argument("--ci-ask", metavar="QUESTION",
                        help="GitHub Actions (ask.yml): a market question asked in Telegram, answered "
                             "as a reply (--reply-to, --reply-message), within --daily-limit")
    parser.add_argument("--reply-message", metavar="ID", default="",
                        help="With --ci-ask: the question's message, answered as a reply")
    parser.add_argument("--archive", metavar="DIR", default="analyses",
                        help="With --ci-analyze: the analyses kept so far (one folder per UTC day)")
    parser.add_argument("--daily-limit", type=int, default=10,
                        help="With --ci-analyze: analyses per UTC day, at most")
    parser.add_argument("--quiet-unknown", action="store_true",
                        help="With --ci-analyze: no answer for an unknown symbol (a capital word "
                             "written alone in the group may be just a word)")
    parser.add_argument("--reply-to", metavar="CHAT", default="",
                        help="With --ci-analyze: answer in this chat, if it is the owner's private "
                             "chat or group (the webhook passes the chat it was asked in)")
    parser.add_argument("--limit", type=int, metavar="N",
                        help="With --bars/--update/--backfill-outcomes: only the N largest "
                             "symbols (a pilot run)")
    parser.add_argument("--x-latest", type=int, nargs="?", const=60, metavar="MINUTES",
                        help="Print the accounts' posts of the last MINUTES (default 60), for the "
                             "news-analyst agent. This computer only, never in CI logs")
    parser.add_argument("--xnews", action="store_true",
                        help="One pass: new posts of xnews.accounts -> Claude picks -> Telegram "
                             "(normal terminal or xnews.yml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser


def _feed(settings) -> str:
    """Who feeds the bot now: "tradingview" or "market", our own sources (tascreen/market/)."""
    from tascreen.market import shadow

    return shadow.active(settings.prices.source, settings.data_dir)


def with_feed(settings):
    """The settings as the current source needs them: without TradingView there are no 50 calls
    a day to live within, so every stock gets its own bars, nothing is held back, and the
    session is priced every few minutes."""
    import dataclasses

    from tascreen import alerts

    own = _feed(settings) == "market"
    alerts.use_own_data(own)
    if not own:
        return settings
    bars = dataclasses.replace(settings.bars, batch=False, batch_gaps=False, max_calls=0, repair_calls=0,
                               idle_repair_calls=0, session_batch=200, concurrency=200, min_interval_s=0.0)
    session = dataclasses.replace(settings.alerts, live_interval_minutes=settings.prices.live_interval_minutes)
    return dataclasses.replace(settings, bars=bars, alerts=session)


def make_market(settings):
    """The client that answers from our own sources, in the TradingView client's place."""
    import os

    from tascreen.market.client import MarketClient
    from tascreen.market.lists import Lists, remote_from_environment
    from tascreen.market.sources import from_environment

    def saved():
        found = usable_universe(settings)
        return None if found is None else found[1]

    return MarketClient(from_environment(dict(os.environ), settings.prices.delay_minutes),
                        Lists(settings.data_dir, remote_from_environment()), universe=saved)


def make_tradingview(settings, interactive: bool = False, real: bool = False):
    """The client that feeds the bot: TradingView's, or ours once it took over. `real`:
    TradingView's in any case (its own sign-in and diagnosis commands)."""
    if not interactive and not real and _feed(settings) == "market":
        return make_market(settings)
    from tascreen.tv.mcp_client import TradingViewMCP

    tv = settings.tradingview
    return TradingViewMCP(url=tv.url, token_path=tv.token_path, callback_host=tv.callback_host,
                          callback_port=tv.callback_port, interactive=interactive)


def auth_tradingview(settings) -> int:
    client = make_tradingview(settings, interactive=True)
    tools = client.list_tools()
    print(f"\nSigned in. TradingView's MCP server offers {len(tools)} tools.")
    print(f"Tokens stored in {client.storage.path} (outside the project; never commit it).")
    print("Next: .venv\\Scripts\\python.exe run.py --discover\n")
    return 0


def tradingview_token_status(settings) -> int:
    print()
    for key, value in make_tradingview(settings, real=True).storage.status().items():
        print(f"  {key:<14} {value}")
    print()
    return 0


def tradingview_diagnose(settings) -> int:
    from tascreen.tv.mcp_client import diagnose

    print("\n" + "\n".join(diagnose(settings.tradingview.url)) + "\n")
    return 0


def tradingview_probe(url: str) -> int:
    from tascreen.tv.mcp_client import probe_url

    print("\n" + "\n".join(probe_url(url)) + "\n")
    return 0


def tradingview_tools(settings) -> int:
    from tascreen.tv.mcp_client import describe_tools

    tools = make_tradingview(settings, real=True).list_tools()
    print(f"\n{len(tools)} tools:\n")
    print(describe_tools(tools))
    target = settings.log_dir / "tradingview_tools.json"
    target.write_text(json.dumps([t.model_dump(mode="json") for t in tools], indent=2,
                                 ensure_ascii=False), encoding="utf-8")
    print(f"\nFull schemas saved to {target}\n")
    return 0


def tradingview_call(settings, spec: list[str]) -> int:
    from tascreen.tv.data import RateLimited, tool_payload
    from tascreen.tv.mcp_client import describe_result, parse_tool_args

    name, args = spec[0], parse_tool_args(spec[1:])
    client = make_tradingview(settings, real=True)
    print(f"\ncalling {name}({args})\n")
    for delay in (*settings.tradingview.rate_limit_delays, None):
        result = client.call_tool(name, args)
        try:
            tool_payload(result, name)
        except RateLimited:
            if delay is not None:
                print(f"rate limited by TradingView (429) - retrying in {delay:.0f}s")
                time.sleep(delay)
                continue
        except Exception:  # noqa: BLE001 — show the raw result whatever the failure
            pass
        break
    print(describe_result(result))
    print()
    return 0


def discover(settings, names: list[str]) -> int:
    from tascreen.discover import PROBES, print_report, run_probes

    known = {p.name for p in PROBES}
    unknown = sorted(set(names) - known)
    if unknown:
        log.error("unknown probe(s) %s; known: %s", unknown, sorted(known))
        return 2
    probes = tuple(p for p in PROBES if not names or p.name in names)
    out_dir = settings.log_dir / "discover"
    report = run_probes(make_tradingview(settings, real=True), out_dir,
                        delays=settings.tradingview.rate_limit_delays, probes=probes)
    print_report(report, out_dir)
    return 0 if all(e["status"] == "ok" for e in report) else 1


def _market_today(settings):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(settings.market.timezone)).date()


def universe(settings) -> int:
    from tascreen.store import Store
    from tascreen.universe import fetch_universe

    if _feed(settings) == "market":
        return own_universe(settings)
    client = make_tradingview(settings)
    frame, summary = client.with_session(lambda session: fetch_universe(
        session, settings.universe, delays=settings.tradingview.rate_limit_delays))
    path = Store(settings.data_dir).write_universe(_market_today(settings), frame, summary)
    print(f"\nUniverse: {summary['kept']} stocks above ${settings.universe.min_market_cap / 1e9:g}B "
          f"(screener total {summary['total_including_dropped']}, dropped {summary['dropped']})")
    print(f"  exchanges: {summary['exchanges']}")
    print(f"  subtypes:  {summary['subtypes']}")
    print(f"  bands:     {len(summary['bands'])} "
          f"({', '.join(str(b['rows']) for b in summary['bands'])} rows)")
    print(f"  saved:     {path}\n")
    return 0


def own_universe(settings) -> int:
    """The universe from our own sources (tascreen/market/companies.py)."""
    import os

    from tascreen.market import companies
    from tascreen.store import Store

    cfg, key = settings.universe, (os.environ.get("FINNHUB_API_KEY") or "").strip()
    store = Store(settings.data_dir)
    frame, summary = companies.refresh(
        store, make_market(settings).source, cfg.min_market_cap, drop_exchanges=cfg.drop_exchanges,
        drop_subtypes=cfg.drop_subtypes, volume_days=cfg.avg_volume_days,
        finnhub=companies.Finnhub(key) if key else None)
    path = store.write_universe(_market_today(settings), frame, summary)
    print(f"\nUniverse: {summary['kept']} stocks above ${cfg.min_market_cap / 1e9:g}B "
          f"(in {summary['in']}, out {summary['out']}, new listings {summary['new_listings']}); {path}\n")
    return 0


def usable_universe(settings, *, max_age_days: float | None = None):
    """The newest saved universe, or None (with the reason logged) if absent or too old."""
    from tascreen.store import Store

    latest = Store(settings.data_dir).latest_universe()
    if latest is None:
        log.error("no saved universe; run: .venv\\Scripts\\python.exe run.py --universe")
        return None
    day, frame = latest
    age = (_market_today(settings) - day).days
    if max_age_days is not None and age > max_age_days:
        log.error("the newest saved universe is from %s (%d days old, limit %g)", day, age,
                  max_age_days)
        return None
    # a universe saved under a lower floor (the owner raised it to $5B, 2026-09-28), and the
    # volume floor (2026-10-05): a stock trading too few shares a day is not followed
    keep = frame["market_cap"] >= settings.universe.min_market_cap
    if settings.universe.min_avg_volume > 0:
        keep &= frame["avg_volume"] >= settings.universe.min_avg_volume
    return day, frame.loc[keep].reset_index(drop=True)


def bars(settings, limit: int | None, stop_at=None) -> int:
    from tascreen.bars import BarsJob, update_all
    from tascreen.store import Store

    found = usable_universe(settings)
    if found is None:
        return 1
    day, frame = found
    symbols = frame["symbol"].tolist()[:limit] if limit else frame["symbol"].tolist()
    if settings.flow.enabled and settings.flow.benchmark not in symbols:
        symbols.append(settings.flow.benchmark)       # the market the flow map measures against
    job = BarsJob(Store(settings.data_dir), settings.bars, settings.market,
                  settings.tradingview.rate_limit_delays, stop_at=stop_at)
    from tascreen.market import shadow

    job.refetch = _feed(settings) == "market" and shadow.refetch_due(settings.data_dir) and not limit
    print(f"\nBars for {len(symbols)} symbols (universe of {day}); "
          f"last completed session: {job.target}\n")
    report = update_all(make_tradingview(settings), job, symbols, priority=_followed_closely(settings, job.store))
    if job.refetch and not report["deferred"] and len(report["failed"]) <= 0.02 * len(symbols):
        job.store.write_holes({})            # whole histories: the holes the quota left are closed
        shadow.refetched(settings.data_dir)
    (settings.log_dir / "bars_last_run.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nDone in {report['seconds']:.0f} s, {report['calls']} calls "
          f"({report['seconds_per_call']} s/call): {report['counts']}")
    if report["deferred"]:
        print(f"  deferred to the next run (deadline {stop_at}): {report['deferred']}")
    for kind in ("failed", "gone", "stale", "refetched"):
        if report[kind]:
            print(f"  {kind} ({len(report[kind])}):")
            for symbol, note in list(report[kind].items())[:15]:
                print(f"    {symbol}: {note[:150]}")
    print(f"  full report: {settings.log_dir / 'bars_last_run.json'}\n")
    return 1 if report["failed"] else 0


def _idle_repair(settings, store, now) -> int | str:
    """On a day without a session (owner, 2026-11-20: 50 calls a day), the free calls fill
    the holes the nightly batch left (tascreen/bars.py), the followed stocks first."""
    import dataclasses

    from zoneinfo import ZoneInfo

    from tascreen.bars import BarsJob, repair_holes
    from tascreen.market_hours import is_trading_day

    if is_trading_day(now.astimezone(ZoneInfo(settings.market.timezone)).date()):
        return "a session day"
    if not store.read_holes():
        return 0
    cfg = dataclasses.replace(settings.bars, repair_calls=settings.bars.idle_repair_calls)
    job = BarsJob(store, cfg, settings.market, settings.tradingview.rate_limit_delays)
    done = repair_holes(make_tradingview(settings), job, _followed_closely(settings, store))
    log.info("holes filled on a day without a session: %d of %d tried", list(done.values()).count("filled"),
             len(done))
    return list(done.values()).count("filled")


def _followed_closely(settings, store) -> list[str]:
    """The stocks whose bars matter most when calls are few (bars.repair_calls): the setups
    list, the owner's watchlist, then the newest scan's chart patterns that broke out or are
    forming."""
    from tascreen import setups_list, watchlist

    out: list[str] = [e.get("symbol") for e in setups_list.read(store.root).get("entries") or []]
    out += list(watchlist.read(settings.data_dir).get("symbols") or [])
    try:
        days = store.scan_days()
        if days:
            patterns = store.read_scan(days[-1])[1]
            chart = patterns[(patterns["family"] == "chart") & patterns["status"].isin(["breakout", "forming"])]
            out += chart.sort_values("status")["symbol"].tolist()
    except (OSError, ValueError, KeyError) as exc:
        log.info("the newest scan not read for the bars' priority: %s", type(exc).__name__)
    return [s for s in dict.fromkeys(out) if isinstance(s, str)]


def check_bars(settings) -> int:
    from datetime import datetime, timezone

    from tascreen.bars import audit_bars
    from tascreen.market_hours import last_completed_session
    from tascreen.store import Store

    found = usable_universe(settings)
    if found is None:
        return 1
    _, frame = found
    target = last_completed_session(datetime.now(timezone.utc), market_tz=settings.market.timezone,
                                    session_close=settings.market.session_close)
    report = audit_bars(Store(settings.data_dir), frame["symbol"].tolist(), target)
    (settings.log_dir / "bars_audit.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nBars audit ({report['symbols_checked']} symbols with bars, target session "
          f"{report['target_session']}, {report['rows_min']}-{report['rows_max']} bars each)")
    print(f"  no bars yet:              {len(report['absent'])}")
    print(f"  behind the last session:  {len(report['behind_target'])}")
    print(f"  market-wide missing days: {report['market_wide_missing_days'] or 'none'}"
          + ("  <- add to market_hours.UNSCHEDULED_CLOSURES if the exchange was closed"
             if report["market_wide_missing_days"] else ""))
    print(f"  symbols with other gaps:  {len(report['symbols_with_gaps'])}")
    for symbol, gaps in list(report["symbols_with_gaps"].items())[:10]:
        print(f"    {symbol}: {gaps[:5]}{' ...' if len(gaps) > 5 else ''}")
    print(f"  bars on non-trading days: {len(report['bars_on_non_trading_days'])}")
    print(f"  sparse series (<95% of sessions): {report['sparse_series'] or 'none'}")
    print(f"  full report: {settings.log_dir / 'bars_audit.json'}\n")
    bad = report["market_wide_missing_days"] or report["bars_on_non_trading_days"]
    return 1 if bad else 0


def _target(settings):
    from datetime import datetime, timezone

    from tascreen.market_hours import last_completed_session

    return last_completed_session(datetime.now(timezone.utc), market_tz=settings.market.timezone,
                                  session_close=settings.market.session_close)


def scan(settings) -> int:
    from tascreen.patterns.rules import load_rules
    from tascreen.scan import run_scan
    from tascreen.store import Store

    found = usable_universe(settings)
    if found is None:
        return 1
    day, frame = found
    target = _target(settings)
    print(f"\nScanning {len(frame)} symbols (universe of {day}) for session {target}\n")
    summary = run_scan(Store(settings.data_dir), frame, day, load_rules(), target)
    print(f"\nScan done in {summary['seconds']:.0f} s: {summary['symbols_scanned']} symbols, "
          f"{summary['detections']} detections")
    print(f"  without bars: {len(summary['symbols_without_bars'])}, "
          f"behind the session: {len(summary['symbols_behind_session'])}, "
          f"errors: {len(summary['errors'])}")
    for pattern, statuses in summary["counts"].items():
        print(f"    {pattern:<22} {statuses}")
    try:
        outcomes(settings, quiet=True)
        backtest(settings, quiet=True)
    except (ScreenerError, OSError, ValueError) as exc:  # the scan itself is fine; the ledger waits
        log.error("outcome ledger or backtest not updated: %s", exc)
    print("  our indicators vs TradingView's:")
    for name, result in summary["cross_check_vs_tradingview"].items():
        if result.get("compared"):
            print(f"    {name:<8} {result['agree']}/{result['compared']} agree within "
                  f"{result['tolerance']} (median diff {result['median_diff']})")
    print()
    return 1 if summary["errors"] else 0


def outcomes(settings, rebuild: bool = False, quiet: bool = False) -> int:
    from tascreen.outcomes import update as update_outcomes
    from tascreen.patterns.rules import load_rules
    from tascreen.store import Store

    report = update_outcomes(Store(settings.data_dir), settings.outcomes.max_sessions,
                             rebuild=rebuild, rules_digest=load_rules().digest)
    line = (f"Outcomes: {report['rows']} breakouts tracked ({report['new']} new, "
            f"{report['restated']} restated) {report['outcomes']}")
    if quiet:
        log.info("%s", line)
    else:
        print(line)
    return 0


def backtest(settings, quiet: bool = False) -> int:
    """The outcome ledger replayed as trades (tascreen/backtest.py) -> data/outcomes/backtest.json,
    read by the research team. Statistics only, no symbols."""
    from datetime import datetime, timezone

    from tascreen import backtest as bt
    from tascreen.store import Store

    store = Store(settings.data_dir)
    done = bt.trades(store.read_ledger(), store.read_bars)
    rows = bt.summary(done, settings.outcomes.min_cases)
    store.write_backtest({"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                          "period": bt.period(done), "trades": int(len(done)),
                          "min_trades": settings.outcomes.min_cases, "rows": rows})
    if quiet:
        log.info("backtest: %d trades, %d rows", len(done), len(rows))
        return 0
    print(f"\nBacktest: {len(done):,} trades {bt.period(done)} (entry: next open; exit: target, "
          "invalidation close or last tracked session; no costs)\n")
    for r in rows:
        name = "all" if r["pattern"] == "all" else r["pattern"]
        print(f"  {name:<22} {r['direction']:<8} n={r['trades']:>6,} win {r['win_pct']:>5}%  "
              f"avg {r['avg_return_pct']:>6}%  median {r['median_return_pct']:>6}%  "
              f"PF {r['profit_factor']}  days {r['avg_sessions']}  against {r['median_mae_pct']}%/{r['p90_mae_pct']}%")
    return 0


def backfill_outcomes(settings, limit: int | None) -> int:
    from tascreen.backfill import run_backfill
    from tascreen.patterns.rules import load_rules
    from tascreen.store import Store

    store = Store(settings.data_dir)
    found = store.latest_universe()
    if found is None:
        log.error("no universe yet; run --universe first")
        return 1
    _, frame = found
    symbols = [s for s in frame.sort_values("market_cap", ascending=False)["symbol"]
               if store.bars_path(s).exists()][:limit]
    report = run_backfill(store, load_rules(), settings.outcomes, symbols,
                          max_sessions=settings.outcomes.max_sessions,
                          report_path=settings.log_dir / "backfill_last_run.json")
    print(f"\nBackfill done in {report['seconds'] / 60:.1f} min "
          f"({report['seconds_per_symbol']} s per symbol in one process): "
          f"{report['breakouts_found']} breakouts found, {report['added_to_ledger']} added to the "
          f"ledger ({report['ledger_rows']} rows) {report['outcomes']}")
    if report["failed"]:
        print(f"  failed: {len(report['failed'])} symbol(s), see logs/backfill_last_run.json")
    return 1 if report["failed"] else 0


def backfill_needed(settings) -> int:
    """yes / no on stdout: the breakout history is out of date when rules.yaml changed
    since the saved backfill was made, or a backfill with these rules never finished (a
    run cut short resumes where it stopped). backfill.yml asks every Saturday."""
    import json

    from tascreen.patterns.rules import load_rules
    from tascreen.store import Store

    digest = load_rules().digest
    saved = Store(settings.data_dir).read_backfill_manifest().get("rules_digest")
    try:
        finished = json.loads((settings.log_dir / "backfill_last_run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        finished = {}
    print("yes" if saved != digest or finished.get("rules_digest") != digest else "no")
    return 0


def ci_probe(settings, calls: int | None) -> int:
    from tascreen.ci import probe
    from tascreen.llm import ClaudeCodeLLM

    report = probe(settings, make_tradingview(settings),
                   lambda: ClaudeCodeLLM(model=settings.claude.model, effort="low", timeout_s=180),
                   calls=calls or 300)
    print(json.dumps(report, indent=2))
    return 0 if report["tradingview"].get("ok") and report["claude"].get("ok") else 1


def ci_tick(settings, limit: int | None, max_minutes: float | None) -> int:
    """What is due now on a GitHub runner. The daily update runs when the last completed
    session has no complete update yet (a run cut short, e.g. by a throttled TradingView,
    is finished by the next one); then the evening alerts. The public log shows only
    logs/ci_summary.json: dates, counts and error class names."""
    from datetime import datetime, timedelta, timezone

    from tascreen.market_hours import next_open
    from tascreen.store import Store

    started = datetime.now(timezone.utc)
    store = Store(settings.data_dir)
    target = _target(settings)
    state = store.read_live_state()
    due = state.get("daily_update_for") != target.isoformat() or not state.get("complete", True)
    summary: dict = {"session": target.isoformat(), "due": due}
    code = 0
    if not due and settings.bars.idle_repair_calls:
        summary["holes_filled"] = _idle_repair(settings, store, started)
    if due:
        deadline = next_open(started, market_tz=settings.market.timezone) - timedelta(minutes=10)
        if max_minutes:
            deadline = min(deadline, started + timedelta(minutes=max_minutes))
        from tascreen.tv.data import quota_back, quota_spent

        for attempt in (1, 2):
            summary.pop("update_error", None)
            try:
                code = update(settings, limit, stop_at=deadline)
            except ScreenerError as exc:
                log.error("daily update failed: %s", exc)          # the private log only
                code, summary["update_error"] = 1, type(exc).__name__
            # TradingView's daily quota spent (2026-10-19: the evening run met it at 22:33 UTC,
            # 87 minutes before 00:00 UTC): wait for it, when that fits, and finish the update
            back = quota_back()
            if back is None or attempt == 2 or back + timedelta(minutes=3) >= deadline:
                break
            wait = (back - datetime.now(timezone.utc)).total_seconds() + 120
            log.warning("TradingView's daily quota is spent: waiting %.0f min until it is back", wait / 60)
            summary["waited_for_quota_min"] = round(wait / 60)
            time.sleep(max(0.0, wait))
            quota_spent(None)
        last = _read_log_json(settings, "bars_last_run.json")
        summary["bars"] = last.get("counts", {})
        deferred = int(summary["bars"].get("deferred", 0))
        scans = store.scan_days()
        if scans and scans[-1] == target:
            scan_summary = store.read_scan(target)[2]
            summary["scan"] = {k: scan_summary.get(k) for k in
                               ("symbols_in_universe", "symbols_scanned", "detections")}
        summary["outcomes"] = store.read_outcomes_meta().get("updated_at")
        complete = code == 0 and deferred == 0 and bool(scans) and scans[-1] == target
        store.write_live_state({"daily_update_for": target.isoformat(), "complete": complete,
                                "exit_code": code,
                                "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        summary["complete"] = complete
        if not complete and code == 0 and quota_back() is not None:
            # held back only by TradingView's calls a day (50 since 2026-11-18): the next
            # run goes on, and this one is not a failure
            summary["quota_spent"] = True
    failed: list[str] = []

    def step(name: str, work) -> None:
        # one step's failure does not cost the others (2026-11-20: a Telegram "message is too
        # long" in the setups list ended the run, and the coach and the rest never ran)
        try:
            summary[name] = work()
        except Exception as exc:  # noqa: BLE001 — logged privately, counted in the summary
            log.exception("%s failed", name)
            summary[name] = {"status": "failed", "error": type(exc).__name__}
            failed.append(name)

    from tascreen.market import shadow

    if _feed(settings) == "market" and shadow.read(store.root).get("lists_pending"):
        try:
            summary["lists"] = _import_lists(settings, store)
        except Exception as exc:  # noqa: BLE001 — the next run tries again
            log.warning("the lists were not imported: %s", type(exc).__name__)
            summary["lists"] = {"status": "waiting", "error": type(exc).__name__}
    if settings.flow.enabled:
        step("flow", lambda: _flow_map(settings, store, target))
    if settings.alerts.enabled:
        step("alerts", lambda: _evening_alerts(settings, store, target))
    if settings.flow.enabled and settings.flow.opportunities:
        step("opportunities", lambda: _opportunities(settings, store, target))
    if settings.alerts.enabled and settings.alerts.followup:
        step("followup", lambda: _followup(settings, store, target))
    if settings.setups_list.enabled:
        step("setups_list", lambda: _setups_list(settings, store, target))
        if settings.setups_list.coach:
            step("setups_coach", lambda: _setups_coach(settings, store, target))
    if _feed(settings) == "market":
        try:                                 # the days of the reports: never a reason to fail the night
            summary["reports"] = _reports_ahead(settings, store, target)
        except Exception as exc:  # noqa: BLE001
            log.exception("the coming reports were not read")
            summary["reports"] = {"status": "failed", "error": type(exc).__name__}
    if settings.alerts.enabled and settings.alerts.followup:
        step("weekly", lambda: _weekly_summary(settings, store, target))
    step("market", lambda: _market_snapshot(settings, store, target))
    if settings.prices.source == "auto":
        # last, and never a reason to fail the night: nothing of it is sent
        try:
            summary["prices"] = _prices_night(settings, store, target)
        except Exception as exc:  # noqa: BLE001
            log.exception("the prices comparison failed")
            summary["prices"] = {"status": "failed", "error": type(exc).__name__}
    if settings.flow.enabled:
        step("flow_weekly", lambda: _flow_weekly(settings, store, target))
    try:                                     # last, and never a reason to fail the night
        summary["app"] = _app_data(settings, store)
    except Exception as exc:  # noqa: BLE001
        log.exception("the app's data was not saved")
        summary["app"] = {"status": "failed", "error": type(exc).__name__}
    if failed:
        summary["failed_steps"] = failed
    summary["seconds"] = round((datetime.now(timezone.utc) - started).total_seconds())
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    (settings.log_dir / "ci_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if failed:
        return 1
    return 0 if not due or summary.get("complete") or summary.get("quota_spent") else 1


def _app_news(settings, feed, hours: int = 96) -> int | str:
    """The news desk's last picks into the app: the ones Telegram got before the app was there, and
    the ones held back from the group (`xnews.APP_FROM` up). None twice, and no notification."""
    from datetime import datetime, timezone

    from tascreen import xnews

    path = settings.data_dir / "xnews" / "state.json"
    if not path.exists():
        return "no state"                       # not 0: the nightly run has none, app.yml must have it
    state = xnews.load_state(path)
    return feed.fill(xnews.for_app(state, int(datetime.now(timezone.utc).timestamp()) - hours * 3600))


def _app_logos(settings, store, feed, files: dict, most: int) -> dict:
    """Logos for the app's stocks (tascreen/market/logos.py): the bot's list first, then the owner's
    lists, then the largest companies. Counts only."""
    import os
    from datetime import datetime, timezone

    from tascreen import appdata
    from tascreen.market import lists, logos
    from tascreen.market.companies import Finnhub

    key = (os.environ.get("FINNHUB_API_KEY") or "").strip()
    if not key:
        return {"logos": "no key"}
    own = [s.split(":")[-1] for one in lists.Lists(settings.data_dir, lists.remote_from_environment()).owners()
           for s in one.get("symbols") or []]
    done = logos.refresh(feed.branch, [*appdata.first(files), *own, *appdata.by_size(files)], Finnhub(key).logo,
                         most=most, today=datetime.now(timezone.utc).date())
    return {f"logos_{k}": v for k, v in done.items()}


APP_ANALYSES = 240          # the owner's lists, then the bot's whole (setups_list.max_size)


def _app_analyses(settings, store, view, feed, files: dict) -> dict:
    """The analysis of every stock on the bot's list and on the owner's lists into the app (owner,
    2026-12-27: "every stock on your list: its analysis at the press of a button"). Counts only."""
    from tascreen import alerts, appdata
    from tascreen.market import lists

    ours = [e["symbol"] for e in json.loads(files["snapshot.json"])["list"]["entries"]]
    try:
        own = [s for one in lists.Lists(settings.data_dir, lists.remote_from_environment()).owners() for s in one.get("symbols") or []]
    except (ScreenerError, OSError) as exc:
        log.warning("the owner's lists were not read: %s", type(exc).__name__)
        own = []
    wanted = list(dict.fromkeys([*own, *ours]))[:APP_ANALYSES]
    before = feed.branch.read("analyses.json", feed.branch.head()) or {}
    names = {x["stock"]["symbol"]: x["stock"].get("name") or "" for x in before.values() if x.get("stock")}
    found, pictures = appdata.analyses(store, view, wanted, alerts.default_png, names=names)
    sent = appdata.save_analyses(feed.branch, found, pictures)
    return {"analyses": len(found), "analysis_charts": len(pictures), "charts_sent": sent}


def _app_data(settings, store, logos: int = 150) -> dict:
    """The night's data for the owner's app (tascreen/appdata.py). Counts only."""
    from datetime import datetime, timezone

    from tascreen import appdata, appfeed
    from tascreen.analyst import load_rules as analyst_rules
    from tascreen.patterns.rules import load_rules
    from tascreen.web.data import ScanRepository

    feed = appfeed.from_environment()
    if feed is None:
        return {"status": "off"}
    view = ScanRepository(store, load_rules()).current()
    if view is None:
        return {"status": "no scan"}
    files = appdata.build(store, view, benchmark=settings.flow.benchmark,
                          break_atr=float(analyst_rules()["support_break_atr"]),
                          line_pct=(settings.alerts.verge_pct, settings.alerts.max_above_pct))
    try:                                     # the days of the reports, of every stock (the screens show their own)
        days = json.loads((store.root / "reports.json").read_text(encoding="utf-8")).get("coming") or {}
        files["reports.json"] = json.dumps(days, separators=(",", ":")).encode()
    except (OSError, ValueError):
        log.info("no days of reports are saved yet")
    done = {"status": "saved", **appdata.publish(feed, files, datetime.now(timezone.utc).date())}
    for name, extra in (("analyses", lambda: _app_analyses(settings, store, view, feed, files)),
                        ("news", lambda: {"news": _app_news(settings, feed)}),
                        ("logos", lambda: _app_logos(settings, store, feed, files, logos))):
        try:
            done.update(extra())
        except Exception as exc:  # noqa: BLE001 - the night's data is saved; these may wait
            log.exception("the app's %s were not saved", name)
            status = re.search(r"GitHub \d{3}", str(exc))
            done[name] = f"failed:{type(exc).__name__}" + (f":{status[0][-3:]}" if status else "")
    return done


def app_data(settings) -> int:
    """`--app-data` (app.yml): the same by hand, so a new app is not empty until the night."""
    from tascreen.store import Store

    try:
        done = _app_data(settings, Store(settings.data_dir), logos=1500)
    except Exception as exc:  # noqa: BLE001 - the log is public: the class name only
        log.exception("the app's data was not saved")
        print(f"app-data: failed ({type(exc).__name__})")
        return 1
    print("app-data: " + " ".join(f"{k}={v}" for k, v in done.items()))
    return 0 if done["status"] == "saved" else 1


def _pattern_keys(bars, symbol: str) -> set:
    """What the scan finds on one stock's bars, to compare two sources of them."""
    from tascreen.patterns.rules import load_rules
    from tascreen.scan import scan_symbol

    return {(symbol, d.pattern, d.direction, d.status, str(d.end)[:10]) for d in
            scan_symbol(bars, symbol, load_rules())[1]}


def _prices_night(settings, store, target) -> dict:
    """Tonight's bars from our own sources beside TradingView's (tascreen/market/shadow.py)."""
    from tascreen.market import shadow

    found = usable_universe(settings)
    if found is None:
        return {"status": "no universe"}
    before = shadow.read(store.root).get("active")
    out = shadow.night(store, make_market(settings).source, found[1]["symbol"].tolist(), target,
                       good_nights=settings.prices.good_nights, detect=_pattern_keys)
    if out["status"] == "switched" and before != "market":
        _tell_switched()
    return out


def _import_lists(settings, store) -> dict:
    """After a change of source on a day TradingView had no calls left: the owner's lists that
    were not copied yet, read from it one last time. Counts only."""
    from tascreen import setups_list
    from tascreen.market import lists, shadow

    cfg, payload = settings.setups_list, _tradingviews_lists(settings)
    count = lists.import_rest(store.root, payload, cfg.id, set(setups_list.read(store.root).get("managed") or []),
                              lists.remote_from_environment())
    if not count:
        return {"status": "no lists"}
    shadow.lists_imported(store.root)
    return {"status": "imported", "lists": count}


def _tell_switched() -> None:
    """One message when the bot moves to its own prices, to the owner only."""
    import os

    from tascreen import notify

    if not (os.environ.get("TELEGRAM_OWNER_GROUP_ID") or "").strip():
        return
    owner = notify.tag(notify.owner_from_environment(), "lists")
    if owner is not None:
        owner.send("✅ הבוט עבר למקור המחירים החדש, אחרי השוואה טובה מול טריידינגוויו. "
                   "מעכשיו מנהלים את הרשימות כאן: כתבו רשימה, הוסף NVDA או הסר NVDA.")


def _tradingviews_lists(settings) -> dict:
    """The lists as TradingView has them. Its spent calls are forgotten afterwards: they stop
    every later call of the process, and those go to our own sources (2026-12-22: the change of
    source fetched no bars)."""
    from tascreen import setups_list
    from tascreen.tv.data import fetch_in_session, quota_spent

    try:
        return make_tradingview(settings, real=True).with_session(lambda session: fetch_in_session(
            session, setups_list.LISTS, {}, delays=settings.tradingview.rate_limit_delays))
    finally:
        quota_spent(None)


def switch_now(settings) -> int:
    """GitHub Actions (switch.yml), by hand: the change of source today, not after good_nights
    nights (owner, 2026-12-22: "instead of at night, run it all now"). The lists are read from
    TradingView one last time, the comparison must be good, and then every history, the
    universe, the scan and the money-flow map are made again from our own sources. Returns 0
    only when all of it is done: the workflow saves nothing otherwise. Counts only."""
    from tascreen import setups_list, watchlist
    from tascreen.market import lists, shadow
    from tascreen.store import Store
    from tascreen.tv.data import QuotaExhausted, RateLimited

    store, target, out = Store(settings.data_dir), _target(settings), {}

    def finish(status: str, code: int = 1) -> int:
        print(json.dumps({"status": status, **out}, indent=2))
        return code

    try:
        if settings.prices.source != "auto" or _feed(settings) == "market":
            return finish("nothing to change")
        cfg, pending = settings.setups_list, False
        try:
            payload = _tradingviews_lists(settings)
        except (QuotaExhausted, RateLimited) as exc:
            # today's calls are spent: his main list and the bot's as last kept; the rest are
            # read by the first nightly run that has a call (_import_lists)
            log.warning("the lists were not read (%s): going on with the kept ones", type(exc).__name__)
            pending, main = True, watchlist.read(store.root)
            bots = [e["symbol"] for e in setups_list.read(store.root).get("entries") or []]
            payload = {"watchlists": [
                {"id": main.get("id"), "name": main.get("name"), "symbols": main.get("symbols")},
                {"id": cfg.id, "name": "", "symbols": bots}] if main.get("symbols") else []}
        out["lists_pending"] = pending
        out["lists"] = lists.save_snapshot(settings.data_dir, payload, exclude={cfg.id})
        out["on_the_bots_list"] = lists.save_bots(settings.data_dir, payload, cfg.id)
        if not out["lists"]:
            return finish("the owner's lists were not read")
        found = usable_universe(settings)
        report = None if found is None else shadow.measure(
            store, make_market(settings).source, found[1]["symbol"].tolist(), target, _pattern_keys)
        out["comparison"] = report
        if report is None or not report["good"]:
            return finish("the comparison is not good enough")
        out["universe_before"] = len(found[1])
        shadow.switch(store.root, by_hand=report, lists_pending=pending)
        done = _from_our_sources(with_feed(settings), store, target, payload, out)
    except Exception as exc:  # noqa: BLE001 — the private log holds the rest
        log.exception("the change of source failed")
        out["error"] = type(exc).__name__
        return finish("failed")
    return finish("switched", 0) if done else finish("the bars or the scan were not finished")


def _from_our_sources(settings, store, target, payload: dict, out: dict) -> bool:
    """Every history again from the source that feeds the bot now, then the scan and the
    money-flow map of the last session. Counts go to `out`; False when it was not finished."""
    from tascreen import flow, setups_list
    from tascreen.bars import BarsJob, update_all
    from tascreen.market import shadow

    update(settings, None)
    scans, after = store.scan_days(), usable_universe(settings)
    out["bars"] = _read_log_json(settings, "bars_last_run.json").get("counts", {})
    out["universe"] = 0 if after is None else len(after[1])
    if shadow.refetch_due(store.root) or not scans or scans[-1] != target:
        return False
    out["scan"] = {k: store.read_scan(target)[2].get(k) for k in
                   ("symbols_in_universe", "symbols_scanned", "detections")}
    # the owner's stocks outside the universe: their histories from the new source too
    extra = [s for s in setups_list.owner_symbols(payload, exclude=set(), exchanges=settings.setups_list.list_exchanges)
             if s not in set(after[1]["symbol"]) and store.read_bars(s) is not None]
    job = BarsJob(store, settings.bars, settings.market, settings.tradingview.rate_limit_delays, refetch=True)
    out["owners_stocks"] = update_all(make_market(settings), job, extra, progress=lambda line: None)["counts"] \
        if extra else {}
    if settings.flow.enabled:
        flow.path(store.root, target.isoformat()).unlink(missing_ok=True)
        out["flow"] = _flow_map(settings, store, target)
    return True


def refetch_now(settings) -> int:
    """GitHub Actions (switch.yml, "again"): the histories, the scan and the money-flow map
    made again from our own sources, after a fix in how they are read. Counts only."""
    from tascreen.market import lists, shadow
    from tascreen.store import Store

    store, out = Store(settings.data_dir), {}
    done = False
    if _feed(settings) == "market":
        try:
            shadow.refetch(store.root)
            payload = {"watchlists": lists.Lists(settings.data_dir, lists.remote_from_environment()).all()}
            done = _from_our_sources(settings, store, _target(settings), payload, out)
        except Exception as exc:  # noqa: BLE001 — the private log holds the rest
            log.exception("the histories were not made again")
            out["error"] = type(exc).__name__
    print(json.dumps({"status": "done" if done else "not done", **out}, indent=2))
    return 0 if done else 1


def prices_check(settings) -> int:
    """GitHub Actions (prices.yml), by hand: do the keys work, and does the free plan give what
    the bot needs? Counts, shares and error names only: this log is public. Nothing is saved."""
    import os
    from datetime import datetime, timedelta, timezone

    from tascreen import earnings_week as ew
    from tascreen.market import companies, shadow
    from tascreen.market.sources import Alpaca, Yahoo
    from tascreen.store import Store

    env = {k: (os.environ.get(k) or "").strip() for k in
           ("ALPACA_API_KEY_ID", "ALPACA_API_SECRET_KEY", "FINNHUB_API_KEY")}
    out: dict = {"keys": {k: bool(v) for k, v in env.items()}}
    store, now = Store(settings.data_dir), datetime.now(timezone.utc)
    found = usable_universe(settings)
    symbols = [] if found is None else found[1]["symbol"].tolist()
    stored = {s: f for s in symbols if (f := store.read_bars(s)) is not None}
    newest = max((f["timestamp"].iloc[-1].date() for f in stored.values()), default=None)
    stored = {s: f for s, f in stored.items() if f["timestamp"].iloc[-1].date() == newest}
    out["stored"] = {"stocks": len(stored), "session": str(newest)}
    tickers = [s.split(":")[-1] for s in stored]
    sources = [Yahoo()]
    if env["ALPACA_API_KEY_ID"] and env["ALPACA_API_SECRET_KEY"]:
        sources.insert(0, Alpaca(env["ALPACA_API_KEY_ID"], env["ALPACA_API_SECRET_KEY"],
                                 delay_minutes=settings.prices.delay_minutes))

    def tried(work):
        try:
            return work()
        except Exception as exc:  # noqa: BLE001 — a check reports, it does not fail
            log.exception("prices check")
            return {"error": type(exc).__name__, "http": getattr(exc, "status", None)}

    for source in sources:
        def quotes(source=source):
            got = source.quotes(tickers[:50], now)
            return {"answered": len(got), "asked": len(tickers[:50]),
                    "pre_market": sum(q.pre_close is not None for q in got.values()),
                    "pre_market_volume": sum(bool(q.pre_volume) for q in got.values())}

        out[source.name] = {
            "daily": tried(lambda: shadow.compare(stored, source.daily(
                tickers, newest - timedelta(days=16), newest))) if stored else "no bars",
            "quotes": tried(quotes),
            "minutes": tried(lambda: len(source.minutes("SPY", now))),
            "news": tried(lambda: len(source.news("NVDA", 10))), "requests": source.http.requests}
    if env["FINNHUB_API_KEY"]:
        finnhub = companies.Finnhub(env["FINNHUB_API_KEY"])
        out["finnhub"] = tried(lambda: {t: finnhub.profile(t) is not None for t in ("AAPL", "TSM")})

        def reports():
            fetch, days = ew.day_rows(finnhub, found[1]), {}
            # the coming days, one of last month's, and two of the next season's
            for ahead in (*range(8), -28, 37, 44):
                day = now.date() + timedelta(days=ahead)
                if day.weekday() < 5:
                    r = fetch(day)
                    days[day.isoformat()] = {"all": len(finnhub.reports(day)), "followed": len(r), "over_10b": len(ew.biggest(r)),
                                             "with_hour": sum(bool(x["when"]) for x in r)}
            return days

        if found is not None:
            out["reports"] = tried(reports)
    out["directory"] = tried(lambda: len(companies.directory()))

    def universe():
        cfg = settings.universe
        frame, summary = companies.refresh(store, sources[0], cfg.min_market_cap, drop_exchanges=cfg.drop_exchanges,
                                           drop_subtypes=cfg.drop_subtypes, volume_days=cfg.avg_volume_days, now=now)
        after, before = set(frame.loc[frame["avg_volume"] >= cfg.min_avg_volume, "symbol"]), set(symbols)
        return {**{k: summary[k] for k in ("known", "with_prices", "kept")}, "average_of": cfg.avg_volume_days,
                "followed": len(after), "before": len(before), "in": len(after - before), "out": len(before - after)}

    out["universe"] = tried(universe)          # what tonight's refresh would follow; not saved
    from tascreen import keys

    out["keys_days_left"] = tried(lambda: keys.days_left(dict(os.environ)))
    if _feed(settings) == "market" and symbols:          # TradingView's calls are few: never from here
        out["passes"] = tried(lambda: _passes_check(settings, symbols[:60], now))
    print(json.dumps(out, indent=2))
    return 0


def _passes_check(settings, symbols: list[str], now) -> dict:
    """What the pre-market report and one pass of the live watch get from the source that
    feeds the bot: their own fetches and the report's text. Nothing is sent or saved."""
    import time as clock

    from tascreen import alerts, explain, premarket
    from tascreen.market_hours import live_session

    cfg, tz, delays = settings.alerts, settings.market.timezone, settings.tradingview.rate_limit_delays
    day = live_session(now, market_tz=tz, after_close_minutes=settings.live.after_close_minutes) or _target(settings)

    async def fetch(session):
        movers = await premarket.fetch_movers(session, settings.universe, delays, min_pct=cfg.premarket_min_pct,
                                              min_volume=cfg.premarket_min_volume)
        live = await alerts.fetch_live_prices(session, symbols, day, tz, concurrency=settings.bars.concurrency,
                                              measure_delay=True)
        return movers, await explain.fetch_indexes(session, delays), live

    started = clock.monotonic()
    movers, indexes, live = make_tradingview(settings).with_session(fetch)
    line = explain.index_line(indexes, premarket=True) if indexes else ""
    text = premarket.message("07:30", movers, [], cfg.premarket_min_pct, index_line=line)
    return {"up": len(movers["up"]), "down": len(movers["down"]), "stale": movers["stale"], "thin": movers["thin"],
            "index_funds": len(indexes), "index_line": bool(line), "report_letters": len(text),
            "live_asked": len(symbols), "live_prices": len(live["prices"]), "live_failed": live["failed"],
            "delay_min": live["delay_min"], "seconds": round(clock.monotonic() - started, 1)}


def ci_list(settings) -> int:
    """GitHub Actions (lists.yml): the owner's message about his lists, answered in his own
    group. The message comes from the event file, never from an argument or a variable: this
    log is public and shows both. One status line, never a symbol."""
    import os
    import random
    import time

    from tascreen import appfeed, notify
    from tascreen.market import companies, lists

    chat = (os.environ.get("TELEGRAM_OWNER_GROUP_ID") or "").strip()
    token, remote = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip(), lists.remote_from_environment()
    app = appfeed.from_environment()
    if not (chat or app) or not token or remote is None:
        print("list: not set up")
        return 1
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        text = str((event.get("inputs") or {}).get("text") or "")
        # an answer to a message in the owner's group goes there; the app's own edits stay in the app
        bot = notify.tag(notify.PrivateChat(token, chat, app=app) if chat and not text.startswith("{")
                         else notify.AppOnly(token, app), "lists", push=False)          # the owner has just asked for it
        prices, _ = remote.read("main", "data/prices.json")
        if settings.prices.source == "tradingview" or (
                settings.prices.source == "auto" and (prices or {}).get("active") != "market"):
            bot.send("הרשימות עוד מנוהלות בטריידינגוויו. הן יעברו לכאן לבד כשהבוט יסיים לעבור למקור החדש.")
            print("list: not switched yet")
            return 0
        bots, _ = remote.read("main", "data/setups_list.json")
        listed: dict = {}
        new: list[str] = []
        # from the app (web/vercel/app.js): {"list": its id, "add": tickers, "analyse": symbols}
        asked = json.loads(text) if text.startswith("{") else {}

        def resolve(ticker: str) -> str | None:
            if not listed:
                listed.update(companies.directory(funds=True))
            return listed[ticker][0] if ticker in listed else None

        # Edits run side by side (2026-12-27: the runs waited in one group, where a newer one cancels
        # the one that waits, and stocks added one after the other were lost): who comes second reads again.
        for attempt in range(8):
            data, version = remote.read()
            if data is None:                 # the first edit starts from TradingView's last copy
                data, version = (remote.read("main", "data/lists.json")[0] or {}), ""
            if asked:
                reply, changed, new = lists.app_add(list(data.get("lists") or []), str(asked.get("list") or ""),
                                                    [str(t) for t in asked.get("add") or []], settings.watchlist.id, resolve)
            else:
                reply, changed = lists.answer(text, list(data.get("lists") or []), settings.watchlist.id, resolve=resolve,
                                              bot_symbols=[e["symbol"] for e in (bots or {}).get("entries") or []])
            if changed is None:
                break
            try:
                remote.write({**data, "lists": changed}, version)
                had = {s for one in data.get("lists") or [] for s in one.get("symbols") or []}
                new = new or [s for one in changed for s in one["symbols"] if s not in had]
                break
            except lists.Moved:
                if attempt == 7:
                    raise
                time.sleep(random.uniform(0.5, 2.0) * (attempt + 1))
        new = list(dict.fromkeys([*new, *(str(s) for s in asked.get("analyse") or [])]))
        if new and os.environ.get("LISTS_ADDED"):       # for the next step, --app-added
            Path(os.environ["LISTS_ADDED"]).write_text(json.dumps({s: listed.get(s.split(":")[-1], ("", ""))[1] for s in new}),
                                                       encoding="utf-8")
        if reply:                            # the app shows its own edits: only what was not found
            bot.send(reply)
    except (ScreenerError, OSError, KeyError, ValueError) as exc:
        log.exception("the list message failed")
        print(f"list: failed ({type(exc).__name__})")
        return 1
    print("list: " + (f"changed lists={len(changed)}" if changed is not None else "answered"))
    return 0


def app_added(settings, path: str) -> int:
    """`--app-added` (lists.yml, after the list was saved): the stocks the owner has just added get
    their analysis in the app at once, not only after the night (owner, 2026-12-27: "and they will
    have an analysis"). Daily bars from our own source, the program's own words, no model. The
    file holds {symbol: name}; the log gets counts only."""
    import os
    import tempfile
    from datetime import datetime, timezone
    from types import SimpleNamespace

    import pandas as pd

    from tascreen import alerts, appdata, appfeed
    from tascreen.bars import BarsJob
    from tascreen.market import logos
    from tascreen.market.companies import Finnhub
    from tascreen.store import Store

    try:
        names = {str(k): str(v) for k, v in json.loads(Path(path).read_text(encoding="utf-8")).items()}
        feed = appfeed.from_environment()
        if feed is None:
            print("added: off")
            return 0
        with tempfile.TemporaryDirectory() as folder:       # this runner has none of the state
            store, client = Store(Path(folder)), make_market(settings)
            job = BarsJob(store, settings.bars, settings.market, settings.tradingview.rate_limit_delays)
            for symbol in names:
                try:
                    client.with_session(lambda session, s=symbol: job.update_symbol(session, s))
                except Exception as exc:  # noqa: BLE001 - one stock never stops the rest
                    log.warning("an added stock's bars were not read: %s", type(exc).__name__)
            view = SimpleNamespace(day=job.target, stocks=pd.DataFrame({"symbol": []}))
            found, pictures = appdata.analyses(store, view, list(names), alerts.default_png, names=names)
        if found:
            feed.branch.write(pictures, lambda head: {"analyses.json": json.dumps(
                {**(feed.branch.read("analyses.json", head) or {}), **found},
                ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()})
        key = (os.environ.get("FINNHUB_API_KEY") or "").strip()
        if key:
            logos.refresh(feed.branch, [s.split(":")[-1] for s in names], Finnhub(key).logo, most=len(names),
                          today=datetime.now(timezone.utc).date())
    except (ScreenerError, OSError, KeyError, ValueError) as exc:
        log.exception("the added stocks' analyses failed")
        print(f"added: failed ({type(exc).__name__})")
        return 1
    print(f"added: {len(names)} analyses={len(found)} charts={len(pictures)}")
    return 0


def _flow_allowed(settings, store, day) -> set[str] | None:
    """The stocks that pass the money-flow filter on `day` (tascreen/flow.py), or None when
    the filter is off or the night's map is missing (then nothing is filtered)."""
    from tascreen import flow

    if not (settings.flow.enabled and settings.flow.filter):
        return None
    snap = flow.read(store.root, day.isoformat())
    if snap is None or snap.get("day") != day.isoformat():
        log.warning("no money-flow map for %s: nothing filtered", day)
        return None
    return flow.wide(snap) if settings.flow.gate == "wide" else flow.passing(snap)


def _at_the_line(settings, store, day) -> set[str] | None:
    """`_flow_allowed` without the stretched stocks (owner, 2026-12-27: "not too stretched, exactly at
    the breakout line"): who the evening research, the live watch and the lines may bring."""
    from tascreen import flow

    allowed = _flow_allowed(settings, store, day)
    return None if allowed is None else allowed - set((flow.read(store.root, day.isoformat()) or {}).get("stretched") or [])


def _pickable(settings):
    """Whether the bot may pick a symbol for the owner (universe.pick_exchanges; owner,
    2026-11-24: Nasdaq only). The owner's own watchlist is not picked, so never filtered."""
    exchanges = settings.universe.pick_exchanges
    return lambda symbol: not exchanges or str(symbol).split(":")[0] in exchanges


def _flow_map(settings, store, target) -> dict:
    """The night's money-flow map (tascreen/flow.py), once a session after the scan, before the
    evening report (whose research it filters). Counts only: this goes to the public log."""
    from tascreen import flow
    from tascreen.patterns.rules import load_rules
    from tascreen.web.data import ScanRepository

    snap = flow.read(store.root, target.isoformat())
    if snap is None or snap.get("day") != target.isoformat():
        view = ScanRepository(store, load_rules()).current()
        if view is None or view.day != target:
            return {"status": "no scan of the session yet"}
        snap = flow.snapshot(view.stocks, store.read_bars, store.read_bars(settings.flow.benchmark),
                             settings.flow, target)
        from tascreen import opportunities

        # for the runs without the bars (the live watch): what is too far over its 50-day average
        snap["stretched"] = [s for s in sorted(snap["stocks"]) if opportunities.stretched(store.read_bars(s), settings.flow)]
        flow.save(store.root, snap)
    return {"rated": len(snap["stocks"]), "passing": len(snap["passing"]),
            "leading_industries": len(snap.get("leading_industries") or [])}


def _flow_weekly(settings, store, target) -> str:
    """The money-flow map to the owner's GROUP (owner, 2026-10-28: "to the group"): the first
    one on the first night there is a map, then after each week's last session; once each
    (after the evening report and the setups list, so it does not come first)."""
    from datetime import timedelta

    from tascreen import flow, notify
    from tascreen.market_hours import next_sessions

    first = not flow.ever_sent(store.root)
    if not first and next_sessions(target, 1)[0].isocalendar()[1] == target.isocalendar()[1]:
        return "not due"
    snap = flow.read(store.root, target.isoformat())
    if snap is None or snap.get("day") != target.isoformat() or not snap.get("stocks"):
        return "no map"
    if snap.get("weekly_sent"):
        return "already sent"
    group = notify.tag(notify.from_environment(), "market")
    if group is None:
        return "no bot"
    previous = flow.read(store.root, (target - timedelta(days=7)).isoformat())
    try:
        group.send(flow.weekly_message(snap, previous, settings.flow.weekly_top, first=first), html=True)
    except ScreenerError as exc:
        log.warning("the money-flow map was not sent: %s", exc)
        return f"failed: {type(exc).__name__}"
    flow.save(store.root, {**snap, "weekly_sent": True})
    return "sent (first)" if first else "sent"


def _opportunities(settings, store, target, client=None) -> dict:
    """The evening's opportunities (tascreen/opportunities.py; owner, 2026-11-04: "not stretched,
    the ones that make the opportunity; send more"): after the evening report, into the bot's
    TradingView list and to the group (the message says they are on the list only when they
    are). Once a session. Counts only: this goes to the public log."""
    from datetime import timedelta

    from tascreen import alerts, flow, notify, opportunities, research, setups_list
    from tascreen.analyst import load_rules as analyst_rules
    from tascreen.market_hours import is_trading_day
    from tascreen.tv.mcp_client import push_token_file

    cfg = settings.flow
    sent = alerts.read_sent(store, target)
    if not sent.get("evening"):
        return {"status": "waiting for the evening report"}
    if "opportunities" in sent:
        return {"status": "already sent", "sent": len(sent["opportunities"])}
    snap = flow.read(store.root, target.isoformat())
    if snap is None or snap.get("day") != target.isoformat():
        return {"status": "no map"}
    bot = notify.tag(notify.from_environment(), "opp")
    if bot is None:
        return {"status": "no bot"}
    skip = {key.partition("|")[0] for key in sent.get("live") or {}}
    skip |= {p["symbol"] for p in research.read_picks(store) if p.get("day") == target.isoformat() and p.get("symbol")}
    day, back = target, 0
    while back < cfg.opp_repeat_sessions:
        day -= timedelta(days=1)
        if is_trading_day(day):
            back += 1
            skip |= set(alerts.read_sent(store, day).get("opportunities") or {})
    ok = _pickable(settings)
    found = [o for o in opportunities.find(snap, store.read_bars, cfg,
                                           break_atr=float(analyst_rules()["support_break_atr"])) if ok(o["symbol"])]
    chosen = opportunities.choose(found, skip=skip, per_night=cfg.opp_per_night, per_industry=cfg.opp_per_industry)
    record, listed = {o["symbol"]: opportunities.saved(o) for o in chosen}, 0
    if chosen:
        new = setups_list.sent_setups(target.isoformat(), picks=[], live={}, leaders=[], allowed=None, opps=record)
        listed = _list_add(settings, client or make_tradingview(settings), store, target, new, "opportunities")
        have = {e["symbol"] for e in setups_list.read(store.root).get("entries") or []}
        try:
            bot.send(opportunities.message(target, chosen, listed=set(record) <= have, gate=cfg.opp_gate), html=True)
            pictures = opportunities.photos(chosen, store.read_bars, alerts.default_png)
            if pictures:
                bot.send_album(pictures)
        except ScreenerError as exc:
            log.warning("the opportunities were not sent: %s", exc)
            return {"status": "failed", "error": type(exc).__name__, "found": len(found), "listed": listed}
    else:
        bot.send(opportunities.none_message(target), html=True)
    alerts.write_sent(store, target, {**sent, "opportunities": record})
    push_token_file(alerts.sent_path(store, target), "opportunities sent")      # never twice, even if the run dies
    return {"found": len(found), "sent": len(chosen), "listed": listed}


def _evening_alerts(settings, store, target) -> dict:
    """The breakout report (tascreen/alerts.py), once per session: after a complete
    update, or anyway from the morning catch-up (8 hours after the close), so an update
    cut short still reports. Counts only: this goes to the public log."""
    import os
    from datetime import datetime, timedelta, timezone

    from tascreen import github, notify
    from tascreen.alerts import evening_report
    from tascreen.market_hours import session_bounds
    from tascreen.patterns.rules import load_rules
    from tascreen.web.data import ScanRepository

    scans = store.scan_days()
    if not scans or scans[-1] != target:
        return {"status": "no scan of the session yet"}
    state = store.read_live_state()
    complete = state.get("daily_update_for") == target.isoformat() and state.get("complete")
    close = session_bounds(target, settings.market.timezone)[1]
    if not complete and datetime.now(timezone.utc) < close + timedelta(hours=8):
        return {"status": "waiting for a complete update"}
    bot = notify.tag(notify.from_environment(), "evening")
    if bot is None:
        return {"status": "telegram not configured"}
    live = _read_log_json(settings, "live_summary.json")         # the session's watch, if it ran
    if not str(live.get("started", "")).startswith(target.isoformat()):
        live = {}
    view = ScanRepository(store, load_rules()).current()
    can_dispatch = bool(os.environ.get("GH_DISPATCH_TOKEN", "").strip())

    def regular(note: str = "") -> dict:
        return evening_report(store, view, settings.alerts, bot=bot, min_cases=settings.outcomes.min_cases,
                              dispatch=github.dispatch, can_dispatch=can_dispatch, live_summary=live,
                              news_of=lambda symbols: _news(settings, symbols), images=True, note=note)

    try:
        if not settings.research.enabled:
            return regular()
        from tascreen import research

        return research.evening_report(store, view, settings.alerts, bot=bot, min_cases=settings.outcomes.min_cases,
                                       run=_research_runner(settings, store, view), dispatch=github.dispatch,
                                       can_dispatch=can_dispatch, fallback=regular, live_summary=live,
                                       recent_days=settings.research.recent_days)
    except ScreenerError as exc:
        log.error("breakout report failed: %s", exc)             # the private log only
        return {"status": "failed", "error": type(exc).__name__}


def _setups_list(settings, store, target, client=None, owner=None) -> dict:
    """The bot's own TradingView list of the owner's setups (tascreen/setups_list.py), once per
    session, after the evening report: the chart analyst over every stock the scan covers.
    Counts only: this goes to the public log."""
    import pandas as pd

    from tascreen import alerts, notify, setups_list
    from tascreen.analyst import load_rules as analyst_rules
    from tascreen.patterns.rules import load_rules
    from tascreen.web.data import ScanRepository

    cfg = settings.setups_list
    if not cfg.id:
        return {"status": "no list id"}
    if cfg.id == settings.watchlist.id:
        return {"status": "refused: that is the owner's own list"}
    if not alerts.read_sent(store, target).get("evening"):
        return {"status": "waiting for the evening report"}
    state = setups_list.read(store.root)
    if state.get("id") != cfg.id:
        state = {}
    client = client or make_tradingview(settings)
    if state.get("day") != target.isoformat() or state.get("version") != setups_list.VERSION:
        view = ScanRepository(store, load_rules()).current()
        if view is None or view.day != target:
            return {"status": "no scan of the session yet"}
        extra, list_counts = _owner_list_stocks(settings, client, store, view) if cfg.owner_lists else ([], {})
        above = pd.to_numeric(view.stocks.get("above_sma150"), errors="coerce") if "above_sma150" in view.stocks else None
        breadth = float(above.mean() * 100) if above is not None and above.notna().any() else None
        weak = breadth is not None and breadth < cfg.weak_market_pct
        ok = _pickable(settings)
        symbols, trending, passing, stretched, others = (
            [s for s in list(view.stocks["symbol"]) + extra if ok(s)], None, None, set(), {})
        allowed = _flow_allowed(settings, store, view.day)
        if allowed is not None:                    # owner, 2026-10-28: only where the money flows
            from tascreen import flow, opportunities

            snap = flow.read(store.root, view.day.isoformat())
            ok_extra = {s for s in extra if flow.extra_passes(snap, store.read_bars(s), settings.flow)}
            # owner, 2026-11-04: and nothing stretched; 2026-11-18: the big ones in an uptrend too
            passing = allowed | ok_extra | set(snap.get("popular") or [])
            stretched = {s for s in passing if opportunities.stretched(store.read_bars(s), settings.flow)}
            symbols = [s for s in symbols if s in passing and s not in stretched]
            trending = {s for s, x in snap["stocks"].items() if "template" not in x["missing"]} | {
                s for s in extra if (m := flow.stock_metrics(store.read_bars(s), settings.flow)) and m["template"]}
            list_counts = {**list_counts, "flow_passing": len(symbols)}
            if settings.flow.opportunities:
                others = setups_list.opp_setups(view.day.isoformat(), [o for o in opportunities.find(
                    snap, store.read_bars, settings.flow,
                    break_atr=float(analyst_rules()["support_break_atr"])) if ok(o["symbol"])])
        found, counts = setups_list.find_setups(store.root, symbols, cfg, weak_market=weak)
        sent = {s: x for s, x in _sent_recommendations(settings, store, target, passing,
                                                      first=state.get("version", 0) < 4).items() if ok(s)}
        near = None if allowed is None else set(symbols)
        lines = setups_list.line_setups(view.day.isoformat(), [v for v in alerts.on_the_verge(
            view, settings.alerts.verge_pct, cfg.exclude_patterns)
            if v["pattern"] in _alert_patterns(settings, store) and ok(v["symbol"])], near, store.read_bars)
        # one setup a stock; and none that already ran from its line (owner, 2026-12-27)
        closes = dict(zip(view.stocks["symbol"], view.stocks["close"]))
        every = setups_list.merge_found(found, sent, lines, others)
        found = {s: x for s, x in every.items() if setups_list.near_line(x, closes.get(s), settings.alerts.max_above_pct)}
        counts = {**counts, "recommended": len(sent), "opportunities": len(others), "at_line": len(lines),
                  "ran": len(every) - len(found)}
        log.info("setups list: %s; the owner's lists: %s; breadth %s", counts, list_counts,
                 None if breadth is None else round(breadth, 1))
        state = setups_list.refresh(state, found, view, store.read_bars, cfg, extra=extra,
                                    break_atr=float(analyst_rules()["support_break_atr"]), trending=trending,
                                    passing=passing, stretched=stretched,
                                    exchanges=settings.universe.pick_exchanges)
        setups_list.write(store.root, state)
        from tascreen import setups_coach

        setups_coach.write_ledger(store.root, setups_coach.record(
            setups_coach.read_ledger(store.root), state, target.isoformat(),
            price_of=lambda s: _close_on(store, s, target), bars_of=store.read_bars))
        text = setups_list.message(state)
        owner = owner or notify.tag(notify.owner_from_environment(), "lists")
        if text and owner is not None:
            owner.send(text, html=True)
    out = {"entries": len(state["entries"]), "changes": len(state.get("events") or [])}
    if state.get("synced"):
        return {**out, "status": "kept"}
    wanted = [e["symbol"] for e in state["entries"]]

    async def work():
        async with client.own_list_session(cfg.id, setups_list.NAME) as session:
            return await setups_list.sync(session, cfg.id, wanted, state.get("managed") or [],
                                          settings.tradingview.rate_limit_delays, adopt=bool(state.get("adopt")))
    try:
        from tascreen.tv.mcp_client import _run

        counts = _run(work())
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("the setups list was not synced: %s", type(exc).__name__)
        return {**out, "status": "not synced", "error": type(exc).__name__}
    setups_list.write(store.root, {**state, "synced": True, "adopt": False})
    return {**out, **counts, "status": "synced"}


def _market_snapshot(settings, store, day) -> str:
    """The index funds' moves in the session just scanned, kept for the morning digest
    (data/market/<day>.json; tascreen/digest.py). Once per session; a status word."""
    path = store.root / "market" / f"{day.isoformat()}.json"
    if path.exists():
        return "kept"
    moves = _market_moves(settings)
    if not moves:
        return "not fetched"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(moves), encoding="utf-8")
    return "saved"


def _saved_holdings(settings) -> list[str]:
    """The owner's watchlist tickers for the X news (tascreen/watchlist.py): the live
    watch's file in the private state repo, or the local one; [] when off or unknown."""
    import os

    from tascreen import explain, watchlist

    if not settings.watchlist.enabled or not settings.watchlist.id:
        return []
    kept = watchlist.read(settings.data_dir)
    if not kept and os.environ.get("STATE_REPO_TOKEN", "").strip():
        raw = explain._get(f"https://api.github.com/repos/{explain.STATE_REPO}/contents/data/watchlist.json?ref=main",
                           {"Authorization": f"Bearer {os.environ['STATE_REPO_TOKEN'].strip()}",
                            "Accept": "application/vnd.github.raw+json", "X-GitHub-Api-Version": "2022-11-28",
                            "User-Agent": "ta-screener"})
        try:
            kept = json.loads(raw or b"{}")
        except ValueError:
            kept = {}
    return watchlist.tickers(list(kept.get("symbols") or [])) if kept.get("id") == settings.watchlist.id else []


def _private_sender():
    """Sends HTML (and pictures, by address) to the owner alone, or None without a bot."""
    from tascreen import notify

    owner = notify.tag(notify.owner_from_environment(), "lists")
    if owner is None:
        return None
    return lambda text, pictures=(): (owner.send_album([(p, "" if n else text) for n, p in enumerate(pictures)])
                                      if pictures else owner.send(text, html=True))


def _saved_moves(settings, day) -> dict:
    """The morning digest's index moves: the nightly run's file, from the private state repo
    (the news loop has no bars or scans) or, on this computer, the local one; {} if none."""
    import os

    from tascreen import explain

    local = settings.data_dir / "market" / f"{day.isoformat()}.json"
    raw = local.read_bytes() if local.exists() else None
    token = os.environ.get("STATE_REPO_TOKEN", "").strip()
    if raw is None and token:
        raw = explain._get(f"https://api.github.com/repos/{explain.STATE_REPO}/contents/data/market/"
                           f"{day.isoformat()}.json?ref=main",
                           {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json",
                            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ta-screener"})
    try:
        moves = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return {k: float(v) for k, v in moves.items() if isinstance(v, (int, float))} if isinstance(moves, dict) else {}


def earnings_week(settings, force: bool = False) -> int:
    """The week's earnings calendar to the group (tascreen/earnings_week.py) when due, or now."""
    import os
    from datetime import datetime, timezone

    from tascreen import earnings_week as ew
    from tascreen.market import companies
    from tascreen.notify import from_environment, tag
    from tascreen.store import Store

    bot = tag(from_environment(), "market")
    if bot is None:
        print("earnings-week: telegram not configured")
        return 0

    def fetch(day):                     # read only when the calendar is due
        key, found = (os.environ.get("FINNHUB_API_KEY") or "").strip(), Store(settings.data_dir).latest_universe()
        if not key or found is None:
            raise ConfigError("the earnings calendar needs FINNHUB_API_KEY and a saved universe")
        return ew.day_rows(companies.Finnhub(key), found[1])(day)

    try:
        out = ew.run(now=datetime.now(timezone.utc), record_path=settings.data_dir / "xnews" / "earnings_week.json",
                     send=lambda text: bot.send(text, html=True), fetch=fetch, force=force)
    except Exception as exc:  # noqa: BLE001 - this log is public: the class name only
        print(f"earnings-week: failed ({type(exc).__name__})")
        return 1
    print("earnings-week: " + ", ".join(f"{k}={v}" for k, v in out.items()))
    return 0


def digest(settings, force: bool = False, trial: bool = False) -> int:
    """The morning digest (tascreen/digest.py) when it is due, or now with `force`. From the
    X news loop (.github/workflows/xnews.yml): it has Claude, the news state and the group.
    A `trial` is not recorded. One status line (counts
    only: the public log)."""
    from datetime import datetime, timezone

    from tascreen import digest as morning, notify
    from tascreen.digest_render import to_png
    from tascreen.llm import ClaudeCodeLLM

    bot = notify.tag(notify.from_environment(), "market")
    if bot is None:
        print("digest: status=telegram not configured")
        return 0
    cfg, folder = settings.xnews, settings.data_dir / "xnews"
    record = settings.log_dir / "digest-trial.json" if trial else folder / "digest.json"
    if trial:
        record.unlink(missing_ok=True)
    try:
        result = morning.run(
            now=datetime.now(timezone.utc), state_path=folder / "state.json", record_path=record,
            market_tz=settings.market.timezone,
            make_llm=lambda: ClaudeCodeLLM(model=cfg.model, effort="medium", timeout_s=cfg.timeout_s),
            send_photo=lambda png, caption: bot.send_photo(png, caption, "digest.png", html=True),
            moves_of=lambda day: _saved_moves(settings, day), draw=to_png, folder=settings.log_dir / "digest",
            force=force or trial)
    except Exception as exc:                        # the loop goes on; the next pass tries again
        log.exception("the morning digest failed")
        print(f"digest: status=failed ({type(exc).__name__})")
        return 1
    print("digest: " + " ".join(f"{k}={v}" for k, v in result.items()))
    return 0


def _market_moves(settings) -> dict:
    """The index funds' session moves for the research team; {} if TradingView fails."""
    from tascreen import explain

    try:
        indexes = make_tradingview(settings).with_session(
            lambda session: explain.fetch_indexes(session, settings.tradingview.rate_limit_delays))
        return explain.moves(indexes, premarket=False)
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("index funds for the research: %s", type(exc).__name__)
        return {}


def _alert_patterns(settings, store) -> set[str]:
    """The patterns the group hears about: the proven ones (alerts.proven_patterns; all of them
    without a ledger) but `alerts.skip_patterns`."""
    from tascreen import alerts
    from tascreen.patterns.rules import load_rules

    proven = alerts.proven_patterns(store.read_ledger(), settings.outcomes.min_cases, settings.alerts.min_success_pct)
    return (set(load_rules().chart) if proven is None else proven) - set(settings.alerts.skip_patterns)


def _research_runner(settings, store, view):
    """research.research bound to this run's Claude, news, market and analyst engine."""
    from tascreen import research
    from tascreen.analyst.facts import analyse
    from tascreen.llm import ClaudeCodeLLM

    cfg = settings.research

    def run(breakouts, verge):
        ok = _pickable(settings)
        breakouts, verge = [b for b in breakouts if ok(b["symbol"])], [v for v in verge if ok(v["symbol"])]
        llm = ClaudeCodeLLM(model=cfg.model, effort=cfg.effort, timeout_s=cfg.timeout_s)
        return research.research(view, store, breakouts, verge, llm=llm, verge_pct=settings.alerts.verge_pct,
                                 shortlist_size=cfg.shortlist, max_picks=cfg.max_picks,
                                 patterns=_alert_patterns(settings, store),
                                 min_picks=cfg.min_picks, allowed=_at_the_line(settings, store, view.day),
                                 news_of=lambda symbols: _news(settings, symbols),
                                 market=_market_moves(settings), analyse=analyse)
    return run


def _followup(settings, store, target) -> dict:
    """The sent stocks that closed under their exit or reached their target (tascreen/followup.py),
    to the group, once a session. Counts only in the return."""
    from tascreen import followup, notify
    from tascreen.patterns.rules import load_rules
    from tascreen.tv.mcp_client import push_token_file

    bot = notify.tag(notify.from_environment(), "followup")
    if bot is None:
        return {"status": "telegram not configured"}
    names = {key: rules.name_he for key, rules in load_rules().chart.items()}
    return followup.run_notice(store, target, bot, names, push_token_file)


def _weekly_summary(settings, store, target) -> dict:
    """After the week's last session, once, to the group: what everything sent in four weeks made
    against the index (tascreen/followup.py), and with it the research team's review of its own
    picks, whose coach rewrites the lessons. Counts only in the return."""
    from datetime import datetime, timezone

    from tascreen import alerts, followup, notify, research
    from tascreen.llm import ClaudeCodeLLM
    from tascreen.market_hours import next_sessions
    from tascreen.tv.mcp_client import push_token_file

    if next_sessions(target, 1)[0].isocalendar()[1] == target.isocalendar()[1]:
        return {"status": "not due"}
    if followup.read(store.root).get("weekly") == target.isoformat():
        return {"status": "already sent"}
    if not alerts.read_sent(store, target).get("evening"):
        return {"status": "waiting for the evening report"}
    bot = notify.tag(notify.from_environment(), "followup")
    if bot is None:
        return {"status": "telegram not configured"}
    items = followup.followed(store, target)
    table = followup.results(items, store.read_bars(settings.flow.benchmark))
    blocks = [followup.weekly_message(target, items, table)] if table else []
    out: dict = {"status": "sent", "followed": len(items)}
    cfg = settings.research
    if cfg.enabled and research.read_picks(store):
        try:
            review = research.weekly_review(store, ClaudeCodeLLM(model=cfg.model, effort=cfg.effort,
                                                                 timeout_s=cfg.timeout_s), datetime.now(timezone.utc))
            blocks.append(research.weekly_message(review))
            out.update(review["counts"], lessons=review["lessons"])
        except ScreenerError as exc:                       # the results go out without it
            log.error("weekly research review failed: %s", exc)
            out["review_error"] = type(exc).__name__
    if not blocks:
        return {**out, "status": "nothing to sum up"}
    for message in alerts._pack(blocks):
        bot.send(message, html=True)
    followup.write(store.root, {**followup.read(store.root), "weekly": target.isoformat()})
    push_token_file(followup.path(store.root), "weekly summary sent")
    return out


def research_dry(settings) -> int:
    """The research team on the newest scan, sent to Telegram marked as a trial (nothing
    recorded, no analyses started). One status line."""
    from tascreen import alerts, notify, research
    from tascreen.patterns.rules import load_rules
    from tascreen.store import Store
    from tascreen.web.data import ScanRepository

    store = Store(settings.data_dir)
    view = ScanRepository(store, load_rules()).current()
    if view is None:
        print("research-dry: no scan")
        return 1
    rates = alerts.hit_rates(store.read_ledger(), settings.outcomes.min_cases)
    skip = settings.alerts.skip_patterns
    breakouts = alerts.bullish_breakouts(view, store.read_bars, rates, skip=skip, max_above_pct=settings.alerts.max_above_pct)
    verge = [{**v, "hit_rate": rates.get(v["pattern"])}
             for v in alerts.on_the_verge(view, settings.alerts.verge_pct, skip)]
    result = _research_runner(settings, store, view)(breakouts, verge)
    bot = notify.tag(notify.from_environment(), "evening")
    if bot is not None and result["status"] in ("picked", "none"):
        for message in research.report_messages(view.day, result):
            bot.send("🧪 ניסיון של צוות המחקר (לא נשמר)\n\n" + message, html=True)
    print(f"research-dry: status={result['status']} candidates={result['candidates']} "
          f"shortlist={len(result['shortlist'])} picks={len(result['picks'])} dropped={len(result['dropped'])}")
    return 0


def _news(settings, symbols: list[str], client=None) -> dict:
    """Headlines for the alerts (tascreen/alerts.py); none at all if TradingView fails."""
    from datetime import datetime, timezone

    from tascreen import alerts

    try:
        client = client or make_tradingview(settings)
        return client.with_session(lambda session: alerts.fetch_news(
            session, symbols, datetime.now(timezone.utc)))
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("news for the alerts failed: %s", type(exc).__name__)
        return {}


def ci_live(settings, max_minutes: float) -> int:
    """GitHub Actions (live.yml): during the session, price the stocks whose bullish
    pattern is near its breakout line and tell the owner when a price crosses it (not
    final until the close). A runner job lasts 6 hours at most and the session is longer,
    so after `max_minutes` the job starts its own continuation. The public log shows
    logs/live_summary.json: counts and seconds only."""
    import statistics
    import time as clock
    from datetime import datetime, timedelta, timezone

    from tascreen import alerts, github, notify, price_alerts
    from tascreen.errors import ProviderError
    from tascreen.market_hours import live_session, next_open, session_bounds
    from tascreen.patterns.rules import load_rules
    from tascreen.store import Store
    from tascreen.tv.mcp_client import push_token_file
    from tascreen.web.data import ScanRepository

    cfg, tz = settings.alerts, settings.market.timezone
    started = datetime.now(timezone.utc)
    summary: dict = {"started": started.isoformat(timespec="seconds"), "passes": 0, "failed_passes": 0,
                     "calls": 0, "failed_calls": 0, "median_call_s": None, "alerts": 0}

    def finish(ended: str, code: int = 0) -> int:
        summary["ended"] = ended
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        (settings.log_dir / "live_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return code

    bot = notify.tag(notify.from_environment(), "live")
    if bot is None or not cfg.enabled:
        return finish("telegram not configured" if bot is None else "alerts are off", 1 if bot is None else 0)
    after = settings.live.after_close_minutes
    day = live_session(started, market_tz=tz, after_close_minutes=after)
    if day is None:
        opens = next_open(started, market_tz=tz)
        if cfg.premarket and timedelta(minutes=15) < opens - started <= timedelta(minutes=PREMARKET_LEAD_MINUTES):
            # the pre-market reports, in this same run: one TradingView sign-in at a time
            summary["premarket"] = premarket_until_open(settings, opens)
        elif opens - started > timedelta(minutes=15):
            return finish("the market is closed")        # the other start time covers winter/summer
        clock.sleep(max(0.0, (opens - datetime.now(timezone.utc)).total_seconds()))
        day = live_session(datetime.now(timezone.utc), market_tz=tz, after_close_minutes=after)
    store = Store(settings.data_dir)
    view = ScanRepository(store, load_rules()).current()
    if view is None:
        return finish("no scan")
    patterns = _alert_patterns(settings, store)
    near, far = alerts.watch_tiers(view, cfg.verge_pct, cfg.watch_pct, cfg.live_max_symbols, patterns)
    allowed = _at_the_line(settings, store, view.day)
    if allowed is not None:                       # owner, 2026-10-28: only where the money flows
        near, far = [s for s in near if s in allowed], [s for s in far if s in allowed]
    ok = _pickable(settings)                      # owner, 2026-11-24: Nasdaq only
    near, far = [s for s in near if ok(s)], [s for s in far if ok(s)]
    client = make_tradingview(settings)
    holdings = _holdings(settings, store, client, day)      # priced every pass
    owner = notify.tag(notify.owner_from_environment(), "lists") or bot
    book = price_alerts.Book.from_environment()             # the owner's own price alerts
    silent: dict[str, int] = {}                             # a stock of theirs -> passes without a price
    summary.update(watched=len(near) + len(far), watched_near=len(near), watched_far=len(far),
                   holdings=len(holdings), holding_alerts=0, price_alerts=0, data_delay_min=None)
    # with nothing to watch it goes on all the same: the index moves, and what the owner adds to a
    # list or asks for in the app during the session (ending here, it was only started again)
    delays: list[float] = []
    ends = session_bounds(day, tz)[1] + timedelta(minutes=after)
    hand_over = started + timedelta(minutes=max_minutes)
    interval = cfg.live_interval_minutes
    sent = alerts.read_sent(store, day)
    if not sent.get("watch_started"):           # once a session: the owner knows it runs
        bot.send(alerts.watch_started_message(len(near), len(far), cfg), html=True)
        sent["watch_started"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        alerts.write_sent(store, day, sent)
        push_token_file(alerts.sent_path(store, day), "live watch started")
    all_seconds: list[float] = []
    index_history: list = []                 # (time, {ticker: price}) for the hourly move
    while True:
        now = datetime.now(timezone.utc)
        if now >= ends:
            return finish("the session is over")
        if now >= hand_over:
            status = github.dispatch("live.yml", {"continued": "yes"})
            return finish(f"handed over ({status})", 0 if status == 204 else 1)
        pass_started = clock.monotonic()
        if summary["passes"] and _feed(settings) == "market":     # a list edited in the app since
            holdings = _holdings(settings, store, client, day)
            summary["holdings"] = len(holdings)
        wanted = book.read()
        # the stocks near their line every pass; the farther ones every `far_every`-th; the owner's
        # lists and price alerts every pass, but for one that three passes had no price for
        mine = [s for s in dict.fromkeys([*holdings, *(a["symbol"] for a in wanted)]) if silent.get(s, 0) < 3]
        watch = list(dict.fromkeys([*near, *mine, *(far if summary["passes"] % cfg.far_every == 0 else [])]))
        try:
            got = {"prices": {}, "seconds": [], "failed": 0} if not watch else client.with_session(lambda session: alerts.fetch_live_prices(
                session, watch, day, tz, concurrency=settings.bars.concurrency,
                measure_delay=summary["passes"] % DELAY_EVERY_PASSES == 0))
        except (ProviderError, OSError, TimeoutError, ExceptionGroup) as exc:
            log.warning("a price pass failed: %s", type(exc).__name__)
            summary["failed_passes"] += 1
            got = {"prices": {}, "seconds": [], "failed": 0, "delay_min": None}
        if got["prices"]:
            for s in mine:
                silent[s] = 0 if s in got["prices"] else silent.get(s, 0) + 1
        if wanted:
            summary["price_alerts"] += _price_alerts(settings, book, wanted, got["prices"], store, day, sent)
        summary["passes"] += 1
        if got.get("delay_min") is not None:
            delays.append(got["delay_min"])
            summary["data_delay_min"] = round(statistics.median(delays), 1)
        summary["calls"] += len(got["seconds"]) + got["failed"]
        summary["failed_calls"] += got["failed"]
        all_seconds += got["seconds"]
        if all_seconds:
            summary["median_call_s"] = round(statistics.median(all_seconds), 2)
        if settings.explain.enabled:
            _session_move(settings, client, bot, store, day, sent, index_history, summary)
        found = alerts.live_crossings(view, got["prices"], day, sent.get("live", {}), patterns=patterns,
                                      min_above_pct=cfg.live_min_above_pct, per_pattern=cfg.live_per_pattern,
                                      max_above_pct=cfg.max_above_pct)
        if found:
            symbols, at = [c["symbol"] for c in found], datetime.now(timezone.utc)
            news = _news(settings, symbols, client)
            try:                                    # the watch restores no bars: fetch the few needed
                bars = client.with_session(lambda session: alerts.fetch_bars(session, symbols, day))
            except (ScreenerError, OSError, TimeoutError, ExceptionGroup):
                bars = {}
            photos = alerts.crossing_photos(found, bars.get, at, tz, news, day=day)
            try:
                if len(photos) == len(found):       # each crossing with its pattern's chart
                    bot.send_album(photos)
                else:
                    bot.send(alerts.live_message(found, at, tz, news), html=True)
                    if photos:
                        bot.send_album(photos)
            except (ScreenerError, OSError):
                bot.send(alerts.live_message(found, at, tz, news), html=True)
            summary["charts"] = summary.get("charts", 0) + len(photos)
            live = sent.setdefault("live", {})
            for c in found:
                live[c["key"]] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                  "price": c["price"], "line": c["line"]}
            alerts.write_sent(store, day, sent)
            push_token_file(alerts.sent_path(store, day), "live alerts sent")
            summary["alerts"] += len(found)
            if settings.setups_list.enabled:      # owner, 2026-10-31: into the TradingView list at once
                summary["listed"] = summary.get("listed", 0) + _list_alerts(settings, client, store, day, found)
        if holdings:
            _holding_alerts(settings, owner, client, store, view, got, holdings, day, sent, summary)
        if settings.setups_list.enabled and "setups_open" not in summary and datetime.now(timezone.utc) >= (
                session_bounds(day, tz)[0] + timedelta(minutes=settings.setups_list.open_after_minutes)):
            summary["setups_open"] = _setups_open(settings, client, store, day, owner)
        # TradingView slows down after heavy use: a slow pass stretches the interval
        if got["seconds"] and statistics.median(got["seconds"]) > 5:
            interval = min(interval * 2, 60.0)
        wait = pass_started + interval * 60 - clock.monotonic()
        limit = min(ends, hand_over) - datetime.now(timezone.utc)
        clock.sleep(max(0.0, min(wait, limit.total_seconds())))


def _close_on(store, symbol: str, day) -> float | None:
    """A stored stock's close on `day`, if its bars reach it."""
    bars = store.read_bars(symbol)
    if bars is None or bars.empty or bars["timestamp"].iloc[-1].date() != day:
        return None
    return float(bars["close"].iloc[-1])


def _setups_coach(settings, store, target) -> dict:
    """The setups coach (tascreen/setups_coach.py), once per session after the list's refresh:
    the study rebuilt when due, one model call, the lessons and the analyst's notes saved, the
    owner's private note when something left the list (and on Saturdays). Counts only."""
    from datetime import date as _date

    from tascreen import notify, setups_coach, setups_list, setups_study
    from tascreen.llm import ClaudeCodeLLM

    cfg, day = settings.setups_list, target.isoformat()
    state = setups_list.read(store.root)
    if state.get("day") != day:
        return {"status": "waiting for the list"}
    base = setups_coach.folder(store.root)
    if (base / "coach" / f"{day}.json").exists():
        return {"status": "already done"}
    study = setups_coach.read_study(store.root)
    built = str(study.get("built", ""))[:10]
    out: dict = {}
    if not built or (target - _date.fromisoformat(built)).days >= cfg.study_days:
        try:
            symbols = [p.stem.replace("_", ":", 1) for p in sorted(store.bars_dir.glob("*.parquet"))]
            frame = setups_study.run_study(store.bars_dir.parent, symbols, store.read_ledger(), workers=cfg.workers)
            study = {"built": day, **setups_study.summarise(frame)}
            from tascreen.store import _write_json

            _write_json(base / "study.json", study)
            out["study"] = "rebuilt"
        except Exception as exc:                     # the coach goes on with the old study
            log.warning("the setups study failed: %s", type(exc).__name__)
            out["study"] = f"failed: {type(exc).__name__}"
    ledger = setups_coach.read_ledger(store.root)
    keys = ("min_bounce_volume", "min_breakout_volume", "entry_sessions", "keep_sessions", "min_size",
            "fill_bounce_volume", "fill_sessions", "exclude_patterns", "ma20_bounce_volume", "ma20_needs_strong",
            "weak_market_pct")
    user = setups_coach.inputs(state, ledger, study, {k: getattr(cfg, k) for k in keys},
                               setups_coach.read_lessons(store.root), day)
    try:
        llm = ClaudeCodeLLM(model=settings.research.model, effort=settings.research.effort,
                            timeout_s=settings.research.timeout_s)
        result = setups_coach.coach(llm, user)
    except Exception as exc:                         # the model's failure never stops the night
        log.warning("the setups coach failed: %s", type(exc).__name__)
        return {**out, "status": "failed", "error": type(exc).__name__}
    setups_coach.save(store.root, day, result)
    weekly = target.weekday() == 4                  # Friday's session: the week's note
    text = setups_coach.message(result, user["left_today"], weekly=weekly, on_list=len(state.get("entries") or []),
                                record=user["record"])          # every trading day (owner, 2026-10-06)
    owner = notify.tag(notify.owner_from_environment(), "lists")
    if text and owner is not None:
        owner.send(text, html=True)
    return {**out, "status": "done", "left_today": len(user["left_today"]), "lessons": len(result["keep"]) + len(result["improve"]),
            "notes": len(result["analyst_notes"]), "sent": bool(text)}


def _list_alerts(settings, client, store, day, found: list[dict]) -> int:
    """The live breakout alerts just sent, into the bot's TradingView list at once (owner,
    2026-10-31: "every stock you send me goes into TradingView"); the night's review manages
    them from then on. Returns how many went in; a failure is logged, never raised."""
    from tascreen import setups_list

    new = setups_list.sent_setups(day.isoformat(), picks=[], leaders=[], allowed=None,
                                  live={c["key"]: {"line": c.get("line")} for c in found})
    return _list_add(settings, client, store, day, new, "live alerts")


def _list_add(settings, client, store, day, new: dict, what: str) -> int:
    """Setups just sent in Telegram, into the bot's TradingView list at once (a stock already
    on it stays as it is). Returns how many went in; a failure is logged, never raised."""
    from tascreen import setups_list
    from tascreen.tv.mcp_client import _run, push_token_file
    from tascreen.tv.data import fetch_in_session

    cfg = settings.setups_list
    state = setups_list.read(store.root)
    if not cfg.id or cfg.id == settings.watchlist.id or state.get("id") != cfg.id:
        return 0
    have = {e["symbol"] for e in state.get("entries") or []}
    new = {s: setup for s, setup in new.items() if s not in have}
    if not new:
        return 0

    async def work():
        async with client.own_list_session(cfg.id, setups_list.NAME) as session:
            await fetch_in_session(session, setups_list.ADD, {"watchlist_id": cfg.id, "symbols": sorted(new)},
                                   delays=settings.tradingview.rate_limit_delays)
    try:
        _run(work())
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("%s not added to the list: %s", what, type(exc).__name__)
        return 0
    entries = list(state.get("entries") or []) + [{"symbol": s, **setup, "added": day.isoformat()}
                                                  for s, setup in sorted(new.items())]
    state = {**state, "entries": entries, "managed": sorted(set(state.get("managed") or []) | set(new))}
    setups_list.write(store.root, state)
    push_token_file(setups_list.path(store.root), f"{what} added to the list")
    return len(new)


SEED_SESSIONS = 5           # the first night of the recommendations: this many sessions back


def _sent_recommendations(settings, store, target, allowed, *, first: bool = False) -> dict:
    """The stocks recommended in Telegram on `target` (owner, 2026-10-31: they go into the
    TradingView list): the evening research's picks, the day's live breakout alerts, and after
    the week's last session the weekly map's leaders; `first` (the list's first night with them)
    also the last SEED_SESSIONS sessions' picks and alerts and the newest map's leaders."""
    from datetime import timedelta

    from tascreen import alerts, flow, opportunities, research, setups_list
    from tascreen.market_hours import is_trading_day, next_sessions

    days, day = [target], target
    while first and len(days) < SEED_SESSIONS:
        day -= timedelta(days=1)
        if is_trading_day(day):
            days.append(day)
    picks = research.read_picks(store)
    out: dict = {}
    for d in days:                                   # the newest first: its entry wins
        sent = alerts.read_sent(store, d)
        for symbol, setup in setups_list.sent_setups(
                d.isoformat(), picks=picks, live=sent.get("live") or {}, leaders=[], allowed=allowed,
                opps=sent.get("opportunities") or {}).items():
            out.setdefault(symbol, {**setup, "since": d.isoformat()})
    week_ends = next_sessions(target, 1)[0].isocalendar()[1] != target.isocalendar()[1]
    snap = flow.read(store.root, target.isoformat()) if settings.flow.enabled else None
    if snap and (week_ends or first):
        stocks = snap.get("stocks") or {}
        leaders = sorted((s for s in snap.get("passing") or [] if s in stocks
                          and not opportunities.stretched(store.read_bars(s), settings.flow)),
                         key=lambda s: -stocks[s]["rs"])[: settings.flow.weekly_top]
        for symbol, setup in setups_list.sent_setups(target.isoformat(), picks=[], live={}, leaders=leaders,
                                                     allowed=allowed).items():
            out.setdefault(symbol, setup)
    return out


def _owner_list_stocks(settings, client, store, view) -> tuple[list[str], dict]:
    """The stocks on the owner's own TradingView lists that the scan does not cover (owner,
    2026-10-06: "research all the stocks on all my watchlists"): US-listed, their bars brought
    up to date (kept with the others), and only those trading at least the universe's volume
    floor. The symbols stay private: counts only in the log."""
    from tascreen import setups_list
    from tascreen.bars import BarsJob, update_all
    from tascreen.tv.data import fetch_in_session

    cfg, delays = settings.setups_list, settings.tradingview.rate_limit_delays
    try:
        payload = client.with_session(lambda session: fetch_in_session(session, setups_list.LISTS, {}, delays=delays))
        symbols = setups_list.owner_symbols(payload, exclude={cfg.id}, exchanges=cfg.list_exchanges)
        if _feed(settings) == "tradingview":
            from tascreen.market import lists

            lists.save_snapshot(settings.data_dir, payload, exclude={cfg.id})
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("the owner's lists were not read: %s", type(exc).__name__)
        return [], {"status": f"not read: {type(exc).__name__}"}
    covered = set(view.stocks["symbol"])
    extra = [s for s in symbols if s not in covered]
    job = BarsJob(store=store, bars=settings.bars, market=settings.market, delays=delays)
    try:
        # batch rows first, like the universe's bars (the daily quota: ~160 calls a night before)
        counts = update_all(client, job, extra, progress=lambda line: None)["counts"] if extra else {}
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("the owner's stocks' bars were not updated: %s", type(exc).__name__)
        counts = {}
    floor, window = settings.universe.min_avg_volume, settings.universe.avg_volume_days
    liquid = [s for s in extra if setups_list.liquid(store.read_bars(s), floor, view.day, days=window)]
    return liquid, {"on_lists": len(symbols), "not_in_scan": len(extra), "liquid": len(liquid),
                    "bars_failed": int(counts.get("failed", 0))}


def _setups_open(settings, client, store, day, owner) -> dict:
    """The setups list at the open (tascreen/setups_list.py open_review; owner, 2026-10-06):
    once a session, the prices of the list and of last night's pool, the entries already
    under their level out, the pool's best in. Counts only: this goes to the public log."""
    from tascreen import alerts, setups_list
    from tascreen.analyst import load_rules as analyst_rules
    from tascreen.tv.mcp_client import _run, push_token_file

    cfg = settings.setups_list
    state = setups_list.read(store.root)
    if not cfg.id or cfg.id == settings.watchlist.id or state.get("id") != cfg.id:
        return {"status": "no list"}
    if (state.get("version") or 0) < 2 or state.get("open_day") == day.isoformat():
        return {"status": "not due"}                   # 2 on: entries carry `watch` and `atr`
    symbols = sorted({e["symbol"] for e in state.get("entries") or []} | {c["symbol"] for c in state.get("pool") or []})
    try:
        got = client.with_session(lambda session: alerts.fetch_live_prices(
            session, symbols, day, settings.market.timezone, concurrency=settings.bars.concurrency))
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("the setups list's open prices failed: %s", type(exc).__name__)
        return {"status": "no prices", "error": type(exc).__name__}
    state = setups_list.open_review(state, got["prices"], cfg, day=day.isoformat(),
                                    break_atr=float(analyst_rules()["support_break_atr"]))
    setups_list.write(store.root, state)
    from tascreen import setups_coach

    setups_coach.write_ledger(store.root, setups_coach.record(
        setups_coach.read_ledger(store.root), state, day.isoformat(), price_of=got["prices"].get))
    push_token_file(setups_list.path(store.root), "setups list at the open")
    push_token_file(setups_coach.folder(store.root) / "ledger.json", "setups ledger at the open")
    text = setups_list.message(state, at_open=True)
    if text:
        owner.send(text, html=True)
    out = {"entries": len(state["entries"]), "changes": len(state["events"])}
    wanted = [e["symbol"] for e in state["entries"]]

    async def work():
        async with client.own_list_session(cfg.id, setups_list.NAME) as session:
            return await setups_list.sync(session, cfg.id, wanted, state.get("managed") or [],
                                          settings.tradingview.rate_limit_delays)
    try:
        counts = _run(work())
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("the setups list was not synced at the open: %s", type(exc).__name__)
        return {**out, "status": "not synced", "error": type(exc).__name__}
    setups_list.write(store.root, {**state, "synced": True})
    push_token_file(setups_list.path(store.root), "setups list synced at the open")
    return {**out, **counts, "status": "synced"}


def _holdings(settings, store, client, day) -> list[str]:
    """The stocks of ALL the owner's lists (owner, 2026-12-28; until then the main one alone), as
    they are now, kept in data/watchlist.json. With TradingView as the source: its one list, read
    once a trading day; the kept list if TradingView fails."""
    from tascreen import watchlist
    from tascreen.market import lists

    cfg = settings.watchlist
    if not cfg.enabled or not cfg.id:
        return []
    kept = watchlist.read(store.root)
    if _feed(settings) == "market":
        symbols = watchlist.stocks_of(lists.Lists(store.root, lists.remote_from_environment()).owners())
        if symbols != kept.get("symbols") or kept.get("day") != day.isoformat():
            watchlist.write(store.root, {"id": cfg.id, "name": "", "symbols": symbols, "day": day.isoformat()})
        return symbols
    if kept.get("day") == day.isoformat() and kept.get("id") == cfg.id:
        return list(kept.get("symbols") or [])
    try:
        name, symbols = client.with_session(
            lambda session: watchlist.fetch(session, cfg.id, settings.tradingview.rate_limit_delays))
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("the watchlist was not read: %s", type(exc).__name__)
        if "no such list" in str(exc):       # the owner deleted it in the app: nothing to follow
            return []
        return list(kept.get("symbols") or [])
    watchlist.write(store.root, {"id": cfg.id, "name": name, "symbols": symbols, "day": day.isoformat()})
    return symbols


def _holding_alerts(settings, owner, client, store, view, got, holdings, day, sent, summary) -> None:
    """The watchlist's alerts of one pass, to the owner's private chat: any of its patterns
    crossing a line (not already told to the group), and a move of another move_pct."""
    from datetime import datetime, timezone

    from tascreen import alerts, watchlist
    from tascreen.tv.mcp_client import push_token_file

    cfg, tz = settings.alerts, settings.market.timezone
    mine = {s: p for s, p in got["prices"].items() if s in holdings}
    if not mine:
        return
    told = {**sent.get("live", {}), **sent.get("holding_live", {})}
    found = alerts.live_crossings(view, mine, day, told, min_above_pct=cfg.live_min_above_pct)
    changed = False
    if found:
        at = datetime.now(timezone.utc)
        news = _news(settings, [c["symbol"] for c in found], client)
        owner.send(watchlist.CROSSING_HEAD + "\n" + alerts.live_message(found, at, tz, news), html=True)
        for c in found:
            sent.setdefault("holding_live", {})[c["key"]] = {"at": at.isoformat(timespec="seconds"),
                                                             "price": c["price"], "line": c["line"]}
        summary["holding_alerts"] += len(found)
        changed = True
    moved = sent.setdefault("holding_moves", {})
    moves = watchlist.new_moves(mine, got.get("closes") or {}, moved, settings.watchlist.move_pct)
    if moves:
        owner.send(watchlist.move_message(moves), html=True)
        for m in moves:
            moved.setdefault(m["symbol"], {})[m["side"]] = m["level"]
        summary["holding_alerts"] += len(moves)
        changed = True
    if changed:
        alerts.write_sent(store, day, sent)
        push_token_file(alerts.sent_path(store, day), "watchlist alerts sent")


def _price_alerts(settings, book, wanted, prices, store, day, sent) -> int:
    """The owner's own price alerts that this pass's prices reached (tascreen/price_alerts.py): told
    once each, then taken off the list. Returns how many."""
    from tascreen import alerts, notify, price_alerts
    from tascreen.errors import ProviderError
    from tascreen.tv.mcp_client import push_token_file

    told = sent.setdefault("price_alerts", [])
    reached = [a for a in price_alerts.reached(price_alerts.settled(wanted), prices) if a["id"] not in told]
    bot = notify.tag(notify.owner_from_environment(), "price")
    if not reached or bot is None:
        return 0
    done = []
    for one in reached:
        try:
            bot.send(price_alerts.message(one, prices[one["symbol"]]), html=True)
        except (ProviderError, OSError) as exc:  # the watch goes on; the next pass tries again
            log.warning("a price alert was not sent: %s", type(exc).__name__)
            break
        done.append(one["id"])
        told.append(one["id"])                  # not again even if it could not be taken off the list
        alerts.write_sent(store, day, sent)
    if done:
        push_token_file(alerts.sent_path(store, day), "price alerts sent")
        book.remove(done)
    return len(done)


def _session_move(settings, client, bot, store, day, sent, history, summary) -> None:
    """One index-funds call per pass; on a sharp SPY/QQQ move, the explainer's message
    (tascreen/explain.py move_due). Failures only skip this pass."""
    from datetime import datetime, timezone

    from tascreen import alerts, explain, notify

    cfg = settings.explain
    try:
        indexes = client.with_session(
            lambda session: explain.fetch_indexes(session, settings.tradingview.rate_limit_delays))
    except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
        log.warning("index funds not fetched: %s", type(exc).__name__)
        return
    now = datetime.now(timezone.utc)
    _keep_snapshot(store, now, "session", indexes, [])
    done = sent.setdefault("explain", [])
    reason = explain.move_due(now, indexes, history, done, day_pct=cfg.day_move_pct,
                              hour_pct=cfg.hour_move_pct, max_per_day=cfg.max_per_day,
                              min_gap_minutes=cfg.min_gap_minutes)
    history.append((now, {s.split(":")[-1]: v["close"] for s, v in indexes.items()}))
    del history[:-30]
    if reason is None:
        return
    why = _explain(settings, "session", indexes, [], now)
    notify.tag(bot, "market").send(explain.move_message(indexes, why), html=True)
    notify.tag(bot, "live")
    done.append({"at": now.isoformat(timespec="seconds"), "reason": reason,
                 "moves": explain.moves(indexes, premarket=False)})
    alerts.write_sent(store, day, sent)
    summary["explained_moves"] = summary.get("explained_moves", 0) + 1


_snapshot_pushed: list = [None]          # when the watch last pushed its snapshot (UTC)


def _keep_snapshot(store, now, moment: str, indexes: dict, movers: list, *, push_now: bool = False) -> None:
    """What the watch saw, for a question asked in Telegram (tascreen/ask.py): saved on every
    pass, pushed to the state repository at most every 15 minutes (or at once). Never raises."""
    from tascreen import ask
    from tascreen.tv.mcp_client import push_token_file

    if not indexes:
        return
    try:
        path = store.root / "market" / ask.SNAPSHOT_FILE
        ask.save_snapshot(path, ask.snapshot(now, moment, indexes, movers))
        if push_now or ask.due_push(_snapshot_pushed[0], now):
            push_token_file(path, "market snapshot")
            _snapshot_pushed[0] = now
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("market snapshot not kept: %s", type(exc).__name__)


PREMARKET_LEAD_MINUTES = 135      # live.yml starts at 07:25 New York; the open is 09:30


PREMARKET_RETRY_MINUTES = 5


def premarket_until_open(settings, opens, sleep=None, now=None) -> list[str]:
    """The pre-market slots until the open (tascreen/premarket.py SLOTS), each sent once;
    returns each attempt's status. A failed report is logged and tried again every few
    minutes while its slot lasts (2026-09-29: the 07:30 report was lost to one failure;
    a slot already sent, or over, is a no-op)."""
    import time as clock
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    from tascreen.premarket import SLOTS

    sleep, now = sleep or clock.sleep, now or (lambda: datetime.now(timezone.utc))
    tz = ZoneInfo(settings.market.timezone)
    statuses = []
    while now() < opens - timedelta(minutes=1):
        failed = False
        try:
            code = ci_premarket(settings)
            statuses.append("ok" if code == 0 else f"exit {code}")
            failed = code != 0
        except (ScreenerError, OSError, TimeoutError, ExceptionGroup) as exc:
            log.error("pre-market report failed: %s", exc)            # the private log only
            statuses.append(type(exc).__name__)
            failed = True
        local = now().astimezone(tz)
        starts = [datetime.combine(local.date(), s, tz) for s in SLOTS]
        wake = min([t for t in starts if t > local] + [opens])
        if failed:
            wake = min(wake, local + timedelta(minutes=PREMARKET_RETRY_MINUTES))
        if wake >= opens:
            break
        sleep(max(1.0, (wake - now()).total_seconds() + 5))
    return statuses


DELAY_EVERY_PASSES = 12   # the data delay is measured about hourly (a call each pass spent the daily quota)


def ensure_live(settings, now=None) -> int:
    """GitHub's schedule is not reliable (2026-09-28: nothing fired for two days), so the X
    news loop checks every pass that the live watch (pre-market reports, then the session)
    runs when it should, and starts it if not. One status line."""
    from datetime import datetime, time as clock_time, timedelta, timezone
    from zoneinfo import ZoneInfo

    from tascreen import github
    from tascreen.market_hours import is_trading_day, session_bounds

    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(settings.market.timezone))
    # until ten minutes before the session's own close: on 2026-12-24, a short day (13:00), the
    # watch was started again and again until 15:50 and each run ended at once
    if not settings.alerts.enabled or not is_trading_day(local.date()) or local.time() < clock_time(7, 20) \
            or now >= session_bounds(local.date(), settings.market.timezone)[1] - timedelta(minutes=10):
        print("ensure-live: not needed now")
        return 0
    active = github.active_runs("live.yml")
    if active is None:
        print("ensure-live: unknown (no key or no answer)")
        return 0
    if active:
        print("ensure-live: running")
        return 0
    status = github.dispatch("live.yml", {"continued": ""})
    print(f"ensure-live: started ({status})")
    return 0 if status == 204 else 1


# Minutes after the close (16:15 New York) from which the guard starts the nightly run. With our
# own sources at once: the day's bars are final by then (market/sources.py SETTLED_MINUTES) and the
# live watch has ended, so the evening report is out around midnight in Israel (owner, 2026-12-22).
# With TradingView the 21:40 UTC slot has its chance first (its 50 calls a day come back at 00:00 UTC).
NIGHTLY_FROM = {"market": 15, "auto": 135, "tradingview": 135}
NIGHTLY_UNTIL = (7, 0)    # New York, the next morning: before the live watch (07:20) reads the scan
NIGHTLY_TRIES = 3         # failed runs a night before the guard stops (each one tells the owner)
# After a failed run, the next one waits this long (2026-10-08: the three tries came ten minutes
# apart, all inside one TradingView outage, and the night was lost)
NIGHTLY_GAP = 60          # minutes


def ensure_nightly(settings, now=None) -> int:
    """GitHub's schedule is not reliable (2026-10-06: of the nightly's three times only the
    01:10 UTC one fired, and it failed, so no scan, evening report or setups list that night).
    The X news loop checks every pass, from NIGHTLY_FROM after a session's close until
    NIGHTLY_UNTIL the next morning, that a run of run.yml since the close succeeded, and
    starts one when none did and none is waiting or running. A run with nothing due is a
    no-op (--ci-tick), so a late scheduled run after this one costs nothing. One status line."""
    from datetime import datetime, time as clock_time, timedelta, timezone
    from zoneinfo import ZoneInfo

    from tascreen.market_hours import last_completed_session

    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(settings.market.timezone)
    session = last_completed_session(now, market_tz=settings.market.timezone,
                                     session_close=settings.market.session_close)
    close_h, close_m = (int(part) for part in settings.market.session_close.split(":"))
    closed = datetime.combine(session, clock_time(close_h, close_m), tz)
    until = datetime.combine(session + timedelta(days=1), clock_time(*NIGHTLY_UNTIL), tz)
    if not closed + timedelta(minutes=NIGHTLY_FROM[settings.prices.source]) <= now < until:
        print("ensure-nightly: not needed now")
        return 0
    # a dispatch saves the state only when asked
    return _ensure_run("ensure-nightly", "run.yml", closed, {"save": "true"}, tries=NIGHTLY_TRIES, gap=NIGHTLY_GAP, now=now)


def _ensure_run(name: str, workflow: str, since, inputs: dict, *, tries: int, gap: int, now) -> int:
    """One run of `workflow` since `since` must succeed: started when none did and none is waiting
    or running, `gap` minutes after a failed one and until `tries` failed. One status line."""
    from datetime import datetime, timedelta

    from tascreen import github

    runs = github.runs_since(workflow, since)
    if runs is None:
        print(f"{name}: unknown (no key or no answer)")
        return 0
    if any(r["status"] != "completed" for r in runs):
        print(f"{name}: running")
        return 0
    if any(r["conclusion"] == "success" for r in runs):
        print(f"{name}: done")
        return 0
    failed = sum(r["conclusion"] == "failure" for r in runs)
    if failed >= tries:
        print(f"{name}: gave up ({failed} runs failed)")
        return 0
    ended = [datetime.fromisoformat(r["updated_at"]) for r in runs
             if r["conclusion"] == "failure" and r.get("updated_at")]
    if ended and now - max(ended) < timedelta(minutes=gap):
        print(f"{name}: waiting ({failed} failed, the last {(now - max(ended)).total_seconds() / 60:.0f} min ago)")
        return 0
    status = github.dispatch(workflow, inputs)
    print(f"{name}: started ({status}, {failed} failed before)")
    return 0 if status == 204 else 1


def reports_pass(settings) -> int:
    """`--reports` (the news loop, every pass): what companies reported (tascreen/reports.py). Counts only."""
    import os
    from datetime import datetime, timezone

    from tascreen import notify, reports
    from tascreen.llm import ClaudeCodeLLM
    from tascreen.market import companies, lists
    from tascreen.store import Store

    now = datetime.now(timezone.utc)
    if not reports.hours(now):
        print("reports: not now")
        return 0
    key, bot = (os.environ.get("FINNHUB_API_KEY") or "").strip(), notify.tag(notify.owner_from_environment(), "reports")
    if not key or bot is None:
        print("reports: not configured")
        return 0
    cfg = settings.xnews
    try:
        store = Store(settings.data_dir)
        found = store.latest_universe()
        out = reports.run(now=now, record_path=reports.path(settings.data_dir), finnhub=companies.Finnhub(key),
                          universe=None if found is None else found[1], mine=reports.followed(lists.remote_from_environment()),
                          release=reports.Sec().release, send=lambda text: bot.send(text, html=True),
                          llm_factory=lambda: ClaudeCodeLLM(model=cfg.model, effort=cfg.effort, timeout_s=cfg.timeout_s))
    except Exception as exc:  # noqa: BLE001 - this log is public: the class name only
        log.exception("the companies' reports were not read")
        print(f"reports: failed ({type(exc).__name__})")
        return 1
    print("reports: " + " ".join(f"{k}={v}" for k, v in out.items()))
    return 0


def reports_check() -> int:
    """`--reports-check` (live-study.yml): do the sources of the reports answer from a runner? A big
    company's last quarter is looked for. Counts and error class names only."""
    import os
    from datetime import date, timedelta

    from tascreen import reports
    from tascreen.market.companies import Finnhub

    def tried(what):
        try:
            return what()
        except Exception as exc:  # noqa: BLE001 - told by its class name, and by the status
            return f"{type(exc).__name__}{getattr(exc, 'status', '')}"

    finnhub, sec, today = Finnhub((os.environ.get("FINNHUB_API_KEY") or "").strip()), reports.Sec(), date.today()

    def calendar():
        for back in range(1, 60):            # the last day with results
            if (day := today - timedelta(days=back)).weekday() < 5 and (rows := finnhub.results(day)):
                return {"rows": len(rows), "with_forecast": sum(r["eps_forecast"] is not None for r in rows),
                        "with_revenue": sum(r["revenue"] is not None for r in rows)}
        return "nothing"

    def release():
        found = sec.release("AAPL", today - timedelta(days=100))
        return "not found" if found is None else {"characters": len(found[0])}

    print("reports-check: " + json.dumps({"finnhub": tried(calendar), "sec": tried(release)}))
    return 0


def _reports_ahead(settings, store, target) -> dict:
    """Every evening: the days of the coming reports (for the app, data/reports.json), and a notice
    of the owner's stocks that report before the next evening. Counts only."""
    import os

    from tascreen import notify, reports, setups_list
    from tascreen.market import companies, lists

    key = (os.environ.get("FINNHUB_API_KEY") or "").strip()
    if not key:
        return {"status": "no key"}
    kept = reports.read(store.root / "reports.json")
    if kept.get("day") != target.isoformat():
        kept = {**kept, "day": target.isoformat(), "coming": reports.coming(companies.Finnhub(key), target)}
        reports.write(store.root / "reports.json", kept)
    out = {"status": "saved", "coming": len(kept["coming"])}
    if kept.get("told") == target.isoformat():
        return {**out, "status": "already told"}
    own = {s.split(":")[-1] for one in lists.Lists(store.root, lists.remote_from_environment()).owners() for s in one.get("symbols") or []}
    bots = {e["symbol"].split(":")[-1] for e in setups_list.read(store.root).get("entries") or []}
    soon = reports.soon(kept["coming"], target, own, bots)
    bot = notify.tag(notify.owner_from_environment(), "reports")
    if soon and bot is not None:
        bot.send(reports.ahead_message(target, soon), html=True)
    reports.write(store.root / "reports.json", {**kept, "told": target.isoformat()})
    return {**out, "soon": len(soon)}


def live_study(settings) -> int:
    """What blocks the live alerts (tascreen/live_study.py): the numbers to the owner, counts here."""
    from tascreen import live_study as study
    from tascreen import notify
    from tascreen.store import Store

    report = study.run(settings, _alert_patterns(settings, Store(settings.data_dir)))
    study.save(settings.data_dir, report)
    print("live-study: " + json.dumps(study.public(report)))
    owner = notify.owner_from_environment()
    if owner is not None:
        owner.send(study.message(report), html=True)
    print("live-study: " + ("sent" if owner is not None else "telegram not configured"))
    return 0


def line_study(settings) -> int:
    """What was sent and the breakout-line rule, on the past (tascreen/line_study.py): the numbers to
    the owner, counts here."""
    from tascreen import line_study as study
    from tascreen import notify

    report = study.run(settings)
    study.save(settings.data_dir, report)
    print("line-study: " + json.dumps(study.public(report)))
    owner = notify.tag(notify.owner_from_environment(), "system")
    if owner is not None:
        owner.send(study.message(report), html=True)
    print("line-study: " + ("sent" if owner is not None else "telegram not configured"))
    return 0


def check_keys(settings) -> int:
    """GitHub Actions (run.yml), every night: the owner hears in the app before a key expires
    (tascreen/keys.py). Counts only, no key's name: the log is public."""
    import os

    from tascreen import keys, notify

    owner = notify.owner_from_environment()
    if owner is None:
        print("check-keys: telegram not configured")
        return 0
    path = settings.data_dir / "keys.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    record, counts = keys.check(dict(os.environ), record if isinstance(record, dict) else {}, owner.send)
    path.write_text(json.dumps(record, indent=1), encoding="utf-8")
    print("check-keys: " + " ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


def keep_schedules() -> int:
    """The scheduled workflows turned on again (tascreen/github.py enable). One status line."""
    from tascreen import github

    done = [name for name in github.SCHEDULED if github.enable(name) == 204]
    print(f"keep-schedules: {len(done)} of {len(github.SCHEDULED)} on")
    return 0 if len(done) == len(github.SCHEDULED) else 1


def _explain(settings, moment: str, indexes: dict, movers: list, now) -> str | None:
    """The market explainer's sentences (tascreen/explain.py), or None: off, no Claude here
    (inside Claude Code), or an answer that broke a rule. Never stops a report."""
    from tascreen import explain
    from tascreen.llm import ClaudeCodeLLM

    cfg = settings.explain
    if not cfg.enabled:
        return None
    try:
        llm = ClaudeCodeLLM(model=cfg.model, effort=cfg.effort, timeout_s=cfg.timeout_s)
        news = explain.recent_news(now, hours=cfg.news_hours)
        return explain.explain(llm, moment=moment, indexes=indexes, movers=movers, news=news)
    except (ScreenerError, OSError) as exc:
        log.warning("market explainer: %s", type(exc).__name__)
        return None


def ci_premarket(settings) -> int:
    """The pre-market report (tascreen/premarket.py), once per slot. The public log gets
    one line of counts; the report goes to Telegram."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from tascreen import alerts, notify, premarket
    from tascreen.patterns.rules import load_rules
    from tascreen.store import Store
    from tascreen.web.data import ScanRepository

    cfg, tz = settings.alerts, settings.market.timezone
    bot = notify.tag(notify.from_environment(), "market")
    if bot is None or not cfg.enabled or not cfg.premarket:
        print("premarket: status=" + ("telegram not configured" if bot is None else "off"))
        return 0
    store, now = Store(settings.data_dir), datetime.now(timezone.utc)
    sent = alerts.read_sent(store, now.astimezone(ZoneInfo(tz)).date())   # today's session in New York
    day, slot = premarket.slot_due(now, tz, sent.get("premarket", {}))
    if day is None:
        print(f"premarket: status={slot}")
        return 0
    from tascreen import explain

    async def fetch(session):
        delays = settings.tradingview.rate_limit_delays
        movers = await premarket.fetch_movers(session, settings.universe, delays,
                                              min_pct=cfg.premarket_min_pct, min_volume=cfg.premarket_min_volume)
        try:
            indexes = await explain.fetch_indexes(session, delays)
        except (ScreenerError, OSError, TimeoutError) as exc:
            log.warning("index funds not fetched: %s", type(exc).__name__)
            indexes = {}
        return movers, indexes

    movers, indexes = make_tradingview(settings).with_session(fetch)
    _keep_snapshot(store, now, "pre-market", indexes, movers["up"] + movers["down"], push_now=True)
    crossings = []
    view = ScanRepository(store, load_rules()).current()
    if view is not None and movers["up"]:
        crossings = alerts.live_crossings(view, {m["symbol"]: m["price"] for m in movers["up"]}, day,
                                          sent.get("premarket_crossings", {}),
                                          patterns=_alert_patterns(settings, store), max_above_pct=cfg.max_above_pct)
    why = _explain(settings, "pre-market", indexes, movers["up"] + movers["down"], now) if indexes else None
    bot.send(premarket.message(slot, movers, crossings, cfg.premarket_min_pct,
                               index_line=explain.index_line(indexes, premarket=True), why=why), html=True)
    sent.setdefault("premarket", {})[slot] = now.isoformat(timespec="seconds")
    for c in crossings:
        sent.setdefault("premarket_crossings", {})[c["key"]] = slot
    alerts.write_sent(store, day, sent)
    print(f"premarket: status=sent slot={slot} up={len(movers['up'])} down={len(movers['down'])} "
          f"stale={movers['stale']} crossings={len(crossings)} indexes={len(indexes)} why={why is not None}")
    return 0


def _read_log_json(settings, name: str) -> dict:
    path = settings.log_dir / name
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}


def export_webhook(out: str) -> int:
    from tascreen.web.export import export_webhook as export

    report = export(Path(out))
    print(json.dumps(report))
    return 0


def setup_telegram(settings) -> int:
    import getpass

    from tascreen.notify import Telegram, save_credentials

    print("\nחיבור בוט הטלגרם. הדבק את המפתח (token) שקיבלת מ-BotFather ולחץ Enter.")
    print("המפתח לא יוצג על המסך בזמן ההדבקה, וזה תקין.\n")
    token = getpass.getpass("Token: ").strip()
    bot = Telegram(token)
    try:
        name = bot.bot_name()
    except ScreenerError as exc:
        print(f"\nהמפתח לא עובד: {exc}\n")
        return 1
    print(f"\nהבוט @{name} מחובר. אם עוד לא שלחת לו הודעה בטלגרם, שלח עכשיו (מחכה עד 2 דקות)...")
    hooked = bot.webhook_url()           # Telegram refuses getUpdates while a webhook is set
    if hooked:
        bot.delete_webhook()
    try:
        chat = bot.find_private_chat(wait_s=120)
    finally:
        if hooked:
            bot.set_webhook(hooked)
    if chat is None:
        print("\nלא הגיעה לבוט הודעה. שלח לו הודעה כלשהי בטלגרם והרץ את הפקודה שוב.\n")
        return 1
    bot.chat_id = chat
    bot.send("✅ הבוט של הסורק הטכני מחובר. מכאן יגיעו התראות על העדכונים.")
    path = save_credentials(token, chat)
    print(f"\nנשלחה אליך הודעת בדיקה בטלגרם. הפרטים נשמרו במחשב: {path}")
    print("\nעכשיו שמור ב-GitHub שני סודות (Settings > Secrets and variables > Actions):")
    print("  TELEGRAM_BOT_TOKEN  = אותו מפתח שהדבקת עכשיו")
    print(f"  TELEGRAM_CHAT_ID    = {chat}\n")
    return 0


def telegram_webhook(settings, url: str) -> int:
    """Point the bot at the site's webhook function (run.yml after each deployment), or
    'off' to remove it. Prints no URL parameters and no secret."""
    from tascreen.notify import from_environment

    bot = from_environment()
    if bot is None:
        print("telegram: not configured")
        return 1
    if url == "off":
        bot.delete_webhook()
        print("webhook: removed")
        return 0
    if not url.startswith("https://") or not url.endswith("/"):
        log.error("the webhook must be an https:// address ending in / (Telegram does not "
                  "follow the site's trailing-slash redirect)")
        return 2
    bot.set_webhook(url)
    print("webhook: set")
    return 0


def ci_alert(what: str) -> int:
    """A failure note to the owner's app (owner, 2026-12-09: "when a bot fails, I get a message").
    Never raises: a broken alert must not hide the run's own exit code."""
    import os

    from tascreen.notify import alert_message, owner_from_environment

    bot = owner_from_environment()
    if bot is None:
        print("telegram: not configured")
        return 0
    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/"
                   f"{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    try:
        bot.send(alert_message(what, run_url))
        print("telegram: alert sent")
    except ScreenerError as exc:
        print(f"telegram: {type(exc).__name__}")
    return 0


def ci_notify(settings, status: str) -> int:
    import os

    from tascreen.notify import from_environment, run_message

    bot = from_environment()
    if bot is None:
        print("telegram: not configured")
        return 0
    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/"
                   f"{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    text = run_message(_read_log_json(settings, "ci_summary.json"), status, run_url)
    if not text:
        print("telegram: nothing to report")
        return 0
    try:
        bot.send(text)
        print("telegram: sent")
    except ScreenerError as exc:
        print(f"telegram: {exc}")
    return 0


def _analyst_llm(settings):
    from tascreen.analyst import writer
    from tascreen.llm import ClaudeCodeLLM

    cfg = settings.claude
    return ClaudeCodeLLM(model=cfg.model, effort=writer.EFFORT, timeout_s=cfg.timeout_s)


def analyze(settings, text: str, out: str | None, with_llm: bool, to_telegram: bool) -> int:
    from tascreen import notify
    from tascreen.analyst import find_symbol
    from tascreen.analyst.request import company_name, produce
    from tascreen.store import Store

    store = Store(settings.data_dir)
    symbol = find_symbol(store.bars_dir, text)
    bot = notify.from_environment() if to_telegram else None
    if to_telegram and bot is None:
        log.error("telegram is not set up (run.py --setup-telegram)")
        return 1
    llm = _analyst_llm(settings) if with_llm else None
    if llm is not None:
        print(f"writing the analysis with {llm.name} (a minute or two)...")
    folder = Path(out) if out else settings.log_dir / "analyses"
    done = produce(symbol, store.read_bars(symbol), folder, llm=llm, bot=bot,
                   name=company_name(store.scans_dir, symbol, store.universe_dir))
    analysis, written = done["analysis"], done["written"]
    print(f"\n{symbol}, {analysis.last_day}: {len(analysis.facts)} facts -> {folder / done['stem']}.*")
    if written is None:
        for key, fact in analysis.facts.items():
            print(f"  {key:<24} {fact['value']}{fact['unit']}   {fact['label']}")
    else:
        print(f"{len(written['parts'])} sections kept, {len(written['dropped'])} dropped"
              + (f", left out: {', '.join(written['omitted'])}" if written["omitted"] else "")
              + f" ({written['seconds']}s)")
    if bot is not None:
        print("telegram: sent (chart, text, Pine Script)")
    return 0


def analyze_eval(settings, round_name: str | None, until: str | None = None) -> int:
    """The evaluation set (tascreen/analyst/evaluate.py) -> logs/eval/<round>/, for the
    review agents. Normal terminal only (Claude Code writes the texts); nothing is sent."""
    from tascreen.analyst.evaluate import EVAL_SET, run_eval
    from tascreen.analyst.png import svg_to_png
    from tascreen.store import Store

    folder = settings.log_dir / "eval" / (round_name or datetime_stamp())
    print(f"\nEvaluation set: {len(EVAL_SET)} analyses -> {folder} (about a minute each)\n")
    index = run_eval(Store(settings.data_dir), _analyst_llm(settings), folder, to_png=svg_to_png, until=until)
    failed = [s["symbol"] for s in index["stocks"] if s.get("error")]
    print(f"\ndone: {len(index['stocks']) - len(failed)} analyses"
          + (f", failed: {', '.join(failed)}" if failed else "") + f" -> {folder / 'index.json'}")
    return 1 if failed else 0


def datetime_stamp() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y%m%d-%H%M")


def _newest_bars(settings, store, symbol: str, now=None):
    """One stock's stored bars, with the sessions that ended since. The evening's full analyses
    start while the evening run still holds the night's bars, so the saved ones end a session
    earlier, and every evening's analyses were made without the day itself (found 2026-12-23).
    Kept on the runner only; when the source does not answer, the stored bars stand."""
    from tascreen.bars import BarsJob

    bars = store.read_bars(symbol)
    job = BarsJob(store, settings.bars, settings.market, (0,), **({"now": now} if now else {}))
    if bars is None or bars["timestamp"].iloc[-1].date() >= job.target or _feed(settings) != "market":
        return bars
    try:
        result = make_market(settings).with_session(lambda session: job.update_symbol(session, symbol))
        log.info("%s: %s, to %s", symbol, result.status, result.last_date)
    except Exception as exc:  # noqa: BLE001 - yesterday's bars are better than no answer
        log.warning("%s: not brought up to date (%s)", symbol, type(exc).__name__)
    return store.read_bars(symbol)


def ci_analyze(settings, text: str, archive: str, daily_limit: int, reply_to: str = "",
               quiet_unknown: bool = False) -> int:
    """GitHub Actions (analyst.yml): one requested analysis, answered in the chat it was
    asked in (the owner's private chat or group; anything else: where the bot sends). The
    log is public: this prints one status line; the details go to the private log."""

    from tascreen import notify
    from tascreen.analyst.request import company_name, handle_request
    from tascreen.store import Store

    bot = notify.from_environment()
    if bot is None:
        print("analysis: telegram is not configured")
        return 1
    bot = notify.answering(bot, reply_to)
    store = Store(settings.data_dir)
    try:
        status = handle_request(text, bars_dir=store.bars_dir, archive=Path(archive),
                                read_bars=lambda s: _newest_bars(settings, store, s),
                                bot=bot, make_llm=lambda: _analyst_llm(settings),
                                daily_limit=daily_limit, quiet_unknown=quiet_unknown,
                                name_of=lambda s: company_name(store.scans_dir, s, store.universe_dir))
    except Exception as exc:
        log.exception("the analysis failed")
        print(f"analysis: failed ({type(exc).__name__})")
        return 1
    print(f"analysis: {status}")
    return 0


def ci_ask(settings, question: str, daily_limit: int, reply_to: str = "", message_id: str = "") -> int:
    """GitHub Actions (ask.yml): a market question asked in Telegram, answered as a reply in
    the chat it was asked in (tascreen/ask.py). The log is public: one status line, and
    never the question."""
    import os
    from datetime import datetime, timezone

    from tascreen import ask, explain, github, notify
    from tascreen.llm import ClaudeCodeLLM

    bot = notify.from_environment()
    if bot is None:
        print("ask: telegram is not configured")
        return 1
    bot = notify.answering(bot, reply_to)
    reply = int(message_id) if message_id.strip().isdigit() else None
    cfg, now = settings.explain, datetime.now(timezone.utc)
    try:
        status = ask.handle(
            question, now=now, market_tz=settings.market.timezone,
            send=lambda text: bot.send(text, reply_to=reply),
            make_llm=lambda: ClaudeCodeLLM(model=cfg.model, effort=cfg.effort, timeout_s=cfg.timeout_s),
            snap=ask.read_snapshot(), news=explain.recent_news(now, hours=cfg.news_hours),
            asked_today=ask.runs_today(now, lambda wf, since: github.runs_since(
                wf, since, token=os.environ.get("GITHUB_TOKEN"))),
            daily_limit=daily_limit)
    except Exception as exc:
        log.exception("the market question failed")
        print(f"ask: failed ({type(exc).__name__})")
        return 1
    print(f"ask: {status}")
    return 0


def scan_symbol(settings, symbol: str) -> int:
    from tascreen.patterns.rules import load_rules
    from tascreen.scan import scan_symbol as scan_one
    from tascreen.store import Store

    bars = Store(settings.data_dir).read_bars(symbol)
    if bars is None:
        log.error("no stored bars for %s (run --bars first)", symbol)
        return 1
    rules = load_rules()
    values, found = scan_one(bars, symbol, rules)
    print(f"\n{symbol}: {values['bars']} bars to {values['last_date']}")
    for key in ("close", "rsi14", "sma50", "sma150", "atr_pct", "rel_volume", "pct_from_52w_high"):
        print(f"  {key:<18} {values[key]:.4g}" if values[key] == values[key] else f"  {key:<18} n/a")
    print(f"\n{len(found)} detection(s):")
    for det in found:
        spec = rules.pattern(det.pattern)
        print(f"\n  {spec.name_en} [{det.status}, {det.direction}] "
              f"{det.start.date()} -> {det.end.date()}"
              + (f", breakout {det.breakout_date.date()}" if det.breakout_date is not None else ""))
        for check in det.checks:
            mark = "ok " if check.passed else "NO "
            print(f"     {mark} {check.rule:<26} {check.value!s:<22} {check.threshold!s:<14} {check.origin}")
    print()
    return 0


def _news_source(settings):
    """The news desk's reader (Bluesky's free API; tascreen/bsky.py) and the accounts it reads."""
    from tascreen.bsky import BlueskySource

    if not settings.xnews.accounts:
        raise ConfigError("xnews.accounts is empty")
    return BlueskySource(), list(settings.xnews.accounts)


def x_latest(settings, minutes: int) -> int:
    import os
    import time


    if os.environ.get("GITHUB_ACTIONS"):
        raise ConfigError("--x-latest prints post texts: not in a public Actions log")
    minutes = max(5, min(int(minutes), 360))
    source, accounts = _news_source(settings)
    posts = source.new_posts(accounts, int(time.time()) - minutes * 60)
    for post in posts:
        print(f"[{post.created_at}] @{post.author}: {post.text}\n  {post.url}"
              + (f"\n  picture: {post.photo}" if post.photo else ""))
    print(f"\n{len(posts)} posts in the last {minutes} minutes")
    return 0


def xnews_pass(settings) -> int:
    from datetime import datetime, timezone

    from tascreen import reports, xnews
    from tascreen.llm import ClaudeCodeLLM
    from tascreen.notify import from_environment, owner_from_environment, tag

    cfg = settings.xnews
    if not cfg.enabled:
        print("xnews: disabled in config.yaml")
        return 0
    bot = tag(from_environment(), "news")
    if bot is None:
        raise ConfigError("no Telegram bot: run `run.py --setup-telegram` (or set TELEGRAM_BOT_TOKEN/_CHAT_ID)")
    now, state_path = datetime.now(timezone.utc), settings.data_dir / "xnews" / "state.json"
    if xnews.past_end(until=cfg.until, now=now, state_path=state_path, send=bot.send):
        print(f"xnews: status=ended (after {cfg.until})")
        return 0
    source, accounts = _news_source(settings)
    owner = owner_from_environment()             # when Claude stops reading the news, and when it is back
    summary = xnews.run_once(
        accounts=accounts, source=source,
        llm_factory=lambda: ClaudeCodeLLM(model=cfg.model, effort=cfg.effort, timeout_s=cfg.timeout_s),
        send=lambda text: bot.send(text, html=True),
        send_photo=lambda url, caption: bot.send_photo_url(url, caption, html=True),
        state_path=state_path, now=now,
        min_importance=cfg.min_importance, daily_read_cap=cfg.daily_read_cap,
        weekend_min_importance=cfg.weekend_min_importance,
        llm_daily_cap=max(0, cfg.claude_daily_cap - reports.calls_today(settings.data_dir, now)), llm_min_interval_s=cfg.claude_every_minutes * 60,
        max_per_round=cfg.max_per_round, daily_max=cfg.daily_max,
        holdings=_saved_holdings(settings), send_private=_private_sender(),
        night_hours=(cfg.night_start, cfg.night_end), night_min_importance=cfg.night_min_importance,
        night_max_per_round=cfg.night_max_per_round,
        llm_evening_reserve=cfg.claude_evening_reserve,
        hot_interval_s=cfg.claude_hot_minutes * 60 if cfg.claude_hot_minutes else None, hot_daily_max=cfg.claude_hot_daily,
        tell=owner.send if owner is not None else None)
    if summary["judged"] and getattr(bot, "app", None) is not None:
        try:
            summary["app"] = _app_news(settings, bot.app)
        except Exception as exc:  # noqa: BLE001 - the app never costs a run its work
            log.warning("the app did not get the news: %s", type(exc).__name__)
    print("xnews: " + " ".join(f"{k}={v}" for k, v in summary.items()))
    return 0


def update(settings, limit: int | None, stop_at=None) -> int:
    from tascreen.tv.data import QuotaExhausted, RateLimited

    if _feed(settings) == "market":
        from tascreen.store import Store

        latest = Store(settings.data_dir).latest_universe()
        if latest is None or (_market_today(settings) - latest[0]).days >= settings.prices.universe_days:
            try:
                own_universe(settings)
            except (ScreenerError, OSError, TimeoutError) as exc:      # the saved one goes on
                log.warning("the universe was not refreshed: %s", exc)
        if usable_universe(settings) is None:
            return 1
    elif not settings.universe.refresh:
        if usable_universe(settings) is None:
            return 1
    else:
        try:
            universe(settings)
        except (RateLimited, QuotaExhausted) as exc:
            log.warning("screener rate limited (%s); trying the newest saved universe", exc)
            if usable_universe(settings, max_age_days=settings.universe.max_age_days) is None:
                return 1
    bars_code = bars(settings, limit, stop_at)   # a few failed symbols do not stop the scan
    return max(bars_code, scan(settings))


def _stop_at(max_minutes: float | None):
    from datetime import datetime, timedelta, timezone

    return datetime.now(timezone.utc) + timedelta(minutes=max_minutes) if max_minutes else None


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = load_settings(Path(args.config) if args.config else None)
    setup_logging(settings.log_dir, verbose=args.verbose)
    settings = with_feed(settings)

    commands = (
        (args.app_data, lambda: app_data(settings)),
        (args.ci_list, lambda: ci_list(settings)),
        (args.app_added, lambda: app_added(settings, args.app_added)),
        (args.prices_check, lambda: prices_check(settings)),
        (args.switch_now, lambda: switch_now(settings)),
        (args.refetch_now, lambda: refetch_now(settings)),
        (args.auth_tradingview, lambda: auth_tradingview(settings)),
        (args.tradingview_token_status, lambda: tradingview_token_status(settings)),
        (args.tradingview_diagnose, lambda: tradingview_diagnose(settings)),
        (args.tradingview_probe, lambda: tradingview_probe(args.tradingview_probe)),
        (args.tradingview_tools, lambda: tradingview_tools(settings)),
        (args.tradingview_call, lambda: tradingview_call(settings, args.tradingview_call)),
        (args.discover is not None, lambda: discover(settings, args.discover)),
        (args.universe, lambda: universe(settings)),
        (args.bars, lambda: bars(settings, args.limit, _stop_at(args.max_minutes))),
        (args.update, lambda: update(settings, args.limit, _stop_at(args.max_minutes))),
        (args.check_bars, lambda: check_bars(settings)),
        (args.scan, lambda: scan(settings)),
        (args.scan_symbol, lambda: scan_symbol(settings, args.scan_symbol.strip().upper())),
        (args.outcomes, lambda: outcomes(settings, rebuild=args.rebuild)),
        (args.backtest, lambda: backtest(settings)),
        (args.backfill_outcomes, lambda: backfill_outcomes(settings, args.limit)),
        (args.backfill_needed, lambda: backfill_needed(settings)),
        (args.ci_probe, lambda: ci_probe(settings, args.limit)),
        (args.ci_tick, lambda: ci_tick(settings, args.limit, args.max_minutes)),
        (args.export_webhook, lambda: export_webhook(args.export_webhook)),
        (args.setup_telegram, lambda: setup_telegram(settings)),
        (args.ci_notify, lambda: ci_notify(settings, args.ci_notify)),
        (args.ci_alert, lambda: ci_alert(args.ci_alert)),
        (args.analyze, lambda: analyze(settings, args.analyze, args.out, with_llm=not args.no_llm,
                                       to_telegram=args.telegram)),
        (args.ci_premarket, lambda: ci_premarket(settings)),
        (args.ensure_live, lambda: ensure_live(settings)),
        (args.ensure_nightly, lambda: ensure_nightly(settings)),
        (args.keep_schedules, keep_schedules),
        (args.live_study, lambda: live_study(settings)),
        (args.line_study, lambda: line_study(settings)),
        (args.reports, lambda: reports_pass(settings)),
        (args.reports_check, lambda: reports_check()),
        (args.check_keys, lambda: check_keys(settings)),
        (args.digest, lambda: digest(settings)),
        (args.digest_now, lambda: digest(settings, force=True)),
        (args.earnings_week, lambda: earnings_week(settings)),
        (args.earnings_week_now, lambda: earnings_week(settings, force=True)),
        (args.digest_trial, lambda: digest(settings, trial=True)),
        (args.research_dry, lambda: research_dry(settings)),
        (args.ci_analyze, lambda: ci_analyze(settings, args.ci_analyze, args.archive, args.daily_limit,
                                             args.reply_to, args.quiet_unknown)),
        (args.ci_ask, lambda: ci_ask(settings, args.ci_ask, args.daily_limit, args.reply_to,
                                     args.reply_message)),
        (args.ci_live, lambda: ci_live(settings, args.max_minutes or 345)),
        (args.telegram_webhook, lambda: telegram_webhook(settings, args.telegram_webhook)),
        (args.analyze_eval is not None, lambda: analyze_eval(settings, args.analyze_eval or None, args.until)),
        (args.x_latest is not None, lambda: x_latest(settings, args.x_latest)),
        (args.xnews, lambda: xnews_pass(settings)),
    )
    for requested, command in commands:
        if requested:
            try:
                return command()
            except ScreenerError as exc:
                log.error("%s", exc)
                return 1

    build_parser().print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
