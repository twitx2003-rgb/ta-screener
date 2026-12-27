// The app's data: one address (/api/app), and the messages kept in memory by day.
import {addDays, dayKey} from "./dom.js";

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
export const net = {kept: false, at: 0};             // the last answer: a kept copy, and when a fresh one came

async function call(op, {query = {}, body} = {}) {
  let answer;
  try {
    answer = await fetch("/api/app?" + new URLSearchParams({op, ...query}), body === undefined
      ? {headers: {Accept: "application/json"}}
      : {method: "POST", headers: {"Content-Type": "application/json", "X-App": "1"}, body: JSON.stringify(body)});
  } catch {
    throw new ApiError(0, "אין חיבור לאינטרנט. נסה שוב כשתהיה קליטה.");
  }
  const data = await answer.json().catch(() => null);
  if (!answer.ok) throw new ApiError(answer.status, (data && data.message) || "הנתונים לא זמינים כרגע. נסה שוב בעוד רגע.");
  net.kept = answer.headers.get("X-Kept") === "1";
  if (!net.kept) net.at = Date.now();
  return data;
}
export const get = (op, query) => call(op, {query});
export const post = (op, body = {}) => call(op, {body});
export const file = (path) => get("file", {path});
export const imageUrl = (path) => (/^https:\/\/cdn\.bsky\.app\//.test(path) ? path : /^img\//.test(path)
  ? "/api/app?" + new URLSearchParams({op: "image", path}) : "");

const byDay = new Map();
export const feed = {
  oldest: null,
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
  // today and yesterday (the first time: four days). Says whether something changed.
  async refresh() {
    const before = this.all().map((x) => x.id).join(), today = dayKey(), count = this.oldest ? 2 : 4;
    this.keep((await get("feed", {day: today, count})).items, today, count);
    return before !== this.all().map((x) => x.id).join();
  },
  async older() {
    const from = addDays(this.oldest || dayKey(), -1);
    const {items} = await get("feed", {day: from, count: 7});
    this.keep(items, from, 7);
    return items.length;
  },
  async open(id) {
    const m = /^(\d{4})(\d\d)(\d\d)-/.exec(id);
    if (!m) return null;
    if (!this.find(id)) {
      const day = `${m[1]}-${m[2]}-${m[3]}`, {items} = await get("feed", {day, count: 1});
      const found = items.find((x) => x.id === id);
      if (found) return found;
    }
    return this.find(id) || null;
  },
  clear() { byDay.clear(); this.oldest = null; },
};
