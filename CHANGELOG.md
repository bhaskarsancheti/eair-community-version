# Changelog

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
