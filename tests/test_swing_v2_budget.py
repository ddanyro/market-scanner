"""Synthetic broker records. No credentials, live requests or real cash values."""
from copy import deepcopy
from datetime import date, datetime, timezone
import json
import xml.etree.ElementTree as ET

import pandas as pd
import pytest
from bs4 import BeautifulSoup

import ibkr_flex_history
import ibkr_mcp
import market_scanner as scanner
import market_scanner_analysis as analysis
import swing_v2_dashboard as dash
import tradeville_bridge

TODAY = date(2026, 12, 21)
NOW = datetime(2026, 12, 21, 14, tzinfo=timezone.utc)
RATES = {"RON": 0.2, "USD": 0.9}
ROWS = {
    "MU": dict(Currency="USD", Sector="Technology", Stop_Loss=81, Market_Data_Observed_At=str(TODAY)),
    "TVBETETF": dict(Currency="USD", Sector="Unrelated"),
    "TVBETETF.RO": dict(Currency="RON", Sector="BET"),
}


def accounts():
    def account(label, identifier, source, history=None):
        return dict(label=label, account_id=identifier, source=source, base_currency="EUR",
                    fetched_at=NOW.isoformat(), adjusted_nav_history=history,
                    summary=dict(NetLiquidation=5000, TotalCashValue=2000, AvailableFunds=2000))

    def series(values):
        return [dict(date=day, nav=nav, currency="EUR") for day, nav in
                zip(("2026-11-30", "2026-12-18", "2026-12-21"), values)]

    period = dict(start_date="20261130", frequency="D", start_nav=1000, dates=["20261218", "20261221"],
                  nav=[990, 1010], cps=[-0.01, 0.01])
    return dict(fetched_at=NOW.isoformat(), accounts=[
        account("IBKR", "A", "IBKR"),
        account("Personal", "B", "Tradeville", series([800, 810, 825])),
        account("Firma", "C", "Tradeville", series([500, 485, 455])),
    ], account_performance=dict(portfolio_measure="TWR", accounts={
        "A": dict(base_currency="EUR", periods={"MTD": period})}))


def context(data, orders=(), positions=(), policy=None):
    snapshot = dict(positions=positions, active_buy_orders=orders,
                    account_liquidity=analysis._normalize_tws_account_data(data, now=NOW))
    return dash.risk_context(snapshot, RATES, policy or {}, ROWS, TODAY, account_data=data)


def test_common_day_and_stale_coverage():
    data = accounts()
    ctx = context(data)
    assert ctx["pnl"] == -10 and ctx["room"] == 1990 and ctx["pnl_day"] == TODAY
    assert not ctx["errors"]
    data["accounts"][2]["adjusted_nav_history"].pop()
    data["accounts"][2]["history_metadata"] = {"stale": True}
    ctx = context(data)
    assert ctx["pnl"] == -15 and ctx["pnl_day"] == date(2026, 12, 18)
    assert ctx["room"] == 0
    rendered = BeautifulSoup(dash._budget_details(ctx), "html.parser").get_text()
    for word in ("18.12.2026", "Firma", "-15,00 €", "Calcul blocat", "Nesetat (opțional)"):
        assert word in rendered
    assert "21.12.2026" not in rendered


@pytest.mark.parametrize("flow", [1000, -100])
def test_ibkr_external_flow_never_becomes_gain_or_loss(flow):
    data = accounts()
    data["account_performance"]["accounts"]["A"]["periods"]["MTD"]["nav"][-1] += flow
    ctx = context(data)
    assert ctx["room"] == 0 and ctx["pnl_day"] == date(2026, 12, 18)
    assert any("Flex" in msg for msg in ctx["errors"])
    xml = ET.fromstring(f"""<FlexStatement accountId="A" fromDate="20261201" toDate="20261221">
    <AccountInformation currency="EUR"/>
    <ChangeInNAV startingValue="1000" endingValue="{1010 + flow}" depositsWithdrawals="{flow}"/>
    </FlexStatement>""")
    data["accounts"][0].update(ibkr_flex_history.build_flex_account_snapshot(xml)["accounts"][0])
    ctx = context(data)
    assert ctx["pnl"] == -10 and ctx["room"] == 1990 and ctx["pnl_day"] == TODAY


