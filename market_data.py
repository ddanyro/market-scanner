# -*- coding: utf-8 -*-
import math
import requests
import pandas as pd
import time
import yfinance as yf
from bs4 import BeautifulSoup

# Global Cache for Finviz Data
_finviz_cache = {}
_FINVIZ_COOLDOWN = 15 * 60
_finviz_forbidden = 0
_finviz_pause_until = 0.0
_finviz_denied_at = {}

def get_finviz_data(ticker):
    """Preia datele fundamentale de pe Finviz (Target, ATR, Volatility) cu caching."""
    global _finviz_forbidden, _finviz_pause_until
    now = time.monotonic()
    cached = _finviz_cache.get(ticker)
    if cached is not None and (
        cached.get('Status') != 'http_403'
        or now - _finviz_denied_at.get(ticker, 0) < _FINVIZ_COOLDOWN
    ):
        return cached

    data = {'Target': None, 'ATR': None, 'VolW': None, 'VolM': None}
    if now < _finviz_pause_until:
        return dict(data, Status='paused_403')
    if _finviz_pause_until:
        print("  Finviz: reverificăm accesul după 15 minute.")
        _finviz_pause_until = 0.0
    try:
        # Elimină sufixe pentru tickere europene (de ex: .DE)
        clean_ticker = ticker.split('.')[0]
        
        url = f"https://finviz.com/stock?t={clean_ticker}"
        headers = {
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'
        }
        
        response = requests.get(url, headers=headers, timeout=10)
        if response.status_code == 403:
            _finviz_denied_at[ticker] = time.monotonic()
            _finviz_forbidden += 1
            if _finviz_forbidden >= 5:
                _finviz_pause_until = time.monotonic() + _FINVIZ_COOLDOWN
                print("  Finviz: acces refuzat repetat. Pauză 15 minute pentru paginile acțiunilor.")
        else:
            _finviz_forbidden = 0
            _finviz_denied_at.pop(ticker, None)
        if response.status_code != 200:
            data['Status'] = f'http_{response.status_code}'
            print(f"  ⚠ Finviz {ticker}: HTTP {response.status_code}; date indisponibile, nu valori zero.")
            _finviz_cache[ticker] = data # Cache empty data on failure
            return data
            
        soup = BeautifulSoup(response.text, 'html.parser')
        
        # Găsim tabelul cu datele fundamentale
        rows = soup.find_all('tr', class_='table-dark-row')
        
        for row in rows:
            cells = row.find_all('td')
            for i, cell in enumerate(cells):
                txt = cell.get_text()
                if i + 1 >= len(cells): continue
                
                val_txt = cells[i+1].get_text().strip()
                
                if txt.strip() in ('P/E', 'Forward P/E', 'PEG'):
                    try:
                        number = float(val_txt.replace(',', ''))
                        if math.isfinite(number) and number > 0:
                            data[txt.strip()] = number
                    except ValueError:
                        pass
                elif 'Target Price' in txt:
                    try:
                        if val_txt and val_txt != '-':
                            data['Target'] = float(val_txt.replace('$', '').replace(',', ''))
                    except: pass
                elif 'ATR' in txt: # ATR defaults to ATR 14 in finviz
                     try:
                        if val_txt and val_txt != '-':
                             data['ATR'] = float(val_txt)
                     except: pass
                elif 'Volatility' in txt:
                     # Format: "1.50% 2.05%" (Week Month)
                     try:
                         parts = val_txt.split()
                         if len(parts) >= 2:
                             data['VolW'] = float(parts[0].replace('%', ''))
                             data['VolM'] = float(parts[1].replace('%', ''))
                     except: pass
        
        # Extract Company Name from Title (Format: "TICKER - Company Name Stock Price...")
        try:
            page_title = soup.title.string
            if page_title and '-' in page_title:
                # Split by first hyphen
                parts = page_title.split('-', 1)
                if len(parts) > 1:
                    # Take the part after hyphen, remove "Stock Price..."
                    company_part = parts[1].strip()
                    # Finviz title usually: "AAPL - Apple Inc. Stock Price..."
                    # We want "Apple Inc."
                    # Let's split by "Stock Price" or quote or just take the first meaningful chunk
                    # Simple heuristic: take everything until "Stock" or "Quote"
                    for stopper in ["Stock Price", "Quote", "|"]:
                        if stopper in company_part:
                            company_part = company_part.split(stopper)[0].strip()
                    
                    if company_part:
                         data['Company'] = company_part
        except Exception as e:
            # print(f"  [Debug] Helper Title parse error: {e}")
            pass
        
        data['Status'] = 'ok' if any(data.get(key) is not None for key in ('Target', 'ATR', 'VolW', 'VolM')) else 'missing_metrics'
        if data['Status'] == 'missing_metrics':
            print(f"  ⚠ Finviz {ticker}: pagina nu conține indicatori recunoscuți; verifică structura sau accesul.")
        _finviz_cache[ticker] = data
        return data
    except Exception as e:
        _finviz_forbidden = 0
        data['Status'] = 'request_error'
        print(f"  ⚠ Eroare Finviz pentru {ticker}: {str(e)[:50]}")
        return data

def get_scalar(series_val, default=0.0):
    """Helper pentru extragerea valorilor scalare."""
    try:
        if hasattr(series_val, 'item'):
            return series_val.item()
        return float(series_val)
    except:
        return default

def get_exchange_rates(previous_rates=None):
    """Use the latest valid close per FX pair to convert to EUR."""
    rates = {'EUR': 1.0, 'USD': 0.95, 'RON': 0.20, 'GBP': 1.15}
    pairs = {'RON': 'EURRON=X', 'USD': 'EURUSD=X', 'GBP': 'EURGBP=X'}
    try:
        data = yf.download(
            ' '.join(pairs.values()), period='5d', auto_adjust=True, progress=False
        )
        closes = data['Close'] if isinstance(data.columns, pd.MultiIndex) else data
    except Exception as e:
        print(f"Eroare la descărcarea cursurilor valutare: {e}.")
        closes = pd.DataFrame()

    closes = closes.sort_index()
    previous_rates = previous_rates or {}
    for currency, ticker in pairs.items():
        if ticker in closes:
            values = pd.to_numeric(closes[ticker], errors='coerce')
            valid = values[values.gt(0) & values.lt(math.inf)]
            if not valid.empty:
                rate = 1.0 / float(valid.iloc[-1])
                if math.isfinite(rate):
                    rates[currency] = rate
                    continue

        saved = get_scalar(previous_rates.get(currency))
        if math.isfinite(saved) and saved > 0:
            rates[currency] = saved
            print(f"  ⚠ {currency}: curs salvat ({saved:.4f} EUR) folosit în lipsa datelor Yahoo.")
        else:
            print(f"  ⚠ {currency}: curs de rezervă ({rates[currency]:.4f} EUR) folosit în lipsa datelor Yahoo.")
    print("Cursuri: " + ", ".join(f"1 {currency}={rates[currency]:.4f} EUR" for currency in pairs))
    return rates

def get_cached_watchlist_ticker(state, ticker):
    """Returnează datele cached pentru un ticker din watchlist, dacă există."""
    for item in state.get('watchlist', []):
        if item.get('Ticker') == ticker:
            return item
    return None

def is_fresh(ticker_data, ttl_hours=5):
    """Verifică dacă datele ticker-ului sunt fresh (mai noi de TTL)."""
    cached_at = ticker_data.get('_cached_at')
    if not cached_at:
        return False
    age_hours = (time.time() - cached_at) / 3600
    return age_hours < ttl_hours
