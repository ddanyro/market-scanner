"""Swing V2 research panel. Account-dependent outputs only enter the protected portfolio."""

from datetime import date, timedelta
from html import escape
import json
import math
import os
from pathlib import Path
import re

import pandas as pd

import swing_v2 as model
from swing_trials import current_risk
from swing_replay import _bars, correlated, Rules
from volatility_metrics import positive_number

EVENT_FILE = Path(__file__).with_name("swing_v2_events.json")


def private_policy(today):
    # Never persist this input in watchlist, research ledger, exports or logs.
    policy = json.loads(os.environ.get("SWING_V2_POLICY") or "{}")
    if policy.get("as_of") != str(today):
        for key in ("realized", "unrealized_change", "pending_risk"):
            policy.pop(key, None)
    return policy


def risk_context(snapshot, rates, policy, rows, today):
    risk, uncovered = current_risk(snapshot)
    rates = dict(rates, EUR=1)
    limit = positive_number(policy.get("loss_limit", 2000))
    tolerance = model.num(policy.get("tolerance", 500))
    budget = positive_number(policy.get("risk", 100))
    realized = model.num(policy.get("realized"))
    floating = model.num(policy.get("unrealized_change"))
    pending = snapshot.get("active_buy_orders") or []
    reserved = model.num(policy.get("pending_risk")) if pending else 0.0
    errors = []
    if not limit or not budget or tolerance is None or tolerance < 0:
        raise ValueError("Politică de risc invalidă")
    if uncovered:
        errors.append("Stopuri neconfirmate sau parțiale")
    if realized is None or floating is None:
        errors.append("P&L lunar incomplet")
    if reserved is None or (pending and reserved <= 0):
        errors.append("Risc necunoscut pentru ordinele BUY")
    costs, sectors, held = {}, {}, set()
    for pos in snapshot.get("positions", []):
        code = pos.get("symbol", "")
        held.add(code)
        sector = pos.get("sector") or rows.get(code, {}).get("Sector")
        if sector in (None, "", "-", "Unknown"):
            errors.append("Sector necunoscut în portofoliu")
        value = (pos.get("shares") or 0) * (pos.get("current_price_eur") or 0)
        sectors[sector] = sectors.get(sector, 0) + value
    for order in pending:
        code = order["symbol"]
        held.add(code)
        fx = positive_number(rates.get(order.get("currency")))
        price = positive_number(order.get("effective_order_price"))
        qty = positive_number(order.get("quantity"))
        sector = rows.get(code, {}).get("Sector")
        if not all((price, fx, qty, sector)):
            errors.append("Ordin BUY fără preț, sector, cantitate sau curs")
            continue
        amount = price * fx * qty
        # Conservative across subaccounts when the order has no unique owner.
        broker = order["broker"]
        costs[broker] = costs.get(broker, 0) + amount
        sectors[sector] = sectors.get(sector, 0) + amount
    accounts = []
    liquidity = snapshot.get("account_liquidity") or {}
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
    pnl = realized + floating if realized is not None and floating is not None else None
    room = max(0, limit + min(0, pnl or 0) - risk - (reserved or 0)) if not errors else 0
    return dict(
        errors=list(dict.fromkeys(errors)),
        accounts=accounts,
        rates=rates,
        sectors=sectors,
        budget=budget,
        room=room,
        limit=limit,
        tolerance=tolerance,
        target=model.num(policy.get("target")),
        pnl=pnl,
        risk=risk,
        reserved=reserved,
        held=held,
        rows=rows,
        today=today,
        fx_shock=max(0, model.num(policy.get("fx_shock", 0.01)) or 0),
    )


def sizes(plan, ctx, liquidity=None):
    if not plan["verdict"].startswith("BUY") or not ctx["room"]:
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
        budget = min(ctx["room"], min(ctx["budget"], nav * rules.risk_pct / 100) * plan["exposure"])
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


