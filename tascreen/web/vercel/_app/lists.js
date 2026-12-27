// The owner's stock lists, changed from the app at once (owner, 2026-12-27: "the lists exactly as
// in TradingView"). `lists.json` on the state repository's branch `lists`, the file that
// tascreen/market/lists.py edits from Telegram: {"lists": [{id, name, symbols}], "flags": {symbol:
// colour}}. As on TradingView, a "###NAME" among the symbols opens a section.
"use strict";
const COLOURS = ["red", "blue", "green", "orange", "purple", "cyan", "pink"];
const LISTS_MAX = 60, SYMBOLS_MAX = 600, NAME_MAX = 40;
const FULL = /^[A-Z0-9_]{1,12}:[A-Z0-9._!/-]{1,24}$/, HEAD = "###";

class Refused extends Error {}
const refuse = (message) => { throw new Refused(message); };
const isHead = (s) => s.startsWith(HEAD);

function clean(name) {
  const text = String(name || "").replace(/[\p{Cc}\p{Cf}#]/gu, " ").replace(/\s+/g, " ").trim().slice(0, NAME_MAX).trim();
  return text || refuse("צריך לכתוב שם.");
}
function strings(given) {
  const all = Array.isArray(given) ? given.map(String) : [];
  if (!all.length || all.length > SYMBOLS_MAX) refuse("זה לא סימול של מניה.");
  return [...new Set(all)];
}
const symbolsOf = (given) => { const all = strings(given); return all.every((s) => FULL.test(s)) ? all : refuse("זה לא סימול של מניה."); };

// The lists after one change, null when there is nothing to change. Never touches `before`.
function change(before, body, newId = () => "a" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6)) {
  const data = {...before, lists: ((before || {}).lists || []).map((l) => ({...l, id: String(l.id), symbols: [...(l.symbols || [])]}))};
  const one = data.lists.find((l) => l.id === String(body.list));
  const need = () => one || refuse("הרשימה הזאת כבר לא קיימת.");
  const put = (symbols, at) => {
    const l = need(), fresh = symbols.filter((s) => !l.symbols.includes(s));
    if (!fresh.length) return null;
    if (l.symbols.length + fresh.length > SYMBOLS_MAX) refuse("הרשימה מלאה.");
    l.symbols.splice(Number.isInteger(at) && at >= 0 ? at : l.symbols.length, 0, ...fresh);
    return data;
  };
  const room = () => data.lists.length < LISTS_MAX || refuse("יש כבר יותר מדי רשימות.");
  switch (body.what) {
    case "create": room(); data.lists.push({id: newId(), name: clean(body.name), symbols: []}); return data;
    case "rename": need().name = clean(body.name); return data;
    case "copy": {
      room();
      data.lists.splice(data.lists.indexOf(need()) + 1, 0, {id: newId(), name: clean("עותק של " + (one.name || "הרשימה")), symbols: [...one.symbols]});
      return data;
    }
    case "delete": if (!one) return null; data.lists = data.lists.filter((l) => l !== one); return data;
    case "add": return put(symbolsOf(body.symbols), body.at);
    case "section": return put([HEAD + clean(body.name)], body.at);
    case "retitle": {
      const l = need(), at = l.symbols.indexOf(String(body.from)), to = HEAD + clean(body.name);
      if (at < 0 || !isHead(l.symbols[at]) || l.symbols.includes(to)) return null;
      l.symbols[at] = to;
      return data;
    }
    case "remove": {
      const l = need(), out = strings(body.symbols), left = l.symbols.filter((s) => !out.includes(s));
      if (left.length === l.symbols.length) return null;
      l.symbols = left;
      return data;
    }
    case "order": {                                    // what came in meanwhile stays, at the end
      const l = need(), given = strings(body.symbols).filter((s) => l.symbols.includes(s));
      l.symbols = [...given, ...l.symbols.filter((s) => !given.includes(s))];
      return data;
    }
    case "flag": {
      const [symbol] = symbolsOf([body.symbol]), flags = {...data.flags};
      if (body.colour === null) delete flags[symbol]; else if (COLOURS.includes(body.colour)) flags[symbol] = body.colour; else refuse("אין צבע כזה.");
      return {...data, flags};
    }
    default: return refuse("לא הבנתי את הבקשה.");
  }
}

const shown = (data) => ({lists: ((data || {}).lists || []).map((l) => ({id: String(l.id), name: l.name || "", symbols: (l.symbols || []).filter((s) => typeof s === "string")})),
                          flags: (data || {}).flags || {}});

module.exports = {change, shown, Refused, FULL};
