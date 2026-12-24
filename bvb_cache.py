"""BVB refresh policy only. Never extends eligibility for a BUY signal."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

BUCHAREST = ZoneInfo("Europe/Bucharest")
OPEN = time(10)
# Match _completed_sessions, allowing 15 minutes after the 18:00 close.
SETTLED = time(18, 15)

# https://bvb.ro/TradingAndStatistics/TradingSessionSchedule
# Outside the published years only weekends are excluded.
HOLIDAYS = {
    2026: {"01-01", "01-02", "01-06", "01-07", "04-10", "04-13", "05-01",
           "06-01", "11-30", "12-01", "12-24", "12-25", "12-31"},
    2027: {"01-01", "01-02", "01-06", "01-07", "04-30", "05-03", "06-01",
           "06-21", "11-30", "12-01"},
}


def trading_day(day):
    return day.weekday() < 5 and day.isoformat()[5:] not in HOLIDAYS.get(day.year, ())


def reusable(row, ttl_hours, now):
    if not row or row.get("Data_Refresh_Status") == "stale_cache":
        return False
    try:
        saved = datetime.fromtimestamp(float(row["_cached_at"]), BUCHAREST)
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        return False
    local = datetime.fromtimestamp(now, BUCHAREST)
    age = now - saved.timestamp()
    if age < 0:
        return False
    today = local.date()
    if trading_day(today) and OPEN <= local.time() < SETTLED:
        # A pre-open check must not postpone the first live scan.
        return saved.date() == today and saved.time() >= OPEN and age < ttl_hours * 3600

    last = today if local.time() >= SETTLED else today - timedelta(days=1)
    while not trading_day(last):
        last -= timedelta(days=1)
    if saved < datetime.combine(last, SETTLED, BUCHAREST):
        return False
    dates = row.get("Chart_Dates") or []
    session = (row.get("Swing_V2") or {}).get("session")
    if dates and dates[-1] == last.isoformat() and (not session or session == dates[-1]):
        return True
    # Illiquid instruments keep their normal retry interval.
    return age < ttl_hours * 3600


# Deliberately omit quotes and broker data. Yahoo's issuer response can also
# carry live analyst targets, which must keep the existing refresh policy.
ISSUER_FIELDS = (
    "longName", "shortName", "industry", "sector", "quoteType", "averageVolume",
    "trailingEps", "forwardEps", "trailingPE", "forwardPE", "pegRatio", "trailingPegRatio",
)


def issuer_info(cache, symbol, fetch, now):
    previous = cache.get(symbol) or {}
    if previous.get("info") and 0 <= now - previous["checked_at"] < 86400:
        return dict(previous["info"])
    info = fetch() or {}
    if (info.get("targetMeanPrice") or info.get("numberOfAnalystOpinions")
            or str(info.get("recommendationKey") or "").lower() not in ("", "none", "nan", "-")):
        cache.pop(symbol, None)
    elif info.get("longName") or info.get("shortName"):
        cache[symbol] = dict(checked_at=now, info={k: info[k] for k in ISSUER_FIELDS if k in info})
    return info
