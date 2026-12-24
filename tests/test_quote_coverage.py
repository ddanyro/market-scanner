from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import ibkr_mcp
import market_scanner as scanner
from quote_coverage import Coverage, previous_note, remember_analysts


def test_targets_use_same_currency_and_only_call_mcp_if_needed(monkeypatch):
    lookup = Mock(return_value={'avg': 80, 'observed_at': '2026-12-11'})
    monkeypatch.setattr(ibkr_mcp, 'get_earnings_price_target', lookup)
    fetch = Mock(return_value={'Target': 100})
    monkeypatch.setattr(scanner.market_data, 'get_finviz_data', fetch)
    bars = [{'high': 90, 'low': 88}] * 21
    yahoo = {'targetMeanPrice': 90, 'currency': 'USD'}
    resolve = scanner._target_and_finviz_data
    assert resolve('A', 'USD', .9, yahoo, 2, bars)[:2] == (81, {'Target_Source': 'Yahoo'})
    assert resolve('A.RO', 'RON', .2, yahoo, None, [])[:2] == (None, {})
    lookup.assert_not_called()
    expected = (72, {'Target_Source': 'IBKR MCP', 'Target_Observed_At': '2026-12-11'})
    assert resolve('A', 'USD', .9, {}, 2, bars)[:2] == expected
    lookup.assert_called_once_with('A')
    fetch.assert_not_called()
    # Missing ATR triggers Finviz, but its target cannot replace IBKR's.
    assert resolve('A', 'USD', .9, {}, None, bars)[:2] == expected
    fetch.assert_called_once_with('A')
    lookup.return_value = None
    assert resolve('A', 'USD', .9, {}, 2, bars)[:2] == (90, {'Target_Source': 'Finviz'})
    assert fetch.call_count == 2


def test_history_does_not_become_a_current_recommendation():
    first = dict(Currency='USD', Target=120, Target_Source='IBKR MCP',
                 Target_Observed_At='2026-12-10T00:00:00Z', Consensus='Buy', Analysts=11)
    remember_analysts(first, None)
    partial = dict(Currency='USD', Target=None, Consensus='-', Analysts=0)
    remember_analysts(partial, first)
    again = dict(Currency='USD', Target=111, Target_Source='Technical (ATR)', Consensus='Hold')
    remember_analysts(again, partial)
    assert partial['Target'] is None and partial['Consensus'] == '-'
    assert '2026-12-10' in previous_note(again, 'Target')
    assert '€120.00' in previous_note(again, 'Target')
    assert 'Yahoo' in previous_note(again, 'Analysts')
    assert not previous_note(again, 'Consensus')
    assert again['Last_Analyst_Data']['Analysts'] == first['Last_Analyst_Data']['Analysts']
    other = dict(Currency='RON')
    remember_analysts(other, first)
    assert not previous_note(other, 'Target')


def test_summary_reports_missing_and_stale_separately(capsys):
    row = dict(Target=100, Target_Source='Yahoo', Consensus='Strong Buy', Analysts=5,
               Market_Data_Source='IBKR MCP', ATR_Native=3, Price_Native=90,
               Chart_OHLC=[{'high': 90, 'low': 88}] * 21)
    coverage = Coverage()
    assert 'Vol_M: Calculat OHLC · IBKR MCP' in coverage.record(row)
    coverage.record(dict(row, Analysts=0, Target_Source='Technical (ATR)'))
    coverage.record(dict(row, Data_Refresh_Status='stale_cache'))
    coverage.record(None)
    coverage.report('Test')
    report = capsys.readouterr().out
    assert '1 complete · 1 parțiale · 1 cache expirat · 1 fără date' in report
    assert 'Analysts=1' in report and 'Target=1' in report


