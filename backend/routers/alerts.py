"""
routers/alerts.py — Price alerts. They send a message; they can never place an order.

Routes:
    GET    /api/alerts                 waiting and ended alerts
    POST   /api/alerts                 {"symbol": "TRENT", "exchange": "NSE", "price": 5200}, or "conditions" and the rest
    PUT    /api/alerts/{id}            the same body: replaces the alert and sets it again
    POST   /api/alerts/{id}/pause, /api/alerts/{id}/resume
    DELETE /api/alerts/{id}
    GET    /api/alerts/quote           last price of a stock, index, future or option, for the form
    GET    /api/alerts/rings?after=ID  what rang since then, for the pop-up and sound on an open page
"""
import asyncio
import datetime
import math
import re
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import kite_client
import web_push
from alert_rules import INTERVALS, TRIGGERS, BadAlert, Look, clean_conditions, first_side, needs_candles
from config import settings
from database import log_event
from db_alerts import (NOTIFY, count_waiting_price_alerts, create_price_alert, delete_price_alert, get_price_alert,
                       list_price_alerts, list_rings, now_ist, update_price_alert)
from loops import price_alerts as watcher
from utils import ist_now

router = APIRouter()

MAX_WAITING = 400
MAX_CANDLES = 20             # different stock and interval pairs with an average or RSI
EXCHANGES   = ("NSE", "BSE", "NFO", "BFO")
# Short index names (as on Dhan's charts) -> the name Zerodha prices them under.
INDEX_NAMES = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK", "FINNIFTY": "NIFTY FIN SERVICE",
               "MIDCPNIFTY": "NIFTY MID SELECT", "NIFTYNXT50": "NIFTY NEXT 50"}


class NewAlert(BaseModel):
    symbol:     str
    exchange:   str = "NSE"                     # or INDICES for an index
    price:      Optional[float] = None          # short for one condition: price crossing this value
    conditions: Optional[List[dict]] = None     # see alert_rules.py
    trigger:    str = "once"
    interval:   str = "1m"
    expires_at: Optional[str] = None            # Indian time, "2027-01-26T15:30"; None: no end date
    name:       Optional[str] = None
    message:    Optional[str] = None
    notify:     Optional[Dict[str, bool]] = None


def _telegram_ready() -> bool:
    return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID)


async def _warnings(prices_ok: bool = True) -> list:
    out = []
    if not _telegram_ready() and not await asyncio.to_thread(web_push.has_devices):
        out.append("Neither Telegram (Settings, Alerts) nor a phone is set up, so no message can be sent.")
    if not prices_ok:
        out.append("Zerodha gives no price for it right now. Alerts are watched only while Zerodha is logged in.")
    return out


async def _resolve(symbol: str, exchange: str) -> tuple:
    """(exchange, symbol, quote or None) under the names Zerodha uses."""
    symbol, exchange = symbol.strip().upper(), exchange.strip().upper()
    if not re.fullmatch(r"[A-Z0-9&_ .-]{1,60}", symbol):
        raise HTTPException(400, "That symbol name can't be used.")
    if exchange not in EXCHANGES + ("INDICES",):
        raise HTTPException(400, "Alerts work on NSE and BSE stocks, their indices and their options and futures.")
    if exchange == "INDICES":
        symbol = INDEX_NAMES.get(symbol, symbol)
        tries = ["NSE", "BSE"] if symbol.startswith("NIFTY") or symbol.startswith("INDIA") else ["BSE", "NSE"]
    else:
        tries = [exchange]
    quotes = await asyncio.to_thread(kite_client.get_ohlc_by_symbol, [f"{x}:{symbol}" for x in tries])
    exchange = next((x for x in tries if f"{x}:{symbol}" in quotes), tries[0])
    q = quotes.get(f"{exchange}:{symbol}")
    if q:
        watcher.last_prices[f"{exchange}:{symbol}"] = q["last_price"]
    return exchange, symbol, q


def _start(conditions: list, q: Optional[dict]) -> dict:
    """Where the price stands now, so that only what happens from here on counts."""
    if not q:
        return {"state": {"fresh": True, "side": [None] * len(conditions)}, "seen_high": None, "seen_low": None}
    look = Look(q["last_price"])
    return {"state": {"side": [first_side(c, look) for c in conditions]},
            "seen_high": q.get("high") or None, "seen_low": q.get("low") or None}