def collect(state, market, bvb, now, calendar=(), extra=(), intraday=None):
    today = now.date()
    rows = state.get("watchlist") or []
    events = json.loads(EVENT_FILE.read_text()) + list(extra) + calendar_records(calendar, str(today))
    all_plans = []
    stats = dict(scanned=0, missing=0, stale=0)
    for row in rows:
        symbol = row.get("Ticker", "")
        ro = symbol.endswith(".RO")
        if row.get("Currency") != ("RON" if ro else "USD") or row.get("History_Ticker") != symbol:
            continue
        f = row.get("Swing_V2") or {}
        if not f:
            stats["missing"] += 1
            continue
        if (
            row.get("Data_Refresh_Status") == "stale_cache"
            or not today - timedelta(days=4) <= date.fromisoformat(f["session"]) <= today
        ):
            stats["stale"] += 1
            continue
        stats["scanned"] += 1
        ctx = bvb if ro else market
        if not ctx.get("regime") or (not ro and ctx.get("day") != f["session"]):
            ctx = dict(regime="UNKNOWN", reason="Ședința indicilor diferă de ședința acțiunii.")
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
        for p in model.evaluate(f, ctx, row.get("Sector"), ev, te, ro):
            p.update(
                symbol=symbol,
                currency=row["Currency"],
                session=f["session"],
                company=row.get("Company_Name") or symbol,
                decision=row.get("Decision"),
                timestamp=row.get("Market_Data_Observed_At") or f["session"],
                current=model.num(row.get("Price_Native")) or f["price"],
                features=f,
                technical=te,
                profile=profile,
            )
            all_plans.append(p)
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
    if changed:
        universe[str(now.date())] = sorted({r["Ticker"] for r in state.get("watchlist", [])})
    for p in plans:
        key = (p["symbol"], p["strategy"], p["session"])
        if key not in seen:
            seen.add(key)
            ledger.append(dict({k: p[k] for k in keep}, first_seen=now.isoformat()))
            changed = True
    store = state.setdefault("swing_v2_bars", {})
    active = {p["symbol"] for p in ledger if (now.date() - date.fromisoformat(p["session"])).days <= 65}
    for row in state.get("watchlist", []):
        if row.get("Ticker") not in active or row.get("History_Ticker") != row.get("Ticker"):
            continue
        try:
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


