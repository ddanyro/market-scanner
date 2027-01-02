"""Conservative, per-listing delisting checks for watchlist scans only."""
import csv
import io
import json
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

DIRECTORY = 'https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt'
DELISTED = 'https://stockanalysis.com/actions/delisted/'
CHANGES = 'https://stockanalysis.com/actions/changes/'
BVB = 'https://www.bvb.ro/FinancialInstruments/Details/FinancialInstrumentsDetails.aspx'
YAHOO = 'https://query1.finance.yahoo.com/v8/finance/chart/'
LEDGER = 'watchlist_delistings.json'
THRESHOLD = 3


def _read(path):
    if not path.exists():
        return {'pending': {}, 'removed': {}}
    ledger = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(ledger, dict) or not all(isinstance(ledger.get(k), dict) for k in ('pending', 'removed')):
        raise ValueError('Registru de delistări invalid')
    return ledger


def pending_symbols(filepath='watchlist.csv'):
    return set(_read(Path(filepath).with_name(LEDGER))['pending'])


def blocked(filepath='watchlist.csv'):
    ledger = _read(Path(filepath).with_name(LEDGER))
    return set(ledger['removed']) | set(ledger.get('renamed', {}))


def _replace(path, content):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False,
                                     encoding='utf-8', newline='') as tmp:
        tmp.write(content)
    os.replace(tmp.name, path)


def _us_status(symbols, client, today):
    """Cross-check dated withdrawals and ticker changes against the exchange directory."""
    result = {}
    try:
        response = client.get(DIRECTORY, timeout=12)
        response.raise_for_status()
        lines = response.text.splitlines()
        stamp = re.match(r'File Creation Time:\s*(\d{8})', lines[-1])
        if not stamp or not 0 <= (today - datetime.strptime(stamp[1], '%m%d%Y').date()).days <= 5:
            return result
        names = {row['Symbol']: row.get('Security Name', '')
                 for row in csv.DictReader(lines[:-1], delimiter='|') if row.get('Test Issue') == 'N'}
        listed = set(names)
        if len(listed) < 3000 or not {'AAPL', 'MSFT', 'IBM'} <= listed:
            return result
        result.update({s: 'active' for s in symbols & listed})
        missing = symbols - listed
        if not missing:
            return result
        # A ticker change is distinct from a withdrawal. Require a currently
        # listed successor, and never infer a replacement from a similar name.
        for year in range(today.year, today.year - 3, -1):
            for source in (DELISTED, CHANGES):
                if not missing:
                    return result
                url = source if year == today.year else f'{source}{year}/'
                response = client.get(url, timeout=12)
                response.raise_for_status()
                soup = BeautifulSoup(response.content, 'html.parser')
                title = soup.title.get_text().lower() if soup.title else ''
                if ('delisted' if source == DELISTED else 'change') not in title:
                    return result
                for tr in soup.select('table tr'):
                    cells = [td.get_text(strip=True) for td in tr.select('td')]
                    if len(cells) != (3 if source == DELISTED else 4) or cells[1] not in missing:
                        continue
                    day = datetime.strptime(cells[0], '%b %d, %Y').date()
                    if day > today:
                        continue
                    old = cells[1]
                    missing.remove(old)
                    evidence = f'Stock Analysis {day} + Nasdaq Trader'
                    if source == DELISTED:
                        result[old] = evidence
                    elif cells[2] in listed and re.fullmatch('[A-Z]{1,5}', cells[2]):
                        # Avoid a recycled destination code belonging to another issuer.
                        issuer = re.sub('[^a-z0-9]', '', cells[3].lower())
                        security = re.sub('[^a-z0-9]', '', names[cells[2]].lower())
                        if issuer and security and issuer[:6] == security[:6]:
                            result[old] = (cells[2], evidence)
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
        print('  [Delistări] Verificare SUA incompletă.')
    return result


def _bvb_status(symbol, client):
    try:
        response = client.get(BVB, params={'s': symbol[:-3]}, timeout=8)
        response.raise_for_status()
        page = BeautifulSoup(response.content, 'html.parser')
        status = page.select_one('[id$="_lbStare"]')
        if not status or not page.title or not re.search(
            rf'\bActiuni\s+{re.escape(symbol[:-3])}\b', page.title.get_text(), re.I
        ):
            return None
        status = status.get_text(strip=True).lower()
        if status != 'delistata':
            return 'active' if status in {'tranzactionabila', 'suspendata'} else None
        response = client.get(YAHOO + symbol, params={'range': '1mo', 'interval': '1d'},
                              headers={'User-Agent': 'Mozilla/5.0'}, timeout=8)
        if response.status_code == 200 and response.json()['chart']['result']:
            return 'active'
        if response.status_code == 404:
            error = response.json()['chart']['error']
            if error['code'] == 'Not Found' and 'delisted' in error['description'].lower():
                return 'BVB Delistata + Yahoo Finance'
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def _recent(row, today):
    if not row:
        return False
    dates = row.get('Chart_Dates') or []
    stamps = (row.get('Market_Data_Observed_At'), dates[-1] if dates else None)
    if not any(stamps) and row.get('Data_Refresh_Status') != 'stale_cache':
        # A usable quote without a timestamp is too ambiguous for removal.
        try:
            return float(row.get('Price') or row.get('Price_Native') or 0) > 0
        except (TypeError, ValueError):
            return False
    for stamp in stamps:
        try:
            if today - timedelta(days=7) <= date.fromisoformat(str(stamp)[:10]) <= today:
                return True
        except ValueError:
            pass
    return False


