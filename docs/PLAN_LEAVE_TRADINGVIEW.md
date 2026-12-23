# Plan: replace TradingView as the bot's data source

Status: SWITCHED on 2026-12-22, by hand (the owner did not want to wait for the 3 nights; `switch.yml`).
Checked the same day against the stored TradingView bars: the same days, closes and patterns, and a
rehearsal of the evening steps on a copy. The rest of the owner's lists came over in the first
night (2026-12-23). Left: removing `tascreen/tv/` about two weeks after the switch. What follows is
the plan as it was before the switch.

Status (2026-12-22): BUILT, the four secrets are in, the nightly comparison is running. The owner
approved everything. The code is `tascreen/market/`; `prices.source` is "auto": TradingView still
feeds the bot, every night is compared with our own source, and after 3 good nights with Alpaca
the bot moves over by itself.

`prices.yml` with the keys, 2026-12-22: Alpaca's free plan gives whole-market data (1005 stocks
over 8 sessions: coverage 100%, 99.9% of the days equal, median volume ratio 1.0), pre-market
prices with volume, minutes and headlines. That settles the open question below. Finnhub gives
no dollar market cap for a company that reports in another currency (TSM), so a NEW foreign
listing is not added by itself; the ones already in the saved universe stay. Still not read:
Alpaca's terms about showing derived charts in a group.

What changed from the plan below: the package is `tascreen/market/` (a client in the TradingView
client's place, not a new interface), the check is `prices.yml`, and the lists are answered in
the owner's own group instead of a pinned message. market-research-pipeline is not changed: its
check needs a source other than Yahoo, which already feeds it.

Checked on 2026-12-22 with Yahoo and no keys: 240 stocks over 8 sessions, 99% of the days equal
to the stored bars and median volume ratio 1.0; the same patterns on all 30 stocks tried; a
nightly update of 60 stocks, index funds, the pre-market line and headlines all worked.

## Why

- The account gets 50 tool calls a day (since 2026-11-18). That is why live prices run once an
  hour, bars have holes, and the universe is frozen at 2026-11-16 (`universe.refresh: false`).
- The screener stopped offering market cap, sector and industry.
- The refresh token rotates, so only one place at a time can be signed in.

## What the bot takes from TradingView today

| # | Need | Tool | Code |
|---|---|---|---|
| 1 | Nightly daily bars, whole universe | `get-symbol-data-batch`, `get-ohlcv` | `bars.py` |
| 2 | Session and pre-market prices, SPY/QQQ/IWM/DIA | the same batch tool | `alerts.py`, `premarket.py`, `explain.py`, `quotes.py` |
| 3 | Universe: cap, sector, industry, volume, next earnings | `run-screener` (frozen) | `universe.py` |
| 4 | Lists: the owner's own (read), the bot's setups list (read/write) | `*-watchlist*` | `watchlist.py`, `setups_list.py`, `run.py` |
| 5 | Headlines beside a breakout | `get-news` | `alerts.py` |
| - | Links to a chart | none (a URL) | `alerts.py:195` |

Not affected: patterns, indicators, money flow, analyst, drawings (`chart_svg.py`), Bluesky
news, Telegram webhook. They read our own stored bars.

## Replacement

| Need | Primary | Backup |
|---|---|---|
| 1, 2 | Alpaca market data, free Basic plan | Yahoo chart endpoint (unofficial) |
| 3 | Finnhub `company_profile2` weekly + Nasdaq Trader symbol directory; average volume from our own bars | the saved 2026-11-16 universe |
| 4 | our own list files in the private state repo, edited from Telegram | - |
| 5 | Alpaca news (to verify), else the Bluesky feed we already read | no headline |

### Checked on 2026-12-22

- Yahoo vs our stored TradingView bars: 60 stocks (15 largest + 45 random), about 438 shared
  sessions each. 55 agree within 0.05% on practically every open/high/low/close. 2 had a split
  or similar event after our copy was saved; 3 differ on some highs/lows only. So ordinary
  consolidated US data reproduces our history and the pattern rules should not need retuning.
- Yahoo answered from GitHub's runners in the old dashboard (July 2026).
- Nasdaq Trader symbol directory: works, no key.
- Nasdaq's screener API and Cboe's delayed quotes: HTTP 403 from here. Not used.
- Alpaca docs: Basic is free, 200 calls a minute, history since 2016, whole-market data except
  the latest 15 minutes, many symbols per call. Paid plan: $99 a month.

### NOT verified (stage 0 must settle these before any code is switched)

- Alpaca's docs contradict themselves: the plan table allows whole-market history older than
  15 minutes on Basic, while the paper-account page speaks of IEX data only. IEX-only volume
  is a small slice of the market and would break every volume rule.
- Maximum symbols per call; whether the free plan includes news.
- Terms about showing derived charts in a Telegram group (Alpaca's agreement was not read).

## Stages

**0. Gate.** The owner opens a free Alpaca paper account and a free Finnhub key; both go into
the repo's Actions secrets (never into chat). `probe.yml` checks from GitHub, printing counts
only: whole-market daily bars, 15-minute-old prices, pre-market minutes, symbols per call, news.
Pass = daily volume within 3% of our stored bars on 50 stocks. Fail = go back to the owner with
the choice: Yahoo as primary (free, unofficial) or a paid plan.

**1. Source layer.** `tascreen/prices/` with one interface (daily bars, last prices, index
snapshot) returning the existing `BARS` / `QUOTES` contracts; `prices.source` in config.yaml.
Split-adjusted, regular session only. A nightly cross-check of a few stocks against the backup.

**2. Shadow run, 3 trading nights.** Both sources run; only TradingView's results are sent.
Compare bars, detected patterns and money-flow picks; the diff goes to the private state repo.

**3. Switch prices.** Refetch the full 600-bar history from the new source in one go (never mix
sources in one stock's series; this also closes the holes). Live pass back to every 5 minutes,
`batch_gaps` / `repair_calls` / quota handling off. Rebuild outcomes if patterns moved.

**4. Unfreeze the universe.** Weekly refresh of market caps; keep the saved sector/industry
labels, map only new names (`flow.py` groups depend on them). Keep the completeness checks.

**5. Lists.** One last read exports the owner's lists. Then add/remove/show from Telegram.
The group must never see the owner's own lists, and since 2026-12-12 the bot does not answer in
the private chat, so this needs a place that only the owner sees (his decision).
`setups_list.sync` writes the file and edits one pinned message instead of a TradingView list.

**6. Remove TradingView.** Chart links, `tascreen/tv/`, sign-in commands, token files here and in
the state repo, `.mcp.json`, deny rules, skill, docs. market-research-pipeline also uses the
account (`validate.py`: last close, market cap, next earnings): point it at the same sources.
Keep the `prices.source` switch for two weeks after stage 3 as the way back, then delete.

## What will not come back the same

- The bot's list will no longer appear inside the TradingView app.
- Prices stay about 15 minutes late, as today. Real time costs money.

## Rules that still apply

Public repo: no vendor prices in code, tests, notes or logs. Never guess a field: probe first,
then map through `fields.pick`. Tests offline. Stop for the owner's review after each stage.
