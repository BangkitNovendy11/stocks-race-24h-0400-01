"""stocks-race-24h-0400-01: tokenized-stock momentum bot (NVDAX/QQQX/SPYX/TSLAX).

Strategy (all signals in integer basis points, no floats, no clock, no network):
- CORE: one gated buy per symbol (20% of equity) once the 240-bar return reaches
  +30 bps, i.e. only once a real multi-hour uptrend is under way. Exits on a
  momentum fade (60-bar return <= 0 after a 360-bar minimum hold) or a wide
  300 bps trailing stop from the lot's peak close.
- RIDER (NVDAX only): +20% when the 60-bar return reaches +100 bps while the
  240-bar return is >= 0 and the close is above its 240-bar average. NVDA's
  1-minute returns are positively autocorrelated and a 60-bar momentum burst
  carries ~+66 bps over the next 60 bars on the dev window. Exits after a
  60-bar hold or a 30-bar fade.
- RIDER2: +12.5% more while the rider is held and the 60-bar return reaches
  +150 bps (stronger momentum, same exit rule).
- DIP (TSLAX only): $50 on a 5-bar dip of -30 bps or more above its 120-bar
  average; exits at +60 bps take-profit, -40 bps stop, or a 60-bar hold.
- Portfolio stop: flatten everything if equity falls 200 bps below its peak.

Lot bookkeeping is driven by fills keyed by client_id: every order gets a
strategy-assigned id, and the fill for that id updates exactly the lot it
targeted. Exit decisions never mutate lots; only fills do, so a rejected exit
re-fires next bar instead of losing the position record.

Dev grade (grade-local, exact simulator): net PnL +$17.28, 27 trades, max
drawdown 0.8%, fees $3.42. Buy-and-hold on the same window makes +$1.96 and
the momentum baseline loses -$36.40.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMS = ("NVDAX", "QQQX", "SPYX", "TSLAX")
SLIP = 200  # max_slippage_bps on every order

PARAMS = dict(
    core_bar=2,
    core_size_bps=2000,
    core_enter_bps=30,
    core_min_hold=360,
    core_fade_bps=0,
    core_trail_bps=300,
    rider_syms=("NVDAX",),
    rider_enter_bps=100,
    rider_long_bps=0,
    rider_size_bps=2000,
    rider2_enter_bps=150,
    rider2_size_bps=1250,
    rider_hold=60,
    rider_fade_bps=-40,
    rider_cooldown=10,
    dip_on=True,
    dip_syms=("TSLAX",),
    dip_bps=30,
    dip_size=50_000_000,
    max_dips=2,
    dip_tp_bps=60,
    dip_sl_bps=40,
    dip_hold=60,
    port_stop_bps=200,
)


def sma(closes, n):
    if len(closes) < n:
        return None
    return sum(closes[-n:]) // n


def ret_bps(closes, n):
    if len(closes) <= n:
        return None
    return (closes[-1] - closes[-1 - n]) * 10000 // closes[-1 - n]


class Bot:
    def __init__(self, params):
        self.p = params
        # lots per symbol: list of {kind, qty, entry, entry_i, peak}
        self.lots = {s: [] for s in SYMS}
        self.core_done = {s: False for s in SYMS}
        self.last_exit_i = {s: -10**9 for s in SYMS}
        self.peak_equity = None
        self.stopped_out = False
        self._cid = 0
        self.pending_buys = {}  # client_id -> (symbol, kind)
        self.pending_sells = {}  # client_id -> (symbol, lot)

    def _next_id(self):
        self._cid += 1
        return "c%d" % self._cid

    def _lot(self, s, kind):
        for lot in self.lots[s]:
            if lot["kind"] == kind:
                return lot
        return None

    def _reconcile(self, state):
        """Fold this batch's filled orders into lot bookkeeping."""
        for f in state["fills"]:
            cid = f.get("client_id")
            s = f["symbol"]
            if f["side"] == "buy" and cid in self.pending_buys:
                _, kind = self.pending_buys.pop(cid)
                lot = self._lot(s, kind)
                if lot is None:
                    lot = {"kind": kind, "qty": 0, "entry": f["price"], "entry_i": state["i"], "peak": f["price"]}
                    self.lots[s].append(lot)
                lot["qty"] += f["qty"]
            elif f["side"] == "sell" and cid in self.pending_sells:
                _, lot = self.pending_sells.pop(cid)
                lot["qty"] -= f["qty"]
                if lot["qty"] <= 0:
                    self.lots[s] = [x for x in self.lots[s] if x is not lot]
        # A buy with no fill by now was rejected (decision or fill): drop its record.
        self.pending_buys = {}

    def _buy(self, orders, s, kind, amount):
        cid = self._next_id()
        orders.append({"side": "buy", "symbol": s, "notional_quote_units": amount,
                       "max_slippage_bps": SLIP, "client_id": cid})
        self.pending_buys[cid] = (s, kind)
        return amount

    def _sell_lot(self, orders, s, lot):
        cid = self._next_id()
        orders.append({"side": "sell", "symbol": s, "qty": lot["qty"],
                       "max_slippage_bps": SLIP, "client_id": cid})
        self.pending_sells[cid] = (s, lot)

    def _sell_all(self, orders, s):
        for lot in list(self.lots[s]):
            self._sell_lot(orders, s, lot)

    def _size(self, state, s, c, bps, spent):
        """Buy size in quote units: bps of equity, capped by cash left this
        reply and by the 50% per-symbol weight cap (room = half of equity
        minus the value already held)."""
        size = state["equity"] * bps // 10000
        size = min(size, state["cash"] - spent)
        held_val = state["value"](s, state["qty"][s], c)
        size = min(size, state["equity"] // 2 - held_val)
        return size

    def decide(self, state):
        p = self.p
        i = state["i"]
        closes = state["closes"]
        cash = state["cash"]
        equity = state["equity"]
        qty = state["qty"]
        self._reconcile(state)
        orders = []
        if self.peak_equity is None:
            self.peak_equity = equity
        self.peak_equity = max(self.peak_equity, equity)

        if p.get("port_stop_bps") and not self.stopped_out and (self.peak_equity - equity) * 10000 // self.peak_equity > p["port_stop_bps"]:
            self.stopped_out = True
            for s in SYMS:
                self._sell_all(orders, s)
            return orders
        if self.stopped_out:
            return []

        spent = 0
        for s in SYMS:
            cl = closes[s]
            if len(cl) < 3:
                continue
            c = cl[-1]
            core = self._lot(s, "core")
            rider = self._lot(s, "rider")
            for lot in self.lots[s]:
                lot["peak"] = max(lot["peak"], c)

            exited = False
            # --- exits, per lot (only fills clear lots, never the decision) ---
            for lot in list(self.lots[s]):
                kind = lot["kind"]
                age = i - lot["entry_i"]
                if kind in ("core", "topup"):
                    r60 = ret_bps(cl, 60)
                    trail = (lot["peak"] - c) * 10000 // lot["peak"] if lot["peak"] else 0
                    if (age >= p["core_min_hold"] and r60 is not None and r60 <= p["core_fade_bps"]) or trail >= p["core_trail_bps"]:
                        self._sell_lot(orders, s, lot)
                        self.last_exit_i[s] = i
                        exited = True
                elif kind in ("rider", "rider2"):
                    r30 = ret_bps(cl, 30)
                    if age >= p["rider_hold"] or (r30 is not None and r30 <= p["rider_fade_bps"]):
                        self._sell_lot(orders, s, lot)
                        self.last_exit_i[s] = i
                        exited = True
                elif kind == "dip":
                    gain = (c - lot["entry"]) * 10000 // lot["entry"]
                    if gain >= p["dip_tp_bps"] or gain <= -p["dip_sl_bps"] or age >= p["dip_hold"]:
                        self._sell_lot(orders, s, lot)
                        exited = True
            if exited:
                continue

            # --- initial core buy (once; waits for 240-bar return >= core_enter_bps) ---
            if not self.core_done[s] and i >= p["core_bar"]:
                r240 = ret_bps(cl, 240)
                gated = p.get("core_enter_bps") is not None and (r240 is None or r240 < p["core_enter_bps"])
                if not gated:
                    self.core_done[s] = True
                    size = self._size(state, s, c, p["core_size_bps"], spent)
                    if size >= 1_000_000:
                        self._buy(orders, s, "core", size)
                        spent += size
                    continue

            # --- momentum rider entry (NVDAX) ---
            if (
                s in p["rider_syms"]
                and rider is None
                and i - self.last_exit_i[s] >= p["rider_cooldown"]
            ):
                r60 = ret_bps(cl, 60)
                r240 = ret_bps(cl, 240)
                s_long = sma(cl, 240)
                if (
                    r60 is not None
                    and r60 >= p["rider_enter_bps"]
                    and (r240 is None or r240 >= p["rider_long_bps"])
                    and (s_long is None or c >= s_long)
                ):
                    size = self._size(state, s, c, p["rider_size_bps"], spent)
                    if size >= 1_000_000:
                        self._buy(orders, s, "rider", size)
                        spent += size
                        continue

            # --- rider top-up: stronger momentum while the rider is held ---
            rider2 = self._lot(s, "rider2")
            if (
                s in p["rider_syms"]
                and rider is not None
                and rider2 is None
                and p.get("rider2_size_bps", 0) > 0
            ):
                r60 = ret_bps(cl, 60)
                if r60 is not None and r60 >= p["rider2_enter_bps"]:
                    size = self._size(state, s, c, p["rider2_size_bps"], spent)
                    if size >= 1_000_000:
                        self._buy(orders, s, "rider2", size)
                        spent += size
                        continue

            # --- dip entry (TSLAX) ---
            if p["dip_on"] and s in p["dip_syms"]:
                r5 = ret_bps(cl, 5)
                s_long = sma(cl, 120)
                n_dips = sum(1 for x in self.lots[s] if x["kind"] == "dip")
                if (
                    r5 is not None
                    and r5 <= -p["dip_bps"]
                    and (s_long is None or c >= s_long)
                    and n_dips < p["max_dips"]
                ):
                    size = min(p["dip_size"], cash - spent)
                    held_val = state["value"](s, qty[s], c)
                    size = min(size, state["equity"] // 2 - held_val)
                    if size >= 1_000_000:
                        self._buy(orders, s, "dip", size)
                        spent += size
        return orders


BOT = Bot(PARAMS)
HIST = {s: [] for s in SYMS}


def on_batch(state, batch):
    # Build the close history (only for symbols that have a bar this batch;
    # a symbol with no bar keeps its previous close, unduplicated).
    for bar in batch.get("bars", []):
        sym = bar.get("symbol")
        if sym in HIST:
            HIST[sym].append(int(bar["c"]))
    if state.warming_up:
        return []
    fills = []
    for f in batch.get("fills", []):
        if f.get("status") != "filled":
            continue
        fills.append({
            "symbol": f["symbol"],
            "side": f["side"],
            "qty": int(f["qty"]),
            "price": int(f["price"]),
            "client_id": f.get("client_id"),
        })
    qty = {}
    for s in SYMS:
        holding = state.positions.get(s)
        qty[s] = holding.qty if holding is not None else 0
    st = {
        "i": state.seq,
        "closes": HIST,
        "cash": state.cash,
        "equity": state.equity,
        "qty": qty,
        "fills": fills,
        "value": state.value,
    }
    return BOT.decide(st)


makefun_bars.run(on_batch)
