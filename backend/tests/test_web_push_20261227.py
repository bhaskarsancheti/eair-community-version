"""Phone notifications: readable by the device only, sent to known services only, never holding up an alert."""
import asyncio
import json
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

import db_alerts
import telegram_alerts
import web_push as p
from db_base import get_db
from db_models import PushDevice
from loops import price_alerts as w
from tests.test_price_alerts_20261227 import market  # noqa: F401  (fixture)

APPLE = "https://web.push.apple.com/QKx"
HOST = {"origin": "https://testserver", "host": "testserver"}


class Phone:
    def __init__(self, endpoint=APPLE):
        self.key, self.auth, self.endpoint = ec.generate_private_key(ec.SECP256R1()), b"0123456789abcdef", endpoint
        self.pub = p._point(self.key.public_key())

    def body(self, **more):
        return {"endpoint": self.endpoint, "p256dh": p.b64(self.pub), "auth": p.b64(self.auth), "name": "iPhone", **more}

    def read(self, data):
        salt, theirs, sealed = data[:16], data[21:86], data[86:]
        shared = self.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs))
        secret = p._hkdf(self.auth, shared, b"WebPush: info\0" + self.pub + theirs, 32)
        plain = AESGCM(p._hkdf(salt, secret, b"Content-Encoding: aes128gcm\0", 16)).decrypt(
            p._hkdf(salt, secret, b"Content-Encoding: nonce\0", 12), sealed, None)
        assert plain[-1:] == b"\x02"
        return json.loads(plain[:-1])


@pytest.fixture
def service(monkeypatch):
    """The notification service: answers with box['codes'] in turn, then 201."""
    box = {"codes": [], "got": []}
    real = httpx.AsyncClient

    def answer(request):
        box["got"].append(request)
        code = box["codes"].pop(0) if box["codes"] else 201
        if code == 0:
            raise httpx.ConnectError("down")
        return httpx.Response(code)
    monkeypatch.setattr(p.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(answer), **k))
    monkeypatch.setattr(p, "RETRY_AFTER", (0, 0))
    with get_db() as db:
        db.query(PushDevice).delete()
    yield box
    with get_db() as db:
        db.query(PushDevice).delete()


def test_the_example_of_the_standard():
    """RFC 8291, section 5."""
    num = int.from_bytes(p.unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big")
    got = p.encrypt(b"When I grow up, I want to be a watermelon",
                    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                    "BTBZMqHH6r4Tts7J_aSIgg", ec.derive_private_key(num, ec.SECP256R1()), p.unb64("DGv6ra1nlYgDCS1FRnbzlw"))
    assert p.b64(got) == ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6Tlz"
                          "AC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")


def test_what_the_phone_gets(service):
    phone = Phone()
    p.save_device(phone.endpoint, p.b64(phone.pub), p.b64(phone.auth), "iPhone", "https://eair.example")
    assert asyncio.run(p.send("TRENT", "TRENT crossing 3,248.30", "alert-1")) == [""]
    r = service["got"][0]
    n = phone.read(r.content)
    assert n["web_push"] == 8030
    assert n["notification"]["title"] == "TRENT" and n["notification"]["navigate"] == "https://eair.example/?tab=alerts"
    assert b"TRENT" not in r.content
    assert r.headers["urgency"] == "high" and 0 < int(r.headers["ttl"]) <= p.KEEP_FOR_S and r.headers["content-encoding"] == "aes128gcm"
    token, key = r.headers["authorization"][len("vapid t="):].split(", k=")
    assert key == p.public_key()
    said = jwt.decode(token, ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p.unb64(key)), algorithms=["ES256"],
                      audience="https://web.push.apple.com")
    assert said["sub"] == "https://eair.example"
    assert p.list_devices()[0]["last_ok_at"]


def test_a_long_message_still_fits(service):
    phone = Phone()
    p.save_device(phone.endpoint, p.b64(phone.pub), p.b64(phone.auth), "iPhone", "https://eair.example")
    asyncio.run(p.send("₹" * 500, "₹" * 5000, "x"))
    assert len(service["got"][0].content) < 4096


@pytest.mark.parametrize("codes, calls, left, error", [
    ([503, 0], 3, 1, False), ([429], 2, 1, False), ([0, 0, 0], 3, 1, True), ([403], 1, 1, True), ([410], 1, 0, True), ([404], 1, 0, True)])
def test_retries_and_devices_that_are_gone(service, codes, calls, left, error):
    phone = Phone()
    p.save_device(phone.endpoint, p.b64(phone.pub), p.b64(phone.auth), "iPhone", "https://eair.example")
    service["codes"] = codes
    assert bool(asyncio.run(p.send("a", "b", "c"))[0]) is error
    assert len(service["got"]) == calls
    assert len(p.list_devices()) == left


@pytest.mark.parametrize("endpoint", [
    "http://web.push.apple.com/x", "https://127.0.0.1/x", "https://web.push.apple.com.evil.com/x", "https://evilpush.apple.com/x",
    "https://web.push.apple.com:8000/x", "https://user@web.push.apple.com/x", "https://evil.com/?web.push.apple.com", "file:///etc/passwd",
    "https://evil.com\\@web.push.apple.com/", "https://[::1/x", "https://web.push.apple.com:x/"])
def test_no_other_address_is_ever_called(endpoint):
    with pytest.raises(p.BadDevice):
        p.check_device(endpoint, p.b64(Phone().pub), p.b64(b"0" * 16))


