"""
alert_rules.py — What a price alert can watch, and whether it is true now. Pure arithmetic: no network, no database.

A condition: {"src": price|ema|sma|rsi, "len": 14, "op": <OPS>, "rhs": value|ema|sma, "rlen": 20, "a": 5200, "b": None, "bars": 5}
  a (and b)   the value, or the two ends of a channel, or the size of a move
  bars        for the "moving" operators: within how many bars of the alert's interval
"""
import math
from typing import Callable, List, Optional

OPS = {
    "cross": "crossing", "cross_up": "crossing up", "cross_down": "crossing down",
    "gt": "greater than", "lt": "less than",
    "enter": "entering channel", "exit": "exiting channel", "inside": "inside channel", "outside": "outside channel",
    "up": "moving up", "down": "moving down", "up_pct": "moving up %", "down_pct": "moving down %",
}
CROSSES  = ("cross", "cross_up", "cross_down")
CHANNELS = ("enter", "exit", "inside", "outside")
MOVES    = ("up", "down", "up_pct", "down_pct")
EVENTS   = CROSSES + ("enter", "exit")           # true at a moment; the others are true for as long as they last
SOURCES  = ("price", "ema", "sma", "rsi")
TRIGGERS = {"once": "once only", "every": "every time", "bar": "once per bar", "close": "once per bar close"}
INTERVALS = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "1D": 375}
MAX_CONDITIONS = 5


class BadAlert(ValueError):
    """The text is shown to the user."""


def _number(v, what: str, low: float = 0.0, high: float = 10_000_000) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise BadAlert(f"{what} is missing.")
    if not math.isfinite(v) or not low < v < high:
        raise BadAlert(f"{what} must be above {low:g}." if not v > low else f"{what} is too large.")
    return round(v, 2)


