/**
 * TicketWindow — the order ticket alone, in a small window beside a chart.
 *
 * Opened by the Trading Tools browser script on Kite and Dhan:
 *   /static/index.html#ticket?symbol=TRENT&exchange=NSE&price=3248.3&t=1
 *
 * Why /static/index.html and not "/": the session cookie is SameSite=strict, so
 * the browser does not send it when another site opens "/", and the login page
 * would appear every time. /static is public (it holds only the interface), and
 * the API calls made from here are same-site, so they do carry the cookie.
 *
 * The address only fills the ticket. Nothing is placed until BUY is clicked.
 */
import React, { useState, useEffect, useRef, useCallback } from 'react';
import { BrokerInfoContext } from './utils';
import { OrderCtx, OrderProvider, OrderFormPanel } from './OrderForm';

export const isTicketWindow = () => window.location.hash.startsWith('#ticket');

/** The stock in the address, or null if it is missing or malformed. */
export function readTicket(hash) {
  const p = new URLSearchParams(hash.split('?')[1] || '');
  const symbol = (p.get('symbol') || '').toUpperCase();
  const exchange = (p.get('exchange') || 'NSE').toUpperCase();
  const price = Number(p.get('price'));
  if (!/^[A-Z0-9&_-]{1,40}$/.test(symbol) || !['NSE', 'BSE'].includes(exchange)) return null;
  return { symbol, exchange, price: price > 0 && Number.isFinite(price) ? price : null };
}

function Filler() {
  const { prefill, busy, ok, symbol, prefilling } = React.useContext(OrderCtx);
  const [wanted, setWanted] = useState(() => readTicket(window.location.hash));
  const [last, setLast] = useState('');
  const go = useRef(prefill);
  go.current = prefill;

  useEffect(() => {
    const onHash = () => setWanted(readTicket(window.location.hash));
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  // A new stock picked while an order is being sent waits until that is done.
  useEffect(() => {
    if (!wanted || busy) return;
    setWanted(null);
    go.current(wanted);
  }, [wanted, busy]);

  useEffect(() => { if (ok) setLast(`${new Date().toLocaleTimeString('en-IN', { hour12: false })} · ${ok}`); }, [ok]);
  useEffect(() => { document.title = symbol ? `${symbol} · EAIR order` : 'EAIR order'; }, [symbol]);
  useEffect(() => {
    if (symbol && !prefilling) document.getElementById('rv-ticket-qty')?.focus();
  }, [prefilling]);

  return last && !ok ? <div className="rv-hint" style={{ padding: '0 20px 14px' }}>Last order: {last}</div> : null;
}

export function TicketWindow() {
  const [state, setState] = useState('loading'); // loading | ready | login | error
  const [brokerInfo, setBrokerInfo] = useState({ active: 'zerodha', brokers: {} });

  // Plain fetch: api() would send this window to the login page by itself.
  const check = useCallback(async () => {
    try {
      const r = await fetch('/api/broker/status', { credentials: 'include' });
      if (r.status === 401) { setState('login'); return; }
      if (!r.ok) throw new Error();
      setBrokerInfo(await r.json());
      setState('ready');
    } catch (_) {
      setState(s => (s === 'ready' ? s : 'error')); // keep a half-filled ticket through a short outage
    }
  }, []);

  useEffect(() => {
    check();
    const id = setInterval(check, 15000);
    window.addEventListener('focus', check);
    return () => { clearInterval(id); window.removeEventListener('focus', check); };
  }, [check]);

  if (state !== 'ready') {
    return (
      <div className="auth-wrap">
        <div className="auth-card">
          <div className="auth-title">EAIR order</div>
          {state === 'loading' && <div className="auth-sub">Loading…</div>}
          {state === 'login' && <>
            <div className="auth-sub">Log in to EAIR once, then come back to this window.</div>
            <a className="btn btn-primary" href="/login" target="_blank" rel="noreferrer" style={{ textDecoration: 'none' }}>Log in to EAIR</a>
          </>}
          {state === 'error' && <>
            <div className="auth-sub">EAIR is not answering. Nothing was sent.</div>
            <button className="btn" onClick={check}>Try again</button>
          </>}
        </div>
      </div>
    );
  }

  return (
    <BrokerInfoContext.Provider value={brokerInfo}>
      <OrderProvider>
        <div style={{ height: '100%', overflowY: 'auto' }}>
          <OrderFormPanel popup />
          <Filler />
        </div>
      </OrderProvider>
    </BrokerInfoContext.Provider>
  );
}
