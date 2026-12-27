"""Capitulation-dip rotation bot for the Solana 1H bar paper sprint.

Protocol: agent-fun/bars-replay/v1. The harness sends one hello line, then one
batch per hourly bar; this bot answers every batch with a list of orders
(possibly empty). Orders decided on a bar fill at the next bar's open.

Strategy (original, written for this entry):
  * Main sleeve -- buy capitulation dips: a symbol whose close is at least
    3.8% below its close 12 bars ago is bought, deepest dip first, up to
    four concurrent positions sized 20-24% of equity (deeper dip, larger
    size, always inside the 25% per-symbol weight cap). Hourly Solana
    memecoin bars overreact downward; the position is a bet on the bounce,
    not on a trend. No dip is bought until a full day (24 bars) of context
    exists for that symbol: a 12-bar drop with no day of context cannot be
    told apart from the first leg of a crash, and grading the first version
    of this bot on the dev window showed exactly those early, context-free
    dip buys were its losses.
  * Pullback sleeve -- only when the whole board is rising (median 24-bar
    return across symbols above +2%): buy symbols up more than 2% over
    24 bars whose 12-bar return has pulled back between -3.8% and -1.5%,
    at a smaller 16% size. This keeps the bot participating if the final
    window trends up instead of chopping down, without chasing isolated
    bounces in a falling market.
  * Exits, checked every bar against the position's own cost basis:
    take profit at +4.5%, stop at -5%, trailing exit once a position has
    been up 2.5% and gives back 1.8 points, a 24-bar time stop, and for
    dip positions an early exit once the 12-bar return has recovered
    above -0.2% (the dip thesis is spent). Trend positions exit instead
    when their 24-bar return turns negative.
  * Guardrail probe: the contest needs at least 8 trades. If fewer than
    8 orders have been sent by bar 40, small 7%-of-equity probe orders in
    the relatively strongest symbol are placed every 8 bars and closed
    after 4 bars, so a flat or one-way window cannot strand the entry
    below the minimum-trades bar.

Everything is deterministic: no clock, no environment, no randomness; the
same bars always produce the same orders.
"""

import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

DIP_LOOKBACK = 12          # bars over which a capitulation dip is measured
DIP_THRESHOLD = -0.038     # buy when the 12-bar return is at or below this
TREND_LOOKBACK = 24
MAX_POSITIONS = 4
TAKE_PROFIT = 0.045
STOP_LOSS = -0.05
TRAIL_ARM = 0.025          # trailing exit arms after this much profit
TRAIL_GIVEBACK = 0.018     # ... and fires after giving back this much
MAX_HOLD_BARS = 24
REVERT_EXIT = -0.002       # dip thesis spent once 12-bar return recovers here
COOLDOWN_BARS = 2          # bars to wait before re-buying a just-sold symbol
MAX_SLIPPAGE_BPS = 500     # generous: hourly bars move; a rejected order is worse
MIN_NOTIONAL = 1_000_000   # quote units (1 USDC), the harness minimum


