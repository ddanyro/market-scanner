import market_scanner as scanner


def defaults(row, rates, portfolio=False, stops=()):
    payload = scanner._chart_detail_native_payload(
        row, 'TEST', 'Current_Price' if portfolio else 'Price', rates)
    return scanner._risk_calculator_defaults(row, payload, rates, portfolio=portfolio, stops=stops)


def test_watchlist_risk_is_available_for_wait_and_uses_buy_trigger():
    item = dict(Decision='WAIT', Price=90, Price_Native=100, Currency='USD',
                Smart_Entry=99, Stop_Loss=86.4)
    assert defaults(item, {'USD': .9})['entry'] == 100
    result = defaults(dict(item, Decision='BUY'), {'USD': .9})
    assert result['entry'] == 99
    assert result['stop'] == 96
    assert result['rate'] == .9


def test_portfolio_stops_are_native_and_multiple_orders_need_a_choice():
    item = dict(Current_Price=10, Price_Native=50, Currency='RON', Suggested_Stop=9)
    stops = [{'value': 46}, {'value': 47}]
    assert defaults(item, {}, True)['stop'] == 45
    assert defaults(item, {}, True, stops[:1])['stop'] == 46
    assert defaults(item, {}, True, stops)['stop'] is None
    assert defaults(item, {}, True)['rate'] == .2


def test_no_implicit_exchange_for_missing_foreign_rate():
    assert defaults({'Currency': 'EUR'}, {})['rate'] == 1
    assert defaults({'Currency': 'USD', 'Price': 10}, {})['rate'] is None


def test_each_recommendation_keeps_its_own_native_levels():
    candidate = dict(symbol='TEST', execution_currency='USD',
                     entry_native=105, stop_native=101, eur_per_native=.91)
    previous = [
        dict(symbol='TEST', history_key='old', first_seen_at='2026-01-05',
             execution_currency='USD', entry_native=100, stop_native=96, entry_eur=90),
        dict(symbol='TEST', history_key='new', first_seen_at='2026-03-05',
             execution_currency='USD', entry_native=102, stop_native=98),
    ]
    detail = scanner._build_buy_recommendation_detail_data(
        [candidate], recommendation_history=previous, rates={'USD': .92}
    )['TEST']
    assert detail['riskCalculator']['entry'] == 105
    assert detail['riskCalculator']['stop'] == 101
    old, new = (detail['historyRisk'][key] for key in ('old', 'new'))
    assert (old['entry'], old['stop'], old['rate']) == (100, 96, .92)
    assert (new['entry'], new['stop']) == (102, 98)
    assert '2026-01-05' in old['source']
    assert 'C1' in old['source']


def test_legacy_recommendations_do_not_inherit_current_stops():
    previous = [dict(symbol='ABC.RO', history_key='old', execution_currency='RON',
                     entry_eur=2, first_seen_at='2026-01-05')]
    candidates = scanner._build_history_chart_candidates([], previous, [], rates={'RON': .2})
    detail = scanner._build_buy_recommendation_detail_data(
        candidates, recommendation_history=previous, rates={'RON': .2}
    )['ABC.RO']
    assert detail['historyRisk']['old']['entry'] == 10
    assert detail['historyRisk']['old']['stop'] is None
    assert detail['historyRisk']['old']['currency'] == 'RON'
