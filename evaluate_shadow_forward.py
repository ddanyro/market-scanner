"""Forward-only evaluator for the immutable Enhanced shadow ledger.

Outcomes may be added after a horizon matures, but signal-time prices,
features, portfolio exposure, option availability, weights and thresholds are
never reconstructed or changed.  Calibration and locked holdout are always
reported separately.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

import shadow_validation


HORIZONS = (1, 5, 10, 20, 60)
BUCKETS = [0, 50, 60, 70, 75, 80, 85, 90, float("inf")]
BUCKET_LABELS = ["0-49", "50-59", "60-69", "70-74", "75-79", "80-84", "85-89", "90+"]
OUTPUT_DIR = Path("analysis/shadow_forward_validation")


def _number(value, default=None):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _correlation(left, right, method="pearson"):
    """Compute Pearson/Spearman without optional SciPy or constant warnings."""
    pair = pd.DataFrame({"left": left, "right": right}).apply(
        pd.to_numeric, errors="coerce"
    ).dropna()
    if (
        len(pair) < 3
        or pair.left.nunique(dropna=True) < 2
        or pair.right.nunique(dropna=True) < 2
    ):
        return np.nan
    if method == "spearman":
        left_values = pair.left.rank(method="average")
        right_values = pair.right.rank(method="average")
    elif method == "pearson":
        left_values = pair.left
        right_values = pair.right
    else:
        raise ValueError(f"unsupported correlation method: {method}")
    return left_values.corr(right_values)


def flatten_ledger(snapshots):
    rows = []
    for snapshot in snapshots:
        for prediction in snapshot.get("predictions", []):
            row = {
                "snapshot_id": snapshot.get("snapshot_id"),
                "recorded_at": snapshot.get("recorded_at"),
                "sample_partition": snapshot.get("sample_partition"),
                "validation_phase": snapshot.get("validation_phase", "pre_official"),
                "model_freeze_hash": snapshot.get("model_freeze_hash"),
                "policy_hash": snapshot.get("policy_hash"),
                "symbol": prediction.get("symbol"),
                "market": prediction.get("market"),
                "sector": prediction.get("sector"),
                "baseline_score": prediction.get("baseline_score"),
                "raw_score": prediction.get("raw_score"),
                "raw_score_availability_adjusted": prediction.get(
                    "raw_score_availability_adjusted"
                ),
                "portfolio_fit": prediction.get("portfolio_fit_observed"),
                # The registered formula specifies Adjusted=Raw when fit is
                # missing. Availability remains a separate first-class field.
                "adjusted_score": prediction.get("adjusted_score_formula"),
                "adjusted_score_posttrade": prediction.get(
                    "adjusted_score_posttrade_fit"
                ),
                "adjusted_score_availability_posttrade": prediction.get(
                    "adjusted_score_availability_posttrade"
                ),
                "baseline_decision": prediction.get("baseline_decision"),
                "enhanced_decision": prediction.get("enhanced_decision_shadow"),
                "entry_price": prediction.get("entry", {}).get("price"),
                "entry_source": prediction.get("entry", {}).get("source"),
                "execution_eligible": prediction.get("entry", {}).get("fresh_for_execution"),
                "data_age_hours": prediction.get("entry", {}).get("data_age_hours"),
                "currency": prediction.get("entry", {}).get("currency"),
                "market_timezone": prediction.get("entry", {}).get(
                    "market_timezone", "UTC"
                ),
                "options_available": prediction.get("options", {}).get("data_available"),
                "options_partial": prediction.get("options", {}).get("data_partial"),
                "options_cohort": prediction.get("options", {}).get("cohort"),
                "options_data_quality": prediction.get("options", {}).get(
                    "data_quality", "unavailable"
                ),
                "portfolio_fit_available": prediction.get("portfolio", {}).get("available"),
                "market_regime": snapshot.get("market_regime", {}).get("market_stage"),
                "vix": snapshot.get("market_regime", {}).get("vix"),
                "hypothetical_units": prediction.get("portfolio", {}).get("hypothetical_units"),
                "sector_etf": prediction.get("benchmarks", {}).get("sector", {}).get("ticker"),
                "cash_yield_pct": prediction.get("benchmarks", {}).get("cash", {}).get("annual_yield_pct"),
                "costs": prediction.get("costs") or {},
                "benchmarks": prediction.get("benchmarks") or {},
            }
            components = (
                prediction.get("observed_components")
                or prediction.get("components")
                or {}
            )
            for component in shadow_validation.COMPONENTS:
                row[component] = components.get(component)
            # v1/v2 snapshots predate observed_components. Do not let their
            # neutral options fallback masquerade as observed information.
            if not row["options_available"]:
                row["options_score"] = None
            rows.append(row)
    frame = pd.DataFrame(rows)
    if not frame.empty:
        def local_signal_day(row):
            value = pd.Timestamp(row.recorded_at)
            if value.tzinfo is None:
                value = value.tz_localize("UTC")
            else:
                value = value.tz_convert("UTC")
            try:
                value = value.tz_convert(row.market_timezone or "UTC")
            except (TypeError, ValueError, KeyError):
                value = value.tz_convert("UTC")
            return value.tz_localize(None).normalize()

        frame["signal_day"] = frame.apply(local_signal_day, axis=1)
        # Legacy rows recorded before quote-freshness was added remain valid
        # immutable observations, but cannot be treated as executable signals.
        frame["execution_eligible"] = frame["execution_eligible"].fillna(False).astype(bool)
        frame["options_available"] = frame["options_available"].fillna(False).astype(bool)
        frame["options_partial"] = frame["options_partial"].fillna(False).astype(bool)
        frame["portfolio_fit_available"] = frame["portfolio_fit_available"].fillna(False).astype(bool)
    return frame


def _download_history(ticker, start, end, ticker_factory=yf.Ticker):
    history = ticker_factory(ticker).history(
        start=start, end=end, interval="1d", auto_adjust=False, actions=False
    )
    if history is None or history.empty or "Close" not in history:
        return pd.DataFrame()
    frame = history.copy()
    frame.index = pd.to_datetime(frame.index).tz_localize(None).normalize()
    adjusted = frame.get("Adj Close", frame["Close"]).astype(float)
    adjustment_factor = adjusted / frame["Close"].astype(float)
    frame = pd.DataFrame({
        "close": frame["Close"].astype(float),
        "adjusted": adjusted,
        "high": frame.get("High", frame["Close"]).astype(float) * adjustment_factor,
        "low": frame.get("Low", frame["Close"]).astype(float) * adjustment_factor,
    }).dropna(subset=["close", "adjusted"])
    return frame[~frame.index.duplicated(keep="last")].sort_index()


def _adjusted_entry(stored_entry, signal_day, history):
    prior = history[history.index <= signal_day]
    if prior.empty or stored_entry is None or stored_entry <= 0:
        return None
    reference = prior.iloc[-1]
    if reference["close"] <= 0:
        return None
    return stored_entry * reference["adjusted"] / reference["close"]


def _cost_pct(row):
    assumptions = row.costs if isinstance(row.costs, dict) else {}
    entry = _number(row.entry_price)
    units = _number(row.hypothetical_units)
    if not entry or entry <= 0 or not units or units <= 0:
        return None
    notional = entry * units
    commission = 2 * max(
        _number(assumptions.get("minimum_commission_per_order"), 1.0),
        units * _number(assumptions.get("commission_per_share"), 0.005),
    ) / notional * 100
    captured_spread = _number(assumptions.get("spread_pct_at_signal"))
    # A missing spread is unknown cost, not a free execution assumption.
    if captured_spread is None:
        return None
    # Entry at the captured ask already pays the entry-side spread relative
    # to the later close series. Charge only an estimated exit half-spread;
    # a last-price entry must pay both sides explicitly.
    spread = (
        captured_spread / 2
        if row.entry_source == "ask_at_signal" else captured_spread
    )
    slippage = 2 * _number(assumptions.get("slippage_bps_per_side"), 5.0) / 100
    fx = (
        _number(assumptions.get("round_trip_fx_conversions_assumed"), 0)
        * _number(assumptions.get("fx_bps_per_conversion"), 3.0) / 100
    )
    return commission + spread + slippage + fx


def _path_metrics(entry, future):
    returns = future.adjusted / entry - 1
    running_peak = future.adjusted.cummax()
    drawdowns = future.adjusted / running_peak - 1
    return {
        "gross_return_pct": returns.iloc[-1] * 100,
        "mae_pct": (future.low.min() / entry - 1) * 100,
        "mfe_pct": (future.high.max() / entry - 1) * 100,
        "path_max_drawdown_pct": drawdowns.min() * 100,
        "path_volatility_pct": returns.diff().std(ddof=1) * math.sqrt(252) * 100
        if len(returns) > 2 else None,
    }


def label_matured_predictions(frame, now=None, ticker_factory=yf.Ticker):
    if frame.empty:
        return frame
    now = now or dt.datetime.now(dt.timezone.utc)
    result = frame.copy()
    if "signal_day" not in result:
        result = flatten_ledger([]) if result.empty else result
    if "signal_day" not in result:
        raise ValueError("signal_day must be derived by flatten_ledger")
    start = (result.signal_day.min() - pd.Timedelta(days=10)).date().isoformat()
    end = (pd.Timestamp(now).tz_convert(None) + pd.Timedelta(days=2)).date().isoformat()
    needed = set(result.symbol.dropna().astype(str)) | {"SPY", "QQQ"}
    needed |= set(result.sector_etf.dropna().astype(str))
    histories = {}
    for ticker in sorted(needed):
        try:
            histories[ticker] = _download_history(ticker, start, end, ticker_factory)
        except Exception:
            histories[ticker] = pd.DataFrame()
    for horizon in HORIZONS:
        for column in (
            "gross_return_pct", "net_return_pct", "total_cost_pct", "mae_pct",
            "mfe_pct", "path_max_drawdown_pct", "path_volatility_pct",
            "spy_return_pct", "qqq_return_pct", "sector_return_pct",
            "cash_return_pct", "gross_alpha_spy_pct", "net_alpha_spy_pct",
            "gross_alpha_qqq_pct", "net_alpha_qqq_pct",
            "gross_alpha_sector_pct", "net_alpha_sector_pct",
            "gross_alpha_cash_pct", "net_alpha_cash_pct",
        ):
            result[f"{column}_{horizon}d"] = np.nan
        result[f"outcome_status_{horizon}d"] = "pending"
    for index, row in result.iterrows():
        history = histories.get(str(row.symbol), pd.DataFrame())
        if history.empty:
            for horizon in HORIZONS:
                result.at[index, f"outcome_status_{horizon}d"] = "missing_history"
            continue
        stored = _number(row.entry_price)
        prior = history.loc[history.index <= row.signal_day, "close"]
        currency = str(row.currency or "").upper()
        # Quarantine suspect units/listings without changing frozen predictions.
        mismatch = (currency and (currency == "RON") != str(row.symbol).upper().endswith(".RO"))
        if mismatch or (stored and stored > 0 and not prior.empty and prior.iloc[-1] > 0
                        and not 0.5 <= stored / prior.iloc[-1] <= 2):
            for horizon in HORIZONS:
                result.at[index, f"outcome_status_{horizon}d"] = "check_listing_or_price"
            continue
        entry = _adjusted_entry(stored, row.signal_day, history)
        future = history[history.index > row.signal_day]
        for horizon in HORIZONS:
            if entry is None:
                result.at[index, f"outcome_status_{horizon}d"] = "missing_entry"
                continue
            if len(future) < horizon:
                continue
            window = future.iloc[:horizon]
            metrics = _path_metrics(entry, window)
            for key, value in metrics.items():
                result.at[index, f"{key}_{horizon}d"] = value
            cost = _cost_pct(row)
            result.at[index, f"total_cost_pct_{horizon}d"] = cost
            if cost is not None:
                result.at[index, f"net_return_pct_{horizon}d"] = metrics["gross_return_pct"] - cost
            benchmark_returns = {}
            for label, ticker in (("spy", "SPY"), ("qqq", "QQQ"), ("sector", row.sector_etf)):
                benchmark = histories.get(str(ticker), pd.DataFrame()) if ticker else pd.DataFrame()
                stored = row.benchmarks.get(label, {}) if isinstance(row.benchmarks, dict) else {}
                benchmark_entry = _adjusted_entry(
                    _number(stored.get("price")), row.signal_day, benchmark
                ) if not benchmark.empty else None
                benchmark_future = benchmark[benchmark.index > row.signal_day] if not benchmark.empty else benchmark
                value = (
                    (benchmark_future.iloc[horizon - 1].adjusted / benchmark_entry - 1) * 100
                    if benchmark_entry and len(benchmark_future) >= horizon else None
                )
                benchmark_returns[label] = value
                result.at[index, f"{label}_return_pct_{horizon}d"] = value
            cash_yield = _number(row.cash_yield_pct)
            cash_return = (
                ((1 + cash_yield / 100) ** (horizon / 252) - 1) * 100
                if cash_yield is not None else None
            )
            result.at[index, f"cash_return_pct_{horizon}d"] = cash_return
            gross = metrics["gross_return_pct"]
            net = result.at[index, f"net_return_pct_{horizon}d"]
            for label in ("spy", "qqq", "sector"):
                benchmark_return = benchmark_returns.get(label)
                if benchmark_return is not None:
                    result.at[index, f"gross_alpha_{label}_pct_{horizon}d"] = gross - benchmark_return
                    if pd.notna(net):
                        result.at[index, f"net_alpha_{label}_pct_{horizon}d"] = net - benchmark_return
            if cash_return is not None:
                result.at[index, f"gross_alpha_cash_pct_{horizon}d"] = gross - cash_return
                if pd.notna(net):
                    result.at[index, f"net_alpha_cash_pct_{horizon}d"] = net - cash_return
            result.at[index, f"outcome_status_{horizon}d"] = "matured"
    return result


def _aggregate(values):
    series = pd.Series(values).dropna().astype(float)
    gains = series[series > 0]
    losses = series[series < 0]
    return {
        "n": len(series),
        "mean": series.mean() if len(series) else np.nan,
        "median": series.median() if len(series) else np.nan,
        "win_rate": (series > 0).mean() * 100 if len(series) else np.nan,
        "average_gain": gains.mean() if len(gains) else np.nan,
        "average_loss": losses.mean() if len(losses) else np.nan,
        "expectancy": series.mean() if len(series) else np.nan,
    }


def component_analysis_table(labelled):
    """Out-of-sample association and conservative incremental-R² diagnostics."""
    rows = []
    components = list(shadow_validation.COMPONENTS)
    for partition in ("calibration", "holdout_locked"):
        sample = labelled[labelled.sample_partition == partition]
        for horizon in HORIZONS:
            target = f"net_alpha_spy_pct_{horizon}d"
            numeric = sample[components + [target]].apply(pd.to_numeric, errors="coerce")
            for component in components:
                pair = numeric[[component, target]].dropna()
                peer_correlations = [
                    abs(value)
                    for peer in components
                    if peer != component
                    for value in [_correlation(numeric[component], numeric[peer])]
                    if pd.notna(value)
                ]
                incremental_r2 = np.nan
                complete = numeric.dropna()
                # Avoid reporting unstable multivariate attribution on tiny samples.
                if len(complete) >= max(30, len(components) + 5):
                    y = complete[target].to_numpy(float)
                    full_x = np.column_stack([
                        np.ones(len(complete)), complete[components].to_numpy(float)
                    ])
                    reduced_components = [name for name in components if name != component]
                    reduced_x = np.column_stack([
                        np.ones(len(complete)), complete[reduced_components].to_numpy(float)
                    ])
                    total = np.square(y - y.mean()).sum()
                    if total > 0:
                        full_residual = y - full_x @ np.linalg.lstsq(full_x, y, rcond=None)[0]
                        reduced_residual = y - reduced_x @ np.linalg.lstsq(reduced_x, y, rcond=None)[0]
                        full_r2 = 1 - np.square(full_residual).sum() / total
                        reduced_r2 = 1 - np.square(reduced_residual).sum() / total
                        incremental_r2 = full_r2 - reduced_r2
                rows.append({
                    "partition": partition,
                    "horizon": horizon,
                    "component": component,
                    "n": len(pair),
                    "pearson_forward_alpha": _correlation(
                        pair[component], pair[target]
                    ),
                    "spearman_forward_alpha": _correlation(
                        pair[component], pair[target], method="spearman"
                    ),
                    "max_abs_component_correlation": (
                        max(peer_correlations) if peer_correlations else np.nan
                    ),
                    "incremental_r2": incremental_r2,
                })
    return pd.DataFrame(rows)


def portfolio_fit_table(labelled):
    sample = labelled.copy()
    sample["portfolio_fit_cohort"] = "other_observed"
    sample.loc[~sample.portfolio_fit_available, "portfolio_fit_cohort"] = "missing"
    sample.loc[(sample.raw_score >= 75) & (sample.portfolio_fit < 50), "portfolio_fit_cohort"] = "raw_high_fit_weak"
    sample.loc[(sample.raw_score >= 50) & (sample.raw_score < 75) & (sample.portfolio_fit >= 70), "portfolio_fit_cohort"] = "raw_medium_fit_good"
    rows = []
    for (partition, cohort), group in sample.groupby(
        ["sample_partition", "portfolio_fit_cohort"], dropna=False
    ):
        row = {
            "partition": partition, "cohort": cohort, "predictions": len(group),
            "raw_score_mean": group.raw_score.mean(),
            "adjusted_score_mean": group.adjusted_score.mean(),
        }
        for horizon in HORIZONS:
            row.update({
                f"net_alpha_spy_{horizon}d_{key}": value
                for key, value in _aggregate(group[f"net_alpha_spy_pct_{horizon}d"]).items()
            })
        rows.append(row)
    return pd.DataFrame(rows)


def decision_disagreement_table(labelled):
    different = labelled[
        labelled.baseline_decision.fillna("") != labelled.enhanced_decision.fillna("")
    ].copy()
    columns = [
        "snapshot_id", "recorded_at", "sample_partition", "symbol",
        "baseline_decision", "enhanced_decision", "raw_score", "portfolio_fit",
        "adjusted_score",
    ] + [f"net_alpha_spy_pct_{horizon}d" for horizon in HORIZONS]
    return different.reindex(columns=columns)


def performance_tables(labelled):
    rows = []
    buckets = []
    for partition in ("calibration", "holdout_locked"):
        sample = labelled[
            (labelled.sample_partition == partition) & labelled.execution_eligible
        ]
        for horizon in HORIZONS:
            for metric in (
                "gross_return_pct", "net_return_pct", "spy_return_pct",
                "qqq_return_pct", "sector_return_pct", "cash_return_pct",
                "gross_alpha_spy_pct", "net_alpha_spy_pct",
                "net_alpha_qqq_pct", "net_alpha_sector_pct",
                "net_alpha_cash_pct",
            ):
                column = f"{metric}_{horizon}d"
                rows.append({"partition": partition, "horizon": horizon, "metric": metric, **_aggregate(sample[column])})
            for score_name, score_column in (("baseline", "baseline_score"), ("raw", "raw_score"), ("adjusted", "adjusted_score")):
                labels = pd.cut(sample[score_column], BUCKETS, labels=BUCKET_LABELS, right=False)
                for bucket in BUCKET_LABELS:
                    subset = sample[labels == bucket]
                    buckets.append({
                        "partition": partition, "horizon": horizon,
                        "score": score_name, "bucket": bucket,
                        **_aggregate(subset[f"net_alpha_spy_pct_{horizon}d"]),
                    })
    return pd.DataFrame(rows), pd.DataFrame(buckets)


def model_performance_table(labelled):
    rows = []
    selectors = {
        "baseline_buy": lambda sample: sample.execution_eligible & (sample.baseline_decision == "BUY"),
        "enhanced_shadow_buy": lambda sample: sample.execution_eligible & (sample.enhanced_decision == "BUY"),
        "enhanced_raw_75": lambda sample: sample.execution_eligible & (sample.raw_score >= 75),
        "enhanced_adjusted_75": lambda sample: sample.execution_eligible & (sample.adjusted_score >= 75),
    }
    for partition in ("calibration", "holdout_locked"):
        sample = labelled[labelled.sample_partition == partition]
        for horizon in HORIZONS:
            for model, selector in selectors.items():
                selected = sample[selector(sample)]
                row = {
                    "partition": partition, "horizon": horizon,
                    "model": model,
                }
                for metric in (
                    "gross_return_pct", "net_return_pct", "net_alpha_spy_pct",
                    "net_alpha_qqq_pct", "net_alpha_sector_pct",
                    "net_alpha_cash_pct", "mae_pct", "mfe_pct",
                    "path_max_drawdown_pct",
                ):
                    values = selected[f"{metric}_{horizon}d"]
                    summary = _aggregate(values)
                    row[f"{metric}_n"] = summary["n"]
                    row[f"{metric}_mean"] = summary["mean"]
                    row[f"{metric}_win_rate"] = summary["win_rate"]
                rows.append(row)
    return pd.DataFrame(rows)


def options_control_table(labelled):
    rows = []
    for partition in ("calibration", "holdout_locked"):
        sample = labelled[labelled.sample_partition == partition]
        for (cohort, quality), group in sample.groupby(
            ["options_cohort", "options_data_quality"], dropna=False
        ):
            row = {
                "partition": partition, "options_cohort": cohort,
                "options_data_quality": quality,
                "predictions": len(group),
                "baseline_score_mean": group.baseline_score.mean(),
                "raw_score_mean": group.raw_score.mean(),
                "availability_adjusted_raw_mean": (
                    group.raw_score_availability_adjusted.mean()
                ),
                "portfolio_fit_coverage_pct": group.portfolio_fit_available.mean() * 100,
            }
            for horizon in HORIZONS:
                values = group[f"net_alpha_spy_pct_{horizon}d"]
                row[f"net_alpha_spy_{horizon}d_n"] = values.notna().sum()
                row[f"net_alpha_spy_{horizon}d_mean"] = values.mean()
            rows.append(row)
    return pd.DataFrame(rows)


def regime_table(labelled):
    rows = []
    for partition in ("calibration", "holdout_locked"):
        sample = labelled[labelled.sample_partition == partition]
        for regime, group in sample.groupby("market_regime", dropna=False):
            for model, selected in (
                ("baseline_buy", group[group.execution_eligible & (group.baseline_decision == "BUY")]),
                ("enhanced_raw_75", group[group.execution_eligible & (group.raw_score >= 75)]),
                ("enhanced_adjusted_75", group[group.execution_eligible & (group.adjusted_score >= 75)]),
            ):
                summary = _aggregate(selected["net_alpha_spy_pct_20d"])
                rows.append({
                    "partition": partition, "market_regime": regime,
                    "model": model, **summary,
                })
    return pd.DataFrame(rows)


def risk_table(labelled):
    rows = []
    for partition in ("calibration", "holdout_locked"):
        sample = labelled[labelled.sample_partition == partition]
        selectors = (
            ("baseline", sample.baseline_decision == "BUY"),
            ("enhanced_shadow", sample.enhanced_decision == "BUY"),
            ("enhanced_raw", sample.raw_score >= 75),
            ("enhanced_adjusted", sample.adjusted_score >= 75),
        )
        for model, selector in selectors:
            selected = sample[sample.execution_eligible & selector]
            daily = selected.groupby("signal_day")["net_alpha_spy_pct_20d"].mean().dropna() / 100
            if len(daily):
                equity = (1 + daily).cumprod()
                drawdown = equity / equity.cummax() - 1
                volatility = daily.std(ddof=1) * math.sqrt(252)
                downside_daily = daily[daily < 0].std(ddof=1)
                sharpe = daily.mean() / daily.std(ddof=1) * math.sqrt(252) if daily.std(ddof=1) > 0 else np.nan
                sortino = daily.mean() / downside_daily * math.sqrt(252) if downside_daily and downside_daily > 0 else np.nan
            else:
                drawdown = pd.Series(dtype=float)
                volatility = sharpe = sortino = np.nan
            rows.append({
                "partition": partition, "model": model, "days": len(daily),
                "max_drawdown_pct": drawdown.min() * 100 if len(drawdown) else np.nan,
                "annualized_volatility_pct": volatility * 100 if pd.notna(volatility) else np.nan,
                "approx_sharpe": sharpe, "approx_sortino": sortino,
            })
    return pd.DataFrame(rows)


def validation_verdict(labelled, risk, minimum_holdout=100):
    """Apply fixed promotion gates without changing scores or decisions."""
    holdout = labelled[
        (labelled.sample_partition == "holdout_locked")
        & (labelled.outcome_status_20d == "matured")
        & labelled.execution_eligible
    ]
    if len(holdout) < minimum_holdout:
        return "CONTINUE SHADOW", (
            f"locked holdout has {len(holdout)}/{minimum_holdout} matured observations"
        )
    baseline = holdout[holdout.baseline_decision == "BUY"]
    enhanced = holdout[holdout.enhanced_decision == "BUY"]
    baseline_alpha = baseline.net_alpha_spy_pct_20d.dropna()
    enhanced_alpha = enhanced.net_alpha_spy_pct_20d.dropna()
    enhanced_risk = risk[
        (risk.partition == "holdout_locked")
        & (risk.model == "enhanced_shadow")
    ]
    baseline_risk = risk[
        (risk.partition == "holdout_locked") & (risk.model == "baseline")
    ]
    if len(enhanced_alpha) < minimum_holdout:
        return "CONTINUE SHADOW", "enhanced holdout sample is below the fixed minimum"
    drawdown_ok = True
    if not enhanced_risk.empty and not baseline_risk.empty:
        enhanced_dd = enhanced_risk.iloc[0].max_drawdown_pct
        baseline_dd = baseline_risk.iloc[0].max_drawdown_pct
        if pd.notna(enhanced_dd) and pd.notna(baseline_dd):
            drawdown_ok = enhanced_dd >= baseline_dd
    regime_means = enhanced.groupby("market_regime").net_alpha_spy_pct_20d.mean().dropna()
    regime_ok = len(regime_means) >= 2 and (regime_means > 0).mean() >= 0.6
    baseline_mean = baseline_alpha.mean() if len(baseline_alpha) else np.nan
    gates = {
        "positive_net_alpha": enhanced_alpha.mean() > 0,
        "beats_baseline": pd.isna(baseline_mean) or enhanced_alpha.mean() > baseline_mean,
        "positive_expectancy": enhanced_alpha.mean() > 0,
        "drawdown_not_worse": drawdown_ok,
        "regime_consistency": regime_ok,
    }
    if all(gates.values()):
        return "READY FOR OUT-OF-SAMPLE REVIEW", json.dumps(gates, sort_keys=True)
    return "RECALIBRATION CANDIDATE", json.dumps(gates, sort_keys=True)


def decision_matrix_table(labelled):
    rows = []
    for partition in ("calibration", "holdout_locked"):
        sample = labelled[labelled.sample_partition == partition]
        for baseline in ("BUY", "WAIT", "AVOID"):
            for enhanced in ("BUY", "WAIT", "AVOID"):
                rows.append({
                    "partition": partition,
                    "baseline_decision": baseline,
                    "enhanced_decision": enhanced,
                    "predictions": int((
                        (sample.baseline_decision == baseline)
                        & (sample.enhanced_decision == enhanced)
                    ).sum()),
                })
    return pd.DataFrame(rows)


def write_report(labelled, performance, model_performance, buckets, risk,
                 options_control, regimes, components, portfolio_fit,
                 disagreements, decision_matrix, integrity_errors,
                 output_dir=OUTPUT_DIR):
    output_dir.mkdir(parents=True, exist_ok=True)
    coverage = []
    for partition in ("calibration", "holdout_locked"):
        sample = labelled[labelled.sample_partition == partition]
        coverage.append({
            "partition": partition, "predictions": len(sample),
            "execution_eligible_pct": sample.execution_eligible.mean() * 100 if len(sample) else np.nan,
            "options_pct": sample.options_available.mean() * 100 if len(sample) else np.nan,
            "options_partial_pct": sample.options_partial.mean() * 100 if len(sample) else np.nan,
            "portfolio_fit_pct": sample.portfolio_fit_available.mean() * 100 if len(sample) else np.nan,
            **{f"matured_{h}d": int((sample[f'outcome_status_{h}d'] == 'matured').sum()) for h in HORIZONS},
        })
    coverage = pd.DataFrame(coverage)
    def markdown(frame):
        if frame.empty:
            return "_No observations._"
        text = frame.to_csv(index=False).strip().splitlines()
        return "```csv\n" + "\n".join(text) + "\n```"
    verdict, verdict_reason = validation_verdict(labelled, risk)
    report = f"""# Enhanced Scoring forward validation

