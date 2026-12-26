"""
2026-12-26 — quieter, clearer Dhan feed alerts.

25-26 Dec 2026: Dhan's feed server stopped answering during a market holiday and
a Saturday. EAIR sent ~71 alerts, repeated them after every restart, and re-minted
the token for a fault no token could fix. The replay below runs the REAL
run_forever() loop on a fake clock; nothing touches Dhan or Telegram.
"""
import asyncio
import datetime
from types import SimpleNamespace

import pytest

import dhan_ticker_supervisor as sup
import loops.dhan_feed_check as chk
import loops.dhan_relogin as rel
import nse_holidays
import telegram_alerts as ta
import ticker_supervisor as ts
import utils
from config import settings

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def ist(*a):
    return datetime.datetime(*a, tzinfo=IST)


class Clock:
    def __init__(self, start):
        self.t = start.timestamp()

    def time(self):
        return self.t

    def now(self):
        return datetime.datetime.fromtimestamp(self.t, IST)


@pytest.fixture
def world(monkeypatch):
    """Fake clock, captured Telegram messages, in-memory event_log, fake login."""
    w = SimpleNamespace(clock=Clock(ist(2026, 12, 25, 7, 40)), sent=[], events=[], logins=[])
    real_dt = datetime.datetime

    class _DT(real_dt):
        @classmethod
        def now(cls, tz=None):
            return w.clock.now().astimezone(tz) if tz else w.clock.now().replace(tzinfo=None)

    monkeypatch.setattr(sup, "datetime", SimpleNamespace(
        datetime=_DT, time=datetime.time, timedelta=datetime.timedelta,
        timezone=datetime.timezone))
    monkeypatch.setattr(sup, "time", SimpleNamespace(
        time=w.clock.time, perf_counter=w.clock.time, monotonic=w.clock.time))
    monkeypatch.setattr(chk, "ist_now", w.clock.now)
    monkeypatch.setattr(rel, "ist_now", w.clock.now)

    def _log(trade_id, event_type, payload=None):
        w.events.append((event_type, payload))

    def _query(event_type=None, since=None, limit=200, **_):
        return [{"event_type": e} for e, _p in reversed(w.events) if event_type in e][:limit]

    for mod in (sup, chk):
        monkeypatch.setattr(mod, "log_event", _log)
        monkeypatch.setattr(mod, "query_logs", _query)

    async def _send(msg, *a, **k):
        w.sent.append((w.clock.now(), msg))
        return True
    monkeypatch.setattr(ta, "send", _send)

    async def _login(*a, **k):
        w.logins.append(w.clock.now())
    monkeypatch.setattr("routers.auth.perform_dhan_auto_login", _login)

    for k, v in dict(DHAN_AUTO_LOGIN=True, DHAN_CLIENT_ID="c", DHAN_ACCESS_TOKEN="t",
                     DHAN_PIN="1", DHAN_TOTP_SECRET="S").items():
        monkeypatch.setattr(settings, k, v, raising=False)
    import dhan_client as dc
    monkeypatch.setattr(dc, "heal_attempt_allowed", lambda s: True, raising=False)
    monkeypatch.setattr(dc, "heal_allowed", lambda s: True, raising=False)
    monkeypatch.setattr(dc, "note_heal_attempt", lambda s: None, raising=False)
    monkeypatch.setattr(dc, "note_heal_result", lambda *a: None, raising=False)
    monkeypatch.setattr(sup.dhan_instruments, "is_loaded", lambda: True)
    w.mp = monkeypatch
    return w


async def _storm(w, s, until, failure):
    """Drive the real run_forever() until `until`; failure(n) -> (exc, code, seconds)."""
    real_sleep = asyncio.sleep
    n = {"i": 0}

    async def _sleep(sec, *a):
        w.clock.t += sec
        if w.clock.now() >= until:
            s._running = False
        await real_sleep(0)

    async def _attempt(sub_map, gen):
        n["i"] += 1
        exc, code, secs = failure(n["i"])
        w.clock.t += secs
        if code is not None:
            s._last_reject_code = code
        s._note_feed_failure(exc, code, secs)

    w.mp.setattr(sup, "asyncio", SimpleNamespace(
        sleep=_sleep, create_task=asyncio.create_task,
        get_running_loop=asyncio.get_running_loop, CancelledError=asyncio.CancelledError))
    s._build_subscription_map = lambda: {1: "NSE"}
    s._run_feed_thread = _attempt
    await s.run_forever()
    await real_sleep(0)
    await real_sleep(0)


