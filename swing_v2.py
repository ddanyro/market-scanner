"""Independent, closed-session swing research."""

import math
import statistics
from datetime import date
import numpy as np
from swing_trials import adjusted_bars

INDICES = ("^GSPC", "^NDX", "^DJI", "^RUT")
LABELS = dict(
    breakout="Breakout confirmat",
    retest="Breakout cu retest",
    pullback="Revenire în trend",
    continuation="Continuare",
    recovery="Revenire timpurie",
    relative="Breakout relativ",
    contraction="Contracție de volatilitate",
    reversal="Revenire după capitulare",
    drift="Derivă după raportare",
    gap="Gap menținut",
)
WEIGHTS = dict(
    setup=20, relative=15, reward=15, events=10, volume=10, sector=10, regime=10, catalyst=5, execution=5
)
REGIMES = dict(PANIC=0, DEFENSIVE=0.15, RECOVERY=0.6, SELECTIVE=0.7, FAVORABLE=1, OVEREXTENDED=0.4)


def num(x):
    try:
        return float(x) if math.isfinite(float(x)) else None
    except (ValueError, TypeError):
        return None


def clip(x):
    return max(0.0, min(1.0, float(x)))


def trend(c):
    c = np.asarray(c, float)
    if len(c) < 21 or not np.isfinite(c).all() or c.min() <= 0:
        return {}
    t = {f"r{k}": float(c[-1] / c[-1 - k] - 1) for k in (1, 3, 5, 20)}
    for n in (20, 50, 200):
        if len(c) >= n:
            avg = float(c[-n:].mean())
            t[f"ma{n}"] = avg
            t[f"above{n}"] = float(c[-1]) / avg - 1
            if len(c) >= n + 5:
                t[f"slope{n}"] = avg / float(c[-n - 5 : -5].mean()) - 1
    t["vol20"] = float(np.std(np.diff(np.log(c[-21:]))))
    return t


def regime(indices, vix, breadth, prior, sectors, recovery_cut=0.5):
    if not vix or not all(indices.get(k) and "above200" in indices[k] for k in INDICES[:2]):
        return "UNKNOWN", "Lipsesc SPX, NDX, VIX sau istoricul mediilor."
    core = list(indices.values())
    positive = statistics.mean(m[f"r{n}"] > 0 for m in core for n in (1, 3, 5, 20))
    major = statistics.mean(m[k] > 0 for m in core for k in ("above50", "above200") if k in m)
    rising = [m[k] > 0 for m in core for k in m if k.startswith("slope")]
    votes = [
        breadth[k] > prior[k]
        for k in ("ad", "highs", "breadth", "sma50", "sma200")
        if num(breadth.get(k)) is not None and num(prior.get(k)) is not None
    ]
    sector_votes = [s["r5"] > 0 for s in sectors.values()]
    if sector_votes:
        votes.append(statistics.mean(sector_votes) > 0.5)
    support = bool(votes and statistics.mean(votes) >= 0.5)
    if vix["level"] > 30 and vix["r5"] > 0 and positive < 0.5:
        return "PANIC", "VIX peste 30 în creștere și momentum negativ."
    if major < 0.75 and positive >= recovery_cut and vix["r5"] < 0 and support:
        return "RECOVERY", "Momentum pozitiv, participare în creștere și VIX în scădere."
    if major < 0.5 and (positive < 0.5 or not support):
        return "DEFENSIVE", "Majoritatea observațiilor sub SMA50/200, momentum sau participare slabe."
    if statistics.mean(m["above20"] > 2 * m["vol20"] * math.sqrt(20) for m in core) >= 0.5:
        return (
            "OVEREXTENDED",
            "Extensie de peste două deviații peste SMA20 la cel puțin jumătate din indici.",
        )
    if major >= 0.75 and rising and statistics.mean(rising) >= 0.5 and positive >= 0.5 and support:
        return "FAVORABLE", "Trend, participare și momentum pozitive."
    return "SELECTIVE", "Confirmare parțială între indici, participare și volatilitate."


