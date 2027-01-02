// Copyright © 2026 Caldrexa. All rights reserved.
// Proprietary and confidential software.
// Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.

import { createClient } from "https://esm.sh/@supabase/supabase-js@2.49.1";

const supabaseUrl = Deno.env.get("SUPABASE_URL") ?? "";
const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY") ?? "";
const publicKey = Deno.env.get("CALDREXA_AUTH_API_KEY") ?? Deno.env.get("SUPABASE_ANON_KEY") ?? "";
const encryptionKey = Deno.env.get("CALDREXA_CREDENTIAL_ENCRYPTION_KEY") ?? "";
const maxRequestBytes = 1_048_576;
const maxResponseBytes = 5_242_880;
const maxCredentialBytes = 32_768;
const monthlyUserLimit = boundedInt("CALDREXA_FREE_MONTHLY_REQUESTS", 1000, 1, 100_000);
const minuteUserLimit = boundedInt("CALDREXA_RATE_LIMIT_PER_MINUTE", 30, 1, 1000);
const monthlyPlatformLimit = boundedInt("CALDREXA_PLATFORM_MONTHLY_REQUESTS", 10_000, 1, 100_000);
const dailyUserLimit = boundedInt("CALDREXA_FREE_DAILY_REQUESTS", 50, 1, 1000);
const dailyPlatformLimit = boundedInt("CALDREXA_PLATFORM_DAILY_REQUESTS", 50, 1, 1000);

const admin = createClient(supabaseUrl, serviceKey, {
  auth: { autoRefreshToken: false, persistSession: false },
});
const authClient = createClient(supabaseUrl, publicKey, {
  auth: { autoRefreshToken: false, persistSession: false },
});

type Route = {
  origin: string;
  prefix: string;
  auth: "platform" | "api_key" | "basic" | "bearer" | "maxar_api_key" | "airbus_api_key" | "optional_bearer" | "query_key" | "path_key" | "oauth_client" | "iceye_oauth_client" | "usgs_m2m";
  queryParam?: string;
  pathMarker?: string;
};
const routes: Record<string, Route> = {
  earthdata: { origin: "https://cmr.earthdata.nasa.gov", prefix: "/search/", auth: "optional_bearer" },
  copernicus_dataspace: { origin: "https://catalogue.dataspace.copernicus.eu", prefix: "/stac/", auth: "optional_bearer" },
  openaq: { origin: "https://api.openaq.org", prefix: "/v3/", auth: "api_key" },
  openrouter: { origin: "https://openrouter.ai", prefix: "/api/v1/chat/completions", auth: "platform" },
  nasa_firms: {
    origin: "https://firms.modaps.eosdis.nasa.gov", prefix: "/api/area/csv/",
    auth: "path_key", pathMarker: "__CALDREXA_CREDENTIAL__",
  },
  opentopography: { origin: "https://portal.opentopography.org", prefix: "/API/", auth: "query_key", queryParam: "API_Key" },
  planet: { origin: "https://api.planet.com", prefix: "/data/v1/", auth: "basic" },
  maxar: { origin: "https://api.maxar.com", prefix: "/discovery/v1/search", auth: "maxar_api_key" },
  airbus: { origin: "https://search.foundation.api.oneatlas.airbus.com", prefix: "/api/v2/opensearch", auth: "airbus_api_key" },
  iceye: { origin: "https://platform.iceye.com", prefix: "/api/catalog/v1/items", auth: "iceye_oauth_client" },
  capella_space: { origin: "https://api.capellaspace.com", prefix: "/catalog/search", auth: "bearer" },
  sentinelhub: { origin: "https://services.sentinel-hub.com", prefix: "/api/v1/catalog/1.0.0/", auth: "oauth_client" },
  usgs_m2m: { origin: "https://m2m.cr.usgs.gov", prefix: "/api/api/json/stable/", auth: "usgs_m2m" },
};
const credentialProviders = new Set([
  "airbus", "blacksky", "capella_space", "copernicus", "copernicus_dataspace", "earthdata", "iceye",
  "maxar", "nasa_firms", "openaq", "opentopography", "planet", "sentinelhub", "usgs_m2m",
]);

