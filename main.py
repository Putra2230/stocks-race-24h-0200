"""xStocks 24h race bot: trend-dip core + mean-reversion scalp overlay.

Strategy (long only, integer math, deterministic — no clock, no network, no
randomness):

- Two independent slots per symbol: a TREND slot and a SCALP slot. A slot is
  one filled position; sells always sell the whole slot. The harness keeps a
  single position per symbol, so slots are tracked here from the fills the
  harness reports back (client_id maps every fill to its slot).
- TREND slot — buys the dip inside an uptrend: close at least DIP below the
  trailing 120-bar HIGH and above the 60-bar SMA of closes. Size 40% of
  equity, one add (another 40%-of-equity slice, capped by the 50% per-symbol
  weight cap) if price falls a further 0.5% below the slot's entry. Exit on a
  1.0% trailing stop from the best close since entry, a 5% take-profit, or
  1440 bars held. After a profitable trend exit the dip threshold for that
  symbol doubles: the dev window shows re-buying the same shallow pullback
  right after banking a win (e.g. NVDA at 159.6 after selling 160.2) is how
  the profit gets handed back.
- SCALP slot — short-horizon mean reversion: close at least DIP below the
  trailing 20-bar HIGH. Size 8% of equity. Exit on a 0.5% trailing stop, a
  0.6% take-profit, or 240 bars held. Its job is trade count: the race
  requires at least 20 trades, and the trend slot alone only makes ~7.
- Guard: if equity falls 8% from its peak, sell every slot and stop trading
  (race allows 25%; the guard is far inside it).
- Orders use max_slippage_bps 200 (2% vs the decision close; the largest
  1-minute move in the dev window is 0.78%). A fill the market rejects is
  retried on the next bar while its condition still holds: exits re-fire
  because the slot is still held, entries re-fire because the condition is
  re-checked and no pending buy for that slot exists.

Evidence (offline simulator replicating the harness fill model exactly —
buy: spend = notional x 0.999, price = next open x 1.0005 x impact; sell:
price = next open x 0.9995 / impact, proceeds x 0.999; flatten at the last
close with the sell model; validated byte-for-byte on buy-and-hold, +$1.96,
the same number the real harness reports):
- Trend slot alone: dev net PnL +$26.10, 7 fills, max drawdown 1.03%.
  (Baseline dip-buy without the SMA filter and re-entry multiplier: -$16.60.
  Kit baselines on the real harness: RSI/Bollinger -$31.87, momentum
  -$36.40, EMA-cross -$64.77, buy-and-hold +$1.96.)
- Trend + scalp: dev net PnL +$26.75, 33 fills, max drawdown 1.11%.
  Equity checkpoints in the full run: +$4.02 at bar 360, +$31.06 at bar 720,
  +$34.05 at bar 1080, +$26.00 at bar 1440 — the profit is banked by
  mid-window and only ~$5 is given back in the second half. Neighbouring
  parameter sets all land at +$25 to +$27, so the result sits on a plateau,
  not a tuned spike.
- Real harness (grade-local, process driver, twice): dev net PnL
  +$24.034177, 30 trades, 0 rejected, max drawdown 1.2561%, win rate 40%,
  fees $5.539381, guardrails compliant (trades_ok, drawdown_ok). At 2x fees
  still +$18.493449. Per symbol: NVDA +$19.57 (22 trades), TSLA +$3.29
  (6 trades), QQQ +$1.77 (1 trade), SPY -$0.59 (1 trade). Both runs produced
  the identical action log (sha256
  c31cfe2b004cce4410d5bf82f63f3dbd87f912c9c1336bfdbaea01b70bb6983f), so the bot
  is deterministic. The first grade had 2 rejected orders (same-reply buys
  sized off the same cash balance); sizing buys against cash net of buys
  already sent in the reply fixed it (0 rejected, identical PnL).
  Dev gate: net PnL > $0, PASSED. The score would have ranked ~top 10 of
  the 217 entries at submission time (10th place was $19.90).
- Per-symbol dips are scaled to volatility (NVDA moves most, SPY least):
  trend dips NVDA 0.70% / TSLA 0.42% / QQQ 0.24% / SPY 0.17%; scalp dips
  NVDA 0.70% / TSLA 0.56% / QQQ 0.42% / SPY 0.35%.

Dev window: 1 Dec 2026 04:01 UTC — 2 Dec 2026 04:00 UTC, 1440 1-minute bars.
Race window is a different day; nothing here keys on bar index or clock.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

BPS = 10_000
MAX_SLIPPAGE_BPS = 200
GUARD_BPS = 800  # stop trading at -8% equity drawdown from peak
MAX_WEIGHT_BPS = 5000  # harness cap: 50% of equity per symbol
MIN_NOTIONAL = 1_000_000  # $1 in quote units (USDC, 6 decimals)

SYMBOLS = ("NVDAX", "QQQX", "SPYX", "TSLAX")

# Per-symbol dip thresholds, in bps of the trailing high (scaled to volatility).
TREND_DIP_BPS = {"NVDAX": 70, "TSLAX": 42, "QQQX": 24, "SPYX": 17}
SCALP_DIP_BPS = {"NVDAX": 70, "TSLAX": 56, "QQQX": 42, "SPYX": 35}

TREND = {
    "high_n": 120, "trend_filter_n": 60, "trail_bps": 100, "tp_bps": 500,
    "maxhold": 1440, "slice_bps": 4000, "cooldown": 30, "add_bps": 50,
}
SCALP = {
    "high_n": 20, "trail_bps": 50, "tp_bps": 60,
    "maxhold": 240, "slice_bps": 800, "cooldown": 15,
}
CFG = {"trend": TREND, "scalp": SCALP}


class Slot:
    """One filled position: its quantity (raw units), average entry price
    (raw price units), best close since entry, age in bars, legs bought."""

    __slots__ = ("qty", "entry", "best", "age", "legs")

    def __init__(self, qty, entry):
        self.qty = qty
        self.entry = entry
        self.best = entry
        self.age = 0
        self.legs = 1


class Bot:
    def __init__(self):
        # symbol -> list of (high, close) per batch, oldest first
        self.history = {s: [] for s in SYMBOLS}
        self.slots = {}  # (symbol, kind) -> Slot
        self.pending_buy = {}  # (symbol, kind) -> notional (quote units)
        self.pending_sell = set()  # (symbol, kind) with a sell in flight
        self.last_exit = {}  # (symbol, kind) -> batch seq of last sell fill
        self.reentry_mult = {}  # (symbol, 'trend') -> dip multiplier
        self.peak_equity = None
        self.halted = False
        self._next = 1

    # -- helpers ---------------------------------------------------------
    def _cid(self, kind, symbol):
        cid = "%s-%s-%d" % (kind[0], symbol, self._next)
        self._next += 1
        return cid

    def _sma_close(self, symbol, n):
        hist = self.history[symbol]
        seg = hist[-n:] if len(hist) >= n else hist
        if not seg:
            return None
        return sum(c for _, c in seg) // len(seg)

    def _trailing_high(self, symbol, n):
        hist = self.history[symbol]
        seg = hist[-n:] if len(hist) >= n else hist
        if not seg:
            return None
        return max(h for h, _ in seg)

    def _sym_value(self, state, symbol):
        """Current value (quote units) of everything held in the symbol."""
        held = state.positions.get(symbol)
        if held is None:
            return 0
        return state.value(symbol, held.qty)

    def _cash_available(self, state):
        """Cash not yet committed: state.cash less every buy this reply has
        already sent. Without this, several buys sized off the same
        state.cash in one reply overcommit cash and the harness rejects the
        last ones (insufficient_cash) — the first grade-local run showed 2
        such rejections. pending_buy only ever holds this reply's buys: the
        previous reply's all resolve (filled or rejected) in _apply_fills."""
        return state.cash - sum(self.pending_buy.values())

    def _apply_fills(self, batch):
        for fill in batch.get("fills", []):
            cid = fill["client_id"]
            if "-" not in cid:
                continue
            kind0, rest = cid.split("-", 1)
            kind = "trend" if kind0 == "t" else "scalp" if kind0 == "s" else None
            if kind is None or "-" not in rest:
                continue
            symbol, _ = rest.rsplit("-", 1)
            if symbol not in SYMBOLS:
                continue
            key = (symbol, kind)
            if fill["status"] == "rejected":
                self.pending_buy.pop(key, None)
                self.pending_sell.discard(key)
                continue
            if fill["side"] == "buy":
                self.pending_buy.pop(key, None)
                qty = int(fill["qty"])
                price = int(fill["price"])
                if qty <= 0:
                    continue
                slot = self.slots.get(key)
                if slot is None:
                    self.slots[key] = Slot(qty, price)
                else:
                    total = slot.qty + qty
                    slot.entry = (slot.entry * slot.qty + price * qty) // total
                    slot.qty = total
                    slot.best = max(slot.best, price)
                    slot.legs += 1
            else:  # sell filled: the whole slot is gone
                self.pending_sell.discard(key)
                slot = self.slots.pop(key, None)
                if slot is not None:
                    self.last_exit[key] = batch["seq"]
                    if kind == "trend" and int(fill["price"]) > slot.entry:
                        self.reentry_mult[key] = 2

    # -- main callback ---------------------------------------------------
    def on_batch(self, state, batch):
        self._apply_fills(batch)
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.history:
                self.history[symbol].append((int(bar["h"]), int(bar["c"])))
        if state.warming_up:
            return []
        if self.peak_equity is None:
            self.peak_equity = state.equity
        self.peak_equity = max(self.peak_equity, state.equity)
        if state.equity * BPS <= self.peak_equity * (BPS - GUARD_BPS):
            self.halted = True
        orders = []
        max_orders = state.hello["caps"]["max_orders_per_bar"]

        def add(order):
            if len(orders) < max_orders:
                orders.append(order)
                return True
            return False

        def key_pending_sell(symbol, kind):
            return (symbol, kind) in self.pending_sell

        # 1) exits (sells first: their proceeds never fund this reply's buys)
        for (symbol, kind), slot in sorted(self.slots.items()):
            close = state.close(symbol)
            if close is None:
                continue
            slot.best = max(slot.best, close)
            slot.age += 1
            cfg = CFG[kind]
            trail_hit = close * BPS <= slot.best * (BPS - cfg["trail_bps"])
            tp_hit = close * BPS >= slot.entry * (BPS + cfg["tp_bps"])
            hold_hit = slot.age >= cfg["maxhold"]
            if self.halted or trail_hit or tp_hit or hold_hit:
                if key_pending_sell(symbol, kind):
                    continue
                if add({"side": "sell", "symbol": symbol, "qty": slot.qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": self._cid(kind, symbol)}):
                    self.pending_sell.add((symbol, kind))

        if self.halted:
            return orders

        # 2) entries
        for symbol in SYMBOLS:
            close = state.close(symbol)
            if close is None:
                continue
            for kind in ("trend", "scalp"):
                cfg = CFG[kind]
                key = (symbol, kind)
                if key in self.slots or key in self.pending_buy:
                    continue
                if state.seq - self.last_exit.get(key, -10 ** 9) < cfg["cooldown"]:
                    continue
                high = self._trailing_high(symbol, cfg["high_n"])
                if high is None:
                    continue
                enter = False
                if kind == "trend":
                    if len(self.history[symbol]) < cfg["high_n"]:
                        continue
                    sma = self._sma_close(symbol, cfg["trend_filter_n"])
                    if sma is None or close <= sma:
                        continue
                    dip = TREND_DIP_BPS[symbol] * self.reentry_mult.get(key, 1)
                    enter = close * BPS <= high * (BPS - dip)
                else:
                    dip = SCALP_DIP_BPS[symbol]
                    enter = close * BPS <= high * (BPS - dip)
                if not enter:
                    continue
                room = (MAX_WEIGHT_BPS * state.equity // BPS
                        - self._sym_value(state, symbol)
                        - sum(n for (s, _), n in self.pending_buy.items() if s == symbol))
                amount = min(cfg["slice_bps"] * state.equity // BPS, room,
                             self._cash_available(state))
                if amount < MIN_NOTIONAL:
                    continue
                if add({"side": "buy", "symbol": symbol,
                        "notional_quote_units": amount,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": self._cid(kind, symbol)}):
                    self.pending_buy[key] = amount

        # 3) trend leg 2: a further 0.5% below the slot's entry buys one more slice
        for symbol in SYMBOLS:
            key = (symbol, "trend")
            slot = self.slots.get(key)
            if slot is None or slot.legs != 1 or key in self.pending_buy:
                continue
            close = state.close(symbol)
            if close is None:
                continue
            if close * BPS > slot.entry * (BPS - TREND["add_bps"]):
                continue
            room = (MAX_WEIGHT_BPS * state.equity // BPS
                    - self._sym_value(state, symbol)
                    - sum(n for (s, _), n in self.pending_buy.items() if s == symbol))
            amount = min(TREND["slice_bps"] * state.equity // BPS, room,
                         self._cash_available(state))
            if amount < MIN_NOTIONAL:
                continue
            if add({"side": "buy", "symbol": symbol,
                    "notional_quote_units": amount,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    "client_id": self._cid("trend", symbol)}):
                self.pending_buy[key] = amount

        return orders


BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


makefun_bars.run(on_batch)