def tape(series, sectors, breadth=None, prior=None, recovery_cut=0.5):
    indices = {k: t for k in INDICES if (t := trend(series.get(k, [])))}
    vix = trend(series.get("^VIX", []))
    if vix:
        vix["level"] = float(series["^VIX"][-1])
    rotation = {}
    sp = indices.get("^GSPC")
    for sector, (close, volume) in sectors.items():
        t = trend(close)
        if not t or not sp:
            continue
        t["relative"] = t["r20"] - sp["r20"]
        t["acceleration"] = t["r5"] - sp["r5"] - t["relative"] / 4
        t["phase"] = (
            "lider"
            if t["relative"] > 0 and t["r5"] > sp["r5"]
            else (
                "rotație pozitivă"
                if t["acceleration"] > 0 and t["r5"] > sp["r5"]
                else "deteriorare" if t["acceleration"] < 0 else "neutru"
            )
        )
        if len(volume) >= 21 and np.median(volume[-21:-1]) > 0:
            t["rvol"] = num(volume[-1] / np.median(volume[-21:-1]))
        rotation[sector] = t
    name, reason = regime(indices, vix, breadth or {}, prior or {}, rotation, recovery_cut)
    return dict(
        regime=name, reason=reason, indices=indices, vix=vix, sectors=rotation, breadth=breadth or {}
    )


MIN_SESSIONS = 65
HISTORY_REASONS = {
    "short": "Mai puțin de 65 de ședințe",
    "dates": "Date duplicate sau neordonate",
    "invalid": "Prețuri sau volume invalide",
    "no_volume": "Volum zero în ultima ședință",
    "median": "Volum median zero în cele 20 de ședințe precedente",
    "atr": "ATR zero",
    "incomplete": "Date tehnice incomplete",
}


def features(frame, benchmark=None, *, diagnostics=None):
    def reject(reason):
        if diagnostics is not None:
            diagnostics["reason"] = reason
        return {}

    if diagnostics is not None:
        diagnostics["sessions"] = len(frame) if frame is not None else 0
    if frame is None or len(frame) < MIN_SESSIONS:
        return reject("short")
    try:
        f = adjusted_bars(frame.tail(260))
        if not f.index.is_unique or not f.index.is_monotonic_increasing:
            return reject("dates")
        bars = f[["Open", "High", "Low", "Close", "Volume"]].to_numpy(dtype=float)
        o, h, l, c, v = bars.T
        if (
            not np.isfinite(bars).all()
            or l.min() <= 0
            or np.any(h < np.maximum(o, c))
            or np.any(l > np.minimum(o, c))
            or v.min() < 0
        ):
            return reject("invalid")
        if v[-1] <= 0:
            return reject("no_volume")
        if np.median(v[-21:-1]) <= 0:
            return reject("median")
        b = []
        if benchmark is not None and len(benchmark):
            ref = benchmark.Close.copy()
            ref.index = ref.index.tz_localize(None).normalize()
            b = ref.reindex(f.index[-21:].tz_localize(None).normalize()).to_numpy()
        result = evidence(bars, str(f.index[-1].date()), b)
        if not result:
            return reject("atr")
        if (f.index[-1] - f.index[0]).days >= 361:
            result["highs"]["52w"] = float(f.High[(f.index[-1] - f.index).days < 364].max())
        return result
    except (KeyError, AttributeError, TypeError, ValueError, ArithmeticError):
        return reject("incomplete")


