"""
routers/push.py — Notifications on a phone or browser. Only someone signed in to EAIR can add, test or remove a device.

Routes:
    GET    /api/push            this server's public key and the devices that get notifications
    POST   /api/push            adds or renews this device
    POST   /api/push/test       a test notification to this device
    POST   /api/push/off        turns it off for this device
    DELETE /api/push/{id}       removes any device
    GET    /sw.js               the script that shows a notification (public: it holds nothing private)
"""
import asyncio
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import web_push
from routers.system import STATIC_DIR

router = APIRouter()


class Device(BaseModel):
    endpoint: str
    p256dh:   str = Field(max_length=200)
    auth:     str = Field(max_length=100)
    name:     str = Field("This device", max_length=40)


class Address(BaseModel):
    endpoint: str


def _origin(request: Request) -> str:
    """This server's address as the device opened it: a tap on a notification goes back there."""
    origin = request.headers.get("origin", "")
    u = urlsplit(origin)
    if u.netloc != request.headers.get("host", "") or not (u.scheme == "https" or u.hostname in ("localhost", "127.0.0.1")):
        raise HTTPException(400, "Open EAIR at its https address to turn on notifications.")
    return f"{u.scheme}://{u.netloc}"


@router.get("/sw.js", include_in_schema=False)
async def worker():
    return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/api/push")
async def get_push():
    return {"key": await asyncio.to_thread(web_push.public_key), "devices": await asyncio.to_thread(web_push.list_devices)}


@router.post("/api/push")
async def add_device(d: Device, request: Request, renew: bool = False):
    origin = _origin(request)
    try:
        saved = await asyncio.to_thread(web_push.save_device, d.endpoint, d.p256dh, d.auth, d.name.strip() or "This device", origin, renew)
    except web_push.BadDevice as e:
        raise HTTPException(400, str(e))
    if not saved:
        raise HTTPException(404, "This device was removed from the list.")
    return saved


@router.post("/api/push/test")
async def test_device(a: Address):
    answers = await web_push.send("EAIR", "Test: price alerts will look like this.", f"test-{int(time.time())}", only=a.endpoint, retry=False)
    if not answers:
        raise HTTPException(404, "This device is not on the list. Turn notifications on again.")
    if answers[0]:
        raise HTTPException(502, f"The notification was not taken: {answers[0]}")
    return {"status": "sent"}


@router.post("/api/push/off")
async def turn_off(a: Address):
    return {"status": "removed" if await asyncio.to_thread(web_push.remove_device, 0, a.endpoint) else "not on the list"}


@router.delete("/api/push/{device_id}")
async def delete_device(device_id: int):
    if not await asyncio.to_thread(web_push.remove_device, device_id):
        raise HTTPException(404, "That device is already gone.")
    return {"status": "removed"}
