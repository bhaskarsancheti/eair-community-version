"""Price alerts: one message per touch, nothing missed between looks, never an order."""
import asyncio
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import db_alerts
import kite_client
import telegram_alerts
from loops import price_alerts as w

K = "NSE:TRENT"


def q(ltp, high=0, low=0, close=0):
    return {"last_price": ltp, "high": high, "low": low, "close": close}


@pytest.fixture
def market(monkeypatch):
    box = {"quotes": {}, "sent": [], "ok": True, "asked": 0, "open": True}

    def ask(keys):
        box["asked"] += 1
        return {k: v for k, v in box["quotes"].items() if k in keys}

    async def send(message, parse_mode="HTML"):
        box["sent"].append(message)
        return box["ok"]

    async def quiet(*a, **k):
        return None
    monkeypatch.setattr(kite_client, "get_ohlc_by_symbol", ask)
    monkeypatch.setattr(telegram_alerts, "send", send)
    monkeypatch.setattr(w, "is_market_open", lambda: box["open"])
    monkeypatch.setattr(w, "broadcast_log", quiet)
    monkeypatch.setattr(w, "_blind_since", None)
    monkeypatch.setattr(w, "_blind_day", None)
    w._fired.clear()
    w.last_prices.clear()
    return box


def look(market, *quote, **kw):
    market["quotes"] = {K: q(*quote, **kw)}

    async def go():
        n = await w.check_once()
        await asyncio.sleep(0.05)
        return n
    return asyncio.run(go())


def client():
    import main
    return TestClient(main.app)          # no lifespan


def add(market, price, *quote):
    market["quotes"] = {K: q(*quote)} if quote else {}
    r = client().post("/api/alerts", json={"symbol": "trent", "exchange": "NSE", "price": price})
    assert r.status_code == 200, r.text
    return r.json()


def test_rise_sends_one_message_and_ends(market):
    assert add(market, 105, 100, 101, 99)["alert"]["direction"] == "ABOVE"
    assert look(market, 104.9, 104.95, 99) == 0
    assert look(market, 105.2, 105.2, 99) == 1
    assert look(market, 106, 106, 99) == 0
    assert len(market["sent"]) == 1 and "TRENT" in market["sent"][0] and "105.00" in market["sent"][0]
    assert db_alerts.list_price_alerts("FIRED")[0]["notified"] == 1


def test_fall(market):
    add(market, 95, 100, 101, 99)
    assert look(market, 95.05, 101, 95.05) == 0
    assert look(market, 95, 101, 95) == 1


def test_touch_between_two_looks_is_caught(market):
    add(market, 105, 100, 101, 99)
    assert look(market, 103, 105.5, 99) == 1


def test_old_high_does_not_fire(market):
    add(market, 105, 100, 110, 99)       # it was at 110 before the alert was set
    assert look(market, 101, 110, 99) == 0
    assert look(market, 101, 110, 99) == 0


def test_next_day_starts_clean(market):
    add(market, 108, 100, 110, 99)
    assert look(market, 100, 110, 99) == 0          # yesterday's figures still shown at the open
    assert look(market, 101, 101.5, 100) == 0       # the new day's own high
    assert look(market, 102, 108.2, 100) == 1


def test_opening_gap_through_the_level(market):
    add(market, 105, 100, 101, 99)
    assert look(market, 107, 107, 106) == 1


def test_set_without_price_then_gap(market, monkeypatch):
    r = add(market, 105)
    assert r["alert"]["direction"] is None and any("Zerodha" in x for x in r["warnings"])
    db_alerts.update_price_alert(r["alert"]["id"], created_at="2020-01-01T20:00:00")
    assert look(market, 107, 107, 106, close=100) == 1


def test_set_without_price_today_does_not_fire_at_once(market):
    r = add(market, 105)
    db_alerts.update_price_alert(r["alert"]["id"], created_at="2999-01-01T20:00:00")
    assert look(market, 107, 109, 104, close=100) == 0
    assert db_alerts.list_price_alerts("ACTIVE")[0]["direction"] == "BELOW"