def _dec25(n):
    """The logged pattern: a long-lived connection drops, then ~90% silence."""
    if n == 1:
        return "ConnectionClosedError", None, 9000.0
    if n % 10 == 0:
        return "ConnectionClosedError", None, 0.05
    return "InvalidMessage", None, 5.03


def _dec25_short(n):
    """Same pattern, but the first connection drops after 2 minutes."""
    return ("ConnectionClosedError", None, 120.0) if n == 1 else _dec25(n)


def _july(n):
    return "ConnectionClosedError", None, 0.03


# ── The outage, replayed ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_replay_25_26_dec_one_message_no_logins_even_with_restarts(world):
    for stop in (ist(2026, 12, 26, 16, 43), ist(2026, 12, 26, 18, 51), ist(2026, 12, 26, 23, 0)):
        await _storm(world, sup.DhanTickerSupervisor(), stop, _dec25)   # new object = restart
    assert len(world.sent) == 1
    assert "looks like their side" in world.sent[0][1]
    assert "market is closed" in world.sent[0][1]
    assert world.logins == []


@pytest.mark.asyncio
async def test_market_hours_still_repeat_every_30_min(world):
    world.clock.t = ist(2026, 12, 28, 10, 0).timestamp()
    await _storm(world, sup.DhanTickerSupervisor(), ist(2026, 12, 28, 13, 0), _dec25_short)
    gaps = [(b[0] - a[0]).total_seconds() for a, b in zip(world.sent, world.sent[1:])]
    assert len(world.sent) >= 4
    # Checked only at a cycling event, and those are ~10-15 min apart at full back-off.
    assert all(1800 <= g <= 3000 for g in gaps)
    assert world.logins == []


@pytest.mark.asyncio
async def test_repeats_stop_at_the_close(world):
    world.clock.t = ist(2026, 12, 28, 14, 30).timestamp()
    await _storm(world, sup.DhanTickerSupervisor(), ist(2026, 12, 28, 23, 0), _dec25_short)
    assert world.sent
    assert max(t for t, _ in world.sent) <= ist(2026, 12, 28, 15, 31)


@pytest.mark.asyncio
async def test_july_instant_disconnects_still_log_in(world):
    world.clock.t = ist(2026, 12, 28, 7, 40).timestamp()
    await _storm(world, sup.DhanTickerSupervisor(), ist(2026, 12, 28, 9, 0), _july)
    assert world.logins
    assert any("DHAN FEED DEAD" in m for _, m in world.sent)


@pytest.mark.asyncio
async def test_token_fault_after_a_long_silent_weekend_still_logs_in(world):
    s = sup.DhanTickerSupervisor()
    for _ in range(500):
        s._note_feed_failure("InvalidMessage", None, 5.0)
    assert s._storm_is_handshake_silence_only()
    for _ in range(10):
        s._note_feed_failure("ConnectionClosedError", None, 0.03)
    assert not s._storm_is_handshake_silence_only()


@pytest.mark.asyncio
async def test_no_login_on_a_holiday(world):
    world.clock.t = ist(2026, 12, 25, 7, 40).timestamp()
    await _storm(world, sup.DhanTickerSupervisor(), ist(2026, 12, 25, 15, 0), _july)
    assert world.logins == []


# ── Diagnosis ─────────────────────────────────────────────────────────────────

def test_working_connection_drop_is_not_counted():
    s = sup.DhanTickerSupervisor()
    s._note_feed_failure("ConnectionClosedError", None, 60.0)
    assert (s._handshake_silence_count, s._non_handshake_fail_count) == (0, 0)


