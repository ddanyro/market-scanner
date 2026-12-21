"""Stable position identity: an instrument may be held in several accounts."""
import hashlib
import json


def text(value):
    result = str(value).strip() if value is not None else ''
    return '' if result.lower() in {'nan', 'none', '<na>'} else result


def ownership(item):
    def field(name):
        return text(item.get(name)) or text(item.get(name.lower()))
    source = field('Order_Source') or field('Source')
    return {
        'Broker': field('Broker') or ('Tradeville' if source.lower().startswith('tradeville') else 'IBKR'),
        'Account': field('Account'),
        'Account_ID': field('Account_ID'),
    }


def position_key(item):
    owner = ownership(item)
    symbol = (text(item.get('Symbol')) or text(item.get('symbol'))).upper()
    account = owner['Account_ID'] or owner['Account']
    if not account and owner['Broker'].upper() == 'IBKR':
        return symbol  # Legacy IBKR snapshots have no account identifier.
    parts = [owner['Broker'].upper(), account, symbol]
    return 'POS_' + hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24].upper()


def account_label(item):
    owner = ownership(item)
    return ' · '.join(v for v in (owner['Broker'], owner['Account'] or owner['Account_ID']) if v)


def same_owner(position, order):
    left, right = ownership(position), ownership(order)
    if left['Broker'].upper() != right['Broker'].upper():
        return False
    if left['Account_ID'] and right['Account_ID']:
        return left['Account_ID'] == right['Account_ID']
    if left['Account'] and right['Account']:
        return left['Account'] == right['Account']
    return not (left['Account_ID'] or left['Account'] or right['Account_ID'] or right['Account'])


def link_buy_protection(rows):
    """Attach a single matching full-size IBKR SELL stop. IDs stay in memory."""
    from volatility_metrics import positive_number

    def key(row, field):
        return (text(row.get('_owner')), text(row.get('_client')),
                text(row.get('Symbol')), text(row.get(field)))

    parents, stops = {}, {}
    for row in rows:
        if row['Action'] == 'BUY' and text(row.get('_id')) not in ('', '0'):
            parents.setdefault(key(row, '_id'), []).append(row)
        if row['Action'] == 'SELL' and row['OrderType'] in ('STP', 'STP LMT', 'TRAIL'):
            stops.setdefault(key(row, '_parent'), []).append(row)
    for identity, buys in parents.items():
        matches = stops.get(identity, [])
        if len(buys) != 1 or len(matches) != 1:
            continue
        buy, sell = buys[0], matches[0]
        qty = positive_number(buy['Total_Qty'])
        stop = positive_number(sell.get('Stop_Price'))
        if (qty and qty == positive_number(sell['Total_Qty']) and stop
                and buy.get('Currency') == sell.get('Currency')):
            buy['Protective_Stop'] = stop
    for row in rows:
        for field in ('_owner', '_client', '_id', '_parent'):
            row.pop(field, None)
    return rows
