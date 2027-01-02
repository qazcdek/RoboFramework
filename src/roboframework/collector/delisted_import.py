"""사람이 내려받은 상장폐지 목록 파일(KRX 정보데이터시스템 CSV, KIND의 HTML 표 .xls)을 읽는다.

@doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기
"""

import csv
import io
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path

from roboframework.market import AssetClass
from roboframework.storage.backfill import DelistedEntry

_FIRST_DAY = date(2016, 1, 1)
_COVERED_YEARS = range(2016, 2020)
# KIND가 한 번에 내려주는 줄 수의 상한. 정확히 이만큼이면 잘렸을 수 있다.
# @doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기
KIND_ROW_LIMIT = 3000
_NEEDED_MARKETS = ("KOSPI", "KOSDAQ")
_HEADER_SEARCH_ROWS = 10
_ENCODINGS = ("utf-8-sig", "cp949")
_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0"

# 뜻마다 받는 머리글 이름. 빈칸과 괄호 안의 글을 지운 뒤 견준다.
_EXACT = {
    "symbol": ("단축코드", "종목코드", "코드"),
    "delisted_on": ("폐지일", "폐지일자", "상장폐지일", "상장폐지일자"),
    "name": ("종목명", "회사명", "기업명", "한글종목명", "종목약명", "한글종목약명"),
    "market": ("시장구분", "시장", "시장명"),
    "reason": ("폐지사유", "상장폐지사유", "사유"),
    "group": ("증권구분", "증권그룹"),
    "note": ("비고",),
}
_REQUIRED = ("symbol", "delisted_on")
_MEANINGS = {"symbol": "종목코드", "delisted_on": "폐지일"}

_MARKETS = {
    "KOSPI": "KOSPI",
    "유가증권": "KOSPI",
    "유가증권시장": "KOSPI",
    "유가": "KOSPI",
    "STK": "KOSPI",
    "KOSDAQ": "KOSDAQ",
    "코스닥": "KOSDAQ",
    "코스닥시장": "KOSDAQ",
    "KSQ": "KOSDAQ",
    "KONEX": "KONEX",
    "코넥스": "KONEX",
    "코넥스시장": "KONEX",
    "KNX": "KONEX",
}
# 원주가의 주식시세에 없는 증권 구분.
_OTHER_SECURITIES = ("신주인수권", "수익증권", "ETF", "ETN", "ELW", "주식워런트", "상장지수")
_MOVED = "이전상장"

_SPACES = re.compile(r"\s+")
_BRACKETS = re.compile(r"[(\[（].*?[)\]）]")
_YMD = re.compile(r"(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})\s*[.일]?")
_TIME = re.compile(r"\s+\d{1,2}:\d{2}(:\d{2})?$")
_COMPACT = re.compile(r"\d{8}")
_SERIAL = re.compile(r"(\d{5})(\.0+)?")
_STANDARD = re.compile(r"KR7(\d{6})\d{3}")
_NUMBER = re.compile(r"(\d{1,6})(\.0+)?")
_SIX = re.compile(r"\d{6}")
_EXCEL_EPOCH = date(1899, 12, 30)
_SERIAL_RANGE = (36526, 73050)  # 2000-01-01 ~ 2099-12-31


