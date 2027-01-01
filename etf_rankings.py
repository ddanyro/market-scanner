"""Retail ETF discovery for Swing V2 only. Never edit the user's watchlist."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlsplit
import json
import os
import re

from bs4 import BeautifulSoup
import requests

BASE = "https://etf-uri.ro"
PERIODS = {"1w": "1 săptămână", "4w": "1 lună", "1y": "1 an"}
PATH = re.compile(r"/etf/[\w%.-]+-\d+")
KEY = "swing_v2_etfs"


def request_timeout():
    # Keep time for the rest of the 120-minute dashboard job on GitHub.
    ci = os.getenv("GITHUB_ACTIONS") == "true"
    default = 300
    try:
        seconds = int(os.getenv("ETF_TIMEOUT_SECONDS", str(default)))
    except ValueError:
        seconds = default
    if seconds <= 0 or (ci and seconds > default):
        seconds = default
    return (30, seconds)


def fetch(path):
    response = requests.get(BASE + path, timeout=request_timeout())
    response.raise_for_status()
    return BeautifulSoup(response.content, "html.parser")


def ranking(page, period):
    if not (page.select_one("#filter-tip_retail[checked]") and
            page.select_one(f'#interval option[selected][value="{period}"]')):
        raise ValueError("Filtru sau perioadă incorectă")
    entries = []
    seen = set()
    for card in page.select("a.etf-item")[:10]:
        path = card.get("href", "")
        label = card.select_one(".etf-item__description__name")
        value = card.select_one(".etf-item__yield__no")
        if not label or not value or not PATH.fullmatch(path):
            raise ValueError("Fișă invalidă")
        match = re.fullmatch(r"\(\s*([A-Z0-9.-]+)\s*\)\s*(.+)", label.get_text(" ", strip=True))
        amount = value.get_text(strip=True).replace(",", ".")
        if not match or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?%", amount):
            raise ValueError("Simbol sau randament invalid")
        ticker, name = match.groups()
        if ticker in seen:
            raise ValueError("Simbol repetat")
        seen.add(ticker)
        entries.append(dict(ticker=ticker, name=name, path=path, change=float(amount[:-1])))
    if len(entries) != 10 or any(a["change"] < b["change"] for a, b in zip(entries, entries[1:])):
        raise ValueError("Clasament incomplet sau nesortat")
    return entries


def document_url(value):
    if not isinstance(value, str) or len(value) > 1500:
        return None
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.hostname and "." in url.hostname
                and not url.username and not url.password and not url.port
                and not re.search(r"[\s\\]", value)):
            return value
    except ValueError:
        pass
    return None


def public_details(page, ticker):
    """Keep the Tradeville fund sheet separate from executable listing quotes."""
    result = {}
    for link in page.select("a[href]"):
        key = {"Pagina oficială": "issuer_url", "KIID": "kid_url", "KID": "kid_url"}.get(
            link.get_text(strip=True))
        if key and document_url(link["href"]):
            result[key] = link["href"]
    fields = {p.get_text(strip=True): p.find_next_sibling("p").get_text(strip=True).replace(",", ".")
              for p in page.select(".etf-table__label") if p.find_next_sibling("p")}
    match = re.search(r"Simbol:\s*" + re.escape(ticker) +
                      r"\s*\|\s*Ultimul update:\s*(\d{2}/\d{2}/\d{4})", page.get_text(" ", strip=True))
    price = fields.get("PREȚ PIAȚĂ", "")
    if not match or not re.fullmatch(r"\d{1,10}(?:\.\d{1,8})?", price) or float(price) <= 0:
        return result
    try:
        day = datetime.strptime(match[1], "%d/%m/%Y").date()
    except ValueError:
        return result
    result.update(sheet_day=str(day), sheet_price=price)
    change = fields.get("VARIAȚIE ZILNICĂ", "")
    if re.fullmatch(r"[+-]?\d{1,6}(?:\.\d{1,6})?%", change):
        result["sheet_change"] = change
    return result


def metadata(page, ticker):
    trade = page.select_one("a.btn-trade[href]")
    if not trade or not trade["href"].startswith("https://app.tradeville.ro/s?"):
        raise ValueError("Simbol Tradeville absent")
    code = trade["href"].split("&")[0].removeprefix("https://app.tradeville.ro/s?").strip()
    fields = {dt.get_text(strip=True): dt.find_next_sibling("dd").get_text(strip=True)
              for dt in page.select("dt") if dt.find_next_sibling("dd")}
    currency = next((p.find_next_sibling("p").get_text(strip=True)
                     for p in page.select(".etf-table__label")
                     if "MONED" in p.get_text() and p.find_next_sibling("p")), "")
    suffix = {"DE": "DE", "IT": "MI", "FR": "PA", "NL": "AS", "ES": "MC",
              "UK": "L", "GB": "L", "US": "", "RO": "RO"}
    country, _, local = code.partition(".")
    if code == ticker and currency == "RON":
        country, local = "RO", ticker
    if local != ticker or country not in suffix or currency not in {"RON", "EUR", "USD"}:
        raise ValueError("Listare neconfirmată")
    if (country == "RO") != (currency == "RON"):
        raise ValueError("Monedă incompatibilă")
    symbol = ticker + ("." + suffix[country] if suffix[country] else "")
    isin = None
    for script in page.select('script[type="application/ld+json"]'):
        try:
            fund = json.loads(script.get_text(), strict=False)
        except ValueError:
            continue
        if not isinstance(fund, dict) or str(fund.get("tickerSymbol", "")).strip() != ticker:
            continue
        identifier = fund.get("identifier")
        if isinstance(identifier, dict) and identifier.get("propertyID") == "ISIN":
            value = str(identifier.get("value", "")).strip().upper()
            if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", value):
                isin = value
    return dict(symbol=symbol, currency=currency, isin=isin, tradeville_code=code,
                sector=fields.get("Sector:") or fields.get("Categorie:"),
                **public_details(page, ticker))


def merged(periods, today):
    items = {}
    for period in PERIODS:
        snapshot = periods.get(period, {})
        current = (not snapshot.get("failed") and
                   str(today - timedelta(days=4)) <= snapshot.get("day", "") <= str(today))
        for rank, row in enumerate(snapshot.get("entries", []), 1):
            item = items.setdefault(row["path"], dict(row, ranks={}, current=False))
            item["ranks"][period] = (rank, row["change"])
            item["current"] |= current
    return items


def _listing_currency(info):
    # Some German ETPs report USD fund currency but trade in EUR.
    if (not info["symbol"].endswith(".DE") or info["currency"] == "EUR"
            or (info.get("reference_currency") and not info.get("unconfirmed_currency"))):
        return
    info["reference_currency"] = info["currency"]
    info["unconfirmed_currency"] = True
    try:
        import yfinance as yf
        meta = yf.Ticker(info["symbol"]).get_history_metadata()
        if (meta.get("symbol") == info["symbol"] and meta.get("exchangeName") == "GER"
                and meta.get("currency") in ("USD", "EUR")):
            info["currency"] = meta["currency"]
            info.pop("unconfirmed_currency")
    except Exception:
        pass


def refresh(state, today, features, read=fetch, *, broker_features=None, fallback_features=None):
    old = state.get(KEY, {})
    timeout = request_timeout()
    print(f"[ETF] Timeout etf-uri.ro · conectare {timeout[0]}s, citire {timeout[1]}s", flush=True)

    def load(period):
        try:
            page = read("/tip_retail" + ("" if period == "1y" else "/interval_" + period))
            return dict(entries=ranking(page, period), day=str(today), failed=False)
        except (requests.RequestException, ValueError) as error:
            print(f"[ETF] {period} indisponibil ({error}).")
            return dict(old.get("periods", {}).get(period, {}), failed=True)

    def identify(pair):
        path, item = pair
        info = old.get("listings", {}).get(path, {})
        if info.get("symbol", "").split(".")[0] != item["ticker"]:
            info = {}
        if not item["current"] or (info.get("tradeville_code") and info.get("checked") == str(today)):
            return info
        try:
            fresh = dict(metadata(read(path), item["ticker"]), checked=str(today))
            if fresh.get("sheet_day", "") > str(today):
                for key in ("sheet_day", "sheet_price", "sheet_change"):
                    fresh.pop(key, None)
            return fresh
        except requests.RequestException as error:
            print(f"[ETF] {item['ticker']} · {error}")
            if str(today - timedelta(days=30)) <= info.get("checked", "") <= str(today):
                return dict(info, cached=True)
            return {}
        except ValueError as error:
            print(f"[ETF] {item['ticker']} · {error}")
            return {}

    with ThreadPoolExecutor(max_workers=3) as pool:
        periods = dict(zip(PERIODS, pool.map(load, PERIODS)))
        items = merged(periods, today)
        print(f"[ETF] {len(items)} instrumente distincte. Verificăm listările.")
        listings = dict(zip(items, pool.map(identify, items.items())))
    # Upgrade cached fund sheets too, including same-day snapshots from older versions.
    for path, info in listings.items():
        if info and items[path]["current"]:
            _listing_currency(info)
    rows = {}
    international = {info["symbol"]: info for path, info in listings.items()
                     if info and items[path]["current"] and not info.get("unconfirmed_currency") and not info["symbol"].endswith(".RO")}
    if broker_features and international:
        try:
            rows.update(broker_features(international))
        except Exception as error:
            print(f"[ETF] IBKR indisponibil ({type(error).__name__}). Continuăm cu Yahoo.")
    existing = {r["Ticker"]: r for r in state.get("watchlist", [])}
    for path, item in items.items():
        info = listings[path]
        symbol = info.get("symbol")
        if not symbol or not item["current"] or symbol in rows or info.get("unconfirmed_currency"):
            continue
        row = existing.get(symbol, {})
        if (row.get("History_Ticker") == symbol and row.get("Currency") == info["currency"]
                and row.get("Swing_V2") and row.get("Data_Refresh_Status") != "stale_cache"
                and str(today - timedelta(days=4)) <= row["Swing_V2"].get("session", "") <= str(today)):
            continue
        try:
            rows[symbol] = features(symbol)
        except Exception as error:
            print(f"[ETF] {symbol} · istoric indisponibil ({type(error).__name__})")
            rows[symbol] = {}
    # An alternative listing is only useful after the original ticker failed.
    missing = {s: info for s, info in international.items()
               if s in rows and not rows[s] and not info.get("unconfirmed_currency")}
    if fallback_features and missing:
        try:
            rows.update(fallback_features(missing))
        except Exception as error:
            print(f"[ETF] Istoric alternativ indisponibil ({type(error).__name__})")
    print(f"[ETF] {sum(bool(x) for x in listings.values())} listări confirmate, "
          f"{sum(bool(x) for x in rows.values())} istorice suplimentare valide.")
    state[KEY] = dict(periods=periods, listings=listings, features=rows)


def instruments(state, today, evaluate):
    data = state[KEY]
    items = merged(data["periods"], today)
    existing = {r["Ticker"]: r for r in state.get("watchlist", [])}
    for path, item in items.items():
        if not PATH.fullmatch(path):
            continue
        info = data["listings"].get(path, {})
        symbol = info.get("symbol")
        row = {}
        result = "Listare neconfirmată"
        if not item["current"]:
            result = "Doar arhivă"
        elif info.get("unconfirmed_currency"):
            result = "Monedă de tranzacționare neconfirmată"
        elif symbol:
            row = existing.get(symbol, {})
            if symbol in data["features"]:
                row = dict(Ticker=symbol, History_Ticker=symbol, Currency=info["currency"],
                           Swing_V2=data["features"][symbol])
            result = "Istoric insuficient sau invalid"
            if (row.get("Swing_V2") and row.get("History_Ticker") == symbol
                    and row.get("Currency") == info["currency"]):
                try:
                    result = evaluate(row)
                except (KeyError, TypeError, ValueError, ArithmeticError):
                    result = "Evaluare indisponibilă"
            else:
                row = {}
        yield item, info, BASE + path, row, result
