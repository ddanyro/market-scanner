"""Swing V2 research panel. Account-dependent outputs only enter the protected portfolio."""

from datetime import date, datetime, timedelta
from html import escape
import json
import math
import os
from pathlib import Path
import re

import pandas as pd

import etf_rankings
import swing_v2 as model
from swing_v2_budget import instrument, monthly_result, pending_exposure
from swing_trials import current_risk
from swing_replay import _bars, correlated, Rules
from volatility_metrics import positive_number

EVENT_FILE = Path(__file__).with_name("swing_v2_events.json")


def private_policy(today):
    # Never persist this input in watchlist, research ledger, exports or logs.
    policy = json.loads(os.environ.get("SWING_V2_POLICY") or "{}")
    if "target" not in policy and os.environ.get("GITHUB_ACTIONS") != "true":
        local = Path.home() / ".config" / "market-scanner" / "swing_v2_policy.json"
        try:
            target = json.loads(local.read_text(encoding="utf-8")).get("target")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):
            print("[Swing V2] Obiectivul lunar local nu a putut fi citit.")
        else:
            if positive_number(target):
                policy["target"] = positive_number(target)
    if policy.get("as_of") != str(today):
        for key in ("realized", "unrealized_change", "pending_risk"):
            policy.pop(key, None)
    return policy


def _current_result(liquidity, account_data, today, policy, warnings, *, breakdown=None):
    realized = model.num(policy.get("realized"))
    floating = model.num(policy.get("unrealized_change"))
    if realized is not None and floating is not None:
        return realized + floating, today, ["P&L consolidat introdus manual pentru azi."], []
    return monthly_result(liquidity, account_data, today, warnings=warnings, breakdown=breakdown)


def portfolio_pnl_history(snapshot, account_data, today):
    """Daily consolidated EUR results, limited to consecutive reconciled months."""
    liquidity = snapshot.get("account_liquidity") or {}
    months = []
    end = today
    # IBKR supplies daily observations for at most a rolling year.
    for offset in range(13):
        daily = {}
        try:
            monthly_result(liquidity, account_data, end, historical=bool(offset), daily=daily)
            if offset == 0:
                policy = private_policy(today)
                realized = model.num(policy.get("realized"))
                floating = model.num(policy.get("unrealized_change"))
                if realized is not None and floating is not None:
                    daily[today] = round(realized + floating, 2)
        except (TypeError, ValueError, KeyError, AttributeError, ArithmeticError):
            break
        if offset and not daily:
            break  # Never carry gains across a missing or unreconciled month.
        months.append(daily)
        end = end.replace(day=1) - timedelta(days=1)

    points = []
    prior_cents = 0
    for month in reversed(months):
        for day, value in month.items():
            cents = round(value * 100)
            points.append(dict(date=day.isoformat(), mtd=cents, cumulative=prior_cents + cents))
        if month:
            prior_cents = points[-1]["cumulative"]
    return points


def monthly_pnl_card(snapshot, account_data, today):
    liquidity = snapshot.get("account_liquidity") or {}
    previous = today.replace(day=1) - timedelta(days=1)
    panels = []
    for index, end in enumerate((today, previous)):
        breakdown = []
        try:
            if index == 0:
                amount, day, _, errors = _current_result(
                    liquidity, account_data, today, private_policy(today), [], breakdown=breakdown)
            else:
                amount, day, _, errors = monthly_result(
                    liquidity, account_data, end, historical=True, breakdown=breakdown)
        except (TypeError, KeyError, ValueError, AttributeError, ArithmeticError):
            amount, day, errors = None, None, []
        color = ""
        value = "N/D"
        detail = f"Istoric incomplet · {end:%m.%Y}"
        if amount is not None and day:
            color = "positive" if amount >= 0 else "negative"
            value = fmt(amount) + " €"
            detail = f"Până la {day:%d.%m.%Y}" if not index else f"Lună încheiată · {end:%m.%Y}"
        elif any("Flex" in reason for reason in errors):
            detail = "Transferuri IBKR de verificat"
        hidden = " hidden" if index else ""
        summary = f'<span class="value {color}">{value}</span><small>{detail}</small>'
        if breakdown and amount is not None and day:
            tip_id = f"pnl-accounts-{index}"
            rows = []
            for label, result, as_of in breakdown:
                sign = "+" if result > 0 else ""
                tone = "positive" if result >= 0 else "negative"
                rows.append(
                    f'<div class="pnl-line"><span>{escape(str(label))}'
                    f'<small>{as_of:%d.%m.%Y}</small></span>'
                    f'<strong class="{tone}">{sign}{fmt(result)} €</strong></div>'
                )
            summary = (
                f'<button type="button" class="pnl-trigger" aria-describedby="{tip_id}" '
                f'onpointerenter="if(event.pointerType===&apos;mouse&apos;) showPnlAccounts(this)" '
                f'onpointerleave="if(event.pointerType===&apos;mouse&apos;) this.nextElementSibling.hidePopover()" '
                f'onfocus="if(this.matches(&apos;:focus-visible&apos;)) showPnlAccounts(this)" '
                f'onblur="this.nextElementSibling.hidePopover()" '
                f'onclick="showPnlAccounts(this)">{summary}</button>'
                f'<div class="pnl-accounts" popover="auto" id="{tip_id}" role="tooltip">'
                f'<b>P&amp;L pe conturi · {end:%m.%Y}</b>{"".join(rows)}'
                f'<div class="pnl-line"><b>Total fără transferuri</b><strong>{value}</strong></div></div>'
            )
        panels.append(f'<div data-month-panel{hidden}>{summary}</div>')
    return f"""<div class="summary-card monthly-pnl">
        <h3><select aria-label="Luna pentru profit și pierdere"
            onchange="this.closest('.monthly-pnl').querySelectorAll('[data-month-panel]').forEach((p,i)=>p.hidden=i!==this.selectedIndex)">
            <option>P/L luna curentă</option>
            <option>P/L luna trecută</option>
        </select></h3>
        <div aria-live="polite">{''.join(panels)}</div>
    </div>"""


def risk_context(snapshot, rates, policy, rows, today, account_data=None):
    risk, uncovered = current_risk(snapshot)
    rates = dict(rates, EUR=1)
    limit = positive_number(policy.get("loss_limit", 2000))
    tolerance = model.num(policy.get("tolerance", 500))
    budget = positive_number(policy.get("risk", 100))
    pending = snapshot.get("active_buy_orders") or []
    errors, warnings = [], []
    if not limit or not budget or tolerance is None or tolerance < 0:
        raise ValueError("Politică de risc invalidă")
    if uncovered:
        errors.append("Stopuri neconfirmate sau parțiale")
    liquidity = snapshot.get("account_liquidity") or {}
    pnl, pnl_day, notes, missing = _current_result(liquidity, account_data, today, policy, warnings)
    errors.extend(missing)
    sectors, held = {}, set()
    for pos in snapshot.get("positions", []):
        code, _, sector, _ = instrument(pos, rows)
        held.add(code)
        if not sector:
            errors.append(f"{code} · sector necunoscut")
        value = (pos.get("shares") or 0) * (pos.get("current_price_eur") or 0)
        sectors[sector] = sectors.get(sector, 0) + value
    costs, reserved, estimate, order_notes, order_errors = pending_exposure(
        pending, rows, rates, policy, today, held, sectors, warnings=warnings
    )
    errors.extend(order_errors)
    notes.extend(order_notes)
    accounts = []
    if liquidity.get("privacy_mode") == "exact":
        for account in liquidity.get("accounts", []):
            if account.get("stale", True):
                continue
            name = account.get("label", "")
            identity = (name + " " + str(account.get("source"))).lower()
            broker = "Tradeville" if "tradeville" in identity else "IBKR" if "ibkr" in identity else None
            summary = account.get("summary", {})
            fx = positive_number(rates.get(account.get("base_currency")))
            cash = model.num(summary.get("TotalCashValue"))
            available = model.num(summary.get("AvailableFunds"))
            nav = positive_number(summary.get("NetLiquidation"))
            if not broker or not fx or not nav or cash is None or available is None:
                continue
            accounts.append(
                (broker, name, max(0, min(cash, available) * fx - costs.get(broker, 0)), nav * fx)
            )
    # Keep the validated budget unavailable whenever we depend on an estimate.
    room, simulation_room = 0, None
    pending_risk = reserved if reserved is not None else estimate
    if not errors and pnl is not None and pending_risk is not None:
        remaining = max(0, limit + min(0, pnl) - risk - pending_risk)
        if warnings:
            simulation_room = remaining
        else:
            room = remaining
    return dict(
        errors=list(dict.fromkeys(errors + warnings)),
        simulation_room=simulation_room,
        accounts=accounts,
        rates=rates,
        sectors=sectors,
        budget=budget,
        room=room,
        limit=limit,
        tolerance=tolerance,
        target=model.num(policy.get("target")),
        pnl=pnl,
        pnl_day=pnl_day,
        risk=risk,
        reserved=reserved,
        estimated_pending=estimate,
        budget_notes=notes,
        held=held,
        rows=rows,
        today=today,
        fx_shock=max(0, model.num(policy.get("fx_shock", 0.01)) or 0),
    )


