import pytest
import requests

from data import common, fsc, prep


class FakeResponse:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def json(self):
        if self.body is None:
            raise ValueError("XML")
        return self.body


def row(code="005930", **changes):
    return {"basDt": "20230125", "srtnCd": code, "isinCd": "KR7005930003", "itmsNm": "삼성전자",
            "mrktCtg": "KOSPI", "clpr": "100", "vs": "-5", "fltRt": "-.47", "mkp": "105", "hipr": "110",
            "lopr": "99", "trqu": "7", "trPrc": "700", "lstgStCnt": "1000", "mrktTotAmt": "100000", **changes}


def krx_row(code="005930", **changes):
    return {"BAS_DD": "20230125", "ISU_CD": code, "ISU_NM": "삼성전자", "MKT_NM": "KOSPI", "SECT_TP_NM": "",
            "TDD_CLSPRC": "100", "CMPPREVDD_PRC": "-5", "FLUC_RT": "-0.47", "TDD_OPNPRC": "105",
            "TDD_HGPRC": "110", "TDD_LWPRC": "99", "ACC_TRDVOL": "7", "ACC_TRDVAL": "700",
            "MKTCAP": "100000", "LIST_SHRS": "1000", **changes}


def reply(rows, total=None):
    return FakeResponse({"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                                      "body": {"totalCount": len(rows) if total is None else total,
                                               "items": {"item": rows}}}})


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "secret%2Bkey%3D%3D")
    monkeypatch.setattr(common.time, "sleep", lambda s: None)
    calls, replies = [], []

    def fake_get(url, **kwargs):
        calls.append(kwargs["params"])
        return replies.pop(0)

    monkeypatch.setattr(requests, "get", fake_get)
    return calls, replies


def test_saves_untouched_rows_and_reuses_them(api):
    calls, replies = api
    replies.append(reply([row(mrktTotAmt="1")]))
    assert fsc.fetch_day("2023-01-25") == [row(mrktTotAmt="1")]
    assert fsc.fetch_day("2023-01-25") == [row(mrktTotAmt="1")]
    assert len(calls) == 1 and calls[0]["basDt"] == "20230125"


@pytest.mark.parametrize("key", ["secret%2Bkey%3D%3D", "secret+key=="])
def test_accepts_encoded_and_decoded_key(api, monkeypatch, key):
    calls, replies = api
    monkeypatch.setenv("DATA_GO_KR_API_KEY", key)
    replies.append(reply([]))
    fsc.fetch_day("2023-01-24")
    assert calls[0]["serviceKey"] == "secret+key=="


def test_rejects_days_outside_supply_and_research_period(api):
    calls, _ = api
    for start, end in (("2019-12-30", "2020-01-03"), ("2024-12-30", "2025-01-02")):
        with pytest.raises(ValueError):
            fsc.collect(start, end)
    assert calls == []


@pytest.mark.parametrize("bad,message", [
    (reply([row()], total=2), "2건 중 1건"),
    (FakeResponse({"OpenAPI_ServiceResponse": {"cmmMsgHeader": {
        "errMsg": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR", "returnAuthMsg": "등록되지 않은 서비스키"}}}), "등록되지 않은 서비스키"),
    (FakeResponse({"response": {"header": {"resultCode": "99", "resultMsg": "ERROR"}}}), "ERROR"),
    (FakeResponse(None), "응답 형식"),
])
def test_bad_response_is_reported_and_not_saved(api, tmp_path, bad, message):
    api[1].append(bad)
    with pytest.raises(common.ApiError, match=message) as err:
        fsc.fetch_day("2023-01-25")
    assert "secret" not in str(err.value)
    assert not list(tmp_path.rglob("*.gz"))


def test_collect_skips_weekends_and_stops_after_error(api):
    calls, replies = api
    replies += [reply([row()]), reply([]), FakeResponse({})]
    with pytest.raises(common.ApiError):
        fsc.collect("2023-01-20", "2023-02-28", workers=1)
    assert [call["basDt"] for call in calls] == ["20230120", "20230123", "20230124"]


def test_to_krx_drops_konex_and_recomputes_market_cap():
    out = fsc.to_krx([row(mrktTotAmt="99"), row("100000", mrktCtg="KONEX")])
    assert out["ISU_CD"].tolist() == ["005930"]
    assert out.loc[0, "MKTCAP"] == 100_000 and out.loc[0, "CMPPREVDD_PRC"] == -5
    assert fsc.to_krx([]).empty


def test_compare_counts_every_kind_of_difference(api, tmp_path):
    def save(ours, kospi, kosdaq=()):
        common.save_json(tmp_path / "fsc" / "price" / "20230125.json.gz", ours)
        common.save_json(tmp_path / "krx" / "kospi_price" / "20230125.json.gz", kospi)
        common.save_json(tmp_path / "krx" / "kosdaq_price" / "20230125.json.gz", list(kosdaq))

    save([row(mrktTotAmt="1"), row("000001", mrktCtg="KOSDAQ")], [krx_row()], [krx_row("000001", MKT_NM="KOSDAQ")])
    same = fsc.compare("2023-01-25", "2023-01-25")
    assert {name: count for name, count in same.items() if count} == {"거래일": 1, "대조한 행": 2}

    save([row(), row("000001")], [krx_row(TDD_CLSPRC="101", ISU_NM="삼성"), krx_row("000002")])
    found = fsc.compare("2023-01-25", "2023-01-26")
    assert {name: count for name, count in found.items() if count} == {
        "거래일": 1, "대조한 행": 1, "KRX에만 있는 행": 1, "금융위에만 있는 행": 1,
        "ISU_NM": 1, "TDD_CLSPRC": 1, "원본 없는 날": 1}


def test_saved_files_do_not_change_research_data_version(api):
    before = prep.data_version()
    api[1].append(reply([row()]))
    fsc.fetch_day("2023-01-25")
    assert prep.data_version() == before
