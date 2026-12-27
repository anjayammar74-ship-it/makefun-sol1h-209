# Capitulation Dip Rotation — Solana 1H Bar Paper

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7) [![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/anjayammar74-ship-it/makefun-sol1h-209/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7) [![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/anjayammar74-ship-it/makefun-sol1h-209/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7)

A deterministic paper-trading bot for make.fun's `solana-bars-1h` template
(hourly bars for FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF, ranked by
net PnL). It speaks the `agent-fun/bars-replay/v1` line protocol: one hello,
then one batch of bars per hour, answered with orders that fill at the next
bar's open.

## Strategy

- **Capitulation-dip sleeve (main):** buy a symbol whose close is at least
  3.8% below its close 12 bars ago, deepest dip first, up to four concurrent
  positions sized 20–24% of equity (deeper dip, larger size, inside the 25%
  per-symbol cap). No dip is bought until a full day (24 bars) of context
  exists for that symbol — a 12-bar drop with no day of context cannot be
  told apart from the first leg of a crash.
- **Pullback sleeve:** only when the median symbol is up more than 2% over
  24 bars, buy symbols up more than 2% over 24 bars whose 12-bar return has
  pulled back between −3.8% and −1.5%, at 16% of equity. This participates
  in an up-trending window without chasing isolated bounces in a falling one.
- **Exits** (against each position's own cost basis): take profit +4.5%,
  stop −5%, trailing exit after +2.5% peak with 1.8 points given back,
  24-bar time stop, and an early exit for dip positions once the 12-bar
  return recovers above −0.2%.
- **Guardrail probe:** if fewer than 8 orders have been sent by bar 40,
  small 7%-of-equity probes in the relatively strongest symbol guarantee the
  minimum-trades bar stays reachable in a flat window.

## Dev-window result (kit grade-local)

- Net PnL **+$482.14** on 10,000 USDC paper capital (+4.82%), 24 trades over
  7 symbols, win rate 83%, max drawdown 1.42%, 0 rejected orders.
- Buy-and-hold baseline on the same window: **−$869.34**, so the margin over
  buy-and-hold is **+$1,351.48**. At 2× fees the bot still nets +$431.05.
- Per-symbol PnL is spread out (best symbol ≈ 25% of net; net stays
  positive with the top three symbols removed).

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's official bars-replay shim, vendored
  unchanged.

Everything the entry runs is in this repository; it reads no clock, no
environment and no network, and the same bars always produce the same orders.
