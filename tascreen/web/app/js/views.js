// The screens. Each gets its parameters and returns an element; `main.js` puts it on the page.
import {slides} from "./swipe.js";
import {again, feed, file, forget, get, imageUrl, learn, post} from "./api.js";
import {bars, dayTrack, marketNow, marketWords, rail, spark, stockChart} from "./charts.js";
import {badge, clock, dayKey, dayName, el, icon, isNumber, move, num, percent, price, shortDay, ticker, toast} from "./dom.js";
import {device} from "./push.js";
import {about, inline, lineOf, mentions, rich, stories, summary, withoutTitle} from "./text.js";

export const KINDS = {live: "פריצה", opp: "הזדמנות", followup: "מעקב", evening: "דוח הערב", lists: "הרשימה", market: "השוק",
                      news: "חדשות", analysis: "תשובה", system: "הבוט"};
const FILTERS = [["", "הכול"], ["live", "פריצות"], ["opp", "הזדמנויות"], ["followup", "יציאות ויעדים"], ["evening", "דוח הערב"],
                 ["market", "השוק"], ["lists", "הרשימה"], ["analysis", "ניתוחים"], ["system", "הבוט"]];
const INDEXES = [["SPY", "S&P 500", "500", 5], ["QQQ", "נאסד״ק 100", "100", 0], ["DIA", "דאו ג׳ונס", "30", 6], ["IWM", "ראסל 2000", "2K", 4]];

const maybe = (promise) => promise.catch((error) => { if (error.status === 401) throw error; return null; });
const section = (title, more, ...children) => el("section", {}, el("div", {class: "head"}, el("h2", {}, title), more || ""), children);
const link = (href, text) => el("a", {class: "more", href}, text);
const empty = (title, text, ...more) => el("div", {class: "empty"}, el("h2", {}, title), el("p", {}, text), more);
const stockLink = (t, ...children) => el("a", {href: "#/stock/" + t, class: "stock-link marked"}, badge(t), ticker(t), children);

const listed = (t, name) => el("a", {href: "#/stock/" + t, class: "stock-link"}, badge(t), ticker(t), el("span", {class: "name"}, name || ""));

function picture(path, alt) {
  const src = imageUrl(path);
  if (!src) return "";
  return el("button", {class: "picture", type: "button", "aria-label": "הגדלת הגרף", on: {click: () => zoom(src, alt)}},
    el("img", {src, alt, width: 760, height: 440, loading: "lazy", decoding: "async"}));
}
function zoom(src, alt) {
  const box = document.getElementById("viewer"), img = el("img", {src, alt});
  img.addEventListener("click", () => img.classList.toggle("near"));
  box.replaceChildren(el("button", {class: "icon-button", type: "button", "aria-label": "סגירה", on: {click: () => box.close()}}, icon("close")),
    el("div", {class: "stage", dir: "ltr"}, img), el("p", {}, "לחיצה על הגרף מקרבת"));
  box.showModal();
}

// ------------------------------------------------------------------ messages
function row(item) {
  const {title, rest} = summary(item), first = (item.images || [])[0], src = first && imageUrl(first);
  return el("li", {}, el("a", {class: "row", href: "#/item/" + item.id},
    el("span", {class: "side"}, el("time", {datetime: item.at}, clock(item.at)), about(item) ? badge(about(item)) : ""),
    el("span", {class: "words"}, el("span", {class: "kind " + item.kind}, KINDS[item.kind] || ""), el("strong", {}, inline(title)), rest ? el("span", {class: "rest"}, inline(rest)) : ""),
    src ? el("img", {class: "thumb", src, alt: "", width: 84, height: 60, loading: "lazy"}) : ""));
}
function byDay(items, draw, className) {
  const days = [];
  for (const x of items) {
    const key = dayKey(x.at);
    if (!days.length || days[days.length - 1][0] !== key) days.push([key, []]);
    days[days.length - 1][1].push(x);
  }
  return days.map(([key, all]) => el("section", {class: "day"}, el("h2", {class: "day-name"}, dayName(key)), el("ul", {class: className}, all.map(draw))));
}
function olderButton(redraw) {
  return el("button", {class: "wide", type: "button", on: {click: async (e) => {
    const button = e.currentTarget;
    button.disabled = true;
    button.textContent = "טוען…";
    try {
      if (!await feed.older()) toast("אין הודעות בשבוע שלפני זה.");
    } catch (error) { toast(error.message); }
    redraw();
  }}}, "עוד שבוע אחורה");
}

