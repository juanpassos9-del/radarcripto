import { NextRequest, NextResponse } from "next/server";
import { verifyMarketApiToken } from "@/lib/auth";

export const dynamic = "force-dynamic";

const API_REQUEST_TIMEOUT_MS = 90_000;
const STARTUP_RETRY_STATUSES = new Set([502, 503, 504]);
const STALE_FALLBACK_STATUSES = new Set([429, 502, 503, 504]);
const sleep = (milliseconds: number) => new Promise(resolve => setTimeout(resolve, milliseconds));

type CachedMarketResponse = { body: string; contentType: string; expiresAt: number; staleUntil: number };
const marketResponseCache = new Map<string, CachedMarketResponse>();
const marketResponseInflight = new Map<string, Promise<Response>>();
let marketApiDispatchQueue: Promise<void> = Promise.resolve();
let nextMarketApiDispatchAt = 0;

async function paceMarketApiRequest() {
  const scheduled = marketApiDispatchQueue.then(async () => {
    const waitMs = Math.max(0, nextMarketApiDispatchAt - Date.now());
    if (waitMs) await sleep(waitMs);
    nextMarketApiDispatchAt = Date.now() + 200;
  });
  marketApiDispatchQueue = scheduled.catch(() => undefined);
  await scheduled;
}

function marketCachePolicy(path: string, search: string): { ttlMs: number; staleMs: number } | null {
  const interval = new URLSearchParams(search).get("interval") ?? "5m";
  const candleTtl: Record<string, number> = { "1m": 3_000, "5m": 10_000, "15m": 15_000, "30m": 20_000, "1h": 30_000, "4h": 60_000, "1d": 120_000 };
  if (path === "tradfi/contracts") return { ttlMs: 15 * 60_000, staleMs: 60 * 60_000 };
  if (path === "tradfi/candles" || path === "candles") return { ttlMs: candleTtl[interval] ?? 10_000, staleMs: 3 * 60_000 };
  if (path === "tradfi/indicators") return { ttlMs: interval === "1d" ? 60_000 : interval === "1h" || interval === "4h" ? 30_000 : 20_000, staleMs: 3 * 60_000 };
  if (path === "tradfi/market") return { ttlMs: 4_000, staleMs: 30_000 };
  if (path === "tradfi/watchlist") return { ttlMs: 8_000, staleMs: 45_000 };
  if (path === "tradfi/macro") return { ttlMs: 15_000, staleMs: 60_000 };
  if (path === "markets") return { ttlMs: 3_000, staleMs: 20_000 };
  if (path === "chart-overlays") return { ttlMs: 15_000, staleMs: 90_000 };
  if (path === "volatility") return { ttlMs: 30_000, staleMs: 3 * 60_000 };
  if (["reversal-signals", "breakout-signals", "trend-signals", "vwap-deviation-signals"].includes(path)) return { ttlMs: 15_000, staleMs: 90_000 };
  if (path === "strategy-signals") return { ttlMs: 30_000, staleMs: 3 * 60_000 };
  if (path === "sentiment") return { ttlMs: 60_000, staleMs: 5 * 60_000 };
  return null;
}

function cachedResponse(entry: CachedMarketResponse, state: "HIT" | "STALE") {
  return new NextResponse(entry.body, {
    status: 200,
    headers: { "Content-Type": entry.contentType, "Cache-Control": "no-store", "X-Nexus-Cache": state },
  });
}

