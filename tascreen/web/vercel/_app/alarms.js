// The owner's own price alerts (owner, 2026-12-28: "tell me when a stock crosses a price"), in
// `price_alerts.json` on the state repository's branch `lists`; the live watch tells each one once
// and takes it off (tascreen/price_alerts.py).
"use strict";
const {Refused, FULL} = require("./lists.js");
const ALERTS_MAX = 50;
const refuse = (message) => { throw new Refused(message); };

// `add`: {symbol, price} with `now`, the stock's price; `remove`: {id}. null: nothing to change.
function change(before, body, now, stamp = new Date()) {
  const have = ((before || {}).alerts || []);
  if (body.what === "remove") {
    const left = have.filter((a) => a.id !== String(body.id));
    return left.length === have.length ? null : {...before, alerts: left};
  }
  if (body.what !== "add") return refuse("לא הבנתי את הבקשה.");
  const price = Number(body.price);
  if (!FULL.test(body.symbol || "")) return refuse("הבוט לא מכיר את המניה הזאת. הוסף אותה קודם לרשימה שלך.");
  if (!(price > 0 && price < 1e7)) return refuse("כתוב מחיר בדולרים, למשל 150.");
  if (!(now > 0)) return refuse("המחיר של המניה לא זמין כרגע. נסה שוב בעוד דקה.");
  if (price === now) return refuse("זה בדיוק המחיר עכשיו. בחר מחיר אחר.");
  if (have.some((a) => a.symbol === body.symbol && a.price === price)) return null;
  if (have.length >= ALERTS_MAX) return refuse(`אפשר עד ${ALERTS_MAX} התראות מחיר. מחק אחת קודם.`);
  const id = "p" + stamp.getTime().toString(36) + Math.random().toString(36).slice(2, 6);
  return {...before, alerts: [...have, {id, symbol: body.symbol, price, side: price > now ? "up" : "down", made: stamp.toISOString()}]};
}
const shown = (data) => ({alerts: ((data || {}).alerts || []).map(({id, symbol, price, side}) => ({id, symbol, price, side}))});
module.exports = {change, shown};
