"use client";

import { useMemo, useState } from "react";
import { ArrowDownWideNarrow, ArrowUpWideNarrow, ScanSearch } from "lucide-react";
import { fmtCompact, fmtPrice, type MarketSnapshot } from "@/lib/market";

type Filter = "all" | "positive" | "negative";
type SortKey = "change24h" | "quoteVolume24h";

export default function MarketScanner({ symbols, markets, selectedSymbol, onSelect }: {
  symbols: string[];
  markets: Record<string, MarketSnapshot>;
  selectedSymbol: string;
  onSelect: (symbol: string) => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const [sortKey, setSortKey] = useState<SortKey>("quoteVolume24h");
  const [descending, setDescending] = useState(true);
  const [query, setQuery] = useState("");

  const rows = useMemo(() => {
    const normalized = query.trim().toUpperCase();
    return symbols.map(symbol => ({ symbol, market: markets[symbol] }))
      .filter(row => !normalized || row.symbol.includes(normalized) || row.symbol.replace("USDT", "").includes(normalized))
      .filter(row => filter === "all" || (filter === "positive" && (row.market?.change24h ?? 0) > 0) || (filter === "negative" && (row.market?.change24h ?? 0) < 0))
      .sort((a, b) => {
        const aValue = a.market?.[sortKey];
        const bValue = b.market?.[sortKey];
        if (aValue == null) return bValue == null ? 0 : 1;
        if (bValue == null) return -1;
        return (Number(bValue) - Number(aValue)) * (descending ? 1 : -1);
      });
  }, [symbols, markets, filter, query, sortKey, descending]);

  const breadth = useMemo(() => {
    const observed = symbols.map(symbol => markets[symbol]).filter(item => item?.change24h != null);
    const leaders = [...observed].sort((a, b) => (b.change24h ?? 0) - (a.change24h ?? 0));
    return {
      count: observed.length,
      rising: observed.filter(item => (item.change24h ?? 0) > 0).length,
      falling: observed.filter(item => (item.change24h ?? 0) < 0).length,
      leaders: leaders.slice(0, 2),
      laggards: leaders.slice(-2).reverse(),
    };
  }, [symbols, markets]);

  const selectSort = (key: SortKey) => {
    if (sortKey === key) setDescending(value => !value);
    else { setSortKey(key); setDescending(true); }
  };
  const sortButton = (key: SortKey, label: string) => <button className="scanner-sort" onClick={() => selectSort(key)}>{label}{sortKey === key ? descending ? <ArrowDownWideNarrow size={11}/> : <ArrowUpWideNarrow size={11}/> : null}</button>;

  return <section className="panel scanner-panel" id="scanner">
    <div className="panelhead"><span className="paneltitle">Scanner · {symbols.length} ativos</span><span className="badge">Cotações ao vivo</span></div>
    <div className="scanner-breadth">
      <div><small>AMPLITUDE · 24H</small><strong>{breadth.count ? `${breadth.rising} alta · ${breadth.falling} baixa` : "Aguardando cotações"}</strong><span>{breadth.count}/{symbols.length} ativos observados</span></div>
      <div><small>LÍDERES</small><strong className="pos">{breadth.leaders.length ? breadth.leaders.map(item => `${item.symbol.replace("USDT", "")} ${(item.change24h ?? 0) >= 0 ? "+" : ""}${(item.change24h ?? 0).toFixed(1)}%`).join(" · ") : "—"}</strong><span>Variação 24h</span></div>
      <div><small>MAIORES QUEDAS</small><strong className="neg">{breadth.laggards.length ? breadth.laggards.map(item => `${item.symbol.replace("USDT", "")} ${(item.change24h ?? 0).toFixed(1)}%`).join(" · ") : "—"}</strong><span>Variação 24h</span></div>
    </div>
    <div className="scanner-controls">
      <label className="scanner-search"><ScanSearch size={13}/><input value={query} onChange={event => setQuery(event.target.value)} placeholder="Filtrar ativo" aria-label="Filtrar ativos do scanner"/></label>
      <div className="scanner-filters" aria-label="Filtrar scanner">
        {([ ["all", "Todos"], ["positive", "Em alta"], ["negative", "Em baixa"] ] as [Filter, string][]).map(([key, label]) => <button key={key} className={filter === key ? "active" : ""} onClick={() => setFilter(key)}>{label}</button>)}
      </div>
    </div>
    <div className="scanner-table-wrap">
      <table className="scanner-table">
        <thead><tr><th>Ativo</th><th>Preço</th><th>{sortButton("change24h", "Variação 24h")}</th><th>{sortButton("quoteVolume24h", "Volume 24h · USDT")}</th></tr></thead>
        <tbody>{rows.map(({ symbol, market }) => <tr key={symbol} className={selectedSymbol === symbol ? "selected" : ""} onClick={() => onSelect(symbol)} tabIndex={0} onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelect(symbol); } }}>
          <td><strong>{symbol.replace("USDT", "")}</strong><small> / USDT</small><span className={`scanner-source ${market?.status === "live" ? "live" : ""}`}>{market?.status === "live" ? "LIVE" : market?.status?.toUpperCase() ?? "AGUARDANDO"}</span></td>
          <td className="mono">{fmtPrice(market?.price, market?.price && market.price < 10 ? 4 : 2)}</td>
          <td className={`mono ${(market?.change24h ?? 0) >= 0 ? "pos" : "neg"}`}>{market?.change24h == null ? "—" : `${market.change24h >= 0 ? "+" : ""}${market.change24h.toFixed(2)}%`}</td>
          <td className="mono">{market?.quoteVolume24h == null ? "—" : `$${fmtCompact(market.quoteVolume24h)}`}</td>
        </tr>)}{rows.length === 0 && <tr><td colSpan={4} className="scanner-empty">Nenhum ativo corresponde ao filtro.</td></tr>}</tbody>
      </table>
    </div>
    <div className="disclaimer">Amplitude, líderes e maiores quedas usam as cotações e variações de 24h disponíveis para os ativos listados.</div>
  </section>;
}