Generated: {dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}

## Data coverage

{markdown(coverage)}

## Gross, net and benchmark alpha

{markdown(performance)}

## Baseline versus Enhanced

{markdown(model_performance)}

## Risk-adjusted event-study metrics

{markdown(risk)}

## Score buckets — net alpha versus SPY

{markdown(buckets)}

## Options availability/control cohort

{markdown(options_control)}

Availability is reported separately from the formula value. Missing options
data is never classified as an observed score of 50.

## Portfolio Fit cohorts

{markdown(portfolio_fit)}

## Component contribution and redundancy

{markdown(components)}

Incremental R² is intentionally withheld until at least 30 complete matured
observations are available; this avoids unstable attribution on tiny samples.

## Baseline / Enhanced decision disagreements

{markdown(disagreements)}

## BUY / WAIT / AVOID transition matrix

{markdown(decision_matrix)}

## Market regimes

{markdown(regimes)}

## Method constraints

- Signal entry is the ask captured at signal time, otherwise the captured last price.
- No later price is permitted to replace signal entry.
- Later adjusted-price factors may mechanically normalize splits/dividends.
- Costs include estimated IBKR commission, captured spread, estimated slippage and FX.
- Calibration and locked holdout are never pooled for threshold or weight selection.
- This evaluator does not optimize weights and cannot change BUY/WAIT/AVOID.
- Options N/A and Portfolio Fit N/A remain missing observations, never observed 50 scores.

