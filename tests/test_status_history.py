import pandas as pd
import pytest

from data import common, dart, status_history as sh

DAYS = pd.bdate_range("2014-01-02", periods=40)


def prices(code="000001", market="KOSPI", stopped=(), last=None, managed=pd.NA):
    days = DAYS[: last if last is not None else len(DAYS)]
    return pd.DataFrame({
        "date": days, "code": code, "isu_cd": code, "market": market,
        "is_managed": pd.array([managed] * len(days), dtype="boolean"),
        "traded": [i not in stopped for i in range(len(days))],
    })


def kind(*rows, market="KOSPI"):
    frame = pd.DataFrame(rows, columns=["time", "isu_cd", "title"])
    frame["time"] = pd.to_datetime(frame["time"])
    frame["kind"], frame["market"] = frame["title"].map(sh._kind_of), market
    return frame


def filings(*rows):
    frame = pd.DataFrame(rows, columns=["time", "isu_cd", "title"])
    frame["time"] = pd.to_datetime(frame["time"])
    return frame


def flagged(out, column, code="000001"):
    part = out[out["code"] == code].reset_index(drop=True)
    return part.index[part[column].fillna(False).astype(bool)].tolist()


OTHER = prices("999999")  # 마지막 거래일까지 시세가 있는 종목


def test_managed_runs_from_next_trading_day_until_release():
    out = sh.build(prices(), kind(
        (DAYS[3] + pd.Timedelta("18:22:00"), "000001", "관리종목지정"),
        (DAYS[5], "000001", "관리종목지정사유변경"),
        (DAYS[6], "000001", "관리종목지정사유일부해제(자본잠식)"),
        (DAYS[8], "000001", "관리종목지정해제"),
    ), filings())
    assert flagged(out, "is_managed") == [4, 5, 6, 7, 8]
    assert out["is_managed"].notna().all()


def test_managed_titles_that_are_not_a_release_or_common_stock():
    found = sh.managed_intervals(kind(
        ("2013-03-29", "000001", "관리종목지정(매매거래정지 및 정지해제)"),
        ("2013-03-29", "000002", "관리종목지정(녹십자홀딩스2우선주)"),
        ("2013-03-29", "000003", "ETF 관리종목 지정"),
        ("2013-03-29", "000004", "관리종목지정해제"),
        ("2013-03-29", "000005", "관리종목지정(종류주식의 거래량 요건 미달)"),
    ))
    assert found == [("000001", pd.Timestamp("2013-03-29"), None)]


@pytest.mark.parametrize("title,expected", [
    ("[정정]상장폐지[정]", "delisted"),
    ("상장폐지기준 적용 유예", "managed"),
    ("매매거래정지및정지해제(관리종목지정)", "halt"),
    ("관리종목지정(매매거래정지 및 정지해제)", "managed"),
    ("기업설명회", None),
])
def test_kind_ignores_reason_and_correction_mark(title, expected):
    assert sh._kind_of(title) == expected


def test_managed_starts_from_reason_change_without_designation():
    out = sh.build(prices(), kind((DAYS[3], "000001", "관리종목 사유변경")), filings())
    assert flagged(out, "is_managed") == list(range(4, 40))


def test_kosdaq_keeps_krx_flag_and_unknown():
    frame = pd.concat([prices("000001", "KOSDAQ", managed=True), prices("000002", "KOSDAQ")])
    out = sh.build(frame, kind(), filings())
    assert out.loc[out.code == "000001", "is_managed"].all()
    assert out.loc[out.code == "000002", "is_managed"].isna().all()


def test_halt_needs_a_filing_or_a_long_gap():
    short = prices("000001", stopped=(5, 6))
    filed = prices("000002", stopped=(5, 6, 20))
    late = prices("000003", stopped=(5, 6, 7))
    long = prices("000004", stopped=range(5, 18))
    before = prices("000005", stopped=(0, 1))
    preferred = prices("000006", stopped=(5, 6))
    title = "매매거래정지 및 정지해제(중요내용공시)"
    out = sh.build(pd.concat([short, filed, late, long, before, preferred]), kind(
        (DAYS[4], "000002", title), (DAYS[6], "000003", title), ("2013-12-20", "000005", title),
        (DAYS[4], "000006", "매매거래정지 및 정지해제(가나다1우선주)"),
    ), filings())
    assert flagged(out, "halted", "000001") == []
    assert flagged(out, "halted", "000002") == [5, 6]
    assert flagged(out, "halted", "000003") == [6, 7]  # 공시 전날은 소급하지 않는다
    assert flagged(out, "halted", "000004") == [15, 16, 17]  # 길어질 것을 미리 알지 못한다
    assert flagged(out, "halted", "000005") == [0, 1]
    assert flagged(out, "halted", "000006") == []


