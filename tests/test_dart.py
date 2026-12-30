from datetime import date

import pytest

from data import common, dart


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


@pytest.fixture
def reply(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    monkeypatch.setenv("DART_API_KEY", "secret-key")

    def set_body(body):
        monkeypatch.setattr(common, "get", lambda url, **kw: FakeResponse(body))

    return set_body


def test_drops_rows_filed_after_cutoff(reply):
    reply({"status": "000", "list": [
        {"corp_code": "A", "rcept_no": "20241231000001"},
        {"corp_code": "B", "rcept_no": "20250102000001"},
    ]})
    result = dart.fetch_accounts(["A", "B"], 2023, "FY")
    assert [r["rcept_no"] for r in result["rows"]] == ["20241231000001"]
    assert result["dropped_corps"] == ["B"]


def test_no_data_is_empty(reply):
    reply({"status": "013", "message": "없음"})
    assert dart.fetch_accounts(["A", "B"], 2014, "FY")["rows"] == []


def test_quota_error_is_raised_and_not_cached(reply, tmp_path):
    reply({"status": "020", "message": "한도 초과"})
    with pytest.raises(common.ApiError):
        dart.fetch_accounts(["A", "B"], 2018, "FY")
    assert not list(tmp_path.rglob("*.gz"))


def test_batches_by_100_and_uses_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    sizes = []

    def fake_call_list(endpoint, corp_code, **params):
        batch = corp_code.split(",")
        sizes.append(len(batch))
        return [{"corp_code": c, "rcept_no": "20180402000001"} for c in batch]

    monkeypatch.setattr(dart, "call_list", fake_call_list)
    corps = [f"{i:08d}" for i in range(250)]
    assert len(dart.fetch_accounts(corps, 2017, "FY")["rows"]) == 250
    dart.fetch_accounts(corps[:10], 2017, "FY")
    assert sorted(sizes) == [50, 100, 100]
    # 새 기업만 조회하고, 기존 캐시는 그대로 남는다.
    added = dart.fetch_accounts(["99999999"], 2017, "FY")
    assert sizes[3:] == [1]
    assert [r["corp_code"] for r in added["rows"]] == ["99999999"]
    assert len(dart.fetch_accounts(corps + ["99999999"], 2017, "FY")["rows"]) == 251
    assert len(sizes) == 4


def test_cached_subset_filters_rows_and_dropped_corps(reply, tmp_path):
    path = tmp_path / "dart" / "accounts" / "2023_FY.json.gz"
    a = {"corp_code": "A", "rcept_no": "20241231000001"}
    cached = {"corps": ["A", "B", "C", "D"], "rows": [
        a, dict(a, corp_code="B"), dict(a, corp_code="C", rcept_no="20250101000001")
    ], "dropped_corps": ["D"]}
    common.save_json(path, cached)
    assert dart.fetch_accounts(["A", "C"], 2023, "FY") == {
        "corps": ["A", "C"], "rows": [a], "dropped_corps": ["C"]
    }
    assert common.load_json(path) == cached


def test_future_year_rejected_before_io(monkeypatch, tmp_path):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    monkeypatch.setattr(dart, "target_corps", lambda: pytest.fail("read KRX"))
    monkeypatch.setattr(dart, "call_list", lambda *a, **kw: pytest.fail("called DART"))
    with pytest.raises(ValueError):
        dart.fetch_accounts(["A"], 2025, "FY")
    with pytest.raises(ValueError):
        dart.collect(2024, 2025)


def test_titles_stop_before_event_day_and_are_cached(tmp_path, monkeypatch):
    calls = []
    rows = [{"rcept_dt": d, "report_nm": n} for d, n in [
        ("20180104", "주요사항보고서(회사합병결정)"), ("20180105", "합병종료보고"),
        ("20180103", "주식교환ㆍ이전결정 (자회사의 주요경영사항)"), ("20180102", "분기보고서")]]

    class Reply:
        def json(self):
            return {"status": "000", "list": rows, "total_page": 1}

    monkeypatch.setattr(dart.common, "RAW_DIR", tmp_path)
    monkeypatch.setattr(dart, "call", lambda endpoint, **params: calls.append(params) or Reply())
    event = ("001", date(2018, 1, 5))
    for _ in range(2):
        assert dart.fetch_titles([event]) == {event: [["20180104", "주요사항보고서(회사합병결정)"]]}
    assert len(calls) == 1 and calls[0]["end_de"] == "20180104"


def test_disclosures_fetch_only_missing_corps(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    asked = []

    def fake_call_list(endpoint, corp_code, end_de, **params):
        assert end_de == "20241231"
        asked.append(corp_code)
        if endpoint != "crDecsn.json":
            return []
        return [{"rcept_no": "20180321000449"}, {"rcept_no": "20250102000001"}]

    monkeypatch.setattr(dart, "call_list", fake_call_list)
    assert dart.fetch_disclosures({"A"}) == {"A": {"crDecsn": [{"rcept_no": "20180321000449"}]}}
    dart.fetch_disclosures({"A", "B"})
    assert asked == ["A"] * 4 + ["B"] * 4
