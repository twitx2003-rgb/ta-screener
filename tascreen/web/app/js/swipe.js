// Back with a drag from the right to the left, as an iPhone in Hebrew does it (owner, 2026-12-27):
// the screen follows the finger, the one before it shows underneath, and letting go early puts it
// back. It starts at the screen's right edge, or anywhere that does not itself move sideways.
const EDGE = 28, DECIDE = 6, FAR = 0.35, FAST = 0.35, SETTLE_MS = 220, GIVE_UP_MS = 1500;
const SIDEWAYS = ".filters, .indexes, .scroll, .stage, .chart-box, .tabs, input, select, textarea";
const still = matchMedia("(prefers-reduced-motion: reduce)");

// `before()`: what is under the screen, {title, nodes, top}, or null when there is nowhere to go back to.
// `back()`: go there; the caller calls `settle()` once it is drawn.
export function swipe({bar, view, viewer, before, back}) {
  let start = null, drag = null, giveUp = 0;

  function begin() {
    if (document.querySelector("dialog.sheet[open]")) return false;
    if (viewer.open) { drag = {moves: [viewer], viewer: true}; viewer.classList.add("dragged"); return true; }
    const page = before();
    if (!page) return false;
    const under = document.createElement("div"), head = document.createElement("div"), title = document.createElement("p"), body = document.createElement("div");
    under.className = "under"; under.inert = true; under.setAttribute("aria-hidden", "true");
    head.className = "bar"; title.className = "bar-title"; title.textContent = page.title || ""; head.append(title);
    body.className = "page still"; body.append(...(page.nodes || []));
    body.style.setProperty("margin-top", -(page.top || 0) + "px");
    under.append(head, body);
    document.body.append(under);
    document.body.classList.add("dragging");
    drag = {moves: [bar, view], under};
    return true;
  }
  function place(x, ms = 0) {
    for (const node of drag.moves) {
      node.style.transition = ms ? `transform ${ms}ms cubic-bezier(.2, .8, .3, 1)` : "none";
      node.style.transform = `translateX(${x}px)`;
    }
  }
  function settle() {
    clearTimeout(giveUp);
    if (!drag) return;
    for (const node of drag.moves) { node.style.removeProperty("transition"); node.style.removeProperty("transform"); }
    viewer.classList.remove("dragged");
    document.body.classList.remove("dragging");
    if (drag.under) drag.under.remove();
    drag = null;
  }
  function finish(goes) {
    const mine = drag, ms = still.matches ? 0 : SETTLE_MS;
    mine.ending = true;
    place(goes ? -innerWidth : 0, ms);
    setTimeout(() => {
      if (drag !== mine) return;
      if (!goes) return settle();
      if (mine.viewer) { viewer.close(); return settle(); }
      giveUp = setTimeout(settle, GIVE_UP_MS);
      back();
    }, ms);
  }

  document.addEventListener("touchstart", (e) => {
    if (drag && !drag.ending) finish(false);                      // a second finger: not a drag back
    start = null;
    if (e.touches.length !== 1 || drag || (window.visualViewport && visualViewport.scale > 1.01)) return;
    const {clientX: x, clientY: y, target} = e.touches[0];
    if (x < innerWidth - EDGE && target.closest && target.closest(SIDEWAYS)) return;
    start = {x, y, at: e.timeStamp, last: x, lastAt: e.timeStamp, speed: 0};
  }, {passive: true});
  document.addEventListener("touchmove", (e) => {
    if (!start) return;
    const {clientX: x, clientY: y} = e.touches[0], dx = x - start.x, dy = y - start.y;
    if (!drag) {
      if (Math.max(Math.abs(dx), Math.abs(dy)) < DECIDE) return;
      if (dx > 0 || Math.abs(dx) < 1.2 * Math.abs(dy) || !e.cancelable || !begin()) { start = null; return; }
    }
    e.preventDefault();                                           // not a scroll, and no tap at its end
    const took = e.timeStamp - start.lastAt;
    if (took > 0) { start.speed = (start.last - x) / took; start.last = x; start.lastAt = e.timeStamp; }
    place(Math.min(0, dx));
  }, {passive: false});
  document.addEventListener("touchend", (e) => {
    if (!start || !drag || drag.ending) { start = null; return; }
    const went = start.x - start.last, speed = e.timeStamp - start.lastAt > 80 ? 0 : start.speed;
    start = null;
    finish(speed > -FAST && (went > innerWidth * FAR || (speed > FAST && went > 24)));
  }, {passive: true});
  // the phone's own back drag took over, or a call came in: only one of the two goes back
  document.addEventListener("touchcancel", () => { start = null; if (drag && !drag.ending) settle(); }, {passive: true});
  return {settle, busy: () => Boolean(drag)};
}

// A row that a drag from the left to the right takes away (owner, 2026-12-27): `gone()` once it is out.
export function slides(row, gone) {
  let start = null, on = false;
  const place = (x, ms = 0) => { row.style.transition = ms ? `transform ${ms}ms ease-out` : "none"; row.style.transform = `translateX(${x}px)`; };
  const rest = () => { on = false; row.classList.remove("sliding"); row.style.removeProperty("transition"); row.style.removeProperty("transform"); };
  const home = () => { place(0, SETTLE_MS); setTimeout(rest, SETTLE_MS); };
  row.addEventListener("touchstart", (e) => {
    start = e.touches.length === 1 && !on ? {x: e.touches[0].clientX, y: e.touches[0].clientY, last: 0, at: e.timeStamp, speed: 0} : null;
  }, {passive: true});
  row.addEventListener("touchmove", (e) => {
    if (!start) return;
    const dx = e.touches[0].clientX - start.x, dy = e.touches[0].clientY - start.y;
    if (!on) {
      if (Math.max(Math.abs(dx), Math.abs(dy)) < DECIDE) return;
      if (dx < 1.2 * Math.abs(dy) || !e.cancelable) { start = null; return; }
      on = true;
      row.classList.add("sliding");
    }
    e.preventDefault();
    if (e.timeStamp > start.at) { start.speed = (dx - start.last) / (e.timeStamp - start.at); start.last = dx; start.at = e.timeStamp; }
    place(Math.max(0, dx));
  }, {passive: false});
  row.addEventListener("touchend", (e) => {
    if (!start || !on) { start = null; return; }
    const {last, at, speed} = start, now = e.timeStamp - at > 80 ? 0 : speed;
    start = null;
    if (now > -FAST && (last > row.offsetWidth * FAR || (now > FAST && last > 40))) {
      place(row.offsetWidth, still.matches ? 0 : SETTLE_MS);
      setTimeout(() => { rest(); gone(); }, still.matches ? 0 : SETTLE_MS);
    } else home();
  }, {passive: true});
  row.addEventListener("touchcancel", () => { start = null; if (on) home(); }, {passive: true});
  return row;
}
