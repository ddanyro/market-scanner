from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

import ib_sync
import ib_tws_sync
import ibkr_mcp
import ibkr_web_api
import market_scanner


@pytest.mark.parametrize('mcp_ok,tws_ok', [(True, False), (False, True), (False, False)])
def test_account_priority(monkeypatch, mcp_ok, tws_ok):
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    monkeypatch.setenv('IBKR_MCP_ENABLED', '1')
    monkeypatch.setenv('IBKR_WEB_API_ENABLED', '1')
    mcp = Mock(return_value={}, side_effect=None if mcp_ok else ConnectionError)
    tws = Mock(return_value=tws_ok)
    web = Mock(return_value={})
    sync = Mock(return_value=True)
    monkeypatch.setattr(ibkr_mcp, 'sync_account_snapshot', mcp)
    monkeypatch.setattr(ib_tws_sync, 'fetch_active_orders', tws)
    monkeypatch.setattr(ibkr_web_api, 'sync_account_snapshot', web)
    monkeypatch.setattr(ib_sync, 'sync_ibkr', sync)
    monkeypatch.setattr(market_scanner, '_portfolio_ibkr_research_symbols', Mock(return_value=[]))
    market_scanner._sync_ibkr_portfolio(SimpleNamespace(tws=True, mode='portfolio'), {})
    mcp.assert_called_once_with(complete_trails=True)
    assert tws.call_count == int(not mcp_ok)
    assert web.call_count == int(not (mcp_ok or tws_ok))
    sync.assert_called_once_with(allow_flex=not (mcp_ok or tws_ok))


@pytest.mark.parametrize('case', ['complete', 'missing', 'offline', 'ambiguous', 'other_account'])
def test_trail_only(monkeypatch, tmp_path, case):
    monkeypatch.chdir(tmp_path)
    order = dict(order_type='TRAILING_STOP_LIMIT', side='SELL', total_shares_qty=5,
                 primary_description='Sell 5 ABC', account_id='U1', client_id=0,
                 order_id=12, currency='USD', stop_price=35 if case == 'complete' else 0)
    async def read(**kwargs):
        return ({'currency': 'USD'}, {'positions': []}, {'orders': [order]}, {}, {}, {}, {})
    monkeypatch.setattr(ibkr_mcp, '_read_account_tools', read)
    save = Mock()
    monkeypatch.setattr(ibkr_web_api, 'persist_account_snapshot', save)
    def fetch(*, orders_only):
        if case == 'offline':
            raise ConnectionError
        row = dict(_owner='U2' if case == 'other_account' else 'U1', _client=0, _id=12,
                   Symbol='ABC', Action='SELL', Currency='USD', Total_Qty=5,
                   OrderType='TRAIL LIMIT', Stop_Price=40)
        orders_only.extend([row] * (2 if case == 'ambiguous' else 1))
        return True
    tws = Mock(side_effect=fetch)
    monkeypatch.setattr(ib_tws_sync, 'fetch_active_orders', tws)
    ibkr_mcp.sync_account_snapshot(complete_trails=True)
    assert tws.call_count == int(case != 'complete')
    save.assert_called_once()
    orders = pd.read_csv('tws_orders.csv')
    assert len(orders) == 1 and '_owner' not in orders
    expected = {'complete': 35, 'missing': 40}.get(case, 0)
    assert orders.iloc[0].Calculated_Stop == orders.iloc[0].Stop_Price == expected


def test_expired_flex_preserves_ibkr_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    monkeypatch.setenv('IBKR_TOKEN', 'dummy')
    monkeypatch.setenv('IBKR_QUERY_ID', '1')
    monkeypatch.setattr(ib_sync.requests, 'get', Mock(return_value=SimpleNamespace(
        content=b'<Response><Status>Fail</Status><ErrorCode>1012</ErrorCode></Response>')))
    pd.DataFrame([dict(Symbol='ABC', Broker='IBKR', Shares=7),
                  dict(Symbol='OLD', Broker='Tradeville', Shares=2)]).to_csv('portfolio.csv', index=False)
    pd.DataFrame([dict(Symbol='NEW', Shares=3, Buy_Price=10, Current_Price=11,
                       Currency='RON')]).to_csv('tradeville_portfolio.csv', index=False)
    assert ib_sync.sync_ibkr()
    assert pd.read_csv('portfolio.csv').set_index('Symbol').Shares.to_dict() == {'ABC': 7, 'NEW': 3}


def test_tws_completion_never_writes_account_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ib = Mock()
    ib.openTrades.return_value = [SimpleNamespace(
        contract=SimpleNamespace(symbol='ABC', currency='USD'),
        order=SimpleNamespace(orderType='TRAIL LIMIT', action='SELL', totalQuantity=5,
                              trailStopPrice=40, trailingPercent=3, lmtPrice=39,
                              auxPrice=0, account='U1', clientId=0, orderId=12))]
    monkeypatch.setattr(ib_tws_sync, 'HAS_IB_INSYNC', True)
    monkeypatch.setattr(ib_tws_sync, 'IB', lambda: ib, raising=False)
    monkeypatch.setattr(ib_tws_sync, '_ensure_event_loop', lambda: None)
    rows = []
    assert ib_tws_sync.fetch_active_orders(orders_only=rows)
    assert rows[0]['Stop_Price'] == 40
    ib.positions.assert_not_called()
    ib.disconnect.assert_called_once()
    assert not list(tmp_path.iterdir())
