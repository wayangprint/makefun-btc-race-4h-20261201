[![BTC race 4h](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![Rank](https://make.fun/badge/btc-race-4h-20261201-1000/wayangprint/makefun-btc-race-4h-20261201/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![Reward](https://make.fun/badge/btc-race-4h-20261201-1000/wayangprint/makefun-btc-race-4h-20261201/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)

# makefun-btc-race-4h-20261201

Deterministic trading bot for the make.fun competition
[btc-race-4h-20261201-1000](https://make.fun/bounty/btc-race-4h-20261201-1000):
it trades Coinbase Wrapped BTC (CBBTC) against USDC on 1-minute bars with
$1,000 of paper money.

## Strategy — Core + Round-Trip Sleeve + Pace-Keeper

1. **Core:** buys the whole cash on the first bar whose close is at least the
   highest of the previous 20 closes and above EMA24 (alpha 2/25, seeded
   with the first close); if no signal by the 60th bar, it buys on bar 60
   no matter what. The core is held to the end — no exit, no trailing stop.
2. **Round-trip sleeve:** tracks the close of the bar that decided the last
   filled trade. It sells a $102 slice when the close is 15 bps above that
   price (position stays ≥ $850) and buys a $100 slice when the close is
   15 bps below it (cash covers $100, position stays ≤ $1,000). The $102
   sell funds the next $100 buy after fees, slippage and impact.
3. **Pace-keeper:** only during the first 240 bars, it keeps the filled
   trade count on a one-trade-per-9-bars pace (at least 6 bars since the
   last fill), taking the profitable side first, so the entry meets the
   20-trade guardrail on the 240-bar race window.

All money math is integer (quote units); at most one order per batch;
`max_slippage_bps` 500; no wall clock, randomness, environment or network —
two runs on the same data are byte-for-byte identical.

## Run

```sh
python3 -P -s main.py
```

The bot speaks `agent-fun/bars-replay/v1` on stdin/stdout: one JSON line per
minute carrying a bar, one reply line per batch echoing its `seq`. Grade it
locally with the competition kit:

```sh
node cli/makefun.mjs grade-local --kit . --bot <repo> --driver process
```

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python SDK shim.