async function proxy(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const configuredOrigins = [
    process.env.NEXUS_API_ORIGIN,
    process.env.NEXT_PUBLIC_MARKET_API_URL,
  ].map(value => value?.trim().replace(/\/+$/, "")).filter((value): value is string => Boolean(value));
  const origins = [...new Set([
    ...configuredOrigins,
    ...(process.env.RENDER ? ["https://nexus-terminal-api.onrender.com"] : []),
  ])];
  if (!origins.length) {
    return NextResponse.json({ detail: "A origem da API de mercado não está configurada no serviço web." }, { status: 503 });
  }

  const { path } = await context.params;
  const routePath = path.join("/");
  const targetPath = `/api/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`;
  const body = request.method === "GET" || request.method === "HEAD" ? undefined : await request.text();
  const headers: Record<string, string> = { Authorization: request.headers.get("authorization") ?? "" };
  const contentType = request.headers.get("content-type");
  const alertProfile = request.headers.get("x-nexus-alert-profile");
  if (contentType) headers["Content-Type"] = contentType;
  if (alertProfile) headers["X-Nexus-Alert-Profile"] = alertProfile;

  const cachePolicy = request.method === "GET" ? marketCachePolicy(routePath, request.nextUrl.search) : null;
  if (cachePolicy) {
    const [scheme, token] = (request.headers.get("authorization") ?? "").split(/\s+/, 2);
    if (scheme?.toLowerCase() !== "bearer" || !token || !(await verifyMarketApiToken(token))) {
      return NextResponse.json({ detail: "Sessão de API inválida." }, { status: 401, headers: { "Cache-Control": "no-store" } });
    }
  }

  const cacheKey = `${routePath}?${new URLSearchParams(request.nextUrl.searchParams).toString()}`;
  const cached = cachePolicy ? marketResponseCache.get(cacheKey) : undefined;
  if (cached && cached.expiresAt > Date.now()) return cachedResponse(cached, "HIT");

  const fetchUpstream = async () => {
    for (const [index, origin] of origins.entries()) {
      const target = new URL(targetPath, origin);
      // Render Free services can sleep after 15 minutes of inactivity and take
      // about a minute to wake. Give the first request enough time to reach the
      // API, then retry transient gateway/startup errors once.
      for (let attempt = 0; attempt < 2; attempt += 1) {
        try {
          await paceMarketApiRequest();
          const upstream = await fetch(target, {
            method: request.method,
            headers,
            body,
            cache: "no-store",
            signal: AbortSignal.timeout(API_REQUEST_TIMEOUT_MS),
          });
          // A stale Render service URL returns a platform-level 404 with no server.
          // Try the public API URL baked into the web service before failing the request.
          if (upstream.status === 404 && upstream.headers.get("x-render-routing") === "no-server" && index < origins.length - 1) break;
          if (STARTUP_RETRY_STATUSES.has(upstream.status) && attempt === 0) {
            await upstream.body?.cancel();
            await sleep(1_000);
            continue;
          }
          if (STARTUP_RETRY_STATUSES.has(upstream.status) && index < origins.length - 1) {
            await upstream.body?.cancel();
            break;
          }

          const responseBody = await upstream.text();
          const response = new NextResponse(responseBody, {
            status: upstream.status,
            headers: {
              "Content-Type": upstream.headers.get("content-type") ?? "application/json",
              "Cache-Control": "no-store",
              ...(upstream.headers.has("retry-after") ? { "Retry-After": upstream.headers.get("retry-after")! } : {}),
              ...(cachePolicy ? { "X-Nexus-Cache": "MISS" } : {}),
            },
          });
          if (cachePolicy && response.ok) {
            const now = Date.now();
            marketResponseCache.set(cacheKey, {
              body: responseBody,
              contentType: upstream.headers.get("content-type") ?? "application/json",
              expiresAt: now + cachePolicy.ttlMs,
              staleUntil: now + cachePolicy.ttlMs + cachePolicy.staleMs,
            });
            if (marketResponseCache.size > 512) {
              const oldest = [...marketResponseCache].sort((a, b) => a[1].expiresAt - b[1].expiresAt);
              for (const [expiredKey, value] of oldest) {
                if (value.staleUntil <= now || marketResponseCache.size > 512) marketResponseCache.delete(expiredKey);
                if (marketResponseCache.size <= 384) break;
              }
            }
          }
          if (cachePolicy && cached && cached.staleUntil > Date.now() && STALE_FALLBACK_STATUSES.has(upstream.status)) {
            return cachedResponse(cached, "STALE");
          }
          return response;
        } catch (error) {
          if (attempt === 0) {
            await sleep(1_000);
            continue;
          }
          if (index === origins.length - 1) {
            console.error("Market API proxy request failed", error);
            if (cachePolicy && cached && cached.staleUntil > Date.now()) return cachedResponse(cached, "STALE");
            return NextResponse.json({ detail: "Não foi possível conectar ao serviço da API de mercado." }, { status: 502 });
          }
        }
      }
    }
    if (cachePolicy && cached && cached.staleUntil > Date.now()) return cachedResponse(cached, "STALE");
    return NextResponse.json({ detail: "Não foi possível conectar ao serviço da API de mercado." }, { status: 502 });
  };

  if (!cachePolicy) return fetchUpstream();
  const inflight = marketResponseInflight.get(cacheKey);
  if (inflight) return (await inflight).clone();
  const requestPromise = fetchUpstream();
  marketResponseInflight.set(cacheKey, requestPromise);
  try {
    return (await requestPromise).clone();
  } finally {
    if (marketResponseInflight.get(cacheKey) === requestPromise) marketResponseInflight.delete(cacheKey);
  }
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const DELETE = proxy;
