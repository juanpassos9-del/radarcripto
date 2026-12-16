"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type ComponentProps, type Dispatch, type SetStateAction } from "react";
import { ArrowLeft, ChevronLeft, ChevronRight, Search, Wifi } from "lucide-react";
import MarketChart from "@/components/market-chart";
import PerpetualMiniChart from "@/components/perpetual-mini-chart";
import { useChartControls, type ChartVisibility } from "@/components/chart-controls";
import { fmtCompact, fmtPrice, fmtTime, getCachedJson, getJson, getMarketWsBase, getMarketWsToken, type BreakoutSignalData, type Candle, type ChartOverlays, type MarketSnapshot, type ReversalSignalData, type TrendSignalData, type VolatilityZones, type VwapDeviationSignalData } from "@/lib/market";
import { ASSET_CATEGORY_LABELS, ASSET_CATEGORY_ORDER, type AssetCategory, type UnifiedAsset, type UnifiedQuote } from "@/lib/assets";

export type Instrument = { symbol: string; name: string; category: Exclude<AssetCategory, "crypto">; minimumNotional?: number; pricePrecision?: number; quoteVolume24h?: number };
type TradfiMarket = {
  source: string; receivedAt: number;
  ticker: { price: number; change24h: number; high24h: number | null; low24h: number | null; quoteVolume24h: number; eventTime: number };
};
type TradfiIndicators = { zones: VolatilityZones; overlays: ChartOverlays; reversal: ReversalSignalData; breakout: BreakoutSignalData; trend: TrendSignalData; vwapDeviation: VwapDeviationSignalData; limitations: string[]; receivedAt: number };
type WatchQuote = { symbol: string; price: number | null; previousClose: number | null; changePercent: number | null; referenceTime: number | null; quoteVolume24h?: number | null };
type TradfiChartLayout = "standard" | "dual" | "single" | "four" | "six";

const intervals = ["1m", "5m", "15m", "30m", "1h", "4h", "1d"];
const emptySignals: never[] = [];
const chartPreferenceKey = "nexus-tradfi-chart-selection-v2";
const watchlistPreferenceKey = "nexus-tradfi-watchlist-collapsed-v1";
const chartLayouts: [TradfiChartLayout, string][] = [["standard", "1 grande + 2 menores"], ["dual", "2 gráficos iguais"], ["single", "1 gráfico"], ["four", "4 gráficos iguais"], ["six", "6 gráficos"]];
const defaultChartSymbols = ["NCSISP5002USD-USDT", "NCSINASDAQ1002USD-USDT", "NCCOGOLD2USD-USDT", "NCCO1OILWTI2USD-USDT", "HL:PARA:10Y", "HL:PARA:30Y"];
const isHyperliquidInstrument = (category?: AssetCategory) => category === "stocks" || category === "rates";
function tradfiRetryDelay(error: unknown, attempt: number) {
  const retryAfterMs = (error as { retryAfterMs?: number } | null)?.retryAfterMs;
  return Math.min(Math.max(retryAfterMs ?? 0, 1_500 * 2 ** Math.min(attempt, 5)), 60_000);
}
function InstrumentSelect({ value, instruments, onChange, label }: { value: string; instruments: UnifiedAsset[]; onChange: (value: string) => void; label: string }) {
  return <select value={value} onChange={event => onChange(event.target.value)} aria-label={label}>
    {ASSET_CATEGORY_ORDER.map(group => {
      const grouped = instruments.filter(item => item.category === group).slice().sort((a, b) => a.name.localeCompare(b.name, "pt-BR"));
      return grouped.length ? <optgroup key={group} label={ASSET_CATEGORY_LABELS[group]}>{grouped.map(item => <option key={item.symbol} value={item.symbol}>{item.name} · {item.symbol}</option>)}</optgroup> : null;
    })}
  </select>;
}
function applyLiveCandle(setCandles: Dispatch<SetStateAction<Candle[]>>, candle: Candle) {
  if (!Number.isFinite(candle.time) || !Number.isFinite(candle.close)) return;
  setCandles(current => {
    const index = current.findIndex(item => item.time === candle.time);
    if (index >= 0) {
      const next = current.slice();
      next[index] = candle;
      return next;
    }
    const next = [...current, candle].sort((a, b) => a.time - b.time);
    return next.slice(-300);
  });
}

function useTradfiCandleStream(symbol: string, interval: string, setCandles: Dispatch<SetStateAction<Candle[]>>) {
  useEffect(() => {
    let active = true;
    let socket: WebSocket | null = null;
    let reconnectTimer = 0;
    let fallbackTimer = 0;
    let retryDelay = 1000;
    let refreshToken = false;
    const refreshHistory = () => getJson<{ candles: Candle[] }>(`/api/tradfi/candles?symbol=${encodeURIComponent(symbol)}&interval=${interval}&limit=300`)
      .then(data => { if (active && data.candles.length) setCandles(data.candles); })
      .catch(() => undefined);
    const startFallback = () => {
      if (!fallbackTimer) {
        void refreshHistory();
        fallbackTimer = window.setInterval(refreshHistory, 30_000);
      }
    };
    const connect = async () => {
      try {
        const token = await getMarketWsToken(refreshToken);
        refreshToken = false;
        if (!active) return;
        const url = new URL("/ws/tradfi/candles", getMarketWsBase());
        url.searchParams.set("symbol", symbol);
        url.searchParams.set("interval", interval);
        socket = new WebSocket(url, ["nexus-market-v1", token]);
        socket.onopen = () => {
          retryDelay = 1000;
          if (fallbackTimer) window.clearInterval(fallbackTimer);
          fallbackTimer = 0;
          void refreshHistory();
        };
        socket.onmessage = event => {
          try {
            const message = JSON.parse(event.data) as { type?: string; data?: Candle };
            if (message.type === "candle" && message.data && active) applyLiveCandle(setCandles, message.data);
          } catch { /* Ignore malformed feed messages. */ }
        };
        socket.onclose = event => {
          if (!active) return;
          refreshToken = event.code === 4401;
          startFallback();
          reconnectTimer = window.setTimeout(connect, retryDelay);
          retryDelay = Math.min(retryDelay * 2, 30_000);
        };
        socket.onerror = () => socket?.close();
      } catch {
        if (!active) return;
        startFallback();
        reconnectTimer = window.setTimeout(connect, retryDelay);
        retryDelay = Math.min(retryDelay * 2, 30_000);
      }
    };
    void connect();
    return () => {
      active = false;
      window.clearTimeout(reconnectTimer);
      window.clearInterval(fallbackTimer);
      socket?.close();
    };
  }, [symbol, interval, setCandles]);
}

