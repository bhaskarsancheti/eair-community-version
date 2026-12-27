"""Price alerts: one message per touch, nothing missed between looks, never an order."""
import asyncio
import datetime
import re
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import alert_rules as rules
import db_alerts
import kite_client
import telegram_alerts
from loops import price_alerts as w

K = "NSE:TRENT"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def at(h, m=0, s=0, day=28):
    return datetime.datetime(2026, 12, day, h, m, s, tzinfo=IST)          # the 28th is a Monday


def q(ltp, high=0, low=0, close=0):
    return {"last_price": ltp, "high": high, "low": low, "close": close}


@pytest.fixture
def market(monkeypatch):
    box = {"quotes": {}, "sent": [], "ok": True, "asked": 0, "open": True, "now": at(10), "mono": 1000.0}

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
    import routers.alerts as api
    for m in (w, db_alerts, api):
        monkeypatch.setattr(m, "ist_now", lambda: box["now"])
    monkeypatch.setattr(w, "time", types.SimpleNamespace(monotonic=lambda: box["mono"], time=lambda: box["mono"], sleep=lambda s: None))
    monkeypatch.setattr(w, "_blind_since", None)
    monkeypatch.setattr(w, "_blind_day", None)
    monkeypatch.setattr(w, "_minutes_day", None)
    monkeypatch.setattr(w, "_care_next", 0.0)
    monkeypatch.setattr(kite_client, "get_historical", lambda *a: [])
    monkeypatch.setattr(kite_client, "find_contracts", lambda ex, syms: {})
    for d in (w._sent_try, w.last_prices, w._rang, w._rang_bar, w._hits, w._bar_seen, w._minutes, w._candles, w._checked, w._no_history):
        d.clear()
    return box


def look(market, *quote, **kw):
    market["quotes"] = {K: q(*quote, **kw)}

    async def go():
        n = await w.check_once()
        for _ in range(3):
            await asyncio.gather(*list(w._tasks), *([w._candle_task] if w._candle_task and not w._candle_task.done() else []))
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
    assert db_alerts.list_rings()[0]["notified"] == 1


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
    db_alerts.update_price_alert(r["alert"]["id"], created_at="2026-12-28T09:40:00")
    assert look(market, 107, 109, 104, close=100) == 0
    assert db_alerts.list_price_alerts("ACTIVE")[0]["state"] == {"side": [1]}


def test_failed_message_is_sent_again(market, monkeypatch):
    add(market, 105, 100, 101, 99)
    market["ok"] = False
    look(market, 105, 105, 99)
    assert db_alerts.list_rings()[0]["notified"] == 0
    market["ok"] = True
    look(market, 105, 105, 99)
    assert len(market["sent"]) == 1                 # not before a minute has passed
    monkeypatch.setattr(w, "RESEND_S", 0)
    look(market, 105, 105, 99)
    assert len(market["sent"]) == 2 and db_alerts.list_rings()[0]["notified"] == 1


def test_unsent_message_survives_a_restart(market):
    add(market, 105, 100, 101, 99)
    market["ok"] = False
    look(market, 105, 105, 99)
    w._sent_try.clear()
    market["ok"] = True
    w._load_unsent()
    look(market, 105, 105, 99)
    assert db_alerts.list_rings()[0]["notified"] == 1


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
    for f in ("loops/price_alerts.py", "routers/alerts.py", "db_alerts.py", "alert_rules.py"):
        code = (root / f).read_text(encoding="utf-8")
        assert not re.search(r"place_\w*order|execute_trade|broker_registry|command_queue|synthetic_engine|modify_|cancel_order", code), f


def test_login_is_needed():
    import auth
    assert not any(p.startswith("/api/alerts") for p in auth._PUBLIC_PATHS)


# ── 1.3.0: conditions, triggers, end dates, splits, expired contracts ─────────────────────────────────────────────

def cond(op, a=None, b=None, **k):
    return {"op": op, "a": a, "b": b, **k}


def new(market, conditions, *quote, ok=200, **body):
    market["quotes"] = {K: q(*quote)}
    r = client().post("/api/alerts", json={"symbol": "TRENT", "conditions": conditions, **body})
    assert r.status_code == ok, r.text
    return r.json()


