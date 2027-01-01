"""Listing-specific, read-only history for the retail ETF simulation."""
import asyncio
import os
import re
from datetime import datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

VENUES = {
    'DE': {'IBIS', 'IBIS2', 'XETRA'}, 'MI': {'BVME', 'BVME.ETF'},
    'PA': {'SBF'}, 'AS': {'AEB'}, 'L': {'LSE', 'LSEETF'}, 'MC': {'BM', 'BM.ETF'},
    'US': {'NYSE', 'ARCA', 'NASDAQ', 'AMEX', 'BATS'},
}


def matches(info, contract, *, by_isin=False):
    ticker, _, suffix = info['symbol'].partition('.')
    venue = contract.get('primary_exchange') or contract.get('exchange')
    currency = contract.get('currency')
    if venue not in VENUES.get(suffix or 'US', ()) or (currency and currency != info['currency']):
        return False
    if info.get('isin') and contract.get('isin') and info['isin'] != contract['isin']:
        return False
    return bool((info.get('isin') and (by_isin or info['isin'] == contract.get('isin')))
                or ticker in (contract.get('local_symbol'), contract.get('symbol')))


def validated(frame):
    """Keep a contiguous suffix, without joining sessions across rejected rows."""
    data = frame[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float).copy()
    o, h, l, c, v = (data[k] for k in data.columns)
    valid = (np.isfinite(data).all(axis=1) & (l > 0) & (c > 0) & (v >= 0)
             & (l <= o) & (o <= h))
    # A closing auction may be outside the regular range. Include only an
    # observed close within half a typical daily range of the reported bound.
    gap = (c - h).clip(lower=0) + (l - c).clip(lower=0)
    typical = (h - l).where(valid).shift().rolling(20, min_periods=5).median()
    valid &= (gap == 0) | (gap <= typical * 0.5)
    start = int(np.flatnonzero(~valid)[-1]) + 1 if not valid.all() else 0
    data['High'] = np.maximum(h, c)
    data['Low'] = np.minimum(l, c)
    return data.iloc[start:], int((gap.iloc[start:] > 0).sum())


# IBKR exchange -> Yahoo suffix, independently reported exchange code, display name.
EUROPE = {
    'BVME.ETF': ('MI', 'MIL', 'Milano'), 'BVME': ('MI', 'MIL', 'Milano'),
    'SBF': ('PA', 'PAR', 'Paris'), 'AEB': ('AS', 'AMS', 'Amsterdam'),
    'IBIS': ('DE', 'GER', 'Xetra'), 'IBIS2': ('DE', 'GER', 'Xetra'),
    'XETRA': ('DE', 'GER', 'Xetra'), 'EBS': ('SW', 'EBS', 'Zürich'),
    'BM': ('MC', 'MCE', 'Madrid'), 'BM.ETF': ('MC', 'MCE', 'Madrid'),
    'LSEETF': ('L', 'LSE', 'Londra'), 'LSE': ('L', 'LSE', 'Londra'),
    'GETTEX2': (None, None, 'gettex'),
}


def listing_currency(symbol, suffix, exchange):
    import yfinance as yf
    key = f'{symbol}.{suffix}'
    meta = yf.Ticker(key).get_history_metadata()
    if (meta.get('symbol') == key and meta.get('exchangeName') == exchange
            and meta.get('instrumentType') == 'ETF'):
        return meta.get('currency')
    return None


def alternate(info, contract, *, isin_search=False):
    """Only results of an exact ISIN search or an explicitly identical ISIN."""
    venue = contract.get('primary_exchange') or contract.get('exchange')
    symbol = contract.get('local_symbol') or contract.get('symbol')
    isin = info.get('isin')
    if (not isin or not symbol or venue not in EUROPE or '.' not in info['symbol']
            or info['symbol'].endswith('.RO') or venue in VENUES.get(info['symbol'].split('.')[-1], ())
            or (contract.get('isin') or (isin if isin_search else None)) != isin):
        return None
    suffix, exchange, city = EUROPE[venue]
    currency = contract.get('currency')
    if not currency and isin_search and suffix:
        try:
            currency = listing_currency(symbol, suffix, exchange)
        except Exception:
            return None
    if not currency or currency != info['currency']:
        return None
    return dict(symbol=symbol, venue=venue, city=city, currency=currency, isin=isin)