function boundedInt(name: string, fallback: number, min: number, max: number): number {
  const value = Number.parseInt(Deno.env.get(name) ?? "", 10);
  return Number.isFinite(value) ? Math.max(min, Math.min(max, value)) : fallback;
}

function headers(): Headers {
  return new Headers({
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "authorization, apikey, content-type",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    "Access-Control-Max-Age": "600",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
  });
}

function json(value: unknown, status = 200): Response {
  const outputHeaders = headers();
  outputHeaders.set("Content-Type", "application/json; charset=utf-8");
  return new Response(JSON.stringify(value), { status, headers: outputHeaders });
}

function decodeBase64(value: string): Uint8Array<ArrayBuffer> {
  const raw = atob(value);
  const decoded = new Uint8Array(new ArrayBuffer(raw.length));
  for (let index = 0; index < raw.length; index += 1) decoded[index] = raw.charCodeAt(index);
  return decoded;
}

function encodeBase64(value: Uint8Array): string {
  let raw = "";
  for (const byte of value) raw += String.fromCharCode(byte);
  return btoa(raw);
}

async function cryptoKey(): Promise<CryptoKey> {
  const raw = decodeBase64(encryptionKey);
  if (raw.byteLength !== 32) throw new Error("credential encryption is unavailable");
  return await crypto.subtle.importKey("raw", raw, "AES-GCM", false, ["encrypt", "decrypt"]);
}

async function encryptCredential(value: unknown): Promise<{ ciphertext: string; nonce: string }> {
  const clear = new TextEncoder().encode(JSON.stringify(value));
  if (clear.byteLength < 2 || clear.byteLength > maxCredentialBytes) throw new Error("credential exceeds 32 KiB");
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const cipher = await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce }, await cryptoKey(), clear);
  return { ciphertext: encodeBase64(new Uint8Array(cipher)), nonce: encodeBase64(nonce) };
}

async function decryptCredential(ciphertext: string, nonce: string): Promise<unknown> {
  const clear = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: decodeBase64(nonce) }, await cryptoKey(), decodeBase64(ciphertext),
  );
  return JSON.parse(new TextDecoder().decode(clear));
}

async function readJson(request: Request): Promise<Record<string, unknown>> {
  const declared = Number(request.headers.get("content-length") ?? 0);
  if (declared > maxRequestBytes) throw new Error("request body exceeds 1 MiB");
  const bytes = await readBounded(request.body, maxRequestBytes);
  const value: unknown = JSON.parse(new TextDecoder().decode(bytes));
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("JSON object required");
  return value as Record<string, unknown>;
}

async function readBounded(stream: ReadableStream<Uint8Array> | null, limit: number): Promise<Uint8Array> {
  if (!stream) return new Uint8Array();
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > limit) {
        await reader.cancel("byte limit exceeded");
        throw new Error("request body exceeds 1 MiB");
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const output = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) { output.set(chunk, offset); offset += chunk.byteLength; }
  return output;
}

async function getUser(request: Request) {
  const token = (request.headers.get("authorization") ?? "").match(/^Bearer\s+(.+)$/i)?.[1]?.trim();
  if (!token || !publicKey) return null;
  const { data, error } = await authClient.auth.getUser(token);
  return error ? null : data.user;
}

function safeProvider(value: unknown): string {
  const provider = String(value ?? "").trim().toLowerCase();
  if (!/^[a-z][a-z0-9_-]{1,47}$/.test(provider)) throw new Error("invalid provider");
  return provider;
}