def run(market, prices, step=3):
    """One look per price; returns the numbers of the looks that rang."""
    rang = []
    for i, p in enumerate(prices):
        market["now"] += datetime.timedelta(seconds=step)
        market["mono"] += step
        if look(market, p):
            rang.append(i)
    return rang


@pytest.mark.parametrize("op,a,b,start,prices,rang", [
    ("cross", 105, None, 100, [104, 105.1], [1]),
    ("cross", 95, None, 100, [96, 94.9], [1]),
    ("cross", 100, None, 100, [100, 100.1, 100], [2]),          # set exactly at the price: it must leave and come back
    ("cross_up", 95, None, 100, [94, 93, 95.5], [2]),           # falling through it says nothing
    ("cross_down", 105, None, 100, [106, 104], [1]),
    ("gt", 105, None, 100, [105, 105.05], [1]), ("gt", 95, None, 100, [100], [0]),
    ("lt", 95, None, 100, [95, 94.95], [1]),
    ("enter", 105, 110, 100, [104, 107], [1]), ("enter", 95, 105, 100, [101, 106, 104], [2]),
    ("exit", 95, 105, 100, [104, 105, 105.5], [2]), ("exit", 105, 110, 100, [104, 107, 104], [2]),
    ("inside", 105, 110, 100, [105, 106], [1]), ("outside", 95, 105, 100, [105, 94], [1]),
    ("up", 5, None, 100, [100, 98, 102, 103], [3]), ("down", 5, None, 100, [100, 103, 99, 98], [3]),
    ("up_pct", 5, None, 100, [100, 104.9, 105], [2]), ("down_pct", 5, None, 100, [100, 95.1, 95], [2]),
])
def test_every_operator(market, op, a, b, start, prices, rang):
    new(market, [cond(op, a, b, bars=5)], start)
    assert run(market, prices) == rang


def test_a_move_must_happen_within_its_bars(market):
    new(market, [cond("up", 5, bars=2)], 100)
    assert run(market, [100, 102, 104, 105.5, 110.6], step=60) == [4]       # this bar and the one before it


def test_channel_ends_in_any_order(market):
    assert new(market, [cond("inside", 110, 105)], 100)["alert"]["conditions"][0] == {
        "src": "price", "op": "inside", "rhs": "value", "a": 105.0, "b": 110.0}


def test_every_time_rings_once_a_minute_at_most(market):
    new(market, [cond("gt", 105)], 100, trigger="every")
    assert run(market, [106] * 45) == [0, 20, 40]
    assert db_alerts.list_price_alerts("ACTIVE")[0]["fired_count"] == 3 and len(market["sent"]) == 3


def test_every_time_needs_a_new_crossing(market):
    new(market, [cond("cross_up", 105)], 100, trigger="every")
    assert run(market, [106, 107, 104, 106], step=61) == [0, 3]


def test_once_per_bar(market):
    new(market, [cond("gt", 105)], 100, trigger="bar", interval="5m")
    assert run(market, [106] * 11, step=60) == [0, 4, 9]        # 10:01, 10:05, 10:10


def test_once_per_bar_close(market):
    market["now"] = at(10, 0, 30)
    new(market, [cond("gt", 105)], 100, trigger="close", interval="5m")
    assert run(market, [106, 106, 106, 104, 104, 106, 106, 106, 106, 106, 106], step=60) == [9]  # 10:05 closed at 104


def test_last_bar_of_the_day_closes(market):
    market["now"] = at(15, 29, 50)
    new(market, [cond("gt", 105)], 100, trigger="close", interval="1D")
    assert run(market, [106]) == []
    market["open"] = False
    assert run(market, [106, 106, 106, 106, 106], step=4) == [1]


def test_conditions_together(market):
    new(market, [cond("cross_up", 105), cond("lt", 110), cond("up", 3, bars=5)], 100)
    assert run(market, [104.9, 104, 105.2]) == []
    db = db_alerts.list_price_alerts("ACTIVE")[0]
    assert db["text"] == "TRENT crossing up 105.00 and less than 110.00 and moving up 3.00 in 5 × 1m"
    assert run(market, [107.2]) == [0]                          # crossed in this bar, and now up by 3


def test_a_crossing_of_an_earlier_bar_is_forgotten(market):
    new(market, [cond("cross_up", 105), cond("gt", 108)], 100)
    assert run(market, [106, 109], step=60) == []


