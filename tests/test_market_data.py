from unittest.mock import patch

import pandas as pd
import pytest

import market_data


def test_exchange_rates_use_latest_valid_close_for_each_currency(capsys):
    quotes = pd.DataFrame(
        {
            ("Close", "EURRON=X"): [5.30, 5.34, 5.35],
            ("Close", "EURUSD=X"): [1.07, 1.074, float("nan")],
            ("Close", "EURGBP=X"): [0.837, 0.0, float("inf")],
        },
        index=pd.to_datetime(["2026-12-10", "2026-12-11", "2026-12-14"]),
    )
    with patch("market_data.yf.download", return_value=quotes):
        rates = market_data.get_exchange_rates()

    assert rates == pytest.approx(
        {"EUR": 1.0, "RON": 1 / 5.35, "USD": 1 / 1.074, "GBP": 1 / 0.837}
    )
    assert "rezervă" not in capsys.readouterr().out


def test_exchange_rates_report_saved_and_default_fallbacks(capsys):
    with patch("market_data.yf.download", return_value=pd.DataFrame()):
        rates = market_data.get_exchange_rates({"USD": 0.931, "GBP": -1})

    assert rates == {"EUR": 1.0, "USD": 0.931, "RON": 0.20, "GBP": 1.15}
    log = capsys.readouterr().out
    assert "USD: curs salvat" in log
    assert "GBP: curs de rezervă" in log


def test_portfolio_refreshes_fx_before_positions_and_saves_rates(monkeypatch):
    import market_scanner as scanner

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr("sys.argv", ["market_scanner.py", "--mode", "portfolio"])
    state = {"rates": {"USD": 0.95, "GBP": 1.19}, "vix_val": 20}
    quotes = pd.DataFrame({"EURUSD=X": [1.08, None], "EURRON=X": [5.2, 5.3]})
    expected = pytest.approx({"EUR": 1, "USD": 1 / 1.08, "GBP": 1.19, "RON": 1 / 5.3})

    class Saved(Exception):
        pass

    with (
        patch.object(scanner.market_utils, "load_state", return_value=state),
        patch.object(scanner.ib_sync, "sync_ibkr"),
        patch.object(market_data.yf, "download", return_value=quotes) as download,
        patch.object(scanner, "get_market_indicators") as indicators,
        patch.object(scanner, "update_portfolio_positions_only", return_value=state) as positions,
        patch.object(scanner, "_active_buy_order_market_data_symbols", return_value=[]),
        patch.object(scanner, "_refresh_portfolio_quotes_before_save", return_value=state) as refresh,
        patch.object(scanner.market_utils, "save_state", side_effect=Saved) as save,
        pytest.raises(Saved),
    ):
        scanner.main()

    download.assert_called_once()
    indicators.assert_not_called()
    positions.assert_called_once_with(state, expected, 20)
    assert refresh.call_args.args[1] == expected
    assert save.call_args.args[0]["rates"] == expected
