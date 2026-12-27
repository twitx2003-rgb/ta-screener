// The bot's messages (Telegram's small HTML) as elements. Only the tags below pass, an address only
// when it is https; everything else becomes plain text.
import {el} from "./dom.js";

const TAGS = {B: "strong", STRONG: "strong", I: "em", EM: "em", U: "u", S: "s", CODE: "code", PRE: "pre", BLOCKQUOTE: "blockquote"};
const TICKER = /^[A-Z][A-Z0-9]{0,5}(?:[.-][A-Z])?$/, CHART = /^https:\/\/(?:finance\.yahoo|www\.tradingview)\.com\//;   // alerts._link
const STOCK = /^(?:\d+\. )?(?=[A-Z][A-Z0-9.-]{0,9} · )/;
const EMOJI = /^(?:[\p{Extended_Pictographic}\uFE0F\u200D\u{1F1E6}-\u{1F1FF}\s])+/u;

const LTR_NUMBER = /((?<![\p{L}\d/])[+\-\u2212]\d(?:[\d,.]*\d)?%?)/gu;        // a signed number in a Hebrew line keeps its sign in front

export function inline(text) {
  return text.split(LTR_NUMBER).map((part, i) => (i % 2 ? el("bdi", {dir: "ltr", class: "n"}, part) : part));
}

function convert(node) {
  if (node.nodeType === Node.TEXT_NODE) return inline(node.data);
  if (node.nodeType !== Node.ELEMENT_NODE) return "";
  const children = [...node.childNodes].map(convert);
  if (node.tagName === "A") {
    const address = node.getAttribute("href") || "", text = node.textContent.trim();
    if (CHART.test(address) && TICKER.test(text)) return el("a", {href: "#/stock/" + text, class: "ticker", dir: "ltr"}, text);
    if (!address.startsWith("https://")) return children;
    const arrow = text === "↗";
    return el("a", {href: address, target: "_blank", rel: "noopener noreferrer"}, arrow ? "למקור" : children);
  }
  return TAGS[node.tagName] ? el(TAGS[node.tagName], {}, children) : children;
}

const parse = (html) => new DOMParser().parseFromString(html, "text/html").body;
export const plain = (html) => parse(html).textContent;

// paragraphs: an empty line parts them, a line starting with • is an item
export function rich(html) {
  const out = el("div", {class: "rich"});
  for (const block of html.split(/\n{2,}/)) {
    if (!block.trim()) continue;
    const lines = block.split("\n"), p = el("p", {});
    lines.forEach((line, i) => p.append(el("span", {class: line.trimStart().startsWith("•") ? "line item" : "line"},
      convertLine(line.replace(/^\s*•\s*/, "")), i < lines.length - 1 ? "\n" : "")));
    out.append(p);
  }
  return out;
}
const convertLine = (line) => [...parse(line).childNodes].map(convert);

// what a message says does not change: each is read once
function once(read) {
  const known = new WeakMap();
  return (item) => { if (!known.has(item)) known.set(item, read(item)); return known.get(item); };
}

// {title, rest} of a message, the first line's emoji left out (the app has its own marks)
export const summary = once((item) => {
  let lines = plain(item.html).split("\n").map((l) => l.trim()).filter(Boolean);
  const stock = (lines[0] || "").startsWith("⚡") ? lines.findIndex((l) => STOCK.test(l)) : -1;
  if (stock > 0) {                                      // a crossing opens with the stock (appfeed.headline)
    const [who, name, ...numbers] = lines[stock].replace(STOCK, "").split(" · ");
    lines = [`${who}, ${name}`, numbers.join(", "), ...lines.slice(stock + 1)];
  }
  const title = (lines[0] || "עדכון").replace(EMOJI, "") || lines[0];
  return {title, rest: lines.slice(1).map((l) => l.replace(EMOJI, "").replace(/^•\s*/, "")).join(" ")};
});
// the one stock a message is about, for its mark
export function about(item) {
  const found = ["live", "analysis"].includes(item.kind) && /(?:^|· )([A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?)(?=,| ·|$)/.exec(summary(item).title);
  return found ? found[1] : "";
}
export function withoutTitle(html) {
  const at = html.indexOf("\n");
  return at < 0 ? "" : html.slice(at + 1).replace(/^\n+/, "");
}

// a news message holds one story or more, each opened by its mark (xnews.item)
const MARK = /^(🔴|🟠|🔵)\s*/u;
export const stories = once((item) => {
  const parts = item.html.split(/\n{2,}(?=(?:🔴|🟠|🔵))/u).filter((p) => MARK.test(p.trim()));
  if (!parts.length) return [];
  const pictures = item.images || [];            // one for each story, or no telling whose they are
  return parts.map((part, i) => {
    const lines = part.trim().split("\n"), mark = MARK.exec(lines[0])[1];
    const story = {item, key: `${item.id}/${i}`, at: item.at, level: mark === "🔴" ? 3 : mark === "🟠" ? 2 : 1, body: [], images: pictures.length === parts.length ? [pictures[i]] : i === 0 ? pictures : []};
    const head = lines[0].replace(MARK, "");
    story.head = head;
    for (const line of lines.slice(1)) {
      if (line.startsWith("💡")) story.why = line.replace(/^💡\s*/u, "");
      else if (line.startsWith("📊")) story.picture = line.replace(/^📊\s*/u, "");
      else story.body.push(line);
    }
    return story;
  });
});
export const lineOf = convertLine;
const words = once((item) => plain(item.html));
export const mentions = (item, symbol) => new RegExp(`(^|[^A-Z0-9.])${symbol.replace(".", "\\.")}(?![A-Z0-9])`).test(words(item));
