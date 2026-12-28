# CLAUDE.md — project brief for Claude Code

A Hebrew Telegram bot that screens US stocks above a $5B market cap (was $1B until
2026-09-28) and an average volume of 1M shares a day (2026-10-05, `universe.min_avg_volume`; over
30 sessions since 2026-12-23, it was 10, `universe.avg_volume_days`:
the scan, reports, live crossings, pre-market movers and the setups list) by technical
analysis (the website was removed on 2026-09-27; since 2026-12-27 there is an app for the owner
alone, beside Telegram: "The app" below). It looks at:

- chart patterns, following Bulkowski's *Encyclopedia of Chart Patterns*;
- candlestick patterns, following Bulkowski's *Encyclopedia of Candlestick Charts*;
- indicators.

Data comes from the bot's own sources since 2026-12-22 (`tascreen/market/`, below).
TradingView's official MCP server was the source before; its code stays until about 2027-01-05
as the way back. **Personal, non-commercial use only**; see `LICENSES.md`. Built phase by
phase, and the owner reviews each phase before the next one starts.

**Talk to the user in Hebrew.** Code, comments and commit messages stay in English.
The user wants you to run commands yourself: "whatever you can run yourself, run it".
Prefer code that asks for or does things itself over telling the user to edit files.

## Environment (the user's machine)

- Windows. The project is at `C:\dev\ta-screener`.
- **Python 3.14.4**, with a venv at `.venv` (`py -3.14 -m venv .venv`).
  - Do **not** use Python 3.12: the Microsoft Store 3.12 on this machine is broken.
  - Do not change system Python installs.
- Call the venv interpreter directly: `.venv\Scripts\python.exe ...`.
- VS Code's terminal is PowerShell.
- Sister project: `C:\dev\market-research-pipeline`. The TradingView client, the
  contracts and the market calendar were copied from it; the lessons behind them are
  recorded in the module docstrings.
- **The GitHub repo is public** (user decision, 2026-09-23). Therefore:
  - Never commit vendor data (TradingView prices, volumes, market caps, payloads), not
    even a few numbers in notes, commit messages or test fixtures. Use synthetic values.
  - Never commit text or statistics tables from Bulkowski's books. Rules are written in
    our own words, with a chapter or URL reference.
  - `data/`, `logs/` and `.env` are gitignored.

## Cloud sessions (claude.ai/code, the phone)

The owner often works from the phone, without the PC (2026-12-10). In such a session:
- It is a Linux sandbox, not the owner's PC: the Windows paths, `.venv\Scripts\python.exe`
  and the Python 3.12/3.14 notes above apply to the PC only. Use
  `python -m pip install -r requirements.txt` and `python -m pytest -q` (run before every push).
- No secrets, no TradingView token and no `data/`: never ask for them. Tests are offline; a
  change that needs live data is tried by dispatching its workflow after the push.
- Work on a branch and push it / open a pull request (or push to main when the owner says
  so); a push to main deploys through the workflows. Since 2026-12-22 a rule of the repository
  ("main: tested first") refuses a commit that `tests.yml` has not passed: push it to a branch,
  wait for "tests" to turn green, then push the same commit to main.
- Talk to the owner in short, plain Hebrew; he reads on a phone.

## Commands

