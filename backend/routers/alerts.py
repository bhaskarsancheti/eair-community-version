"""
routers/alerts.py — Price alerts. They send a Telegram message; they can never place an order.

Routes:
    GET    /api/alerts
    POST   /api/alerts          {"symbol": "TRENT", "exchange": "NSE", "price": 5200}
    DELETE /api/alerts/{id}
"""
import asyncio
import math
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import kite_client
from config import settings
from database import log_event
from db_alerts import count_active_price_alerts, create_price_alert, delete_price_alert, list_price_alerts
from loops import price_alerts as watcher

router = APIRouter()

MAX_ACTIVE = 200
EXCHANGES  = ("NSE", "BSE", "NFO", "BFO")
# Short index names (as on Dhan's charts) -> the name Zerodha prices them under.
INDEX_NAMES = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK", "FINNIFTY": "NIFTY FIN SERVICE",
               "MIDCPNIFTY": "NIFTY MID SELECT", "NIFTYNXT50": "NIFTY NEXT 50"}


class NewAlert(BaseModel):
    symbol:   str
    price:    float
    exchange: str = "NSE"        # or INDICES for an index


def _telegram_ready() -> bool:
    return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID)


async def _warnings(prices_ok: bool = True) -> list:
    out = []
    if not _telegram_ready():
        out.append("Telegram is not set up in EAIR (Settings, Alerts), so no message can be sent.")
    if not prices_ok:
        out.append("Zerodha gives no price for it right now. Alerts are watched only while Zerodha is logged in.")
    return out


@router.get("/api/alerts")
async def get_alerts():
    rows = await asyncio.to_thread(list_price_alerts)
    for a in rows:
        a["last_price"] = watcher.last_prices.get(watcher.key_of(a))
    return {"active": [a for a in rows if a["status"] == "ACTIVE"],
            "fired":  [a for a in rows if a["status"] == "FIRED"][:50],
            "warnings": await _warnings()}


@router.post("/api/alerts")
async def add_alert(req: NewAlert):
    symbol, exchange = req.symbol.strip().upper(), req.exchange.strip().upper()
    if not re.fullmatch(r"[A-Z0-9&_ .-]{1,60}", symbol):
        raise HTTPException(400, "That symbol name can't be used.")
    if exchange not in EXCHANGES + ("INDICES",):
        raise HTTPException(400, "Alerts work on NSE and BSE stocks, their indices and their options and futures.")
    if not math.isfinite(req.price) or not 0 < req.price < 10_000_000:
        raise HTTPException(400, "The price must be above zero.")
    price = round(req.price, 2)
    if exchange == "INDICES":
        symbol = INDEX_NAMES.get(symbol, symbol)
        tries = ["NSE", "BSE"] if symbol.startswith("NIFTY") or symbol.startswith("INDIA") else ["BSE", "NSE"]
    else:
        tries = [exchange]
    quotes = await asyncio.to_thread(kite_client.get_ohlc_by_symbol, [f"{x}:{symbol}" for x in tries])
    exchange = next((x for x in tries if f"{x}:{symbol}" in quotes), tries[0])
    q = quotes.get(f"{exchange}:{symbol}")
    if await asyncio.to_thread(count_active_price_alerts) >= MAX_ACTIVE:
        raise HTTPException(400, f"{MAX_ACTIVE} alerts are already waiting. Delete some first.")
    direction = None
    if q:
        direction = "ABOVE" if price >= q["last_price"] else "BELOW"
        watcher.last_prices[f"{exchange}:{symbol}"] = q["last_price"]
    alert, created = await asyncio.to_thread(
        create_price_alert, exchange, symbol, price, direction,
        (q or {}).get("high") or None, (q or {}).get("low") or None)
    if created:
        log_event(None, "PRICE_ALERT_SET", {"symbol": symbol, "exchange": exchange, "level": price})
    alert["last_price"] = q["last_price"] if q else None
    return {"status": "created" if created else "exists", "alert": alert, "warnings": await _warnings(bool(q))}


@router.delete("/api/alerts/{alert_id}")
async def remove_alert(alert_id: int):
    if not await asyncio.to_thread(delete_price_alert, alert_id):
        raise HTTPException(404, "That alert is already gone.")
    log_event(None, "PRICE_ALERT_DELETED", {"id": alert_id})
    return {"status": "deleted"}