def bars(closes, minutes=5, until=at(10)):
    t0 = until - datetime.timedelta(minutes=minutes * len(closes))
    return [{"time": int((t0 + datetime.timedelta(minutes=minutes * i)).timestamp()), "open": c, "high": c, "low": c, "close": c,
             "volume": 1} for i, c in enumerate(closes)]


def test_average_and_rsi_values():
    xs = [float(x) for x in (44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.1, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28)]
    assert round(rules.rsi_live(xs, 14, 46.28), 1) == 70.5            # the usual worked example
    assert rules.sma_live([1, 2, 3], 3, 4) == 3
    assert rules.ema_live([1, 2, 3], 3, 4) == 3
    assert rules.sma_live([1, 2], 3, 4) is None and rules.rsi_live([1] * 20, 14, 1) == 50


def test_price_crossing_an_average(market, monkeypatch):
    monkeypatch.setattr(kite_client, "get_historical", lambda *a: bars([100] * 30))
    r = new(market, [cond("cross_up", rhs="sma", rlen=20)], 99, interval="5m")
    assert r["alert"]["text"] == "TRENT crossing up SMA 20 (5m)"
    db_alerts.update_price_alert(r["alert"]["id"], instrument_id=7)
    assert run(market, [99, 99, 99.5, 101]) == [3]


def test_rsi_needs_history_first(market, monkeypatch):
    r = new(market, [cond("gt", 70, src="rsi", len=14)], 100, interval="5m")
    db_alerts.update_price_alert(r["alert"]["id"], instrument_id=7)
    assert run(market, [100, 200]) == []
    monkeypatch.setattr(kite_client, "get_historical", lambda *a: bars([100, 101] * 15))
    assert run(market, [101, 130, 130], step=5) == [1] or run(market, [130]) == [0]


def test_a_missing_bar_is_asked_again(market, monkeypatch):
    rows = {"v": bars([100] * 30)[:-1]}
    monkeypatch.setattr(kite_client, "get_historical", lambda *a: rows["v"])
    a = {"instrument_id": 7, "exchange": "NSE", "tradingsymbol": "TRENT", "interval": "5m"}
    bar = w.bar_of(at(10).replace(tzinfo=None), "5m")
    w._fetch_candles(a, bar, at(10).replace(tzinfo=None))
    assert w._closes(a, bar) is None
    rows["v"] = bars([100] * 30)
    w._fetch_candles(a, bar, at(10).replace(tzinfo=None))
    assert len(w._closes(a, bar)) == 30


def test_message_and_name(market):
    new(market, [cond("gt", 105)], 100, name="Buy zone <1>", message="{{ticker}} at {{close}}, {{exchange}} {{odd}}")
    run(market, [106])
    assert "Buy zone &lt;1&gt;" in market["sent"][0] and "TRENT at 106.00, NSE {{odd}}" in market["sent"][0]
    assert db_alerts.list_rings()[0]["title"] == "Buy zone <1>"


def test_ways_to_be_told(market):
    new(market, [cond("gt", 105)], 100, notify={"telegram": False, "sound": False})
    c = client()
    last = c.get("/api/alerts/rings").json()
    run(market, [106])
    r = c.get(f"/api/alerts/rings?after={last['last']}").json()
    assert not market["sent"] and [(x["popup"], x["sound"], x["text"]) for x in r["rings"]] == [(1, 0, "TRENT greater than 105.00")]
    assert c.get(f"/api/alerts/rings?after={r['last']}").json() == {"last": r["last"], "rings": []}
    market["now"] += datetime.timedelta(minutes=3)
    assert c.get(f"/api/alerts/rings?after={last['last']}").json()["rings"] == []       # too old to pop up


def care(market):
    market["mono"] += 61
    asyncio.run(w.look_after())


def test_end_date(market):
    new(market, [cond("gt", 105)], 100, expires_at="2026-12-28T10:05")
    care(market)
    assert db_alerts.list_price_alerts("ACTIVE")
    market["now"] = at(10, 5)
    assert look(market, 106) == 0
    care(market)
    a = db_alerts.list_price_alerts()[0]
    assert (a["status"], a["ended_why"]) == ("EXPIRED", "end date reached") and "end date" in market["sent"][-1]


