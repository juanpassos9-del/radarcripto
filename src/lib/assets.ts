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
