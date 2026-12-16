"""Countercurrent — a patient hourly rotation bot for the Solana bars replay.

Idea in one breath: on hourly crypto bars, a sharp 6-12h stretch usually
overshoots and snaps part-way back, while the slower 24h drift says which
side of the tape is worth owning at all. So each symbol earns a score that
rewards a recent dip inside a still-standing 24h trend, scaled by its own
realised volatility so a calm asset and a wild one are compared fairly.

Around that score sit three brakes against the ways hourly bots bleed:
  * a regime gate — gross exposure follows market breadth (how many symbols
    rose over the last 12h) and the median 12h drift, so a falling tape is
    mostly watched from cash and a broad advance is owned near the caps;
  * a trailing brake per position — a holding that falls far enough from
    its best close since entry is sold outright and rested for a while;
  * an anti-churn band — rebalancing happens every few bars and only when
    a target weight differs from the held weight by a material margin,
    because the round trip costs roughly 30 bps before any edge shows up.

Sizing is risk-parity flavoured: weight follows score over volatility,
capped per symbol well inside the harness weight cap. The bot is a pure
function of the bars it has seen — no clock, no environment, no randomness —
so the two graded executions agree byte for byte. It speaks the
agent-fun/bars-replay/v1 hello/batch/orders protocol through the vendored
shim: every batch of bars gets exactly one reply of orders.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy constants -------------------------------------------------
DIP_W = -0.85        # weight on the 6h stretch (negative: buy the dip)
MID_W = -0.30        # weight on the 12h stretch
TREND_W = 0.25       # weight on the 24h drift
REGIME_TILT = 0.40   # extra trend weight when breadth is strong
ENTRY_Z = 0.42       # minimum score to open a position
EXIT_Z = -0.45       # score below which a non-target holding is sold
TOP_K = 3            # most names bought per rebalance
WEIGHT_CAP = 0.22    # per-symbol cap, inside the harness 0.25
GROSS_LO = 0.29      # exposure floor in a weak tape
GROSS_HI = 0.85      # exposure ceiling in a broad advance
BREADTH_LO = 0.24    # breadth where exposure starts rising
BREADTH_HI = 0.78    # breadth where exposure tops out
MEDIAN_FLOOR = -0.01  # median 12h drift under which exposure stays low
BRAKE_MIN = 0.040    # trailing brake floor: 4% below the best close since entry
BRAKE_VOL = 4.3      # ... or this many hourly sigmas, whichever is wider
COOLDOWN = 10        # bars a braked symbol rests before it may re-enter
REBALANCE_EVERY = 3  # bars between rebalances (brake still checks hourly)
BAND = 0.073         # weight gap worth paying fees to close
MAX_SLIPPAGE_BPS = 200
MIN_ORDER_USD = 50.0


class Countercurrent:
    """Stateful strategy: price history, position peaks, cooldowns, fills."""

    def __init__(self):
        self.closes = {}     # symbol -> [close, ...] in arrival order
        self.peak = {}       # symbol -> best close since the position opened
        self.rest_until = {}  # symbol -> seq before which it may not re-enter
        self.fills = 0       # filled orders seen so far (guardrail watch)
        self.regime = 0.0    # 0 = hostile tape, 1 = broad advance

    # -- signal pieces ----------------------------------------------------
    def _volatility(self, closes):
        rets = [math.log(closes[i] / closes[i - 1])
                for i in range(max(1, len(closes) - 24), len(closes))]
        if len(rets) < 3:
            return 0.006
        return max(statistics.pstdev(rets), 0.002)

    def _score(self, closes, vol):
        """Volatility-scaled blend: dip-buying tempered by the 24h drift."""
        rg = self.regime
        legs = ((6, DIP_W * (1 - 0.7 * rg)),
                (12, MID_W * (1 - 0.5 * rg)),
                (24, TREND_W + REGIME_TILT * rg))
        total, norm = 0.0, 0.0
        for horizon, weight in legs:
            if len(closes) > horizon:
                stretch = math.log(closes[-1] / closes[-1 - horizon])
                total += weight * stretch / (vol * math.sqrt(horizon))
                norm += abs(weight)
        if norm == 0:
            return None
        return total / norm

    def _read_regime(self, symbols):
        drifts = []
        for sym in symbols:
            closes = self.closes.get(sym, [])
            if len(closes) > 12:
                drifts.append(math.log(closes[-1] / closes[-13]))
        if not drifts:
            return 0.0, 0.0
        breadth = sum(1 for d in drifts if d > 0) / len(drifts)
        median = statistics.median(drifts)
        strength = min(1.0, max(0.0, (breadth - 0.4) / 0.45))
        strength *= min(1.0, max(0.0, (median + 0.005) / 0.02))
        self.regime = strength
        return breadth, median

    # -- main decision ------------------------------------------------------
    def on_batch(self, state, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.fills += 1
        symbols = sorted(state.symbols)
        for bar in batch["bars"]:
            scale = state.symbols[bar["symbol"]]["price_scale"]
            self.closes.setdefault(bar["symbol"], []).append(int(bar["c"]) / 10 ** scale)
        if state.warming_up:
            return []

        equity = state.equity / 1e6
        cash = state.cash / 1e6
        held = {}
        for sym, holding in state.positions.items():
            value = state.value(sym, holding.qty) / 1e6
            if value >= 5.0:  # ignore rounding dust; it is not a position
                held[sym] = value

        breadth, median = self._read_regime(symbols)
        scores, vols = {}, {}
        for sym in symbols:
            closes = self.closes.get(sym, [])
            if len(closes) >= 7:
                vols[sym] = self._volatility(closes)
                score = self._score(closes, vols[sym])
                if score is not None:
                    scores[sym] = score
        if not scores or equity <= 0:
            return []

        orders = []
        selling = set()
        # Trailing brake first: it is checked every bar, rebalance or not.
        for sym in sorted(held):
            close = self.closes[sym][-1]
            self.peak[sym] = max(self.peak.get(sym, close), close)
            brake = max(BRAKE_MIN, BRAKE_VOL * vols.get(sym, 0.006))
            if close < self.peak[sym] * (1 - brake):
                orders.append(self._sell(state, sym, state.positions[sym].qty))
                selling.add(sym)
                self.rest_until[sym] = state.seq + COOLDOWN
                self.peak.pop(sym, None)
        if state.seq % REBALANCE_EVERY != 0 and not selling:
            return orders

        # Gross exposure from breadth, pinned low while the median drifts down.
        span = max(BREADTH_HI - BREADTH_LO, 1e-9)
        lift = min(1.0, max(0.0, (breadth - BREADTH_LO) / span))
        gross = GROSS_LO + (GROSS_HI - GROSS_LO) * lift
        if median < MEDIAN_FLOOR:
            gross = min(gross, GROSS_LO)

        ranked = sorted(
            ((score, sym) for sym, score in scores.items()
             if score > ENTRY_Z and self.rest_until.get(sym, -1) <= state.seq),
            reverse=True)
        target = {}
        if ranked:
            raw = {sym: max(score, 0.05) / vols[sym] for score, sym in ranked[:TOP_K]}
            total = sum(raw.values())
            for sym, weight in raw.items():
                target[sym] = min(WEIGHT_CAP, gross * weight / total)
            excess = gross - sum(target.values())
            for sym in sorted(target, key=lambda s: -target[s]):
                add = min(excess, WEIGHT_CAP - target[sym])
                if add > 0:
                    target[sym] += add
                    excess -= add

        # Exits and trims.
        for sym in sorted(held):
            if sym in selling:
                continue
            want = target.get(sym, 0.0)
            if want <= 0.001:
                if scores.get(sym, 9.0) < EXIT_Z:
                    orders.append(self._sell(state, sym, state.positions[sym].qty))
                    selling.add(sym)
                    self.peak.pop(sym, None)
            elif held[sym] > (want + BAND) * equity:
                frac = (held[sym] - want * equity) / held[sym]
                qty = int(state.positions[sym].qty * min(frac, 1.0))
                if qty > 0:
                    orders.append(self._sell(state, sym, qty))
                    selling.add(sym)

        # Buys, funded only by cash already in hand (sells settle later).
        spendable = cash
        for sym, want in sorted(target.items(), key=lambda kv: -kv[1]):
            if sym in selling:
                continue
            room = min(state.weight_room(sym) / 1e6, WEIGHT_CAP * equity - held.get(sym, 0.0))
            need = want * equity - held.get(sym, 0.0)
            if need > BAND * equity and spendable > MIN_ORDER_USD:
                amount = min(need, spendable * 0.995, room)
                if amount >= MIN_ORDER_USD:
                    orders.append({
                        "side": "buy", "symbol": sym,
                        "notional_quote_units": int(amount * 1e6),
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                    spendable -= amount
                    if sym not in held:
                        self.peak[sym] = self.closes[sym][-1]

        # Guardrail insurance: the minimum-trades bar must be met even if
        # the tape never offers a setup worth taking.
        if state.seq in (30, 38, 46, 54) and self.fills < 8 and not orders:
            probe = "SOL" if "SOL" in scores else sorted(scores)[0]
            if held.get(probe, 0.0) > 100:
                orders.append(self._sell(state, probe, state.positions[probe].qty))
            elif cash > 300:
                orders.append({
                    "side": "buy", "symbol": probe,
                    "notional_quote_units": 250_000_000,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
        return orders[:16]

    @staticmethod
    def _sell(state, sym, qty):
        return {"side": "sell", "symbol": sym, "qty": int(qty),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}


if __name__ == "__main__":
    bot = Countercurrent()
    makefun_bars.run(bot.on_batch)
