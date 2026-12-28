// The app's data: one address (/api/app), and the messages kept in memory by day.
import {addDays, dayKey} from "./dom.js";

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
export const net = {kept: false, at: 0};             // the last answer: a kept copy, and when a fresh one came

const address = (op, query) => "/api/app?" + new URLSearchParams({op, ...query});
async function call(op, {query = {}, body} = {}) {
  let answer;
  try {
    answer = await fetch(address(op, query), body === undefined
      ? {headers: {Accept: "application/json"}}
      : {method: "POST", headers: {"Content-Type": "application/json", "X-App": "1"}, body: JSON.stringify(body)});
  } catch {
    throw new ApiError(0, "אין חיבור לאינטרנט. נסה שוב כשתהיה קליטה.");
  }
  const text = await answer.text().catch(() => "");
  let data = null;
  try { data = JSON.parse(text); } catch { /* not ours: the status says enough */ }
  if (answer.status === 401 && body === undefined) forget();
  if (!answer.ok) throw new ApiError(answer.status, (data && data.message) || "הנתונים לא זמינים כרגע. נסה שוב בעוד רגע.");
  net.kept = answer.headers.get("X-Kept") === "1";
  if (!net.kept) net.at = Date.now();
  return {data, text};
}
export const post = async (op, body = {}) => (await call(op, {body})).data;

// A screen opens at once from what the phone has (memory, else the service worker's last copy) and
// the network is asked behind it; `watch` hears when the answer came, and whether it was different.
const memory = new Map(), asking = new Map(), FRESH_MS = 20000;
let heard = () => {};
export const watch = (listener) => { heard = listener; };
export function forget() { memory.clear(); feed.clear(); }
async function copy(url) {
  try {
    const kept = await (await caches.open("data")).match(url);
    return kept ? await kept.text() : null;
  } catch { return null; }                           // no storage here: the network alone
}
function renew(op, query) {
  const key = address(op, query);
  if (!asking.has(key)) {
    asking.set(key, call(op, {query}).then(({data, text}) => {
      const had = memory.get(key);
      memory.set(key, {data, text, at: Date.now()});
      if (had) heard(had.text !== text);
      return data;
    }).finally(() => asking.delete(key)));
  }
  return asking.get(key);
}
const behind = (promise) => promise.catch((error) => { if (error.status === 401) heard(true); });
export async function get(op, query) {
  const key = address(op, query);
  if (!memory.has(key)) {
    const text = await copy(key);
    if (text !== null && !memory.has(key)) memory.set(key, {data: JSON.parse(text), text, at: 0});
  }
  const have = memory.get(key);
  if (!have) return renew(op, query);
  if (Date.now() - have.at > FRESH_MS) behind(renew(op, query));
  return have.data;
}
export const again = (op, query) => behind(renew(op, query));
export function learn(op, change) {                  // what the phone itself has just changed
  const have = memory.get(address(op));
  if (have) { have.data = {...have.data, ...change}; have.text = JSON.stringify(have.data); have.at = Date.now(); }
}
export const file = (path) => get("file", {path});
export const imageUrl = (path) => (/^https:\/\/(?:cdn|video|video\.cdn)\.bsky\.app\//.test(path) ? path : /^(?:img|logos)\//.test(path)
  ? "/api/app?" + new URLSearchParams({op: "image", path}) : "");

const byDay = new Map(), DAYS = 4, KEPT = "/kept/feed";
export const feed = {
  oldest: null, asked: null, at: 0, going: null,     // `asked`: the day of the last answer from the network
  all() { return [...byDay.keys()].sort().reverse().flatMap((d) => byDay.get(d)); },
  find(id) { return this.all().find((x) => x.id === id); },
  keep(items, from, count) {
    for (let i = 0; i < count; i++) byDay.set(addDays(from, -i), []);
    for (const x of items) {
      const day = dayKey(x.at);
      if (!byDay.has(day)) byDay.set(day, []);
      byDay.get(day).push(x);
    }
    const last = addDays(from, 1 - count);
    if (!this.oldest || last < this.oldest) this.oldest = last;
  },
  // the messages for a screen: at once when the phone has any, the new ones behind it
  async ready() {
    if (!this.oldest) {
      const text = await copy(KEPT), today = dayKey(), first = addDays(today, 1 - DAYS);
      const items = text === null ? [] : JSON.parse(text).filter((x) => dayKey(x.at) >= first);
      if (!this.oldest && items.length) this.keep(items, today, DAYS);
    }
    if (!this.oldest) return this.refresh();
    if (Date.now() - this.at > FRESH_MS / 2) behind(this.refresh().then((changed) => heard(changed)));
    return false;
  },
  // today and yesterday; every day since the last answer (the first time: four). Says whether something changed.
  refresh() {
    this.going = this.going || this.ask().finally(() => { this.going = null; });
    return this.going;
  },
  async ask() {
    const seen = () => this.all().map((x) => x.id).join(), before = seen(), today = dayKey();
    const count = this.asked ? Math.min(7, 2 + Math.round((Date.parse(today) - Date.parse(this.asked)) / 864e5)) : DAYS;
    const {data} = await call("feed", {query: {day: today, count}});
    this.keep(data.items, today, count);
    this.asked = today;
    this.at = Date.now();
    const changed = before !== seen();
    if (changed) {
      const text = JSON.stringify(this.all().slice(0, 400));
      caches.open("data").then((c) => c.put(KEPT, new Response(text))).catch(() => {});
    }
    return changed;
  },
  async older() {
    const from = addDays(this.oldest || dayKey(), -1), {items} = (await call("feed", {query: {day: from, count: 7}})).data;
    this.keep(items, from, 7);
    return items.length;
  },
  async open(id) {
    const m = /^(\d{4})(\d\d)(\d\d)-/.exec(id);
    if (!m) return null;
    if (!this.oldest) await this.ready();
    const have = this.find(id);
    if (have) return have;
    const {items} = (await call("feed", {query: {day: `${m[1]}-${m[2]}-${m[3]}`, count: 1}})).data;
    return items.find((x) => x.id === id) || null;
  },
  clear() { byDay.clear(); this.oldest = this.asked = null; this.at = 0; },
};
