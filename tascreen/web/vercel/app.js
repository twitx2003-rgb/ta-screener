// The owner's app (tascreen/web/app/), its one function: /api/app?op=...
// export.py copies it to api/app.js beside the bot's webhook.
//
// Everything but `login` and `notify` needs the signed cookie (_app/auth.js), and every change
// needs the X-App header too, which another site cannot send. It answers from the private state
// repository (_app/store.js), starts the bot's workflows for what the owner asks (the answer
// comes back as a message in the app, chat "app": to no Telegram chat), and sends the phone's
// notifications (_app/push.js) when a runner says there is a new message.
"use strict";
const auth = require("./_app/auth.js");
const alarms = require("./_app/alarms.js");
const listing = require("./_app/lists.js");
const push = require("./_app/push.js");
const {quotes} = require("./_app/quotes.js");
const store = require("./_app/store.js");

const WORKFLOWS = "https://api.github.com/repos/twitx2003-rgb/ta-screener/actions/workflows/";
const KINDS = ["live", "evening", "opp", "followup", "lists", "market", "news", "analysis", "system", "price", "reports"];
const DEFAULTS = {
  generation: 1,
  kinds: {live: true, evening: true, opp: true, followup: true, lists: true, market: true, analysis: true, system: true, price: true, reports: true},
  news: "all",                                         // "all" | "important" (the red ones) | "off"
  quiet: {on: false, from: "23:30", to: "07:30"},      // Israel time; off: the evening report comes at midnight
};
const DAY = /^\d{4}-\d\d-\d\d$/;
const IMAGE = /^(?:img\/\d{4}-\d\d-\d\d|logos)\/[0-9a-f]{16}\.png$/;
const FILE = /^(?:snapshot|symbols|quotes|logos|analyses|reports|stocks\/[A-Z0])\.json$/;
const QUOTES_MAX = 60;
const AT_ONCE = 30;                                     // stocks in one edit (market/lists.py)
const TICKER = /^[A-Z][A-Z0-9]{0,5}(?:[.-][A-Z])?$/;
const TIME = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
const DEVICES_MAX = 8;

const cache = new Map();                               // this instance's, seconds long
async function cached(name, seconds, load) {
  const have = cache.get(name);
  if (have && have.until > Date.now()) return have.value;
  const value = await load();
  if (cache.size > 100) cache.clear();
  cache.set(name, {value, until: Date.now() + seconds * 1000});
  return value;
}

function keys(env) {
  const clean = (name) => String(env[name] || "").trim();
  return {token: clean("TELEGRAM_BOT_TOKEN"), state: clean("STATE_REPO_TOKEN"), dispatch: clean("GH_DISPATCH_TOKEN")};
}

function merged(saved) {
  const s = {...saved};
  if (s.v !== 2) {                                      // owner, 2026-12-28: "news alerts from the app": the first
    s.v = 2;                                           // default ("important") may be kept with another choice
    if (s.news === "important") s.news = "all";
  }
  return {...DEFAULTS, ...s, kinds: {...DEFAULTS.kinds, ...s.kinds}, quiet: {...DEFAULTS.quiet, ...s.quiet}};
}

const settingsOf = (k, fresh) => {
  if (fresh) cache.delete("settings");
  return cached("settings", 60, async () => merged(await store.json(k.state, "settings.json")));
};

// only what the app may change, and only in the shapes it knows
function cleanSettings(given, before) {
  const out = merged(before), g = given || {};
  for (const kind of Object.keys(DEFAULTS.kinds)) if (typeof (g.kinds || {})[kind] === "boolean") out.kinds[kind] = g.kinds[kind];
  if (["all", "important", "off"].includes(g.news)) out.news = g.news;
  const q = g.quiet || {};
  if (typeof q.on === "boolean") out.quiet.on = q.on;
  if (TIME.test(q.from)) out.quiet.from = q.from;
  if (TIME.test(q.to)) out.quiet.to = q.to;
  return out;
}

function israelTime(now) {
  return new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Jerusalem", hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).format(now);
}

function isQuiet(quiet, now) {
  if (!quiet.on || quiet.from === quiet.to) return false;
  const t = israelTime(now);
  return quiet.from < quiet.to ? t >= quiet.from && t < quiet.to : t >= quiet.from || t < quiet.to;
}