def test_mcp_more_than_24_and_cache_during_budget_or_rate_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(ibkr_mcp, 'EARNINGS_TARGET_CACHE_FILE', tmp_path / 'targets.json')
    monkeypatch.setattr(ibkr_mcp, 'runtime_enabled', lambda: True)
    monkeypatch.setattr(ibkr_mcp, '_earnings_seconds_used', 0)
    monkeypatch.setattr(ibkr_mcp, '_earnings_pause_until', 0)
    monkeypatch.setattr(ibkr_mcp, '_earnings_budget_logged', False)
    monkeypatch.setattr(ibkr_mcp, 'EARNINGS_TARGET_SECONDS', 180)
    data = {'avg': 32, 'observed_at': datetime.now(timezone.utc).isoformat()}
    lookup = AsyncMock(return_value=data)
    monkeypatch.setattr(ibkr_mcp, '_lookup_earnings_price_target', lookup)
    for i in range(25):
        assert ibkr_mcp.get_earnings_price_target(f'A{i}') == data
    monkeypatch.setattr(ibkr_mcp, '_earnings_seconds_used', 181)
    assert ibkr_mcp.get_earnings_price_target('B') is None
    assert ibkr_mcp.get_earnings_price_target('A0') == data
    assert lookup.await_count == 25
    monkeypatch.setattr(ibkr_mcp, '_earnings_seconds_used', 0)
    lookup.side_effect = ibkr_mcp.IBKRMCPError('HTTP 429')
    assert ibkr_mcp.get_earnings_price_target('C') is None
    assert ibkr_mcp.get_earnings_price_target('D') is None
    assert ibkr_mcp.get_earnings_price_target('A1') == data
    assert lookup.await_count == 26


def test_watchlist_reports_legacy_target_and_missing_symbol(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scanner, 'load_watchlist', lambda: ['A', 'B', 'C'])
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data', Mock())
    monkeypatch.setattr(scanner, '_enrich_ibkr_candidate_context', lambda rows: rows)
    monkeypatch.setattr(ibkr_mcp, 'get_cached_contract_metadata_map', lambda symbols: {})
    old = dict(Ticker='A', Currency='USD', Target=10, Consensus='Underperform',
               Analysts=4, _cached_at=1700000000)
    assert 'sursă necunoscută' in Coverage().record(old)
    monkeypatch.setattr(scanner, 'process_watchlist_ticker', Mock(side_effect=[
        dict(Ticker='A', Currency='USD', Finviz_Status='http_403',
             Market_Data_Source='Yahoo Finance'), None, None]))
    state = scanner.update_watchlist_data(
        {'watchlist': [old, dict(old, Ticker='B')]}, {}, 10, sync_remote=False)
    first, stale = state['watchlist']
    assert 'sursă necunoscută' in previous_note(first, 'Target')
    assert 'Underperform' in previous_note(first, 'Consensus')
    assert stale['Data_Refresh_Status'] == 'stale_cache'
    log = capsys.readouterr().out
    assert 'Finviz: http_403' in log and 'Istoric: Yahoo Finance' in log
    assert '3 procesate · 0 complete · 1 parțiale · 1 cache expirat · 1 fără date' in log


def test_mu_legacy_cache_refreshes_once_then_uses_five_hour_ttl(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scanner, 'load_watchlist', lambda: ['MU'])
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data', Mock())
    monkeypatch.setattr(scanner, '_enrich_ibkr_candidate_context', lambda rows: rows)
    monkeypatch.setattr(ibkr_mcp, 'get_cached_contract_metadata_map', lambda symbols: {})
    now = scanner.time.time()
    old = dict(Ticker='MU', Company_Name='Micron', Currency='USD', Strategy='Swing',
               Plan_Version=2, Volume=5000, Decision='WAIT', _cached_at=now - 60)
    refresh = Mock(side_effect=lambda *args: dict(old, Valuation={}))
    monkeypatch.setattr(scanner, 'process_watchlist_ticker', refresh)
    state = {'watchlist': [old]}
    for age, calls in [(60, 1), (4 * 3600 + 59 * 60, 1), (5 * 3600 + 1, 2)]:
        state['watchlist'][0]['_cached_at'] = now - age
        scanner.update_watchlist_data(state, {}, 15, sync_remote=False)
        assert refresh.call_count == calls
        assert state['watchlist'][0]['Valuation'] == {}
