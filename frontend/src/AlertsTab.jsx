/**
 * AlertsTab — price alerts: a Telegram message when a price is touched. No orders are placed from here.
 * AlertsWindow is the same list alone (/static/index.html#alerts), for a small window beside a chart.
 */
import { useState, useEffect, useCallback } from 'react';
import { api, useBusyAction } from './utils';
import { InstrumentName } from './ui';

export const isAlertsWindow = () => window.location.hash.startsWith('#alerts');

const rs = (n) => (n === null || n === undefined ? '—' : Number(n).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const when = (t) => (t ? new Date(t).toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false }) : '');

export function AlertsTab({ shown = true }) {
  const [data, setData] = useState(null);
  const [loadErr, setLoadErr] = useState(false);
  const [err, setErr] = useState('');
  const [note, setNote] = useState('');
  const [f, setF] = useState({ symbol: '', exchange: 'NSE', price: '' });
  const [busy, run] = useBusyAction();
  const set = (k) => (e) => setF(x => ({ ...x, [k]: e.target.value }));

  const load = useCallback(() => api('GET', '/api/alerts')
    .then(d => { setData(d); setLoadErr(false); }).catch(() => setLoadErr(true)), []);
  useEffect(() => {
    if (!shown) return undefined;
    load();
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, [shown, load]);

  const add = (e) => {
    e.preventDefault();
    run(async () => {
      setErr(''); setNote('');
      try {
        const r = await api('POST', '/api/alerts', { symbol: f.symbol, exchange: f.exchange, price: Number(f.price) });
        setNote([r.status === 'exists' ? 'That alert is already set.' : 'Alert set.', ...r.warnings].join(' '));
        setF(x => ({ ...x, price: '' }));
        await load();
      } catch (x) { setErr(x.message || 'The alert was not set.'); }
    });
  };
  const remove = (id) => run(async () => {
    setErr('');
    try { await api('DELETE', `/api/alerts/${id}`); } catch (x) { setErr(x.message || 'Could not delete it.'); }
    await load();
  });

  const active = data?.active || [], fired = data?.fired || [];
  return (
    <div className="rv-alerts">
      <form className="rv-alert-form" onSubmit={add}>
        <input className="rv-input" aria-label="Symbol" placeholder="Symbol, such as TRENT" value={f.symbol} onChange={set('symbol')} required maxLength={60} />
        <select className="rv-input" aria-label="Exchange" value={f.exchange} onChange={set('exchange')}>
          <option value="NSE">NSE</option><option value="BSE">BSE</option><option value="INDICES">Index</option>
          <option value="NFO">NFO</option><option value="BFO">BFO</option>
        </select>
        <input className="rv-input" aria-label="Price" placeholder="Price" type="number" step="0.01" min="0.01" value={f.price} onChange={set('price')} required />
        <button type="submit" className="rv-btn pri" disabled={busy}>{busy ? 'Working…' : 'Set alert'}</button>
      </form>
      <div className="rv-hint">One Telegram message when the price is touched, then the alert ends. Watched 09:15 to 15:30 with Zerodha's prices. No order is placed.</div>
      {err && <div className="error-msg" role="alert">{err}</div>}
      {note && <div className="rv-hint" role="status"><b>{note}</b></div>}
      {loadErr && <div className="error-msg" role="alert">Could not load the alerts. The list may be old.</div>}
      {(data?.warnings || []).map(w => <div key={w} className="error-msg">{w}</div>)}

      <h3>Waiting ({active.length})</h3>
      {data && !active.length && <div className="rv-hint">No alerts are waiting.</div>}
      {active.map(a => (
        <div key={a.id} className="rv-alert-row">
          <span><InstrumentName symbol={a.tradingsymbol} exchange={a.exchange} showExchange /></span>
          <span className="rv-num"><b>{a.direction === 'ABOVE' ? '↑ ' : a.direction === 'BELOW' ? '↓ ' : ''}{rs(a.price)}</b><small>last {rs(a.last_price)}</small></span>
          <button type="button" className="rv-btn" disabled={busy} aria-label={`Delete the alert on ${a.tradingsymbol} at ${a.price}`} onClick={() => remove(a.id)}>Delete</button>
        </div>
      ))}
      {fired.length > 0 && <h3>Touched</h3>}
      {fired.map(a => (
        <div key={a.id} className="rv-alert-row done">
          <span><InstrumentName symbol={a.tradingsymbol} exchange={a.exchange} showExchange /></span>
          <span className="rv-num">{rs(a.price)}<small>{when(a.fired_at)}{a.notified ? '' : ' · message not sent'}</small></span>
          <button type="button" className="rv-btn" disabled={busy} aria-label={`Remove ${a.tradingsymbol} at ${a.price} from the list`} onClick={() => remove(a.id)}>Remove</button>
        </div>
      ))}
    </div>
  );
}

export function AlertsWindow() {
  const [state, setState] = useState('loading'); // loading | ready | login | error
  const check = useCallback(() => fetch('/api/alerts', { credentials: 'include' }) // not api(): it would leave this page
    .then(r => setState(r.status === 401 ? 'login' : r.ok ? 'ready' : 'error')).catch(() => setState(s => (s === 'ready' ? s : 'error'))), []);
  useEffect(() => {
    document.title = 'EAIR alerts';
    check();
    window.addEventListener('focus', check);
    return () => window.removeEventListener('focus', check);
  }, [check]);
  if (state === 'ready') return <div style={{ height: '100%', overflowY: 'auto' }}><AlertsTab /></div>;
  return (
    <div className="auth-wrap"><div className="auth-card">
      <div className="auth-title">EAIR alerts</div>
      {state === 'loading' && <div className="auth-sub">Loading…</div>}
      {state === 'login' && <><div className="auth-sub">Log in to EAIR once, then come back to this window.</div>
        <a className="btn btn-primary" href="/login" target="_blank" rel="noreferrer" style={{ textDecoration: 'none' }}>Log in to EAIR</a></>}
      {state === 'error' && <><div className="auth-sub">EAIR is not answering.</div><button className="btn" onClick={check}>Try again</button></>}
    </div></div>
  );
}