```
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pytest -q -n auto         # offline tests (requirements-dev.txt); before every push
git push origin HEAD:try                              # main takes only a commit that passed tests.yml:
git push origin HEAD:main                             # ...first to a branch, and to main once it is green
.venv\Scripts\python.exe run.py --auth-tradingview    # one-time browser sign-in (Python client)
.venv\Scripts\python.exe run.py --tradingview-token-status
.venv\Scripts\python.exe run.py --tradingview-tools   # list tools -> logs/tradingview_tools.json
.venv\Scripts\python.exe run.py --tradingview-call TOOL key=value ...
.venv\Scripts\python.exe run.py --discover            # probe screener/columns/ohlcv -> logs/discover/
.venv\Scripts\python.exe run.py --discover screener_top5 screener_band   # retry just those
.venv\Scripts\python.exe run.py --tradingview-diagnose
.venv\Scripts\python.exe run.py --universe            # screener in market-cap bands -> data/universe/<date>
.venv\Scripts\python.exe run.py --bars --limit 50     # pilot: bars for the 50 largest
.venv\Scripts\python.exe run.py --bars                # all symbols (~55 min first time; resumable)
.venv\Scripts\python.exe run.py --update              # --universe (saved one if 429) + --bars
.venv\Scripts\python.exe run.py --check-bars          # bars vs trading calendar -> logs/bars_audit.json
.venv\Scripts\python.exe run.py --scan                # indicators + patterns -> data/scans/<session>/ (~3 min)
.venv\Scripts\python.exe run.py --scan-symbol NASDAQ:NVDA   # one symbol's detections with checklists
.venv\Scripts\python.exe run.py --export-webhook DIR  # what Vercel serves: the webhook and the app
.venv\Scripts\python.exe run.py --app-data           # the night's data into the app's branch (runners only: APP_FEED=1)
python tests/app_dev/seed.py DIR && node tests/app_dev/server.js DIR   # the app on a computer, made-up data
.venv\Scripts\python.exe run.py --outcomes           # breakout ledger from the saved scans (also after every scan)
.venv\Scripts\python.exe run.py --outcomes --rebuild # rebuild it from the saved scans (+ backfill) made with the current rules
.venv\Scripts\python.exe run.py --backfill-outcomes [--limit N]  # past breakouts, no look-ahead (~1.5 h, resumable)
.venv\Scripts\python.exe run.py --live-study         # what blocks the live alerts (runners: live-study.yml)
.venv\Scripts\python.exe run.py --line-study         # does it earn: what was sent, the breakout-line rule (same workflow)
.venv\Scripts\python.exe run.py --reports            # what companies reported (the news loop); --reports-check: the sources
.venv\Scripts\python.exe run.py --backfill-needed    # yes/no: rules changed since the backfill (backfill.yml)
.venv\Scripts\python.exe run.py --analyze NVDA --no-llm    # facts, chart, Pine Script -> logs/analyses/
.venv\Scripts\python.exe run.py --analyze NVDA --telegram  # + Hebrew text, sent to the bot (normal terminal only)
.venv\Scripts\python.exe run.py --x-latest 60          # the news accounts' posts of the last hour (no Claude, no Telegram)
.venv\Scripts\python.exe run.py --xnews                # one news pass -> Telegram (normal terminal only)
```

For a long run from a Claude Code session, start a detached process: the tool kills
background commands after about 10 minutes. `--bars` resumes where it stopped.

```
Start-Process .venv\Scripts\python.exe -ArgumentList "run.py","--bars" -WorkingDirectory C:\dev\ta-screener -RedirectStandardOutput logs\bars_full_stdout.txt -RedirectStandardError logs\bars_full_stderr.txt -WindowStyle Hidden
```

Exit codes: 0 ok, 1 failed, 2 bad args.

## Architecture rules — keep these

- `tascreen/tv/mcp_client.py` is the transport:
  - OAuth 2.1 with tokens in `~/.ta-screener/tv_tokens.json`, registered separately
    from market-research-pipeline so one project's token refresh never signs the other out.
  - The callback is `localhost:8766`.
  - `session()` / `with_session()` make many calls over one connection.
- `tascreen/universe.py` accepts a universe only if it is provably complete:
  - bands split on the row cap or the size limit;
  - every row lies inside its band;
  - the distinct symbols equal the unsplit `totalCount` (with one retry for caps
    moving across edges).
- `tascreen/bars.py` is incremental. The overlap must match what is stored (within
  0.05% on OHLC); a mismatch, such as a split, triggers a full refetch. Up-to-date
  symbols make no call. One symbol failing does not stop the run.
- Data layout lives in `tascreen/store.py`, with atomic writes. Timestamps are
  normalized by `contracts.canonical_timestamps`: Parquet round-trips turn them into
  ms/ZoneInfo, which pandas concatenates as `object`.
- `tascreen/tv/data.py` checks payloads:
  - `tool_payload` turns `{"success": false}` into ToolFailed or RateLimited.
  - `bars_frame` checks bars.
  - An unknown shape is saved and raised as `ShapeNotMapped`.
- **Read only.** `is_read_only()` refuses alert and watchlist writes. The same 10
  tools are denied in `.claude/settings.json`, and `tests/test_claude_config.py` keeps
  the two in sync.
  One exception (owner, 2026-10-02): `OwnListSession` may add to / remove from the bot's
  own setups list (`setups_list.id`) and nothing else; Claude Code sessions stay denied.
