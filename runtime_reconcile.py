"""Reconcile overlapping local and scheduled snapshots without a second scan."""
from contextlib import contextmanager
import datetime as dt
import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import history_guard
import runtime_r2_store as store
import watchlist_delistings


def timestamp(value):
    if isinstance(value, (int, float)):
        return value
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return stamp.timestamp() if stamp.tzinfo else stamp.replace(tzinfo=dt.timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0


def freshness(row):
    return (row.get('Data_Refresh_Status') != 'stale_cache',
            history_guard.quote_day(row), timestamp(row.get('Market_Data_Observed_At')),
            timestamp(row.get('Market_Data_Fetched_At')), timestamp(row.get('_cached_at')))


def position_key(row):
    return (row.get('Broker'), row.get('Account_ID') or row.get('Account'),
            row.get('Symbol') or row.get('Ticker'), row.get('IBKR_Listing'), row.get('Currency'))


def merge_rows(local, remote, blocked, *, portfolio=False):
    def key(row):
        return position_key(row) if portfolio else row['Ticker'].upper()
    rows = {key(row): row for row in local if portfolio or key(row) not in blocked}
    if portfolio and (len(rows) != len(local) or set(rows) != {key(r) for r in remote}
                      or len(rows) != len(remote)):
        raise store.PublicationConflict('Poziții diferite între conturi. Verifică snapshoturile brokerilor.')
    replaced = 0
    for row in remote:
        identity = key(row)
        if not portfolio and identity in blocked:
            continue
        current = rows.get(identity)
        if current is None:
            rows[identity] = row
            replaced += 1
            continue
        if not history_guard.same_instrument(current, row):
            if portfolio:
                raise store.PublicationConflict('Identificatorul contractului din portofoliu diferă.')
            continue
        if freshness(row) > freshness(current):
            if portfolio:
                # Broker quantities, cost and stops must form a coherent snapshot.
                if any(current.get(k) != row.get(k) for k in ('Shares', 'Buy_Price', 'Trail_Stop')):
                    raise store.PublicationConflict('Cotație mai nouă, dar poziția sau stopul diferă.')
            history_guard.merge_chart(current, row, 90)
            rows[identity] = row
            replaced += 1
    return list(rows.values()), replaced


def merge_map(local, remote, field):
    for symbol, item in remote.items():
        old = local.get(symbol)
        if old is None or (isinstance(item, dict) and isinstance(old, dict)
                           and timestamp(item.get(field)) > timestamp(old.get(field))):
            local[symbol] = item


def merge_state(local, remote, blocked):
    for section in ('watchlist', 'external_buy_research', 'portfolio'):
        if section not in local and section not in remote:
            continue
        local[section], count = merge_rows(local.get(section, []), remote.get(section, []),
                                           blocked, portfolio=section == 'portfolio')
        print(f'[R2] {section}: {count} observații preluate din R2.')
    for section, field in [('international_issuer_cache', 'checked_at'),
                           ('bvb_issuer_cache', 'checked_at'), ('tradeville_daily', 'fetched_at'),
                           ('swing_v2_sources', 'session'), ('tws_daily', 'fetched_at')]:
        if remote.get(section):
            merge_map(local.setdefault(section, {}), remote[section], field)
    for section in ('swing_v2_bars', 'swing_trial_bars'):
        for symbol, bars in remote.get(section, {}).items():
            series = local.setdefault(section, {}).setdefault(symbol, {})
            if isinstance(series, dict) and isinstance(bars, dict):
                local[section][symbol] = {**bars, **series}
    for section, field in [('buy_now_push_state', 'updated_at'), ('market_buy_push_state', 'updated_at'),
                           ('last_portfolio_ai_analysis', 'generated_at'), ('last_ai_summary_cache', 'generated_at'),
                           ('tvbetetf_holdings', 'fetched_at'), ('ai_stock_market_gates', 'updated_at')]:
        if timestamp((remote.get(section) or {}).get(field)) > timestamp((local.get(section) or {}).get(field)):
            local[section] = remote[section]
    for section, fields in [('swing_v2_history', ('session', 'symbol', 'strategy', 'currency')),
                            ('swing_trial_history', ('session', 'symbol', 'strategy', 'market')),
                            ('buy_recommendation_history', ('history_key', 'first_seen_at'))]:
        if not remote.get(section):
            continue
        items = local.setdefault(section, [])
        seen = {tuple(item.get(k) for k in fields) for item in items}
        items.extend(row for row in remote[section] if tuple(row.get(k) for k in fields) not in seen)
    return local


def merge_broker_history(local, remote):
    import market_scanner
    import market_security
    field = 'broker_totals_history_enc'
    if not remote.get(field) or remote[field] == local.get(field):
        return
    password = os.environ.get('PORTFOLIO_ORDER_CACHE_PASSWORD') or os.environ.get('PORTFOLIO_PASSWORD')
    def decode(data):
        rows = market_scanner._decrypt_broker_totals_history(
            data.get(field), password, os.environ.get('PORTFOLIO_PASSWORD'))
        if data.get(field) and not rows:
            raise store.PublicationConflict('Istoricul criptat nu a putut fi verificat.')
        return rows
    days = {}
    for item in decode(remote) + decode(local):
        day = (item.get('currency'), history_guard.day_of(item.get('timestamp')))
        if day not in days or timestamp(item.get('timestamp')) >= timestamp(days[day].get('timestamp')):
            days[day] = item
    history = sorted(days.values(), key=lambda r: timestamp(r.get('timestamp')))
    local[field] = json.loads(market_security.encrypt_for_js(json.dumps(history), password))


def combine_files(remote_dir, head):
    import market_utils
    state = Path('dashboard_state.json')
    local = json.loads(state.read_bytes())
    remote = json.loads((remote_dir / state).read_bytes())
    events = Path(market_utils.TECHNICAL_EVENTS_STATE_FILE)
    remote_events = subprocess.check_output(['git', 'show', f'{head}:{events}'])
    for snapshot, raw in [(local, events.read_bytes()), (remote, remote_events)]:
        sections = json.loads(gzip.decompress(raw))['sections']
        for name, group in sections.items():
            for row in snapshot.get(name, []):
                key = market_utils._instrument_key(row)
                if key in group:
                    row['Technical_Events'] = group[key]
    merge_state(local, remote, watchlist_delistings.blocked())
    merge_broker_history(local, remote)
    state_data, event_data = market_utils._split_technical_events(local)
    store._atomic_write(state, json.dumps(state_data).encode())
    store._atomic_write(events, gzip.compress(json.dumps(event_data).encode(), mtime=0))
    for name in ('ibkr-market-cache', 'ibkr-earnings-targets', 'bvb-yahoo-history-cache'):
        path = store.ARTIFACTS[name]['path']
        other = remote_dir / path
        if not other.exists():
            continue
        if not path.exists():
            store._atomic_write(path, other.read_bytes())
            continue
        compressed = path.suffix == '.gz'
        def read(p):
            return json.loads(gzip.decompress(p.read_bytes()) if compressed else p.read_bytes())
        data, alternative = read(path), read(other)
        for section, field in [('contracts', 'resolved_at'), ('instruments', 'fetched_at'),
                               ('earnings_targets', 'checked_at'), ('entries', 'checked_at'),
                               ('company_context', 'fetched_at'), ('options_context', 'fetched_at')]:
            if alternative.get(section):
                merge_map(data.setdefault(section, {}), alternative[section], field)
        raw = json.dumps(data).encode()
        store._atomic_write(path, gzip.compress(raw, mtime=0) if compressed else raw)

# Only scheduled output commits may advance main without invalidating local work.
GENERATED = {
    'index.html', 'portfolio.json', 'market_indicators.json', 'market_tide_cache.json',
    'technical_events_state.json.gz', 'push/firebase/firebase-messaging-sw.js',
    'watchlist_buy.json', 'watchlist_a_d.json', 'watchlist_e_h.json',
    'watchlist_i_l.json', 'watchlist_m_p.json', 'watchlist_q_t.json',
    'watchlist_u_z.json', 'watchlist_delistings.json',
}


def check_remote(revision):
    remote = os.environ.get('SYNC_REMOTE_NAME', 'origin')
    branch = os.environ.get('SYNC_BRANCH_NAME', 'main')
    store._git('fetch', remote, branch)
    head = store._git('rev-parse', 'FETCH_HEAD')
    if head == revision['head']:
        return head
    store._git('merge-base', '--is-ancestor', revision['head'], head)
    changes = set(store._git('diff', '--name-only', revision['head'], head).splitlines())
    if changes - GENERATED:
        raise store.PublicationConflict('GitHub conține modificări în cod, conturi sau lista de favorite.')
    return head


@contextmanager
def backup_outputs():
    """Restore the completed scan if a merge or render fails midway."""
    paths = {Path(p) for p in GENERATED} | {spec['path'] for spec in store.ARTIFACTS.values()}
    with tempfile.TemporaryDirectory(prefix='scanner-before-merge-') as name:
        backup = Path(name)
        for path in paths:
            if path.is_file():
                (backup / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, backup / path)
        try:
            yield
        except BaseException:
            for path in paths:
                copy = backup / path
                if copy.is_file():
                    shutil.copy2(copy, path)
                elif path.is_file():
                    path.unlink()
            raise


def reconcile(baseline, client):
    if baseline.get('manifest') != store.MANIFEST_KEY or baseline['revision'] != store._revision():
        raise store.PublicationConflict('Codul sau versiunea Git locală s-a schimbat.')
    head = check_remote(baseline['revision'])
    manifest, etag = store._manifest_version(client)
    if not etag or not manifest.get('artifacts', {}).get('dashboard-state'):
        raise store.PublicationConflict('Snapshot R2 incomplet.')
    if etag != baseline['etag']:
        parent = (manifest.get('revision') or {}).get('head')
        if not parent or parent == head:
            raise store.PublicationConflict('Așteptăm commitul Git asociat publicării R2.')
        if parent != store._git('rev-parse', head + '^'):
            raise store.PublicationConflict('Versiunea R2 nu corespunde ultimei actualizări Git.')
        with tempfile.TemporaryDirectory(prefix='scanner-r2-') as tmp:
            root = Path.cwd()
            try:
                os.chdir(tmp)
                received = store.pull_runtime(client=client)
            finally:
                os.chdir(root)
            if received != manifest or store._manifest_version(client)[1] != etag:
                raise store.PublicationConflict('R2 a avansat în timpul descărcării.')
            with backup_outputs():
                combine_files(Path(tmp), head)
                subprocess.run([sys.executable, 'market_scanner.py', '--mode', 'html-only'],
                               check=True, env=dict(os.environ, SCANNER_RECONCILE='1'))
    return dict(baseline, etag=etag, remote_head=head)


def publish(guard, publish_loader, attempts=3):
    import time
    if not guard.is_file():
        raise store.PublicationConflict('Lipsește versiunea inițială R2.')
    baseline = json.loads(guard.read_bytes())
    if baseline.get('manifest') != store.MANIFEST_KEY:
        raise store.PublicationConflict('Prefixul R2 diferă de cel inițial.')
    client = store.R2Client(store._config())
    for attempt in range(attempts):
        try:
            if attempt:
                print(f'[R2] Reconciliere {attempt}/{attempts-1}, fără rescanare.', flush=True)
                baseline = reconcile(baseline, client)
            store.push_runtime(publish_loader=publish_loader, baseline=baseline, client=client)
            guard.unlink(missing_ok=True)
            return
        except store.PublicationConflict:
            if attempt + 1 == attempts or baseline['revision'] != store._revision():
                raise
            time.sleep(10 * (attempt + 1))
