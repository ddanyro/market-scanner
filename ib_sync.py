import warnings
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    import urllib3
    import requests

import requests
import xml.etree.ElementTree as ET
import pandas as pd
import os
import time
from datetime import datetime
from portfolio_identity import position_key, ownership, same_owner

PORTFOLIO_FILE = 'portfolio.csv'
CONFIG_FILE = 'ibkr_config.txt'
EMPTY_PORTFOLIO_COLUMNS = [
    'Position_ID', 'Symbol', 'Shares', 'Investment', 'Current_Value',
    'Profit', 'Current_Price', 'Currency', 'Trail_Pct', 'Trail_Stop_IBKR',
    'Trail_Stop', 'Entry_Date', 'Target', 'Description', 'Broker',
    'Account', 'Account_ID', 'Raw_Symbol', 'Market', 'Exchange',
    'Snapshot_Timestamp', 'Source', 'Buy_Price', 'Profit_Pct',
]


def _remote_position_writes_are_allowed():
    """Returnează True numai când rescrierea cloud a fost cerută explicit.

    Un raport Flex poate fi întârziat sau poate omite poziții. În GitHub
    Actions el este util pentru solduri și istoric, dar nu este o confirmare
    suficientă că o poziție a fost închisă. Pozițiile urmărite rămân astfel
    autoritatea snapshotului TWS publicat local.
    """
    value = os.environ.get('IBKR_ALLOW_REMOTE_POSITION_WRITES', '')
    return value.strip().lower() in {'1', 'true', 'yes', 'on'}


def _persist_portfolio_positions(frame, path=PORTFOLIO_FILE):
    """Persistă pozițiile fără ca un snapshot cloud incomplet să șteargă date.

    Returnează ``True`` când fișierul a fost scris și ``False`` când în
    GitHub Actions a fost păstrat snapshotul local urmărit de Git.
    """
    is_github = os.environ.get('GITHUB_ACTIONS') == 'true'
    if (
        is_github
        and os.path.exists(path)
        and not _remote_position_writes_are_allowed()
    ):
        print(
            "  -> Pozițiile IBKR urmărite sunt păstrate: Flex/cloud "
            "actualizează soldurile, dar nu poate șterge poziții."
        )
        return False
    # DataFrame([]).to_csv() writes only a newline. An empty but valid
    # portfolio must remain a parseable CSV after all positions are sold.
    if frame.empty and len(frame.columns) == 0:
        frame = pd.DataFrame(columns=EMPTY_PORTFOLIO_COLUMNS)
    frame.to_csv(path, index=False)
    return True


def _can_use_local_tws_snapshot(path='tws_positions.csv', max_age=300):
    """Snapshoturile TWS locale nu sunt surse valide în GitHub Actions.

    Checkout-ul Git resetează mtime-ul, deci un CSV vechi ar părea proaspăt în
    cloud și ar putea reintroduce poziții deja închise.
    """
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        return False
    if not os.path.exists(path):
        return False
    return (time.time() - os.path.getmtime(path)) < max_age

def load_config():
    """Citește Token-ul și Query ID-ul din fișierul de configurare."""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                lines = [line.strip() for line in f if line.strip() and not line.startswith('#')]
                if len(lines) >= 2:
                    return lines[0], lines[1]
        except: pass
    return None, None