def test_expired_option_ends_by_itself(market, monkeypatch):
    s = "NIFTY26D2926000CE"
    monkeypatch.setattr(kite_client, "find_contracts", lambda ex, syms: {s: {"token": 9, "expiry": "2026-12-29"}} if ex == "NFO" else {})
    market["quotes"] = {f"NFO:{s}": q(100)}
    i = client().post("/api/alerts", json={"symbol": s, "exchange": "NFO", "price": 150}).json()["alert"]["id"]
    care(market)
    market["now"] = at(15, 29, day=29)
    care(market)
    assert db_alerts.get_price_alert(i)["status"] == "ACTIVE"
    market["now"] = at(15, 30, day=29)
    care(market)
    a = db_alerts.get_price_alert(i)
    assert (a["status"], a["ended_why"]) == ("EXPIRED", "contract expired")
    assert len(market["sent"]) == 1 and "contract has expired" in market["sent"][0]
    assert client().put(f"/api/alerts/{i}", json={"symbol": s, "exchange": "NFO", "price": 90}).status_code == 400
    market["now"] = at(15, 30) + datetime.timedelta(days=40)
    care(market)
    assert db_alerts.get_price_alert(i) is None                 # cleared after a month


def days(factor=1.0, upto=28):
    out = []
    for d, c in ((21, 5000), (22, 5100), (23, 5200), (24, 5150), (28, 5180), (29, 5200)):
        if d <= upto:
            out.append({"time": int(at(0, day=d).timestamp()), "close": round(c * factor, 2)})
    return out


def test_split_moves_the_alert(market, monkeypatch):
    hist = {"rows": days(upto=24)}
    monkeypatch.setattr(kite_client, "get_historical", lambda *a: hist["rows"])
    monkeypatch.setattr(kite_client, "find_contracts", lambda ex, syms: {"TRENT": {"token": 7, "expiry": ""}})
    new(market, [cond("cross", 5500), cond("up_pct", 2, bars=5), cond("lt", 70, src="rsi", len=14)], 5150, trigger="every")
    care(market)
    assert list(db_alerts.list_price_alerts()[0]["refs"].values()) == [5000, 5100, 5200, 5150]
    market["now"], hist["rows"] = at(8, 44, day=29), days(0.2)
    care(market)
    assert not market["sent"]                                   # not before Zerodha is done
    market["now"] = at(8, 46, day=29)
    care(market)
    a = db_alerts.list_price_alerts("ACTIVE")[0]
    assert [c["a"] for c in a["conditions"]] == [1100, 2, 70] and a["price"] == 1100
    assert len(market["sent"]) == 1 and "1,100.00" in market["sent"][0] and "5,500.00" in market["sent"][0]
    care(market)
    assert len(market["sent"]) == 1                             # once


@pytest.mark.parametrize("now,want", [
    ({"a": 50, "b": 100, "c": 75}, 0.5), ({"a": 100, "b": 200, "c": 150}, 1), ({"a": 101, "b": 200, "c": 150}, 1),
    ({"a": 50, "b": 200, "c": 150}, 1), ({"a": 50}, 1), ({"z": 5}, None), ({"a": 99, "b": 198, "c": 148.5}, 1),
    ({"a": 90.9, "b": 181.8, "c": 136.4}, 0.909)])
def test_split_factor(now, want):
    f = w.split_factor({"a": 100, "b": 200, "c": 150}, now)
    assert f == want if want is None else abs(f - want) < 0.001


def test_unexplained_jump_is_said(market):
    r = new(market, [cond("lt", 4000)], 5150)
    db_alerts.update_price_alert(r["alert"]["id"], refs={"2026-12-24": 5150})
    run(market, [2575])
    assert "may be a split" in market["sent"][0]


def test_edit_pause_resume(market):
    i = new(market, [cond("cross", 105)], 100)["alert"]["id"]
    c = client()
    assert c.post(f"/api/alerts/{i}/pause").status_code == 200
    assert run(market, [106]) == []
    assert c.get("/api/alerts").json()["active"][0]["status"] == "PAUSED"
    assert c.post(f"/api/alerts/{i}/resume").status_code == 200           # from 106 now
    assert run(market, [106.5]) == [] and run(market, [104.9]) == [0]
    market["quotes"] = {K: q(104.9)}
    r = c.put(f"/api/alerts/{i}", json={"symbol": "TRENT", "conditions": [cond("gt", 110)], "trigger": "bar"})
    assert r.status_code == 200 and r.json()["alert"]["status"] == "ACTIVE"
    assert run(market, [109, 111]) == [1]
    assert c.post("/api/alerts/999/pause").status_code == 404 and c.put("/api/alerts/999", json={"symbol": "TRENT", "price": 5}).status_code == 404