function wanted(settings, message, now) {
  if (["analysis", "price"].includes(message.kind)) return settings.kinds[message.kind];      // the owner asked for it: quiet hours too
  if (isQuiet(settings.quiet, now)) return false;
  if (message.kind === "news") return settings.news === "all" || (settings.news === "important" && message.level >= 3);
  return settings.kinds[message.kind] !== false;
}

async function deliver(k, message, devices, now) {
  const gone = [];
  let sent = 0;
  await Promise.all(devices.map(async (d) => {
    try {
      const status = await push.send(k.token, d, message, {now, urgent: ["live", "analysis", "price"].includes(message.kind)});
      if (status === 404 || status === 410) gone.push(d.endpoint);
      else if (status >= 200 && status < 300) sent++;
    } catch { /* one phone out of reach does not cost the others */ }
  }));
  if (gone.length) {
    await store.update(k.state, "devices.json", (have) => (have || []).filter((d) => !gone.includes(d.endpoint)));
  }
  return sent;
}

async function dispatch(k, workflow, inputs) {
  const answer = await fetch(WORKFLOWS + workflow + "/dispatches", {
    method: "POST",
    headers: {"Authorization": `Bearer ${k.dispatch}`, "Accept": "application/vnd.github+json",
              "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ta-screener-app"},
    body: JSON.stringify({ref: "main", inputs}),
  });
  if (answer.status !== 204) return [502, {error: "start", message: "הבקשה לא יצאה לדרך. נסה שוב בעוד דקה."}];
  return [202, {ok: true}];
}

function days(from, count) {
  const out = [], at = new Date(from + "T12:00:00Z");
  for (let i = 0; i < count; i++) { out.push(at.toISOString().slice(0, 10)); at.setUTCDate(at.getUTCDate() - 1); }
  return out;
}

const READS = {
  // the messages of up to seven days back from `day`, newest first
  async feed(k, q) {
    if (!DAY.test(q.day || "")) return [400, {error: "day"}];
    const count = Math.min(7, Math.max(1, parseInt(q.count, 10) || 1));
    const found = await Promise.all(days(q.day, count).map((d) =>
      cached("feed " + d, 10, () => store.json(k.state, `feed/${d}.json`))));
    return [200, {items: found.flatMap((x) => (x || []).slice().reverse())}];
  },
  async file(k, q) {
    if (!FILE.test(q.path || "")) return [400, {error: "path"}];
    return [200, await cached("file " + q.path, q.path === "analyses.json" ? 15 : 120, () => store.json(k.state, q.path))];
  },
  async market(k) {
    return [200, await cached("market", 60, () => store.json(k.state, "data/market/latest.json", "main"))];
  },
  // the owner's own lists: the branch the bot edits, before its first edit the last copy (market/lists.py)
  async lists(k, q) {
    if (q.fresh) cache.delete("lists");
    const data = await cached("lists", 5, async () =>
      await store.json(k.state, "lists.json", "lists") || await store.json(k.state, "data/lists.json", "main"));
    return [200, listing.shown(data)];
  },
  async alarms(k) {
    return [200, alarms.shown(await cached("alarms", 5, () => store.json(k.state, "price_alerts.json", "lists")))];
  },
  async quotes(k, q) {
    const tickers = [...new Set(String(q.symbols || "").split(","))].filter((t) => TICKER.test(t)).slice(0, QUOTES_MAX);
    if (!tickers.length) return [400, {error: "symbols"}];
    return [200, {quotes: await cached("quotes " + tickers.join(), 45, () => quotes(tickers))}];
  },
  async settings(k) {
    const s = await settingsOf(k, true);
    return [200, {settings: {kinds: s.kinds, news: s.news, quiet: s.quiet}, pushKey: push.vapid(k.token).publicKey}];
  },
};