// ------------------------------------------------------------------ today
export async function today() {
  const [snapshot, market] = await Promise.all([maybe(file("snapshot.json")), maybe(get("market")), feed.ready()]);
  const all = feed.all(), now = Date.now(), state = marketNow(snapshot && snapshot.sessions, now);
  const [title, when] = marketWords(state, now);
  const recent = all.filter((x) => x.kind !== "news" && now - Date.parse(x.at) < 36 * 36e5);
  const news = all.filter((x) => x.kind === "news" && now - Date.parse(x.at) < 72 * 36e5).flatMap(stories).slice(0, 5);
  const moves = (market && market.indexes) || {}, known = INDEXES.filter(([t]) => isNumber(moves[t]));
  const flow = snapshot && snapshot.flow, table = (snapshot && snapshot.results && snapshot.results.table) || [];
  return el("div", {class: "today"},
    el("section", {class: "hero " + (state && state.open ? "open" : "closed")},
      el("h2", {}, title), el("p", {}, when), state ? dayTrack(state, all, now) : "",
      known.length ? el("dl", {class: "indexes", tabindex: "0", "aria-label": "המדדים"}, known.map(([t, name, mark, tone]) => el("div", {}, el("dt", {}, name), el("dd", {}, move(moves[t], 1)), el("span", {class: "badge b" + tone, "aria-hidden": "true"}, mark)))) : "",
      known.length ? el("p", {class: "small"}, `${market.moment === "pre-market" ? "לפני הפתיחה" : "במסחר"}, ${dayKey(market.at) === dayKey() ? "" : shortDay(dayKey(market.at)) + " "}${clock(market.at)}. המחירים באיחור של כ-15 דקות.`) : ""),
    section("מה קרה", link("#/alerts", "כל ההתראות"), recent.length ? el("ul", {class: "rows"}, recent.slice(0, 6).map(row))
      : el("p", {class: "quiet"}, "אין הודעות מהיממה האחרונה. פריצה, הזדמנות או דוח יופיעו כאן ברגע שיישלחו.")),
    news.length ? section("חדשות אחרונות", link("#/news", "כל החדשות"), el("ul", {class: "stories"}, news.map((s) => story(s, true)))) : "",
    flow && flow.leading.length ? section("לאן הכסף זורם", "",
      el("p", {class: "note"}, "הענפים המובילים, שינוי בשלושה חודשים. הקו הדק הוא מדד S&P 500: ", num(percent(flow.market.r63, 0)), "."),
      bars(flow.leading.slice(0, 6), flow.market.r63),
      isNumber(snapshot.breadth) ? el("p", {class: "note"}, num(snapshot.breadth + "%"), " מהמניות במעקב נסחרות מעל ממוצע 150 יום.") : "",
      flow.stocks.length ? el("p", {class: "chips"}, flow.stocks.slice(0, 8).map((s) => el("a", {href: "#/stock/" + s.ticker, class: "stock-link"}, badge(s.ticker), ticker(s.ticker)))) : "") : "",
    table.length ? section("איך הלך למה ששלחנו", "", results(table), openItems(snapshot.results.items)) : "",
    snapshot ? el("p", {class: "small foot"}, `נתוני הסגירה של ${shortDay(snapshot.day)}. לא ייעוץ השקעות.`) : "");
}
function results(table) {
  return el("div", {class: "scroll"}, el("table", {}, el("caption", {}, "ארבעה שבועות אחרונים, בממוצע למניה"),
    el("thead", {}, el("tr", {}, ["מה שלחנו", "מניות", "תוצאה", "המדד", "בעלייה"].map((t) => el("th", {scope: "col"}, t)))),
    el("tbody", {}, table.map((r) => el("tr", {}, el("th", {scope: "row"}, r.name), el("td", {}, num(String(r.n))), el("td", {}, move(r.pct)), el("td", {}, move(r.market)), el("td", {}, num(`${r.up}/${r.n}`)))))));
}
function openItems(items) {
  if (!items.length) return "";
  const state = {exit: "יצאה", target: "הגיעה ליעד"};
  return el("details", {}, el("summary", {}, `כל המניות (${items.length})`), el("ul", {class: "results"}, items.map((x) => el("li", {},
    stockLink(x.ticker), el("span", {class: "about"}, `${x.kind_he}, ${shortDay(x.day)}`), el("span", {class: "state " + (x.event || "")}, state[x.event] || "פתוחה"), move(x.pct)))));
}

// ------------------------------------------------------------------ alerts and one message
export async function alerts({query}) {
  await feed.ready();
  const kind = query.get("kind") || "", box = el("div", {class: "alerts"});
  const draw = () => {
    const items = feed.all().filter((x) => (kind ? x.kind === kind : x.kind !== "news"));
    box.replaceChildren(
      el("div", {class: "filters", role: "group", "aria-label": "סינון"}, FILTERS.map(([key, name]) =>
        el("a", {href: "#/alerts" + (key ? "?kind=" + key : ""), "aria-current": key === kind ? "true" : null}, name))),
      ...(items.length ? byDay(items, row, "rows") : [empty("אין כאן הודעות", "בימים שנטענו לא נשלחה הודעה כזאת. אפשר לטעון שבוע אחורה.")]), olderButton(draw));
  };
  draw();
  return box;
}