def test_multiple_tradeville_transfers_same_day_and_later_withdrawal():
    epoch = date(2000, 1, 1)
    def minute(day):
        return (date.fromisoformat(day) - epoch).days * 1440

    start = minute("2026-11-30")
    deposit = minute("2026-12-18")
    end = minute("2026-12-21")
    raw = [[], [
        dict(mnt=deposit, cont="RON", suma=500, aport=500),
        dict(mnt=deposit+10, cont="RON", suma=200, aport=200),
        dict(mnt=deposit+20, cont="RON", suma=10),
        dict(mnt=end, cont="RON", suma=-100, aport=-100),
    ], [dict(mnt=start, cont="RON", valuta="RON", curs=1)], [dict(cont="RON", sold=1000)]]
    history = tradeville_bridge._account_history({"portfolio_graph": raw},
        {"exchange_rates": [dict(valuta="EUR", curs=5)]}, start=date(2026, 11, 1))
    assert [p["nav"] for p in history["nav_history"]] == [200, 342, 322]
    assert [p["profit"] for p in history["profit_history"]] == [0, 2, 2]
    data = accounts()
    data["accounts"][1].update(history)
    assert context(data)["pnl"] == 10 + 2 - 45


def test_incomplete_accounts_never_turn_partial_result_into_portfolio_total():
    for problem in ("absent", "bands", "no_base", "duplicate", "wrong_month", "stale_currency"):
        data = accounts()
        if problem == "absent":
            data["accounts"].pop()
        if problem == "bands":
            data["privacy_mode"] = "bands_only"
        if problem == "no_base":
            data["accounts"][1]["adjusted_nav_history"].pop(0)
        if problem == "duplicate":
            data["accounts"][2]["account_id"] = "B"
        if problem == "wrong_month":
            data["account_performance"]["accounts"]["A"]["periods"]["MTD"]["start_date"] = "20261031"
        if problem == "stale_currency":
            data["accounts"][0]["base_currency"] = "USD"
        ctx = context(data)
        assert ctx["pnl"] is None and ctx["room"] == 0 and ctx["errors"]


def test_alias_currency_and_pending_costs():
    pos = dict(symbol="TVBETETF", currency="RON", broker="Tradeville", sector="Unknown",
               shares=10, current_price_eur=12, active_stops=[dict(value=11, quantity=10)])
    buy = dict(symbol="MU", broker="IBKR", quantity=2, effective_order_price=100, protective_stop=90)
    ctx = context(accounts(), [buy], [pos, pos])
    assert not ctx["errors"] and ctx["held"] == {"MU", "TVBETETF.RO"}
    assert ctx["sectors"] == {"Technology": 180, "BET": 240}
    assert ctx["accounts"][0][2] == 1820
    assert ctx["risk"] == 20 and ctx["reserved"] == 18 and ctx["room"] == 1952
    assert context(accounts(), [buy, dict(buy, limit_price=101)])["reserved"] == 37.8
    assert context(accounts(), [dict(buy, currency="GBP")])["room"] == 0


def test_buy_trigger_and_suggested_stop_do_not_count_as_confirmed():
    buy = dict(symbol="MU", broker="IBKR", quantity=2, effective_order_price=99, limit_price=100,
               stop_price=95, calculated_stop=95, order_type="STP LMT")
    ctx = context(accounts(), [buy])
    assert ctx["estimated_pending"] == 18 and ctx["reserved"] is None and ctx["room"] == 0
    assert any("MU" in msg for msg in ctx["errors"])
    assert "18,00 € (simulare)" in dash._budget_details(ctx)
    assert context(accounts(), [buy], policy=dict(pending_risk=30))["room"] == 1960
    partial = context(accounts(), [buy, dict(buy, symbol="OTHER")])
    assert partial["estimated_pending"] is None and partial["room"] == 0


