"""Independent, forward-only swing experiments. No broker or AI actions."""
from datetime import timedelta
from html import escape

import pandas as pd

from volatility_metrics import positive_number

STRATEGIES = ('pullback', 'breakout', 'continuation')
LABELS = dict(pullback='Revenire', breakout='Depășirea rezistenței', continuation='Continuare')
MARKETS = {'SUA': 'USD', 'România / BVB': 'RON'}


def adjusted_bars(frame):
    """Respect vendor adjustments. Only apply explicit events to declared raw data."""
    frame = frame.copy()
    cols = ['Open', 'High', 'Low', 'Close']
    if 'Adj Close' in frame:
        factors = frame['Adj Close'] / frame.Close
        factors = factors / factors.iloc[-1]
    elif frame.attrs.get('unadjusted') and 'Dividends' in frame and 'Stock Splits' in frame:
        splits = frame['Stock Splits'].fillna(0).replace(0, 1)
        events = (1 - frame.Dividends.fillna(0) / frame.Close.shift()).fillna(1) / splits
        factors = events.shift(-1, fill_value=1).iloc[::-1].cumprod().iloc[::-1]
        frame['Volume'] *= splits.shift(-1, fill_value=1).iloc[::-1].cumprod().iloc[::-1]
    else:
        return frame
    if not factors.map(positive_number).notna().all():
        raise ValueError('invalid adjustment')
    frame[cols] = frame[cols].mul(factors, axis=0)
    delta = frame.Close.diff()
    gains = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    losses = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    frame['RSI'] = 100 - 100/(1+gains/losses)
    return frame


def setups(frame, benchmark, bvb=False):
    """Evaluate three independent confirmed setups on closed sessions only."""
    if (benchmark is None or frame is None or len(frame) < 205
            or len(benchmark) < 61 or 'Volume' not in frame):
        return {}
    try:
        f = adjusted_bars(frame.tail(205))
        f.index = f.index.tz_localize(None).normalize()
        b = benchmark.Close.copy()
        b.index = b.index.tz_localize(None).normalize()
        if not f.index.is_unique or not f.index.is_monotonic_increasing or not b.index.is_unique:
            return {}
        rel = (f.Close / b.reindex(f.index)).tail(61)
        values = f[['Open', 'High', 'Low', 'Close', 'Volume']]
        if (not all(positive_number(x) for x in rel)
                or not all(positive_number(x) for x in values.iloc[:, :4].to_numpy().flat)
                or (f.Low > f[['Open', 'Close']].min(axis=1)).any()
                or (f.High < f[['Open', 'Close']].max(axis=1)).any()):
            return {}
        c, v, h, low = f.Close, f.Volume, f.High, f.Low
        price = c.iloc[-1]
        ma50 = c.rolling(50).mean()
        if price <= max(ma50.iloc[-1], c.tail(200).mean()) or ma50.iloc[-1] <= ma50.iloc[-6]:
            return {}
        rs = {str(n): float((rel.iloc[-1] / rel.iloc[-1-n]) ** (1/n) - 1)
              for n in (10, 20, 60)}
        if min(rs.values()) <= 0:
            return {}
        tr = pd.concat([h-low, (h-c.shift()).abs(), (low-c.shift()).abs()], axis=1).max(axis=1)
        atr = tr.iloc[-15:-1].mean()
        median = v.iloc[-21:-1].median()
        if (not positive_number(atr) or not positive_number(median)
                or not positive_number(v.iloc[-1]) or v.iloc[-21:].isna().any()):
            return {}
        volume = v.iloc[-1] / median
        rsi = f.RSI.iloc[-1]
        resistance = h.iloc[-21:-1].max()
        support = low.iloc[-6:-1].min()
        tight = tr.iloc[-6:-1].mean() < tr.iloc[-21:-6].mean()
        rebound = price > max(h.iloc[-2], f.Open.iloc[-1])
        entry = round(float(h.iloc[-1]) * 1.001, 4)
        result = []

        def add(strategy, floor, target):
            stop = round(float(floor - 0.25 * atr), 4)
            target = round(float(target), 4)
            if 0 < stop < entry < target and entry-stop < 0.10*entry:
                result.append(dict(strategy=strategy, entry_native=entry, stop_native=stop,
                                   target_native=target, rr=round((target-entry)/(entry-stop), 3)))

        ma20 = c.rolling(20).mean()
        base = low.iloc[-21:-6].min()
        if (40 <= rsi <= 65 and rebound and 0.8 <= volume
                and v.iloc[-4:-1].mean() < median and c.iloc[-2] < c.iloc[-5]
                and any(abs(support-x) <= atr for x in (ma20.iloc[-2], ma50.iloc[-2], base))):
            add('pullback', min(support, low.iloc[-1]), resistance)
        width = resistance - low.iloc[-21:-1].min()
        if (50 <= rsi <= 75 and tight and width <= 6*atr and 0 < price-resistance <= atr
                and volume >= (1.5 if bvb else 1.3) and entry <= resistance+1.5*atr):
            add('breakout', min(resistance, low.iloc[-1]), resistance+width)
        if (50 <= rsi <= 70 and rs['10'] > rs['20'] > rs['60']
                and (low.iloc[-6:-1] > ma20.iloc[-6:-1]).all()
                and h.iloc[-6:-1].max()-support <= 3*atr and price > h.iloc[-6:-1].max()
                and volume >= (1.2 if bvb else 1)):
            add('continuation', support, min(price+4*atr, resistance) if resistance > price else price+4*atr)
        if result:
            return dict(session=str(f.index[-1].date()), rs=rs, volume_ratio=round(float(volume), 3),
                        plans=result, atr=float(atr))
    except (AttributeError, KeyError, ValueError, TypeError, IndexError, ArithmeticError):
        return {}
    return {}