def test_reject_code_always_counts_and_rules_out_dhan_side():
    s = sup.DhanTickerSupervisor()
    for _ in range(20):
        s._note_feed_failure("InvalidMessage", None, 5.0)
    s._last_reject_code = 807
    s._note_feed_failure("ConnectionClosedError", 807, 4000.0)
    assert s._non_handshake_fail_count == 1
    assert not s._storm_is_handshake_silence_only()


def test_fewer_than_five_failures_is_not_enough():
    s = sup.DhanTickerSupervisor()
    for _ in range(4):
        s._note_feed_failure("InvalidMessage", None, 5.0)
    assert not s._storm_is_handshake_silence_only()


# ── Recovery ──────────────────────────────────────────────────────────────────

class _Feed:
    ws = object()

    def __init__(self, closed=False):
        self.closed = closed

    def _is_ws_closed(self):
        return self.closed


def _outage(world, held, closed=False):
    s = sup.DhanTickerSupervisor()
    s._running = True
    s._outage_open = True
    s._cycle_event_count = 9
    s._active_feed = _Feed(closed)
    s._connected_since = world.clock.t - held
    return s


@pytest.mark.asyncio
async def test_closed_market_reconnect_after_60s_then_tick_is_one_message(world):
    s = _outage(world, held=59)
    s._check_reconnected_while_closed()
    await asyncio.sleep(0)
    assert world.sent == []
    world.clock.t += 2
    s._check_reconnected_while_closed()
    s._check_reconnected_while_closed()
    await asyncio.sleep(0)
    assert len(world.sent) == 1 and "reconnected" in world.sent[0][1]
    assert s._cycle_event_count == 9            # back-off resets only on a tick
    await s._on_tick({"type": "Quote Data"}, 0)
    await asyncio.sleep(0)
    assert len(world.sent) == 1 and s._cycle_event_count == 0


@pytest.mark.asyncio
async def test_socket_not_open_is_not_a_reconnect(world):
    s = _outage(world, held=600, closed=True)
    s._check_reconnected_while_closed()
    await asyncio.sleep(0)
    assert world.sent == [] and s._outage_open


@pytest.mark.asyncio
async def test_market_hours_need_a_real_tick(world):
    world.clock.t = ist(2026, 12, 28, 11, 0).timestamp()
    s = _outage(world, held=600)
    s._check_reconnected_while_closed()
    await asyncio.sleep(0)
    assert world.sent == []
    await s._on_tick({"type": "Quote Data"}, 0)
    await asyncio.sleep(0)
    assert len(world.sent) == 1 and "flowing" in world.sent[0][1]


@pytest.mark.asyncio
async def test_recovery_after_a_restart_is_announced(world):
    world.events.append(("DHAN_FEED_OUTAGE_ALERTED", None))
    s = sup.DhanTickerSupervisor()
    s._load_outage_state()
    s._running = True
    await s._on_tick({"type": "Quote Data"}, 0)     # cycle count is 0 after a restart
    await asyncio.sleep(0)
    assert len(world.sent) == 1
    s2 = sup.DhanTickerSupervisor()
    s2._load_outage_state()
    assert s2._outage_open is False


def test_outage_state_uses_the_real_event_log():
    """The LIKE filter must match both event names in the real table."""
    from db_events import log_event, query_logs
    log_event(None, "DHAN_FEED_OUTAGE_ALERTED", {"source": "test"})
    assert query_logs(event_type="DHAN_FEED_OUTAGE_", limit=1)[0]["event_type"].endswith("ALERTED")
    log_event(None, "DHAN_FEED_OUTAGE_CLEARED", {"ticks": True})
    assert query_logs(event_type="DHAN_FEED_OUTAGE_", limit=1)[0]["event_type"].endswith("CLEARED")


# ── Watchdog ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("silent,expect", [(True, False), (False, True)])
def test_watchdog_skips_only_a_dhan_side_outage(world, monkeypatch, silent, expect):
    world.clock.t = ist(2026, 12, 28, 11, 0).timestamp()
    s = sup.DhanTickerSupervisor()
    s._last_sub_count, s._cycle_event_count = 3, 4
    s._last_tick_ts = world.clock.t - 3600
    for _ in range(20):
        s._note_feed_failure("InvalidMessage" if silent else "ConnectionClosedError", None, 1.0)
    monkeypatch.setattr(sup, "dhan_supervisor", s)
    assert rel._feed_is_stale() is expect


