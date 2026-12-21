"""Simulare offline pe recomandări înghețate, cu registre separate în USD și RON."""
import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
from statistics import correlation, StatisticsError
from zoneinfo import ZoneInfo

from swing_trials import STRATEGIES, LABELS, MARKETS

TRIALS = (*STRATEGIES, 'combined')


@dataclass(frozen=True)
class Rules:
    capital: float = 10000
    slots: int = 4
    validity: int = 3
    commission: float = 1
    spread_bps: float = 10
    slippage_bps: float = 5
    risk_pct: float = 0.25
    total_risk_pct: float = 1
    sector_pct: float = 20
    monthly_loss_pct: float = 3
    correlation_limit: float = 0.8

    def __post_init__(self):
        if (not all(math.isfinite(v) and v >= 0 for v in vars(self).values())
                or self.capital <= 0 or self.slots < 1 or self.validity < 1
                or self.friction >= 1 or self.correlation_limit > 1
                or max(self.risk_pct, self.total_risk_pct, self.sector_pct, self.monthly_loss_pct) > 100):
            raise ValueError('Parametri de simulare invalizi')

    @property
    def friction(self):
        return (self.spread_bps / 2 + self.slippage_bps) / 10000


def _bars(row, through):
    rate = float(row['Chart_EUR_Per_Native'])
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError
    result = {}
    for bar in row['Chart_OHLC']:
        day = date.fromisoformat(bar['date'])
        if day > through:
            continue
        o, h, low, c = (float(bar[k]) / rate for k in ('open', 'high', 'low', 'close'))
        if (day in result or not all(math.isfinite(x) for x in (o, h, low, c))
                or not 0 < low <= min(o, c) <= max(o, c) <= h):
            raise ValueError
        result[day] = o, h, low, c
    return result


def archive_completed(state):
    """Retain native bars for trial symbols as the 90-session chart rolls forward."""
    tracked = {plan['symbol']: plan['execution_currency']
               for plan in state.get('swing_trial_history', [])}
    changed = False
    for row in state.get('watchlist', []):
        symbol = row.get('Ticker')
        if (symbol not in tracked or tracked[symbol] != row.get('Currency')
                or symbol != row.get('History_Ticker') or not row.get('Swing_Closed_Through')):
            continue
        try:
            bars = _bars(row, date.fromisoformat(row['Swing_Closed_Through']))
        except (ValueError, KeyError, TypeError):
            continue
        archive = state.setdefault('swing_trial_bars', {}).setdefault(symbol, {})
        for day, bar in bars.items():
            if str(day) not in archive:
                archive[str(day)] = list(bar)
                changed = True
    return changed


def correlated(a, b, day, limit):
    # Use only paired completed sessions before the order, never the fill bar.
    dates = sorted(d for d in a.keys() & b.keys() if d < day)[-31:]
    if len(dates) < 21:
        return None

    def returns(prices):
        return [prices[y][3] / prices[x][3] - 1 for x, y in zip(dates, dates[1:])]

    try:
        return correlation(returns(a), returns(b)) >= limit
    except StatisticsError:
        return None


def trial_capacity(plan, fill, stop, positions, prices, day, equity, month_start, rules, friction):
    if not stop < fill < plan['target_native']:
        return 0, 'gap_outside_plan'
    sector = plan['sector']
    used = sum(p['qty'] * max(0, p['mark']-p['stop']*(1-p['friction'])) + rules.commission
               for p in positions.values())
    sector_used = sum(p['qty'] * p['mark'] for p in positions.values() if p['sector'] == sector)
    for symbol in positions:
        match = correlated(prices[plan['symbol']], prices[symbol], day, rules.correlation_limit)
        if match is not False:
            return 0, 'correlated' if match else 'unknown_correlation'
    room = min(equity * rules.total_risk_pct/100 - used,
               month_start * rules.monthly_loss_pct/100 - max(0, month_start-equity) - used,
               equity * rules.risk_pct/100 * plan['exposure'])
    unit_risk = fill*(1+friction) - stop*(1-friction)
    capacity = min((room - 2*rules.commission)/unit_risk,
                   (equity*rules.sector_pct/100 - sector_used)/fill)
    if plan.get('cap_eur') is not None:
        capacity = min(capacity, plan['cap_eur']/plan['fx']/fill)
    return max(0, math.floor(capacity)), 'risk_limit'


