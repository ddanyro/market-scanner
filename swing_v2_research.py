"""Offline shadow experiments. Historical reconstructions are diagnostic only."""

import argparse
from collections import defaultdict, Counter
from datetime import date, timedelta
import json
import math
from pathlib import Path
from statistics import mean
import numpy as np
import pandas as pd

from shadow_research_cache import ResearchCache, fingerprint
from swing_replay import Rules
import swing_trials as v1
import swing_v2 as v2

HORIZONS = (3, 5, 10, 15, 20)
EXITS = ("fixed", "1R", "1.5R")


def simulate(p, bars, horizon=10, stop_name="initial", trail="fixed", rules=Rules()):
    """One conditional order per trial. No optimistic fill on ambiguous daily bars."""
    entry = p["entry"]
    initial = p["stop"] if stop_name == "initial" else p["alternatives"][stop_name]
    goal = p["realistic"]
    if not goal or not 0 < initial < entry < goal["price"]:
        return None
    limit = p.get("maximum")
    if limit is not None and limit < entry:
        return None
    pull = p["strategy"] in ("pullback", "retest")
    for offset, (o, h, l, c) in enumerate(bars[: rules.validity]):
        if l <= entry if pull else h >= entry:
            fill = min(o, entry) if pull else max(o, entry)
            if not pull and limit and fill > limit:
                return None
            break
    else:
        return None
    window = bars[offset : offset + horizon]
    if len(window) < horizon or fill <= initial:
        return None
    distance = fill - initial
    qty = int(
        min(
            rules.capital * rules.risk_pct / 100 / distance,
            (rules.capital - rules.commission) / (fill * (1 + rules.friction)),
        )
    )
    if qty < 1:
        return None
    stop, mae, mfe, hit, reason = initial, 0.0, 0.0, [False, False], "time"
    trailing = False
    for i, (o, h, l, c) in enumerate(window):
        if l <= stop:
            exit_price = min(o, stop) if i else stop
            mae = min(mae, (exit_price - fill) / distance)
            reason = "stop"
            break
        mae = min(mae, (l - fill) / distance)
        # A target might precede entry on the first candle.
        if i:
            mfe = max(mfe, (min(h, goal["price"]) - fill) / distance)
            for j, t in enumerate(p["targets"][:2]):
                if t and h >= t["price"] and t["price"] <= goal["price"]:
                    hit[j] = True
            if h >= goal["price"]:
                exit_price, reason = goal["price"], "target"
                break
            if trail != "fixed" and (trailing or h >= fill + float(trail[:-1]) * distance):
                trailing = True
                stop = max(stop, min(c, h - max(p["noise"], 0.75 * distance)))
        exit_price = c
    pnl = (exit_price * (1 - rules.friction) - fill * (1 + rules.friction)) * qty - 2 * rules.commission
    return dict(
        net_pct=pnl / (qty * fill),
        r=pnl / (qty * distance),
        net=pnl,
        days=i + 1,
        mae=mae,
        mfe=mfe,
        tp1=hit[0] if p["targets"][0] else None,
        tp2=hit[1] if p["targets"][1] else None,
        premature=reason == "stop" and any(b[1] >= goal["price"] for b in window[i + 1 :]),
        offset=offset,
        reason=reason,
    )


