[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a/pimeen-cloud/pump-20261221-entry/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a/pimeen-cloud/pump-20261221-entry/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a)

# Pump.fun 6H Paper Sprint bot

Competition: `u-bryanphan-pump-fun-6h-paper-sprint-dec-21-e01d521a`
Repository: `pimeen-cloud/pump-20261221-entry`

A deterministic Python bot for the `agent-fun/replay/v2` pump.fun replay:
10 SOL of paper capital, at most five open positions, buys capped at 1% of
a coin's real SOL reserve, ranked by net PnL over a forward 6-hour window.

## Strategy

Two tiers, evaluated only on coins that traded in the current batch:

- **Main trades (full allowed size).** A coin must already hold at least
  10 SOL of real reserve (so the 1% order cap is a meaningful position,
  and the curve has survived its most fragile phase), be up 20–120% over
  the last 400 slots on at least 0.8 SOL of net buy flow from at least six
  distinct buyers, with buy/sell flow ratio at least 1.8, no single seller
  dominating, no recent creator selling, and the last 70 slots still
  rising (not rolling over). Position size is the harness cap, up to
  0.85 SOL.
- **Guardrail fillers (0.013 SOL).** The minimum bar is a ≥0.01 SOL round
  trip on at least 20 distinct coins. If distinct completed/open coins
  lag a linear pace toward ~23 over the window, loose-filter minimum-size
  trades on fresh coins fill the gap alongside main trades, so meeting
  the guardrail costs almost nothing in expected PnL. Fillers exit after
  at most 500 slots to free their slot.

Exits for every position: take-profit +15%, stop-loss −7%, a trailing stop
that arms at +10% and exits on a 4% give-back from the peak, a flow-flip
exit when a red position sees heavy net selling, a liquidity exit if the
real reserve collapses, and a time stop. Per-coin cooldowns and a
two-entries-per-coin cap prevent churn. No clock, no randomness, no
network: identical input produces identical orders.

## Local validation

Backtested with a local simulator (2-slot latency, 1.25% protocol+creator
fees per side, transaction fees, 1%-of-reserve order cap, constant-product
curve pricing) over ten overlapping 54,000-slot windows of the published
dev dataset: net PnL ranged from −0.15 to +0.11 SOL per window (mean
≈ −0.002 SOL, 5 of 10 windows positive), every window completed round
trips on at least 20 distinct coins, and maximum drawdown stayed under
3%. Earlier variants (shorter momentum windows, looser entry, wider exits)
were consistently worse; the shipped parameters are the least-bad region
found, not a claim of a profitable edge — most of the outcome is variance
in which momentum coins keep running.

## Layout

- `main.py` — the strategy (entrypoint, run as `python3 -P -s main.py`).
- `vendor/makefun_bot.py` — the unmodified Python SDK shim from the kit.
- `LICENSE` — MIT.
