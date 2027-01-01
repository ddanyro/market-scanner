"""Yahoo adjusted OHLCV, 260 sessions through 2026-12-18. No network access."""

from datetime import date, datetime
import json
from pathlib import Path

import pandas as pd
import pytest

import market_utils
import swing_v2 as v
import swing_v2_dashboard as dashboard
import swing_v2_research as research
from market_scanner_analysis import swing_v2_groups

FIXTURE = Path(__file__).with_name("data") / "swing_v2_20261218.csv.gz"
DAY = "2026-12-18"
NOW = datetime.fromisoformat("2026-12-21T10:00:00+02:00")


@pytest.fixture(scope="module")
def prices():
    frame = pd.read_csv(FIXTURE, parse_dates=["Date"], index_col="Date")
    return dict(tuple(frame.groupby("Symbol")))


@pytest.mark.parametrize("symbol", "AMT GSAT CCI VZ CVNA DRS ATI VST".split())
def test_regression(prices, symbol):
    f = v.features(prices[symbol], prices["^GSPC"])
    assert f["session"] == DAY and "breakout" in f["rules"]
    assert all(k in f["highs"] for k in ("20", "60", "120", "252", "52w"))
    assert f["rs"] and f["peaks"] and f["nodes"]
    ev = v.event_context(json.loads(dashboard.EVENT_FILE.read_text()), symbol, DAY, "USD")
    plans = v.evaluate(f, dict(regime="FAVORABLE", reason="ok"), "Tech", ev)
    assert len(plans) == len(f["rules"])
    for plan in plans:
        assert 0 <= plan["score"] <= 100 and 0 < plan["coverage"] <= 100
        assert plan["distance"] >= plan["noise"] - 1e-6 and len(plan["alternatives"]) == 6
        assert plan["stop"] < plan["entry"]
        for t in filter(None, plan["targets"]):
            assert t["rr"] == pytest.approx((t["price"] - plan["entry"]) / plan["distance"])
            assert t["atr"] == pytest.approx((t["price"] - plan["entry"]) / f["atr"])
    if symbol == "GSAT":
        assert f["measured"] > 90 and ev["cap"] == 90
        assert all(p["verdict"] == "AVOID" for p in plans)
        assert max(t["price"] for p in plans for t in p["targets"] if t) <= 90


def test_unknown_takeover_and_publication_time():
    event = dict(symbol="TEST", kind="merger", known=DAY, date=DAY, cap=10)
    assert not v.event_context([event], "TEST", "2026-12-17", "USD")["blocked"]
    ctx = v.event_context([event], "TEST", DAY, "USD")
    assert ctx["blocked"] and ctx["cap"] is None


def test_short_and_intermediate_priority():
    e = dict(
        type="DIVERGENCE",
        timeframe="SHORT_TERM",
        confirmation_status="CONFIRMED",
        age_sessions=1,
        direction="BEARISH",
        timestamp=DAY,
    )
    data = dict(
        data_as_of=DAY,
        available=True,
        events=[
            e,
            dict(e, timeframe="INTERMEDIATE_TERM"),
            dict(e, direction="BULLISH", timeframe="LONG_TERM"),
            dict(e, type="VOLUME_CONFIRMATION", direction="BULLISH"),
        ],
    )
    t = v.technical(data, DAY)
    assert len(t["recent"]) == 3 and t["score"] < 0.5
    assert not v.technical(data, "2026-12-17")


def test_intraday_comparable_hours():
    index = pd.DatetimeIndex(
        [
            f"2026-12-{d} {hour}:00"
            for d in (10, 11, 14, 15, 16, 17, 18)
            for hour in ("08", "10", "11", "17")
        ],
        tz="America/New_York",
    )
    b = pd.DataFrame({"Volume": [100] * 24 + [12, 300, 100, 13]}, index=index)
    p = v.volume_profile(b, DAY)
    assert p == dict(pre=12, regular=400, post=13, same_time=2)
    assert v.event_context([], "ZZ", DAY, "USD")["distorted"]


