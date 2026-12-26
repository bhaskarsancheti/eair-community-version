"""
nse_holidays.py — NSE/BSE cash-market trading holidays that fall on a weekday.

Used ONLY for alerts, unattended broker re-logins and the feed watchdogs. It is
deliberately NOT used by utils.is_market_open(), the SL/target engine, order
entry, price polling or the end-of-day exit: a wrong date here may delay or
repeat a message, but can never stop a stop-loss or block an order.

THIS LIST DOES NOT UPDATE ITSELF. NSE publishes the next year's dates in late
December ("Trading holidays for the calendar year ..."); add them below. A year
with no list falls back to "every weekday is a trading day", and one Telegram
reminder goes out in late December when next year is missing.

Special sessions (e.g. Muhurat trading on Diwali) are not modelled: the day
counts as closed.
"""
import datetime

# Source: NSE circular NSE/CMTR/78111, 22-Dec-2026 (2027). 2026 lists only the
# one holiday left when this file was written.
_HOLIDAYS = {
    2026: {
        (12, 25): "Christmas",
    },
    2027: {
        (1, 26):  "Republic Day",
        (3, 10):  "Id-Ul-Fitr",
        (3, 22):  "Holi",
        (3, 26):  "Good Friday",
        (4, 14):  "Dr. Baba Saheb Ambedkar Jayanti",
        (4, 15):  "Shri Ram Navami",
        (4, 19):  "Shri Mahavir Jayanti",
        (5, 17):  "Bakri Id",
        (6, 16):  "Muharram",
        (10, 29): "Diwali Laxmi Pujan",
    },
}


def has_list_for(year: int) -> bool:
    return year in _HOLIDAYS


def is_trading_day(day: datetime.date) -> bool:
    """False on Saturdays, Sundays and listed holidays. Accepts date or datetime."""
    if day.weekday() >= 5:
        return False
    return (day.month, day.day) not in _HOLIDAYS.get(day.year, {})
