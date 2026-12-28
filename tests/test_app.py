"""The app's function (web/vercel/app.js) under Node, with a GitHub and push services made of
dictionaries: who gets in, what may be asked for, and what a phone is told."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tascreen import appfeed, price_alerts

VERCEL = Path(__file__).resolve().parents[1] / "tascreen" / "web" / "vercel"
TOKEN = "123456:" + "x" * 30
STAMP, PAYLOAD = "1798560000", '{"id": "20261229-aaaaaaaaaa", "kind": "live", "level": 2, "title": "א", "body": "b"}'

HARNESS = r"""
const crypto = require("crypto"), dir = process.argv[2], token = process.argv[3], given = JSON.parse(process.argv[4]);
const app = require(dir + "/app.js"), auth = require(dir + "/_app/auth.js"), push = require(dir + "/_app/push.js");
const env = {TELEGRAM_BOT_TOKEN: token + "\n", STATE_REPO_TOKEN: "state", GH_DISPATCH_TOKEN: "dispatch"};
const NOW = 1798560000000;                             // 2026-12-29 16:00 UTC, 18:00 in Israel
const files = {}, calls = [], pushes = [], charts = [];
let conflict = 0, gone = "";
const answer = (status, body = "") => new Response(status === 204 ? null : body, {status});
global.fetch = async (url, o = {}) => {
  const u = new URL(url);
  if (u.hostname === "query1.finance.yahoo.com") {
    charts.push(u.pathname.split("/").pop());
    return charts.at(-1) === "BRK-B" ? answer(200, JSON.stringify({chart: {result: [{meta: {regularMarketPrice: 51, chartPreviousClose: 50, regularMarketTime: 1798559000}}]}})) : answer(404);
  }
  if (u.hostname !== "api.github.com") {
    pushes.push({url, auth: o.headers.Authorization, size: o.body.length});
    return answer(url === gone ? 410 : 201);
  }
  if (u.pathname.endsWith("/dispatches")) { calls.push([u.pathname.split("/").at(-2), JSON.parse(o.body).inputs, o.headers.Authorization]); return answer(204); }
  const name = u.pathname.split("/contents/")[1], branch = o.method === "PUT" ? JSON.parse(o.body).branch : "";
  if (o.method === "PUT") {
    if (conflict-- > 0) { files["app:" + name] = JSON.stringify({generation: 1, news: "off"}); return answer(409); }
    files[branch + ":" + name] = Buffer.from(JSON.parse(o.body).content, "base64").toString();
    return answer(200, "{}");
  }
  const body = files[u.searchParams.get("ref") + ":" + name];
  if (body === undefined) return answer(404);
  return answer(200, o.headers.Accept.includes("raw") ? body : JSON.stringify({sha: "1", content: Buffer.from(body).toString("base64")}));
};
let cookie = "";
const ask = (method, op, more = {}, now = NOW) => app.handle({method, query: {op, ...more.q}, body: more.b, headers: {cookie, "x-app": "1", ...more.h}}, more.env || env, now);
const phone = (host, n = 1) => { const e = crypto.createECDH("prime256v1"); e.generateKeys(); return {endpoint: `https://${host}/${n}`, keys: {p256dh: e.getPublicKey("base64url"), auth: crypto.randomBytes(16).toString("base64url")}}; };
(async () => {
  const out = {};
  // RFC 8291, appendix A
  out.rfc = push.encrypt({keys: {p256dh: "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4", auth: "BTBZMqHH6r4Tts7J_aSIgg"}},
    "When I grow up, I want to be a watermelon", {secret: Buffer.from("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw", "base64url"), salt: Buffer.from("DGv6ra1nlYgDCS1FRnbzlw", "base64url")}).toString("base64url");
  const [head, claims, sign] = push.authorization(token, "https://fcm.googleapis.com/x", NOW).match(/t=(.*), k=/)[1].split(".");
  const {x, y} = push.vapid(token).jwk;
  out.vapid = {ok: crypto.verify("sha256", Buffer.from(head + "." + claims), {key: crypto.createPublicKey({key: {kty: "EC", crv: "P-256", x, y}, format: "jwk"}), dsaEncoding: "ieee-p1363"}, Buffer.from(sign, "base64url")),
               claims: JSON.parse(Buffer.from(claims, "base64url"))};
  out.setup = (await ask("GET", "settings", {env: {}}))[0];
  out.stranger = {};
  for (const [m, op] of [["GET", "feed"], ["GET", "file"], ["GET", "image"], ["GET", "lists"], ["GET", "settings"], ["GET", "market"], ["GET", "alarms"], ["POST", "alarm"], ["POST", "settings"], ["POST", "subscribe"], ["POST", "analyse"], ["POST", "list"], ["POST", "logout-all"]])
    out.stranger[m + " " + op] = (await ask(m, op, {b: {symbol: "NVDA", what: "add"}}))[0];
  const code = auth.code(token, NOW);
  out.codes = [];
  for (const [text, now] of [["", NOW], ["AAAAA-AAAAA", NOW], [code, NOW + 1300e3], [code, NOW - 700e3], [code.toLowerCase().replace("-", ""), NOW + 500e3]]) out.codes.push((await ask("POST", "login", {b: {code: text}}, now))[0]);
  out.noHeader = (await ask("POST", "login", {b: {code}, h: {"x-app": undefined}}))[0];
  const [, , set] = await ask("POST", "login", {b: {code}});
  out.cookie = set["Set-Cookie"].replace(/=[^;]*/, "=X");
  const good = set["Set-Cookie"].split(";")[0];
  cookie = good.replace(/\.1\./, ".2."); out.forged = (await ask("GET", "settings"))[0];
  cookie = good; out.late = (await ask("GET", "settings", {}, NOW + 181 * 864e5))[0];
  out.renewed = Boolean((await ask("GET", "settings", {}, NOW + 100 * 864e5))[2]["Set-Cookie"]);
  files["app:feed/2026-12-29.json"] = JSON.stringify([{id: 1}, {id: 2}]); files["app:feed/2026-12-28.json"] = JSON.stringify([{id: 0}]);
  out.feed = (await ask("GET", "feed", {q: {day: "2026-12-29", count: "99"}}))[1].items.map((i) => i.id);
  out.paths = [];
  for (const path of ["devices.json", "settings.json", "../x", "stocks/N.json/../../devices.json", "stocks/N.json"]) out.paths.push((await ask("GET", "file", {q: {path}}))[0]);
  for (const path of ["devices.json", "img/2026-12-29/../../devices.json", "img/2026-12-29/0123456789abcdef.png", "logos/0123456789abcdef.png", "logos/../devices.json"]) out.paths.push((await ask("GET", "image", {q: {path}}))[0]);
  files["app:logos/0123456789abcdef.png"] = "png"; out.logo = (await ask("GET", "image", {q: {path: "logos/0123456789abcdef.png"}}))[0];
  files["main:data/lists.json"] = JSON.stringify({lists: [{id: 7, name: "a", symbols: ["X:Y"], more: 1}]});
  out.lists = (await ask("GET", "lists"))[1];
  for (const [op, b] of [["analyse", {symbol: "nvda"}], ["analyse", {symbol: "NV; rm"}], ["ask", {question: "  why is\nit up? "}], ["ask", {question: "x"}], ["constructor", {}]])
    (out.writes = out.writes || []).push((await ask("POST", op, {b}))[0]);
  out.calls = [...calls];
  // the owner's lists: the first change starts from the last copy, on the branch of the lists
  files["app:stocks/B.json"] = JSON.stringify({"BRK.B": {symbol: "NYSE:BRK.B"}}); files["app:analyses.json"] = "{}"; calls.length = 0;
  const change = async (b) => { const [status, data] = await ask("POST", "list", {b}); return [status, status === 200 ? data : null]; };
  const made = (await change({what: "create", name: "  Two\n#words "}))[1].lists[1];
  out.lists2 = {made: made.name, saved: JSON.parse(files["lists:lists.json"]).lists[0]};
  out.added = (await change({what: "add", list: made.id, tickers: ["brk.b", "TINY"]}))[1];
  // price alerts: the side by the price now (BRK.B is at 51), refused without a known stock
  const alarm = async (b) => { const [status, data] = await ask("POST", "alarm", {b}); return [status, status === 200 ? data.alerts.map(({symbol, price, side}) => [symbol, price, side]) : null]; };
  out.alarms = [await alarm({what: "add", ticker: "brk.b", price: 60}), await alarm({what: "add", ticker: "BRK.B", price: "40.5"}), await alarm({what: "add", ticker: "BRK.B", price: 60}),
    await alarm({what: "add", ticker: "BRK.B", price: 51}), await alarm({what: "add", ticker: "BRK.B", price: "x"}), await alarm({what: "add", ticker: "TINY", price: 5}), await alarm({what: "other"})];
  out.alarmsKept = JSON.parse(files["lists:price_alerts.json"]).alerts;
  out.alarmGone = [await alarm({what: "remove", id: out.alarmsKept[0].id}), await alarm({what: "remove", id: "nothing"})];
  out.alarmsRead = (await ask("GET", "alarms"))[1];
  out.listCalls = calls.map((c) => [c[0], JSON.parse(c[1].text)]); out.madeId = made.id;
  await change({what: "section", list: made.id, name: "Banks", at: 0}); await change({what: "add", list: made.id, symbols: ["X:Y"], at: 1});
  await change({what: "order", list: made.id, symbols: ["X:Y", "NOT:IN", "###Banks"]}); await change({what: "retitle", list: made.id, from: "###Banks", name: "Funds"});
  await change({what: "flag", symbol: "X:Y", colour: "red"}); await change({what: "flag", symbol: "X:Y", colour: "blue"}); await change({what: "copy", list: made.id});
  await change({what: "remove", list: "7", symbols: ["X:Y"]});
  out.after = (await change({what: "rename", list: "7", name: "b"}))[1];
  out.deleted = (await change({what: "delete", list: "7"}))[1].lists.map((l) => l.name);
  out.refused = [];
  for (const b of [{what: "add", list: "7", symbols: ["A:B"]}, {what: "add", list: made.id, tickers: ["x; rm"]}, {what: "add", list: made.id, symbols: ["<b>"]}, {what: "flag", symbol: "X:Y", colour: "red;"}, {what: "rename", list: made.id, name: " "}, {what: "drop"}, {}]) out.refused.push((await change(b))[0]);
  charts.length = 0;                                     // the price alerts asked for prices too
  out.quotes = [(await ask("GET", "quotes", {q: {symbols: "BRK.B,ZZZ,../x"}}))[1], charts.sort(), (await ask("GET", "quotes", {q: {symbols: ""}}))[0]];
  // settings: only what is known, and again when somebody wrote in between
  conflict = 1;
  out.saved = (await ask("POST", "settings", {b: {kinds: {opp: false, evil: true}, generation: 9, quiet: {on: true, from: "25:00", to: "08:00"}}}))[1].settings;
  // phones
  const a = phone("fcm.googleapis.com"), b = phone("web.push.apple.com", 2);
  out.subscribed = [];
  for (const s of [a, b, a, phone("evil.example"), phone("169.254.169.254"), phone("fcm.googleapis.com.evil.example"), {...a, keys: {p256dh: "x", auth: "y"}}, null]) out.subscribed.push((await ask("POST", "subscribe", {b: {subscription: s}}))[0]);
  out.devices = JSON.parse(files["app:devices.json"]).length;
  // a runner's message, signed in Python
  out.notify = [];
  const tell = async (body, now = NOW) => { const [status, done] = await ask("POST", "notify", {b: body, h: {cookie: "", "x-app": undefined}}, now); out.notify.push([status, done.sent ?? null, done.held ?? false]); };
  await tell({payload: given.payload, at: given.at, sign: given.sign});
  await tell({payload: given.payload + " ", at: given.at, sign: given.sign});
  await tell({payload: given.payload, at: given.at, sign: given.sign}, NOW + 600e3);
  gone = a.endpoint; await tell({payload: given.payload, at: given.at, sign: given.sign});
  out.left = JSON.parse(files["app:devices.json"]).map((d) => d.endpoint);
  out.pushes = pushes.map((p) => [new URL(p.url).hostname, p.auth.startsWith("vapid t="), p.size > 100]);
  const s = app.merged({v: 2, news: "important", quiet: {on: true, from: "23:30", to: "07:30"}, kinds: {opp: false}}), at = (h) => Date.UTC(2026, 11, 29, h - 2, 0);
  out.wanted = [[{kind: "live"}, 18], [{kind: "opp"}, 18], [{kind: "news", level: 2}, 18], [{kind: "news", level: 3}, 18], [{kind: "live"}, 2], [{kind: "analysis"}, 2], [{kind: "news", level: 3}, 24]].map(([m, h]) => app.wanted(s, m, at(h)));
  const other = good; await ask("POST", "logout-all"); out.ended = [(await ask("GET", "settings"))[0], files["app:devices.json"]];
  console.log("RESULT " + JSON.stringify(out));
})();
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    if shutil.which("node") is None:
        pytest.skip("Node.js is not installed")
    harness = tmp_path_factory.mktemp("app") / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    given = {"payload": PAYLOAD, "at": STAMP, "sign": appfeed.sign(TOKEN, STAMP, PAYLOAD)}
    done = subprocess.run([shutil.which("node"), str(harness), str(VERCEL), TOKEN, json.dumps(given)], capture_output=True, timeout=60)
    line = [x for x in done.stdout.decode("utf-8").splitlines() if x.startswith("RESULT ")]
    assert line, done.stderr.decode("utf-8", errors="replace")[-1500:]
    return json.loads(line[-1][len("RESULT "):])


