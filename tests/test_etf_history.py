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


def test_tradeville_ohlcv_cache_and_github(monkeypatch):
    from datetime import date, timedelta
    import json
    import tradeville_bridge
    from unittest.mock import Mock

    today = date(2027, 1, 1)
    dates = pd.bdate_range(end="2026-12-30", periods=80)
    data = "data,deschide,maxim,minim,last,volum\n" + "".join(
        f"{day.date()},10,12,9,11,123\n" for day in dates
    ) + "2026-12-26,10,11,9,10,1\n2027-01-01,11,11,11,11,\n"
    job = Mock(return_value={"schema": "market-scanner.tradeville.etf.v1", "charts": [
        dict(symbol="DE.UNKNOWN", csv=data), dict(symbol="DE.W1TB", csv=data)]})
    monkeypatch.setattr(tradeville_bridge, "_read_attempt", job)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("TRADEVILLE_WS_SYNC_ENABLED", "true")
    info = dict(INFO, tradeville_code="DE.W1TB")
    listings = {"W1TB.DE": info}
    cache = {}
    result = history.tradeville_histories(listings, today, cache, live=True)
    assert job.call_args.kwargs == {"etf_symbols": ["DE.W1TB"]}
    assert len(result["W1TB.DE"]["bars"]) == 80
    assert result["W1TB.DE"]["bars"][-1]["date"] == "2026-12-30"
    assert set(cache) == {"W1TB.DE"}
    assert set(cache["W1TB.DE"]) == {"identity", "checked", "after_close", "bars"}
    # A shorter response must not delete earlier sessions from the same listing.
    cache["W1TB.DE"]["checked"] = str(today - timedelta(days=1))
    job.return_value["charts"][1]["csv"] = "\n".join([data.splitlines()[0], *data.splitlines()[11:]])
    repeated = history.tradeville_histories(listings, today, cache, live=True)
    assert repeated["W1TB.DE"]["bars"] == result["W1TB.DE"]["bars"]
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    cache = json.loads(json.dumps(cache))
    hit = history.tradeville_histories(listings, today, cache, live=True)
    assert hit["W1TB.DE"]["cached"] and hit["W1TB.DE"]["bars"] == result["W1TB.DE"]["bars"]
    assert not history.tradeville_histories(listings, today+timedelta(days=5), cache, live=True)
    for change in [dict(currency="USD"), dict(isin="OTHER"), dict(tradeville_code="IT.W1TB")]:
        assert not history.tradeville_histories({"W1TB.DE":dict(info, **change)}, today, cache, live=True)
    assert job.call_count == 2


def test_exact_tradeville_before_alternative(monkeypatch):
    mcp = AsyncMock(return_value={})
    monkeypatch.setattr(history, 'mcp_histories', mcp)
    monkeypatch.setattr(history, 'tws_histories', lambda _: 1/0)
    result = history.collect({"W1TB.DE":INFO}, lambda _:None, lambda _:None,
                             lambda symbol, raw, source:source, use_tws=True,
                             tradeville=lambda items: {s:dict(bars=[1]) for s in items})
    assert result == {"W1TB.DE":"Tradeville WebSocket"}
    assert mcp.call_args.kwargs == {"allow_alternative":False}


def test_listing_currency_separate_from_reference(monkeypatch):
    from unittest.mock import Mock
    import yfinance
    ticker = Mock()
    ticker.get_history_metadata.return_value = dict(symbol="BTCE.DE", currency="EUR", exchangeName="GER")
    monkeypatch.setattr(yfinance,"Ticker",lambda _:ticker)
    info = dict(symbol="BTCE.DE", currency="USD")
    etf._listing_currency(info)
    assert info == dict(symbol="BTCE.DE", currency="EUR", reference_currency="USD")
    other = dict(symbol="OTHER.DE", currency="USD")
    etf._listing_currency(other)
    assert other["unconfirmed_currency"]


def test_intraday_tradeville_cache_refreshes_after_close(monkeypatch):
    from datetime import date
    from unittest.mock import Mock
    import tradeville_bridge
    today = date(2026, 12, 30)
    dates = pd.bdate_range(end=today, periods=85)
    rows = [dict(date=str(d.date()), open=1, high=2, low=1, close=2, volume=50) for d in dates]
    job = Mock(return_value=dict(schema="market-scanner.tradeville.etf.v1",
                                 charts=[dict(symbol="DE.W1TB", bars=rows)]))
    monkeypatch.setattr(tradeville_bridge, "_read_attempt", job)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("TRADEVILLE_WS_SYNC_ENABLED", "true")
    cache = {}
    listings = {"W1TB.DE": dict(INFO, tradeville_code="DE.W1TB")}
    for closed in (False, False, True, True):
        monkeypatch.setattr(history, "_tradeville_session_closed", lambda *_: closed)
        history.tradeville_histories(listings, today, cache, live=True)
        assert (cache["W1TB.DE"]["bars"][-1]["date"] == str(today)) == closed
    assert job.call_count == 2