def replay(state, market, through, rules=Rules(), strategy=None, staged=True, *, blocked=False):
    if strategy is not None and strategy not in TRIALS:
        raise ValueError('Strategie necunoscută')
    currency = MARKETS[market]
    sources = {r['Ticker']: r for r in state['watchlist']}
    skipped = Counter()
    prices, plans = {}, []
    history = state.get('swing_trial_history' if strategy else 'buy_recommendation_history', [])
    for row in history:
        if strategy and row.get('regime_blocked', False) != blocked:
            continue
        if strategy and strategy != 'combined' and row.get('strategy') != strategy:
            continue
        if row.get('market') != market:
            continue
        symbol, kind = row['symbol'], row.get('order_type')
        try:
            day = date.fromisoformat(row['first_seen_at'][:10])
            if day > through:
                continue
            if kind not in ('LIMIT', 'STOP'):
                skipped['missing_order_type'] += 1
                continue
            source = sources.get(symbol, {})
            archived = state.get('swing_trial_bars', {}).get(symbol) if strategy else None
            if archived and symbol not in prices:
                source = dict(Currency=currency, History_Ticker=symbol, Chart_EUR_Per_Native=1,
                              Chart_OHLC=[dict(date=d, open=o, high=h, low=l, close=c)
                                          for d, (o,h,l,c) in archived.items()])
            if (symbol.endswith('.RO') != (currency == 'RON')
                    or row.get('execution_currency') != currency
                    or (not archived and (source.get('Currency') != currency
                                          or source.get('History_Ticker', symbol) != symbol))):
                skipped['missing_or_incompatible_listing'] += 1
                continue
            entry, stop, target = (float(row[k + '_native']) for k in ('entry', 'stop', 'target'))
            if strategy and (not 0 < float(row['exposure']) <= 1 or not row['sector']
                             or (row.get('cap_eur') is not None and not float(row['fx']) > 0)):
                raise ValueError
            if not 0 < stop < entry < target or not math.isfinite(target):
                raise ValueError
            if symbol not in prices:
                end = through
                if strategy and source.get('Swing_Closed_Through'):
                    end = min(end, date.fromisoformat(source['Swing_Closed_Through']))
                prices[symbol] = _bars(source, end)
            if not prices[symbol] or min(prices[symbol]) > day:
                skipped['missing_initial_history'] += 1
                continue
            plans.append((day, symbol, kind, entry, stop, target, row))
        except (KeyError, TypeError, ValueError, OverflowError):
            skipped['invalid_levels_or_history'] += 1

    plans.sort(key=lambda p: (p[0], not p[-1].get('leader', False), -p[-1].get('rr', 0) if strategy else 0, p[1]))
    cash = peak = rules.capital
    drawdown = 0
    positions, pending, trades = {}, {}, []
    sessions = sorted({day for bars in prices.values() for day in bars})
    cursor = 0
    fee = rules.commission
    month = None
    equity = month_start = rules.capital
    for day in sessions:
        if month != (day.year, day.month):
            month = day.year, day.month
            month_start = equity
        # New signals become eligible only on a later trading day.
        while cursor < len(plans) and plans[cursor][0] < day:
            signal, symbol, kind, entry, stop, target, plan = plans[cursor]
            cursor += 1
            if symbol in positions or symbol in pending:
                skipped['overlap'] += 1
                continue
            pending[symbol] = [kind, entry, stop, target, rules.validity, plan]
        # Never fund today's entries from today's exits (unknown intraday sequence).
        for symbol in list(pending):
            bar = prices[symbol].get(day)
            if not bar:
                continue
            o, high, low, close = bar
            kind, entry, stop, target, remaining, plan = pending[symbol]
            if (low > entry if kind == 'LIMIT' else high < entry):
                if remaining == 1:
                    skipped['expired'] += 1
                    del pending[symbol]
                else:
                    pending[symbol][4] -= 1
                continue
            del pending[symbol]
            fill = min(o, entry) if kind == 'LIMIT' else max(o, entry)
            friction = rules.friction
            if strategy and plan.get('spread_pct') is not None:
                friction = max(friction, plan['spread_pct']/200 + rules.slippage_bps/10000)
            unit_cost = fill * (1 + friction)
            qty = math.floor((min(cash, rules.capital / rules.slots) - fee) / unit_cost)
            if strategy:
                cap, reason = trial_capacity(plan, fill, stop, positions, prices, day,
                                             equity, month_start, rules, friction)
                if cap <= 0:
                    skipped[reason] += 1
                    continue
                qty = min(qty, cap)
            if len(positions) >= rules.slots or qty < 1:
                skipped['capacity'] += 1
                continue
            cost = qty * unit_cost + fee
            cash -= cost
            positions[symbol] = dict(day=day, qty=qty, stop=stop, target=target,
                                     cost=cost, proceeds=0, distance=entry-stop,
                                     partial=False, mark=fill, fill=fill, friction=friction,
                                     sector=plan.get('sector'), sessions=0, review=False,
                                     lows=[], ranges=[], timed_exit=False)
            if strategy and staged:
                positions[symbol]['distance'] = fill-stop
                positions[symbol]['ranges'] = [plan.get('atr') or fill-stop] * 14
        for symbol, pos in list(positions.items()):
            bar = prices[symbol].get(day)
            if not bar:
                continue
            o, high, low, close = bar
            friction = pos['friction']
            prior = pos['mark']
            pos['mark'] = close
            advanced = bool(strategy and staged)
            threshold = pos['fill'] + (2 if advanced else 1)*pos['distance']
            stop, target = pos['stop'], pos['target']
            # Conservative ambiguity policy. No favorable intraday fill on entry day.
            reason = None
            if pos['timed_exit']:
                price, reason = o, 'time'
            elif low <= stop:
                price = min(stop, o if pos['day'] != day else pos['fill'])
                reason = 'stop'
            elif pos['day'] != day and high >= target:
                price, reason = target, 'target'
            elif (pos['day'] != day and not pos['partial'] and pos['qty'] >= 2
                  and high >= threshold):
                price, reason = threshold, 'partial'
                pos['partial'] = True
            if reason:
                qty = pos['qty'] // 2 if reason == 'partial' else pos['qty']
                proceeds = qty * price * (1 - friction) - fee
                cash += proceeds
                pos['proceeds'] += proceeds
                pos['qty'] -= qty
                if not pos['qty']:
                    trades.append(dict(symbol=symbol, opened=str(pos['day']), closed=str(day),
                                       fill=pos['fill'], exit=price, partial=pos['partial'],
                                       reviewed=pos['review'], sessions=pos['sessions'],
                                       reason=reason, net=pos['proceeds'] - pos['cost']))
                    del positions[symbol]
                    continue
            # Today's close can only tighten tomorrow's stop.
            if not advanced:
                pos['stop'] = max(stop, close - pos['distance'])
            elif day != pos['day']:
                pos['sessions'] += 1
                pos['lows'].append(low)
                pos['ranges'].append(max(high-low, abs(high-prior), abs(low-prior)))
                progress = (high - pos['fill']) / pos['distance']
                if progress >= 1:
                    pos['review'] = True
                if progress >= 1.5:
                    pos['stop'] = max(stop, pos['fill'])
                if progress >= 2 or pos.get('trailing'):
                    pos['trailing'] = True
                    ranges = pos['ranges'][-14:]
                    atr = sum(ranges)/len(ranges)
                    pos['stop'] = max(pos['stop'], min(close-2*atr, min(pos['lows'][-3:])-0.25*atr))
                horizon = 7 if currency == 'RON' else 5
                if pos['sessions'] >= horizon and not pos['review'] and close <= pos['fill']:
                    pos['timed_exit'] = True
        equity = cash + sum(p['qty'] * p['mark'] for p in positions.values())
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    pnl = [t['net'] for t in trades]
    losses = -sum(x for x in pnl if x < 0)
    return dict(currency=currency, skipped=dict(skipped), closed=len(pnl),
                pending=len(pending) + len(plans) - cursor, open=len(positions),
                mean_net=sum(pnl) / len(pnl) if pnl else None,
                profit_factor=sum(x for x in pnl if x > 0) / losses if losses else None,
                win_pct=100 * sum(x > 0 for x in pnl) / len(pnl) if pnl else None,
                max_drawdown_pct=100 * drawdown if positions or trades else None,
                trades=trades)


