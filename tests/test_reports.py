import io
import json
import math
import zipfile

import numpy as np
import pandas as pd
import pytest

from contracts import parse_spec
from data import common, dart, prep, reports
from expr import evaluate_expression, report_fields
from registry import pool, research
from tests.sample import sample_market

def report(no, period, text, corrected=False):
    return dict(rcept_no=no, filed=no[:8], period=period, corrected=corrected, text=text)


@pytest.mark.parametrize("name,expected", [
    ("사업보고서 (2019.12)", ("2019-12", False)),
    ("[기재정정]사업보고서 (2019.12)", ("2019-12", True)),
    ("[첨부정정]사업보고서 (2019.12)", None),
    ("[첨부추가] 사업보고서 (2019.12)", None),
    ("[기재정정][첨부추가]사업보고서 (2019.12)", ("2019-12", True)),
    ("분기보고서 (2019.09)", None),
    ("사업보고서제출기한연장신고서", None),
])
def test_parse_report(name, expected):
    row = {"report_nm": name, "rcept_dt": "20200330", "rcept_no": "20200330000001"}
    got = reports.parse_report(row)
    assert (got and (got["period"], got["corrected"])) == expected
    assert reports.parse_report({**row, "rcept_dt": "20250102"}) is None


def test_extract_business_only():
    document = """<BODY><P>정정사항: II. 사업의 내용 중 오타</P>
      <SECTION-1><TITLE ATOC="Y">I. 회사의 개요</TITLE><P>개요 글</P></SECTION-1>
      <SECTION-1><TITLE ATOC="Y">II. 사업의 내용</TITLE><P>반도체&amp;장비&cr;제조</P>
        <SECTION-2><TITLE>1. 사업의 개요</TITLE><TABLE><TR><TD>매출 비중</TD></TR></TABLE></SECTION-2></SECTION-1>
      <SECTION-1><TITLE ATOC="Y">III. 재무에 관한 사항</TITLE><P>재무 글</P></SECTION-1></BODY>"""
    assert reports.extract_business(document) == "반도체&장비 제조 1. 사업의 개요 매출 비중"
    # SECTION 표시가 없는 문서와 로마 숫자 글자(Ⅱ)
    flat = "<TITLE>Ⅱ. 사업의 내용</TITLE>본문<TITLE>1. 개요</TITLE>더<TITLE>Ⅲ. 재무에 관한 사항</TITLE>재무"
    assert reports.extract_business(flat) == "본문 1. 개요 더"
    assert reports.extract_business("<TITLE>III. 재무에 관한 사항</TITLE>재무") is None