def sizes(plan, ctx, liquidity=None, *, simulate=False):
    room = ctx.get("simulation_room") if simulate else ctx["room"]
    if not plan["verdict"].startswith("BUY") or not room:
        return []
    code = plan["symbol"]
    row = ctx["rows"][code]
    fx = positive_number(ctx["rates"].get(plan["currency"]))
    if not fx or code in ctx["held"] or row.get("Sector") in (None, "", "-", "Unknown"):
        return []
    broker = "Tradeville" if plan["currency"] == "RON" else "IBKR"
    rules = Rules()
    try:
        bars = _bars(row, ctx["today"]) if ctx["held"] else {}
        for other in ctx["held"]:
            history = _bars(ctx["rows"][other], ctx["today"])
            if correlated(bars, history, ctx["today"], rules.correlation_limit) is not False:
                return []
    except (KeyError, ValueError, TypeError):
        return []
    if broker == "Tradeville" and not (
        liquidity and liquidity.get("eligible") and positive_number(liquidity.get("position_cap_eur"))
    ):
        return []
    max_sector = sum(a[3] for a in ctx["accounts"]) * rules.sector_pct / 100
    remaining = max_sector - ctx["sectors"].get(row["Sector"], 0)
    allocations = []
    entry = plan["maximum"] or plan["entry"]
    unit = entry * fx * (1 + rules.friction)
    fees = 2 * rules.commission * fx
    loss = unit - plan["stop"] * fx * (1 - rules.friction) + entry * fx * ctx["fx_shock"]
    for owner, label, cash, nav in ctx["accounts"]:
        if broker != owner:
            continue
        cap = min(cash, remaining, nav)
        if broker == "Tradeville":
            cap = min(cap, liquidity["position_cap_eur"])
        budget = min(room, min(ctx["budget"], nav * rules.risk_pct / 100) * plan["exposure"])
        qty = math.floor(min((cap - fees) / unit, (budget - fees) / loss))
        if qty > 0:
            reward = plan["realistic"]["price"] * fx * (1 - rules.friction) - unit
            if reward * qty <= fees:
                continue
            allocations.append(
                dict(
                    account=label,
                    qty=qty,
                    capital=qty * unit + fees / 2,
                    risk=qty * loss + fees,
                    profit=qty * reward - fees,
                )
            )
    return allocations


def calendar_records(calendar, day):
    result = []
    patterns = {
        "CPI": "CPI|consumer price",
        "PPI": "PPI|producer price",
        "PCE": "PCE|personal consumption",
        "NFP": "NFP|non.?farm",
        "FOMC": "FOMC|Fed Interest Rate",
    }
    for item in calendar:
        for kind, pattern in patterns.items():
            if re.search(pattern, str(item.get("name")), re.I):
                result.append(
                    dict(kind=kind, known=day, date=str(item.get("datetime"))[:10], symbol="*")
                )
    return result


def market_day(context, ro):
    value = ((context.get("tvbetetf") or {}).get("observed_at") if ro else context.get("day"))
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return ""


# Only market fields may leave a broker row. Keep accounts, positions and orders
# out of the shared research universe, charts and forward ledger.
_POSITION_FIELDS = (
    "History_Ticker", "Currency", "Contract_ID", "Company_Name", "Sector",
    "Swing_V2", "Swing_V2_Diagnostics", "Swing_Closed_Through", "Technical_Events", "Price_Native",
    "Next_Earnings_Date", "Earnings_Status", "Data_Refresh_Status",
    "Market_Data_Observed_At", "Market_Data_Source", "Chart_OHLC",
    "Chart_EUR_Per_Native", "BVB_Metadata", "Liquidity_Observations_20D",
    "Active_Days_20D", "Median_Turnover_20D_RON", "Relative_Volume_20D",
)


def _listing(row):
    code = str(row.get("Ticker") or row.get("Symbol") or "").strip().upper()
    if code and row.get("Currency") == "RON" and not code.endswith(".RO"):
        code += ".RO"
    return code


def stock_rows(state):
    """One observation per supported listing. Prefer the watchlist on equal sessions."""
    selected = {}
    ranks = {}
    for section in ("watchlist", "external_buy_research", "portfolio"):
        for raw in state.get(section) or []:
            code = _listing(raw)
            if not code or raw.get("Currency") != ("RON" if code.endswith(".RO") else "USD"):
                continue
            if section == "portfolio":
                row = {key: raw[key] for key in _POSITION_FIELDS if key in raw}
                liquidity = raw.get("Swing_V2_Liquidity") or {}
                row.update({key: liquidity[key] for key in _POSITION_FIELDS if key in liquidity})
                row["Decision"] = "—"
            else:
                row = raw
            row = dict(row, Ticker=code)
            session = _session(row.get("Swing_V2") or {})
            confirmed = row.get("History_Ticker") == code
            rank = (confirmed, bool(session) and row.get("Data_Refresh_Status") != "stale_cache",
                    session or date.min, model.num(row.get("_cached_at")) or 0)
            if code not in ranks or rank > ranks[code]:
                if section != "watchlist":
                    row["_v2_local_chart"] = True
                selected[code], ranks[code] = row, rank
    return list(selected.values())


def _aligned_row(state, row):
    patch = (state.get("swing_v2_aligned") or {}).get(row.get("Ticker"))
    if not patch or patch["currency"] != row.get("Currency"):
        return row
    if patch.get("contract") and model.num(row.get("Contract_ID")) != patch["contract"]:
        return row
    f = patch["features"]
    if f["session"] <= (row.get("Swing_V2") or {}).get("session", ""):
        return row
    # Native prices for V2 only. Keep the scanner and broker records untouched.
    return dict(row, Swing_V2=f, Price_Native=f["price"], Market_Data_Source=patch["source"],
                Market_Data_Observed_At=f["session"], Swing_Closed_Through=f["session"],
                Chart_OHLC=patch["bars"], Chart_EUR_Per_Native=1, Data_Refresh_Status="aligned")


def _session(features):
    try:
        return date.fromisoformat(features["session"])
    except (ValueError, TypeError, KeyError):
        return None


class AnalysisHistory:
    """Display-only results keyed by listing, outside the research ledger."""

    def __init__(self, previous):
        self.previous = previous
        self.saved = {}
        self.notes = {}

    def prior(self, key, identity):
        old = self.previous.get(key, {})
        return old if old.get("identity") == identity else {}

    def update(self, key, identity, market, session, plans, reason=""):
        if reason:
            old = self.prior(key, identity)
            if old:
                self.saved[key] = old
                if old["plans"]:
                    self.notes[key] = (market, old, reason)
            return
        self.notes.pop(key, None)
        self.saved[key] = dict(identity=identity, session=session, plans=[
            {field: p[field] for field in ("symbol", "strategy", "score", "currency", "entry", "stop")}
            for p in plans
        ])

    def html(self):
        groups = {}
        for key, (market, record, reason) in sorted(self.notes.items()):
            stamp = date.fromisoformat(record["session"]).strftime("%d.%m.%Y")
            rows = groups.setdefault(market, [])
            for p in record["plans"]:
                strategy = model.LABELS.get(p["strategy"], p["strategy"])
                rows.append(f'<li><b>{text(p["symbol"])} · {stamp}</b> · {text(strategy)} · '
                            f'scor {p["score"]}/100 · intrare {fmt(p["entry"])} · '
                            f'stop {fmt(p["stop"])} {text(p["currency"])}<br>'
                            f'<small>{text(reason)}</small></li>')
        return "".join(
            f'<details class="v2-archive" data-context="{market}"><summary>'
            f'Ultima analiză validă · {market} · {len(rows)} scenarii istorice</summary>'
            '<p>Actualizare incompletă. Nivelurile de mai jos sunt istorice și nu reprezintă '
            'semnale active.</p><ul>' + "".join(rows) + '</ul></details>'
            for market, rows in groups.items()
        )


