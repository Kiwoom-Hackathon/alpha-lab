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


def test_monthly_groups_weekdays_across_months(api):
    calls, replies = api
    replies.extend(FakeResponse({"OutBlock_1": [{"ok": 1}]}) for _ in range(3))
    krx.collect("2014-02-01", "2014-04-10", ["kospi_info"], workers=1, monthly=True)
    assert [c["params"]["basDd"] for c in calls] == ["20140203", "20140303", "20140401"]


def test_collect_stops_after_error(api):
    calls, replies = api
    replies += [FakeResponse(None, 401)] * 100
    with pytest.raises(common.ApiError):
        krx.collect("2018-01-01", "2018-04-30", ["kospi_price"], workers=1)
    assert len(calls) < 10


def test_monthly_retries_empty_days_within_range(api):
    calls, replies = api
    replies.extend(FakeResponse({"OutBlock_1": rows}) for rows in (
        [], [{"ok": 1}], [], [{"ok": 1}]
    ))
    krx.collect("2024-01-01", "2024-02-02", ["kospi_info"], workers=1, monthly=True)
    assert [c["params"]["basDd"] for c in calls] == [
        "20240101", "20240102", "20240201", "20240202"
    ]


def test_monthly_does_not_cross_end(api):
    calls, replies = api
    replies.append(FakeResponse({"OutBlock_1": []}))
    krx.collect("2024-01-01", "2024-01-01", ["kospi_info"], monthly=True)
    assert len(calls) == 1


def test_info_rejects_future_file_before_read(api, tmp_path):
    folder = tmp_path / "krx" / "kospi_info"
    common.save_json(folder / "20241231.json.gz", [{"code": "A"}])
    assert krx.load_info()["code"].tolist() == ["A"]
    (folder / "20250101.json.gz").write_bytes(b"invalid gzip")
    with pytest.raises(ValueError, match="2025-01-01"):
        krx.load_info()


def test_monthly_only_retries_missing_market(api):
    calls, replies = api
    replies.extend(FakeResponse({"OutBlock_1": rows}) for rows in (
        [{"market": "kospi"}], [], [{"market": "kosdaq"}]
    ))
    krx.collect("2024-01-02", "2024-01-05", ["kospi_info", "kosdaq_info"], monthly=True)
    assert [c["params"]["basDd"] for c in calls] == ["20240102", "20240102", "20240103"]
