"""
loops/price_alerts.py — Watches price alerts and sends a Telegram message when one is true (rules: alert_rules.py).

Read-only towards the broker: one batch price request every few seconds while an alert is waiting and the market is
open, and price history once per bar for alerts on EMA, SMA or RSI. This module never places, changes or cancels an order.

Prices come from Zerodha only (exchange prices, whichever chart the alert was set on). Dhan is not asked and is
not a fallback: its limits are shared with live trading, and one broker's feed never stands in for the other's.

A touch between two looks is not missed: the day's high and low are compared with those seen last time. An extreme
that is unchanged since the last look says nothing new, so an old high can't set off a new alert.

Splits and bonuses: Zerodha rewrites its daily history before the open on the ex-date. The closes stored with each
alert are compared with the same days' closes read again; the same ratio on two days means the price scale changed,
and the alert's prices are multiplied by it. Options and futures end after 15:30 on their expiry day.
"""
import asyncio
import datetime
import logging
import re
import time

import app_state
import kite_client
import telegram_alerts
import web_push
from alert_rules import EVENTS, INTERVALS, Look, check, needs_candles, scale
from broadcaster import broadcast_log
from database import log_event
from db_alerts import (list_price_alerts, list_rings, now_ist, purge_old_alerts,
                       ring_price_alert, ring_sent, update_price_alert)
from nse_holidays import is_trading_day
from utils import is_market_open, ist_now

logger = logging.getLogger("price_alerts")

POLL_S          = 3.0
RESEND_S        = 60.0     # a Telegram message that failed is tried again this often ...
RESEND_FOR_S    = 3600.0   # ... for this long after the ring
BLIND_AFTER_S   = 300.0    # market open, alerts waiting, no prices: say so once a day
AGAIN_AFTER_S   = 60.0     # "every time" rings at most once a minute
KEEP_DAYS       = 30       # ended alerts and rings
GAP             = 0.18     # a stock this far from its last known close may have had a split or bonus
MIN_FACTOR      = 0.02     # smaller changes of an old close are corrections, not corporate actions
CARE_EVERY_S    = 60.0
_LOOKBACK_DAYS  = {"1m": 5, "3m": 8, "5m": 12, "15m": 30, "30m": 60, "1h": 120, "1D": 420}

last_prices: dict = {}     # "NSE:TRENT" -> last price, for the list on screen
last_ok: float = 0.0       # time.time() of the last answer that held prices
_sent_try: dict = {}       # ring id -> monotonic time of the last try
_rang: dict = {}           # alert id -> monotonic time of its last ring
_rang_bar: dict = {}       # alert id -> bar in which it last rang
_hits: dict = {}           # alert id -> {condition number: bar in which it was true}, for several conditions together
_bar_seen: dict = {}       # alert id -> (bar, last price in it), for "once per bar close"
_minutes: dict = {}        # "NSE:TRENT" -> {minute of the day: (low, high)}
_minutes_day = None
_candles: dict = {}        # ("NSE:TRENT", "5m") -> {"bar", "closes", "tries", "next"}
_checked: dict = {}        # "NSE:TRENT" -> day on which splits and bonuses were looked for
_no_history: dict = {}     # "NSE:TRENT" -> monotonic time before which its history is not asked again
_care_next = 0.0
_blind_since = None
_blind_day = None
_tasks: set = set()


def key_of(a: dict) -> str:
    return f"{a['exchange']}:{a['tradingsymbol']}"


def _naive_now() -> datetime.datetime:
    return ist_now().replace(tzinfo=None)


def bar_of(now: datetime.datetime, interval: str) -> tuple:
    """(day, number of the bar since 09:15); after 15:30 one more, so that the last bar counts as closed."""
    n = INTERVALS[interval]
    mins = int((now - now.replace(hour=9, minute=15, second=0, microsecond=0)).total_seconds() // 60)
    return now.date().isoformat(), (375 + n - 1) // n if mins >= 375 else max(mins, 0) // n


def _background(coro) -> None:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


# ── What an alert says ────────────────────────────────────────────────────────

def fill_in(text: str, a: dict, q: dict, price: float) -> str:
    now = _naive_now().strftime("%d-%b-%Y %H:%M:%S")
    values = {"ticker": a["tradingsymbol"], "symbol": a["tradingsymbol"], "exchange": a["exchange"], "close": f"{price:.2f}",
              "price": f"{price:.2f}", "open": f"{q.get('open') or 0:.2f}", "high": f"{q.get('high') or 0:.2f}",
              "low": f"{q.get('low') or 0:.2f}", "interval": a["interval"], "time": now, "timenow": now}
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: values.get(m.group(1).lower(), m.group(0)), text)


