# AXIOMA terminal

The React analytics terminal, served by Flask at `/terminal/`. See the root
`README.md` for the whole system.

## Structure

- `src/main.tsx`, `src/App.tsx` - entry point and layout
- `src/api/` - typed `/api/*` client (`client.ts`, `endpoints.ts`, `types.ts`)
- `src/context/MarketContext.tsx` - selected instrument and window
- `src/hooks/` - polling, market data, card state, element sizing
- `src/sections/` - page sections (header, controls, analytics grid, footer, ...)
- `src/panels/` - individual analytics cards
- `src/charts/` - shared SVG chart primitives
- `src/lib/` - formatting, metrics, calendar and window helpers
- `src/assets.ts` - public asset URLs, prefixed with `import.meta.env.BASE_URL`
- `scripts/make_favicon.py` - regenerates the AXIOMA mark and icon set

## Conventions

- Built with `base: '/terminal/'`. Reference public files via `assets.ts`
  (or root-relative paths in `index.html`, which Vite prefixes), never a
  hard-coded `/assets/...`.
- API calls are absolute (`/api/...`) and are not affected by the base.
- Styling: Tailwind CSS v4 via `@tailwindcss/vite`; globals in `src/index.css`.
- Two venues share every panel: cTrader (numeric `account` / `symbolId`) and
  Binance USD-M (`account: "usdm"`, `symbolId` = exchange symbol such as
  `BTCUSDT`; see the root README, "Binance venue"). `MarketContext` carries
  `venue`, `venueLabel`, `historical`, `pair` and `eventNoun` (what one "event"
  is on the venue); panels word their captions from those rather than assuming
  depth events. Binance payloads add fields (`kind`/`price`/`qty` on ticks,
  `basis: "trades"` and volumes on order flow), all optional in `api/types.ts`.
- N/A is not an error: the API answers `{"na": reason}` when the data does not
  exist for the instrument; `getJson` throws `NotAvailableError`, and
  `emptyReason` / `isNotAvailable` (panels/ChartCard) render it as N/A with the
  reason.
- The cross-venue row (`sections/CrossVenue.tsx`, `panels/VenueComparisonCard.tsx`,
  `/api/compare`) renders only for an instrument with a mapped `pair`.

## Commands

```bash
pnpm install
pnpm dev      # http://localhost:5173, proxies /api to Flask on :8000
pnpm build    # -> dist/ (untracked); Flask reads it via TERMINAL_DIST
```