def comparison_html(state, through):
    return ''.join(_comparison_group(state, through, blocked) for blocked in (False, True))


def _comparison_group(state, through, blocked):
    group = 'Blocate de regimul defensiv' if blocked else 'Permise de regim'
    rows = []
    def metric(value):
        return '—' if value is None else f'{value:.2f}'

    for market, currency in MARKETS.items():
        strategies = {p['strategy'] for p in state['swing_trial_history']
                      if p.get('market') == market and p.get('regime_blocked', False) == blocked
                      and p.get('strategy') in STRATEGIES and p['first_seen_at'][:10] <= through.isoformat()}
        for name in TRIALS:
            if name not in strategies and not (name == 'combined' and len(strategies) > 1):
                continue
            for staged in (False, True):
                result = replay(state, market, through, strategy=name, staged=staged, blocked=blocked)
                cells = [market, LABELS.get(name, 'Împreună'), 'În trepte' if staged else 'Inițială',
                         result['closed'], result['open'], result['pending'], sum(result['skipped'].values()),
                         metric(result['mean_net']) + ' ' + currency, metric(result['profit_factor']),
                         metric(result['win_pct']), metric(result['max_drawdown_pct'])]
                rows.append('<tr>' + ''.join(f'<td>{v}</td>' for v in cells) + '</tr>')
    if not rows:
        return ''
    return (f'<details><summary>Rezultate simulate până la {through} · {group}</summary>'
            '<p>Aceleași scenarii sunt testate cu două reguli de ieșire. Nu aduna rândurile. '
            'Ieșirea inițială permite vânzarea parțială la un câștig egal cu riscul inițial. '
            'Ieșirea în trepte permite vânzarea parțială la dublul riscului și ajustează stopul progresiv.</p>'
            '<div style="overflow-x:auto"><table><thead><tr><th>Piață</th><th>Strategie</th>'
            '<th>Ieșire</th><th>Închise</th><th>Deschise</th><th>În așteptare</th>'
            '<th>Omise sau expirate</th><th>Medie netă</th><th>Profit factor</th>'
            '<th>Câștigătoare %</th><th>Scădere maximă %</th></tr></thead><tbody>'
            + ''.join(rows) + '</tbody></table></div>'
            '<p>Capital simulat separat pentru fiecare variantă. Liniuța indică o valoare '
            'indisponibilă. Sunt incluse numai barele disponibile.</p></details>')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trials', action='store_true', help='Compare exits per strategy and market')
    parser.add_argument('state', nargs='?', type=Path, default=Path('dashboard_state.json'))
    yesterday = datetime.now(ZoneInfo('America/New_York')).date() - timedelta(days=1)
    parser.add_argument('--through', type=date.fromisoformat, default=yesterday)
    for key, value in vars(Rules()).items():
        parser.add_argument('--' + key.replace('_', '-'), type=float if key not in ('slots', 'validity') else int, default=value)
    args = vars(parser.parse_args())
    state = json.loads(args.pop('state').read_text(encoding='utf8'))
    through = args.pop('through')
    trials = args.pop('trials')
    rules = Rules(**args)
    print(json.dumps({'through': str(through), 'rules': args, 'markets': {
        market: ({name: {label: replay(state, market, through, rules, name, staged)
                         for label, staged in [('baseline', False), ('staged', True)]}
                  for name in TRIALS} if trials else replay(state, market, through, rules))
        for market in ('SUA', 'România / BVB')
    }}, ensure_ascii=False, indent=2, allow_nan=False))
