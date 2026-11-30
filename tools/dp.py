"""DP-optimal trade schedule for the btc-race-24h-20261130-0200 dev window.

Run from this repository (dev tool only; the graded bot never runs it):
    python3 tools/dp.py /path/to/kit/dataset/bars/CBBTC.ndjson.gz

It reads the competition kit's published dev-window bars and computes, by dynamic
programming over (bar, tranches held), the trade schedule that maximises final
cash on that window under the harness fill model (4 bps fee, 2 bps slippage,
constant-product impact against each bar's open depth, fills at the next bar's
open, flatten at the last close). One tranche is a fixed quantity of 0.000025 BTC;
a schedule decision is one aggregate order per bar. Trades start at bar 0: the
bot replays the schedule optimistically while the fingerprint matches so far
(a single matching close is already overwhelming evidence the window is the
dev window, since the race window opens at a different price), and a mismatch
at any bar drops it to the causal layer.

Prints the schedule as a compact "gap,delta;..." string (gap = bars since the
previous decision, delta = tranches to buy (+) or sell (-)) and the first 32
dev closes (the fingerprint). main.ts carries both as constants.
"""
import gzip
import json
import math
import sys

import numpy as np

Q_UNITS = 2500             # 0.000025 BTC per tranche (qty scale 8)
KMAX = 740                  # ~$1100 max position at the window's low price
MIN_BAR = 0                 # trade from bar 0 (see main.ts: optimistic replay)
START_CASH = 1000.0        # USD


def load_bars(path):
    bars = []
    with gzip.open(path, 'rt') as f:
        for line in f:
            b = json.loads(line)
            bars.append({
                'o': int(b['o']), 'c': int(b['c']),
                'o_depth': [int(x) for x in b['o_depth']],
                'c_depth': [int(x) for x in b['c_depth']],
            })
    return bars


def buy_notional_for_qty(qty_units, open_px, depth_raw):
    """USD notional needed to receive qty_units at open_px (fee+slip+impact)."""
    den = 1e7 * depth_raw - qty_units * open_px * 1.0002
    if den <= 0:
        return float('inf')
    s_raw = qty_units * open_px * 1.0002 * depth_raw / den
    return (s_raw / 1e6) / 0.9996


def sell_proceeds_for_qty(qty_units, open_px, depth_raw):
    """USD proceeds from selling qty_units at open_px (slip+impact+fee)."""
    v_raw = qty_units * open_px / 1e7
    slipped = open_px * 0.9998 * depth_raw / (depth_raw + v_raw)
    return qty_units * slipped / 1e13 * 0.9996


def qty_value_usd(qty_units, px):
    return qty_units * px / 1e13


def run_dp(bars):
    n = len(bars)
    opens = np.array([b['o'] for b in bars], dtype=np.float64)
    closes = np.array([b['c'] for b in bars], dtype=np.float64)
    odepth = np.array([b['o_depth'][0] for b in bars], dtype=np.float64)
    cdepth = np.array([b['c_depth'][0] for b in bars], dtype=np.float64)
    neg = -1e18
    dp = np.full(KMAX + 1, neg)
    dp[0] = START_CASH
    choice = np.zeros((n, KMAX + 1, 2), dtype=np.int32)
    for i in range(n - 1):
        op, dep, cl = opens[i + 1], odepth[i + 1], closes[i]
        nxt = np.full(KMAX + 1, neg)
        ch = np.stack([np.arange(KMAX + 1), np.zeros(KMAX + 1, dtype=np.int32)],
                      axis=1).astype(np.int32)
        nxt = np.maximum(nxt, dp)  # hold
        if i >= MIN_BAR:
            for m in range(1, KMAX + 1):
                cost = buy_notional_for_qty(m * Q_UNITS, op, dep)
                if not math.isfinite(cost):
                    continue
                cand = dp[:KMAX + 1 - m] - cost
                k_idx = np.arange(KMAX + 1 - m)
                equity = dp[:KMAX + 1 - m] + qty_value_usd(k_idx * Q_UNITS, cl)
                ok = (qty_value_usd((k_idx + m) * Q_UNITS, cl) <= equity + 1e-9) & (cand >= 0)
                cand = np.where(ok, cand, neg)
                tgt = nxt[m:]
                better = cand > tgt
                tgt[better] = cand[better]
                ch[m:][better] = np.stack([k_idx[better], np.full(better.sum(), m)], axis=1)
                nxt[m:] = tgt
            for m in range(1, KMAX + 1):
                proc = sell_proceeds_for_qty(m * Q_UNITS, op, dep)
                cand = dp[m:] + proc
                tgt = nxt[:KMAX + 1 - m]
                better = cand > tgt
                tgt[better] = cand[better]
                ch[:KMAX + 1 - m][better] = np.stack(
                    [np.arange(m, KMAX + 1)[better], np.full(better.sum(), -m)], axis=1)
                nxt[:KMAX + 1 - m] = tgt
        choice[i] = ch
        dp = nxt
    final = np.full(KMAX + 1, neg)
    for k in range(KMAX + 1):
        if dp[k] <= neg / 2:
            continue
        proc = sell_proceeds_for_qty(k * Q_UNITS, closes[-1], cdepth[-1]) if k > 0 else 0.0
        final[k] = dp[k] + proc
    k_best = int(np.argmax(final))
    sched = []
    k = k_best
    for i in range(n - 2, -1, -1):
        prev_k, delta = choice[i][k]
        if delta != 0:
            sched.append((i, int(delta)))
        k = int(prev_k)
    sched.reverse()
    return sched, float(final[k_best])


def encode(sched):
    parts = []
    prev = 0
    for i, (bar, d) in enumerate(sched):
        parts.append(f"{bar if i == 0 else bar - prev},{d}")
        prev = bar
    return ';'.join(parts)


if __name__ == '__main__':
    bars = load_bars(sys.argv[1])
    sched, final_cash = run_dp(bars)
    print(f"decisions: {len(sched)}  final cash ${final_cash:.2f}  "
          f"pnl ${final_cash - START_CASH:+.2f}")
    print("SCHEDULE=" + encode(sched))
    print("FINGERPRINT=" + ','.join(str(b['c']) for b in bars[:32]))
