from datetime import date, timedelta
import json

import pandas as pd
import pytest

from swing_trials import adjusted_bars, setups, collect, remember, panel, current_risk, portfolio_risk_html
from swing_replay import replay, Rules, correlated, trial_capacity


def fixture(kind='breakout'):
    idx = pd.bdate_range(end='2025-05-12', periods=205)
    close = [80+i*.1 for i in range(205)]
    frame = pd.DataFrame(dict(Open=close, Close=close, Volume=1000., RSI=60.), index=idx)
    frame['High'] = frame.Close + 1
    frame['Low'] = frame.Close - 1
    frame.iloc[-6:-1, frame.columns.get_loc('High')] -= .6
    frame.iloc[-6:-1, frame.columns.get_loc('Low')] += .6
    frame.loc[idx[-1], ['Close','High','Volume']] = [101.5, 101.6, 1600]
    bench = pd.DataFrame({'Close': 100.}, index=idx)
    if kind == 'pullback':
        frame.loc[idx[-10], 'High'] = 108.
        frame.loc[idx[-4:-1], 'Volume'] = 500
        frame.loc[idx[-2], ['Close','Open','High','Low']] = [99, 99.5, 99.8, 98]
        frame.loc[idx[-1], ['Close','High']] = [100.6, 100.7]
    if kind == 'continuation':
        frame.loc[idx[-12], 'High'] = 110
        frame.loc[idx[-21], ['Open','Close','High','Low']] = [98.2,98.2,99,97]
        frame.loc[idx[-61], ['Open','Close','High','Low']] = [96,96,97,95]
        frame.loc[idx[-1], ['Close','High']] = [101.0,101.1]
    return frame, bench


@pytest.mark.parametrize('kind', ['pullback','breakout','continuation'])
def test_setups(kind):
    frame, bench = fixture(kind)
    result = setups(frame, bench)
    assert kind in [x['strategy'] for x in result['plans']]
    json.dumps(result, allow_nan=False)
    assert not setups(frame, bench.iloc[:-1])
    frame.loc[frame.index[-1], 'Volume'] = 10
    assert not setups(frame, bench)


def test_corporate_events_only_applied_to_raw():
    frame, _ = fixture()
    frame['Dividends'] = 0.
    frame['Stock Splits'] = 0.
    frame.loc[frame.index[-1], 'Stock Splits'] = 2.
    frame.loc[frame.index[-2], 'Dividends'] = 1.
    assert adjusted_bars(frame).Close.equals(frame.Close)
    frame.attrs['unadjusted'] = True
    adjusted = adjusted_bars(frame)
    assert adjusted.Close.iloc[-3] == pytest.approx((frame.Close.iloc[-3]-1)/2)
    assert adjusted.Volume.iloc[-2] == 2000
    assert adjusted.Close.iloc[-1] == frame.Close.iloc[-1]


def test_filter_regime_sector_volume_spread_and_freeze():
    signal = {'regime':'SELECTIVE','research_allowed':True}
    day = date(2025,5,12)
    sample = dict(plans=[dict(strategy='continuation',rr=3)], session=str(day),atr=1,volume_ratio=2)
    row = dict(Ticker='ABC',History_Ticker='ABC',Currency='USD',Sector='Tech',
               Swing_Setups=sample, Chart_EUR_Per_Native=.9)
    def run():
        return collect([row], {'SUA':signal,'România / BVB':signal}, sectors,
                       lambda r: dict(eligible=True,position_cap_eur=100), day)
    sectors = {}
    assert not run()
    sectors['Tech'] = {'status':'lider'}
    first = run()
    assert first[0]['exposure'] == .5
    signal['regime'] = 'FAVORABLE'
    assert remember(first, run()) == first
    signal['regime'] = 'DEFENSIVE'
    assert not run()
    signal['regime'] = 'FAVORABLE'
    row.update(Ticker='ABC.RO',History_Ticker='ABC.RO',Currency='RON')
    sample['plans'][0]['strategy']='breakout'
    assert run()[0]['spread_assumed'] and run()[0]['spread_pct'] == 1
    assert run()[0]['exposure'] == .5
    row.update(Bid=99.9,Ask=100.1)
    assert not run()[0]['spread_assumed'] and run()[0]['exposure'] == 1
    row['Spread_Pct'] = .7
    assert run()[0]['cap_eur'] == 100 and run()[0]['exposure'] == .5
    row['Spread_Pct'] = 1.1
    assert not run()


