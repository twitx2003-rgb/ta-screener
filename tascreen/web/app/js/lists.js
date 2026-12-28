// The owner's own lists, as TradingView's watchlists work (owner, 2026-12-27): one list at a time
// under its name, last price and change beside each stock, sorting, sections, colour flags, a drag to
// move or to delete. A change shows at once and is saved behind it (web/vercel/_app/lists.js).
import {again, file, get, learn, post} from "./api.js";
import {badge, el, icon, isNumber, move, num, price, reportSoon, ticker, toast} from "./dom.js";
import {slides} from "./swipe.js";

const COLOURS = [["red", "אדום"], ["blue", "כחול"], ["green", "ירוק"], ["orange", "כתום"], ["purple", "סגול"], ["cyan", "תכלת"], ["pink", "ורוד"]];
const SYMBOL = /^[A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?$/, AT_ONCE = 30, COMING_MS = 4 * 60000, QUOTES_MS = 60000, QUOTES_AT_ONCE = 60;
const KEPT = "ta-lists", kept = {active: "", sort: "", folded: [], ...read()};      // on this phone alone: which list, how sorted, folded sections
const live = new Map(), coming = new Map();            // ticker -> [price, change, when]; ticker -> {list, at}
let editing = false, redraw = () => {};
const maybe = (promise) => promise.catch((error) => { if (error.status === 401) throw error; return null; });
const isHead = (s) => s.startsWith("###"), short = (s) => s.split(":").pop();
function read() { try { return JSON.parse(localStorage.getItem(KEPT)) || {}; } catch { return {}; } }
function keep(change) { Object.assign(kept, change); try { localStorage.setItem(KEPT, JSON.stringify(kept)); } catch { /* private mode */ } }
const count = (one) => { const n = one.symbols.filter((s) => !isHead(s)).length; return n === 1 ? "מניה אחת" : `${n} מניות`; };

// ------------------------------------------------------------------ changes, one after the other
let line = Promise.resolve(), waiting = 0;
function send(body, now) {                              // `now(data)`: how it looks until the answer comes
  if (now) get("lists").then((data) => { const copy = structuredClone(data); now(copy, copy.lists.find((l) => l.id === body.list)); learn("lists", copy); redraw(); });
  waiting++;
  const done = line.then(() => post("list", body));
  line = done.catch(() => {}).then(() => { waiting--; });
  return done.then((data) => { if (waiting <= 1) { learn("lists", {lists: data.lists, flags: data.flags}); redraw(); } return data; },
    async (error) => { toast(error.message); await again("lists"); redraw(); return null; });
}
async function add(list, tickers) {
  const before = (await get("lists")).lists.map((l) => l.id), saved = await send({what: "add", list, tickers});
  if (!saved) return false;
  for (const t of saved.coming) coming.set(t, {list, at: Date.now()});
  if (saved.coming.length) look();
  redraw();
  toast(saved.coming.length ? `${saved.coming.join(", ")}: הבוט מחפש, בערך דקה` : tickers.length === 1 ? `${tickers[0]} ברשימה` : `${tickers.length} מניות ברשימה`);
  return before.length > 0;
}
let looking = 0;
function look() {                                       // tickers that a workflow looks up
  clearTimeout(looking);
  looking = setTimeout(async () => {
    await again("lists");
    const {lists} = await get("lists"), have = new Set(lists.flatMap((l) => l.symbols.map(short)));
    for (const [t, c] of coming) if (have.has(t) || Date.now() - c.at > COMING_MS) coming.delete(t);
    redraw();
    if (coming.size) look();
  }, 15000);
}
function remove(one, symbol) {
  const at = one.symbols.indexOf(symbol);
  send({what: "remove", list: one.id, symbols: [symbol]}, (data, l) => { l.symbols = l.symbols.filter((s) => s !== symbol); });
  const undo = isHead(symbol) ? {what: "section", list: one.id, name: symbol.slice(3), at} : {what: "add", list: one.id, symbols: [symbol], at};
  toast(isHead(symbol) ? "הכותרת נמחקה" : `${short(symbol)} יצאה מהרשימה`, {name: "ביטול", run: () => send(undo, (data, l) => { l.symbols.splice(at, 0, symbol); })});
}

// ------------------------------------------------------------------ the sheet that comes up from below
const sheet = document.getElementById("sheet");
sheet.addEventListener("click", (e) => { if (e.target === sheet) sheet.close(); });
addEventListener("hashchange", () => sheet.close());
export function open(title, ...children) {
  sheet.setAttribute("aria-label", title);
  sheet.replaceChildren(el("div", {class: "sheet-in"}, el("div", {class: "sheet-head"}, el("h2", {}, title), el("button", {class: "icon-button", type: "button", "aria-label": "סגירה", on: {click: () => sheet.close()}}, icon("close"))), children));
  if (!sheet.open) sheet.showModal();
  sheet.scrollTop = 0;
}
const option = (text, run, more = {}) => el("li", {}, el("button", {type: "button", class: "option " + (more.class || ""), "aria-current": more.current ? "true" : null, on: {click: run}},
  more.before || "", el("span", {class: "grow"}, text), more.after || ""));
function askName(title, value, done) {
  const input = el("input", {type: "text", id: "sheet-name", maxlength: 40, autocomplete: "off", value, enterkeyhint: "done"});
  open(title, el("form", {class: "add", on: {submit: (e) => {
    e.preventDefault();
    if (!input.value.trim()) { input.focus(); return; }
    sheet.close();
    done(input.value.trim());
  }}}, el("label", {for: "sheet-name"}, "שם"), input, el("button", {class: "primary", type: "submit"}, "שמור")));
  input.focus();
  input.select();
}
const flagged = (flags, colour) => Object.keys(flags).filter((s) => flags[s] === colour).sort();
async function create(then) {
  askName("רשימה חדשה", "", async (name) => {
    const had = new Set((await get("lists")).lists.map((l) => l.id)), saved = await send({what: "create", name}), made = saved && saved.lists.find((l) => !had.has(l.id));
    if (made) { if (then) then(made); else { keep({active: made.id}); redraw(); } }
  });
}
async function choose() {
  const {lists, flags = {}} = await get("lists");
  const go = (id) => () => { keep({active: id}); editing = false; sheet.close(); redraw(); };
  open("הרשימות שלי", el("ul", {class: "options"},
    lists.map((l) => el("li", {class: "with-menu"}, option(l.name || "הרשימה שלי", go(l.id), {current: l.id === kept.active, after: el("span", {class: "small"}, count(l))}).firstChild,
      el("button", {class: "icon-button", type: "button", "aria-label": `אפשרויות של ${l.name}`, on: {click: () => menu(l)}}, icon("more")))),
    COLOURS.filter(([c]) => flagged(flags, c).length).map(([c, name]) => option(`מסומנות ב${name}`, go("flag:" + c), {current: kept.active === "flag:" + c, before: el("i", {class: "flag f-" + c}), after: el("span", {class: "small"}, String(flagged(flags, c).length))})),
    option("רשימה חדשה", () => create(), {before: icon("plus"), class: "strong"})));
}
function menu(one) {
  open(one.name || "הרשימה שלי", el("ul", {class: "options"},
    option("שינוי שם", () => askName("שינוי שם", one.name, (name) => send({what: "rename", list: one.id, name}, (data, l) => { l.name = name; })), {before: icon("pen")}),
    option("הוספת כותרת", () => askName("כותרת חדשה ברשימה", "", (name) => send({what: "section", list: one.id, name})), {before: icon("list")}),
    option("שכפול הרשימה", () => { sheet.close(); send({what: "copy", list: one.id}).then((saved) => saved && toast("הרשימה שוכפלה")); }, {before: icon("copy")}),
    option("מחיקת הרשימה", () => {
      if (!confirm(`למחוק את הרשימה "${one.name || "הרשימה שלי"}" (${count(one)})?`)) return;
      sheet.close();
      editing = false;
      send({what: "delete", list: one.id}, (data) => { data.lists = data.lists.filter((l) => l.id !== one.id); });
      toast("הרשימה נמחקה");
    }, {before: icon("bin"), class: "danger-text"})));
}
function flagMenu(symbol, now) {
  const set = (colour) => () => { sheet.close(); send({what: "flag", symbol, colour}, (data) => { data.flags = {...data.flags}; if (colour) data.flags[symbol] = colour; else delete data.flags[symbol]; }); };
  open(`סימון ${short(symbol)}`, el("ul", {class: "options"}, COLOURS.map(([c, name]) => option(name, set(c), {current: now === c, before: el("i", {class: "flag f-" + c})})),
    now ? option("בלי סימון", set(null), {before: icon("close")}) : ""));
}
function headMenu(one, head) {
  open(head.slice(3), el("ul", {class: "options"},
    option("שינוי שם", () => askName("שינוי שם", head.slice(3), (name) => send({what: "retitle", list: one.id, from: head, name}, (data, l) => { if (!l.symbols.includes("###" + name)) l.symbols[l.symbols.indexOf(head)] = "###" + name; })), {before: icon("pen")}),
    option("מחיקת הכותרת", () => { sheet.close(); remove(one, head); }, {before: icon("bin"), class: "danger-text"})));
}
// search and add; several tickers at once with a comma or a space
async function adding(one) {
  const names = await maybe(file("symbols.json")) || [], has = new Set(((await get("lists")).lists.find((l) => l.id === one.id) || one).symbols.map(short));
  const input = el("input", {type: "search", id: "add", dir: "ltr", autocomplete: "off", autocapitalize: "characters", spellcheck: "false", enterkeyhint: "done", placeholder: "NVDA, AMD…", maxlength: 200, "aria-describedby": "add-help"});
  const found = el("ul", {class: "found"}), help = el("p", {class: "small", id: "add-help"}, "טיקר או שם באנגלית. אפשר כמה טיקרים יחד, עם פסיק ביניהם.");
  const typed = () => [...new Set(input.value.toUpperCase().replaceAll("-", ".").replaceAll("$", "").split(input.value.includes(",") ? /[\s,;]+/ : /\s+/).filter(Boolean))];
  const put = (tickers) => { for (const t of tickers) has.add(t); add(one.id, tickers).then((ok) => { if (!ok) { for (const t of tickers) has.delete(t); draw(); } }); draw(); };
  const result = (t, name) => el("li", {}, el("div", {class: "stock-link"}, badge(t), ticker(t), el("span", {class: "name"}, name || "")),
    el("button", {class: "icon-button", type: "button", disabled: has.has(t), "aria-label": has.has(t) ? `${t} ברשימה` : `הוספת ${t}`, on: {click: () => put([t])}}, icon(has.has(t) ? "yes" : "plus")));
  function draw() {
    const text = input.value.trim().toUpperCase().replaceAll("$", ""), all = typed();
    if (!text) return found.replaceChildren();
    if (all.length > 1 && all.every((t) => SYMBOL.test(t)) && (text.includes(",") || all.every((t) => names.some(([n]) => n === t)))) {
      const fresh = all.filter((t) => !has.has(t)).slice(0, AT_ONCE);
      return found.replaceChildren(el("li", {}, el("button", {class: "wide", type: "button", disabled: !fresh.length, on: {click: () => { input.value = ""; put(fresh); }}}, fresh.length ? `הוספת ${fresh.length} מניות` : "כולן כבר ברשימה")));
    }
    const exact = names.filter(([t]) => t === text), starts = names.filter(([t]) => t !== text && t.startsWith(text)), named = names.filter(([t, n]) => !t.startsWith(text) && n.toUpperCase().includes(text));
    const some = [...exact, ...starts, ...named].slice(0, 12);
    found.replaceChildren(...some.map(([t, name]) => result(t, name)), ...(!exact.length && SYMBOL.test(text.replace("-", ".")) ? [result(text.replace("-", "."), "הבוט יחפש את הטיקר הזה")] : []));
  }
  input.addEventListener("input", draw);
  open("הוספת מניות", el("form", {on: {submit: (e) => {
    e.preventDefault();
    const all = typed(), bad = all.find((t) => !SYMBOL.test(t)), fresh = all.filter((t) => !has.has(t));
    if (!all.length || bad) { toast(bad ? `${bad} הוא לא טיקר. למשל: NVDA.` : "כתוב טיקר באנגלית, למשל NVDA."); return; }
    if (fresh.length > AT_ONCE) { toast(`אפשר להוסיף עד ${AT_ONCE} מניות בבת אחת.`); return; }
    input.value = "";
    if (fresh.length) put(fresh); else toast("כבר ברשימה");
  }}}, el("label", {for: "add", class: "hidden"}, "הוספת מניות לפי טיקר"), input, help), found);
  input.focus();
}
// "to my lists" on a stock's screen: every list, in or out
export async function into(symbol) {
  const draw = async () => {
    const {lists} = await get("lists");
    open(`${symbol} ברשימות שלי`, el("ul", {class: "options"}, lists.map((l) => {
      const full = l.symbols.find((s) => !isHead(s) && short(s) === symbol);
      return option(l.name || "הרשימה שלי", async () => {
        if (full) await send({what: "remove", list: l.id, symbols: [full]}, (data, x) => { x.symbols = x.symbols.filter((s) => s !== full); }); else await add(l.id, [symbol]);
        if (sheet.open) draw();
      }, {after: icon(full ? "yes" : "plus"), current: Boolean(full)});
    }), option("רשימה חדשה", () => create((made) => add(made.id, [symbol])), {before: icon("plus"), class: "strong"})));
  };
  await draw();
}

// ------------------------------------------------------------------ the screen
const SORTS = {symbol: "סימול", price: "מחיר", change: "שינוי"};
const FIRST = {symbol: "symbol:up", price: "price:down", change: "change:down"}, OTHER = {up: "down", down: "up"};
export async function screen(top) {
  const box = el("div", {class: "wl"}), [, symbols, closes, done, days] = await Promise.all([get("lists"), maybe(file("symbols.json")), maybe(file("quotes.json")), maybe(file("analyses.json")), maybe(file("reports.json"))]);
  const under = (t) => [reportSoon(days, t) ? el("b", {class: "report-soon"}, `דוח ${reportSoon(days, t)}`, " ") : "", names.get(t) || ""];
  const names = new Map(symbols || []);
  for (const [t, a] of Object.entries(done || {})) if (a.stock && a.stock.name && !names.get(t)) names.set(t, a.stock.name);
  const quote = (t) => live.get(t) || (closes && closes[t]) || (done && done[t] && done[t].stock ? [done[t].stock.close, done[t].stock.change] : []);
  let shown = [];

  function sorted(list) {
    const [by, way] = kept.sort.split(":");
    if (!SORTS[by] || editing) return list;
    const sign = way === "up" ? 1 : -1, value = by === "symbol" ? short : (s) => quote(short(s))[by === "price" ? 0 : 1];
    return [...list].sort((a, b) => {
      const x = value(a), y = value(b);
      if (by === "symbol") return sign * x.localeCompare(y);
      return !isNumber(x) ? (isNumber(y) ? 1 : 0) : !isNumber(y) ? -1 : sign * (x - y);
    });
  }
  const cells = (t) => { const [p, c] = quote(t); return [el("span", {class: "last"}, num(price(p))), el("span", {class: "change"}, move(c, 2))]; };
  function row(one, symbol, colour) {
    const t = short(symbol), mark = colour ? el("i", {class: "flag f-" + colour}, el("span", {class: "hidden"}, "מסומנת ב" + COLOURS.find(([c]) => c === colour)[1])) : "";
    if (editing) return el("li", {class: "editing", "data-symbol": symbol}, handle(one, t), badge(t), el("span", {class: "wl-who"}, ticker(t), el("span", {class: "name"}, names.get(t) || "")),
      el("button", {class: "icon-button", type: "button", "aria-label": `סימון ${t} בצבע`, on: {click: () => flagMenu(symbol, colour)}}, colour ? mark : icon("flag")),
      el("button", {class: "icon-button", type: "button", "aria-label": `הוצאת ${t} מהרשימה`, on: {click: () => remove(one, symbol)}}, icon("bin")));
    const link = el("a", {href: "#/stock/" + encodeURIComponent(t), class: "wl-quote", "data-symbol": symbol}, mark, badge(t), el("span", {class: "wl-who"}, ticker(t), el("span", {class: "name"}, under(t))), cells(t));
    return el("li", {}, one.id ? slides(link, () => remove(one, symbol)) : link);
  }
  function heading(one, head) {
    const key = one.id + head, folded = kept.folded.includes(key) && !editing;
    return el("li", {class: "wl-head-row", "data-symbol": head}, editing ? handle(one, head.slice(3)) : "",
      editing ? el("button", {type: "button", class: "section-name", on: {click: () => headMenu(one, head)}}, head.slice(3), icon("pen"))
        : el("button", {type: "button", class: "section-name", "aria-expanded": String(!folded), on: {click: () => { keep({folded: folded ? kept.folded.filter((k) => k !== key) : [...kept.folded, key]}); draw(); }}}, icon("open"), head.slice(3)));
  }
  // a row follows the finger by its handle; the arrow keys move it too
  function handle(one, name) {
    const grip = el("button", {class: "grip icon-button", type: "button", "aria-label": `הזזת ${name}`}, icon("grip"));
    const save = () => { const symbols = [...grip.closest("ul").children].map((li) => li.dataset.symbol); send({what: "order", list: one.id, symbols}, (data, l) => { l.symbols = symbols; }); };
    grip.addEventListener("pointerdown", (e) => {
      const li = grip.closest("li"), ul = li.parentElement;
      let y = e.clientY, moved = false;
      e.preventDefault();
      grip.setPointerCapture(e.pointerId);
      li.classList.add("held");
      const follow = (m) => {
        const next = li.nextElementSibling, before = li.previousElementSibling;
        if (m.clientY < 110) scrollBy(0, -10); else if (m.clientY > innerHeight - 130) scrollBy(0, 10);
        let dy = m.clientY - y;
        if (next && dy > next.offsetHeight / 2) { y += next.offsetHeight; ul.insertBefore(next, li); moved = true; } else if (before && -dy > before.offsetHeight / 2) { y -= before.offsetHeight; li.after(before); moved = true; }
        dy = m.clientY - y;
        li.style.transform = `translateY(${dy}px)`;
      };
      const end = () => {
        for (const [name_, f] of [["pointermove", follow], ["pointerup", end], ["pointercancel", end]]) grip.removeEventListener(name_, f);
        li.classList.remove("held");
        li.style.removeProperty("transform");
        if (moved) save();
      };
      for (const [name_, f] of [["pointermove", follow], ["pointerup", end], ["pointercancel", end]]) grip.addEventListener(name_, f);
    });
    grip.addEventListener("keydown", (e) => {
      const li = grip.closest("li"), next = e.key === "ArrowDown" ? li.nextElementSibling : e.key === "ArrowUp" ? li.previousElementSibling : null;
      if (!next) return;
      e.preventDefault();
      if (e.key === "ArrowDown") next.after(li); else next.before(li);
      grip.focus();
      save();
    });
    return grip;
  }

  async function draw() {
    const {lists, flags = {}} = await get("lists"), colour = kept.active.startsWith("flag:") ? kept.active.slice(5) : "";
    const virtual = colour && lists.length && flagged(flags, colour).length ? {id: "", name: `מסומנות ב${(COLOURS.find(([c]) => c === colour) || ["", ""])[1]}`, symbols: flagged(flags, colour)} : null;
    const one = virtual || lists.find((l) => l.id === kept.active) || lists[0];
    if (!one) {
      box.replaceChildren(top, el("div", {class: "empty"}, el("h2", {}, "אין עדיין רשימות"), el("p", {}, "צור רשימה והוסף אליה מניות לפי טיקר."), el("button", {class: "primary", type: "button", on: {click: () => create()}}, "רשימה חדשה")));
      return;
    }
    if (virtual) editing = false;
    const parts = [{head: null, symbols: []}];
    for (const s of one.symbols) if (isHead(s)) parts.push({head: s, symbols: []}); else parts.at(-1).symbols.push(s);
    const rows = parts.flatMap(({head, symbols: some}) => [head ? heading(one, head) : "", ...(head && !editing && kept.folded.includes(one.id + head) ? [] : sorted(some).map((s) => row(one, s, flags[s])))]).filter(Boolean);
    shown = one.symbols.filter((s) => !isHead(s)).map(short);
    const waits = [...coming].filter(([t, c]) => c.list === one.id && !shown.includes(t)).map(([t]) => t), [by, way] = kept.sort.split(":");
    const sorter = (key) => el("button", {type: "button", class: "by-" + key, "aria-pressed": String(by === key), on: {click: () => {
      keep({sort: by !== key ? FIRST[key] : kept.sort === FIRST[key] ? `${key}:${OTHER[way]}` : ""});      // one way, the other, the list's own order
      draw();
    }}}, SORTS[key], by === key ? el("span", {}, way === "up" ? " ▲" : " ▼") : "");
    box.replaceChildren(top,
      el("div", {class: "wl-bar"},
        el("button", {class: "wl-name", type: "button", "aria-haspopup": "dialog", on: {click: choose}}, el("h2", {}, one.name || "הרשימה שלי"), icon("open")),
        one.id ? [editing ? el("button", {class: "primary", type: "button", on: {click: () => { editing = false; draw(); }}}, "סיום") : [
          el("button", {class: "icon-button", type: "button", "aria-label": "הוספת מניות", on: {click: () => adding(one)}}, icon("plus")),
          el("button", {class: "icon-button", type: "button", "aria-label": "עריכת הרשימה", on: {click: () => { editing = true; draw(); }}}, icon("pen"))],
          el("button", {class: "icon-button", type: "button", "aria-label": "אפשרויות הרשימה", on: {click: () => menu(one)}}, icon("more"))] : ""),
      rows.length && !editing ? el("div", {class: "wl-sort", role: "group", "aria-label": "מיון"}, Object.keys(SORTS).map(sorter)) : "",
      rows.length ? el("ul", {class: "wl-rows"}, rows) : "",
      waits.length ? el("ul", {class: "wl-rows waits"}, waits.map((t) => el("li", {}, el("div", {class: "wl-quote"}, badge(t), el("span", {class: "wl-who"}, ticker(t), el("span", {class: "name"}, "הבוט מחפש, בערך דקה")))))) : "",
      rows.length || waits.length ? "" : el("div", {class: "empty"}, el("h2", {}, "הרשימה ריקה"), el("p", {}, "הוסף מניות לפי טיקר. לכל אחת יהיה ניתוח של הבוט."), el("button", {class: "primary", type: "button", on: {click: () => adding(one)}}, "הוספת מניות")),
      rows.length && !editing ? el("p", {class: "small foot", id: "wl-when"}, when()) : "");
    prices();
  }
  const when = () => {
    const at = Math.max(0, ...shown.map((t) => (live.get(t) || [])[2] || 0));
    return at ? `המחירים מ-${new Intl.DateTimeFormat("he-IL", {timeZone: "Asia/Jerusalem", day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit"}).format(at * 1000)}, ייתכן איחור. לא ייעוץ השקעות.` : "מחירי הסגירה האחרונה. לא ייעוץ השקעות.";
  };
  // the newest prices, into the rows as they stand (nothing moves under a finger)
  let asked = 0;
  async function prices() {
    if (document.visibilityState !== "visible" || editing) return;
    const old = shown.filter((t) => SYMBOL.test(t) && !(live.get(t) && Date.now() - live.get(t)[3] < QUOTES_MS - 5000)), mine = ++asked;
    for (let i = 0; i < old.length && mine === asked; i += QUOTES_AT_ONCE) {
      const got = await get("quotes", {symbols: old.slice(i, i + QUOTES_AT_ONCE).sort().join()}).catch(() => null);
      if (!got) return;
      for (const [t, q] of Object.entries(got.quotes)) live.set(t, [q[0], q[1], q[2], Date.now()]);
      for (const a of box.querySelectorAll("a.wl-quote")) {
        const t = short(a.dataset.symbol), q = got.quotes[t];
        if (q) { const [last, change] = cells(t); a.querySelector(".last").replaceWith(last); a.querySelector(".change").replaceWith(change); }
      }
      const foot = box.querySelector("#wl-when");
      if (foot) foot.textContent = when();
    }
  }
  redraw = () => { if (box.isConnected) draw().catch(() => {}); };
  const timer = setInterval(() => { if (box.isConnected) prices(); else clearInterval(timer); }, QUOTES_MS);
  await draw();
  return box;
}
