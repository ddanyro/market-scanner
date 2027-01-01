"""Private monthly results and order risk. No persistence or broker calls."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from bvb_cache import trading_day as bvb_trading_day
from swing_model import _US_CLOSED
from market_scanner_analysis import _broker_account_kind, _broker_history_date
from portfolio_identity import text
from swing_v2 import num
from volatility_metrics import positive_number


def _last_session(day, kind):
    while True:
        if kind == "tradeville":
            if bvb_trading_day(day):
                return day
        elif day.weekday() < 5 and day.strftime("%m-%d") not in _US_CLOSED.get(day.year, ()):
            return day
        day -= timedelta(days=1)


def _tradeville_results(account, first, today, *, historical=False):
    series = {}
    for point in account.get("adjusted_nav_history") or []:
        day = _broker_history_date(point.get("date"))
        if day and day <= today and point.get("currency") == "EUR":
            series[day] = num(point.get("nav"))
    baseline = max((day for day in series if day < first), default=None)
    if not baseline or (first - baseline).days > 7 or series[baseline] is None:
        raise ValueError("lipsește soldul ajustat de la sfârșitul lunii trecute")
    if historical and baseline < _last_session(first - timedelta(days=1), "tradeville"):
        raise ValueError("lipsește valoarea ajustată de deschidere")
    return {day: (value - series[baseline], "istoric ajustat")
            for day, value in series.items() if day >= first and value is not None}


def _historic_period(periods, first, end):
    """Rebase daily cumulative IBKR returns to the prior month-end NAV."""
    best = {}
    latest = first - timedelta(days=1)
    for key in ("1Y", "YTD"):
        period = periods.get(key) or {}
        if period.get("frequency") != "D":
            continue
        days, nav, cps = (period.get(k) or [] for k in ("dates", "nav", "cps"))
        if not days or not len(days) == len(nav) == len(cps):
            continue
        dates = [_broker_history_date(d) for d in days]
        if None in dates or dates != sorted(set(dates)):
            continue
        indices = [i for i, day in enumerate(dates) if first <= day <= end]
        if not indices or indices[0] == 0 or (end - dates[indices[-1]]).days > 4:
            continue
        base = indices[0] - 1
        if dates[base] < _last_session(first - timedelta(days=1), "ibkr"):
            continue
        initial = num(cps[base])
        if initial is None or initial <= -1:
            continue
        returns = [num(cps[i]) for i in indices]
        if None in returns:
            continue
        if dates[indices[-1]] <= latest:
            continue
        latest = dates[indices[-1]]
        best = dict(frequency="D", start_date=days[base], start_nav=nav[base],
                    dates=[days[i] for i in indices], nav=[nav[i] for i in indices],
                    cps=[(1 + r) / (1 + initial) - 1 for r in returns])
    return best


def _ibkr_results(account, performance, first, today, *, historical=False):
    results = {}
    # Exact month-to-date Flex with an explicit net transfer amount.
    report = account.get("flex_monthly") or {}
    end = _broker_history_date(report.get("end"))
    amount = num(report.get("pnl_eur"))
    if (amount is not None and _broker_history_date(report.get("start")) == first
            and end and first <= end <= today):
        results[end] = (amount, "Flex")
    records = performance.get("accounts") or {}
    record = records.get(str(account.get("account_id", ""))) or {}
    periods = record.get("periods") or {}
    period = _historic_period(periods, first, today) if historical else periods.get("MTD") or {}
    if historical:
        cached = record.get("closed_month") or {}
        last = _broker_history_date((period.get("dates") or [None])[-1])
        if last and last < _last_session(today, "ibkr") and cached.get("end") == today.isoformat():
            period = cached["period"]
    if (performance.get("portfolio_measure") != "TWR" or record.get("base_currency") != "EUR"
            or period.get("frequency") != "D"):
        return results, "lipsește raportul lunar IBKR în EUR"
    base = positive_number(period.get("start_nav"))
    start = _broker_history_date(period.get("start_date"))
    days, values, returns = (period.get(k) or [] for k in ("dates", "nav", "cps"))
    if (not base or not start or not first - timedelta(days=7) <= start <= first
            or not days or not len(days) == len(values) == len(returns)):
        return results, "seria lunară IBKR este incompletă"
    # Cumulative time-weighted returns are not money P&L. A transfer breaks
    # this identity. Do not use the residual or extrapolate through it.
    previous = first - timedelta(days=1)
    for stamp, value, rate in zip(days, values, returns):
        day = _broker_history_date(stamp)
        nav, twr = positive_number(value), num(rate)
        if not day or not previous < day <= today or not nav or twr is None:
            return results, "ședințe IBKR lipsă sau invalide"
        if abs(nav - base * (1 + twr)) > 0.02:
            if end in results and end == _broker_history_date(days[-1]):
                return results, ""
            return results, "soldul și randamentul diferă. Lipsește raportul Flex cu transferuri"
        results.setdefault(day, (nav - base, "PortfolioAnalyst"))
        previous = day
    return results, ""


def preserve_ibkr_close(payload, previous):
    """Keep a reconciled month separately from live broker series after a rollback."""
    current = payload.get("account_performance") or {}
    prior = previous.get("account_performance") or {}
    if not current or not prior:
        return
    try:
        def local_day(data):
            stamp = datetime.fromisoformat(data["fetched_at"].replace("Z", "+00:00"))
            return stamp.astimezone(ZoneInfo("Europe/Bucharest")).date()

        end = local_day(payload).replace(day=1) - timedelta(days=1)
        if local_day(previous) <= end:
            return  # An intraday observation on the last day is not a close.
    except (KeyError, ValueError, AttributeError, TypeError):
        return
    first = end.replace(day=1)
    closing = _last_session(end, "ibkr")
    for account in payload.get("accounts") or []:
        key = text(account.get("account_id"))
        if not key or account.get("base_currency") != "EUR":
            continue
        try:
            record = current["accounts"][key]
            older = prior["accounts"][key]
            # Validate both series without borrowing Flex data from another snapshot.
            identity = {"account_id": key}
            live, error = _ibkr_results(identity, current, first, end, historical=True)
            if error or not live or max(live) >= closing:
                continue
            saved, error = _ibkr_results(identity, prior, first, end, historical=True)
            if error or not saved or max(saved) < closing:
                continue
            if any(day not in saved or abs(saved[day][0] - value) > 0.02
                   for day, (value, _) in live.items()):
                continue
            # Rebase the entire period together. Never splice cumulative returns.
            source = _historic_period(older["periods"], first, end)
            if _broker_history_date(source["dates"][-1]) < closing:
                source = older["closed_month"]["period"]
            record["closed_month"] = {"end": end.isoformat(), "period": source}
        except (KeyError, AttributeError, TypeError, ValueError, ArithmeticError):
            continue


def monthly_result(liquidity, data, today, *, warnings=None, historical=False, daily=None, breakdown=None):
    """Reconcile accounts on a common day. Same-day cached graphs can support a separate simulation."""
    if not data or liquidity.get("privacy_mode") != "exact":
        return None, None, [], ["P&L lunar incomplet · lipsesc istoricele conturilor"]
    accounts = data.get("accounts") or []
    statuses = liquidity.get("accounts") or []
    if len(accounts) != len(statuses):
        return None, None, [], ["P&L lunar incomplet · conturile nu corespund istoricului"]
    first = today.replace(day=1)
    histories, errors = [], []
    closing_days = []
    seen = set()
    for account, status in zip(accounts, statuses):
        kind = _broker_account_kind(account)
        label = status.get("label") or kind.upper()
        identity = (kind, text(account.get("account_id")) or label)
        try:
            if identity in seen or not kind or text(status.get("account_id")) != text(account.get("account_id")):
                raise ValueError("cont duplicat sau neidentificat")
            seen.add(identity)
            if account.get("base_currency") != "EUR":
                raise ValueError("lipsește istoricul în EUR")
            if kind == "tradeville":
                series = _tradeville_results(account, first, today, historical=historical)
                problem = "lipsește istoricul ajustat din luna curentă"
            else:
                performance = data.get("account_performance") or {}
                series, problem = _ibkr_results(account, performance, first, today, historical=historical)
                if problem and series and (series[max(series)][1] != "Flex" or max(series) < today):
                    if historical:
                        raise ValueError(problem)
                    errors.append(f"{label} · {problem}")
            if not series:
                raise ValueError(problem)
            if historical:
                # Closed month: each broker must cover its own last session.
                # A holiday at one exchange must not drop the other's final day.
                last_day = max(series)
                if last_day < _last_session(today, kind):
                    raise ValueError("lipsește închiderea lunii")
                value, source = series[last_day]
                series[today] = (value, f"{source} · {last_day:%d.%m.%Y}")
            elif status.get("stale", True):
                errors.append(f"{label} · sold neactualizat")
            elif (account.get("history_metadata") or {}).get("stale"):
                if (warnings is not None and kind == "tradeville" and max(series) == today
                        and account.get("summary_source") == "current_portfolio"):
                    warnings.append(f"{label} · sold actual, istoric din cache pentru {today:%d.%m.%Y}")
                else:
                    errors.append(f"{label} · istoric neactualizat, ultima zi {max(series):%d.%m.%Y}")
            closing_days.append(last_day if historical else None)
            histories.append((label, series))
        except ValueError as exc:
            errors.append(f"P&L lunar incomplet · {label} · {exc}")
    has_ibkr = any(kind == "ibkr" for kind, _ in seen)
    has_tradeville = sum(kind == "tradeville" for kind, _ in seen) >= 2
    if not has_ibkr:
        errors.append("P&L lunar incomplet · lipsește IBKR")
    if not has_tradeville:
        errors.append("P&L lunar incomplet · lipsesc date pentru unul sau ambele conturi Tradeville")
    if len(histories) != len(accounts) or not has_ibkr or not has_tradeville:
        return None, None, [], errors
    common = set.intersection(*(set(series) for _, series in histories))
    if not common:
        return None, None, [], errors + ["P&L lunar incomplet · nu există o zi comună în luna curentă"]
    if daily is not None:
        for day in sorted(common):
            daily[day] = round(sum(series[day][0] for _, series in histories), 2)
    last = max(common)
    if (today - last).days > 4 or last < min(max(series) for _, series in histories):
        errors.append(f"Ultima zi comună de raportare este {last:%d.%m.%Y}. Actualizează istoricele.")
    amounts, notes = [], []
    for (label, series), closing_day in zip(histories, closing_days):
        value, source = series[last]
        if breakdown is not None:
            breakdown.append((label, value, closing_day or last))
        amounts.append(value)
        formatted = f"{value:+.2f}".replace(".", ",")
        notes.append(f"{label} · {formatted} € · {source}")
    return round(sum(amounts), 2), last, notes, errors


def instrument(item, rows):
    """Avoid matching a Romanian holding against a US namesake."""
    code = text(item.get("symbol")).upper()
    currency = text(item.get("currency")).upper()
    local = currency == "RON" or "BVB" in text(item.get("market")).upper()
    if "." not in code and (local or (not currency and item.get("broker") == "Tradeville" and code + ".RO" in rows)):
        if code + ".RO" in rows or text(rows.get(code, {}).get("Currency")).upper() != "RON":
            code += ".RO"
    row = rows.get(code, {})
    if currency and text(row.get("Currency")).upper() not in ("", currency):
        row = {}
    sector = next((s for s in (text(item.get("sector")), text(row.get("Sector")))
                   if s.lower() not in ("", "-", "unknown", "n/a")), None)
    return code, row, sector, currency or text(row.get("Currency")).upper()


def pending_exposure(orders, rows, rates, policy, today, held, sectors, *, warnings=None):
    costs, errors, notes = {}, [], []
    total, simulated = 0.0, 0.0
    unknown, missing_stop = False, []
    manual = positive_number(policy.get("pending_risk")) if orders else None
    for order in orders:
        code, row, sector, currency = instrument(order, rows)
        held.add(code)
        fx = positive_number(rates.get(currency))
        # For stop-limit BUY use the ceiling, not the activation threshold.
        price = positive_number(order.get("limit_price")) or positive_number(order.get("effective_order_price"))
        qty = positive_number(order.get("quantity"))
        broker = order.get("broker")
        fields = (("moneda", currency), ("cursul", fx), ("prețul", price),
                  ("cantitatea", qty), ("brokerul", broker), ("sectorul", sector))
        missing = [name for name, value in fields if not value]
        if missing:
            errors.append(f"BUY {code} · " + ("lipsește " if len(missing) == 1 else "lipsesc ") + ", ".join(missing))
        if not (price and fx and qty and broker):
            unknown = True
            continue
        amount = price * fx * qty
        costs[broker] = costs.get(broker, 0) + amount
        sectors[sector] = sectors.get(sector, 0) + amount
        # A BUY stop triggers entry. Only a linked protective SELL covers it.
        stop = positive_number(order.get("protective_stop"))
        if stop and stop < price:
            total += (price - stop) * fx * qty
            continue
        missing_stop.append(code)
        observed = _broker_history_date(row.get("Market_Data_Observed_At") or (row.get("Swing_V2") or {}).get("session"))
        proposed = positive_number(row.get("Stop_Loss"))  # watchlist values are in EUR
        if (proposed and observed and 0 <= (today - observed).days <= 4
                and row.get("Data_Refresh_Status") != "stale_cache" and proposed < price * fx):
            risk = (price * fx - proposed) * qty
            simulated += risk
            notes.append(f"{code} · risc simulat la stopul propus " + f"{risk:.2f}".replace(".", ",") + " €")
        else:
            unknown = True
    if manual:
        notes.append("Riscul ordinelor BUY a fost introdus manual pentru azi.")
        reserved = max(manual, total)
    else:
        if missing_stop:
            issues = warnings if warnings is not None and not unknown else errors
            issues.append("Fără stop de protecție confirmat pentru BUY " + ", ".join(sorted(set(missing_stop))))
        reserved = None if missing_stop or unknown else round(total, 2)
    estimate = round(total + simulated, 2) if reserved is None and not unknown else None
    return costs, reserved, estimate, notes, errors
