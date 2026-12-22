"""Settings from config.yaml, resolved once and passed around explicitly.

Unknown keys are rejected, at the top level and in every section: a typo in
config.yaml is otherwise a silent bug.
"""
from __future__ import annotations

import os
import re

from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class PathSettings:
    data: str = "data"
    logs: str = "logs"


@dataclass(frozen=True)
class TradingViewSettings:
    url: str = "https://mcp.tradingview.com/mcp"
    # Holds a refresh token, so it lives in the user folder, outside the repo.
    # Deliberately not market-research-pipeline's file: each project registers its
    # own OAuth client, so one project's token refresh never signs the other out.
    token_path: str = "~/.ta-screener/tv_tokens.json"
    callback_host: str = "localhost"
    callback_port: int = 8766
    rate_limit_delays: tuple[float, ...] = (5.0, 15.0, 45.0)

    def __post_init__(self):
        object.__setattr__(self, "rate_limit_delays",
                           tuple(float(d) for d in self.rate_limit_delays))
        if self.callback_host != "localhost":
            # TradingView's CDN blocked the sign-in page when the redirect carried
            # an IP literal (market-research-pipeline, third live sign-in).
            raise ConfigError("tradingview.callback_host must be 'localhost'")


@dataclass(frozen=True)
class MarketSettings:
    timezone: str = "America/New_York"
    # A daily bar counts as a close only after this New York time.
    session_close: str = "16:15"

    def __post_init__(self):
        try:
            hour, minute = (int(p) for p in self.session_close.split(":"))
        except ValueError:
            raise ConfigError(f"market.session_close must be HH:MM, got '{self.session_close}'") from None
        if not (0 <= hour < 24 and 0 <= minute < 60):
            raise ConfigError(f"market.session_close out of range: '{self.session_close}'")


@dataclass(frozen=True)
class UniverseSettings:
    market: str = "america"
    min_market_cap: float = 1e9
    # Starting market-cap bands (USD). Each call returns at most `row_cap` rows and
    # there is no offset, so each band must hold fewer; a band that holds more is
    # split in two automatically. The last band is open-ended.
    band_edges: tuple[float, ...] = (1e9, 1.5e9, 2e9, 3e9, 5e9, 1e10, 3e10, 1e11)
    # The tool caps rows at 1000, but the MCP server also refuses results over
    # 1,000,000 bytes, which live came to roughly 430 default rows. A band whose
    # answer is too big is split as well, so this only avoids wasted calls.
    row_cap: int = 400
    # Symbol prefixes (exchanges) dropped after the fetch; the screener cannot
    # filter on them. Its $1B "stock" results include OTC listings.
    drop_exchanges: tuple[str, ...] = ("OTC",)
    # `subtype` values dropped after the fetch. Live subtypes above $1B were
    # "common" and "preferred"; a preferred issue carries its parent's market cap
    # and trades like a bond, so chart patterns on it mean little.
    drop_subtypes: tuple[str, ...] = ("preferred",)
    # When the screener is rate limited, `--update` may go on with the newest saved
    # universe if it is at most this many days old.
    max_age_days: float = 7
    # A stock is followed only while its 10-day average volume (shares a day, the
    # screener's `average_volume_10d_calc`) is at least this; 0 = no floor (owner,
    # 2026-10-05: "relatively large volume, not a few tens of thousands"). Applied when
    # the universe is read, so a saved one obeys it too.
    min_avg_volume: float = 0.0
    # Foreign companies traded as depositary receipts (type "dr": TSM, ASML, ARM, ...), fetched
    # by a query of their own (owner, 2026-10-06); off keeps the "stock" query alone.
    depositary_receipts: bool = False
    # Refresh the universe from TradingView's screener (one call per band). Since about
    # 2026-11-18 the screener offers no fundamentals (market cap, sector, industry: "no usable
    # filters left") and the account has 50 calls a day; off, `--update` keeps the newest
    # saved universe whatever its age, and spends no call on it.
    refresh: bool = True
    # The exchanges the bot picks stocks from for the owner (owner, 2026-11-24: "only Nasdaq"):
    # the evening research, the opportunities, the setups list and the live watch; empty: all.
    # The universe keeps every exchange for the market's breadth and the industries.
    pick_exchanges: tuple[str, ...] = ()

    def __post_init__(self):
        # PyYAML (YAML 1.1) reads `1.0e9` without a sign as a *string*; sent as the
        # filter floor, the screener silently ignored it (live: 11803 rows instead
        # of ~4000). Every number here is converted explicitly.
        object.__setattr__(self, "min_market_cap", float(self.min_market_cap))
        object.__setattr__(self, "max_age_days", float(self.max_age_days))
        object.__setattr__(self, "min_avg_volume", float(self.min_avg_volume))
        object.__setattr__(self, "row_cap", int(self.row_cap))
        object.__setattr__(self, "band_edges", tuple(float(e) for e in self.band_edges))
        object.__setattr__(self, "drop_exchanges", tuple(self.drop_exchanges))
        object.__setattr__(self, "drop_subtypes", tuple(self.drop_subtypes))
        object.__setattr__(self, "pick_exchanges", tuple(str(e).strip().upper() for e in self.pick_exchanges))
        edges = self.band_edges
        if not edges or edges[0] != float(self.min_market_cap):
            raise ConfigError("universe.band_edges must start at universe.min_market_cap")
        if any(b <= a for a, b in zip(edges, edges[1:])):
            raise ConfigError("universe.band_edges must be strictly increasing")
        if not 1 <= self.row_cap <= 1000:
            raise ConfigError("universe.row_cap must be 1..1000 (the screener's cap)")
        if not 0 <= self.min_avg_volume <= 1e8:
            raise ConfigError("universe.min_avg_volume must be 0..100,000,000 shares a day")


