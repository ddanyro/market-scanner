import json
from datetime import date
from unittest.mock import Mock

import pytest
import requests

import market_scanner as scanner
import watchlist_delistings as checks


TODAY = date(2026, 12, 18)


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'watchlist.csv').write_text('symbol,extra\nOLD,1\nSIF2.RO,2\nAAPL,3\n')
    (tmp_path / 'watchlist.txt').write_text('OLD\nAAPL\n')
    return tmp_path


def directory(*extra, day='12182026'):
    symbols = ['IBM', 'MSFT', 'AAPL', *extra] + [f'X{i}' for i in range(3000)]
    text = 'Symbol|Test Issue\n' + ''.join(f'{s}|N\n' for s in symbols)
    return Mock(text=text + f'File Creation Time: {day}11:02|||')


def removed():
    return Mock(content=b'<title>Latest Delisted Stocks</title><table><tr>'
                b'<td>Dec 01, 2026</td><td>OLD</td><td>Company</td></tr></table>')


def review(*responses, scanned=('OLD',), rows=(), portfolio=()):
    client = Mock()
    client.get.side_effect = responses
    return checks.review(scanned, rows, portfolio, today=TODAY, client=client)


def ledger(files):
    return json.loads((files / checks.LEDGER).read_text())


def test_three_checks_reset_then_three_new_checks_and_no_auto_readd(files, monkeypatch):
    for _ in range(2):
        assert not review(directory(), removed(), scanned=['OLD', 'OLD'])
    assert ledger(files)['pending']['OLD']['count'] == 2
    assert not review(directory('OLD'))
    assert not ledger(files)['pending']
    for _ in range(2):
        assert not review(directory(), removed())
    assert 'OLD' in (files / 'watchlist.csv').read_text()
    assert review(directory(), removed()) == {'OLD'}
    assert checks.blocked() == {'OLD'}
    assert (files / 'watchlist.csv').read_text() == 'symbol,extra\nSIF2.RO,2\nAAPL,3\n'
    assert (files / 'watchlist.txt').read_text() == 'AAPL\n'
    assert json.loads((files / 'watchlist.json').read_text()) == [{'symbol': 'AAPL'}, {'symbol': 'SIF2.RO'}]
    monkeypatch.setattr(scanner.requests, 'get', Mock(return_value=Mock(
        text='<a href="https://finviz.com/quote.ashx?t=OLD">OLD</a>')))
    scanner.sync_watchlist_from_remote()
    assert 'OLD' not in (files / 'watchlist.csv').read_text()
    assert not scanner._promote_validated_external_candidates(
        {'buy_recommendations': [{'symbol': 'OLD', 'verdict': 'Candidat valid'}]},
        [{'symbol': 'OLD', 'candidate_source': 'external_research'}])


def test_unavailable_sources_and_cache_never_increment_and_recent_quote_resets(files):
    review(directory(), removed())
    review(requests.Timeout())
    review(directory(), requests.HTTPError('403'))
    review(directory(), Mock(content=b'<title>Just a moment</title>'))
    review(directory(day='12012026'))
    review(Mock(text='Symbol|Test Issue\nFile Creation Time: 1218202611:02'))
    review(scanned=[])
    assert ledger(files)['pending']['OLD']['count'] == 1
    review(rows=[{'Ticker': 'OLD', 'Market_Data_Observed_At': '2026-12-17T17:10:00Z'}])
    assert ledger(files)['pending'] == {}


def test_held_and_ordered_symbols_are_protected(files):
    review(directory(), removed())
    review(portfolio=[{'Symbol': 'OLD'}])
    assert not ledger(files)['pending']
    (files / 'tradeville_orders.csv').write_text('Symbol,Action\nOLD,BUY\n')
    for _ in range(3):
        assert not review(directory(), removed())
    assert not ledger(files)['pending']


def test_bvb_needs_explicit_exchange_and_yahoo_confirmation(files):
    def bvb(status):
        return Mock(content=(f'<title>BVB - Actiuni SIF2 Firm</title>'
                             f'<span id="ctl_lbStare">{status}</span>').encode())
    yahoo = Mock(status_code=404)
    yahoo.json.return_value = {'chart': {'error': {
        'code': 'Not Found', 'description': 'No data found, symbol may be delisted'}}}
    args = {'scanned': ['SIF2.RO']}
    review(bvb('Delistata'), yahoo, **args)
    review(bvb('Delistata'), Mock(status_code=403), **args)
    assert ledger(files)['pending']['SIF2.RO']['count'] == 1
    review(bvb('Suspendata'), **args)
    assert not ledger(files)['pending']
    for _ in range(2):
        assert not review(bvb('Delistata'), yahoo, **args)
    assert review(bvb('Delistata'), yahoo, **args) == {'SIF2.RO'}