def test_regime_without_breadth_does_not_invent_recovery():
    m = dict(
        above50=-0.1,
        above200=-0.1,
        above20=-0.01,
        vol20=0.02,
        slope50=-0.01,
        r1=0.01,
        r3=0.01,
        r5=0.02,
        r20=-0.1,
    )
    indices = {k: m for k in v.INDICES}
    vix = dict(level=22, r5=-0.1)
    assert v.regime(indices, vix, {}, {}, {})[0] == "DEFENSIVE"
    assert v.regime(indices, vix, {"ad": 0.6}, {"ad": 0.3}, {})[0] == "RECOVERY"
    assert v.regime({}, vix, {}, {}, {})[0] == "UNKNOWN"


def test_wait_avoid_ledger_privacy_and_idempotence(prices):
    f = v.features(prices["AMT"], prices["^GSPC"])
    row = dict(
        Ticker="AMT",
        History_Ticker="AMT",
        Currency="USD",
        Swing_V2=f,
        Decision="AVOID",
        Company_Name="<script>",
        Sector="Technology",
        Chart_EUR_Per_Native=1,
    )
    state = dict(watchlist=[row])
    market = dict(regime="DEFENSIVE", reason="Trend slab", day=DAY)
    html, changed = dashboard.generate(state, market, {}, NOW, [], {}, {}, None, True)
    assert changed and "AVOID" in html and "Trend slab" in html and "<script>" not in html
    assert "Swing_V2" not in market_utils._lightweight_export_item(row)
    assert "swing_trial_history" not in state
    assert not dashboard.generate(state, market, {}, NOW, [], {}, {}, None, True)[1]
    assert "accounts" not in json.dumps(state["swing_v2_history"])
    assert research.forward(state)["signals"] > 0


def test_sizing_and_monthly_guard():
    policy = dict(realized=-1800, unrealized_change=-170)
    account = dict(
        label="IBKR",
        base_currency="EUR",
        stale=False,
        summary=dict(TotalCashValue=2000, AvailableFunds=2000, NetLiquidation=50000),
    )
    snap = dict(account_liquidity=dict(privacy_mode="exact", accounts=[account]))
    p = dict(
        symbol="X",
        sector="A",
        verdict="BUY NOW",
        exposure=1,
        currency="USD",
        entry=100,
        maximum=100,
        stop=95,
        realistic={"price": 120},
    )

    def size(config):
        ctx = dashboard.risk_context(
            snap, {"USD": 1}, config, {"X": dict(Sector="A", Chart_EUR_Per_Native=1)}, NOW.date()
        )
        return dashboard.sizes(p, ctx)

    result = size(policy)
    assert result and result[0]["risk"] <= 30
    assert size(dict(policy, target=500000)) == result
    assert not size(dict(policy, realized=-2000)) and not size({})
    snap["active_buy_orders"] = [
        dict(symbol="X", currency="USD", broker="IBKR", quantity=2, effective_order_price=100)
    ]
    assert not size(policy)


def test_stop_first_and_gap_costs():
    p = dict(
        entry=100,
        stop=95,
        strategy="breakout",
        realistic={"price": 110},
        targets=[{"price": 105}, {"price": 110}],
        noise=2,
    )
    b = [(100, 101, 99, 100), (100, 112, 92, 110), (110, 111, 109, 110)]
    assert research.simulate(p, b, 3)["r"] < -1
    b[1] = (90, 112, 89, 110)
    assert research.simulate(p, b, 3)["r"] < -2
    assert research.simulate(p, b[:2], 3) is None


def test_benchmark_ohlcv_and_forward_pair_agree():
    value = research.benchmark_return([[100, 110, 90, 100, 999999], [102, 110, 99, 105, 999999]], 0, 1)
    assert 0 < value < 0.05 and value == research.benchmark_return([[100, 100], [102, 105]], 0, 1)


def test_finviz_groups():
    cells = "1|Technology|2%|3%|4%|5%|6%|7%|12M|1.4|1%|15M"
    payload = "<table><tr>" + "".join(f"<td>{x}</td>" for x in cells.split("|")) + "</tr></table>"
    assert swing_v2_groups(payload)["Technology"] == dict(week=0.02, month=0.03, rvol=1.4)
    assert not swing_v2_groups("Forbidden")