@dataclass(frozen=True)
class BarsSettings:
    # Daily bars fetched for a symbol seen for the first time (~2.4 years:
    # enough for the 150-day average, the EMA200 cross-check, and patterns that
    # take up to a year).
    history: int = 600
    # Bars re-fetched on top of what is stored; they must match what is stored,
    # or the whole history is fetched again (a split changes every past price).
    overlap: int = 5
    overlap_tolerance_pct: float = 0.05
    # A new MCP session every this many symbols (access tokens last 900 s).
    session_batch: int = 100
    # Calls in flight at once inside a session, and a pause after each call.
    concurrency: int = 1
    min_interval_s: float = 0.0
    # The new session's bar from batch rows, 50 symbols a call (tascreen/bars.py): the
    # account's daily tool-call quota (2026-10-19, about 1000) cannot pay a call a symbol.
    batch: bool = True
    # TradingView's calls a day (50 since 2026-11-18, tv/data.py; owner, 2026-11-20: stay on
    # 50 and do less). batch_gaps: the batch also brings the newest bar to a symbol more than
    # one session behind; the sessions between stay a hole until a repair call fills it.
    # max_calls: get-ohlcv calls a run for the symbols the batch cannot bring (new ones, a
    # split), at most (0: no cap); the rest are "held" for a later run, which does not leave
    # the update incomplete. repair_calls: get-ohlcv calls a run that fill the holes, the
    # stocks the bot follows closely first. batch_checks: get-ohlcv calls that check the
    # batch rows each night.
    batch_gaps: bool = False
    max_calls: int = 0
    repair_calls: int = 0
    batch_checks: int = 3
    # On a day without a session (the weekend), when no update is due, the calls a day are
    # free: this many fill holes instead (0: none).
    idle_repair_calls: int = 0

    def __post_init__(self):
        for name in ("history", "overlap", "session_batch", "concurrency", "max_calls", "repair_calls",
                     "batch_checks", "idle_repair_calls"):
            object.__setattr__(self, name, int(getattr(self, name)))
        for name in ("overlap_tolerance_pct", "min_interval_s"):
            object.__setattr__(self, name, float(getattr(self, name)))
        if self.history < 250 or self.history > 5000:
            raise ConfigError("bars.history must be 250..5000 (get-ohlcv's cap is 5000)")
        if self.overlap < 2:
            raise ConfigError("bars.overlap must be at least 2")
        if self.session_batch < 1 or self.concurrency < 1:
            raise ConfigError("bars.session_batch and bars.concurrency must be >= 1")
        if min(self.max_calls, self.repair_calls, self.idle_repair_calls) < 0 or self.batch_checks < 1:
            raise ConfigError("bars.max_calls and bars.repair_calls must be >= 0, bars.batch_checks >= 1")




@dataclass(frozen=True)
class LiveSettings:
    # The session's breakout watch (run.py --ci-live) keeps going this long after the
    # close, because quotes are delayed.
    after_close_minutes: float = 20.0

    def __post_init__(self):
        object.__setattr__(self, "after_close_minutes", float(self.after_close_minutes))
        if not 0 <= self.after_close_minutes <= 120:
            raise ConfigError("live.after_close_minutes must be 0..120")


@dataclass(frozen=True)
class ClaudeSettings:
    # Claude Code for the chart analyst (the owner's subscription; `claude -p` must run
    # from a normal terminal or a workflow, not from inside Claude Code).
    model: str = "sonnet"
    timeout_s: int = 600

    def __post_init__(self):
        object.__setattr__(self, "timeout_s", int(self.timeout_s))
        if self.timeout_s < 30:
            raise ConfigError("claude.timeout_s must be at least 30")


@dataclass(frozen=True)
class OutcomesSettings:
    # What happened after each breakout (tascreen/outcomes.py): tracked this many
    # sessions, then "no decision" (expired).
    max_sessions: int = 60
    # The scorecard shows percentages only for patterns with at least this many
    # decided breakouts; below it, counts only.
    min_cases: int = 20
    # run.py --backfill-outcomes: the detector run on past bars, cut at every
    # `backfill_step`-th session (1 = exactly what daily scans would have seen), from
    # the first session with `backfill_min_bars` of history, in this many processes.
    backfill_step: int = 1
    backfill_min_bars: int = 150
    backfill_workers: int = 4

    def __post_init__(self):
        for name in ("max_sessions", "min_cases", "backfill_step", "backfill_min_bars",
                     "backfill_workers"):
            object.__setattr__(self, name, int(getattr(self, name)))
        if not 5 <= self.max_sessions <= 250:
            raise ConfigError("outcomes.max_sessions must be 5..250")
        if not 1 <= self.min_cases <= 1000:
            raise ConfigError("outcomes.min_cases must be 1..1000")
        if not 1 <= self.backfill_step <= 20:
            raise ConfigError("outcomes.backfill_step must be 1..20")
        if not 60 <= self.backfill_min_bars <= 500:
            raise ConfigError("outcomes.backfill_min_bars must be 60..500")
        if not 1 <= self.backfill_workers <= 32:
            raise ConfigError("outcomes.backfill_workers must be 1..32")