async function credentialFor(userId: string, provider: string): Promise<unknown> {
  const { data, error } = await admin.from("caldrexa_provider_credentials")
    .select("ciphertext,nonce").eq("user_id", userId).eq("provider", provider).maybeSingle();
  if (error) throw new Error("provider credential lookup failed");
  if (!data) return null;
  return await decryptCredential(data.ciphertext, data.nonce);
}

function credentialToken(value: unknown): string {
  if (typeof value === "string") return value;
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const record = value as Record<string, unknown>;
    for (const field of ["api_key", "token", "access_token", "key"]) {
      if (typeof record[field] === "string") return record[field] as string;
    }
  }
  throw new Error("credential format is not supported for this provider");
}

async function reserveQuota(userId: string, provider: string): Promise<void> {
  const { error } = await admin.rpc("consume_caldrexa_gateway_request", {
    p_user_id: userId,
    p_provider: provider,
    p_monthly_user_limit: monthlyUserLimit,
    p_minute_user_limit: minuteUserLimit,
    p_monthly_platform_limit: monthlyPlatformLimit,
    p_daily_user_limit: dailyUserLimit,
    p_daily_platform_limit: dailyPlatformLimit,
  });
  if (error) {
    if (/quota exceeded|rate limit exceeded/i.test(error.message)) throw new Error("free-tier quota or rate limit exceeded");
    throw new Error("gateway quota check failed");
  }
}

async function credentialAction(request: Request, userId: string, provider: string | null): Promise<Response> {
  if (request.method === "GET") {
    const { data, error } = await admin.from("caldrexa_provider_credentials")
      .select("provider,updated_at").eq("user_id", userId).order("provider");
    if (error) return json({ error: "credential list failed" }, 503);
    return json({ credentials: data ?? [] });
  }
  if (!provider || !credentialProviders.has(provider)) return json({ error: "provider credential storage is not enabled" }, 400);
  if (request.method === "DELETE") {
    const { error } = await admin.from("caldrexa_provider_credentials").delete()
      .eq("user_id", userId).eq("provider", provider);
    return error ? json({ error: "credential removal failed" }, 503) : json({ status: "deleted" });
  }
  if (request.method !== "POST") return json({ error: "method is not allowed" }, 405);
  const body = await readJson(request);
  const targetProvider = safeProvider(body.provider);
  if (targetProvider !== provider || !credentialProviders.has(targetProvider)) return json({ error: "provider mismatch" }, 400);
  const encrypted = await encryptCredential(body.credential);
  const { error } = await admin.from("caldrexa_provider_credentials").upsert({
    user_id: userId,
    provider: targetProvider,
    ciphertext: encrypted.ciphertext,
    nonce: encrypted.nonce,
    updated_at: new Date().toISOString(),
  }, { onConflict: "user_id,provider" });
  return error ? json({ error: "credential storage failed" }, 503) : json({ status: "stored", provider: targetProvider });
}