async def _tell(ring: dict, note: str = "") -> bool:
    _sent_try[ring["id"]] = time.monotonic()
    ok = await telegram_alerts.alert_price_rang(ring["title"], ring["text"], ring["exchange"], ring["price"] or 0, note)
    if ok:
        await asyncio.to_thread(ring_sent, ring["id"])
        _sent_try.pop(ring["id"], None)
    return ok


async def _resend() -> None:
    if not _sent_try:
        return
    now = time.monotonic()
    if all(now - t < RESEND_S for t in _sent_try.values()):
        return
    since = (_naive_now() - datetime.timedelta(seconds=RESEND_FOR_S)).isoformat()
    waiting = {r["id"]: r for r in await asyncio.to_thread(list_rings, 0, since, True)}
    for i in list(_sent_try):
        if i not in waiting:
            _sent_try.pop(i, None)
        elif now - _sent_try[i] >= RESEND_S:
            await _tell(waiting[i])


def _load_unsent() -> None:
    """After a restart: messages of the last hour that never went out."""
    since = (_naive_now() - datetime.timedelta(seconds=RESEND_FOR_S)).isoformat()
    for r in list_rings(0, since, True):
        _sent_try[r["id"]] = time.monotonic() - RESEND_S


async def _note_blind(count: int, blind: bool) -> None:
    global _blind_since, _blind_day
    if not blind:
        _blind_since = None
        return
    now = time.monotonic()
    _blind_since = _blind_since or now
    today = ist_now().date()
    if now - _blind_since >= BLIND_AFTER_S and _blind_day != today:
        _blind_day = today
        logger.warning(f"Price alerts: no Zerodha prices, {count} alert(s) not watched")
        log_event(None, "PRICE_ALERTS_BLIND", {"alerts": count})
        web_push.send_soon("Price alerts are not being watched", f"{count} alert(s) are waiting, but Zerodha gives no prices. "
                           "Check the Zerodha login in EAIR.", "alerts-blind")
        await telegram_alerts.alert_price_alerts_blind(count)


# ── Price history: only for averages and RSI ──────────────────────────────────

def _closes(a: dict, bar: tuple):
    c = _candles.get((key_of(a), a["interval"]))
    return c["closes"] if c and c["bar"] == bar and c["ready"] else None


def _fetch_candles(a: dict, bar: tuple, now: datetime.datetime) -> None:
    """Closes of the finished bars before this one. Zerodha needs a moment to finish a bar, so a missing one is asked again."""
    k, iv = (key_of(a), a["interval"]), a["interval"]
    old = _candles.get(k)
    tries = old["tries"] if old and old["bar"] == bar else 0
    start = now.replace(hour=9, minute=15, second=0, microsecond=0) + datetime.timedelta(minutes=bar[1] * INTERVALS[iv])
    if iv == "1D":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    ist = ist_now().tzinfo
    rows = kite_client.get_historical(a["instrument_id"], iv, now - datetime.timedelta(days=_LOOKBACK_DAYS[iv]), now)
    first = start.replace(tzinfo=ist).timestamp()
    rows = [r for r in rows if r["time"] < first]
    before = first - INTERVALS[iv] * 60
    whole = bool(rows) and (bar[1] == 0 or iv == "1D" or rows[-1]["time"] >= before)
    tries += 1
    _candles[k] = {"bar": bar, "closes": [r["close"] for r in rows], "tries": tries,
                   "ready": whole or (bool(rows) and tries >= 4),      # no trade in that bar: go on without it
                   "next": time.monotonic() + (4 if tries < 6 else 60)}


async def _candle_loop_once(alerts: list) -> None:
    now, wanted = _naive_now(), {}
    for a in alerts:
        if a["instrument_id"] and needs_candles(a["conditions"]):
            wanted[(key_of(a), a["interval"])] = a
    for k in [k for k in _candles if k not in wanted]:
        _candles.pop(k, None)
    for k, a in wanted.items():
        bar, c = bar_of(now, a["interval"]), _candles.get(k)
        if c and c["bar"] == bar and (c["ready"] or time.monotonic() < c["next"]):
            continue
        await asyncio.to_thread(_fetch_candles, a, bar, now)
        await asyncio.sleep(0.4)                                       # Zerodha allows 3 history requests a second