@dataclass(frozen=True)
class AlertsSettings:
    # Telegram alerts on bullish chart-pattern breakouts (tascreen/alerts.py; owner's
    # request 2026-09-24): an evening report after the close, and crossings during the
    # session (run.py --ci-live).
    enabled: bool = True
    verge_pct: float = 2.0             # "on the verge": the close this far below the breakout line
    watch_pct: float = 5.0             # watched in the session: the line this far above the close
    top_analyses: int = 3              # full analyses (analyst.yml) for the strongest breakouts
    live_interval_minutes: float = 5.0
    # stocks farther than verge_pct from their line need a bigger move to cross it: they
    # are priced every `far_every`-th pass only (fewer calls; TradingView slows down)
    far_every: int = 3
    live_max_symbols: int = 120        # get-ohlcv calls per pass, at most
    # Fewer, more meaningful and varied breakouts (owner, 2026-09-28): only patterns whose
    # past bullish breakouts in our ledger reached the target at least `min_success_pct`
    # of the time; in the session, the price at least `live_min_above_pct` above the line,
    # and at most `live_per_pattern` alerts of one pattern a session
    min_success_pct: float = 35.0
    # Patterns the group never hears about (owner, 2026-12-22, after the review): their stocks did
    # worse than the average stock afterwards. The scan and the ledger go on following them.
    skip_patterns: tuple[str, ...] = ()
    live_min_above_pct: float = 0.5
    live_per_pattern: int = 2
    # Big moves before the open (tascreen/premarket.py; owner, 2026-09-28): 07:30, 08:30
    # and 09:15 New York time, the universe's stocks moving at least this much on real volume
    premarket: bool = True
    premarket_min_pct: float = 4.0
    premarket_min_volume: float = 300000.0
    # What became of the stocks the group was sent (tascreen/followup.py; owner, 2026-12-22): the
    # ones that reached their exit or target, every evening, and a week's summary against the index
    followup: bool = True

    def __post_init__(self):
        for name in ("verge_pct", "watch_pct", "live_interval_minutes", "premarket_min_pct",
                     "premarket_min_volume", "min_success_pct", "live_min_above_pct"):
            object.__setattr__(self, name, float(getattr(self, name)))
        for name in ("top_analyses", "live_max_symbols", "far_every", "live_per_pattern"):
            object.__setattr__(self, name, int(getattr(self, name)))
        object.__setattr__(self, "skip_patterns", tuple(self.skip_patterns or ()))
        if not 1 <= self.far_every <= 6:
            raise ConfigError("alerts.far_every must be 1..6")
        if not 0 < self.verge_pct <= 10:
            raise ConfigError("alerts.verge_pct must be above 0 and at most 10")
        if not self.verge_pct <= self.watch_pct <= 20:
            raise ConfigError("alerts.watch_pct must be verge_pct..20")
        if not 0 <= self.top_analyses <= 5:
            raise ConfigError("alerts.top_analyses must be 0..5 (they use the daily analyses)")
        if not 5 <= self.live_interval_minutes <= 60:
            raise ConfigError("alerts.live_interval_minutes must be 5..60")
        if not 1 <= self.live_max_symbols <= 300:
            raise ConfigError("alerts.live_max_symbols must be 1..300")
        if not 1 <= self.premarket_min_pct <= 50:
            raise ConfigError("alerts.premarket_min_pct must be 1..50")
        if self.premarket_min_volume < 0:
            raise ConfigError("alerts.premarket_min_volume must be 0 or more")
        if not 0 <= self.min_success_pct <= 90:
            raise ConfigError("alerts.min_success_pct must be 0..90")
        if not 0 <= self.live_min_above_pct <= 5:
            raise ConfigError("alerts.live_min_above_pct must be 0..5")
        if not 1 <= self.live_per_pattern <= 20:
            raise ConfigError("alerts.live_per_pattern must be 1..20")


