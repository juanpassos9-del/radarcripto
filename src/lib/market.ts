export type Candle = { time: number; open: number; high: number; low: number; close: number; volume: number };
export type VwapPoint = { time: number; value: number };
export type ChartOverlays = {
  symbol: string; interval: string; timezone: "UTC";
  vwap: { daily: VwapPoint[]; weekly: VwapPoint[]; monthly: VwapPoint[] };
  vwapBands?: { dailyDeviation: VwapPoint[] };
  previousSessionProfile?: { sessionStart: number; val: number; poc: number; vah: number } | null;
  previous: { day: { high: number | null; low: number | null }; week: { high: number | null; low: number | null }; month: { high: number | null; low: number | null } };
  source: string; receivedAt: number;
};
export type MarketSnapshot = {
  symbol: string; price: number | null; change24h: number | null; volume24h: number | null;
  quoteVolume24h?: number | null; high24h: number | null; low24h: number | null; source: string; eventTime: number | null;
  receivedAt: number; latencyMs: number | null; status: "live" | "stale" | "unavailable";
};
export type ReversalSignal = {
  time: number; symbol: string; interval: string; direction: "BUY" | "SELL"; price: number; bandPrice: number;
  sigma: number; source: "GARCH" | "HV252"; sources: Array<"GARCH" | "HV252">; pattern: string;
  score: number; strength: "fraca" | "moderada" | "forte"; volumeRatio: number | null; qualified: boolean; reasons: string[]; suppressedByCooldown?: boolean;
};
export type ReversalSignalData = {
  symbol: string; interval: string; signals: ReversalSignal[]; latest: ReversalSignal | null;
  lastCandidate: ReversalSignal | null; suppressedByCooldown: number;
  settings: { minSigma: number; touchTolerance: number; volumeMultiple: number; volumeLookback: number; minScore: number; cooldown: number; buyEnabled: boolean; sellEnabled: boolean; garchEnabled: boolean; hvEnabled: boolean; volumeEnabled: boolean };
  scoreRules: Record<string, string | number>;
};
export type BreakoutSignal = {
  time: number; symbol: string; interval: string; direction: "BUY" | "SELL"; price: number;
  rangeHigh: number; rangeLow: number; atr: number; atrPeriod: number; atrMultiple: number; distanceAtr: number;
  volumeRatio: number; volumeMedian: number; compressionPercentile: number;
  qualified: boolean; compressedAt: number; reasons: string[];
};
export type BreakoutSignalData = {
  symbol: string; interval: string; status: string; requiredCandles?: number; observedCandles?: number;
  signals: BreakoutSignal[]; latest: BreakoutSignal | null; lastCandidate?: BreakoutSignal | null;
  settings: { bbPeriod: number; compressionLookback: number; compressionPercentile: number; compressionRecentBars: number; rangeLookback: number; volumeLookback: number; volumeMultiple: number; breakoutAtrMultiple: number; atrPeriod: number; cooldown: number; buyEnabled: boolean; sellEnabled: boolean };
};
export type TrendSignal = { time: number; symbol: string; interval: string; direction: "BUY" | "SELL"; price: number; adx: number; plusDI: number; minusDI: number; roc5: number; volumeRatio: number; vwap: number; sigmaDistance: number; qualified: boolean };
export type TrendSignalData = { symbol: string; interval: string; status: string; signals: TrendSignal[]; latest: TrendSignal | null; observedCandles?: number; requiredCandles?: number; settings?: { interval: string; emaFast: number; emaSlow: number; adxPeriod: number; adxMinimum: number; rocPeriod: number; volumeMultiple: number; volumeLookback: number; vwapSigmaLimit: number; vwapTimezone: string }; source?: string };
export type VwapDeviationSignal = {
  time: number; symbol: string; interval: string; direction: "BUY" | "SELL"; price: number;
  vwap: number; bandPrice: number; sigma: 1 | 2 | 3; volumeRatio: number; volumeAverage: number;
  relativeSpread: number; closeLocation: number; qualified: boolean;
  model: "absorption" | "upthrust" | "retest" | "composite"; models: string[]; modelLabels: string[]; testTime?: number;
};
export type VwapDeviationSignalData = {
  symbol: string; interval: string; status: string; signals: VwapDeviationSignal[]; latest: VwapDeviationSignal | null;
  settings: { sigmaLevels: number[]; volumeHigh: number; volumeLow: number; spreadWide: number; spreadNarrow: number; closeExtreme: number; averagePeriods: number; resetTimezone: string; models: string[] };
  source: string; observedCandles?: number; receivedAt?: number;
};
export type VolatilityZones = {
  symbol: string; status: string; source?: string; reference?: number; referenceMode?: string; asOf?: number; receivedAt?: number; observations?: number; required?: number;
  garch?: { dailyVol: number; annualizedVol: number; bands: Record<string, { upper: number; lower: number }> };
  hv252?: { status: string; dailyVol: number | null; annualizedVol: number | null; observations: number; bands: Record<string, { upper: number | null; lower: number | null }> };
  method?: string; lookahead?: string;
};

