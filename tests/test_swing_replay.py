from datetime import date
import json

import pandas as pd
import pytest

import ibkr_mcp
import market_scanner as scanner
import market_scanner_analysis as analysis
from swing_replay import Rules, replay


def test_us_and_romanian_listing_isolation(tmp_path):
    ro = {'aliases': ['TEL', 'TEL.RO'], 'contract': {'exchange': 'BVB'}}
    assert scanner._instrument_for_listing({'TEL.RO': ro}, 'TEL') is None
    assert scanner._instrument_for_listing({'TEL': ro}, 'TEL') is None
    assert scanner._instrument_for_listing({'TEL.RO': ro}, 'TEL.RO') == ro
    payload = {'version': ibkr_mcp.MARKET_CACHE_VERSION, 'instruments': {'TEL': ro, 'TEL.RO': ro}}
    path = tmp_path / 'cache.json'
    path.write_text(json.dumps(payload))
    assert set(ibkr_mcp._read_market_cache(path)['instruments']) == {'TEL.RO'}
    results = [{'symbol': 'TEL', 'country_code': 'EU', 'exchange': 'BVB',
                'underlying_contract_id': 1, 'sections': [{'security_type': 'STK'}]}]
    assert ibkr_mcp._select_contract('TEL', {'results': results}) is None
    assert ibkr_mcp._select_contract('TEL.RO', {'results': results}) == results[0]


def test_plan_geometry_and_direction():
    assert scanner._valid_long_plan(98, 95, 110, 'LIMIT', 100)
    assert scanner._valid_long_plan(102, 95, 110, 'STOP', 100)
    for entry, stop, target in [(94, 95, 110), (98, 95, 98), (100, 90, 130),
                                (101, 95, 130), (98, float('nan'), 110)]:
        assert not scanner._valid_long_plan(entry, stop, target, 'LIMIT', 100)


def test_relative_trend_and_trading_sessions():
    days = pd.bdate_range('2025-02-07', periods=11, tz='America/New_York')
    bench = pd.DataFrame({'Close': 100}, index=days.tz_localize(None))
    stock = pd.DataFrame({'Close': [100]*10 + [99]}, index=days)
    assert scanner._sessions_since_entry(scanner._completed_sessions(stock[:5]), '2025-02-07') == 4
    assert scanner._sessions_since_entry(stock[:6], '2025-02-07') == 5
    assert scanner._sessions_since_entry(stock, '-') == 0
    assert scanner._relative_trend(stock, bench) == 'FLAT'
    stock['Close'] = list(range(100, 89, -1))
    assert scanner._relative_trend(stock, bench) == 'DOWN'
    assert scanner._relative_trend(stock, bench.iloc[:-1]) == 'UNKNOWN'
    stock['Close'] = [100] + [80]*7 + [90]*3
    assert scanner._relative_trend(stock, bench) == 'FLAT'


def sample(kind='LIMIT', symbol='TEL'):
    rec = {'symbol': symbol, 'verdict': 'Candidat valid'}
    plan = dict(symbol=symbol, market='SUA', execution_currency='USD', order_type=kind,
                entry_native=100, stop_native=95, target_native=120,
                entry_eur=90, stop_eur=85.5, target_eur=108)
    history = analysis.update_buy_recommendation_history(
        [], {'buy_recommendations': [rec]}, [plan], recorded_at='2025-02-03T12:00:00')
    row = dict(Ticker=symbol, Currency='USD', Chart_EUR_Per_Native=0.9, Chart_OHLC=[])
    return dict(watchlist=[row], buy_recommendation_history=history)


def run(bars, kind='LIMIT', rules=Rules(), state=None):
    state = state or sample(kind)
    for row in state['watchlist']:
        row['Chart_OHLC'] = [dict(date=f'2025-02-0{i}', open=o*.9, high=h*.9, low=l*.9, close=c*.9)
                             for i, (o,h,l,c) in enumerate([(100,130,80,100)] + bars, 3)]
    return replay(state, 'SUA', date(2025,2,7), rules)


