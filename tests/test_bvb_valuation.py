from datetime import date, timedelta
from unittest.mock import Mock

import pytest
import requests
from bs4 import BeautifulSoup

import bvb_valuation as bvb
from company_valuation import Comparisons, extract

DAY = date(2026, 12, 11)


def page(tab='lb0', symbol='TEST', value='1.234,56'):
    return f"""<form><input type="hidden" name="__VIEWSTATE" value="test"></form>
    <li class="active"><a id="{tab}">Segment</a></li>
    <a id="lb1">AeRO</a><table id="gv">
    <tr><th>Simbol</th><th>ISIN</th><th>PER</th><th>Data PER</th></tr>
    <tr><td>{symbol}</td><td>ROAAA</td><td>{value}</td><td>30.06.2026</td></tr>
    <tr><td>BAD</td><td>ROBBB</td><td>-</td><td></td></tr></table>""".encode()


def test_official_tables_and_partial_failure(monkeypatch):
    client = Mock()
    client.get.return_value.content = page()
    client.post.return_value.content = page('lb1', 'AERO', '-18,00')
    monkeypatch.setattr(requests.Session, '__enter__', lambda self: client)
    state = {}
    bvb.refresh(state, DAY, now=1000)
    records = bvb.available(state, DAY)
    assert set(records) == {'TEST.RO', 'AERO.RO'}
    assert records['TEST.RO']['pe'] == 1234.56
    assert records['AERO.RO']['pe'] == -18
    assert client.post.call_args.kwargs['data']['__VIEWSTATE'] == 'test'
    bvb.refresh(state, DAY + timedelta(days=1), now=1000 + 86399)
    assert client.get.call_count == client.post.call_count == 1
    client.post.side_effect = requests.Timeout()
    bvb.refresh(state, DAY + timedelta(days=1), now=1000 + 86400)
    assert client.get.call_count == client.post.call_count == 2
    assert state[bvb.KEY]['lb1']['checked_at'] == 1000
    assert bvb.available(state, DAY + timedelta(days=1)) == records
    assert 'AERO.RO' not in bvb.available(state, DAY + timedelta(days=8))
    state['bvb_equity_universe'] = [{'symbol': 'TEST.RO', 'isin': 'OTHER'}]
    assert 'TEST.RO' not in bvb.available(state, DAY + timedelta(days=1))
    with pytest.raises(ValueError):
        bvb.parse(BeautifulSoup(page(), 'html.parser'), 'lb1')


def test_research_uses_bvb_peers_once_and_keeps_us_separate():
    watch = [dict(Ticker='T.RO', Valuation=extract(dict(sector='Tech', forwardPE=10), {})),
             dict(Ticker='US', Valuation=extract(dict(sector='Tech', trailingPE=50), {}))]
    research = [dict(Ticker=f'P{i}.RO', Sector='Tech',
                     Valuation=extract(dict(sector='Tech', forwardPE=20), {})) for i in range(5)]
    research += [research[0], dict(Ticker='DIFFERENT.RO', Sector='Energy'),
                 dict(Ticker='OLD.RO', Sector='Tech', Data_Refresh_Status='stale_cache')]
    research += [dict(Ticker=f'U{i}', Valuation=extract(dict(sector='Tech', trailingPE=20), {}))
                 for i in range(6)]
    official = {row['Ticker']: dict(pe=20, period='2026-06-30') for row in research if row['Ticker'].endswith('.RO')}
    official['T.RO'] = dict(pe=30, period='2026-06-30')
    panel = Comparisons(watch, research=research, bvb=official)
    result = panel.detail('T.RO')
    assert result['pe']['source'] == 'BVB' and result['pe']['label'] == 'Scump'
    assert result['pe']['count'] == result['forwardPE']['count'] == 5
    assert result['forwardPE']['label'] == 'Ieftin'
    assert 'pe' not in watch[0]['Valuation']
    assert 'label' not in panel.detail('US')['pe']
    assert panel.detail('T', {'Currency': 'RON'}) == result


def test_bvb_legacy_sector_and_conflicts_do_not_pollute_median():
    rows = [dict(Ticker='AQ.RO', Valuation=extract(dict(sector='Industrials', trailingPE=20), {})),
            dict(Ticker='B.RO', Sector='Industrials'), dict(Ticker='C.RO', Sector='Industrials')]
    official = {ticker: dict(pe=value, period='2026-06-30')
                for ticker, value in [('AQ.RO', -15), ('B.RO', -4), ('C.RO', 12)]}
    panel = Comparisons([], research=rows, bvb=official)
    assert panel.groups[('RO', 'Industrials', 'pe')] == {'C.RO': 12}
    assert panel.detail('AQ.RO')['pe']['conflict'] == -15
    assert 'label' not in panel.detail('AQ.RO')['pe']
    assert panel.detail('B.RO')['pe']['status'] == 'loss'
    assert panel.detail('B.RO')['peg']['status'] == 'loss'
    assert 'forwardPE' not in panel.detail('C.RO')


def test_missing_bvb_multiple_keeps_original_date_and_expires(monkeypatch):
    client = Mock()
    client.get.return_value.content = page()
    client.post.return_value.content = page('lb1', 'AERO', '-18,00')
    monkeypatch.setattr(requests.Session, '__enter__', lambda self: client)
    state = {}
    bvb.refresh(state, DAY, now=1000)
    client.get.return_value.content = page(symbol='OTHER')
    for delta in (1, 6):
        today = DAY + timedelta(days=delta)
        bvb.refresh(state, today, now=1000 + delta * 86400)
        official = bvb.available(state, today)
        panel = Comparisons([], bvb=official)
        item = panel.detail('TEST.RO', {'Currency': 'RON'})['pe']
        assert item['cached_day'] == str(DAY) and item['stale'] and 'label' not in item
    assert 'TEST.RO' not in bvb.available(state, DAY + timedelta(days=8))
