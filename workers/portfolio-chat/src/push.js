import {importPKCS8, SignJWT} from "jose";
import {expectedAccessToken, safeTokenEqual} from "./chat_core.js";

const OAUTH = "https://oauth2.googleapis.com/token";
const FCM_ERROR = "type.googleapis.com/google.firebase.fcm.v1.FcmError";

function validToken(value) {
  return typeof value === "string" && /^[A-Za-z0-9_:.-]{40,4096}$/.test(value);
}

async function subscriptionKey(project, token) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
  const hex = Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, "0")).join("");
  return `market-scanner-push/v1/${project}/${hex}.json`;
}

// The deployed workerd rejects redirect: "error". Never forward credentials
// on redirects. Both callers require a successful response before continuing.
function postToGoogle(url, options) {
  return fetch(url, {
    ...options, method: "POST", redirect: "manual", signal: AbortSignal.timeout(8000),
  });
}

async function sendTest(account, token) {
  const signingKey = await importPKCS8(account.private_key, "RS256");
  const assertion = await new SignJWT({scope: "https://www.googleapis.com/auth/firebase.messaging"})
    .setProtectedHeader({alg: "RS256", typ: "JWT"})
    .setIssuer(account.client_email).setAudience(OAUTH)
    .setIssuedAt().setExpirationTime("5m").sign(signingKey);
  const auth = await postToGoogle(OAUTH, {
    body: new URLSearchParams({grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer", assertion}),
  });
  const access = auth.ok && (await auth.json()).access_token;
  if (!access) return "AUTH_ERROR";
  const response = await postToGoogle(`https://fcm.googleapis.com/v1/projects/${account.project_id}/messages:send`, {
    headers: {Authorization: `Bearer ${access}`, "Content-Type": "application/json"},
    body: JSON.stringify({message: {
      token,
      notification: {title: "Market Scanner", body: "Test de notificare pe acest dispozitiv."},
      data: {kind: "test"},
      webpush: {headers: {Urgency: "high", TTL: "300"},
        fcm_options: {link: "https://ddanyro.github.io/market-scanner/"}},
    }}),
  });
  const payload = await response.json().catch(() => null);
  if (response.ok && payload?.name) return "ACCEPTED";
  const details = payload?.error?.details;
  if (response.status === 404 && Array.isArray(details) &&
      details.some(d => d?.["@type"] === FCM_ERROR && d.errorCode === "UNREGISTERED")) {
    return "UNREGISTERED";
  }
  return `FCM_HTTP_${response.status}`;
}

export async function pushResponse(request, env, path, cors) {
  const headers = {"Cache-Control": "no-store", ...cors,
    "Access-Control-Allow-Headers": "Authorization, Content-Type",
    "Access-Control-Allow-Methods": "POST, OPTIONS"};
  const reply = (code, status = 200) => Response.json({code}, {status, headers});
  if (!cors["Access-Control-Allow-Origin"]) return reply("ORIGIN", 403);
  if (!["/push/register", "/push/unregister", "/push/test"].includes(path)) return reply("UNKNOWN", 404);
  if (request.method === "OPTIONS") return new Response(null, {status: 204, headers});
  if (request.method !== "POST") return reply("METHOD", 405);
  const bearer = /^Bearer ([a-f0-9]{64})$/i.exec(request.headers.get("Authorization") || "");
  if (!env.PORTFOLIO_PASSWORD || !bearer ||
      !await safeTokenEqual(bearer[1], await expectedAccessToken(env.PORTFOLIO_PASSWORD))) {
    return reply("AUTH", 401);
  }
  if (!env.PUSH_STORE || !env.FIREBASE_SERVICE_ACCOUNT_JSON) return reply("CONFIG", 503);
  try {
    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    const limit = await env.PORTFOLIO_CHAT_RATE_LIMITER.limit({key: `push:${path}:${ip}`});
    if (!limit.success) return reply("LIMIT", 429);
    if (Number(request.headers.get("Content-Length")) > 10000) return reply("SIZE", 413);
    const input = await request.json().catch(() => null);
    if (!validToken(input?.token) || (input.previous && !validToken(input.previous))) {
      return reply("TOKEN", 400);
    }
    const account = JSON.parse(env.FIREBASE_SERVICE_ACCOUNT_JSON);
    const project = account.project_id;
    if (!project || project !== input.project) return reply("PROJECT", 400);
    const store = env.PUSH_STORE;
    const key = await subscriptionKey(project, input.token);
    const record = await store.get(key);
    const current = record && await record.json();
    const retire = async (oldKey) => {
      const old = oldKey === key ? current : await (await store.get(oldKey))?.json();
      if (old?.status !== "invalid") await store.put(oldKey, JSON.stringify({status: "disabled"}));
    };
    if (path === "/push/unregister") {
      await retire(key);
      return reply("DISABLED");
    }
    if (current?.status === "invalid") return reply("UNREGISTERED", 410);
    if (path === "/push/register") {
      if (current?.status === "disabled" && input.enable !== true) return reply("DISABLED", 409);
      if (current?.status !== "active") {
        const saved = await store.put(key, JSON.stringify({status: "active", token: input.token}),
          {onlyIf: record ? {etagMatches: record.etag} : {etagDoesNotMatch: "*"}});
        if (!saved) return reply("RETRY", 409);
      }
      if (input.previous && input.previous !== input.token) {
        await retire(await subscriptionKey(project, input.previous));
      }
      return reply("ACTIVE");
    }
    if (current?.status !== "active" || current.token !== input.token) return reply("INACTIVE", 409);
    let result;
    try {
      result = await sendTest(account, current.token);
    } catch (error) {
      const code = error?.name === "TimeoutError" ? "TEST_TIMEOUT" : "TEST_FAILED";
      console.warn(JSON.stringify({event: "firebase_test_failed", code}));
      return reply(code, 502);
    }
    if (result === "UNREGISTERED") {
      await store.put(key, JSON.stringify({status: "invalid"}));
      return reply(result, 410);
    }
    return reply(result, result === "ACCEPTED" ? 200 : 502);
  } catch {
    // Firebase and R2 errors may contain device or credential information.
    return reply("UNAVAILABLE", 503);
  }
}