export async function message({id}) {
  const item = await feed.open(id);
  if (!item) return empty("ההודעה לא נמצאה", "הודעות נשמרות 60 יום.", link("#/alerts", "לכל ההתראות"));
  if (item.kind === "news") return el("ul", {class: "stories one"}, stories(item).map((s) => story(s)));
  const {title} = summary(item);
  return el("article", {class: "message"},
    el("p", {class: "small"}, `${KINDS[item.kind] || ""}, ${dayName(dayKey(item.at))} ${clock(item.at)}`), el("h2", {}, inline(title)),
    (item.images || []).length === 1 ? picture(item.images[0], title) : "", rich(withoutTitle(item.html)),
    (item.images || []).length > 1 ? el("div", {class: "pictures"}, item.images.map((p) => picture(p, title))) : "");
}

// ------------------------------------------------------------------ news
const LEVELS = {3: "חשוב מאוד", 2: "חשוב", 1: ""};
function story(s, short) {
  const picked = s.images.filter(Boolean);
  return el("li", {class: "story level" + s.level},
    el("p", {class: "small"}, el("time", {datetime: s.at}, clock(s.at)), LEVELS[s.level] ? el("b", {}, LEVELS[s.level]) : ""),
    el("p", {class: "headline"}, lineOf(s.head)), s.body.map((l) => el("p", {}, lineOf(l))),
    s.why && !short ? el("p", {class: "why"}, lineOf(s.why)) : "",
    !short ? picked.map((p) => picture(p, s.picture || "תמונה מהידיעה")) : "", s.picture && !short ? el("p", {class: "small"}, lineOf(s.picture)) : "");
}
export async function news({query}) {
  await feed.ready();
  const only = query.get("level") === "3", box = el("div", {class: "news"});
  const draw = () => {
    const items = feed.all().filter((x) => x.kind === "news").flatMap(stories).filter((s) => !only || s.level === 3);
    box.replaceChildren(
      el("div", {class: "filters", role: "group", "aria-label": "סינון"}, el("a", {href: "#/news", "aria-current": only ? null : "true"}, "הכול"),
        el("a", {href: "#/news?level=3", "aria-current": only ? "true" : null}, "חשוב מאוד")),
      ...(items.length ? byDay(items, (s) => story(s), "stories") : [empty("אין חדשות", "הבוט קורא חדשות מ-07:00 עד 03:00.")]), olderButton(draw));
  };
  draw();
  return box;
}

// ------------------------------------------------------------------ the lists
function segments(mine) {
  return el("div", {class: "segments", role: "group", "aria-label": "איזו רשימה"},
    el("a", {href: "#/list", "aria-current": mine ? null : "true"}, "של הבוט"), el("a", {href: "#/list?mine=1", "aria-current": mine ? "true" : null}, "שלי"));
}
export async function list({query}) {
  if (query.get("mine")) return el("div", {}, segments(true), await myLists());
  const [snapshot, done] = await Promise.all([maybe(file("snapshot.json")), maybe(file("analyses.json"))]), data = snapshot && snapshot.list;
  if (!data || !data.entries.length) return el("div", {}, segments(false), empty("הרשימה עוד ריקה", "הבוט מעדכן אותה כל לילה אחרי דוח הערב."));
  const near = data.entries.filter((e) => e.at_line), rest = data.entries.filter((e) => !e.at_line), cards = (some) => el("ul", {class: "cards"}, some.map((e) => card(e, done)));
  return el("div", {}, segments(false),
    el("p", {class: "note"}, `${data.entries.length} מניות, אחרי הסגירה של ${shortDay(data.day)}.`),
    near.length ? section("על קו הפריצה", el("span", {class: "small"}, "הקרובות למעלה"), cards(near)) : "",
    rest.length ? section(near.length ? "עוד ברשימה" : "ברשימה", el("span", {class: "small"}, "החדשות למעלה"), cards(rest)) : "",
    data.left.length ? section("יצאו הלילה", "", el("ul", {class: "left"}, data.left.map((x) => el("li", {}, stockLink(x.ticker), el("span", {}, x.reason))))) : "");
}
function card(e, done) {
  return el("li", {class: "card"},
      el("a", {class: "card-link", href: "#/stock/" + e.ticker}, badge(e.ticker), el("span", {class: "who"}, ticker(e.ticker), el("span", {class: "name"}, e.name || "")),
        spark(e.spark), el("span", {class: "quote"}, num(price(e.close)), move(e.change, 2))),
      el("p", {class: "reason"}, el("b", {}, e.kind_he), e.text ? `: ${e.text}` : "", el("span", {class: "small"}, ` מאז ${shortDay(e.since)}${e.mine ? ", מהרשימות שלך" : ""}`)),
      isNumber(e.from_line) ? el("p", {class: "from-line" + (e.at_line ? " near" : "")}, num(percent(Math.abs(e.from_line)).replace("+", "")), e.from_line < 0 ? " מתחת לקו הפריצה" : " מעל קו הפריצה") : "",
      rail(e), done && done[e.ticker] ? readAnalysis(e.ticker, done[e.ticker]) : el("a", {class: "read-more", href: "#/stock/" + e.ticker}, "לניתוח של ", ticker(e.ticker)));
}
// the night's technical analysis of a stock on a list, behind its button
const LIGHTS = {green: "good", red: "bad", up: "good", down: "bad"};
function analysisOf(symbol, a) {
  return el("div", {class: "analysis"},
    a.image ? picture(a.image, `הגרף של ${symbol} עם הרמות מהניתוח`) : "",
    a.parts.map((p) => p.part === "headline" ? el("p", {class: "headline " + (LIGHTS[p.signal] || "")}, p.text)
      : el("div", {class: "part " + (LIGHTS[p.signal] || "")}, el("h3", {}, p.title), el("p", {}, p.text))),
    el("p", {class: "small"}, `לפי הסגירה של ${shortDay(a.day)}. לא ייעוץ השקעות.`));
}
function readAnalysis(symbol, a) {
  const box = el("details", {class: "read", on: {toggle: () => { if (box.open && box.children.length === 1) box.append(analysisOf(symbol, a)); }}}, el("summary", {}, "הניתוח של ", ticker(symbol)));
  return box;
}

