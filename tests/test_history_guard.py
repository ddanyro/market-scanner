"""Partial provider responses must not rewrite valid history or create live data."""
import json

import history_guard as guard
import market_security
import tradeville_bridge as tv


def test_ibkr_preserves_history_but_accepts_live_zeros_and_empty_positions():
    owner = dict(account_id="A", base_currency="EUR")
    previous = dict(accounts=[owner], positions=[{"symbol": "TEST"}],
                    nav_history=[dict(date="20261231", nav=102, currency="EUR")],
                    cash_history=[dict(date="20261231", cash=17, currency="EUR")])
    current = dict(accounts=[dict(owner, summary={"TotalCashValue": 0})], positions=[], orders=[],
                   nav_history=[dict(date="2026-12-30", nav=99, currency="EUR")],
                   cash_history=[dict(date="2026-12-31", cash=0, currency="EUR")])
    guard.broker_history(current, previous)
    assert [r['nav'] for r in current['nav_history']] == [99, 102]
    assert [r['cash'] for r in current['cash_history']] == [0]
    assert current['positions'] == current['orders'] == []
    assert current['accounts'][0]['summary']['TotalCashValue'] == 0
    for other in (dict(owner, account_id='B'), dict(owner, base_currency='USD')):
        result = dict(accounts=[other])
        guard.broker_history(result, previous)
        assert 'nav_history' not in result


def test_partial_trade_journal_keeps_fills_and_accepts_corrections():
    fill = dict(order_id=1, symbol='A', trade_time='2026-11-30', price=10, size=2)
    original = [fill, fill, dict(fill, trade_id='exec')]
    patch = [fill, dict(fill, trade_id='exec', price=12)]
    for _ in range(2):
        original = guard._journal(original, patch)
        assert sorted(x['price'] for x in original) == [10, 10, 12]


def test_tradeville_graph_is_per_person_and_live_state_is_never_restored(tmp_path):
    def account(person, days):
        return dict(person={'id':person}, portfolio_graph=[
            {'data':f'2026-12-{day}', 'eval':value} for day, value in days])
    prior = dict(fetched_at='2026-12-31', accounts=[
        account('A', [(30, 100), (31, 110)]), account('B', [(30, 200)])])
    path = tmp_path / 'test.enc'
    path.write_text(market_security.encrypt_for_js(json.dumps(prior), 'test'))
    incoming = dict(accounts=[account('B', [(31, 220)]), account('A', [(30, 90)])])
    incoming['accounts'][1].update(orders=[], positions=[], cash=0)
    b, a = tv._reuse_previous_graph(incoming, 'test', path)['accounts']
    assert [x['eval'] for x in b['portfolio_graph']] == [200, 220]
    assert not b['portfolio_graph_request'].get('fallback_last_good')
    assert a['portfolio_graph'] == prior['accounts'][0]['portfolio_graph']
    assert a['portfolio_graph_request']['fallback_last_good']
    assert a['orders'] == a['positions'] == [] and a['cash'] == 0
    incoming['accounts'][1] = account('A', [(31, 0)])
    corrected = tv._reuse_previous_graph(incoming, 'test', path)['accounts'][1]
    assert [x['eval'] for x in corrected['portfolio_graph']] == [100, 0]


def test_old_metrics_are_dated_display_only_and_explicit_loss_wins():
    prior = dict(Currency='USD', RSI=60, Date='2026-12-30', Valuation={'pe':{'value':20}})
    row = dict(Currency='USD', Date='2026-12-31')
    guard.remember_metrics(row, prior)
    repeat = dict(Currency='USD')
    guard.remember_metrics(repeat, row)
    assert guard.metric_note(repeat).count('2026-12-30') == 2
    assert 'Valuation' not in repeat and 'RSI' not in repeat
    fresh = dict(Currency='USD', RSI=0, Valuation={'pe':{'status':'loss'}})
    guard.remember_metrics(fresh, repeat)
    assert not guard.metric_note(fresh)


def test_charts_are_aligned_and_separate_contracts_never_mix():
    prior = dict(Contract_ID=1, Currency='USD', Chart_EUR_Per_Native=.9,
                 Chart_Dates=['2026-12-28','2026-12-30'], Chart_History=[90,99])
    row = dict(Contract_ID=2, Currency='USD', Chart_EUR_Per_Native=.8,
               Chart_Dates=['2026-12-29','2026-12-30'], Chart_History=[82,85])
    guard.merge_chart(prior, row, 90)
    assert row['Chart_History'] == [82,85]
    row['Contract_ID'] = 1
    guard.merge_chart(prior, row, 90)
    assert row['Chart_History'] == [80,82,85]
    assert row['Chart_Dates'] == sorted(row['Chart_Dates'])


def test_market_index_rollbacks_are_not_used_as_fresh_input():
    prior = dict(ticker='V', value=18, data_as_of='2026-12-30',
                 ohlc=[dict(date='2026-12-30', close=18)])
    state = {'market_indicators':{'VIX':prior}}
    state['market_indicators'] = guard.market_history(state, {'VIX':dict(prior, data_as_of='2026-12-29')})
    assert 'VIX' not in state['market_indicators']
    assert state['market_history_archive']['VIX'] == prior
    result = guard.market_history(state, {'VIX':dict(prior, value=19, ohlc=[dict(date='2026-12-30', close=19)])})
    assert result['VIX']['ohlc'][0]['close'] == 19
    assert not state['market_history_archive']
