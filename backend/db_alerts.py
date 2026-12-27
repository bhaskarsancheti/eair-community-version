"""
db_alerts.py — Price alerts ("tell me when it gets there"). Never linked to a trade or an order.
"""
import json
from typing import List, Optional

from alert_rules import describe
from db_base import get_db
from db_models import AlertRing, PriceAlert
from utils import ist_now

NOTIFY = {"telegram": True, "phone": True, "popup": True, "sound": True}
_JSON  = ("conditions", "notify", "state", "refs")
FIELDS = ("id", "exchange", "tradingsymbol", "price", "status", "created_at", "fired_at", "fired_price", "seen_high",
          "seen_low", "trigger", "interval", "expires_at", "name", "message", "contract_expiry", "instrument_id",
          "fired_count", "ended_at", "ended_why")
RING_FIELDS = ("id", "alert_id", "exchange", "tradingsymbol", "title", "text", "price", "at", "popup", "sound", "notified")


def now_ist() -> str:
    """Indian time without a zone, whatever the server's clock is set to."""
    return ist_now().replace(tzinfo=None).isoformat(timespec="milliseconds")


def _row(a) -> dict:
    d = {f: getattr(a, f) for f in FIELDS}
    for f in _JSON:
        raw = getattr(a, f)
        d[f] = json.loads(raw) if raw else None
    if not d["conditions"]:                                   # set before 1.3.0
        d["conditions"] = [{"src": "price", "op": "cross", "rhs": "value", "a": a.price}]
        d["state"] = d["state"] or {"side": [{"ABOVE": -1, "BELOW": 1}.get(a.direction)]}
    d["trigger"], d["interval"] = d["trigger"] or "once", d["interval"] or "1m"
    d["notify"] = {**NOTIFY, **(d["notify"] or {})}
    d["state"] = d["state"] or {"side": [None] * len(d["conditions"])}
    d["fired_count"] = d["fired_count"] or (1 if a.status == "FIRED" else 0)
    d["text"] = describe(d["tradingsymbol"], d["conditions"], d["interval"])
    return d


def _pack(fields: dict) -> dict:
    out = {k: (json.dumps(v) if k in _JSON and v is not None else v) for k, v in fields.items()}
    if fields.get("conditions"):
        out["price"] = next((c["a"] for c in fields["conditions"] if c.get("a") is not None), 0.0)
    return out


def create_price_alert(exchange: str, tradingsymbol: str, **fields) -> tuple:
    """Returns (alert, created). The same alert twice gives back the one that is already waiting."""
    with get_db() as db:
        for old in db.query(PriceAlert).filter(PriceAlert.status == "ACTIVE", PriceAlert.exchange == exchange,
                                               PriceAlert.tradingsymbol == tradingsymbol).all():
            o = _row(old)
            if all(o[k] == fields.get(k) for k in ("conditions", "trigger", "interval", "expires_at", "name", "message", "notify")):
                return o, False
        a = PriceAlert(exchange=exchange, tradingsymbol=tradingsymbol, status="ACTIVE", created_at=now_ist(),
                       notified=0, fired_count=0, **_pack(fields))
        db.add(a)
        db.flush()
        return _row(a), True


def get_price_alert(alert_id: int) -> Optional[dict]:
    with get_db() as db:
        a = db.get(PriceAlert, alert_id)
        return _row(a) if a else None


def list_price_alerts(*status: str, limit: int = 1000) -> List[dict]:
    with get_db() as db:
        q = db.query(PriceAlert)
        if status:
            q = q.filter(PriceAlert.status.in_(status))
        return [_row(a) for a in q.order_by(PriceAlert.id.desc()).limit(limit).all()]


def count_waiting_price_alerts() -> int:
    with get_db() as db:
        return db.query(PriceAlert).filter(PriceAlert.status.in_(("ACTIVE", "PAUSED"))).count()


def update_price_alert(alert_id: int, seen: Optional[dict] = None, **fields) -> bool:
    """seen: the alert as it was read, so that a late look can't undo an edit, a pause or a delete made since."""
    with get_db() as db:
        q = db.query(PriceAlert).filter(PriceAlert.id == alert_id)
        if seen:
            q = q.filter(PriceAlert.status == seen["status"], PriceAlert.created_at == seen["created_at"])
        return q.update(_pack(fields)) == 1


def ring_price_alert(alert: dict, price: float, title: str, text: str, state: dict) -> Optional[dict]:
    """Writes down one ring; "once only" also ends the alert. None if it was deleted, paused, edited or ended meanwhile."""
    at, once, n = now_ist(), alert["trigger"] == "once", alert["notify"]
    with get_db() as db:
        done = db.query(PriceAlert).filter(
            PriceAlert.id == alert["id"], PriceAlert.status == "ACTIVE",
            PriceAlert.created_at == alert["created_at"]).update(
            {"status": "FIRED" if once else "ACTIVE", "fired_at": at, "fired_price": price, "state": json.dumps(state),
             "fired_count": alert["fired_count"] + 1, "ended_at": at if once else None, "ended_why": "rang" if once else None})
        if not done:
            return None
        r = AlertRing(alert_id=alert["id"], exchange=alert["exchange"], tradingsymbol=alert["tradingsymbol"], title=title,
                      text=text, price=price, at=at, popup=int(n["popup"]), sound=int(n["sound"]),
                      notified=0 if n["telegram"] else 2)
        db.add(r)
        db.flush()
        return {f: getattr(r, f) for f in RING_FIELDS}


def list_rings(after: int = 0, since: str = "", unsent: bool = False, limit: int = 50) -> List[dict]:
    """Newest first."""
    with get_db() as db:
        q = db.query(AlertRing).filter(AlertRing.id > after, AlertRing.at >= since)
        if unsent:
            q = q.filter(AlertRing.notified == 0)
        return [{f: getattr(r, f) for f in RING_FIELDS} for r in q.order_by(AlertRing.id.desc()).limit(limit).all()]


def ring_sent(ring_id: int) -> None:
    with get_db() as db:
        db.query(AlertRing).filter(AlertRing.id == ring_id).update({"notified": 1})


def delete_price_alert(alert_id: int) -> bool:
    with get_db() as db:
        return db.query(PriceAlert).filter(PriceAlert.id == alert_id).delete() == 1


def purge_old_alerts(before: str) -> None:
    """Ended alerts and rings from before that time."""
    with get_db() as db:
        db.query(PriceAlert).filter(PriceAlert.status.in_(("FIRED", "EXPIRED")),
                                    PriceAlert.ended_at.isnot(None), PriceAlert.ended_at < before).delete()
        db.query(PriceAlert).filter(PriceAlert.status == "FIRED", PriceAlert.ended_at.is_(None),
                                    PriceAlert.fired_at < before).delete()
        db.query(AlertRing).filter(AlertRing.at < before).delete()
