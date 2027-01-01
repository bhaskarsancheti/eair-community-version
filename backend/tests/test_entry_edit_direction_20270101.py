"""A moved trigger must not keep its old direction or its old cached price (2027-01-01)."""
import httpx
import pytest
from unittest.mock import AsyncMock, patch

import app_state
import db_trades
import synthetic_engine
from config import settings as _settings
from main import app
from database import create_trade, get_trade_by_id, get_cached_active_trades

object.__setattr__(_settings, "TERMINAL_PASSWORD", "")
TOKEN = 770001
_REAL_INVALIDATE = db_trades.invalidate_trade_cache   # conftest stubs it out for other tests


@pytest.fixture(autouse=True)
def real_cache(fresh_test_db, monkeypatch):
    monkeypatch.setattr(db_trades, "invalidate_trade_cache", _REAL_INVALIDATE)
    app_state._trade_cache_dirty = True


def _make(direction="BELOW", entry=1600.0):
    app_state._trade_cache_dirty = True
    return create_trade(tradingsymbol="INFY", exchange="NSE", product="MIS", direction="BUY", quantity=50,
                        entry_price=entry, instrument_token=TOKEN, target_price=1920.0, sl_price=1568.0,
                        status="WAITING_ENTRY", broker="zerodha", entry_trigger_direction=direction,
                        broker_limit_price=entry + 0.5)


async def _put(trade_id, body):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        return await c.put(f"/api/trade/{trade_id}", json=body)


async def _tick(trade_id, ltp):
    """What the engine would do with this tick: True if it fires the entry."""
    trade = [t for t in get_cached_active_trades() if t.id == trade_id][0]
    with patch.object(synthetic_engine, "_fire_entry", new=AsyncMock()) as fire, \
         patch.object(synthetic_engine, "_is_market_open", return_value=True):
        await synthetic_engine._evaluate_entry_trade(trade, ltp)
    return fire.await_count == 1


@pytest.mark.asyncio
async def test_moving_trigger_across_price_waits_for_a_rise():
    app_state.latest_ticks[TOKEN] = 1650.0
    t = _make("BELOW", 1600.0)
    assert not await _tick(t.id, 1650.0)          # primes the cache
    r = await _put(t.id, {"entry_price": 1700, "target_price": 2040, "sl_price": 1666, "broker_limit_price": 1700.5})
    assert r.status_code == 200 and r.json()["trigger_direction"] == "ABOVE"
    assert not await _tick(t.id, 1650.0)          # would have bought at once before
    assert await _tick(t.id, 1700.0)
    row = get_trade_by_id(t.id)
    assert (row.entry_price, row.target_price, row.sl_price, row.broker_limit_price) == (1700, 2040, 1666, 1700.5)


@pytest.mark.asyncio
async def test_old_price_stops_firing_at_once():
    app_state.latest_ticks[TOKEN] = 1650.0
    t = _make("BELOW", 1600.0)
    await _tick(t.id, 1650.0)
    await _put(t.id, {"entry_price": 1550})
    assert not await _tick(t.id, 1600.0)
    assert await _tick(t.id, 1550.0)


@pytest.mark.asyncio
async def test_unchanged_entry_keeps_direction():
    app_state.latest_ticks[TOKEN] = 1650.0
    t = _make("ABOVE", 1600.0)
    r = await _put(t.id, {"entry_price": 1600, "sl_price": 1570})
    assert r.status_code == 200
    assert get_trade_by_id(t.id).entry_trigger_direction == "ABOVE"


@pytest.mark.asyncio
async def test_no_live_price_changes_nothing():
    app_state.latest_ticks.pop(TOKEN, None)
    t = _make("BELOW", 1600.0)
    r = await _put(t.id, {"entry_price": 1700, "sl_price": 1666})
    assert r.status_code == 400
    row = get_trade_by_id(t.id)
    assert (row.entry_price, row.sl_price) == (1600, 1568)


@pytest.mark.asyncio
async def test_status_moved_on_changes_nothing():
    app_state.latest_ticks[TOKEN] = 1650.0
    t = _make("BELOW", 1600.0)
    r = await _put(t.id, {"expected_status": "MONITORING", "sl_price": 1500})
    assert r.status_code == 409
    assert get_trade_by_id(t.id).sl_price == 1568