def collect(rows, signals, sectors, liquidity, today, *, include_blocked=False):
    selected = []
    for row in rows:
        sample = row.get('Swing_Setups')
        if (not isinstance(sample, dict) or not sample.get('plans')
                or row.get('Data_Refresh_Status') == 'stale_cache'):
            continue
        symbol = row['Ticker']
        bvb = symbol.endswith('.RO')
        market = 'România / BVB' if bvb else 'SUA'
        regime = signals[market].get('regime')
        blocked = regime == 'DEFENSIVE'
        if blocked:
            if not include_blocked:
                continue
        elif regime not in ('FAVORABLE', 'SELECTIVE') or signals[market].get('research_allowed') is not True:
            continue
        day = pd.to_datetime(sample.get('session'), errors='coerce')
        if (pd.isna(day)
                or row.get('Currency') != MARKETS[market] or row.get('History_Ticker') != symbol
                or not (today-timedelta(days=4) <= day.date() <= today)):
            continue
        sector = str(row.get('Sector') or '-')
        rotation = sectors.get(sector) or {}
        status = rotation.get('status')
        if rotation.get('price_timestamp'):
            observed = pd.to_datetime(rotation['price_timestamp'], errors='coerce')
            if pd.isna(observed) or not today-timedelta(days=4) <= observed.date() <= today:
                status = None
        leader = status == 'lider' and not bvb
        # Defensive simulations use the same risk fraction as selective sessions.
        factor = 1 if regime == 'FAVORABLE' else 0.5
        if not bvb and status == 'în deteriorare':
            continue
        if not bvb and not leader:
            factor *= 0.75
        cap = None
        assumed = False
        if bvb:
            assessment = liquidity(row)
            spread = pd.to_numeric(row.get('Spread_Pct'), errors='coerce')
            if pd.isna(spread):
                bid, ask = positive_number(row.get('Bid')), positive_number(row.get('Ask'))
                if bid and ask:
                    spread = 200 * (ask-bid)/(ask+bid)
                else:
                    spread, assumed = 1.0, True
            if (not assessment.get('eligible') or not positive_number(assessment.get('position_cap_eur'))
                    or not 0 <= spread <= 1 or sample['volume_ratio'] < 1):
                continue
            cap = assessment['position_cap_eur']
            if float(spread) > 0.5:
                factor *= 0.5
        for plan in sample['plans']:
            if plan['strategy'] == 'continuation' and not leader:
                continue
            if plan['rr'] < 2 or not positive_number(row.get('Chart_EUR_Per_Native')):
                continue
            selected.append(dict(plan, symbol=symbol, market=market, execution_currency=MARKETS[market],
                                 sector=sector, leader=leader, exposure=factor, regime=regime,
                                 regime_blocked=blocked,
                                 first_seen_at=today.isoformat(), session=sample['session'],
                                 order_type='STOP', fx=row['Chart_EUR_Per_Native'],
                                 cap_eur=cap, atr=sample['atr'], spread_assumed=assumed,
                                 spread_pct=float(spread) if bvb else None))
    return sorted(selected, key=lambda p: (-int(p['leader']), -p['rr'], p['symbol']))


def remember(history, plans):
    result = list(history)
    seen = {(p['symbol'], p['strategy'], p['session']) for p in result}
    for plan in plans:
        key = plan['symbol'], plan['strategy'], plan['session']
        if key not in seen:
            result.append(dict(plan))
            seen.add(key)
    return result