def evidence(bars, day, benchmark=()):
    o, h, l, c, v = bars.T
    tr = np.maximum(h[1:], c[:-1]) - np.minimum(l[1:], c[:-1])
    atr = float(tr[-14:].mean())
    if atr <= 0:
        return {}
    price = float(c[-1])
    med = float(np.median(v[-21:-1]))
    highs = {str(n): float(max(h[-n:])) for n in (20, 60, 120, 252) if len(c) >= n}
    pivots = []
    for x in (h, -l):
        points = (
            np.where(
                (x[2:-2] > x[:-4]) & (x[2:-2] > x[1:-3]) & (x[2:-2] >= x[3:-1]) & (x[2:-2] >= x[4:])
            )[0]
            + 2
        )
        pivots.append([float(abs(x[i])) for i in points])
    peaks, lows = pivots
    clusters = []
    for top in sorted(peaks):
        if clusters and top - clusters[-1][0] <= 0.5 * atr:
            clusters[-1].append(top)
        else:
            clusters.append([top])
    rejects = [round(statistics.mean(z), 5) for z in clusters if len(z) > 1]
    hist, edges = np.histogram((h + l + c) / 3, bins=32, weights=v)
    nodes = [float((edges[i] + edges[i + 1]) / 2) for i in hist.argsort()[-3:] if hist[i] > 0]
    ceiling, floor, recent, old = map(
        float, (max(h[-21:-1]), min(l[-21:-1]), min(l[-6:]), max(h[-26:-6]))
    )
    ma = trend(c)
    rs = None
    if len(benchmark) >= 21 and np.isfinite(benchmark[-21:]).all() and min(benchmark[-21:]) > 0:
        ratios = c[-21:] / benchmark[-21:]
        rs = dict(
            r5=float(ratios[-1] / ratios[-6] - 1),
            r20=float(ratios[-1] / ratios[0] - 1),
            high=bool(ratios[-1] > max(ratios[:-1])),
        )
    volume = float(v[-1] / med)
    up = price > ma["ma50"] and ma["slope50"] > 0
    bounce = price > h[-2] and price > o[-1]
    tight = tr[-6:-1].mean() < tr[-21:-6].mean()
    rules = dict(
        breakout=price > ceiling and volume >= 1.3,
        retest=max(c[-6:-1]) > old and abs(l[-1] - old) <= 0.5 * atr and price > old and price > o[-1],
        pullback=up
        and bounce
        and c[-2] < c[-5]
        and min(abs(recent - ma[k]) for k in ("ma20", "ma50")) <= atr,
        continuation=up and min(l[-6:-1]) > ma["ma20"] and price > max(h[-6:-1]) and tight,
        recovery=price < ma["ma50"] and price > ma["ma20"] and c[-6] < ma["ma20"] and bounce,
        relative=rs and rs["high"] and rs["r20"] > 0 and bounce,
        contraction=tight
        and tr[-4:].mean() < tr[-10:-4].mean()
        and price > ma["ma20"]
        and ceiling - price < atr,
        reversal=l[-2] <= min(l[-21:-1]) and v[-2] > 2 * med and c[-2] < o[-2] and bounce,
        gap=l[-1] > h[-2] and price >= o[-1] and volume >= 1.2,
    )
    return dict(
        session=day,
        price=price,
        high=float(h[-1]),
        low=float(l[-1]),
        atr=atr,
        median_range=float(np.median(tr[-20:])),
        vol=float(np.std(np.diff(np.log(c[-61:])))),
        trend=ma,
        rs=rs,
        rvol=volume,
        turnover=price * med,
        highs=highs,
        peaks=peaks,
        lows=lows,
        rejects=rejects,
        nodes=nodes,
        ceiling=ceiling,
        floor=floor,
        recent=recent,
        old=old,
        prev_high=float(h[-2]),
        measured=ceiling + ceiling - floor,
        rules=[k for k, on in rules.items() if on],
    )


def technical(raw, day):
    if not raw or not raw.get("available") or str(raw.get("data_as_of"))[:10] != day:
        return {}
    frames = raw.get("timeframes", {})
    horizons, values, observed = [], [], set()
    recent = []
    for key, weight in [("SHORT_TERM", 3), ("INTERMEDIATE_TERM", 2), ("LONG_TERM", 0)]:
        frame = frames.get(key) or {}
        horizons.append(
            f"{key.split('_')[0]} {frame.get('direction','—')} / {frame.get('structural_direction','—')}"
        )
        for e in raw.get("events", []):
            if e.get("timeframe") != key or e.get("confirmation_status") != "CONFIRMED":
                continue
            name = str(e.get("type", ""))
            age = num(e.get("age_sessions"))
            identity = (name, e.get("timestamp"), e.get("direction"))
            if identity in observed or age is None or not 0 <= age <= 20:
                continue
            observed.add(identity)
            recent.append(f"{name} {e.get('direction')} ({age:g} ș.)")
            # Price, RS and volume already have their own factors.
            if weight and not any(x in name for x in ("VOLUME", "BREAKOUT", "RELATIVE_STRENGTH")):
                sign = {"BULLISH": 1, "BEARISH": -1}.get(e.get("direction"), 0)
                values.append(sign * weight / (1 + age))
    conflict = bool(raw.get("conflict")) or (any(v > 0 for v in values) and any(v < 0 for v in values))
    return dict(
        horizons=horizons,
        recent=recent,
        conflict=conflict,
        score=clip(0.5 + sum(values) / (6 * len(values))) if values else None,
    )


