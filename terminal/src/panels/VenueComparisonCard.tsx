import { useCardState } from "../hooks/useCardState";
import ChartCard, { emptyReason } from "./ChartCard";
import { useElementSize } from "../hooks/useElementSize";
import { plotBox } from "../charts/geometry";
import Axes, { ACCENT, ACCENT_SELL, GRID, LABEL, MONO, Plot } from "../charts/Axes";
import { useMarket } from "../context/MarketContext";
import { useComparison } from "../hooks/useMarketData";
import { linePath, timeTicks, valueTicks, yScale, type PlotBox } from "../lib/chart";
import { fmtPrice, fmtSigned, fmtTimeUtc } from "../lib/format";

// Two stacked plots in one box: both venues' mids on a shared price scale (top)
// and the basis in bp (bottom).
const BOX: PlotBox = { width: 996, height: 230, left: 56, right: 982, top: 8, bottom: 208 };
const SPLIT = 0.62; // share of the plot height given to the price lines
const GAP = 14;
const BINANCE = ACCENT;
const CTRADER = ACCENT_SELL;
const BASIS = "#e7edf3";

function fmtBp(n: number | null): string {
  return n === null ? "—" : `${fmtSigned(n, 1)} bp`;
}

// Cross-venue comparison: a Binance USD-M perpetual against the cTrader
// instrument it is paired with (BTCUSDT / BTCUSD, XAUUSDT / XAUUSD). Mids are
// the last quote of each 10 s bucket on both venues; basis = Binance mid /
// cTrader mid − 1, in bp. The window is the cTrader instrument's lookback, so a
// closed cTrader market compares its last session. Funding is Binance's mark
// price stream at the window end.
export default function VenueComparisonCard() {
  const card = useCardState();
  const [plotRef, plotDims] = useElementSize();
  const box = plotBox(BOX, plotDims, card.expanded);
  const { symbolId, windowMinutes, pair } = useMarket();
  const { data, error } = useComparison(pair !== null);
  const points = data?.series ?? [];
  const both = points.filter((p) => p.binance_mid !== null || p.ctrader_mid !== null);
  const hasData = both.length > 1;

  const split = box.top + (box.bottom - box.top) * SPLIT;
  const priceBox: PlotBox = { ...box, bottom: split };
  const basisBox: PlotBox = { ...box, top: split + GAP };
  const bnMids = points.map((p) => p.binance_mid);
  const ctMids = points.map((p) => p.ctrader_mid);
  const basis = points.map((p) => p.basis_bp);
  const priceScale = yScale(
    [...bnMids, ...ctMids].filter((v): v is number => v !== null),
    priceBox,
  );
  const basisScale = yScale(
    basis.filter((v): v is number => v !== null),
    basisBox,
    { includeZero: true },
  );
  const zeroY = basisScale.at(0);

  const b = data?.basis;
  const f = data?.funding;
  const names = data
    ? `Binance ${data.binance.name} vs cTrader ${data.ctrader.name} (${data.ctrader.broker})`
    : "Binance vs cTrader";
  const funding = f
    ? `FUNDING ${f.funding_rate === null ? "—" : (f.funding_rate * 100).toFixed(4) + "%"}` +
      `${f.next_funding ? ` · next ${fmtTimeUtc(f.next_funding)} UTC` : ""}` +
      ` · mark premium ${fmtBp(f.premium_bp)}`
    : "FUNDING —";
  const footnote = data
    ? [
        `BASIS mean ${fmtBp(b?.mean ?? null)} · median ${fmtBp(b?.median ?? null)} · range ${fmtBp(b?.min ?? null)} … ${fmtBp(b?.max ?? null)} · σ ${b?.std == null ? "—" : b.std.toFixed(1)} bp · n ${b?.n ?? 0}`,
        funding,
        data.ctrader.error ?? null,
      ]
        .filter(Boolean)
        .join("  ·  ")
    : null;

  return (
    <ChartCard
      card={card}
      title="Cross-venue basis"
      caption={`${names} · 10s mids · ${windowMinutes}m`}
      headline={`basis ${fmtBp(b?.last ?? null)}`}
      size="h-[318px] flex-[1_1_0px]"
      plotSize="h-[230px]"
      plotRef={plotRef}
      hasData={hasData}
      emptyReason={emptyReason(
        symbolId,
        error,
        data !== null,
        "Neither venue has quotes in this window.",
      )}
      footnote={footnote}
    >
      <Plot box={box} label="Binance and cTrader mid prices, and the basis between them">
        <Axes box={priceBox} yTicks={valueTicks(priceScale, 4, (v) => fmtPrice(v))} />
        <Axes
          box={basisBox}
          yTicks={valueTicks(basisScale, 3, (v) => v.toFixed(1))}
          xTicks={timeTicks(
            points.map((p) => p.bucket),
            basisBox,
            fmtTimeUtc,
          )}
        />
        <line
          x1={box.left}
          x2={box.right}
          y1={zeroY}
          y2={zeroY}
          stroke={GRID}
          strokeDasharray="3 3"
        />
        <path
          d={linePath(ctMids, priceBox, priceScale)}
          fill="none"
          stroke={CTRADER}
          strokeWidth={1.3}
        />
        <path
          d={linePath(bnMids, priceBox, priceScale)}
          fill="none"
          stroke={BINANCE}
          strokeWidth={1.3}
        />
        <path
          d={linePath(basis, basisBox, basisScale)}
          fill="none"
          stroke={BASIS}
          strokeWidth={1.1}
        />
        <text x={box.left + 6} y={priceBox.top + 10} fill={BINANCE} fontSize={9} fontFamily={MONO}>
          ■ BINANCE {data?.binance.name ?? ""}
        </text>
        <text
          x={box.left + 130}
          y={priceBox.top + 10}
          fill={CTRADER}
          fontSize={9}
          fontFamily={MONO}
        >
          ■ CTRADER {data?.ctrader.name ?? ""}
        </text>
        <text x={box.left + 6} y={basisBox.top + 10} fill={LABEL} fontSize={9} fontFamily={MONO}>
          BASIS bp = Binance / cTrader − 1
        </text>
      </Plot>
    </ChartCard>
  );
}