class DelistedImportError(ValueError):
    """받은 파일을 읽을 수 없다. 메시지는 사용자가 볼 까닭이다.

    @doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class DownloadedFile:
    """읽은 파일 하나의 모양.

    @doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기
    """

    name: str
    format: str
    encoding: str
    columns: dict[str, str]
    read_rows: int


@dataclass(frozen=True, slots=True, kw_only=True)
class DuplicateCode:
    """같은 종목 코드가 두 번 나온 것. kept와 dropped는 `<파일>:<줄> <이름> <폐지일>`이다.

    @doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기
    """

    symbol: str
    kept: str
    dropped: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class DelistedImport:
    """받은 파일에서 남긴 폐지 종목과 요약.

    @doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기
    """

    entries: tuple[DelistedEntry, ...]
    notes: dict[str, dict[str, str]]
    files: tuple[DownloadedFile, ...]
    read_rows: int
    dropped: dict[str, int]
    per_year: dict[int, int]
    duplicates: tuple[DuplicateCode, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)
    first_delisted_on: date | None = None
    last_delisted_on: date | None = None
    partial_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Row:
    place: str
    symbol: str
    delisted_on: date
    name: str
    market: str
    reason: str


def read_delisted_download(
    paths: Sequence[Path], *, no_market_column: bool = False
) -> DelistedImport:
    """내려받은 파일들을 읽어 지금 데이터의 종목 범위에 드는 폐지 종목을 남긴다.

    시장 열이 없는 파일은 no_market_column이 참일 때만 받는다.

    @doc: knowledge/semantic/design/Data.md#1651-받은-파일-그대로-넣기
    """
    if not paths:
        raise DelistedImportError("받은 파일을 하나 이상 주어야 한다")
    files: list[DownloadedFile] = []
    dropped: Counter[str] = Counter()
    warnings: list[str] = []
    partial: list[str] = []
    rows: list[_Row] = []
    for path in paths:
        name = Path(path).name
        table, kind, encoding = _read_table(Path(path))
        start, columns = _find_header(name, table)
        if "market" not in columns:
            if not no_market_column:
                raise DelistedImportError(
                    f"{name}에 시장 열이 없어 코넥스 종목을 가리지 못한다. "
                    "KRX 정보데이터시스템의 CSV를 쓰거나, 알고도 넣으려면 --no-market-column을 더한다"
                )
            warnings.append(f"{name}: 시장 열이 없어 코넥스 종목을 가리지 못했다")
            partial.append(f"no_market_column:{name}")
        count = 0
        unknown: Counter[str] = Counter()
        for number, cells in enumerate(table[start + 1 :], start=start + 2):
            if not any(cell.strip() for cell in cells):
                continue
            count += 1
            row, why = _row(f"{name}:{number}", cells, columns)
            if row is None:
                dropped[why] += 1
                if why == "other_market":
                    unknown[_cell(cells, columns, "market")] += 1
            else:
                rows.append(row)
        for value, times in sorted(unknown.items()):
            warnings.append(f"{name}: 모르는 시장 이름 {value!r}의 {times}줄을 뺐다")
        if count == KIND_ROW_LIMIT:
            partial.append(f"row_limit:{name}")
        files.append(
            DownloadedFile(
                name=Path(path).name,
                format=kind,
                encoding=encoding,
                columns={meaning: table[start][index] for meaning, index in columns.items()},
                read_rows=count,
            )
        )
    kept, duplicates = _without_duplicates(rows)
    if duplicates:
        dropped["duplicate"] += len(duplicates)
    entries = tuple(
        DelistedEntry(
            symbol=row.symbol,
            delisted_on=row.delisted_on,
            name=row.name,
            asset_class=AssetClass.STOCK,
        )
        for row in kept
    )
    per_year = Counter(row.delisted_on.year for row in kept)
    partial += [f"no_delisting_in:{year}" for year in _COVERED_YEARS if not per_year[year]]
    markets = {row.market for row in kept if row.market}
    if any(file.columns.get("market") for file in files):
        partial += [f"no_market:{market}" for market in _NEEDED_MARKETS if market not in markets]
    days = [row.delisted_on for row in kept]
    return DelistedImport(
        entries=entries,
        notes={row.symbol: {"market": row.market, "reason": row.reason} for row in kept},
        files=tuple(files),
        read_rows=sum(item.read_rows for item in files),
        dropped=dict(sorted(dropped.items())),
        per_year=dict(sorted(per_year.items())),
        duplicates=tuple(duplicates),
        warnings=tuple(warnings),
        first_delisted_on=min(days) if days else None,
        last_delisted_on=max(days) if days else None,
        partial_reasons=tuple(partial),
    )


def _read_table(path: Path) -> tuple[list[list[str]], str, str]:
    try:
        content = path.read_bytes()
    except OSError as error:
        raise DelistedImportError(f"{path}를 읽지 못했다: {error.strerror or error}") from error
    if content.startswith(_ZIP_MAGIC) or content.startswith(_OLE_MAGIC):
        raise DelistedImportError(
            f"{path.name}는 진짜 엑셀 파일이라 읽지 않는다. 화면에서 CSV로 내려받아 다시 넣어라"
        )
    text, encoding = _decode(path.name, content)
    head = text.lstrip()[:2048].lower()
    if head.startswith("<") or "<table" in head or "<html" in head:
        return _html_rows(text), "html", encoding
    reader = csv.reader(io.StringIO(text))
    try:
        return [list(row) for row in reader], "csv", encoding
    except csv.Error as error:
        raise DelistedImportError(
            f"{path.name}:{reader.line_num}: CSV로 읽지 못했다({error}). "
            "화면에서 CSV를 다시 내려받아라"
        ) from error


def _decode(name: str, content: bytes) -> tuple[str, str]:
    for encoding in _ENCODINGS:
        try:
            return content.decode(encoding), "utf-8" if encoding == "utf-8-sig" else encoding
        except UnicodeDecodeError:
            continue
    raise DelistedImportError(f"{name}의 글자를 UTF-8로도 EUC-KR로도 읽지 못했다")


class _TableParser(HTMLParser):
    """HTML의 표들을 칸의 글로 모은다."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self.tables.append([])
        elif tag == "tr":
            self._end_row()
            self._row = []
        elif tag in ("td", "th"):
            self._end_cell()
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th"):
            self._end_cell()
        elif tag == "tr":
            self._end_row()
        elif tag == "table":
            self._end_row()

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def _end_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._row.append(_SPACES.sub(" ", "".join(self._cell)).strip())
        self._cell = None

    def _end_row(self) -> None:
        self._end_cell()
        if self._row is not None:
            if not self.tables:
                self.tables.append([])
            self.tables[-1].append(self._row)
        self._row = None


def _html_rows(text: str) -> list[list[str]]:
    parser = _TableParser()
    parser.feed(text)
    parser.close()
    for table in parser.tables:
        for cells in table[:_HEADER_SEARCH_ROWS]:
            if all(meaning in _columns(cells) for meaning in _REQUIRED):
                return table
    # 맞는 표가 없으면 첫 표로 열 없음을 알린다.
    return parser.tables[0] if parser.tables else []