def card(p, allocations):
    f = p["features"]
    r = p["rotation"]
    te = p["technical"]
    label = model.LABELS[p["strategy"]]
    score = p["score"]
    status = p["verdict"]
    confidence = (
        "scăzută" if p["coverage"] < 70 or not te or p["blocked"] or not p["profile"] else "medie"
    )
    target = p["realistic"] or next((t for t in p["targets"] if t), None)
    targets = "".join(
        (
            f'<tr><td>TP{i}</td><td>{fmt(t["price"],4)}</td><td>{fmt(t["rr"])}</td>'
            f'<td>{fmt(t["atr"])}</td><td>{text(t["basis"])}</td></tr>'
            if t
            else f'<tr><td>TP{i}</td><td colspan="4">Fără nivel distinct confirmat</td></tr>'
        )
        for i, t in enumerate(p["targets"], 1)
    )
    chart_only = not status.startswith("BUY")
    caption = "Grafic scenariu" if chart_only else "Grafic și calculator"
    button = (
        f'<button data-entry-label="Intrare simulată" data-chart-only="{1 if chart_only else ""}" type="button" data-symbol="{text(p["symbol"])}" data-currency="{text(p["currency"])}" '
        f'data-entry="{p["entry"]:.8f}" data-stop="{p["stop"]:.8f}" data-target="{target["price"] if target else ""}" '
        f'data-exposure="{p["exposure"]}" data-status="{status}" data-strategy="{label}" '
        f'onclick="openSwingDetail(this)">{caption}</button>'
    )
    cash = "".join(
        f'<p>{text(a["account"])} · {a["qty"]} acț. · capital {fmt(a["capital"])} € · '
        f'risc {fmt(a["risk"])} € · profit potențial {fmt(a["profit"])} €</p>'
        for a in allocations
    )
    if not cash:
        cash = "<p>Fără cantitate propusă. Verifică verdictul, datele contului, corelația și limitele de risc.</p>"
    rs = f.get("rs") or {}
    profile = p["profile"]
    events = " · ".join(te.get("recent", []))
    highs = " · ".join(f'{k} = {fmt(f["highs"].get(k))}' for k in ("20", "60", "120", "252", "52w"))
    reasons = [
        label,
        "RS pozitivă pe 5 și 20 ședințe" if min(rs.get("r5", 0), rs.get("r20", 0)) > 0 else "",
        "volum peste mediană" if f["rvol"] > 1 else "",
        r.get("phase", ""),
    ]
    risk_text = (
        f'Tradeville · stop fix manual {fmt(p["stop"],4)}'
        if p["currency"] == "RON"
        else f'IBKR · trailing inițial {fmt(p["stop_pct"])}%'
    )
    viewed_max = (
        fmt(p["maximum"], 4) if p["maximum"] and p["maximum"] >= p["entry"] else "fără spațiu la 2R"
    )
    return f"""<details class="v2-item"><summary><strong>{text(p['symbol'])}</strong> · {text(p['company'])}
    · {label} · <b>{status}</b> · {fmt(score,1)}/100 · {p['regime']}</summary>
    <p>{text(' · '.join(filter(None,reasons)))} · V1 scanner {text(p['decision'])}</p>
    <p>{text(' · '.join(p['cautions']))}</p>
    <p>Acoperire scor {p['coverage']}% · încredere {confidence} · cotație {text(p['timestamp'])}
    · {fmt(p['current'],4)} {p['currency']} · ședință analizată {p['session']}</p>
    <p>Intrare simulată <b>{fmt(p['entry'],4)}</b> · maxim la 2R {viewed_max}
    · stop <b>{fmt(p['stop'],4)}</b> ({fmt(p['stop_pct'])}% / {fmt(p['stop_atr'])} ATR)
    · ATR14 {fmt(f['atr'],4)}</p>
    <p>{risk_text} · invalidare sub {fmt(p['invalid'],4)} · teste de strângere de la
    {fmt(p['tighten'][0],4)} (1R) sau {fmt(p['tighten'][1],4)} (1,5R), din ședința următoare.</p>
    <div style="overflow-x:auto"><table><thead><tr><th>Țintă</th><th>{p['currency']}</th>
    <th>R/R</th><th>ATR</th><th>Bază</th></tr></thead><tbody>{targets}</tbody></table></div>
    {cash}{button}
    <p>{text(p['sector'])} · acțiune vs. reper 20 ș. {pct(rs.get('r20'))} · vs. sector {pct(p['stock_sector'])}
    · sector vs. SPX {pct(r.get('relative'))} · 1/5/20 ș. {pct(r.get('r1'))} / {pct(r.get('r5'))} / {pct(r.get('r20'))}
    · accelerare {pct(r.get('acceleration'))} · volum sector {fmt(r.get('rvol'))} · Finviz Groups {fmt(r.get('finviz',{}).get('rvol'))}</p>
    <p>Volum / mediană 20 ș. {fmt(f['rvol'])} · la aceeași oră {fmt(profile.get('same_time'))}
    · pre / regular / post {fmt(profile.get('pre'),0)} / {fmt(profile.get('regular'),0)} / {fmt(profile.get('post'),0)}</p>
    <p>Technical Events · semnal / structură · {text(' · '.join(te.get('horizons',[])))}<br>{text(events)}</p>
    <details><summary>Niveluri și componentele scorului</summary>
    <p>Maxime · {highs} · proiecție brută fără ajustări contractuale {fmt(f['measured'])}</p>
    <p>Minime locale · {', '.join(map(fmt,f['lows'][-5:]))}<br>Maxime locale · {', '.join(map(fmt,f['peaks']))}<br>Respingeri · {', '.join(map(fmt,f['rejects']))}
    <br>Zone de volum estimate din prețul tipic zilnic · {', '.join(map(fmt,f['nodes']))}</p>
    <p>{' · '.join(k+' '+fmt(v,4) for k,v in p['alternatives'].items())}</p>
    <p>{' · '.join(k+' '+pct(v) for k,v in p['parts'].items())}</p></details></details>"""