def test_a_late_look_cannot_undo_an_edit(market):
    i = new(market, [cond("cross", 105)], 100)["alert"]["id"]
    old = db_alerts.get_price_alert(i)
    market["now"] += datetime.timedelta(seconds=1)
    client().put(f"/api/alerts/{i}", json={"symbol": "TRENT", "price": 120})
    assert db_alerts.ring_price_alert(old, 105, "x", "x", {}) is None
    assert db_alerts.update_price_alert(i, old, seen_high=1) is False
    assert db_alerts.get_price_alert(i)["conditions"][0]["a"] == 120


@pytest.mark.parametrize("body", [
    {"conditions": []}, {"conditions": [cond("gt", 5)] * 6}, {"conditions": [cond("nope", 5)]}, {"conditions": [cond("inside", 5)]},
    {"conditions": [cond("inside", 5, 5)]}, {"conditions": [cond("up", 5)]}, {"conditions": [cond("up", 5, bars=2, src="rsi", len=14)]},
    {"conditions": [cond("gt", 101, src="rsi", len=14)]}, {"conditions": [cond("gt", rhs="ema")]},
    {"conditions": [cond("cross", rhs="ema", rlen=9, src="ema", len=9)]}, {"price": 5, "trigger": "x"}, {"price": 5, "interval": "2m"},
    {"price": 5, "expires_at": "2026-12-28T09:00"}, {"price": 5, "expires_at": "x"}, {"price": 5, "name": "x" * 81}, {},
    {"price": 5, "notify": {"telegram": False, "phone": False, "popup": False, "sound": False}}])
def test_bad_settings_are_refused(market, body):
    assert client().post("/api/alerts", json={"symbol": "TRENT", **body}).status_code == 400


def test_not_on_holidays(market):
    new(market, [cond("gt", 95)], 100)
    market["now"] = at(10, day=25)
    assert look(market, 100) == 0


def test_alert_from_1_2_still_works(market):
    from db_base import get_db
    from db_models import PriceAlert
    with get_db() as db:
        db.add(PriceAlert(exchange="NSE", tradingsymbol="TRENT", price=105, direction="ABOVE", status="ACTIVE",
                          created_at="2026-12-27T16:00:00", notified=0, seen_high=101, seen_low=99))
    assert client().get("/api/alerts").json()["active"][0]["text"] == "TRENT crossing 105.00"
    assert look(market, 104, 105.5, 99) == 1


def test_older_database_gets_the_new_columns():
    import sqlalchemy as sa
    import db_migrations
    e = sa.create_engine("sqlite://", poolclass=sa.pool.StaticPool)
    with e.begin() as c:
        c.execute(sa.text("CREATE TABLE price_alerts (id INTEGER PRIMARY KEY, price FLOAT)"))
        c.execute(sa.text("INSERT INTO price_alerts (price) VALUES (5)"))
    keep, db_migrations.engine = db_migrations.engine, e
    try:
        db_migrations._run_migrations()
        db_migrations._run_migrations()
    finally:
        db_migrations.engine = keep
    from db_alerts import _JSON
    have = {c["name"] for c in sa.inspect(e).get_columns("price_alerts")}
    assert {"trigger", "interval", "expires_at", "name", "message", "contract_expiry", "instrument_id", "fired_count",
            "ended_at", "ended_why", *_JSON} <= have


def test_quote_for_the_form(market):
    market["quotes"] = {"NSE:NIFTY 50": q(26000, close=25900)}
    r = client().get("/api/alerts/quote?symbol=NIFTY&exchange=INDICES").json()
    assert r == {"exchange": "NSE", "symbol": "NIFTY 50", "last_price": 26000, "close": 25900}


def test_contract_list_is_read_line_by_line(monkeypatch):
    import requests

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self): pass
        def iter_lines(self):
            yield b"instrument_token,exchange_token,tradingsymbol,name,last_price,expiry"
            for n in range(1200):
                yield f"{n},1,NIFTY{n},\"NIFTY\",0,2026-12-29".encode()
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp())
    assert kite_client.find_contracts("NFO", {"NIFTY7"}) == {"NIFTY7": {"token": 7, "expiry": "2026-12-29"}}
