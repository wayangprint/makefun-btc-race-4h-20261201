"""BTC scalp-race bot: Core + Round-Trip Sleeve + Pace-Keeper.

Competition: btc-race-4h-20261201-1000 (agent-fun/bars-replay/v1, 1-minute
bars of CBBTC/USDC, $1,000 paper money, 240-bar race window).

Strategy (from RISET.md):
  1. Core: buy the whole cash on the first bar whose close is at least the
     highest of the previous closes (at most 20, excluding the current bar)
     AND above EMA24 (alpha 2/25, seeded with the first close). The signal
     can fire as soon as one prior close exists, so the core no longer waits
     for 20 full closes. If no signal by the 60th bar, buy on bar 60 no
     matter what. The core is held to the end; there is no exit, no trailing
     stop and no trend filter.
  2. Round-trip sleeve: track the close of the bar that decided the last
     filled trade. Sell a $102 slice when the close is at least 15 bps above
     that price and the position stays >= $850 afterwards; buy a $100 slice
     when the close is at least 15 bps below it, cash covers $100 and the
     position stays <= $1,000. The $102 sell (not $100) matters: after the
     4 bps fee + 2 bps slippage + impact, its proceeds (~$101.93) still fund
     the next $100 buy.
  3. Pace-keeper: only during the first 240 bars (seq < 240). When the filled
     trade count is below (seq + 1) // 9 + 1 and at least 6 bars have passed
     since the last filled trade, take the profitable side first (sell $102
     if close >= last trade price and the position allows, buy $100 if close
     < last trade price and cash allows); when more than 3 trades behind the
     target and the profitable side is unavailable, take whichever side is
     available.

Mechanics: integer money only (quote units, 1 USDC = 1,000,000 units);
at most one order per batch; max_slippage_bps 500; no order while warming
up; every batch gets exactly one reply echoing its seq (the SDK shim owns
the wire); no wall clock, randomness, environment or network, so two runs
on the same data are byte-for-byte identical.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# Money: integer quote units (1 USDC = 1_000_000 units).
BUY_SLICE = 100_000_000       # $100 buy slice.
SELL_SLICE = 102_000_000      # $102 sell slice (funds the next $100 buy).
POSITION_FLOOR = 850_000_000  # never sell the position below $850.
POSITION_CAP = 1_000_000_000  # never buy the position above $1,000.
MIN_NOTIONAL = 100_000_000    # $100 minimum per order.
GRID_BPS = 15                 # sleeve round-trip step.
MAX_SLIPPAGE_BPS = 500
CORE_BARS = 60                # forced core buy on the 60th bar.
BREAKOUT_LOOKBACK = 20        # core breakout: highest of previous 20 closes.
EMA_ALPHA_NUM = 2             # EMA24 alpha = 2 / 25.
EMA_ALPHA_DEN = 25
PACE_BARS = 240               # pace-keeper only while seq < 240.
PACE_EVERY = 9                # one trade per 9 bars, plus one.
PACE_MIN_GAP = 6              # at least 6 bars since the last filled trade.
PACE_LAG = 3                  # lag beyond this allows either side.
BPS = 10_000


class Bot:
    """Holds the strategy state across batches."""

    def __init__(self):
        self.closes = []        # closes seen before the current bar.
        self.ema = None         # EMA24 of closes (float, signal threshold only).
        self.bars_seen = 0      # CBBTC bars seen (missing bars do not count).
        self.core_done = False  # core buy filled.
        self.core_cid = None    # client_id of the pending core order.
        self.trades = 0         # filled trades so far.
        self.last_close = None  # close of the bar that decided the last fill.
        # Seq of the batch that decided the last filled trade. The harness
        # reports fills' decided_bar as the bar's close time in ms, not the
        # batch seq, so the pace gap is measured on the seq recorded when
        # the order was sent (see pending).
        self.last_bar = None
        self.pending = {}       # client_id -> (close, seq) at decision time.

    # -- fills ---------------------------------------------------------
    def apply_fills(self, fills):
        """Fold this batch's fills in: count filled trades, anchor the last
        trade's price on the close of the bar that decided it."""
        for fill in fills:
            cid = fill.get("client_id")
            if cid is None or cid not in self.pending:
                continue
            close, decided_seq = self.pending.pop(cid)
            if fill.get("status") != "filled":
                continue
            self.trades += 1
            self.last_close = close
            self.last_bar = decided_seq
            if cid == self.core_cid:
                self.core_done = True

    # -- sizing --------------------------------------------------------
    def sell_qty(self, state, close):
        """Smallest qty whose value at `close` is at least $102 (ceiling
        division, so the fill can never be rejected below_min_notional)."""
        sym = state.symbols[SYMBOL]
        quote_scale = state.hello["capital"]["quote_scale"]
        num = SELL_SLICE * 10 ** (sym["qty_scale"] + sym["price_scale"])
        den = close * 10 ** quote_scale
        return -(-num // den)

    def position_value(self, state):
        held = state.positions.get(SYMBOL)
        if held is None:
            return 0
        return state.value(SYMBOL, held.qty)

    def can_sell(self, state):
        return self.position_value(state) - SELL_SLICE >= POSITION_FLOOR

    def can_buy(self, state):
        return (
            state.cash >= BUY_SLICE
            and self.position_value(state) + BUY_SLICE <= POSITION_CAP
        )

    # -- orders --------------------------------------------------------
    def buy_order(self, state, close, notional):
        cid = state.client_id()
        self.pending[cid] = (close, state.seq)
        return {
            "side": "buy",
            "symbol": SYMBOL,
            "client_id": cid,
            "notional_quote_units": notional,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def sell_order(self, state, close):
        qty = self.sell_qty(state, close)
        held = state.positions.get(SYMBOL)
        if held is None or qty > held.qty:
            return None
        cid = state.client_id()
        self.pending[cid] = (close, state.seq)
        return {
            "side": "sell",
            "symbol": SYMBOL,
            "client_id": cid,
            "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def core_order(self, state, close):
        cid = state.client_id()
        self.pending[cid] = (close, state.seq)
        self.core_cid = cid
        return {
            "side": "buy",
            "symbol": SYMBOL,
            "client_id": cid,
            "notional_quote_units": state.cash,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    # -- decision ------------------------------------------------------
    def on_batch(self, state, batch):
        self.apply_fills(batch.get("fills", []))

        bar = None
        for candidate in batch.get("bars", []):
            if candidate.get("symbol") == SYMBOL:
                bar = candidate
                break
        if bar is None:
            # No bar for our symbol this minute: nothing to decide on.
            return []

        close = int(bar["c"])
        self.bars_seen += 1

        # Breakout reference: highest of at most the previous 20 closes,
        # computed BEFORE the current close is appended, so it never
        # includes the bar being decided on. The signal may fire as soon
        # as one prior close exists (previously it waited for 20 full
        # closes, which delayed the core buy to seq 38, a local top).
        prev_max = None
        if len(self.closes) >= 1:
            prev_max = max(self.closes[-BREAKOUT_LOOKBACK:])

        # EMA24, alpha 2/25, seeded with the first close. Updating with the
        # current close first is equivalent to comparing against the old
        # EMA: close > new EMA iff close > old EMA.
        if self.ema is None:
            self.ema = float(close)
        else:
            self.ema = (
                EMA_ALPHA_NUM * close + (EMA_ALPHA_DEN - EMA_ALPHA_NUM) * self.ema
            ) / EMA_ALPHA_DEN
        self.closes.append(close)

        if state.warming_up:
            return []

        # 1. Core: breakout above the highest of at most the previous 20
        # closes (and above EMA24), or forced on bar 60.
        if not self.core_done:
            signal = (
                prev_max is not None
                and close >= prev_max
                and close > self.ema
            )
            if signal or self.bars_seen >= CORE_BARS:
                if state.cash >= MIN_NOTIONAL:
                    return [self.core_order(state, close)]
            return []

        # 2. Round-trip sleeve on 15 bps moves from the last trade's close.
        if self.last_close is not None:
            if (
                close * BPS >= self.last_close * (BPS + GRID_BPS)
                and self.can_sell(state)
            ):
                order = self.sell_order(state, close)
                if order is not None:
                    return [order]
            elif (
                close * BPS <= self.last_close * (BPS - GRID_BPS)
                and self.can_buy(state)
            ):
                return [self.buy_order(state, close, BUY_SLICE)]

        # 3. Pace-keeper: only in the first 240 bars, only when behind the
        # one-trade-per-9-bars pace and 6+ bars since the last fill.
        if (
            state.seq < PACE_BARS
            and self.last_close is not None
            and self.last_bar is not None
            and state.seq - self.last_bar >= PACE_MIN_GAP
        ):
            need = (state.seq + 1) // PACE_EVERY + 1
            if self.trades < need:
                sell_ok = self.can_sell(state)
                # Pace-buy: cash only (RISET butir 3: "kas memungkinkan").
                # No position-cap check here: the harness cap is 100% of
                # equity, and a $100 buy paid from cash >= $100 always
                # satisfies it, so can_buy()'s position cap only created
                # the $900-$952k dead zone. Sleeve buy (step 2) still
                # uses the full can_buy() with the position cap.
                buy_ok = state.cash >= BUY_SLICE
                # Profitable side first.
                if close >= self.last_close and sell_ok:
                    order = self.sell_order(state, close)
                    if order is not None:
                        return [order]
                elif close < self.last_close and buy_ok:
                    return [self.buy_order(state, close, BUY_SLICE)]
                # More than 3 trades behind: take whichever side is open.
                elif need - self.trades > PACE_LAG:
                    if sell_ok:
                        order = self.sell_order(state, close)
                        if order is not None:
                            return [order]
                    elif buy_ok:
                        return [self.buy_order(state, close, BUY_SLICE)]

        return []


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
