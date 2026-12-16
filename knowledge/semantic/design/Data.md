# 시세 저장과 수집 설계

이 문서는 국내 1분봉을 사용자 컴퓨터의 Parquet 파일로 저장하고 읽는 저장소 `roboframework.storage`와, 시장 데이터 공급원에서 하루치씩 받아 쌓는 수집기 `roboframework.collector`의 상세 설계다. 일봉 저장(M2-T3), 매일 정해진 때 돌리는 서비스, 명령줄 도구는 다루지 않는다. 봉과 종목 타입, 시장 데이터 공급원은 [외부 연결 설계](Connectors.md#6-시장-데이터-연결)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 시세는 사용자 데이터 폴더 아래 `marketdata/`에만 둔다. 데이터 폴더의 위치는 부르는 쪽이 준다(S15).
- `pyarrow`는 `roboframework.storage` 안에서만 가져온다([엔진 설계 1절](Engine.md#1-프로젝트-구성)). 공개 인터페이스에 `pyarrow` 타입을 내지 않는다.
- 저장소는 공급원을 모르고, 수집기는 `MarketDataSource`와 저장소의 공개 인터페이스만 안다.
- 서버는 분봉을 최근 1년치만 보관한다. 빠뜨린 날은 1년 뒤에 되살릴 수 없으므로, 확실하지 않은 것을 "받았다"나 "거래 없음"으로 적지 않는다.
- 한 데이터 폴더에는 수집기 하나만 쓴다. 여러 프로세스가 함께 쓰는 경우는 다루지 않는다. 읽기는 언제든 된다.

## 2. 패키지 구조

```text
src/roboframework/
├── storage/
│   ├── __init__.py        # 공개 심볼을 다시 내보냄
│   ├── files.py           # 날짜별 경로, 바꿔치기 쓰기, 예외
│   ├── minute_bars.py     # 1분봉 저장소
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

- `<시장>`은 `Market` 값(`KR`)이고, 날짜는 시장 시간대의 날짜다. 분봉은 하루치 전종목이 파일 하나다.
- [day_path](../../../src/roboframework/storage/files.py#day_path)`(data_dir, kind, market, day, suffix) -> Path`가 이 경로를 만든다. `market`이 `Market`이 아니거나 `day`가 `date`가 아니면(`datetime` 포함) `TypeError`다.
- [write_atomically](../../../src/roboframework/storage/files.py#write_atomically)`(path, write) -> None`은 같은 폴더의 임시 파일 `.<파일 이름>.tmp`에 `write(임시 경로)`로 쓰고, 디스크에 내린 뒤(`fsync`) `os.replace`로 바꿔 넣는다. 폴더가 없으면 만든다.
  - 쓰다가 예외가 나면 임시 파일을 지우고 그 예외를 낸다. 원래 파일은 그대로다.
  - 프로세스가 강제로 끝나면 임시 파일이 남을 수 있지만, 이름이 달라 읽지 않고 다음 쓰기가 덮어쓴다.
- [StorageError](../../../src/roboframework/storage/files.py#StorageError)는 저장된 파일을 읽을 수 없을 때(깨짐, 형식이 다름)의 예외다. 메시지에 파일 경로를 넣는다. 깨진 파일을 없는 것으로 보고 덮어쓰지 않는다. 사용자가 그 파일을 지우면 수집기가 그날을 다시 받는다([5.3](#53-빠진-날-찾기)).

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

[is_session_settled](../../../src/roboframework/collector/minute_bars.py#is_session_settled)`(day: date, now: datetime) -> bool`은 `now`가 한국 시각으로 그날 18시 이후이면 참이다. 18시는 정규장이 늦게 끝나는 날(16시 30분 마감)도 덮는 시각이고, 한국투자증권 구현이 하루를 거슬러 받기 시작하는 시각과 같다([외부 연결 설계 6.1.4](Connectors.md#614-1분봉)). 장이 끝나지 않은 날은 받지도 기록하지도 않는다. 반쯤 받은 날이 완료로 남지 않게 하기 위해서다.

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

## 6. 테스트

외부 API를 부르지 않고, 공급원은 가짜 `MarketDataSource`를 쓴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_files](../../../tests/unit/roboframework/storage/test_files.py) | 3절: 경로, 바꿔치기 쓰기, 쓰다가 실패해도 원래 파일이 남음 |
| [test_minute_bars](../../../tests/unit/roboframework/storage/test_minute_bars.py) | 4.1~4.3절: 열과 타입, 쓰고 읽기, 종목별 바꾸기, 저장할 수 없는 봉, 깨진 파일 |
| [test_collection_log](../../../tests/unit/roboframework/storage/test_collection_log.py) | 4.4절: 기록의 규칙, 쓰고 읽기, 깨진 기록 |
| [test_minute_collector](../../../tests/unit/roboframework/collector/test_minute_collector.py) | 5절: 장이 끝난 날, 빠진 날, 실패와 빈 날의 구분, 멈춘 뒤 이어 받기 |
