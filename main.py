"""Pump.fun paper bot: patient sniper, minimal churn.

What the dev-window data actually says (measured, not assumed):
- A fresh coin does almost all of its rising in the first slot or two after
  creation. By the time the size cap lets this bot buy (real quote reserves
  >= 1 SOL), the price is already ~+13% above the crossing trade, and the
  median coin then bleeds: buying at the cap and holding 1 minute loses
  -5.8% on average, 5 minutes -12.4%, an hour -18%. There is no seconds-scale
  momentum to scalp (the next-10-trades return is ~0% in every buy-pressure
  bucket) and no dip to buy (only 5% of -30% dips bounce +20%).
- The only large positive payoffs are the ~3% of coins that complete their
  bonding curve, and most of those rocket to completion inside a single slot,
  so the bot cannot time them either; a few climb gradually and do pay
  several hundred percent from an early entry.
- Every high-frequency variant tested (momentum with tight stops, wide stops,
  trailing stops, 3-minute or 30-minute holds) loses between -0.73 and
  -1.44 SOL on the dev window, because each round trip pays ~3.4% in curve
  plus tx fees on top of a negative drift. The house's own pilots lose
  -0.47 to -9.46 SOL the same way.

So this bot does the opposite of the obvious momentum trade: it trades
LITTLE, SMALL, and PATIENT. It buys a small stake in a fresh coin the moment
the cap allows, then mostly leaves it alone -- a wide stop-loss only to free
the slot on a dead coin, a high take-profit to bank the rare gradual
climber, and a time exit to recycle the slot. The guardrail needs at least
20 round trips of >= 0.01 SOL, so it keeps trading until it has banked a
modest number of round trips, then stops entering and lets the rest sit in
cash. On a fresh 6-hour window this caps the expected loss at a few cents
of SOL while keeping a live ticket on the rare completing coin.

Mechanics (agent-fun/replay/v2): one reply per batch. An order decided on the
batch for slot s resolves at s + latency_slots against that mint's last
recorded trade in the resolve slot, so every decision uses the reserves the
bot can see in this batch's state. The bot is fully deterministic: no clock,
no environment, no unseeded random, no set iteration -- only dicts in
insertion order and the batch's own event list.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# ---- strategy parameters (tuned on the kit's dev window) ----
# What the sweep found: a 10-minute hold with a +150% take-profit and a
# 0.05 SOL stake is the sweet spot. The stake is capped by the 1%-of-reserves
# size limit, so it only ever reaches 0.05 SOL on the hottest coins (whose
# real quote reserves are already >= 5 SOL when first seen) -- the size
# limit itself becomes the quality filter. A +150% take-profit banks the
# gradual climbers before they dump; +200% or more leaves too much on the
# table, +100% or less sells the climbers too early. Holds of 5-15 minutes
# are all positive; 30 minutes is not. The stress test (20 rebuilt copies
# of the dev window) is what set the stake: at 0.15 SOL the dev score was
# +0.39 but the stress median was -0.42 with only 1 of 20 copies positive,
# while at 0.05 SOL the dev score is +0.30 with a stress median of -0.25
# and 2 of 20 copies positive -- the smaller stake loses less typically and
# keeps more upside on a fresh window, so it wins on robustness even though
# it gives up the best single dev number.
STAKE_LAMPORTS = 50_000_000         # 0.05 SOL per coin (capped by the size limit)
MIN_CAP_LAMPORTS = 10_000_000     # only enter once the cap allows >= 0.01 SOL
ENTRY_WINDOW_SLOTS = 3000         # only buy within ~10 min of a coin's creation
TAKE_PROFIT = 1.50                # bank a gradual climber at +150%
STOP_LOSS = 0.50                  # free the slot when a coin has halved
TRAIL = 0.40                      # sell at -40% under the best price since entry
MAX_HOLD_SLOTS = 2800             # hard exit after ~10 min of holding
MAX_ROUND_TRIPS = 40              # stop entering after this many round trips
BUY_SLIPPAGE_BPS = 1000           # 10%: reject a buy that chased the price up
SELL_SLIPPAGE_BPS = 2000          # 20%: let an exit through on a fast dump

# ---- per-mint bookkeeping (insertion-ordered dicts, never sets) ----
created_slot = {}   # mint -> slot of its CreateEvent
decided = {}        # mint -> True once its single entry was decided (buy or skip)
entry_slot = {}     # mint -> slot of the filled buy
entry_price = {}    # mint -> filled cost per token (lamports, float)
peak_price = {}     # mint -> best price seen since entry (lamports per token, float)
round_trips = 0     # closed positions so far (fills counted on sell fills)


def _price(curve):
    """Current price of a curve in lamports per token (virtual reserves)."""
    if curve is None or curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def _pending_sides(state):
    """Mints with a buy / sell already in flight, from the pending orders."""
    buys = {}
    sells = {}
    for pending in state.pending.values():
        order = pending.order
        if order["side"] == "buy":
            buys[order["mint"]] = True
        else:
            sells[order["mint"]] = True
    return buys, sells


def on_batch(state, batch):
    global round_trips
    orders = []
    max_orders = state.hello["caps"]["max_orders_per_batch"]
    tx_fee = state.tx_fee_lamports()
    pending_buys, pending_sells = _pending_sides(state)

    # ---- fold this batch's fills into the per-mint bookkeeping ----
    for fill in batch["fills"]:
        mint = fill["mint"]
        if fill["status"] != "filled":
            continue
        if fill["side"] == "buy":
            tokens = int(fill["token_amount"])
            quote = int(fill["quote_lamports"])
            if tokens > 0:
                entry_price[mint] = quote / tokens
                entry_slot[mint] = int(fill["slot"])
                peak_price[mint] = entry_price[mint]
        else:
            entry_slot.pop(mint, None)
            entry_price.pop(mint, None)
            peak_price.pop(mint, None)
            round_trips += 1

    # ---- exits first: free position slots before deciding new entries ----
    for mint, holding in state.positions.items():
        if len(orders) >= max_orders:
            break
        if mint in pending_sells:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = _price(curve)
        if price is None:
            continue
        entry = entry_price.get(mint)
        if entry is None:
            # Position without a recorded fill (should not happen): rebuild
            # the cost basis from the account's own cost and token counts.
            if holding.token_amount <= 0:
                continue
            entry = holding.cost_lamports / holding.token_amount
            entry_price[mint] = entry
            entry_slot[mint] = state.slot
            peak_price[mint] = entry
        if price > peak_price[mint]:
            peak_price[mint] = price
        held = state.slot - entry_slot.get(mint, state.slot)
        take_profit = price >= entry * (1.0 + TAKE_PROFIT)
        stop_loss = price <= entry * (1.0 - STOP_LOSS)
        trailing = price <= peak_price[mint] * (1.0 - TRAIL)
        timed_out = held >= MAX_HOLD_SLOTS
        if take_profit or stop_loss or trailing or timed_out:
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                }
            )

    # ---- entries: one fresh coin per batch event, in batch order ----
    # Stop entering once the trip budget is used: the rest stays in cash.
    if round_trips < MAX_ROUND_TRIPS:
        free = state.free_cash_lamports()
        slots = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
        for event in batch["events"]:
            if len(orders) >= max_orders or slots <= 0:
                break
            mint = event["mint"]
            if event["event"] == "CreateEvent":
                if mint not in created_slot:
                    created_slot[mint] = int(event["slot"])
                continue
            if mint in decided or mint in state.positions or mint in pending_buys:
                continue
            born = created_slot.get(mint)
            if born is None:
                # No CreateEvent seen for this mint (created before the window):
                # never trade a coin whose birth we did not witness.
                decided[mint] = True
                continue
            if state.slot - born > ENTRY_WINDOW_SLOTS:
                decided[mint] = True
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                decided[mint] = True
                continue
            cap = state.max_buy_lamports(mint)
            if cap < MIN_CAP_LAMPORTS:
                continue  # cap still too small: wait for the next batch
            amount = STAKE_LAMPORTS if STAKE_LAMPORTS < cap else cap
            if free < amount + tx_fee:
                continue
            decided[mint] = True
            orders.append(
                {
                    "side": "buy",
                    "mint": mint,
                    "quote_lamports": amount,
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                }
            )
            free -= amount + tx_fee
            slots -= 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