@dataclass(frozen=True)
class XNewsSettings:
    # Breaking Wall Street news from X accounts the owner chose (tascreen/xnews.py;
    # owner's request 2026-09-27): Claude picks what matters, the bot sends a Hebrew summary.
    enabled: bool = True
    until: str = ""                    # the last day (YYYY-MM-DD): after it one notice, then silence; "": no end
    accounts: tuple = ()
    # where the posts come from (owner, 2026-12-22): "bluesky" (free, tascreen/bsky.py; twitterapi.io,
    # the X reader, shut down for good on 2026-12-19) or "x" (a twitterapi.io-shaped paid reader)
    source: str = "bluesky"
    bluesky_accounts: tuple = ()
    min_importance: int = 3            # 1-5; 3 = a useful Wall Street update (owner, 2026-09-28)
    weekend_min_importance: int = 4    # Saturday and Sunday: only the dramatic, and what matters for the week
    daily_read_cap: int = 2000         # posts read a day, at most (the reader is paid per post)
    with_replies: bool = False
    # Claude is shared with the chart analyses: the posts are read every
    # run, but judged together at most every `claude_every_minutes`, `claude_daily_cap` a day
    claude_daily_cap: int = 45
    claude_every_minutes: int = 30
    # few, hand-picked stories (owner, 2026-09-28): at most `max_per_round` a round, and
    # `daily_max` regular ones a day spread over the news hours (a 5 always goes)
    max_per_round: int = 2
    daily_max: int = 12
    low_balance_usd: float = 2.0       # a weekly look at the reader's balance; warn below this (0: off)
    # a company's results above this market cap get the X picture of the breakdown and the
    # stock's move (owner, 2026-10-28); 0: off. Pictures from these accounts are offered first.
    earnings_min_cap_usd: float = 3.0e11
    earnings_image_accounts: tuple = ()
    # fewer messages at night (owner, 2026-11-14): between night_start and night_end, Israel
    # time, only stories rated night_min_importance go out, at most night_max_per_round a
    # round; the rest wait for the morning digest
    night_start: str = "22:00"
    night_end: str = "07:00"
    night_min_importance: int = 5
    night_max_per_round: int = 1
    # owner, 2026-11-03: calls kept for after the close (the evening's earnings), and the
    # investor call's summary this many minutes after a report's story (0: none)
    claude_evening_reserve: int = 15
    call_summary_after_minutes: int = 120
    model: str = "sonnet"
    effort: str = "low"
    timeout_s: int = 300

    def __post_init__(self):
        from datetime import date

        from .xnews import account_name

        object.__setattr__(self, "until", str(self.until or "").strip())
        try:
            if self.until:
                date.fromisoformat(self.until)
        except ValueError:
            raise ConfigError(f"xnews.until must be a YYYY-MM-DD date or empty, got '{self.until}'") from None
        raw = self.accounts or ()
        if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
            raise ConfigError("xnews.accounts must be a list of X account names")
        try:
            names = tuple(dict.fromkeys(account_name(a) for a in raw))
        except Exception as exc:
            raise ConfigError(f"xnews.accounts: {exc}") from None
        object.__setattr__(self, "accounts", names)
        from .bsky import handle_name

        if self.source not in ("bluesky", "x"):
            raise ConfigError(f"xnews.source must be bluesky or x, got '{self.source}'")
        raw = self.bluesky_accounts or ()
        if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
            raise ConfigError("xnews.bluesky_accounts must be a list of Bluesky handles")
        object.__setattr__(self, "bluesky_accounts", tuple(dict.fromkeys(handle_name(a) for a in raw)))
        for name in ("claude_evening_reserve", "call_summary_after_minutes"):
            object.__setattr__(self, name, int(getattr(self, name)))
        if not (0 <= self.claude_evening_reserve < self.claude_daily_cap and 0 <= self.call_summary_after_minutes <= 600):
            raise ConfigError("xnews: claude_evening_reserve 0..claude_daily_cap, call_summary_after_minutes 0..600")
        for name in ("min_importance", "weekend_min_importance", "daily_read_cap", "timeout_s", "claude_daily_cap",
                     "claude_every_minutes", "max_per_round", "daily_max"):
            object.__setattr__(self, name, int(getattr(self, name)))
        if not 1 <= self.min_importance <= 5:
            raise ConfigError("xnews.min_importance must be 1..5")
        if not 1 <= self.weekend_min_importance <= 5:
            raise ConfigError("xnews.weekend_min_importance must be 1..5")
        if not 20 <= self.daily_read_cap <= 50000:
            raise ConfigError("xnews.daily_read_cap must be 20..50000")
        if self.effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ConfigError("xnews.effort must be low, medium, high, xhigh or max")
        if self.timeout_s < 30:
            raise ConfigError("xnews.timeout_s must be at least 30")
        if not 1 <= self.claude_daily_cap <= 200:
            raise ConfigError("xnews.claude_daily_cap must be 1..200")
        if not 10 <= self.claude_every_minutes <= 180:
            raise ConfigError("xnews.claude_every_minutes must be 10..180")
        if not 1 <= self.max_per_round <= 10:
            raise ConfigError("xnews.max_per_round must be 1..10")
        if not 1 <= self.daily_max <= 100:
            raise ConfigError("xnews.daily_max must be 1..100")
        object.__setattr__(self, "low_balance_usd", float(self.low_balance_usd))
        if not 0 <= self.low_balance_usd <= 100:
            raise ConfigError("xnews.low_balance_usd must be 0..100")
        for name in ("night_start", "night_end"):
            value = str(getattr(self, name))
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
                raise ConfigError(f"xnews.{name} must be HH:MM, got '{value}'")
            object.__setattr__(self, name, value)
        for name in ("night_min_importance", "night_max_per_round"):
            object.__setattr__(self, name, int(getattr(self, name)))
        if not 1 <= self.night_min_importance <= 5:
            raise ConfigError("xnews.night_min_importance must be 1..5")
        if not 1 <= self.night_max_per_round <= 10:
            raise ConfigError("xnews.night_max_per_round must be 1..10")
        object.__setattr__(self, "earnings_min_cap_usd", float(self.earnings_min_cap_usd))
        if self.earnings_min_cap_usd < 0:
            raise ConfigError("xnews.earnings_min_cap_usd must be 0 (off) or a market cap in USD")
        raw = self.earnings_image_accounts or ()
        if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
            raise ConfigError("xnews.earnings_image_accounts must be a list of X account names")
        try:
            object.__setattr__(self, "earnings_image_accounts", tuple(account_name(a) for a in raw))
        except Exception as exc:
            raise ConfigError(f"xnews.earnings_image_accounts: {exc}") from None


