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


class RomanianHistory:
    """Per-run chart requests backed by the private dashboard state in R2."""
    def __init__(self, cache, charts, public, official, *, missing=None):
        self.missing = missing if missing is not None else {}
        self.cache = cache
        self.charts = charts
        self.public = public
        self.official = official
        self.attempted = set()
        self.official_data = {}
        self.fresh = set()

    def prepare(self, symbols, now=None):
        import market_sessions
        import tradeville_market_data as tv
        import pandas as pd

        symbols = list(dict.fromkeys(s for s in symbols if s.endswith(".RO")))
        local, close, opening = timing = market_sessions.clock("TVBETETF.RO", now)
        day = close.date().isoformat()

        def enough(symbol, entry):
            bars = entry.get("bars") or []
            return (len(bars) >= (260 if symbol == "TVBETETF.RO" else 65)
                    and market_sessions.history_current(entry, timing)
                    and market_sessions.quote_current(entry.get("fetched_at"), timing)
                    and (not opening or bars[-1]["date"] == local.date().isoformat()))

        def accept(symbol, frame, provider):
            if frame.empty:
                return
            old = self.cache.get(symbol, {})
            bars = {b["date"]: b for b in old.get("bars", [])}
            incoming = []
            for idx, row in frame.tail(300).iterrows():
                if (not trading_day(idx.date()) or idx.date() > local.date()
                        or not row.Volume > 0 or not 0 < row.Low <= min(row.Open, row.Close)
                        <= max(row.Open, row.Close) <= row.High):
                    continue
                incoming.append(dict(date=idx.date().isoformat(), **{
                    k.lower(): float(row[k]) for k in ("Open", "High", "Low", "Close", "Volume")
                }))
            if not incoming or incoming[-1]["date"] < max(day, max(bars, default="")):
                return
            bars.update({b["date"]: b for b in incoming})
            entry = dict(bars=[bars[d] for d in sorted(bars)[-300:]], data_provider=provider,
                         data_broker="Tradeville", fetched_at=local.isoformat(), currency="RON")
            if enough(symbol, entry):
                self.cache[symbol] = entry
                self.fresh.add(symbol)

        pending = []
        for symbol in symbols:
            if symbol in self.attempted:
                continue
            self.attempted.add(symbol)
            if enough(symbol, self.cache.get(symbol, {})):
                self.fresh.add(symbol)
            else:
                pending.append(symbol)
        # Separate source clocks. A missing chart never invalidates a good series.
        def blocked(source, symbol):
            key = f"{source}:{symbol}"
            checked = market_sessions.stamp(self.missing.get(key))
            if checked and 0 <= local.timestamp() - checked.timestamp() < 86400:
                return True
            self.missing.pop(key, None)
            return False

        ws_pending = [s for s in pending if not blocked("ws", s)]
        if pending:
            print(f"[BVB] Tradeville WebSocket · {len(ws_pending)} de verificat, "
                  f"{len(pending)-len(ws_pending)} fără istoric confirmat (cache 24h).")
        for i in range(0, len(ws_pending), 30):
            batch = ws_pending[i:i + 30]
            for symbol, frame in self.charts(batch, local.date()):
                if symbol not in batch:
                    continue
                # Only an explicit empty reply yields None. Missing replies are retried.
                if frame is None:
                    self.missing[f"ws:{symbol}"] = local.isoformat()
                else:
                    accept(symbol, frame, "Tradeville WebSocket")
        for symbol in pending:
            if symbol in self.fresh:
                continue
            if not blocked("public", symbol):
                try:
                    frame, info = self.public(symbol, now=local.date(), cache_path=None,
                                              min_observations=65, timeout=8)
                    if info.get("symbol") == symbol:
                        accept(symbol, frame, "Tradeville public")
                except tv.TradevilleNoHistory:
                    self.missing[f"public:{symbol}"] = local.isoformat()
                except (tv.TradevilleDataError, ValueError, OSError, RuntimeError) as exc:
                    print(f"  [BVB] {symbol} · Tradeville public indisponibil ({type(exc).__name__})")
            if symbol not in self.fresh:
                try:
                    count = 260 if symbol == "TVBETETF.RO" else 60
                    frame, info = self.official(symbol, min_observations=count,
                                                 **({"lookback_days": 450} if count == 260 else {}))
                    self.official_data[symbol] = (frame, info)
                    if (len(frame) >= count and str(frame.index[-1].date()) >= day
                            and not opening):
                        self.fresh.add(symbol)
                except Exception as exc:
                    self.official_data[symbol] = (pd.DataFrame(), None)
                    print(f"  [BVB] {symbol} · BVB public indisponibil ({type(exc).__name__})")
        return self.fresh
