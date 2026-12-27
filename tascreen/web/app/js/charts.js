// The drawings: the trading day, the price rail, the small line and the stock's chart. Time and
// price run left to right, as on every chart the bot sends. Colours come from app.css by class.
import {clock, dayName, el, isNumber, move, num, percent, price, shortDay, span, svg} from "./dom.js";

// ------------------------------------------------------------------ the trading day
const HOUR = 36e5;

// where the market stands: the session of `sessions` ([[open, close], ...]) that is on or comes next
export function marketNow(sessions, now = Date.now()) {
  const times = (sessions || []).map(([a, b]) => [Date.parse(a), Date.parse(b)]);
  const next = times.find(([, close]) => close > now), last = times.filter(([, close]) => close <= now).pop();
  if (!next) return null;
  const open = now >= next[0];
  const shown = open || !last || now > last[1] + 3 * HOUR ? next : last;     // the evening stays on the day that ended
  return {open, next, shown};
}

export function dayTrack(state, items, now = Date.now()) {
  const [open, close] = state.shown, from = open - 5.5 * HOUR, to = close + 3 * HOUR;
  const at = (t) => ((t - from) / (to - from)) * 100;
  const inside = items.filter((x) => { const t = Date.parse(x.at); return t >= from && t <= to; });
  const groups = [];
  for (const x of inside.filter((i) => i.kind !== "news").sort((a, b) => a.at.localeCompare(b.at))) {
    const p = at(Date.parse(x.at)), last = groups[groups.length - 1];
    if (last && p - last.p < 9) last.items.push(x); else groups.push({p, items: [x]});
  }
  const label = (t, name) => el("span", {class: "when", vars: {at: at(t) + "%"}}, el("b", {}, clock(t)), name);
  return el("div", {class: "track", dir: "ltr"},
    el("div", {class: "marks"}, groups.map((g) => el("a", {
      class: "event", vars: {at: g.p + "%"}, href: g.items.length === 1 ? "#/item/" + g.items[0].id : "#/alerts",
      "aria-label": g.items.length === 1 ? `הודעה ב-${clock(g.items[0].at)}` : `${g.items.length} הודעות סביב ${clock(g.items[0].at)}`},
    el("i", {}, g.items.length > 1 ? String(g.items.length) : "")))),
    el("div", {class: "line"},
      el("i", {class: "before", vars: {from: at(open - 5.5 * HOUR) + "%", to: at(open) + "%"}}),
      el("i", {class: "session", vars: {from: at(open) + "%", to: at(close) + "%"}}),
      now > open && now < to ? el("i", {class: "done", vars: {from: at(open) + "%", to: at(Math.min(now, close)) + "%"}}) : "",
      now >= from && now <= to ? el("i", {class: "now", vars: {at: at(now) + "%"}}) : ""),
    el("div", {class: "times", dir: "ltr"}, label(open, "פתיחה"), label(close, "סגירה")));
}

export function marketWords(state, now = Date.now()) {
  if (!state) return ["הבורסה סגורה", ""];
  const [open, close] = state.next;
  if (state.open) return ["הבורסה פתוחה", `נסגרת בעוד ${span(close - now)}, ב-${clock(close)}`];
  const key = new Date(open).toISOString().slice(0, 10), day = dayName(key);
  if (open - now < 5.5 * HOUR) return ["לפני הפתיחה", `נפתחת בעוד ${span(open - now)}, ב-${clock(open)}`];
  return ["הבורסה סגורה", `נפתחת ${day === "היום" ? "היום" : day === "אתמול" ? "" : "ב" + day.replace(/^יום /, "יום ")} ב-${clock(open)}`];
}

// ------------------------------------------------------------------ the rail: exit, line, price, target
export function rail(e) {
  if (!isNumber(e.close)) return "";
  const points = [["exit", e.exit, "יציאה"], ["level", e.level, "רמה"], ["target", e.target, "יעד"]].filter(([, v]) => isNumber(v));
  if (!points.length) return "";
  const all = [e.close, ...points.map(([, v]) => v)], low = Math.min(...all), high = Math.max(...all), pad = (high - low || 1) * 0.06;
  const at = (v) => ((v - low + pad) / (high - low + 2 * pad)) * 100 + "%";
  return el("div", {class: "rail-box"},
    el("div", {class: "rail", dir: "ltr", "aria-hidden": "true"},
      isNumber(e.exit) && e.exit < e.close ? el("i", {class: "risk", vars: {from: at(e.exit), to: at(e.close)}}) : "",
      isNumber(e.target) && e.target > e.close ? el("i", {class: "profit", vars: {from: at(e.close), to: at(e.target)}}) : "",
      points.map(([kind, v]) => el("i", {class: "at " + kind, vars: {at: at(v)}})),
      el("i", {class: "at price", vars: {at: at(e.close)}})),
    el("dl", {class: "levels"}, points.map(([kind, v, name]) => el("div", {class: kind}, el("dt", {}, name),
      el("dd", {}, num(price(v)), el("span", {class: "small"}, kind === "exit" && v >= e.close ? "המחיר מתחת" : num(percent((v / e.close - 1) * 100, Math.abs(v / e.close - 1) >= 0.0995 ? 0 : 1))))))));
}

// ------------------------------------------------------------------ lines
function path(values, x, y) {
  return values.map((v, i) => (i ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1)).join("");
}
const trend = (v) => (v[v.length - 1] >= v[0] ? "rise" : "fall");
export function spark(values) {
  const v = (values || []).filter(isNumber);
  if (v.length < 2) return "";
  const low = Math.min(...v), high = Math.max(...v), y = (p) => 25 - ((p - low) / (high - low || 1)) * 22, x = (i) => 2 + (i / (v.length - 1)) * 76;
  return svg("svg", {viewBox: "0 0 84 28", class: "spark " + trend(v), "aria-hidden": "true"},
    svg("path", {d: path(v, x, y)}), svg("circle", {cx: x(v.length - 1), cy: y(v[v.length - 1]), r: 2.5}));
}

