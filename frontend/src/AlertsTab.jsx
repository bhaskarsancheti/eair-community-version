/**
 * AlertsTab — price alerts: a message when a condition comes true. No orders are placed from here.
 * AlertsWindow is the same page alone (/static/index.html#alerts), for a small window beside a chart.
 * AlertRings shows and sounds alerts that ring while any EAIR page is open.
 */
import { useState, useEffect, useCallback, useRef } from 'react';
import { api, useBusyAction } from './utils';
import { InstrumentName, FoldTitle } from './ui';
import { PhoneNotifications } from './PhoneNotifications';

export const isAlertsWindow = () => window.location.hash.startsWith('#alerts');

const rs = (n) => (n === null || n === undefined ? '—' : Number(n).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const when = (t) => (t ? new Date(t).toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false }) : '');

const OPS = [['cross', 'Crossing'], ['cross_up', 'Crossing up'], ['cross_down', 'Crossing down'], ['gt', 'Greater than'], ['lt', 'Less than'],
  ['enter', 'Entering channel'], ['exit', 'Exiting channel'], ['inside', 'Inside channel'], ['outside', 'Outside channel'],
  ['up', 'Moving up'], ['down', 'Moving down'], ['up_pct', 'Moving up %'], ['down_pct', 'Moving down %']];
const TRIGGERS = [['once', 'Once only'], ['every', 'Every time (once a minute at most)'], ['bar', 'Once per bar'], ['close', 'Once per bar close']];
const BARS = [['1m', '1 minute'], ['3m', '3 minutes'], ['5m', '5 minutes'], ['15m', '15 minutes'], ['30m', '30 minutes'], ['1h', '1 hour'], ['1D', '1 day']];
const EXCHANGES = [['NSE', 'NSE'], ['BSE', 'BSE'], ['INDICES', 'Index'], ['NFO', 'NFO'], ['BFO', 'BFO']];
const WAYS = [['telegram', 'Telegram'], ['phone', 'EAIR app'], ['popup', 'Pop-up'], ['sound', 'Sound']];
const isMove = (op) => /^(up|down)/.test(op);
const isChannel = (op) => /^(enter|exit|inside|outside)$/.test(op);

const newCondition = (op = 'cross') => ({ src: 'price', len: '', op, rhs: 'value', rlen: '', a: '', b: '', bars: '' });
const blank = () => ({ id: 0, symbol: '', exchange: 'NSE', conds: [newCondition()], trigger: 'once', interval: '1m', ends: '', name: '', message: '',
  notify: { telegram: true, phone: true, popup: true, sound: true } });
const str = (v) => (v === null || v === undefined ? '' : String(v));
const fromAlert = (a) => ({ id: a.id, symbol: a.tradingsymbol, exchange: a.exchange, trigger: a.trigger, interval: a.interval,
  ends: a.expires_at && new Date(a.expires_at) > new Date() ? a.expires_at.slice(0, 16) : '', name: a.name || '', message: a.message || '', notify: { ...a.notify },
  conds: a.conditions.map(c => ({ src: c.src, op: c.op, rhs: c.rhs || 'value', a: str(c.a), b: str(c.b), len: str(c.len), rlen: str(c.rlen), bars: str(c.bars) })) });
const usesBars = (f) => f.trigger === 'bar' || f.trigger === 'close'
  || f.conds.some(c => c.src !== 'price' || isMove(c.op) || (c.rhs !== 'value' && !isChannel(c.op)));

function toRequest(f) {
  const n = (v) => (v === '' ? null : Number(v));
  return { symbol: f.symbol, exchange: f.exchange, trigger: f.trigger, interval: usesBars(f) ? f.interval : '1m', expires_at: f.ends || null,
    name: f.name, message: f.message, notify: f.notify,
    conditions: f.conds.map(c => (isMove(c.op) ? { src: 'price', op: c.op, a: n(c.a), bars: n(c.bars) }
      : isChannel(c.op) ? { src: c.src, len: n(c.len), op: c.op, a: n(c.a), b: n(c.b) }
        : { src: c.src, len: n(c.len), op: c.op, rhs: c.rhs, rlen: n(c.rlen), a: n(c.a) })) };
}