def test_failed_message_is_sent_again(market, monkeypatch):
    add(market, 105, 100, 101, 99)
    market["ok"] = False
    look(market, 105, 105, 99)
    assert db_alerts.list_price_alerts("FIRED")[0]["notified"] == 0
    market["ok"] = True
    look(market, 105, 105, 99)
    assert len(market["sent"]) == 1                 # not before a minute has passed
    monkeypatch.setattr(w, "RESEND_S", 0)
    look(market, 105, 105, 99)
    assert len(market["sent"]) == 2 and db_alerts.list_price_alerts("FIRED")[0]["notified"] == 1


def test_unsent_message_survives_a_restart(market):
    add(market, 105, 100, 101, 99)
    market["ok"] = False
    look(market, 105, 105, 99)
    w._fired.clear()
    market["ok"] = True
    w._load_unsent()
    look(market, 105, 105, 99)
    assert db_alerts.list_price_alerts("FIRED")[0]["notified"] == 1


def test_no_requests_when_idle_or_closed(market):
    look(market, 100)
    assert market["asked"] == 0
    add(market, 105, 100, 101, 99)
    n = market["asked"]
    market["open"] = False
    assert look(market, 200, 200, 99) == 0 and market["asked"] == n


def test_no_prices_is_said_once(market, monkeypatch):
    add(market, 105, 100, 101, 99)
    monkeypatch.setattr(w, "BLIND_AFTER_S", 0)
    market["quotes"] = {}
    for _ in range(3):
        asyncio.run(w.check_once())
    assert len(market["sent"]) == 1 and "not being watched" in market["sent"][0]


def test_same_level_twice_list_and_delete(market):
    a = add(market, 105, 100, 101, 99)
    b = add(market, 105.001, 100, 101, 99)
    assert b["status"] == "exists" and a["alert"]["id"] == b["alert"]["id"]
    c = client()
    assert [x["price"] for x in c.get("/api/alerts").json()["active"]] == [105]
    assert c.delete(f"/api/alerts/{a['alert']['id']}").status_code == 200
    assert c.delete(f"/api/alerts/{a['alert']['id']}").status_code == 404
    assert look(market, 105, 105, 99) == 0 and not market["sent"]


def test_index_names(market):
    c = client()
    market["quotes"] = {"NSE:NIFTY 50": q(26000), "BSE:SENSEX": q(85000)}
    for sent, exchange, name in [("NIFTY", "NSE", "NIFTY 50"), ("NIFTY 50", "NSE", "NIFTY 50"), ("SENSEX", "BSE", "SENSEX")]:
        a = c.post("/api/alerts", json={"symbol": sent, "exchange": "INDICES", "price": 90000}).json()["alert"]
        assert (a["exchange"], a["tradingsymbol"]) == (exchange, name)


@pytest.mark.parametrize("body", [
    {"symbol": "TRENT", "price": 0}, {"symbol": "TRENT", "price": -1}, {"symbol": "<b>", "price": 5},
    {"symbol": "TRENT", "exchange": "MCX", "price": 5}, {"symbol": "", "price": 5}])
def test_bad_input_is_refused(market, body):
    assert client().post("/api/alerts", json=body).status_code == 400


def test_dead_or_missing_token_asks_nothing(monkeypatch):
    class Kite:
        access_token = None
    monkeypatch.setattr(kite_client, "get_kite", lambda: Kite())
    assert kite_client.get_ohlc_by_symbol([K]) == {}


def test_alert_code_cannot_place_orders():
    root = Path(w.__file__).parent.parent
    for f in ("loops/price_alerts.py", "routers/alerts.py", "db_alerts.py"):
        code = (root / f).read_text(encoding="utf-8")
        assert not re.search(r"place_\w*order|execute_trade|broker_registry|command_queue|synthetic_engine|modify_|cancel_order", code), f


def test_login_is_needed():
    import auth
    assert not any(p.startswith("/api/alerts") for p in auth._PUBLIC_PATHS)