@pytest.mark.parametrize("p256dh, auth", [("", ""), ("AAAA", p.b64(b"0" * 16)), (p.b64(b"\x04" + b"1" * 64), p.b64(b"0" * 16)), ("é", "é")])
def test_bad_keys(p256dh, auth):
    with pytest.raises(p.BadDevice):
        p.check_device(APPLE, p256dh, auth)


def test_only_someone_signed_in():
    import main
    from config import settings
    old = settings.TERMINAL_PASSWORD
    object.__setattr__(settings, "TERMINAL_PASSWORD", "x" * 20)
    try:
        c = TestClient(main.app, base_url="https://testserver", follow_redirects=False)
        for method, path in (("GET", "/api/push"), ("POST", "/api/push"), ("POST", "/api/push/test"), ("POST", "/api/push/off"), ("DELETE", "/api/push/1")):
            assert c.request(method, path).status_code == 401, path
        assert c.get("/sw.js").status_code == c.get("/static/manifest.json").status_code == 200
    finally:
        object.__setattr__(settings, "TERMINAL_PASSWORD", old)


def test_routes(service):
    from routers import push
    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(push.router)
    c = TestClient(app, base_url="https://testserver")
    phone = Phone()
    assert c.post("/api/push?renew=true", json=phone.body(), headers=HOST).status_code == 404
    r = c.post("/api/push", json=phone.body(), headers=HOST)
    assert r.status_code == 200 and "endpoint" not in r.json() and "auth" not in r.json()
    assert c.post("/api/push", json=phone.body(name="Renewed"), headers=HOST).json()["id"] == r.json()["id"]
    assert c.post("/api/push?renew=true", json=phone.body(), headers=HOST).status_code == 200
    assert c.post("/api/push", json=phone.body(), headers={**HOST, "origin": "https://evil.com"}).status_code == 400
    assert c.post("/api/push", json=phone.body(), headers={**HOST, "origin": "http://testserver"}).status_code == 400
    assert c.post("/api/push/test", json={"endpoint": APPLE}).status_code == 200 and len(service["got"]) == 1
    assert c.post("/api/push/test", json={"endpoint": "https://evil.com"}).status_code == 404 and len(service["got"]) == 1
    got = c.get("/api/push").json()
    assert len(got["devices"]) == 1 and set(got["devices"][0]) == set(p.SHOWN) and len(p.unb64(got["key"])) == 65
    assert c.post("/api/push/off", json={"endpoint": APPLE}).status_code == 200 and not p.has_devices()
    assert c.delete("/api/push/999").status_code == 404
    for i in range(p.MAX_DEVICES):
        assert c.post("/api/push", json=Phone(f"{APPLE}{i}").body(), headers=HOST).status_code == 200
    assert c.post("/api/push", json=phone.body(), headers=HOST).status_code == 400


def test_the_private_key_is_encrypted_and_stays_the_same():
    from db_models import PushKey
    key = p.public_key()
    with get_db() as db:
        assert "PRIVATE" not in db.get(PushKey, 1).private_enc
    assert p.public_key() == key


def _ring(market, notify):
    db_alerts.create_price_alert("NSE", "TRENT", conditions=[{"src": "price", "op": "cross", "rhs": "value", "a": 100.0}], trigger="once",
                                 interval="1m", notify=notify, state={"side": [-1]}, direction="ABOVE")

    async def go():
        market["quotes"] = {"NSE:TRENT": {"last_price": 101, "high": 101, "low": 99, "close": 0}}
        n = await w.check_once()
        for _ in range(3):
            await asyncio.gather(*list(w._tasks), *list(p._tasks))
        return n
    assert asyncio.run(go()) == 1


@pytest.mark.parametrize("telegram_ok", [True, False])
def test_an_alert_reaches_phone_and_telegram(market, service, telegram_ok):  # noqa: F811
    phone = Phone()
    p.save_device(phone.endpoint, p.b64(phone.pub), p.b64(phone.auth), "iPhone", "https://eair.example")
    market["ok"] = telegram_ok
    _ring(market, {"telegram": True, "popup": True, "sound": True})                 # as set before 1.4.0: the phone is included
    assert len(market["sent"]) == 1 and len(service["got"]) == 1
    n = phone.read(service["got"][0].content)["notification"]
    assert n["title"] == "TRENT" and "₹101.00" in n["body"]


def test_phone_not_wanted_and_phone_broken(market, service):  # noqa: F811
    phone = Phone()
    p.save_device(phone.endpoint, p.b64(phone.pub), p.b64(phone.auth), "iPhone", "https://eair.example")
    _ring(market, {"telegram": True, "phone": False, "popup": True, "sound": True})
    assert len(market["sent"]) == 1 and not service["got"]
    service["codes"] = [0, 0, 0]
    _ring(market, {"telegram": True, "phone": True, "popup": True, "sound": True})
    assert len(market["sent"]) == 2 and len(service["got"]) == 3


def test_app_files_are_public_and_no_order_code():
    import main
    c = TestClient(main.app, base_url="https://testserver", follow_redirects=False)
    r = c.get("/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    m = c.get("/static/manifest.json").json()
    assert m["display"] == "standalone" and m["start_url"] == "/"
    for i in m["icons"]:
        assert c.get(i["src"]).status_code == 200
    assert c.get("/static/apple-touch-icon.png").status_code == 200 and "manifest.json" in c.get("/login").text
    root = Path(p.__file__).parent
    for f in ("web_push.py", "routers/push.py"):
        assert "place_order" not in (root / f).read_text() and "order" not in (root / f).read_text().replace("order_by", "")
