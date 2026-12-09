#!/usr/bin/env python3
"""BTC Ledger bot: patient early-commit trend following in ETH/SOL/RAY vs BTC.

Protocol (agent-fun/btc-ledger/v1): one JSON candle line in on stdin per
15-minute step per asset (ETH, SOL, RAY order), exactly one JSON decision
line out per input line, flushed immediately, until EOF. Prices are integer
strings in pBTC per whole unit; volume is always "0".

Strategy (see STRATEGY.md for the reasoning and backtest summary):
  1. Observe the first 48 steps (12h) without trading. The score is
     final BTC x (1 - worst drawdown) and every trade pays 0.3%, so
     churn is punished twice; the bot makes at most a handful of trades.
  2. At step 48 (re-checked every 4 steps until step 96), rank the three
     assets by a blend of return since the window opened (60%) and the
     last 24 steps / 6h (40%). If the leader is up more than 0.5% since
     the open, buy it on its next line, sized by conviction: 55% of
     holdings for a <1% lead, 75% for <2.5%, 90% beyond that. If no
     asset qualifies by step 96, stay in BTC.
  3. Manage the single position with a 3% trailing stop from the peak
     close since entry (caps the drawdown term), and sell half the
     position once it is up 4% to lock in part of the gain; the rest
     keeps trailing. After a stop-out the bot stays in BTC: re-entry
     whipsaw cost more in backtests than it earned.
  4. If nothing ever qualified, make one small qualifying trade late
     (buy 20% ETH at step 260, sell at step 268) so the entry has a
     filled trade, with only ~2h of 20% exposure.

The bot mirrors the ledger in floats (cash, quantities, pending orders
filled at the next candle's open with the 0.3% fee) only to size the
partial sale and to know what it holds; decisions never depend on
anything outside the candle lines it has received. It is deterministic:
the same lines always produce the same decisions.
"""

import json
import sys

ASSETS = ("ETH", "SOL", "RAY")
STEP_MS = 15 * 60_000
FEE_KEEP = 0.997            # 0.3% fee on every fill
OBSERVE_UNTIL = 48          # first entry check, in steps (12h)
ENTRY_DEADLINE = 96         # last entry check (24h)
MIN_LEAD = 0.005            # leader must be up >0.5% since window open
TRAIL_STOP = 0.03           # exit 3% below peak close since entry
PARTIAL_GAIN = 0.04         # sell half once up 4%
FORCED_BUY_STEP = 260
FORCED_SELL_STEP = 268
HOLD = {"action": "hold"}