def metrics(rows):
    if not rows:
        return {"n": 0}
    values = [x["r"] for x in rows]
    wins = [v for v in values if v > 0]
    losses = [v for v in values if v < 0]
    # A single non-overlapping slot for drawdown; all independent fills for diagnostics.
    peak = equity = drawdown = 0.0
    free = -1
    for x in sorted(rows, key=lambda x: (x["start"], x["symbol"])):
        if x["start"] >= free:
            equity += x["net"]
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
            free = x.get("until", x["start"] + x["days"])
    summary = dict(
        n=len(rows),
        win_rate=len(wins) / len(values),
        avg_win_R=mean(wins) if wins else None,
        avg_loss_R=mean(losses) if losses else None,
        expectancy_R=mean(values),
        profit_factor=sum(wins) / -sum(losses) if losses else None,
        max_drawdown_native=drawdown,
        worst_mae_R=min(x["mae"] for x in rows),
        best_mfe_R=max(x["mfe"] for x in rows),
    )
    for k in ("days", "mae", "mfe", "premature", "tp1", "tp2", "SPY", "QQQ", "net_pct"):
        obs = [x[k] for x in rows if x.get(k) is not None]
        summary[k] = mean(obs) if obs else None
    return {
        k: (v if k == "n" else round(float(v), 6)) if v is not None else None for k, v in summary.items()
    }


def earnings_records(frame, symbol):
    # Without a point-in-time announcement timestamp, wait until the next date.
    result = []
    for _, r in frame.iterrows():
        if pd.isna(r.get("Reported EPS")):
            continue
        day = str(r["Earnings Date"])[:10]
        known = str(date.fromisoformat(day) + timedelta(days=1))
        surprise = v2.num(r.get("Surprise(%)"))
        result.append(
            dict(
                kind="earnings",
                date=day,
                known=known,
                reported=True,
                symbol=symbol,
                direction=1 if surprise and surprise > 0 else -1 if surprise else None,
            )
        )
    return result


def benchmark_return(b, start, end):
    rules = Rules()
    first, last = b[start][0], b[end][1 if len(b[end]) == 2 else 3]
    units = math.floor((rules.capital - rules.commission) / (first * (1 + rules.friction)))
    if not units:
        return None
    return (
        last * (1 - rules.friction) - first * (1 + rules.friction) - 2 * rules.commission / units
    ) / first


def benchmark_folds(observations, dates):
    """Separate proxy calibration. Purge 10 days and thin overlapping returns per rule."""
    output = []
    for start in range(504, len(dates) - 22, 126):

        def sample(cut, left, right):
            free = left
            values = []
            for i, cuts, r in observations:
                if free <= i and i + 10 < right and cut in cuts:
                    values.append(r)
                    free = i + 11
            return values

        train = {k: sample(k, 0, start) for k in (0.375, 0.5, 0.625)}
        best = max(
            (k for k, v in train.items() if len(v) >= 10), key=lambda k: mean(train[k]), default=None
        )
        out = sample(best, start, min(len(dates), start + 126)) if best else []
        output.append(
            dict(
                start=str(dates[start].date()),
                selected=best,
                train={str(k): len(v) for k, v in train.items()},
                n=len(out),
                net_spy=mean(out) if out else None,
            )
        )
    return output


