# Design — AXIOM BLACKMERE (re-pinned to shipped system)

## Status
This document is the authoritative visual record for the current build. It replaces the earlier pinned "saturated blue/purple/pink fintech" world, which was never shipped. The shipped system is an **Apple HIG-inspired, neutral, dense trading terminal** with TradingView candlesticks.

## THESIS
A calm, legible instrument panel: neutral glass surfaces, one candlestick hero, restrained semantic colour, and a rule-based decision strip. Colour is reserved for signal and data state — not decoration.

## WORLD
- Page ground: dark `#0A0B0E`, light `#F2F2F7`.
- Cards/panels: dark `#14161D`, light `#FFFFFF`; 1px `rgba(255,255,255,.08)` / `#E5E5EA` borders; 12px radius; subtle shadow; backdrop blur.
- Semantic: green `#30D158` (light `#34C759`), red `#FF453A` (light `#FF3B30`), blue `#0A84FF` (light `#007AFF`), teal `#64D2FF` (light `#0071A4`), amber `#FF9F0A`.
- Text: primary `#F5F5F7` / `#1C1C1E`; secondary `#86868B` / `#636366`; tertiary `#636366` / `#8E8E93`.
- Typography: **Inter** for UI, **JetBrains Mono** for all numbers and labels; tabular figures; user-scalable via `--fs` (90–200%).
- Chart: TradingView Lightweight Charts v4.2, candles only; VWAP dotted overlay; pivot price lines; no histogram; native wheel/pinch/drag zoom and pan.
- Light and dark themes share the same structure; colours invert through tokens.

## LAYOUT
- Desktop: 12-column grid, left 8 columns (hero, KPI strip, signal cards, PCR minigraph), right 4 columns (breadth, flow log, tabbed NIFTY/SECTORS/GLOBAL tables). Fixed viewport, no page scroll.
- Mobile ≤600px: sticky compact header, 46vh candlestick hero, horizontally scroll-snapping KPI strip, 2×2 signal cards, bottom-sheet for tables/flow, fixed thumb-reachable timeframe dock. Bottom sheet sits above the dock; dock hides while the sheet is open.
- Decision strip under the hero: `BUY/SELL · PCR vs 1 · ENTRY · SL ₹20 · TARGET ₹40 · R:R 2:1`, tinted by signal, with PREVIEW/NO LIVE DATA caveat beside it.

## INTERACTION
- Timeframes: 1S / 1M / 3M / 5M / 9M / 15M; tab changes use cached data, no network.
- Indicators dropdown at chart top-right: VWAP checkbox; expandable Pivot with P/R1/S1/R2/S2/R3/S3 checkboxes. Nothing enabled by default.
- Settings gear: Recolor mode, 12 colour categories, per-card recolouring, chart background and candle/indicator colours, font size, reset.
- Touch: one-finger pan, two-finger pinch zoom, long-press pin OHLC tooltip, double-tap reset view.
- Status pill: LIVE / PREVIEW / DELAYED / NO DATA / OFFLINE. Source provenance must stay visible; never imply a signal is tradable on non-live data.

## NON-NEGOTIABLES
- Every displayed number comes from a real source; no synthetic or illustrative values.
- Fixed product rules: SL ₹20, target ₹40; PCR > 1 → BUY, else SELL. The decision strip shows the arithmetic, not a prediction.
- Preserve honesty about data freshness. PREVIEW means not for live orders.
- Keep both themes legible; keep desktop and mobile free of horizontal page scroll.

## TOKENS (CSS variables)
`--bg --card --card-hover --elevated --border --subtle --green --red --blue --orange --purple --teal --text --text-2 --text-3 --line --muted --panel --kpi-bg --chart-bg --pivot --fs`
