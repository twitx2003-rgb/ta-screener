# ta-screener

A Telegram bot, in Hebrew, that screens the larger US stocks by technical analysis and
follows Wall Street's news for one small private group.

It looks for chart patterns and candlestick patterns, in our own wording of the rules in
Thomas Bulkowski's encyclopedias, and at trend, relative strength and money flow.

Personal, non-commercial use. This repository holds code only: no market data, and no
text from the books. See [LICENSES.md](LICENSES.md).

## What the group gets

- before the open: what moves and why;
- in the session: a stock crossing the breakout line of its pattern (not final until the
  close), and sharp moves of the index funds;
- in the evening: the day's breakouts with their charts, at most five opportunities that
  pass the whole filter, and what became of the stocks sent before;
- once a week: how everything sent did against the S&P 500 over the same days;
- through the day: a few news stories, each in one sentence with a link; a digest in the
  morning; and a [short deck](https://twitx2003-rgb.github.io/ta-screener/) at noon;
- on request: an analysis of one stock with a drawn chart, or an answer to a question
  about the market.

## How it runs

GitHub Actions run everything ([.github/workflows](.github/workflows)), and one small
function on Vercel receives the bot's messages. The working state (bars, scans, what was
sent) is in a private repository. Prices come from Alpaca and Yahoo Finance, company
names and report dates from Nasdaq's directory and Finnhub, news from Bluesky. The texts
are written by Claude Code; the numbers in an analysis are checked against the data before
it goes out.

The settings are in [config.yaml](config.yaml), the notes for working on the code in
[CLAUDE.md](CLAUDE.md).

## Working on it (Windows, Python 3.14)

```
py -3.14 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q -n auto     # offline, synthetic data only
.venv\Scripts\python.exe run.py --help            # every command
```

A commit reaches `main` only after the tests passed on another branch.

## Not financial advice

Everything here is a mechanical reading of past prices. A detected pattern is not a
recommendation to buy or sell anything.
