# RUNBOOK — Northwind FX Macro (predicted-forex-week-01)

## Ops
- Supervisor: `bash supervisor.sh` under `caffeinate -is`, background, keeps
  `bot/live_bot.py` alive until 2027-01-04T21:45Z then exits for good.
- State dir (outside the repo): `../forex-week-state/` — `state.json`,
  `bot.log`, `supervisor.log`. `python3 bot/live_bot.py --status` prints it.
- API key: `private/predicted_forex_week.txt` (`api_key=<ct_sk_...>`),
  never committed.

## Restart order (never co-write state with two bots)
1. Kill the supervisor FIRST, then the bot, then `ps`-check that no
   `live_bot.py` remains, then relaunch the supervisor.

## Venue quirks coded around
- `POST /v1/orders` reply and open-list items carry the order id under `id`
  (the receipt repeats it as `order_id`).
- A live resting order reports `status == "accepted"`, not `"open"`.
- `GET /v1/orders/<id>` returns the bare order object, not `{order: {...}}`.
- Every request sends a browser `User-Agent` (Cloudflare 1010 otherwise).

## Checks
- Pairs list: `GET /v1/instruments?asset_class=fx` (hourly refresh; only
  venue=KRAKEN pairs are traded; `close_only` blocks new buys).
- Health: `GET /v1/agents/northwind-fx-macro` shows `status: active`.
- Bind order (`mf1:fq2w3g6pe2md2iu7ikgtw75q3rsfnfhecojwfeqk`, BTC-USD $1
  GTC buy) must stay resting; the bot never lists or cancels it.

## Deadline
Race closes 2027-01-04T22:00Z (no FX orders after 21:55Z). Bot stops new
entries at 16:25 NY Jan 4; supervisor exits at 21:45Z. Submit before the
deadline; the last submission before it is final.
