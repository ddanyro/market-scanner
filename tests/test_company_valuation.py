import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import company_valuation as valuation
import market_data


def row(symbol, sector='Technology', pe=20):
    return dict(Ticker=symbol, Valuation=valuation.extract(
        dict(sector=sector, trailingPE=pe, forwardPE=15, pegRatio=1), {}))


@pytest.mark.parametrize('value,label', [
    (0.79, 'Ieftin'), (0.8, 'Echilibrat'), (1.2, 'Echilibrat'), (1.21, 'Scump')
])
def test_boundaries(value, label):
    assert valuation.classify(value, 1) == label


def test_peers_and_display_only():
    target = row('ABC', pe=12)
    target['Valuation']['forwardPE']['value'] = 25
    rows = [row(str(i), pe=i) for i in range(18, 23)]
    rows += [target, row('BAD', 'Energy', 1), row('XYZ.RO', pe=1),
             dict(row('OLD', pe=1), Data_Refresh_Status='stale_cache')]
    before = json.dumps(rows)
    panel = valuation.Comparisons(rows)
    detail = panel.detail('ABC.US')
    assert detail['pe']['count'] == 5 and detail['pe']['reference'] == 20
    assert detail['pe']['label'] == 'Ieftin'
    assert detail['forwardPE']['label'] == 'Scump'
    assert detail['peg']['label'] == 'Echilibrat'
    assert 'label' not in panel.detail('XYZ.RO')['pe']
    assert 'label' not in panel.detail('OLD')['peg']
    assert json.dumps(rows) == before


def test_missing_negative_and_fallback(monkeypatch):
    monkeypatch.setattr(market_data, '_finviz_pause_until', 0)
    monkeypatch.setattr(market_data, '_finviz_cache', {})
    html = """<tr class="table-dark-row"><td>P/E</td><td>25</td>
    <td>Forward P/E</td><td>18</td><td>PEG</td><td>1.35</td></tr>"""
    monkeypatch.setattr(market_data.requests, 'get',
                        lambda *a, **k: SimpleNamespace(status_code=200, text=html))
    ratios = valuation.extract({'trailingPE': 22}, market_data.get_finviz_data('TEST'))
    assert ratios['pe']['value'] == 22
    assert ratios['forwardPE'] == dict(value=18, source='Finviz')
    assert ratios['peg']['value'] == 1.35
    assert valuation.extract({'trailingPE': float('nan'), 'forwardPE': None, 'pegRatio': 0}, {}) == {'sector': ''}
    assert valuation.extract({'quoteType': 'ETF'}, {}) == {'fund': True}
    assert valuation.extract({'trailingPegRatio': 1.4}, {})['peg']['value'] == 1.4


def test_rblx_losses_are_distinct_from_missing_data():
    data = valuation.extract(dict(trailingEps=-1.38, forwardEps=-1.25657, forwardPE=-61.08),
                             {'P/E': 15, 'Forward P/E': 10, 'PEG': 1})
    panel = valuation.Comparisons([dict(Ticker='RBLX', Valuation=data)])
    detail = panel.detail('RBLX')
    for key in ('pe', 'forwardPE', 'peg'):
        assert detail[key] == {'status': 'loss', 'source': 'Yahoo Finance'}
    assert valuation.extract({'trailingEps': 0, 'forwardEps': float('nan')}, {}) == {'sector': ''}


def test_current_and_estimated_losses_are_independent():
    recovery = valuation.extract({'trailingEps': '-1', 'forwardPE': 15}, {})
    assert recovery['pe']['status'] == 'loss'
    assert recovery['forwardPE']['value'] == 15
    decline = valuation.extract({'trailingPE': 12, 'forwardPE': -1}, {})
    assert decline['pe']['value'] == 12
    assert decline['forwardPE']['status'] == 'loss'


@pytest.mark.skipif(not shutil.which('node'), reason='Node required for dashboard JS')
def test_company_popup():
    code = (Path(__file__).parents[1] / 'market_scanner.py').read_text()
    renderer = code[code.index('function renderCompanyValuation'):code.index('function renderTechnicalEvents')]
    js = renderer + """
    const escapeIndicatorText = x => String(x);
    const valuation = {sector:'Tech', pe:{value:12.5, reference:20, count:6, source:'Yahoo Finance', label:'Ieftin'}};
    for (const kind of ['watchlist','portfolio','buy_recommendation']) {
        const html = renderCompanyValuation({kind, valuation});
        for (const key of ['12,50','Ieftin','20,00','6 companii','P/E viitor','PEG','N/D'])
            if (!html.includes(key)) throw Error(key);
        const loss = {status:'loss', source:'Yahoo Finance'};
        const losses = renderCompanyValuation({kind, valuation:{pe:loss,forwardPE:loss,peg:loss}});
        for (const text of ['Companie pe pierdere','Pierdere estimată','Neevaluabil'])
            if (!losses.includes(text) || html.includes(text)) throw Error(text);
        if (losses.includes('Date indisponibile') || losses.includes('valuation-tag')) throw Error('loss');
    }
    if (renderCompanyValuation({kind:'indicator'}) ||
        renderCompanyValuation({kind:'portfolio',valuation:{fund:true}})) throw Error('wrong type');
    """
    subprocess.run(['node', '-e', js], check=True)
