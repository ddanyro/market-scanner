"""Public BVB trailing multiples for the company detail view only."""
from datetime import date, timedelta
import re
import time

from bs4 import BeautifulSoup
import requests

URL = 'https://bvb.ro/FinancialInstruments/SelectedData/Indicators'
KEY = 'bvb_valuation_tables'


def parse(page, tab):
    if not page.select_one(f'li.active #{tab}'):
        raise ValueError('segment BVB incorect')
    rows = page.select('table#gv tr')
    if not rows:
        raise ValueError('tabel BVB absent')
    headers = [node.get_text(strip=True) for node in rows[0].select('th,td')]
    if not {'Simbol', 'ISIN', 'PER', 'Data PER'} <= set(headers):
        raise ValueError('coloane BVB incomplete')
    result = {}
    for tr in rows[1:]:
        fields = [cell.get_text(strip=True) for cell in tr.select('td')]
        if len(fields) != len(headers):
            continue
        record = dict(zip(headers, fields))
        raw = record['PER']
        if not re.fullmatch(r'-?\d+(?:\.\d{3})*(?:,\d+)?', raw):
            continue
        try:
            day, month, year = map(int, record['Data PER'].split('.'))
            period = date(year, month, day)
        except ValueError:
            continue
        value = float(raw.replace('.', '').replace(',', '.'))
        if value and record['Simbol'] and record['ISIN']:
            symbol = record['Simbol'].upper() + '.RO'
            result[symbol] = dict(isin=record['ISIN'], period=str(period), pe=value)
    if not result:
        raise ValueError('niciun PER valid')
    return result


def refresh(state, today, *, now=None):
    tables = state.setdefault(KEY, {})
    stamp = time.time() if now is None else now
    fresh = {tab for tab, table in tables.items()
             if table.get('records') and table.get('day', '') <= str(today)
             and isinstance(table.get('checked_at'), (int, float))
             and 0 <= stamp - table['checked_at'] < 86400}
    if {'lb0', 'lb1'} <= fresh:
        print('[BVB] PER Principal și AeRO din cache (24h)')
        return
    with requests.Session() as client:
        for tab, label in [('lb0', 'Principal'), ('lb1', 'AeRO')]:
            if tab == 'lb1' and tab in fresh:
                continue
            try:
                if tab == 'lb0':
                    response = client.get(URL, timeout=(5, 20))
                else:
                    # Follow the public AeRO tab using the form from the same session.
                    link = page.select_one('a#lb1')
                    if not link or link.get_text(strip=True) != 'AeRO':
                        raise ValueError('fila AeRO lipsește')
                    form = {e['name']: e.get('value', '') for e in
                            page.select('form input[type=hidden][name^="__"]')}
                    form.update(__EVENTTARGET='ctl00$ctl00$body$rightColumnPlaceHolder$TabsControlPiete$lb1',
                                __EVENTARGUMENT='')
                    response = client.post(URL, data=form, timeout=(5, 20))
                response.raise_for_status()
                page = BeautifulSoup(response.content, 'html.parser')
                if tab in fresh:  # GET still needed for the AeRO form.
                    continue
                records = parse(page, tab)
                previous = tables.get(tab) or {}
                for symbol, old in previous.get('records', {}).items():
                    fresh_item = records.get(symbol)
                    if fresh_item and (old['isin'] != fresh_item['isin']
                                       or old['period'] <= fresh_item['period']):
                        continue
                    observed = old.get('cached_day', previous.get('day', ''))
                    if str(today - timedelta(days=7)) <= observed <= str(today):
                        records[symbol] = dict(old, cached_day=observed)
                tables[tab] = dict(day=str(today), records=records, checked_at=stamp)
                print(f'[BVB] {label} · {len(records)} valori PER preluate')
            except (requests.RequestException, ValueError) as error:
                print(f'[BVB] {label} · PER indisponibil ({error}). Păstrăm ultima copie validă.')
                if tab == 'lb0' and isinstance(error, requests.RequestException):
                    break


def available(state, today):
    """Restrict fallback data by snapshot age, reporting period and listing identity."""
    universe = {r['symbol']: r.get('isin') for r in state.get('bvb_equity_universe', []) if r.get('symbol')}
    result = {}
    for table in state.get(KEY, {}).values():
        if not str(today - timedelta(days=7)) <= table['day'] <= str(today):
            continue
        for symbol, item in table['records'].items():
            if item.get('cached_day', table['day']) < str(today - timedelta(days=7)):
                continue
            if universe.get(symbol) and universe[symbol] != item['isin']:
                continue
            if not str(today - timedelta(days=548)) <= item['period'] <= str(today):
                continue
            result[symbol] = item
    return result