_candle_task = None


def _start_candles(alerts: list) -> None:
    """In the background: a slow history answer must not hold up the plain price alerts."""
    global _candle_task
    if (_candle_task is None or _candle_task.done()) and any(needs_candles(a["conditions"]) for a in alerts):
        async def go():
            try:
                await _candle_loop_once(alerts)
            except Exception as exc:
                logger.warning(f"Price alerts: history not read: {exc}")
        _candle_task = asyncio.create_task(go())


def _remember_minutes(quotes: dict, now: datetime.datetime) -> None:
    """Lowest and highest price of each minute of today, for the "moving" conditions."""
    global _minutes_day
    if _minutes_day != now.date():
        _minutes.clear()
        _minutes_day = now.date()
    m = now.hour * 60 + now.minute
    for k, q in quotes.items():
        p, book = q["last_price"], _minutes.setdefault(k, {})
        low, high = book.get(m, (p, p))
        book[m] = (min(low, p), max(high, p))


def _window(key: str, bar: tuple, interval: str):
    def over(bars: int):
        n = INTERVALS[interval]
        start, end = 555 + max(0, bar[1] - bars + 1) * n, 555 + (bar[1] + 1) * n          # 555 = 09:15
        seen = [v for m, v in _minutes.get(key, {}).items() if start <= m < end]
        return (min(v[0] for v in seen), max(v[1] for v in seen)) if seen else None
    return over


# ── One look at one alert ─────────────────────────────────────────────────────

def _judge(a: dict, look: Look, bar: tuple, together: bool) -> tuple:
    """(all conditions true, new sides). together: with several conditions, a crossing counts until its bar ends."""
    sides = list(a["state"].get("side") or [])
    sides += [None] * (len(a["conditions"]) - len(sides))
    hits, every, new = _hits.setdefault(a["id"], {}) if together else {}, True, []
    for i, c in enumerate(a["conditions"]):
        yes, side = check(c, sides[i], look)
        new.append(side)
        if yes and c["op"] in EVENTS:
            hits[i] = bar
        every = every and bool(yes or (yes is not None and hits.get(i) == bar))
    return every, new


def examine(a: dict, q: dict, now: datetime.datetime) -> tuple:
    """One alert against one quote. Returns (price if it rings else None, fields to remember)."""
    ltp, high, low, keep = q["last_price"], q.get("high") or 0, q.get("low") or 0, {}
    bar, i, state = bar_of(now, a["interval"]), a["id"], a["state"]
    if state.get("fresh"):                      # set while Zerodha gave no price: start from here
        opened = now.replace(hour=9, minute=15, second=0, microsecond=0).isoformat()
        start = (q.get("close") or ltp) if (a["created_at"] or "") < opened else ltp      # an opening gap counts
        a = {**a, "state": {"side": [check(c, None, Look(start))[1] if c["op"] in EVENTS else None for c in a["conditions"]]}}
        keep["state"] = a["state"]

    if a["trigger"] == "close":                 # the finished bar is judged by its last price, once
        before = _bar_seen.get(i)
        _bar_seen[i] = (bar, ltp)
        if not before or before[0] == bar or before[0][0] != bar[0]:
            return None, keep
        price = before[1]
        yes, sides = _judge(a, Look(price, closes=_closes(a, before[0]), window=_window(key_of(a), before[0], a["interval"])),
                            before[0], False)
    else:
        news_high = high if high > 0 and high != a["seen_high"] and a["seen_high"] is not None else ltp
        news_low = low if low > 0 and low != a["seen_low"] and a["seen_low"] is not None else ltp
        if high > 0 and high != a["seen_high"]:
            keep["seen_high"] = high
        if low > 0 and low != a["seen_low"]:
            keep["seen_low"] = low
        price = ltp
        yes, sides = _judge(a, Look(ltp, news_high, news_low, _closes(a, bar), _window(key_of(a), bar, a["interval"])),
                            bar, len(a["conditions"]) > 1)
    if sides != a["state"].get("side"):
        keep["state"] = {"side": sides}
    if not yes:
        return None, keep
    if a["trigger"] == "every" and time.monotonic() - _rang.get(i, -1e9) < AGAIN_AFTER_S:
        return None, keep
    if a["trigger"] == "bar" and _rang_bar.get(i) == bar:
        return None, keep
    return price, keep