def test_kosdaq_filing_fills_days_hidden_by_other_section():
    # 소속부가 투자주의환기종목으로 바뀌면 KRX 값은 False가 된다.
    def run(krx, *rows):
        frame = prices(market="KOSDAQ")
        frame["is_managed"] = pd.array([i in krx for i in range(40)], dtype="boolean")
        out = sh.build(frame, kind(*((DAYS[i], "000001", title) for i, title in rows), market="KOSDAQ"), filings())
        return flagged(out, "is_managed")
    designated, released = (3, "관리종목지정"), (20, "관리종목 해제")
    assert run(range(4, 10), designated, released) == list(range(4, 21))
    # 시세 첫날 이미 관리종목이면 지정 공시가 없어도 해제될 때까지 이어진다.
    assert run(range(0, 5), released) == list(range(0, 21))
    # KRX가 관리종목이라고 한 날은 공시가 없어도 지우지 않는다.
    assert run(range(4, 10)) == list(range(4, 10))


def test_managed_does_not_carry_over_to_relisting():
    frame = prices().drop(index=range(10, 20))
    def run(day, *more):
        return flagged(sh.build(pd.concat([frame, OTHER]), kind((DAYS[day], "000001", "관리종목지정"), *more), filings()),
                       "is_managed")
    assert run(5) == [6, 7, 8, 9]
    assert run(9) == []  # 마지막 거래일에 나온 지정
    assert run(22) == list(range(13, 30))  # 재상장 뒤의 지정 (행 번호는 빠진 10일만큼 앞)


def relisted(market="KOSPI", managed=pd.NA):
    """거래일 10~19의 시세가 없는 종목. 행 번호 10이 거래일 20이다."""
    return pd.concat([prices(market=market, managed=managed).drop(index=range(10, 20)), OTHER])


@pytest.mark.parametrize("market", ["KOSPI", "KOSDAQ"])
def test_new_designation_after_relisting_is_kept(market):
    notices = kind((DAYS[5], "000001", "관리종목지정"), (DAYS[22], "000001", "관리종목지정"), market=market)
    out = sh.build(relisted(market, False), notices, filings())
    assert flagged(out, "is_managed") == [6, 7, 8, 9, *range(13, 30)]


@pytest.mark.parametrize("market,title", [("KOSPI", "상장폐지"), ("KOSDAQ", "정리매매 개시")])
def test_liquidation_does_not_carry_over_to_relisting(market, title):
    def run(*days):
        rows = [(DAYS[d], "000001", title) for d in days]
        found = (kind(*rows), filings()) if market == "KOSPI" else (kind(), filings(*rows))
        return flagged(sh.build(relisted(market, False), *found), "liquidating")
    assert run(9) == []
    assert run(5) == [6, 7, 8, 9]  # 7일을 채우지 못해도 재상장 뒤로 넘기지 않는다
    assert run(5, 22) == [6, 7, 8, 9, *range(13, 20)]


def test_halt_does_not_carry_over_to_relisting():
    frame = pd.concat([prices(stopped=(8, 9, 20, 21)).drop(index=range(10, 20)), OTHER])
    out = sh.build(frame, kind((DAYS[8], "000001", "매매거래정지및정지해제(중요내용공시)")), filings())
    assert flagged(out, "halted") == [8, 9]


def test_filings_apply_only_to_their_market():
    notice = (DAYS[3], "000001", "관리종목지정")
    kosdaq = prices(market="KOSDAQ", managed=False)
    assert flagged(sh.build(kosdaq, kind(notice), filings()), "is_managed") == []
    assert flagged(sh.build(prices(), kind(notice, market="KOSDAQ"), filings()), "is_managed") == []


