"""
db_alerts.py — Price alerts ("tell me when it gets there"). Never linked to a trade or an order.
"""
from typing import List, Optional

from db_base import get_db, _now
from db_models import PriceAlert

FIELDS = ("id", "exchange", "tradingsymbol", "price", "direction", "status",
          "created_at", "fired_at", "fired_price", "notified", "seen_high", "seen_low")


def _row(a) -> dict:
    return {f: getattr(a, f) for f in FIELDS}


def create_price_alert(exchange: str, tradingsymbol: str, price: float, direction: Optional[str] = None,
                       seen_high: Optional[float] = None, seen_low: Optional[float] = None) -> tuple:
    """Returns (alert, created). The same level twice gives back the alert that is already waiting."""
    with get_db() as db:
        old = db.query(PriceAlert).filter(
            PriceAlert.status == "ACTIVE", PriceAlert.exchange == exchange,
            PriceAlert.tradingsymbol == tradingsymbol, PriceAlert.price == price).first()
        if old:
            return _row(old), False
        a = PriceAlert(exchange=exchange, tradingsymbol=tradingsymbol, price=price, direction=direction,
                       status="ACTIVE", created_at=_now(), notified=0, seen_high=seen_high, seen_low=seen_low)
        db.add(a)
        db.flush()
        return _row(a), True


def list_price_alerts(status: Optional[str] = None, limit: int = 500) -> List[dict]:
    with get_db() as db:
        q = db.query(PriceAlert)
        if status:
            q = q.filter(PriceAlert.status == status)
        return [_row(a) for a in q.order_by(PriceAlert.id.desc()).limit(limit).all()]


def count_active_price_alerts() -> int:
    with get_db() as db:
        return db.query(PriceAlert).filter(PriceAlert.status == "ACTIVE").count()


def update_price_alert(alert_id: int, **fields) -> None:
    with get_db() as db:
        db.query(PriceAlert).filter(PriceAlert.id == alert_id).update(fields)


def fire_price_alert(alert_id: int, price: float) -> bool:
    """ACTIVE -> FIRED, once. False if it was deleted or already fired."""
    with get_db() as db:
        return db.query(PriceAlert).filter(PriceAlert.id == alert_id, PriceAlert.status == "ACTIVE").update(
            {"status": "FIRED", "fired_at": _now(), "fired_price": price}) == 1


def delete_price_alert(alert_id: int) -> bool:
    with get_db() as db:
        return db.query(PriceAlert).filter(PriceAlert.id == alert_id).delete() == 1
