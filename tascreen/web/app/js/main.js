// The frame: which screen the address names, the tabs, signing in, and keeping up to date.
import {feed, file, forget, get, net, watch} from "./api.js";
import {clock, dress, el, icon} from "./dom.js";
import {device} from "./push.js";
import {swipe} from "./swipe.js";
import * as views from "./views.js";

const $ = (id) => document.getElementById(id), view = $("view");
const TABS = [["today", "#/", "היום"], ["alerts", "#/alerts", "התראות"], ["list", "#/list", "הרשימה"], ["news", "#/news", "חדשות"], ["stock", "#/stock", "מניה"]];
const TITLES = {today: "היום", alerts: "התראות", list: "הרשימה", news: "חדשות", stock: "מניה", item: "הודעה", settings: "הגדרות"};
const LIVE = new Set(["today", "alerts", "news", "list", "stock", "settings"]);     // drawn again when their data changed
let shown = {}, turn = 0, drawn = "";
const signedOut = () => document.body.classList.contains("signed-out");
const places = new Map();                              // address -> how far it was scrolled

document.documentElement.dataset.theme = localStorage.getItem("theme") || "auto";
$("back").append(icon("back"));
$("gear").append(icon("gear"));
$("back").addEventListener("click", goBack);
$("tabs").append(...TABS.map(([name, href, text]) => el("a", {href, "data-tab": name}, icon(name), el("span", {}, text))));
// A tab answers the finger, not its lifting; the one that is open goes back to its top.
$("tabs").addEventListener("pointerdown", (e) => {
  const tab = e.target.closest("a");
  if (!tab || e.button) return;
  if (tab.getAttribute("href") === (location.hash || "#/")) scrollTo({top: 0, behavior: "smooth"}); else location.hash = tab.getAttribute("href");
});
document.addEventListener("touchstart", () => {}, {passive: true});      // iOS shows :active only then
$("viewer").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });

// How deep the owner is: every address of this app carries its number, so "back" never leaves the app.
// A message opened by a notification has nothing before it: back is the first screen.
const PAGES = 12, pages = new Map();                   // number -> {title, nodes, top}: what a drag back uncovers
let depth = 0, drawnAt = -1;
function count(fresh_) {
  if (!history.state || typeof history.state.n !== "number") history.replaceState({n: fresh_ ? 0 : depth + 1}, "");
  depth = history.state.n;
}
const isFirst = () => (location.hash || "#/") === "#/";
function goBack() {
  if (depth > 0) return history.back();
  if (isFirst()) return drags.settle();
  history.replaceState({n: 0}, "", "#/");
  show();
}
const drags = swipe({bar: $("bar"), view, viewer: $("viewer"), back: goBack,
  before: () => (signedOut() ? null : depth > 0 ? pages.get(depth - 1) || {} : isFirst() ? null : {title: TITLES.today})});
// the screen that leaves is kept as it stood
function leave() {
  if (drawnAt < 0 || drawnAt === depth) return;
  pages.set(drawnAt, {title: titleAt, nodes: [...view.childNodes], top: topAt});
  for (const n of pages.keys()) if (n < depth - PAGES || n > depth) pages.delete(n);
  drawnAt = -1;
}
let titleAt = "", topAt = 0;

