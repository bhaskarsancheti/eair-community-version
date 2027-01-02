"""Changing an unfilled order's size (2027-01-02): checked, fired as edited, and followed at the broker."""
import asyncio
import contextlib
import httpx
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import app_state
import db_trades
import risk_checks
import synthetic_engine
import order_actions
from loops import order_sync
from config import settings as _settings
from main import app
from database import create_trade, get_trade_by_id, create_order_record, get_orders_for_trade

object.__setattr__(_settings, "TERMINAL_PASSWORD", "")
TOKEN = 770002
_REAL_INVALIDATE = db_trades.invalidate_trade_cache


@pytest.fixture(autouse=True)
def real_cache(fresh_test_db, monkeypatch):
    monkeypatch.setattr(db_trades, "invalidate_trade_cache", _REAL_INVALIDATE)
    app_state._trade_cache_dirty = True
    app_state.circuit_breaker_tripped = False
    monkeypatch.setattr(app_state, "command_queue", asyncio.Queue())
    monkeypatch.setattr(app_state, "rate_limiter", SimpleNamespace(acquire=lambda priority: contextlib.nullcontext()))
    yield
    app_state.circuit_breaker_tripped = False


def _make(status="WAITING_ENTRY", quantity=50):
    t = create_trade(tradingsymbol="INFY", exchange="NSE", product="MIS", direction="BUY", quantity=quantity,
                     entry_price=1600.0, instrument_token=TOKEN, target_price=1920.0, sl_price=1568.0,
                     status="WAITING_ENTRY", broker="zerodha", entry_trigger_direction="BELOW",
                     broker_limit_price=1600.5)
    if status != "WAITING_ENTRY":
        from database import get_db, Trade
        with get_db() as db:
            db.query(Trade).filter(Trade.id == t.id).first().status = status
    return t


async def _call(method, path, body):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        return await c.request(method, path, json=body)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [0, -1, 2.5, "abc", True])
async def test_bad_quantity_changes_nothing(bad):
    t = _make()
    r = await _call("PUT", f"/api/trade/{t.id}", {"quantity": bad})
    assert r.status_code == 400 and get_trade_by_id(t.id).quantity == 50


@pytest.mark.asyncio
async def test_resize_waiting_and_limits_only_on_increase(monkeypatch):
    t = _make()
    assert (await _call("PUT", f"/api/trade/{t.id}", {"quantity": 80})).status_code == 200
    assert get_trade_by_id(t.id).quantity == 80
    app_state.circuit_breaker_tripped = True
    assert (await _call("PUT", f"/api/trade/{t.id}", {"quantity": 90})).status_code >= 400
    assert (await _call("PUT", f"/api/trade/{t.id}", {"quantity": 80, "sl_price": 1570})).status_code == 200
    assert (await _call("PUT", f"/api/trade/{t.id}", {"quantity": 30})).status_code == 200
    assert get_trade_by_id(t.id).quantity == 30


@pytest.mark.asyncio
async def test_filled_trade_size_is_not_changed():
    t = _make("MONITORING")
    assert (await _call("PUT", f"/api/trade/{t.id}", {"quantity": 30})).status_code == 400
    assert (await _call("PUT", f"/api/trade/{t.id}", {"quantity": 50, "sl_price": 1570})).status_code == 200


@pytest.mark.asyncio
async def test_firing_uses_the_edited_order(monkeypatch):
    broker = SimpleNamespace(place_entry_order=AsyncMock(return_value="K9"))
    monkeypatch.setattr(app_state, "broker_registry", {"zerodha": broker})
    stale = _make()
    await _call("PUT", f"/api/trade/{stale.id}", {"quantity": 20})
    await synthetic_engine._fire_entry(stale, 1599.0)
    assert broker.place_entry_order.await_args.kwargs["quantity"] == 20


@pytest.mark.asyncio
async def test_firing_stops_when_the_trigger_moved_away(monkeypatch):
    broker = SimpleNamespace(place_entry_order=AsyncMock(return_value="K9"))
    monkeypatch.setattr(app_state, "broker_registry", {"zerodha": broker})
    stale = _make()
    db_trades.update_trade_exits(stale.id, entry_price=1500.0)
    await synthetic_engine._fire_entry(stale, 1599.0)
    assert broker.place_entry_order.await_count == 0 and get_trade_by_id(stale.id).status == "WAITING_ENTRY"


def _placed():
    t = _make("ORDER_PLACED")
    create_order_record(trade_id=t.id, order_type="ENTRY", direction="BUY", quantity=50,
                        order_variety="regular", kite_order_id="K1")
    return t, get_orders_for_trade(t.id)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("ko,status,want", [
    ({"quantity": 30}, "OPEN", 30), ({"quantity": 80}, "OPEN", 80),
    ({"quantity": 30, "filled_quantity": 30}, "COMPLETE", 30), ({"quantity": 0}, "OPEN", 50)])
async def test_trade_follows_the_broker_order_size(ko, status, want):
    t, order = _placed()
    await order_sync._follow_entry_size(order, ko, status)
    assert get_trade_by_id(t.id).quantity == want and get_orders_for_trade(t.id)[0].quantity == want


@pytest.mark.asyncio
async def test_a_filled_trade_is_left_alone():
    t = _make("MONITORING")
    create_order_record(trade_id=t.id, order_type="ENTRY", direction="BUY", quantity=50,
                        order_variety="regular", kite_order_id="K2")
    await order_sync._follow_entry_size(get_orders_for_trade(t.id)[0], {"quantity": 30}, "OPEN")
    assert get_trade_by_id(t.id).quantity == 50


@pytest.mark.asyncio
async def test_resizing_a_broker_order_up_passes_the_limits(monkeypatch):
    order = {"order_id": "K1", "quantity": 50, "filled_quantity": 0, "price": 1600.0, "tradingsymbol": "INFY",
             "transaction_type": "BUY", "status": "OPEN", "variety": "regular"}
    broker = SimpleNamespace(modify_order=AsyncMock(return_value="K1"))
    monkeypatch.setattr(order_actions, "resolve_broker", lambda name: broker)
    monkeypatch.setattr(order_actions, "_require_working_order", AsyncMock(return_value=order))
    app_state.circuit_breaker_tripped = True
    r = await _call("POST", "/api/orders/zerodha/K1/modify", {"quantity": 60})
    assert 400 <= r.status_code < 500 and broker.modify_order.await_count == 0
    r = await _call("POST", "/api/orders/zerodha/K1/modify", {"quantity": 40})
    assert r.status_code == 200 and broker.modify_order.await_count == 1
