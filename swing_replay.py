"""Simulare offline pe recomandări înghețate, cu registre separate în USD și RON."""
import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Rules:
    capital: float = 10000
    slots: int = 4
    validity: int = 3
    commission: float = 1
    spread_bps: float = 10
    slippage_bps: float = 5

    def __post_init__(self):
        if (not all(math.isfinite(v) and v >= 0 for v in vars(self).values())
                or self.capital <= 0 or self.slots < 1 or self.validity < 1
                or self.friction >= 1):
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


def replay(state, market, through, rules=Rules()):
    currency = {'SUA': 'USD', 'România / BVB': 'RON'}[market]
    sources = {r['Ticker']: r for r in state['watchlist']}
    skipped = Counter()
    prices, plans = {}, []
    for row in state['buy_recommendation_history']:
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
            if (symbol.endswith('.RO') != (currency == 'RON')
                    or row.get('execution_currency') != currency
                    or source.get('Currency') != currency
                    or source.get('History_Ticker', symbol) != symbol):
                skipped['missing_or_incompatible_listing'] += 1
                continue
            entry, stop, target = (float(row[k + '_native']) for k in ('entry', 'stop', 'target'))
            if not 0 < stop < entry < target or not math.isfinite(target):
                raise ValueError
            if symbol not in prices:
                prices[symbol] = _bars(source, through)
            if not prices[symbol] or min(prices[symbol]) > day:
                skipped['missing_initial_history'] += 1
                continue
            plans.append((day, symbol, kind, entry, stop, target))
        except (KeyError, TypeError, ValueError, OverflowError):
            skipped['invalid_levels_or_history'] += 1

    plans.sort()
    cash = peak = rules.capital
    drawdown = 0
    positions, pending, trades = {}, {}, []
    sessions = sorted({day for bars in prices.values() for day in bars})
    cursor = 0
    fee, friction = rules.commission, rules.friction
    for day in sessions:
        # New signals become eligible only on a later trading day.
        while cursor < len(plans) and plans[cursor][0] < day:
            signal, symbol, kind, entry, stop, target = plans[cursor]
            cursor += 1
            if symbol in positions or symbol in pending:
                skipped['overlap'] += 1
                continue
            pending[symbol] = [kind, entry, stop, target, rules.validity]
        # Never fund today's entries from today's exits (unknown intraday sequence).
        for symbol in list(pending):
            bar = prices[symbol].get(day)
            if not bar:
                continue
            o, high, low, close = bar
            kind, entry, stop, target, remaining = pending[symbol]
            if (low > entry if kind == 'LIMIT' else high < entry):
                if remaining == 1:
                    skipped['expired'] += 1
                    del pending[symbol]
                else:
                    pending[symbol][-1] -= 1
                continue
            del pending[symbol]
            fill = min(o, entry) if kind == 'LIMIT' else max(o, entry)
            unit_cost = fill * (1 + friction)
            qty = math.floor((min(cash, rules.capital / rules.slots) - fee) / unit_cost)
            if len(positions) >= rules.slots or qty < 1:
                skipped['capacity'] += 1
                continue
            cost = qty * unit_cost + fee
            cash -= cost
            positions[symbol] = dict(day=day, qty=qty, stop=stop, target=target,
                                     cost=cost, proceeds=0, distance=entry-stop,
                                     partial=False, mark=close, fill=fill)
        for symbol, pos in list(positions.items()):
            bar = prices[symbol].get(day)
            if not bar:
                continue
            o, high, low, close = bar
            pos['mark'] = close
            stop, target = pos['stop'], pos['target']
            # Conservative ambiguity policy. No favorable intraday fill on entry day.
            reason = None
            if low <= stop:
                price = min(stop, o if pos['day'] != day else pos['fill'])
                reason = 'stop'
            elif pos['day'] != day and high >= target:
                price, reason = target, 'target'
            elif (pos['day'] != day and not pos['partial'] and pos['qty'] >= 2
                  and high >= pos['fill'] + pos['distance']):
                price, reason = pos['fill'] + pos['distance'], 'partial'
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
                                       reason=reason, net=pos['proceeds'] - pos['cost']))
                    del positions[symbol]
                    continue
            # Today's close can only tighten tomorrow's stop.
            pos['stop'] = max(stop, close - pos['distance'])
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


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('state', nargs='?', type=Path, default=Path('dashboard_state.json'))
    yesterday = datetime.now(ZoneInfo('America/New_York')).date() - timedelta(days=1)
    parser.add_argument('--through', type=date.fromisoformat, default=yesterday)
    for key, value in vars(Rules()).items():
        parser.add_argument('--' + key.replace('_', '-'), type=float if key not in ('slots', 'validity') else int, default=value)
    args = vars(parser.parse_args())
    state = json.loads(args.pop('state').read_text(encoding='utf8'))
    through = args.pop('through')
    rules = Rules(**args)
    print(json.dumps({'through': str(through), 'rules': args, 'markets': {
        market: replay(state, market, through, rules) for market in ('SUA', 'România / BVB')
    }}, ensure_ascii=False, indent=2, allow_nan=False))
