"use client";

import Link from "next/link";
import { ChevronLeft, Search } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import Terminal from "@/components/terminal";
import TradfiTerminal from "@/components/tradfi-terminal";
import { ChartControlsProvider } from "@/components/chart-controls";
import { ASSET_CATEGORY_LABELS, ASSET_CATEGORY_ORDER, CRYPTO_INSTRUMENTS, TRADFI_FALLBACK_INSTRUMENTS, type AssetCategory, type UnifiedAsset, type UnifiedQuote } from "@/lib/assets";
import { fmtPrice, getJson } from "@/lib/market";

type WatchlistFilter = "all" | AssetCategory;
const filters: { id: WatchlistFilter; label: string }[] = [{ id: "all", label: "Todos" }, ...ASSET_CATEGORY_ORDER.map(id => ({ id, label: ASSET_CATEGORY_LABELS[id] }))];
const classKey = "nexus-terminal-watchlist-filter-v2";

export default function Home() {
  const [filterClass, setFilterClass] = useState<WatchlistFilter>("all");
  const [selectedSymbol, setSelectedSymbol] = useState("BTCUSDT");
  const [tradfiInstruments, setTradfiInstruments] = useState<UnifiedAsset[]>(TRADFI_FALLBACK_INSTRUMENTS);
  const [quotes, setQuotes] = useState<Record<string, UnifiedQuote>>({});
  const [search, setSearch] = useState("");
  const [watchlistCollapsed, setWatchlistCollapsed] = useState(false);
  const [ready, setReady] = useState(false);
  const [catalogReady, setCatalogReady] = useState(false);

  const assets = useMemo(() => [...CRYPTO_INSTRUMENTS, ...tradfiInstruments], [tradfiInstruments]);
  const selectedAsset = assets.find(asset => asset.symbol === selectedSymbol) ?? CRYPTO_INSTRUMENTS[0];
  const filteredAssets = useMemo(() => {
    const query = search.trim().toLowerCase();
    return assets.filter(asset => (filterClass === "all" || asset.category === filterClass) && (!query || `${asset.name} ${asset.symbol}`.toLowerCase().includes(query)));
  }, [assets, filterClass, search]);

  const mergeQuotes = useCallback((next: Record<string, UnifiedQuote>) => setQuotes(current => ({ ...current, ...next })), []);

  useEffect(() => {
    try {
      const saved = localStorage.getItem(classKey) as WatchlistFilter | null;
      const requested = new URLSearchParams(window.location.search).get("class") as WatchlistFilter | null;
      if (requested && filters.some(item => item.id === requested)) setFilterClass(requested);
      else if (saved && filters.some(item => item.id === saved)) setFilterClass(saved);
    } catch { /* Storage may be disabled by the browser. */ }
    setReady(true);
  }, []);

  useEffect(() => {
    if (!ready) return;
    try { localStorage.setItem(classKey, filterClass); } catch { /* Storage may be disabled by the browser. */ }
  }, [filterClass, ready]);

  useEffect(() => {
    let active = true;
    getJson<{ instruments: Omit<UnifiedAsset, "market">[] }>("/api/tradfi/contracts").then(data => {
      if (!active) return;
      const liveInstruments = data.instruments.map(item => ({ ...item, market: "tradfi" as const }));
      const liveSymbols = new Set(liveInstruments.map(item => item.symbol));
      const instruments = [...TRADFI_FALLBACK_INSTRUMENTS.filter(item => !liveSymbols.has(item.symbol)), ...liveInstruments];
      setTradfiInstruments(instruments);
      const requested = new URLSearchParams(window.location.search).get("class") as AssetCategory | null;
      if (requested && requested !== "crypto") {
        const first = instruments.find(item => item.category === requested);
        if (first) setSelectedSymbol(first.symbol);
      }
      setCatalogReady(true);
    }).catch(() => { if (active) setCatalogReady(true); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    try { setWatchlistCollapsed(localStorage.getItem("nexus-unified-watchlist-collapsed-v1") === "true"); } catch { /* Storage may be disabled by the browser. */ }
  }, []);

  useEffect(() => {
    try { localStorage.setItem("nexus-unified-watchlist-collapsed-v1", String(watchlistCollapsed)); } catch { /* Storage may be disabled by the browser. */ }
  }, [watchlistCollapsed]);

  const selectMainAsset = useCallback((symbol: string) => {
    if (assets.some(asset => asset.symbol === symbol)) setSelectedSymbol(symbol);
  }, [assets]);

  const isCrypto = selectedAsset.category === "crypto";
  const groupedAssets = ASSET_CATEGORY_ORDER.map(category => ({ category, assets: filteredAssets.filter(asset => asset.category === category) })).filter(group => group.assets.length > 0);

  return <main className="shell">
    <header className="topbar">
      <div className="brand"><div className="logo">N</div><div><strong>NEXUS</strong><small>MARKET FLOW TERMINAL</small></div></div>
      <nav className="nav"><Link className="active" aria-current="page" href="/">Terminal</Link><Link href="/macro">Macro Quant</Link><Link href="/signals">Painel de sinais</Link>{isCrypto && <><button onClick={() => document.getElementById("alerts")?.scrollIntoView({ behavior: "smooth" })}>Alertas</button><button onClick={() => document.getElementById("data")?.scrollIntoView({ behavior: "smooth" })}>Dados</button></>}</nav>
      <div className="topright"><span className="exchange">MERCADOS CENTRALIZADOS</span></div>
    </header>
    <div className="unified-terminal-wrap">
      <div className="heading unified-terminal-heading"><div><div className="eyebrow">NEXUS · TERMINAL MULTIMERCADO</div><h1>Terminal de mercado</h1></div><div className="headmeta"><span className="badge">WATCHLIST POR CLASSE</span><span className="badge">HYPERLIQUID · BINGX</span></div></div>
      <div className="unified-classbar panel" role="group" aria-label="Filtrar watchlist por classe">
        <span className="unified-classbar-label">CLASSE</span>
        {filters.map(item => <button key={item.id} type="button" aria-pressed={filterClass === item.id} className={filterClass === item.id ? "active" : ""} onClick={() => setFilterClass(item.id)}>{item.label}</button>)}
      </div>
      <div className={`unified-terminal-workspace ${watchlistCollapsed ? "watchlist-collapsed" : ""}`}>
        <aside className="panel unified-watchlist">
          <div className="panelhead unified-watchlist-head"><span className="paneltitle">Watchlist · Todos</span><span className="badge">{assets.length} ATIVOS</span><button className="watchlist-toggle" type="button" title={watchlistCollapsed ? "Expandir watchlist" : "Minimizar watchlist"} aria-label={watchlistCollapsed ? "Expandir watchlist" : "Minimizar watchlist"} onClick={() => setWatchlistCollapsed(value => !value)}><ChevronLeft size={15}/></button></div>
          {!watchlistCollapsed && <>
            <label className="tradfi-search"><Search size={14}/><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Buscar ativo"/></label>
            <div className="unified-watchlist-list" aria-label="Ativos agrupados por classe">
              {groupedAssets.map(group => <section className="unified-watchlist-group" key={group.category}>
                <h3>{ASSET_CATEGORY_LABELS[group.category]} <small>{group.assets.length}</small></h3>
                {group.assets.map(asset => {
                  const quote = quotes[asset.symbol];
                  return <button key={asset.symbol} className={`tradfi-instrument ${selectedSymbol === asset.symbol ? "selected" : ""}`} onClick={() => selectMainAsset(asset.symbol)}>
                    <span className="tradfi-instrument-name"><strong>{asset.name}</strong><small>{asset.market === "perpetual" ? `${asset.symbol.replace("USDT", "")} · Hyperliquid Perp` : asset.symbol}</small></span>
                    <span className="tradfi-instrument-quote"><strong className="mono">{quote?.price != null ? fmtPrice(quote.price, asset.pricePrecision ?? 2) : "—"}</strong><small className={`mono ${quote?.changePercent == null ? "" : quote.changePercent >= 0 ? "pos" : "neg"}`}>{quote?.changePercent != null ? `${quote.changePercent >= 0 ? "+" : ""}${quote.changePercent.toFixed(2)}%` : asset.category === "rates" ? "YIELD" : asset.market === "perpetual" ? "PERP" : ""}</small></span>
                  </button>;
                })}
              </section>)}
              {!catalogReady && <div className="loading">Carregando catálogo de ativos…</div>}
            </div>
          </>}
        </aside>
        <ChartControlsProvider><div className="unified-terminal-content">
          {isCrypto
            ? <Terminal key="crypto-terminal" embedded primarySymbol={selectedSymbol} assetCatalog={assets} quotes={quotes} onPrimarySymbolChange={selectMainAsset} onQuoteUpdate={mergeQuotes}/>
            : <TradfiTerminal key="tradfi-terminal" embedded initialCategory={selectedAsset.category as Exclude<AssetCategory, "crypto">} primarySymbol={selectedSymbol} assetCatalog={assets} quotes={quotes} onPrimarySymbolChange={selectMainAsset} onQuoteUpdate={mergeQuotes}/>
          }
        </div></ChartControlsProvider>
      </div>
    </div>
  </main>;
}
