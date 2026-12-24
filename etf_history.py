"""Listing-specific, read-only history for the retail ETF simulation."""
import asyncio
import os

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


async def mcp_histories(listings):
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
                    contract = await resolve(session, info, allow_alternative=True)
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


def collect(listings, cached_mcp, cached_tws, evaluate, *, use_tws):
    results = {}
    for source, loader in [('IBKR MCP', cached_mcp), ('IBKR TWS', cached_tws)]:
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
            histories = (asyncio.run(mcp_histories(pending)) if source == 'IBKR MCP'
                         else tws_histories(pending))
        except (Exception, asyncio.CancelledError) as error:
            print(f'[ETF] {source} indisponibil ({type(error).__name__})')
            continue
        for symbol, history in histories.items():
            result = evaluate(symbol, history, source)
            if result:
                results[symbol] = result
    return results
