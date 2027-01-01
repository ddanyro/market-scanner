"""Source reporting. Previous observations are display-only, never scoring inputs."""
from collections import Counter
from datetime import datetime, timezone
from html import escape

from volatility_metrics import positive_number, volatility_payload


def analyst_sources(row):
    consensus = str(row.get('Consensus') or '').strip().lower()
    target_source = row.get('Target_Source')
    if not isinstance(target_source, str) or not target_source:
        target_source = 'sursă necunoscută'
    return {
        'Target': target_source if positive_number(row.get('Target')) else None,
        'Consensus': 'Yahoo' if consensus in {'strong buy', 'buy', 'hold', 'sell', 'strong sell', 'underperform', 'outperform'} else None,
        'Analysts': 'Yahoo' if positive_number(row.get('Analysts')) else None,
    }


def remember_analysts(row, previous):
    """Keep the original timestamp even across repeated provider outages."""
    previous = previous or {}
    if previous.get('Currency') != row.get('Currency'):
        previous = {}
    saved = dict(previous.get('Last_Analyst_Data') or {})
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    for field, source in analyst_sources(row).items():
        if source and not source.startswith('Technical'):
            observed = row.get('Target_Observed_At') if field == 'Target' else None
            saved[field] = {'value': row[field], 'source': source, 'at': observed or now}
        elif field not in saved and positive_number(previous.get('_cached_at')):
            old_source = analyst_sources(previous)[field]
            # Old portfolio targets can also be technical estimates.
            if old_source == 'sursă necunoscută' and previous.get('Symbol'):
                continue
            if old_source and not old_source.startswith('Technical'):
                try:
                    at = datetime.fromtimestamp(float(previous['_cached_at']), timezone.utc).isoformat()
                except (ValueError, OSError, OverflowError):
                    continue
                if field == 'Target':
                    at = previous.get('Target_Observed_At') or at
                saved[field] = {'value': previous[field], 'source': old_source, 'at': at}
    if saved:
        row['Last_Analyst_Data'] = saved


def previous_note(row, field):
    saved = row.get('Last_Analyst_Data')
    if not isinstance(saved, dict) or field not in saved:
        return ''
    source = analyst_sources(row)[field]
    if source and not source.startswith('Technical'):
        return ''
    entry = saved[field]
    value = entry['value']
    if field == 'Target':
        value = f"€{float(value):.2f}"
    text = f"Istoric: {value} · {entry['source']} · {entry['at'][:10]}"
    return '<small style="display:block">' + escape(text) + '</small>'


class Coverage:
    def __init__(self):
        self.total = self.complete = self.failed = self.stale = 0
        self.missing = Counter()
        self.history = Counter()
        self.targets = Counter()

    def record(self, row):
        self.total += 1
        if not row:
            self.failed += 1
            return 'fără date'
        stale = row.get('Data_Refresh_Status') == 'stale_cache'
        self.stale += int(stale)
        metrics = volatility_payload(row)
        sources = {'Istoric': row.get('Market_Data_Source'), **analyst_sources(row)}
        if str(sources['Target']).startswith('Technical'):
            sources['Target'] = None
        for field in ('ATR', 'Vol_D', 'Vol_W', 'Vol_M'):
            sources[field] = metrics[field + '_Source']
        if not stale:
            self.history[sources['Istoric'] or 'indisponibil'] += 1
            self.targets[sources['Target'] or 'indisponibil'] += 1
        missing = [key for key, value in sources.items() if not value]
        self.missing.update(missing)
        self.complete += int(not missing and not stale)
        details = [f"{key}: {value or '-'}" for key, value in sources.items()]
        if row.get('Finviz_Status'):
            details.append(f"Finviz: {row['Finviz_Status']}")
        return ' | '.join(details)

    def report(self, label):
        partial = self.total - self.complete - self.failed - self.stale
        print(f"[{label}] {self.total} procesate · {self.complete} complete · "
              f"{partial} parțiale · {self.stale} cache expirat · {self.failed} fără date")
        for label, counts in (("Istoric", self.history), ("Ținte analiști", self.targets)):
            print(f"  {label} · " + ", ".join(f"{k}={n}" for k, n in counts.most_common()))
        print("  Câmpuri lipsă în rezultatele disponibile: " + (
            ', '.join(f'{k}={n}' for k, n in self.missing.items()) or 'niciunul'))
