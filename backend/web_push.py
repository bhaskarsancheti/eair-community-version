"""
web_push.py — Notifications to EAIR on a phone's Home Screen (or any browser that allows them).

Standard Web Push, no third party: the text is encrypted here for one device (RFC 8291) and handed to that device's own
notification service, which for an iPhone is Apple's. It can't be read on the way. No Apple developer account is needed.
"""
import asyncio
import base64
import json
import logging
import os
import threading
import time
from typing import List, Optional
from urllib.parse import urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

import crypto
from db_base import get_db
from db_models import PushDevice, PushKey
from utils import ist_now

logger = logging.getLogger("web_push")

# The only places a message may go: a stored address can't make this server call anything else.
SERVICES    = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")
MAX_DEVICES = 10
KEEP_FOR_S  = 6 * 3600                  # a phone that is off gets it if it comes back within this time
RETRY_AFTER = (2, 5, 15, 60, 180)       # seconds
JWT_FOR_S   = 12 * 3600                 # Apple refuses more than 24 hours, and renewing more than once an hour
MAX_BODY    = 700                       # characters; a message must stay under 4 KB

_key_lock = threading.Lock()
_jwts: dict = {}                        # (service, contact) -> (header, time it was made)
_tasks: set = set()


class BadDevice(ValueError):
    """The text is shown to the user."""


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _point(key) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


# ── This server's own key pair: devices accept messages signed with it only ──────────────────────────────────────

def _private_key():
    with _key_lock, get_db() as db:
        row = db.get(PushKey, 1)
        if row:
            return serialization.load_pem_private_key(crypto.decrypt(row.private_enc).encode(), password=None)
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        db.add(PushKey(id=1, private_enc=crypto.encrypt(pem.decode())))
        return key


def public_key() -> str:
    return b64(_point(_private_key().public_key()))


def _authorization(endpoint: str, contact: str) -> str:
    u = urlsplit(endpoint)
    aud, now = f"{u.scheme}://{u.netloc}", time.time()
    old = _jwts.get((aud, contact))
    if old and now - old[1] < JWT_FOR_S / 2:
        return old[0]
    key = _private_key()
    token = jwt.encode({"aud": aud, "exp": int(now) + JWT_FOR_S, "sub": contact}, key, algorithm="ES256")
    header = f"vapid t={token}, k={b64(_point(key.public_key()))}"
    _jwts[(aud, contact)] = (header, now)
    return header


# ── Encryption for one device (RFC 8291, aes128gcm) ───────────────────────────────────────────────────────────────

def _hkdf(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)


def encrypt(plain: bytes, p256dh: str, auth: str, _key=None, _salt: Optional[bytes] = None) -> bytes:
    """_key and _salt are fixed only in the test with the standard's own example."""
    theirs = unb64(p256dh)
    key, salt = _key or ec.generate_private_key(ec.SECP256R1()), _salt or os.urandom(16)
    ours = _point(key.public_key())
    shared = key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs))
    secret = _hkdf(unb64(auth), shared, b"WebPush: info\0" + theirs + ours, 32)
    aes, nonce = _hkdf(salt, secret, b"Content-Encoding: aes128gcm\0", 16), _hkdf(salt, secret, b"Content-Encoding: nonce\0", 12)
    return salt + (4096).to_bytes(4, "big") + bytes([len(ours)]) + ours + AESGCM(aes).encrypt(nonce, plain + b"\x02", None)


# ── Devices ───────────────────────────────────────────────────────────────────────────────────────────────────────

SHOWN = ("id", "name", "created_at", "last_ok_at", "last_error")


def _now() -> str:
    return ist_now().replace(tzinfo=None).isoformat(timespec="seconds")


def check_device(endpoint: str, p256dh: str, auth: str) -> None:
    try:
        u = urlsplit(endpoint)
        host, port = u.hostname or "", u.port
    except ValueError:
        raise BadDevice("That notification address can't be used.")
    if u.scheme != "https" or port not in (None, 443) or u.username or len(endpoint) > 2000 \
            or not any(host == s or host.endswith("." + s) for s in SERVICES):
        raise BadDevice("EAIR can send to the notification services of Apple, Google, Mozilla and Microsoft only.")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(p256dh))
        ok = len(unb64(auth)) == 16
    except ValueError:                                      # also what base64 raises
        ok = False
    if not ok:
        raise BadDevice("The notification keys of this device can't be read. Turn notifications on again.")


