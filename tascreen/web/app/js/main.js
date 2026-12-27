// The frame: which screen the address names, the tabs, signing in, and keeping up to date.
import {feed, net} from "./api.js";
import {clock, el, icon} from "./dom.js";
import {device} from "./push.js";
import * as views from "./views.js";

const $ = (id) => document.getElementById(id), view = $("view");
const TABS = [["today", "#/", "היום"], ["alerts", "#/alerts", "התראות"], ["list", "#/list", "הרשימה"], ["news", "#/news", "חדשות"], ["stock", "#/stock", "מניה"]];
const TITLES = {today: "היום", alerts: "התראות", list: "הרשימה", news: "חדשות", stock: "מניה", item: "הודעה", settings: "הגדרות"};
const LIVE = new Set(["today", "alerts", "news"]);     // the screens that follow the messages
let shown = {}, turn = 0;
const places = new Map();                              // address -> how far it was scrolled

document.documentElement.dataset.theme = localStorage.getItem("theme") || "auto";
$("back").append(icon("back"));
$("gear").append(icon("gear"));
$("back").addEventListener("click", () => (shown.inside ? history.back() : (location.hash = "#/")));
$("tabs").append(...TABS.map(([name, href, text]) => el("a", {href, "data-tab": name}, icon(name), el("span", {}, text))));
$("viewer").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });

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
  $("fresh").textContent = net.kept ? "בלי חיבור, עותק שמור" : net.at ? `עודכן ${clock(net.at)}` : "";
  $("fresh").classList.toggle("old", net.kept);
}

// `quiet`: the same screen again with new messages; the page stays where it is
async function show(quiet = false) {
  const mine = ++turn, to = where(), address = location.hash || "#/";
  if (!quiet) {
    if (shown.address) places.set(shown.address, scrollY);
    shown = {address, name: to.name, inside: shown.address !== undefined};
    $("title").textContent = TITLES[to.name];
    document.title = TITLES[to.name] + " | הסורק";
    $("back").hidden = !(to.name === "item" || to.name === "settings" || (to.name === "stock" && to.id));
    const tab = {item: "alerts"}[to.name] || to.name;
    for (const a of $("tabs").children) { if (a.dataset.tab === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); }
    view.setAttribute("aria-busy", "true");
  }
  const slow = quiet ? 0 : setTimeout(() => { if (mine === turn) view.replaceChildren(el("p", {class: "loading"}, "טוען…")); }, 250);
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
  view.replaceChildren(next);
  view.removeAttribute("aria-busy");
  fresh();
  if (!quiet) scrollTo(0, places.get(address) || 0);
  if (navigator.clearAppBadge) navigator.clearAppBadge().catch(() => {});
}
function signIn() {
  frame(false);
  view.removeAttribute("aria-busy");
  view.replaceChildren(views.login(() => { shown = {}; show(); }));
}

async function follow() {
  if (document.visibilityState !== "visible" || document.body.classList.contains("signed-out") || !LIVE.has(where().name) || $("viewer").open) return;
  const changed = await feed.refresh().catch(() => false);
  if ((changed || where().name === "today") && !view.querySelector("details[open]")) await show(true); else fresh();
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
device.keep().catch(() => {});
