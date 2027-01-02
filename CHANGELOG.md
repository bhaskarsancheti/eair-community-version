# Changelog

## 1.4.5

**Changing the size of an unfilled order**
- `PUT /api/trade/{id}` takes a new `quantity` for a waiting order. It must be a whole number above zero, and a bigger size passes the same limits as a new order. A filled trade's size is not changed this way (use Buy more or Partial exit).
- Fixed: a limit order reduced at the broker (from EAIR or the broker's app) now reduces the trade too. Before, EAIR could later exit the old, larger quantity.
- Fixed: an edit made just as a trigger fired is no longer ignored. The order goes out as edited, and only if the price still meets its trigger.

## 1.4.4

**Monitor**
- The P&L column now shows the percentage under the amount, as Holdings does (on the money put in, for open and closed trades).
- Sections now run Pending, Active, Closed, the order a trade moves through.

## 1.4.3

**Editing a waiting order**
- A new trigger price now gets its direction (wait for a rise, or for a fall) from the live price, as a new order does. Before, moving the trigger across the price could place the entry at once.
- A changed trigger or quantity now takes effect immediately. Before, the price watcher could keep using the old values for a while.
- API: `PUT /api/trade/{id}` accepts `expected_status` and changes nothing if the order has moved on.

## 1.4.2

**Better on a phone**
- Number boxes open the number pad instead of the full keyboard. The daily loss limit keeps the full keyboard, because it needs a minus sign.
- Tap a section header to open or close it: Active, Pending and Closed on Monitor, Positions and the side cards on Trade, the lists on Alerts, and the cards in Settings. EAIR remembers your choice on each device. On a phone, Closed and Ended start closed.

## 1.4.1

**Better on a phone**
- Tapping a box no longer zooms the page. The page stays at its normal size and moves only up and down.
- Text is about 10% larger on the phone. The computer keeps its sizes.
- Monitor and Orders show each trade or order as a card with its full name, prices, P&L and buttons, instead of a wide table. The Active section shows its total live P&L.
- Charts show one per row, and an up or down drag over a chart scrolls the page.
- The System page no longer runs past the edge of the screen in some themes.

**Colours**
- Grey text is easier to read in the Kite and Kite Dark themes.

## 1.4.0

**New**
- EAIR can sit on your phone's Home Screen like an app, with its own icon and the full screen.
- Price alerts can arrive as notifications on your phone, also with EAIR closed. Your own server sends them straight to your phone's notification service (Apple, Google, Mozilla or Microsoft), encrypted so that only your device can read them. No developer account, extra service or fee is needed.
- Turn them on in Settings, Alerts, or in the Alerts tab. There is a test button and a list of your devices.
- Each alert has a new choice, "EAIR app", next to Telegram, pop-up and sound. It is on for new alerts and for the ones you already have.

**Good to know**
- An iPhone needs iOS 16.4 or later, an `https` address for EAIR, and EAIR opened from its Home Screen icon. The steps are in the README.
- EAIR keeps no prices or pages on the phone for offline use, so you never look at an old screen.
- Notifications can arrive late or be silenced by the phone. Keep Telegram on as a backup.

**Fixes**
- The log no longer holds the Telegram bot token. Older log files may still have it, so don't share them.

## 1.3.0

**New**
- A full alert form in the Alerts tab: price, EMA, SMA or RSI; crossing, crossing up or down, greater or less than, entering, exiting, inside or outside a channel, moving up or down by rupees or percent. Up to 5 conditions together, and buttons for −5% to +5% from the last price.
- An alert can ring once, every time (once a minute at most), once per bar or once per bar close. It can have an end date, a name and your own message with `{{ticker}}`, `{{exchange}}`, `{{close}}` and `{{time}}`.
- Besides Telegram, an alert can pop up and sound on any open EAIR page.
- Edit, pause, resume and set again. Ended alerts stay in the list for 30 days.
- After a split or bonus, alert prices are adjusted before the market opens, with one Telegram message showing the old and new price.
- Alerts on options and futures end by themselves after 15:30 on expiry day, with one Telegram message.

**Good to know**
- Alerts set in 1.2.0 carry on as they were. The database is updated at the first start.
- At most 400 alerts can wait, and EMA, SMA and RSI alerts work on 20 different stock and bar size pairs.
- Splits are recognised from Zerodha's own adjusted history. If that can't be read and the price has jumped more than 18% overnight, the message says that it may be a split.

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