def _whole(v, what: str, low: int, high: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise BadAlert(f"{what} is missing.")
    if not low <= n <= high:
        raise BadAlert(f"{what} must be from {low} to {high}.")
    return n


def clean_condition(c: dict) -> dict:
    src, op, rhs = c.get("src") or "price", c.get("op") or "cross", c.get("rhs") or "value"
    if src not in SOURCES or op not in OPS or rhs not in ("value", "ema", "sma"):
        raise BadAlert("That condition is not known.")
    out = {"src": src, "op": op, "rhs": "value"}
    if src != "price":
        out["len"] = _whole(c.get("len"), f"The {src.upper()} length", 2, 200)
    top = 100 if src == "rsi" else 10_000_000
    if op in MOVES:
        if src != "price":
            raise BadAlert("Moving up or down works on the price only.")
        out["a"] = _number(c.get("a"), "The move", high=1000 if op.endswith("pct") else top)
        out["bars"] = _whole(c.get("bars"), "The number of bars", 1, 375)
    elif op in CHANNELS:
        a, b = _number(c.get("a"), "The first channel value", high=top), _number(c.get("b"), "The second channel value", high=top)
        if a == b:
            raise BadAlert("The two channel values must differ.")
        out["a"], out["b"] = min(a, b), max(a, b)
    elif rhs != "value":
        if src == "rsi":
            raise BadAlert("RSI is compared with a value, not with an average of the price.")
        out["rhs"], out["rlen"] = rhs, _whole(c.get("rlen"), f"The {rhs.upper()} length", 2, 200)
        if (src, out.get("len")) == (rhs, out["rlen"]):
            raise BadAlert("Both sides of the condition are the same.")
    else:
        out["a"] = _number(c.get("a"), "The value" if src == "rsi" else "The price", high=top)
    return out


def clean_conditions(conditions) -> List[dict]:
    if not isinstance(conditions, list) or not conditions:
        raise BadAlert("Add a condition.")
    if len(conditions) > MAX_CONDITIONS:
        raise BadAlert(f"An alert can have {MAX_CONDITIONS} conditions at most.")
    return [clean_condition(c) for c in conditions]


def needs_candles(conditions: List[dict]) -> bool:
    return any(c["src"] != "price" or c["rhs"] != "value" for c in conditions)


def _money(v: float) -> str:
    return f"{v:,.2f}"


def describe_condition(c: dict, interval: str = "1m") -> str:
    left = "" if c["src"] == "price" else f"{c['src'].upper()} {c['len']} "
    op = OPS[c["op"]]
    show = _money if c["src"] != "rsi" else (lambda v: f"{v:g}")
    if c["op"] in MOVES:
        size = f"{c['a']:g}%" if c["op"].endswith("pct") else _money(c["a"])
        return f"{left}{op.replace(' %', '')} {size} in {c['bars']} × {interval}"
    if c["op"] in CHANNELS:
        return f"{left}{op} {show(c['a'])} to {show(c['b'])}"
    return f"{left}{op} " + (show(c["a"]) if c["rhs"] == "value" else f"{c['rhs'].upper()} {c['rlen']}")


def describe(symbol: str, conditions: List[dict], interval: str = "1m") -> str:
    text = f"{symbol} " + " and ".join(describe_condition(c, interval) for c in conditions)
    return text + (f" ({interval})" if needs_candles(conditions) else "")


def scale(conditions: List[dict], f: float) -> List[dict]:
    """After a split or bonus: every rupee value moves with the price. RSI and percentages don't."""
    out = []
    for c in conditions:
        c = dict(c)
        if c["src"] != "rsi" and c["rhs"] == "value" and not c["op"].endswith("pct"):
            for k in ("a", "b"):
                if c.get(k) is not None:
                    c[k] = max(0.01, round(c[k] * f, 2))
        out.append(c)
    return out


# ── Averages and RSI: finished bars are summed up once, the running bar is added at each look ─────────────────────

def ema_live(closes: List[float], n: int, price: float) -> Optional[float]:
    if len(closes) < n:
        return None
    v, k = sum(closes[:n]) / n, 2 / (n + 1)
    for c in closes[n:]:
        v += k * (c - v)
    return v + k * (price - v)


def sma_live(closes: List[float], n: int, price: float) -> Optional[float]:
    if len(closes) < n:
        return None
    return (sum(closes[-(n - 1):]) + price) / n


def rsi_live(closes: List[float], n: int, price: float) -> Optional[float]:
    """Wilder's RSI, as on the charts."""
    if len(closes) < n:
        return None
    xs = list(closes) + [price]
    moves = [b - a for a, b in zip(xs, xs[1:])]
    up, down = sum(max(m, 0) for m in moves[:n]) / n, sum(max(-m, 0) for m in moves[:n]) / n
    for m in moves[n:]:
        up, down = (up * (n - 1) + max(m, 0)) / n, (down * (n - 1) + max(-m, 0)) / n
    return 50.0 if up == down == 0 else 100.0 if down == 0 else 100 - 100 / (1 + up / down)


LIVE = {"ema": ema_live, "sma": sma_live, "rsi": rsi_live}


# ── Is it true now? ─────────────────────────────────────────────────────────────────────────────────────────────

class Look:
    """One look at a price. high and low hold what happened since the last look (at least the price itself)."""

    def __init__(self, price: float, high: float = None, low: float = None, closes: Optional[List[float]] = None,
                 window: Callable[[int], Optional[tuple]] = lambda bars: None):
        self.price, self.closes, self.window = price, closes, window
        self.high, self.low = max(price, high or price), min(price, low or price)

    def value(self, kind: str, n: int = 0) -> Optional[float]:
        if kind == "price":
            return self.price
        return None if self.closes is None else LIVE[kind](self.closes, n, self.price)


def _side(x: float) -> int:
    return (x > 0) - (x < 0)


def check(c: dict, side: Optional[int], look: Look) -> tuple:
    """(true, side to remember); (None, side) when it can't be known yet. side: below -1, above 1; in a channel 0."""
    op = c["op"]
    if op in MOVES:
        w = look.window(c["bars"])
        if not w:
            return None, side
        low, high = min(w[0], look.price), max(w[1], look.price)
        if op == "up":
            return round(look.price - low, 4) >= c["a"], side
        if op == "down":
            return round(high - look.price, 4) >= c["a"], side
        if op == "up_pct":
            return low > 0 and (look.price / low - 1) * 100 >= c["a"], side
        return high > 0 and (1 - look.price / high) * 100 >= c["a"], side

    x = look.value(c["src"], c.get("len", 0))
    if x is None:
        return None, side
    high, low = (look.high, look.low) if c["src"] == "price" else (x, x)

    if op in CHANNELS:
        a, b = c["a"], c["b"]
        now = -1 if x < a else 1 if x > b else 0
        if op == "inside":
            return a < x < b, now
        if op == "outside":
            return high > b or low < a, now
        if side is None:
            return False, now
        if op == "enter":
            return (side == -1 and high >= a) or (side == 1 and low <= b), now
        return (side == 0 and (high > b or low < a)) or side * now == -1, now

    level = c["a"] if c["rhs"] == "value" else look.value(c["rhs"], c["rlen"])
    if level is None:
        return None, side
    if c["rhs"] != "value":
        high = low = x               # the average moves with the price: only this moment can be compared
    if op == "gt":
        return high > level, side
    if op == "lt":
        return low < level, side
    now = _side(round(x - level, 6))
    if side is None or side == 0:
        return False, now or None    # set exactly at the price: wait until it has left the level
    up   = (side == -1 and high >= level) or (side == 1 and low < level <= x)
    down = (side == 1 and low <= level) or (side == -1 and high > level >= x)
    hit = {"cross": up or down, "cross_up": up, "cross_down": down}[op]
    return hit, now or -side         # exactly on the level counts as reached


def first_side(c: dict, look: Look) -> Optional[int]:
    """Where it stands when the alert is set."""
    if c["op"] in EVENTS:
        return check(c, None, look)[1]
    return None