def _maybe_split(a: dict, price: float, now: datetime.datetime) -> str:
    """A warning for the message when a stock is far from its last known close and that could not be explained."""
    if a["exchange"] not in ("NSE", "BSE") or not a["refs"] or _checked.get(key_of(a)) == now.date():
        return ""
    ref = a["refs"][max(a["refs"])]
    if ref and abs(price / ref - 1) > GAP:
        return f"The price is {abs(price / ref - 1) * 100:.0f}% away from its last close. This may be a split or bonus: check the alert price."
    return ""


async def check_once() -> int:
    """One look at every waiting alert. Returns how many rang."""
    global last_ok
    await _resend()
    now = _naive_now()
    just_closed = now.weekday() < 5 and datetime.time(15, 30) < now.time() < datetime.time(15, 32)   # last bar's close
    if not (is_market_open() or just_closed) or not is_trading_day(now.date()):
        await _note_blind(0, False)
        return 0
    alerts = await asyncio.to_thread(list_price_alerts, "ACTIVE")
    if just_closed:
        alerts = [a for a in alerts if a["trigger"] == "close"]
    if not alerts:
        await _note_blind(0, False)
        return 0
    quotes = await asyncio.to_thread(kite_client.get_ohlc_by_symbol, sorted({key_of(a) for a in alerts}))
    await _note_blind(len(alerts), not quotes)
    if not quotes:
        return 0
    last_ok = time.time()
    last_prices.update({k: q["last_price"] for k, q in quotes.items()})
    if not just_closed:
        _remember_minutes(quotes, now)
    rang = 0
    for a in alerts:
        q = quotes.get(key_of(a))
        if not q or (a["expires_at"] and a["expires_at"] <= now.isoformat()):
            continue
        price, keep = examine(a, q, now)
        if price is None:
            if keep:
                await asyncio.to_thread(lambda a=a, k=keep: update_price_alert(a["id"], a, **k))
            continue
        title = a["name"] or a["tradingsymbol"]
        text = fill_in(a["message"], a, q, price) if a["message"] else a["text"]
        ring = await asyncio.to_thread(ring_price_alert, a, price, title, text, keep.pop("state", None) or a["state"])
        if not ring:
            continue
        if keep and a["trigger"] != "once":
            await asyncio.to_thread(lambda a=a, k=keep: update_price_alert(a["id"], a, **k))
        _rang[a["id"]], _rang_bar[a["id"]] = time.monotonic(), bar_of(now, a["interval"])
        _hits.pop(a["id"], None)
        rang += 1
        log_event(None, "PRICE_ALERT", {"symbol": a["tradingsymbol"], "exchange": a["exchange"], "alert": a["text"], "price": price})
        note = _maybe_split(a, price, now)
        if a["notify"]["phone"]:
            web_push.send_soon(title, "\n".join(x for x in (text, f"Now ₹{price:.2f}", note) if x), f"alert-{ring['id']}")
        if ring["notified"] == 0:
            _background(_tell(ring, note))
        await broadcast_log("PRICE_ALERT", f"{a['text']} (now {price:.2f}).", level="INFO")
    _start_candles(alerts)
    return rang


# ── Splits, bonuses, expiry: about once a minute, also while the market is closed ────────────────────────────────

