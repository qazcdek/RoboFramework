"""내려받은 상장폐지 목록 넣기.

@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기
"""

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from roboframework.collector.backfill import main
from roboframework.collector.delisted_import import (
    KIND_ROW_LIMIT,
    DelistedImportError,
    read_delisted_download,
)
from roboframework.market import Market
from roboframework.storage.backfill import DelistedCoverage, DelistedList

KR = Market.KR
NOW = datetime(2026, 12, 25, 9, 30, tzinfo=KR.timezone)

KRX_HEADER = (
    "종목코드,종목명,시장구분,증권구분,주식종류,상장일,폐지일,폐지사유,"
    "정리매매시작일,정리매매종료일,업종,액면가,상장주식수,이전상장 종목코드,이전상장 종목명"
)
KRX_ROWS = [
    # 엑셀이 지운 앞자리 0, 우선주, 스팩, 리츠, 외국주권은 남는다.
    "16170,카카오M,KOSDAQ,주권,보통주,2000/01/01,2018/09/18,피흡수합병,,,,500,100,,",
    "005257,녹십자홀딩스2우,KOSPI,주권,신형우선주,2000/01/01,2018/05/02,존속기간 만료,,,,5000,1,,",
    "215580,대우스팩3호,KOSDAQ,주권,보통주,2015/03/01,2018/03/27,상장예비심사 청구서 미제출,,,,100,1,,",
    "123456,예시리츠,KOSPI,부동산투자회사,보통주,2012/01/01,2017/07/03,존속기간 만료,,,,5000,1,,",
    "900010,예시외국기업,KOSDAQ,외국주권,보통주,2010/01/01,2019/11/01,감사의견 거절,,,,500,1,,",
    "000300,예시2016,KOSPI,주권,보통주,2000/01/01,2016/04/01,최종부도 발생,,,,5000,1,,",
    # 뺄 줄
    "232360,아스팩오일,KONEX,주권,보통주,2015/07/01,2017/10/16,지정자문인 계약 해지,,,,500,1,,",
    "04310213,솔고바이오 1WR,KOSDAQ,신주인수권증서,,2017/01/01,2017/02/01,,,,,,,,",
    "028740,경성전기,KOSPI,주권,,1956/03/03,1961/06/30,상장폐지유예기간종료,,,,,,,",
    "091990,셀트리온헬스케어,KOSDAQ,주권,보통주,2017/07/28,2018/02/08,유가증권시장 이전상장,,,,1000,1,091990,셀트리온헬스케어",
    "777777,예시해외,NYSE,주권,보통주,2010/01/01,2018/01/01,기타,,,,,,,",
    # 2020년 뒤도 둔다.
    "000001,예시2021,KOSPI,주권,보통주,2010/01/01,2021/03/02,해산 사유 발생,,,,,,,",
]


NYSE_ROW = next(row for row in KRX_ROWS if ",NYSE," in row)
OLD_ROW = next(row for row in KRX_ROWS if "1961/06/30" in row)


def write_krx(path: Path, encoding: str, rows: list[str] | None = None) -> Path:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    text = "\n".join([KRX_HEADER, *(KRX_ROWS if rows is None else rows)]) + "\n"
    path.write_bytes(text.encode(encoding))
    return path


KIND_HTML = """<html><head><meta http-equiv="Content-Type" content="text/html; charset=euc-kr"></head>
<body><table border="1">
<caption>상장폐지현황 (최대 3000건까지 다운로드 됩니다.)</caption>
<tr><th>번호</th><th>회사명</th><th>종목코드</th><th>폐지일자</th><th>폐지사유</th><th>비고</th></tr>
<tr><td>1</td><td>카카오M</td><td>16170</td><td>2018-09-18</td><td>피흡수합병</td><td></td></tr>
<tr><td>2</td><td>예시 &amp; 회사</td><td>051170</td><td>2018.06.29</td><td>감사의견 거절</td><td>-</td></tr>
<tr><td>3</td><td>코넥스에서옮김</td><td>222222</td><td>2018/12/20</td><td>상장폐지</td><td>코스닥시장 이전상장</td></tr>
<tr><td>4</td><td>옛회사</td><td>333333</td><td>2015-12-30</td><td>부도</td><td></td></tr>
</table></body></html>
"""


