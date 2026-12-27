"""
loops/price_alerts.py — Watches price alerts and sends one Telegram message when a level is touched.

Read-only towards the broker: one batch price request every few seconds, and only while an alert is waiting
and the market is open. This module never places, changes or cancels an order.

Prices come from Zerodha only (exchange prices, whichever chart the alert was set on). Dhan is not asked and is
not a fallback: its limits are shared with live trading, and one broker's feed never stands in for the other's.

A touch between two looks is not missed: the day's high and low are compared with those seen last time. An extreme
that is unchanged since the last look says nothing new, so an old high can't set off a new alert.
"""
import asyncio
import logging
import time

import app_state
import kite_client
import telegram_alerts
from broadcaster import broadcast_log
from database import log_event
from db_alerts import fire_price_alert, list_price_alerts, update_price_alert
from utils import is_market_open, ist_now

logger = logging.getLogger("price_alerts")

POLL_S          = 3.0
RESEND_S        = 60.0     # a Telegram message that failed is tried again this often ...
RESEND_FOR_S    = 3600.0   # ... for this long after the touch
BLIND_AFTER_S   = 300.0    # market open, alerts waiting, no prices: say so once a day

last_prices: dict = {}     # "NSE:TRENT" -> last price, for the list on screen
last_ok: float = 0.0       # time.time() of the last answer that held prices
_fired: dict = {}          # id -> {"at": monotonic, "last": monotonic} of messages still to be sent
_blind_since = None
_blind_day = None


def key_of(a: dict) -> str:
    return f"{a['exchange']}:{a['tradingsymbol']}"


def look(alert: dict, q: dict) -> tuple:
    """One alert against one quote. Returns (touch price or None, fields to remember)."""
    ltp, high, low = q["last_price"], q.get("high") or 0, q.get("low") or 0
    direction = alert["direction"]
    if not direction:                  # set while Zerodha gave no price
        opened = ist_now().replace(hour=9, minute=15, second=0, microsecond=0, tzinfo=None).isoformat()
        start = (q.get("close") or ltp) if (alert["created_at"] or "") < opened else ltp   # an opening gap counts
        direction = "ABOVE" if alert["price"] >= start else "BELOW"
    keep = {}
    if direction != alert["direction"]:
        keep["direction"] = direction
    news = [ltp]
    if direction == "ABOVE" and high > 0 and high != alert["seen_high"]:
        if alert["seen_high"] is not None:
            news.append(high)          # a new high, or a new day's high: made while this alert was waiting
        keep["seen_high"] = high
    if direction == "BELOW" and low > 0 and low != alert["seen_low"]:
        if alert["seen_low"] is not None:
            news.append(low)
        keep["seen_low"] = low
    hit = max(news) >= alert["price"] if direction == "ABOVE" else min(news) <= alert["price"]
    return (ltp if hit else None), keep


async def _tell(alert: dict, price: float) -> bool:
    ok = await telegram_alerts.alert_price_touched(alert["exchange"], alert["tradingsymbol"], alert["price"],
                                                   alert["direction"], price)
    if ok:
        await asyncio.to_thread(update_price_alert, alert["id"], notified=1)
        _fired.pop(alert["id"], None)
    return ok


async def _resend() -> None:
    now = time.monotonic()
    due = [i for i, t in _fired.items() if now - t["last"] >= RESEND_S]
    if not due:
        return
    rows = {a["id"]: a for a in await asyncio.to_thread(list_price_alerts, "FIRED")}
    for i in due:
        if i not in rows or now - _fired[i]["at"] > RESEND_FOR_S:
            _fired.pop(i, None)
            continue
        _fired[i]["last"] = now
        await _tell(rows[i], rows[i]["fired_price"])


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
        await telegram_alerts.alert_price_alerts_blind(count)


async def check_once() -> int:
    """One look at every waiting alert. Returns how many were touched."""
    global last_ok
    await _resend()
    if not is_market_open():
        await _note_blind(0, False)
        return 0
    alerts = await asyncio.to_thread(list_price_alerts, "ACTIVE")
    if not alerts:
        await _note_blind(0, False)
        return 0
    quotes = await asyncio.to_thread(kite_client.get_ohlc_by_symbol, sorted({key_of(a) for a in alerts}))
    await _note_blind(len(alerts), not quotes)
    if not quotes:
        return 0
    last_ok = time.time()
    last_prices.update({k: q["last_price"] for k, q in quotes.items()})
    touched = 0
    for a in alerts:
        q = quotes.get(key_of(a))
        if not q:
            continue
        price, keep = look(a, q)
        if keep:
            await asyncio.to_thread(lambda i=a["id"], k=keep: update_price_alert(i, **k))
            a.update(keep)
        if price is None or not await asyncio.to_thread(fire_price_alert, a["id"], price):
            continue
        touched += 1
        log_event(None, "PRICE_ALERT", {"symbol": a["tradingsymbol"], "exchange": a["exchange"],
                                        "level": a["price"], "price": price})
        now = time.monotonic()
        _fired[a["id"]] = {"at": now, "last": now}
        asyncio.create_task(_tell(dict(a), price))
        await broadcast_log("PRICE_ALERT", f"{a['tradingsymbol']} touched {a['price']:.2f} (now {price:.2f}).",
                            level="INFO")
    return touched


def _load_unsent() -> None:
    """After a restart: messages of the last hour that never went out."""
    import datetime
    since = (datetime.datetime.now() - datetime.timedelta(seconds=RESEND_FOR_S)).isoformat()
    for a in list_price_alerts("FIRED"):
        if not a["notified"] and (a["fired_at"] or "") >= since:
            _fired[a["id"]] = {"at": time.monotonic(), "last": time.monotonic() - RESEND_S}


async def run_price_alert_loop() -> None:
    logger.info("Price alert loop started")
    try:
        await asyncio.to_thread(_load_unsent)
    except Exception as exc:
        logger.warning(f"Price alerts: could not read unsent messages: {exc}")
    while not app_state.shutdown_requested:
        try:
            await check_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(f"Price alert check failed (non-fatal): {exc}")
        await asyncio.sleep(POLL_S)
