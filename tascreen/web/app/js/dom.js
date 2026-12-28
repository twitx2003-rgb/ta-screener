// Small helpers: elements without innerHTML (nothing that came over the network is ever parsed as
// the page's own markup), icons, numbers and times in Hebrew.
const SVG = "http://www.w3.org/2000/svg";

function fill(node, attributes, children) {
  for (const [name, value] of Object.entries(attributes || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name === "on") for (const [event, handler] of Object.entries(value)) node.addEventListener(event, handler);
    else if (name === "vars") for (const [key, v] of Object.entries(value)) node.style.setProperty("--" + key, v);
    else node.setAttribute(name, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}
export const el = (tag, attributes, ...children) => fill(document.createElement(tag), attributes, children);
export const svg = (tag, attributes, ...children) => fill(document.createElementNS(SVG, tag), attributes, children);

const ICONS = {
  today: "M4 13h3l3-8 4 14 3-6h3", alerts: "M3 14h7M14 14h7M3 20l5-5 4 3 7-13M15 5h4v4", list: "M4 6h16M4 12h16M4 18h10",
  news: "M5 4h14v16H5zM8.500 8h7M8.500 12h7M8.500 16h4", stock: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM16 16l5 5",
  gear: "M4 7h5M13 7h7M4 17h9M17 17h3M11 5a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM15 15a2 2 0 1 0 0 4 2 2 0 0 0 0-4z",
  back: "M9 5l7 7-7 7", close: "M6 6l12 12M18 6L6 18", open: "M6 9l6 6 6-6", more: "M5 12h.01M12 12h.01M19 12h.01", grip: "M5 9h14M5 15h14",
  pen: "M4 20l1-4L16 5l3 3L8 19zM14 7l3 3", bin: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5", copy: "M9 9h11v11H9zM15 9V4H4v11h5", flag: "M6 21V4h12l-3 4 3 4H6", plus: "M12 5v14M5 12h14", out: "M9 7h8v8M17 7L7 17", bell: "M6 17V11a6 6 0 0 1 12 0v6l2 2H4zM10 21h4",
  yes: "M5 13l4 4L19 7", no: "M7 7l10 10M17 7L7 17",
};
export const icon = (name) => svg("svg", {viewBox: "0 0 24 24", class: "icon", "aria-hidden": "true"}, svg("path", {d: ICONS[name]}));

const number = (digits) => new Intl.NumberFormat("en-US", {minimumFractionDigits: digits, maximumFractionDigits: digits});
const TWO = number(2), ONE = number(1), NONE = number(0);
export const isNumber = (x) => typeof x === "number" && Number.isFinite(x);
export const price = (x) => (isNumber(x) ? (x >= 10000 ? NONE : TWO).format(x) : "-");
export const percent = (x, digits = 1) => {
  if (!isNumber(x)) return "-";
  const text = (digits === 0 ? NONE : digits === 2 ? TWO : ONE).format(Math.abs(x));
  return (Number(text) === 0 ? "" : x > 0 ? "+" : "\u2212") + text + "%";
};
// a number stays left to right inside a Hebrew line; its colour never speaks alone (the sign does)
export const num = (text, tone = "") => el("bdi", {class: ("n " + tone).trim(), dir: "ltr"}, text);
export const move = (x, digits) => num(percent(x, digits), !isNumber(x) || Math.abs(x) < 0.005 ? "" : x > 0 ? "up" : "down");
export const ticker = (t) => el("bdi", {class: "ticker", dir: "ltr", translate: "no"}, t);

// a stock's round mark: the company's logo (market/logos.py) over its first letter, which stays
// when there is no logo, or none came
const logos = new Map();
const logo = (t) => (logos.get(t) ? el("img", {src: "/api/app?" + new URLSearchParams({op: "image", path: `logos/${logos.get(t)}.png`}), alt: "", width: 128, height: 128,
  loading: "lazy", decoding: "async", on: {error: (e) => e.target.remove()}}) : "");
export const badge = (t) => el("span", {class: "badge b" + ([...t].reduce((n, c) => (n * 31 + c.charCodeAt(0)) % 997, 7) % 8), "data-stock": t, dir: "ltr", "aria-hidden": "true", translate: "no"}, t[0], logo(t));
export function dress(index) {
  for (const [t, name] of Object.entries(index || {})) if (name) logos.set(t, name);
  for (const mark of document.querySelectorAll(".badge[data-stock]")) if (!mark.querySelector("img")) mark.append(logo(mark.dataset.stock));
}

const ISRAEL = "Asia/Jerusalem";
const format = (options) => new Intl.DateTimeFormat("he-IL", {timeZone: ISRAEL, ...options});
const CLOCK = format({hour: "2-digit", minute: "2-digit"}), WEEKDAY = format({weekday: "long", day: "numeric", month: "long"});
const SHORT = format({day: "numeric", month: "numeric"}), DAY_KEY = new Intl.DateTimeFormat("en-CA", {timeZone: ISRAEL});
export const clock = (when) => CLOCK.format(new Date(when));
export const dayKey = (when = Date.now()) => DAY_KEY.format(new Date(when));
export const shortDay = (key) => SHORT.format(new Date(key + "T12:00:00Z"));
export const addDays = (key, n) => new Date(Date.parse(key + "T12:00:00Z") + n * 864e5).toISOString().slice(0, 10);
export function dayName(key) {
  const today = dayKey();
  if (key === today) return "היום";
  if (key === addDays(today, -1)) return "אתמול";
  return WEEKDAY.format(new Date(key + "T12:00:00Z"));
}
// a stock's coming report (reports.json: ticker -> [day, "bmo" | "amc" | ...]): in words when it is
// at most five days ahead, "" otherwise
const REPORT_WHEN = {bmo: "לפני הפתיחה", amc: "אחרי הסגירה", dmh: "בזמן המסחר"};
export const reportOf = (days, t) => { const r = (days || {})[t]; return r && r[0] >= dayKey() ? {day: r[0], when: REPORT_WHEN[r[1]] || "", ahead: Math.round((Date.parse(r[0]) - Date.parse(dayKey())) / 864e5)} : null; };
export function reportSoon(days, t) {
  const r = reportOf(days, t);
  return !r || r.ahead > 5 ? "" : r.ahead === 0 ? "היום" : r.ahead === 1 ? "מחר" : `בעוד ${r.ahead} ימים`;
}
export function span(ms) {
  const minutes = Math.max(0, Math.round(ms / 60000)), hours = Math.floor(minutes / 60);
  if (minutes < 60) return minutes === 1 ? "דקה" : `${minutes} דקות`;
  if (hours < 24) return `${hours}:${String(minutes % 60).padStart(2, "0")} שעות`;
  const days = Math.round(hours / 24);
  return days === 1 ? "יום" : days === 2 ? "יומיים" : `${days} ימים`;
}

let hiding;
export function toast(text, action) {
  const box = document.getElementById("toast");
  clearTimeout(hiding);
  box.replaceChildren(el("span", {}, text), action ? el("button", {type: "button", on: {click: () => { box.classList.remove("on"); action.run(); }}}, action.name) : "");
  box.classList.add("on");
  hiding = setTimeout(() => box.classList.remove("on"), action ? 6000 : 4000);
}
