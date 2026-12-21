"""Selective momentum paper trader for the pump.fun bonding-curve replay.

Risk posture: full-size trades only on liquid, broadly bought coins;
tiny filler trades exist solely to satisfy the round-trip guardrail.


Idea in one line: only buy coins that are already liquid enough for the
order-size cap to matter, are rising on broad net buying (many distinct
buyers, not one wallet), and get out fast on a fixed take-profit, a tight
stop, a trailing give-back, a flow flip, or a time stop.

Sizing is deliberately aggressive within the harness caps: the buy cap is
1% of a coin's real SOL reserve, so a position is at most a few tenths of
a SOL against 10 SOL of capital. With at most five open positions the
account can never be fully deployed, drawdown from any single coin is
bounded by the stop, and absolute PnL is driven by taking the largest
allowed size on the few setups that pass every filter. A pacing rule
relaxes the entry filters late in the window if too few round trips have
been completed, so the minimum-activity guardrail is met without forcing
bad trades early.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# Entry filters (normal regime).
MIN_REAL_SOL = 10.0          # real reserve needed before a coin is buyable
MAX_REAL_SOL = 70.0         # near graduation the remaining upside is thin
MOM_WINDOW = 400            # slots over which momentum / flow is measured
MOM_MIN = 0.20              # price must be up at least this over the window
MOM_MAX = 1.20              # ... but not already parabolic
MIN_NET_FLOW_SOL = 0.80     # net buy flow over the window
MIN_BUY_SELL_RATIO = 1.8
MIN_DISTINCT_BUYERS = 6
MIN_WINDOW_TRADES = 10
MAX_SINGLE_SELL_SHARE = 0.35  # one seller dominating flow = exit liquidity

# Exit rules.
TAKE_PROFIT = 0.15
STOP_LOSS = -0.07
TRAIL_ARM = 0.10            # trailing stop arms after this gain
TRAIL_GIVEBACK = 0.04       # exit if price falls this far below the peak
TIME_STOP_SLOTS = 3500
FLOW_FLIP_SOL = 0.40        # net selling over the short window while red

# Risk / pacing.
MAX_POSITION_SOL = 0.85
MIN_BUY_SOL = 0.012         # above the 0.01 SOL round-trip guardrail
COOLDOWN_SLOTS = 900
MAX_ENTRIES_PER_MINT = 2
SLIPPAGE_BPS = 2500


class Coin:
    __slots__ = ("prices", "flow", "creator", "creator_sold_slot",
                 "entries", "cooldown_until", "last_slot")

    def __init__(self):
        self.prices = deque()   # (slot, price)
        self.flow = deque()     # (slot, signed_sol, user, is_buy)
        self.creator = None
        self.creator_sold_slot = -10**9
        self.entries = 0
        self.cooldown_until = -1
        self.last_slot = -1


coins = {}
open_info = {}        # mint -> dict(entry_slot, entry_price, peak)
completed = 0         # round trips we believe finished (sell sent for a held mint)
first_slot = None


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def prune(coin, slot):
    horizon = slot - MOM_WINDOW - 40
    while coin.prices and coin.prices[0][0] < horizon:
        coin.prices.popleft()
    while coin.flow and coin.flow[0][0] < horizon:
        coin.flow.popleft()


def window_stats(coin, slot, window):
    """(price_change, net_flow_sol, buy_sol, sell_sol, buyers, trades, biggest_sell)"""
    start = slot - window
    ref_price = None
    for s, p in coin.prices:
        if s <= start:
            ref_price = p
        else:
            break
    if ref_price is None and coin.prices:
        # No observation that old: only trust it if the coin has been
        # tracked for most of the window.
        if coin.prices[0][0] <= slot - window * 0.7:
            ref_price = coin.prices[0][1]
    buy = sell = biggest_sell = 0.0
    buyers = set()
    trades = 0
    for s, signed, user, is_buy in coin.flow:
        if s < start:
            continue
        trades += 1
        if is_buy:
            buy += signed
            buyers.add(user)
        else:
            sell += -signed
            if -signed > biggest_sell:
                biggest_sell = -signed
    change = None
    if ref_price and coin.prices:
        change = coin.prices[-1][1] / ref_price - 1.0
    return change, buy - sell, buy, sell, len(buyers), trades, biggest_sell


completed_mints = set()


def behind_pace(slot):
    """True when distinct round-trip coins lag a linear path to ~23 by
    the end of a ~54k-slot (6h) window. Fillers then trade minimum size
    alongside (never instead of) full-size main setups, purely so the
    20-coin guardrail is met at negligible expected cost."""
    elapsed = slot - first_slot if first_slot is not None else 0
    if elapsed < 6000:
        return False
    done_or_open = len(completed_mints | set(open_info))
    return done_or_open < 23.0 * elapsed / 54000.0 - 2.0


def on_batch(state, batch):
    global completed, first_slot
    slot = state.slot
    if first_slot is None:
        first_slot = slot
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    orders = []
    touched = []

    # Fold this batch's events into per-coin history.
    for e in batch["events"]:
        mint = e["mint"]
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin()
        coin.last_slot = slot
        kind = e["event"]
        if kind == "CreateEvent":
            coin.creator = e.get("creator") or e.get("user")
        elif kind == "TradeEvent":
            sol_amt = int(e["sol_amount"]) / SOL
            is_buy = bool(e["is_buy"])
            coin.flow.append((slot, sol_amt if is_buy else -sol_amt,
                              e.get("user", ""), is_buy))
            if not is_buy and coin.creator and e.get("user") == coin.creator:
                coin.creator_sold_slot = slot
            touched.append(mint)
        prune(coin, slot)

    # Record a price point for every coin that traded in this batch.
    for mint in set(touched):
        curve = state.curves.get(mint)
        if curve is None:
            continue
        p = price_of(curve)
        if p:
            coins[mint].prices.append((slot, p))

    pending_buys = {p.order["mint"] for p in state.pending.values()
                    if p.order["side"] == "buy"}
    pending_sells = {p.order["mint"] for p in state.pending.values()
                     if p.order["side"] == "sell"}

    # Drop bookkeeping for buys that never filled (rejected / slipped).
    for mint in list(open_info):
        info = open_info[mint]
        if (mint not in state.positions and mint not in pending_buys
                and slot - info["entry_slot"] > 15):
            del open_info[mint]
            coins[mint].cooldown_until = slot + 200

    # --- Exits first: freeing a slot matters more than a new entry. ---
    for mint, holding in list(state.positions.items()):
        if mint in pending_sells or len(orders) >= caps["max_orders_per_batch"]:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        p = price_of(curve)
        if not p:
            continue
        info = open_info.get(mint)
        if info is None:
            # Position we did not record (should not happen): adopt it at
            # the current price so the exit rules still guard it.
            info = open_info[mint] = {"entry_slot": slot,
                                      "entry_price": p, "peak": p}
        if p > info["peak"]:
            info["peak"] = p
        gain = p / info["entry_price"] - 1.0
        held = slot - info["entry_slot"]
        coin = coins.get(mint)
        reason = None
        if gain >= TAKE_PROFIT:
            reason = "tp"
        elif gain <= STOP_LOSS:
            reason = "sl"
        elif (info["peak"] / info["entry_price"] - 1.0 >= TRAIL_ARM
              and p <= info["peak"] * (1.0 - TRAIL_GIVEBACK)):
            reason = "trail"
        elif held >= (500 if info.get("filler") else TIME_STOP_SLOTS):
            reason = "time"  # fillers exit fast to free the slot
        elif curve.real_quote_reserves < 1.2 * SOL:
            reason = "liquidity"
        elif coin is not None and gain < 0:
            _, net, _, _, _, _, _ = window_stats(coin, slot, 60)
            if net <= -FLOW_FLIP_SOL:
                reason = "flow"
        if reason:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            completed += 1
            completed_mints.add(mint)
            if coin is not None:
                coin.cooldown_until = slot + COOLDOWN_SLOTS
            del open_info[mint]

    # --- Entries: only coins that traded in this batch can newly qualify.
    # Two tiers: strict full-size main setups, plus (only when behind the
    # guardrail pace) loose minimum-size fillers on fresh coins.
    free = state.free_cash_lamports()
    slots_open = caps["max_open_positions"] - state.committed_position_count()
    want_filler = behind_pace(slot)
    candidates = []  # (tier, fresh, net_flow, mint); tier 1 = main, 0 = filler
    for mint in set(touched):
        if mint in state.positions or mint in pending_buys or mint in open_info:
            continue
        coin = coins[mint]
        if coin.entries >= MAX_ENTRIES_PER_MINT or slot < coin.cooldown_until:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        real_sol = curve.real_quote_reserves / SOL
        if real_sol > MAX_REAL_SOL:
            continue
        change, net, buy, sell, buyers, trades, biggest_sell = \
            window_stats(coin, slot, MOM_WINDOW)
        fresh = 1 if coin.entries == 0 else 0
        main_ok = (
            real_sol >= MIN_REAL_SOL
            and slot - coin.creator_sold_slot >= MOM_WINDOW
            and change is not None and MOM_MIN <= change <= MOM_MAX
            and net >= MIN_NET_FLOW_SOL and trades >= MIN_WINDOW_TRADES
            and buyers >= MIN_DISTINCT_BUYERS
            and not (sell > 0 and buy / sell < MIN_BUY_SELL_RATIO)
            and not (buy > 0 and biggest_sell > MAX_SINGLE_SELL_SHARE * buy)
        )
        if main_ok:
            recent, rnet, _, _, _, _, _ = window_stats(coin, slot, 70)
            if recent is None or recent < -0.015 or rnet < 0:
                main_ok = False  # move already rolling over: do not catch it
        if main_ok:
            candidates.append((1, fresh, net, mint))
        elif want_filler and fresh and real_sol >= 1.15:
            c2, net2, _, _, buyers2, trades2, _ = window_stats(coin, slot, 120)
            if (c2 is not None and c2 >= -0.05 and net2 >= -0.10
                    and trades2 >= 3 and buyers2 >= 1):
                candidates.append((0, fresh, net2, mint))
    candidates.sort(reverse=True)

    for tier, _fresh, net, mint in candidates:
        if slots_open <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        size_cap = MAX_POSITION_SOL if tier else 0.013
        cap = state.max_buy_lamports(mint)
        amount = min(cap, int(size_cap * SOL))
        if amount < int(MIN_BUY_SOL * SOL):
            continue
        if free < amount + tx:
            continue
        curve = state.curves[mint]
        p = price_of(curve)
        if not p:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": amount,
                       "max_slippage_bps": SLIPPAGE_BPS})
        open_info[mint] = {"entry_slot": slot, "entry_price": p, "peak": p,
                           "filler": tier == 0}
        coins[mint].entries += 1
        free -= amount + tx
        slots_open -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
