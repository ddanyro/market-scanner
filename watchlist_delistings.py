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
    return set(_read(Path(filepath).with_name(LEDGER))['removed'])


def _replace(path, content):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False,
                                     encoding='utf-8', newline='') as tmp:
        tmp.write(content)
    os.replace(tmp.name, path)


def _us_status(symbols, client, today):
    """Only a dated withdrawal AND a healthy exchange directory can confirm."""
    result = {}
    try:
        response = client.get(DIRECTORY, timeout=12)
        response.raise_for_status()
        lines = response.text.splitlines()
        stamp = re.match(r'File Creation Time:\s*(\d{8})', lines[-1])
        if not stamp or not 0 <= (today - datetime.strptime(stamp[1], '%m%d%Y').date()).days <= 5:
            return result
        listed = {row['Symbol'] for row in csv.DictReader(lines[:-1], delimiter='|')
                  if row.get('Test Issue') == 'N'}
        if len(listed) < 3000 or not {'AAPL', 'MSFT', 'IBM'} <= listed:
            return result
        result.update({s: 'active' for s in symbols & listed})
        missing = symbols - listed
        if not missing:
            return result
        response = client.get(DELISTED, timeout=12)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, 'html.parser')
        if not soup.title or 'delisted' not in soup.title.get_text().lower():
            return result
        for tr in soup.select('table tr'):
            cells = [td.get_text(strip=True) for td in tr.select('td')]
            if len(cells) != 3 or cells[1] not in missing:
                continue
            day = datetime.strptime(cells[0], '%b %d, %Y').date()
            if day <= today:
                result[cells[1]] = f'Stock Analysis {day} + Nasdaq Trader'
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


def _remove(path, removed):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        rows = [row for row in reader if row['symbol'].strip().upper() not in removed]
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
        _replace(txt, ''.join(line for line in lines if line.strip().upper() not in removed))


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
    for symbol, evidence in sorted(status.items()):
        if evidence == 'active':
            if pending.pop(symbol, None):
                print(f'  [Delistări] {symbol}: contor resetat la 0.')
            ledger['removed'].pop(symbol, None)
        elif evidence:
            previous = pending.get(symbol, {})
            count = previous.get('count', 0) + 1 if previous.get('sources') == evidence else 1
            record = {'count': count, 'date': today.isoformat(), 'sources': evidence}
            print(f'  [Delistări] {symbol}: {count}/{THRESHOLD} · {evidence}')
            if count >= THRESHOLD:
                ledger['removed'][symbol] = record
                pending.pop(symbol, None)
                removed.add(symbol)
            else:
                pending[symbol] = record
    if before != json.dumps(ledger, sort_keys=True):
        _replace(journal, json.dumps(ledger, indent=2, sort_keys=True) + '\n')
    if removed:
        _remove(path, removed)
        print('  [Delistări] Scoase din watchlist: ' + ', '.join(sorted(removed)))
    return removed