async def resolve(session, info, *, allow_alternative=False):
    """Prefer the requested venue. Only try alternatives from the ISIN response."""
    isin = info.get('isin')
    ticker = info['symbol'].split('.')[0]
    for query in (isin, ticker):
        if not query:
            continue
        payload = await session.call('search_contracts', {'query': query})
        results = [x for x in payload.get('results', [])
                   if x.get('underlying_contract_id')
                   and any(s.get('security_type') in ('STK', 'FUND') for s in x.get('sections', []))
                   and matches(info, x, by_isin=query == isin)]
        exact = [x for x in results if x.get('symbol') == ticker]
        candidates = exact or results
        if len(candidates) == 1:
            return candidates[0]
        if query == isin and payload.get('results'):
            if allow_alternative and not candidates:
                for other in payload['results']:
                    if not other.get('underlying_contract_id') or not any(
                        s.get('security_type') in ('STK', 'FUND') for s in other.get('sections', [])
                    ):
                        continue
                    listing = await asyncio.to_thread(alternate, info, other, isin_search=True)
                    if listing:
                        return dict(other, alternative=listing)
            return None
    return None


def complete_bars(payload):
    import ibkr_mcp
    columns = ("time", "open", "high", "low", "close", "volume")
    size = len(payload.get("close", []))
    if not size or any(len(payload.get(key, [])) != size for key in columns):
        return []
    start = 0
    for i in range(size):
        if (not ibkr_mcp._iso_timestamp(payload["time"][i])
                or any(not np.isfinite(ibkr_mcp._number(payload[key][i], float("nan")))
                       for key in columns[1:])
                or ibkr_mcp._number(payload["close"][i], 0) <= 0):
            start = i + 1
    return ibkr_mcp._normalise_price_history({key: payload[key][start:] for key in columns})


async def mcp_histories(listings, *, allow_alternative=True):
    import ibkr_mcp
    if not ibkr_mcp.runtime_enabled() or os.getenv('IBKR_MCP_MARKET_DATA_ENABLED', '1').lower() in (
        '0', 'false', 'no', 'off'
    ):
        return {}
    semaphore = asyncio.Semaphore(3)
    histories = {}
    async with ibkr_mcp.ReadOnlyMCPSession() as session:
        async def fetch(symbol, info):
            async with semaphore:
                try:
                    contract = await resolve(session, info, allow_alternative=allow_alternative)
                    if not contract:
                        print(f'[ETF] {symbol} · MCP fără listare verificată, încercăm celelalte surse')
                        return
                    types = {x['security_type'] for x in contract['sections'] if 'security_type' in x}
                    payload = await session.call('get_price_history', {
                        'contract_id': int(contract['underlying_contract_id']),
                        'security_type': 'STK' if 'STK' in types else 'FUND',
                        'period': 'ONE_YEAR', 'step': 'ONE_DAY', 'outside_rth': False,
                        'include_corporate_actions': True,
                    })
                    # The generic normaliser can fill absent OHLC from close.
                    # Keep only the complete suffix for this research module.
                    histories[symbol] = {'bars': complete_bars(payload), 'alternative': contract.get('alternative')}
                except Exception as error:
                    print(f'[ETF] {symbol} · MCP indisponibil ({type(error).__name__})')
        await asyncio.gather(*(fetch(k, v) for k, v in listings.items()))
    return histories


