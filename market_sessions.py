"""Refresh clocks for bars and regular-session snapshots (not entry rules)."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from bvb_cache import trading_day
from swing_model import _US_CLOSED


def clock(symbol, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if symbol.endswith(".RO") or symbol == "TVBETETF":
        zone, start, end = "Europe/Bucharest", time(10), time(18, 15)
        is_session = trading_day
    elif symbol.endswith((".PA", ".FR", ".DE", ".AS", ".MI", ".MC", ".L")):
        zone, start, end = "Europe/Berlin", time(9), time(17, 45)
        is_session = lambda d: d.weekday() < 5
    else:
        zone, start, end = "America/New_York", time(9, 30), time(16, 15)
        is_session = lambda d: d.weekday() < 5 and d.strftime("%m-%d") not in _US_CLOSED.get(d.year, ())
    local = now.astimezone(ZoneInfo(zone))
    day = local.date()
    active = is_session(day) and start <= local.time() < end
    if local.time() < end:
        day -= timedelta(days=1)
    while not is_session(day):
        day -= timedelta(days=1)
    close = datetime.combine(day, end, local.tzinfo)
    opening = datetime.combine(local.date(), start, local.tzinfo)
    return local, close, opening if active else None


def stamp(raw):
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def quote_current(observed, timing, hours=1):
    local, close, opening = timing
    at = stamp(observed)
    if not at or at > local:
        return False
    if opening:
        return at >= opening and local - at < timedelta(hours=min(1, hours))
    return at >= close


def history_current(item, timing):
    bars = (item or {}).get("bars") or []
    if not bars:
        return False
    local, close, _ = timing
    at = stamp(item.get("history_fetched_at") or item.get("fetched_at"))
    day = str(bars[-1].get("date", ""))[:10]
    if not at or not close <= at <= local:
        return False
    expected = close.date().isoformat()
    return day == expected or (day == local.date().isoformat() and len(bars) > 1
                                and str(bars[-2].get("date", ""))[:10] == expected)