@dataclass(frozen=True)
class ExplainSettings:
    # Why the market moves (tascreen/explain.py; owner, 2026-09-28): in the pre-market
    # reports, and when SPY or QQQ moves sharply in the session. Claude, the owner's
    # subscription; at most 3 pre-market + `max_per_day` session calls a day.
    enabled: bool = True
    news_hours: float = 3.0
    day_move_pct: float = 1.0
    hour_move_pct: float = 0.7
    max_per_day: int = 3
    min_gap_minutes: float = 45.0
    model: str = "sonnet"
    effort: str = "low"
    timeout_s: int = 300

    def __post_init__(self):
        for name in ("news_hours", "day_move_pct", "hour_move_pct", "min_gap_minutes"):
            object.__setattr__(self, name, float(getattr(self, name)))
        for name in ("max_per_day", "timeout_s"):
            object.__setattr__(self, name, int(getattr(self, name)))
        if not 0.5 <= self.news_hours <= 12:
            raise ConfigError("explain.news_hours must be 0.5..12")
        if not 0.3 <= self.hour_move_pct <= self.day_move_pct <= 10:
            raise ConfigError("explain: need 0.3 <= hour_move_pct <= day_move_pct <= 10")
        if not 0 <= self.max_per_day <= 10:
            raise ConfigError("explain.max_per_day must be 0..10")
        if self.effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ConfigError("explain.effort must be low, medium, high, xhigh or max")


@dataclass(frozen=True)
class ResearchSettings:
    # The breakout research team (tascreen/research.py; owner, 2026-09-28): the evening
    # report brings only the best setups. Four Claude calls an evening, one a week.
    enabled: bool = True
    shortlist: int = 8
    max_picks: int = 3
    min_picks: int = 0                 # fewer from the chief: the best-scored rest fills in
    recent_days: int = 1               # breakouts of this many sessions that still hold
    model: str = "sonnet"
    effort: str = "high"
    timeout_s: int = 900

    def __post_init__(self):
        for name in ("shortlist", "max_picks", "min_picks", "recent_days", "timeout_s"):
            object.__setattr__(self, name, int(getattr(self, name)))
        if not 1 <= self.max_picks <= self.shortlist <= 25:
            raise ConfigError("research: need 1 <= max_picks <= shortlist <= 25")
        if not 0 <= self.min_picks <= self.max_picks:
            raise ConfigError("research.min_picks must be 0..max_picks")
        if not 1 <= self.recent_days <= 5:
            raise ConfigError("research.recent_days must be 1..5")
        if self.effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ConfigError("research.effort must be low, medium, high, xhigh or max")
        if self.timeout_s < 60:
            raise ConfigError("research.timeout_s must be at least 60")


@dataclass(frozen=True)
class WatchlistSettings:
    # The owner's own TradingView watchlist, followed closely, alerts to the private chat
    # (tascreen/watchlist.py; owner, 2026-09-30). Only its opaque id is here: the symbols
    # stay in the private state repo.
    enabled: bool = True
    id: str = ""
    move_pct: float = 4.0

    def __post_init__(self):
        object.__setattr__(self, "id", str(self.id or "").strip())
        object.__setattr__(self, "move_pct", float(self.move_pct))
        if self.id and not self.id.isdigit():
            raise ConfigError("watchlist.id must be the watchlist's number")
        if not 1 <= self.move_pct <= 20:
            raise ConfigError("watchlist.move_pct must be 1..20")


