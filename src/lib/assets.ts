export const CRYPTO_ASSETS = [
  "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
  "ADAUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT",
  "LTCUSDT", "BCHUSDT", "SUIUSDT", "TRXUSDT", "NEARUSDT",
  "APTUSDT", "ARBUSDT", "OPUSDT", "INJUSDT", "FILUSDT",
  "UNIUSDT", "ETCUSDT", "ATOMUSDT", "AAVEUSDT", "WIFUSDT",
];

export type TradfiCategory = "indices" | "forex" | "commodities" | "stocks" | "rates";
export type AssetCategory = "crypto" | TradfiCategory;
export type UnifiedAsset = {
  symbol: string;
  name: string;
  category: AssetCategory;
  pricePrecision?: number;
  quoteVolume24h?: number;
  market: "perpetual" | "tradfi";
};
export type UnifiedQuote = { price: number | null; changePercent: number | null };

export const ASSET_CATEGORY_LABELS: Record<AssetCategory, string> = {
  crypto: "Cripto", indices: "Índices", forex: "Forex", commodities: "Commodities", stocks: "Stocks", rates: "Juros",
};
export const ASSET_CATEGORY_ORDER: AssetCategory[] = ["crypto", "indices", "forex", "commodities", "stocks", "rates"];

export const CRYPTO_INSTRUMENTS: UnifiedAsset[] = CRYPTO_ASSETS.map(symbol => ({
  symbol,
  name: symbol.replace("USDT", ""),
  category: "crypto",
  market: "perpetual",
}));

// Keep the main TradFi contracts selectable while the live exchange catalogue
// is waking up or temporarily unavailable. A successful catalogue refresh
// replaces matching entries with the current exchange metadata.
export const TRADFI_FALLBACK_INSTRUMENTS: UnifiedAsset[] = [
  ["NCSISP5002USD-USDT", "S&P 500", "indices"],
  ["NCSINASDAQ1002USD-USDT", "NASDAQ 100", "indices"],
  ["NCSIRUSSELL20002USD-USDT", "Russell 2000", "indices"],
  ["NCSIDOWJONES2USD-USDT", "Dow Jones", "indices"],
  ["NCSIGER2USD-USDT", "GER40 · Alemanha", "indices"],
  ["NCSINIKKEI2252USD-USDT", "Nikkei 225 · Japão", "indices"],
  ["NCSIDXY2USD-USDT", "DXY · Índice do dólar", "indices"],
  ["NCFXEUR2USD-USDT", "EUR/USD", "forex"],
  ["NCFXGBP2USD-USDT", "GBP/USD", "forex"],
  ["NCFXAUD2USD-USDT", "AUD/USD", "forex"],
  ["NCFXNZD2USD-USDT", "NZD/USD", "forex"],
  ["NCFXUSD2JPY-USDT", "USD/JPY", "forex"],
  ["NCFXUSD2CHF-USDT", "USD/CHF", "forex"],
  ["NCFXAUD2JPY-USDT", "AUD/JPY", "forex"],
  ["NCCOGOLD2USD-USDT", "Ouro", "commodities"],
  ["NCCOXAG2USD-USDT", "Prata", "commodities"],
  ["NCCO1OILWTI2USD-USDT", "Petróleo WTI", "commodities"],
  ["NCCO1OILBRENT2USD-USDT", "Petróleo Brent", "commodities"],
  ["NCCO724COPPER2USD-USDT", "Cobre", "commodities"],
].map(([symbol, name, category]) => ({ symbol, name, category: category as AssetCategory, market: "tradfi" as const }));