async function getMarketJson<T>(path: string, preferDirectMarketApi: boolean): Promise<T> {
  const apiPath = path.startsWith("/api/") ? path.slice("/api/".length) : path.replace(/^\/+/, "");
  const url = `/api/market/${apiPath}`;
  const response = await authorizedFetch(url, {}, preferDirectMarketApi);
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`.trim();
    try {
      const body = await response.json() as { detail?: unknown; error?: unknown };
      const message = body.detail ?? body.error;
      if (typeof message === "string" && message) detail = `${response.status}: ${message}`;
    } catch { /* Keep the HTTP status when the upstream body is not JSON. */ }
    const failure = new Error(detail) as Error & { retryAfterMs?: number };
    if (response.status === 429) {
      const retryAfter = Number(response.headers.get("Retry-After"));
      failure.retryAfterMs = Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter * 1000 : 60_000;
    }
    throw failure;
  }
  return response.json() as Promise<T>;
}

export function getJson<T>(path: string): Promise<T> {
  // General market reads go directly to the market API to avoid funneling
  // every viewer through the web service's shared outbound IP.
  return getMarketJson<T>(path, true);
}

export function getCachedJson<T>(path: string): Promise<T> {
  // Use the same-origin proxy for expensive TradFi indicator bundles so its
  // shared cache and stale-on-rate-limit fallback can serve all viewers.
  return getMarketJson<T>(path, false);
}

export async function mutateJson<T>(path: string, method: "POST" | "PUT" | "DELETE", body: unknown): Promise<T> {
  const apiPath = path.startsWith("/api/") ? path.slice("/api/".length) : path.replace(/^\/+/, "");
  const response = await authorizedFetch(`/api/market/${apiPath}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`.trim();
    try {
      const data = await response.json() as { detail?: unknown; error?: unknown };
      const message = data.detail ?? data.error;
      if (typeof message === "string" && message) detail = `${response.status}: ${message}`;
    } catch { /* Retain the response status if the server omitted JSON. */ }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

const apiTokens = new Map<string, { token: string; expiresAt: number }>();

async function getMarketToken(use: "api" | "ws", forceRefresh = false): Promise<string> {
  const cached = apiTokens.get(use);
  if (!forceRefresh && cached && cached.expiresAt > Date.now() + 5000) return cached.token;
  const response = await fetch(`/api/auth/market-token?use=${use}`, { cache: "no-store" });
  if (!response.ok) throw new Error(`Não foi possível autenticar na API de mercado (${response.status}).`);
  const data = await response.json() as { token: string; expiresIn: number };
  apiTokens.set(use, { token: data.token, expiresAt: Date.now() + data.expiresIn * 1000 });
  return data.token;
}

export function getSignalAlertProfileCode() {
  if (typeof window === "undefined") return "";
  const key = "nexus-signal-alert-profile-v1";
  let value = window.localStorage.getItem(key);
  if (!value) {
    value = crypto.randomUUID();
    window.localStorage.setItem(key, value);
  }
  return value;
}

async function authorizedFetch(url: string, init: RequestInit = {}, preferDirectMarketApi = false): Promise<Response> {
  let token = await getMarketToken("api");
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${token}`);
  if (url.includes("/api/market/signal-alerts")) headers.set("X-Nexus-Alert-Profile", getSignalAlertProfileCode());

  const configuredApiOrigin = process.env.NEXT_PUBLIC_MARKET_API_URL?.trim().replace(/\/+$/, "");
  const directApiUrl = preferDirectMarketApi && typeof window !== "undefined"
    && window.location.hostname === "nexus-terminal-web.onrender.com"
    && configuredApiOrigin
    && url.startsWith("/api/market/")
    ? `${configuredApiOrigin}/api/${url.slice("/api/market/".length)}`
    : null;
  let targetUrl = directApiUrl ?? url;
  const request = () => fetch(targetUrl, { ...init, cache: "no-store", headers });
  let response: Response;
  try {
    response = await request();
  } catch (error) {
    if (!directApiUrl) throw error;
    targetUrl = url;
    response = await request();
  }
  if (response.status === 401) {
    token = await getMarketToken("api", true);
    headers.set("Authorization", `Bearer ${token}`);
    try {
      response = await request();
    } catch (error) {
      if (!directApiUrl || targetUrl === url) throw error;
      targetUrl = url;
      response = await request();
    }
  }
  if (directApiUrl && targetUrl === directApiUrl && [429, 502, 503, 504].includes(response.status)) {
    const proxyResponse = await fetch(url, { ...init, cache: "no-store", headers });
    if (proxyResponse.ok) return proxyResponse;
  }
  return response;
}

export function getMarketWsToken(forceRefresh = false) {
  return getMarketToken("ws", forceRefresh);
}

export function getMarketWsBase() {
  const configuredApiOrigin = process.env.NEXT_PUBLIC_MARKET_API_URL?.trim().replace(/\/+$/, "");
  if (configuredApiOrigin) return configuredApiOrigin.replace(/^http/, "ws");

  const configuredWsUrl = process.env.NEXT_PUBLIC_MARKET_WS_URL?.trim();
  if (configuredWsUrl) {
    try { return new URL(configuredWsUrl).origin; } catch { /* Use the environment default below. */ }
  }

  if (typeof window !== "undefined" && window.location.hostname === "nexus-terminal-web.onrender.com") {
    return "wss://nexus-terminal-api.onrender.com";
  }
  return "ws://127.0.0.1:8001";
}

export const marketDataLabel = "HYPERLIQUID PERPETUAL · USD";
export const fmtPrice = (value: number | null | undefined, digits = 2) => value == null ? "—" : new Intl.NumberFormat("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value);
export const fmtCompact = (value: number | null | undefined) => value == null ? "—" : new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 }).format(value);
export const fmtTime = (timestamp: number | null | undefined) => timestamp == null ? "—" : new Date(timestamp).toLocaleTimeString("pt-BR", { timeZone: "America/Sao_Paulo", hour12: false });