def _normal(name: str) -> str:
    return _SPACES.sub("", _BRACKETS.sub("", name)).lstrip("\ufeff")


def _columns(cells: Sequence[str]) -> dict[str, int]:
    found: dict[str, int] = {}
    names = [_normal(cell) for cell in cells]
    for meaning, choices in _EXACT.items():
        for index, name in enumerate(names):
            if name in choices:
                found.setdefault(meaning, index)
    for index, name in enumerate(names):
        if "이전" in name:
            continue
        if "symbol" not in found and ("종목코드" in name or "단축코드" in name):
            found["symbol"] = index
        if "delisted_on" not in found and "폐지일" in name:
            found["delisted_on"] = index
    return found


def _find_header(name: str, table: list[list[str]]) -> tuple[int, dict[str, int]]:
    for index, cells in enumerate(table[:_HEADER_SEARCH_ROWS]):
        columns = _columns(cells)
        if all(meaning in columns for meaning in _REQUIRED):
            return index, columns
    seen = table[0] if table else []
    first = _columns(seen)
    missing = [_MEANINGS[meaning] for meaning in _REQUIRED if meaning not in first]
    raise DelistedImportError(
        f"{name}에서 필요한 열을 찾지 못했다: {', '.join(missing)}. "
        f"본 열: {[cell for cell in seen]}"
    )


def _cell(cells: Sequence[str], columns: dict[str, int], meaning: str) -> str:
    index = columns.get(meaning)
    if index is None or index >= len(cells):
        return ""
    return cells[index].strip()


def _row(place: str, cells: Sequence[str], columns: dict[str, int]) -> tuple[_Row | None, str]:
    day = _day(place, _cell(cells, columns, "delisted_on"))
    if day < _FIRST_DAY:
        return None, "before_2016"
    market = ""
    if "market" in columns:
        value = _SPACES.sub("", _cell(cells, columns, "market")).upper()
        market = _MARKETS.get(value, "")
        if market == "KONEX":
            return None, "konex"
        if not market:
            return None, "other_market"
    group = _cell(cells, columns, "group").upper()
    if any(word in group for word in _OTHER_SECURITIES):
        return None, "security_type"
    reason = _cell(cells, columns, "reason")
    note = _cell(cells, columns, "note")
    if _MOVED in _SPACES.sub("", reason + note):
        return None, "moved_market"
    symbol = _symbol(_cell(cells, columns, "symbol"))
    if symbol is None:
        return None, "not_six_digits"
    name = _cell(cells, columns, "name")
    return _Row(place, symbol, day, name, market, reason), ""


def _symbol(value: str) -> str | None:
    value = _SPACES.sub("", value).upper()
    standard = _STANDARD.fullmatch(value)
    if standard is not None:
        return standard.group(1)
    if value.startswith("A") and _SIX.fullmatch(value[1:]):
        value = value[1:]
    number = _NUMBER.fullmatch(value)
    if number is not None:
        # 엑셀이 숫자로 바꿔 앞자리 0이 사라졌다.
        return number.group(1).zfill(6)
    return None


def _day(place: str, value: str) -> date:
    text = _TIME.sub("", value.strip())
    try:
        found = _YMD.fullmatch(text)
        if found is not None:
            return date(int(found.group(1)), int(found.group(2)), int(found.group(3)))
        if _COMPACT.fullmatch(text):
            return date(int(text[:4]), int(text[4:6]), int(text[6:]))
        serial = _SERIAL.fullmatch(text)
        if serial is not None and _SERIAL_RANGE[0] <= int(serial.group(1)) <= _SERIAL_RANGE[1]:
            return _EXCEL_EPOCH + timedelta(days=int(serial.group(1)))
    except ValueError:
        pass
    raise DelistedImportError(f"{place}: 폐지일 {value!r}을 날짜로 읽지 못했다")


def _without_duplicates(rows: Iterable[_Row]) -> tuple[list[_Row], list[DuplicateCode]]:
    kept: dict[str, _Row] = {}
    duplicates: list[DuplicateCode] = []
    for row in rows:
        before = kept.get(row.symbol)
        if before is None:
            kept[row.symbol] = row
            continue
        later, earlier = (row, before) if row.delisted_on > before.delisted_on else (before, row)
        if row.delisted_on == before.delisted_on:
            reason = "같은 줄이 두 번 들었다(나눠 받은 기간이 겹쳤을 수 있다)"
        else:
            reason = (
                "코드가 다시 쓰였거나 다시 상장된 뒤 또 폐지되었다. "
                "늦은 폐지일을 남긴다(그날까지 받으면 앞 기간도 받는다)"
            )
        kept[row.symbol] = later
        duplicates.append(
            DuplicateCode(
                symbol=row.symbol, kept=_describe(later), dropped=_describe(earlier), reason=reason
            )
        )
    return [kept[symbol] for symbol in sorted(kept)], duplicates


def _describe(row: _Row) -> str:
    return f"{row.place} {row.name} {row.delisted_on.isoformat()}".replace("  ", " ")