def current_risk(snapshot):
    risk = 0
    incomplete = 0
    for position in snapshot.get('positions', []):
        qty = positive_number(position.get('shares'))
        price = positive_number(position.get('current_price_eur'))
        if not qty or not price:
            incomplete += 1
            continue
        stops = []
        for order in position.get('active_stops', []):
            value = positive_number(order.get('value'))
            count = positive_number(order.get('quantity'))
            if value and count and order.get('order_type') != 'agregat':
                stops.append((value, count))
        for value, count in sorted(stops):
            risk += max(0, price-value) * min(qty, count)
            qty = max(0, qty-count)
        incomplete += int(qty > 0)
    return round(risk, 2), incomplete


def portfolio_risk_html(snapshot):
    risk, incomplete = current_risk(snapshot)
    amount = f'{risk:,.2f}'.translate(str.maketrans(',.', '.,'))
    note = (f'Cel puțin {amount} EUR. Poziții cu acoperire neverificată sau parțială: {incomplete}.'
            if incomplete else f'{amount} EUR')
    return ('<p class="portfolio-stop-risk"><strong>Risc cumulat până la stopurile confirmate</strong>'
            f' · {note}</p>')


def _trial_row(plan):
    def number(value):
        return f'{value:.4f}'.rstrip('0').rstrip('.').replace('.', ',')

    symbol = escape(plan['symbol'])
    currency = escape(plan['execution_currency'])
    status = 'Blocat' if plan['regime_blocked'] else 'Permis'
    entry, stop, target = (plan[k + '_native'] for k in ('entry', 'stop', 'target'))
    link = (f'<button type="button" data-symbol="{symbol}" data-currency="{currency}" '
            f'data-entry="{entry}" data-stop="{stop}" data-target="{target}" '
            f'data-exposure="{plan["exposure"]}" data-status="{status}" '
            f'data-strategy="{LABELS[plan["strategy"]]}" onclick="openSwingDetail(this)" '
            f'aria-label="Grafic și calculator de risc pentru {symbol}" '
            'style="background:none;border:0;padding:6px 0;font:inherit;font-weight:700;'
            f'color:var(--accent-color,#6652d9);text-decoration:underline;cursor:pointer">{symbol}</button>')
    assumption = ' · spread ipotetic 1%' if plan.get('spread_assumed') else ''
    return (f'<tr><td>{link} · {currency}{assumption}</td><td>{number(entry)}</td>'
            f'<td>{number(stop)}</td><td>{number(target)}</td><td>{number(round(plan["rr"], 2))}</td>'
            f'<td>{number(plan["exposure"] * 100)}%</td></tr>')


def panel(plans, watchlist=(), signals=None):
    scanned = sum(isinstance(row.get('Swing_Setups'), dict) for row in watchlist)
    blocked_count = sum(bool(p['regime_blocked']) for p in plans)
    groups = []
    for blocked in (False, True):
        group = [p for p in plans if p['regime_blocked'] == blocked]
        if not group:
            continue
        if blocked:
            groups.append('<h4>Blocate de regimul defensiv · doar simulare</h4>')
            for market in sorted({p['market'] for p in group}):
                verdict = (signals or {}).get(market, {}).get('legacy_verdict')
                reason = ('TVBETETF este sub media de 200 de ședințe.' if market == 'România / BVB' else {
                    'CASH': 'S&P 500 și Nasdaq 100 sunt sub mediile de 200 de ședințe.',
                    'WAIT (PANIC)': 'VIX depășește 30.',
                    'WAIT (FAKE RALLY)': 'Participarea la creștere este sub pragul de 30%.',
                }.get(verdict))
                if reason:
                    groups.append(f'<p>{escape(market)} · {escape(reason)}</p>')
        else:
            groups.append('<h4>Permise de regimul pieței · doar simulare</h4>')
        for strategy, label in LABELS.items():
            subset = [p for p in group if p['strategy'] == strategy]
            if not subset:
                continue
            count = f'5 din {len(subset)}' if len(subset) > 5 else str(len(subset))
            groups.append(f'<p><strong>{label} ({count})</strong></p>'
                          '<div style="overflow-x:auto"><table><thead><tr><th>Simbol</th>'
                          '<th>Intrare STOP</th><th>Stop loss</th><th>Țintă</th><th>R/R</th>'
                          '<th>Buget de risc alocat</th></tr></thead><tbody>'
                          + ''.join(_trial_row(p) for p in subset[:5]) + '</tbody></table></div>')
    hint = ('Selectează simbolul pentru grafic și calculator. R/R arată câștigul potențial '
            'pentru fiecare unitate de risc. Procentul se aplică bugetului de risc.'
            if plans else 'Niciun scenariu identificat. Unele simboluri pot avea date insuficiente.')
    return ('<details class="swing-trials"><summary>Strategii swing în testare · '
            f'{len(plans) - blocked_count} permise · {blocked_count} blocate de regim</summary>'
            f'<p>{hint}</p>' + ''.join(groups) +
            f'<small>Simulare independentă de recomandări · {scanned} din {len(watchlist)} simboluri procesate.</small></details>')