def historical(path, symbols, sectors, sector_etfs, events):
    """Fixed panel, not representative. No current TE, earnings, breadth or portfolio backfill."""
    data = {}
    for k in [*symbols, *v2.INDICES, "^VIX", "SPY", "QQQ", *sector_etfs.values()]:
        file = path / f"v2_{k}.csv"
        if not file.exists():
            continue
        frame = pd.read_csv(file)
        frame.index = pd.to_datetime(frame.Date.str[:10])
        if not frame.index.is_unique or not frame.index.is_monotonic_increasing:
            raise ValueError(k)
        data[k] = frame
    dates = data["^GSPC"].index
    arrays = {
        k: f.reindex(dates)[["Open", "High", "Low", "Close", "Volume"]].to_numpy(float)
        for k, f in data.items()
    }
    benchmark = data["^GSPC"]
    for k in symbols:
        close = data[k].Close
        diff = close.diff()
        data[k]["RSI"] = 100 - 100 / (
            1
            + diff.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
            / (-diff.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
        )
    events = list(events)
    for k in symbols:
        source = path / f"v2earn_{k}.csv"
        if source.exists():
            events.extend(earnings_records(pd.read_csv(source), k))
    proxy = []
    samples = []
    counts = Counter()
    for i in range(252, len(dates) - 22):
        day = str(dates[i].date())
        tape = v2.tape(
            {k: arrays[k][i - 204 : i + 1, 3] for k in (*v2.INDICES, "^VIX") if k in arrays},
            {
                s: (arrays[k][i - 20 : i + 1, 3], arrays[k][i - 20 : i + 1, 4])
                for s, k in sector_etfs.items()
                if k in arrays
            },
        )
        proxy.append(
            (
                i,
                [
                    cut
                    for cut in (0.375, 0.5, 0.625)
                    if v2.regime(tape["indices"], tape["vix"], {}, {}, tape["sectors"], cut)[0]
                    == "RECOVERY"
                ],
                benchmark_return(arrays["SPY"], i + 1, i + 10),
            )
        )
        for symbol in symbols:
            bars = arrays[symbol][i - 251 : i + 1]
            if (
                not np.isfinite(bars).all()
                or bars[:, 2].min() <= 0
                or np.median(bars[-21:-1, 4]) <= 0
                or (bars[:, 2] > np.minimum(bars[:, 0], bars[:, 3]) + 1e-6).any()
                or (bars[:, 1] < np.maximum(bars[:, 0], bars[:, 3]) - 1e-6).any()
            ):
                counts["invalid"] += 1
                continue
            counts["processed"] += 1
            f = v2.evidence(bars, day, arrays["^GSPC"][i - 20 : i + 1, 3])
            if not f:
                continue
            sector = sectors.get(symbol, "—")
            context = v2.event_context(events, symbol, day, "USD")
            plans = v2.evaluate(f, tape, sector, context)
            future = arrays[symbol][i + 1 : i + 23, :4]
            if not np.isfinite(future).all():
                counts["missing_outcome"] += 1
                continue

            def add(p, version):
                samples.append((p, version, i, symbol, future))

            if any(p["verdict"].startswith("BUY") for p in plans):
                from technical_events import analyze

                te = v2.technical(
                    analyze(data[symbol].loc[: dates[i]].tail(252), benchmark.iloc[i - 60 : i + 1]), day
                )
                plans = v2.evaluate(f, tape, sector, context, te)
                counts["te_matched"] += int(bool(te))
            for p in plans:
                counts["setup_" + p["strategy"]] += 1
                # Diagnostic cohort independent of filters. Never simulate through known corporate blocks.
                if p["realistic"] and not context["blocked"]:
                    add(dict(p, maximum=None), "raw_setup")
                if p["verdict"].startswith("BUY"):
                    add(p, "V2")
                # Nested calibration candidate, no tuning on the test fold.
                if (
                    f["rs"]
                    and min(f["rs"]["r5"], f["rs"]["r20"]) > 0
                    and p["realistic"]
                    and p["realistic"]["rr"] >= 2
                    and not context["blocked"]
                    and p["stop_pct"] <= 10
                    and not (context["distorted"] and p["strategy"] == "breakout")
                ):
                    cuts = [
                        cut
                        for cut in (0.375, 0.5, 0.625)
                        if v2.regime(tape["indices"], tape["vix"], {}, {}, tape["sectors"], cut)[0]
                        == "RECOVERY"
                    ]
                    if cuts:
                        add(dict(p, cuts=cuts), "calibration")
            # V1 setup comparator only. No fabricated historical V1 breadth gate.
            base = v1.setups(data[symbol].loc[: dates[i]].tail(205), benchmark.iloc[i - 60 : i + 1])
            for a in base.get("plans", []):
                if a["rr"] >= 2:
                    target = {"price": a["target_native"]}
                    add(
                        dict(
                            strategy="V1_" + a["strategy"],
                            entry=a["entry_native"],
                            stop=a["stop_native"],
                            sector=sector,
                            regime=tape["regime"],
                            realistic=target,
                            targets=[target, None],
                        ),
                        "V1_setup",
                    )
    result = walk_forward(samples, arrays, dates, counts)
    result["proxy_walk_forward"] = benchmark_folds(proxy, dates)
    return result


def walk_forward(samples, arrays, dates, counts):
    groups = defaultdict(list)
    calibration = []
    folds = []
    for p, version, i, symbol, bars in samples:
        if version == "calibration":
            result = simulate(p, bars)
            if result:
                calibration.append((i, p["cuts"], result["r"]))
    for start in range(504, len(dates) - 22, 126):
        train = {
            cut: [r for i, cuts, r in calibration if i + 22 < start and cut in cuts]
            for cut in (0.375, 0.5, 0.625)
        }
        valid = [cut for cut, rs in train.items() if len(rs) >= 30]
        best = max(valid, key=lambda cut: mean(train[cut])) if valid else None
        test = [r for i, cuts, r in calibration if start <= i < start + 126 and best in cuts]
        folds.append(
            dict(
                from_date=str(dates[start].date()),
                train_counts={str(k): len(v) for k, v in train.items()},
                selected=best,
                test_n=len(test),
                test_mean_R=mean(test) if test else None,
            )
        )
    for p, version, i, symbol, bars in samples:
        if i < 504 or version == "calibration":
            continue
        stops = ["initial"] + (list(p.get("alternatives", {})) if version == "V2" else [])
        for horizon in HORIZONS:
            for stop in stops:
                for trail in EXITS if version == "V2" else ("fixed",):
                    x = simulate(p, bars, horizon, stop, trail)
                    if not x:
                        continue
                    start = i + 1 + x["offset"]
                    x.update(start=start, symbol=symbol)
                    for k in ("SPY", "QQQ"):
                        x[k] = benchmark_return(arrays[k], start, start + x["days"] - 1)
                    if version == "raw_setup":
                        groups[f"raw_setup/{horizon}/strategy/{p['strategy']}"].append(x)
                        continue
                    groups[f"{version}/{horizon}/{stop}/{trail}"].append(x)
                    groups[f"{version}/{horizon}/{stop}/{trail}/{p['strategy']}"].append(x)
                    if stop == "initial" and trail == "fixed":
                        for key in ("strategy", "sector", "regime"):
                            groups[f"{version}/{horizon}/{key}/{p[key]}"].append(x)
                            if key != "strategy":
                                groups[f"{version}/{horizon}/{p['strategy']}/{key}/{p[key]}"].append(x)
                        if version == "V2":
                            equal = mean(v for v in p["parts"].values() if v is not None)
                            groups[f"V2/{horizon}/equal_weights/{int(equal*10)*10}"].append(x)
                            groups[f'V2/{horizon}/score/{int(p["score"]//10)*10}'].append(x)
    for horizon in HORIZONS:
        for name in v2.LABELS:
            for version in ("raw_setup", "V2"):
                groups.setdefault(f"{version}/{horizon}/strategy/{name}", [])
    return dict(
        scope="diagnostic fixed cohort; survivorship and retrospective adjustments; no probability",
        first=str(dates[504].date()),
        last=str(dates[-1].date()),
        counts=counts,
        folds=folds,
        results={k: metrics(v) for k, v in sorted(groups.items())},
    )


def forward(state):
    """Only post-discovery sessions, no survivorship filtering or silent missing outcomes."""
    groups = defaultdict(list)
    counts = Counter()
    rules = Rules()
    benchmarks = state.get("swing_v2_benchmarks", {})
    baseline = []
    for old in state.get("swing_trial_history", []):
        target = {"price": old["target_native"]}
        baseline.append(
            dict(
                symbol=old["symbol"],
                currency=old["execution_currency"],
                first_seen=old["first_seen_at"],
                session=old["session"],
                blocked=old.get("regime_blocked", False),
                verdict="V1",
                strategy="V1_" + old["strategy"],
                regime=old["regime"],
                sector=old["sector"],
                entry=old["entry_native"],
                stop=old["stop_native"],
                realistic=target,
                targets=[target, None],
                alternatives={},
            )
        )
    for p in [*baseline, *state.get("swing_v2_history", [])]:
        symbol = p["symbol"]
        original = p["verdict"] == "V1"
        archive = state.get("swing_trial_bars" if original else "swing_v2_bars", {}).get(symbol, {})
        day = max(p["first_seen"][:10], p["session"])
        # No retrospective reclassification after a refresh.
        cohort = "blocked" if p["blocked"] else p["verdict"]
        if not p.get("realistic") or p["verdict"] == "AVOID":
            counts["no_executable_target_or_event"] += 1
            continue
        dates = sorted(d for d in archive if d > day)
        if p["currency"] == "USD":
            reference = sorted(d for d in benchmarks.get("SPY", {}) if d > day)
            if not reference or dates[:22] != reference[:22]:
                counts["missing_or_unaligned"] += 1
                continue
        if len(dates) < 22:
            counts["pending_or_missing"] += 1
            continue
        counts["mature"] += 1
        bars = [archive[d] for d in dates[:22]]
        for horizon in HORIZONS:
            for stop in ["initial", *p["alternatives"]]:
                for trail in ("fixed",) if original else EXITS:
                    x = simulate(p, bars, horizon, stop, trail, rules)
                    if not x:
                        counts["no_fill_or_capacity"] += 1
                        continue
                    start = dates[x["offset"]]
                    end = dates[x["offset"] + x["days"] - 1]
                    x.update(
                        start=date.fromisoformat(start).toordinal(),
                        symbol=symbol,
                        until=date.fromisoformat(end).toordinal() + 1,
                    )
                    for k, b in benchmarks.items():
                        if start in b and end in b and p["currency"] == "USD":
                            x[k] = benchmark_return(b, start, end)
                    key = f"{'V1_setup' if original else 'V2'}/{p['currency']}/{cohort}/{horizon}/{stop}/{trail}"
                    groups[key].append(x)
                    if stop == "initial" and trail == "fixed":
                        for field in ("strategy", "sector", "regime"):
                            groups[f"{key}/{field}/{p[field]}"].append(x)
    return dict(
        counts=counts,
        results={k: metrics(v) for k, v in groups.items()},
        signals=len(state.get("swing_v2_history", [])),
        v1_signals=len(state.get("swing_trial_history", [])),
        scope="Forward shadow. No calibrated probabilities.",
    )


def main():
    import datetime as dt

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".shadow_research_cache/swing-v2"))
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--history-dir", type=Path)
    parser.add_argument("--symbols", nargs="+")
    args = parser.parse_args()
    state = json.loads(Path("dashboard_state.json").read_text())
    if args.history_dir:
        if not args.symbols:
            parser.error("--symbols required with --history-dir")
        from market_scanner_analysis import US_SECTOR_ETFS

        sectors = {r["Ticker"]: r.get("Sector") for r in state["watchlist"]}
        events = json.loads(Path("swing_v2_events.json").read_text())
        report = historical(args.history_dir, args.symbols, sectors, US_SECTOR_ETFS, events)
    else:
        key = fingerprint(
            [
                state.get(k)
                for k in (
                    "swing_v2_history",
                    "swing_v2_bars",
                    "swing_v2_benchmarks",
                    "swing_trial_history",
                    "swing_trial_bars",
                )
            ]
            + [Path(__file__).read_text(), Path("swing_replay.py").read_text()]
        )
        with ResearchCache(".shadow_research_cache/swing-v2.sqlite") as cache:
            report = cache.get("forward", key)
            if report is None:
                report = forward(state)
                cache.put("forward", key, report)
    report["generated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    args.output.mkdir(parents=True, exist_ok=True)
    dest = args.output / "integrity_report.json"
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    print("Swing V2", dict(report["counts"]), dest)


if __name__ == "__main__":
    main()