const WRITES = {
  async settings(k, body) {
    const saved = await store.update(k.state, "settings.json", (before) => cleanSettings(body, before));
    cache.delete("settings");
    return [200, {settings: {kinds: saved.kinds, news: saved.news, quiet: saved.quiet}}];
  },
  async subscribe(k, body) {
    const s = body.subscription;
    if (!push.goodSubscription(s)) return [400, {error: "subscription", message: "הדפדפן הזה לא תומך בהתראות."}];
    const mine = {endpoint: s.endpoint, keys: {p256dh: s.keys.p256dh, auth: s.keys.auth}, since: new Date().toISOString()};
    await store.update(k.state, "devices.json", (have) => {
      const known = (have || []).find((d) => d.endpoint === mine.endpoint);
      if (known && known.keys.auth === mine.keys.auth) return null;
      return [...(have || []).filter((d) => d.endpoint !== mine.endpoint), mine].slice(-DEVICES_MAX);
    });
    return [200, {ok: true}];
  },
  async unsubscribe(k, body) {
    await store.update(k.state, "devices.json", (have) => {
      const left = (have || []).filter((d) => d.endpoint !== body.endpoint);
      return have && left.length < have.length ? left : null;
    });
    return [200, {ok: true}];
  },
  async test(k, body, now) {
    const devices = (await store.json(k.state, "devices.json") || []).filter((d) => d.endpoint === body.endpoint);
    const sent = await deliver(k, {kind: "analysis", title: "ההתראות עובדות", body: "כך תיראה הודעה מהבוט."}, devices, now);
    return sent ? [200, {ok: true}] : [502, {error: "push", message: "ההתראה לא הגיעה לטלפון. כבה והפעל את ההתראות ונסה שוב."}];
  },
  async analyse(k, body) {
    const symbol = String(body.symbol || "").toUpperCase();
    if (!TICKER.test(symbol)) return [400, {error: "symbol", message: "זה לא סימול של מניה. נסה למשל NVDA."}];
    return dispatch(k, "analyst.yml", {symbol, chat: "app", quiet: ""});
  },
  async ask(k, body) {
    const question = String(body.question || "").replace(/\s+/g, " ").trim();
    if (question.length < 4 || question.length > 300) return [400, {error: "question", message: "כתוב שאלה של עד 300 תווים."}];
    return dispatch(k, "ask.yml", {question, chat: "app", message: ""});
  },
  // "tell me when it crosses this price": above or below is told by the price now
  async alarm(k, body) {
    let edit = {what: body.what, id: body.id, price: body.price}, now = 0;
    if (body.what === "add") {
      const ticker = String(body.ticker || "").toUpperCase();
      if (!TICKER.test(ticker)) return [400, {error: "symbol", message: "זה לא סימול של מניה."}];
      const path = `stocks/${ticker[0]}.json`, [shard, analyses, live] = await Promise.all([cached("file " + path, 120, () => store.json(k.state, path)),
        cached("file analyses.json", 15, () => store.json(k.state, "analyses.json")), quotes([ticker])]);
      const one = (shard || {})[ticker] || ((analyses || {})[ticker] || {}).stock || {};
      edit.symbol = one.symbol;
      now = live[ticker] ? live[ticker][0] : one.close;
    }
    try {
      const saved = await store.update(k.state, "price_alerts.json", (before) => alarms.change(before, edit, now), "lists", "price alerts set in the app");
      cache.delete("alarms");
      return [200, alarms.shown(saved)];
    } catch (error) {
      if (error instanceof listing.Refused) return [400, {error: "alarm", message: error.message}];
      throw error;
    }
  },
  // the owner's lists, changed at once (_app/lists.js). A ticker the bot's data does not know is
  // looked up by a workflow, which also makes the analysis of a stock that has none.
  async list(k, body) {
    let edit = body, unknown = [], bare = [];
    if (body.what === "add" && Array.isArray(body.tickers)) {
      const tickers = [...new Set(body.tickers.map((s) => String(s).toUpperCase()))];
      if (!tickers.length || tickers.length > AT_ONCE || !tickers.every((s) => TICKER.test(s))) return [400, {error: "symbol", message: "זה לא סימול של מניה."}];
      const known = await Promise.all(tickers.map(async (t) => {
        const path = `stocks/${t[0]}.json`, shard = await cached("file " + path, 120, () => store.json(k.state, path));
        return ((shard || {})[t] || {}).symbol;
      }));
      unknown = tickers.filter((_, i) => !known[i]);
      edit = {...body, symbols: known.filter(Boolean)};
      const done = await cached("file analyses.json", 15, () => store.json(k.state, "analyses.json")) || {};
      bare = edit.symbols.filter((s) => !done[s.split(":")[1]]);
    }
    try {
      let saved = null;
      if (edit.what !== "add" || edit.symbols.length) {
        const first = await store.json(k.state, "lists.json", "lists") ? null : await store.json(k.state, "data/lists.json", "main");
        saved = await store.update(k.state, "lists.json", (before) => listing.change(before || first, edit), "lists", "lists edited in the app");
        cache.set("lists", {value: saved, until: Date.now() + 5000});
      }
      if (unknown.length || bare.length) {
        const [status, answer] = await dispatch(k, "lists.yml", {text: JSON.stringify({list: String(body.list), add: unknown, analyse: bare})});
        if (status !== 202 && unknown.length) return [status, answer];
      }
      return [200, {...(saved ? listing.shown(saved) : (await READS.lists(k, {}))[1]), coming: unknown}];
    } catch (error) {
      if (error instanceof listing.Refused) return [400, {error: "list", message: error.message}];
      throw error;
    }
  },
  // every device: their cookies stop, and the notifications too
  async "logout-all"(k) {
    await store.update(k.state, "settings.json", (before) => ({...merged(before), generation: merged(before).generation + 1}));
    await store.update(k.state, "devices.json", (have) => (have && have.length ? [] : null));
    cache.clear();
    return [200, {ok: true}, {"Set-Cookie": auth.cookie("", 0)}];
  },
};

