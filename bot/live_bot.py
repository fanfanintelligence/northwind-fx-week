"""Northwind FX Macro — conservative round-trip bot for predicted.gg forex.

Trades ONLY the Kraken-venue spot FX pairs predicted.gg currently accepts
(GET /v1/instruments?asset_class=fx, venue == KRAKEN) so the Kraken public
ticker used as the price feed matches venue prices closely, and every
in-window fill stays in the graded `fx` class.

Strategy per pair (long-or-flat, never both directions at once):

  flat   -> rest a limit BUY a few bps under the Kraken mid
  filled -> rest a limit SELL at fill price + target (floored at the mid)
  sold   -> count the round trip, re-arm the buy

gamma=10 MPPM rewards steady tiny wins and punishes variance, so quotes
hug the touch, size stays near 1% of equity per leg, and a kill switch
halts new entries if equity drops 1.5% from its UTC-day start.

Venue/calendar handling: predicted.gg takes no order in the daily rollover
pause (16:55-17:15 New York), not on weekends, and not over the New Year
closure (Thu Dec 31 17:00 NY -> Sun Jan 3 17:00 NY, plus Jan 1 all day).
The instruments list carries a live `tradable` flag per pair; the bot
requires BOTH the calendar window and tradable=true before placing.

Every order carries client_order_id = mf1.<RACE_COMMIT8>.<n> with n
persisted and monotonic. The 24/7 `mf1:` bind order is never touched.

State lives outside the repo (forex-week-state/state.json). API key from
CT_API_KEY or the private key file. Runs on stock Python 3.9 stdlib.

Run:  CT_API_KEY=*** RACE_COMMIT8=abcd1234 python3 bot/live_bot.py
      python3 bot/live_bot.py --status      (print book + exit)
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KRAKEN_TICKER = "https://api.kraken.com/0/public/Ticker"

NY = ZoneInfo("America/New_York")
POLL_SECONDS = 30
INSTRUMENT_REFRESH = 3600
BUY_OFFSET = 0.0003      # rest buys 3 bps under mid
TARGET_PROFIT = 0.0008   # exit at entry + 8 bps (fees are ~1 bp each side)
REQUOTE_DRIFT = 0.0012   # re-quote a resting order after 12 bps of mid drift
MAX_AGE_SECONDS = 240    # stale resting orders get repriced regardless
SIZING_FRACTION = 0.008  # ~0.8% of equity notional per leg (cap <=1% rule)
MAX_LEGS_PER_PAIR = 2    # at most two unfilled buys stacked per pair
KILL_SWITCH_DROP = 0.015
DEADLINE_UTC = datetime(2027, 1, 4, 21, 45, tzinfo=timezone.utc)
# Last new-entry time: 30 min before the final order cutoff on Jan 4 (NY time)
FINAL_ENTRY_CUTOFF_NY = datetime(2027, 1, 4, 16, 25, tzinfo=NY)
HOLIDAYS_NY = {20270101}  # New Year's Day: full closure

# KRAKEN public-API pair codes for the venue pairs we may trade
KRAKEN_CODE = {
    "EUR-USD.KRAKEN": "EURUSD",
    "GBP-USD.KRAKEN": "GBPUSD",
    "AUD-USD.KRAKEN": "AUDUSD",
    "USD-CAD.KRAKEN": "USDCAD",
    "USD-CHF.KRAKEN": "USDCHF",
}

HERE = Path(__file__).resolve().parent
STATE_DIR = Path(os.environ.get("FOREX_STATE_DIR", HERE.parent.parent / "forex-week-state"))
STATE_PATH = STATE_DIR / "state.json"
LOG_PATH = STATE_DIR / "bot.log"


def log(msg):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{stamp} {msg}"
    print(line, flush=True)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


_key_cache = None


def api_key():
    global _key_cache
    if _key_cache:
        return _key_cache
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        _key_cache = key
        return key
    path = Path(os.environ.get("PREDICTED_KEY_FILE",
                              "/Users/frankrong/Desktop/增收任务/private/predicted_forex_week.txt"))
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.startswith("api_key="):
            _key_cache = raw.split("=", 1)[1].strip()
            return _key_cache
    raise RuntimeError("no CT_API_KEY and no api_key= line in the key file")


def http_json(method, path, body=None, timeout=30):
    req = urllib.request.Request(
        API_BASE + path,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        method=method,
        headers={
            "Authorization": f"Bearer {api_key()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": UA,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {err.code} {method} {path}: {detail[:300]}") from err


def fx_instruments():
    """Live venue list of tradable Kraken FX pairs with their steps."""
    reply = http_json("GET", "/v1/instruments?asset_class=fx")
    items = reply.get("items", reply if isinstance(reply, list) else [])
    out = {}
    for it in items:
        sym = it.get("symbol", "")
        if it.get("venue") == "KRAKEN" and sym in KRAKEN_CODE and it.get("status") == "active":
            out[sym] = {
                "min_qty": float(it.get("min_qty") or 1),
                "qty_increment": float(it.get("qty_increment") or 1),
                "price_increment": float(it.get("price_increment") or 0.00001),
                "tradable": bool(it.get("tradable")),
                "close_only": bool(it.get("close_only")),
            }
    return out


def kraken_mids():
    """Mid prices from Kraken's public ticker (no key needed)."""
    pairs = ",".join(sorted(set(KRAKEN_CODE.values())))
    req = urllib.request.Request(f"{KRAKEN_TICKER}?pair={pairs}",
                                 headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    result = raw.get("result") or {}
    by_code = {}
    for key, val in result.items():
        # Kraken names fiat pairs like ZEURZUSD / ZUSDZCAD and crypto like XXBTZUSD;
        # normalise to plain ISO pair codes (EURUSD, USDCAD, BTCUSD, ...).
        code = re.sub(r"^[ZX]", "", key)
        code = re.sub(r"^([A-Z]{3})Z", r"\1", code)
        by_code[code] = val
        by_code[key] = val
    mids = {}
    for sym, code in KRAKEN_CODE.items():
        val = by_code.get(code)
        if not val:
            continue
        bid = float(val["b"][0])
        ask = float(val["a"][0])
        if bid > 0 and ask > 0:
            mids[sym] = (bid + ask) / 2.0
    return mids


def account_equity():
    acct = http_json("GET", "/v1/account")
    for dom in acct.get("domains", []):
        if str(dom.get("domain", "")).startswith("fx"):
            return float(dom.get("domain_equity") or acct.get("cash") or 0.0)
    return float(acct.get("cash") or 0.0)


def round_step(value, step, dp):
    steps = math.floor(value / step + 1e-9)
    return round(steps * step, dp)


def fmt_price(value, increment):
    dp = max(0, int(round(-math.log10(increment))))
    return f"{round_step(value, increment, dp):.{dp}f}"


def fmt_qty(value, increment, dp=8):
    return f"{round_step(value, increment, dp):.{dp}f}"


def market_open_ny(now_utc):
    """True when predicted.gg should be accepting FX orders right now."""
    ny = now_utc.astimezone(NY)
    wd = ny.weekday()  # Mon=0 .. Sun=6
    if wd == 5:  # Saturday
        return False
    if wd == 6:  # Sunday: opens 17:00 NY (after the 16:55-17:15 pause)
        return ny.hour > 17 or (ny.hour == 17 and ny.minute >= 15)
    # Mon-Fri: daily rollover pause 16:55-17:15 NY
    if ny.hour == 16 and ny.minute >= 55:
        return False
    if ny.hour == 17 and ny.minute < 15:
        return False
    # December 31 closes early: the New Year closure starts 16:55 NY
    if ny.month == 12 and ny.day == 31 and (ny.hour > 16 or (ny.hour == 16 and ny.minute >= 55)):
        return False
    # Full-day holiday: New Year's Day (Friday Jan 1) is closed outright
    if ny.year * 10000 + ny.month * 100 + ny.day in HOLIDAYS_NY:
        return False
    # New Year closure is covered by Fri holiday + Sat + Sun-before-17:15.
    return True


class Book:
    """Persisted bot book: per-pair leg state + monotonic tag counter."""

    def __init__(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if STATE_PATH.exists():
            self.data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        else:
            self.data = {"seq": 0, "legs": {}, "day": "", "day_start_equity": None,
                         "round_trips": 0, "fills": 0}
        self.data.setdefault("legs", {})

    def leg(self, sym):
        return self.data["legs"].setdefault(
            sym, {"stage": "flat", "buys": [], "sell": None, "qty": 0.0,
                  "entry": 0.0, "closed_qty": 0.0})

    def next_tag(self):
        self.data["seq"] += 1
        commit8 = os.environ.get("RACE_COMMIT8", "00000000")
        self.save()
        return f"mf1.{commit8}.{self.data['seq']}"

    def save(self):
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.replace(tmp, STATE_PATH)


BOOK = Book()


def order_status(order_id):
    # GET /v1/orders/<id> returns the BARE order object (not {"order": ...})
    return http_json("GET", f"/v1/orders/{order_id}")


def cancel_order(order_id):
    try:
        http_json("DELETE", f"/v1/orders/{order_id}")
    except RuntimeError as err:
        log(f"cancel {order_id} ignored: {err}")


def place(sym, side, price_str, qty_str):
    tag = BOOK.next_tag()
    payload = {
        "client_order_id": tag,
        "symbol": sym,
        "asset_class": "fx",
        "side": side,
        "type": "limit",
        "qty": qty_str,
        "limit_price": price_str,
        "time_in_force": "gtc",
    }
    reply = http_json("POST", "/v1/orders", payload)
    accepted = reply.get("order") or {}
    # the accepted order's id is under "id" (the receipt repeats it as order_id)
    oid = accepted.get("id") or accepted.get("order_id")
    log(f"placed {side} {qty_str} {sym} @ {price_str} tag={tag} oid={oid}")
    BOOK.data["fills_reported"] = BOOK.data.get("fills_reported", 0)
    return {"oid": oid, "price": float(price_str), "qty": float(qty_str),
            "placed_at": time.time(), "ref_mid": 0.0}


RESTING = ("open", "accepted", "pending_new", "new_unconfirmed", "partially_filled")


def poll_order(order):
    """Return (status, filled_qty, avg_price) for one tracked order."""
    if not order or not order.get("oid"):
        return ("absent", 0.0, 0.0)
    final = order_status(order["oid"])
    status = final.get("status", "")
    filled = float(final.get("filled_qty") or 0.0)
    avg = float(final.get("avg_fill_price") or final.get("limit_price") or 0.0)
    return (status, filled, avg)


def sync_leg(sym, inst, mid, equity, halted, allow_entries):
    leg = BOOK.leg(sym)

    # 1. buy legs: detect fills, drop dead ones
    live_buys = []
    for buy in leg["buys"]:
        status, filled, avg = poll_order(buy)
        if status in RESTING:
            live_buys.append(buy)
            continue
        if status == "filled":
            BOOK.data["fills"] = BOOK.data.get("fills", 0) + 1
            leg["qty"] = round(leg["qty"] + filled, 8)
            leg["entry"] = avg if leg["qty"] <= 0 else (
                (leg["entry"] * (leg["qty"] - filled) + avg * filled) / leg["qty"])
            log(f"BUY filled {filled} {sym} @ {avg}; position {leg['qty']} "
                f"avg {leg['entry']:.6f}")
        else:
            log(f"buy {buy['oid']} left book as {status}; re-arm later")
    leg["buys"] = live_buys

    # 2. sell leg
    sell = leg.get("sell")
    if sell:
        status, filled, avg = poll_order(sell)
        if status in RESTING:
            pass
        elif status == "filled":
            BOOK.data["fills"] = BOOK.data.get("fills", 0) + 1
            BOOK.data["round_trips"] = BOOK.data.get("round_trips", 0) + 1
            leg["qty"] = round(leg["qty"] - filled, 8)
            leg["closed_qty"] = round(leg.get("closed_qty", 0.0) + filled, 8)
            pnl = (avg - sell["price"]) * filled  # price mismatch ~0
            log(f"SELL filled {filled} {sym} @ {avg}; round_trips="
                f"{BOOK.data['round_trips']} remaining {leg['qty']}")
            if leg["qty"] <= inst["min_qty"] * 0.5:
                leg["qty"] = 0.0
                leg["entry"] = 0.0
            leg["sell"] = None
            sell = None
        else:
            log(f"sell {sell['oid']} left book as {status}")
            leg["sell"] = None
            sell = None

    if not inst["tradable"]:
        BOOK.save()
        return

    # 3. maintain the exit sell whenever we hold a position
    if leg["qty"] >= inst["min_qty"] and sell is None:
        want = max(leg["entry"] * (1.0 + TARGET_PROFIT), mid)
        price_str = fmt_price(want, inst["price_increment"])
        qty_str = fmt_qty(leg["qty"], inst["qty_increment"])
        if float(qty_str) >= inst["min_qty"]:
            leg["sell"] = place(sym, "sell", price_str, qty_str)
            leg["sell"]["ref_mid"] = mid
    elif sell and mid < sell["ref_mid"] * (1 - REQUOTE_DRIFT):
        # mid fell away: pull and re-lay the exit at the new level
        cancel_order(sell["oid"])
        leg["sell"] = None

    # 4. maintain entry buys (idle or long-with-room; never over the cap)
    notional = leg["qty"] * mid + sum(b["qty"] * b["price"] for b in leg["buys"])
    cap = equity * SIZING_FRACTION * MAX_LEGS_PER_PAIR
    BOOK.save()  # persist fill bookkeeping before any new placement
    if allow_entries and not halted and not inst["close_only"]:
        need = MAX_LEGS_PER_PAIR - len(leg["buys"])
        while need > 0 and notional < cap:
            price = mid * (1.0 - BUY_OFFSET)
            qty = min((equity * SIZING_FRACTION) / price,
                      (cap - notional) / price)
            qty_str = fmt_qty(qty, inst["qty_increment"])
            if float(qty_str) < inst["min_qty"]:
                if cap - notional < inst["min_qty"] * price:
                    break  # room left is under the venue minimum: stop stacking
                qty_str = fmt_qty(inst["min_qty"], inst["qty_increment"])
                if float(qty_str) < inst["min_qty"]:
                    break
            buy = place(sym, "buy", fmt_price(price, inst["price_increment"]), qty_str)
            buy["ref_mid"] = mid
            leg["buys"].append(buy)
            notional += float(qty_str) * mid
            need -= 1

    # 5. requote stale buys after drift or age
    fresh = []
    for buy in leg["buys"]:
        stale = (time.time() - buy["placed_at"] > MAX_AGE_SECONDS) or (
            buy.get("ref_mid") and abs(mid - buy["ref_mid"]) / mid > REQUOTE_DRIFT)
        if stale and allow_entries:
            cancel_order(buy["oid"])
            log(f"requote: pulled buy {buy['oid']} on drift/age")
        else:
            fresh.append(buy)
    leg["buys"] = fresh

    BOOK.save()


def kill_switch(equity, now_utc):
    day = now_utc.strftime("%Y-%m-%d")
    if BOOK.data.get("day") != day:
        BOOK.data["day"] = day
        BOOK.data["day_start_equity"] = equity
        BOOK.save()
        log(f"new UTC day {day}; start equity {equity:.2f}")
    start = BOOK.data.get("day_start_equity") or equity
    drop = (start - equity) / start if start else 0.0
    if drop > KILL_SWITCH_DROP:
        log(f"KILL SWITCH: equity down {drop:.2%} today; no new entries")
        return True
    return False


def status_report():
    print(json.dumps(BOOK.data, indent=1))


def run_forever():
    log(f"start; state={STATE_PATH} api={API_BASE}")
    inst_cache = {}
    inst_at = 0.0
    while True:
        now_utc = datetime.now(timezone.utc)
        if now_utc >= DEADLINE_UTC:
            log("deadline reached; exiting bot loop")
            break
        try:
            if time.time() - inst_at > INSTRUMENT_REFRESH or not inst_cache:
                inst_cache = fx_instruments()
                inst_at = time.time()
                log(f"instruments: " + ", ".join(
                    f"{s}(tradable={v['tradable']})" for s, v in sorted(inst_cache.items())))
            if not inst_cache:
                log("no tradable KRAKEN fx pairs listed; waiting")
                time.sleep(POLL_SECONDS * 2)
                continue
            open_now = market_open_ny(now_utc)
            if not open_now:
                log("venue closed / rollover pause; resting")
                time.sleep(POLL_SECONDS * 2)
                continue
            mids = kraken_mids()
            equity = account_equity()
            halted = kill_switch(equity, now_utc)
            allow_entries = now_utc.astimezone(NY) < FINAL_ENTRY_CUTOFF_NY
            for sym, inst in sorted(inst_cache.items()):
                mid = mids.get(sym)
                if not mid:
                    continue
                try:
                    sync_leg(sym, inst, mid, equity, halted, allow_entries)
                except RuntimeError as err:
                    log(f"sync {sym} failed: {err}")
        except Exception as exc:  # noqa: BLE001 — loop must survive anything
            log(f"cycle error: {exc!r}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    if "--status" in sys.argv:
        status_report()
        raise SystemExit(0)
    run_forever()