- **Never guess a field.** Payload fields go through `tascreen.fields.pick()`. Screener
  columns come from the live catalogue (`--discover`), never from memory.
- Every stored frame is checked against a contract in `tascreen/contracts.py`.
- A daily bar is a close only after `market.session_close` (16:15 New York); see
  `tascreen/market_hours.py`.
- Config is in `config.yaml`. Unknown sections and keys are rejected.
- What is left of `tascreen/web/`: `data.py` (the newest scan as a view, read by the
  alerts), `labels.py` (sector names), the bot's webhook (`vercel/telegram.js`) and the app
  (`app/`, `vercel/app.js`), deployed together by `export.py`. A ticker in a message links to its chart on Yahoo Finance
  (`alerts._link`).

## How it runs (details per subsystem: docs/NOTES.md)

- Hosting: GitHub Actions + Vercel (the bot's webhook, ta-screener.vercel.app/api/telegram/, and the app);
  the home PC runs
  nothing. Workflows share the concurrency group `state` (a newer queued run cancels a
  pending one):
  - `run.yml`: the nightly (update, scan, alerts, webhook deploy), started by the news loop's
    guard from 15 min after the session's data settles (16:30 New York, 23:30 in Israel; owner,
    2026-12-22: the report around midnight; 135 min with TradingView, `NIGHTLY_FROM`); the crons
    (21:40, 01:10, 05:10 UTC) come hours late and only catch up;
  - `live.yml`: from 07:25 New York, the pre-market reports (07:30, 08:30, 09:15;
    `tascreen/premarket.py`, with the market explainer `tascreen/explain.py`), then breakout
    crossings and sharp index moves during the session (Telegram);
  - `xnews.yml`: one looping run (5.5 h, then it dispatches its continuation; GitHub cron is
    unreliable): news every 5 min 04-24 UTC (20 on weekends), read from the accounts'
    Bluesky posts (`tascreen/bsky.py`: free, no key; until 2026-12-19 it was X through
    twitterapi.io, a paid reader that shut down for good, and three days passed with no news).
    `--ensure-live` starts live.yml if it is missing, and `--ensure-nightly` starts run.yml when no run since
    the close succeeded (16:30-07:00 New York, at most 3 failures; 2026-10-07) (`tascreen/xnews.py`;
    own group `xnews`, seen ids on the state repo's `xnews` branch);
  - `analyst.yml`: one analysis on request (the Telegram bot dispatches it);
  - `ask.yml`: a market question asked in Telegram (owner, 2026-12-10): the webhook starts it
    for a message ending in "?" in the owner's own group, or one asked in the app; `tascreen/ask.py` answers as a reply from
    the watch's last index snapshot (`data/market/latest.json` on the state repo, pushed by
    the pre-market reports and every 15 min of the session) and the X news desk's last hours.
    No TradingView call (a second sign-in beside the watch could break its token); 10 a day;
    the question is never printed;
  - the evening report is the research team's (`tascreen/research.py`, `--research-dry` to try;
    its weekly review joins the week's summary); if it fails, the regular report goes with a note;
  - `tests.yml`: the tests on every push (ruff.toml: only real mistakes); no secrets, no state;
  - `backfill.yml`: Saturdays 08:00 UTC, when the pattern rules changed;
  - `eval.yml`: an analyst evaluation round (outside the `state` group).
- State: the PRIVATE repo `twitx2003-rgb/ta-screener-state` (TradingView sign-in, data
  minus bars, full logs; bars in its `bars` release; branches `analyses` and `eval`). Its main is
  one commit without a history, so (2026-12-22) `state.sh save` keeps a copy a week on
  `backup/<year>-w<week>` (the newest 8), and refuses a state that lost a third of its files (it
  goes to the branch `refused`, and the group hears that the run broke). To go back: push the
  backup branch over main while no run uses the state.
- GitHub turns a public repository's schedules off after 60 days without activity; the news loop
  turns them on again every Sunday (`--keep-schedules`).
- Secrets: STATE_REPO_TOKEN, CLAUDE_CODE_OAUTH_TOKEN, VERCEL_TOKEN, TELEGRAM_BOT_TOKEN,
  TELEGRAM_CHAT_ID, GH_DISPATCH_TOKEN. Never print them.
