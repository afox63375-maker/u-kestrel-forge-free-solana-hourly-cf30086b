[![make.fun · u-kestrel-forge-free-solana-hourly-cf30086b](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/afox63375-maker/u-kestrel-forge-free-solana-hourly-cf30086b/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/afox63375-maker/u-kestrel-forge-free-solana-hourly-cf30086b/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)

# Countercurrent — dip-buying inside the drift, cash outside it

Entry for the [make.fun bounty](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b)
"Free Solana Hourly Bars Sprint II: 72h Net PnL (10 Paid Places)": a Python
bot for the `agent-fun/bars-replay/v1` hourly replay over FARTCOIN, JITOSOL,
POPCAT, RAY, SOL, WETH and WIF, long-only, scored on net PnL over the 72
forward hours after entries close.

## How it trades

Hourly crypto stretches tend to overshoot. Countercurrent scores every
symbol by blending three volatility-scaled legs — a 6h and a 12h leg that
reward a recent dip, and a 24h leg that rewards a standing uptrend — so it
buys weakness only while the slower drift still points the right way. When
market breadth is strong the dip legs fade and the trend leg takes over.

Three brakes keep the hourly noise from eating the account:

- **Regime gate.** Gross exposure follows breadth (the share of symbols up
  over 12h) and the median 12h drift: a falling tape is mostly watched
  from cash, a broad advance is owned close to the per-symbol caps.
- **Trailing brake.** A position that falls far enough from its best close
  since entry is sold outright and rested for several bars.
- **Anti-churn band.** Rebalancing runs every few bars and only closes
  weight gaps large enough to be worth the ~30 bps round-trip cost.

Sizing follows score over realised volatility (risk-parity flavoured),
capped at 22% per symbol, at most three names at a time. A small scheduled
probe guarantees the minimum-trades guardrail even in a tape that never
offers a setup.

## Layout

- `main.py` — the whole strategy (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's bars-replay protocol shim.
- `LICENSE` — MIT.

The bot is deterministic: a pure function of the bars it has seen, with no
clock, environment or randomness, so both graded executions produce the
same orders.
