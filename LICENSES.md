# Licences and usage limits

This project is for **personal, non-commercial research**. It is published as source
code only: no market data, and no text from the books it follows.

| Component | Licence | Practical limits |
|---|---|---|
| **TradingView MCP** (hosted service) | TradingView Terms of Use | Requires a paid TradingView plan (Essential or higher). Public beta: tool names and schemas may change. OAuth 2.1, no API key. The data it returns is for the account holder's own use. This repository holds none of it: `data/` and `logs/` are gitignored. The website binds to 127.0.0.1. **The owner chose (2026-09-23) to expose the site publicly through a VS Code tunnel, knowing this conflicts with that limit and puts the TradingView account at risk**; closing the tunnel ends it. |
| **Alpaca Market Data API** (hosted service, Basic plan) | Alpaca's terms and market data agreement | Free account and key. 200 requests a minute; the latest 15 minutes are held back. Personal, non-commercial use; whether derived charts may be shown to a group was not confirmed. No data is stored here. |
| **Yahoo Finance chart endpoint** | Yahoo's terms of service | Unofficial: no key, no promise, may change or refuse. Used only behind Alpaca. No data is stored here. |
| **Finnhub API** (hosted service, free plan) | Finnhub's terms | Free key, personal use. Only profiles of new listings, a few a week. |
| **Nasdaq Trader symbol directory** | Published by Nasdaq | Public files with tickers and names; no key. |
| **mcp** (Python SDK) 2.2.0 | MIT | Client library only; TradingView's terms govern the data. |
| **Claude Code** (the owner's subscription) | Anthropic's terms | Writes the channel posts of the simulated members, which the site labels as AI agents; run from a normal terminal (`run.py --channels`). No API key is used. |
| **pandas**, **numpy**, **pyarrow**, **PyYAML** | BSD-3-Clause / BSD-3-Clause / Apache-2.0 / MIT | — |
| **Code taken from market-research-pipeline** (TradingView client, contracts, market calendar) | Same author | Copied, not a dependency. |
| **Starlette**, **uvicorn** (tests; they come with mcp) | BSD-3-Clause | A small local server in the MCP client tests. (FastAPI, Jinja2 and httpx went with the website, removed 2026-09-27.) |
| **Fonts**: Noto (Hebrew), IBM Plex Mono | SIL Open Font License 1.1 | Installed on the GitHub runner (apt) to draw the Telegram charts; not stored in the repo. |
| **Heebo** font (`tascreen/fonts/`) | SIL Open Font License 1.1 (`Heebo-OFL.txt` beside it) | Stored in the repo (the licence allows redistribution with its text) so the morning digest's picture looks the same on the runner and here. |


## Bulkowski's books

The pattern definitions follow Thomas N. Bulkowski:

- *Encyclopedia of Chart Patterns*
- *Encyclopedia of Candlestick Charts*

His website, thepatternsite.com, is also used as a reference. Both books are under
copyright. This repository therefore contains **only our own wording** of each
identification rule and its parameters, with a reference to the chapter or page. It
contains **no quoted text and none of the books' performance statistics**. Parameters
not yet checked against the book are flagged `confirmed_from_book: false`.

## Not financial advice

Everything the screener shows is a mechanical reading of past prices. A measure-rule
target is the book's rule of thumb applied to a pattern's height, not a forecast. A
detected pattern is not a recommendation to buy or sell anything.

## Claude Code skills (.claude/skills)

`market-news-analyst`, `market-breadth-analyzer`, `sector-analyst` and `market-environment-analysis`
come from https://github.com/tradermonty/claude-trading-skills under the MIT License
(copyright TraderMonty); the license text is in `.claude/skills/LICENSE-tradermonty.txt`.