def test_tradeville_alternatives_do_not_pool_cash():
    policy = dict(realized=0, unrealized_change=0)
    accounts = [
        dict(
            label="Tradeville " + name,
            base_currency="EUR",
            stale=False,
            summary=dict(TotalCashValue=cash, AvailableFunds=cash, NetLiquidation=50000),
        )
        for name, cash in [("personal", 90), ("company", 200)]
    ]
    snap = dict(account_liquidity=dict(privacy_mode="exact", accounts=accounts))
    ctx = dashboard.risk_context(snap, {"RON": 0.2}, policy, {"X.RO": dict(Sector="A")}, NOW.date())
    p = dict(
        symbol="X.RO",
        sector="A",
        verdict="BUY ON BREAKOUT",
        exposure=1,
        currency="RON",
        entry=100,
        maximum=100,
        stop=95,
        realistic={"price": 120},
    )
    result = dashboard.sizes(p, ctx, {"eligible": True, "position_cap_eur": 1000})
    assert [a["qty"] for a in result] == [4, 9]
    assert dashboard.sizes(p, ctx, {"eligible": False}) == []


def test_no_future_bar_changes_a_confirmed_setup(prices):
    stock = prices["DRS"].copy()
    session = stock.index[-3]
    before = v.features(stock.loc[:session], prices["^GSPC"])
    stock.iloc[-1, stock.columns.get_loc("Close")] = 1e4
    assert v.features(stock.loc[:session], prices["^GSPC"].loc[:session]) == before
    assert not v.features(stock, prices["^GSPC"])


def test_early_resistance_is_not_automatic_veto(prices):
    f = v.features(prices["VZ"], prices["^GSPC"])
    f.update(
        rules=["breakout"],
        peaks=[100.5, 112],
        rejects=[],
        highs={},
        measured=120,
        rs=dict(r5=0.05, r20=0.10),
        price=99,
        high=100,
        low=99,
        ceiling=98,
        atr=1,
        rvol=2,
        vol=0.01,
        median_range=1,
    )
    f["trend"].update(r3=0.02, r5=0.05)
    ev = v.event_context([], "X", "2026-12-17", "USD")
    plan = v.evaluate(f, dict(regime="FAVORABLE"), "A", ev)[0]
    assert plan["targets"][0]["rr"] < 1 and plan["realistic"]["rr"] > 2
    assert plan["verdict"] == "BUY ON BREAKOUT" and "rezistență apropiată" in str(plan["cautions"])
    f["rs"]["r5"] = -0.05
    assert v.evaluate(f, dict(regime="RECOVERY", reason="RS"), "A", ev)[0]["blocked"]


def test_tighter_trailing_only_from_next_session():
    p = dict(
        entry=100,
        stop=95,
        strategy="breakout",
        realistic={"price": 120},
        targets=[{"price": 110}, {"price": 120}],
        noise=2,
    )
    bars = [(100, 101, 99, 100), (100, 106, 98, 105), (103, 104, 100, 101)]
    assert research.simulate(p, bars, 3, trail="1R")["reason"] == "stop"
    assert research.simulate(p, bars, 3, trail="1.5R")["reason"] == "time"


def test_incomplete_forward_universe_is_counted():
    p = dict(
        symbol="REMOVED",
        verdict="BUY ON BREAKOUT",
        currency="USD",
        blocked=False,
        first_seen="2026-12-17T20:00:00",
        session="2026-12-16",
        realistic={"price": 150},
    )
    report = research.forward(dict(swing_v2_history=[p]))
    assert report["counts"]["missing_or_unaligned"] == 1
    assert report["results"] == {}


def test_earnings_date_only_available_after_publication():
    events = research.earnings_records(pd.DataFrame([{"Earnings Date": DAY, "Reported EPS": 1.0}]), "X")
    assert not v.event_context(events, "X", DAY, "USD")["earnings"]
    assert v.event_context(events, "X", "2026-12-21", "USD")["earnings"]


