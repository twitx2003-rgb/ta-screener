// The last prices of the owner's list on the screen, from Yahoo's chart endpoint: the source the
// bot itself falls back to (tascreen/market/sources.py). Not an official API: a stock without an
// answer is left out, and the screen keeps the last close it has.
"use strict";
const CHART = "https://query1.finance.yahoo.com/v8/finance/chart/", WAIT_MS = 4000, TOGETHER = 12, GIVE_UP = 6;

async function one(ticker) {
  const answer = await fetch(CHART + encodeURIComponent(ticker.replace(".", "-")) + "?range=1d&interval=1d",
                             {headers: {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}, signal: AbortSignal.timeout(WAIT_MS)});
  if (answer.status !== 200) return null;
  const meta = (((await answer.json()).chart || {}).result || [{}])[0].meta || {};
  const price = meta.regularMarketPrice, before = meta.chartPreviousClose, at = meta.regularMarketTime;
  return price > 0 && before > 0 && at > 0 ? [price, Math.round((price / before - 1) * 1e4) / 100, at] : null;
}

// ticker -> [price, change %, when (seconds)]
async function quotes(tickers) {
  const out = {}, queue = [...tickers];
  let failed = 0;
  await Promise.all(Array.from({length: TOGETHER}, async () => {
    while (queue.length && failed < GIVE_UP) {
      const ticker = queue.shift(), got = await one(ticker).catch(() => null);
      if (got) { out[ticker] = got; failed = 0; } else failed++;
    }
  }));
  return out;
}
module.exports = {quotes};