def save_device(endpoint: str, p256dh: str, auth: str, name: str, origin: str, renew: bool = False) -> Optional[dict]:
    """Adds this device. renew: only if it is still on the list, otherwise None."""
    check_device(endpoint, p256dh, auth)
    with get_db() as db:
        d = db.query(PushDevice).filter(PushDevice.endpoint == endpoint).first()
        if not d:
            if renew:
                return None
            if db.query(PushDevice).count() >= MAX_DEVICES:
                raise BadDevice(f"{MAX_DEVICES} devices already get notifications. Remove one first.")
            d = PushDevice(endpoint=endpoint, created_at=_now())
            db.add(d)
        d.p256dh, d.auth, d.name, d.origin = p256dh, auth, name, origin
        db.flush()
        return {f: getattr(d, f) for f in SHOWN}


def list_devices(full: bool = False) -> List[dict]:
    with get_db() as db:
        return [{f: getattr(d, f) for f in (*SHOWN, *(("endpoint", "p256dh", "auth", "origin") if full else ()))}
                for d in db.query(PushDevice).order_by(PushDevice.id).all()]


def remove_device(device_id: int = 0, endpoint: str = "") -> bool:
    with get_db() as db:
        return db.query(PushDevice).filter(PushDevice.endpoint == endpoint if endpoint else PushDevice.id == device_id).delete() > 0


def has_devices() -> bool:
    with get_db() as db:
        return db.query(PushDevice.id).first() is not None


def _note(device_id: int, error: Optional[str]) -> None:
    with get_db() as db:
        db.query(PushDevice).filter(PushDevice.id == device_id).update(
            {"last_error": error, **({} if error else {"last_ok_at": _now()})})


# ── Sending ───────────────────────────────────────────────────────────────────────────────────────────────────────

def message(title: str, body: str, url: str, tag: str) -> bytes:
    """Apple's declarative form, which an iPhone shows even without our script. Other browsers get the same text through sw.js."""
    return json.dumps({"web_push": 8030, "notification": {
        "title": title[:120], "body": body if len(body) <= MAX_BODY else body[:MAX_BODY - 1] + "…",
        "navigate": url, "tag": tag, "lang": "en", "silent": False}}, ensure_ascii=False).encode()


async def _send(device: dict, title: str, body: str, tag: str, retry: bool = True) -> str:
    """'' once the notification service has taken it, otherwise what went wrong. Never raises."""
    why = ""
    started = time.monotonic()
    for wait in (0, *(RETRY_AFTER if retry else ())):
        await asyncio.sleep(wait)
        try:
            data = encrypt(message(title, body, device["origin"] + "/?tab=alerts", tag), device["p256dh"], device["auth"])
            headers = {"Authorization": await asyncio.to_thread(_authorization, device["endpoint"], device["origin"]),
                       "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                       "TTL": str(int(KEEP_FOR_S - (time.monotonic() - started))), "Urgency": "high"}
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
                r = await client.post(device["endpoint"], content=data, headers=headers)
        except Exception as e:
            why = f"no connection ({type(e).__name__})"
            continue
        if 200 <= r.status_code < 300:
            await asyncio.to_thread(_note, device["id"], None)
            return ""
        why = f"refused ({r.status_code} {r.text[:80]})".strip()
        if r.status_code in (404, 410):                     # notifications were turned off, or the app was removed
            await asyncio.to_thread(remove_device, 0, device["endpoint"])
            logger.info(f"Notifications: {device['name']} no longer takes them, removed")
            return "this device no longer takes notifications"
        if r.status_code < 500 and r.status_code != 429:    # the same message would be refused again
            break
    logger.error(f"Notification to {device['name']} failed: {why}")
    await asyncio.to_thread(_note, device["id"], why)
    return why


async def send(title: str, body: str, tag: str, only: str = "", retry: bool = True) -> List[str]:
    """To every device, or to the one with this address. One answer for each: '' or what went wrong."""
    devices = [d for d in await asyncio.to_thread(list_devices, True) if not only or d["endpoint"] == only]
    return list(await asyncio.gather(*(_send(d, title, body, tag, retry) for d in devices)))


def send_soon(title: str, body: str, tag: str) -> None:
    """Without waiting, so that a slow phone never holds up the price watch."""
    async def go():
        try:
            await send(title, body, tag)
        except Exception as e:
            logger.error(f"Notifications failed: {e}")
    t = asyncio.create_task(go())
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