def split_factor(refs: dict, closes: dict):
    """How the price scale changed since refs were stored: 0.5 after a 1:2 split. None: nothing in common to compare."""
    ratios = [closes[d] / refs[d] for d in sorted(refs) if refs[d] and closes.get(d)]
    if not ratios:
        return None
    f = sorted(ratios)[len(ratios) // 2]
    agree = [r for r in ratios if abs(r / f - 1) < 0.005]
    return f if abs(f - 1) >= MIN_FACTOR and len(agree) >= 2 and len(agree) * 2 > len(ratios) else 1.0


def _daily_closes(a: dict, now: datetime.datetime) -> dict:
    rows = kite_client.get_historical(a["instrument_id"], "1D", now - datetime.timedelta(days=20), now)
    tz = ist_now().tzinfo
    days = {datetime.datetime.fromtimestamp(r["time"], tz).date().isoformat(): r["close"] for r in rows if r["close"] > 0}
    days.pop(now.date().isoformat(), None)                              # today isn't finished
    return days


def _find_contracts(alerts: list) -> None:
    by_exchange: dict = {}
    for a in alerts:
        if not a["instrument_id"]:
            by_exchange.setdefault(a["exchange"], []).append(a)
    for exchange, group in by_exchange.items():
        found = kite_client.find_contracts(exchange, {a["tradingsymbol"] for a in group})
        for a in group:
            c = found.get(a["tradingsymbol"])
            if c:
                a["instrument_id"], a["contract_expiry"] = c["token"], c["expiry"] or None
                update_price_alert(a["id"], a, instrument_id=c["token"], contract_expiry=c["expiry"] or None)


def _look_after() -> list:
    """Returns the lines for one Telegram message."""
    now, lines = _naive_now(), []
    today, clock = now.date(), now.time()
    alerts = list_price_alerts("ACTIVE", "PAUSED")
    for a in list(alerts):
        gone = a["contract_expiry"] and (a["contract_expiry"] < today.isoformat() or (
            a["contract_expiry"] == today.isoformat() and clock >= datetime.time(15, 30)))
        late = a["expires_at"] and a["expires_at"] <= now.isoformat()
        if (gone or late) and update_price_alert(a["id"], a, status="EXPIRED", ended_at=now_ist(),
                                                 ended_why="contract expired" if gone else "end date reached"):
            alerts.remove(a)
            lines.append(f"{a['text']}: ended, " + ("the contract has expired." if gone else "its end date is reached."))
    _find_contracts(alerts)

    # After 08:45 Zerodha's history is on the new scale on an ex-date (it is rewritten before the open).
    by_key: dict = {}
    for a in alerts:
        if a["exchange"] in ("NSE", "BSE") and a["instrument_id"]:
            by_key.setdefault(key_of(a), []).append(a)
    morning = is_trading_day(today) and clock >= datetime.time(8, 45)
    for k, group in by_key.items():
        due = morning and _checked.get(k) != today
        if (not due and all(a["refs"] for a in group)) or time.monotonic() < _no_history.get(k, 0):
            continue
        closes = _daily_closes(group[0], now)
        time.sleep(0.4)
        if not closes:
            _no_history[k] = time.monotonic() + 300
            continue
        last = {d: closes[d] for d in sorted(closes)[-4:]}
        for a in group:
            f = split_factor(a["refs"], closes) if a["refs"] else 1.0
            if f is None:
                f = 1.0
            fields = {"refs": last}
            if f != 1.0:
                fields.update(conditions=scale(a["conditions"], f), seen_high=None, seen_low=None)
            if (f != 1.0 or a["refs"] != last) and update_price_alert(a["id"], a, **fields) and f != 1.0:
                new = next((x for x in list_price_alerts("ACTIVE", "PAUSED") if x["id"] == a["id"]), a)
                lines.append(f"{a['text']}: the share price was adjusted (split, bonus or similar). The alert is now: {new['text']}.")
                log_event(None, "PRICE_ALERT_ADJUSTED", {"symbol": a["tradingsymbol"], "factor": round(f, 4), "alert": new["text"]})
        if morning:
            _checked[k] = today
    purge_old_alerts((now - datetime.timedelta(days=KEEP_DAYS)).isoformat())
    return lines


async def look_after() -> None:
    global _care_next
    if time.monotonic() < _care_next:
        return
    _care_next = time.monotonic() + CARE_EVERY_S
    lines = await asyncio.to_thread(_look_after)
    if lines:
        web_push.send_soon("Price alerts", "\n".join(lines), f"alerts-{int(time.time())}")
        await telegram_alerts.alert_price_alert_notes(lines)


def forget(alert_id: int) -> None:
    """An alert was changed or deleted: nothing seen before counts."""
    for d in (_rang, _rang_bar, _hits, _bar_seen):
        d.pop(alert_id, None)


def look_after_soon() -> None:
    """A new alert was set: read its contract and closes at the next turn."""
    global _care_next
    _care_next = 0.0


async def _care_loop() -> None:
    while not app_state.shutdown_requested:
        try:
            await look_after()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(f"Price alerts: daily care failed (non-fatal): {exc}")
        await asyncio.sleep(POLL_S)


async def run_price_alert_loop() -> None:
    logger.info("Price alert loop started")
    try:
        await asyncio.to_thread(_load_unsent)
    except Exception as exc:
        logger.warning(f"Price alerts: could not read unsent messages: {exc}")
    care = asyncio.create_task(_care_loop())        # on its own: history can be slow, the looks must not wait for it
    try:
        while not app_state.shutdown_requested:
            try:
                await check_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"Price alert check failed (non-fatal): {exc}")
            await asyncio.sleep(POLL_S)
    finally:
        care.cancel()