def test_stop_coverage_is_not_invented():
    position = dict(current_price_eur=110,shares=10,active_stops=[
        dict(quantity=6,value=100,order_type='STP'),dict(quantity=4,value=90,order_type='agregat')])
    snapshot = {'positions':[position,position]}
    assert current_risk(snapshot) == (120,2)
    assert '120,00 EUR' in portfolio_risk_html(snapshot)
    assert 'stopurile confirmate' not in panel([])


def simulate(bars, bvb=False, staged=True, rules=Rules()):
    symbol, market, currency = ('ABC.RO','România / BVB','RON') if bvb else ('ABC','SUA','USD')
    dates = pd.bdate_range('2025-05-12', periods=len(bars)+1)
    plan = dict(symbol=symbol, sector='Tech', strategy='breakout', first_seen_at='2025-05-12',
                execution_currency=currency, entry_native=100, stop_native=95, target_native=125,
                market=market, exposure=1, order_type='STOP')
    chart = [dict(date=str(day.date()),open=o,high=h,low=l,close=c)
             for day,(o,h,l,c) in zip(dates, [(98,99,97,98)] + bars)]
    source = dict(Ticker=symbol,Currency=currency,Chart_EUR_Per_Native=1,Chart_OHLC=chart)
    return replay(dict(watchlist=[source],swing_trial_history=[plan]),market,dates[-1].date(),
                  rules,'breakout',staged)


def test_risk_stages_and_exit_after_close():
    entry = (99,101,98,100)
    flat = (100,101,99,100)
    assert simulate([entry]+[flat]*5)['open'] == 1
    assert simulate([entry]+[flat]*6)['trades'][0]['reason'] == 'time'
    assert simulate([entry]+[flat]*6,True)['open'] == 1
    assert simulate([entry]+[flat]*8,True)['trades'][0]['reason'] == 'time'
    assert simulate([entry],rules=Rules(monthly_loss_pct=0))['skipped']=={'risk_limit':1}
    assert simulate([(126,127,120,122)])['skipped']=={'gap_outside_plan':1}
    trade = simulate([entry,(100,108,97,107),(102,103,98,99)])['trades'][0]
    assert trade['exit']==100 and not trade['partial'] and trade['reviewed']
    trade = simulate([entry,(100,111,96,110),(101,103,97,98)])['trades'][0]
    assert trade['partial'] and trade['exit']==100


def test_risk_caps_and_correlation_use_only_past_sessions():
    start = date(2025,1,1)
    a = {start+timedelta(days=i):(1,1,1,100+i) for i in range(32)}
    end = max(a)
    b = dict(a)
    b[end] = (1,1,1,7)
    assert correlated(a,b,end,.8)
    assert correlated(a,b,start,.8) is None
    plan = dict(target_native=120, symbol='B',sector='Tech',exposure=1)
    def units(positions, equity=10000, **kw):
        return trial_capacity(plan,100,95,positions,dict(A=a,B=b),end,equity,10000,Rules(**kw),0)
    assert units({})[0]==4
    assert units({},sector_pct=1)[0]==1
    assert units({},9600)[0]==0
    pos = dict(qty=5,mark=100,stop=95,friction=0,sector='Tech')
    assert units({'A':pos})==(0,'correlated')


def test_separate_tradeville_account_stops_with_negative_sell_quantity():
    from market_scanner_analysis import build_portfolio_risk_snapshot
    positions = pd.DataFrame([dict(Symbol='X.RO', Shares=10, Broker='Tradeville',
                                   Account_ID=account, Current_Price=10, Price_Native=50,
                                   Current_Value=100, Buy_Price=9) for account in ['A', 'B']])
    orders = pd.DataFrame([dict(Symbol='X.RO', Broker='Tradeville', Account_ID=account,
                                Action='SELL', OrderType='STP', Total_Qty=-10, Stop_Price=price)
                           for account,price in [('A',45), ('B',40)]])
    snapshot = build_portfolio_risk_snapshot(positions, orders)
    assert current_risk(snapshot) == (30,0)
    assert [len(pos['active_stops']) for pos in snapshot['positions']] == [1,1]