export type IndicatorParams = { dvVolumeHigh: number; dvVolumeLow: number; dvSpreadWide: number; dvSpreadNarrow: number; dvCloseExtreme: number; dvAveragePeriods: number };
export type IndicatorVisibility = { garch: boolean; hv: boolean; vwaps: boolean; vwapBands: boolean; previousLevels: boolean; volumeAnomalies: boolean; profile: boolean; previousProfile: boolean; monochrome: boolean; reversal: boolean; breakout: boolean; trend: boolean; vwapDeviation: boolean };
type MiniVisibility = ComponentProps<typeof PerpetualMiniChart>["visibility"];
type MiniSignalParams = ComponentProps<typeof PerpetualMiniChart>["signalParams"];

export function TradfiMiniChart({ symbol, interval, instruments, onSymbolChange, indicatorParams, indicatorVisibility, seriesStyleOverride, riskRewardMode = false, riskRewardResetKey = 0, onRiskRewardComplete, embedded = false }: { symbol: string; interval: string; instruments: UnifiedAsset[]; onSymbolChange: (symbol: string) => void; indicatorParams: IndicatorParams; indicatorVisibility: IndicatorVisibility; seriesStyleOverride: "candles" | "line" | null; riskRewardMode?: boolean; riskRewardResetKey?: number; onRiskRewardComplete?: () => void; embedded?: boolean }) {
  const [candles, setCandles] = useState<Candle[]>([]);
  const [indicators, setIndicators] = useState<TradfiIndicators | null>(null);
  const [loading, setLoading] = useState(true);
  const [riskRewardLevels, setRiskRewardLevels] = useState<{ entry: number | null; stop: number | null }>({ entry: null, stop: null });
  useEffect(() => { if (riskRewardResetKey > 0) setRiskRewardLevels({ entry: null, stop: null }); }, [riskRewardResetKey]);
  useEffect(() => {
    let active = true;
    let timer = 0;
    let attempt = 0;
    setLoading(true);
    setCandles([]);
    const refresh = () => getJson<{ candles: Candle[] }>(`/api/tradfi/candles?symbol=${encodeURIComponent(symbol)}&interval=${interval}&limit=300`)
      .then(data => { if (active) { attempt = 0; setCandles(data.candles); setLoading(false); timer = window.setTimeout(refresh, 30_000); } })
      .catch(error => { if (active) { setLoading(false); timer = window.setTimeout(refresh, tradfiRetryDelay(error, attempt++)); } });
    void refresh();
    return () => { active = false; window.clearTimeout(timer); };
  }, [symbol, interval]);
  useTradfiCandleStream(symbol, interval, setCandles);
  useEffect(() => {
    let active = true;
    let timer = 0;
    let attempt = 0;
    const params = new URLSearchParams({
      symbol, interval,
      include_profiles: String(indicatorVisibility.profile || indicatorVisibility.previousProfile),
      dv_volume_high: String(indicatorParams.dvVolumeHigh),
      dv_volume_low: String(indicatorParams.dvVolumeLow),
      dv_spread_wide: String(indicatorParams.dvSpreadWide),
      dv_spread_narrow: String(indicatorParams.dvSpreadNarrow),
      dv_close_extreme: String(indicatorParams.dvCloseExtreme),
      dv_average_periods: String(indicatorParams.dvAveragePeriods),
    });
    const refresh = () => getCachedJson<TradfiIndicators>(`/api/tradfi/indicators?${params}`)
      .then(data => { if (active) { attempt = 0; setIndicators(data); timer = window.setTimeout(refresh, 60_000); } })
      .catch(error => { if (active) timer = window.setTimeout(refresh, tradfiRetryDelay(error, attempt++)); });
    void refresh();
    return () => { active = false; window.clearTimeout(timer); };
  }, [symbol, interval, indicatorParams, indicatorVisibility.profile, indicatorVisibility.previousProfile]);
  const instrument = instruments.find(item => item.symbol === symbol);
  const seriesStyle = seriesStyleOverride ?? (instrument?.category === "rates" ? "line" : "candles");
  const candleTimes = useMemo(() => new Set(candles.map(candle => candle.time)), [candles]);
  const reversalSignals = indicatorVisibility.reversal ? (indicators?.reversal.signals ?? []).filter(signal => signal.qualified && candleTimes.has(signal.time)) : emptySignals;
  const breakoutSignals = indicatorVisibility.breakout ? (indicators?.breakout.signals ?? []).filter(signal => candleTimes.has(signal.time)) : emptySignals;
  const trendAvailable = interval === "5m" && (instrument?.category === "indices" || instrument?.category === "forex" || instrument?.category === "stocks");
  const trendSignals = indicatorVisibility.trend && trendAvailable ? (indicators?.trend.signals ?? []).filter(signal => candleTimes.has(signal.time)) : emptySignals;
  const vwapDeviationSignals = indicatorVisibility.vwapDeviation ? (indicators?.vwapDeviation.signals ?? []).filter(signal => candleTimes.has(signal.time)) : emptySignals;
  const setRiskRewardPoint = (price: number) => {
    if (riskRewardLevels.entry == null) setRiskRewardLevels({ entry: price, stop: null });
    else if (riskRewardLevels.stop == null) { setRiskRewardLevels(current => ({ ...current, stop: price })); onRiskRewardComplete?.(); }
  };
  const setRiskRewardLevel = (level: "entry" | "stop", price: number) => setRiskRewardLevels(current => ({ ...current, [level]: price }));
  return <section className={`tradfi-chart-tile ${embedded ? "crossmarket-inner tradfi-crossmarket-inner" : ""}`}>
    <header className="tradfi-chart-tile-head">
      {embedded ? <span>{instrument?.name ?? symbol} · {interval.toUpperCase()}</span> : <InstrumentSelect value={symbol} instruments={instruments} onChange={onSymbolChange} label="Ativo do gráfico"/>}
      <span>{interval.toUpperCase()} · {isHyperliquidInstrument(instrument?.category) ? "HYPERLIQUID" : "BINGX"}</span>
    </header>
    <div className="tradfi-grid-chartarea">
      {loading ? <div className="loading">Carregando candles…</div> : candles.length ? <MarketChart key={`${symbol}:${interval}:${seriesStyle}`} candles={candles} symbol={symbol} interval={interval} seriesStyle={seriesStyle} zones={indicators?.zones ?? null} showGarch={indicatorVisibility.garch} showHv={indicatorVisibility.hv} showVolumeAnomalies={indicatorVisibility.volumeAnomalies} overlays={indicators?.overlays ?? null} showVwaps={indicatorVisibility.vwaps} showVwapBands={indicatorVisibility.vwapBands} showPreviousLevels={indicatorVisibility.previousLevels} showSessionVolumeProfile={indicatorVisibility.profile} showPreviousSessionProfile={indicatorVisibility.previousProfile} monochrome={indicatorVisibility.monochrome} signals={reversalSignals} breakoutSignals={breakoutSignals} trendSignals={trendSignals} vwapDeviationSignals={vwapDeviationSignals} riskRewardMode={riskRewardMode} riskRewardLevels={riskRewardLevels} onRiskRewardPoint={setRiskRewardPoint} onRiskRewardLevelChange={setRiskRewardLevel}/> : <div className="chartfallback">Candles indisponíveis para este ativo/período.</div>}
    </div>
  </section>;
}