def collect(state, market, bvb, now, calendar=(), extra=(), intraday=None, *, retail=False, history=None):
    today = now.date()
    rows = (state.get("watchlist") or []) if retail else stock_rows(state)
    events = json.loads(EVENT_FILE.read_text()) + list(extra) + calendar_records(calendar, str(today))
    all_plans = []
    by_market = {name: dict(scanned=0, missing=0, stale=0) for name in ("SUA", "BVB")}
    exclusions = {name: {} for name in by_market}
    for row in rows:
        row = _aligned_row(state, row)
        symbol = row.get("Ticker", "")
        ro = symbol.endswith(".RO")
        market_name = "BVB" if ro else "SUA"
        expected = "RON" if ro else "USD"
        if not retail and row.get("Currency") != expected:
            if history and not row.get("Currency"):
                history.update(symbol, expected, market_name, None, [], "Monedă neconfirmată.")
            continue
        counts = by_market[market_name]
        f = row.get("Swing_V2") or {}
        session = _session(f)
        old = history.prior(symbol, row["Currency"]) if history else {}
        reason = ""
        if row.get("History_Ticker") != symbol:
            reason = "Listare neconfirmată."
        elif not session:
            diagnostics = row.get("Swing_V2_Diagnostics") or {}
            reason = model.HISTORY_REASONS.get(diagnostics.get("reason"), "Date tehnice incomplete sau neconfirmate")
        elif row.get("Data_Refresh_Status") == "stale_cache":
            reason = "Actualizarea cotației a eșuat."
        elif not today - timedelta(days=4) <= session <= today:
            reason = "Ședința nu este actuală."
        elif old and f["session"] < old["session"]:
            reason = "Sursa a returnat o ședință anterioară."
        if reason:
            counts["stale" if session else "missing"] += 1
            exclusions[market_name].setdefault(reason.rstrip("."), []).append(symbol)
            if history:
                history.update(symbol, row["Currency"], market_name, None, [], reason)
            continue
        counts["scanned"] += 1
        ctx = bvb if ro else market
        day = market_day(ctx, ro)
        mismatch = ""
        if day and day != f["session"]:
            benchmark = "TVBETETF" if ro else "piața SUA"
            mismatch = (f"{symbol} · {session:%d.%m.%Y} · {benchmark} · "
                        f"{date.fromisoformat(day):%d.%m.%Y} · ședințe diferite")
            ctx = dict(regime="UNKNOWN", reason=mismatch)
        elif not ctx.get("regime") or not day:
            ctx = dict(regime="UNKNOWN", reason="Lipsește data reperului de piață.")
        source = state.get("swing_v2_sources", {}).get(symbol, {})
        recent = list(events) + source.get("events", [])
        if row.get("Next_Earnings_Date"):
            recent.append(
                dict(
                    kind="earnings",
                    symbol=symbol,
                    date=str(row["Next_Earnings_Date"])[:10],
                    known=str(today),
                )
            )
        profile = model.volume_profile((intraday or {}).get(symbol), f["session"], ro)
        if not profile and source.get("session") == f["session"]:
            profile = source.get("profile", {})
        ev = model.event_context(recent, symbol, str(today), row["Currency"], profile)
        if f["session"] != str(today):
            prior = model.event_context(recent, symbol, f["session"], row["Currency"], profile)
            ev["distorted"] = prior["distorted"]
            ev["flags"] = list(dict.fromkeys(ev["flags"] + prior["flags"]))
        if not source.get("news_checked") or source.get("known") != str(today):
            ev["flags"].append("Știri corporative neverificate azi")
        if row.get("Earnings_Status") == "UNKNOWN":
            ev["flags"].append("Data raportării neconfirmată")
        te = model.technical(row.get("Technical_Events"), f["session"])
        try:
            scenarios = model.evaluate(f, ctx, row.get("Sector"), ev, te, ro)
        except (KeyError, ValueError, TypeError, ArithmeticError, IndexError):
            if not history:
                raise
            history.update(symbol, row["Currency"], market_name, None, [], "Date tehnice incomplete.")
            exclusions[market_name].setdefault("Date tehnice incomplete", []).append(symbol)
            counts["scanned"] -= 1
            counts["missing"] += 1
            continue
        start = len(all_plans)
        for p in scenarios:
            p.update(
                symbol=symbol,
                currency=row["Currency"],
                session=f["session"],
                company=row.get("Company_Name") or symbol,
                decision=row.get("Decision"),
                session_mismatch=mismatch,
                aligned_source=row.get("Market_Data_Source") if row.get("Data_Refresh_Status") == "aligned" else "",
                timestamp=row.get("Market_Data_Observed_At") or f["session"],
                current=model.num(row.get("Price_Native")) or f["price"],
                features=f,
                technical=te,
                profile=profile,
            )
            all_plans.append(p)
        if history:
            reason = mismatch or ("Regimul pieței nu poate fi confirmat." if ctx["regime"] == "UNKNOWN" else "")
            history.update(symbol, row["Currency"], market_name, f["session"], all_plans[start:], reason)
    stats = {key: sum(counts[key] for counts in by_market.values()) for key in ("scanned", "missing", "stale")}
    stats["by_market"] = by_market
    stats["exclusions"] = exclusions
    return sorted(all_plans, key=lambda x: (not x["verdict"].startswith("BUY"), -x["score"])), stats


def record(state, plans, market, now):
    """First observation is immutable. Retain disappeared names and mark missing follow-up."""
    ledger = state.setdefault("swing_v2_history", [])
    seen = {(p["symbol"], p["strategy"], p["session"]) for p in ledger}
    keep = (
        "symbol",
        "currency",
        "sector",
        "strategy",
        "session",
        "regime",
        "blocked",
        "entry",
        "stop",
        "targets",
        "maximum",
        "alternatives",
        "realistic",
        "noise",
        "verdict",
        "score",
        "coverage",
        "parts",
        "decision",
    )
    # Retain historical membership even after a ticker disappears from the scanner.
    universe = state.setdefault("swing_v2_universe", {})
    changed = str(now.date()) not in universe
    rows = stock_rows(state)
    if changed:
        universe[str(now.date())] = sorted(r["Ticker"] for r in rows)
    for p in plans:
        key = (p["symbol"], p["strategy"], p["session"])
        if key not in seen:
            seen.add(key)
            ledger.append(dict({k: p[k] for k in keep}, first_seen=now.isoformat()))
            changed = True
    store = state.setdefault("swing_v2_bars", {})
    active = {p["symbol"] for p in ledger if (now.date() - date.fromisoformat(p["session"])).days <= 65}
    for row in rows:
        if row.get("Ticker") not in active or row.get("History_Ticker") != row.get("Ticker"):
            continue
        try:
            row = _aligned_row(state, row)
            bars = _bars(row, date.fromisoformat(row["Swing_Closed_Through"]))
        except (KeyError, TypeError, ValueError):
            continue
        history = store.setdefault(row["Ticker"], {})
        for d, bar in bars.items():
            if str(d) not in history:
                history[str(d)] = list(bar)
                changed = True
    for k, data in market.get("benchmarks", {}).items():
        history = state.setdefault("swing_v2_benchmarks", {}).setdefault(k, {})
        for d, b in data.items():
            if d not in history:
                history[d] = b
                changed = True
    return changed


def fmt(x, digits=2):
    if num_is_missing(x):
        return "—"
    return f"{float(x):.{digits}f}".replace(".", ",")


def num_is_missing(x):
    return model.num(x) is None


def pct(x):
    return "—" if num_is_missing(x) else fmt(100 * x) + "%"


def text(x):
    return escape(str(x or "—"))


