import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
import requests
from bs4 import BeautifulSoup

import etf_rankings as etf
import swing_v2
import swing_v2_dashboard as dashboard

DAY = date(2026, 12, 18)


def page(html):
    return BeautifulSoup(html, "html.parser")


def board(period, n=10):
    cards = "".join(
        f'<a class="etf-item" href="/etf/Fund-{i}">'
        f'<span class="etf-item__description__name">(F{i} ) Test &lt;script&gt;</span>'
        f'<span class="etf-item__yield__no">{8-i}.50%</span></a>'
        for i in range(n)
    )
    return page(f'<input id="filter-tip_retail" checked><select id="interval">'
                f'<option selected value="{period}"></option></select>{cards}')


def detail(code, currency="EUR"):
    return page(f'<a class="btn-trade" href="https://app.tradeville.ro/s?{code}&amp;pcmp=x"></a>'
                f'<p class="etf-table__label">MONEDĂ DE REFERINȚĂ</p><p>{currency}</p>'
                '<dt>Sector:</dt><dd>Tehnologie</dd>')


def read(path):
    if path.startswith("/etf/"):
        return detail("DE.F" + path.split("-")[-1])
    return board("1y" if path == "/tip_retail" else path.split("_")[-1])


def test_top_validates_period_order_and_completeness():
    with pytest.raises(ValueError):
        etf.ranking(board("1y"), "1w")
    with pytest.raises(ValueError):
        etf.ranking(board("1w", 9), "1w")
    data = board("1w")
    data.select_one(".etf-item__yield__no").string = "-10%"
    with pytest.raises(ValueError):
        etf.ranking(data, "1w")


def test_listing_identity():
    assert etf.metadata(detail("DE.W1TB"), "W1TB")["symbol"] == "W1TB.DE"
    assert etf.metadata(detail("PTENGETF", "RON"), "PTENGETF")["symbol"] == "PTENGETF.RO"
    with pytest.raises(ValueError):
        etf.metadata(detail("DE.OTHER"), "W1TB")


def test_dedup_isolation_and_v2():
    prices = pd.read_csv(Path(__file__).parent / "data/swing_v2_20261218.csv.gz",
                         parse_dates=["Date"], index_col="Date")
    by_symbol = dict(tuple(prices.groupby("Symbol")))
    features = swing_v2.features(by_symbol["AMT"], by_symbol["^GSPC"])
    watch = dict(Ticker="F0.DE", History_Ticker="F0.DE", Currency="EUR", Swing_V2=features)
    state = {"watchlist": [watch.copy()]}
    requested = []
    etf.refresh(state, DAY, requested.append, read)
    assert len(set(requested)) == len(requested) == 9 and "F0.DE" not in requested
    market = dict(regime="FAVORABLE", reason="ok", day=str(DAY))
    html, _ = dashboard.generate(state, market, {}, datetime.combine(DAY, datetime.min.time()),
                                 [], {}, {}, None)
    assert html.count('href="https://etf-uri.ro/etf/') == 10
    assert html.count("#1 · +8.50%") == 3 and "&lt;script&gt;" in html
    assert "/100" in html and "F0.DE" in html
    panel = page(html).select_one(".v2-etfs")
    assert len(panel.select(".v2-item")) == 10
    assert len(panel.select('[data-group="missing"]')) == 9
    assert panel.select_one('[data-filter="all"][aria-pressed="true"]')
    assert panel.select_one(".v2-score") and panel.select_one(".v2-reasons")
    assert state["watchlist"] == [watch] and "swing_v2_history" not in state


def test_period_fallback_and_expiry():
    state = {}
    etf.refresh(state, DAY, lambda s: {}, read)

    def partial(path):
        if path.endswith("4w"):
            raise requests.Timeout()
        return read(path)

    etf.refresh(state, DAY + timedelta(days=1), lambda s: {}, partial)
    periods = state[etf.KEY]["periods"]
    assert periods["4w"]["failed"] and periods["4w"]["day"] == str(DAY)
    assert not periods["1w"]["failed"]
    assert len(periods["4w"]["entries"]) == 10
    assert "Doar arhivă" in dashboard.retail_panel(state, DAY + timedelta(days=7), pytest.fail)


def test_etf_history_by_market(monkeypatch):
    import market_scanner as scanner

    bars = pd.DataFrame(dict(Open=[1], High=[2], Low=[1], Close=[1], Volume=[10]),
                        index=pd.to_datetime(["2020-01-01"]))
    monkeypatch.setattr(scanner, "_load_analysis_history", lambda s, t: (bars, None, None, None))
    calls = []

    def history(symbol, **kwargs):
        calls.append(symbol)
        return bars

    monkeypatch.setattr(scanner, "_download_yahoo_history", history)
    monkeypatch.setattr(swing_v2, "features", lambda f, ref: {"count": len(f)})
    assert scanner._etf_features("PTENGETF.RO")["etf_history"]["source"] == "BVB"
    assert scanner._etf_features("W1TB.DE")["etf_history"]["source"] == "Yahoo Finance"
    assert calls == ["TVBETETF.RO", "W1TB.DE", "^GSPC"]


