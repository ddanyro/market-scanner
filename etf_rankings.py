"""Retail ETF discovery for Swing V2 only. Never edit the user's watchlist."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from html import escape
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
    return dict(symbol=symbol, currency=currency, sector=fields.get("Sector:") or fields.get("Categorie:"))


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


def refresh(state, today, features, read=fetch):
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
        if not item["current"] or (str(today - timedelta(days=30)) <= info.get("checked", "") <= str(today)):
            return info
        try:
            return dict(metadata(read(path), item["ticker"]), checked=str(today))
        except (requests.RequestException, ValueError) as error:
            print(f"[ETF] {item['ticker']} · {error}")
            return {}

    with ThreadPoolExecutor(max_workers=3) as pool:
        periods = dict(zip(PERIODS, pool.map(load, PERIODS)))
        items = merged(periods, today)
        print(f"[ETF] {len(items)} instrumente distincte. Verificăm listările.")
        listings = dict(zip(items, pool.map(identify, items.items())))
    rows = {}
    existing = {r["Ticker"]: r for r in state.get("watchlist", [])}
    for path, item in items.items():
        info = listings[path]
        symbol = info.get("symbol")
        if not symbol or not item["current"] or symbol in rows:
            continue
        row = existing.get(symbol, {})
        if (row.get("History_Ticker") == symbol and row.get("Currency") == info["currency"]
                and row.get("Swing_V2") and row.get("Data_Refresh_Status") != "stale_cache"):
            continue
        try:
            rows[symbol] = features(symbol)
        except Exception as error:
            print(f"[ETF] {symbol} · istoric indisponibil ({type(error).__name__})")
            rows[symbol] = {}
    print(f"[ETF] {sum(bool(x) for x in listings.values())} listări confirmate, "
          f"{sum(bool(x) for x in rows.values())} istorice suplimentare valide.")
    state[KEY] = dict(periods=periods, listings=listings, features=rows)


def render(state, today, evaluate):
    data = state.get(KEY)
    if not data:
        return ""
    periods = data["periods"]
    items = merged(periods, today)
    existing = {r["Ticker"]: r for r in state.get("watchlist", [])}
    headers = []
    for key, label in PERIODS.items():
        period = periods.get(key, {})
        day = period.get("day", "")
        status = "indisponibil" if not day else day
        if day and (period.get("failed") or not str(today - timedelta(days=4)) <= day <= str(today)):
            status += " · arhivă"
        headers.append(f'<th>{label}<br><small>{escape(status)}</small></th>')

    lines = []
    for path, item in items.items():
        if not PATH.fullmatch(path):
            continue
        info = data["listings"].get(path, {})
        symbol = info.get("symbol")
        result = "Listare neconfirmată"
        if not item["current"]:
            result = "Doar arhivă"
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
        cells = []
        for key in PERIODS:
            rank = item["ranks"].get(key)
            cells.append(f"<td>#{rank[0]} · {rank[1]:+.2f}%</td>" if rank else "<td>—</td>")
        lines.append(f'<tr><td><a href="{BASE}{escape(path)}" target="_blank" rel="noopener noreferrer">'
                     f'{escape(symbol or item["ticker"])}</a><br>{escape(item["name"])}</td>'
                     f'<td>{escape(info.get("sector") or "—")}</td>{"".join(cells)}'
                     f'<td>{escape(result)}</td></tr>')
    return f"""<details class="v2-fold v2-etfs"><summary>ETF-uri retail · Top 10 pe perioadă · {len(lines)} instrumente distincte</summary>
    <p>Clasament separat de pe etf-uri.ro, inclusiv ETP-uri. Liniuța indică absența din topul perioadei.
    Pentru BVB folosim contextul local, iar pentru celelalte listări folosim piața SUA ca reper.
    Afișăm primul scenariu Swing V2 în simulare. Filtrele acțiunilor nu se aplică aici.</p>
    <div class="v2-scroll"><table><thead><tr><th>Instrument</th><th>Sector</th>
    {''.join(headers)}<th>Simulare Swing V2</th></tr></thead><tbody>{''.join(lines)}</tbody></table></div></details>"""