def test_a_notification_is_encrypted_as_the_standard_says(result):
    assert result["rfc"] == ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
                             "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
    assert result["vapid"]["ok"] and result["vapid"]["claims"]["aud"] == "https://fcm.googleapis.com"
    assert 0 < result["vapid"]["claims"]["exp"] - 1798560000 <= 24 * 3600


def test_nobody_without_the_cookie_gets_anything(result):
    assert set(result["stranger"].values()) == {401} and result["setup"] == 503
    assert result["codes"] == [401, 401, 401, 401, 200] and result["noHeader"] == 403
    assert result["cookie"] == "__Host-ta=X; Path=/; Max-Age=15552000; HttpOnly; Secure; SameSite=Strict"
    assert result["forged"] == 401 and result["late"] == 401 and result["renewed"]
    assert result["ended"] == [401, "[]"]


def test_what_may_be_read(result):
    assert result["feed"] == [2, 1, 0]
    assert result["paths"] == [400, 400, 400, 400, 200, 404, 404, 404, 404, 404] and result["logo"] == 200
    assert result["lists"] == {"lists": [{"id": "7", "name": "a", "symbols": ["X:Y"]}], "flags": {}}


def test_what_may_be_asked_for(result):
    assert result["writes"] == [202, 400, 202, 400, 404]
    assert result["calls"] == [["analyst.yml", {"symbol": "NVDA", "chat": "app", "quiet": ""}, "Bearer dispatch"],
                               ["ask.yml", {"question": "why is it up?", "chat": "app", "message": ""}, "Bearer dispatch"]]
    saved = result["saved"]
    assert saved["news"] == "off" and saved["kinds"]["opp"] is False and "evil" not in saved["kinds"]      # what the other wrote stays
    assert saved["quiet"] == {"on": True, "from": "23:30", "to": "08:00"}


