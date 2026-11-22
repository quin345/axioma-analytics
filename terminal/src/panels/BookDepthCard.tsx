import { useCardState } from "../hooks/useCardState";
import ChartCard, { emptyReason } from "./ChartCard";
import { useElementSize } from "../hooks/useElementSize";
import { plotBox } from "../charts/geometry";
import { ACCENT, ACCENT_SELL, GRID, LABEL, MONO, Plot } from "../charts/Axes";
import { useMarket } from "../context/MarketContext";
import { useBook } from "../hooks/useMarketData";
import { BOOK_PLOT, buildBookDepth } from "../lib/chart";
import { fmtPrice, fmtQty, fmtTimeUtc, fmtVolume } from "../lib/format";

// Book depth from the newest two-sided snapshot: cumulative resting size per
// level, bids growing left from the centre, asks growing right, nearest the
// touch on the top row. Real data - the feed's own `bids` / `asks` ladder.
export default function BookDepthCard() {
  const card = useCardState();
  const [plotRef, plotDims] = useElementSize();
  const box = plotBox(BOOK_PLOT, plotDims, card.expanded);
  const { symbolId, live, venue } = useMarket();
  const { data, error } = useBook();
  // Binance sizes are base-asset quantities (0.057 BTC): keep their decimals.
  const fmtSize = venue === "binance" ? fmtQty : fmtVolume;
  const model = buildBookDepth(data, fmtSize, box);
  const hasData = model.rowCount > 0;
  const centerX = (box.left + box.right) / 2;
  const rowH = hasData ? (box.bottom - box.top) / model.rowCount : 0;

  return (
    <ChartCard
      card={card}
      title="Book depth"
      caption={`Cumulative resting size · ${model.rowCount} levels${data && !live ? ` · as of ${fmtTimeUtc(data.timestamp)}` : ""}`}
      headline={`B ${fmtSize(model.bidTotal)} / A ${fmtSize(model.askTotal)}`}
      size="h-[248px] flex-[509_1_0px]"
      plotSize="h-[166px]"
      plotRef={plotRef}
      dataNodeId="2007:7346"
      hasData={hasData}
      emptyReason={emptyReason(symbolId, error, data !== null, "No two-sided book on record.")}
    >
      <Plot box={box} label="Cumulative order book depth">
        <line x1={centerX} x2={centerX} y1={box.top} y2={box.bottom} stroke={GRID} />
        {model.bars.map((b) => (
          <g key={`${b.side}${b.price}`}>
            <rect
              x={b.x}
              y={b.y}
              width={Math.max(0.5, b.width)}
              height={b.height}
              fill={b.side === "bid" ? ACCENT : ACCENT_SELL}
              opacity={0.55}
            />
          </g>
        ))}
        {model.bars
          .filter((_, i) => i % 2 === 0)
          .map((b, i) => (
            <text
              key={`l${i}`}
              x={0}
              y={b.y + rowH / 2 + 3}
              fill={LABEL}
              fontSize={8}
              fontFamily={MONO}
            >
              {fmtPrice(b.price)}
            </text>
          ))}
        <text x={centerX - 4} y={box.bottom + 14} fill={ACCENT} fontSize={9} fontFamily={MONO} textAnchor="end">
          BID {fmtPrice(model.bestBid)}
        </text>
        <text x={centerX + 4} y={box.bottom + 14} fill={ACCENT_SELL} fontSize={9} fontFamily={MONO}>
          ASK {fmtPrice(model.bestAsk)}
        </text>
        <text x={box.right} y={box.bottom + 14} fill={LABEL} fontSize={9} fontFamily={MONO} textAnchor="end">
          max {fmtSize(model.maxVolume)}
        </text>
      </Plot>
    </ChartCard>
  );
}
