"""Preserve dated observations without copying current broker state or signals."""
from collections import Counter
from datetime import date
from math import isfinite


def accounts_match(left, right):
    def keys(rows):
        return sorted((str(r.get('account_id') or '').strip(),
                       str(r.get('base_currency') or '').upper()) for r in rows)
    identities = keys(left)
    return bool(identities and all(a and c for a, c in identities)
                and identities == keys(right))


def _journal(old, new):
    # An order can have several identical executions. Match occurrences, not orders.
    def key(row):
        if row.get('trade_id'):
            return str(row['trade_id'])
        return tuple(str(row.get(k)) for k in
                     ('order_id', 'trade_time', 'symbol', 'side', 'size', 'price', 'currency'))

    # Identified executions can be re-sent with corrected fields.
    rows = []
    seen = set()
    for row in reversed(new):
        if not isinstance(row, dict) or not row.get('symbol'):
            continue
        if row.get('trade_id'):
            if key(row) in seen:
                continue
            seen.add(key(row))
        rows.append(dict(row))
    rows.reverse()
    remaining = Counter(map(key, rows))
    for row in old:
        if not isinstance(row, dict) or not row.get('symbol'):
            continue
        identity = key(row)
        if row.get("trade_id") and identity in seen:
            continue
        if row.get("trade_id"):
            seen.add(identity)
        if remaining[identity]:
            remaining[identity] -= 1
        else:
            rows.append(dict(row))
    return sorted(rows, key=lambda r: str(r.get('trade_time') or ''))


def broker_history(payload, previous):
    accounts = payload.get('accounts') or []
    if not accounts_match(accounts, previous.get('accounts') or []):
        return
    from ibkr_flex_history import _history_points
    for field, metric in [('nav_history', 'nav'), ('cash_history', 'cash')]:
        prior = previous.get(field) or []
        if not prior:
            continue
        fresh = payload.get(field) or []
        merged = _history_points(prior + fresh, metric)
        payload[field] = merged
        if merged and (not fresh or merged[-1]['date'] > max(
                (p['date'] for p in _history_points(fresh, metric)), default='')):
            print(f"[IBKR] {field} · istoric păstrat până la {merged[-1]['date']}")
    if previous.get('trade_journal'):
        payload['trade_journal'] = _journal(previous['trade_journal'], payload.get('trade_journal') or [])
    if not (payload.get('account_performance') or {}).get('accounts') and previous.get('account_performance'):
        payload['account_performance'] = previous['account_performance']
        payload['performance_cached_at'] = previous.get('performance_cached_at') or previous.get('fetched_at')


def merge_bars(old, new, limit):
    """Combine validated daily bars for the same instrument, newest revision wins."""
    rows = {r['date']: r for r in old + new if isinstance(r, dict) and r.get('date')}
    return [rows[d] for d in sorted(rows)[-limit:]]


def same_instrument(row, old):
    if not old or row.get('Currency') != old.get('Currency'):
        return False
    for field in ('History_Ticker', 'Contract_ID', 'ISIN', 'IBKR_Listing'):
        if old.get(field) and row.get(field) and str(row[field]) != str(old[field]):
            return False
    return True


def day_of(value):
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return ''


def _positive(value):
    try:
        return isfinite(float(value)) and float(value) > 0
    except (ValueError, TypeError, OverflowError):
        return False


def quote_day(row):
    dates = row.get('Chart_Dates') or []
    return day_of(row.get('Market_Data_Observed_At')) or (day_of(dates[-1]) if dates else '')


def remember_metrics(row, old):
    """Keep missing observations out of scoring, peer comparisons and BUY inputs."""
    if not same_instrument(row, old):
        return
    saved = dict(old.get('Historical_Metrics') or {})
    day = quote_day(old) or day_of(old.get('Date'))
    checked = day_of(old.get('Date')) or day
    for key, label in [('pe', 'P/E'), ('forwardPE', 'P/E viitor'), ('peg', 'PEG'),
                       ('RSI', 'RSI'), ('ATR_Native', 'ATR'), ('SMA_50', 'SMA50'),
                       ('SMA_200', 'SMA200')]:
        if key in ('pe', 'forwardPE', 'peg'):
            current = (row.get('Valuation') or {}).get(key) or {}
            previous = (old.get('Valuation') or {}).get(key) or {}
            value, stamp = previous.get('value'), checked
            if current.get('status') == 'loss' or current.get('conflict'):
                saved.pop(label, None)
                continue
            fresh = current.get('value')
        else:
            fresh, value, stamp = row.get(key), old.get(key), day
        if _positive(fresh) or (key == 'RSI' and fresh == 0):
            saved.pop(label, None)
        elif stamp and (_positive(value) or (key == 'RSI' and value == 0)):
            saved[label] = {'value': float(value), 'day': stamp}
    if saved:
        row['Historical_Metrics'] = saved
    else:
        row.pop('Historical_Metrics', None)