def _read(req: NewAlert) -> dict:
    """The user's settings, checked."""
    try:
        if req.conditions is None and (req.price is None or not math.isfinite(req.price)):
            raise BadAlert("The price must be above zero.")
        conditions = clean_conditions(req.conditions if req.conditions is not None else [{"a": req.price}])
        if req.trigger not in TRIGGERS or req.interval not in INTERVALS:
            raise BadAlert("That trigger or interval is not known.")
        ends = None
        if req.expires_at:
            try:
                t = datetime.datetime.fromisoformat(req.expires_at)
            except ValueError:
                raise BadAlert("The end date can't be read.")
            t = t.astimezone(ist_now().tzinfo).replace(tzinfo=None) if t.tzinfo else t
            if t <= ist_now().replace(tzinfo=None):
                raise BadAlert("The end date is in the past.")
            ends = t.isoformat(timespec="minutes")
        name, message = (req.name or "").strip(), (req.message or "").strip()
        if len(name) > 80 or len(message) > 1000:
            raise BadAlert("The name can have 80 characters and the message 1,000.")
        notify = {k: bool((req.notify or {}).get(k, True)) for k in NOTIFY}
        if not any(notify.values()):
            raise BadAlert("Choose at least one way to be told.")
    except BadAlert as e:
        raise HTTPException(400, str(e))
    return {"conditions": conditions, "trigger": req.trigger, "interval": req.interval, "expires_at": ends,
            "name": name or None, "message": message or None, "notify": notify}


def _room_for_candles(fields: dict, exchange: str, symbol: str, but: int = 0) -> None:
    if not needs_candles(fields["conditions"]):
        return
    pairs = {(watcher.key_of(a), a["interval"]) for a in list_price_alerts("ACTIVE", "PAUSED")
             if a["id"] != but and needs_candles(a["conditions"])}
    if len(pairs | {(f"{exchange}:{symbol}", fields["interval"])}) > MAX_CANDLES:
        raise HTTPException(400, f"EMA, SMA and RSI alerts work on {MAX_CANDLES} different stock and interval pairs at most.")


def _shown(a: dict) -> dict:
    a["last_price"] = watcher.last_prices.get(watcher.key_of(a))
    side = (a["state"].get("side") or [None])[0]
    a["direction"] = {-1: "ABOVE", 1: "BELOW"}.get(side) if a["conditions"][0]["op"] == "cross" else None
    a["notified"] = 1
    for k in ("state", "refs", "seen_high", "seen_low", "instrument_id"):
        a.pop(k, None)
    return a


@router.get("/api/alerts")
async def get_alerts():
    rows = [_shown(a) for a in await asyncio.to_thread(list_price_alerts)]
    unsent = {r["alert_id"] for r in await asyncio.to_thread(list_rings, 0, "", True, 200)}
    for a in rows:
        a["notified"] = int(a["id"] not in unsent)
    ended = sorted((a for a in rows if a["status"] in ("FIRED", "EXPIRED")),
                   key=lambda a: a["ended_at"] or a["fired_at"] or "", reverse=True)
    return {"active": [a for a in rows if a["status"] in ("ACTIVE", "PAUSED")], "fired": ended[:50],
            "warnings": await _warnings()}


@router.get("/api/alerts/quote")
async def alert_quote(symbol: str, exchange: str = "NSE"):
    exchange, symbol, q = await _resolve(symbol, exchange)
    return {"exchange": exchange, "symbol": symbol, "last_price": q["last_price"] if q else None,
            "close": (q or {}).get("close") or None}


@router.get("/api/alerts/rings")
async def alert_rings(after: int = -1):
    """after=-1 only says where the list stands, so that a page just opened doesn't repeat old rings."""
    if after < 0:
        rows = await asyncio.to_thread(list_rings, 0, "", False, 1)
        return {"last": rows[0]["id"] if rows else 0, "rings": []}
    since = (ist_now().replace(tzinfo=None) - datetime.timedelta(minutes=2)).isoformat()
    rows = await asyncio.to_thread(list_rings, after, "", False, 20)
    if not rows:                                                  # the list may have been emptied, and then counts from 1 again
        newest = await asyncio.to_thread(list_rings, 0, "", False, 1)
        return {"last": min(after, newest[0]["id"]) if newest else 0, "rings": []}
    return {"last": rows[0]["id"],
            "rings": [r for r in reversed(rows) if r["at"] >= since and (r["popup"] or r["sound"])]}


