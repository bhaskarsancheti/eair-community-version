/**
 * PhoneNotifications — EAIR as an app on the Home Screen, with notifications sent by your own EAIR server.
 * The service worker (sw.js) only shows notifications; nothing is kept for offline use, so prices are never old.
 */
import { useState, useEffect, useCallback } from 'react';
import { api, useBusyAction } from './utils';

const SAVED = 'eair.push'; // the address of this device as EAIR last stored it
const TABS = ['trade', 'alerts'];
const ua = navigator.userAgent;
const isApple = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
const isApp = () => window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const can = () => window.isSecureContext && 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;

function deviceName() {
  const kind = /iPhone/.test(ua) ? 'iPhone' : isApple ? 'iPad' : /Android/.test(ua) ? 'Android phone' : /Macintosh/.test(ua) ? 'Mac' : /Windows/.test(ua) ? 'Windows PC' : 'Computer';
  return kind + (isApp() ? ', EAIR app' : ', browser');
}
const bytes = (b64) => Uint8Array.from(atob(b64.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
const current = async () => (await navigator.serviceWorker.getRegistration('/'))?.pushManager.getSubscription();
const asDevice = (sub) => { const { endpoint, keys } = sub.toJSON(); return { endpoint, p256dh: keys.p256dh, auth: keys.auth, name: deviceName() }; };

/** Once per page: the worker, and a check that this device is still on EAIR's list. */
export async function startApp() {
  if (!can()) return;
  try {
    await navigator.serviceWorker.register('/sw.js');
    const sub = await current();
    if (!sub) return;
    const known = localStorage.getItem(SAVED) === sub.endpoint;
    const r = await fetch(`/api/push${known ? '?renew=true' : ''}`, { method: 'POST', credentials: 'include', // not api(): it would leave this page
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(asDevice(sub)) });
    if (r.ok) localStorage.setItem(SAVED, sub.endpoint);
    else if (r.status === 404) await sub.unsubscribe(); // removed in EAIR: show it as off here too
    window.dispatchEvent(new Event('eair-push'));
  } catch { /* the card says whether it is on */ }
}

export function tabFromAddress() {
  const tab = new URLSearchParams(window.location.search).get('tab');
  if (!TABS.includes(tab)) return 'trade';
  window.history.replaceState(null, '', window.location.pathname + window.location.hash);
  return tab;
}

export function useTabFromNotification(setTab) {
  useEffect(() => {
    if (!('serviceWorker' in navigator)) return undefined;
    const hear = (e) => { if (TABS.includes(e.data?.tab)) setTab(e.data.tab); };
    navigator.serviceWorker.addEventListener('message', hear);
    return () => navigator.serviceWorker.removeEventListener('message', hear);
  }, [setTab]);
}

const Steps = () => (
  <ol>
    <li>In Safari, open EAIR and tap <b>Share</b>, then <b>Add to Home Screen</b>.</li>
    <li>Open EAIR from its new icon and sign in.</li>
    <li>Tap <b>Turn on notifications</b> there.</li>
  </ol>);

/** brief: only while there is something to do on this device. Otherwise with the list of all devices. */
export function PhoneNotifications({ brief = false, corner = false }) {
  const [info, setInfo] = useState(null); // { key, devices }
  const [on, setOn] = useState(null); // null: not known yet
  const [said, setSaid] = useState('');
  const [bad, setBad] = useState('');
  const [busy, run] = useBusyAction();
  const steps = isApple && !isApp(); // an iPhone takes notifications only in the Home Screen app
  const phone = isApple || /Android/.test(ua);

  const load = useCallback(async () => {
    try {
      setInfo(await api('GET', '/api/push'));
      setOn(can() && Notification.permission === 'granted' && !!(await current()));
    } catch { setInfo(null); }
  }, []);
  useEffect(() => {
    load();
    window.addEventListener('eair-push', load);
    return () => window.removeEventListener('eair-push', load);
  }, [load]);
  const act = (job) => run(async () => {
    setBad(''); setSaid('');
    try { setSaid(await job() || ''); } catch (e) { setBad(e.message || 'That did not work.'); }
    await load();
  });
  const turnOn = () => {
    const asked = Notification.requestPermission(); // first of all: an iPhone allows it only straight after a tap
    act(async () => {
      if (await asked !== 'granted') throw new Error('Notifications are blocked for EAIR. Allow them in this device\'s settings, then try again.');
      const reg = await navigator.serviceWorker.ready;
      await (await reg.pushManager.getSubscription())?.unsubscribe(); // it may belong to an older key
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(info.key) });
      try { await api('POST', '/api/push', asDevice(sub)); } catch (e) { await sub.unsubscribe(); throw e; }
      localStorage.setItem(SAVED, sub.endpoint);
      await api('POST', '/api/push/test', { endpoint: sub.endpoint });
      return 'Notifications are on. A test is on its way.';
    });
  };
  const test = () => act(async () => { await api('POST', '/api/push/test', { endpoint: (await current()).endpoint }); return 'Test sent.'; });
  const turnOff = () => act(async () => {
    const sub = await current();
    if (sub) { await api('POST', '/api/push/off', { endpoint: sub.endpoint }); await sub.unsubscribe(); }
    return 'Notifications are off on this device.';
  });

  if (!info || on === null) return null;
  if (brief && !said && !bad && (on || !phone)) return null;
  const blocked = can() && Notification.permission === 'denied';
  return (
    <div className={`rv-phone${corner ? ' corner' : ''}`}>
      <b>{on ? 'Notifications are on for this device' : steps ? 'Get alerts on this phone' : 'Notifications on this device'}</b>
      {!on && (steps ? <Steps /> : can() ? <div>{blocked ? 'They are blocked. Allow them for EAIR in this device\'s settings.' : 'Price alerts arrive here, also with EAIR closed.'}</div>
        : <div>{window.isSecureContext ? 'This browser can\'t show them. On an iPhone you need iOS 16.4 or later.' : 'They need EAIR to be opened at an https address.'}</div>)}
      {can() && !steps && <div className="rv-phone-do">
        {on ? <><button type="button" className="rv-btn" disabled={busy} onClick={test}>Send a test</button>
          <button type="button" className="rv-btn" disabled={busy} onClick={turnOff}>Turn off</button></>
          : !blocked && <button type="button" className="rv-btn pri" disabled={busy} onClick={turnOn}>{busy ? 'Working…' : 'Turn on notifications'}</button>}</div>}
      {bad && <div className="error-msg" role="alert">{bad}</div>}
      {said && <div className="rv-hint" role="status">{said}</div>}
      {!brief && info.devices.length > 0 && <div className="rv-phone-list">{info.devices.map(d => (
        <div key={d.id}><span>{d.name}<small>{d.last_error ? `Last one failed: ${d.last_error}` : `Since ${d.created_at.slice(0, 10)}`}</small></span>
          <button type="button" className="rv-btn" disabled={busy} aria-label={`Remove ${d.name}`} onClick={() => act(() => api('DELETE', `/api/push/${d.id}`).then(() => ''))}>Remove</button></div>))}</div>}
    </div>);
}