def test_v2_panel_preserves_scenarios_chart_data_and_order(prices):
    from copy import deepcopy
    from bs4 import BeautifulSoup

    row = dict(Ticker="AMT", History_Ticker="AMT", Currency="USD",
               Company_Name='A & B "Corp" <script>', Decision="WAIT", Sector="Tech",
               Swing_V2=v.features(prices["AMT"], prices["^GSPC"]))
    market = dict(day=DAY, regime="FAVORABLE", reason="Test")
    plans, stats = dashboard.collect(dict(watchlist=[row]), market, {}, NOW)
    sample = plans[0]
    cases = [
        dict(sample, verdict="BUY NOW", blocked=False),
        dict(sample, verdict="BUY ON RETEST", blocked=False),
        dict(sample, verdict="WATCH", blocked=False, realistic=None),
        dict(sample, verdict="AVOID", blocked=True, regime="DEFENSIVE", cautions=["Piață slabă"]),
        dict(sample, verdict="AVOID", blocked=False),
    ]
    before = deepcopy(cases)
    ctx = dashboard.risk_context({}, {}, {}, {"AMT": row}, NOW.date())
    html = dashboard.panel(cases, stats, market, ctx, None)
    assert cases == before
    soup = BeautifulSoup(html, "html.parser")
    assert not soup.select("script")
    assert "O intrare imediată · O intrare condiționată" in soup.get_text()
    assert soup.select_one('button[aria-pressed="true"]')["data-filter"] == "buy"
    assert soup.select_one('button[data-filter="buy"]').get_text(" ", strip=True) == "Semnale de cumpărare 2"
    rows = soup.select(".v2-item")
    assert [item["data-group"] for item in rows] == ["buy", "buy", "watch", "blocked", "avoid"]
    assert "Blocat · De evitat" in rows[3].get_text() and "Piață slabă" in rows[3].get_text()
    assert rows[2].select_one('[data-label="Țintă"]').text == "—"
    assert rows[2].select_one('[data-label="R/R"]').text == "—"
    for plan, item in zip(cases, rows):
        button = item.select_one("button.v2-chart")
        assert button["data-status"] == plan["verdict"]
        assert button["data-symbol"] == "AMT"
        assert bool(button["data-chart-only"]) == (not plan["verdict"].startswith("BUY"))
        assert float(button["data-entry"]) == pytest.approx(plan["entry"])
        assert float(button["data-stop"]) == pytest.approx(plan["stop"])
        assert len(item.select("tbody tr")) == 3
        assert len(item.select(".v2-fold")) == 3
    assert "P&L lunar incomplet" in soup.get_text()


def test_v2_empty_and_romanian_display(prices):
    from bs4 import BeautifulSoup

    ctx = dashboard.risk_context({}, {}, {}, {}, NOW.date())
    html = dashboard.panel([], dict(scanned=0, missing=10, stale=2), {}, ctx, None)
    assert "Niciun scenariu evaluabil" in html and "10 fără istoric" in html
    assert 'class="v2-tools"' not in html
    row = dict(Ticker="TEST.RO", History_Ticker="TEST.RO", Currency="RON", Sector="Tech",
               Swing_V2=v.features(prices["AMT"], prices["^GSPC"]))
    plans, _ = dashboard.collect(dict(watchlist=[row]), {}, dict(regime="SELECTIVE", reason="Test"), NOW)
    plan = dict(plans[0], verdict="BUY ON BREAKOUT", blocked=False)
    account = dict(account="Cont <test>", qty=3, capital=50, risk=5, profit=12)
    soup = BeautifulSoup(dashboard.card(plan, [account]), "html.parser")
    assert soup.select_one(".v2-item")["data-market"] == "BVB"
    assert "Tradeville · stop fix manual" in soup.get_text()
    assert "Cont <test>" in soup.get_text() and "12,00 €" in soup.get_text()
    assert soup.select_one(".v2-chart")["data-currency"] == "RON"
    assert "Față de TVBETETF" in soup.get_text()
    assert "S&P 500" not in soup.get_text() and "Finviz Groups" not in soup.get_text()