// The bot changes the lists, in about a minute; the screen shows the change at once and looks for it.
// A new stock's analysis comes a minute after it.
const edits = new Map(), expected = new Map(), EDIT_MS = 5 * 60000;           // symbol -> {what, at}; symbol -> when it was added
const AT_ONCE = 30, SYMBOL = /^[A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?$/;
let looking = 0;
function lookAgain() {
  clearTimeout(looking);
  looking = setTimeout(async () => {
    await Promise.all([again("lists"), expected.size ? again("file", {path: "analyses.json"}) : null]);
    for (const [symbol, at] of expected) if (Date.now() - at > EDIT_MS) expected.delete(symbol);
    if (edits.size || expected.size) lookAgain();
  }, 20000);
}
async function edit(what, symbols) {
  const mine = {what, at: Date.now()}, many = symbols.length > 1;
  for (const s of symbols) edits.set(s, mine);
  toast(what === "add" ? (many ? `${symbols.length} מניות בדרך לרשימה` : `${symbols[0]} בדרך לרשימה`) : `${symbols[0]} יצאה מהרשימה`);
  try {
    await post("list", {what, symbols});
    for (const s of symbols) { if (what === "add") expected.set(s, mine.at); else expected.delete(s); }
    lookAgain();
    return true;
  } catch (error) {
    for (const s of symbols) if (edits.get(s) === mine) edits.delete(s);
    toast(error.message);
    return false;
  }
}
async function myLists() {
  const box = el("div", {}), [{lists}, symbols, done] = await Promise.all([get("lists"), maybe(file("symbols.json")), maybe(file("analyses.json"))]);
  const names = new Map(symbols || []), shown = lists.map((one) => ({name: one.name, tickers: one.symbols.map((s) => s.split(":").pop())}));
  for (const [t, a] of Object.entries(done || {})) if (a.stock && a.stock.name && !names.get(t)) names.set(t, a.stock.name);
  const has = new Set(shown.flatMap((one) => one.tickers));
  for (const [symbol, e] of edits) if ((e.what === "add") === has.has(symbol) || Date.now() - e.at > EDIT_MS) edits.delete(symbol);
  for (const symbol of expected.keys()) if (done && done[symbol]) expected.delete(symbol);
  const input = el("input", {id: "add", name: "symbol", type: "text", dir: "ltr", autocomplete: "off", autocapitalize: "characters", spellcheck: "false", placeholder: "NVDA, AMD…", maxlength: 200, "aria-describedby": "add-help"});
  const remove = (symbol) => {
    const mine = {what: "remove", at: Date.now()};
    edits.set(symbol, mine);
    draw();
    const timer = setTimeout(async () => { if (edits.get(symbol) === mine && !await edit("remove", [symbol])) draw(); }, 5000);     // time to undo
    toast(`${symbol} תצא מהרשימה`, {name: "ביטול", run: () => { clearTimeout(timer); edits.delete(symbol); draw(); }});
  };
  const leaves = (t) => edits.has(t) && edits.get(t).what === "remove";
  const draw = () => {
    const coming = [...edits].filter(([, e]) => e.what === "add").map(([t]) => t);
    const full = shown.map((one) => ({name: one.name, tickers: one.tickers.filter((t) => !leaves(t)).sort()})).filter((one) => one.tickers.length);
    box.replaceChildren(
      el("form", {class: "add", on: {submit: async (e) => {
        e.preventDefault();
        const wanted = [...new Set(input.value.toUpperCase().replaceAll("-", ".").replaceAll("$", "").split(/[\s,;]+/).filter(Boolean))], bad = wanted.find((t) => !SYMBOL.test(t));
        if (!wanted.length || bad) { toast(bad ? `${bad} הוא לא טיקר. כתוב באנגלית, למשל NVDA.` : "כתוב טיקר באנגלית, למשל NVDA."); input.focus(); return; }
        if (wanted.length > AT_ONCE) { toast(`אפשר להוסיף עד ${AT_ONCE} מניות בבת אחת.`); return; }
        const fresh = wanted.filter((t) => !has.has(t) || edits.has(t));
        input.value = "";
        if (!fresh.length) { toast(wanted.length > 1 ? "כולן כבר ברשימה" : `${wanted[0]} כבר ברשימה`); return; }
        const sent = edit("add", fresh);
        draw();
        input.focus();
        if (!await sent) draw();
      }}}, el("label", {for: "add"}, "הוספת מניות לפי טיקר"), input, el("button", {class: "primary", type: "submit"}, "הוסף"),
      el("p", {class: "small", id: "add-help"}, "אפשר כמה יחד, עם רווח או פסיק ביניהן.")),
      coming.length ? section("בדרך לרשימה", el("span", {class: "small"}, "בערך דקה"), el("ul", {class: "mine coming"}, coming.map((t) => el("li", {}, listed(t, names.get(t)))))) : "",
      ...(full.length ? full.map((one) => section(one.name || "הרשימה שלי", "", el("ul", {class: "mine"}, one.tickers.map((t) =>
        el("li", {}, slides(el("div", {class: "slide"}, listed(t, names.get(t)),
          el("button", {class: "icon-button", type: "button", "aria-label": `הוצאת ${t} מהרשימה`, on: {click: () => remove(t)}}, icon("close")),
          done && done[t] ? readAnalysis(t, done[t]) : el("p", {class: "small"}, expected.has(t) ? "הניתוח בהכנה, עוד דקה או שתיים." : "הניתוח יגיע בעדכון הלילה.")), () => remove(t))))))) : coming.length ? [] : [empty("הרשימה ריקה", "כתוב טיקר למעלה. הבוט יעקוב אחרי המניה בזמן המסחר ויכין לה ניתוח.")]),
    );
  };
  draw();
  return box;
}

// ------------------------------------------------------------------ a stock, and a question
let range = 63;                                        // the chart's sessions, as last chosen
const CHECKS = [["template", "במגמה עולה"], ["steady", "עולה ביציבות"], ["rs", "חזקה מ-80% מהשוק"], ["ud", "יותר מסחר בימי עלייה"], ["group", "בענף מוביל"]];
const WAIT = "ta-waiting", WAIT_MS = 6 * 60000;
export const waiting = {
  read() { try { return JSON.parse(sessionStorage.getItem(WAIT) || "null"); } catch { return null; } },
  // `seen`: the answers there already (not by the clock: a phone's may be minutes off)
  start(what) { sessionStorage.setItem(WAIT, JSON.stringify({...what, at: Date.now(), seen: answers().map((x) => x.id)})); },
  end() { sessionStorage.removeItem(WAIT); },
};
const answers = () => feed.all().filter((x) => x.kind === "analysis" && !x.silent);
const answerTo = (w) => answers().find((x) => !w.seen.includes(x.id) && (!w.symbol || mentions(x, w.symbol)));
// what was asked and not answered yet; it looks for the answer every ten seconds
function waitBox(match) {
  const box = el("div", {class: "wait", "aria-live": "polite"});
  const look = async () => {
    const w = waiting.read();
    if (!w || !match(w)) { box.replaceChildren(); return; }
    const found = answerTo(w);
    if (found) {
      waiting.end();
      box.replaceChildren(el("p", {class: "small"}, "התשובה הגיעה"), await message({id: found.id}));
      return;
    }
    if (Date.now() - w.at > WAIT_MS) {
      waiting.end();
      box.replaceChildren(el("p", {class: "note"}, "התשובה מתעכבת. כשתגיע היא תופיע בהתראות."));
      return;
    }
    box.replaceChildren(el("p", {class: "working"}, w.symbol ? `הבוט מנתח את ${w.symbol}. בדרך כלל דקה-שתיים.` : "הבוט בודק את השאלה. בדרך כלל דקה-שתיים."));
    setTimeout(async () => { if (box.isConnected) { await feed.refresh().catch(() => {}); look(); } }, 10000);
  };
  setTimeout(look, 0);
  box.look = look;
  return box;
}

export async function search() {
  const [symbols_] = await Promise.all([maybe(file("symbols.json")), maybe(feed.ready())]), symbols = symbols_ || [], results_ = el("ul", {class: "found", id: "found"});
  const input = el("input", {id: "find", name: "symbol", type: "search", autocomplete: "off", spellcheck: "false", enterkeyhint: "go", placeholder: "סימול או שם באנגלית, למשל NVDA…"});
  const find = () => {
    const text = input.value.trim().toUpperCase();
    if (!text) return [];
    const starts = symbols.filter(([t]) => t.startsWith(text)), named = symbols.filter(([t, n]) => !t.startsWith(text) && n.toUpperCase().includes(text));
    return [...starts, ...named].slice(0, 8);
  };
  const show = () => {
    const found = find(), typed = input.value.trim();
    results_.replaceChildren(...found.map(([t, name]) => el("li", {}, listed(t, name))),
      ...(typed && !found.length ? [el("li", {class: "note"}, "אין מניה כזאת ברשימת הבוט. הוא עוקב אחרי מניות ששוויין מעל 5 מיליארד דולר.")] : []));
  };
  input.addEventListener("input", show);
  const wait = waitBox((w) => !w.symbol);
  const question = el("textarea", {id: "question", name: "question", rows: 3, maxlength: 300, placeholder: "למה הנאסד״ק יורד היום?…"});
  return el("div", {class: "search"},
    el("form", {role: "search", on: {submit: (e) => { e.preventDefault(); const [first] = find(); if (first) location.hash = "#/stock/" + first[0]; }}}, el("label", {for: "find"}, "חיפוש מניה"), input), results_,
    el("section", {}, el("h2", {}, "שאלה על השוק"),
      el("form", {class: "ask", on: {submit: async (e) => {
        e.preventDefault();
        const button = e.currentTarget.querySelector("button");
        button.disabled = true;
        try {
          await post("ask", {question: question.value});
          waiting.start({});
          question.value = "";
          wait.look();
        } catch (error) { toast(error.message); question.focus(); }
        button.disabled = false;
      }}}, el("label", {for: "question"}, "הבוט עונה מהנתונים ומהחדשות של השעות האחרונות. עד 10 שאלות ביום."), question, el("button", {class: "primary", type: "submit"}, "שאל את הבוט")), wait));
}

export async function stock({id}) {
  const symbol = decodeURIComponent(id).toUpperCase();
  const [shard, snapshot, done] = await Promise.all([maybe(file(`stocks/${/^[A-Z]/.test(symbol) ? symbol[0] : "0"}.json`)), maybe(file("snapshot.json")), maybe(file("analyses.json")), feed.ready()]);
  const written = done && done[symbol];
  const s = (shard || {})[symbol] || (written && written.stock), entry = snapshot && snapshot.list && snapshot.list.entries.find((e) => e.ticker === symbol);
  const told = feed.all().filter((x) => x.kind !== "news" && mentions(x, symbol)).slice(0, 8);
  const stories_ = feed.all().filter((x) => x.kind === "news").flatMap(stories).filter((x) => mentions({html: x.head + "\n" + x.body.join("\n")}, symbol)).slice(0, 4);
  const wait = waitBox((w) => w.symbol === symbol);
  const actions = el("div", {class: "actions"},
    el("button", {class: "primary", type: "button", on: {click: async (e) => {
      const button = e.currentTarget;
      button.disabled = true;
      try { await post("analyse", {symbol}); waiting.start({symbol}); wait.look(); } catch (error) { toast(error.message); }
      button.disabled = false;
    }}}, written ? "ניתוח מעודכן עכשיו" : "ניתוח טכני עכשיו"),
    el("button", {type: "button", on: {click: () => edit("add", [symbol])}}, icon("plus"), "לרשימה שלי"));
  if (!s) return el("div", {class: "stock"}, el("h2", {}, ticker(symbol)), el("p", {class: "note"}, "אין לבוט נתונים שמורים על המניה הזאת. אפשר לנסות לבקש ניתוח."), actions, wait);
  const pattern = (s.patterns || []).find((p) => p.direction !== "bearish"), levels = entry
    ? [{kind: "exit", value: entry.exit}, {kind: "level", value: entry.level}, {kind: "target", value: entry.target}]
    : pattern ? [{kind: "level", value: pattern.line}, {kind: "target", value: pattern.target}] : [];
  const chart = el("div", {}), ranges = [[21, "חודש"], [63, "3 חודשים"], [126, "חצי שנה"]];
  const draw = (count) => chart.replaceChildren(stockChart(s, levels, range = count),
    el("div", {class: "segments ranges", role: "group", "aria-label": "טווח"}, ranges.map(([n, name]) => el("button", {type: "button", "aria-pressed": String(n === count), on: {click: () => draw(n)}}, name))));
  draw(range);
  const fact = (name, ...value) => el("div", {}, el("dt", {}, name), el("dd", {}, value));
  return el("div", {class: "stock"},
    el("div", {class: "stock-head"}, badge(symbol), el("div", {}, el("h2", {}, ticker(symbol)), el("p", {}, s.name || "", s.group ? el("span", {class: "small"}, s.group) : ""))),
    chart, actions, wait,
    written ? section("הניתוח של הבוט", "", analysisOf(symbol, written)) : "",
    entry ? section("ברשימה של הבוט", "", el("p", {class: "reason"}, el("b", {}, entry.kind_he), entry.text ? `: ${entry.text}` : "", el("span", {class: "small"}, ` מאז ${shortDay(entry.since)}`)), rail(entry)) : "",
    (s.patterns || []).length ? section("תבניות בגרף", "", el("ul", {class: "patterns"}, s.patterns.map((p) => el("li", {},
      el("b", {}, p.name), el("span", {}, p.status === "breakout" ? `פרצה ב-${shortDay(p.day)}` : p.direction === "bearish" ? "בהתהוות, כלפי מטה" : "בהתהוות"),
      el("span", {class: "small"}, "קו הפריצה ", num(price(p.line)), isNumber(p.target) ? [", יעד ", num(price(p.target))] : ""))))) : "",
    s.missing ? section("המסנן של הבוט", el("span", {class: "small"}, "חוזק יחסי ", num(String(s.rs)), " מ-99"), el("ul", {class: "checks"}, CHECKS.map(([key, name]) => {
      const good = !s.missing.includes(key);
      return el("li", {class: good ? "yes" : "no"}, icon(good ? "yes" : "no"), name, el("span", {class: "hidden"}, good ? "עובר" : "לא עובר"));
    }))) : "",
    section("נתונים", "", el("dl", {class: "facts"},
      fact("שיא השנה", num(price(s.high))), fact("שפל השנה", num(price(s.low))),
      ...Object.entries(s.averages || {}).map(([n, v]) => fact(`ממוצע ${n}`, num(price(v)), " ", s.close >= v ? "מעליו" : "מתחתיו")),
      isNumber(s.volume) ? fact("מחזור מול הממוצע", num("×" + s.volume.toFixed(1))) : "",
      isNumber(s.cap) ? fact("שווי שוק", num(s.cap >= 1e12 ? (s.cap / 1e12).toFixed(2) : (s.cap / 1e9).toFixed(1)), s.cap >= 1e12 ? " טריליון דולר" : " מיליארד דולר") : "",
      s.earnings && s.earnings >= dayKey() ? fact("הדוח הבא", shortDay(s.earnings)) : "")),
    told.length ? section("מה הבוט אמר עליה", "", el("ul", {class: "rows"}, told.map(row))) : "",
    stories_.length ? section("בחדשות", "", el("ul", {class: "stories"}, stories_.map((x) => story(x, true)))) : "",
    el("p", {class: "small foot"}, "לא ייעוץ השקעות."));
}

// ------------------------------------------------------------------ settings and signing in
const PUSH = [["live", "פריצות בזמן המסחר"], ["opp", "הזדמנויות"], ["evening", "דוח הערב"], ["followup", "יציאות ויעדים"], ["lists", "הרשימה והמניות שלי"],
              ["market", "השוק: לפני הפתיחה, תנועות חדות וסיכומים"], ["analysis", "תשובות למה שביקשתי"], ["system", "תקלות בבוט"]];
export async function settings() {
  const {settings: s, pushKey} = await get("settings"), state = await device.state();
  const save = async (change) => { try { learn("settings", await post("settings", change)); } catch (error) { toast(error.message); } };
  const check = (name, on, change) => el("label", {class: "switch"}, el("span", {}, name), el("input", {type: "checkbox", role: "switch", checked: on, on: {change: (e) => change(e.target.checked)}}));
  const redraw = () => window.dispatchEvent(new Event("hashchange"));
  const act = (run) => async (e) => { e.currentTarget.disabled = true; try { await run(); } catch (error) { toast(error.message); } redraw(); };
  const phone = {
    install: () => [el("p", {}, "באייפון ההתראות עובדות רק מהאפליקציה שעל מסך הבית:"), el("ol", {}, el("li", {}, "לוחצים בספארי על כפתור השיתוף."), el("li", {}, "בוחרים “הוספה למסך הבית”."), el("li", {}, "פותחים את האפליקציה מהאייקון החדש ונכנסים עם קוד."))],
    unsupported: () => el("p", {}, "הדפדפן הזה לא תומך בהתראות. באנדרואיד מומלץ כרום."),
    denied: () => el("p", {}, "ההתראות חסומות בטלפון. פותחים את הגדרות הטלפון, מוצאים את האפליקציה ומאשרים התראות."),
    off: () => el("button", {class: "primary", type: "button", on: {click: act(async () => { await device.turnOn(pushKey); toast("ההתראות פועלות."); })}}, icon("bell"), "הפעלת התראות בטלפון הזה"),
    on: () => el("div", {class: "actions"}, el("button", {type: "button", on: {click: act(async () => { await device.test(); toast("נשלחה התראת ניסיון."); })}}, "שליחת התראת ניסיון"),
      el("button", {type: "button", on: {click: act(async () => { await device.turnOff(); toast("ההתראות כבויות בטלפון הזה."); })}}, "כיבוי בטלפון הזה")),
  }[state]();
  const time = (name, key) => el("label", {class: "time"}, el("span", {}, name), el("input", {type: "time", value: s.quiet[key], on: {change: (e) => e.target.value && save({quiet: {[key]: e.target.value}})}}));
  const theme = localStorage.getItem("theme") || "auto";
  return el("div", {class: "settings"},
    section("התראות לטלפון", "", phone),
    section("על מה לשלוח", "", PUSH.map(([key, name]) => check(name, s.kinds[key], (on) => save({kinds: {[key]: on}}))),
      el("label", {class: "choice"}, el("span", {}, "חדשות"), el("select", {on: {change: (e) => save({news: e.target.value})}},
        [["important", "רק חשובות מאוד"], ["all", "הכול"], ["off", "בלי"]].map(([v, name]) => el("option", {value: v, selected: v === s.news}, name))))),
    section("שעות שקט", "", check("בלי התראות בלילה", s.quiet.on, (on) => save({quiet: {on}})), el("div", {class: "times-row"}, time("מ-", "from"), time("עד", "to")),
      el("p", {class: "note"}, "ההודעות מחכות באפליקציה. דוח הערב יוצא בדרך כלל סביב חצות.")),
    section("מראה", "", el("label", {class: "choice"}, el("span", {}, "צבעים"), el("select", {on: {change: (e) => { localStorage.setItem("theme", e.target.value); document.documentElement.dataset.theme = e.target.value; }}},
      [["auto", "כמו בטלפון"], ["light", "בהיר"], ["dark", "כהה"]].map(([v, name]) => el("option", {value: v, selected: v === theme}, name))))),
    section("כניסה", "", el("div", {class: "actions"}, el("button", {type: "button", on: {click: act(async () => { await leave("logout"); })}}, "יציאה מהטלפון הזה"),
      el("button", {type: "button", class: "danger", on: {click: act(async () => { if (confirm("לנתק את כל המכשירים? כדי לחזור צריך קוד חדש מהבוט.")) await leave("logout-all"); })}}, "ניתוק כל המכשירים"))));
}
async function leave(how) {
  if (how === "logout") await device.turnOff().catch(() => {});
  await post(how);
  forget();
  waiting.end();
  if (navigator.serviceWorker && navigator.serviceWorker.controller) navigator.serviceWorker.controller.postMessage("forget");
}

export function login(done) {
  const wrong = el("p", {class: "wrong", id: "wrong", role: "alert"});
  const input = el("input", {id: "code", name: "code", type: "text", dir: "ltr", autocomplete: "one-time-code", autocapitalize: "characters", spellcheck: "false", placeholder: "ABCDE-12345", "aria-describedby": "wrong", maxlength: 40});
  return el("div", {class: "login"}, el("img", {src: "/icons/icon-192.png", alt: "", width: 72, height: 72}), el("h2", {}, "כניסה לסורק"),
    el("ol", {}, el("li", {}, "בטלגרם, בקבוצה הפרטית שלך עם הבוט, כותבים: ", el("b", {}, "אפליקציה")), el("li", {}, "לוחצים על הקוד שהבוט שולח, והוא מועתק."), el("li", {}, "מדביקים אותו כאן.")),
    el("form", {on: {submit: async (e) => {
      e.preventDefault();
      const button = e.currentTarget.querySelector("button");
      wrong.textContent = "";
      button.disabled = true;
      try { await post("login", {code: input.value}); done(); } catch (error) { wrong.textContent = error.message; input.focus(); }
      button.disabled = false;
    }}}, el("label", {for: "code"}, "הקוד מהבוט"), input, wrong, el("button", {class: "primary", type: "submit"}, "כניסה")));
}