def test_krx_csv_in_euc_kr(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    result = read_delisted_download([write_krx(tmp_path / "krx.csv", "cp949")])
    symbols = [entry.symbol for entry in result.entries]
    assert symbols == ["000001", "000300", "005257", "016170", "123456", "215580", "900010"]
    assert result.read_rows == len(KRX_ROWS)
    assert result.dropped == {
        "before_2016": 1,
        "konex": 1,
        "moved_market": 1,
        "other_market": 1,
        "security_type": 1,
    }
    assert result.per_year == {2016: 1, 2017: 1, 2018: 3, 2019: 1, 2021: 1}
    assert (result.first_delisted_on, result.last_delisted_on) == (
        date(2016, 4, 1),
        date(2021, 3, 2),
    )
    assert result.partial_reasons == ()
    (file,) = result.files
    assert (file.format, file.encoding) == ("csv", "cp949")
    assert file.columns["symbol"] == "종목코드" and file.columns["market"] == "시장구분"
    assert result.warnings == ("krx.csv: 모르는 시장 이름 'NYSE'의 1줄을 뺐다",)
    kakao = next(entry for entry in result.entries if entry.symbol == "016170")
    assert (kakao.name, kakao.delisted_on) == ("카카오M", date(2018, 9, 18))
    assert result.notes["016170"] == {"market": "KOSDAQ", "reason": "피흡수합병"}


def test_krx_csv_in_utf8_with_bom(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    utf8 = read_delisted_download([write_krx(tmp_path / "krx.csv", "utf-8-sig")])
    euc = read_delisted_download([write_krx(tmp_path / "euc.csv", "cp949")])
    assert utf8.files[0].encoding == "utf-8"
    assert utf8.entries == euc.entries


def test_kind_html_xls(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    path = tmp_path / "상장폐지현황.xls"
    path.write_bytes(KIND_HTML.encode("cp949"))
    with pytest.raises(DelistedImportError, match="--no-market-column"):
        read_delisted_download([path])
    result = read_delisted_download([path], no_market_column=True)
    assert [(entry.symbol, entry.name, entry.delisted_on) for entry in result.entries] == [
        ("016170", "카카오M", date(2018, 9, 18)),
        ("051170", "예시 & 회사", date(2018, 6, 29)),
    ]
    assert result.dropped == {"before_2016": 1, "moved_market": 1}
    assert result.files[0].format == "html" and result.files[0].columns["name"] == "회사명"
    # 시장 열이 없으면 코넥스를 가리지 못했다고 알린다.
    assert len(result.warnings) == 1 and "코넥스" in result.warnings[0]
    assert result.partial_reasons == (
        "no_market_column:상장폐지현황.xls",
        "no_delisting_in:2016",
        "no_delisting_in:2017",
        "no_delisting_in:2019",
    )


@pytest.mark.parametrize(
    "value",
    [
        "2018-06-29",
        "2018/06/29",
        "2018.06.29",
        "2018. 6. 29",
        "2018. 6. 29.",
        "2018년 6월 29일",
        "20180629",
        "2018-06-29 00:00:00",
        "43280",
    ],
)
def test_date_shapes(tmp_path: Path, value: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    path = tmp_path / "one.csv"
    path.write_text(f"종목코드,종목명,폐지일\n51170,예시,{value}\n", encoding="utf-8")
    (entry,) = read_delisted_download([path], no_market_column=True).entries
    assert (entry.symbol, entry.delisted_on) == ("051170", date(2018, 6, 29))


@pytest.mark.parametrize("value", ["6/29/2018", "2018-13-01", "어제", ""])
def test_unreadable_date_stops_with_the_line(tmp_path: Path, value: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    path = tmp_path / "one.csv"
    path.write_text(f"종목코드,폐지일\n051170,2018-06-29\n051171,{value}\n", encoding="utf-8")
    with pytest.raises(DelistedImportError, match="one.csv:3"):
        read_delisted_download([path], no_market_column=True)


@pytest.mark.parametrize(
    ("value", "symbol"),
    [("5930", "005930"), ("5930.0", "005930"), ("A005930", "005930"), ("KR7005930003", "005930")],
)
def test_lost_zeros_and_other_code_shapes(tmp_path: Path, value: str, symbol: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    path = tmp_path / "one.csv"
    path.write_text(f"단축코드,폐지일자\n{value},2018-06-29\n", encoding="utf-8")
    entries = read_delisted_download([path], no_market_column=True).entries
    assert [entry.symbol for entry in entries] == [symbol]


def test_codes_given_twice(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    first = tmp_path / "2016-2017.csv"
    second = tmp_path / "2017-2019.csv"
    write_krx(first, "cp949", [KRX_ROWS[0].replace("2018/09/18", "2017/05/02")])
    # 기간이 겹쳐 같은 줄이 다시 들고, 카카오M의 코드는 다른 폐지일로 또 나온다.
    write_krx(second, "cp949", [KRX_ROWS[0], KRX_ROWS[1], KRX_ROWS[1]])
    result = read_delisted_download([first, second])
    assert [(entry.symbol, entry.delisted_on) for entry in result.entries] == [
        ("005257", date(2018, 5, 2)),
        ("016170", date(2018, 9, 18)),
    ]
    assert result.dropped == {"duplicate": 2}
    kakao, preferred = result.duplicates
    assert kakao.symbol == "016170" and "늦은 폐지일" in kakao.reason
    assert kakao.kept.startswith("2017-2019.csv:2") and kakao.dropped.startswith("2016-2017.csv:2")
    assert preferred.symbol == "005257" and "두 번" in preferred.reason
    assert result.read_rows == 4


def test_missing_column_names_what_was_seen(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    path = tmp_path / "wrong.csv"
    path.write_text("번호,회사명,날짜\n1,예시,2018-06-29\n", encoding="utf-8")
    with pytest.raises(DelistedImportError) as caught:
        read_delisted_download([path])
    message = str(caught.value)
    assert "종목코드" in message and "폐지일" in message
    assert "'번호', '회사명', '날짜'" in message


def test_real_excel_file_is_refused(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    path = tmp_path / "list.xlsx"
    path.write_bytes(b"PK\x03\x04" + b"\x00" * 40)
    with pytest.raises(DelistedImportError, match="CSV"):
        read_delisted_download([path])


def run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, object]]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    code = main(argv, clock=lambda: NOW)
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_command_writes_the_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    source = write_krx(tmp_path / "krx.csv", "cp949")
    data = tmp_path / "data"
    code, summary = run(["import-delisted", str(source), "--data-dir", str(data)], capsys)
    assert code == 0
    assert summary["kept"] == 7 and summary["read_rows"] == len(KRX_ROWS)
    assert summary["per_year"] == {"2016": 1, "2017": 1, "2018": 3, "2019": 1, "2021": 1}
    assert summary["partial"] is False
    assert (summary["first_delisted_on"], summary["last_delisted_on"]) == ("2016-04-01", "2021-03-02")
    assert summary["previous"] is None
    listed = DelistedList(data).read(KR)
    assert listed is not None
    assert summary["written"] == str(DelistedList(data).path(KR))
    assert [entry.symbol for entry in listed.entries] == [
        "000001",
        "000300",
        "005257",
        "016170",
        "123456",
        "215580",
        "900010",
    ]
    header = DelistedList(data).path(KR).read_text(encoding="utf-8").splitlines()[0]
    assert header == "symbol,delisted_on,name,asset_class,market,reason"


def test_command_dry_run_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    source = write_krx(tmp_path / "krx.csv", "cp949")
    data = tmp_path / "data"
    code, summary = run(
        ["import-delisted", str(source), "--data-dir", str(data), "--dry-run"], capsys
    )
    assert code == 0 and summary["dry_run"] is True and summary["written"] is None
    assert summary["kept"] == 7
    assert not data.exists()


def test_command_replaces_only_when_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    data = tmp_path / "data"
    path = DelistedList(data).path(KR)
    path.parent.mkdir(parents=True)
    old = "symbol,delisted_on\n051170,2018-06-29\n"
    path.write_text(old, encoding="utf-8")
    source = write_krx(tmp_path / "krx.csv", "cp949")

    code, summary = run(["import-delisted", str(source), "--data-dir", str(data)], capsys)
    assert code == 1 and "--replace" in str(summary["error"])
    assert path.read_text(encoding="utf-8") == old

    code, summary = run(
        ["import-delisted", str(source), "--data-dir", str(data), "--dry-run"], capsys
    )
    assert code == 0 and path.read_text(encoding="utf-8") == old

    code, summary = run(
        ["import-delisted", str(source), "--data-dir", str(data), "--replace"], capsys
    )
    assert code == 0
    previous = path.with_name("delisted.20261225T093000.csv")
    assert summary["previous"] == str(previous)
    assert previous.read_text(encoding="utf-8") == old
    listed = DelistedList(data).read(KR)
    assert listed is not None and len(listed.entries) == 7


def test_command_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    data = tmp_path / "data"
    wrong = tmp_path / "wrong.csv"
    wrong.write_text("번호,회사명\n1,예시\n", encoding="utf-8")
    code, summary = run(["import-delisted", str(wrong), "--data-dir", str(data)], capsys)
    assert code == 1 and "본 열" in str(summary["error"])
    empty = write_krx(tmp_path / "old.csv", "cp949", [OLD_ROW])
    code, summary = run(["import-delisted", str(empty), "--data-dir", str(data)], capsys)
    assert code == 1 and summary["kept"] == 0 and summary["written"] is None
    assert not data.exists()
    with pytest.raises(SystemExit):
        main(["import-delisted", "--data-dir", str(data)])
    with pytest.raises(SystemExit):
        main(["merge", str(wrong), "--data-dir", str(data), "--source-dir", str(tmp_path)])


def test_command_records_full_coverage(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    source = write_krx(tmp_path / "krx.csv", "cp949")
    data = tmp_path / "data"
    code, _ = run(["import-delisted", str(source), "--data-dir", str(data)], capsys)
    assert code == 0
    listed = DelistedList(data).read(KR)
    assert listed is not None
    assert listed.coverage == DelistedCoverage(
        first_delisted_on=date(2016, 4, 1), last_delisted_on=date(2021, 3, 2), partial=False
    )


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        # 2017년의 폐지가 없다(그해를 받지 않았다).
        ([row for row in KRX_ROWS if "2017/" not in row.split(",")[6]], "no_delisting_in:2017"),
        # KOSDAQ만 골라 받았다.
        ([row for row in KRX_ROWS if ",KOSPI," not in row], "no_market:KOSPI"),
    ],
)
def test_partial_list_needs_the_partial_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], rows: list[str], reason: str
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    source = write_krx(tmp_path / "krx.csv", "cp949", rows)
    data = tmp_path / "data"
    code, summary = run(["import-delisted", str(source), "--data-dir", str(data)], capsys)
    assert code == 1 and "--partial" in str(summary["error"])
    assert reason in summary["partial_reasons"]  # type: ignore[operator]
    assert summary["partial"] is True and not data.exists()

    code, summary = run(
        ["import-delisted", str(source), "--data-dir", str(data), "--partial"], capsys
    )
    assert code == 0
    listed = DelistedList(data).read(KR)
    assert listed is not None and listed.coverage.partial
    assert reason in listed.coverage.reasons


def test_file_at_the_kind_row_limit_is_partial(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    filler = [
        f"{100000 + number:06d},채움{number},KOSDAQ,주권,보통주,2010/01/01,"
        f"{2016 + number % 4}/06/01,기타,,,,,,,"
        for number in range(KIND_ROW_LIMIT - len(KRX_ROWS))
    ]
    source = write_krx(tmp_path / "krx.csv", "cp949", [*KRX_ROWS, *filler])
    result = read_delisted_download([source])
    assert result.files[0].read_rows == KIND_ROW_LIMIT
    assert result.partial_reasons == ("row_limit:krx.csv",)
    one_less = write_krx(tmp_path / "less.csv", "cp949", [*KRX_ROWS, *filler[1:]])
    assert read_delisted_download([one_less]).partial_reasons == ()


def test_file_without_market_column_needs_its_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    lines = ["종목코드,종목명,폐지일"] + [
        f"{51170 + year},회사{year},{year}-06-01" for year in range(2016, 2020)
    ]
    source = tmp_path / "kind.csv"
    source.write_text("\n".join(lines) + "\n", encoding="utf-8")
    data = tmp_path / "data"
    code, summary = run(["import-delisted", str(source), "--data-dir", str(data)], capsys)
    assert code == 1 and "--no-market-column" in str(summary["error"])
    assert not data.exists()

    code, summary = run(
        ["import-delisted", str(source), "--data-dir", str(data), "--no-market-column"], capsys
    )
    assert code == 0 and summary["partial_reasons"] == ["no_market_column:kind.csv"]
    listed = DelistedList(data).read(KR)
    assert listed is not None and listed.coverage.partial
    assert listed.coverage.reasons == ("no_market_column:kind.csv",)


def test_broken_csv_stops_with_the_reason(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    source = tmp_path / "broken.csv"
    source.write_text(
        "종목코드,종목명,시장구분,폐지일\n051170,\"" + "가" * 200_000 + "\",KOSPI,2018-06-29\n",
        encoding="utf-8",
    )
    with pytest.raises(DelistedImportError, match="broken.csv:.*CSV로 읽지 못했다"):
        read_delisted_download([source])


def test_unknown_market_names_are_warned(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기"""
    source = write_krx(
        tmp_path / "krx.csv",
        "cp949",
        [*KRX_ROWS, NYSE_ROW.replace("777777", "777778"), KRX_ROWS[0].replace("KOSDAQ", "")],
    )
    result = read_delisted_download([source])
    assert result.dropped["other_market"] == 3
    assert result.warnings == (
        "krx.csv: 모르는 시장 이름 ''의 1줄을 뺐다",
        "krx.csv: 모르는 시장 이름 'NYSE'의 2줄을 뺐다",
    )