@dataclass(frozen=True)
class SetupsListSettings:
    # The bot's own TradingView watchlist, refreshed every evening: the owner's setups only
    # (tascreen/setups_list.py; owner, 2026-10-02 and 2026-10-05). Only its opaque id is here.
    enabled: bool = True
    id: str = ""
    max_size: int = 40
    min_bounce_volume: float = 1.15  # a hold's bounce: at least this x the 50-day average volume
    min_breakout_volume: float = 1.5  # a fresh breakout: at least this x (the analysis' "high")
    entry_sessions: int = 2          # a hold or breakout decided this many sessions ago or less
    keep_sessions: int = 10          # an entry leaves this many sessions after its setup, unless renewed
    exclude_patterns: tuple[str, ...] = ("rising_wedge", "falling_wedge")   # "without wedges"
    workers: int = 4                 # processes for the analyst over every stock
    min_size: int = 10               # at least this many (owner, 2026-10-06), filled when short:
    fill_bounce_volume: float = 0.85  # ...a bounce on volume that is not weak (the analysis' word)
    fill_sessions: int = 5           # ...decided up to this many sessions ago
    pool_size: int = 30              # next-best candidates kept for the open's refill
    open_after_minutes: int = 15     # the open's review, this long after the open (live watch)
    owner_lists: bool = True         # the owner's own TradingView lists scanned too (2026-10-06)
    coach: bool = True               # the setups coach every evening (tascreen/setups_coach.py)
    # owner, 2026-10-06, after the study (tascreen/setups_study.py):
    ma20_bounce_volume: float = 1.5  # a 20-day bounce only on high volume
    ma20_needs_strong: bool = False  # a first hold of the 20-day is enough
    weak_market_pct: float = 40.0    # under this share above their 150-day: only 150-day holds go in
    study_days: int = 7              # the history study (setups_study.py) is rebuilt this often
    list_exchanges: tuple[str, ...] = ("NASDAQ", "NYSE", "AMEX")   # ...their US-listed stocks and funds

    def __post_init__(self):
        object.__setattr__(self, "id", str(self.id or "").strip())
        for name in ("max_size", "entry_sessions", "keep_sessions", "workers", "min_size", "fill_sessions",
                     "pool_size", "open_after_minutes", "study_days"):
            object.__setattr__(self, name, int(getattr(self, name)))
        for name in ("min_bounce_volume", "min_breakout_volume", "fill_bounce_volume", "ma20_bounce_volume",
                     "weak_market_pct"):
            object.__setattr__(self, name, float(getattr(self, name)))
        object.__setattr__(self, "exclude_patterns", tuple(self.exclude_patterns))
        object.__setattr__(self, "list_exchanges", tuple(self.list_exchanges))
        if self.id and not self.id.isdigit():
            raise ConfigError("setups_list.id must be the watchlist's number")
        if not 1 <= self.max_size <= 200:
            raise ConfigError("setups_list.max_size must be 1..200")
        if not (0.5 <= self.min_bounce_volume <= 5 and 0.5 <= self.min_breakout_volume <= 5):
            raise ConfigError("setups_list: the volume floors must be 0.5..5 (x the average)")
        if not (0 <= self.entry_sessions <= 5 and 1 <= self.keep_sessions <= 60):
            raise ConfigError("setups_list: entry_sessions 0..5, keep_sessions 1..60")
        if not 1 <= self.workers <= 16:
            raise ConfigError("setups_list.workers must be 1..16")
        if not (0 <= self.min_size <= self.max_size and self.entry_sessions <= self.fill_sessions <= 10):
            raise ConfigError("setups_list: min_size 0..max_size, fill_sessions entry_sessions..10")
        if not 0.5 <= self.fill_bounce_volume <= self.min_bounce_volume:
            raise ConfigError("setups_list.fill_bounce_volume must be 0.5..min_bounce_volume")
        if not (0.5 <= self.ma20_bounce_volume <= 5 and 0 <= self.weak_market_pct <= 100):
            raise ConfigError("setups_list: ma20_bounce_volume 0.5..5, weak_market_pct 0..100")
        if not (0 <= self.pool_size <= 100 and 0 <= self.open_after_minutes <= 120):
            raise ConfigError("setups_list: pool_size 0..100, open_after_minutes 0..120")