const W = 360, H = 220, LEFT = 6, RIGHT = 50, TOP = 14, BOTTOM = 24;
export function stockChart(stock, levels, count) {
  const closes = stock.closes.slice(-count), days = stock.days.slice(-count);
  const lines = levels.filter((l) => isNumber(l.value) && l.value > Math.min(...closes) * 0.75 && l.value < Math.max(...closes) * 1.3);
  const all = [...closes, ...lines.map((l) => l.value)], low = Math.min(...all), high = Math.max(...all), room = (high - low || 1) * 0.05;
  const x = (i) => LEFT + (i / Math.max(1, closes.length - 1)) * (W - LEFT - RIGHT);
  const y = (v) => TOP + ((high + room - v) / (high - low + 2 * room)) * (H - TOP - BOTTOM);
  // the prices written on the right: the levels and the close, moved apart when they touch
  const notes = [...lines.map((l) => ({y: y(l.value), text: price(l.value), kind: l.kind})), {y: y(closes.at(-1)), text: price(closes.at(-1)), kind: "price"}]
    .sort((a, b) => a.y - b.y);
  for (let i = 1; i < notes.length; i++) notes[i].y = Math.max(notes[i].y, notes[i - 1].y + 13);
  for (let i = notes.length - 1, floor = H - BOTTOM + 2; i >= 0; i--) { notes[i].y = Math.min(notes[i].y, floor); floor = notes[i].y - 13; }
  const key = (d) => `20${d.slice(0, 2)}-${d.slice(2, 4)}-${d.slice(4)}`;
  const area = path(closes, x, y) + `L${x(closes.length - 1)} ${H - BOTTOM}L${x(0)} ${H - BOTTOM}Z`;
  const cross = svg("g", {class: "cross", visibility: "hidden"}, svg("line", {y1: TOP, y2: H - BOTTOM}), svg("circle", {r: 4}));
  const picture = svg("svg", {viewBox: `0 0 ${W} ${H}`, class: "chart " + trend(closes), role: "img",
    "aria-label": `מחירי הסגירה של ${stock.ticker}, ${closes.length} ימי מסחר, מ-${price(closes[0])} ל-${price(closes.at(-1))}`},
  svg("defs", {}, svg("linearGradient", {id: "under", x1: 0, x2: 0, y1: 0, y2: 1}, svg("stop", {offset: 0}), svg("stop", {offset: 1}))),
  svg("path", {class: "area", d: area}),
  lines.map((l) => svg("line", {class: "level " + l.kind, x1: LEFT, x2: W - RIGHT + 4, y1: y(l.value), y2: y(l.value)})),
  svg("path", {class: "closes", pathLength: 1, d: path(closes, x, y)}),
  notes.map((n) => svg("text", {class: "note " + n.kind, x: W - RIGHT + 8, y: n.y + 4}, n.text)),
  [0, Math.floor((closes.length - 1) / 2), closes.length - 1].map((i, n) => svg("text", {class: "tick", x: x(i), y: H - 6, "text-anchor": ["start", "middle", "end"][n]}, shortDay(key(days[i])))),
  cross);
  const read = el("p", {class: "read"});
  const show = (i) => {
    const before = i ? (closes[i] / closes[i - 1] - 1) * 100 : null;
    read.replaceChildren(num(price(closes[i]), "big"), before === null ? "" : move(before, 2), el("span", {}, i === closes.length - 1 ? "סגירה אחרונה, " + shortDay(key(days[i])) : dayName(key(days[i]))));
  };
  let shown = closes.length - 1;
  const point = (i) => {
    shown = Math.max(0, Math.min(closes.length - 1, i));
    cross.setAttribute("visibility", "visible");
    cross.setAttribute("transform", `translate(${x(shown)} 0)`);
    cross.lastChild.setAttribute("cy", y(closes[shown]));
    show(shown);
  };
  const rest = () => { shown = closes.length - 1; cross.setAttribute("visibility", "hidden"); show(shown); };
  const box = el("div", {class: "chart-box", dir: "ltr", tabindex: "0", role: "group", "aria-label": "גרף. החצים עוברים בין הימים.", on: {
    pointermove: (e) => { const r = picture.getBoundingClientRect(); point(Math.round((((e.clientX - r.left) / r.width) * W - LEFT) / (W - LEFT - RIGHT) * (closes.length - 1))); },
    pointerleave: rest, blur: rest,
    keydown: (e) => { const by = {ArrowLeft: -1, ArrowRight: 1}[e.key]; if (by) { e.preventDefault(); point(shown + by); } }}}, picture);
  show(shown);
  return el("figure", {class: "stock-chart"}, read, box);
}

// how the leading industries did against the market: one hue, a bar each, the market's own mark
export function bars(groups, market) {
  const most = Math.max(...groups.map((g) => Math.abs(g.r63 || 0)), Math.abs(market || 0), 1);
  return el("ul", {class: "bars"}, groups.map((g) => el("li", {},
    el("span", {class: "name"}, g.name), move(g.r63, 0),
    el("i", {class: "fill", "aria-hidden": "true", vars: {size: (Math.max(0, g.r63 || 0) / most) * 100 + "%", market: (Math.max(0, market || 0) / most) * 100 + "%"}}))));
}
