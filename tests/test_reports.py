import io
import math
import time
import zipfile

import numpy as np
import pandas as pd
import pytest

from contracts import parse_spec
from data import common, dart, prep, reports
from expr import evaluate_expression, report_fields
from registry import research
from tests.sample import sample_market
from translator.drafts import DraftStore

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


BODY = "<SECTION-1><TITLE>II. 사업의 내용</TITLE>{}</SECTION-1>"


def test_originals_are_kept_and_errors_are_told_apart(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    good = archive(**{"1_00760": BODY.format("첨부"), "1": BODY.format("본문")})
    replies = iter([
        good,
        b"<result><status>014</status><message>none</message></result>",
        b"<result><status>020</status><message>limit</message></result>",
        b"PK broken",
        good[:40] + bytes(20) + good[60:],
    ])
    monkeypatch.setattr(dart, "call", lambda *a, **k: Reply(next(replies)))
    assert reports.fetch_original("1") and reports.fetch_original("1")  # 두 번째는 다시 받지 않는다
    assert reports.read_business(reports._archive("1")) == "본문"
    assert not reports.fetch_original("2")
    with pytest.raises(reports.ServiceError, match="020"):
        reports.fetch_original("3")
    for no in ("4", "5"):
        with pytest.raises(common.ApiError, match="손상") as error:
            reports.fetch_original(no)
        assert not isinstance(error.value, reports.ServiceError)
    assert [p.name for p in (tmp_path / "reports/zip").iterdir()] == ["1.zip"]


def test_editor_notes_are_not_text():
    note = "<INSERTION><COMMENT>◆click◆『수주상황』 삽입</COMMENT><LIBRARYLIST>11011#*_수주상황.dsl</LIBRARYLIST></INSERTION>"
    assert reports.extract_business(BODY.format(note + "<P>본문</P>")) == "본문"
    assert reports.extract_business(BODY.format(note)) is None


def collecting(tmp_path, monkeypatch, corps, fetch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    monkeypatch.setattr(reports, "kosdaq_codes", lambda: pd.DataFrame({"corp": corps}))
    monkeypatch.setattr(reports, "fetch_list", lambda corp: [
        dict(rcept_no=corp, filed="20200330", period="2019-12", corrected=False)])
    monkeypatch.setattr(reports, "fetch_original", fetch)


def test_collection_skips_a_damaged_file_and_resumes(tmp_path, monkeypatch):
    asked, broken = [], {"B"}

    def fetch(no):
        asked.append(no)
        if no in broken:
            raise common.ApiError("손상된 압축 파일")
        return True

    collecting(tmp_path, monkeypatch, ["A", "B", "C"], fetch)
    first = reports.collect(workers=1)
    assert first["corps"] == 2 and list(first["failed"]) == ["B"]
    with pytest.raises(ValueError, match="1개"):
        reports.build(workers=1)
    asked.clear(), broken.clear()
    assert reports.collect(workers=1)["corps"] == 3 and asked == ["B"]


@pytest.mark.parametrize("error", [reports.ServiceError("020"), common.ApiError("연결 오류")])
def test_collection_stops_when_every_company_would_fail(tmp_path, monkeypatch, error):
    asked = []

    def fetch(no):
        asked.append(no)
        time.sleep(0.005)
        raise error

    collecting(tmp_path, monkeypatch, [f"{i:03}" for i in range(200)], fetch)
    with pytest.raises(common.ApiError):
        reports.collect(workers=1)
    assert len(asked) < 200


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
    folder = tmp_path / "raw/reports"
    listed = [report("20190329000001", "2018-12", None), report("20200330000001", "2019-12", None)]
    common.save_json(folder / "A.json.gz", {"reports": [{**r, "original": True} for r in listed]})
    (folder / "zip").mkdir()
    for r, text in zip(listed, ("가 나", "가 다")):
        (folder / "zip" / f"{r['rcept_no']}.zip").write_bytes(archive(**{r["rcept_no"]: BODY.format(text)}))
    with pytest.raises(ValueError, match="1개"):
        reports.build()
    assert not reports.output_path().exists()
    common.save_json(folder / "B.json.gz", {"reports": [{**report("20200330000002", "2019-12", None), "original": False}]})
    table = reports.build(workers=1)
    known = table[table.code == "000001"]
    assert known.text_change.iloc[-1] == pytest.approx(0.5) and known.revenue_growth.iloc[-1] == pytest.approx(0.2)
    assert table[table.code == "000002"].text_change.isna().all()
    # 병렬로 계산해도 같다.
    pd.testing.assert_frame_equal(reports.build(workers=2), table)


def test_report_fields_work_in_expressions():
    text = "add(text_change, mul(revenue_growth, op_income_change))"
    assert report_fields(text) == set(reports.REPORT_FIELDS) and not report_fields("rank(close)")
    frame = pd.DataFrame({"date": pd.Timestamp("2020-04-01"), "code": ["000001", "000002"],
                          "text_change": [0.1, np.nan], "revenue_growth": [0.5, 0.5], "op_income_change": [0.2, 0.2]})
    score = evaluate_expression(text, frame, pd.Series(True, index=frame.index)).alpha_score
    assert score[0] == pytest.approx(0.2) and np.isnan(score[1])


def test_report_strategies_need_the_file_and_kosdaq(strategy_payload, monkeypatch):
    def market(period):
        frame = sample_market(period)
        frame["market"] = "KOSDAQ"
        return frame

    monkeypatch.setattr(research, "read_market", market)
    empty = {"items": [], "series": {}, "commit": "sample"}
    new = parse_spec({**strategy_payload, "expression": "neg(text_change)", "universe": "kosdaq"})
    missing = research.evaluate(new, "IS", empty)
    assert missing["status"] == "INCOMPLETE" and "reports.parquet" in missing["message"]
    wrong = parse_spec({**strategy_payload, "expression": "neg(text_change)"})
    assert research.evaluate(wrong, "IS", empty)["message"] == reports.KOSDAQ_ONLY

    def with_reports(period):
        frame = market(period)
        frame["text_change"] = frame.code.rank(method="dense") / 100
        return frame.assign(revenue_growth=0.1, op_income_change=0.0)

    monkeypatch.setattr(research, "read_market", with_reports)
    result = research.evaluate(new, "IS", empty)
    assert result["metrics"] and result["excess"]


def test_drafts_reject_other_universes(tmp_path, strategy_payload):
    drafts = DraftStore(tmp_path / "test.db", "alice")
    drafts.initialize()
    spec = {**strategy_payload, "expression": "neg(text_change)", "universe": "all"}
    with pytest.raises(ValueError, match="코스닥"):
        drafts.save("one", spec, None)
    assert drafts.save("one", {**spec, "universe": "kosdaq"}, None)["status"] == "pending"


def test_reports_are_part_of_the_single_data_version(tmp_path, monkeypatch):
    rows = [("000001", "2020-03-30", "2021-04-24", 0.3, 0.1, 0.0)]
    monkeypatch.setattr(common, "RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(prep, "OUT_DIR", tmp_path)
    without = research.research_version()
    save_events(tmp_path, monkeypatch, rows)
    first, key = research.research_version(), research._market_key()
    frame = pd.DataFrame({"date": pd.to_datetime(["2020-03-30", "2020-03-31"]), "code": "000001"})
    frame.attrs["data_version"] = prep.data_version()
    monkeypatch.setattr(research, "load_market", lambda *a, **k: frame.copy())
    got = research.read_market("IS")
    assert got.attrs["data_version"] == first != without
    np.testing.assert_array_equal(got.text_change, [np.nan, 0.3])
    save_events(tmp_path, monkeypatch, [(*rows[0][:3], 0.4, 0.1, 0.0)])
    assert research.research_version() != first and research._market_key() != key
