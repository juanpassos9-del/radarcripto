import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";

const API_REQUEST_TIMEOUT_MS = 90_000;
const STARTUP_RETRY_STATUSES = new Set([502, 503, 504]);
const sleep = (milliseconds: number) => new Promise(resolve => setTimeout(resolve, milliseconds));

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
  const targetPath = `/api/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`;
  const body = request.method === "GET" || request.method === "HEAD" ? undefined : await request.text();
  const headers: Record<string, string> = { Authorization: request.headers.get("authorization") ?? "" };
  const contentType = request.headers.get("content-type");
  const alertProfile = request.headers.get("x-nexus-alert-profile");
  if (contentType) headers["Content-Type"] = contentType;
  if (alertProfile) headers["X-Nexus-Alert-Profile"] = alertProfile;
  for (const [index, origin] of origins.entries()) {
    const target = new URL(targetPath, origin);
    // Render Free services can sleep after 15 minutes of inactivity and take
    // about a minute to wake. Give the first request enough time to reach the
    // API, then retry transient gateway/startup errors once.
    for (let attempt = 0; attempt < 2; attempt += 1) {
      try {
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
        return new NextResponse(upstream.body, {
          status: upstream.status,
          headers: {
            "Content-Type": upstream.headers.get("content-type") ?? "application/json",
            "Cache-Control": "no-store",
            ...(upstream.headers.has("retry-after") ? { "Retry-After": upstream.headers.get("retry-after")! } : {}),
          },
        });
      } catch (error) {
        if (attempt === 0) {
          await sleep(1_000);
          continue;
        }
        if (index === origins.length - 1) {
          console.error("Market API proxy request failed", error);
          return NextResponse.json({ detail: "Não foi possível conectar ao serviço da API de mercado." }, { status: 502 });
        }
      }
    }
  }
  return NextResponse.json({ detail: "Não foi possível conectar ao serviço da API de mercado." }, { status: 502 });
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const DELETE = proxy;