def metric_note(row):
    saved = row.get('Historical_Metrics')
    if not isinstance(saved, dict):
        return ''
    return ' · '.join(f"{name} {entry['value']:.2f} ({entry['day']})"
                      for name, entry in saved.items())


def merge_chart(old, row, limit):
    """Keep the chart in a single EUR conversion, with dates and candles aligned."""
    if not same_instrument(row, old):
        return
    dates, values = row.get('Chart_Dates') or [], row.get('Chart_History') or []
    prior, prices = old.get('Chart_Dates') or [], old.get('Chart_History') or []
    if (not prior or len(prior) != len(prices) or len(dates) != len(values)
            or not all(day_of(d) for d in prior + dates)):
        return
    if (len(dates) >= limit and dates == sorted(set(dates)) and dates[-1] >= prior[-1]
            and all(_positive(v) for v in values) and len(row.get("Chart_OHLC") or []) == len(dates)):
        return
    before, after = old.get('Chart_EUR_Per_Native'), row.get('Chart_EUR_Per_Native')
    ratio = float(after) / float(before) if _positive(before) and _positive(after) else 1
    series = {d: round(float(v) * ratio, 4) for d, v in zip(prior, prices) if _positive(v)}
    series.update({d: float(v) for d, v in zip(dates, values) if _positive(v)})
    ordered = sorted(series)[-limit:]
    if not ordered:
        return
    candles = {}
    for source, factor in ((old, ratio), (row, 1)):
        bars = source.get('Chart_OHLC') or []
        stamps = source.get('Chart_Dates') or []
        for index, bar in enumerate(bars):
            if not isinstance(bar, dict) or not _positive(bar.get('close')):
                continue
            stamp = bar.get('date') or (stamps[index] if len(stamps) == len(bars) else None)
            candles[stamp] = {**bar, 'date': stamp, **{
                k: round(float(bar[k]) * factor, 4)
                for k in ('open', 'high', 'low', 'close') if _positive(bar.get(k))}}
    row.update(Chart_Dates=ordered, Chart_History=[series[d] for d in ordered],
               Chart_OHLC=[candles[d] for d in ordered if d in candles
                           and abs(candles[d]['close'] - series[d]) < .001])


def market_history(state, incoming):
    """Archive absent indicators separately so cached data cannot lift a regime."""
    archive = state.setdefault('market_history_archive', {})
    for name, prior in {**archive, **state.get('market_indicators', {})}.items():
        if not isinstance(prior, dict) or not day_of(prior.get('data_as_of')) or name == 'BVB':
            continue
        fresh = incoming.get(name) or {}
        if fresh.get('ticker') and prior.get('ticker') != fresh['ticker']:
            archive.pop(name, None)
            continue
        if (not isinstance(fresh.get('value'), (int, float)) or not isfinite(fresh['value'])
                or day_of(fresh.get('data_as_of')) < day_of(prior['data_as_of'])):
            archive[name] = prior
            incoming.pop(name, None)
            continue
        archive.pop(name, None)
        if prior.get('ohlc'):
            bars = merge_bars(prior['ohlc'], fresh.get('ohlc') or [], 90)
            if bars:
                fresh.update(ohlc=bars, ohlc_as_of=bars[-1]['date'])
        points = {}
        for source in (prior, fresh):
            points.update(zip(source.get('history_dates') or [], source.get('history') or []))
        if points:
            days = sorted(points)[-60:]
            values = [points[d] for d in days]
            fresh.update(history=values, history_dates=days, sparkline=values[-30:])
    return incoming