def panel(plans, stats, market, ctx, assess):
    sections = []
    for blocked in (False, True):
        items = [p for p in plans if p["blocked"] == blocked]
        if not items:
            continue
        title = "Blocate de piață sau date insuficiente" if blocked else "Evaluări independente"
        sections.append(f"<h4>{title} · {len(items)}</h4>")
        for i, p in enumerate(items):
            if i == 5:
                sections.append("<details><summary>Restul scenariilor</summary>")
            liquidity = assess(ctx["rows"][p["symbol"]]) if p["currency"] == "RON" else None
            sections.append(card(p, sizes(p, ctx, liquidity)))
        if len(items) > 5:
            sections.append("</details>")
    if not plans:
        sections.append("<p>Niciun scenariu evaluabil în datele curente.</p>")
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
    return f"""<section class="swing-v2"><style>
    .swing-v2{{margin:20px 0;padding:18px;border:1px solid #cbd5e1;border-radius:15px}}
    .swing-v2 table{{width:100%;font-variant-numeric:tabular-nums}}
    .swing-v2 summary{{cursor:pointer;padding:10px 0;line-height:1.55}}
    .swing-v2 .v2-item{{border-top:1px solid #cbd5e1}}
    .swing-v2 p{{line-height:1.55;overflow-wrap:anywhere}}
    .swing-v2 button{{background:#5140b6;color:white;padding:9px 14px;border:0;border-radius:9px;cursor:pointer}}
    </style><h3>Oportunități Swing V2</h3>
    <p>Exclusiv simulare · scorul nu exprimă probabilitatea de câștig. Nicio comandă către broker.</p>
    <p>SUA · <b>{text(market.get('regime'))}</b> · {text(market.get('reason'))}
    · indici {len(market.get('indices',{}))}/4 · indicatori de participare {sum(x is not None for x in market.get('breadth',{}).values())}/5</p>
    <details><summary>Indicii și participarea pieței · {text(market.get('day'))}</summary>
    <div style="overflow-x:auto"><table><thead><tr><th>Indice</th><th>1 / 3 / 5 / 20 ș.</th>
    <th>Față de SMA20 / 50 / 200</th><th>Pantă pe 5 ș.</th></tr></thead>
    <tbody>{''.join(indicators)}</tbody></table></div>
    <p>VIX {fmt(vix.get('level'))} · schimbare la 5 ședințe {pct(vix.get('r5'))}
    · participare {fmt(breadth.get('breadth'))}% · în creștere {pct(breadth.get('ad'))}
    · maxime din totalul extremelor {pct(breadth.get('highs'))}
    · peste SMA50 / SMA200 {pct(breadth.get('sma50'))} / {pct(breadth.get('sma200'))}</p></details>
    <p>{len(plans)} scenarii pe {len({p['symbol'] for p in plans})} simboluri.
    {stats['scanned']} simboluri evaluate · {stats['missing']} fără istoric V2 · {stats['stale']} vechi.
    Reper SUA S&amp;P 500, BVB TVBETETF. Sursele de evenimente pot fi incomplete.</p>
    <details><summary>Buget lunar și dimensionare</summary>
    <p>P&amp;L lunar {fmt(ctx['pnl'])} € · obiectiv {fmt(ctx['target'])} € · limită {fmt(ctx['limit'])} €
    · toleranță suplimentară {fmt(ctx['tolerance'])} € exclusă din buget · risc disponibil {fmt(ctx['room'])} €.
    Fiecare dimensionare este o alternativă independentă, la prețul maxim, cu stres valutar {pct(ctx['fx_shock'])}.</p>
    <p>Risc la stopuri {fmt(ctx['risk'])} € · ordine în așteptare {fmt(ctx['reserved'])} €
    · buget de bază {fmt(ctx['budget'])} € · conturi cu sold verificat {len(ctx['accounts'])}</p>
    <p>{text(' · '.join(ctx['errors']))}</p></details>{''.join(sections)}</section>"""


def enrich(state, now, factory, budget=8):
    """Bounded rotation on full scans only. Preserve no article text or account data."""
    sources = state.setdefault("swing_v2_sources", {})
    day = str(now.date())
    eligible = [
        r for r in state.get("watchlist", []) if r.get("Currency") == "USD" and r.get("Swing_V2")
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


def generate(state, market, bvb, now, calendar, snapshot, rates, assess, persist=False):
    extra = []
    intraday = {}
    if os.environ.get("SWING_V2_EVENTS"):
        extra = json.loads(Path(os.environ["SWING_V2_EVENTS"]).read_text())
    if os.environ.get("SWING_V2_INTRADAY"):
        data = pd.read_csv(os.environ["SWING_V2_INTRADAY"])
        data.index = pd.to_datetime(data["timestamp"], utc=True)
        intraday = dict(tuple(data.groupby("symbol")))
    plans, stats = collect(state, market, bvb, now, calendar, extra, intraday)
    ctx = risk_context(
        snapshot,
        rates,
        private_policy(now.date()),
        {r["Ticker"]: r for r in state.get("watchlist", [])},
        now.date(),
    )
    html = panel(plans, stats, market, ctx, assess)
    changed = False
    if persist:
        changed = record(state, plans, market, now)
        if market.get("day") and state.get("swing_v2_market") != market:
            state["swing_v2_market"] = market
            changed = True
    return html, changed