GROUPS = {
    "buy": "Semnale de cumpărare",
    "watch": "De urmărit",
    "blocked": "Blocate",
    "avoid": "De evitat",
}
VERDICTS = {
    "BUY NOW": "Intrare acum",
    "BUY ON BREAKOUT": "La depășire",
    "BUY ON RETEST": "La retestare",
    "BUY ON PULLBACK": "La retragere",
    "WATCH": "De urmărit",
    "AVOID": "De evitat",
}
REGIME_LABELS = {
    "FAVORABLE": "Favorabilă", "SELECTIVE": "Selectivă", "DEFENSIVE": "Defensivă",
    "PANIC": "Panică", "RECOVERY": "În revenire", "OVEREXTENDED": "Supraîncălzită",
    "UNKNOWN": "Date insuficiente",
}
SCORE_LABELS = {
    "setup": "Configurație", "relative": "Forță relativă", "reward": "Câștig / risc",
    "events": "Semnale tehnice", "volume": "Volum", "sector": "Sector",
    "regime": "Piață", "catalyst": "Catalizatori", "execution": "Execuție",
}


def _group(p):
    if p["blocked"]:
        return "blocked"
    return {"WATCH": "watch", "AVOID": "avoid"}.get(p["verdict"], "buy")


def _price(value):
    return fmt(value, 4).rstrip("0").rstrip(",") if not num_is_missing(value) else "—"


def _quote_time(raw):
    try:
        stamp = datetime.fromisoformat(str(raw))
    except ValueError:
        return str(raw or "—")
    if len(str(raw)) == 10:
        return stamp.strftime("%d.%m.%Y")
    return stamp.strftime("%d.%m.%Y, %H:%M %Z").strip()


def _metrics(items):
    return '<dl class="v2-metrics">' + "".join(
        f"<div><dt>{text(key)}</dt><dd>{text(value)}</dd></div>" for key, value in items
    ) + "</dl>"


def _explanation(p):
    # Describe existing verdicts. Never infer a new verdict from the score.
    if p["blocked"]:
        return {
            "RECOVERY": "Forță relativă insuficientă în revenire",
            "UNKNOWN": p.get("session_mismatch") or "Date de piață insuficiente",
            "DEFENSIVE": "Piață defensivă",
            "PANIC": "Panică în piață",
        }.get(p["regime"], "Filtrul pieței blochează intrarea")
    if p["verdict"] == "AVOID":
        if "Distanța structurală la stop depășește 10%" in p["cautions"]:
            return "Stop la peste 10% de intrare"
        return "Eveniment corporativ cu risc"
    if p["verdict"] == "WATCH":
        if "Ținta realistă nu confirmă 2R" in p["cautions"]:
            return "Câștig sub dublul riscului" if p["realistic"] else "Lipsește o țintă realistă"
        if "Lipsește reperul de forță relativă" in p["cautions"]:
            return "Forță relativă neconfirmată"
        if p["strategy"] == "breakout" and "Volum potențial distorsionat" in p["cautions"]:
            return "Volumul nu confirmă depășirea"
        return "Confirmare insuficientă"
    return {
        "BUY NOW": "Condiții de intrare îndeplinite",
        "BUY ON BREAKOUT": "Așteaptă depășirea nivelului de intrare",
        "BUY ON RETEST": "Așteaptă retestarea nivelului depășit",
        "BUY ON PULLBACK": "Așteaptă retragerea prețului",
    }.get(p["verdict"], "")


def _technical_details(p):
    f, rotation, te = p["features"], p["rotation"], p["technical"]
    profile = p["profile"]
    bvb = p["currency"] == "RON"
    benchmark = "TVBETETF" if bvb else "S&P 500"
    rotation_metrics = [] if bvb else [
        ("Rotație", rotation.get("phase")),
        ("Față de sector · 20 ședințe", pct(p["stock_sector"])),
        ("Sector vs. S&P 500", pct(rotation.get("relative"))),
        ("Sector · 1 / 5 / 20 ședințe", " / ".join(pct(rotation.get(k)) for k in ("r1", "r5", "r20"))),
        ("Accelerare sector", pct(rotation.get("acceleration"))),
        ("Volum sector", fmt(rotation.get("rvol"))),
        ("Volum Finviz Groups", fmt(rotation.get("finviz", {}).get("rvol"))),
    ]
    sector = _metrics([
        ("Sector", p["sector"]),
        (f"Față de {benchmark} · 20 ședințe", pct((f.get("rs") or {}).get("r20"))),
        *rotation_metrics,
        ("Volum vs. mediana pe 20 ședințe", fmt(f["rvol"]) + "×"),
        ("Volum la aceeași oră", fmt(profile.get("same_time"))),
        ("Înainte / în sesiune / după", " / ".join(fmt(profile.get(k), 0) for k in ("pre", "regular", "post"))),
    ])
    levels = _metrics([
        *[(f"Maxim {k} ședințe", _price(f["highs"].get(k))) for k in ("20", "60", "120", "252")],
        ("Maxim 52 săptămâni", _price(f["highs"].get("52w"))),
        ("Proiecție brută, fără plafon contractual", _price(f["measured"])),
        ("Minime locale", " · ".join(map(_price, f["lows"][-5:]))),
        ("Maxime locale", " · ".join(map(_price, f["peaks"]))),
        ("Respingeri", " · ".join(map(_price, f["rejects"]))),
        ("Zone de volum estimate", " · ".join(map(_price, f["nodes"]))),
    ])
    stops = {"structural": "Structural", "buffered": "Cu marjă"}
    alternatives = _metrics([(stops.get(k, k.replace("ATR", " ATR")), _price(v))
                             for k, v in p["alternatives"].items()])
    components = _metrics([(SCORE_LABELS.get(k, k), pct(v)) for k, v in p["parts"].items()])
    return f"""
    <details class="v2-fold"><summary>Semnale tehnice, sector și volum</summary>
      <p><b>Technical Events</b> · {text(' · '.join(te.get('horizons', [])))}</p>
      <p>{text(' · '.join(te.get('recent', [])))}</p>{sector}</details>
    <details class="v2-fold"><summary>Niveluri tehnice și stopuri alternative</summary>
      {levels}<h5>Stopuri simulate în {text(p['currency'])}</h5>{alternatives}</details>
    <details class="v2-fold"><summary>Componentele scorului</summary>
      <p>Fiecare componentă este afișată înainte de ponderare. Linia indică date indisponibile.</p>
      {components}</details>"""