export function CrossMarketMiniChart({ symbol, onSymbolChange, assetCatalog, quote, snapshot, visibility, signalParams, indicatorParams, indicatorVisibility, seriesStyle, interval, riskRewardMode, riskRewardResetKey, onRiskRewardComplete }: {
  symbol: string; onSymbolChange: (symbol: string) => void; assetCatalog: UnifiedAsset[]; quote?: UnifiedQuote; snapshot?: MarketSnapshot;
  visibility: MiniVisibility; signalParams: MiniSignalParams; indicatorParams: IndicatorParams; indicatorVisibility: IndicatorVisibility;
  seriesStyle: "candles" | "line" | null; interval: string; riskRewardMode: boolean; riskRewardResetKey: number; onRiskRewardComplete: () => void;
}) {
  const selected = assetCatalog.find(asset => asset.symbol === symbol);
  const isCrypto = selected?.category === "crypto";
  return <section className="panel unified-cross-chart">
    <header className="unified-cross-chart-head">
      <select value={symbol} onChange={event => onSymbolChange(event.target.value)} aria-label="Ativo do gráfico auxiliar">
        {ASSET_CATEGORY_ORDER.map(category => {
          const options = assetCatalog.filter(asset => asset.category === category).slice().sort((a, b) => a.name.localeCompare(b.name, "pt-BR"));
          return options.length ? <optgroup key={category} label={ASSET_CATEGORY_LABELS[category]}>{options.map(asset => <option key={asset.symbol} value={asset.symbol}>{asset.name} · {asset.symbol}</option>)}</optgroup> : null;
        })}
      </select>
      <span className="unified-cross-chart-quote">{quote?.price != null ? quote.price.toLocaleString("en-US", { maximumFractionDigits: 5 }) : snapshot?.price != null ? snapshot.price.toLocaleString("en-US", { maximumFractionDigits: 5 }) : "—"}</span>
    </header>
    <div className="unified-cross-chart-body">
      {isCrypto
        ? <PerpetualMiniChart key={`perp:${symbol}`} symbol={symbol} onSymbolChange={onSymbolChange} snapshot={snapshot} visibility={visibility} signalParams={signalParams} seriesStyle={seriesStyle ?? "candles"} interval={interval} riskRewardMode={riskRewardMode} riskRewardResetKey={riskRewardResetKey} onRiskRewardComplete={onRiskRewardComplete} embedded/>
        : <TradfiMiniChart key={`tradfi:${symbol}`} symbol={symbol} interval={interval} instruments={assetCatalog} onSymbolChange={onSymbolChange} indicatorParams={indicatorParams} indicatorVisibility={indicatorVisibility} seriesStyleOverride={seriesStyle} riskRewardMode={riskRewardMode} riskRewardResetKey={riskRewardResetKey} onRiskRewardComplete={onRiskRewardComplete} embedded/>}
    </div>
  </section>;
}

