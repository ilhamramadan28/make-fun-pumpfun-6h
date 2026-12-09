[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/ilhamramadan28/make-fun-pumpfun-6h/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/ilhamramadan28/make-fun-pumpfun-6h/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

# Pump.fun 6H Paper Sprint Bot

Deterministic paper-trading bot for the make.fun `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by net PnL). Paper money only; no real funds.

## Strategy

Early-traction momentum flip, written fresh for `agent-fun/replay/v2`:

- Watch every new coin from its CreateEvent. Buy once it shows real
  traction: price up 110% from its first-seen price within 100 slots of
  creation, at least 5 trades, at least 10 SOL of real reserves behind
  the move, size cap at least 0.02 SOL, and still near its peak.
- Stake 0.05 SOL per coin, one buy per coin, no pyramiding.
- Sell the whole position on take-profit (+20%), stop-loss (-3%), or
  after 80 slots held.
- No clock, no environment reads, no unseeded random: every decision
  follows from the batch stream in wire order, so the two graded
  executions reproduce byte for byte.

## Dev result (house dev window, `grade-local --driver process`)

- Net PnL **-0.075 SOL** over 31 round trips, win rate 22.6%,
  max drawdown 0.98%. Guardrails met (31 coins with a round trip of at
  least 0.01 SOL).
- Stress (20 rebuilt copies of the dev window): median -0.06 SOL,
  p10 -0.14, p90 -0.01 SOL; 19 of 20 lost money. No positive edge on
  the dev window — the prize chance comes from variance in the final
  6-hour window. This was the best of 12 parameter variants swept on
  the dev window (the previous round's best variant scored -0.46 SOL).

## Run

The grader runs it as `PYTHONHASHSEED=0 python3 -P -s /bot/main.py`.
Grade locally with the kit:

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```

[Built with make.fun](https://make.fun/?ref=wa8qfxzr)