def volume_profile(bars, day, bvb=False):
    """Optional timezone-aware intraday bars. Match identical elapsed session time."""
    if bars is None or bars.empty or bars.index.tz is None or not bars.index.is_unique:
        return {}
    idx = bars.index.tz_convert("Europe/Bucharest" if bvb else "America/New_York")
    start, end = (600, 1080) if bvb else (570, 960)
    groups = {}
    for stamp, vol in zip(idx, bars.Volume):
        session = str(stamp.date())
        if session > day or num(vol) is None or vol < 0:
            continue
        groups.setdefault(session, {})[stamp.hour * 60 + stamp.minute] = float(vol)
    current = groups.pop(day, {})
    if not current:
        return {}
    minutes = sorted(k for k in current if start <= k < end)
    previous = [groups[k] for k in sorted(groups)[-20:] if all(m in groups[k] for m in minutes)]
    regular = sum(current[k] for k in minutes)
    result = dict(
        pre=sum(v for k, v in current.items() if k < start),
        regular=regular,
        post=sum(v for k, v in current.items() if k >= end),
    )
    if minutes and len(previous) >= 5:
        mean = statistics.mean(sum(g[m] for m in minutes) for g in previous)
        last = statistics.median(g[minutes[-1]] for g in previous)
        if mean:
            result["same_time"] = regular / mean
        if minutes[-1] >= end - 15 and last:
            result["closing_spike"] = current[minutes[-1]] > 3 * last
    return result


def event_context(events, symbol, day, currency, profile=None):
    session = date.fromisoformat(day)
    flags, cap, earnings, catalyst, blocked = [], None, False, None, False
    distorted = False
    if currency == "USD" and session.weekday() == 4 and 15 <= session.day <= 21:
        flags.append("Posibilă expirare de opțiuni")
        if session.month in (3, 6, 9, 12):
            flags.append("Posibilă rebalansare de indici")
        distorted = True
    if (profile or {}).get("closing_spike"):
        flags.append("Volum neobișnuit la închidere")
        distorted = True
    for e in events:
        if e.get("symbol") not in (symbol, "*") or not e.get("known") or e["known"] > day:
            continue
        try:
            age = (session - date.fromisoformat(e["date"])).days
        except (KeyError, ValueError, TypeError):
            continue
        kind = e.get("kind")
        if e.get("until", "9999-12-31") < day:
            continue
        if kind in ("takeover", "merger", "tender", "delisting"):
            blocked = True
            if e.get("currency") == currency and e.get("source") and num(e.get("cap")):
                cap = min(cap or math.inf, float(e["cap"]))
            flags.append(kind + " · " + e.get("terms", "Termeni neverificați"))
        elif -7 <= age <= 10:
            flags.append(f"{kind} · {e['date']}")
            if kind == "earnings":
                earnings |= 1 <= age <= 10 and e.get("reported") is True
                blocked |= -2 <= age <= 0
            if kind in ("dilution", "FDA", "offering") and abs(age) <= 2:
                blocked = True
            if (
                kind
                in ("earnings", "rebalancing", "options", "corporate", "split", "offering", "dilution")
                and abs(age) <= 1
            ):
                distorted = True
            if (
                kind in ("earnings", "contract", "revision", "FDA", "dilution")
                and age >= 0
                and e.get("direction") in (-1, 1)
            ):
                catalyst = (1 + e["direction"]) / 2
    unknown_terms = cap is None and any(
        flag.startswith(("takeover", "merger", "tender", "delisting")) for flag in flags
    )
    return dict(
        unknown_terms=unknown_terms,
        flags=flags,
        distorted=distorted,
        cap=cap,
        earnings=earnings,
        blocked=blocked,
        catalyst=catalyst,
        profile=profile or {},
    )