def archive(**files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, text in files.items():
            z.writestr(name + ".xml", text.encode("cp949"))
    return buffer.getvalue()


class Reply:
    def __init__(self, content):
        self.content = content

    def json(self):
        return self.content


def test_fetch_business_reads_zip_and_reports_errors(monkeypatch):
    body = "<SECTION-1><TITLE>II. 사업의 내용</TITLE>{}</SECTION-1>"
    replies = iter([
        archive(**{"1_00760": body.format("첨부"), "1": body.format("본문")}),
        b"<result><status>014</status><message>none</message></result>",
        b"<result><status>020</status><message>limit</message></result>",
    ])
    monkeypatch.setattr(dart, "call", lambda *a, **k: Reply(next(replies)))
    assert reports.fetch_business("1") == "본문"
    assert reports.fetch_business("1") is None
    with pytest.raises(common.ApiError, match="020"):
        reports.fetch_business("1")


def test_collection_resumes_after_quota_error(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    listed = [dict(rcept_no=f"2020033000000{i}", filed="20200330", period=f"201{i}-12", corrected=False)
              for i in (7, 8, 9)]
    monkeypatch.setattr(reports, "fetch_list", lambda corp: listed)
    asked, limit = [], [1]

    def fetch(no):
        if len(asked) >= limit[0]:
            raise common.ApiError("DART document.xml: 020")
        asked.append(no)
        return "글"

    monkeypatch.setattr(reports, "fetch_business", fetch)
    with pytest.raises(common.ApiError):
        reports.fetch_corp("A")
    limit[0] = 9
    assert [r["text"] for r in reports.fetch_corp("A")] == ["글"] * 3
    reports.fetch_corp("A")
    assert len(asked) == len(set(asked)) == 3


def test_text_change():
    count = reports.word_counts
    assert reports.text_change(count("반도체 장비 2019년 100억"), count("장비 반도체 2018년 95억")) == pytest.approx(0)
    assert reports.text_change(count("가 나"), count("가 다")) == pytest.approx(0.5)
    assert reports.text_change(count("가"), count("나")) == 1
    assert math.isnan(reports.text_change(count(""), count("나")))


def test_corrections_apply_only_from_their_filing_date():
    rows = [
        report("20190329000001", "2018-12", "가 나"),
        report("20200330000001", "2019-12", "가 나"),
        report("20200601000001", "2019-12", "가 다", corrected=True),
        report("20200701000001", "2019-12", None, corrected=True),  # 본문 없는 정정은 무시
        report("20200801000001", "2018-12", "가 다", corrected=True),  # 전년도 정정
    ]
    events = reports.corp_events(rows, {})
    assert [f"{e['filed']:%Y%m%d}" for e in events] == ["20190329", "20200330", "20200601", "20200801"]
    assert math.isnan(events[0]["text_change"])
    assert [e["text_change"] for e in events[1:]] == pytest.approx([0, 0.5, 0])
    # 나중 공시를 지워도 앞선 값은 그대로다.
    for n in (1, 2, 3, 4):
        kept = [e["text_change"] for e in reports.corp_events(rows[:n], {})]
        assert kept == pytest.approx([e["text_change"] for e in events][:len(kept)], nan_ok=True)


def test_missing_text_or_prior_year_stays_missing():
    rows = [report("20180330000001", "2017-12", "가"), report("20200330000001", "2019-12", "가"),
            report("20210330000001", "2020-12", None)]
    assert all(math.isnan(e["text_change"]) for e in reports.corp_events(rows, {}))


def account(name, now, before, no="20200330000001", fs="CFS", span="2019.01.01 ~ 2019.12.31"):
    balance = name == "자산총계"
    return dict(report="FY", currency="KRW", account_nm=name, thstrm_amount=now, frmtrm_amount=before,
                thstrm_dt="2019.12.31 현재" if balance else span,
                frmtrm_dt="2018.12.31 현재" if balance else "2018.01.01 ~ 2018.12.31",
                rcept_no=no, corp_code="A", fs_div=fs)


def test_annual_results_match_the_report_and_wait_for_filing():
    rows = pd.DataFrame([
        account("매출액", "1,200", "1,000"), account("영업이익", "-30", "20"), account("자산총계", "500", "400"),
        account("매출액", "9", "1", fs="OFS"),
    ])
    annual = reports.annual_results(rows)["A"]
    assert annual["2019-12"] == ("20200330", pytest.approx(0.2), pytest.approx(-0.1))
    short = pd.DataFrame([account("매출액", "1,200", "1,000", span="2019.07.01 ~ 2019.12.31"),
                          account("자산총계", "500", "400")])
    assert math.isnan(reports.annual_results(short)["A"]["2019-12"][1])
    # 재무 원본이 나중에 접수된 정정본이면 실적은 그날부터 쓴다.
    late = {"2019-12": ("20200601", 0.2, -0.1)}
    events = reports.corp_events([report("20200330000001", "2019-12", "가")], late)
    assert math.isnan(events[0]["revenue_growth"]) and events[1]["revenue_growth"] == 0.2


def save_events(tmp_path, monkeypatch, rows):
    monkeypatch.setattr(prep, "OUT_DIR", tmp_path)
    table = pd.DataFrame(rows, columns=reports.EVENT_COLUMNS)
    for name in ("filed", "valid_until"):
        table[name] = pd.to_datetime(table[name])
    table.to_parquet(tmp_path / "reports.parquet", index=False)


def test_attach_starts_next_trading_day_and_expires(tmp_path, monkeypatch):
    save_events(tmp_path, monkeypatch, [
        ("000001", "2020-03-30", "2020-04-02", 0.3, 0.1, 0.0),
        ("000001", "2020-03-31", "2020-04-02", 0.5, 0.1, 0.0),
    ])
    days = pd.to_datetime(["2020-03-30", "2020-03-31", "2020-04-01", "2020-04-02", "2020-04-03"])
    frame = pd.DataFrame([(d, c) for d in days for c in ("000001", "000002")], columns=["date", "code"])
    reports.attach(frame)
    assert frame.code.tolist()[:2] == ["000001", "000002"]
    got = frame[frame.code == "000001"].text_change.to_numpy()
    np.testing.assert_array_equal(got, [np.nan, 0.3, 0.5, 0.5, np.nan])
    assert frame[frame.code == "000002"].text_change.isna().all()


def test_build_requires_every_company(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(prep, "OUT_DIR", tmp_path)
    monkeypatch.setattr(reports, "kosdaq_codes", lambda: pd.DataFrame(
        {"code": ["000001", "000002"], "isu_cd": ["000001", "000002"], "corp": ["A", "B"]}))
    monkeypatch.setattr(prep, "read_accounts", lambda: pd.DataFrame(
        [account("매출액", "1,200", "1,000"), account("자산총계", "500", "400")]))
    rows = [report("20190329000001", "2018-12", "가 나"), report("20200330000001", "2019-12", "가 다")]
    common.save_json(tmp_path / "raw/reports/A.json.gz", {"done": True, "reports": rows})
    with pytest.raises(ValueError, match="1개"):
        reports.build()
    assert reports.version() is None
    common.save_json(tmp_path / "raw/reports/B.json.gz", {"done": True, "reports": []})
    table = reports.build()
    assert set(table.code) == {"000001"} and table.text_change.iloc[-1] == pytest.approx(0.5)
    assert table.revenue_growth.iloc[-1] == pytest.approx(0.2) and reports.version()


def test_report_fields_work_in_expressions():
    text = "add(text_change, mul(revenue_growth, op_income_change))"
    assert report_fields(text) == set(reports.REPORT_FIELDS) and not report_fields("rank(close)")
    frame = pd.DataFrame({"date": pd.Timestamp("2020-04-01"), "code": ["000001", "000002"],
                          "text_change": [0.1, np.nan], "revenue_growth": [0.5, 0.5], "op_income_change": [0.2, 0.2]})
    score = evaluate_expression(text, frame, pd.Series(True, index=frame.index)).alpha_score
    assert score[0] == pytest.approx(0.2) and np.isnan(score[1])


def test_only_report_strategies_need_the_file_and_its_version(tmp_path, strategy_payload, monkeypatch):
    def market(period):
        frame = sample_market(period)
        frame["market"] = "KOSDAQ"
        return frame

    monkeypatch.setattr(research, "read_market", market)
    monkeypatch.setattr(prep, "OUT_DIR", tmp_path)
    empty = {"items": [], "series": {}, "commit": "sample"}
    old = parse_spec({**strategy_payload, "expression": "rank(op_income)", "universe": "kosdaq"})
    new = parse_spec({**strategy_payload, "expression": "neg(text_change)", "universe": "kosdaq"})
    with pytest.raises(ValueError, match="사업보고서 자료가 없습니다"):
        research.evaluate(new, "IS", empty)
    wrong = parse_spec({**strategy_payload, "expression": "neg(text_change)"})
    assert research.evaluate(wrong, "IS", empty)["status"] == "INCOMPLETE"

    rows = [(f"S{i:03}", f"{year}-03-30", f"{year + 1}-05-30", 0.9 - i / 50, 0.1, 0.0)
            for year in range(2014, 2022) for i in range(36)]
    save_events(tmp_path, monkeypatch, rows)
    before = research.evaluate(old, "IS", empty)
    result = research.evaluate(new, "IS", empty)
    assert "reports_version" not in before and result["reports_version"] == reports.version()
    assert result["data_version"] == before["data_version"]  # 공용 풀에서 함께 비교할 수 있다
    json.dumps(result)

    monkeypatch.setattr(pool, "research_version", lambda: "synthetic-1")
    good = lambda r: {**r, "status": "PASS"}
    save_events(tmp_path, monkeypatch, rows[:-1])
    with pytest.raises(ValueError, match="다시 판정"):
        pool.recheck(good(result), empty, new)
    if before["status"] == "PASS":
        pool.recheck(before, empty, old)
    else:
        with pytest.raises(ValueError, match="재검증"):
            pool.recheck(good(before), empty, old)