"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import Terminal from "@/components/terminal";
import TradfiTerminal from "@/components/tradfi-terminal";

type AssetClass = "crypto" | "indices" | "forex" | "commodities" | "stocks" | "rates";
const classes: { id: AssetClass; label: string }[] = [
  { id: "crypto", label: "Cripto" },
  { id: "indices", label: "Índices" },
  { id: "forex", label: "Forex" },
  { id: "commodities", label: "Commodities" },
  { id: "stocks", label: "Stocks" },
  { id: "rates", label: "Juros" },
];
const classKey = "nexus-terminal-asset-class-v1";

export default function Home() {
  const [assetClass, setAssetClass] = useState<AssetClass>("crypto");
  const [ready, setReady] = useState(false);

  useEffect(() => {
    try {
      const saved = localStorage.getItem(classKey) as AssetClass | null;
      const requested = new URLSearchParams(window.location.search).get("class") as AssetClass | null;
      if (requested && classes.some(item => item.id === requested)) setAssetClass(requested);
      else if (saved && classes.some(item => item.id === saved)) setAssetClass(saved);
    } catch { /* Storage may be disabled by the browser. */ }
    setReady(true);
  }, []);

  useEffect(() => {
    if (!ready) return;
    try { localStorage.setItem(classKey, assetClass); } catch { /* Storage may be disabled by the browser. */ }
  }, [assetClass, ready]);

  return <main className="shell">
    <header className="topbar">
      <div className="brand"><div className="logo">N</div><div><strong>NEXUS</strong><small>MARKET FLOW TERMINAL</small></div></div>
      <nav className="nav"><Link className="active" aria-current="page" href="/">Terminal</Link><Link href="/macro">Macro Quant</Link><Link href="/signals">Painel de sinais</Link>{assetClass === "crypto" && <><button onClick={() => document.getElementById("alerts")?.scrollIntoView({ behavior: "smooth" })}>Alertas</button><button onClick={() => document.getElementById("data")?.scrollIntoView({ behavior: "smooth" })}>Dados</button></>}</nav>
      <div className="topright"><span className="exchange">MERCADOS CENTRALIZADOS</span></div>
    </header>
    <div className="unified-terminal-wrap">
      <div className="heading unified-terminal-heading"><div><div className="eyebrow">NEXUS · TERMINAL MULTIMERCADO</div><h1>Terminal de mercado</h1></div><div className="headmeta"><span className="badge">WATCHLIST POR CLASSE</span><span className="badge">HYPERLIQUID · BINGX</span></div></div>
      <div className="unified-classbar panel" role="tablist" aria-label="Classe de ativos">
        <span className="unified-classbar-label">CLASSE</span>
        {classes.map(item => <button key={item.id} role="tab" aria-selected={assetClass === item.id} className={assetClass === item.id ? "active" : ""} onClick={() => setAssetClass(item.id)}>{item.label}</button>)}
      </div>
      {assetClass === "crypto" ? <Terminal embedded/> : <TradfiTerminal embedded initialCategory={assetClass}/>}
    </div>
  </main>;
}
