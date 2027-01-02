import json
import pytest

import runtime_reconcile as rr
import runtime_r2_store as store


def test_rows_use_observation_not_write_time():
    old = dict(Ticker='A', Market_Data_Observed_At='2027-01-01', _cached_at=500)
    new = dict(old, Market_Data_Observed_At='2027-01-02', _cached_at=100)
    rows, count = rr.merge_rows([old, dict(new, Ticker='B')],
                                [new, dict(old, Ticker='B'), dict(old, Ticker='OLD')], {'OLD'})
    assert count == 1
    assert rows == [new, dict(new, Ticker='B')]


def test_accounts_separate_and_incompatible_positions_blocked():
    first = dict(Symbol='ETF', Broker='TV', Account_ID='1', Shares=1, _cached_at=4)
    second = dict(first, Account_ID='2', Shares=2, _cached_at=2)
    fresh = dict(second, _cached_at=5)
    assert rr.merge_rows([first, second], [fresh, first], set(), portfolio=True) == ([first, fresh], 1)
    for other in [[first], [first, dict(fresh, Shares=9)]]:
        with pytest.raises(store.PublicationConflict):
            rr.merge_rows([first, second], other, set(), portfolio=True)


def test_generated_git_only(monkeypatch):
    def git(*args):
        return {'fetch':'', 'rev-parse':'next', 'merge-base':'', 'diff':'market_scanner.py'}[args[0]]
    monkeypatch.setattr(store, '_git', git)
    with pytest.raises(store.PublicationConflict):
        rr.check_remote({'head':'old'})


def test_retry_rechecks_guard_and_never_forces(tmp_path, monkeypatch):
    guard = tmp_path / 'guard'
    guard.write_text(json.dumps(dict(manifest=store.MANIFEST_KEY, revision={'head':'base'}, etag='old')))
    monkeypatch.setattr(store, '_revision', lambda: {'head':'base'})
    monkeypatch.setattr(store, '_config', lambda: {})
    monkeypatch.setattr(store, 'R2Client', lambda config: object())
    monkeypatch.setattr('time.sleep', lambda *_: None)
    monkeypatch.setattr(rr, 'reconcile', lambda base, _: dict(base, etag='fresh'))
    calls = []

    def push(**kwargs):
        calls.append(kwargs['baseline']['etag'])
        if len(calls) == 1:
            raise store.PublicationConflict('race')

    monkeypatch.setattr(store, 'push_runtime', push)
    rr.publish(guard, True)
    assert calls == ['old', 'fresh']
    assert not guard.exists()


def test_reconcile_renders_without_scanning_and_restores_failed_render(tmp_path, monkeypatch):
    import gzip
    from pathlib import Path

    monkeypatch.chdir(tmp_path)
    local = dict(watchlist=[dict(Ticker='AAA', _cached_at=1), dict(Ticker='BBB', _cached_at=4)])
    remote = dict(watchlist=[dict(Ticker='AAA', _cached_at=3), dict(Ticker='BBB', _cached_at=2)])
    state = Path('dashboard_state.json')
    state.write_text(json.dumps(local))
    events = gzip.compress(b'{"sections":{}}')
    Path('technical_events_state.json.gz').write_bytes(events)
    baseline = dict(manifest=store.MANIFEST_KEY, revision={'head':'base'}, etag='old')
    manifest = dict(artifacts={'dashboard-state': {'key':'k'}}, revision={'head':'prev'})
    monkeypatch.setattr(store, '_revision', lambda: baseline['revision'])
    monkeypatch.setattr(rr, 'check_remote', lambda revision: 'next')
    monkeypatch.setattr(store, '_git', lambda *args: 'prev')
    monkeypatch.setattr(store, '_manifest_version', lambda client: (manifest, 'new'))
    monkeypatch.setattr(rr.subprocess, 'check_output', lambda *args: events)

    def pull(client):
        assert Path.cwd() != tmp_path
        state.write_text(json.dumps(remote))
        return manifest

    def render(command, **kwargs):
        assert command[-1] == 'html-only'
        assert kwargs['env']['SCANNER_RECONCILE'] == '1'
        assert [r['_cached_at'] for r in json.loads(state.read_bytes())['watchlist']] == [3, 4]
        if failing:
            raise RuntimeError('render')

    monkeypatch.setattr(store, 'pull_runtime', pull)
    monkeypatch.setattr(rr.subprocess, 'run', render)
    failing = True
    with pytest.raises(RuntimeError, match='render'):
        rr.reconcile(baseline, object())
    assert json.loads(state.read_bytes()) == local
    failing = False
    assert rr.reconcile(baseline, object()) == dict(baseline, etag='new', remote_head='next')