def card(p, allocations, sizing_note="", *, retail=None, simulated=False, chart_missing=False):
    f, te = p["features"], p["technical"]
    label, status = model.LABELS[p["strategy"]], p["verdict"]
    symbol, currency = text(p["symbol"]), text(p["currency"])
    group = _group(p)
    badge = "Blocat" if p["blocked"] else VERDICTS.get(status, status)
    if p["blocked"] and status == "AVOID":
        badge = "Blocat · De evitat"
    confidence = (
        "scăzută" if p["coverage"] < 70 or not te or p["blocked"] or not p["profile"] else "medie"
    )
    realistic = p["realistic"]
    target = realistic or next((t for t in p["targets"] if t), None)

    def brief(value):
        return fmt(value) if currency == "USD" and value >= 10 else _price(value)

    price = brief(realistic["price"]) if realistic else "—"
    rr = fmt(realistic["rr"]) if realistic else "—"
    chart_only = bool(retail) or not status.startswith("BUY")
    caption = "Grafic scenariu" if chart_only else "Grafic și calculator"
    chart = (
        f'<button class="v2-chart" {retail["attr"] if retail else ""} title="{caption}" aria-label="{caption} pentru {symbol}" '
        f'data-session="{text(p["session"])}" data-entry-label="Intrare simulată" data-chart-only="{1 if chart_only else ""}" type="button" '
        f'data-symbol="{symbol}" data-currency="{currency}" '
        f'data-entry="{p["entry"]:.8f}" data-stop="{p["stop"]:.8f}" data-target="{target["price"] if target else ""}" '
        f'data-exposure="{p["exposure"]}" data-status="{text(status)}" data-strategy="{text(label)}" '
        f'onclick="event.preventDefault(); openSwingDetail(this)">{symbol} <span aria-hidden="true">↗</span></button>'
    )
    if chart_missing:
        chart = f'<span title="Istoric insuficient pentru grafic">{symbol}</span>'
    market = "BVB" if currency == "RON" else "SUA"
    description = f'<p><b>{symbol} · V2 {text(status)}</b> · Scanner principal {text(p["decision"])}</p>'
    if p.get("aligned_source"):
        description += f'<p>Istoric sincronizat prin {text(p["aligned_source"])} · {text(p["session"])}</p>'
    search = f"{symbol} {text(p['company'])} {text(label)}"
    if retail:
        market, search, description = retail["market"], retail["search"] + " " + text(label), retail["details"]
        if not retail["graph"]:
            chart = f"<b>{symbol}</b>"
    targets = []
    for i, t in enumerate(p["targets"], 1):
        if not t:
            targets.append(f'<tr><td>TP{i}</td><td colspan="4">Fără nivel distinct confirmat</td></tr>')
            continue
        selected = t == realistic
        targets.append(
            f'<tr class="{"v2-selected" if selected else ""}"><td>TP{i}</td>'
            f'<td>{_price(t["price"])}</td><td>{fmt(t["rr"])}</td><td>{fmt(t["atr"])}</td>'
            f'<td>{text(t["basis"])}{" · realistă" if selected else ""}</td></tr>'
        )
    cash = "".join(
        f'<h5>{text(a["account"])}</h5>' + _metrics([
            ("Acțiuni", str(a["qty"])), ("Capital", fmt(a["capital"]) + " €"),
            ("Risc", fmt(a["risk"]) + " €"), ("Profit potențial", fmt(a["profit"]) + " €"),
        ]) for a in allocations
    )
    if cash and simulated:
        cash = '<p><b>Cantități estimate · doar simulare</b> · Bugetul nu este confirmat. Verifică avertismentele din bugetul lunar.</p>' + cash
    if not cash:
        reason = "Scenariul nu are verdict de cumpărare." if chart_only else (
            sizing_note or "Verifică soldul, limitele, corelația și datele disponibile."
        )
        cash = f'<p>Fără cantitate propusă. {text(reason)}</p>'
    rs = f.get("rs") or {}
    reasons = [label]
    if min(rs.get("r5", 0), rs.get("r20", 0)) > 0:
        reasons.append("Forță relativă pozitivă la 5 și 20 de ședințe")
    if f["rvol"] > 1:
        reasons.append("Volum peste mediană")
    if p["rotation"].get("phase"):
        reasons.append("Sector · " + p["rotation"]["phase"])
    risk_text = (
        f'Tradeville · stop fix manual la {_price(p["stop"])}'
        if currency == "RON" else f'IBKR · trailing inițial de {fmt(p["stop_pct"])}%'
    )
    viewed_max = (
        _price(p["maximum"]) if p["maximum"] and p["maximum"] >= p["entry"] else "Fără spațiu la 2R"
    )
    meta = _metrics([
        ("Preț curent", _price(p["current"]) + " " + currency),
        ("Intrare simulată", _price(p["entry"])),
        ("Stop inițial", _price(p["stop"])),
        ("Intrare maximă la 2R", viewed_max),
        ("Invalidare sub", _price(p["invalid"])),
        ("Distanță până la stop", f'{fmt(p["stop_pct"])}% · {fmt(p["stop_atr"])} ATR'),
        ("ATR (14)", _price(f["atr"])),
        ("Piață", REGIME_LABELS.get(p["regime"], p["regime"])),
        ("Acoperire scor", str(p["coverage"]) + "%"), ("Încredere", confidence),
        ("Cotație", _quote_time(p["timestamp"])), ("Ședință analizată", _quote_time(p["session"])),
    ])
    def bullets(items):
        return "".join(f"<li>{text(item)}</li>" for item in items)

    return f"""<details class="v2-item" data-group="{group}" data-market="{market}"
        data-search="{search}">
      <summary class="v2-row">
        <span class="v2-company">{chart}<small>{text(p['company'])}</small>{retail["note"] if retail else ""}</span>
        <span class="v2-status"><b class="v2-badge">{text(badge)}</b><small>{text(_explanation(p))}</small></span>
        <span class="v2-strategy">{text(label)}<small>{currency}</small></span>
        <span data-label="Intrare">{brief(p['entry'])}</span>
        <span data-label="Stop">{brief(p['stop'])}</span>
        <span data-label="Țintă">{price}</span>
        <span data-label="R/R">{rr}</span>
        <span class="v2-score" data-label="Scor">{fmt(p['score'],1)}</span>
        <span class="v2-chevron" aria-hidden="true"></span>
      </summary>
      <div class="v2-body">
        {description}
        <div class="v2-reasons"><div><h5>De ce apare</h5><ul>{bullets(reasons)}</ul></div>
        <div><h5>Riscuri și avertismente</h5><ul>{bullets(p['cautions'] or ['Fără avertismente suplimentare'])}</ul></div></div>
        {meta}
        <h5>Ținte în {currency}</h5>
        <table><thead><tr><th>Nivel</th><th>Preț</th><th>R/R</th><th>ATR</th><th>Bază</th></tr></thead>
        <tbody>{''.join(targets)}</tbody></table>
        <p>1R este distanța dintre intrare și stop. R/R arată cât poți câștiga pentru fiecare unitate riscată.</p>
        <h5>{risk_text}</h5>
        <p>Simulăm un stop mai strâns din ședința următoare atingerii nivelului
        {_price(p['tighten'][0])} (1R) sau {_price(p['tighten'][1])} (1,5R).</p>
        {"" if retail else cash}{_technical_details(p)}
      </div></details>"""


def _coverage_text(stats):
    total = stats["scanned"] + stats["missing"] + stats["stale"]
    return (f"{stats['scanned']}/{total} simboluri evaluate · {stats['missing']} fără istoric V2 utilizabil "
            f"· {stats['stale']} cu date vechi sau neconfirmate.")


def _coverage(stats):
    return f"<p>{_coverage_text(stats)}</p>" if stats else ""


def _bvb_details(market, stats, exclusions=None):
    reasons = "".join(
        f"<details><summary>{text(reason)} · {len(symbols)}</summary>"
        f"<p>{text(', '.join(sorted(symbols)))}</p></details>"
        for reason, symbols in sorted((exclusions or {}).items(), key=lambda pair: -len(pair[1]))
    )
    proxy = market.get("tvbetetf") or {}
    issues = (market.get("data_quality") or {}).get("issues") or []
    reason = " ".join(issues) or market.get("reason") or "Date insuficiente pentru TVBETETF."
    metrics = _metrics([
        ("TVBETETF (RON)", _price(proxy.get("price"))),
        *[(f"SMA{n} (RON)", _price(proxy.get(f"sma{n}"))) for n in (10, 50, 200)],
        ("RSI14", fmt(proxy.get("rsi"))),
    ]) if proxy else ""
    observed = f" · {text(_quote_time(proxy['observed_at']))}" if proxy.get("observed_at") else ""
    return f"""<details class="v2-fold" data-context="BVB"><summary>Piața BVB și calitatea datelor</summary>
    <p>Reper local · TVBETETF{observed}</p><p>{text(reason)}</p>
    {metrics}{_coverage(stats)}{reasons}</details>"""


def _market_details(market, stats):
    indicators = []
    for name, t in market.get("indices", {}).items():
        changes = " / ".join(pct(t.get("r" + str(n))) for n in (1, 3, 5, 20))
        distances = " / ".join(pct(t.get("above" + str(n))) for n in (20, 50, 200))
        slopes = " / ".join(pct(t.get("slope" + str(n))) for n in (20, 50, 200))
        indicators.append(
            f"<tr><td>{text(name)}</td><td>{changes}</td><td>{distances}</td><td>{slopes}</td></tr>"
        )
    vix = market.get("vix", {})
    breadth = market.get("breadth", {})
    metrics = _metrics([
        ("VIX", fmt(vix.get("level"))), ("VIX · 5 ședințe", pct(vix.get("r5"))),
        ("Participare", fmt(breadth.get("breadth")) + "%" if breadth.get("breadth") is not None else "—"),
        ("În creștere", pct(breadth.get("ad"))), ("Maxime din totalul extremelor", pct(breadth.get("highs"))),
        ("Peste SMA50 / SMA200", pct(breadth.get("sma50")) + " / " + pct(breadth.get("sma200"))),
    ])
    return f"""<details class="v2-fold" data-context="SUA"><summary>Piața SUA și calitatea datelor</summary>
    <p>{text(market.get('day'))} · {text(market.get('regime'))} · {text(market.get('reason'))}</p>
    <p>Indici disponibili {len(indicators)}/4 · Indicatori de participare {sum(x is not None for x in breadth.values())}/5</p>
    <div class="v2-scroll"><table><thead><tr><th>Indice</th><th>1 / 3 / 5 / 20 ședințe</th>
    <th>Față de SMA20 / 50 / 200</th><th>Pantă pe 5 ședințe</th></tr></thead>
    <tbody>{''.join(indicators)}</tbody></table></div>{metrics}
    {_coverage(stats)}<p>Reper · S&amp;P 500</p></details>"""


