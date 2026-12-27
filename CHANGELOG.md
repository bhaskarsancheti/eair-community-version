# Changelog

## 1.2.0

**New**
- Price alerts. Set a price for a stock, index, future or option in the new Alerts tab (key 8). EAIR watches it on your server and sends one Telegram message when the price is touched, from above or below; then the alert ends. It works with your browser closed.
- An alert never places an order.
- `/static/index.html#alerts` on your own EAIR address opens the alerts alone in a small window, for a bookmark or your own chart shortcut.

**Good to know**
- Alerts need a Zerodha login and Telegram (Settings, Alerts). They use Zerodha's prices only and are watched from 09:15 to 15:30 on trading days.
- If alerts are waiting and prices can't be read for 5 minutes, you get a Telegram warning, at most once a day.
- Orders are still for NSE and BSE stocks only.

## 1.1.2

**New**
- On trading days at 09:00 IST you get one Telegram warning if the Dhan live feed is still down while you have Dhan trades open or waiting.
- NSE holidays are recognised (25 December 2026 and all of 2027) for feed alerts, automatic re-logins and feed watchdogs. Orders, stop-losses and targets do not use this list.

**Fixes**
- While the market is closed, a Dhan feed outage now sends one message when it drops and one when it reconnects, instead of repeating about every half hour and after every restart. During market hours it still repeats.
- When Dhan's server simply isn't answering, the message says so and EAIR no longer spends extra logins on it.

**Good to know**
- The holiday list does not update itself. Add each new year's dates to `backend/nse_holidays.py` in late December; EAIR sends one Telegram reminder if they are missing. Until they are added, weekday holidays count as trading days, as before.

## 1.1.1

**New**
- Order window. Opening `/static/index.html#ticket?symbol=TRENT&exchange=NSE&price=3248.3` on your own EAIR address shows the order ticket alone, filled in for that stock, so you can open it from a bookmark or your own chart shortcut. `price` is optional and becomes the trigger. It only fills the ticket: nothing is sent until you press BUY. Buy entries only. A trigger price is an automated order feature, so it needs that switch turned on in Settings.

**Fixes**
- After an update the browser could keep an old stylesheet and show the wrong colours until a hard refresh. Each build now marks its files, so the new look loads by itself.
- A slow quote for the previous symbol can no longer overwrite the current one in the ticket, and symbols such as M&M now work.
- The header shows the right version.

## 1.1.0

**New**
- Two new themes, Kite and Kite Dark, with a colour palette and font similar to Zerodha's Kite. Pick them from the theme button in the header. Layout is the same as in every other theme; tables are slightly more compact.
- The Open Sans font used by these themes is included with EAIR (SIL Open Font License), so the page still loads nothing from other sites.

**Good to know**
- EAIR is an independent project and is not affiliated with or endorsed by Zerodha.
- After updating, hard-refresh the page once so the browser picks up the new styles.

## 1.0.0

First public release: a self-hosted trading terminal for NSE and BSE cash equities, with Zerodha and Dhan.

**Privacy and security**
- The page loads nothing from other sites. The chart library is now included, and an unused one was removed.
- The browser is told to contact only your own EAIR server.
- EAIR creates a login password on first start if you don't set one.
- The README lists every address EAIR contacts and exactly what is encrypted.

**Fixes**
- Price polling pauses when the daily Zerodha login has expired, instead of retrying constantly.

**Good to know**
- Equity only. Futures and options are not supported.
- Automated order features are off by default.