def test_the_phones(result):
    assert result["subscribed"] == [200, 200, 200, 400, 400, 400, 400, 400] and result["devices"] == 2
    assert result["notify"] == [[200, 2, False], [403, None, False], [403, None, False], [200, 1, False]]
    assert result["left"] == ["https://web.push.apple.com/2"]                   # the phone that is gone is forgotten
    assert all(p[1] and p[2] for p in result["pushes"]) and len(result["pushes"]) == 4
    assert result["wanted"] == [True, False, False, True, False, True, False]


def test_the_owners_lists_are_changed_at_once(result):
    made = result["madeId"]
    assert result["lists2"] == {"made": "Two words", "saved": {"id": "7", "name": "a", "symbols": ["X:Y"], "more": 1}}
    assert result["added"]["lists"][1]["symbols"] == ["NYSE:BRK.B"] and result["added"]["coming"] == ["TINY"]
    assert result["listCalls"] == [["lists.yml", {"list": made, "add": ["TINY"], "analyse": ["NYSE:BRK.B"]}]]
    first, second, copy = result["after"]["lists"]
    assert first == {"id": "7", "name": "b", "symbols": []}
    assert second["symbols"] == copy["symbols"] == ["X:Y", "###Funds", "NYSE:BRK.B"] and copy["id"] != made
    assert result["after"]["flags"] == {"X:Y": "blue"} and result["deleted"] == ["Two words", copy["name"]]
    assert result["refused"] == [400] * 7


def test_a_price_alert_is_set_and_taken_off(result):
    up, down = ["NYSE:BRK.B", 60, "up"], ["NYSE:BRK.B", 40.5, "down"]
    first, second, same, now, words, stranger, other = result["alarms"]
    assert first == [200, [up]] and second == [200, [up, down]] and same == [200, [up, down]]
    assert [x[0] for x in (now, words, stranger, other)] == [400] * 4
    kept = price_alerts.clean({"alerts": result["alarmsKept"]})                 # what the live watch reads
    assert [(a["symbol"], a["price"], a["side"]) for a in kept] == [tuple(up), tuple(down)] and len({a["id"] for a in kept}) == 2
    assert result["alarmGone"] == [[200, [down]], [200, [down]]] and [a["price"] for a in result["alarmsRead"]["alerts"]] == [40.5]


def test_prices_for_the_list_on_the_screen(result):
    assert result["quotes"] == [{"quotes": {"BRK.B": [51, 2, 1798559000]}}, ["BRK-B", "ZZZ"], 400]