def sync_ibkr(allow_flex=True):
    """
    Sincronizează portofoliul folosind IBKR Flex Web Service (Metodă Cloud/API).
    Nu necesită TWS deschis.
    """
    print("=== Sincronizare IBKR... ===")
    
    positions = []
    # Strategie:
    # 1. Verificăm dacă avem date recente din TWS (tws_positions.csv).
    # 2. Dacă da, le folosim (PRIMARY).
    # 3. Dacă nu, apelăm Flex Service (BACKUP).
    
    TWS_FILE_POS = 'tws_positions.csv'
    use_tws_primary = False
    tws_symbols = set()  # Track symbols from TWS for cleanup
    
    if os.path.exists(TWS_FILE_POS):
        # Verificăm vechimea
        mtime = os.path.getmtime(TWS_FILE_POS)
        age = time.time() - mtime
        if _can_use_local_tws_snapshot(TWS_FILE_POS):
            print(f"  -> Snapshot local IBKR recent ({int(age)}s). Folosim ca Sursă PRIMARĂ.")
            use_tws_primary = True
        elif os.environ.get('GITHUB_ACTIONS') == 'true':
            print(
                "  -> GitHub Actions ignoră snapshotul TWS local; "
                "folosim Flex/cache-ul cloud."
            )
        else:
            print(f"  -> Fișier TWS vechi ({int(age)}s). Încercăm Flex (Backup).")
    
    if use_tws_primary:
        try:
             tdf = pd.read_csv(TWS_FILE_POS, dtype={'Account_ID': str, 'Account': str})
             for _, r in tdf.iterrows():
                  sym = str(r['Symbol'])
                  tws_symbols.add(sym)  # Track TWS symbols
                  shares = float(r['Shares'])
                  buy_price = float(r['Buy_Price'])
                  current_price = float(r.get('Current_Price', buy_price))
                  if current_price <= 0:
                      current_price = buy_price
                  invest = shares * buy_price
                  current_value = shares * current_price
                  positions.append({
                      **ownership(dict(r, Broker='IBKR')),
                      'Symbol': sym,
                      'Shares': shares,
                      'Buy_Price': buy_price, 
                      'Current_Price': current_price, 
                      'Current_Value': current_value,
                      'Profit': current_value - invest,
                      'Profit_Pct': ((current_price - buy_price) / buy_price * 100) if buy_price > 0 else 0,
                      'Investment': invest,
                      'Trail_Pct': 0,
                      'Trail_Stop_IBKR': 0,
                      'Currency': str(r.get('Currency', 'USD')),
                      'Contract_ID': r.get('Contract_ID'),
                      'Asset_Class': str(r.get('Asset_Class', '')),
                      'Market_Value_IBKR': float(r.get('Market_Value_IBKR', 0) or 0),
                      'Daily_PnL_IBKR': float(r.get('Daily_PnL_IBKR', 0) or 0),
                      'Unrealized_PnL_IBKR': float(r.get('Unrealized_PnL_IBKR', 0) or 0),
                  })
             print(f"  -> Încărcate {len(positions)} poziții din snapshotul local IBKR.")
        except Exception as ex:
             print(f"Eroare citire TWS Backup: {ex}. Revert to Flex.")
             use_tws_primary = False
             positions = []

    # Even if using TWS, we might want Flex for Entry Dates (Enrichment)
    # But we won't add Flex positions to the main list if TWS is primary
    need_flex_pos = bool(allow_flex)
    need_flex_stats = bool(allow_flex)
    
    flex_enrichment_map = {} # Store metadata (dates) from Flex
    orders_map = {}

    
    if need_flex_pos or need_flex_stats:
        print(f"  -> Executare Flex Service... (Pos: {need_flex_pos}, Stats: {need_flex_stats})")
        # Flex Logic Here (Indentat sau lăsat în flow)
        # Încercăm din Env Vars (pentru GitHub Actions) sau Config File (Local)
        token = os.environ.get('IBKR_TOKEN')
        query_id = os.environ.get('IBKR_QUERY_ID')
        
        if not token or not query_id:
            token, query_id = load_config()
        
        if not token or not query_id:
            print(f"⚠️ Lipsă configurație Flex. (Backup indisponibil)")
            # Dacă TWS a eșuat și Flex nu e configurat, nu avem date.
        else:
            # --- FLEX DOWNLOAD LOGIC ---
            print(f"Solicitare raport Flex (Query ID: {query_id})...")
            
            # (Păstrăm logica de download, dar doar dacă use_tws_primary e False)
            # Acesta e un bloc mare de cod.
            # Pentru a nu duplicat mult cod în replace, voi insera un return sau wrap.
            
            # Logică Flex existentă (rescrisă pentru replace curat)
            # URL 1: Init Request
            base_req_url = "https://ndcdyn.interactivebrokers.com/Universal/servlet/FlexStatementService.SendRequest"
            req_url = f"{base_req_url}?t={token}&q={query_id}&v=3"
            
            xml_root = None
            try:
                headers = {'User-Agent': 'Java/1.8.0_202'}
                r = requests.get(req_url, headers=headers, timeout=15)
                try:
                    xml_root = ET.fromstring(r.content)
                except ET.ParseError:
                    print(f"Eroare parse XML Flex Init: {r.text[:100]}")
                    xml_root = None
                
                if xml_root is not None:
                    status = xml_root.find('Status')
                    if status is not None and status.text == 'Success':
                        ref_code = xml_root.find('ReferenceCode').text
                        base_dl_url = xml_root.find('Url').text
                        print(f"Raport generat. Ref: {ref_code}. Așteptăm...")
                        time.sleep(5)
                        
                        dl_url = f"{base_dl_url}?q={ref_code}&t={token}&v=3"
                        
                        max_retries = 20
                        retry_delay = 5
                        root_dl = None

                        for attempt in range(max_retries):
                            try:
                                r = requests.get(dl_url, headers=headers, timeout=30)
                                try:
                                    root_dl = ET.fromstring(r.content)
                                except ET.ParseError:
                                    print("Eroare parse XML raport (retry)...")
                                    time.sleep(retry_delay)
                                    continue
                                
                                if root_dl.tag == 'FlexQueryResponse':
                                    print(f"Raport descărcat cu succes (FlexQueryResponse received).")
                                    break
                                    
                                status_attr = root_dl.get('status') 
                                err_code_elem = root_dl.find('ErrorCode')
                                
                                if status_attr == 'Success':
                                    print(f"Raport descărcat cu succes (Attempt {attempt+1}).")
                                    break
                                
                                err_code = err_code_elem.text if err_code_elem is not None else ""
                                err_msg_elem = root_dl.find('ErrorMessage')
                                err_msg = err_msg_elem.text if err_msg_elem is not None else "Unknown"
                                
                                if err_code in ['1003', '1018', '1019', '1022']:
                                    print(f"  ... Raport în procesare ({err_msg} - {err_code}). Așteptăm {retry_delay}s...")
                                    time.sleep(retry_delay)
                                    retry_delay = min(retry_delay + 2, 20) # Backoff
                                else:
                                    print(f"Eroare descărcare IBKR: {err_msg} (Code: {err_code})")
                                    root_dl = None # Indicate failure
                                    break
                                    
                            except Exception as e:
                                print(f"Eroare request download: {e}. Retry...")
                                time.sleep(retry_delay)
                        
                        if root_dl is None or (root_dl.get('status') != 'Success' and root_dl.tag != 'FlexQueryResponse'):
                            print("Timeout așteptare raport IBKR.")
                        else:
                            # Persistăm numai valorile NAV/cash furnizate explicit
                            # de Flex. Dacă secțiunile lipsesc din query, nu
                            # reconstruim și nu inventăm solduri din poziții.
                            try:
                                import ibkr_flex_history
                                flex_account = (
                                    ibkr_flex_history.persist_flex_account_snapshot(
                                        root_dl
                                    )
                                )
                                if flex_account:
                                    print(
                                        "  -> Istoric NAV/cash IBKR actualizat "
                                        "din Flex."
                                    )
                                else:
                                    print(
                                        "  -> Flex nu include încă NAV/cash; "
                                        "adaugă Change in NAV, Cash Report și "
                                        "NAV Summary In Base în query."
                                    )
                            except Exception as flex_history_error:
                                print(
                                    "  -> Istoricul Flex NAV/cash nu a putut "
                                    f"fi salvat: {flex_history_error}"
                                )

                            # Parse Active Orders (pentru Trail Stop)
                            for order in root_dl.iter('Order'):
                                try:
                                    sym = order.get('symbol')
                                    if not sym: continue
                                    if ' ' in sym: sym = sym.replace(' ', '.')
                                    
                                    order_type = order.get('orderType', '').upper()
                                    if 'TRAIL' in order_type:
                                        trail_pct = float(order.get('trailingPercent', 0))
                                        stop_price = float(order.get('stopPrice', 0))
                                        
                                        if trail_pct > 0:
                                            orders_map[sym] = {'trail_pct': trail_pct, 'trail_stop': stop_price}
                                            print(f"  → Găsit Ordin TRAIL pentru {sym}: {trail_pct}% (Stop: {stop_price})")
                                except Exception as e:
                                    pass # print(f"Err parse order: {e}") 

                            # Parse Open Positions
                            for pos in root_dl.iter('OpenPosition'):
                                if not need_flex_pos: break
                                sym = pos.get('symbol')
                                if not sym: continue
                                
                                try:
                                    qty = float(pos.get('position', 0))
                                    if qty == 0: continue
                                    
                                    avg_cost = float(pos.get('costBasisPrice', 0))
                                    if avg_cost == 0: avg_cost = float(pos.get('avgPrice', 0))
                                    
                                    mkt_price = float(pos.get('markPrice', 0))
                                    if mkt_price == 0: mkt_price = float(pos.get('closePrice', 0))
                                    
                                    mkt_val = float(pos.get('marketValue', 0))
                                    unreal_pnl = float(pos.get('unrealizedPNL', 0))
                                    
                                    invest = qty * avg_cost
                                    
                                    trail_data = orders_map.get(sym, {})
                                    
                                    # Try to get Entry Date (if available in Flex Query config)
                                    # Common fields: 'openDateTime', 'tradeDate', 'origTradeDate'
                                    entry_date = pos.get('openDateTime', '')
                                    if not entry_date: entry_date = pos.get('tradeDate', '')
                                    if not entry_date: entry_date = pos.get('origTradeDate', '')
                                    
                                    # Format conversion: usually YYYYMMDD or YYYYMMDD;HHMMSS
                                    # We need YYYY-MM-DD
                                    if entry_date:
                                        try:
                                            # Clean up if it has time
                                            if ';' in entry_date: entry_date = entry_date.split(';')[0]
                                            elif ',' in entry_date: entry_date = entry_date.split(',')[0]
                                            
                                            # Parse YYYYMMDD
                                            if len(entry_date) == 8 and entry_date.isdigit():
                                                d = datetime.strptime(entry_date, "%Y%m%d")
                                                entry_date = d.strftime("%Y-%m-%d")
                                        except:
                                            pass # Keep raw if parse fails, or ignore
                                    
                                    # FALLBACK: If still no Entry_Date from Flex, use current date
                                    # (Flex doesn't always provide openDateTime for recent positions)
                                    if not entry_date:
                                        entry_date = datetime.now().strftime("%Y-%m-%d")
                                    
                                    item = {
                                        'Broker': 'IBKR',
                                        'Account_ID': str(pos.get('accountId', '')),
                                        'Symbol': sym,
                                        'Contract_ID': pos.get('conid') or pos.get('conId'),
                                        'Shares': qty,
                                        'Buy_Price': avg_cost, 
                                        'Current_Price': mkt_price,
                                        'Current_Value': mkt_val,
                                        'Profit': unreal_pnl,
                                        'Profit_Pct': 0, # Recalculated later
                                        'Investment': invest,
                                        'Trail_Pct': trail_data.get('trail_pct', 0),
                                        'Trail_Stop_IBKR': trail_data.get('trail_stop', 0),
                                        'Currency': str(pos.get('currency', 'USD')),
                                        'Entry_Date': entry_date
                                    }
                                    
                                    # Always cache metadata for enrichment
                                    flex_enrichment_map[sym] = entry_date
                                    
                                    if not use_tws_primary:
                                        positions.append(item)
                                except ValueError:
                                    pass
                            

                            
                            # === Parse Performance Stats (MTD/YTD) ===
                            ib_stats = {}
                            
                            # Tag corect detectat: MTDYTDPerformanceSummary -> Children: MTDYTDPerformanceSummaryUnderlying
                            # Trebuie să sumăm tot pentru că vine defalcat per simbol
                            total_mtd = 0.0
                            total_ytd = 0.0
                            found_stats = False
                            
                            for summary in root_dl.iter('MTDYTDPerformanceSummary'):
                                for child in summary:
                                    try:
                                        # Flex include un rând de TOTAL care are simbolul gol
                                        # Trebuie să luăm doar acel rând, altfel dublăm suma (sumând și componentele)
                                        sym = child.get('symbol', '')
                                        
                                        if not sym:
                                            # Acesta este rândul de TOTAL
                                            mtd = float(child.get('mtmMTD', 0))
                                            ytd = float(child.get('mtmYTD', 0))
                                            
                                            total_mtd = mtd
                                            total_ytd = ytd
                                            found_stats = True
                                            print(f"  -> Found TOTAL Row: MTD={mtd}, YTD={ytd}")
                                    except: pass
                            
                            if found_stats:
                                ib_stats = {
                                    'mtd_val': total_mtd,
                                    'ytd_val': total_ytd,
                                    'updated': datetime.now().strftime('%Y-%m-%d %H:%M')
                                }
                                print(f"  -> Statistici Extrase (Sum): MTD={total_mtd:,.2f}, YTD={total_ytd:,.2f}")
                                
                                import json
                                with open('ib_stats.json', 'w') as f:
                                    json.dump(ib_stats, f)
                                    
                    else:
                        err = xml_root.find('ErrorMessage')
                        code = xml_root.find('ErrorCode')
                        msg = err.text if err is not None else "Unknown Error"
                        err_code = code.text if code is not None else "?"
                        print(f"Eroare IBKR Flex: {msg} (Code: {err_code})")
            except Exception as e:
                print(f"Eroare conexiune API: {e}")
    elif use_tws_primary:
        print("  -> Flex omis: pozițiile IBKR au fost sincronizate.")

    # === Enrich TWS Positions with Flex Metadata (Entry Dates & Trail Stops) ===
    if use_tws_primary:
        if flex_enrichment_map:
            print(f"  -> Enriching {len(positions)} TWS positions with Dates from Flex...")
            count_enriched = 0
            for p in positions:
                sym = p['Symbol']
                if sym in flex_enrichment_map:
                    p['Entry_Date'] = flex_enrichment_map[sym]
                    count_enriched += 1
            print(f"  -> Enriched {count_enriched} positions with Entry Date.")
            
        if orders_map:
            print(f"  -> Enriching TWS positions with Trail Stops from Flex...")
            for p in positions:
                sym = p['Symbol']
                if sym in orders_map:
                    p['Trail_Pct'] = orders_map[sym].get('trail_pct', 0)
                    p['Trail_Stop_IBKR'] = orders_map[sym].get('trail_stop', 0)

    preserve_ibkr = (allow_flex and not use_tws_primary and not positions
                     and os.path.exists(PORTFOLIO_FILE)
                     and os.environ.get("GITHUB_ACTIONS") != "true")
    # === Integrare snapshot WebSocket Tradeville ===
    MANUAL_FILE = 'tradeville_portfolio.csv'
    if os.path.exists(MANUAL_FILE):
         print(f"Adăugare poziții Tradeville WebSocket din {MANUAL_FILE}...")
         try:
             man_df = pd.read_csv(MANUAL_FILE, dtype={'Account_ID': str, 'Account': str})
             for _, row in man_df.iterrows():
                 sym = str(row.get('Symbol', '')).strip()
                 if not sym or sym.lower() == 'nan': continue
                 
                 try:
                     qty = float(row.get('Shares', 0))
                     bp = float(row.get('Buy_Price', 0))
                     
                     item = {
                         'Symbol': sym,
                         'Shares': qty,
                         'Buy_Price': bp,
                         'Current_Price': float(row.get('Current_Price', 0) or 0),
                         'Current_Value': float(row.get('Current_Value', 0) or 0),
                         'Profit': float(row.get('Profit', 0) or 0),
                         'Profit_Pct': float(row.get('Profit_Pct', 0) or 0),
                         'Investment': float(row.get('Investment', qty * bp) or qty * bp),
                         'Currency': str(row.get('Currency', '') or '').strip(),
                         'Trail_Pct': float(row.get('Trail_Pct', 0)),
                         'Trail_Stop': float(row.get('Trail_Stop', 0)),
                         'Trail_Stop_IBKR': 0, # Manual nu are IBKR Stop
                         'Entry_Date': str(row.get('Entry_Date', '')).strip() if 'Entry_Date' in row and not pd.isna(row.get('Entry_Date')) else '',
                         'Target': float(row.get('Target')) if pd.notna(row.get('Target')) else None,
                         'Description': str(row.get('Description', '') or '').strip(),
                         'Broker': 'Tradeville',
                         'Account': str(row.get('Account', '') or '').strip(),
                         'Account_ID': str(row.get('Account_ID', '') or '').strip(),
                         'Raw_Symbol': str(row.get('Raw_Symbol', sym) or sym).strip(),
                         'Market': str(row.get('Market', '') or '').strip(),
                         'Exchange': str(row.get('Exchange', '') or '').strip(),
                         'Snapshot_Timestamp': str(row.get('Snapshot_Timestamp', '') or '').strip(),
                         'Source': str(row.get('Source', 'Tradeville snapshot') or 'Tradeville snapshot').strip(),
                     }
                     positions.append(item)
                 except: pass
         except Exception as e:
             print(f"Eroare încărcare manual portfolio: {e}")

    if not positions:
        print("Nicio poziție găsită (nici în IBKR, nici manual).")
        # return False # Nu returnam False, poate e doar un portofoliu gol temporar
        
    print(f"Total raw lots before aggregation: {len(positions)}")
    
    # === AGGREGATION LOGIC (Merge Lots -> Single Position) ===
    if positions:
        try:
            # 1. Debug AIOT Dates
            aiot_dates = [p.get('Entry_Date') for p in positions if p['Symbol'] == 'AIOT']
            if aiot_dates:
                print(f"DEBUG AIOT Raw Dates: {aiot_dates}")
            
            # 2. Create DF
            df_proxy = pd.DataFrame(positions)
            df_proxy['Position_ID'] = df_proxy.apply(position_key, axis=1)
            
            # === DEDUPLICATION logic (Remove Summary Rows if Lots exist) ===
            # Problem: Flex report includes a "Summary" row (Date='') AND "Lot" rows (Date='YYYY-MM-DD').
            # Summing them duplicates the position size.
            # Solution: If a symbol has BOTH rows with date and rows without, drop the ones without.
            
            clean_rows = []
            
            # Group by Symbol to inspect
            for sym, group in df_proxy.groupby('Position_ID'):
                if ownership(group.iloc[0])['Broker'].upper() == 'TRADEVILLE':
                    clean_rows.append(group)
                    continue
                # Check if we have valid dates (only if Entry_Date column exists - TWS data might not have it)
                has_dates = False
                if 'Entry_Date' in group.columns:
                    has_dates = any(group['Entry_Date'].str.len() > 0)
                
                if has_dates:
                    # Keep only rows with dates (Lots)
                    # Filter: Date is not empty
                    valid_rows = group[group['Entry_Date'].str.len() > 0]
                    clean_rows.append(valid_rows)
                    
                    # Log if we dropped something (e.g. the Summary row)
                    dropped = len(group) - len(valid_rows)
                    if dropped > 0:
                        # print(f"  Dedup {sym}: Dropped {dropped} summary rows. Kept {len(valid_rows)} lots.")
                        pass
                else:
                    # No dates at all (maybe old position or config issue). Keep all (likely just 1 summary row).
                    # If there are multiple empty-date rows, we might still have duplication?
                    # Assume for now keep all if no dates.
                    clean_rows.append(group)
            
            if clean_rows:
                df_proxy = pd.concat(clean_rows, ignore_index=True)
            
            # 3. Define Aggregations
            # We want: Sum Shares/Invest/Profit. Avg Price. Min Date. First Currency.
            def get_earliest_date(series):
                dates = [d for d in series if d and isinstance(d, str) and len(d) >= 10]
                if dates:
                    return min(dates)
                return ""

            def join_distinct(series):
                values = []
                for value in series:
                    text = str(value or '').strip()
                    if text and text.lower() != 'nan' and text not in values:
                        values.append(text)
                return ', '.join(values)

            agg_rules = {
                'Symbol': 'first',
                'Shares': 'sum',
                'Investment': 'sum',
                'Current_Value': 'sum',
                'Profit': 'sum',
                'Current_Price': 'first',
                'Contract_ID': 'first',
                'Currency': 'first',
                'Trail_Pct': 'max',
                'Trail_Stop_IBKR': 'max',
                'Trail_Stop': 'max',
                'Entry_Date': get_earliest_date,
                'Target': 'max',
                'Description': join_distinct,
                'Broker': join_distinct,
                'Account': join_distinct,
                'Account_ID': join_distinct,
                'Raw_Symbol': 'first',
                'Market': 'first',
                'Exchange': 'first',
                'Snapshot_Timestamp': 'max',
                'Source': join_distinct,
            }
            
            # Ensure columns exist
            text_columns = {
                'Entry_Date', 'Description', 'Broker', 'Account',
                'Account_ID', 'Raw_Symbol', 'Market', 'Exchange',
                'Snapshot_Timestamp', 'Source',
            }
            for col in agg_rules:
                if col not in df_proxy.columns:
                    df_proxy[col] = '' if col in text_columns else 0.0

            # Group
            grouped = df_proxy.groupby('Position_ID', as_index=False).agg(agg_rules)
            
            # Recalculate Weighted Stats
            # Buy Price = Total Investment / Total Shares
            grouped['Buy_Price'] = grouped.apply(lambda row: row['Investment'] / row['Shares'] if row['Shares'] > 0 else 0, axis=1)
            grouped['Profit_Pct'] = grouped.apply(lambda row: (row['Profit'] / row['Investment'] * 100) if row['Investment'] > 0 else 0, axis=1)
            
            # Replace positions list
            positions = grouped.to_dict('records')
            print(f"  -> Aggregated to {len(positions)} unique positions.")
            
        except Exception as e:
            print(f"Error Aggregating Lots: {e}")
            import traceback
            traceback.print_exc()

    print(f"Total poziții pentru analiză: {len(positions)}")
    
    # Creare DataFrame
    new_df = pd.DataFrame(positions)
    for col in ['Trail_Pct', 'Trail_Stop_IBKR', 'Trail_Stop']:
        if col in new_df.columns:
            new_df[col] = new_df[col].astype(float)
    
    # === Integrare TWS Orders (Live Stops) ===
    TWS_ORDERS_FILE = 'tws_orders.csv'
    if os.path.exists(TWS_ORDERS_FILE):
        print(f"Integrare ordine IBKR din {TWS_ORDERS_FILE}...")
        try:
            tws_df = pd.read_csv(TWS_ORDERS_FILE)
            # Mapăm Symbol -> Stop/Trail
            # Presupunem că un simbol are un singur ordin active de tip Sell (Stop). Luăm primul găsit.
            
            for _, row in tws_df.iterrows():
                t_sym = str(row.get('Symbol', ''))
                t_stop = float(row.get('Calculated_Stop', 0))
                t_pct = float(row.get('Trail_Pct', 0))
                t_action = str(row.get('Action', ''))
                
                # Ignorăm ordinele de BUY (cum ar fi Limit Buy) care raportează "1.797e+308" ca valoare goală pentru Stop
                if t_action != 'SELL':
                    continue
                
                # Căutăm în new_df și updatăm
                mask = new_df['Symbol'] == t_sym
                mask &= new_df.apply(lambda item: same_owner(item, dict(row, Broker='IBKR')), axis=1)
                if mask.any():
                    if t_stop > 0 and t_stop < 1e100:
                        new_df.loc[mask, 'Trail_Stop_IBKR'] = t_stop
                        # Sync live stop to Trail_Stop so P/L la Stop uses the real value
                        if 'Trail_Stop' not in new_df.columns:
                            new_df['Trail_Stop'] = 0.0
                        new_df.loc[mask, 'Trail_Stop'] = t_stop
                    if t_pct > 0 and t_pct < 1e100:
                        new_df.loc[mask, 'Trail_Pct'] = t_pct
        except Exception as e:
            print(f"Eroare procesare TWS Orders: {e}")

    # Merge cu preferințele locale indiferent dacă există ordine active.
    if not new_df.empty and os.path.exists(PORTFOLIO_FILE):
        try:
            print("Îmbinare cu preferințele locale...")
            old_df = pd.read_csv(PORTFOLIO_FILE, dtype={'Account_ID': str, 'Account': str})
            old_df['Position_ID'] = old_df.apply(position_key, axis=1)
            manual_cols = ['Position_ID', 'Target', 'Max_Profit', 'Entry_Date']
            existing_cols = [
                column for column in manual_cols if column in old_df.columns
            ]

            if existing_cols and 'Symbol' in new_df.columns:
                old_subset = old_df[existing_cols].drop_duplicates(
                    subset=['Position_ID']
                )
                merged_df = pd.merge(
                    new_df,
                    old_subset,
                    on='Position_ID',
                    how='left',
                    suffixes=('', '_old'),
                )
                for column in existing_cols:
                    old_column = column + '_old'
                    if column in merged_df.columns and old_column in merged_df.columns:
                        preferred = merged_df[old_column].combine_first(merged_df[column])
                        if column == 'Entry_Date':
                            # Tradeville's reconciled transaction date is data,
                            # not a manual preference. Unknown must remain unknown.
                            tradeville = merged_df.apply(
                                lambda item: ownership(item)['Broker'].upper() == 'TRADEVILLE', axis=1
                            )
                            preferred = preferred.where(~tradeville, merged_df[column])
                        merged_df[column] = preferred
                        merged_df.drop(columns=[old_column], inplace=True)
                if 'Trail_Pct' in merged_df.columns:
                    merged_df['Trail_Pct'] = merged_df['Trail_Pct'].fillna(15)
                new_df = merged_df
        except Exception as e:
            print(f"Eroare merge, suprascriere: {e}")

    # Când TWS este primar, eliminăm pozițiile IBKR vândute, dar păstrăm
    # instrumentele introduse manual pentru Tradeville.
    if (
        use_tws_primary
        and tws_symbols
        and 'Symbol' in new_df.columns
    ):
        original_count = len(new_df)
        manual_symbols = set()
        if os.path.exists(MANUAL_FILE):
            try:
                manual_df = pd.read_csv(MANUAL_FILE)
                manual_symbols = set(
                    manual_df['Symbol'].dropna().astype(str).str.strip()
                )
            except Exception:
                manual_symbols = set()
        new_df = new_df[
            new_df['Symbol'].isin(tws_symbols)
            | new_df['Symbol'].isin(manual_symbols)
        ]
        removed = original_count - len(new_df)
        if removed > 0:
            print(f"  -> Cleaned up {removed} sold positions (not in TWS anymore)")

    if preserve_ibkr:
        # Un Flex indisponibil sau fără poziții nu confirmă închiderea lor.
        # Păstrăm doar IBKR, astfel încât Tradeville să se poată actualiza.
        try:
            previous = pd.read_csv(PORTFOLIO_FILE, dtype={"Account_ID": str, "Account": str})
            if not previous.empty:
                cached = previous[previous.apply(
                    lambda row: ownership(row)["Broker"].upper() == "IBKR", axis=1
                )]
                if not cached.empty:
                    print(f"IBKR fără confirmare. Păstrăm {len(cached)} poziții din cache.")
                    new_df = pd.concat([new_df, cached], ignore_index=True)
        except pd.errors.EmptyDataError:
            pass
        except (OSError, ValueError) as exc:
            print(f"Portofoliul anterior nu poate fi citit. Păstrăm fișierul: {exc}")
            return False

    positions_written = _persist_portfolio_positions(new_df)
    if positions_written:
        print("Portofoliu actualizat cu succes!")
    else:
        print("Portofoliul urmărit a rămas neschimbat.")
    return True



if __name__ == "__main__":
    sync_ibkr()