async function notify(k, body, now) {
  if (!auth.goodSignature(k.token, body, now)) return [403, {error: "signature"}];
  const message = JSON.parse(body.payload);
  if (!KINDS.includes(message.kind)) return [400, {error: "kind"}];
  if (!wanted(await settingsOf(k), message, now)) return [200, {sent: 0, held: true}];
  return [200, {sent: await deliver(k, message, await store.json(k.state, "devices.json") || [], now)}];
}

// [status, body (an object, or a Buffer: a picture), headers]
async function handle(req, env, now = Date.now()) {
  const k = keys(env), q = req.query || {}, op = String(q.op || ""), body = req.body || {}, h = req.headers || {};
  if (!k.token || !k.state) return [503, {error: "setup", message: "האפליקציה עוד לא מחוברת לנתונים."}];
  if (req.method === "POST" && op === "notify") return notify(k, body, now);
  if (req.method === "POST" && h["x-app"] !== "1") return [403, {error: "origin"}];
  if (req.method === "POST" && op === "login") {
    if (!auth.goodCode(k.token, body.code, now)) {
      return [401, {error: "code", message: "הקוד לא נכון או שעבר זמנו. כתוב לבוט אפליקציה ותקבל קוד חדש."}];
    }
    return [200, {ok: true}, {"Set-Cookie": auth.cookie(auth.session(k.token, (await settingsOf(k, true)).generation, now))}];
  }
  const who = auth.sessionOf(k.token, h.cookie, now);
  if (!who || who.generation !== (await settingsOf(k)).generation) return [401, {error: "login"}];
  if (req.method === "POST") {
    if (op === "logout") return [200, {ok: true}, {"Set-Cookie": auth.cookie("", 0)}];
    return Object.hasOwn(WRITES, op) ? WRITES[op](k, body, now) : [404, {error: "op"}];
  }
  if (req.method !== "GET") return [405, {error: "method"}];
  if (op === "image") {
    const picture = IMAGE.test(q.path || "") ? await store.raw(k.state, q.path) : null;
    return picture ? [200, picture, {"Content-Type": "image/png", "Cache-Control": "private, max-age=31536000, immutable"}]
      : [404, {error: "image"}];
  }
  if (!Object.hasOwn(READS, op)) return [404, {error: "op"}];
  const [status, data] = await READS[op](k, q);
  // a phone in use stays signed in: the cookie is renewed in its last three months
  const renew = who.until - now / 1000 < auth.SESSION_S / 2 ? {"Set-Cookie": auth.cookie(auth.session(k.token, who.generation, now))} : {};
  return [status, data, renew];
}

module.exports = async (req, res) => {
  let answer;
  try {
    answer = await handle(req, process.env);
  } catch (error) {
    console.error("app: " + error.name);              // the class name only: no data in a log
    answer = [502, {error: "source", message: "הנתונים לא זמינים כרגע. נסה שוב בעוד רגע."}];
  }
  const [status, body, headers = {}] = answer;
  res.setHeader("Cache-Control", "private, no-store");
  for (const [name, value] of Object.entries(headers)) res.setHeader(name, value);
  if (Buffer.isBuffer(body)) res.status(status).send(body); else res.status(status).json(body);
};
module.exports.handle = handle;
module.exports.wanted = wanted;
module.exports.merged = merged;