def levels(f, strategy, cap=None):
    atr, c = f["atr"], f["price"]
    entry = (
        f["old"]
        if strategy == "retest"
        else (
            c
            if strategy in ("pullback", "drift")
            else max(f["high"], f["ceiling"] if strategy == "contraction" else 0) * 1.001
        )
    )
    support = [x for x in f["lows"][-4:] + [f["trend"]["ma20"], f["floor"]] if x < entry]
    structure = dict(
        breakout=min(f["ceiling"], f["low"]),
        retest=min(f["old"], f["low"]),
        gap=f["prev_high"],
        reversal=f["recent"],
        contraction=f["recent"],
    )
    invalid = structure.get(strategy, min(f["recent"], max(support, default=f["recent"])))
    noise = max(atr, f["median_range"], f["vol"] * c)
    stops = {str(k) + "ATR": entry - k * atr for k in (1.25, 1.5, 2, 2.5)}
    stops.update(structural=invalid - 0.25 * atr, buffered=invalid - 0.5 * atr)
    stop = min(stops["structural"], entry - 1.5 * atr, entry - noise)
    risk = entry - stop
    obstacles = []
    for x in sorted(f["peaks"] + f["rejects"] + list(f["highs"].values())):
        if x > entry and (not obstacles or x - obstacles[-1] > 0.25 * atr):
            obstacles.append(x)
    extended = f["measured"] if f["measured"] > entry else entry + (f["ceiling"] - f["floor"])
    first = obstacles[0] if obstacles else None
    second = (
        obstacles[1]
        if len(obstacles) > 1
        else next(
            (x for x in sorted(f["nodes"]) if x > (first or entry) + 0.25 * atr and x < extended), None
        )
    )
    if first and second and second >= extended:
        second = None
    if second is None and extended > (first or entry) + 0.5 * atr:
        second = ((first or entry) + extended) / 2
    targets = []
    for value, label in [
        (first, "rezistență"),
        (second, "nivel secundar" if len(obstacles) > 1 else "estimare"),
        (extended, "proiecție"),
    ]:
        if value and cap and value > cap:
            value, label = cap, "plafon contractual"
        if value is None or value <= entry or any(t and t["price"] >= value for t in targets):
            targets.append(None)
        else:
            targets.append(
                dict(price=value, rr=(value - entry) / risk, atr=(value - entry) / atr, basis=label)
            )
    return dict(
        entry=entry,
        stop=stop,
        invalid=invalid,
        distance=risk,
        stop_pct=100 * risk / entry,
        stop_atr=risk / atr,
        alternatives=stops,
        targets=targets,
        projected=extended,
        obstacles=obstacles,
        tighten=[entry + risk, entry + 1.5 * risk],
        noise=noise,
    )