async function proxy(request: Request, userId: string): Promise<Response> {
  const body = await readJson(request);
  const provider = safeProvider(body.provider);
  const route = routes[provider];
  if (!route) return json({ error: "provider is not available through this gateway" }, 400);
  const path = String(body.path ?? "");
  if (!path.startsWith(route.prefix) || path.includes("..") || path.startsWith("//") || path.includes("?") || path.includes("#") || /[\r\n]/.test(path)) {
    return json({ error: "provider path is not allowed" }, 400);
  }
  const method = String(body.method ?? "GET").toUpperCase();
  if (method !== "GET" && method !== "POST") return json({ error: "method is not allowed" }, 405);
  if (provider === "openrouter") {
    if (method !== "POST") return json({ error: "OpenRouter requests must use POST" }, 405);
    const payload = body.payload && typeof body.payload === "object" && !Array.isArray(body.payload)
      ? body.payload as Record<string, unknown>
      : null;
    const model = String(payload?.model ?? "");
    if (!payload || !(model === "openrouter/free" || model.endsWith(":free"))) {
      return json({ error: "only OpenRouter free models are available through this gateway" }, 403);
    }
    if (payload.plugins !== undefined || payload.models !== undefined || payload.provider !== undefined || payload.stream === true) {
      return json({ error: "paid add-ons, model fallbacks, and streaming are disabled" }, 403);
    }
  }
  if (provider === "maxar" && (method !== "GET" || path !== "/discovery/v1/search")) {
    return json({ error: "Maxar Discovery search route is not allowed" }, 400);
  }
  if (provider === "airbus" && (method !== "GET" || path !== "/api/v2/opensearch")) {
    return json({ error: "Airbus OneAtlas search route is not allowed" }, 400);
  }
  if (provider === "iceye" && (method !== "GET" || path !== "/api/catalog/v1/items")) {
    return json({ error: "ICEYE catalog route is not allowed" }, 400);
  }
  if (provider === "capella_space" && (method !== "POST" || path !== "/catalog/search")) {
    return json({ error: "Capella catalog route is not allowed" }, 400);
  }
  const upstreamUrl = new URL(path, route.origin);
  if (upstreamUrl.origin !== route.origin || !upstreamUrl.pathname.startsWith(route.prefix)) {
    return json({ error: "provider origin or path is not allowed" }, 400);
  }
  if (body.query && typeof body.query === "object" && !Array.isArray(body.query)) {
    for (const [key, value] of Object.entries(body.query as Record<string, unknown>)) {
      if (!/^[A-Za-z0-9_.-]{1,64}$/.test(key) || typeof value !== "string" || value.length > 2048) {
        return json({ error: "invalid provider query" }, 400);
      }
      upstreamUrl.searchParams.set(key, value);
    }
  }

  let apiKey = "";
  let auxiliaryInputBytes = 0;
  let auxiliaryOutputBytes = 0;
  let quotaReserved = false;
  if (route.auth === "usgs_m2m") {
    if (path !== "/api/api/json/stable/scene-search" || method !== "POST") {
      return json({ error: "USGS M2M route is not allowed" }, 400);
    }
    const stored = await credentialFor(userId, provider);
    if (typeof stored !== "string") return json({ error: "user M2M credentials are required for this provider" }, 401);
    let username = "";
    let userToken = "";
    try {
      const parsed: unknown = JSON.parse(stored);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        const record = parsed as Record<string, unknown>;
        username = typeof record.username === "string" ? record.username : "";
        userToken = typeof record.token === "string" ? record.token : "";
      }
    } catch {
      return json({ error: "stored M2M credential format is invalid" }, 400);
    }
    if (!username || !userToken) return json({ error: "stored M2M credential format is invalid" }, 400);
    await reserveQuota(userId, provider);
    quotaReserved = true;
    const loginPayload = JSON.stringify({ username, token: userToken });
    auxiliaryInputBytes = new TextEncoder().encode(loginPayload).byteLength;
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 15_000);
      let loginResponse: Response;
      try {
        loginResponse = await fetch("https://m2m.cr.usgs.gov/api/api/json/stable/login-token", {
          method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: loginPayload, signal: controller.signal,
        });
      } finally {
        clearTimeout(timer);
      }
      if (!loginResponse.ok) {
        await loginResponse.body?.cancel();
        return json({ error: "USGS M2M authentication failed" }, 502);
      }
      const loginBytes = await readBounded(loginResponse.body, 131_072).catch(() => null);
      if (!loginBytes) return json({ error: "USGS M2M authentication response exceeded 128 KiB" }, 502);
      auxiliaryOutputBytes = loginBytes.byteLength;
      const loginPayloadResult: unknown = JSON.parse(new TextDecoder().decode(loginBytes));
      const data = loginPayloadResult && typeof loginPayloadResult === "object" && !Array.isArray(loginPayloadResult)
        ? (loginPayloadResult as Record<string, unknown>).data : null;
      const m2mToken = data && typeof data === "object" && !Array.isArray(data)
        ? (data as Record<string, unknown>).data : null;
      if (typeof m2mToken !== "string" || !m2mToken) return json({ error: "USGS M2M authentication returned no session token" }, 502);
      apiKey = m2mToken;
    } catch {
      return json({ error: "USGS M2M authentication failed" }, 502);
    }
  } else if (route.auth === "airbus_api_key") {
    const stored = await credentialFor(userId, provider);
    if (typeof stored !== "string") return json({ error: "user API key is required for this provider" }, 401);
    const apiCredential = credentialToken(stored);
    await reserveQuota(userId, provider);
    quotaReserved = true;
    const tokenBody = new URLSearchParams({ apikey: apiCredential, grant_type: "api_key", client_id: "IDP" }).toString();
    auxiliaryInputBytes = new TextEncoder().encode(tokenBody).byteLength;
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 15_000);
      let tokenResponse: Response;
      try {
        tokenResponse = await fetch("https://authenticate.foundation.api.oneatlas.airbus.com/auth/realms/IDP/protocol/openid-connect/token", {
          method: "POST", redirect: "error",
          headers: { "Cache-Control": "no-cache", "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
          body: tokenBody, signal: controller.signal,
        });
      } finally {
        clearTimeout(timer);
      }
      if (!tokenResponse.ok) {
        await tokenResponse.body?.cancel();
        return json({ error: "Airbus OneAtlas authentication failed" }, 502);
      }
      const tokenBytes = await readBounded(tokenResponse.body, 32_768).catch(() => null);
      if (!tokenBytes) return json({ error: "Airbus OneAtlas authentication response exceeded 32 KiB" }, 502);
      auxiliaryOutputBytes = tokenBytes.byteLength;
      const tokenPayload: unknown = JSON.parse(new TextDecoder().decode(tokenBytes));
      if (!tokenPayload || typeof tokenPayload !== "object" || Array.isArray(tokenPayload)) {
        return json({ error: "Airbus OneAtlas authentication response was invalid" }, 502);
      }
      const accessToken = (tokenPayload as Record<string, unknown>).access_token;
      if (typeof accessToken !== "string" || !accessToken) return json({ error: "Airbus OneAtlas authentication returned no access token" }, 502);
      apiKey = accessToken;
    } catch {
      return json({ error: "Airbus OneAtlas authentication failed" }, 502);
    }
  } else if (route.auth === "iceye_oauth_client") {
    const stored = await credentialFor(userId, provider);
    if (typeof stored !== "string") return json({ error: "user OAuth credentials are required for this provider" }, 401);
    let clientId = "";
    let clientSecret = "";
    let tokenUrl = "";
    try {
      const parsed: unknown = JSON.parse(stored);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        const record = parsed as Record<string, unknown>;
        clientId = typeof record.client_id === "string" ? record.client_id : "";
        clientSecret = typeof record.client_secret === "string" ? record.client_secret : "";
        tokenUrl = typeof record.token_url === "string" ? record.token_url : "";
      }
    } catch {
      return json({ error: "stored ICEYE OAuth credential format is invalid" }, 400);
    }
    if (!clientId || !clientSecret || !tokenUrl) return json({ error: "stored ICEYE OAuth credential format is invalid" }, 400);
    let tokenEndpoint: URL;
    try {
      tokenEndpoint = new URL(tokenUrl);
      if (tokenEndpoint.protocol !== "https:" || !(tokenEndpoint.hostname === "iceye.com" || tokenEndpoint.hostname.endsWith(".iceye.com")) ||
        tokenEndpoint.username || tokenEndpoint.password || tokenEndpoint.port || tokenEndpoint.search || tokenEndpoint.hash) {
        return json({ error: "ICEYE token URL must be an HTTPS ICEYE endpoint" }, 400);
      }
    } catch {
      return json({ error: "stored ICEYE token URL is invalid" }, 400);
    }
    await reserveQuota(userId, provider);
    quotaReserved = true;
    const tokenBody = "grant_type=client_credentials";
    auxiliaryInputBytes = new TextEncoder().encode(tokenBody).byteLength;
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 15_000);
      let tokenResponse: Response;
      try {
        tokenResponse = await fetch(tokenEndpoint, {
          method: "POST", redirect: "error",
          headers: {
            "Authorization": `Basic ${btoa(`${clientId}:${clientSecret}`)}`,
            "Cache-Control": "no-cache", "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json",
          },
          body: tokenBody, signal: controller.signal,
        });
      } finally {
        clearTimeout(timer);
      }
      if (!tokenResponse.ok) {
        await tokenResponse.body?.cancel();
        return json({ error: "ICEYE OAuth token request failed" }, 502);
      }
      const tokenBytes = await readBounded(tokenResponse.body, 32_768).catch(() => null);
      if (!tokenBytes) return json({ error: "ICEYE OAuth response exceeded 32 KiB" }, 502);
      auxiliaryOutputBytes = tokenBytes.byteLength;
      const tokenPayload: unknown = JSON.parse(new TextDecoder().decode(tokenBytes));
      if (!tokenPayload || typeof tokenPayload !== "object" || Array.isArray(tokenPayload)) {
        return json({ error: "ICEYE OAuth response was invalid" }, 502);
      }
      const accessToken = (tokenPayload as Record<string, unknown>).access_token;
      if (typeof accessToken !== "string" || !accessToken) return json({ error: "ICEYE OAuth response had no access token" }, 502);
      apiKey = accessToken;
    } catch {
      return json({ error: "ICEYE OAuth token request failed" }, 502);
    }
  } else if (route.auth === "oauth_client") {
    const stored = await credentialFor(userId, provider);
    if (typeof stored !== "string") return json({ error: "user OAuth credentials are required for this provider" }, 401);
    let clientId = "";
    let clientSecret = "";
    try {
      const parsed: unknown = JSON.parse(stored);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        const record = parsed as Record<string, unknown>;
        clientId = typeof record.client_id === "string" ? record.client_id : "";
        clientSecret = typeof record.client_secret === "string" ? record.client_secret : "";
      }
    } catch {
      return json({ error: "stored OAuth credential format is invalid" }, 400);
    }
    if (!clientId || !clientSecret) return json({ error: "stored OAuth credential format is invalid" }, 400);
    await reserveQuota(userId, provider);
    quotaReserved = true;
    const tokenBody = new URLSearchParams({ grant_type: "client_credentials", client_id: clientId, client_secret: clientSecret }).toString();
    auxiliaryInputBytes = new TextEncoder().encode(tokenBody).byteLength;
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 15_000);
      let tokenResponse: Response;
      try {
        tokenResponse = await fetch("https://services.sentinel-hub.com/auth/realms/main/protocol/openid-connect/token", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
          body: tokenBody,
          signal: controller.signal,
        });
      } finally {
        clearTimeout(timer);
      }
      if (!tokenResponse.ok) {
        await tokenResponse.body?.cancel();
        return json({ error: "Sentinel Hub OAuth token request failed" }, 502);
      }
      const tokenBytes = await readBounded(tokenResponse.body, 32_768).catch(() => null);
      if (!tokenBytes) return json({ error: "Sentinel Hub OAuth response exceeded 32 KiB" }, 502);
      auxiliaryOutputBytes = tokenBytes.byteLength;
      const tokenPayload: unknown = JSON.parse(new TextDecoder().decode(tokenBytes));
      if (!tokenPayload || typeof tokenPayload !== "object" || Array.isArray(tokenPayload)) {
        return json({ error: "Sentinel Hub OAuth response was invalid" }, 502);
      }
      const accessToken = (tokenPayload as Record<string, unknown>).access_token;
      if (typeof accessToken !== "string" || !accessToken) return json({ error: "Sentinel Hub OAuth response had no access token" }, 502);
      apiKey = accessToken;
    } catch {
      return json({ error: "Sentinel Hub OAuth token request failed" }, 502);
    }
  } else if (route.auth === "platform") {
    const envName = `${provider.toUpperCase()}_API_KEY`;
    apiKey = Deno.env.get(envName) ?? "";
  } else {
    const stored = await credentialFor(userId, provider);
    if (!stored && route.auth !== "optional_bearer") return json({ error: "user credential is required for this provider" }, 401);
    if (stored) apiKey = credentialToken(stored);
  }
  if (route.auth === "query_key") {
    if (!apiKey || !route.queryParam) return json({ error: "user credential is required for this provider" }, 401);
    upstreamUrl.searchParams.set(route.queryParam, apiKey);
  }
  if (route.auth === "path_key") {
    if (!apiKey || !route.pathMarker || !upstreamUrl.pathname.includes(`/${route.pathMarker}/`)) {
      return json({ error: "user credential or provider path is invalid" }, 401);
    }
    upstreamUrl.pathname = upstreamUrl.pathname.replace(`/${route.pathMarker}/`, `/${encodeURIComponent(apiKey)}/`);
  }

  if (!quotaReserved) await reserveQuota(userId, provider);
  const outboundHeaders = new Headers({
    Accept: route.auth === "query_key" ? "image/tiff, application/octet-stream, */*"
      : route.auth === "path_key" ? "text/csv, text/plain, */*" : "application/json",
  });
  let inputBytes = new TextEncoder().encode(upstreamUrl.toString()).byteLength;
  let outboundBody: string | undefined;
  if (method === "POST") {
    if (body.payload === undefined) return json({ error: "payload is required" }, 400);
    outboundBody = JSON.stringify(body.payload);
    inputBytes = new TextEncoder().encode(outboundBody).byteLength;
    if (inputBytes > maxRequestBytes) return json({ error: "provider payload exceeds 1 MiB" }, 413);
    outboundHeaders.set("Content-Type", "application/json");
  }
  if (route.auth === "platform" && !apiKey) return json({ error: "platform provider credential is not configured" }, 503);
  if (route.auth === "api_key") outboundHeaders.set("X-API-Key", apiKey);
  if (route.auth === "maxar_api_key") outboundHeaders.set("maxar-api-key", apiKey);
  if (route.auth === "airbus_api_key") outboundHeaders.set("Authorization", `Bearer ${apiKey}`);
  if (route.auth === "bearer") outboundHeaders.set("Authorization", `Bearer ${apiKey}`);
  if (route.auth === "optional_bearer" && apiKey) outboundHeaders.set("Authorization", `Bearer ${apiKey}`);
  if (route.auth === "basic") outboundHeaders.set("Authorization", `Basic ${btoa(`${apiKey}:` )}`);
  if (route.auth === "platform") outboundHeaders.set("Authorization", `Bearer ${apiKey}`);
  if (route.auth === "oauth_client") outboundHeaders.set("Authorization", `Bearer ${apiKey}`);
  if (route.auth === "iceye_oauth_client") outboundHeaders.set("Authorization", `Bearer ${apiKey}`);
  if (route.auth === "usgs_m2m") outboundHeaders.set("X-Auth-Token", apiKey);

  let upstream: Response | null = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    const controller = new AbortController();
    const abortRequest = () => controller.abort();
    const timer = setTimeout(() => controller.abort(), 15_000);
    request.signal.addEventListener("abort", abortRequest, { once: true });
    try {
      upstream = await fetch(upstreamUrl, { method, headers: outboundHeaders, body: outboundBody, signal: controller.signal });
      if (upstream.status < 500 || attempt === 2) break;
      await upstream.body?.cancel();
    } catch (error) {
      if (request.signal.aborted || attempt === 2) throw error;
    } finally {
      clearTimeout(timer);
      request.signal.removeEventListener("abort", abortRequest);
    }
    await new Promise((resolve) => setTimeout(resolve, 250 * (2 ** attempt)));
  }
  if (!upstream) return json({ error: "provider request failed after bounded retries" }, 502);
  if ((route.auth === "query_key" || route.auth === "path_key" || route.auth === "usgs_m2m") && !upstream.ok) {
    await upstream.body?.cancel();
    return json({ error: `provider request failed with HTTP ${upstream.status}` }, 502);
  }
  const output = await readBounded(upstream.body, maxResponseBytes).catch(() => null);
  if (!output) return json({ error: "provider response exceeds 5 MiB" }, 502);
  const { error: usageError } = await admin.rpc("record_caldrexa_gateway_bytes", {
    p_user_id: userId,
    p_provider: provider,
    p_input_bytes: inputBytes + auxiliaryInputBytes,
    p_output_bytes: output.byteLength + auxiliaryOutputBytes,
  });
  if (usageError) return json({ error: "gateway usage recording failed" }, 503);

  const resultHeaders = headers();
  resultHeaders.set("Content-Type", upstream.headers.get("content-type") ?? "application/octet-stream");
  resultHeaders.set("X-Caldrexa-Provider", provider);
  resultHeaders.set("X-Caldrexa-Input-Bytes", String(inputBytes));
  resultHeaders.set("X-Caldrexa-Output-Bytes", String(output.byteLength));
  resultHeaders.set("X-Caldrexa-Upstream-Status", String(upstream.status));
  const responseBody = new ArrayBuffer(output.byteLength);
  new Uint8Array(responseBody).set(output);
  return new Response(responseBody, { status: upstream.status, headers: resultHeaders });
}