def test_panel_separates_market_context_and_counts(prices):
    from bs4 import BeautifulSoup

    features = v.features(prices["AMT"], prices["^GSPC"])
    us = dict(Ticker="AMT", History_Ticker="AMT", Currency="USD", Swing_V2=features)
    ro = dict(Ticker="TEST.RO", History_Ticker="TEST.RO", Currency="RON", Swing_V2=features)
    state = dict(watchlist=[us, ro, dict(ro, Ticker="MISS.RO", History_Ticker="MISS.RO", Swing_V2={}), dict(us, Ticker="OLD", History_Ticker="OLD", Data_Refresh_Status="stale_cache")])
    market = dict(day=DAY, regime="DEFENSIVE", reason="Test SUA", vix=dict(level=21))
    bvb = dict(regime="FAVORABLE", reason="Test BVB", tvbetetf=dict(
        price=61.2, sma10=60, sma50=58, sma200=54, rsi=63, observed_at=DAY))
    plans, stats = dashboard.collect(state, market, bvb, NOW)
    assert stats["by_market"] == {
        "SUA": dict(scanned=1, missing=0, stale=1),
        "BVB": dict(scanned=1, missing=1, stale=0),
    }
    assert {p["currency"]: p["regime"] for p in plans} == {"USD": "DEFENSIVE", "RON": "FAVORABLE"}
    html, changed = dashboard.generate(state, market, bvb, NOW, [], {}, {}, lambda row: {})
    assert not changed
    soup = BeautifulSoup(html, "html.parser")
    assert soup.select_one('.v2-top [data-context="BVB"] b').text == "Favorabilă"
    assert soup.select_one('.v2-top [data-context="SUA"] b').text == "Defensivă"
    local = soup.select_one('details[data-context="BVB"]').get_text()
    assert all(word in local for word in ("TVBETETF", "61,2", "SMA200", "RSI14", "1 fără istoric", "18.12.2026"))
    assert all(word not in local for word in ("VIX", "SUA", "S&P"))
    international = soup.select_one('details[data-context="SUA"]').get_text()
    assert "VIX" in international and "1 cu date vechi" in international and "TVBETETF" not in international
    ctx = dashboard.risk_context({}, {}, {}, {"TEST.RO": ro}, NOW.date())
    cases = [dict(plans[0], currency="USD", symbol="AMT", blocked=False, verdict="BUY NOW"),
             dict(plans[0], currency="RON", symbol="TEST.RO", blocked=False, verdict="BUY ON RETEST")]
    html = dashboard.panel(cases, stats, market, ctx, lambda row: {}, bvb=bvb)
    soup = BeautifulSoup(html, "html.parser")
    assert "2 scenarii · 2 simboluri" in soup.select_one('[data-scope=""]').text
    assert "Nicio intrare imediată · O intrare condiționată" in soup.select_one('[data-scope="BVB"]').text
    assert "O intrare imediată" in soup.select_one('[data-scope="SUA"]').text
    assert len(soup.select('.v2-intro:not([hidden])')) == 1


def test_empty_bvb_keeps_selector_and_never_inherits_us_regime():
    from bs4 import BeautifulSoup

    html, _ = dashboard.generate({}, dict(regime="FAVORABLE"), {}, NOW, [], {}, {}, None)
    soup = BeautifulSoup(html, "html.parser")
    assert soup.select_one("select")
    assert "Date insuficiente" in soup.select_one('.v2-top [data-context="BVB"]').text
    assert "Niciun scenariu" in soup.select_one('[data-scope="BVB"]').text
    assert "Date insuficiente pentru TVBETETF" in soup.select_one('details[data-context="BVB"]').text


def test_archived_swing_analysis_is_display_only_and_expires_on_no_setup(prices):
    from bs4 import BeautifulSoup
    features = v.features(prices["AMT"], prices["^GSPC"])
    row = dict(Ticker="AMT", History_Ticker="AMT", Currency="USD", Swing_V2=features)
    state = dict(watchlist=[row])
    market = dict(day=DAY, regime="FAVORABLE", reason="Test")

    def refresh():
        html, _ = dashboard.generate(state, market, {}, NOW, [], {}, {}, None, True)
        return BeautifulSoup(html, "html.parser")

    assert not refresh().select(".v2-archive")
    ledger = json.dumps(state["swing_v2_history"])
    for partial in ({}, dict(features, session="2026-12-17"), dict(session=DAY)):
        row["Swing_V2"] = partial
        page = refresh()
        archive = page.select_one('.v2-archive[data-context="SUA"]')
        assert "AMT" in archive.text and "18.12.2026" in archive.text
        assert not page.select(".v2-item") and "BUY" not in archive.text
        assert json.dumps(state["swing_v2_history"]) == ledger
    row["Swing_V2"] = dict(features, rules=[])
    assert not refresh().select(".v2-archive")
    row["Swing_V2"] = {}
    assert not refresh().select(".v2-archive")