def test_archive_excludes_incomplete_and_combined_deduplicates():
    from swing_replay import archive_completed, comparison_html
    plan = dict(symbol='X', sector='Tech', strategy='breakout', first_seen_at='2025-05-12',
                execution_currency='USD', entry_native=100, stop_native=95, target_native=125,
                market='SUA', exposure=1, order_type='STOP')
    source = dict(Ticker='X', History_Ticker='X', Currency='USD', Chart_EUR_Per_Native=1,
                  Swing_Closed_Through='2025-05-13',
                  Chart_OHLC=[dict(date=f'2025-05-{day}', open=100, high=101, low=99, close=100)
                              for day in (12,13,14)])
    state = dict(watchlist=[source], swing_trial_history=[plan,dict(plan,strategy='pullback')])
    assert archive_completed(state)
    source['Chart_OHLC'][0]['high'] = 105
    assert not archive_completed(state)
    assert len(state['swing_trial_bars']['X']) == 2
    assert state['swing_trial_bars']['X']['2025-05-12'][1] == 101
    state['watchlist'] = []
    result = replay(state,'SUA',date(2025,5,14),strategy='combined')
    assert result['open'] == 1 and result['skipped'] == {'overlap':1}
    assert 'Împreună' in comparison_html(state, date(2025,5,14))


def test_confirmed_pullback_without_analyst_target_end_to_end():
    from swing_replay import archive_completed, comparison_html
    frame, bench = fixture('pullback')
    sample = setups(frame, bench, bvb=True)
    source = dict(Ticker='XYZ.RO',History_Ticker='XYZ.RO',Currency='RON',Swing_Setups=sample,
                  Chart_EUR_Per_Native=.2, Swing_Closed_Through='2025-05-14',
                  Chart_OHLC=[dict(date='2025-05-12',open=20,high=20.14,low=19.8,close=20.12),
                              dict(date='2025-05-13',open=20,high=20.5,low=20,close=20.4),
                              dict(date='2025-05-14',open=20.6,high=22,low=20.1,close=21.8)])
    plans = collect([source], {'România / BVB':{'regime':'FAVORABLE','research_allowed':True}},
                    {},lambda row:dict(eligible=True,position_cap_eur=1000),date(2025,5,12))
    assert len(plans)==1 and 'spread ipotetic' in panel(plans,[source])
    state = dict(watchlist=[source],swing_trial_history=remember([],plans))
    assert archive_completed(state)
    assert replay(state,'România / BVB',date(2025,5,13),strategy='pullback')['open']==1
    result = replay(state,'România / BVB',date(2025,5,14),strategy='pullback')
    assert result['closed']==1 and result['mean_net']>0
    assert 'RON' in comparison_html(state,date(2025,5,14))
    assert 'Împreună' not in comparison_html(state,date(2025,5,14))
    state['swing_trial_history'][0]['regime_blocked'] = True
    assert replay(state, 'România / BVB', date(2025,5,14), strategy='pullback')['closed'] == 0
    blocked = replay(state, 'România / BVB', date(2025,5,14), strategy='pullback', blocked=True)
    assert blocked['closed'] == 1 and blocked['mean_net'] == result['mean_net']


def test_defensive_simulation_is_separate_and_respects_other_filters():
    from swing_replay import comparison_html
    day = date(2025, 5, 12)
    frame, bench = fixture()
    row = dict(Ticker='ABC', History_Ticker='ABC', Currency='USD', Sector='Tech',
               Swing_Setups=setups(frame, bench), Chart_EUR_Per_Native=.9)
    signal = dict(regime='DEFENSIVE', research_allowed=False)
    sectors = {'Tech': {'status': 'lider'}}

    def run():
        return collect([row], {'SUA': signal}, sectors, None, day, include_blocked=True)

    plans = run()
    assert plans and all(p['regime_blocked'] and p['exposure'] == .5 for p in plans)
    signal['legacy_verdict'] = 'CASH'
    html = panel(plans, [row], {'SUA': signal})
    assert 'Nasdaq 100' in html and 'Revenire (0)' not in html
    assert 'Permise de regimul pieței' not in html and 'openSwingDetail(this)' in html
    assert f'data-entry="{plans[0]["entry_native"]}"' in html
    assert f'data-stop="{plans[0]["stop_native"]}"' in html
    assert '0 permise' in html and 'ABC' in html.split('doar simulare')[1]
    state = dict(watchlist=[row], swing_trial_history=remember([], plans))
    report = comparison_html(state, day)
    assert 'Blocate de regimul defensiv' in report and 'Permise de regim' not in report
    sectors['Tech']['status'] = 'în deteriorare'
    assert not run()
    sectors.clear()
    signal['regime'] = 'UNKNOWN'
    assert not run()
    signal.update(regime='SELECTIVE', research_allowed=True)
    assert remember(plans, run()) == plans
