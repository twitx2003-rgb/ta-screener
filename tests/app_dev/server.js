// The app on a computer: the real function (web/vercel/app.js) over made-up data (seed.py), with a
// GitHub that is a folder. No network and no secret.
//   node tests/app_dev/server.js DIR [port]     then http://localhost:8790, the code is printed
"use strict";
const fs = require("fs"), http = require("http"), os = require("os"), path = require("path"), crypto = require("crypto");
const {execFileSync} = require("child_process");

const data = path.resolve(process.argv[2]), port = Number(process.argv[3] || 8790), root = path.resolve(__dirname, "../..");
const site = fs.mkdtempSync(path.join(os.tmpdir(), "app-site-"));
execFileSync("python", ["-c", "import sys; from pathlib import Path; from tascreen.web.export import export_webhook; export_webhook(Path(sys.argv[1]))", site], {cwd: root});
const TOKEN = "123456:" + "x".repeat(30);
Object.assign(process.env, {TELEGRAM_BOT_TOKEN: TOKEN, STATE_REPO_TOKEN: "state", GH_DISPATCH_TOKEN: "dispatch"});
const scene = JSON.parse(fs.readFileSync(path.join(data, "scene.json"), "utf8")), started = Date.now();
const now = () => new Date(Date.parse(scene.now) + Date.now() - started);
const requests = [];                                   // what the app asked GitHub to do

const answer = (status, body = "") => new Response(status === 204 ? null : body, {status});
const sha = (b) => crypto.createHash("sha1").update(b).digest("hex");
const keep = (file, body) => { fs.mkdirSync(path.dirname(file), {recursive: true}); fs.writeFileSync(file, body); };
function say(text) {
  const at = now(), day = new Intl.DateTimeFormat("en-CA", {timeZone: "Asia/Jerusalem"}).format(at), file = path.join(data, "app/feed", day + ".json");
  const have = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, "utf8")) : [];
  keep(file, JSON.stringify([...have, {id: `${day.replaceAll("-", "")}-${sha(text + at).slice(0, 10)}`, at: at.toISOString(), kind: "analysis", html: text}]));
}
function github(url, options) {
  const u = new URL(url), run = /workflows\/([\w.]+)\/dispatches$/.exec(u.pathname);
  if (run) {
    const {inputs} = JSON.parse(options.body), asked = (inputs.text || "").startsWith("{") ? JSON.parse(inputs.text) : null;
    requests.push([run[1], inputs]);
    if (run[1] === "analyst.yml") setTimeout(() => say(scene.analysis.replace("{t}", inputs.symbol)), 3000);
    if (run[1] === "lists.yml") setTimeout(() => {
      const file = path.join(data, "lists/lists.json"), all = JSON.parse(fs.readFileSync(file, "utf8")), [what, ...some] = asked ? ["הוסף", ...asked.add] : inputs.text.split(" "), one = all.lists.find((l) => asked && l.id === asked.list) || all.lists[0];
      one.symbols = what === "מחק" ? [] : one.symbols.filter((s) => !some.includes(s.split(":")[1])).concat(what === "הוסף" ? some.map((t) => "NASDAQ:" + t) : []);
      keep(file, JSON.stringify(all));
    }, 1500);
    if (run[1] === "ask.yml") setTimeout(() => say(scene.answer), 3000);
    return answer(204);
  }
  const branch = u.searchParams.get("ref") || JSON.parse(options.body || "{}").branch, file = path.join(data, branch, decodeURIComponent(u.pathname.split("/contents/")[1]));
  if (options.method === "PUT") { keep(file, Buffer.from(JSON.parse(options.body).content, "base64")); return answer(200, "{}"); }
  if (!fs.existsSync(file)) return answer(404);
  const body = fs.readFileSync(file);
  return options.headers.Accept.includes("raw") ? answer(200, body) : answer(200, JSON.stringify({content: body.toString("base64"), sha: sha(body)}));
}
global.fetch = async (url, options = {}) => {
  if (String(url).startsWith("https://api.github.com/")) return github(url, options);
  const chart = /finance\/chart\/([A-Z.-]+)\?/.exec(url);         // a made-up price: the last close and a little
  if (chart) {
    const file = path.join(data, `app/stocks/${chart[1][0]}.json`), one = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, "utf8"))[chart[1]] : null;
    return one ? answer(200, JSON.stringify({chart: {result: [{meta: {regularMarketPrice: Math.round(one.close * 101) / 100, chartPreviousClose: one.close, regularMarketTime: Math.round(now() / 1000)}}]}})) : answer(404);
  }
  throw new Error("the development server has no network");
};
const app = require(path.join(site, "api/app.js")), auth = require(path.join(site, "api/_app/auth.js"));

const TYPES = {html: "text/html; charset=utf-8", css: "text/css", js: "text/javascript", json: "application/json", webmanifest: "application/manifest+json", png: "image/png", woff2: "font/woff2"};
const always = JSON.parse(fs.readFileSync(path.join(site, "vercel.json"), "utf8")).headers[0].headers;
http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  for (const {key, value} of always) res.setHeader(key, value);
  if (url.pathname === "/dev/requests") return res.end(JSON.stringify(requests));
  if (url.pathname === "/dev/code") return res.end(auth.code(TOKEN, Date.now()));
  if (url.pathname === "/api/app") {
    let body = "";
    for await (const part of req) body += part;
    req.query = Object.fromEntries(url.searchParams);
    req.body = body ? JSON.parse(body) : {};
    res.status = (s) => { res.statusCode = s; return res; };
    res.json = (x) => { res.setHeader("Content-Type", "application/json; charset=utf-8"); res.end(JSON.stringify(x)); };
    res.send = (x) => res.end(x);
    await new Promise((done) => setTimeout(done, Number(process.env.SLOW || 0)));      // SLOW=800: a phone's network
    return app(req, res);
  }
  const file = path.join(site, path.normalize(url.pathname === "/" ? "/index.html" : url.pathname));
  if (!file.startsWith(site) || url.pathname.startsWith("/api/") || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.statusCode = 404; return res.end("404"); }
  res.setHeader("Content-Type", TYPES[path.extname(file).slice(1)] || "application/octet-stream");
  res.end(fs.readFileSync(file));
}).listen(port, "127.0.0.1", () => console.log(`http://localhost:${port}  code ${auth.code(TOKEN, Date.now())}`));