def _budget_details(ctx):
    simulation = ctx.get("simulation_room")
    pnl_label = f"P&L lunar până la {ctx['pnl_day']:%d.%m.%Y}" if ctx.get("pnl_day") else "P&L lunar"
    reserved = "Neconfirmat"
    if ctx["reserved"] is not None:
        reserved = fmt(ctx["reserved"]) + " €"
    elif ctx.get("estimated_pending") is not None:
        reserved = fmt(ctx["estimated_pending"]) + " € (simulare)"
    metrics = _metrics([
        (pnl_label, fmt(ctx["pnl"]) + " €" if ctx["pnl"] is not None else "Date incomplete"),
        ("Obiectiv de profit lunar", fmt(ctx["target"]) + " €" if ctx["target"] is not None else "Nesetat (opțional)"),
        ("Limită lunară", fmt(ctx["limit"]) + " €"),
        ("Toleranță exclusă din buget", fmt(ctx["tolerance"]) + " €"),
        ("Risc la stopuri", fmt(ctx["risk"]) + " €"),
        ("Risc ordine în așteptare", reserved),
        ("Buget de bază", fmt(ctx["budget"]) + " €"),
        ("Risc disponibil estimat", fmt(simulation) + " €") if simulation is not None else
        ("Risc disponibil", "Calcul blocat" if ctx["errors"] else fmt(ctx["room"]) + " €"),
    ])
    errors = "".join(f"<li>{text(issue)}</li>" for issue in ctx["errors"])
    if errors:
        title = ("Doar simulare · bugetul și cantitățile sunt estimări." if simulation is not None
                 else "Nu putem calcula încă o cantitate.")
        errors = f"<p><b>{title}</b></p><ul>{errors}</ul>"
    notes = "".join(f"<p>{text(note)}</p>" for note in ctx.get("budget_notes", []))
    return f"""<details class="v2-fold"><summary>Buget lunar și cantități</summary>{errors}{metrics}{notes}
    <p>Conturi cu sold verificat · {len(ctx['accounts'])}. Fiecare cantitate este simulată separat,
    la prețul maxim de intrare, cu o variație valutară adversă de {pct(ctx['fx_shock'])}.</p></details>"""


def _market_label(name, signal, counts=None):
    regime = signal.get("regime") or "UNKNOWN"
    summary = f" · {counts['scanned']}/{sum(counts.values())} evaluate" if counts else ""
    return f'<span data-context="{name}">Piața {name} · <b>{text(REGIME_LABELS.get(regime, regime))}</b>{summary}</span>'


def _headline(plans, scope):
    buys = [p for p in plans if _group(p) == "buy"]
    immediate = sum(p["verdict"] == "BUY NOW" for p in buys)
    conditional = len(buys) - immediate
    headline = ("Nicio intrare imediată" if not immediate else
                "O intrare imediată" if immediate == 1 else f"{immediate} intrări imediate")
    if conditional:
        headline += (" · O intrare condiționată" if conditional == 1
                     else f" · {conditional} intrări condiționate")
    if not plans:
        headline = "Niciun scenariu evaluabil în datele curente"
    symbols = len({p["symbol"] for p in plans})
    scenarios = "Un scenariu" if len(plans) == 1 else f"{len(plans)} scenarii"
    instruments = "un simbol" if symbols == 1 else f"{symbols} simboluri"
    return f"""<div class="v2-intro" data-scope="{scope}"{' hidden' if scope else ''}>
      <strong>{headline}</strong><span>{scenarios} · {instruments}</span></div>"""


def _list_tools(cards, counts, groups, retail=False):
    default = "all" if retail else next((key for key in GROUPS if counts[key]), "all")
    filters = "".join(
        f'<button type="button" data-filter="{key}" aria-pressed="{str(key == default).lower()}">'
        f'{label} <span>{counts.get(key, len(cards))}</span></button>'
        for key, label in {**groups, "all": "Toate"}.items()
    )
    selector = f"""<select aria-label="Filtrează piața"><option value="">Toate piețele</option>
          <option>{"Internațional" if retail else "SUA"}</option><option>BVB</option></select>"""
    return f"""<div class="v2-tools">
      <div class="v2-filters" role="group" aria-label="Filtrează scenariile">{filters}</div>
      <div class="v2-search">
        <input type="search" aria-label="Caută în scenarii" placeholder="{"Simbol, fond sau ISIN" if retail else "Simbol, companie sau strategie"}">
        {selector}
      </div></div>
      <div class="v2-row v2-head" aria-hidden="true"><span>{"ETF / ETP" if retail else "Acțiune"}</span><span>Verdict și motiv</span>
        <span>Strategie</span><span>Intrare</span><span>Stop</span><span>Țintă</span><span>R/R</span><span>Scor</span></div>
      <p class="v2-empty" hidden>Niciun scenariu pentru selecția curentă.</p>
      {''.join(cards)}
      <div class="v2-foot"><span aria-live="polite"></span>
      <button type="button" data-less hidden>Restrânge</button>
      <button type="button" data-more hidden>Arată mai multe</button></div>
      <p class="v2-help">Apasă simbolul cu ↗ pentru grafic sau rândul pentru detalii.
      Fiecare strategie are propria țintă realistă și propriul raport câștig/risc (R/R).</p>""" if cards else (
        f'<div class="v2-search">{selector}</div>'
    )


def _tradeville_sheet(info, row):
    code = info.get("tradeville_code") or ""
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]*", code):
        return ""
    links = [(f"https://portal.tradeville.ro/portal/app/symbol/{code}", f"Tradeville · {code}")]
    for key, label in (("issuer_url", "Pagina fondului"), ("kid_url", "Document informativ")):
        url = etf_rankings.document_url(info.get(key))
        if url:
            links.append((url, label))
    html = "<p>" + " · ".join(
        f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{label} ↗</a>'
        for url, label in links) + "</p>"
    day = info.get("sheet_day")
    price = positive_number(info.get("sheet_price"))
    if not day or not price:
        return html
    change = info.get("sheet_change")
    html += (f'<p><b>Preț pe etf-uri.ro · {text(str(info["sheet_price"]).replace(".", ","))}</b>'
             f' · {text(day)}' + (' · din cache' if info.get("cached") else '')
             + (f' · variație zilnică {text(change.replace(".", ","))}' if change else '')
             + f' · monedă de referință {text(info.get("reference_currency") or info.get("currency"))}</p>')
    features = row.get("Swing_V2") or {}
    stats = features.get("etf_history") or {}
    if (not stats.get("alternative") and not info.get("reference_currency")
            and row.get("Currency") == info.get("currency")
            and row.get("History_Ticker") == info.get("symbol")):
        close = next((bar.get("close") for bar in stats.get("candles", []) if bar.get("date") == day), None)
        if features.get("session") == day:
            close = features.get("price") or close
        if positive_number(close):
            diff = 100 * (price / float(close) - 1)
            delta = f"{diff:+.2f}".replace(".", ",")
            html += f'<p>Diferență față de închiderea din analiză pe aceeași dată · {delta}%</p>'
    return html


