"""Display-only company multiples. Never feed comparative labels into trading rules."""
import math
from statistics import median

from volatility_metrics import positive_number


def _loss(eps, multiple):
    # Prefer reported/estimated EPS. A missing or zero EPS alone is not a loss.
    for raw in (eps, multiple):
        try:
            number = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            return number < 0
    return False


def extract(info, finviz):
    """Display only. Reuse responses already fetched for this instrument."""
    if (str(info.get('quoteType') or '').upper() in {'ETF', 'MUTUALFUND', 'INDEX', 'ETN'}
            or str(info.get('industry') or '').upper().startswith(('ETF', 'ETN', 'FUND'))):
        return {'fund': True}
    result = {'sector': info.get('sector') or ''}
    losses = {
        'pe': _loss(info.get('trailingEps'), info.get('trailingPE')),
        'forwardPE': _loss(info.get('forwardEps'), info.get('forwardPE')),
    }
    for key, yahoo_keys, fallback in (
        ('pe', ('trailingPE',), 'P/E'),
        ('forwardPE', ('forwardPE',), 'Forward P/E'),
        ('peg', ('pegRatio', 'trailingPegRatio'), 'PEG'),
    ):
        if losses.get(key) or (key == 'peg' and any(losses.values())):
            result[key] = {'status': 'loss', 'source': 'Yahoo Finance'}
            continue
        for field in yahoo_keys:
            value = positive_number(info.get(field))
            if value is not None:
                result[key] = {'value': value, 'source': 'Yahoo Finance', 'field': field}
                break
        else:
            value = positive_number(finviz.get(fallback))
            if value is not None:
                result[key] = {'value': value, 'source': 'Finviz'}
    return result


def _symbol(ticker):
    return str(ticker).strip().upper().removesuffix('.US')


def _market(symbol):
    return symbol.rsplit('.', 1)[-1] if '.' in symbol else 'US'


def _values(row):
    data = row.get('Valuation')
    return data if isinstance(data, dict) else {}


def classify(value, reference):
    if value < reference * 0.8:
        return 'Ieftin'
    if value > reference * 1.2:
        return 'Scump'
    return 'Echilibrat'


class Comparisons:
    """Only watchlist rows contribute peers, never private holdings or order data."""

    def __init__(self, rows):
        self.rows = {}
        self.groups = {}
        for row in rows:
            self.include(row)
        for symbol, row in self.rows.items():
            data = _values(row)
            sector = data.get('sector')
            if not sector or sector == '-' or row.get('Data_Refresh_Status') == 'stale_cache':
                continue
            for key in ('pe', 'forwardPE'):
                value = positive_number(data.get(key, {}).get('value'))
                if value:
                    group = self.groups.setdefault((_market(symbol), sector, key), {})
                    group[symbol] = value

    def include(self, row):
        symbol = _symbol(row.get('Ticker') or row.get('symbol') or '')
        if symbol and _values(row):
            self.rows.setdefault(symbol, row)

    def detail(self, ticker, row=None):
        symbol = _symbol(ticker)
        if row is None or not _values(row):
            row = self.rows.get(symbol, {})
        data = _values(row)
        result = dict(data)
        sector = data.get('sector')
        for key in ('pe', 'forwardPE', 'peg'):
            item = data.get(key, {})
            if item and row.get('Data_Refresh_Status') == 'stale_cache':
                result[key] = dict(item, stale=True)
                continue
            value = positive_number(item.get('value'))
            if not value:
                continue
            if key == 'peg':
                reference, count = 1, None
            else:
                group = self.groups.get((_market(symbol), sector, key), {})
                peers = [v for name, v in group.items() if name != symbol]
                count = len(peers)
                if count < 5:
                    continue
                reference = median(peers)
            result[key] = dict(item, reference=reference, count=count,
                               label=classify(value, reference))
        return result