def tws_histories(listings):
    if os.getenv('GITHUB_ACTIONS') == 'true':
        return {}
    import ib_tws_sync as tws
    if not tws.HAS_IB_INSYNC:
        return {}
    tws._ensure_event_loop()
    ib = tws.IB()
    ib.RequestTimeout = 12
    for port in (7497, 4001, 7496):
        try:
            ib.connect('127.0.0.1', port, clientId=97, timeout=2, readonly=True)
            if ib.isConnected():
                break
        except Exception:
            continue
    if not ib.isConnected():
        return {}
    histories = {}
    try:
        for symbol, info in listings.items():
            try:
                query = tws.Stock(symbol.split('.')[0], 'SMART', info['currency'])
                if info.get('isin'):
                    query.symbol = ''
                    query.secIdType, query.secId = 'ISIN', info['isin']
                contracts = [(d, tws._serialize_contract_detail(d)) for d in ib.reqContractDetails(query)]
                details = [d for d, meta in contracts if matches(info, meta, by_isin=bool(info.get('isin')))]
                listing = None
                if not details:
                    for detail, meta in contracts:
                        listing = alternate(info, meta)
                        if listing:
                            details = [detail]
                            break
                if len(details) != 1:
                    continue
                bars = ib.reqHistoricalData(details[0].contract, endDateTime='', durationStr='1 Y',
                                            barSizeSetting='1 day', whatToShow='TRADES',
                                            useRTH=True, formatDate=1, keepUpToDate=False, timeout=12)
                histories[symbol] = {'bars': tws._serialize_historical_bars(bars), 'alternative': listing}
            except Exception as error:
                print(f'[ETF] {symbol} · TWS indisponibil ({type(error).__name__})')
    finally:
        ib.disconnect()
    return histories


def tradeville_bars(chart, today):
    """Read only complete, traded daily OHLCV observations, never a placeholder."""
    import tradeville_market_data as tv
    csv = chart.get("csv")
    if not csv and chart.get("bars"):
        frame = pd.DataFrame(chart["bars"])
        frame.columns = [str(c).lower() for c in frame.columns]
        csv = frame.rename(columns=dict(date="data", open="deschide", high="maxim",
                                         low="minim", close="last", volume="volum")).to_csv(index=False)
    frame = tv.parse_chart_payload({"data": csv}, now=today, min_observations=65, max_age_days=5)
    frame = frame[(frame.index.dayofweek < 5) & (frame.index.date <= today)
                  & (frame.Volume > 0) & np.isfinite(frame).all(axis=1)]
    if len(frame) < 65 or (today - frame.index[-1].date()).days > 4:
        return []
    return [dict(date=day.date().isoformat(), **{k.lower(): float(v) for k, v in row.items()})
            for day, row in frame.tail(300).iterrows()]


def _tradeville_session_closed(country, today):
    zone, close = (("America/New_York", time(16, 15)) if country == "US" else
                   ("Europe/Berlin", time(17, 45)))
    now = datetime.now(ZoneInfo(zone))
    return now.date() > today or (now.date() == today and now.time() >= close)