def test_gap_and_ambiguous_exit():
    result = run([(102,104,101,103), (104,125,94,120)], 'STOP')
    trade = result['trades'][0]
    assert trade['fill'] == pytest.approx(102)
    assert trade['reason'] == 'stop'
    assert trade['exit'] == pytest.approx(98)
    assert trade['net'] < -4*24
    assert result['max_drawdown_pct'] > 0
    assert result['win_pct'] == 0


def test_expiry_missing_and_capacity():
    assert run([(110,111,109,110)]*3)['skipped'] == {'expired': 1}
    assert run([], None)['skipped'] == {'missing_order_type': 1}
    state = sample()
    for key, values in sample(symbol='XYZ').items():
        state[key].extend(values)
    result = run([(100,102,99,101)], rules=Rules(slots=1), state=state)
    assert result['open'] == 1 and result['skipped'] == {'capacity': 1}
    assert result['mean_net'] is None


def test_partial_and_next_session_trailing_stop():
    result = run([(100,101,99,100), (101,109,99,108), (101,105,98,99)])
    trade = result['trades'][0]
    assert trade['partial'] and trade['exit'] == pytest.approx(101)
    assert trade['net'] == pytest.approx((105*12 + 101*12)*.999 - 2400*1.001 - 3)
    assert result['win_pct'] == 100


@pytest.mark.parametrize('entry,expected', [(98, 'BUY'), (95, 'WAIT')])
def test_watchlist_uses_planned_entry_with_fx(monkeypatch, entry, expected):
    days = pd.bdate_range('2024-01-02', periods=220)
    frame = pd.DataFrame({'Open': 90, 'High': 101, 'Low': 89, 'Close': 90., 'Volume': 1000}, index=days)
    frame.iloc[-20, 3] = 89
    frame.iloc[-1, 3] = 100
    bench = pd.DataFrame({'Close': 100.}, index=days)
    monkeypatch.setattr(scanner, '_load_analysis_history', lambda *a, **kw: (frame, None, None, {}))
    monkeypatch.setattr(scanner, '_download_yahoo_history', lambda *a, **kw: bench)
    monkeypatch.setattr(scanner, '_get_yahoo_info', lambda *a, **kw: {'longName': 'Sample'})
    monkeypatch.setattr(scanner, '_target_and_finviz_data', lambda *a: (88, {}, {}))
    monkeypatch.setattr(scanner, 'calculate_atr', lambda df: 2.)
    monkeypatch.setattr(scanner, 'calculate_rsi', lambda df: 55.)
    monkeypatch.setattr(scanner, 'calculate_smart_entry', lambda df: (entry, 'LIMIT', 'test'))
    monkeypatch.setattr(scanner, 'get_earnings_snapshot', lambda *a: {'status': 'UNKNOWN'})
    row = scanner.process_watchlist_ticker('TEST', 17, {'USD': .8})
    assert row['Decision'] == expected
    if expected == 'BUY':
        assert row['Smart_Entry_EUR'] == 78.4
        assert row['Stop_Loss'] == 76.8
        assert row['RR_Ratio'] == 6
    else:
        assert row['Smart_Entry_EUR'] is None


def test_portfolio_benchmark_uses_paired_dates_across_new_year():
    chart = {'labels': ['12-31', '01-02'], 'price': [1, 2]}
    indicator = {'history_dates': ['2024-12-31', '2025-01-01', '2025-01-02'],
                 'history': [100, None, 102]}
    frame = scanner._portfolio_spx_history(chart, indicator)
    assert list(frame.index.date) == [date(2024, 12, 31), date(2025, 1, 2)]
    assert frame.Close.tolist() == [100, 102]
    assert scanner._portfolio_spx_history(chart, {}).empty
