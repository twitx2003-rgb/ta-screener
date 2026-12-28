---
name: news-desk
description: The owner's news desk in ta-screener (tascreen/xnews.py, tascreen/bsky.py, xnews.yml, tascreen/agents/news-*.md, chart-reader.md, market-explainer.md) - which accounts are read, what counts as news, how a Telegram news item must look (short line, short analysis, chart explained, right-aligned Hebrew), the weekend and night rules, the Claude caps, and how to test a change. Use it for any request about the news, the news messages, the accounts, or the news agents.
---

# The news desk

Talk to the owner in simple Hebrew. Code, comments and commits stay in English.

## What the owner asked for (keep all of it; each came from a request)

- **Source:** the ten accounts in `config.yaml` → `xnews.accounts`, news outlets and market
  writers on Bluesky, read through its public API (`tascreen/bsky.py`: free, no key). Until
  2026-12-19 it was X, through twitterapi.io, a paid reader that shut down for good; X has no
  free way in. StockTwits was checked and is blocked. Before adding an account, check that it
  posts there all day: `run.py --x-latest 60` prints what the accounts wrote in the last hour.
- **What is news (2026-09-28):** not only the dramatic. Rating 1-5 by the
  `news-screener` role; sent from 3 up (`xnews.min_importance`): 🔴 5 market-moving now,
  🟠 4 relevant to specific stocks or sectors today, 🔵 3 a useful Wall Street update.
- **Few, picked with tweezers (2026-09-28, after 29 stories in 90 minutes):** a strict
  scale in `news-screener.md` (routine commentary, generic charts and sentiment are 2),
  and `xnews.ration`: at most `max_per_round` (4 since 2026-10-01) a round, the most important
  first (more sources rank higher, and a story that names a company goes before one that does
  not), and `daily_max` (30) regular stories a day from a budget that refills through the 20
  news hours. A 5 always goes.
- **No repeats:** one running story goes out at most 3 times a day, 4 hours apart
  (2026-11-14); one company at most twice a day, 3 hours apart (2026-12-09, "too much
  Nvidia"). A 5 passes both.
- **Night (2026-11-14):** 22:00-07:00 Israel time only a 5, one a round; the rest waits for the
  morning digest.
- **The morning digest (2026-09-29):** at 10:00 Israel time a designed, light picture in the
  group (`tascreen/digest.py`, `digest_render.py`, role `digest-editor`): 6-8 short Hebrew
  items from the picks since the last session's open (the news state's `day_log` keeps every
  pick, sent or held back), the big picture, what is due, and the index funds' last-session
  moves (saved by the nightly run in `data/market/`). Tuesday to Saturday from the previous
  open; none on Sunday; Monday from Friday's open. Run by the news loop (`run.py --digest`,
  a no-op when not due; `--digest-now` to try), three tries a morning at most.
- **Weekend (Saturday, Sunday in New York):** only 4-5, dramatic or what matters for the
  coming week (`weekend_min_importance`, `WEEKEND_NOTE`).
- **Hours:** 07:00-03:00 Israel time (04-24 UTC); a pass every 5 minutes on weekdays,
  20 on weekends. After a gap at most the last 4.5 hours are read (`MAX_LOOKBACK_S`): no
  morning flood.
- **The message:** one short Hebrew sentence (about 15 words), then 💡 a short analysis
  (1-2 sentences: why it matters, what is exposed; explain, never forecast or advise),
  then under a picture 📊 one sentence on what the chart shows. Link ↗ to the post.
  Every line right-aligned (`notify.rtl`, applied inside `Telegram`).
- **Pictures (owner, 2026-12-28):** the picture the post went up with: its photo, else its link
  card's picture or its video's first frame; photos that are charts are explained by the
  `chart-reader` role, others get no 📊 line. Each story goes to the app on its own.
- **Claude's share:** at most 60 calls a day, 15 of them kept for after the close, when the
  reports come out (2026-11-03), judged together every 30 minutes (`claude_daily_cap`,
  `claude_evening_reserve`, `claude_every_minutes`). Do not raise these without asking.
- **Sooner (owner, 2026-12-28):** a post that looks important (`urgent.hot`) or names a stock of the
  owner's lists is judged after 5 minutes, at most 12 such rounds a day, out of the same 60
  (`claude_hot_minutes`, `claude_hot_daily`).
- **The companies' reports** (`tascreen/reports.py`, `--reports` in the same loop): results against the
  forecast, and up to 6 press releases a day summed up, whose calls come out of the same 60.
- **No end date** (2026-12-22; `xnews.until` takes one, and then one notice goes out).
- **When Claude cannot read** (the usage limit, a failure, the day's calls used up; owner, 2026-12-28): an
  urgent post goes as it is, in English, by plain rules (`tascreen/urgent.py`: one a pass, one of a kind in
  3 hours, 6 a day); the owner hears once after an hour without Claude, and once when it is back.
- **When the source fails:** six failed passes in a row (half an hour), counted across runs, and the group
  hears it once; the next alert only after a read worked again.

## How it runs

- `xnews.yml` is one looping run (5.5 h, then it dispatches its continuation), because
  GitHub's cron dropped every scheduled run for two days. Hourly crons only revive it. A run
  keeps the code it started with: a change is live from the next continuation.
- Each pass also starts what is missing: `--ensure-live` (the session's watch),
  `--ensure-nightly` (the evening run), and on Sundays
  `--keep-schedules` and the week's earnings calendar.
- State (seen ids, pending posts, caps) lives on the PRIVATE state repo's `xnews` branch.
- The public Actions log shows counts only, never a post.

## Roles (tascreen/agents/)

| file | does |
|---|---|
| `news-screener.md` (+ `news-deduper.md`) | picks, rates, summarises, analyses; merges one story told by several accounts and drops repeats of what was sent |
| `chart-reader.md` | one sentence per chart picture |
| `market-explainer.md` | why the market moves (pre-market reports, sharp index moves) |

Change a role by editing its file, not the code. Keep the front matter (`name`, `team`,
`does`, `used_by`); `tests/test_agents.py` checks it.

## Checking a change

1. `.venv\Scripts\python.exe -m pytest -q` (offline; `SyntheticLLM`, fake reader).
2. The source itself: `run.py --x-latest 60` (real posts, on this computer only).
3. Claude cannot run inside Claude Code: a real pass runs in GitHub (dispatch `xnews.yml`)
   or in the owner's normal terminal (`run.py --xnews`).
4. The run's status line: `xnews: accounts=… read=… new=… judged=… sent=… status=…`.
5. Push to `try` first; `main` takes only a commit whose tests passed there.