function where() {
  const [path, query] = location.hash.replace(/^#\/?/, "").split("?"), [name, id] = path.split("/");
  const known = name === "" ? "today" : name;
  return {name: Object.hasOwn(TITLES, known) ? known : "today", id, query: new URLSearchParams(query || "")};
}
function screen({name, id, query}) {
  if (name === "item") return views.message({id: id || ""});
  if (name === "stock") return id ? views.stock({id}) : views.search();
  return {today: views.today, alerts: views.alerts, list: views.list, news: views.news, settings: views.settings}[name]({query});
}
function frame(on) { $("bar").hidden = $("tabs").hidden = !on; document.body.classList.toggle("signed-out", !on); }
function fresh() {
  $("fresh").textContent = net.kept ? "בלי חיבור, עותק שמור" : net.at ? `עודכן ${clock(net.at)}` : "מתעדכן…";
  $("fresh").classList.toggle("old", net.kept);
}

// `quiet`: the same screen again with new messages; the page stays where it is
async function show(quiet = false) {
  const mine = ++turn, to = where(), address = location.hash || "#/";
  if (!quiet) {
    if (shown.address) { places.set(shown.address, scrollY); if (drawnAt >= 0) { topAt = scrollY; titleAt = TITLES[shown.name]; } }
    count(shown.address === undefined);
    shown = {address, name: to.name};
    $("title").textContent = TITLES[to.name];
    document.title = TITLES[to.name] + " | הסורק";
    $("back").hidden = !(to.name === "item" || to.name === "settings" || (to.name === "stock" && to.id));
    const tab = {item: "alerts"}[to.name] || to.name;
    for (const a of $("tabs").children) { if (a.dataset.tab === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); }
    view.setAttribute("aria-busy", "true");
  }
  const slow = quiet ? 0 : setTimeout(() => { if (mine === turn && !drags.busy()) { leave(); view.replaceChildren(el("p", {class: "loading"}, "טוען…")); } }, 150);
  let next;
  try {
    next = await screen(to);
    frame(true);
  } catch (error) {
    if (error.status === 401) { clearTimeout(slow); return signIn(); }
    if (quiet) return;
    frame(true);
    next = el("div", {class: "empty"}, el("h2", {}, "לא הצלחתי לטעון"), el("p", {}, error.message || "נסה שוב בעוד רגע."), el("button", {class: "primary", type: "button", on: {click: () => show()}}, "נסה שוב"));
    if (!error.status && error.status !== 0) console.error(error);
  }
  clearTimeout(slow);
  if (mine !== turn) return;
  const strip = () => [...view.querySelectorAll(".filters, .indexes")], places_ = drawn === to.name ? strip().map((x) => x.scrollLeft) : [];
  view.classList.toggle("still", quiet || drags.busy());  // the same screen again, or one a drag uncovered, does not play its entrance
  leave();
  view.replaceChildren(next);
  drawnAt = depth;
  strip().forEach((x, i) => { if (places_[i]) x.scrollLeft = places_[i]; });
  drawn = to.name;
  view.removeAttribute("aria-busy");
  fresh();
  if (!quiet) { scrollTo(0, places.get(address) || 0); drags.settle(); }
  if (navigator.clearAppBadge) navigator.clearAppBadge().catch(() => {});
}
function signIn() {
  frame(false);
  drags.settle();
  pages.clear();
  drawnAt = -1;
  view.removeAttribute("aria-busy");
  view.replaceChildren(views.login(async () => { forget(); shown = {}; await show(); warm(); }));
}

// New data came behind a screen: draw it again, but never under a finger, over a word half typed,
// or over something the owner opened.
let touching = false, waits = false, due = 0;
const inUse = () => touching || drags.busy() || $("viewer").open || $("sheet").open || view.querySelector("details[open]")
  || [...view.querySelectorAll("input[type=text], input[type=search], textarea")].some((x) => x.value) || (document.activeElement && /^(SELECT|INPUT|TEXTAREA)$/.test(document.activeElement.tagName) && document.activeElement.id !== "add");
function redraw(after = 60) {
  clearTimeout(due);
  due = setTimeout(() => {
    const {name, id} = where();
    if (!LIVE.has(name) || (name === "stock" && !id) || signedOut()) return;
    waits = Boolean(inUse());
    if (!waits) show(true);
  }, after);
}
addEventListener("pointerdown", (e) => {
  touching = true;
  const link = e.target.closest && e.target.closest('a[href^="#/stock/"]');
  if (link) shard(link.hash.split("/")[2]);              // on its way before the finger lifts
}, {passive: true});
for (const end of ["pointerup", "pointercancel"]) addEventListener(end, () => { touching = false; if (waits) redraw(400); }, {passive: true});
watch((changed) => { if (changed) redraw(); else fresh(); });

const shard = (t) => file(`stocks/${/^[A-Z]/.test(t) ? t[0] : "0"}.json`).catch(() => null);
// what the other screens need, once this one is up
async function warm() {
  if (signedOut()) return;
  try {
    dress(await file("logos.json").catch(() => null));
    const [snapshot] = await Promise.all([file("snapshot.json"), get("market"), get("lists"), file("symbols.json"), get("settings")].map((p) => p.catch(() => null)));
    const listed = snapshot && snapshot.list ? snapshot.list.entries.map((e) => e.ticker) : [];
    if (!(navigator.connection && navigator.connection.saveData)) for (const t of new Map(listed.map((t) => [t[0], t])).values()) await shard(t);
  } catch { /* each screen asks for itself */ }
}

async function follow() {
  if (document.visibilityState !== "visible" || signedOut()) return;
  const changed = await feed.refresh().catch(() => false);
  if (changed || where().name === "today") redraw(); else fresh();
}
addEventListener("hashchange", () => show());
document.addEventListener("visibilitychange", follow);
addEventListener("online", follow);
setInterval(follow, 60000);

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
  navigator.serviceWorker.addEventListener("message", (e) => { if (e.data && e.data.go) location.hash = e.data.go.replace(/^\//, ""); else follow(); });
  let first = !navigator.serviceWorker.controller;     // a new version of the app: once, on its own
  navigator.serviceWorker.addEventListener("controllerchange", () => { if (first) first = false; else location.reload(); });
}
await show();
warm();
device.keep().catch(() => {});