@dataclass(frozen=True)
class FlowSettings:
    # Where the money flows (tascreen/flow.py; owner, 2026-10-28: "stocks fitted to where the
    # money flows and where sentiment goes; an uptrend, not a long sideways drift"). The owner
    # chose a strict filter: only stocks that pass go to the setups list, the evening research
    # and the live watch; the map goes to the group once a week (after the week's last close).
    enabled: bool = True
    filter: bool = True              # off: the map only, nothing is filtered
    benchmark: str = "AMEX:SPY"      # the market they are measured against (its bars kept nightly)
    rs_min: float = 80.0             # relative strength rating 1..99: above this share of the stocks
    steady_r2: float = 0.6           # the last `steady_sessions` closes fit a rising line this well
    steady_sessions: int = 126       # about six months
    ud_min: float = 1.0              # volume on up days over volume on down days, last `ud_sessions`
    ud_sessions: int = 50
    near_high_pct: float = 25.0      # trend template: within this % of the 52-week high
    above_low_pct: float = 30.0      # ...and at least this % above the 52-week low
    group_top_share: float = 0.4     # leading groups: this top share of the industries (sectors)
    industry_min_members: int = 5    # a smaller industry is judged by its sector
    weekly_top: int = 8              # stocks named in the weekly map
    # Opportunities (tascreen/opportunities.py; owner, 2026-11-04: "stocks that are not stretched,
    # the ones that make the opportunity; send more"): passing stocks back on a rising average,
    # to the group every evening and into the bot's TradingView list.
    opportunities: bool = True
    opp_max_over_50_atr: float = 3.0     # never further over the 50-day (the analyst's stretch_atr)
    opp_max_over_20_atr: float = 1.5     # standing on the 20-day: at most this far over it
    opp_touch_atr: float = 0.5           # a low came this close to the average...
    opp_touch_sessions: int = 3          # ...in the last this many sessions
    opp_rise_sessions: int = 5           # rising: above its value this many sessions back
    opp_max_risk_pct: float = 8.0        # the exit at most this far under the close
    opp_per_night: int = 8               # new ones a night (an album holds ten)
    # Owner, 2026-11-18: "more stocks each time, and more popular ones": a stock worth at least
    # this much (USD) comes first among the opportunities, and counts as passing for the list (and
    # in the wide gate) when it is in the uptrend template, without the other checks (0: none).
    popular_min_cap: float = 5.0e10
    opp_per_industry: int = 2
    opp_repeat_sessions: int = 10        # one sent is not sent again for this many sessions
    # Which stocks the filter lets through. "strict": the whole filter (and, for the list, the
    # popular ones). "wide" (owner, 2026-11-24: "send more setups"; the strict filter left one
    # candidate a night in a weak market): also a stock in the uptrend template, or rated at
    # least rs_min, without the other checks.
    gate: str = "strict"
    # The opportunities' own gate (owner, 2026-12-22, after the review: a few, the whole filter
    # only): "strict", nothing but the passing stocks, or "wide".
    opp_gate: str = "strict"

    def __post_init__(self):
        object.__setattr__(self, "benchmark", str(self.benchmark).strip())
        for name in ("gate", "opp_gate"):
            if getattr(self, name) not in ("strict", "wide"):
                raise ConfigError(f'flow.{name} must be "strict" or "wide"')
        for name in ("rs_min", "steady_r2", "ud_min", "near_high_pct", "above_low_pct", "group_top_share",
                     "opp_max_over_50_atr", "opp_max_over_20_atr", "opp_touch_atr", "opp_max_risk_pct",
                     "popular_min_cap"):
            object.__setattr__(self, name, float(getattr(self, name)))
        if self.popular_min_cap < 0:
            raise ConfigError("flow: popular_min_cap >= 0")
        for name in ("steady_sessions", "ud_sessions", "industry_min_members", "weekly_top", "opp_touch_sessions",
                     "opp_rise_sessions", "opp_per_night", "opp_per_industry", "opp_repeat_sessions"):
            object.__setattr__(self, name, int(getattr(self, name)))
        if not (0 < self.opp_max_over_20_atr <= self.opp_max_over_50_atr <= 10 and 0 <= self.opp_touch_atr <= 2
                and 0 < self.opp_max_risk_pct <= 50):
            raise ConfigError("flow: 0 < opp_max_over_20_atr <= opp_max_over_50_atr <= 10, opp_touch_atr 0..2, "
                              "opp_max_risk_pct 0..50")
        if not (1 <= self.opp_touch_sessions <= 10 and 1 <= self.opp_rise_sessions <= 20
                and 1 <= self.opp_per_night <= 20 and 1 <= self.opp_per_industry <= 10
                and 0 <= self.opp_repeat_sessions <= 60):
            raise ConfigError("flow: opp_touch_sessions 1..10, opp_rise_sessions 1..20, opp_per_night 1..20, "
                              "opp_per_industry 1..10, opp_repeat_sessions 0..60")
        if not (1 <= self.rs_min <= 99 and 0 <= self.steady_r2 < 1 and 0 < self.ud_min <= 5):
            raise ConfigError("flow: rs_min 1..99, steady_r2 0..1, ud_min 0..5")
        if not (60 <= self.steady_sessions <= 252 and 20 <= self.ud_sessions <= 120):
            raise ConfigError("flow: steady_sessions 60..252, ud_sessions 20..120")
        if not (0 < self.group_top_share <= 1 and 2 <= self.industry_min_members <= 30 and 1 <= self.weekly_top <= 20):
            raise ConfigError("flow: group_top_share 0..1, industry_min_members 2..30, weekly_top 1..20")
        if ":" not in self.benchmark:
            raise ConfigError("flow.benchmark must be EXCHANGE:TICKER")

@dataclass(frozen=True)
class PricesSettings:
    """Where prices, headlines and lists come from (tascreen/market/)."""
    # "tradingview"; "market": our own sources; "auto": TradingView until `good_nights` nights
    # in a row agreed with our own sources, then those (tascreen/market/shadow.py)
    source: str = "tradingview"
    good_nights: int = 3
    # the free plan refuses the latest 15 minutes; one more for the clocks
    delay_minutes: int = 16
    # with our own sources there is no 50-calls-a-day limit: the session's price pass
    # (instead of alerts.live_interval_minutes), and how often the universe is refreshed
    live_interval_minutes: float = 5.0
    universe_days: int = 7

    def __post_init__(self):
        if self.source not in ("tradingview", "market", "auto"):
            raise ConfigError("prices.source must be tradingview, market or auto")
        for name in ("good_nights", "delay_minutes", "universe_days"):
            object.__setattr__(self, name, int(getattr(self, name)))
        object.__setattr__(self, "live_interval_minutes", float(self.live_interval_minutes))
        if self.good_nights < 1 or self.universe_days < 1 or self.live_interval_minutes < 1:
            raise ConfigError("prices.good_nights, universe_days and live_interval_minutes must be at least 1")
        if self.delay_minutes < 16:
            raise ConfigError("prices.delay_minutes must be at least 16 (the free plan refuses the last 15)")