# ── 09:00 check ───────────────────────────────────────────────────────────────

@pytest.fixture
def preopen(world, monkeypatch):
    s = sup.DhanTickerSupervisor()
    monkeypatch.setattr(sup, "dhan_supervisor", s)
    trades = [SimpleNamespace(broker="dhan"), SimpleNamespace(broker="dhan"),
              SimpleNamespace(broker="zerodha"), SimpleNamespace(broker=None)]
    monkeypatch.setattr(chk, "get_all_active_trades", lambda: trades)
    monkeypatch.setattr(chk, "RECHECK_S", 0)
    world.clock.t = ist(2026, 12, 28, 9, 0).timestamp()
    return SimpleNamespace(s=s, trades=trades)


@pytest.mark.asyncio
async def test_preopen_warns_once_with_dhan_count_only(world, preopen):
    assert await chk.check_dhan_feed_before_open() is True
    assert len(world.sent) == 1 and "<b>2</b>" in world.sent[0][1]
    assert preopen.s._outage_open            # so its recovery will be announced


@pytest.mark.asyncio
async def test_preopen_silent_when_connected_or_nothing_to_watch_or_closed(world, preopen):
    preopen.s._active_feed = _Feed()
    assert await chk.check_dhan_feed_before_open() is False
    preopen.s._active_feed = None
    world.clock.t = ist(2027, 1, 26, 9, 0).timestamp()      # Republic Day
    assert await chk.check_dhan_feed_before_open() is False
    world.clock.t = ist(2026, 12, 28, 9, 0).timestamp()
    preopen.trades[:] = [SimpleNamespace(broker="zerodha")]
    assert await chk.check_dhan_feed_before_open() is False
    assert world.sent == []


# ── Holiday list ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("d,expect", [
    ((2026, 12, 25), False), ((2026, 12, 26), False), ((2026, 12, 28), True),
    ((2027, 1, 26), False), ((2027, 4, 15), False), ((2027, 4, 19), False),
    ((2027, 10, 29), False), ((2027, 1, 27), True),
    ((2028, 1, 26), True), ((2028, 1, 1), False),           # no 2028 list: weekdays trade
])
def test_trading_days(d, expect):
    assert nse_holidays.is_trading_day(datetime.date(*d)) is expect


def test_2027_list_has_ten_weekday_dates():
    days = [datetime.date(2027, *md) for md in nse_holidays._HOLIDAYS[2027]]
    assert len(days) == 10 and all(d.weekday() < 5 for d in days)


def test_all_five_checks_know_the_holiday(world, monkeypatch):
    world.clock.t = ist(2026, 12, 25, 11, 0).timestamp()
    now = world.clock.now()
    monkeypatch.setattr(ts, "datetime", SimpleNamespace(
        datetime=SimpleNamespace(utcnow=lambda: datetime.datetime(2026, 12, 25, 5, 30)),
        timedelta=datetime.timedelta, time=datetime.time))
    assert not any((sup._is_market_open(), sup._in_recovery_window(),
                    rel._is_market_hours(now), rel._in_recovery_window(now),
                    ts._is_market_hours()))


def test_trading_engine_clock_ignores_the_holiday_list():
    """utils.is_market_open drives SL/target and orders: it must not use the list."""
    import inspect
    assert "nse_holidays" not in inspect.getsource(utils)


@pytest.mark.asyncio
async def test_missing_list_reminder_once_in_late_december(world, monkeypatch):
    world.clock.t = ist(2026, 12, 27, 9, 0).timestamp()
    assert await chk.remind_missing_holiday_list() is False     # 2027 is listed
    world.clock.t = ist(2027, 12, 25, 9, 0).timestamp()
    assert await chk.remind_missing_holiday_list() is False     # too early
    world.clock.t = ist(2027, 12, 27, 9, 0).timestamp()
    assert await chk.remind_missing_holiday_list() is True
    assert await chk.remind_missing_holiday_list() is False
    assert len(world.sent) == 1 and "2028" in world.sent[0][1]