- This repo's Actions logs are public: print counts, dates and error class names only;
  everything else goes to the state repo. Workflow inputs go through `env:`, never
  `${{ }}` inside `run:`.
- `gh` is not installed locally. The GitHub API works with curl and the stored git
  credential (`git credential fill`), never printed.
- `claude -p` refuses to run inside Claude Code (CLAUDECODE=1): never bypass it. Model work
  runs in the workflows (analyst.yml, eval.yml) or in the owner's normal terminal.
- Tests never reach the real bot: `tests/conftest.py` clears the Telegram/GitHub keys.

## The app (owner, 2026-12-27; details: docs/NOTES.md)

- An installable web app (PWA) in Hebrew at ta-screener.vercel.app: today, alerts, the lists, news, a
  stock, settings, phone notifications. For the owner ALONE (it shows his lists). Telegram goes on as before.
- Only the app and the owner's own group (owner, 2026-12-27: "delete all the code and all you built in
  Telegram, so it takes no tokens, but for my group with the bot"). Reports, alerts and news go to the app
  alone (`notify.from_environment` is an `AppOnly`; a message the app did not take raises, so it is tried
  again). The owner's group gets the lists, their watchlist's alerts, answers and notes on a broken run
  (`owner_from_environment`). The webhook answers nobody else.
  Since 2026-12-28 (owner: "alerts from the app, nothing from Telegram") the lists, the watchlist's alerts
  and the notes on a broken run go to the app alone too (`notify.OwnersApp`): on Telegram the bot only
  answers what is written to it, and gives the sign-in code. Every workflow that sends needs `APP_FEED`. Deleted: the big group's part, the daily deck
  (its site was taken down on 2026-12-28: `gh-pages` holds one empty page), and the analyses Claude wrote after the evening report
  (`alerts.top_analyses` 0). Where older notes below say "the group" gets something, read: the app.
- Every message Telegram takes is mirrored (`notify.Telegram._mirror` -> `appfeed.Feed`) to the branch
  `app` of the private state repository; `notify.tag(bot, topic)` says which kind it is: tag a new
  sender, or its messages show as "system". The night's data: `appdata.py`, at the end of the nightly.
  Neither ever fails a run. `APP_FEED=1` in a workflow turns it on.
- `web/vercel/app.js` serves it (`_app/auth.js`, `push.js`, `store.js`). Signing in: the owner writes
  "אפליקציה" to the bot in his own group or private chat and gets a code for 10 minutes. No secret of
  its own: keys are made of the bot's token. Vercel holds STATE_REPO_TOKEN for it.