def _retail_info(item, info, url, row):
    symbol = text(info.get("symbol") or item["ticker"])
    currency = text(info.get("currency"))
    market = ("BVB" if currency == "RON" else "Internațional") if info else ""
    ranks = [(label, f"#{rank[0]} · {rank[1]:+.2f}%")
             for key, label in etf_rankings.PERIODS.items() if (rank := item["ranks"].get(key))]
    details = (f'<p><a href="{escape(url)}" target="_blank" rel="noopener noreferrer">Fișa pe etf-uri.ro ↗</a>'
               f' · {text(info.get("sector"))} · ISIN {text(info.get("isin"))}</p>' + _metrics(ranks))
    details += _tradeville_sheet(info, row)
    stats = (row.get("Swing_V2") or {}).get("etf_history") or {}
    alternate = stats.get("alternative")
    note = ""
    chart_ticker = info.get("symbol")
    if alternate:
        chart_ticker = f'{alternate["symbol"]} · {alternate["city"]} · {alternate["currency"]}'
        note = f'<small><b>Istoric alternativ · {text(chart_ticker)}</b></small>'
        details += (f'<p><b>Istoric alternativ · {text(chart_ticker)}</b> · același ISIN. '
                    f'Prețurile, volumul și nivelurile simulate sunt ale acestei listări. '
                    f'Verifică prețul și lichiditatea pe {symbol} separat.</p>')
    candles = stats.get("candles") or []
    attr = ""
    if stats:
        details += f'<p>Istoric · {text(stats["source"])} · {stats["sessions"]} ședințe'
        if stats["adjusted"]:
            details += f' · {stats["adjusted"]} intervale extinse pentru a include închiderea'
        details += '</p>'
    if len(candles) >= 2:
        prices = [bar["close"] for bar in candles]
        chart = dict(kind="etf", name=item["name"], ticker=chart_ticker, currency=info["currency"],
                     value=prices[-1], change=prices[-1] - prices[-2], ohlc=candles,
                     ohlcAsOf=candles[-1]["date"], series=prices, seriesDates=[b["date"] for b in candles],
                     rangeDescription=f'{candles[0]["date"]} – {candles[-1]["date"]}',
                     explanation=f'Istoric zilnic în moneda listării · {stats["source"]}.')
        attr = f'data-etf-chart="{escape(json.dumps(chart, separators=(",", ":")))}"'
    search = " ".join(map(text, (info.get("symbol") or item["ticker"], item["name"], info.get("isin"), info.get("sector"), chart_ticker)))
    return dict(market=market, search=search, attr=attr, graph=bool(attr or row.get("Chart_OHLC")),
                details=details, symbol=symbol, currency=currency, note=note)


def _retail_unrated(item, view, result, group, diagnostic):
    symbol, currency = view["symbol"], view["currency"]
    chart = f"<b>{symbol}</b>"
    if view["graph"]:
        chart = (f'<button type="button" class="v2-chart" {view["attr"]} data-symbol="{symbol}" '
                 f'data-currency="{currency}" data-chart-only="1" data-strategy="ETF" data-status="{text(result)}" '
                 f'onclick="event.preventDefault(); openSwingDetail(this)">{symbol} ↗</button>')
    reasons = {
        "Fără configurație": "Nicio strategie Swing V2 nu a generat un scenariu.",
        "Istoric insuficient sau invalid": "Analiza cere minimum 65 de ședințe valide cu preț și volum.",
        "Doar arhivă": "Instrumentul apare numai în clasamente neactualizate.",
        "Listare neconfirmată": "Bursa sau moneda instrumentului nu a putut fi verificată.",
        "Monedă de tranzacționare neconfirmată": "Fișa indică doar moneda de referință a fondului.",
        "Istoric vechi": "Ultima ședință disponibilă este prea veche pentru evaluare.",
    }
    if diagnostic and result == "Istoric insuficient sau invalid":
        reasons[result] = f'{text(diagnostic["source"])} · {int(diagnostic["sessions"])} din minimum 65 de ședințe.'
    return f"""<details class="v2-item" data-group="{group}" data-market="{view['market']}" data-search="{view['search']}">
    <summary class="v2-row"><span class="v2-company">{chart}<small>{text(item['name'])}</small>{view["note"]}</span>
    <span class="v2-status"><b class="v2-badge">{text(result)}</b><small>{reasons.get(result, "Verifică datele la următoarea actualizare.")}</small></span>
    <span class="v2-strategy">{currency}</span><span class="v2-chevron" aria-hidden="true"></span></summary>
    <div class="v2-body">{view['details']}</div></details>"""


def retail_panel(state, today, evaluate, history=None):
    data = state.get(etf_rankings.KEY)
    if not data:
        return ""
    groups = {**GROUPS, "none": "Fără configurație", "missing": "Date insuficiente"}
    counts = dict.fromkeys(groups, 0)
    cards = []
    for item, info, url, row, result in etf_rankings.instruments(state, today, evaluate):
        if history:
            key = item["path"]
            identity = [item["ticker"], info.get("symbol"), info.get("currency"), info.get("isin")]
            earlier = history.previous.get(key, {}).get("identity")
            if not info and earlier and earlier[0] == item["ticker"]:
                identity = earlier
            old = history.prior(key, identity)
            features = row.get("Swing_V2") or {}
            session = features.get("session")
            if old and session and session < old["session"]:
                result = "Istoric vechi"
            plans = [result] if isinstance(result, dict) else []
            alternative = (features.get("etf_history") or {}).get("alternative")
            if plans and alternative:
                label = f'{identity[1]} · listare {alternative["symbol"]} ({alternative["city"]})'
                plans = [dict(result, symbol=label, currency=alternative["currency"])]
            reason = "" if plans or result == "Fără configurație" else result
            if plans and result.get("regime") == "UNKNOWN":
                reason = "Regimul pieței nu poate fi confirmat."
            history.update(key, identity, "BVB" if identity[2] == "RON"
                           else "Internațional", session, plans, reason)
        view = _retail_info(item, info, url, row)
        if isinstance(result, dict):
            group, score = _group(result), result["score"]
            view["details"] += f'<p>Scor Swing · {score}/100</p>'
            html = card(dict(result, company=item["name"]), [], retail=view)
        else:
            group, score = ("none" if result == "Fără configurație" else "missing"), 0
            diagnostic = data.get("diagnostics", {}).get(info.get("symbol"))
            html = _retail_unrated(item, view, result, group, diagnostic)
        counts[group] += 1
        cards.append((list(groups).index(group), -score, html))
    cards.sort(key=lambda c: c[:2])
    tools = _list_tools([c[2] for c in cards], counts, groups, retail=True) if cards else "<p>Clasamente indisponibile.</p>"
    dates = []
    for key, label in etf_rankings.PERIODS.items():
        period = data["periods"].get(key, {})
        day = period.get("day", "")
        status = day or "indisponibil"
        if day and (period.get("failed") or not str(today - timedelta(days=4)) <= day <= str(today)):
            status += " (arhivă)"
        dates.append(f"{label} · {escape(status)}")
    return f"""<section class="swing-v2 v2-etfs" aria-label="ETF-uri retail">
    <div class="v2-top"><div><h3>ETF-uri și ETP-uri · Swing V2</h3><span class="v2-tag">Simulare</span></div></div>
    <p>Top 10 pe perioadă de pe etf-uri.ro · {len(cards)} instrumente distincte.
    Deschide un rând pentru clasamente, documente și linkul Tradeville. Prețul din fișă este informativ și nu intră în calculul semnalelor.</p>
    <p class="v2-help">{' &nbsp; | &nbsp; '.join(dates)}</p>
    <p data-context="Internațional" class="v2-help">Pentru listările internaționale, piața SUA este un reper aproximativ.</p>
    <p data-context="BVB" class="v2-help">Pentru listările BVB folosim contextul pieței românești.</p>
    {tools}{history.html() if history else ""}<p class="v2-help">Afișăm primul scenariu pe instrument. Scorul din 100 măsoară calitatea scenariului.
    Simularea nu trimite ordine.</p></section>"""


def _scenario_chart(row, plan, rates):
    """Only native market data, embedded once per symbol in the protected panel."""
    try:
        candles = sorted(_bars(row, date.fromisoformat(plan["session"])).items())
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None
    if len(candles) < 2 or str(candles[-1][0]) != plan["session"]:
        return None
    bars = [dict(date=str(day), open=o, high=h, low=l, close=c) for day, (o, h, l, c) in candles]
    prices = [b["close"] for b in bars]
    return dict(kind="swing", name=plan["company"], ticker=plan["symbol"], currency=plan["currency"],
                value=prices[-1], change=prices[-1] - prices[-2], ohlc=bars,
                ohlcAsOf=plan["session"], series=prices, seriesDates=[b["date"] for b in bars],
                riskCalculator=dict(rate=positive_number(rates.get(plan["currency"]))),
                rangeDescription=f'{bars[0]["date"]} – {plan["session"]}',
                explanation="Istoric în moneda scenariului Swing V2.")


