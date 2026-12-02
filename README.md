# stocks-race-24h-0400-01 — tokenized-stock momentum bot

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/BangkitNovendy11/stocks-race-24h-0400-01/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/BangkitNovendy11/stocks-race-24h-0400-01/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

Trades NVDAX, QQQX, SPYX and TSLAX (xStocks on Solana) on 1-minute on-chain
bars, $1,000 paper money, long only. Python 3.13, standard library only; the
only vendored file is the kit's `makefun_bars.py` shim (byte-identical copy).

## Strategy

All signals in integer basis points (no floats, no clock, no network, fully
deterministic). Four independent mechanisms, one lot each, tracked by fills
keyed by client_id:

- **Core** — one gated buy per symbol (20% of equity) once the 240-bar return
  reaches +30 bps, i.e. only once a real multi-hour uptrend is under way.
  Exits on a momentum fade (60-bar return <= 0 after a 360-bar minimum hold)
  or a wide 300 bps trailing stop from the lot's peak close.
- **Rider (NVDAX only)** — +20% when the 60-bar return reaches +100 bps
  while the 240-bar return is >= 0 and the close is above its 240-bar
  average. NVDA's 1-minute returns are positively autocorrelated and a
  60-bar momentum burst carries ~+66 bps over the next 60 bars on the dev
  window. Exits after a 60-bar hold or a 30-bar fade.
- **Rider2** — +12.5% more while the rider is held and the 60-bar return
  reaches +150 bps (stronger momentum, same exit rule).
- **Dip (TSLAX only)** — $50 on a 5-bar dip of -30 bps or more above its
  120-bar average; exits at +60 bps take-profit, -40 bps stop, or a 60-bar hold.
- **Portfolio stop** — flatten everything if equity falls 200 bps below its peak.

Why not dip-scalps everywhere: 1-minute returns are positively autocorrelated
(+0.18 to +0.31), so buying dips loses to the ~42 bps round-trip cost; the
forward drift after a dip is only +6–20 bps. Momentum is the edge here, and
QQQ/SPY are too quiet to trade at 1-minute scale, so they are core-only.

## Dev grade (grade-local, authoritative)

```
net PnL +$17.28   trades 27   max drawdown 0.85%   fees $3.42   win rate 1.00
per-symbol: NVDAX +$10.68 (10 trades), QQQX +$1.03 (2), SPYX +$0.02 (2), TSLAX +$5.55 (13)
guardrails: trades_ok, drawdown_ok, compliant — dev gate (> $0) PASSES
2x fees: net PnL still +$13.84 · 90% bootstrap interval +$3.12 to +$32.46
0 rejected orders · L1 regrade reproduced byte for byte (deterministic)
```

Baselines on the same window: buy-and-hold +$1.96 (4 trades, under the bar),
momentum -$36.40 (75 trades, whipsawed).

## Files

- `main.py` — the bot (entrypoint)
- `vendor/makefun_bars.py` — byte-identical copy of the kit SDK shim
- `LICENSE` — MIT

## Verify locally

From inside the unpacked kit directory, with Python 3.13 on PATH:

```
node cli/makefun.mjs grade-local --kit . --bot <this directory> --driver process
```

## Robustness notes (honest)

- Mirror window (dev returns inverted — a stress test for a down day):
  -$16.54, 18 trades. The core + rider lose on a steady decline, as any
  long-only momentum bot does; it still beats the momentum baseline's -$36.40
  on the same shape.
- Second half of the dev window alone (declining half): -$5.38, vs about
  -$9 for buy-and-hold there.
- Race-window trade count is the main risk: 27 on dev, 18 on the mirrored
  stress window (guardrail needs >= 20 on the race window).