def _protected(folder, portfolio):
    symbols = {str(row.get('Symbol', '')).upper() for row in portfolio}
    for name in ('portfolio.csv', 'tradeville_portfolio.csv', 'tws_positions.csv',
                 'tws_orders.csv', 'tradeville_orders.csv'):
        path = folder / name
        if path.exists():
            with path.open(encoding='utf-8-sig') as stream:
                for row in csv.DictReader(stream):
                    for key in ('Symbol', 'symbol', 'Ticker', 'ticker', 'Raw_Symbol'):
                        if row.get(key):
                            symbols.add(row[key].strip().upper())
    return {s.removesuffix('.RO').removesuffix('.US') for s in symbols}


def _remove(path, removed, changes=None):
    changes = changes or {}
    # Preserve extra CSV fields, existing destinations and the optional TXT subset.
    def transform(items, key, replace):
        occupied = {key(item) for item in items} - removed
        for item in items:
            symbol = key(item)
            if symbol not in removed:
                yield item
            elif symbol in changes and changes[symbol] not in occupied:
                occupied.add(changes[symbol])
                yield replace(item, changes[symbol])

    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        rows = list(transform(list(reader), lambda row: row['symbol'].strip().upper(),
                              lambda row, new: dict(row, symbol=new)))
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=reader.fieldnames, lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    _replace(path, out.getvalue())
    records = [{'symbol': s} for s in sorted({r['symbol'].strip().upper() for r in rows})]
    _replace(path.with_suffix('.json'), json.dumps(records, indent=2))
    txt = path.with_suffix('.txt')
    if txt.exists():
        lines = txt.read_text().splitlines(keepends=True)
        _replace(txt, ''.join(transform(lines, lambda line: line.strip().upper(),
                                        lambda line, new: new + '\n')))


def review(scanned, rows, portfolio, *, filepath='watchlist.csv', client=requests, today=None):
    """One vote per freshly scanned symbol. Unknown results never advance a vote."""
    path = Path(filepath)
    if not path.exists():
        return set()
    today = today or datetime.now(timezone.utc).date()
    journal = path.with_name(LEDGER)
    ledger = _read(journal)
    before = json.dumps(ledger, sort_keys=True)
    pending = ledger['pending']
    with path.open(encoding='utf-8-sig') as stream:
        favorites = {r['symbol'].strip().upper() for r in csv.DictReader(stream)}
    protected = _protected(path.parent, portfolio)
    by_symbol = {row['Ticker']: row for row in rows}
    status = {}
    us, ro = set(), set()
    # A positive observation can reset a pending check even on a cache hit.
    for symbol in (set(scanned) | (set(pending) & set(by_symbol))) & favorites:
        row = by_symbol.get(symbol) or {}
        if symbol.removesuffix('.RO').removesuffix('.US') in protected or _recent(row, today):
            status[symbol] = 'active'
        elif symbol not in scanned:
            continue
        elif re.fullmatch(r'[A-Z]{1,5}', symbol) and row.get('Country') in (None, 'US'):
            us.add(symbol)
        elif re.fullmatch(r'[A-Z0-9]+\.RO', symbol):
            ro.add(symbol)
    if us:
        status.update(_us_status(us, client, today))
    for symbol in sorted(ro):
        status[symbol] = _bvb_status(symbol, client)
    removed = set()
    changes = {}
    for symbol, evidence in sorted(status.items()):
        if evidence == 'active':
            if pending.pop(symbol, None):
                print(f'  [Delistări] {symbol}: contor resetat la 0.')
            ledger['removed'].pop(symbol, None)
        elif evidence:
            new = None
            if isinstance(evidence, tuple):
                new, evidence = evidence
                if new in ledger['removed'] or new in ledger.get('renamed', {}):
                    pending.pop(symbol, None)
                    continue
                evidence = f'{symbol} -> {new} · {evidence}'
            previous = pending.get(symbol, {})
            count = previous.get('count', 0) + 1 if previous.get('sources') == evidence else 1
            record = {'count': count, 'date': today.isoformat(), 'sources': evidence}
            label = 'Redenumiri' if new else 'Delistări'
            print(f'  [{label}] {symbol}: {count}/{THRESHOLD} · {evidence}')
            if count >= THRESHOLD:
                if new:
                    ledger.setdefault('renamed', {})[symbol] = dict(record, symbol=new)
                    changes[symbol] = new
                else:
                    ledger['removed'][symbol] = record
                pending.pop(symbol, None)
                removed.add(symbol)
            else:
                pending[symbol] = record
    if before != json.dumps(ledger, sort_keys=True):
        _replace(journal, json.dumps(ledger, indent=2, sort_keys=True) + '\n')
    if removed:
        _remove(path, removed, changes)
        if removed - changes.keys():
            print('  [Delistări] Scoase din watchlist: ' + ', '.join(sorted(removed - changes.keys())))
    return removed