def panel(plans, stats, market, ctx, assess, bvb=None, retail_html="", archive=""):
    bvb = bvb or {}
    coverage = stats.get("by_market", {})
    counts = {key: 0 for key in GROUPS}
    cards = []
    simulated = ctx.get("simulation_room") is not None
    note = "" if simulated else " · ".join(ctx["errors"])
    if not note and not (ctx["simulation_room"] if simulated else ctx["room"]):
        note = "Bugetul de risc disponibil este zero."
    elif not note and not ctx["accounts"]:
        note = "Lipsește un sold verificat."
    charts = {}
    for p in plans:
        symbol = p["symbol"]
        row = ctx["rows"].get(symbol, {})
        if row.get("_v2_local_chart") and symbol not in charts:
            charts[symbol] = _scenario_chart(row, p, ctx["rates"])
        counts[_group(p)] += 1
        liquidity = assess(ctx["rows"][p["symbol"]]) if p["currency"] == "RON" else None
        cards.append(card(p, sizes(p, ctx, liquidity, simulate=simulated), note, simulated=simulated,
                          chart_missing=symbol in charts and not charts[symbol]))
    headlines = _headline(plans, "") + "".join(
        _headline([p for p in plans if p["currency"] == currency], name)
        for name, currency in (("SUA", "USD"), ("BVB", "RON"))
    )
    tools = _list_tools(cards, counts, GROUPS)
    css = Path(__file__).with_name("swing_v2.css").read_text(encoding="utf-8")
    return f"""<section class="swing-v2" aria-label="Oportunități Swing V2"><style>{css}</style>
    <div class="v2-top"><div><h3>Oportunități Swing V2</h3><span class="v2-tag">Simulare</span></div>
      <div class="v2-regimes">{_market_label("SUA", market, coverage.get("SUA"))}{_market_label("BVB", bvb, coverage.get("BVB"))}</div></div>
    <div hidden data-swing-charts="{escape(json.dumps(charts, separators=(',', ':')))}"></div>
    {headlines}{tools}{archive}
    <div class="v2-info">{_market_details(market, coverage.get("SUA"))}
      {_bvb_details(bvb, coverage.get("BVB"), stats.get("exclusions", {}).get("BVB"))}{_budget_details(ctx)}</div>
    {'' if coverage else _coverage(stats)}
    <p class="v2-help">Scorul din 100 măsoară calitatea scenariului. Nu reprezintă șansa de câștig.
    Sursele de evenimente pot fi incomplete. Simularea este independentă de recomandări și nu trimite ordine.</p></section>{retail_html}"""


def enrich(state, now, factory, budget=8):
    """Bounded rotation on full scans only. Preserve no article text or account data."""
    sources = state.setdefault("swing_v2_sources", {})
    day = str(now.date())
    eligible = [
        _aligned_row(state, r) for r in stock_rows(state)
        if r.get("Currency") == "USD" and r.get("Swing_V2")
    ]

    def priority(row):
        f = row["Swing_V2"]
        return (sources.get(row["Ticker"], {}).get("known", ""), not bool(f["rules"]), -f["rvol"])

    batch = [
        r for r in sorted(eligible, key=priority) if sources.get(r["Ticker"], {}).get("known") != day
    ][:budget]
    for row in batch:
        symbol = row["Ticker"]
        session = row["Swing_V2"]["session"]
        previous = sources.get(symbol, {})
        events = [e for e in previous.get("events", []) if e.get("until", "9999-12-31") >= day]
        profile = previous.get("profile", {}) if previous.get("session") == session else {}
        obj = factory(symbol)
        if not profile and row["Swing_V2"]["rules"]:
            try:
                frame = obj.history(period="1mo", interval="15m", prepost=True, timeout=5)
                profile = model.volume_profile(frame, session)
            except Exception:
                pass
        try:
            from swing_v2_research import earnings_records

            earnings = obj.get_earnings_dates(limit=5)
            if earnings is not None:
                for item in earnings_records(earnings.reset_index(), symbol):
                    if (
                        0 <= (now.date() - date.fromisoformat(item["date"])).days <= 10
                        and item not in events
                    ):
                        events.append(item)
        except Exception:
            pass
        news_checked = False
        try:
            news = obj.get_news(count=8)
            news_checked = bool(news)
            for entry in news:
                item = entry.get("content", entry)
                title = str(item.get("title", ""))
                published = str(item.get("pubDate", ""))[:10]
                if not published or not 0 <= (now.date() - date.fromisoformat(published)).days <= 10:
                    continue
                for kind, pattern in [
                    ("takeover", "to acquire|acquisition|buyout|merger|takeover|tender offer"),
                    ("delisting", "delist"),
                    ("dilution", "stock offering|public offering|dilution|capital raise"),
                    ("FDA", r"\bFDA\b"),
                    ("contract", "wins contract|awarded contract|major contract"),
                    ("revision", "revises guidance|raises guidance|cuts guidance|earnings estimates"),
                ]:
                    if re.search(pattern, title, re.I):
                        event = dict(
                            kind=kind,
                            known=day,
                            date=published,
                            symbol=symbol,
                            terms="Indiciu din știri. Necesită verificare.",
                        )
                        if kind not in ("takeover", "delisting"):
                            event["until"] = str(date.fromisoformat(published) + timedelta(days=10))
                        if not any(e["kind"] == kind and e["date"] == published for e in events):
                            events.append(event)
        except Exception:
            pass
        sources[symbol] = dict(
            known=day, session=session, profile=profile, events=events, news_checked=news_checked
        )
    return len(batch)


def generate(state, market, bvb, now, calendar, snapshot, rates, assess, persist=False, account_data=None):
    extra = []
    intraday = {}
    if os.environ.get("SWING_V2_EVENTS"):
        extra = json.loads(Path(os.environ["SWING_V2_EVENTS"]).read_text())
    if os.environ.get("SWING_V2_INTRADAY"):
        data = pd.read_csv(os.environ["SWING_V2_INTRADAY"])
        data.index = pd.to_datetime(data["timestamp"], utc=True)
        intraday = dict(tuple(data.groupby("symbol")))
    previous = state.get("swing_v2_last_valid") or {}
    stocks = AnalysisHistory(previous.get("stocks", {}))
    funds = AnalysisHistory(previous.get("funds", {}))
    plans, stats = collect(state, market, bvb, now, calendar, extra, intraday, history=stocks)
    for market_name, counts in stats["by_market"].items():
        print(f"[Swing V2] {market_name} · {_coverage_text(counts)}")
    for reason, symbols in stats["exclusions"]["BVB"].items():
        print(f"  [Swing V2] BVB · {reason}: {len(symbols)}")
    # Retain non-USD watchlist holdings for correlation and portfolio risk.
    risk_rows = {r["Ticker"]: r for r in state.get("watchlist", [])}
    risk_rows.update({r["Ticker"]: _aligned_row(state, r) for r in stock_rows(state)})
    ctx = risk_context(
        snapshot,
        rates,
        private_policy(now.date()),
        risk_rows,
        now.date(),
        account_data=account_data,
    )
    def evaluate_etf(row):
        candidates, stats_etf = collect(
            {"watchlist": [row], "swing_v2_sources": state.get("swing_v2_sources", {})},
            market, bvb, now, calendar, extra, intraday, retail=True,
        )
        if stats_etf["stale"] or stats_etf["missing"]:
            return "Istoric vechi" if stats_etf["stale"] else "Istoric insuficient sau invalid"
        if not candidates:
            return "Fără configurație"
        return candidates[0]

    retail_html = retail_panel(state, now.date(), evaluate_etf, funds)
    html = panel(plans, stats, market, ctx, assess, bvb=bvb, retail_html=retail_html, archive=stocks.html())
    changed = False
    if persist:
        changed = record(state, plans, market, now)
        saved = dict(stocks=stocks.saved if any(k in state for k in ("watchlist", "external_buy_research", "portfolio")) else stocks.previous,
                     funds=funds.saved if state.get(etf_rankings.KEY) else funds.previous)
        if saved != previous:
            state["swing_v2_last_valid"] = saved
            changed = True
        if market.get("day") and state.get("swing_v2_market") != market:
            state["swing_v2_market"] = market
            changed = True
    return html, changed