@pytest.mark.parametrize("ci,seconds,expected", [
    ("false", None, (30, 300)),
    ("false", "0", (30, 300)),
    ("false", "600", (30, 600)),
    ("true", None, (30, 300)),
    ("true", "0", (30, 300)),
    ("true", "600", (30, 300)),
    ("true", "90", (30, 90)),
])
def test_site_timeout(monkeypatch, ci, seconds, expected):
    monkeypatch.setenv("GITHUB_ACTIONS", ci)
    monkeypatch.delenv("ETF_TIMEOUT_SECONDS", raising=False)
    if seconds is not None:
        monkeypatch.setenv("ETF_TIMEOUT_SECONDS", seconds)

    def get(url, timeout):
        assert timeout == expected
        raise requests.Timeout()

    monkeypatch.setattr(etf.requests, "get", get)
    with pytest.raises(requests.Timeout):
        etf.fetch("/tip_retail")

def test_retail_chart_without_watchlist():
    candles = [dict(date=f"2026-12-{d}", open=4, close=5, high=6, low=3) for d in (17, 18)]
    features = dict(etf_history=dict(source="IBKR MCP", sessions=80, adjusted=1, candles=candles))
    state = {}
    etf.refresh(state, DAY, lambda symbol: features, read)
    panel = page(dashboard.retail_panel(state, DAY, lambda _: "Fără configurație"))
    row = panel.select_one('[data-group="none"]')
    assert row["data-market"] == "Internațional"
    assert "IBKR MCP" in row.text and "80 ședințe" in row.text
    button = row.select_one("button.v2-chart")
    assert button["data-chart-only"] and json.loads(button["data-etf-chart"])["ohlc"] == candles
    assert not panel.select(".v2-score")


def test_short_history_explains_minimum_and_does_not_show_signal(monkeypatch):
    import market_scanner as scanner
    bars = pd.DataFrame(dict(Open=10, High=11, Low=9, Close=10, Volume=100),
                        index=pd.date_range("2025-01-01", periods=14))
    monkeypatch.setattr(scanner, "_download_yahoo_history", lambda *a, **kw: bars)
    state, diagnostics = {}, {}
    etf.refresh(state, DAY, lambda s: scanner._etf_features(s, diagnostics=diagnostics), read)
    state[etf.KEY]["diagnostics"] = diagnostics
    html = dashboard.retail_panel(state, DAY, pytest.fail)
    assert "14 din minimum 65 de ședințe" in html and "v2-chart" not in html


def test_alternate_history_disclosed_in_row_and_chart():
    candles = [dict(date=f"2026-12-{d}", open=4, close=5, high=6, low=3) for d in (17, 18)]
    info = dict(symbol="ALT", city="Milano", currency="EUR")
    features = dict(etf_history=dict(source="IBKR MCP", sessions=80, adjusted=0,
                                     candles=candles, alternative=info))
    state = {}
    etf.refresh(state, DAY, lambda symbol: features, read)
    panel = page(dashboard.retail_panel(state, DAY, lambda _: "Fără configurație"))
    summary = panel.select_one(".v2-item summary")
    assert "Istoric alternativ · ALT · Milano · EUR" in summary.text
    button = summary.select_one("button")
    assert button["data-symbol"] == "F0.DE"
    assert json.loads(button["data-etf-chart"])["ticker"] == "ALT · Milano · EUR"


def test_shorter_yahoo_series_does_not_hide_broker_diagnostic(monkeypatch):
    import market_scanner as scanner
    bars = pd.DataFrame(dict(Open=10, High=11, Low=9, Close=10, Volume=100),
                        index=pd.date_range("2025-01-01", periods=54))
    monkeypatch.setattr(scanner, "_download_yahoo_history", lambda *a, **kw: bars.tail(14))
    monkeypatch.setattr(scanner, "_tws_instrument_history_frame", lambda _: bars)
    diagnostics = {}
    instrument = dict(alternative=dict(symbol="ALT", city="Milano", currency="EUR"))
    scanner._etf_features("TEST.DE", instrument, "IBKR MCP", diagnostics=diagnostics)
    scanner._etf_features("TEST.DE", diagnostics=diagnostics)
    assert diagnostics["TEST.DE"] == dict(source="IBKR MCP · ALT (Milano, EUR)", sessions=54)