Deno.serve(async (request: Request): Promise<Response> => {
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: headers() });
  if (!supabaseUrl || !serviceKey || !publicKey) return json({ error: "gateway authentication is not configured" }, 503);
  const user = await getUser(request);
  if (!user) return json({ error: "authentication required" }, 401);
  const url = new URL(request.url);
  const parts = url.pathname.split("/").filter(Boolean);
  const credentialIndex = parts.lastIndexOf("credentials");
  try {
    if (credentialIndex >= 0 && (credentialIndex === parts.length - 1 || credentialIndex === parts.length - 2)) {
      const provider = credentialIndex === parts.length - 1 ? null : safeProvider(parts.at(-1));
      if (provider && request.method === "GET") return json({ error: "method is not allowed" }, 405);
      return await credentialAction(request, user.id, provider);
    }
    if (parts.at(-1) === "usage" && request.method === "GET") {
      const month = new Date();
      month.setUTCDate(1);
      month.setUTCHours(0, 0, 0, 0);
      const { data, error } = await admin.from("caldrexa_gateway_usage")
        .select("provider,window_kind,request_count,input_bytes,output_bytes,window_start")
        .eq("scope", "user").eq("owner_id", user.id).eq("window_kind", "month")
        .gte("window_start", month.toISOString()).order("provider");
      if (error) return json({ error: "usage lookup failed" }, 503);
      return json({ monthly_limit: monthlyUserLimit, providers: data ?? [] });
    }
    if (parts.at(-1) === "proxy" && request.method === "POST") return await proxy(request, user.id);
    return json({ error: "route not found" }, 404);
  } catch (error) {
    const message = error instanceof Error ? error.message : "gateway request failed";
    const status = /quota or rate limit/.test(message)
      ? 429
      : /body exceeds|credential exceeds/.test(message)
      ? 413
      : request.signal.aborted
      ? 499
      : error instanceof DOMException && error.name === "AbortError"
      ? 504
      : error instanceof TypeError
      ? 502
      : 400;
    return json({ error: message }, status);
  }
});
