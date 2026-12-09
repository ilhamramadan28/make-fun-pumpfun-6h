"""Pump.fun 6H paper bot: early-traction momentum flip.

Strategy, written fresh for the agent-fun/replay/v2 protocol (hello, then one
batch per slot; the bot answers each batch with its orders, at most
max_orders_per_batch per reply):

- Watch every new coin from its CreateEvent. Buy only once it shows real
  traction: price up 110% from its first-seen price within 100 slots of
  creation, at least 5 trades, at least 10 SOL of real reserves behind
  the move, size cap at least 0.02 SOL, and still near its peak. Stake
  is 0.05 SOL per coin, one buy per coin, no pyramiding: a pump that
  keeps running is exited by the take-profit, not chased with adds.
- Sell the whole position on the first of: take-profit (+20%), stop-loss
  (-3%), or after 80 slots held. The dev window shows a pump runs on
  for a few slots after the trigger and then fades, so the flip is
  quick; trailing stops and fade exits were tried on the dev window and
  cut winners early, so they stay off.
- The entry price is corrected to the curve price when the buy fill is
  reported: fills land 2 slots after the decision and a pumping coin runs
  in those 2 slots, so the decision-time price is not what was paid.
  Slippage is wide (50% buy / 30% sell) because a tight cap rejects
  most good fills outright for the same reason.
- Never hold more than 5 coins, so slots free up and the bot can cycle
  through the 20+ distinct mints the guardrails require.
- Guardrail pacing is off: main positions already clear 20 distinct
  coins on the dev window, and probe round trips only bleed fees.
- Deterministic: no clock, no environment reads, no unseeded random;
  every decision follows from the batch stream in wire order, iterating
  only insertion-ordered dicts and lists.

Run by the grader as: PYTHONHASHSEED=0 python3 -P -s /bot/main.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL
CURVE_FEE = 0.0125  # protocol 95 bps + creator 30 bps per leg

# Entry: early traction.
ENTRY_RISE = 2.10
MAX_RISE_SLOTS = 100
MIN_TRADES = 5
MIN_REAL_SOL = 10.0
MIN_CAP_SOL = 0.02
STAKE_SOL = 0.05
MIN_BUY_SOL = 0.01
MAX_EXPOSURE_SOL = 6.0
MAX_MAIN = 5
# Slippage: wide, fills land 2 slots after the decision.
BUY_SLIPPAGE_BPS = 5000
SELL_SLIPPAGE_BPS = 3000
# Exits.
TAKE_PROFIT = 1.20
STOP_LOSS = 0.03
TRAIL = 0.15
TRAIL_ARM = 0.08
FADE_WINDOW = 15
FADE_NET_SOL = -1.0
BIG_SELL_SOL = 1000.0
MAX_HOLD = 80
COOLDOWN = 150
MAX_ENTRIES = 1  # one buy per coin ever: re-entries chase an already-pumped coin and lose
# Guardrail pacing.
TARGET_COINS = 25
TARGET_FILLS = 240
PACE_SECS = 14400
PROBE_SOL = 0.01
MAX_PROBES = 0  # main positions already clear 20 coins; probes only bleed fees

# mint -> {"created": slot|None, "first_price": float, "first_slot": int,
#          "peak": float, "trades": int, "entries": int, "last_exit": slot,
#          "flow": [(slot, signed_sol)]}; coins seen, not yet decided.
tapes = {}
# mint -> {"opened": slot, "peak": sol, "invested": sol, "exiting": bool,
#          "filled": bool, "entry_price": float, "last_value": sol}
held = {}
# mint -> bool (False while buying, True once selling): probe round trips.
probes = {}
my_fills = 0
my_coins = set()
first_time = None
last_time = None


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = {"created": None, "first_price": 0.0, "first_slot": 0, "peak": 0.0,
             "trades": 0, "entries": 0, "last_exit": -10 ** 12, "flow": []}
        tapes[mint] = t
    return t


def flow(t, now, w):
    """Net recorded SOL (buys minus sells) over the last w slots."""
    net = 0.0
    for slot, signed in reversed(t["flow"]):
        if slot <= now - w:
            break
        net += signed
    return net


def on_batch(state, batch):
    global my_fills, first_time, last_time
    now = batch["slot"]
    big_sell = set()
    traded = []
    for f in batch["fills"]:
        if f["status"] == "filled" and not str(f["client_id"]).startswith("_"):
            my_fills += 1
            my_coins.add(f["mint"])
    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        mint = e["mint"]
        if e["event"] == "CreateEvent":
            t = tape_of(mint)
            t["created"] = e["slot"]
            curve = state.curves.get(mint)
            if curve is not None:
                p = price_of(curve)
                t["first_price"] = p
                t["first_slot"] = e["slot"]
                t["peak"] = p
        elif e["event"] == "TradeEvent":
            t = tape_of(mint)
            t["trades"] += 1
            sol = int(e["sol_amount"]) / SOL
            t["flow"].append((e["slot"], sol if e["is_buy"] else -sol))
            curve = state.curves.get(mint)
            if curve is not None:
                p = price_of(curve)
                if p > t["peak"]:
                    t["peak"] = p
            if mint not in traded:
                traded.append(mint)
            if not e["is_buy"] and sol >= BIG_SELL_SOL:
                big_sell.add(mint)
        else:  # CompleteEvent
            tapes.pop(mint, None)
    for mint in traded:
        t = tapes.get(mint)
        if t is None:
            continue
        cut = 0
        while cut < len(t["flow"]) and t["flow"][cut][0] <= now - FADE_WINDOW - 5:
            cut += 1
        if cut:
            del t["flow"][:cut]

    marks = {}
    for m in batch["marks"]:
        marks[m["mint"]] = m
    pending_by_mint = {}
    for po in state.pending.values():
        pending_by_mint[po.order["mint"]] = pending_by_mint.get(po.order["mint"], 0) + 1

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / SOL

    # Fold this batch's fills back into our books: a rejected buy frees
    # the coin for a later retry; a filled buy corrects the entry price
    # to the current curve price, because the fill lands 2 slots after
    # the decision and a pumping coin runs in those 2 slots, so the
    # decision-time price is not what was paid; a sell fill (filled or
    # rejected) frees the pending-sell mark so the exit logic can decide
    # again.
    pending_sells = set()
    for po in state.pending.values():
        if po.order["side"] == "sell":
            pending_sells.add(po.order["mint"])
    for f in batch["fills"]:
        mint = f["mint"]
        if f["side"] == "buy" and f["status"] == "rejected":
            held.pop(mint, None)
        if f["side"] == "buy" and f["status"] == "filled":
            curve = state.curves.get(mint)
            if curve is not None and mint in held:
                held[mint]["entry_price"] = price_of(curve)
        if f["side"] == "sell":
            pending_sells.discard(mint)

    # Drop entry records for coins we no longer hold and have no buy in
    # flight for (sold, completed, or flattened at the end).
    pending_buys = {po.order["mint"] for po in state.pending.values() if po.order["side"] == "buy"}
    for mint in list(held):
        if mint not in state.positions and mint not in pending_buys:
            held.pop(mint, None)

    # Exits first: take profit, stop loss, trailing stop, fade, big sell,
    # or time exit on held positions.
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                held.pop(mint, None)
                t = tape_of(mint)
                if h["filled"]:
                    t["last_exit"] = now
                else:
                    t["entries"] -= 1
            continue
        h["filled"] = True
        if curve is None or curve.complete:
            continue
        mk = marks.get(mint)
        vq = int(mk["virtual_quote_reserves"]) if mk else curve.virtual_quote_reserves
        vt = int(mk["virtual_token_reserves"]) if mk else curve.virtual_token_reserves
        tokens = pos.token_amount
        value = ((tokens * vq) / (vt + tokens) / SOL) * (1 - CURVE_FEE) - tx
        cost = pos.cost_lamports / SOL
        if value > h["peak"]:
            h["peak"] = value
        h["last_value"] = value
        t = tape_of(mint)
        exit_now = h["exiting"]
        if not exit_now and value >= cost * TAKE_PROFIT:
            exit_now = True
        if not exit_now and value <= cost * (1 - STOP_LOSS):
            exit_now = True
        # No trailing stop, no fade exit, no big-sell exit: the dev window
        # shows they cut winners early and cost more than they save.
        # Exits are take-profit, stop-loss, or the time limit only.
        if not exit_now and now - h["opened"] > MAX_HOLD:
            exit_now = True
        if not exit_now:
            continue
        h["exiting"] = True
        if mint in pending_sells:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIPPAGE_BPS})

    # Probe round trips: sell the whole probe as soon as its buy has landed.
    for mint in list(probes):
        selling = probes[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                probes.pop(mint, None)
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                       "max_slippage_bps": SELL_SLIPPAGE_BPS})
        if not selling:
            probes[mint] = True

    # Entries: only coins that traded in this batch get re-checked, so the
    # work per batch stays proportional to the batch, not the whole list.
    free = state.free_cash_lamports() / SOL
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    main_left = MAX_MAIN - len(held)
    exposure = 0.0
    for mint, h in held.items():
        pos = state.positions.get(mint)
        exposure += max(h["invested"], (pos.cost_lamports / SOL) if pos is not None else 0.0)
    if slots_left > 0:
        for mint in traded:
            if len(orders) >= cap or slots_left <= 0 or main_left <= 0:
                break
            t = tapes.get(mint)
            if t is None or mint in held or mint in probes or mint in state.positions:
                continue
            if t["entries"] >= MAX_ENTRIES or now - t["last_exit"] < COOLDOWN:
                continue
            if t["created"] is None or now - t["first_slot"] > MAX_RISE_SLOTS:
                continue
            if t["trades"] < MIN_TRADES:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            p = price_of(curve)
            if t["first_price"] <= 0 or p < t["first_price"] * ENTRY_RISE:
                continue
            # Only buy while the coin still holds near its peak: a coin
            # that pumped then already dumped back is weakness, not
            # momentum, even if it is still above its first price.
            if p < t["peak"] * 0.97:
                continue
            # Only coins with real money behind them: >= 10 SOL of real
            # reserves means the move is not one wallet's snipe.
            if curve.real_quote_reserves / SOL < MIN_REAL_SOL:
                continue
            cap_sol = state.max_buy_lamports(mint) / SOL
            if cap_sol < MIN_CAP_SOL:
                continue
            amount = min(cap_sol, STAKE_SOL, MAX_EXPOSURE_SOL - exposure)
            if amount > free - tx:
                amount = free - tx
            if amount < MIN_BUY_SOL:
                continue
            orders.append({"side": "buy", "mint": mint, "quote_lamports": int(amount * SOL),
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            held[mint] = {"opened": now, "peak": 0.0, "invested": amount, "exiting": False,
                          "filled": False, "entry_price": p, "last_value": 0.0}
            t["entries"] += 1
            slots_left -= 1
            main_left -= 1
            free -= amount + tx
            exposure += amount

    # Guardrail pacing: open a probe when fills or coins lag the pace.
    if len(probes) < MAX_PROBES and slots_left > 0 and first_time is not None and last_time is not None:
        pace = min(1.0, (last_time - first_time) / PACE_SECS)
        need_coins = len(my_coins) < -(-TARGET_COINS * pace // 1)
        need_fills = my_fills < -(-TARGET_FILLS * pace // 1)
        if need_coins or need_fills:
            min_rq = (PROBE_SOL * 10000) / state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap or len(probes) >= MAX_PROBES:
                    break
                if mint in held or mint in probes or mint in pending_by_mint or mint in state.positions:
                    continue
                if need_coins and not need_fills and mint in my_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / SOL < min_rq * 1.5:
                    continue
                if free < PROBE_SOL + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint, "quote_lamports": int(PROBE_SOL * SOL),
                               "max_slippage_bps": BUY_SLIPPAGE_BPS})
                probes[mint] = False
                free -= PROBE_SOL + tx

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