def test_etf_archive_handles_failed_rankings_and_listing_change(prices):
    from bs4 import BeautifulSoup
    import etf_rankings as etf

    features = v.features(prices["AMT"], prices["^GSPC"])
    path = "/etf/Fund-1"
    period = dict(day=DAY, entries=[dict(path=path, ticker="FUND", name="Fund", change=1.2)])
    info = dict(symbol="FUND.DE", currency="EUR", isin="TEST")
    data = dict(periods={"1w": period}, listings={path: info}, features={"FUND.DE":features})
    state = {etf.KEY: data, "watchlist":[]}

    def refresh():
        market = dict(day=DAY, regime="FAVORABLE", reason="Test")
        html, _ = dashboard.generate(state, market, {}, NOW, [], {}, {}, None, True)
        return BeautifulSoup(html, "html.parser").select_one(".v2-etfs")

    assert not refresh().select(".v2-archive")
    period["failed"] = True
    assert "FUND.DE" in refresh().select_one(".v2-archive").text
    period["failed"] = False
    data["features"]["FUND.DE"] = {}
    page = refresh()
    assert "18.12.2026" in page.select_one('.v2-archive[data-context="Internațional"]').text
    assert not page.select('[data-group="buy"]')
    assert not state["swing_v2_history"]
    info["isin"] = "REPLACEMENT"
    assert not refresh().select(".v2-archive")


@pytest.mark.parametrize("ro", [False, True])
def test_missing_session_retry_only_for_matching_listing(prices, monkeypatch, ro):
    import market_scanner as scanner
    import tradeville_market_data as tv
    import tradeville_bridge as bridge

    symbol = "TEST.RO" if ro else "QLYS"
    market = dict(day=DAY, regime="DEFENSIVE", reason="test")
    bvb = dict(tvbetetf=dict(observed_at=DAY), regime="DEFENSIVE", reason="test")
    old = dict(v.features(prices["AMT"], prices["^GSPC"]), session="2026-12-17")
    row = dict(Ticker=symbol, History_Ticker=symbol, Currency="RON" if ro else "USD",
               Contract_ID=123, Market_Data_Source="Yahoo Finance", Swing_V2=old)
    state = dict(watchlist=[row])
    plans, _ = dashboard.collect(state, market, bvb, NOW)
    reason = dashboard._explanation(plans[0])
    assert "17.12.2026" in reason and "18.12.2026" in reason
    assert ("TVBETETF" if ro else "piața SUA") in reason
    calls = []
    def charts(*args, etf_symbols):
        calls.append(etf_symbols)
        return dict(schema="market-scanner.tradeville.etf.v1",
                    charts=[dict(symbol="TEST", bars=[{}])])
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    monkeypatch.setenv("TRADEVILLE_WS_SYNC_ENABLED", "true")
    monkeypatch.setattr(bridge, "_read_attempt", charts)
    monkeypatch.setattr(tv, "fetch_history", lambda *a, **kw: pytest.fail("anonymous MBL"))
    monkeypatch.setattr(scanner.etf_history, "tradeville_bars", lambda *a: [dict(date=DAY)])
    monkeypatch.setattr(scanner, "_tws_instrument_history_frame", lambda _: prices["AMT"])
    monkeypatch.setattr(scanner, "_swing_mcp_history",
                        lambda *_: dict(contract=dict(conId=123 if calls else 456)))
    monkeypatch.setattr(scanner, "_prefetch_ibkr_mcp_market_data",
                        lambda symbols, **kw: calls.append((symbols, kw["required_session"])))
    args = state, market, bvb, {"^GSPC": prices["^GSPC"]}, NOW
    assert not scanner._align_swing_sessions(*args, "portfolio") and not calls
    assert scanner._align_swing_sessions(*args, "all")
    assert calls == ([["TEST"]] if ro else [([symbol], DAY)])
    assert row["Swing_V2"]["session"] == "2026-12-17"
    updated, _ = dashboard.collect(state, market, bvb, NOW)
    assert updated and all(p["session"] == DAY and p["blocked"] for p in updated)
    assert not scanner._align_swing_sessions(*args, "all") and len(calls) == 1
    assert not scanner._align_swing_sessions(state, {}, {}, {}, NOW, "portfolio")
    assert state["swing_v2_aligned"][symbol]["features"]["session"] == DAY
    state.pop("swing_v2_aligned")
    monkeypatch.setattr(scanner, "_tws_instrument_history_frame", lambda _: prices["AMT"].iloc[:-1])
    assert not scanner._align_swing_sessions(*args, "all")


