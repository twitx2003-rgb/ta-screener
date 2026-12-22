"""The bot's own market data, in place of TradingView (owner, 2026-12-22: "stop talking to
TradingView and build an alternative that fits everything the bot does").

    http.py       JSON over HTTP: pacing, one retry on a 429, typed errors, no keys in them
    sources.py    Alpaca's free plan (the whole US market, all but the latest 15 minutes),
                  and behind it Yahoo's chart endpoint (unofficial; no pre-market volume)
    client.py     MarketClient: answers the same tool calls the TradingView client answers,
                  so nothing above it changes
    lists.py      the owner's lists and the bot's setups list, kept in the private state repo
    companies.py  the universe: market caps carried by the price, new listings from Finnhub
    shadow.py     the nightly comparison with TradingView, and the switch after enough good nights

`prices.source` in config.yaml: "tradingview", "market", or "auto" (TradingView until
`prices.good_nights` nights in a row agreed, then this package).
"""