class Bot:
    def __init__(self):
        self.hist = {a: [] for a in ASSETS}       # closes, in BTC per unit
        self.count = {a: 0 for a in ASSETS}       # lines seen per asset
        self.last_close = {}
        self.cash = 1.0                            # BTC
        self.qty = {a: 0.0 for a in ASSETS}
        self.pending = {}                          # asset -> (side, pct, equity_at_decision, t)
        self.held = None
        self.peak = 0.0
        self.entry_px = 0.0
        self.partial_done = False
        self.target = None
        self.target_size = 0
        self.entry_done = False                    # entry taken or window passed
        self.traded = False
        self.forced_stage = 0

    def equity(self):
        return self.cash + sum(self.qty[a] * self.last_close.get(a, 0.0) for a in ASSETS)

    def apply_pending(self, asset, t, open_px):
        """Fill (or drop) the order decided on this asset's previous line.
        It fills at this candle's open only if this is the very next step."""
        order = self.pending.pop(asset, None)
        if order is None:
            return
        side, pct, equity_then, decided_t = order
        if t != decided_t + STEP_MS or open_px <= 0:
            return  # rejected: no candle at the next step
        if side == "buy":
            spend = equity_then * pct / 100.0
            if spend > self.cash:
                return  # rejected: insufficient BTC
            self.cash -= spend
            self.qty[asset] += spend * FEE_KEEP / open_px
            self.traded = True
        else:
            close_then = self.last_close.get(asset, 0.0)
            if close_then <= 0 or self.qty[asset] <= 0:
                return
            sell_qty = min(self.qty[asset], equity_then * pct / 100.0 / close_then)
            if sell_qty <= 0:
                return
            self.qty[asset] -= sell_qty
            self.cash += sell_qty * open_px * FEE_KEEP
            self.traded = True
            if self.qty[asset] <= 1e-15:
                self.qty[asset] = 0.0
                if self.held == asset:
                    self.held = None

    def order(self, asset, side, pct, t):
        self.pending[asset] = (side, pct, self.equity(), t)
        return {"action": side, "pct": pct}

    def decide(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset, t = c.get("asset"), c.get("t")
        open_s, close_s = c.get("open"), c.get("close")
        if asset not in ASSETS or type(t) is not int:
            return HOLD
        if not (isinstance(open_s, str) and open_s.isascii() and open_s.isdigit()
                and isinstance(close_s, str) and close_s.isascii() and close_s.isdigit()):
            return HOLD
        if len(open_s) > 20 or len(close_s) > 20:
            return HOLD
        open_px = int(open_s) / 1e12
        close_px = int(close_s) / 1e12
        if close_px <= 0:
            return HOLD

        self.apply_pending(asset, t, open_px)
        self.hist[asset].append(close_px)
        self.last_close[asset] = close_px
        step = self.count[asset]
        self.count[asset] += 1
        equity = self.equity()
        weight = {a: (self.qty[a] * self.last_close.get(a, 0.0) / equity if equity > 0 else 0.0)
                  for a in ASSETS}
        held = [a for a in ASSETS if weight[a] > 0.02]

        # Qualifying trade if the strategy never entered: brief, small.
        if not self.traded and self.forced_stage == 0 and step == FORCED_BUY_STEP and asset == "ETH":
            self.forced_stage = 1
            return self.order(asset, "buy", 20, t)
        if self.forced_stage == 1 and step == FORCED_SELL_STEP and asset == "ETH":
            self.forced_stage = 2
            return self.order(asset, "sell", 100, t)

        # Manage the open position on its own asset's line.
        if asset in held:
            if self.held != asset:
                self.held = asset
                self.peak = max(self.peak, close_px)
                if not self.entry_px:
                    self.entry_px = close_px
            self.peak = max(self.peak, close_px)
            drop = close_px / self.peak - 1.0 if self.peak else 0.0
            gain = close_px / self.entry_px - 1.0 if self.entry_px else 0.0
            if not self.partial_done and gain >= PARTIAL_GAIN and weight[asset] > 0.35:
                self.partial_done = True
                # Sell half the position: pct is of total holdings, so
                # half the position's weight, clamped to the 20..100 rule.
                return self.order(asset, "sell", max(20, min(50, int(weight[asset] * 50))), t)
            if drop <= -TRAIL_STOP:
                self.held = None
                self.peak = 0.0
                self.entry_px = 0.0
                return self.order(asset, "sell", 100, t)
            return HOLD

        if held or self.entry_done:
            return HOLD

        # Execute a target chosen on the previous step, on its own line.
        if self.target == asset:
            size = self.target_size
            self.target = None
            self.entry_done = True
            self.held = asset
            self.peak = close_px
            self.entry_px = close_px
            return self.order(asset, "buy", size, t)

        # Choose the target on the RAY line, when all three histories are
        # current for this step; it is bought on its next line.
        if (asset == "RAY" and not self.target
                and OBSERVE_UNTIL <= step <= ENTRY_DEADLINE and step % 4 == 0
                and all(len(self.hist[a]) > 48 for a in ASSETS)):
            since = {a: self.hist[a][-1] / self.hist[a][0] - 1.0 for a in ASSETS}
            blend = {a: 0.6 * since[a] + 0.4 * (self.hist[a][-1] / self.hist[a][-25] - 1.0)
                     for a in ASSETS}
            best = max(ASSETS, key=lambda a: blend[a])
            if since[best] > MIN_LEAD:
                self.target = best
                self.target_size = 55 if since[best] < 0.01 else (75 if since[best] < 0.025 else 90)
            elif step >= ENTRY_DEADLINE:
                self.entry_done = True
        return HOLD


def main():
    bot = Bot()
    out = sys.stdout
    while True:
        raw = sys.stdin.buffer.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        try:
            decision = bot.decide(line)
        except Exception:
            decision = HOLD
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