def evaluate(f, market, sector, events, te=None, bvb=False):
    """Evaluate each matching setup independently, regardless of main decision."""
    rules = list(f["rules"])
    if events["earnings"] and f["trend"]["r5"] > 0 and f["price"] > f["trend"]["ma20"]:
        rules.append("drift")
    rotation = market.get("sectors", {}).get(sector, {}) if not bvb else {}
    phase = rotation.get("phase")
    regime_name = market["regime"]
    rs = f.get("rs")
    strong = bool(rs and min(rs["r5"], rs["r20"]) > 0)
    vol = f["rvol"]
    confirmed = vol >= 1.3 and not events["distorted"]
    momentum = min(f["trend"]["r3"], f["trend"]["r5"]) > 0
    clears = confirmed and strong and momentum and regime_name in ("RECOVERY", "SELECTIVE", "FAVORABLE")
    te = te or {}
    out = []
    for strategy in rules:
        plan = levels(f, strategy, events["cap"])
        if plan["stop"] <= 0:
            continue
        if events.get("unknown_terms"):
            plan["targets"] = [None, None, None]
        t1, t2, t3 = plan["targets"]
        near = bool(t1 and t1["rr"] < 2)
        realistic = (t2 or t1) if clears and near else (t1 or t2)
        real_rr = realistic["rr"] if realistic else None
        caution = list(events["flags"])
        if near and t3 and t3["rr"] >= 2:
            caution.append("R/R teoretic atractiv, rezistență apropiată înainte de 2R")
        if near:
            caution.append(
                "Depășire susținută de volum, momentum, RS și regim"
                if clears
                else "Depășire neconfirmată"
            )
        if not t1:
            caution.append("Fără rezistență confirmată deasupra intrării")
        if te.get("conflict"):
            caution.append("Conflict între semnale tehnice")
        if f["trend"]["r3"] < 0:
            caution.append("Momentum în scădere")
        if events["distorted"]:
            caution.append("Volum potențial distorsionat")
        blocked = regime_name in ("DEFENSIVE", "PANIC", "UNKNOWN") or (
            regime_name == "RECOVERY" and not strong
        )
        if blocked:
            caution.append(
                market["reason"] + (" Forță relativă insuficientă." if regime_name == "RECOVERY" else "")
            )
        parts = dict(
            setup=statistics.mean(
                [
                    f["price"] > f["trend"]["ma20"],
                    f["trend"]["slope20"] > 0,
                    plan["stop_pct"] <= 10,
                    momentum,
                ]
            ),
            relative=clip(0.5 + 5 * rs["r20"]) if rs else None,
            reward=clip(real_rr / 3) if real_rr is not None else None,
            events=te.get("score"),
            volume=None if events["distorted"] else clip(vol / 2),
            sector={"lider": 1, "rotație pozitivă": 0.8, "neutru": 0.5, "deteriorare": 0.2}.get(phase),
            regime=REGIMES.get(regime_name),
            catalyst=events["catalyst"],
            execution=clip(math.log10(max(1, f["turnover"])) / 9),
        )
        coverage = sum(WEIGHTS[k] for k, x in parts.items() if x is not None)
        score = sum(WEIGHTS[k] * x for k, x in parts.items() if x is not None) * 100 / coverage
        maximum = (
            min(plan["entry"] + 0.25 * f["atr"], (realistic["price"] + 2 * plan["stop"]) / 3)
            if realistic
            else None
        )
        verdict = {"pullback": "BUY ON PULLBACK", "retest": "BUY ON RETEST"}.get(
            strategy, "BUY ON BREAKOUT"
        )
        if strategy == "drift":
            verdict = "BUY NOW" if strong and confirmed else "WATCH"

        if (
            blocked
            or not real_rr
            or real_rr < 2
            or (events["distorted"] and strategy == "breakout")
            or not rs
        ):
            verdict = "WATCH"
        if real_rr is None or real_rr < 2:
            caution.append("Ținta realistă nu confirmă 2R")
        if not rs:
            caution.append("Lipsește reperul de forță relativă")
        if plan["stop_pct"] > 10:
            caution.append("Distanța structurală la stop depășește 10%")
        if events["blocked"] or plan["stop_pct"] > 10:
            verdict = "AVOID"
        out.append(
            dict(
                plan,
                strategy=strategy,
                regime=regime_name,
                blocked=blocked,
                verdict=verdict,
                maximum=maximum,
                realistic=realistic,
                parts=parts,
                coverage=coverage,
                score=round(score, 1),
                cautions=caution,
                sector=sector,
                rotation=rotation,
                stock_sector=f["trend"]["r20"] - rotation["r20"] if rotation else None,
                exposure={"RECOVERY": 0.25, "SELECTIVE": 0.5, "FAVORABLE": 1, "OVEREXTENDED": 0.25}.get(
                    regime_name, 0
                ),
            )
        )
    return out