export default function TradfiTerminal({ embedded = false, initialCategory = "indices", primarySymbol, assetCatalog = [], onPrimarySymbolChange, onQuoteUpdate, quotes = {} }: { embedded?: boolean; initialCategory?: Instrument["category"]; primarySymbol?: string; assetCatalog?: UnifiedAsset[]; onPrimarySymbolChange?: (symbol: string) => void; onQuoteUpdate?: (quotes: Record<string, UnifiedQuote>) => void; quotes?: Record<string, UnifiedQuote> }) {
  const { interval, setInterval, seriesStyle: mainChartStyleOverride, setSeriesStyle, visibility, setVisibility, riskRewardMode, setRiskRewardMode, riskRewardResetKey, setRiskRewardResetKey } = useChartControls();
  const toggleVisibility = (key: keyof ChartVisibility) => setVisibility(current => ({ ...current, [key]: !current[key] }));
  const showGarch = visibility.garch;
  const showHv = visibility.hv;
  const showVwaps = visibility.anchoredVwaps;
  const showVwapBands = visibility.vwapBands;
  const showPreviousLevels = visibility.previousLevels;
  const showSessionVolumeProfile = visibility.profile;
  const showPreviousSessionProfile = visibility.previousProfile;
  const showVolumeAnomalies = visibility.volume;
  const showReversal = visibility.reversal;
  const showBreakout = visibility.breakout;
  const showTrend = visibility.trend;
  const showVwapDeviation = visibility.dv;
  const monochrome = visibility.monochrome;
  const initialCategoryRef = useRef(initialCategory);
  const [instruments, setInstruments] = useState<Instrument[]>([]);
  const [watchQuotes, setWatchQuotes] = useState<Record<string, WatchQuote>>({});
  const [category, setCategory] = useState<Instrument["category"]>(initialCategory);
  const [symbol, setSymbol] = useState("NCSISP5002USD-USDT");
  const [secondarySymbols, setSecondarySymbols] = useState<string[]>([]);
  const [chartLayout, setChartLayout] = useState<TradfiChartLayout>("six");
  const [chartPrefsLoaded, setChartPrefsLoaded] = useState(false);
  const [watchlistCollapsed, setWatchlistCollapsed] = useState(false);
  const [watchlistPrefsLoaded, setWatchlistPrefsLoaded] = useState(false);
  const [search, setSearch] = useState("");
  const [candles, setCandles] = useState<Candle[]>([]);
  const [indicators, setIndicators] = useState<TradfiIndicators | null>(null);
  const [indicatorError, setIndicatorError] = useState("");
  const [dvVolumeHigh, setDvVolumeHigh] = useState(1.8);
  const [dvVolumeLow, setDvVolumeLow] = useState(0.7);
  const [dvSpreadWide, setDvSpreadWide] = useState(1.5);
  const [dvSpreadNarrow, setDvSpreadNarrow] = useState(0.7);
  const [dvCloseExtreme, setDvCloseExtreme] = useState(0.7);
  const [dvAveragePeriods, setDvAveragePeriods] = useState(20);
  const [snapshot, setSnapshot] = useState<TradfiMarket | null>(null);
  const [riskRewardLevels, setRiskRewardLevels] = useState<{ entry: number | null; stop: number | null }>({ entry: null, stop: null });
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (primarySymbol) {
      const item = assetCatalog.find(asset => asset.symbol === primarySymbol);
      if (item?.market === "tradfi") { setCategory(item.category as Instrument["category"]); setSymbol(primarySymbol); }
    }
  }, [primarySymbol, assetCatalog]);

  useEffect(() => {
    try { setWatchlistCollapsed(localStorage.getItem(watchlistPreferenceKey) === "true"); } catch { /* Storage may be disabled by the browser. */ }
    setWatchlistPrefsLoaded(true);
  }, []);

  useEffect(() => {
    if (!watchlistPrefsLoaded) return;
    try { localStorage.setItem(watchlistPreferenceKey, String(watchlistCollapsed)); } catch { /* Storage may be disabled by the browser. */ }
  }, [watchlistCollapsed, watchlistPrefsLoaded]);

  useEffect(() => {
    let active = true;
    getJson<{ instruments: Instrument[] }>("/api/tradfi/contracts").then(data => {
      if (!active) return;
      setInstruments(data.instruments);
      let saved: { symbol?: string; secondarySymbols?: string[]; chartLayout?: TradfiChartLayout } = {};
      try { saved = JSON.parse(localStorage.getItem(chartPreferenceKey) ?? "{}"); } catch { /* Ignore invalid saved chart preferences. */ }
      const available = new Set(data.instruments.map(item => item.symbol));
      const savedPrimary = data.instruments.find(item => item.symbol === saved.symbol && item.category === initialCategoryRef.current)?.symbol;
      const primary = savedPrimary ?? data.instruments.find(item => item.category === initialCategoryRef.current)?.symbol ?? (available.has(defaultChartSymbols[0]) ? defaultChartSymbols[0] : data.instruments.find(item => item.category === "indices")?.symbol);
      const savedSecondary = Array.isArray(saved.secondarySymbols) ? saved.secondarySymbols.filter((item): item is string => typeof item === "string" && available.has(item)) : [];
      const savedUnique = savedSecondary.filter(item => item !== primary);
      const secondary = [...savedUnique];
      for (const fallback of defaultChartSymbols.slice(1)) {
        if (secondary.length >= 5) break;
        if (available.has(fallback) && fallback !== primary && !secondary.includes(fallback)) secondary.push(fallback);
      }
      if (primary) setSymbol(primary);
      if (saved.chartLayout && ["standard", "dual", "single", "four", "six"].includes(saved.chartLayout)) setChartLayout(saved.chartLayout);
      setSecondarySymbols(secondary.slice(0, 5));
      setChartPrefsLoaded(true);
    }).catch(() => { if (active) setError("Não foi possível carregar o catálogo de instrumentos."); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    setCategory(initialCategory);
    const first = instruments.find(item => item.category === initialCategory);
    let preferredSymbol: string | undefined;
    try {
      const saved = JSON.parse(localStorage.getItem(chartPreferenceKey) ?? "{}") as { symbol?: string };
      preferredSymbol = instruments.find(item => item.symbol === saved.symbol && item.category === initialCategory)?.symbol;
    } catch { /* Ignore invalid saved chart preferences. */ }
    const parentSymbol = instruments.find(item => item.symbol === primarySymbol && item.category === initialCategory)?.symbol;
    const nextSymbol = parentSymbol ?? preferredSymbol ?? first?.symbol;
    if (nextSymbol) setSymbol(nextSymbol);
  }, [initialCategory, instruments, primarySymbol]);

  useEffect(() => {
    if (onQuoteUpdate) onQuoteUpdate(Object.fromEntries(Object.entries(watchQuotes).map(([key, value]) => [key, { price: value.price, changePercent: value.changePercent }])));
  }, [watchQuotes, onQuoteUpdate]);

  useEffect(() => {
    if (!chartPrefsLoaded || !symbol) return;
    try { localStorage.setItem(chartPreferenceKey, JSON.stringify({ symbol, secondarySymbols, chartLayout })); } catch { /* Storage may be disabled by the browser. */ }
  }, [chartPrefsLoaded, symbol, secondarySymbols, chartLayout]);

  useEffect(() => {
    setSecondarySymbols(current => {
      const selectedSymbols = new Set([symbol]);
      return Array.from({ length: 5 }, (_, index) => {
        const availableAssets = assetCatalog.length ? assetCatalog : instruments;
        const categoryAssets = availableAssets.filter(item => item.category === category);
        const candidatePool = [...categoryAssets, ...availableAssets.filter(item => item.category !== category)];
        const existing = candidatePool.find(item => item.symbol === current[index] && !selectedSymbols.has(item.symbol));
        const candidate = existing ?? candidatePool.find(item => !selectedSymbols.has(item.symbol));
        if (candidate) selectedSymbols.add(candidate.symbol);
        return candidate?.symbol ?? "";
      });
    });
  }, [assetCatalog, category, instruments, symbol]);

  useEffect(() => {
    let active = true;
    let timer = 0;
    let attempt = 0;
    setLoading(true);
    setError("");
    setCandles([]);
    const refresh = () => getJson<{ candles: Candle[] }>(`/api/tradfi/candles?symbol=${encodeURIComponent(symbol)}&interval=${interval}&limit=300`)
      .then(data => { if (active) { attempt = 0; setCandles(data.candles); setLoading(false); setError(""); timer = window.setTimeout(refresh, 30_000); } })
      .catch(error => { if (active) { setLoading(false); setError("Sincronizando histórico do ativo…"); timer = window.setTimeout(refresh, tradfiRetryDelay(error, attempt++)); } });
    void refresh();
    return () => { active = false; window.clearTimeout(timer); };
  }, [symbol, interval]);
  useTradfiCandleStream(symbol, interval, setCandles);

  useEffect(() => {
    let active = true;
    let timer = 0;
    let attempt = 0;
    const params = new URLSearchParams({ symbol, interval, include_profiles: String(showSessionVolumeProfile || showPreviousSessionProfile), dv_volume_high: String(dvVolumeHigh), dv_volume_low: String(dvVolumeLow), dv_spread_wide: String(dvSpreadWide), dv_spread_narrow: String(dvSpreadNarrow), dv_close_extreme: String(dvCloseExtreme), dv_average_periods: String(dvAveragePeriods) });
    const refresh = () => getCachedJson<TradfiIndicators>(`/api/tradfi/indicators?${params}`)
      .then(data => { if (active) { attempt = 0; setIndicators(data); setIndicatorError(""); timer = window.setTimeout(refresh, 60_000); } })
      .catch(error => { if (active) { setIndicatorError("Sincronizando indicadores do ativo…"); timer = window.setTimeout(refresh, tradfiRetryDelay(error, attempt++)); } });
    void refresh();
    return () => { active = false; window.clearTimeout(timer); };
  }, [symbol, interval, dvVolumeHigh, dvVolumeLow, dvSpreadWide, dvSpreadNarrow, dvCloseExtreme, dvAveragePeriods, showSessionVolumeProfile, showPreviousSessionProfile]);

  useEffect(() => {
    let active = true;
    const refresh = () => getJson<TradfiMarket>(`/api/tradfi/market?symbol=${encodeURIComponent(symbol)}`)
      .then(data => { if (active) { setSnapshot(data); setError(""); } })
      .catch(() => { if (active) setError("Feed temporariamente indisponível para este contrato."); });
    refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => { active = false; window.clearInterval(timer); };
  }, [symbol]);

  useEffect(() => {
    let active = true;
    let socket: WebSocket | null = null;
    let reconnectTimer = 0;
    let pollTimer = 0;
    let retryDelay = 1000;
    let refreshToken = false;
    const refresh = () => getJson<{ quotes: WatchQuote[] }>(`/api/tradfi/watchlist?category=${category}`)
      .then(data => { if (active) setWatchQuotes(current => ({ ...current, ...Object.fromEntries(data.quotes.map(quote => [quote.symbol, quote])) })); })
      .catch(() => undefined);
    const startFallbackPolling = () => {
      if (!pollTimer) {
        void refresh();
        pollTimer = window.setInterval(refresh, 15_000);
      }
    };
    const connect = async () => {
      try {
        const token = await getMarketWsToken(refreshToken);
        refreshToken = false;
        if (!active) return;
        const url = new URL("/ws/tradfi/watchlist", getMarketWsBase());
        url.searchParams.set("category", category);
        socket = new WebSocket(url, ["nexus-market-v1", token]);
        socket.onopen = () => {
          retryDelay = 1000;
          if (pollTimer) window.clearInterval(pollTimer);
          pollTimer = 0;
          void refresh();
        };
        socket.onmessage = event => {
          try {
            const message = JSON.parse(event.data) as { type?: string; data?: WatchQuote };
            if (message.type === "quote" && message.data?.symbol && active) {
              setWatchQuotes(current => ({ ...current, [message.data!.symbol]: message.data! }));
            }
          } catch { /* Ignore malformed or non-quote feed messages. */ }
        };
        socket.onclose = event => {
          if (!active) return;
          refreshToken = event.code === 4401;
          startFallbackPolling();
          reconnectTimer = window.setTimeout(connect, retryDelay);
          retryDelay = Math.min(retryDelay * 2, 30_000);
        };
        socket.onerror = () => socket?.close();
      } catch {
        if (!active) return;
        startFallbackPolling();
        reconnectTimer = window.setTimeout(connect, retryDelay);
        retryDelay = Math.min(retryDelay * 2, 30_000);
      }
    };
    void refresh();
    void connect();
    return () => {
      active = false;
      window.clearTimeout(reconnectTimer);
      window.clearInterval(pollTimer);
      socket?.close();
    };
  }, [category]);

  const visible = useMemo(() => {
    const matching = instruments.filter(item => item.category === category && `${item.name} ${item.symbol}`.toLowerCase().includes(search.toLowerCase()));
    if (category === "stocks") matching.sort((a, b) => (watchQuotes[b.symbol]?.quoteVolume24h ?? b.quoteVolume24h ?? 0) - (watchQuotes[a.symbol]?.quoteVolume24h ?? a.quoteVolume24h ?? 0));
    return matching;
  }, [instruments, category, search, watchQuotes]);
  const selected = instruments.find(item => item.symbol === symbol);
  const mainChartStyle = mainChartStyleOverride ?? (selected?.category === "rates" ? "line" : "candles");
  const chartVwapDeviationSignals = useMemo(() => {
    const candleTimes = new Set(candles.map(candle => candle.time));
    return showVwapDeviation ? (indicators?.vwapDeviation.signals ?? []).filter(signal => candleTimes.has(signal.time)) : [];
  }, [candles, indicators, showVwapDeviation]);
  const chartTrendSignals = useMemo(() => {
  const supported = interval === "5m" && (selected?.category === "indices" || selected?.category === "forex" || selected?.category === "stocks");
    if (!showTrend || !supported) return [];
    const candleTimes = new Set(candles.map(candle => candle.time));
    return (indicators?.trend.signals ?? []).filter(signal => candleTimes.has(signal.time));
  }, [candles, indicators, interval, selected?.category, showTrend]);
  const trendAvailable = interval === "5m" && (selected?.category === "indices" || selected?.category === "forex" || selected?.category === "stocks");
  const indicatorParams = useMemo(() => ({ dvVolumeHigh, dvVolumeLow, dvSpreadWide, dvSpreadNarrow, dvCloseExtreme, dvAveragePeriods }), [dvVolumeHigh, dvVolumeLow, dvSpreadWide, dvSpreadNarrow, dvCloseExtreme, dvAveragePeriods]);
  const indicatorVisibility = useMemo(() => ({ garch: showGarch, hv: showHv, vwaps: showVwaps, vwapBands: showVwapBands, previousLevels: showPreviousLevels, volumeAnomalies: showVolumeAnomalies, profile: showSessionVolumeProfile, previousProfile: showPreviousSessionProfile, monochrome, reversal: showReversal, breakout: showBreakout, trend: showTrend, vwapDeviation: showVwapDeviation }), [showGarch, showHv, showVwaps, showVwapBands, showPreviousLevels, showVolumeAnomalies, showSessionVolumeProfile, showPreviousSessionProfile, monochrome, showReversal, showBreakout, showTrend, showVwapDeviation]);
  const placeRiskRewardPoint = (price: number) => {
    if (riskRewardLevels.entry == null) setRiskRewardLevels({ entry: price, stop: null });
    else if (riskRewardLevels.stop == null) { setRiskRewardLevels(current => ({ ...current, stop: price })); setRiskRewardMode(false); }
  };
  const changeRiskRewardLevel = (level: "entry" | "stop", price: number) => setRiskRewardLevels(current => ({ ...current, [level]: price }));
  const toggleRiskReward = () => {
    const next = !riskRewardMode;
    setRiskRewardLevels({ entry: null, stop: null });
    setRiskRewardResetKey(value => value + 1);
    setRiskRewardMode(next);
  };
  const clearRiskReward = () => {
    setRiskRewardLevels({ entry: null, stop: null });
    setRiskRewardResetKey(value => value + 1);
    setRiskRewardMode(false);
  };

  return <main className={`shell ${embedded ? "unified-child" : ""}`}>
    <header className="topbar">
      <Link href="/" className="tradfi-back" aria-label="Voltar ao Terminal Spot"><ArrowLeft size={15}/></Link>
      <div className="brand"><div className="logo">N</div><div><strong>NEXUS</strong><small>MARKET INTELLIGENCE</small></div></div>
      <nav className="nav"><Link href="/">Cripto Spot</Link><a className="active" aria-current="page" href="/tradfi">Índices & Forex</a><Link href="/macro">Macro Quant</Link></nav>
      <div className="topright"><div className="live"><span className={`dot ${snapshot ? "" : "tradfi-offline"}`}/>{snapshot ? `${isHyperliquidInstrument(selected?.category) ? "HYPERLIQUID HIP-3" : "BINGX PERP"} · AO VIVO` : "CONECTANDO FEED"}</div></div>
    </header>
    <div className="wrap tradfi-wrap">
      <div className="heading"><div><div className="eyebrow">BINGX + HYPERLIQUID · MERCADOS TRADFI</div><h1>Índices, Forex, Commodities & Stocks</h1></div><div className="headmeta"><span className="badge">PERPÉTUOS MARGEM USDT</span><span className="badge">CONTRATOS PÚBLICOS</span></div></div>
      <div className={`tradfi-layout ${watchlistCollapsed ? "watchlist-collapsed" : ""}`}>
        <aside className={`panel tradfi-sidebar ${watchlistCollapsed ? "collapsed" : ""}`}>
          <div className="tradfi-sidebar-head"><strong>WATCHLIST</strong><button className="tradfi-watchlist-toggle" type="button" aria-label={watchlistCollapsed ? "Expandir watchlist" : "Minimizar watchlist"} title={watchlistCollapsed ? "Expandir watchlist" : "Minimizar watchlist"} aria-expanded={!watchlistCollapsed} onClick={() => setWatchlistCollapsed(value => !value)}>{watchlistCollapsed ? <ChevronRight size={15}/> : <ChevronLeft size={15}/>}</button></div>
      <div className="tradfi-tabs tradfi-tabs-five"><button className={category === "indices" ? "selected" : ""} onClick={() => setCategory("indices")}>ÍNDICES <b>{instruments.filter(item => item.category === "indices").length}</b></button><button className={category === "forex" ? "selected" : ""} onClick={() => setCategory("forex")}>FOREX <b>{instruments.filter(item => item.category === "forex").length}</b></button><button className={category === "commodities" ? "selected" : ""} onClick={() => setCategory("commodities")}>COMMOD. <b>{instruments.filter(item => item.category === "commodities").length}</b></button><button className={category === "stocks" ? "selected" : ""} onClick={() => { setCategory("stocks"); const first = instruments.find(item => item.category === "stocks"); if (first) setSymbol(first.symbol); }}>STOCKS <b>{instruments.filter(item => item.category === "stocks").length}</b></button><button className={category === "rates" ? "selected" : ""} onClick={() => { setCategory("rates"); const first = instruments.find(item => item.category === "rates"); if (first) setSymbol(first.symbol); }}>JUROS <b>{instruments.filter(item => item.category === "rates").length}</b></button></div>
          <label className="tradfi-search"><Search size={14}/><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Buscar instrumento"/></label>
          <div className="tradfi-list">{visible.map(item => { const quote = watchQuotes[item.symbol]; const change = quote?.changePercent; return <button key={item.symbol} className={`tradfi-instrument ${symbol === item.symbol ? "selected" : ""}`} onClick={() => setSymbol(item.symbol)}><span className="tradfi-instrument-name"><strong>{item.name}</strong><small>{item.symbol}</small></span><span className="tradfi-instrument-quote"><strong className="mono">{quote?.price != null ? fmtPrice(quote.price, item.pricePrecision ?? 2) : "—"}</strong><small className={`mono ${change == null ? "" : change >= 0 ? "pos" : "neg"}`}>{change != null ? `${change >= 0 ? "+" : ""}${change.toFixed(2)}%` : "calculando"}</small></span></button>; })}{visible.length === 0 && <div className="loading">Nenhum instrumento listado.</div>}</div>
          <div className="tradfi-source-note">{category === "stocks" ? "Ações perpétuas HIP-3 · variação de 24h conforme prevDayPx da Hyperliquid." : category === "rates" ? "Treasuries 10Y e 30Y · contratos do DEX Paragon na Hyperliquid." : "Cotação atual · variação contra o último fechamento diário da BingX (UTC)."}</div>
        </aside>
        <section className="tradfi-main">
          <div className="panel tradfi-chart-panel">
            <div className="tradfi-assetbar"><div><div className="eyebrow">{isHyperliquidInstrument(selected?.category) ? `HYPERLIQUID HIP-3 · DEX ${selected?.category === "rates" ? "PARAGON" : "XYZ"}` : "BINGX · USDT-M PERPETUAL"}</div><h2>{selected?.name ?? symbol}</h2><small>{symbol} · {selected?.category === "forex" ? "PAR CAMBIAL" : selected?.category === "commodities" ? "COMMODITY" : selected?.category === "stocks" ? "AÇÃO PERPÉTUA" : selected?.category === "rates" ? "TREASURY · YIELD" : "ÍNDICE"}</small></div><div className="tradfi-last"><strong>{snapshot ? fmtPrice(snapshot.ticker.price, selected?.pricePrecision ?? 2) : "—"}</strong><span className={(snapshot?.ticker.change24h ?? 0) >= 0 ? "pos" : "neg"}>{snapshot ? `${snapshot.ticker.change24h >= 0 ? "+" : ""}${snapshot.ticker.change24h.toFixed(2)}%` : "—"}</span></div></div>
            <div className="charttools"><span className="subtle">PERÍODO</span>{intervals.map(value => <button key={value} className={interval === value ? "active" : ""} onClick={() => setInterval(value)}>{value.toUpperCase()}</button>)}<button className={`volume-toggle ${mainChartStyle === "candles" ? "active" : ""}`} aria-pressed={mainChartStyle === "candles"} onClick={() => setSeriesStyle("candles")}>CANDLE</button><button className={`volume-toggle ${mainChartStyle === "line" ? "active" : ""}`} aria-pressed={mainChartStyle === "line"} onClick={() => setSeriesStyle("line")}>LINHA</button><span className="tradfi-chart-source">{isHyperliquidInstrument(selected?.category) ? "HYPERLIQUID" : "BINGX"} · {fmtTime(snapshot?.receivedAt)}</span></div>
            <div className="charttools tradfi-indicator-tools" aria-label="Indicadores do gráfico">
              <button className={`volume-toggle ${showGarch ? "active" : ""}`} onClick={() => toggleVisibility("garch")}>GARCH</button>
              <button className={`volume-toggle ${showHv ? "active" : ""}`} onClick={() => toggleVisibility("hv")}>HV252</button>
              <button className={`volume-toggle ${showVwaps ? "active" : ""}`} onClick={() => toggleVisibility("anchoredVwaps")}>VWAP D/S/M</button><button className={`volume-toggle ${showVwapBands ? "active" : ""}`} aria-pressed={showVwapBands} title="Bandas de desvio padrão da VWAP diária da sessão" onClick={() => toggleVisibility("vwapBands")}>VWAP BANDS</button>
              <button className={`volume-toggle ${showPreviousLevels ? "active" : ""}`} onClick={() => toggleVisibility("previousLevels")}>H/L anteriores</button>
               <button className={`volume-toggle ${showSessionVolumeProfile ? "active" : ""}`} aria-pressed={showSessionVolumeProfile} title="Volume Profile da sessão local · Value Area, VAL, VAH e HVNs" onClick={() => toggleVisibility("profile")}>VP</button><button className={`volume-toggle ${showPreviousSessionProfile ? "active" : ""}`} aria-pressed={showPreviousSessionProfile} title="Projeta VAL, POC e VAH do perfil da sessão anterior" onClick={() => toggleVisibility("previousProfile")}>VP ZONES</button>
              <button className={`volume-toggle ${showVolumeAnomalies ? "active" : ""}`} onClick={() => toggleVisibility("volume")}>Vol. alto</button>
              <button className={`volume-toggle ${showReversal ? "active" : ""}`} onClick={() => toggleVisibility("reversal")}>Reversão</button>
              <button className={`volume-toggle ${showBreakout ? "active" : ""}`} onClick={() => toggleVisibility("breakout")}>Rompimento</button>
              <button className={`volume-toggle ${showVwapDeviation ? "active" : ""}`} onClick={() => toggleVisibility("dv")}>DV</button>
              <button className={`volume-toggle ${showTrend && trendAvailable ? "active" : ""}`} onClick={() => toggleVisibility("trend")} disabled={!trendAvailable} title={trendAvailable ? "Sinais TREND calculados em candles fechados de 5 minutos" : "TREND disponível em 5 minutos"}>TREND</button>
              <button className={`volume-toggle ${monochrome ? "active" : ""}`} aria-pressed={monochrome} title="Alterna os overlays para tons monocromáticos em todos os gráficos" onClick={() => toggleVisibility("monochrome")}>MONO</button>
              <button className={`volume-toggle ${riskRewardMode ? "active" : ""}`} aria-pressed={riskRewardMode} title="Ative e marque entrada e stop em qualquer gráfico" onClick={toggleRiskReward}>R:R</button>
              <button className="volume-toggle" title="Limpa as marcações R:R de todos os gráficos" onClick={clearRiskReward}>LIMPAR R:R</button>
              <span className="tradfi-chart-source">{indicators?.zones.status === "ready" ? `σ diário · ${indicators.zones.observations ?? 0} retornos` : "Aguardando histórico diário"}</span>
            </div>
            <div className="chart-preset-toolbar tradfi-layout-toolbar" role="group" aria-label="Layouts de gráficos">
              <span className="subtle">LAYOUT</span>
              {chartLayouts.map(([layout, label]) => <button key={layout} type="button" className={`chart-preset-button ${chartLayout === layout ? "active" : ""}`} title={label} aria-label={`Layout: ${label}`} aria-pressed={chartLayout === layout} onClick={() => setChartLayout(layout)}><span className={`chart-layout-icon layout-icon-${layout}`} aria-hidden="true">{Array.from({ length: layout === "standard" ? 3 : layout === "dual" ? 2 : layout === "single" ? 1 : layout === "four" ? 4 : 6 }, (_, index) => <i key={index}/>)}</span></button>)}
            </div>
            <div className="tradfi-level-legend" aria-label="Legenda das máximas e mínimas anteriores">
              <span><i style={{ background: "linear-gradient(90deg,#e5ef4a 50%,#55c9f0 50%)" }}/>D−1 H/L</span>
              <span><i style={{ background: "linear-gradient(90deg,#ff9238 50%,#1de0c6 50%)" }}/>S−1 H/L</span>
              <span><i style={{ background: "linear-gradient(90deg,#f05ccc 50%,#b9e64f 50%)" }}/>M−1 H/L</span>
            </div>
            <div className={`tradfi-chart-grid preset-${chartLayout}`}>
              <section className="tradfi-chart-tile tradfi-primary-tile"><header className="tradfi-chart-tile-head"><InstrumentSelect value={symbol} instruments={assetCatalog.length ? assetCatalog : instruments.map(item => ({ ...item, market: "tradfi" as const }))} onChange={next => { setSymbol(next); onPrimarySymbolChange?.(next); }} label="Ativo do gráfico principal"/><span>{interval.toUpperCase()} · {isHyperliquidInstrument(selected?.category) ? "HYPERLIQUID" : "BINGX"} · PRINCIPAL</span></header><div className="tradfi-grid-chartarea">{loading ? <div className="loading">Carregando candles…</div> : candles.length ? <MarketChart key={`${symbol}:${interval}:${mainChartStyle}`} candles={candles} symbol={symbol} interval={interval} seriesStyle={mainChartStyle} zones={indicators?.zones ?? null} showGarch={showGarch} showHv={showHv} showVolumeAnomalies={showVolumeAnomalies} overlays={indicators?.overlays ?? null} showVwaps={showVwaps} showVwapBands={showVwapBands} showPreviousLevels={showPreviousLevels} showSessionVolumeProfile={showSessionVolumeProfile} showPreviousSessionProfile={showPreviousSessionProfile} monochrome={monochrome} riskRewardMode={riskRewardMode} riskRewardLevels={riskRewardLevels} onRiskRewardPoint={placeRiskRewardPoint} onRiskRewardLevelChange={changeRiskRewardLevel} signals={showReversal ? indicators?.reversal.signals ?? emptySignals : emptySignals} breakoutSignals={showBreakout ? indicators?.breakout.signals ?? emptySignals : emptySignals} trendSignals={chartTrendSignals} vwapDeviationSignals={chartVwapDeviationSignals}/> : <div className="chartfallback">Sem candles para a sessão atual.</div>}</div></section>
              {secondarySymbols.slice(0, chartLayout === "dual" ? 1 : chartLayout === "six" ? 5 : chartLayout === "four" ? 3 : chartLayout === "standard" ? 2 : 0).map((secondarySymbol, index) => secondarySymbol ? <CrossMarketMiniChart key={index} symbol={secondarySymbol} onSymbolChange={next => setSecondarySymbols(current => { const duplicate = current.findIndex((value, itemIndex) => itemIndex !== index && value === next); if (duplicate >= 0) { const copy = [...current]; copy[index] = next; copy[duplicate] = current[index]; return copy; } return current.map((value, itemIndex) => itemIndex === index ? next : value); })} assetCatalog={assetCatalog} quote={quotes[secondarySymbol]} visibility={{ garch: showGarch, hv: showHv, volume: showVolumeAnomalies, vwaps: showVwaps, vwapBands: showVwapBands, previous: showPreviousLevels, previousProfile: showPreviousSessionProfile, profile: showSessionVolumeProfile, monochrome, reversal: showReversal, breakout: showBreakout, trend: showTrend, dv: showVwapDeviation }} signalParams={{ minSigma: 1, touchTolerancePct: 0.1, minReversalScore: 50, cooldownCandles: 10, buyEnabled: true, sellEnabled: true, garchSignalEnabled: true, hvSignalEnabled: true, volumeFilterEnabled: true, breakoutPercentile: 10, breakoutVolumeMultiple: 2, breakoutAtrMultiple: 0.15, breakoutBuyEnabled: true, breakoutSellEnabled: true, dvVolumeHigh, dvVolumeLow, dvSpreadWide, dvSpreadNarrow, dvCloseExtreme, dvAveragePeriods }} indicatorParams={indicatorParams} indicatorVisibility={indicatorVisibility} seriesStyle={mainChartStyleOverride} interval={interval} riskRewardMode={riskRewardMode} riskRewardResetKey={riskRewardResetKey} onRiskRewardComplete={() => setRiskRewardMode(false)}/> : null)}
            </div>
            <div className="tradfi-signal-summary">
              <div><span className="tradfi-signal-label">RADAR DE REVERSÃO · MODELO INDEPENDENTE</span><strong className={indicators?.reversal.latest?.direction === "BUY" ? "pos" : indicators?.reversal.latest?.direction === "SELL" ? "neg" : ""}>{indicators?.reversal.latest ? `${indicators.reversal.latest.direction} · ${indicators.reversal.latest.score}/100 · ${indicators.reversal.latest.source} ${indicators.reversal.latest.sigma}σ` : "Sem sinal confirmado recente"}</strong><small>{indicators?.reversal.latest?.pattern ?? "Bandas diárias GARCH/HV252 · mínimo 1σ · candle fechado"}</small></div>
              <div><span className="tradfi-signal-label">ROMPIMENTO APÓS COMPRESSÃO · MODELO INDEPENDENTE</span><strong className={indicators?.breakout.latest?.direction === "BUY" ? "pos" : indicators?.breakout.latest?.direction === "SELL" ? "neg" : ""}>{indicators?.breakout.latest ? `${indicators.breakout.latest.direction} · ${indicators.breakout.latest.volumeRatio.toFixed(2)}× volume mediano · ${indicators.breakout.latest.distanceAtr.toFixed(2)} ATR` : indicators?.breakout.status === "insufficient_history" ? `Histórico insuficiente · ${indicators.breakout.observedCandles ?? 0}/${indicators.breakout.requiredCandles ?? "—"} candles` : "Sem rompimento confirmado recente"}</strong><small>Compressão de volatilidade, fechamento além da faixa e expansão de volume</small></div>
              <div><span className="tradfi-signal-label">VWAP REJECTION · DV 1/2/3</span><strong className={indicators?.vwapDeviation.latest?.direction === "BUY" ? "pos" : indicators?.vwapDeviation.latest?.direction === "SELL" ? "neg" : ""}>{indicators?.vwapDeviation.latest ? `${indicators.vwapDeviation.latest.direction} · DV ${indicators.vwapDeviation.latest.sigma} · ${indicators.vwapDeviation.latest.modelLabels.join(" + ")}` : indicators?.vwapDeviation.status === "unsupported_interval" ? "Disponível em períodos intradiários" : indicators?.vwapDeviation.status === "insufficient_history" ? `Aguardando médias · ${indicators.vwapDeviation.observedCandles ?? 0} candles` : "Sem sinal confirmado recente"}</strong><small>{indicators?.vwapDeviation.latest ? `RVOL ${indicators.vwapDeviation.latest.volumeRatio.toFixed(2)}× · amplitude ${indicators.vwapDeviation.latest.relativeSpread.toFixed(2)}× · CLV ${indicators.vwapDeviation.latest.closeLocation.toFixed(2)}` : "Absorção, upthrust/shakeout e reteste; candles fechados"}</small><div className="tradfi-dv-settings"><label>RVOL alto<input type="number" min="1" max="10" step="0.1" value={dvVolumeHigh} onChange={event => setDvVolumeHigh(Math.min(10, Math.max(1, Number(event.target.value) || 1.8)))} /></label><label>RVOL baixo<input type="number" min="0" max="2" step="0.1" value={dvVolumeLow} onChange={event => setDvVolumeLow(Math.min(2, Math.max(0, Number(event.target.value) || 0.7)))} /></label><label>Range largo<input type="number" min="0.1" max="10" step="0.1" value={dvSpreadWide} onChange={event => setDvSpreadWide(Math.min(10, Math.max(0.1, Number(event.target.value) || 1.5)))} /></label><label>Range estreito<input type="number" min="0" max="2" step="0.1" value={dvSpreadNarrow} onChange={event => setDvSpreadNarrow(Math.min(2, Math.max(0, Number(event.target.value) || 0.7)))} /></label><label>CLV extremo<input type="number" min="0.5" max="1" step="0.05" value={dvCloseExtreme} onChange={event => setDvCloseExtreme(Math.min(1, Math.max(0.5, Number(event.target.value) || 0.7)))} /></label><label>Média<input type="number" min="5" max="100" step="1" value={dvAveragePeriods} onChange={event => setDvAveragePeriods(Math.min(100, Math.max(5, Number(event.target.value) || 20)))} /></label></div></div>
            </div>
            <div className="tradfi-stats"><div><span>MÁX. 24H</span><strong>{snapshot?.ticker.high24h ? fmtPrice(snapshot.ticker.high24h, selected?.pricePrecision ?? 2) : "—"}</strong></div><div><span>MÍN. 24H</span><strong>{snapshot?.ticker.low24h ? fmtPrice(snapshot.ticker.low24h, selected?.pricePrecision ?? 2) : "—"}</strong></div><div><span>VOLUME COTADO · 24H</span><strong>{snapshot ? `$${fmtCompact(snapshot.ticker.quoteVolume24h)}` : "—"}</strong></div><div><span>FONTE / STATUS</span><strong>{snapshot ? isHyperliquidInstrument(selected?.category) ? "HYPERLIQUID AO VIVO" : "BINGX AO VIVO" : "AGUARDANDO"}</strong></div></div>
          </div>
          <div className="tradfi-disclaimer"><Wifi size={12}/> Dados e indicadores calculados com OHLCV público do {isHyperliquidInstrument(selected?.category) ? "perpétuo Hyperliquid HIP-3" : "perpétuo BingX"}. VWAP estimada por preço típico e volume dos candles; não equivale à VWAP de negócios individuais. Candles diários/níveis usam UTC e a sessão do instrumento pode ter pausas. Sinais são determinísticos, independentes do Spot e não enviam ordens.</div>
          {indicatorError && <div className="dataerror">{indicatorError}</div>}
          {error && <div className="dataerror">{error}</div>}
        </section>
      </div>
      <footer className="tradfi-footer"><Link href="/">← Voltar ao Terminal Spot</Link><span>BINGX + HYPERLIQUID PERPÉTUOS · APENAS ANÁLISE</span></footer>
    </div>
  </main>;
}
