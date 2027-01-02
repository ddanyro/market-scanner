from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
import json

import pandas as pd
import pytest

import bvb_cache
import ibkr_mcp as mcp
import market_scanner as scanner
import market_sessions as sessions


def test_complete_watchlist_in_batches_prioritises_orders_and_portfolio(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    universe = [f'S{i}' for i in range(1402)]
    batches, scanned = [], []
    monkeypatch.setattr(scanner, 'load_watchlist', lambda: universe)
    monkeypatch.setattr(scanner, '_active_buy_order_market_data_symbols', lambda: ['S1401'])
    monkeypatch.setattr(mcp, 'MARKET_DATA_BATCH_SIZE', 70)
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data', lambda batch, **kw: batches.append(batch))
    monkeypatch.setattr(scanner, '_enrich_ibkr_candidate_context', lambda rows: rows)
    monkeypatch.setattr(scanner.watchlist_delistings, 'review', lambda *args: [])
    def scan(state, ticker, *args):
        assert ticker in batches[-1]
        scanned.append(ticker)
        return dict(Ticker=ticker, Currency='USD', Market_Data_Source='IBKR MCP')
    monkeypatch.setattr(scanner, '_scan_ticker', scan)
    scanner.update_watchlist_data({'portfolio': [{'Symbol': 'S1400'}]}, {}, 15, sync_remote=False)
    assert scanned[:2] == ['S1400', 'S1401']
    assert len(batches) == 21 and len(batches[-1]) == 2
    assert len(scanned) == len(set(scanned)) == 1402


def test_holidays_and_quote_expiry_are_independent_of_daily_bars():
    now = datetime.fromisoformat('2027-01-01T10:00:00+02:00')
    assert mcp._latest_completed_session_date('TLV.RO', now) == '2026-12-30'
    assert mcp._latest_completed_session_date('QLYS', now) == '2026-12-31'
    item = dict(fetched_at='2026-12-31T22:00:00Z', bars=[dict(date='2026-12-31')])
    assert sessions.quote_current(item['fetched_at'], sessions.clock('QLYS', now))
    live = datetime.fromisoformat('2027-01-04T11:00:00-05:00')
    timing = sessions.clock('QLYS', live)
    assert sessions.history_current(item, timing)
    assert sessions.quote_current(live - timedelta(minutes=59), timing)
    assert not sessions.quote_current(live - timedelta(hours=1), timing)
    assert not sessions.quote_current(item['fetched_at'], timing)
    assert not mcp._history_refresh_plan('QLYS', item, live)[0]
    assert mcp._history_refresh_plan('QLYS', item, live + timedelta(hours=6))[0]


@pytest.mark.parametrize('origin', ['ws', 'official'])
def test_bvb_priority_and_private_cache(origin):
    now = datetime.fromisoformat("2027-01-01T10:00:00+02:00")
    frame = pd.DataFrame(dict(Open=10, High=11, Low=9, Close=10, Volume=50),
                         index=pd.bdate_range(end='2026-12-30', periods=150))
    charts = Mock(return_value=[('TLV.RO', frame)] if origin == 'ws' else [])
    official = Mock(return_value=(frame, {}))
    data = {}
    feed = bvb_cache.RomanianHistory(data, charts, official)
    assert 'TLV.RO' in feed.prepare(['TLV.RO'], now)
    assert official.call_count == (origin == 'official')
    if origin != 'official':
        assert data['TLV.RO']['data_provider'] == 'Tradeville WebSocket'
        restored = bvb_cache.RomanianHistory(json.loads(json.dumps(data)), charts, official)
        restored.prepare(['TLV.RO'], now + timedelta(days=1))
        assert charts.call_count == 1


def test_private_targets_work_without_live_mcp_for_24_hours(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp, 'runtime_enabled', lambda: False)
    path = tmp_path / 'targets.json'
    monkeypatch.setattr(mcp, 'EARNINGS_TARGET_CACHE_FILE', path)
    now = datetime.now(timezone.utc)
    target = dict(avg=80, currency='USD', observed_at=(now - timedelta(days=3)).isoformat())
    for age, expected in [(23, target), (25, None)]:
        entry = dict(checked_at=(now - timedelta(hours=age)).isoformat(), target=target)
        mcp._write_market_cache(dict(earnings_targets=dict(QLYS=entry)), path)
        assert mcp.get_earnings_price_target('QLYS') == expected


def test_yahoo_issuer_cache_does_not_reuse_quotes(monkeypatch):
    cache = {}
    monkeypatch.setattr(scanner, '_ISSUER_INFO', cache)
    yahoo = Mock()
    yahoo.return_value.info = dict(shortName='Example', regularMarketPrice=44, targetMeanPrice=50,
                                   currency='USD', recommendationKey='buy')
    monkeypatch.setattr(scanner.yf, 'Ticker', yahoo)
    scanner._get_yahoo_info('QLYS')
    item = scanner._get_yahoo_info('QLYS')
    assert item['targetMeanPrice'] == 50 and 'regularMarketPrice' not in item
    assert yahoo.call_count == 1
    cache['QLYS']['checked_at'] -= 86400
    scanner._get_yahoo_info('QLYS')
    assert yahoo.call_count == 2


def test_tws_readonly_fallback_only_for_missing_listings(monkeypatch):
    import ib_tws_sync as tws
    monkeypatch.setattr(scanner, '_TWS_OFFLINE', False)
    monkeypatch.setattr(scanner, '_TWS_FALLBACK', {})
    monkeypatch.setattr(scanner, '_load_mcp_market_instrument', lambda t: {'symbol': t} if t == 'OK' else None)
    monkeypatch.setattr(scanner, '_fallback_chart', lambda t: {} if t != 'TWS' else {'symbol': t})
    missing = Mock(return_value=None)
    monkeypatch.setattr(tws, 'fallback_histories', missing)
    scanner._try_tws_batch(['OK', 'TWS', 'MISSING'])
    scanner._try_tws_batch(['SECOND'])
    missing.assert_called_once_with(['MISSING'])


def test_tws_uses_only_qualified_contracts(monkeypatch):
    from types import SimpleNamespace
    import ib_tws_sync as tws
    broker = Mock()
    broker.qualifyContracts.side_effect = lambda stock: [stock] if stock.symbol == 'TLV' else []
    monkeypatch.setattr(tws, 'HAS_IB_INSYNC', True)
    monkeypatch.setattr(tws, 'IB', lambda: broker, raising=False)
    monkeypatch.setattr(tws, 'Stock', lambda s, ex, c: SimpleNamespace(symbol=s, exchange=ex, currency=c,
                                                                    secType='STK'), raising=False)
    fetch = Mock(return_value={'instruments': {'TLV.RO': {}}})
    monkeypatch.setattr(tws, 'fetch_research_instruments', fetch)
    assert tws.fallback_histories(['TLV.RO', 'ABC']) == {'TLV.RO': {}}
    assert broker.connect.call_args.kwargs['readonly']
    assert list(fetch.call_args.kwargs['instruments']) == ['TLV.RO']
    broker.disconnect.assert_called_once()


def test_bvb_ready_never_requests_ibkr_or_yahoo(monkeypatch):
    frame = pd.DataFrame(dict(Open=10, High=11, Low=9, Close=10, Volume=50),
                         index=pd.bdate_range(end='2026-12-30', periods=150))
    feed = bvb_cache.RomanianHistory({}, lambda *_: [('TLV.RO', frame)], Mock())
    feed.prepare(['TLV.RO'], datetime.fromisoformat('2027-01-01T10:00:00+02:00'))
    monkeypatch.setattr(scanner, '_ROMANIAN_HISTORY', feed)
    monkeypatch.setattr(scanner, '_request_mcp_batch', lambda *a: pytest.fail("unexpected MCP"))
    monkeypatch.setattr(scanner, '_load_bvb_yahoo_history', lambda *a, **kw: pytest.fail("unexpected Yahoo"))
    scanner._prefetch_ibkr_mcp_market_data(['TLV.RO'])
    result, _, _, meta = scanner._load_analysis_history('TLV.RO', 'TLV.RO')
    assert meta['Market_Data_Source'] == 'Tradeville WebSocket'
    assert result.iloc[-1].Close == 10


@pytest.mark.parametrize('market,size,suffix', [('SUA', 70, ''), ('România / BVB', 50, '.RO')])
def test_research_all_batches_and_reuse(monkeypatch, tmp_path, market, size, suffix, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    symbols = [f'X{i}{suffix}' for i in range(2 * size + 2)]
    (tmp_path / 'watchlist.csv').write_text('symbol\n' + symbols[0] + '\n')
    monkeypatch.setattr(scanner, 'load_complete_us_equity_universe', lambda: symbols)
    monkeypatch.setattr(scanner, 'fetch_complete_bvb_equity_universe',
                        lambda state: [dict(symbol=s) for s in symbols])
    monkeypatch.setattr(scanner, '_enrich_ibkr_candidate_context', lambda rows: rows)
    batches, calls = [], []
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data', lambda batch, **kw: batches.append(batch))
    now = datetime.fromisoformat('2027-01-02T11:00:00+00:00')
    clock = sessions.clock
    monkeypatch.setattr(sessions, 'clock', lambda s: clock(s, now))
    monkeypatch.setattr(scanner.time, 'time', lambda: now.timestamp())
    day = str(clock(symbols[0], now)[1].date())
    def scan(state, symbol, *args):
        assert symbol in batches[-1]
        calls.append(symbol)
        return dict(Ticker=symbol, Chart_Dates=[day], Price=20)
    monkeypatch.setattr(scanner, '_scan_ticker', scan)
    row = dict(Ticker=symbols[0], Price=10, Chart_Dates=[day], _cached_at=now.timestamp()-36000)
    state = {'watchlist': [row]}
    for due in (len(symbols) - 1, 0):
        scanner.ensure_buy_research_candidates(state, {}, 15, True, {market})
        log = capsys.readouterr().out
        assert (f"1 din watchlist + {len(symbols)-1-due} din cache-ul cercetării "
                f"+ {due} de actualizat = {len(symbols)} eligibile.") in log
        assert f"{len(symbols)}/{len(symbols)} (actualizări reușite: {due}, nereușite: 0)" in log
    assert [len(batch) for batch in batches] == [size, size, 1]
    assert len(calls) == len(set(calls)) == len(symbols)-1
    assert symbols[0] not in calls
    assert len(state['external_buy_research']) == len(symbols)
    assert 'Candidate_Source' not in row


def test_us_research_requires_close_and_refreshes_on_open(monkeypatch):
    clock = sessions.clock
    now = datetime.fromisoformat('2027-01-01T15:00:00+00:00')
    monkeypatch.setattr(sessions, 'clock', lambda s: clock(s, now))
    row = dict(Chart_Dates=['2026-12-31'], _cached_at=datetime.fromisoformat('2026-12-31T22:00:00Z').timestamp())
    assert scanner._reuse_scan('COP', row, 1)
    assert not scanner._reuse_scan('COP', dict(row, Chart_Dates=['2026-12-30']), 1)
    assert not scanner._reuse_scan('COP', dict(row, Data_Refresh_Status='stale_cache'), 1)
    now = datetime.fromisoformat('2027-01-04T15:00:00+00:00')
    assert not scanner._reuse_scan('COP', row, 5)
    assert not scanner._us_topic_symbol(dict(symbol='300750'))
    assert scanner._us_topic_symbol(dict(symbol='COP'))


def test_tradeville_missing_by_source_expires_without_erasing_history(monkeypatch):
    import tradeville_market_data as tv
    import tradeville_bridge as bridge
    monkeypatch.setenv('GITHUB_ACTIONS', 'false')
    monkeypatch.setenv('TRADEVILLE_WS_SYNC_ENABLED', 'true')
    read = Mock(return_value=dict(schema='market-scanner.tradeville.etf.v1', charts=[
        dict(symbol='DTG', no_history=True), dict(symbol='CICE', error='chart_timeout'),
        dict(symbol='FMAR', csv='data,deschide,maxim,minim,last,volum\n'),
        dict(symbol='PRIN', bars=[])]))
    monkeypatch.setattr(bridge, '_read_attempt', read)
    monkeypatch.setattr(tv, 'fetch_history', lambda *a, **kw: pytest.fail("anonymous MBL"))
    official = Mock(return_value=(pd.DataFrame(), {}))
    old = {'DTG.RO': dict(bars=[dict(date='2026-01-01')])}
    missing = {'public:CICE.RO': '2027-01-01T12:00:00Z'}
    now = datetime.fromisoformat('2027-01-01T12:00:00Z')
    symbols = ['DTG.RO', 'CICE.RO', 'FMAR.RO', 'PRIN.RO']
    for hours in (0, 23, 24):
        feed = bvb_cache.RomanianHistory(old, scanner._bvb_swing_charts, official, missing=missing)
        assert not feed.prepare(symbols, now + timedelta(hours=hours))
        missing = json.loads(json.dumps(missing))
        assert set(missing) == {'ws:DTG.RO', 'ws:FMAR.RO', 'public:CICE.RO'}
    assert [call.kwargs['etf_symbols'] for call in read.call_args_list] == [
        ['DTG','CICE','FMAR','PRIN'], ['CICE','PRIN'], ['DTG','CICE','FMAR','PRIN']]
    assert official.call_count == 12
    assert old['DTG.RO']['bars'] == [dict(date='2026-01-01')]


def test_only_confirmed_empty_tradeville_replies_are_cacheable():
    import tradeville_market_data as tv
    with pytest.raises(tv.TradevilleNoHistory):
        tv.parse_chart_payload(dict(OK=1, data=[]))
    for payload in ({}, dict(OK=0, data=[]), dict(err='login', data=''),
                    dict(data='broken'), dict(data='data,deschide,maxim,minim,last\n2026-01-01,10,11,9,10')):
        with pytest.raises(tv.TradevilleDataError) as exc:
            tv.parse_chart_payload(payload)
        assert not isinstance(exc.value, tv.TradevilleNoHistory)


def test_research_log_excludes_duplicates_blocked_and_failed(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scanner, 'load_complete_us_equity_universe',
                        lambda: ['COP', 'COP', 'OLD', 'BAD', 'OK'])
    monkeypatch.setattr(scanner.watchlist_delistings, 'blocked', lambda: {'OLD'})
    monkeypatch.setattr(scanner, '_enrich_ibkr_candidate_context', lambda rows: rows)
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data', Mock())
    monkeypatch.setattr(scanner, '_scan_ticker',
                        lambda state, s, *args: None if s == 'BAD' else dict(Ticker=s))
    scanner.ensure_buy_research_candidates({}, {}, 15, True, {'SUA'})
    log = capsys.readouterr().out
    assert 'simboluri distincte: 4 | excluse: 1 | eligibile: 3' in log
    assert '2/3 (actualizări reușite: 2, nereușite: 1)' in log


def test_anonymous_mbl_never_opens_a_connection(monkeypatch):
    import tradeville_market_data as tv
    monkeypatch.setattr(tv, '_retry_session', lambda: pytest.fail('anonymous MBL'))
    with pytest.raises(tv.TradevilleDataError, match='dezactivat'):
        tv.fetch_history('TLV.RO', cache_path=None)


def test_bvb_short_websocket_extends_only_with_older_official_bars():
    now = datetime.fromisoformat('2027-01-01T10:00:00+02:00')
    frame = pd.DataFrame(dict(Open=10, High=11, Low=9, Close=10, Volume=50),
                         index=pd.bdate_range(end='2026-12-30', periods=320))
    ws = frame.tail(90).copy()
    ws['Close'] = 10.5
    official = Mock(return_value=(frame, {}))
    cache = {}
    feed = bvb_cache.RomanianHistory(cache, lambda *_: [('TLV.RO', ws)], official)
    assert feed.prepare(['TLV.RO'], now) == {'TLV.RO'}
    official.assert_called_once_with('TLV.RO', min_observations=1, target_observations=260, lookback_days=450)
    bars = cache['TLV.RO']['bars']
    assert len(bars) == len({b['date'] for b in bars}) == 260
    assert bars[0]['close'] == 10 and bars[-1]['close'] == 10.5
    assert feed.prepare(['TLV.RO'], now) == {'TLV.RO'}
    assert official.call_count == 1


def test_bvb_short_valid_websocket_survives_official_error():
    frame = pd.DataFrame(dict(Open=10, High=11, Low=9, Close=10, Volume=50),
                         index=pd.bdate_range(end='2026-12-30', periods=90))
    feed = bvb_cache.RomanianHistory({}, lambda *_: [('TLV.RO', frame)], Mock(side_effect=TimeoutError))
    assert 'TLV.RO' in feed.prepare(['TLV.RO'], datetime.fromisoformat('2027-01-01T10:00:00+02:00'))
    assert 'TLV.RO' not in feed.official_data
    assert 65 <= len(feed.cache['TLV.RO']['bars']) < 120


def test_bvb_numeric_prefix_and_cache_upgrade(monkeypatch):
    import tradeville_bridge as bridge
    monkeypatch.setenv('GITHUB_ACTIONS', 'false')
    monkeypatch.setenv('TRADEVILLE_WS_SYNC_ENABLED', 'true')
    read = Mock(return_value=dict(schema='market-scanner.tradeville.etf.v1', charts=[]))
    monkeypatch.setattr(bridge, '_read_attempt', read)
    list(scanner._bvb_swing_charts(['4RT.RO', '2P.RO', '300750.RO'], datetime.now().date()))
    assert read.call_args.kwargs['etf_symbols'] == ['4RT', '2P']
    legacy = dict(Swing_V2={}, _cached_at=scanner.time.time())
    monkeypatch.setattr(bvb_cache, 'reusable', lambda *args: True)
    assert not scanner._reuse_scan('4RT.RO', legacy, 1)
    assert scanner._reuse_scan('4RT.RO', dict(legacy, Swing_V2_Diagnostics={'reason':'short'}), 1)


def test_official_history_soft_target_keeps_partial_and_protects_other_rows(monkeypatch, tmp_path):
    import bvb_public_market_data as official
    path = str(tmp_path / 'daily.csv')
    days = pd.bdate_range(end='2026-10-09', periods=130)
    def daily(day, symbol):
        return dict(Date=str(day.date()), Symbol=symbol, Market='REGS', Open=10,
                    High=11, Low=9, Close=10, Volume=50, Value=500)
    pd.DataFrame([daily(d, 'TLV') for d in days[-60:]] + [daily(days[-1], 'SNP')]).to_csv(path, index=False)
    def fetch(day, **kwargs):
        if day < days[0].date():
            raise official.BVBPublicDataError('offline')
        return pd.DataFrame([daily(pd.Timestamp(day), 'TLV')])
    monkeypatch.setattr(official, 'fetch_daily_snapshot', fetch)
    frame, _ = official.fetch_history('TLV.RO', now=days[-1], min_observations=1,
                                      target_observations=260, lookback_days=450, cache_path=path)
    assert 120 <= len(frame) <= 130
    assert 'SNP' in set(pd.read_csv(path).Symbol)


def test_buy_union_all_markets_and_cached_discovery(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    (tmp_path / 'watchlist.csv').write_text('symbol\nAAPL\nXYZ\nMOG.A\nTLV.RO\nF.DE\nAAPL\n')
    monkeypatch.setattr(scanner, 'load_complete_us_equity_universe', lambda: ['AAPL', 'IBM'])
    monkeypatch.setattr(scanner, 'fetch_complete_bvb_equity_universe', lambda state: [dict(symbol='SNP.RO')])
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data', Mock())
    monkeypatch.setattr(scanner, '_enrich_ibkr_candidate_context', lambda rows: rows)
    calls = []

    def scan(state, symbol, *args):
        calls.append(symbol)
        return dict(Ticker=symbol)

    monkeypatch.setattr(scanner, '_scan_ticker', scan)
    state = dict(
        portfolio=[dict(Symbol='XYZ', Currency='USD'), dict(Symbol='ABC', Currency='RON'),
                   dict(Symbol='WCBR', IBKR_Listing='WCBR.MI', Currency='EUR', Account='private')],
        ibkr_topic_discovery=dict(candidates=[dict(symbol=s) for s in ('AAPL', 'NEW', '300750')]),
    )
    scanner.ensure_buy_research_candidates(state, {}, 15, True)
    assert sorted(calls) == sorted(['AAPL', 'IBM', 'XYZ', 'NEW', 'MOG.A', 'ABC.RO', 'TLV.RO',
                                    'SNP.RO', 'LQQ.PA', 'F.DE', 'WCBR.MI'])
    assert 'private' not in str(state['external_buy_research'])
    assert 'Total BUY · 11/11' in capsys.readouterr().out
    html = scanner.analysis.render_buy_recommendations_html(
        {}, [], us_universe_stats=state['us_universe_stats'], bvb_universe_stats=state['bvb_universe_stats'])
    assert '5/5' in html and html.count('3/3') == 2
    assert 'univers extern' not in html


def test_buy_no_second_attempt_even_for_failed_watchlist(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'watchlist.csv').write_text('symbol\nLQQ.PA\nBAD.DE\nUS\n')
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data', lambda *a, **kw: pytest.fail('duplicate'))
    monkeypatch.setattr(scanner, '_scan_ticker', lambda *a: pytest.fail('duplicate'))
    monkeypatch.setattr(scanner, '_enrich_ibkr_candidate_context', lambda rows: rows)
    state = dict(watchlist=[dict(Ticker='LQQ.PA', Price=20),
                            dict(Ticker='BAD.DE', Data_Refresh_Status='stale_cache')],
                 external_buy_research=[dict(Ticker='US')])
    scanner.ensure_buy_research_candidates(state, {}, 15, True, {'Europa / Nasdaq-100'},
                                           watchlist_attempts={'LQQ.PA', 'BAD.DE'})
    assert [r['Ticker'] for r in state['external_buy_research']] == ['US', 'LQQ.PA']
    assert 'Total BUY · 1/2' in capsys.readouterr().out
