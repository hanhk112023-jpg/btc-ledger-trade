# Strategy

## The problem as scored

The bot starts with 1 BTC, trades ETH, SOL and RAY quoted in BTC on
15-minute candles for 288 steps (3 days), pays 0.3% on every fill, must
trade at least 20% of total holdings per order, and fills at the next
candle's open. The score is **final BTC × (1 − worst drawdown)** of the
equity curve. Two consequences drive the design:

- **Churn is punished twice.** A round trip costs 0.6% of the position in
  fees, and every dip from a previous equity peak multiplies the final
  result down. A strategy that trades on every candle (the kit's
  momentum baseline) loses most of its capital to fees and drawdown.
- **The bot starts cold.** It sees no history before the window, so any
  indicator must be built from the window itself, and early steps are
  information-gathering whether we like it or not.

## What the bot does

1. **Observe 12 hours.** No trades for the first 48 steps.
2. **Commit once, to the leader.** At step 48 — re-checked every 4 steps
   until step 96 if nothing qualifies yet — rank ETH/SOL/RAY by a blend
   of return since the window opened (60%) and return over the last
   24 steps / 6h (40%). If the leader is up more than 0.5% since the
   open, buy it on its next line. Size follows conviction: 55% of
   holdings if the lead is under 1%, 75% under 2.5%, 90% beyond. The
   target is chosen on the RAY line, when all three histories are
   current for that step, and bought on the target's next line, so no
   decision uses a candle that has not been sent yet.
3. **Protect the drawdown term.** A 3% trailing stop from the peak close
   since entry exits the whole position. Once the position is up 4%,
   half of it is sold to lock in part of the gain; the remainder keeps
   trailing. After a stop-out the bot stays in BTC for the rest of the
   window — in backtests, re-entry after a stop-out cost more in fees
   and fresh drawdown than it recovered.
4. **Qualifying trade.** If no asset ever qualified, the bot buys 20%
   ETH at step 260 and sells at step 268, so the entry has a filled
   trade with only about two hours of small exposure.

The bot mirrors the ledger (cash, quantities, pending orders filled at
the next open with the 0.3% fee) only to size the partial sale and to
know what it holds. It is fully deterministic and uses nothing outside
the candle lines it receives.

## How it was chosen (and not overfit)

Variants were backtested on 90 days of public 15-minute ETH/BTC, SOL/BTC
and RAY/BTC candles, sliced into rolling 288-step windows with cold
starts (174 windows, exact fee/fill/drawdown rules), plus the kit's
practice window. That sample is mostly alt-weak versus BTC, so absolute
scores are below 1 for every active variant; the comparison is relative:

- Candle-by-candle momentum and frequent rotation (9–15 trades):
  mean score ≈ 0.92–0.96 — fees and drawdown dominate.
- Breakout entries with tight stops: mean ≈ 0.97–0.99 but they entered
  late and were stopped out of rallies, including the practice window.
- **This design (observe, commit once to the leader, trail, partial
  lock): mean ≈ 0.978, median ≈ 0.978, above 1.0 in ~19% of windows,
  ~2 trades per window, and ≈ 1.025 on the practice window** (final
  ≈ 1.034 BTC, worst drawdown ≈ 0.9%).
- Buy-and-hold 100% in a single asset has a fatter right tail but a much
  worse mean and worst case (drawdown term), and picking the asset in
  advance is a coin flip; committing to the observed leader after 12h
  keeps most of the upside with materially less drawdown.

Parameters sit on plateaus rather than spikes: observation windows of
36–60 steps, trailing stops of 2–4.5%, and sizes of 70–90% all scored
within noise of the chosen values, and the two halves of the sample
agreed (means 0.977 / 0.979). Nothing was fitted to the practice window;
it was only used as a sanity check. The known weakness is a sharp
reversal right after entry or a rally that starts after step 96 — the
bot will sit in BTC and score just under 1.0 rather than chase it,
which the scoring formula rewards over a late, drawdown-heavy chase.