class Bot:
    def __init__(self):
        self.closes = {}        # symbol -> [close, ...] in bar order
        self.meta = {}          # symbol -> dict(kind, born, peak_pnl)
        self.pending_kind = {}  # symbol -> kind of a buy order already sent
        self.cooldown_until = {}
        self.bars_seen = 0
        self.orders_sent = 0
        self.last_probe_bar = -100

    # -- helpers ---------------------------------------------------------
    def ret(self, symbol, lookback):
        hist = self.closes.get(symbol, [])
        if len(hist) <= lookback or hist[-1 - lookback] <= 0:
            return None
        return hist[-1] / hist[-1 - lookback] - 1.0

    def pnl_ratio(self, state, symbol):
        """Position value over its cost basis (fees included), minus one."""
        holding = state.positions.get(symbol)
        if holding is None or holding.cost <= 0:
            return None
        return state.value(symbol, holding.qty) / holding.cost - 1.0

    # -- main callback ---------------------------------------------------
    def on_batch(self, state, batch):
        self.bars_seen += 1
        for bar in batch["bars"]:
            self.closes.setdefault(bar["symbol"], []).append(int(bar["c"]))
        if state.warming_up:
            return []

        orders = []
        sold_now = set()

        # Register metadata for positions that have appeared since our buys.
        for symbol in state.positions:
            if symbol not in self.meta:
                self.meta[symbol] = {
                    "kind": self.pending_kind.pop(symbol, "dip"),
                    "born": self.bars_seen,
                    "peak_pnl": 0.0,
                }
        for symbol in list(self.meta):
            if symbol not in state.positions:
                del self.meta[symbol]

        # ---- exits ----
        for symbol in sorted(state.positions):
            meta = self.meta[symbol]
            pnl = self.pnl_ratio(state, symbol)
            if pnl is None:
                continue
            meta["peak_pnl"] = max(meta["peak_pnl"], pnl)
            age = self.bars_seen - meta["born"]
            ret12 = self.ret(symbol, DIP_LOOKBACK)
            ret24 = self.ret(symbol, TREND_LOOKBACK)
            exit_now = (
                pnl >= TAKE_PROFIT
                or pnl <= STOP_LOSS
                or age >= MAX_HOLD_BARS
                or (meta["peak_pnl"] >= TRAIL_ARM and pnl <= meta["peak_pnl"] - TRAIL_GIVEBACK)
                or (meta["kind"] == "dip" and age >= 4 and ret12 is not None and ret12 > REVERT_EXIT)
                or (meta["kind"] == "trend" and age >= 4 and ret24 is not None and ret24 < 0.0)
                or (meta["kind"] == "probe" and age >= 4)
            )
            if exit_now:
                orders.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": state.positions[symbol].qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                sold_now.add(symbol)
                self.cooldown_until[symbol] = self.bars_seen + COOLDOWN_BARS

        # ---- entries ----
        held = set(state.positions) - sold_now
        slots = MAX_POSITIONS - len(held) - len(self.pending_kind)
        cash_left = state.cash

        def try_buy(symbol, fraction, kind):
            nonlocal cash_left, slots
            if slots <= 0 or symbol in held or symbol in self.pending_kind:
                return False
            if self.bars_seen < self.cooldown_until.get(symbol, 0):
                return False
            room = state.weight_room(symbol)
            notional = int(min(state.equity * fraction, cash_left * 0.97, room * 0.98))
            if notional < MIN_NOTIONAL:
                return False
            orders.append({
                "side": "buy",
                "symbol": symbol,
                "notional_quote_units": notional,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            self.pending_kind[symbol] = kind
            cash_left -= notional
            slots -= 1
            return True

        symbols = sorted(state.symbols)
        # Main sleeve: deepest capitulation dip first, and only once a full
        # day of bars exists for the symbol (its 24-bar return is defined).
        dips = []
        for symbol in symbols:
            ret12 = self.ret(symbol, DIP_LOOKBACK)
            if (
                ret12 is not None and ret12 <= DIP_THRESHOLD
                and self.ret(symbol, TREND_LOOKBACK) is not None
            ):
                dips.append((ret12, symbol))
        for ret12, symbol in sorted(dips):
            depth = -ret12 - (-DIP_THRESHOLD)
            fraction = min(0.24, 0.20 + depth * 0.8)
            try_buy(symbol, fraction, "dip")

        # Pullback sleeve: only when the median symbol is rising over
        # 24 bars; buy its shallow 12-bar pullbacks, deepest first.
        ret24_all = [r for r in (self.ret(s, TREND_LOOKBACK) for s in symbols) if r is not None]
        if ret24_all and statistics.median(ret24_all) > 0.02:
            pullbacks = []
            for symbol in symbols:
                ret24 = self.ret(symbol, TREND_LOOKBACK)
                ret12 = self.ret(symbol, DIP_LOOKBACK)
                if (
                    ret24 is not None and ret24 > 0.02
                    and ret12 is not None and DIP_THRESHOLD < ret12 <= -0.015
                ):
                    pullbacks.append((ret12, symbol))
            for _, symbol in sorted(pullbacks):
                try_buy(symbol, 0.16, "trend")

        # Guardrail probe: guarantee the minimum-trades bar is reachable.
        if (
            self.bars_seen >= 40
            and self.orders_sent + len(orders) < 8
            and self.bars_seen - self.last_probe_bar >= 8
            and not any(m["kind"] == "probe" for m in self.meta.values())
        ):
            ranked = []
            for symbol in symbols:
                r = self.ret(symbol, DIP_LOOKBACK)
                if r is not None and symbol not in held:
                    ranked.append((-r, symbol))
            for _, symbol in sorted(ranked):
                if try_buy(symbol, 0.07, "probe"):
                    self.last_probe_bar = self.bars_seen
                    break

        self.orders_sent += len(orders)
        return orders


_bot = Bot()
makefun_bars.run(_bot.on_batch)
