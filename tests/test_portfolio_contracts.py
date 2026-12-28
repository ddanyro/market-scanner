from unittest.mock import AsyncMock, MagicMock

import pandas as pd

import ib_sync
import ibkr_mcp
import market_scanner as scanner


POSITION = dict(Symbol='WCBR', Currency='EUR', Shares=50, Buy_Price=51.44,
                Current_Price=52.0497932434082, Contract_ID=468067214)
US = dict(contract_id=468091276, country_code='US', exchange='NASDAQ')
IT = dict(contract_id=468067214, country_code='IT', exchange='BVME.ETF')


def test_ibkr_position_keeps_milan_contract(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('GITHUB_ACTIONS', 'false')
    monkeypatch.setenv('IBKR_MCP_MARKET_DATA_ENABLED', '1')
    pd.DataFrame([POSITION]).to_csv('tws_positions.csv', index=False)
    assert ib_sync.sync_ibkr(allow_flex=False)
    frame = scanner.load_portfolio()
    assert frame.iloc[0].contract_id == 468067214
    session = MagicMock()
    session.__aenter__.return_value.call = AsyncMock(return_value={'results': [
        dict(underlying_contract_id=c['contract_id'], exchange=c['exchange'], symbol='WCBR')
        for c in (US, IT)
    ]})
    monkeypatch.setattr(ibkr_mcp, 'ReadOnlyMCPSession', lambda: session)
    monkeypatch.setattr(ibkr_mcp, 'runtime_enabled', lambda: True)
    monkeypatch.setattr(ibkr_mcp, 'get_cached_contract_metadata_map', lambda _: {'WCBR': US})
    qualified = scanner._qualify_portfolio_listings(frame)
    assert scanner._portfolio_market_data_symbols(qualified) == ['TVBETETF.RO', 'WCBR.MI']
    item = dict(POSITION, IBKR_Listing='WCBR.MI', History_Ticker='WCBR.MI', Chart_History=[52])
    enriched = scanner._canonicalize_instrument_items([item])[0]
    assert enriched['Country'] == 'IT'
    assert enriched['Contract_ID'] == IT['contract_id']
    old = dict(item, History_Ticker='WCBR', Contract_ID=US['contract_id'], Chart_History=[57, 58])
    assert scanner._preserve_portfolio_chart_history([old], [item])[0]['Chart_History'] == [52]


def test_unresolved_eur_keeps_broker_value(monkeypatch):
    row = {k.lower(): v for k, v in POSITION.items()}
    result = scanner.process_portfolio_ticker(row, 20, {'USD': .93})
    assert result['Current_Value'] == 2602.49
    assert result['Profit'] == 30.49
    assert not result['Chart_History']
    assert result['Trend'] == result['RSI_Status'] == 'N/A'
    assert result['RSI'] is None and result['Suggested_Stop'] is None
    assert result['Sparkline'] == []


def test_final_quote_requires_held_contract(monkeypatch):
    state = {'portfolio': [dict(POSITION, IBKR_Listing='WCBR.MI')]}
    monkeypatch.setattr(scanner, '_prefetch_ibkr_mcp_market_data',
                        lambda symbols, **kw: dict(updated=1, updated_symbols=symbols))
    instrument = dict(contract={'conId': 468091276}, market_data={'market_price': 58.2})
    monkeypatch.setattr(scanner, '_load_mcp_market_instrument', lambda symbol: instrument)
    assert scanner._refresh_portfolio_quotes_before_save(state, {})['portfolio'][0]['Current_Price'] == POSITION['Current_Price']
    instrument.update(contract={'conId': 468067214}, market_data={'market_price': 52.04})
    result = scanner._refresh_portfolio_quotes_before_save(state, {})['portfolio'][0]
    assert result['Current_Price'] == 52.04
    assert result['Current_Value'] == 2602
    assert result['Profit'] == 30
