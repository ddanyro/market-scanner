import asyncio
from unittest.mock import AsyncMock

import pandas as pd

import etf_history as history
import etf_rankings as etf
from bs4 import BeautifulSoup

INFO = dict(symbol='W1TB.DE', currency='EUR', isin='IE00BLPK3577')


def test_isin_from_fund_only():
    html = """<a class="btn-trade" href="https://app.tradeville.ro/s?DE.W1TB"></a>
    <p class="etf-table__label">MONEDĂ</p><p>EUR</p>
    <script type="application/ld+json">{"tickerSymbol":"W1TB", "identifier":
       {"propertyID":"ISIN", "value":"IE00BLPK3577"}}</script>"""
    assert etf.metadata(BeautifulSoup(html, "html.parser"), "W1TB")['isin'] == INFO['isin']
    other = html.replace('"tickerSymbol":"W1TB"', '"tickerSymbol":"OTHER"')
    assert etf.metadata(BeautifulSoup(other, "html.parser"), "W1TB")['isin'] is None


def test_isin_does_not_switch_listing_or_currency():
    contract = dict(symbol='WCBR', exchange='BVME.ETF', currency='EUR',
                    underlying_contract_id=1, sections=[dict(security_type='STK')])
    session = AsyncMock()
    session.call.return_value = dict(results=[contract])
    assert asyncio.run(history.resolve(session, INFO)) is None
    session.call.assert_awaited_once_with('search_contracts', {'query': INFO['isin']})
    contract.update(exchange='IBIS2', currency='USD')
    assert asyncio.run(history.resolve(session, INFO)) is None
    contract.update(currency='EUR')
    assert asyncio.run(history.resolve(session, INFO)) == contract
    assert not history.matches(INFO, dict(contract, isin='WRONG'))


def test_bad_sessions_and_observed_close_only():
    frame = pd.DataFrame(dict(Open=10., High=11., Low=9., Close=10., Volume=250.),
                         index=pd.date_range('2026-01-01', periods=100))
    frame.iloc[20, 3] = 20
    frame.iloc[42, 3] = 8.9
    cleaned, adjusted = history.validated(frame)
    assert adjusted == 1 and cleaned.index.equals(frame.index[21:])
    assert cleaned.loc[frame.index[42], 'Low'] == 8.9 and frame.iloc[42].Low == 9
    frame.iloc[-1, 4] = -1
    assert history.validated(frame)[0].empty


def test_mcp_then_tws_only_for_unresolved(monkeypatch):
    other = dict(INFO, symbol='LQQ.PA', isin=None)
    listings = {INFO['symbol']: INFO, other['symbol']: other}
    mcp = AsyncMock(return_value={'W1TB.DE': {'ok': True}, 'LQQ.PA': {'ok': False}})
    monkeypatch.setattr(history, 'mcp_histories', mcp)
    pending = []
    def tws(items):
        pending.extend(items)
        return {'LQQ.PA': {'ok': True}}
    monkeypatch.setattr(history, 'tws_histories', tws)
    result = history.collect(listings, lambda _: None, lambda _: None,
                             lambda symbol, raw, source: source if raw['ok'] else {}, use_tws=True)
    assert result == {'W1TB.DE': 'IBKR MCP', 'LQQ.PA': 'IBKR TWS'}
    assert pending == ['LQQ.PA']


def test_missing_high_is_not_replaced_by_close():
    payload = dict(time=[1735689600000, 1735776000000], open=[5, 5], high=[None, 6],
                   low=[4, 4], close=[5, 5], volume=[100, 200])
    bars = history.complete_bars(payload)
    assert len(bars) == 1 and bars[0]["volume"] == 200
    del payload["open"]
    assert not history.complete_bars(payload)


def test_alternative_only_from_isin_and_verified_currency(monkeypatch):
    session = AsyncMock()
    other = dict(symbol='WCBR', exchange='BVME.ETF', underlying_contract_id=2,
                 sections=[dict(security_type='STK')])
    session.call.return_value = dict(results=[other])
    def resolve():
        return asyncio.run(history.resolve(session, INFO, allow_alternative=True))
    for currency in (None, 'USD', 'GBp'):
        monkeypatch.setattr(history, 'listing_currency', lambda *a: currency)
        assert resolve() is None
    monkeypatch.setattr(history, 'listing_currency', lambda *a: 'EUR')
    assert resolve()['alternative']['city'] == 'Milano'
    other['isin'] = 'WRONG'
    assert resolve() is None
    session.call.return_value['results'].append(dict(other, isin=INFO['isin'], exchange='IBIS2'))
    assert resolve()['exchange'] == 'IBIS2'


def test_tws_alternative_requires_explicit_matching_identifiers():
    other = dict(symbol='IVAI', primary_exchange='GETTEX2', currency='EUR')
    assert not history.alternate(INFO, other)
    assert not history.alternate(INFO, dict(other, isin=INFO['isin'], currency='USD'))
    assert not history.alternate(INFO, dict(other, isin=INFO['isin'], primary_exchange='ARCA'))
    assert history.alternate(INFO, dict(other, isin=INFO['isin']))['city'] == 'gettex'
    assert not history.alternate(dict(INFO, symbol='USFUND'), dict(other, isin=INFO['isin']))
