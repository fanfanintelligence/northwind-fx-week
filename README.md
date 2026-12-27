# Northwind FX Macro — predicted-forex-week-01

A conservative live forex round-trip bot for [predicted.gg](https://predicted.gg)
paper markets, entered in the make.fun competition
[`predicted-forex-week-01`](https://make.fun/competitions/predicted-forex-week-01).

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/fanfanintelligence/northwind-fx-week/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/fanfanintelligence/northwind-fx-week/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

Live entry in the make.fun competition
[`predicted-forex-week-01`](https://make.fun/bounty/predicted-forex-week-01).

## Strategy (Steady Tick Harvest)

`MPPM(gamma=10)` rewards steady, low-variance gains and punishes swings, so
the bot harvests tiny, high-probability round trips instead of directional
bets. Per Kraken-venue FX pair (long-or-flat, never both directions at once):

1. Rest a limit BUY ~3 bps under the Kraken public mid.
2. When it fills, rest a limit SELL at entry + 8 bps (floored at the mid).
3. When the sell fills, count the round trip and re-arm the buy.

Risk rails: one direction per pair; ~0.8% of equity notional per leg, max two
stacked buys per pair (well under the venue's 25%-of-equity cap); a 1.5%-of-day
kill switch halts new entries after a bad day; the bot stops new entries 30
minutes before the final order cutoff. Prices and quantities are rounded to
each pair's venue `price_increment` / `qty_increment` from
`GET /v1/instruments?asset_class=fx`, refreshed hourly.

The venue calendar is honoured natively: no orders in the daily rollover pause
(16:55–17:15 New York), no weekend orders, and none over the New Year closure
(Thu Dec 31 17:00 NY → Sun Jan 3 17:00 NY). The live per-pair `tradable` flag
from the instruments list gates every placement.

Every race order carries `client_order_id = mf1.<commit8>.<n>` with a
persisted monotonic counter. The far-below-touch `BTC-USD` bind order
(`mf1:<base32>` nonce, 24/7, never fills) is placed once by hand and never
touched by the bot, so `out_of_class_fills` stays 0.

## Layout

- `main.py` — sandbox entrypoint (Python 3.13 / 3.9): copies `/bot/PREDICTED.json`
  to `/output/PREDICTED.json` byte-for-byte and validates its shape. Offline,
  no secrets, no network.
- `bot/live_bot.py` — the live trading bot (Python 3.9 stdlib, runs on the
  entrant's machine with `CT_API_KEY` and `RACE_COMMIT8`).
- `PREDICTED.json` — bind-by-receipt file (`handle` / `order` / `receipt`).
- `.makefun/freshness.json`, `.makefun/owner.json` — drand freshness anchor
  and wallet ownership attestation.

## Running live

```bash
CT_API_KEY=*** RACE_COMMIT8=<8 hex> python3 bot/live_bot.py
```

## License

MIT — see `LICENSE`.
