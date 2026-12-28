// "Tell me when it crosses a price": the sheet on a stock's screen, and the list of all of them.
import {get, learn, post} from "./api.js";
import {el, icon, num, price, ticker, toast} from "./dom.js";
import {open} from "./lists.js";

const short = (s) => s.split(":").pop();
const all = async () => (await get("alarms")).alerts;
const change = async (body) => { const saved = await post("alarm", body); learn("alarms", saved); return saved.alerts; };

function rows(alerts, redraw, named) {
  return el("ul", {class: "options alarms"}, alerts.map((a) => el("li", {},
    el("span", {class: "grow"}, named ? [el("a", {href: "#/stock/" + encodeURIComponent(short(a.symbol))}, ticker(short(a.symbol))), " "] : "", a.side === "up" ? "עולה ל-" : "יורדת ל-", num(price(a.price))),
    el("button", {class: "icon-button", type: "button", "aria-label": `מחיקת ההתראה על ${short(a.symbol)} ב-${price(a.price)}`, on: {click: async (e) => {
      e.currentTarget.disabled = true;
      try { redraw(await change({what: "remove", id: a.id})); } catch (error) { toast(error.message); redraw(alerts); }
    }}}, icon("bin")))));
}

export async function sheet(symbol, close) {
  const input = el("input", {type: "text", id: "alarm-price", inputmode: "decimal", dir: "ltr", autocomplete: "off", maxlength: 12, enterkeyhint: "done", placeholder: price(close), "aria-describedby": "alarm-help"});
  const box = el("div", {}), draw = (alerts) => { const mine = alerts.filter((a) => short(a.symbol) === symbol); box.replaceChildren(mine.length ? rows(mine, draw, false) : ""); };
  open(`התראת מחיר על ${symbol}`, el("form", {class: "add", on: {submit: async (e) => {
    e.preventDefault();
    const value = Number(input.value.replaceAll(",", "").replaceAll("$", "").trim()), button = e.currentTarget.querySelector("button");
    if (!(value > 0)) { toast("כתוב מחיר בדולרים, למשל 150."); input.focus(); return; }
    button.disabled = true;
    try {
      draw(await change({what: "add", ticker: symbol, price: value}));
      input.value = "";
      toast(`תגיע התראה כש-${symbol} תגיע ל-${price(value)}`);
    } catch (error) { toast(error.message); }
    button.disabled = false;
  }}}, el("label", {for: "alarm-price"}, "המחיר בדולרים"), input, el("button", {class: "primary", type: "submit"}, "קביעה")),
  el("p", {class: "small", id: "alarm-help"}, "הבוט בודק כל 5 דקות בשעות המסחר, והמחיר באיחור של כ-15 דקות. ההתראה נשלחת פעם אחת ונמחקת."), box);
  input.focus();
  try { draw(await all()); } catch (error) { toast(error.message); }
}

// all of them, for the settings
export async function everything() {
  const box = el("div", {}), draw = (alerts) => box.replaceChildren(alerts.length ? rows(alerts, draw, true) : el("p", {class: "note"}, "אין. קובעים במסך של מניה, בכפתור “התראת מחיר”."));
  draw(await all());
  return box;
}