@pytest.mark.parametrize("market,title,expected", [
    ("KOSPI", "매매거래정지및정지해제(중요내용공시)", [5]),
    ("KOSPI", "매매거래정지및정지해제(매매거래정지 해제)", []),
    ("KOSDAQ", "주권매매거래정지(투자자 보호)", [5]),
    ("KOSDAQ", "주권매매거래정지해제(감자 주권 변경상장)", []),
    ("KOSDAQ", "기타시장안내(상장폐지결정 및 주권매매거래정지의 해제)", []),
])
def test_release_filing_is_not_a_halt(market, title, expected):
    notice = (DAYS[4], "000001", title)
    found = (kind(notice), filings()) if market == "KOSPI" else (kind(), filings(notice))
    assert flagged(sh.build(prices(market=market, stopped=(5,)), *found), "halted") == expected


def test_kospi_liquidation_is_the_final_trading_after_delisting_filing():
    ended = prices("000001", stopped=(10, 11, 12), last=20)
    merged = prices("000002", stopped=(10, 11), last=12)
    out = sh.build(pd.concat([ended, merged, OTHER]), kind(
        (DAYS[11], "000001", "상장폐지"), (DAYS[9], "000002", "상장폐지"),
        (DAYS[9], "999999", "상장폐지(가나다1우선주)"),
    ), filings())
    assert flagged(out, "liquidating") == list(range(13, 20))
    assert flagged(out, "liquidating", "000002") == []
    assert flagged(out, "liquidating", "999999") == []


def test_kospi_liquidation_does_not_need_to_know_the_end():
    out = sh.build(prices(), kind((DAYS[9], "000001", "상장폐지")), filings())
    assert flagged(out, "liquidating") == list(range(10, 17))


def test_later_data_never_changes_earlier_flags():
    frame = pd.concat([
        prices("000001", stopped=(10, 11, 14), last=22), prices("000002", stopped=range(5, 25)),
        prices("000003", "KOSDAQ", stopped=(*range(5, 10), 12, *range(15, 40)), managed=False),
        prices("000004", stopped=(3, 4)),
    ])
    notices = kind(
        (DAYS[4], "000001", "관리종목지정"), (DAYS[11], "000001", "상장폐지"),
        (DAYS[8], "000002", "매매거래정지 및 정지해제(중요내용공시)"),
        (DAYS[6], "000004", "관리종목지정"), (DAYS[20], "000004", "관리종목지정해제"),
    )
    kosdaq = filings(
        (DAYS[5], "000003", "주권매매거래정지"), (DAYS[9], "000003", "정리매매 개시"),
        (DAYS[14], "000003", "기타시장안내(정리매매 보류 관련)"),
    )
    full = sh.build(frame, notices, kosdaq).set_index(["date", "code"])
    assert full[sh.FLAGS].any().all()
    for day in DAYS:
        known = sh.build(frame[frame["date"] <= day], notices[notices["time"] <= day],
                         kosdaq[kosdaq["time"] <= day]).set_index(["date", "code"])
        pd.testing.assert_frame_equal(known, full.loc[known.index])


def test_kosdaq_liquidation_stops_when_suspended():
    frame = pd.concat([prices("000001", "KOSDAQ", stopped=range(5, 10)),
                       prices("000002", "KOSDAQ", stopped=(*range(5, 10), *range(13, 40)))])
    opened = "주권매매거래정지해제              (상장폐지에 따른 정리매매 개시)"
    out = sh.build(frame, kind(), filings(
        (DAYS[9], "000001", opened), (DAYS[9], "000002", opened),
        (DAYS[12], "000002", "기타시장안내(정리매매 보류 관련)"),
    ))
    assert flagged(out, "liquidating") == list(range(10, 17))
    assert flagged(out, "liquidating", "000002") == [10, 11, 12]


def test_kosdaq_liquidation_boundaries_on_weekdays_and_weekends():
    saturday = pd.Timestamp("2014-01-04")  # DAYS[1]은 금요일, DAYS[2]는 월요일
    def run(*rows, stopped=()):
        out = sh.build(prices(market="KOSDAQ", stopped=stopped), kind(),
                       filings(*((when, "000001", title) for when, title in rows)))
        return flagged(out, "liquidating")
    opened, held = "정리매매 개시", "기타시장안내(정리매매 보류 관련)"
    assert run((DAYS[1], opened)) == run((saturday, opened)) == list(range(2, 9))
    # 보류 공시일까지 포함하고, 주말 공시는 그 전 금요일(DAYS[6])까지다.
    assert run((DAYS[1], opened), (DAYS[6], held)) == [2, 3, 4, 5, 6]
    assert run((DAYS[1], opened), (saturday + pd.Timedelta(days=7), held)) == [2, 3, 4, 5, 6]
    # 공시 뒤 10거래일 안에 거래가 시작돼야 한다.
    for when in (DAYS[1], saturday):
        assert run((when, opened), stopped=range(2, 11)) == list(range(11, 18))
        assert run((when, opened), stopped=range(2, 12)) == []