def test_expired_watchlist_stop_is_not_even_used_as_an_estimate(monkeypatch):
    monkeypatch.setitem(ROWS["MU"], "Market_Data_Observed_At", "2026-11-01")
    buy = dict(symbol="MU", broker="IBKR", quantity=1, effective_order_price=100)
    ctx = context(accounts(), [buy])
    assert ctx["estimated_pending"] is None and ctx["room"] == 0
    assert "Neconfirmat" in dash._budget_details(ctx)


def test_current_zero_budget_is_distinct_from_missing_history():
    ctx = context(accounts(), policy=dict(realized=-2000, unrealized_change=0))
    assert ctx["room"] == 0 and not ctx["errors"]
    assert "Calcul blocat" not in dash._budget_details(ctx)


def test_linked_protective_stop_survives_encrypted_order_cache(tmp_path):
    buy = dict(primary_description="Buy 2 MU", side="BUY", order_type="LIMIT",
               order_id=19, total_shares_qty=2, limit_price=100, account_id="unique-account")
    sell = dict(primary_description="Sell 2 MU", side="SELL", order_type="STOP",
                order_id=20, parent_order_id=19, total_shares_qty=2, account_id="unique-account",
                secondary_description="STP 90, GTC")
    for wrong in [dict(sell, account_id="other"), dict(sell, parent_order_id=25), dict(sell, total_shares_qty=1)]:
        assert not ibkr_mcp._normalise_orders({"orders": [buy, wrong]})[0].get("Protective_Stop")
    rows = ibkr_mcp._normalise_orders({"orders": [buy, sell]})
    assert "unique-account" not in json.dumps(rows)
    path = tmp_path / "orders.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    state = {}
    scanner._load_cached_tws_orders(state, "test", path)
    frame, _, _ = scanner._load_cached_tws_orders(state, "test", tmp_path / "absent.csv")
    orders = analysis.build_portfolio_risk_snapshot(pd.DataFrame(), frame)["active_buy_orders"]
    assert orders[0]["protective_stop"] == 90
    assert context(accounts(), orders)["reserved"] == 18


def test_daily_policy_expires_but_target_persists(monkeypatch):
    monkeypatch.setenv("SWING_V2_POLICY", json.dumps(dict(
        as_of="2026-12-20", realized=-900, unrealized_change=0, pending_risk=85, target=2200)))
    policy = dash.private_policy(TODAY)
    assert policy["target"] == 2200
    assert not {"realized", "unrealized_change", "pending_risk"}.intersection(policy)
    assert context(accounts(), policy=policy)["room"] == 1990


def test_private_amounts_and_labels_do_not_enter_research_state():
    data = accounts()
    data["accounts"][1]["label"] = "Private <test>"
    before = deepcopy(data)
    state = dict(watchlist=[])
    snap = {"account_liquidity": analysis._normalize_tws_account_data(data, now=NOW)}
    html, _ = dash.generate(state, {}, {}, NOW, [], snap, RATES, None, persist=True, account_data=data)
    assert "Private &lt;test&gt;" in html and "-10,00 €" in html
    assert "Private" not in json.dumps(state) and "flex_monthly" not in json.dumps(state)
    assert data == before