def test_swing_uses_closed_r2_bars_without_reusing_expired_quote(prices, monkeypatch, tmp_path):
    import market_scanner as scanner

    cache = tmp_path / "cache.json"
    monkeypatch.setattr(scanner, "IBKR_MCP_MARKET_CACHE_FILE", cache)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(scanner, "_prefetch_ibkr_mcp_market_data", lambda *a, **k: pytest.fail("live MCP"))
    bars = [dict(date=str(d.date()), **{k.lower(): float(r[k]) for k in
                 ("Open", "High", "Low", "Close", "Volume")}) for d, r in prices["AMT"].iterrows()]
    entry = dict(contract=dict(conId=123), bars=bars, market_data=dict(market_price=999),
                 fetched_at="2026-12-19T02:00:00Z", history_fetched_at="2026-12-18T20:59:00Z")
    cache.write_text(json.dumps(dict(instruments=dict(QLYS=entry))))
    assert scanner._swing_mcp_history("QLYS", DAY) is None
    entry["history_fetched_at"] = "2026-12-18T21:01:00Z"
    cache.write_text(json.dumps(dict(instruments=dict(QLYS=entry))))
    assert scanner._load_mcp_market_instrument("QLYS", now=NOW) is None
    assert "market_data" not in scanner._swing_mcp_history("QLYS", DAY)
    row = dict(Ticker="QLYS", History_Ticker="QLYS", Currency="USD", Contract_ID=123,
               Market_Data_Source="Yahoo Finance", Swing_V2=dict(session="2026-12-17"))
    state = dict(watchlist=[row], portfolio=[dict(Symbol="QLYS")])
    assert scanner._align_swing_sessions(state, dict(day=DAY), {}, {"^GSPC": prices["^GSPC"]}, NOW, "portfolio")
    assert dashboard._aligned_row(state, row)["Price_Native"] == bars[-1]["close"]