@pytest.mark.parametrize("symbol", ["ZPDE.DE", "KSTR.MI"])
def test_euro_etf_watchlist_price(monkeypatch, symbol):
    import market_scanner as scanner

    bars = pd.DataFrame(dict(Open=49., High=51., Low=48., Close=50., Volume=10000),
                        index=pd.bdate_range("2025-01-01", periods=220))
    monkeypatch.setattr(scanner, "_load_analysis_history",
                        lambda *a, **kw: (bars.copy(), None, None, {}))
    monkeypatch.setattr(scanner, "_download_yahoo_history", lambda *a, **kw: bars.copy())
    monkeypatch.setattr(scanner, "_get_yahoo_info", lambda *a, **kw: {"longName": "Test ETF"})
    monkeypatch.setattr(scanner, "get_earnings_snapshot", lambda *a, **kw: {"status": "N/A"})
    monkeypatch.setattr(scanner, "_target_and_finviz_data", lambda *a, **kw: (None, {}, {}))
    row = scanner.process_watchlist_ticker(symbol, 18, {"USD": 0.9, "EUR": 1})
    assert row["Currency"] == "EUR"
    assert row["Price"] == row["Price_Native"] == 50


def test_public_tradeville_sheet_daily_refresh_and_cache():
    calls = []

    def reader(path):
        if not path.startswith('/etf/'):
            return read(path)
        calls.append(path)
        if len(calls) > 10:
            raise requests.Timeout()
        ticker = "F" + path.split("-")[-1]
        return page(str(detail("DE." + ticker)) + f"""
            <p>Simbol: <b>{ticker}</b> | Ultimul update: <b>18/12/2026</b></p>
            <p class="etf-table__label">PREȚ PIAȚĂ</p><p>101,00</p>
            <p class="etf-table__label">VARIAȚIE ZILNICĂ</p><p>1.25%</p>
            <a href="https://example.org/doc">KIID</a>
            <a href="javascript:alert(1)">Pagina oficială</a>""")

    state = {}
    for day in (DAY, DAY, DAY + timedelta(days=1)):
        etf.refresh(state, day, lambda symbol: {}, reader)
    assert len(calls) == 20
    info = state[etf.KEY]["listings"]["/etf/Fund-0"]
    assert info["cached"] and info["sheet_day"] == str(DAY)
    assert "issuer_url" not in info and info["kid_url"] == "https://example.org/doc"
    row = dict(History_Ticker="F0.DE", Currency="EUR", Swing_V2=dict(session=str(DAY), price=100))
    html = dashboard._tradeville_sheet(info, row)
    assert "DE.F0" in html and "din cache" in html and "101,00" in html and "+1,00%" in html
    assert "1,25%" in html and "javascript:" not in html
    row["Swing_V2"]["etf_history"] = {"alternative": {"symbol": "F0.MI"}}
    assert "Diferență" not in dashboard._tradeville_sheet(info, row)
    row["Swing_V2"].update(session="2026-12-17", etf_history={})
    assert "Diferență" not in dashboard._tradeville_sheet(info, row)


def test_tradeville_portal_link_bvb_and_missing_price():
    info = etf.metadata(detail("PTENGETF", "RON"), "PTENGETF")
    html = dashboard._tradeville_sheet(info, {})
    assert 'href="https://portal.tradeville.ro/portal/app/symbol/PTENGETF"' in html
    assert 'Preț pe' not in html
    assert not dashboard._tradeville_sheet(dict(tradeville_code='../bad'), {})


def test_alternatives_only_after_exact_history_fails():
    calls = []
    def yahoo(symbol):
        calls.append(symbol)
        return {} if symbol == 'F2.DE' else {'source':'Yahoo'}
    def fallback(items):
        assert set(items) == {'F2.DE'}
        assert 'F2.DE' in calls
        return {'F2.DE':{'source':'Alternative'}}
    state = {}
    etf.refresh(state, DAY, yahoo, read, broker_features=lambda _: {'F1.DE':{'source':'Tradeville'}},
                fallback_features=fallback)
    rows = state[etf.KEY]['features']
    assert 'F1.DE' not in calls
    assert [rows[f'F{i}.DE']['source'] for i in range(3)] == ['Yahoo','Tradeville','Alternative']


def test_upgrade_same_day_tradeville_currency(monkeypatch):
    from unittest.mock import Mock

    state = {}
    etf.refresh(state, DAY, lambda _: {}, read)
    path = "/etf/Fund-0"
    state[etf.KEY]["listings"][path]["currency"] = "USD"
    ticker = Mock()
    ticker.return_value.get_history_metadata.return_value = {
        "symbol": "F0.DE", "exchangeName": "GER", "currency": "EUR",
    }
    monkeypatch.setattr("yfinance.Ticker", ticker)
    etf.refresh(state, DAY, lambda _: {}, read)
    info = state[etf.KEY]["listings"][path]
    assert info["currency"] == "EUR"
    assert info["reference_currency"] == "USD"
    assert not info.get("unconfirmed_currency")
    ticker.assert_called_once_with("F0.DE")
