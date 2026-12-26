"""
loops/dhan_feed_check.py — 09:00 IST check that the Dhan live feed is up.

On a trading day, if Dhan instruments need prices and the feed is not connected,
sends ONE clear warning before the open. Also sends the once-a-year reminder to
add next year's NSE holidays (nse_holidays.py).

Dhan-only. Reads the supervisor's state and the trade table; never logs in,
reconnects or places anything.
"""
import asyncio
import datetime
import logging

import app_state
import telegram_alerts
from database import get_all_active_trades, log_event, query_logs
from nse_holidays import has_list_for, is_trading_day
from utils import ist_now

logger = logging.getLogger("dhan_feed_check")

CHECK_TIME = datetime.time(9, 0)
RECHECK_S  = 60.0   # a reconnect in progress at 09:00:00 must not raise a false alarm


def _dhan_trade_count() -> int:
    """Dhan trades that rely on live prices: open, or waiting for a trigger."""
    return sum(1 for t in get_all_active_trades()
               if (getattr(t, "broker", None) or "zerodha").lower() == "dhan")


async def check_dhan_feed_before_open() -> bool:
    """Returns True when a warning was sent."""
    from dhan_ticker_supervisor import dhan_supervisor
    if not is_trading_day(ist_now()):
        return False
    trades = await asyncio.to_thread(_dhan_trade_count)
    if not trades and not dhan_supervisor.has_subscriptions():
        return False
    if dhan_supervisor.feed_connected():
        return False
    await asyncio.sleep(RECHECK_S)
    if dhan_supervisor.feed_connected():
        return False
    logger.warning(f"Dhan feed is not connected before the open ({trades} Dhan trade(s)).")
    log_event(None, "DHAN_FEED_PREOPEN_DOWN", {"dhan_trades": trades})
    dhan_supervisor.note_outage_alerted("preopen_check")
    await telegram_alerts.alert_dhan_feed_preopen_down(trades)
    return True


async def remind_missing_holiday_list() -> bool:
    """One reminder, 26-31 December, when next year's holidays are not listed."""
    now = ist_now()
    if now.month != 12 or now.day < 26 or has_list_for(now.year + 1):
        return False
    if query_logs(event_type="NSE_HOLIDAY_LIST_MISSING",
                  since=f"{now.year}-12-01", limit=1):
        return False
    log_event(None, "NSE_HOLIDAY_LIST_MISSING", {"year": now.year + 1})
    await telegram_alerts.alert_holiday_list_missing(now.year + 1)
    return True


async def run_dhan_feed_check_loop() -> None:
    logger.info("Dhan pre-open feed check loop started")
    while not app_state.shutdown_requested:
        now = ist_now()
        target = now.replace(hour=CHECK_TIME.hour, minute=CHECK_TIME.minute,
                             second=0, microsecond=0)
        if now >= target:
            target += datetime.timedelta(days=1)
        await asyncio.sleep((target - now).total_seconds())
        if app_state.shutdown_requested:
            break
        for job in (check_dhan_feed_before_open, remind_missing_holiday_list):
            try:
                await job()
            except Exception as exc:
                logger.warning(f"[DhanFeedCheck] {job.__name__} failed (non-fatal): {exc}")