def test_v2_unified_coverage_charts_and_private_holdings(prices, capsys):
    from bs4 import BeautifulSoup

    features = v.features(prices["AMT"], prices["^GSPC"])
    bars = [dict(date=day, open=9, high=11, low=8, close=10) for day in ("2026-12-17", DAY)]
    base = dict(Currency="USD", Swing_V2=features, Swing_Closed_Through=DAY,
                Chart_EUR_Per_Native=.5, Chart_OHLC=bars, Sector="Technology")
    watch = dict(base, Ticker="AMT", History_Ticker="AMT", Decision="WAIT")
    extra = dict(base, Ticker="EXT", History_Ticker="EXT", Decision="AVOID")
    held = dict(base, Symbol="EXT", History_Ticker="EXT.RO", Currency="RON",
                Account="private-owner", Account_ID="private-id", Shares=1234, Profit=200,
                Swing_V2_Liquidity=dict(Active_Days_20D=16))
    state = dict(watchlist=[watch], external_buy_research=[dict(watch), extra],
                 portfolio=[held, dict(held, Account="private-other"),
                            dict(held, Symbol="WCBR", History_Ticker="WCBR.MI", Currency="EUR")])
    market = dict(day=DAY, regime="DEFENSIVE", reason="Test")
    local = dict(market, tvbetetf=dict(observed_at=DAY))
    rows = dashboard.stock_rows(state)
    assert [r["Ticker"] for r in rows] == ["AMT", "EXT", "EXT.RO"]
    assert not {"Account", "Account_ID", "Shares", "Profit"}.intersection(rows[-1])
    assert rows[-1]["Active_Days_20D"] == 16
    assert "Swing_V2_Liquidity" not in market_utils._lightweight_export_item(held)
    plans, stats = dashboard.collect(state, market, local, NOW)
    assert {p['symbol'] for p in plans} == {'AMT', 'EXT', 'EXT.RO'}
    assert stats['scanned'] == 3 and stats['by_market']['BVB']['scanned'] == 1
    assert len(plans) == len({(p['symbol'], p['strategy']) for p in plans})
    html, changed = dashboard.generate(state, market, local, NOW, [], {}, {"USD": .9, "RON": .2},
                                       lambda row: {}, persist=True)
    log = capsys.readouterr().out
    assert changed and 'SUA · 2/2' in log and 'BVB · 1/1' in log
    assert "private-" not in html + json.dumps(state["swing_v2_history"])
    assert state['swing_v2_universe'][str(NOW.date())] == ["AMT", "EXT", "EXT.RO"]
    assert set(state["swing_v2_bars"]) == {"AMT", "EXT", "EXT.RO"}
    page = BeautifulSoup(html, "html.parser")
    charts = json.loads(page.select_one('[data-swing-charts]')['data-swing-charts'])
    assert charts["EXT.RO"]["currency"] == "RON" and charts["EXT"]["currency"] == "USD"
    assert charts["EXT"]["value"] == 20 and charts["EXT"]["riskCalculator"]["rate"] == .9
    assert not dashboard.generate(state, market, local, NOW, [], {}, {}, lambda row: {}, True)[1]
    assert state['watchlist'] == [watch] and 'Ticker' not in held


def test_v2_duplicate_prefers_latest_valid_and_does_not_mix_contracts(prices):
    features = v.features(prices["AMT"], prices["^GSPC"])
    base = dict(Ticker="AMT", History_Ticker="AMT", Currency="USD", Contract_ID=123,
                Swing_V2=features, Decision="WAIT")
    state = dict(watchlist=[dict(base, Swing_V2=dict(features, session="2026-12-17"))],
                 external_buy_research=[base, dict(base, History_Ticker="OTHER")],
                 swing_v2_aligned={"AMT": dict(currency="USD", contract=456,
                                              features=dict(features, session="2026-12-21"))})
    rows = dashboard.stock_rows(state)
    assert len(rows) == 1 and rows[0]["Swing_V2"]["session"] == DAY
    assert dashboard._aligned_row(state, rows[0]) == rows[0]
    state['external_buy_research'][0] = dict(base, Data_Refresh_Status='stale_cache')
    assert dashboard.stock_rows(state)[0]["Swing_V2"]["session"] == "2026-12-17"


def test_bvb_exclusion_reasons_match_actual_input(prices, capsys):
    from bs4 import BeautifulSoup
    frame = prices["AMT"].copy()
    rows = []
    for reason in ('short', 'median', 'no_volume', 'invalid'):
        data = frame.copy()
        if reason == 'short':
            data = data.tail(64)
        elif reason == 'median':
            data.loc[data.index[-21:-1], 'Volume'] = 0
        elif reason == 'no_volume':
            data.loc[data.index[-1], 'Volume'] = 0
        else:
            data.loc[data.index[-1], 'Low'] = -1
        diagnostics = {}
        assert not v.features(data, diagnostics=diagnostics)
        assert diagnostics == dict(reason=reason, sessions=len(data))
        ticker = reason.upper()+'.RO'
        rows.append(dict(Ticker=ticker, History_Ticker=ticker, Currency='RON',
                         Swing_V2={}, Swing_V2_Diagnostics=diagnostics))
    html, _ = dashboard.generate(dict(external_buy_research=rows), {}, {}, NOW, [], {}, {}, None)
    panel = BeautifulSoup(html, 'html.parser').select_one('details[data-context="BVB"]')
    log = capsys.readouterr().out
    assert '0/4 simboluri evaluate' in log
    for row in rows:
        reason = v.HISTORY_REASONS[row['Swing_V2_Diagnostics']['reason']]
        assert reason in panel.text and reason in log and row['Ticker'] in panel.text