- A request from the app uses chat "app": its answer goes to the app and to no Telegram chat.
- Since 2026-12-27 (owner): the screens answer from what the phone keeps and refresh behind (`js/api.js`); the
  news desk's picks of importance 3 up reach the app even when the group did not get them (`Feed.fill`); company
  logos (`market/logos.py`, Finnhub, 150 a night); and every stock on the bot's list and the owner's lists has its
  analysis at a tap (`appdata.analyses`: `writer.plain`, the program's own words, no model, so no tokens).
- `web/app/` is plain modules, no build step. Nothing from the network becomes markup (`text.js` is the
  whitelist), no inline script or style (the CSP in `export.py`), no other site but the news pictures' host.

## Current work (history: docs/HISTORY.md)

- Chart analyst (`tascreen/analyst/`): facts -> one level map (`view._plan`) -> text
  (`writer.py`: the model writes the headline and at most two sections, the program writes
  the levels line and the scenarios) -> chart (`chart.py`) -> Telegram.
- Training loop (plan B): `eval.yml` runs the 12-stock set (`--analyze-eval ROUND --until
  2026-09-23`, so every round reads the same charts) onto the state repo's `eval` branch.
  Four review lenses (TA expert, novice, Hebrew editor, trader; `analyst/review_rubric.md`),
  four agents at a time (twelve at once hit the session limit). Scores: round 1 5.21 (its 4
  stocks), round 2 5.92, round 3 6.35; target 8.5. Next: B2, a reviewer inside writer.py.
  The exact reviewer prompts, the steps and each round's scores are local, in
  `logs/eval/REVIEW.md` and `logs/eval/roundN/scores.md` (gitignored: they quote prices).
- Breakout pictures (2026-10-01): `chart_svg.py` draws each pattern per
  `.claude/skills/pattern-drawing/SKILL.md` (agents: breakout-drawing-auditor,
  pattern-chart-designer, analysis-visual-editor). Flags: lines on the extremes, only
  pole-direction breaks; high-tight flag gets a pole-height target; doubles, triples and
  H&S must break out within their own length (`max_breakout_wait_share`). 2026-10-06: at
  most 100 daily candles (170 looked weekly), and a live crossing draws the session's breaking
  candle (`alerts.split_today`). 2026-10-09: the `$SYMBOL` analysis is one message, the chart
  with the headline as its caption (`writer.telegram_caption`; the full text stays archived).
  Next: the same drawing (`chart_svg.py` style) in that chart.
- Lines on the candles' tips (owner, 2026-10-10: "lines that do not hit the candles exactly"):
  sloped lines are edges of the convex hull of the highs/lows (`patterns.chart.edge_lines`):
  through two wicks, no wick beyond. Triangles, wedges, rectangles take the edge with the most
  pivot touches (was a least-squares fit between the tips); flags the edge closest to the fitted
  slope (was one touch); a flag's pole ends on its own extreme. The analyst's trendlines are hull
  edges from each pivot, touch within 0.15 ATR, the last 3 sessions may test with a wick; the
  analysis chart widens to a line's first touch and clips lines to the price panel. On the local
  bars: wedges about half, triangles about a third fewer, analyst lines -19%.
- TradingView's daily tool-call quota (since 2026-10-19; nights of 10-19/20 lost): about 1000
  calls a UTC day for the whole account (measured: ~998 calls from 00:00 UTC, then
  TOOL_QUOTA_EXCEEDED until 00:00 UTC). We spent ~2300 (live ~1300: one get-ohlcv a stock a
  pass; nightly ~1000: one a stock). Now: `tv.data.QuotaExhausted` stops every call until
  00:00 UTC (the per-minute quota is a short RateLimited); the nightly bars come from
  `get-symbol-data-batch`, 50 symbols a call (`bars.batch_update`: previous-close check, 3
  get-ohlcv cross-checks a night, else the get-ohlcv way); live prices likewise (one call a
  pass; the delay is measured hourly); the owner's lists' bars too; a run that meets the spent
  quota waits for 00:00 UTC when that fits its deadline. Expected use: ~300 calls a day. The
  market-research-pipeline project signs in to the same account: its calls count too.
- Leaving TradingView (owner, 2026-12-22: "stop talking to TradingView, build an alternative that
  fits the whole system"; `tascreen/market/`, plan and open questions in
  `docs/PLAN_LEAVE_TRADINGVIEW.md`). `market.client.MarketClient` stands in the TradingView
  client's place: same `with_session` / `call_tool`, same tool names and payload shapes, so no
  consumer changed. Sources: Alpaca's free plan (whole-market data 15 minutes late), Yahoo's
  chart endpoint behind it, Finnhub for new listings, Nasdaq Trader's symbol directory.
  SWITCHED BY HAND on 2026-12-22 (the owner: "instead of at night, run it all now"; `switch.yml`,
  `--switch-now`): `data/prices.json` says `active: market`, every history was fetched again
  (splits and spin-offs adjusted, `sources.same_scale`: a second opinion from Yahoo on a long
  history with a gap). The owner's main list and the bot's list moved; the rest of his lists are
  copied by the first nightly run with a free TradingView call (`lists_pending`; done
  2026-12-23, so nothing asks TradingView any more). The state before
  it: branch `before-switch` of the state repository and the release asset `bars-tradingview.tar.zst`.
  Since then Finnhub also gives the weekly earnings calendar (Nasdaq's stopped answering) and the
  coming 14 days of `next_earnings` (`companies.next_reports`); before, those days stood still.
  `prices.source` in config: "tradingview" | "market" | "auto". With "auto" TradingView goes on
  feeding the bot, each nightly run compares its bars and patterns with our own source
  (`market/shadow.py`, `data/prices.json`), and after 3 good nights in a row, counted only when
  Alpaca answered, the bot moves over by itself: the first night refetches every history (two
  sources never mix in one series), prices every 5 minutes, market caps weekly, chart links to
  Yahoo. The way back: `source: "tradingview"`. Lists: the owner's own live on the state repo's
  branch `lists`, edited in a group of only him and the bot (`TELEGRAM_OWNER_GROUP_ID`,
  `lists.yml`; "מספר" there gives the group's number); the bot's list is `data/bot_list.json`.
  `prices.yml` (by hand) checks the sources from GitHub and prints counts only. Remove
  `tascreen/tv/` and the sign-in about two weeks after the switch, not before.
- Money flow (owner, 2026-10-28: "stocks fitted to where the money flows; an uptrend, not a long
  sideways drift"; `tascreen/flow.py`, `flow:` in config): every night after the scan, from the
  stored bars (no TradingView call; the benchmark AMEX:SPY's bars are kept with the others), a
  map in data/flow/<day>.json: per stock a 1..99 relative-strength rating, the trend template,
  six-month steadiness (R2 of the log-closes), up/down volume; per industry and sector the moves
  against the S&P 500, the share in the template, the dollar-volume flow and a rotation quadrant.
  The owner chose the STRICT filter: only stocks that pass all (template, steady, rating >= 80,
  up/down >= 1, a leading group) reach the setups list, the evening research and the live watch;
  a setups-list entry whose template broke leaves ("trend"). The map goes to the GROUP (owner,
  2026-10-28): the first on its first night, then after each week's last session. Since
  2026-10-28 the owner's private chat answers 403 "bot was blocked by the user":
  `notify.PrivateChat` logs it and the run goes on (setups-list and coach notes do not arrive). First night: of 39 entries, 21 would leave (template
  broken). Next stages, after the owner's review: 3) learning (which conditions worked, in the
  list's ledger and the history study), 4) news sentiment per sector from the X triage.
- Recommended stocks into TradingView (owner, 2026-10-31: "every stock you send me goes into
  TradingView, and so the watchlist builds"; into the bot's existing setups list, recommendations
  only, money-flow filter only): `setups_list.sent_setups` makes list entries of the evening
  research's picks ("pick"), the live breakout alerts ("alert", standing on their line; added at
  once from the live watch, `run._list_alerts`) and the weekly map's leaders ("flow"); the night's
  review manages them like the setups (trend break, stale, a close back through the line).
  List VERSION 4; its first night also took the last 5 sessions' picks and alerts.
- Opportunities (owner, 2026-11-04: "the filter should send me, and put on the watchlist, stocks
  that are not stretched but make the opportunity; send more"; `tascreen/opportunities.py`,
  `flow.opp_*` in config): the evening report looks for breakouts, so among the money-flow stocks
  it found none on most nights. Now, after it (`run._opportunities`), the passing stocks back on a
  rising 20- or 50-day average, at most 3 ATRs over the 50-day, the exit (a close 0.5 ATR under the
  average, as in the list's review) at most 8% under the close: the best 8 new ones (rating, at
  most 2 an industry, not sent in the last 10 sessions) go to the group, a list and a chart each,
  and into the bot's TradingView list at once (kind "opp"; `max_size` 80). The study and its
  limits are in the module: about the same return, a nearer exit, about 6 in 10 reach the exit.
- The whole list by the rules (owner, 2026-11-04: "edit the whole watchlist by the rules we
  made"; list VERSION 5, a new version rebuilds the list at the next run): an entry leaves when it
  no longer passes the whole filter ("flow", not only a broken template) or is stretched
  ("stretched", `opportunities.stretched`, over `flow.opp_max_over_50_atr` ATRs above the 50-day;
  what was sent tonight stays the night, so a stretched alert leaves the next evening). The
  analyst's setups and the weekly leaders go in only when not stretched. All the night's
  opportunities go on the list, not only the 8 sent (`setups_list.opp_setups`; its words do not say
  "sent"); they may still be sent on a later night. The touch of the average is for going in, not
  for staying. So a stock that runs away from its average leaves the list even while it works;
  it can come back at the average. `sync` counts `others`: symbols the bot did not add.
- Fewer and stricter (owner, 2026-12-22, after the review of what was sent since September, "do
  it all"): at most 5 opportunities a night, only stocks that pass the whole filter (`flow.opp_gate`
  "strict"; `flow.gate` "wide" still rules the evening research, the live watch and the list); a
  night without one says so in a line. Three patterns whose stocks did worse than the average stock
  are not sent anywhere (`alerts.skip_patterns`, the same in `setups_list.exclude_patterns`); the
  scan and the ledger go on following them.
- Exactly at the breakout line (owner, 2026-12-27: "not too stretched; bring them exactly at the breakout
  line"): the evening research, the live alerts, the pre-market crossings and the list take a stock from
  `alerts.verge_pct` (2%) under its line to `alerts.max_above_pct` (2%) over it (`alerts.ran_away`), and none
  that is over `flow.opp_max_over_50_atr` ATRs above its 50-day (`run._at_the_line`; the map's `stretched`). The
  list has a kind "line" for the ones waiting under their line (`broke` false: no exit until a close over it), and
  an entry `setups_list.leave_above_pct` (5%) over its line leaves. List VERSION 7. Not studied on history.
- Follow-up (owner, 2026-12-22, `tascreen/followup.py`): every evening, in the group, the stocks
  that closed under the exit their message named or reached their target (each once; a stock sent
  again is held to its newest levels), and after the week's last session a summary of what
  everything sent in four weeks made against the S&P 500 over the same days (a stock once a kind,
  from its first sending: the research team picks the same stock evening after evening). The
  research team's weekly review goes in the same message. Record: data/followup.json.
- Popular stocks (owner, 2026-11-18: "more stocks each time, and more popular ones"): after the
  first nights about 3 opportunities a night went out, about 1 of them big; most big stocks fail
  the strict filter. Now a stock worth `flow.popular_min_cap` ($50B) or more in the trend template
  counts as passing for the opportunities and the setups list (the map's `popular`; the evening
  research, the live watch and the weekly leaders keep the strict filter). The big ones go first,
  up to `opp_per_night` 10; such a line says "a big stock, a looser filter". The study (in
  the module): per unit of risk about the same as the strict ones, the smaller loosened ones far
  less; neither made money from about February 2026, and the group's note says so.
- Earnings (owner, 2026-11-03: "I did not get the results' breakdown and the investor call"):
  the news's Claude cap is 60 a day, and 15 of them are kept for after the close, when the
  reports come out (`xnews.claude_evening_reserve`, `xnews.before_close`). The picture that broke
  a quarter down and the investor call's summary were searches on X and went with its reader
  (2026-12-19; the code is in commit 13b9f57). Not replaced yet.
- News pictures (owner, 2026-12-28: "bring the picture it goes up with"): the post's own photo, else its link
  card's picture or its video's first frame (`Post.picture`). Each story goes to the app on its own, with its
  picture and its own notification (`xnews.deliver`); the app's notifications of news are on for all of them.
- After the system review (owner, 2026-12-28: "1-4, without a backup"): no second channel if the app falls
  (do not build one). When Claude cannot read the news (the usage limit; 14 hours on 2026-12-25 and
  nobody knew) the owner hears once after an hour and once when it is back, and an urgent post goes as it
  is, in English (`tascreen/urgent.py`: plain strict rules, 6 a day at most). Every nightly run looks when
  the keys expire (`keys.check`, `--check-keys`, data/keys.json): told 30, 14, 7, 3 and 1 days before.
- After the system review, the rest (owner, 2026-12-28: "do all the other items"): news sooner (the news-desk
  skill); the live watch follows ALL the owner's lists; their own price alerts, set on a stock's screen
  (`tascreen/price_alerts.py`, `_app/alarms.js`, `price_alerts.json` on the state's branch `lists`); the coming
  reports' days on every stock and a notice before, the results and the company's release after
  (`tascreen/reports.py`; no free source has the investor calls); a short session no longer restarts the
  watch; `tascreen/line_study.py` (`--line-study`, live-study.yml): what was sent month by month, the
  follow-up's nights in counts, the breakout-line rule on the past. Read it before changing a filter.
- What the two studies said (2026-12-28, 64 sessions of scans; counts, the returns are in the owner's app).
  Live alerts: the cap on 50 stocks changes nothing (it was thought to be the cause). Of about 48 stocks a
  day near a line, 24 are of the patterns that are sent, 5 pass the money flow, 3 are not stretched, 1 is on
  Nasdaq. Loosening gives more alerts, not clearly better ones; most closed back under the line in 10 sessions.
  What was sent: a third of the opportunities rose and more than half fell to their exit; the picks and the
  live alerts about half and half. The breakout-line rule: no clear edge over the average stock (46% beat it,
  50% since February). The follow-up's evenings with nothing were right. No filter was changed: the owner
  chooses. `python run.py --live-study`, `--line-study` (live-study.yml) say it again.
- TradingView's call limit (found 2026-10-09 in the runners' HTTP log; nights of 10-07 and
  10-08 lost): every MCP answer carries `x-ratelimit-limit: 20` per server (about three behind
  the balancer, so about 60 calls a minute); past it, HTTP 429 with `retry-after: 60`. The SDK
  reported it as "Server returned an error response" and the session died. Now every call is
  paced (`mcp_client.CALL_SPACING_S`, 6 s since the limit fell to 10 a minute on 2026-10-13), a 429 is
  `RateLimited` with the server's wait and the call is repeated in the same session, and
  error answers are logged with their status (`_note_refusal`). For real outages (502/503) a
  broken bars session is retried after 2 and 10 min (`bars.BROKEN_PAUSES_S`), and
  `--ensure-nightly` waits 60 min after a failed run (`NIGHTLY_GAP`).
- Support tests (2026-10-05, `analyst/support.py`, `knowledge/support.md`): the 20/150-day
  averages as support (holds, breaks, strength with the bounce's volume not weak), the latest
  close across each, and retests after pattern/zone/150-day breakouts. A program-written
  "בדיקות תמיכה" line in every analysis (`view.support_lines`), key events, the 20-day on the
  chart when named, and the research team's prompts.
- Setups list (2026-10-02, `tascreen/setups_list.py`): the bot's own TradingView list,
  refreshed nightly after the evening report. Since 2026-10-05 the owner's setups only (no
  research picks): the analyst over every followed stock; in an uptrend, a 150-day hold, a
  20-day hold (>= 1.5x volume, a first hold is enough: 2026-10-06 after the study), a breakout
  retest that held (bounce >= 1.15x volume), or a fresh breakout (>= 1.5x); no wedges; in a
  weak market (< 40% above the 150-day) only 150-day holds go in. Out: a close through the level, a target, 10 sessions
  without renewal, or a stock no longer followed. At least 10 (2026-10-06: filled on volume
  that is not weak, up to 5 sessions back); 15 minutes after the open the live watch takes
  out what opened under its level and refills from last night's pool. Private chat.
  Also scanned (2026-10-06): the US stocks and funds on the owner's own TradingView lists
  (`owner_lists`, under the volume floor; entries marked `from_lists`).
- Setups coach (2026-10-06, `tascreen/setups_coach.py`, `agents/setups-coach.md`, `setups_study.py`):
  every evening after the list's refresh: the list's ledger (data/setups/ledger.json; the open's
  exits too), the history study (the same setups, no look-ahead, vs a baseline; rebuilt weekly),
  one model call: why exits fell, keep/improve (proposals only, never applied), notes for the
  chart analyst (data/setups/analyst_notes.md, added to the writer's prompt). Private chat:
  a note at the end of every trading day; the week's note with proposals after Friday's.
- Foreign companies (2026-10-06): TradingView types ADRs "dr" (TSM, ASML, ARM), which the
  "stock" query never returned; `universe.depositary_receipts` fetches them by a query of
  their own (fail-safe: the stocks go on alone if it fails).
- Open: pattern quality in the scanner (triangle touches, cup depth: discuss first, it
  changes every alert), earnings dates, relative strength, gaps; the hosting keepalive
  before about 2026-11-23.

## Working rules

- Stop for review after each stage. Discuss scanner-wide changes with the owner first.
- Public repo: synthetic values in tests; no vendor numbers in comments or commit messages.
- Edits that contain backslashes: write a Python script with the Write tool (Bash heredocs
  here collapse double backslashes into one).
- Long background notes live in docs/NOTES.md and docs/HISTORY.md: read the part you need,
  not the whole file (review round 3, 2026-09-26: this file was 876 lines, loaded into
  every conversation and every helper agent).

## Safety

- Never print, log or commit tokens (`~/.ta-screener/tv_tokens.json`) or `.env`.
- Never commit or upload `data/` or `logs/`.
- Nothing here is investment advice. Pattern targets are the book's measure rule, not
  forecasts.
