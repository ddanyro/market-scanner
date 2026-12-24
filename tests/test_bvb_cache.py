from datetime import datetime
from unittest.mock import Mock

import pytest

import bvb_cache as cache


def stamp(value):
    return datetime.fromisoformat(value).replace(tzinfo=cache.BUCHAREST).timestamp()


def row(day, hour="18:16"):
    return {"Chart_Dates": [day], "_cached_at": stamp(day + "T" + hour), "Swing_V2": {"session": day}}


@pytest.mark.parametrize("last,following", [
    ("2026-12-11", "2026-12-14"),
    ("2026-12-23", "2026-12-28"),
    ("2026-12-30", "2027-01-04"),
    ("2027-04-29", "2027-05-04"),
])
def test_confirmed_close_reused_until_next_open(last, following):
    assert cache.reusable(row(last), 1, stamp(following + "T09:59"))
    assert not cache.reusable(row(last), 5, stamp(following + "T10:00"))
    assert not cache.reusable(row(last, "17:55"), 5, stamp(following + "T09:59"))


def test_stale_incomplete_and_preopen_cache():
    day = "2026-12-11"
    assert not cache.reusable(row(day, "17:59"), 5, stamp(day + "T18:15"))
    assert not cache.reusable(row(day, "09:55"), 5, stamp(day + "T10:00"))
    for changes in (dict(Chart_Dates=[]), dict(Swing_V2={"session": "2026-12-10"}),
                    dict(Data_Refresh_Status="stale_cache"), dict(_cached_at="bad")):
        assert not cache.reusable(dict(row(day), **changes), 1, stamp("2026-12-12T14:00"))


def test_issuer_cache_omits_quotes_and_refreshes_analyst_data():
    fetch = Mock(return_value=dict(longName="Test", trailingPE=11, regularMarketPrice=10))
    saved = {}
    cache.issuer_info(saved, "T.RO", fetch, 1000)
    assert cache.issuer_info(saved, "T.RO", fetch, 87399) == dict(longName="Test", trailingPE=11)
    fetch.assert_called_once()
    fetch.return_value = dict(longName="Test", targetMeanPrice=20)
    cache.issuer_info(saved, "T.RO", fetch, 87400)
    assert not saved
    cache.issuer_info(saved, "T.RO", fetch, 87401)
    assert fetch.call_count == 3
