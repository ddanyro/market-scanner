import test from "node:test";
import assert from "node:assert/strict";
import {createHash, generateKeyPairSync} from "node:crypto";
import {jwtVerify} from "jose";
import {expectedAccessToken} from "../src/chat_core.js";
import worker from "../src/index.js";

const origin = "https://ddanyro.github.io";
const token = "device:" + "a".repeat(64);
const nextToken = token + "2";
const project = "test-app";
const key = value => "market-scanner-push/v1/test-app/" +
  createHash("sha256").update(value).digest("hex") + ".json";

async function fixture() {
  const records = new Map();
  const env = {
    PORTFOLIO_PASSWORD: "test-password",
    FIREBASE_SERVICE_ACCOUNT_JSON: JSON.stringify({project_id: project}),
    PORTFOLIO_CHAT_RATE_LIMITER: {limit: async () => ({success: true})},
    PUSH_STORE: {
      async get(k) {
        const data = records.get(k);
        return data && {etag: "etag", json: async () => data};
      },
      async put(k, data) {
        records.set(k, JSON.parse(data));
        return {etag: "etag"};
      },
    },
  };
  const auth = await expectedAccessToken(env.PORTFOLIO_PASSWORD);
  const request = (action, params = {}, headers = {}, method = "POST") =>
    worker.fetch(new Request("https://worker.example/push/" + action, {
      method,
      headers: {Origin: origin, Authorization: "Bearer " + auth, ...headers},
      body: method === "POST" ? JSON.stringify({project, token, ...params}) : undefined,
    }), env);
  return {records, request, env};
}

test("push only allows authenticated device operations from the dashboard", async () => {
  const {request, records, env} = await fixture();
  const preflight = await request("register", {}, {}, "OPTIONS");
  assert.equal(preflight.status, 204);
  assert.match(preflight.headers.get("Access-Control-Allow-Headers"), /Authorization/);
  assert.equal((await request("register", {}, {Authorization: ""})).status, 401);
  assert.equal((await request("register", {}, {Origin: "https://other.example"})).status, 403);
  assert.equal((await request("register", {project: "other"})).status, 400);
  assert.equal((await request("register", {token: "bad"})).status, 400);
  assert.equal((await request("list")).status, 404);
  assert.equal((await request("test")).status, 409);
  env.PORTFOLIO_CHAT_RATE_LIMITER.limit = async () => ({success: false});
  assert.equal((await request("register")).status, 429);
  assert.equal(records.size, 0);
});

test("rotation retires old tokens and silent refresh respects opt-out", async () => {
  const {request, records} = await fixture();
  for (let i = 0; i < 2; i++) {
    assert.deepEqual(await (await request("register")).json(), {code: "ACTIVE"});
  }
  assert.equal(records.size, 1);
  assert.equal((await request("register", {token: nextToken, previous: token})).status, 200);
  assert.deepEqual(records.get(key(token)), {status: "disabled"});
  assert.equal(records.get(key(nextToken)).token, nextToken);
  assert.equal((await request("unregister", {token: nextToken})).status, 200);
  assert.equal((await request("register", {token: nextToken})).status, 409);
  assert.equal((await request("register", {token: nextToken, enable: true})).status, 200);
});

test("test push is fixed, device-specific and only retires confirmed UNREGISTERED", async t => {
  const {request, records, env} = await fixture();
  const keys = generateKeyPairSync("rsa", {modulusLength: 2048});
  env.FIREBASE_SERVICE_ACCOUNT_JSON = JSON.stringify({
    project_id: project, client_email: "test@example.invalid",
    private_key: keys.privateKey.export({format: "pem", type: "pkcs8"}),
  });
  const responses = [
    Response.json({name: "accepted"}),
    Response.redirect("https://other.example/", 307),
    new Response("Not Found", {status: 404}),
    Response.json({error: {details: [{
      "@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
      errorCode: "UNREGISTERED",
    }]}}, {status: 404}),
  ];
  const sent = [];
  let authMode = "ok";
  t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(init.redirect, "manual");
    assert.equal(init.method, "POST");
    if (url === "https://oauth2.googleapis.com/token") {
      if (authMode === "redirect") return Response.redirect("https://other.example/", 307);
      if (authMode === "timeout") throw new DOMException("test", "TimeoutError");
      if (authMode === "failure") throw new TypeError("private details");
      await jwtVerify(init.body.get("assertion"), keys.publicKey, {
        issuer: "test@example.invalid", audience: url,
      });
      return Response.json({access_token: "fake-access"});
    }
    sent.push({url, message: JSON.parse(init.body).message});
    return responses.shift();
  });
  await request("register");
  await request("register", {token: nextToken});
  for (const [mode, code] of [["redirect", "AUTH_ERROR"], ["timeout", "TEST_TIMEOUT"], ["failure", "TEST_FAILED"]]) {
    authMode = mode;
    assert.deepEqual(await (await request("test")).json(), {code});
    assert.equal(sent.length, 0);
  }
  authMode = "ok";
  assert.deepEqual(await (await request("test", {message: "custom"})).json(), {code: "ACCEPTED"});
  assert.equal(sent[0].url, "https://fcm.googleapis.com/v1/projects/test-app/messages:send");
  assert.equal(sent[0].message.token, token);
  assert.equal(sent[0].message.data.kind, "test");
  assert.doesNotMatch(JSON.stringify(sent[0].message), /custom/);
  assert.deepEqual(await (await request("test")).json(), {code: "FCM_HTTP_307"});
  assert.equal(records.get(key(token)).status, "active");
  assert.equal((await request("test")).status, 502);
  assert.equal(records.get(key(token)).status, "active");
  assert.equal((await request("test")).status, 410);
  assert.deepEqual(records.get(key(token)), {status: "invalid"});
  assert.equal((await request("register", {enable: true})).status, 410);
  assert.equal(records.get(key(nextToken)).status, "active");
});
