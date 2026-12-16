# 시세 저장과 수집 설계

이 문서는 국내 1분봉과 일봉을 사용자 컴퓨터의 Parquet 파일로 저장하고 읽는 저장소 `roboframework.storage`와, 시장 데이터 공급원에서 1분봉을 하루치씩 받아 쌓는 수집기 `roboframework.collector`의 상세 설계다. 일봉 수집기, 매일 정해진 때 돌리는 서비스, 명령줄 도구는 다루지 않는다. 봉과 종목 타입, 시장 데이터 공급원은 [외부 연결 설계](Connectors.md#6-시장-데이터-연결)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 시세는 사용자 데이터 폴더 아래 `marketdata/`에만 둔다. 데이터 폴더의 위치는 부르는 쪽이 준다(S15).
- `pyarrow`는 `roboframework.storage` 안에서만 가져온다([엔진 설계 1절](Engine.md#1-프로젝트-구성)). 공개 인터페이스에 `pyarrow` 타입을 내지 않는다.
- 저장소는 공급원을 모르고, 수집기는 `MarketDataSource`와 저장소의 공개 인터페이스만 안다.
- 서버는 분봉을 최근 1년치만 보관한다. 빠뜨린 날은 1년 뒤에 되살릴 수 없으므로, 확실하지 않은 것을 "받았다"나 "거래 없음"으로 적지 않는다.
- 한 데이터 폴더에는 수집기 하나만 쓴다. 여러 프로세스가 함께 쓰는 경우는 다루지 않는다. 읽기는 언제든 된다. 다만 수정주가를 바꿔 쓰는 동안의 읽기는 오류가 날 수 있다([6.5](#65-바꿔-쓰다가-멈췄을-때)).

## 2. 패키지 구조

```text
src/roboframework/
├── storage/
│   ├── __init__.py        # 공개 심볼을 다시 내보냄
│   ├── files.py           # 파일 경로, 바꿔치기 쓰기, 예외
│   ├── tables.py          # 저장소가 함께 쓰는 Parquet 쓰기·읽기와 값 검사
│   ├── minute_bars.py     # 1분봉 저장소
│   ├── daily_bars.py      # 일봉 저장소(원주가, 수정주가)
│   └── collection_log.py  # 수집 기록
└── collector/
    ├── __init__.py        # 공개 심볼을 다시 내보냄
    └── minute_bars.py     # 1분봉 수집기
```

[roboframework.storage](../../../src/roboframework/storage/__init__.py)와 [roboframework.collector](../../../src/roboframework/collector/__init__.py)는 부르는 쪽이 쓰는 심볼만 다시 내보낸다.

## 3. 파일

[roboframework.storage.files](../../../src/roboframework/storage/files.py)에 있다.

| 파일 | 경로(데이터 폴더 기준) |
| --- | --- |
| 1분봉 | `marketdata/minute/<시장>/<연도>/<YYYY-MM-DD>.parquet` |
| 1분봉 수집 기록 | `marketdata/minute_log/<시장>/<연도>/<YYYY-MM-DD>.json` |
| 원주가 일봉 | `marketdata/daily_raw/<시장>/<연도>.parquet` |
| 수정주가 일봉 | `marketdata/daily_adjusted/<시장>/<연도>.parquet` |
| 수정주가 쓰기 상태 | `marketdata/daily_adjusted/<시장>/state.json` |

- `<시장>`은 `Market` 값(`KR`)이고, 날짜는 시장 시간대의 날짜다. 분봉은 하루치 전종목이, 일봉은 한 해치 전종목이 파일 하나다.
- [market_folder](../../../src/roboframework/storage/files.py#market_folder)`(data_dir, kind, market) -> Path`가 시장 하나의 폴더를 만든다. `market`이 `Market`이 아니면 `TypeError`다.
- [require_day](../../../src/roboframework/storage/files.py#require_day)`(day, name) -> date`는 값이 `date`인지 검사한다. `datetime`이면 시간대가 모호하므로 `TypeError`다.
- [day_path](../../../src/roboframework/storage/files.py#day_path)`(data_dir, kind, market, day, suffix) -> Path`가 이 경로를 만든다. `market`이 `Market`이 아니거나 `day`가 `date`가 아니면(`datetime` 포함) `TypeError`다.
- [write_atomically](../../../src/roboframework/storage/files.py#write_atomically)`(path, write) -> None`은 같은 폴더의 임시 파일 `.<파일 이름>.tmp`에 `write(임시 경로)`로 쓰고, 디스크에 내린 뒤(`fsync`) `os.replace`로 바꿔 넣는다. 폴더가 없으면 만든다.
  - 쓰다가 예외가 나면 임시 파일을 지우고 그 예외를 낸다. 원래 파일은 그대로다.
  - 프로세스가 강제로 끝나면 임시 파일이 남을 수 있지만, 이름이 달라 읽지 않고 다음 쓰기가 덮어쓴다.
- [StorageError](../../../src/roboframework/storage/files.py#StorageError)는 저장된 파일을 읽을 수 없을 때(깨짐, 형식이 다름)의 예외다. 메시지에 파일 경로를 넣는다. 깨진 파일을 없는 것으로 보고 덮어쓰지 않는다. 사용자가 그 파일을 지우면 수집기가 그날을 다시 받는다([5.3](#53-빠진-날-찾기)).

### 3.1 함께 쓰는 Parquet 처리

[roboframework.storage.tables](../../../src/roboframework/storage/tables.py)에 있다. 저장소 안에서만 쓰고 `roboframework.storage`가 다시 내보내지 않는다.

- [write_table](../../../src/roboframework/storage/tables.py#write_table)`(path, table)`: `symbol`, `start` 순서로 정렬해 `write_atomically`로 쓴다. 압축은 zstd, 행 묶음은 5만 행이다.
- [read_table](../../../src/roboframework/storage/tables.py#read_table)`(path, schema, columns, filters)`: 열 이름이나 타입이 `schema`와 다르거나 읽을 수 없으면 `StorageError`다.
- [drop_symbols](../../../src/roboframework/storage/tables.py#drop_symbols)`(table, symbols)`: 그 종목들의 행을 뺀 표.
- [value_problem](../../../src/roboframework/storage/tables.py#value_problem)`(bar) -> str | None`: [4.2](#42-저장할-수-있는-봉)의 가격과 거래량 규칙에 어긋나면 그 까닭을 돌려준다.

## 4. 1분봉 저장소

[roboframework.storage.minute_bars](../../../src/roboframework/storage/minute_bars.py)에 있다.

### 4.1 열

| 열 | Parquet 타입 | 뜻 |
| --- | --- | --- |
| `symbol` | string | 종목 코드 |
| `asset_class` | string | `AssetClass` 값(`stock`, `etf`) |
| `start` | timestamp(us, UTC) | 봉의 시작 시각 |
| `open`, `high`, `low`, `close` | decimal(18, 4) | 가격 |
| `volume` | int64 | 거래량 |

- 모든 열에 빈 값이 없다. 행은 `symbol`, `start` 순서다. 종목 하나만 읽을 때 건너뛸 수 있도록 행 묶음(row group)은 5만 행이고, 압축은 zstd다.
- 시장과 날짜는 경로에 있으므로 열로 두지 않는다.
- 읽을 때 열 이름과 타입이 이 표와 다르면 `StorageError`다.

### 4.2 저장할 수 있는 봉

[check_minute_bars](../../../src/roboframework/storage/minute_bars.py#check_minute_bars)`(instrument, day, bars) -> None`은 한 종목의 하루치 봉을 저장할 수 있는지 검사한다. 아니면 [MinuteBarError](../../../src/roboframework/storage/minute_bars.py#MinuteBarError)(`ValueError`의 하위 예외)를 낸다.

- 종목은 주식이나 ETF다. 옵션과 선물은 저장하지 않는다.
- 봉은 모두 그 종목의 `MINUTE_1` 봉이고, 시작 시각이 시장 시간대로 그 날짜이며, 순서대로 늘어난다.
- 가격은 소수 넷째 자리까지이고 10^14보다 작다. 거래량은 정수이고 int64 안이다. 반올림해 저장하지 않는다. 값이 조용히 바뀌지 않게 하기 위해서다.

### 4.3 MinuteBarStore

[MinuteBarStore](../../../src/roboframework/storage/minute_bars.py#MinuteBarStore)`(data_dir: str | os.PathLike)`

- `replace(market, day, bars: Mapping[Instrument, Sequence[Bar]]) -> None`: 그날 파일에서 `bars`에 있는 종목의 행만 바꾸고 다른 종목은 그대로 둔다. 빈 값을 주면 그 종목의 행을 지운다. 쓰기 전에 모든 종목을 `check_minute_bars`로 검사하고, 종목의 시장이 `market`이 아니거나 종목 코드가 겹치면 `MinuteBarError`다. 파일이 없고 쓸 봉도 없으면 파일을 만들지 않는다.
- `stored_symbols(market, day) -> frozenset[str]`: 그날 파일에 봉이 있는 종목 코드. 파일이 없으면 빈 집합이다.
- `read_day(market, day, symbols: Iterable[str] | None = None) -> dict[Instrument, tuple[Bar, ...]]`: 그날의 봉을 종목별로 시각 순서로 돌려준다. `symbols`를 주면 그 종목만 읽는다. 봉이 없는 종목은 넣지 않는다.
- `read_bars(instrument, start, end) -> tuple[Bar, ...]`: `start` 이상 `end` 미만에 시작하는 한 종목의 봉을 시각 순서로 돌려준다. 시각은 `require_aware`로 검사하고 `start`가 `end`보다 이르지 않으면 `ValueError`다.
- 읽은 봉의 `start`는 시장 시간대다. 저장하지 않은 날은 빈 결과다. 거래가 없었는지 받지 않았는지는 [수집 기록](#44-수집-기록)으로 구분한다.

### 4.4 수집 기록

[roboframework.storage.collection_log](../../../src/roboframework/storage/collection_log.py)에 있다. 날짜마다 JSON 파일 하나에 종목별 결과를 둔다.

```json
{
  "version": 1,
  "records": {
    "005930": {"status": "received", "bar_count": 381, "collected_at": "2026-12-15T09:10:00+00:00", "error": null}
  }
}
```

- [CollectionStatus](../../../src/roboframework/storage/collection_log.py#CollectionStatus): `RECEIVED`(`received`, 봉을 받아 저장함), `EMPTY`(`empty`, 그날 거래가 없어 봉이 없음), `FAILED`(`failed`, 받지 못함). 앞의 둘이 끝난 상태이고 `is_done`이 참이다. 기록이 없는 종목은 아직 시도하지 않은 것이다.
- [CollectionRecord](../../../src/roboframework/storage/collection_log.py#CollectionRecord): `status`, `collected_at`(시간대 있음, UTC로 저장), `bar_count: int = 0`, `error: str | None = None`. `RECEIVED`만 `bar_count`가 1 이상이고, `FAILED`만 `error`가 있다. 어기면 `ValueError`다.
- [CollectionLog](../../../src/roboframework/storage/collection_log.py#CollectionLog)`(data_dir)`
  - `read(market, day) -> dict[str, CollectionRecord]`: 종목 코드별 기록. 파일이 없으면 비었고, 형식이 틀리면 `StorageError`다.
  - `update(market, day, records: Mapping[str, CollectionRecord]) -> None`: 준 종목의 기록만 바꾸고 나머지는 둔다.

## 5. 1분봉 수집기

[roboframework.collector.minute_bars](../../../src/roboframework/collector/minute_bars.py)에 있다. 국내 시장만 다룬다.

### 5.1 장이 끝난 날

[is_session_settled](../../../src/roboframework/collector/minute_bars.py#is_session_settled)`(day: date, now: datetime) -> bool`은 `now`가 한국 시각으로 그날 20시 30분 이후이면 참이다.

- 2026-09-14부터 정규장 뒤에도 16:00~19:59의 봉(애프터마켓)이 오고, 마지막 봉은 20시에 끝난다([실제 응답 확인](../../../reference/api/kis/실제응답확인.md#주식일별분봉조회fhkst03010230-시장-구분-j)). 18시에 받으면 그 뒤의 봉이 빠진 채 완료로 남는다.
- 여유는 30분이다. 마지막 봉이 공급원에 다 반영되기까지 걸리는 시간은 확인하지 못했다. 완료로 적은 날은 다시 받지 않으므로 일찍 받으면 빠진 봉을 되살릴 기회가 없지만, 늦게 받는 데는 손해가 없다. 그래서 봉 하나의 길이(1분)보다 훨씬 넉넉히 잡았다.
- 애프터마켓이 없던 날이나 일찍 끝나는 날도 같은 시각을 쓴다. 거래 시간이 더 늘어나면 이 절을 먼저 고친다.
- 저장하는 분봉에는 애프터마켓 봉도 들어 있다. 정규장만 쓰려는 쪽이 봉의 시각으로 거른다.

장이 끝나지 않은 날은 받지도 기록하지도 않는다. 반쯤 받은 날이 완료로 남지 않게 하기 위해서다.

### 5.2 만들기

[MinuteBarCollector](../../../src/roboframework/collector/minute_bars.py#MinuteBarCollector)의 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 뜻 |
| --- | --- | --- |
| `source` | `MarketDataSource` | 국내 시장의 `MINUTE_1`과 `DAY`를 줄 수 있어야 한다. 아니면 `ValueError`다. |
| `bars` | `MinuteBarStore` | 봉을 쌓을 저장소 |
| `log` | `CollectionLog` | 수집 기록 |
| `calendar_instruments` | `Sequence[Instrument]` | 거래일을 알아낼 기준 종목. 거래가 거의 멈추지 않는 종목(예: 삼성전자, KODEX 200)을 둘 이상 주는 편이 좋다. 비었으면 `ValueError`다. |
| `clock` | `Callable[[], datetime] \| None` | 지금 시각. `None`이면 UTC 지금이다. |
| `flush_every` | `int` | 이만큼의 종목을 받을 때마다 저장한다. 기본 100. 1보다 작으면 `ValueError`다. |

- 거래일: 공급원의 추상 클래스에는 휴장일 조회가 없다. 그래서 기준 종목의 일봉이 하나라도 있는 날을 거래일로 본다. 휴장일은 기록하지 않으므로, 공급원의 일봉이 늦어 빠진 날은 다음 실행에서 다시 찾는다.
- 아래 메서드의 `instruments`는 국내 주식이나 ETF여야 하고 종목 코드가 겹치지 않아야 한다. 아니면 `ValueError`다.

### 5.3 빠진 날 찾기

`find_missing(instruments, start: date, end: date) -> tuple[MissingDay, ...]`는 `start`부터 `end`까지(양 끝 포함) 장이 끝난 거래일 가운데 받을 종목이 남은 날을 오랜 날부터 돌려준다. [MissingDay](../../../src/roboframework/collector/minute_bars.py#MissingDay)는 `day`와 `instruments`다.

- 받을 종목: 기록이 없거나, `FAILED`이거나, `RECEIVED`인데 그날 파일에 봉이 없는 종목.
- `start`가 `end`보다 늦으면 `ValueError`다. 기준 종목의 일봉을 받지 못하면 거래일을 알 수 없으므로 `MarketDataError`를 그대로 낸다.

### 5.4 하루 받기

`collect_day(instruments, day: date) -> DayResult`는 그날 받을 종목([5.3](#53-빠진-날-찾기))만 하나씩 받는다. 이미 끝난 종목은 공급원을 부르지 않는다. 장이 끝나지 않은 날이면 [SessionNotSettledError](../../../src/roboframework/collector/minute_bars.py#SessionNotSettledError)(`ValueError`의 하위 예외)를 낸다.

- 종목 하나를 받다가 `MarketDataError`가 나거나 받은 봉을 저장할 수 없으면(`MinuteBarError`) `FAILED`로 적고 다음 종목으로 간다. 저장소의 실패(`StorageError`, `OSError`)는 모든 종목에 걸린 문제이므로 그대로 낸다.
- 빈 결과의 뜻 구분: 휴장일이거나 공급원이 보관하는 기간(1년)을 지난 날도 빈 결과가 온다. 그래서 이번 `collect_day` 호출에서 아직 봉을 받은 종목이 없고 기준 종목도 확인하지 않았을 때 빈 결과가 오면 기준 종목의 1분봉을 받아 본다. 전에 저장한 봉은 근거로 쓰지 않는다. 그때는 주던 날이라도 지금은 보관 기간이 지났을 수 있기 때문이다.
  - 기준 종목에 봉이 있으면 공급원이 그날을 주는 것이므로 `EMPTY`로 적는다.
  - 기준 종목도 모두 비었으면 그날을 줄 수 없는 것이다. `EMPTY`로 적지 않고 그날을 멈추며 결과의 `unavailable`이 참이다. 그 종목의 기록은 건드리지 않으므로, 전에 `FAILED`였으면 `FAILED`로, 기록이 없었으면 없는 채로 남는다.
  - 기준 종목을 받다가 실패하면 그 종목을 `FAILED`로 적는다.
- 저장 순서: `flush_every` 종목마다, 그리고 끝에서 봉을 먼저 저장하고 기록을 나중에 쓴다. 그 사이에 멈추면 봉만 있고 기록이 없는데, 다음에 다시 받아 같은 종목의 행을 바꾸므로 겹치지 않는다.
- [DayResult](../../../src/roboframework/collector/minute_bars.py#DayResult): `day`, 이번에 받은 `received`, 거래가 없던 `empty`, 실패한 `failed`(모두 종목의 튜플), `unavailable: bool`.

### 5.5 여러 날 받기

`collect_days(instruments, start: date, end: date) -> tuple[DayResult, ...]`는 `find_missing`이 찾은 날을 오랜 날부터 하나씩 `collect_day`로 받는다. 오랜 날이 공급원에서 먼저 사라지기 때문이다.

- 처음 1년 받기는 `start`를 1년 전, `end`를 오늘로 부른다. 매일 쌓기도 같은 메서드를 최근 며칠로 부르면 빠진 날까지 함께 받는다.
- 중간에 멈추면 같은 인자로 다시 부른다. 끝난 종목은 건너뛰므로, 다시 받는 것은 마지막 저장 뒤에 받은 `flush_every`개 미만의 종목뿐이다.
- 날마다 결과의 수를 로그로 남긴다.

## 6. 일봉 저장소

[roboframework.storage.daily_bars](../../../src/roboframework/storage/daily_bars.py)에 있다. 원주가는 날짜 하나의 전종목이 단위이고(원주가 공급원인 공공데이터포털의 금융위원회 시세정보가 날짜별로 준다), 수정주가는 종목 하나의 기간이 단위다. 액면분할 등이 생기면 그 종목의 지난 값이 모두 바뀌기 때문이다. 둘은 파일도 클래스도 나눈다. 공급원의 타입에 기대지 않고 이 절의 타입으로 받는다.

### 6.1 열

| 열 | Parquet 타입 | 빈 값 | 뜻 |
| --- | --- | --- | --- |
| `symbol` | string | 없음 | 종목 코드 |
| `asset_class` | string | 없음 | `AssetClass` 값(`stock`, `etf`) |
| `start` | timestamp(us, UTC) | 없음 | 그날 0시(시장 시간대)를 UTC로 바꾼 시각 |
| `open`, `high`, `low`, `close` | decimal(18, 4) | 거래가 없던 날 | 가격 |
| `volume` | int64 | 거래가 없던 날 | 거래량 |
| `listed_shares` (원주가만) | int64 | 없음 | 그날의 상장주식수. 거래가 없던 종목에도 있다. |
| `ex_code` (수정주가만) | string | 락이 없는 날 | 락 구분 코드. 공급원의 코드를 그대로 둔다. |
| `split_rate` (수정주가만) | decimal(20, 10) | 값이 없는 날 | 분할 비율(기준가 ÷ 전일 종가) |

- 거래가 없던 종목도 행을 두고 가격과 거래량을 모두 비운다. 거래가 없던 것과 상장되지 않았거나 받지 않은 것을 구분하기 위해서다. 가격과 거래량 가운데 일부만 빈 행이 있는 파일은 `StorageError`다.
- 한국 시각 0시는 UTC로 전날 15시다. 연도는 시장 시간대의 날짜로 나눈다. 1월 1일의 `start`는 UTC로 전해여도 새해 파일에 있다.
- 행은 `symbol`, `start` 순서다.

### 6.2 저장할 수 있는 값

- 종목은 주식이나 ETF이고, 시장은 쓰려는 시장과 같고, 한 번에 준 종목의 코드는 겹치지 않는다. 봉은 그 종목의 `DAY` 봉이고 그날의 것이다. 가격과 거래량은 [4.2](#42-저장할-수-있는-봉)와 같은 규칙이다.
- 상장주식수는 0보다 크고 int64 안인 `int`다. `int`가 아니면(`bool` 포함) `TypeError`다.
- 어기면 쓰기 전에 [DailyBarError](../../../src/roboframework/storage/daily_bars.py#DailyBarError)(`ValueError`의 하위 예외)를 낸다.

### 6.3 원주가

[RawDailyBarStore](../../../src/roboframework/storage/daily_bars.py#RawDailyBarStore)`(data_dir)`. 날짜 범위 `start`, `end`는 양 끝을 포함하는 시장 날짜이고, `start`가 `end`보다 늦으면 `ValueError`다.

- `replace_day(market, day, bars: Iterable[Bar], untraded: Iterable[Instrument] = (), *, listed_shares: Mapping[Instrument, int]) -> None`: 그날의 행을 모두 지우고 준 것으로 바꾼다. `untraded`는 그날 거래가 없던 종목이다. `listed_shares`는 `bars`와 `untraded`의 모든 종목의 상장주식수이고, 빠진 종목이나 남는 종목이 있으면 `DailyBarError`다. 하루라도 비면 그 앞뒤의 변화를 놓치기 때문이다. 둘 다 비었으면 `DailyBarError`다. 공급원의 빈 결과는 휴장일이거나 아직 올라오지 않은 날이라, 받아 둔 날을 지우는 데 쓰이면 안 된다.
- `stored_days(market, start, end) -> frozenset[date]`: 저장된 날. 수집기가 빠진 날을 찾는 데 쓴다.
- `read_bars(market, start, end, symbols: Iterable[str] | None = None) -> dict[Instrument, tuple[Bar, ...]]`: 여러 종목의 기간을 한 번에, 종목별로 날짜 순서로 돌려준다. `symbols`를 주지 않으면 모든 종목이다. 봉이 없는 종목은 넣지 않는다. `start`는 시장 시간대다.
- `read_untraded(market, start, end, symbols=None) -> dict[Instrument, tuple[date, ...]]`: 거래가 없던 날.
- `read_listed_shares(market, start, end, symbols=None) -> dict[Instrument, dict[date, int]]`: 종목별로 날짜 순서의 상장주식수. 거래가 없던 날도 들어 있다.

### 6.4 수정주가

- [AdjustedDay](../../../src/roboframework/storage/daily_bars.py#AdjustedDay): 하루의 값. `day: date`, `bar: Bar | None = None`(거래가 없던 날은 `None`), `ex_code: str | None = None`, `split_rate: Decimal | None = None`(0보다 큼). 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다.
- [AdjustedDailyBarStore](../../../src/roboframework/storage/daily_bars.py#AdjustedDailyBarStore)`(data_dir)`. 날짜 범위와 `symbols`의 뜻은 6.3과 같다.
  - `replace(market, days: Mapping[Instrument, Sequence[AdjustedDay]]) -> None`: 준 종목의 **전체 기간**을 바꾼다. 준 날이 없는 연도의 파일에서도 그 종목의 옛 행을 지우므로 옛 값이 남지 않는다. 여러 종목을 함께 주면 연도 파일을 한 번씩만 다시 쓴다. 빈 기간을 준 종목이 있으면 `DailyBarError`다. 공급원의 빈 응답 하나로 전체 기간을 지우지 않기 위해서다.
  - `update(market, days) -> None`: 준 종목의 준 날만 바꾸고 다른 날은 둔다. 매일 하루치를 더할 때 쓴다. 이미 저장된 값과 같은 수정 기준의 값만 준다. 기준이 바뀌었으면 `replace`를 쓴다. 저장소는 기준이 바뀌었는지 알 수 없고, 부르는 쪽이 [6.6](#66-수정주가를-다시-받을-종목-찾기)으로 찾는다.
  - 두 쓰기 모두 한 종목의 날은 순서대로 늘어야 한다. 같은 날이 두 번 있으면 `DailyBarError`다.
  - `read_days(market, start, end, symbols=None) -> dict[Instrument, tuple[AdjustedDay, ...]]`: 거래가 없던 날과 락 구분, 분할 비율까지 돌려준다.
  - `read_bars(market, start, end, symbols=None)`: 원주가의 `read_bars`와 같은 모양으로 봉만 돌려준다. 그래서 통계량과 백테스트는 두 저장소를 바꿔 쓸 수 있다.
  - `incomplete_symbols(market) -> frozenset[str]`: 바꿔 쓰다가 멈춘 종목([6.5](#65-바꿔-쓰다가-멈췄을-때)).

### 6.5 바꿔 쓰다가 멈췄을 때

파일 하나는 늘 옛 내용이나 새 내용 가운데 하나이고 깨지지 않는다([3절](#3-파일)의 `write_atomically`). 원주가의 하루는 파일 하나에만 있으므로 더 할 일이 없다. 여러 연도 파일에 걸친 쓰기는 다음과 같다.

- `replace`가 도중에 멈추면 어떤 연도는 새 기준, 어떤 연도는 옛 기준의 가격일 수 있다. 이어 붙이면 없던 급등락이 생기는데 값만 보고는 알 수 없다. 그래서 쓰기 상태 파일 `{"version": 1, "generation": <정수>, "incomplete": [<종목 코드>, …]}`을 둔다.
  1. 첫 연도 파일을 쓰기 전에 `generation`을 1 올리고 바꿀 종목을 `incomplete`에 더한다.
  2. 연도 파일을 하나씩 바꾼다.
  3. 모두 끝나면 그 종목들을 `incomplete`에서 뺀다.
- `incomplete`인 종목을 읽으면 `StorageError`다. `symbols` 없이 모두 읽을 때도 하나라도 있으면 그렇다. 다른 종목은 그대로 읽을 수 있다.
- 되살리기: 부르는 쪽이 `incomplete_symbols`의 종목을 공급원에서 전체 기간 다시 받아 `replace`한다. 지난 값은 공급원이 언제든 다시 주므로 옛 값을 따로 보관하지 않는다. `update`로는 풀리지 않는다.
- 다른 프로세스가 읽는 도중에 `replace`가 시작되면 읽은 값이 섞일 수 있다. 읽기 앞뒤의 `generation`이 다르면 `StorageError`를 내므로, 부르는 쪽이 다시 읽는다.
- `update`가 도중에 멈추면 뒤 연도의 날이 빠질 뿐 기준이 섞이지 않는다. 같은 값으로 다시 부르면 된다.
- 상태 파일만 지우지 않는다. 지우면 섞인 종목을 알 수 없다. 깨졌으면 `marketdata/daily_adjusted/<시장>/` 폴더를 지우고 모두 다시 받는다.

### 6.6 수정주가를 다시 받을 종목 찾기

일봉 수집기가 따를 근거다. 구현은 일봉 수집기에서 한다.

락 구분과 분할 비율만으로는 액면분할을 놓친다. 카카오의 5:1 액면분할(2021-04-15) 앞뒤로 락 구분은 모두 `00`, 분할 비율은 모두 `0.00`이었다([실제 응답 확인](../../../reference/api/kis/실제응답확인.md#국내주식기간별시세fhkst03010100)). 그래서 아래 가운데 하나라도 맞으면 그 종목의 전체 기간을 다시 받아 `replace`한다.

| 신호 | 어디서 | 놓치는 것 |
| --- | --- | --- |
| 락 구분이나 분할 비율이 있다 | 새로 받은 `AdjustedDay` | 액면분할 |
| 상장주식수가 앞 저장일과 다르다 | 원주가 저장소의 `read_listed_shares` | 주식 수가 그대로인 락(배당락 등). 원주가는 다음 영업일 오후에 올라오므로 하루 늦다. |
| 다시 받은 값이 저장한 값과 다르다 | 새로 받은 봉과 수정주가 저장소의 같은 날 봉 | 받은 범위에 저장한 봉이 겹치지 않으면 알 수 없다. |

- 셋째 신호가 수정 기준이 바뀐 것을 직접 본다. 그러려면 하루치를 더할 때 새 날만 받지 않고, 저장된 날 가운데 **거래가 있던** 마지막 날까지 거슬러 겹쳐 받는다. 분할 앞에는 며칠 거래가 멈추므로(카카오는 3거래일) 거래가 없던 날만 겹치면 비교할 봉이 없다.
- 상장주식수는 유상증자나 전환사채 전환으로도 바뀐다. 이때 다시 받는 것은 호출이 늘 뿐 값은 틀리지 않으므로 가리지 않는다.
- 상장주식수의 비율로 수정주가를 직접 계산하지 않는다. 카카오의 주식 수는 정확히 5배였지만 수정주가의 조정 비율은 호가 단위로 맞춘 기준가 때문에 4.982배였다.

## 7. 테스트

외부 API를 부르지 않고, 수집기 테스트의 공급원은 가짜 `MarketDataSource`를 쓴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_files](../../../tests/unit/roboframework/storage/test_files.py) | 3절: 경로, 바꿔치기 쓰기, 쓰다가 실패해도 원래 파일이 남음 |
| [test_minute_bars](../../../tests/unit/roboframework/storage/test_minute_bars.py) | 4.1~4.3절: 열과 타입, 쓰고 읽기, 종목별 바꾸기, 저장할 수 없는 봉, 깨진 파일 |
| [test_collection_log](../../../tests/unit/roboframework/storage/test_collection_log.py) | 4.4절: 기록의 규칙, 쓰고 읽기, 깨진 기록 |
| [test_minute_collector](../../../tests/unit/roboframework/collector/test_minute_collector.py) | 5절: 장이 끝난 날, 빠진 날, 실패와 빈 날의 구분, 멈춘 뒤 이어 받기 |
| [test_daily_bars](../../../tests/unit/roboframework/storage/test_daily_bars.py) | 6절: 원주가의 날짜 바꾸기와 상장주식수, 수정주가의 종목 바꾸기와 하루 더하기, 여러 종목의 기간 읽기, 연도 경계, 멈춘 뒤의 상태와 되살리기 |