def test_private_local_target_only_affects_display(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("SWING_V2_POLICY", '{"risk":75}')
    folder = tmp_path / ".config" / "market-scanner"
    folder.mkdir(parents=True)
    (folder / "swing_v2_policy.json").write_text('{"target":3456,"risk":900,"pending_risk":5}')
    policy = dash.private_policy(TODAY)
    assert policy == {"target": 3456, "risk": 75}
    ctx = context(accounts(), policy=policy)
    assert "3456,00 €" in dash._budget_details(ctx)
    assert ctx["room"] == 1990 and ctx["budget"] == 75
    monkeypatch.setenv("SWING_V2_POLICY", '{"target":1200}')
    assert dash.private_policy(TODAY)["target"] == 1200
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("SWING_V2_POLICY")
    assert dash.private_policy(TODAY) == {}


def test_same_day_graph_and_pending_buy_are_simulation_only(monkeypatch):
    data = accounts()
    firm = data["accounts"][2]
    firm.update(history_metadata={"stale": True}, summary_source="current_portfolio")
    buy = dict(symbol="MU", broker="IBKR", quantity=2, limit_price=100)
    ctx = context(data, [buy])
    assert ctx["room"] == 0 and ctx["reserved"] is None
    assert ctx["simulation_room"] == 1972
    html = dash._budget_details(ctx)
    assert "Calcul blocat" not in html and "Nu putem calcula" not in html
    assert "Risc disponibil estimat" in html and "1972,00 €" in html
    assert "istoric din cache" in html and "BUY MU" in html
    assert context(data, [buy], policy={"target": 3000})["simulation_room"] == 1972
    monkeypatch.setitem(ROWS["MU"], "Stop_Loss", None)
    assert context(data, [buy])["simulation_room"] is None
    assert context(data)["simulation_room"] == 1990
    firm["summary_source"] = "portfolio_graph"
    assert context(data)["simulation_room"] is None
    firm["summary_source"] = "current_portfolio"
    firm["adjusted_nav_history"].pop()
    assert context(data)["simulation_room"] is None


def test_simulated_sizes_require_opt_in_and_respect_risk_cap(monkeypatch):
    data = accounts()
    data["accounts"][2].update(history_metadata={"stale": True}, summary_source="current_portfolio")
    monkeypatch.setitem(ROWS, "TEST", dict(Sector="Test"))
    ctx = context(data)
    plan = dict(symbol="TEST", verdict="BUY NOW", currency="USD", exposure=1, maximum=100,
                entry=100, stop=95, realistic={"price":120})
    assert dash.sizes(plan, ctx) == []
    simulated = dash.sizes(plan, ctx, simulate=True)
    assert simulated and 0 < simulated[0]["risk"] <= ctx["budget"]
    ctx["simulation_room"] = 0
    assert dash.sizes(plan, ctx, simulate=True) == []


def monthly_panels(data, today=TODAY):
    snapshot = dict(account_liquidity=analysis._normalize_tws_account_data(data, now=NOW))
    card = BeautifulSoup(dash.monthly_pnl_card(snapshot, data, today), "html.parser")
    assert [x.text for x in card.select("option")] == ["P/L luna curentă", "P/L luna trecută"]
    panels = card.select("[data-month-panel]")
    assert not panels[0].has_attr("hidden") and panels[1].has_attr("hidden")
    for tip in card.select(".pnl-accounts"):
        tip.decompose()
    return [x.get_text(" ") for x in panels]


def closed_month_data():
    data = accounts()
    periods = data["account_performance"]["accounts"]["A"]["periods"]
    periods["1Y"] = dict(frequency="D", dates=["20261030","20261127","20261130","20261201"],
                         nav=[1200, 1210, 1220, 9999], cps=[.20, .21, .22, .23])
    for row, baseline in zip(data["accounts"][1:], [790, 505]):
        row["adjusted_nav_history"].insert(0, dict(date="2026-10-30", nav=baseline, currency="EUR"))
    data["accounts"][2]["adjusted_nav_history"][1]["date"] = "2026-11-27"
    return data


def test_card_matches_swing_and_keeps_us_session_on_bvb_holiday(monkeypatch):
    monkeypatch.delenv("SWING_V2_POLICY", raising=False)
    data = closed_month_data()
    current, previous = monthly_panels(data)
    assert current == f'{dash.fmt(context(data)["pnl"])} € Până la 21.12.2026'
    assert previous == "25,00 € Lună încheiată · 11.2026"


@pytest.mark.parametrize("flow", [-100, 1000])
def test_month_card_excludes_external_flows(flow):
    data = closed_month_data()
    periods = data["account_performance"]["accounts"]["A"]["periods"]
    periods["1Y"]["nav"][1] += flow
    assert "N/D" in monthly_panels(data)[1]
    data["accounts"][0]["flex_monthly"] = dict(start="20261101", end="20261130", pnl_eur=20)
    assert "25,00 €" in monthly_panels(data)[1]


def test_previous_december_in_january_and_missing_close():
    data = accounts()
    periods = data["account_performance"]["accounts"]["A"]["periods"]
    periods["1Y"] = dict(frequency="D", dates=["20261130", "20261231"], nav=[1000, 1010], cps=[0, .01])
    for row in data["accounts"][1:]:
        row["adjusted_nav_history"][-1]["date"] = "2026-12-30"
    assert "-10,00 € Lună încheiată · 12.2026" in monthly_panels(data, date(2027,1,1))[1]
    data["accounts"][1]["adjusted_nav_history"].pop()
    assert "N/D" in monthly_panels(data, date(2027,1,1))[1]


def test_pnl_history_reconciles_days_and_month_ends(monkeypatch):
    monkeypatch.delenv("SWING_V2_POLICY", raising=False)
    data = closed_month_data()
    snap = dict(account_liquidity=analysis._normalize_tws_account_data(data, now=NOW))
    points = dash.portfolio_pnl_history(snap, data, TODAY)
    assert points == [
        dict(date="2026-11-30", mtd=2500, cumulative=2500),
        dict(date="2026-12-18", mtd=-1500, cumulative=1000),
        dict(date="2026-12-21", mtd=-1000, cumulative=1500),
    ]
    assert dash.portfolio_pnl_history({}, data, TODAY) == []
    data["account_performance"]["accounts"]["A"]["periods"]["MTD"]["nav"][-1] += 1000
    assert dash.portfolio_pnl_history(snap, data, TODAY) == points[:-1]
    data["account_performance"]["accounts"]["A"]["periods"]["1Y"]["nav"][1] -= 500
    assert dash.portfolio_pnl_history(snap, data, TODAY) == [
        dict(date="2026-12-18", mtd=-1500, cumulative=-1500)]


def test_pnl_chart_ranges(monkeypatch):
    import ast
    from pathlib import Path
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("Node is required for the chart script")
    monkeypatch.delenv("SWING_V2_POLICY", raising=False)
    data = closed_month_data()
    snap = dict(account_liquidity=analysis._normalize_tws_account_data(data, now=NOW))
    points = dash.portfolio_pnl_history(snap, data, TODAY)
    source = Path(scanner.__file__).read_text()
    script = next(n.value for n in ast.walk(ast.parse(source))
                  if isinstance(n, ast.Constant) and isinstance(n.value, str)
                  and "function openBrokerTotalsDetail" in n.value)
    js = script[script.index("function parseBrokerTotalsHistory"):script.index(
        "popup.document.close();")] + "}"
    js += """
    let popupHtml;
    const window={open:()=>({document:{open(){},write(v){popupHtml=v}}}),addEventListener(){}};
    const assert=require('node:assert/strict');
    const input=JSON.parse(process.argv[1]);
    openBrokerTotalsDetail({dataset:{currency:'EUR'},portfolioPnl:input});
    const elements={};
    const document={getElementById:id=>elements[id]??={style:{}},querySelectorAll:()=>[]};
    class Chart {constructor(canvas,cfg){this.data=cfg.data} update(){}}
    const inner=popupHtml.split('<script>').at(-1).split('</script>')[0];
    eval(inner+`
    const line=()=>chart.data.datasets.find(d=>d.isPnl).data;
    assert.deepEqual(line(),[-15,-10]);
    applyRange('previous'); assert.deepEqual(line(),[25]);
    applyRange('all'); assert.deepEqual(line(),[25,10,15]);
    applyRange('mtd'); assert.deepEqual(line(),[-15,-10]);`);
    """
    subprocess.run(["node", "-e", js, json.dumps(dict(points=points, asOf=str(TODAY)))], check=True)


def test_pnl_account_tooltips_per_month(monkeypatch):
    monkeypatch.delenv("SWING_V2_POLICY", raising=False)
    data = closed_month_data()
    data["accounts"][2]["label"] = "ZENSHOP <test>"
    snap = dict(account_liquidity=analysis._normalize_tws_account_data(data, now=NOW))
    card = BeautifulSoup(dash.monthly_pnl_card(snap, data, TODAY), "html.parser")
    panels = card.select("[data-month-panel]")
    for panel in panels:
        button = panel.select_one("button.pnl-trigger")
        assert "showPnlAccounts" in button["onpointerenter"] and "showPnlAccounts" in button["onclick"]
        assert button["aria-describedby"] == panel.select_one("[popover]")["id"]
        assert [r.span.contents[0] for r in panel.select(".pnl-line")[:-1]] == [
            "IBKR", "Personal", "ZENSHOP <test>"]
        assert not panel.find("test")
    assert [r.text for r in panels[0].select("strong")] == ["+10,00 €", "+25,00 €", "-45,00 €", "-10,00 €"]
    assert [r.text for r in panels[1].select("strong")] == ["+20,00 €", "+10,00 €", "-5,00 €", "25,00 €"]
    assert [r.text for r in panels[1].select(".pnl-line small")] == [
        "30.11.2026", "30.11.2026", "27.11.2026"]
    monkeypatch.setenv("SWING_V2_POLICY", json.dumps(dict(as_of=str(TODAY), realized=1, unrealized_change=2)))
    manual = BeautifulSoup(dash.monthly_pnl_card(snap, data, TODAY), "html.parser")
    assert not manual.select_one("[data-month-panel]:not([hidden]) .pnl-trigger")
    assert manual.select_one("[data-month-panel][hidden] .pnl-trigger")
    assert "pnl-trigger" not in dash.monthly_pnl_card({}, None, TODAY)


def test_persist_shorter_ibkr_history_recovers_close_then_accepts_revision(tmp_path):
    import ibkr_web_api

    def save(data):
        return ibkr_web_api.persist_account_snapshot(
            data, tmp_path / "account.json", tmp_path / "enc.json",
            tmp_path / "risk.json", password="synthetic")

    full = closed_month_data()
    save(full)
    short = deepcopy(full)
    period = short["account_performance"]["accounts"]["A"]["periods"]["1Y"]
    for field in ("dates", "nav", "cps"):
        period[field] = period[field][:2]
    short["accounts"][0]["summary"]["NetLiquidation"] = 5555
    assert "N/D" in monthly_panels(short)[1]
    for _ in range(2):
        recovered = save(deepcopy(short))
        assert monthly_panels(recovered)[1] == "25,00 € Lună încheiată · 11.2026"
        assert recovered["accounts"] == short["accounts"]
        assert recovered["account_performance"]["accounts"]["A"]["periods"]["1Y"] == period
    revised = full["account_performance"]["accounts"]["A"]["periods"]["1Y"]
    revised["nav"][2], revised["cps"][2] = 1230, .23
    assert monthly_panels(save(full))[1] == "35,00 € Lună încheiată · 11.2026"


@pytest.mark.parametrize("case", ["other_account", "changed", "intraday", "transfer"])
def test_ibkr_close_does_not_mask_conflicts(case):
    from swing_v2_budget import preserve_ibkr_close

    full = closed_month_data()
    short = deepcopy(full)
    period = short["account_performance"]["accounts"]["A"]["periods"]["1Y"]
    for field in ("dates", "nav", "cps"):
        period[field] = period[field][:2]
    if case == "other_account":
        records = full["account_performance"]["accounts"]
        records["B"] = records.pop("A")
    elif case == "intraday":
        full["fetched_at"] = "2026-11-30T12:00:00+00:00"
    else:
        period["nav"][1] += 10
        if case == "changed":
            period["cps"][1] = .22
    preserve_ibkr_close(short, full)
    assert "N/D" in monthly_panels(short)[1]