def write_xls(path, rows):
    cells = lambda row: "".join(f"<td>{c}</td>" for c in row)
    path.write_bytes(("<table>" + "".join(f"<tr>{cells(r)}</tr>" for r in rows) + "</table>").encode("cp949"))


def test_read_kind_merges_pages_and_reports_gaps(tmp_path):
    row = lambda no, filer=sh.KOSPI_FILER: (no, "2016-08-31 18:22", "한진해운", "117930", "관리종목지정", filer)
    write_xls(tmp_path / "a.xls", [("번호", "시간", "회사명", "종목코드", "공시제목", "제출인"), row(3), row(2)])
    write_xls(tmp_path / "mixed.xls", [row(9), row(8, sh.KOSDAQ_FILER)])
    found = sh.read_kind(tmp_path)
    assert found["no"].tolist() == [2, 3] and found["isu_cd"].eq("117930").all()
    assert "KOSPI managed 2016: 1건 누락" in sh.missing_kind(found)
    assert "KOSPI managed 2015: 파일 없음" in sh.missing_kind(found)
    write_xls(tmp_path / "b.xls", [row(1), row(2)])
    assert not [p for p in sh.missing_kind(sh.read_kind(tmp_path)) if p.startswith("KOSPI managed 2016")]
    (tmp_path / "c.xls").write_bytes(b"<html></html>")
    with pytest.raises(ValueError):
        sh.read_kind(tmp_path)


def test_collect_dart_keeps_kosdaq_and_rejects_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)

    def reply(total):
        def call(endpoint, **params):
            number = f"{params['bgn_de']}{params['page_no']}"
            rows = [{"rcept_no": number + n, "flr_nm": f, "stock_code": "", "corp_code": "C",
                     "rcept_dt": params["bgn_de"], "report_nm": "주권매매거래정지"}
                    for n, f in (("a", sh.KOSDAQ_FILER), ("b", sh.KOSPI_FILER))]
            body = {"status": "000", "total_page": 2, "total_count": total, "list": rows}
            return type("Response", (), {"json": lambda self: body})()
        return call

    monkeypatch.setattr(dart, "call", reply(4))
    rows = sh.collect_dart()
    assert len(rows) == 48 * 2 and common.load_json(sh._dart_path()) == rows
    assert sh.dart_frame(rows, {"000001": "C"})["isu_cd"].eq("000001").all()
    monkeypatch.setattr(dart, "call", reply(5))
    with pytest.raises(common.ApiError):
        sh.collect_dart()


def test_main_keeps_old_result_when_kind_is_incomplete(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(common, "RAW_DIR", tmp_path)
    monkeypatch.setattr(sh, "KIND_FROM", {("KOSPI", "managed"): 2024, ("KOSDAQ", "managed"): 2024})
    monkeypatch.setattr(sh.prep, "load", lambda *args: prices())
    monkeypatch.setattr(dart, "corp_codes", dict)
    folder, kosdaq = tmp_path / "status" / "kind", tmp_path / "status" / "kind_kosdaq"
    folder.mkdir(parents=True)
    kosdaq.mkdir()
    common.save_json(sh._dart_path(), [
        {"stock_code": "000001", "corp_code": "C", "rcept_dt": "20140110", "report_nm": "주권매매거래정지"}])
    row = lambda no, filer=sh.KOSPI_FILER: (no, "2024-03-04 18:22", "가나다", "000001", "관리종목지정", filer)
    result = tmp_path / "status" / "status.csv"
    result.write_text("이전 결과", encoding="utf-8")

    write_xls(folder / "a.xls", [row(2), row(1)])
    write_xls(kosdaq / "a.xls", [row(3, sh.KOSDAQ_FILER), row(1, sh.KOSDAQ_FILER)])
    with pytest.raises(ValueError):
        sh.main()
    assert capsys.readouterr().out == "KIND 확인 필요: KOSDAQ managed 2024: 1건 누락\n"
    assert result.read_text(encoding="utf-8") == "이전 결과"

    write_xls(kosdaq / "b.xls", [row(2, sh.KOSDAQ_FILER)])
    assert sh.main() == result
    assert result.read_text(encoding="utf-8").startswith("date,code,is_managed,halted,liquidating")
