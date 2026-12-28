from datetime import date

import pytest
import requests

from data import common, krx


class FakeResponse:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    monkeypatch.setenv("KRX_API_KEY", "secret-key")
    monkeypatch.setattr(common.time, "sleep", lambda s: None)
    calls, replies = [], []

    def fake_get(url, **kwargs):
        calls.append(kwargs)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(requests, "get", fake_get)
    return calls, replies


def test_rejects_dates_after_cutoff(api):
    calls, _ = api
    with pytest.raises(ValueError):
        krx.fetch_day("kospi_price", "2025-01-02")
    with pytest.raises(ValueError):
        krx.collect("2024-12-30", "2025-01-02")
    assert calls == []


def test_second_fetch_uses_cache(api):
    calls, replies = api
    replies.append(FakeResponse({"OutBlock_1": [{"ISU_CD": "005930"}]}))
    first = krx.fetch_day("kospi_price", "2018-05-04")
    assert krx.fetch_day("kospi_price", date(2018, 5, 4)) == first
    assert len(calls) == 1


def test_bad_response_is_not_cached(api, tmp_path):
    _, replies = api
    replies.append(FakeResponse({"respMsg": "error"}))
    with pytest.raises(common.ApiError):
        krx.fetch_day("kospi_price", "2018-05-04")
    assert not list(tmp_path.rglob("*.gz"))


def test_retries_server_error(api):
    calls, replies = api
    replies += [FakeResponse(None, 500), FakeResponse({"OutBlock_1": []})]
    assert krx.fetch_day("kospi_price", "2018-05-04") == []
    assert len(calls) == 2


def test_auth_error_is_not_retried(api):
    calls, replies = api
    replies.append(FakeResponse(None, 401))
    with pytest.raises(common.ApiError):
        krx.fetch_day("kospi_price", "2018-05-04")
    assert len(calls) == 1


def test_error_message_hides_key(api):
    _, replies = api
    replies += [requests.ConnectionError("url?key=secret-key")] * 3
    with pytest.raises(common.ApiError) as err:
        krx.fetch_day("kospi_price", "2018-05-04")
    assert "secret-key" not in str(err.value)


def test_month_starts_keeps_first_weekday():
    days = krx.month_starts(krx.weekdays("2014-02-01", "2014-04-10"))
    assert list(days) == [date(2014, 2, 3), date(2014, 3, 3), date(2014, 4, 1)]


def test_collect_stops_after_error(api):
    calls, replies = api
    replies += [FakeResponse(None, 401)] * 100
    with pytest.raises(common.ApiError):
        krx.collect("2018-01-01", "2018-04-30", ["kospi_price"], workers=1)
    assert len(calls) < 10