def tradeville_histories(listings, today, cache, *, live):
    """Use only the original Tradeville listing, including when served from R2."""
    import tradeville_bridge as bridge
    import tradeville_market_data as tv
    venues = {"DE": "DE", "IT": "MI", "FR": "PA", "NL": "AS", "ES": "MC",
              "GB": "L", "UK": "L", "US": ""}
    result, pending = {}, {}
    for symbol, info in listings.items():
        code = info.get("tradeville_code") or ""
        country, _, ticker = code.partition(".")
        if (country not in venues or not re.fullmatch(r"[A-Z0-9-]{1,16}", ticker)
                or symbol != (ticker + "." + venues[country]).rstrip(".")
                or not info.get("isin") or info.get("unconfirmed_currency")):
            continue
        identity = dict(code=code, isin=info["isin"], currency=info["currency"])
        old = cache.get(symbol, {})
        if old.get("identity") == identity and old.get("bars"):
            try:
                bars = tradeville_bars({"bars": old["bars"]}, today)
                if bars:
                    result[symbol] = {"bars": bars, "cached": True}
                    if (old.get("checked") == str(today) and
                            (old.get("after_close") or not _tradeville_session_closed(country, today))):
                        continue
            except (tv.TradevilleDataError, TypeError, ValueError, KeyError):
                pass
        pending[code] = (symbol, identity)
    if (not pending or not live or os.getenv("GITHUB_ACTIONS") == "true"
            or os.getenv("TRADEVILLE_WS_SYNC_ENABLED", "true").lower() != "true"):
        return result
    try:
        payload = bridge._read_attempt(50, bridge.DEFAULT_HOST, bridge.DEFAULT_PORT,
                                       etf_symbols=list(pending))
        if not isinstance(payload, dict) or payload.get("schema") != "market-scanner.tradeville.etf.v1":
            print("[ETF] Reîncarcă extensia Tradeville 1.6.0 și fila portalului.")
            return result
        for chart in payload.get("charts", []):
            match = pending.pop(chart.get("symbol"), None) if isinstance(chart, dict) else None
            if not match:
                continue
            symbol, identity = match
            try:
                bars = tradeville_bars(chart, today)
            except (tv.TradevilleDataError, TypeError, ValueError, KeyError):
                bars = []
            if not bars:
                print(f"[ETF] {symbol} · Tradeville fără istoric valid")
                continue
            if symbol in result and result[symbol]["bars"][-1]["date"] > bars[-1]["date"]:
                continue
            if symbol in result:
                from history_guard import merge_bars
                bars = merge_bars(result[symbol]["bars"], bars, 300)
            result[symbol] = {"bars": bars}
            after_close = _tradeville_session_closed(identity["code"].split(".")[0], today)
            closed = bars if after_close else [b for b in bars if b["date"] < str(today)]
            if len(closed) >= 65:
                cache[symbol] = dict(identity=identity, checked=str(today), after_close=after_close, bars=closed)
    except (OSError, TimeoutError, bridge.SnapshotError) as exc:
        print(f"[ETF] Tradeville indisponibil ({type(exc).__name__}). Continuăm cu celelalte surse.")
    return result


def collect(listings, cached_mcp, cached_tws, evaluate, *, use_tws, tradeville=None):
    results = {}
    sources = [('IBKR MCP', cached_mcp), ('IBKR TWS', cached_tws)]
    if tradeville is not None:
        sources = sources[:1]
    for source, loader in sources:
        pending = {}
        for symbol, info in listings.items():
            if symbol in results:
                continue
            try:
                cached = loader(symbol)
            except (OSError, ValueError, TypeError, KeyError):
                cached = None
            if cached and matches(info, cached.get('contract') or {}):
                result = evaluate(symbol, cached, source)
                if result:
                    results[symbol] = result
                    continue
            pending[symbol] = info
        if not pending or (source == 'IBKR TWS' and not use_tws):
            continue
        try:
            histories = (asyncio.run(mcp_histories(pending, allow_alternative=tradeville is None)) if source == 'IBKR MCP'
                         else tws_histories(pending))
        except (Exception, asyncio.CancelledError) as error:
            print(f'[ETF] {source} indisponibil ({type(error).__name__})')
            continue
        for symbol, history in histories.items():
            result = evaluate(symbol, history, source)
            if result:
                results[symbol] = result
    if tradeville is not None:
        pending = {k: v for k, v in listings.items() if k not in results}
        if pending:
            for symbol, history in tradeville(pending).items():
                source = "Tradeville WebSocket" + (" (cache)" if history.get("cached") else "")
                result = evaluate(symbol, history, source)
                if result:
                    results[symbol] = result
                    print(f"[ETF] {symbol} · {source} · {len(history['bars'])} ședințe")
    return results
