import { useMarket } from "../context/MarketContext";
import VenueComparisonCard from "../panels/VenueComparisonCard";

// The cross-venue row: only for an instrument with a mapped pair on the other
// venue (Binance BTCUSDT / XAUUSDT and their cTrader counterparts).
export default function CrossVenue() {
  const { pair } = useMarket();
  if (!pair) return null;
  return (
    <div
      className="content-stretch flex gap-[12px] items-start overflow-clip relative shrink-0 w-full"
      data-name="Cross-venue comparison"
    >
      <VenueComparisonCard />
    </div>
  );
}