@router.post("/api/alerts")
async def add_alert(req: NewAlert):
    fields = _read(req)
    exchange, symbol, q = await _resolve(req.symbol, req.exchange)
    if await asyncio.to_thread(count_waiting_price_alerts) >= MAX_WAITING:
        raise HTTPException(400, f"{MAX_WAITING} alerts are already waiting. Delete some first.")
    await asyncio.to_thread(_room_for_candles, fields, exchange, symbol)
    alert, created = await asyncio.to_thread(
        lambda: create_price_alert(exchange, symbol, **fields, **_start(fields["conditions"], q)))
    if created:
        log_event(None, "PRICE_ALERT_SET", {"symbol": symbol, "exchange": exchange, "alert": alert["text"]})
        watcher.look_after_soon()
    return {"status": "created" if created else "exists", "alert": _shown(alert), "warnings": await _warnings(bool(q))}


async def _set_again(alert_id: int, exchange: str, symbol: str, q: Optional[dict], fields: dict) -> dict:
    conditions = fields.get("conditions") or (await asyncio.to_thread(get_price_alert, alert_id))["conditions"]
    await asyncio.to_thread(lambda: update_price_alert(
        alert_id, None, **{**fields, "conditions": conditions}, **_start(conditions, q), exchange=exchange, tradingsymbol=symbol,
        status="ACTIVE", created_at=now_ist(), ended_at=None, ended_why=None))
    watcher.forget(alert_id)
    watcher.look_after_soon()
    alert = await asyncio.to_thread(get_price_alert, alert_id)
    if not alert:
        raise HTTPException(404, "That alert is gone.")
    return {"status": "saved", "alert": _shown(alert), "warnings": await _warnings(bool(q))}


@router.put("/api/alerts/{alert_id}")
async def change_alert(alert_id: int, req: NewAlert):
    old = await asyncio.to_thread(get_price_alert, alert_id)
    if not old:
        raise HTTPException(404, "That alert is gone.")
    fields = _read(req)
    exchange, symbol, q = await _resolve(req.symbol, req.exchange)
    if old["status"] in ("FIRED", "EXPIRED") and await asyncio.to_thread(count_waiting_price_alerts) >= MAX_WAITING:
        raise HTTPException(400, f"{MAX_WAITING} alerts are already waiting. Delete some first.")
    if old["contract_expiry"] and old["ended_why"] == "contract expired" and symbol == old["tradingsymbol"]:
        raise HTTPException(400, "This contract has expired.")
    await asyncio.to_thread(_room_for_candles, fields, exchange, symbol, alert_id)
    fields.update(refs=None)                     # the prices just typed are on today's scale
    if (exchange, symbol) != (old["exchange"], old["tradingsymbol"]):
        fields.update(instrument_id=None, contract_expiry=None)
    out = await _set_again(alert_id, exchange, symbol, q, fields)
    log_event(None, "PRICE_ALERT_CHANGED", {"symbol": symbol, "exchange": exchange, "alert": out["alert"]["text"]})
    return out


@router.post("/api/alerts/{alert_id}/pause")
async def pause_alert(alert_id: int):
    a = await asyncio.to_thread(get_price_alert, alert_id)
    if not a or a["status"] not in ("ACTIVE", "PAUSED"):
        raise HTTPException(404, "That alert is not waiting any more.")
    await asyncio.to_thread(lambda: update_price_alert(alert_id, a, status="PAUSED"))
    return {"status": "paused"}


@router.post("/api/alerts/{alert_id}/resume")
async def resume_alert(alert_id: int):
    a = await asyncio.to_thread(get_price_alert, alert_id)
    if not a or a["status"] != "PAUSED":
        raise HTTPException(404, "That alert is not paused.")
    exchange, symbol, q = await _resolve(a["tradingsymbol"], a["exchange"])
    return await _set_again(alert_id, exchange, symbol, q, {})


@router.delete("/api/alerts/{alert_id}")
async def remove_alert(alert_id: int):
    if not await asyncio.to_thread(delete_price_alert, alert_id):
        raise HTTPException(404, "That alert is already gone.")
    watcher.forget(alert_id)
    log_event(None, "PRICE_ALERT_DELETED", {"id": alert_id})
    return {"status": "deleted"}