def test_scanner_removes_stale_snapshot_only_on_third_actual_scan(files, monkeypatch):
    monkeypatch.setattr(scanner, 'load_watchlist', lambda: ['OLD'])
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data', Mock())
    monkeypatch.setattr(scanner, '_enrich_ibkr_candidate_context', lambda rows: rows)
    monkeypatch.setattr(scanner, 'process_watchlist_ticker', lambda *args: None)
    monkeypatch.setattr(checks, '_us_status', lambda *args: {'OLD': 'confirmed'})
    state = {'watchlist': [{'Ticker': 'OLD', '_cached_at': 1}],
             'external_buy_research': [{'Ticker': 'OLD'}]}
    for i in range(3):
        scanner.update_watchlist_data(state, {}, 15, sync_remote=False)
        assert bool(state['watchlist']) == (i < 2)
    assert not state['external_buy_research']


def test_pending_symbol_rechecked_despite_cache_and_positive_quote_resets(files, monkeypatch):
    review(directory(), removed())
    monkeypatch.setattr(scanner, 'load_watchlist', lambda: ['OLD'])
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data', Mock())
    monkeypatch.setattr(scanner, '_enrich_ibkr_candidate_context', lambda rows: rows)
    monkeypatch.setattr(scanner.market_data, 'is_fresh', lambda *a, **kw: True)
    process = Mock(return_value={'Ticker': 'OLD', 'Price': 10})
    monkeypatch.setattr(scanner, 'process_watchlist_ticker', process)
    state = {'watchlist': [dict(Ticker='OLD', Company_Name='Old', Strategy='S',
                                Currency='USD', Volume=1)]}
    scanner.update_watchlist_data(state, {}, 15, sync_remote=False)
    process.assert_called_once()
    assert not ledger(files)['pending']


def test_rename_requires_active_successor_and_three_consistent_votes(files):
    empty = Mock(content=b'<title>Delisted stocks</title>')
    change = Mock(content=b'<title>Stock ticker changes</title><table><tr>'
                  b'<td>Dec 01, 2026</td><td>OLD</td><td>NEW</td><td>Example</td></tr></table>')
    successor = directory('NEW')
    successor.text = successor.text.replace('Test Issue\n', 'Test Issue|Security Name\n').replace(
        'NEW|N\n', 'NEW|N|Example Inc\n')
    assert not review(directory(), empty, change)
    assert not (files / checks.LEDGER).exists()
    for _ in range(2):
        assert not review(successor, empty, change)
    assert review(successor, empty, change) == {'OLD'}
    assert ledger(files)['renamed']['OLD']['symbol'] == 'NEW'
    assert 'OLD' in checks.blocked() and 'NEW' not in checks.blocked()
    assert (files / 'watchlist.csv').read_text() == 'symbol,extra\nNEW,1\nSIF2.RO,2\nAAPL,3\n'
    assert (files / 'watchlist.txt').read_text() == 'NEW\nAAPL\n'
    assert {'symbol': 'NEW'} in json.loads((files / 'watchlist.json').read_text())


def test_previous_year_delisting_counts_once(files):
    empty = Mock(content=b'<title>Delisted stocks</title>')
    changes = Mock(content=b'<title>Stock ticker changes</title>')
    archive = Mock(content=removed().content.replace(b'2026', b'2025'))
    client = Mock()
    client.get.side_effect = [directory(), empty, changes, archive]
    checks.review(['OLD'], [], [], today=TODAY, client=client)
    assert client.get.call_args.args[0] == checks.DELISTED + '2025/'
    assert ledger(files)['pending']['OLD']['count'] == 1


def test_conflicting_listing_and_class_aliases(tmp_path):
    import ibkr_mcp as mcp
    item = dict(symbol='MOG A', country_code='US', currency='USD', exchange='NYSE',
                underlying_contract_id=123, sections=[dict(security_type='STK')])
    assert scanner._yahoo_listing('MOG.A') == 'MOG-A'
    assert mcp._contract_query('MOG.A') == 'MOG A'
    assert mcp._select_contract('MOG.A', {'results': [item]}) == item
    for bad in [dict(country_code='AU'), dict(currency='EUR'), dict(exchange='DOLLR4LOT'),
                dict(symbol='MOGA'), dict(symbol='MOG B')]:
        assert mcp._select_contract('MOG.A', {'results': [dict(item, **bad)]}) is None
    path = tmp_path / 'cache.json'
    path.write_text(json.dumps(dict(version=mcp.MARKET_CACHE_VERSION,
                                    contracts={'MPW': dict(country_code='AU', exchange='ASX')},
                                    instruments={'MPW': dict(bars=[1])}, failures={'MPW': {}})))
    cache = mcp._read_market_cache(path)
    assert all('MPW' not in cache[key] for key in ('contracts', 'instruments', 'failures'))