## Integrity

- Errors: **{len(integrity_errors)}**
- Details: `{json.dumps(integrity_errors, ensure_ascii=False)}`

## Preliminary verdict

**{verdict}**

Reason: `{verdict_reason}`

Promotion requires positive and robust **net excess return**, acceptable
expectancy/drawdown and consistency across regimes in the locked holdout.
"""
    (output_dir / "forward_validation_report.md").write_text(report, encoding="utf-8")
    coverage.to_csv(output_dir / "coverage.csv", index=False)
    performance.to_csv(output_dir / "performance.csv", index=False)
    buckets.to_csv(output_dir / "score_buckets_forward.csv", index=False)
    risk.to_csv(output_dir / "risk_metrics.csv", index=False)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ledger", default=str(shadow_validation.LEDGER_PATH))
    parser.add_argument("--output", default=str(OUTPUT_DIR))
    parser.add_argument("--offline", action="store_true", help="Generate pending coverage without downloading outcomes")
    args = parser.parse_args()
    snapshots = shadow_validation.load_ledger(args.ledger)
    integrity_errors = shadow_validation.validate_ledger(snapshots)
    official_snapshots = [
        snapshot for snapshot in snapshots
        if snapshot.get("validation_phase") == "official_shadow"
    ]
    flat = flatten_ledger(official_snapshots)
    labelled = flat if args.offline or flat.empty else label_matured_predictions(flat)
    if flat.empty:
        output = Path(args.output)
        output.mkdir(parents=True, exist_ok=True)
        shadow_validation.generate_readiness_report(
            output / "forward_validation_report.md", args.ledger
        )
        empty_outputs = {
            "labelled_predictions.csv": ["snapshot_id", "recorded_at", "symbol"],
            "coverage.csv": ["partition", "predictions"],
            "performance.csv": ["partition", "horizon", "metric", "n"],
            "model_performance.csv": ["partition", "horizon", "model"],
            "score_buckets_forward.csv": ["partition", "horizon", "score", "bucket", "n"],
            "risk_metrics.csv": ["partition", "model", "days"],
            "options_control.csv": ["partition", "options_cohort", "options_data_quality", "predictions"],
            "market_regimes_forward.csv": ["partition", "market_regime", "model", "n"],
            "component_analysis.csv": ["partition", "horizon", "component", "n"],
            "portfolio_fit_analysis.csv": ["partition", "cohort", "predictions"],
            "decision_disagreements.csv": ["snapshot_id", "recorded_at", "symbol"],
            "decision_matrix.csv": ["partition", "baseline_decision", "enhanced_decision", "predictions"],
        }
        for filename, columns in empty_outputs.items():
            pd.DataFrame(columns=columns).to_csv(output / filename, index=False)
        (output / "integrity_report.json").write_text(json.dumps({
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "official_snapshots": 0,
            "errors": integrity_errors,
            "status": "PASS" if not integrity_errors else "FAIL",
        }, indent=2), encoding="utf-8")
        return
    if args.offline:
        pending_columns = {}
        for horizon in HORIZONS:
            pending_columns[f"outcome_status_{horizon}d"] = "pending"
            for prefix in (
                "gross_return_pct", "net_return_pct", "total_cost_pct",
                "mae_pct", "mfe_pct", "path_max_drawdown_pct",
                "path_volatility_pct", "spy_return_pct", "qqq_return_pct",
                "sector_return_pct", "cash_return_pct",
                "gross_alpha_spy_pct", "net_alpha_spy_pct",
                "gross_alpha_qqq_pct", "net_alpha_qqq_pct",
                "gross_alpha_sector_pct", "net_alpha_sector_pct",
                "gross_alpha_cash_pct", "net_alpha_cash_pct",
            ):
                pending_columns[f"{prefix}_{horizon}d"] = np.nan
        labelled = pd.concat(
            [labelled, pd.DataFrame(pending_columns, index=labelled.index)],
            axis=1,
        )
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    labelled.to_csv(output / "labelled_predictions.csv", index=False)
    performance, buckets = performance_tables(labelled)
    model_performance = model_performance_table(labelled)
    options_control = options_control_table(labelled)
    regimes = regime_table(labelled)
    risk = risk_table(labelled)
    components = component_analysis_table(labelled)
    portfolio_fit = portfolio_fit_table(labelled)
    disagreements = decision_disagreement_table(labelled)
    decision_matrix = decision_matrix_table(labelled)
    write_report(
        labelled, performance, model_performance, buckets, risk,
        options_control, regimes, components, portfolio_fit, disagreements,
        decision_matrix, integrity_errors, output,
    )
    model_performance.to_csv(output / "model_performance.csv", index=False)
    options_control.to_csv(output / "options_control.csv", index=False)
    regimes.to_csv(output / "market_regimes_forward.csv", index=False)
    components.to_csv(output / "component_analysis.csv", index=False)
    portfolio_fit.to_csv(output / "portfolio_fit_analysis.csv", index=False)
    disagreements.to_csv(output / "decision_disagreements.csv", index=False)
    decision_matrix.to_csv(output / "decision_matrix.csv", index=False)
    (output / "integrity_report.json").write_text(json.dumps({
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "official_snapshots": len(official_snapshots),
        "errors": integrity_errors,
        "status": "PASS" if not integrity_errors else "FAIL",
    }, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
