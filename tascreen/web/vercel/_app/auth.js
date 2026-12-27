// Who may open the app: the owner alone (owner, 2026-12-27).
//
// No password and no new secret: the owner writes "אפליקציה" to the bot, in his own group or in
// his private chat, and gets a code of ten letters that works for ten to twenty minutes. The code
// is an HMAC of the time under a key made of the bot's token (50 bits: not to be guessed), so
// nothing is stored. A good code is changed for a signed cookie of half a year, which scripts
// cannot read. "Sign out everywhere" raises `generation` in settings.json: older cookies stop.
"use strict";
const crypto = require("crypto");

const ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";          // Crockford's: no I, L, O, U
const CODE_WINDOW_S = 600;
const SESSION_S = 180 * 24 * 3600;
const COOKIE = "__Host-ta";

// a key of its own for each use (the same in tascreen/appfeed.py)
function key(token, purpose) {
  return crypto.createHmac("sha256", String(token).trim()).update("ta-screener app " + purpose).digest();
}

function same(a, b) {
  const x = Buffer.from(String(a || "")), y = Buffer.from(String(b || ""));
  return x.length > 0 && x.length === y.length && crypto.timingSafeEqual(x, y);
}

function codeOf(token, window) {
  const bytes = crypto.createHmac("sha256", key(token, "code")).update(String(window)).digest();
  let out = "";
  for (let i = 0; i < 10; i++) out += ALPHABET[bytes[i] % 32];
  return out;
}

function code(token, now) {
  const c = codeOf(token, Math.floor(now / 1000 / CODE_WINDOW_S));
  return c.slice(0, 5) + "-" + c.slice(5);
}

// as people type and paste it: small letters, spaces, a missing dash, O for zero
function clean(text) {
  return String(text || "").toUpperCase().replace(/[^0-9A-Z]/g, "").replace(/O/g, "0").replace(/[IL]/g, "1");
}

function goodCode(token, text, now) {
  const window = Math.floor(now / 1000 / CODE_WINDOW_S), given = clean(text);
  const first = same(given, codeOf(token, window)), second = same(given, codeOf(token, window - 1));
  return first || second;
}

function signed(token, body) {
  return crypto.createHmac("sha256", key(token, "session")).update(body).digest("base64url");
}

function session(token, generation, now) {
  const body = `${Math.floor(now / 1000) + SESSION_S}.${generation}`;
  return `${body}.${signed(token, body)}`;
}

function cookie(value, maxAge = SESSION_S) {
  return `${COOKIE}=${value}; Path=/; Max-Age=${maxAge}; HttpOnly; Secure; SameSite=Strict`;
}

// the generation a request's cookie was made in, or null
function sessionOf(token, header, now) {
  const found = String(header || "").split(/;\s*/).find((c) => c.startsWith(COOKIE + "="));
  if (!found) return null;
  const m = found.slice(COOKIE.length + 1).match(/^(\d{1,12})\.(\d{1,9})\.([\w-]{43})$/);
  if (!m || !same(m[3], signed(token, `${m[1]}.${m[2]}`)) || Number(m[1]) * 1000 < now) return null;
  return {until: Number(m[1]), generation: Number(m[2])};
}

// the runners' "send a notification" (tascreen/appfeed.py sign)
function goodSignature(token, body, now) {
  const {payload, at, sign} = body || {};
  if (typeof payload !== "string" || !/^\d{1,12}$/.test(String(at)) || Math.abs(now / 1000 - Number(at)) > 300) return false;
  return same(sign, crypto.createHmac("sha256", key(token, "notify")).update(`${at}.${payload}`).digest("hex"));
}

module.exports = {key, code, goodCode, session, sessionOf, cookie, goodSignature, SESSION_S};