@dataclass(frozen=True)
class DeckSettings:
    # The daily market deck (tascreen/deck.py), written by Claude with web search in deck.yml
    enabled: bool = True
    start: str = "11:50"         # Israel time: the news loop starts it (run.py --ensure-deck)
    model: str = "opus"
    effort: str = "medium"
    searches: int = 12
    timeout_s: int = 1200

    def __post_init__(self):
        for name in ("searches", "timeout_s"):
            object.__setattr__(self, name, int(getattr(self, name)))
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(self.start)):
            raise ConfigError(f"deck.start must be HH:MM, got '{self.start}'")
        if not 1 <= self.searches <= 40:
            raise ConfigError("deck.searches must be 1..40")


_SECTIONS = {
    "paths": PathSettings,
    "tradingview": TradingViewSettings,
    "market": MarketSettings,
    "universe": UniverseSettings,
    "bars": BarsSettings,
    "live": LiveSettings,
    "claude": ClaudeSettings,
    "outcomes": OutcomesSettings,
    "alerts": AlertsSettings,
    "xnews": XNewsSettings,
    "explain": ExplainSettings,
    "research": ResearchSettings,
    "watchlist": WatchlistSettings,
    "setups_list": SetupsListSettings,
    "flow": FlowSettings,
    "prices": PricesSettings,
    "deck": DeckSettings,
}


@dataclass(frozen=True)
class Settings:
    root: Path
    paths: PathSettings = field(default_factory=PathSettings)
    tradingview: TradingViewSettings = field(default_factory=TradingViewSettings)
    market: MarketSettings = field(default_factory=MarketSettings)
    universe: UniverseSettings = field(default_factory=UniverseSettings)
    bars: BarsSettings = field(default_factory=BarsSettings)
    live: LiveSettings = field(default_factory=LiveSettings)
    claude: ClaudeSettings = field(default_factory=ClaudeSettings)
    outcomes: OutcomesSettings = field(default_factory=OutcomesSettings)
    alerts: AlertsSettings = field(default_factory=AlertsSettings)
    xnews: XNewsSettings = field(default_factory=XNewsSettings)
    explain: ExplainSettings = field(default_factory=ExplainSettings)
    research: ResearchSettings = field(default_factory=ResearchSettings)
    watchlist: WatchlistSettings = field(default_factory=WatchlistSettings)
    setups_list: SetupsListSettings = field(default_factory=SetupsListSettings)
    flow: FlowSettings = field(default_factory=FlowSettings)
    prices: PricesSettings = field(default_factory=PricesSettings)
    deck: DeckSettings = field(default_factory=DeckSettings)

    @property
    def data_dir(self) -> Path:
        return self.root / self.paths.data

    @property
    def log_dir(self) -> Path:
        return self.root / self.paths.logs


def load_settings(config_path: Path | None = None, root: Path = ROOT) -> Settings:
    """config.yaml, then this machine's config.local.yaml next to it, if any (gitignored;
    e.g. the server's public host name). The local file replaces single keys, and the
    same checks apply to both."""
    path = config_path or (root / "config.yaml")
    if not path.exists():
        raise ConfigError(f"Missing config file: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigError("config.yaml must be a mapping at the top level")
    local_path = path.with_name(path.stem + ".local.yaml")
    if local_path.exists():
        local = yaml.safe_load(local_path.read_text(encoding="utf-8")) or {}
        if not isinstance(local, dict) or not all(isinstance(v, dict) for v in local.values()):
            raise ConfigError(f"{local_path.name} must map sections to key: value mappings")
        for section, values in local.items():
            raw[section] = {**(raw.get(section) or {}), **values}
    # A separate TradingView sign-in (e.g. the one GitHub Actions uses) lives in its own
    # file; TA_TV_TOKEN_PATH names it, so one project never refreshes another's tokens.
    if os.environ.get("TA_TV_TOKEN_PATH"):
        raw["tradingview"] = {**(raw.get("tradingview") or {}),
                              "token_path": os.environ["TA_TV_TOKEN_PATH"]}

    unknown_sections = set(raw) - set(_SECTIONS)
    if unknown_sections:
        raise ConfigError(f"config.yaml: unknown section(s) {sorted(unknown_sections)}; "
                          f"known: {sorted(_SECTIONS)}")

    built: dict[str, Any] = {}
    for name, cls in _SECTIONS.items():
        section = raw.get(name) or {}
        if not isinstance(section, dict):
            raise ConfigError(f"config.yaml: '{name}' must be a mapping, "
                              f"got {type(section).__name__}")
        known = {f.name for f in fields(cls)}
        unknown = set(section) - known
        if unknown:
            raise ConfigError(f"config.yaml: unknown key(s) under '{name}': {sorted(unknown)}")
        built[name] = cls(**section)
    return Settings(root=root, **built)