function wordsOf(f) { // as EAIR writes it when it rings
  const said = Object.fromEntries(OPS);
  return `${f.symbol.toUpperCase() || '…'} ` + f.conds.map(c => {
    const val = (v) => (v === '' ? '…' : c.src === 'rsi' ? v : rs(v)), op = said[c.op].toLowerCase();
    if (isMove(c.op)) return `${op.replace(' %', '')} ${c.op.endsWith('pct') ? `${c.a || '…'}%` : val(c.a)} in ${c.bars || '…'} × ${f.interval}`;
    return (c.src === 'price' ? '' : `${c.src.toUpperCase()} ${c.len || '…'} `) + `${op} `
      + (isChannel(c.op) ? `${val(c.a)} to ${val(c.b)}` : c.rhs === 'value' ? val(c.a) : `${c.rhs.toUpperCase()} ${c.rlen || '…'}`);
  }).join(' and ');
}

function Pick({ name, value, list, onPick }) {
  return <select className="rv-input" aria-label={name} value={value} onChange={e => onPick(e.target.value)}>
    {list.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
  </select>;
}
function Num({ name, value, onType, ...more }) {
  return <input inputMode={more.step === '1' ? 'numeric' : 'decimal'} className="rv-input rv-num" type="number" step="any" min="0" aria-label={name} value={value} onChange={e => onType(e.target.value)} required {...more} />;
}
const Line = ({ label, children }) => <div className="rv-alert-line"><span>{label}</span><div>{children}</div></div>;

function Condition({ c, i, many, last, change, remove }) {
  const [end, setEnd] = useState('a'); // the channel value that the % buttons fill
  const n = many ? ` ${i + 1}` : '', move = isMove(c.op), channel = isChannel(c.op);
  const source = (src) => {
    const x = { ...c, src }, rsi = src === 'rsi';
    if (rsi !== (c.src === 'rsi')) { x.a = rsi ? '70' : ''; x.b = rsi ? '30' : ''; }
    if (src !== 'price') { x.len = rsi ? '14' : '20'; if (move) { x.op = 'cross'; x.a = rsi ? '70' : ''; } }
    if (rsi) x.rhs = 'value';
    change(x, src !== 'price');
  };
  const value = (k, name) => {
    const p = c.src === 'price' && last && Number(c[k]) > 0 ? (Number(c[k]) / last - 1) * 100 : null;
    return <div className="rv-alert-val"><Num name={name + n} value={c[k]} placeholder={c.src === 'rsi' ? '0 to 100' : 'price'} onFocus={() => setEnd(k)} onType={v => change({ ...c, [k]: v })} />
      {p !== null && <small className={p > 0 ? 'rv-pos' : p < 0 ? 'rv-neg' : ''}>{p > 0 ? '+' : ''}{p.toFixed(2)}%</small>}</div>;
  };
  const src = <Pick name={`Condition${n}`} value={c.src} list={[['price', 'Price'], ['ema', 'EMA'], ['sma', 'SMA'], ['rsi', 'RSI']]} onPick={source} />;
  return (
    <Line label={i ? 'And' : 'Condition'}>
      {c.src === 'price' ? src : <div className="rv-alert-two">{src}<Num name={`${c.src.toUpperCase()} length${n}`} value={c.len} min="2" max="200" step="1" onType={v => change({ ...c, len: v })} /></div>}
      <Pick name={`Operator${n}`} value={c.op} list={OPS.filter(([op]) => c.src === 'price' || !isMove(op))}
        onPick={op => change({ ...c, op, a: isMove(op) !== move ? '' : c.a, bars: isMove(op) ? c.bars || '5' : c.bars })} />
      {move && <div className="rv-alert-two">
        <Num name={(c.op.endsWith('pct') ? 'Percent' : 'Rupees') + n} placeholder={c.op.endsWith('pct') ? 'percent' : 'rupees'} value={c.a} onType={v => change({ ...c, a: v })} />
        <Num name={`Within bars${n}`} placeholder="within bars" value={c.bars} min="1" max="375" step="1" onType={v => change({ ...c, bars: v })} /></div>}
      {channel && <div className="rv-alert-two">{value('a', 'Upper or lower value')}{value('b', 'Other value')}</div>}
      {!move && !channel && <div className="rv-alert-two">
        <Pick name={`Compare with${n}`} value={c.rhs} list={[['value', 'Value'], ['ema', 'EMA'], ['sma', 'SMA']].filter(x => c.src !== 'rsi' || x[0] === 'value')}
          onPick={rhs => change({ ...c, rhs, rlen: c.rlen || (c.src === 'price' ? '20' : '50') }, rhs !== 'value')} />
        {c.rhs === 'value' ? value('a', 'Value') : <Num name={`${c.rhs.toUpperCase()} length to compare${n}`} value={c.rlen} min="2" max="200" step="1" onType={v => change({ ...c, rlen: v })} />}</div>}
      {!move && c.src === 'price' && (channel || c.rhs === 'value') && <div className="rv-alert-quick" role="group" aria-label={`Distance from the last price${n}`}>
        {[-5, -3, -1, 0, 1, 3, 5].map(p => <button key={p} type="button" disabled={!last}
          onClick={() => change({ ...c, [channel ? end : 'a']: (last * (1 + p / 100)).toFixed(2) })}>{p > 0 ? '+' : p < 0 ? '−' : ''}{Math.abs(p)}%</button>)}</div>}
      {i > 0 && <div><button type="button" className="rv-btn" onClick={remove}>Remove this condition</button></div>}
    </Line>
  );
}

function AlertForm({ start, busy, onSave, onCancel }) {
  const [f, setF] = useState(start);
  const [last, setLast] = useState(null);
  const put = (x) => setF(o => ({ ...o, ...x }));
  const { symbol, exchange } = f;
  useEffect(() => { // the last price, for the percentages
    let on = true;
    setLast(null);
    if (!symbol.trim()) return undefined;
    const ask = () => api('GET', `/api/alerts/quote?${new URLSearchParams({ symbol: symbol.trim(), exchange })}`)
      .then(r => { if (on) setLast(r.last_price || null); }).catch(() => {});
    const wait = setTimeout(ask, 500), id = setInterval(ask, 5000);
    return () => { on = false; clearTimeout(wait); clearInterval(id); };
  }, [symbol, exchange]);
  const change = (i) => (c, bars) => setF(o => ({ ...o, interval: bars && o.interval === '1m' ? '5m' : o.interval, conds: o.conds.map((x, k) => (k === i ? c : x)) }));
  return (
    <form className="rv-alert-form" onSubmit={e => { e.preventDefault(); onSave(f); }}>
      <Line label={f.id ? 'Edit alert on' : 'New alert on'}>
        <div className="rv-alert-two wide">
          <input className="rv-input" aria-label="Symbol" placeholder="Symbol, such as TRENT" value={symbol} onChange={e => put({ symbol: e.target.value })} required maxLength={60} />
          <Pick name="Exchange" value={exchange} list={EXCHANGES} onPick={v => put({ exchange: v })} /></div>
        {last && <small className="rv-hint rv-num">now ₹{rs(last)}</small>}
      </Line>
      {f.conds.map((c, i) => <Condition key={i} c={c} i={i} many={f.conds.length > 1} last={last} change={change(i)}
        remove={() => setF(o => ({ ...o, conds: o.conds.filter((_, k) => k !== i) }))} />)}
      {f.conds.length < 5 && <Line label=""><div><button type="button" className="rv-alert-link" onClick={() => put({ conds: [...f.conds, newCondition('gt')] })}>+ Add condition</button></div></Line>}
      <hr />
      <Line label="Trigger"><Pick name="Trigger" value={f.trigger} list={TRIGGERS} onPick={v => put({ trigger: v })} /></Line>
      {usesBars(f) && <Line label="Bar size"><Pick name="Bar size" value={f.interval} list={BARS} onPick={v => put({ interval: v })} /></Line>}
      <Line label="Expiration">
        <Pick name="Expiration" value={f.ends ? 'on' : ''} list={[['', 'Open-ended'], ['on', 'On a date']]}
          onPick={v => put({ ends: v ? `${new Date(Date.now() + 30 * 864e5 + 330 * 60000).toISOString().slice(0, 10)}T15:30` : '' })} />
        {f.ends && <input className="rv-input" type="datetime-local" aria-label="End date" title="Indian time" value={f.ends} onChange={e => put({ ends: e.target.value })} />}</Line>
      <Line label="Name"><input className="rv-input" aria-label="Name" placeholder="optional" maxLength={80} value={f.name} onChange={e => put({ name: e.target.value })} /></Line>
      <Line label="Message"><textarea className="rv-input" aria-label="Message" rows={2} maxLength={1000} placeholder={wordsOf(f)}
        title="Can hold {{ticker}}, {{exchange}}, {{close}}, {{time}}" value={f.message} onChange={e => put({ message: e.target.value })} /></Line>
      <Line label="Notifications"><div className="rv-alert-ways">{WAYS.map(([k, label]) => <label key={k} title={{ telegram: 'A message from your Telegram bot', phone: 'A notification on each device where you turned them on' }[k] || 'On your open EAIR pages'}>
        <input type="checkbox" checked={!!f.notify[k]} onChange={e => put({ notify: { ...f.notify, [k]: e.target.checked } })} /> {label}</label>)}</div></Line>
      <div className="rv-alert-foot">
        {f.id > 0 && <button type="button" className="rv-btn" onClick={onCancel}>Cancel</button>}
        <button type="submit" className="rv-btn pri" disabled={busy}>{busy ? 'Working…' : f.id ? 'Save' : 'Create'}</button></div>
    </form>
  );
}

function saysOf(a) {
  const c = a.conditions[0];
  if (a.conditions.length > 1 || c.src !== 'price' || c.op !== 'cross' || c.rhs !== 'value') return a.text.slice(a.tradingsymbol.length + 1).replace(/^./, x => x.toUpperCase());
  return `${{ ABOVE: 'Rings when it rises to', BELOW: 'Rings when it falls to' }[a.direction] || 'Rings when it touches'} ₹${rs(c.a)}`;
}
const moreOf = (a) => [a.status === 'PAUSED' && 'PAUSED',
  a.trigger !== 'once' && `${TRIGGERS.find(t => t[0] === a.trigger)[1].replace(/ \(.*/, '').toLowerCase()}${a.trigger === 'every' ? '' : ` ${a.interval}`}`,
  a.fired_count > 0 && `rang ${a.fired_count}×`, a.expires_at ? `ends ${when(a.expires_at)}` : a.contract_expiry && `expiry ${when(`${a.contract_expiry}T15:30`).slice(0, 6)}`,
  a.last_price && `now ₹${rs(a.last_price)}`].filter(Boolean).join(' · ');
const endOf = (a) => (a.status === 'FIRED' ? `Rang ${when(a.fired_at)} at ₹${rs(a.fired_price ?? a.price)}${a.notified ? '' : ' · message not sent'}` : `${str(a.ended_why).replace(/^./, x => x.toUpperCase())} ${when(a.ended_at)}`);

export function AlertsTab({ shown = true }) {
  const [data, setData] = useState(null);
  const [loadErr, setLoadErr] = useState(false);
  const [err, setErr] = useState('');
  const [note, setNote] = useState('');
  const [form, setForm] = useState(() => ({ key: 0, start: blank() }));
  const [busy, run] = useBusyAction();
  const top = useRef(null);

  const load = useCallback(() => api('GET', '/api/alerts')
    .then(d => { setData(d); setLoadErr(false); }).catch(() => setLoadErr(true)), []);
  useEffect(() => {
    if (!shown) return undefined;
    load();
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, [shown, load]);

  const open = (start) => { setForm(x => ({ key: x.key + 1, start })); setErr(''); setNote(''); top.current?.scrollIntoView({ block: 'start' }); };
  const act = (job) => run(async () => {
    setErr(''); setNote('');
    try { setNote(await job() || ''); } catch (x) { setErr(x.message || 'That did not work.'); }
    await load();
  });
  const save = (f) => act(async () => {
    const r = await (f.id ? api('PUT', `/api/alerts/${f.id}`, toRequest(f)) : api('POST', '/api/alerts', toRequest(f)));
    setForm(x => ({ key: x.key + 1, start: { ...blank(), symbol: f.id ? '' : f.symbol, exchange: f.id ? 'NSE' : f.exchange } }));
    return [`${r.status === 'exists' ? 'Already set' : f.id ? 'Alert saved' : 'Alert set'}: ${r.alert.text}.`, ...r.warnings].join(' ');
  });
  const remove = (a) => act(async () => { await api('DELETE', `/api/alerts/${a.id}`); if (form.start.id === a.id) setForm(x => ({ key: x.key + 1, start: blank() })); });

  const active = data?.active || [], ended = data?.fired || [];
  const row = (a, done) => (
    <div key={a.id} className={`rv-alert-row${done || a.status === 'PAUSED' ? ' done' : ''}`}>
      <span><InstrumentName symbol={a.tradingsymbol} exchange={a.exchange} showExchange />{a.name && <b> {a.name}</b>}
        <small>{saysOf(a)}</small><small>{done ? endOf(a) : moreOf(a)}</small></span>
      <span className="rv-alert-do">
        {!(done && a.ended_why === 'contract expired') && <button type="button" className="rv-btn" disabled={busy} aria-label={`${done ? 'Set again' : 'Edit'}: ${a.text}`} onClick={() => open(fromAlert(a))}>{done ? 'Set again' : 'Edit'}</button>}
        {!done && <button type="button" className="rv-btn" disabled={busy} aria-label={`${a.status === 'PAUSED' ? 'Resume' : 'Pause'}: ${a.text}`}
          onClick={() => act(async () => { await api('POST', `/api/alerts/${a.id}/${a.status === 'PAUSED' ? 'resume' : 'pause'}`); })}>{a.status === 'PAUSED' ? 'Resume' : 'Pause'}</button>}
        <button type="button" className="rv-btn" disabled={busy} aria-label={`${done ? 'Remove' : 'Delete'}: ${a.text}`} onClick={() => remove(a)}>{done ? 'Remove' : 'Delete'}</button>
      </span>
    </div>);
  return (
    <div className="rv-alerts" ref={top}>
      <PhoneNotifications brief />
      <AlertForm key={form.key} start={form.start} busy={busy} onSave={save} onCancel={() => open(blank())} />
      <div className="rv-hint">Watched 09:15 to 15:30 with Zerodha&apos;s prices, also with this page closed. No order is placed.</div>
      {err && <div className="error-msg" role="alert">{err}</div>}
      {note && <div className="rv-hint" role="status"><b>{note}</b></div>}
      {loadErr && <div className="error-msg" role="alert">Could not load the alerts. The list may be old.</div>}
      {(data?.warnings || []).map(w => <div key={w} className="error-msg">{w}</div>)}

      <section>
      <h3><FoldTitle id="alerts-waiting">Waiting ({active.length})</FoldTitle></h3>
      {data && !active.length && <div className="rv-hint">No alerts are waiting.</div>}
      {active.map(a => row(a, false))}
      </section>
      {ended.length > 0 && <section>
        <h3><FoldTitle id="alerts-ended" phoneClosed>Ended ({ended.length})</FoldTitle></h3>
        {ended.map(a => row(a, true))}
      </section>}
    </div>
  );
}

let audio = null;
function chime() { // browsers allow it once you have clicked or typed on the page
  try {
    const ac = audio = audio || new AudioContext();
    if (ac.state === 'suspended') ac.resume();
    [[880, 0], [1175, 0.18], [880, 0.5], [1175, 0.68]].forEach(([hz, at]) => {
      const o = ac.createOscillator(), g = ac.createGain(), t = ac.currentTime + 0.02 + at;
      o.frequency.value = hz; o.connect(g); g.connect(ac.destination);
      g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.25, t + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.17);
      o.start(t); o.stop(t + 0.18);
    });
  } catch { /* no sound here */ }
}

export function AlertRings() {
  const [rings, setRings] = useState([]);
  useEffect(() => {
    let last = -1, on = true, timer;
    const open = () => { const d = new Date(Date.now() + 330 * 60000), m = d.getUTCHours() * 60 + d.getUTCMinutes(); return d.getUTCDay() % 6 !== 0 && m >= 550 && m <= 935; }; // 09:10 to 15:35 in India
    const ask = async () => {
      let wait = 30000;
      if (!open()) last = -1;
      else {
        try {
          const r = await fetch(`/api/alerts/rings?after=${last}`, { credentials: 'include' }); // not api(): it would leave this page
          if (r.ok) {
            const d = await r.json(), pop = d.rings.filter(x => x.popup), at = d.rings.filter(x => x.sound).at(-1)?.at;
            wait = 5000; last = d.last;
            if (!on) return;
            if (pop.length) setRings(x => [...x, ...pop].slice(-5));
            pop.forEach(p => setTimeout(() => setRings(x => x.filter(y => y.id !== p.id)), 60000));
            if (at && (localStorage.getItem('eair.rang') || '') < at) { localStorage.setItem('eair.rang', at); chime(); } // only one open page sounds
          }
        } catch { /* asked again below */ }
      }
      if (on) timer = setTimeout(ask, wait);
    };
    timer = setTimeout(ask, 3000);
    return () => { on = false; clearTimeout(timer); };
  }, []);
  return <div className="rv-rings">{rings.map(r => (
    <div key={r.id} role="status"><span><b>{r.title}</b>{r.text !== r.title && r.text}<small>₹{rs(r.price)} · {r.at.slice(11, 16)}</small></span>
      <button type="button" aria-label="Close" onClick={() => setRings(x => x.filter(y => y.id !== r.id))}>✕</button></div>))}</div>;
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
  if (state === 'ready') return <div style={{ height: '100%', overflowY: 'auto' }}><AlertsTab /><AlertRings /></div>;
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
