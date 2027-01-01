"""Display-only company multiples. Never feed comparative labels into trading rules."""
import math
import time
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
    """Use public watchlist and BVB research peers, never holdings or orders."""

    def __init__(self, rows, *, research=(), bvb=None, universe=()):
        self.rows = {}
        self.groups = {}
        self.bvb = bvb or {}
        members = {r.get('symbol') for r in universe if r.get('symbol')}
        for row in rows:
            self.include(row)
        for row in research:
            symbol = _symbol(row.get('Ticker') or '')
            if symbol.endswith('.RO') and (not members or symbol in members):
                self.include(row)
        for symbol, row in self.rows.items():
            data = self._data(symbol, row)
            sector = data.get('sector')
            if not sector or sector == '-' or row.get('Data_Refresh_Status') == 'stale_cache':
                continue
            for key in ('pe', 'forwardPE'):
                item = data.get(key, {})
                if item.get('conflict') or item.get('stale'):
                    continue
                value = positive_number(item.get('value'))
                if value:
                    group = self.groups.setdefault((_market(symbol), sector, key), {})
                    group[symbol] = value

    def include(self, row):
        symbol = _symbol(row.get('Ticker') or row.get('symbol') or '')
        if symbol and (_values(row) or symbol in self.bvb):
            self.rows.setdefault(symbol, row)

    def _data(self, symbol, row):
        data = _values(row)
        if not symbol.endswith('.RO') or data.get('fund'):
            return data
        # Older batches still provide sector metadata, but not current multiples.
        cached_at = positive_number(row.get('_cached_at'))
        result = {} if cached_at and time.time() - cached_at > 14 * 86400 else dict(data)
        sector = data.get('sector') or row.get('Sector')
        if isinstance(sector, str):
            result['sector'] = sector.strip()
        official = self.bvb.get(symbol)
        current = result.get('pe', {})
        if official and official.get('cached_day') and current:
            return result
        if official and current:
            if (official['pe'] < 0) != (current.get('status') == 'loss'):
                result['pe'] = dict(current, conflict=official['pe'], period=official['period'])
        elif official:
            item = dict(source='BVB', period=official['period'])
            if official.get('cached_day'):
                item.update(stale=True, cached_day=official['cached_day'])
            if official['pe'] < 0:
                item['status'] = 'loss'
                result['peg'] = dict(item)
            else:
                item['value'] = official['pe']
            result['pe'] = item
        return result

    def detail(self, ticker, row=None):
        symbol = _symbol(ticker)
        if row is not None and row.get('Currency') == 'RON' and '.' not in symbol:
            symbol += '.RO'
        if row is None or (not _values(row) and symbol in self.rows):
            row = self.rows.get(symbol, {})
        data = self._data(symbol, row if row is not None else {})
        result = dict(data)
        sector = data.get('sector')
        for key in ('pe', 'forwardPE', 'peg'):
            item = data.get(key, {})
            if item and (item.get('stale') or row.get('Data_Refresh_Status') == 'stale_cache'):
                result[key] = dict(item, stale=True)
                continue
            value = positive_number(item.get('value'))
            if not value or item.get('conflict'):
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
