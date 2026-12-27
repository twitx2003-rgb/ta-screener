// The app's data: the branch `app` of the private state repository (tascreen/appfeed.py writes
// the messages and the night's data; this writes settings.json and devices.json).
"use strict";

const API = "https://api.github.com/repos/twitx2003-rgb/ta-screener-state";
const RAW = "application/vnd.github.raw+json", JSON_TYPE = "application/vnd.github+json";

class StoreError extends Error {}

function headers(token, accept) {
  return {"Authorization": `Bearer ${token}`, "Accept": accept, "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "ta-screener-app"};
}

async function raw(token, path, branch = "app") {
  const answer = await fetch(`${API}/contents/${path}?ref=${branch}`,
                             {headers: headers(token, RAW), signal: AbortSignal.timeout(15000)});
  if (answer.status === 404) return null;
  if (answer.status !== 200) throw new StoreError(`GitHub ${answer.status}`);
  return Buffer.from(await answer.arrayBuffer());
}

async function json(token, path, branch = "app") {
  const data = await raw(token, path, branch);
  return data === null ? null : JSON.parse(data.toString("utf8"));
}

// read, change, write; again when somebody wrote in between. `change` returns null: nothing to do.
async function update(token, path, change, branch = "app", message = "app settings") {
  for (let attempt = 0; attempt < 5; attempt++) {
    const answer = await fetch(`${API}/contents/${path}?ref=${branch}`,
                               {headers: headers(token, JSON_TYPE), signal: AbortSignal.timeout(15000)});
    if (answer.status !== 200 && answer.status !== 404) throw new StoreError(`GitHub ${answer.status}`);
    const file = answer.status === 200 ? await answer.json() : null;
    const before = file ? JSON.parse(Buffer.from(file.content, "base64").toString("utf8")) : null;
    const after = change(before);
    if (after === null) return before;
    const body = {message, branch, content: Buffer.from(JSON.stringify(after)).toString("base64")};
    if (file) body.sha = file.sha;
    const saved = await fetch(`${API}/contents/${path}`, {method: "PUT", headers: headers(token, JSON_TYPE),
                                                          body: JSON.stringify(body), signal: AbortSignal.timeout(15000)});
    if (saved.status === 200 || saved.status === 201) return after;
    if (saved.status !== 409 && saved.status !== 422) throw new StoreError(`GitHub ${saved.status}`);
    await new Promise((done) => setTimeout(done, 200 * 2 ** attempt));
  }
  throw new StoreError("the branch kept moving");
}

module.exports = {raw, json, update, StoreError};
