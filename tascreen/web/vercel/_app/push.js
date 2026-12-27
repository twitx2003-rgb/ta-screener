// Web push without a library: the message encrypted for one phone (RFC 8291, aes128gcm) and
// the sender's signature (VAPID, RFC 8292). Node's own crypto does all of it. The sender's key
// pair is made of the bot's token, so there is no secret to keep and none to lose.
"use strict";
const crypto = require("crypto");
const {key} = require("./auth.js");

const ORDER = BigInt("0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551");
// only the browsers' own push services: a subscription must not make this function call elsewhere
const SERVICES = [/^fcm\.googleapis\.com$/, /(^|\.)push\.apple\.com$/, /(^|\.)push\.services\.mozilla\.com$/,
                  /(^|\.)notify\.windows\.com$/];

function vapid(token) {
  const d = (BigInt("0x" + key(token, "push").toString("hex")) % (ORDER - 1n)) + 1n;
  const secret = Buffer.from(d.toString(16).padStart(64, "0"), "hex");
  const pair = crypto.createECDH("prime256v1");
  pair.setPrivateKey(secret);
  const pub = pair.getPublicKey();
  const b = (x) => x.toString("base64url");
  return {publicKey: b(pub), jwk: {kty: "EC", crv: "P-256", d: b(secret), x: b(pub.subarray(1, 33)), y: b(pub.subarray(33))}};
}

function goodSubscription(s) {
  try {
    const url = new URL(s.endpoint);
    return url.protocol === "https:" && !url.port && !url.username && s.endpoint.length < 1000 &&
      SERVICES.some((r) => r.test(url.hostname)) && Buffer.from(s.keys.p256dh, "base64url").length === 65 &&
      Buffer.from(s.keys.auth, "base64url").length === 16;
  } catch {
    return false;
  }
}

function hkdf(salt, input, info, length) {
  return Buffer.from(crypto.hkdfSync("sha256", input, salt, info, length));
}

// `fixed` is the test's: the RFC's own key and salt
function encrypt(subscription, text, fixed = {}) {
  const theirs = Buffer.from(subscription.keys.p256dh, "base64url"), auth = Buffer.from(subscription.keys.auth, "base64url");
  const pair = crypto.createECDH("prime256v1");
  if (fixed.secret) pair.setPrivateKey(fixed.secret); else pair.generateKeys();
  const ours = pair.getPublicKey(), salt = fixed.salt || crypto.randomBytes(16);
  const ikm = hkdf(auth, pair.computeSecret(theirs), Buffer.concat([Buffer.from("WebPush: info\0"), theirs, ours]), 32);
  const cipher = crypto.createCipheriv("aes-128-gcm", hkdf(salt, ikm, "Content-Encoding: aes128gcm\0", 16),
                                       hkdf(salt, ikm, "Content-Encoding: nonce\0", 12));
  const size = Buffer.alloc(4);
  size.writeUInt32BE(4096);
  return Buffer.concat([salt, size, Buffer.from([ours.length]), ours,
                        cipher.update(Buffer.concat([Buffer.from(text), Buffer.from([2])])), cipher.final(), cipher.getAuthTag()]);
}

function authorization(token, endpoint, now) {
  const {publicKey, jwk} = vapid(token);
  const part = (x) => Buffer.from(JSON.stringify(x)).toString("base64url");
  const body = part({typ: "JWT", alg: "ES256"}) + "." +
    part({aud: new URL(endpoint).origin, exp: Math.floor(now / 1000) + 12 * 3600, sub: "https://ta-screener.vercel.app"});
  const signature = crypto.sign("sha256", Buffer.from(body),
                                {key: crypto.createPrivateKey({key: jwk, format: "jwk"}), dsaEncoding: "ieee-p1363"});
  return `vapid t=${body}.${signature.toString("base64url")}, k=${publicKey}`;
}

// the push service's answer: 201 taken, 404 or 410 the phone is gone
async function send(token, subscription, data, {now = Date.now(), urgent = false, ttl = 12 * 3600} = {}) {
  const answer = await fetch(subscription.endpoint, {
    method: "POST",
    headers: {"Authorization": authorization(token, subscription.endpoint, now), "Content-Encoding": "aes128gcm",
              "Content-Type": "application/octet-stream", "TTL": String(ttl), "Urgency": urgent ? "high" : "normal"},
    body: encrypt(subscription, JSON.stringify(data)),
    signal: AbortSignal.timeout(10000),
  });
  return answer.status;
}

module.exports = {vapid, goodSubscription, encrypt, authorization, send};
