# 시세 저장과 수집 설계

이 문서는 국내 1분봉과 일봉을 사용자 컴퓨터의 Parquet 파일로 저장하고 읽는 저장소 `roboframework.storage`와, 시장 데이터 공급원에서 1분봉과 일봉을 받아 쌓는 수집기 `roboframework.collector`의 상세 설계다. 한국투자증권의 테마·업종 파일을 날마다 원본 그대로 쌓는 일도 다룬다([11절](#11-테마업종-원본)). 매일 정해진 때 돌리는 서비스, 명령줄 도구는 다루지 않는다. 봉과 종목 타입, 시장 데이터 공급원은 [외부 연결 설계](Connectors.md#6-시장-데이터-연결)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 시세는 사용자 데이터 폴더 아래 `marketdata/`에만 둔다. 데이터 폴더의 위치는 부르는 쪽이 준다(S15).
- `pyarrow`는 `roboframework.storage` 안에서만 가져온다([엔진 설계 1절](Engine.md#1-프로젝트-구성)). 공개 인터페이스에 `pyarrow` 타입을 내지 않는다.
- 저장소는 공급원을 모르고, 수집기는 시세 공급원과 저장소의 공개 인터페이스만 안다. 실패는 공급원마다 다른 코드가 아니라 종류(`FailureKind`)로 처리한다([8절](#8-실패-처리)).
- 서버는 분봉을 최근 1년치만 보관한다. 빠뜨린 날은 1년 뒤에 되살릴 수 없으므로, 확실하지 않은 것을 "받았다"나 "거래 없음"으로 적지 않는다. 테마·업종 파일은 지나간 날의 것을 아예 받을 수 없다([11절](#11-테마업종-원본)).
- 한 데이터 폴더에는 수집기 하나만 쓴다(분봉과 일봉을 동시에 돌리지 않는다). 여러 프로세스가 함께 쓰는 경우는 다루지 않는다. 읽기는 언제든 된다. 다만 수정주가를 바꿔 쓰는 동안의 읽기는 오류가 날 수 있다([6.5](#65-바꿔-쓰다가-멈췄을-때)).

## 2. 패키지 구조

```text
src/roboframework/
├── storage/
│   ├── __init__.py        # 공개 심볼을 다시 내보냄
│   ├── files.py           # 파일 경로, 바꿔치기 쓰기, 예외
│   ├── tables.py          # 저장소가 함께 쓰는 Parquet 쓰기·읽기와 값 검사
│   ├── minute_bars.py     # 1분봉 저장소
│   ├── daily_bars.py      # 일봉 저장소(원주가, 수정주가)
│   ├── reference_data.py  # 증권그룹과 지수 종가 저장소
│   ├── master_files.py    # 테마·업종 원본 저장소
│   ├── collection_log.py  # 분봉의 날짜·종목별 수집 기록
│   └── collection_state.py # 멈춤과 실패 기록, API 호출 수, 수정주가의 진행
└── collector/
    ├── __init__.py        # 공개 심볼을 다시 내보냄
    ├── failures.py        # 실패 처리(다시 시도, 멈춤, 알림)
    ├── minute_bars.py     # 1분봉 수집기
    ├── daily_bars.py      # 일봉, 증권그룹, 지수 종가 수집기
    └── master_files.py    # 테마·업종 원본 수집기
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
| 증권그룹 | `marketdata/security_group/<시장>/groups.json` |
| 지수 종가 | `marketdata/index_daily/<시장>/<지수>.parquet` |
| 테마·업종 원본 | `marketdata/master_file/<시장>/<연도>/<YYYY-MM-DD>/<파일 이름>.zip` |
| 테마·업종 원본의 받은 기록 | `marketdata/master_file/<시장>/<연도>/<YYYY-MM-DD>/<파일 이름>.json` |
| 멈춤 기록 | `marketdata/collection_stop/<시장>/<수집 단계>.json` |
| 실패 기록 | `marketdata/collection_failure/<시장>/<수집 단계>.json` |
| API 호출 수 | `marketdata/api_calls/<시장>/<공급원>.json` |
| 수정주가의 진행 | `marketdata/daily_adjusted_progress/<시장>/progress.json` |

- `<시장>`은 `Market` 값(`KR`)이고, 날짜는 시장 시간대의 날짜다. 분봉은 하루치 전종목이, 일봉은 한 해치 전종목이 파일 하나다.
- [market_folder](../../../src/roboframework/storage/files.py#market_folder)`(data_dir, kind, market) -> Path`가 시장 하나의 폴더를 만든다. `market`이 `Market`이 아니면 `TypeError`다.
- [require_day](../../../src/roboframework/storage/files.py#require_day)`(day, name) -> date`는 값이 `date`인지 검사한다. `datetime`이면 시간대가 모호하므로 `TypeError`다.
- [day_path](../../../src/roboframework/storage/files.py#day_path)`(data_dir, kind, market, day, suffix) -> Path`가 이 경로를 만든다. `market`이 `Market`이 아니거나 `day`가 `date`가 아니면(`datetime` 포함) `TypeError`다.
- [write_atomically](../../../src/roboframework/storage/files.py#write_atomically)`(path, write) -> None`은 같은 폴더의 임시 파일 `.<파일 이름>.tmp`에 `write(임시 경로)`로 쓰고, 디스크에 내린 뒤(`fsync`) `os.replace`로 바꿔 넣는다. 폴더가 없으면 만든다.
  - 쓰다가 예외가 나면 임시 파일을 지우고 그 예외를 낸다. 원래 파일은 그대로다.
  - 프로세스가 강제로 끝나면 임시 파일이 남을 수 있지만, 이름이 달라 읽지 않고 다음 쓰기가 덮어쓴다.
- [StorageError](../../../src/roboframework/storage/files.py#StorageError)는 저장된 파일을 읽을 수 없을 때(깨짐, 형식이 다름)의 예외다. 메시지에 파일 경로를 넣는다. 깨진 파일을 없는 것으로 보고 덮어쓰지 않는다. 사용자가 그 파일을 지우면 수집기가 그날을 다시 받는다([5.3](#53-빠진-날-찾기)).
- [read_json](../../../src/roboframework/storage/files.py#read_json)`(path, version, parse, default)`는 `version`이 맞는 JSON 파일을 읽어 `parse`로 바꾼다. 파일이 없으면 `default`이고, 읽을 수 없거나 `parse`가 형식 오류를 내면 `StorageError`다. [write_json](../../../src/roboframework/storage/files.py#write_json)`(path, version, content)`는 `version`을 더해 `write_atomically`로 쓴다.

### 3.1 함께 쓰는 Parquet 처리

[roboframework.storage.tables](../../../src/roboframework/storage/tables.py)에 있다. 저장소 안에서만 쓰고 `roboframework.storage`가 다시 내보내지 않는다.

- [write_table](../../../src/roboframework/storage/tables.py#write_table)`(path, table)`: `symbol`, `start` 순서로 정렬해 `write_atomically`로 쓴다. 압축은 zstd, 행 묶음은 5만 행이다.
- [read_table](../../../src/roboframework/storage/tables.py#read_table)`(path, schema, columns, filters)`: 열 이름이나 타입이 `schema`와 다르거나 읽을 수 없으면 `StorageError`다.
- [drop_symbols](../../../src/roboframework/storage/tables.py#drop_symbols)`(table, symbols)`: 그 종목들의 행을 뺀 표.
- [value_problem](../../../src/roboframework/storage/tables.py#value_problem)`(bar) -> str | None`: [4.2](#42-저장할-수-있는-봉)의 가격과 거래량 규칙에 어긋나면 그 까닭을 돌려준다.
- [price_problem](../../../src/roboframework/storage/tables.py#price_problem)`(price) -> str | None`: 가격 하나를 같은 규칙으로 본다.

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
| `stops` | `StopLog` | 멈춤 기록([8.3](#83-멈춤-기록)) |
| `calendar_instruments` | `Sequence[Instrument]` | 거래일을 알아낼 기준 종목. 거래가 거의 멈추지 않는 종목(예: 삼성전자, KODEX 200)을 둘 이상 주는 편이 좋다. 비었으면 `ValueError`다. |
| `clock` | `Callable[[], datetime] \| None` | 지금 시각. `None`이면 UTC 지금이다. |
| `sleep` | `Callable[[float], None] \| None` | 다시 시도하기 전에 초만큼 기다리는 함수. `None`이면 `time.sleep`이다. |
| `on_stop` | `Callable[[StopRecord], None] \| None` | 멈췄을 때 부르는 함수([8.4](#84-알림)). 기본은 없음. |
| `flush_every` | `int` | 이만큼의 종목을 받을 때마다 저장한다. 기본 100. 1보다 작으면 `ValueError`다. |

- 거래일: 공급원의 추상 클래스에는 휴장일 조회가 없다. 그래서 기준 종목의 일봉이 하나라도 있는 날을 거래일로 본다. 휴장일은 기록하지 않으므로, 공급원의 일봉이 늦어 빠진 날은 다음 실행에서 다시 찾는다.
- 아래 메서드의 `instruments`는 국내 주식이나 ETF여야 하고 종목 코드가 겹치지 않아야 한다. 아니면 `ValueError`다.

### 5.3 빠진 날 찾기

`find_missing(instruments, start: date, end: date) -> tuple[MissingDay, ...]`는 `start`부터 `end`까지(양 끝 포함) 장이 끝난 거래일 가운데 받을 종목이 남은 날을 오랜 날부터 돌려준다. [MissingDay](../../../src/roboframework/collector/minute_bars.py#MissingDay)는 `day`와 `instruments`다.

- 받을 종목: 기록이 없거나, `FAILED`이거나, `RECEIVED`인데 그날 파일에 봉이 없는 종목.
- `start`가 `end`보다 늦으면 `ValueError`다. 기준 종목의 일봉을 받지 못하면 거래일을 알 수 없으므로, [8절](#8-실패-처리)대로 다시 시도하고 그래도 안 되면 멈춘다. 기준 종목은 건너뛸 수 없으므로 `INSTRUMENT`도 바로 멈춘다.

### 5.4 하루 받기

`collect_day(instruments, day: date) -> DayResult`는 그날 받을 종목([5.3](#53-빠진-날-찾기))만 하나씩 받는다. 이미 끝난 종목은 공급원을 부르지 않는다. 장이 끝나지 않은 날이면 [SessionNotSettledError](../../../src/roboframework/collector/minute_bars.py#SessionNotSettledError)(`ValueError`의 하위 예외)를 낸다.

- 실패는 [8절](#8-실패-처리)을 따른다. 종목만의 실패(`INSTRUMENT`)는 `FAILED`로 적고 다음 종목으로 간다. 그 밖에는 다시 시도하거나 멈춘다.
  - 받은 봉을 저장할 수 없으면(`MinuteBarError`) 코드가 `MinuteBarError`인 `INSTRUMENT`로 본다. 응답은 읽혔고 값 하나가 저장 규칙을 벗어난 것이라, 한 종목 때문에 전체를 멈추지 않는다. 그 값은 저장하지 않으며, 여러 종목이 잇따라 그러면 멈춘다.
  - 멈추면 그때까지 받은 봉과 기록을 저장한 뒤 `CollectionStopped`를 낸다. 그 종목 탓일 수 있는 종류([8.6](#86-실패한-것의-차례))로 멈췄으면 그 종목도 `FAILED`로 적고, 다른 종류면 멈춘 종목을 기록하지 않아 다음에 그 종목부터 이어 받는다.
- 빈 결과의 뜻 구분: 휴장일이거나 공급원이 보관하는 기간(1년)을 지난 날도 빈 결과가 온다. 그래서 이번 `collect_day` 호출에서 아직 봉을 받은 종목이 없고 기준 종목도 확인하지 않았을 때 빈 결과가 오면 기준 종목의 1분봉을 받아 본다. 전에 저장한 봉은 근거로 쓰지 않는다. 그때는 주던 날이라도 지금은 보관 기간이 지났을 수 있기 때문이다.
  - 기준 종목에 봉이 있으면 공급원이 그날을 주는 것이므로 `EMPTY`로 적는다.
  - 기준 종목도 모두 비었으면 그날을 줄 수 없는 것이다. `EMPTY`로 적지 않고 그날을 멈추며 결과의 `unavailable`이 참이다. 그 종목의 기록은 건드리지 않으므로, 전에 `FAILED`였으면 `FAILED`로, 기록이 없었으면 없는 채로 남는다.
  - 기준 종목을 받다가 실패하면 그 종목의 실패로 보고 위와 같이 처리한다.
- 저장 순서: `flush_every` 종목마다, 그리고 끝에서 봉을 먼저 저장하고 기록을 나중에 쓴다. 그 사이에 멈추면 봉만 있고 기록이 없는데, 다음에 다시 받아 같은 종목의 행을 바꾸므로 겹치지 않는다.
- [DayResult](../../../src/roboframework/collector/minute_bars.py#DayResult): `day`, 이번에 받은 `received`, 거래가 없던 `empty`, 실패한 `failed`(모두 종목의 튜플), `unavailable: bool`.

### 5.5 여러 날 받기

`collect_days(instruments, start: date, end: date) -> tuple[DayResult, ...]`는 `find_missing`이 찾은 날을 오랜 날부터 하나씩 `collect_day`로 받는다. 오랜 날이 공급원에서 먼저 사라지기 때문이다.

- 건강한 종목의 새 날을 오랜 날부터 먼저 받는다. 그 뒤에 전에 `FAILED`로 적은 날·종목과, 실패가 풀리지 않은 종목의 새 날을 함께, 마지막으로 실패한 지 오래된 것부터 날과 관계없이 받는다([8.6](#86-실패한-것의-차례)). 그래서 같은 날의 결과가 여럿일 수 있다.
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
- `listed_ranges(market) -> dict[Instrument, tuple[date, date]]`: 종목별로 저장된 첫날과 마지막 날. 거래가 없던 날도 센다. 봉을 만들지 않고 열만 훑으므로 전체 기간이어도 빠르다.

### 6.4 수정주가

- [AdjustedDay](../../../src/roboframework/storage/daily_bars.py#AdjustedDay): 하루의 값. `day: date`, `bar: Bar | None = None`(거래가 없던 날은 `None`), `ex_code: str | None = None`, `split_rate: Decimal | None = None`(0보다 큼). 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다.
- [AdjustedDailyBarStore](../../../src/roboframework/storage/daily_bars.py#AdjustedDailyBarStore)`(data_dir)`. 날짜 범위와 `symbols`의 뜻은 6.3과 같다.
  - `replace(market, days: Mapping[Instrument, Sequence[AdjustedDay]]) -> None`: 준 종목의 **전체 기간**을 바꾼다. 준 날이 없는 연도의 파일에서도 그 종목의 옛 행을 지우므로 옛 값이 남지 않는다. 여러 종목을 함께 주면 연도 파일을 한 번씩만 다시 쓴다. 빈 기간을 준 종목이 있으면 `DailyBarError`다. 공급원의 빈 응답 하나로 전체 기간을 지우지 않기 위해서다.
  - `update(market, days) -> None`: 준 종목의 준 날만 바꾸고 다른 날은 둔다. 매일 하루치를 더할 때 쓴다. 이미 저장된 값과 같은 수정 기준의 값만 준다. 기준이 바뀌었으면 `replace`를 쓴다. 저장소는 기준이 바뀌었는지 알 수 없고, 부르는 쪽이 [6.6](#66-수정주가를-다시-받을-종목-찾기)으로 찾는다.
  - 쓰기 전에 종목마다 [check_adjusted_days](../../../src/roboframework/storage/daily_bars.py#check_adjusted_days)`(instrument, days) -> None`로 검사한다. 저장할 수 없으면 `DailyBarError`다. 부르는 쪽이 한 종목의 값만 먼저 검사할 때도 쓴다.
  - 두 쓰기 모두 한 종목의 날은 순서대로 늘어야 한다. 같은 날이 두 번 있으면 `DailyBarError`다.
  - `read_days(market, start, end, symbols=None) -> dict[Instrument, tuple[AdjustedDay, ...]]`: 거래가 없던 날과 락 구분, 분할 비율까지 돌려준다.
  - `read_bars(market, start, end, symbols=None)`: 원주가의 `read_bars`와 같은 모양으로 봉만 돌려준다. 그래서 통계량과 백테스트는 두 저장소를 바꿔 쓸 수 있다.
  - `last_days(market) -> dict[Instrument, tuple[date, date | None]]`: 종목별로 저장된 마지막 날과, 그 가운데 거래가 있던 마지막 날(없으면 `None`). 봉을 만들지 않고 열만 훑는다. 값을 이어 쓰는 것이 아니므로 `incomplete`인 종목이 있어도 읽는다.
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

일봉 수집기([9.4](#94-수정주가))가 따르는 근거다.

락 구분과 분할 비율만으로는 액면분할을 놓친다. 카카오의 5:1 액면분할(2021-04-15) 앞뒤로 락 구분은 모두 `00`, 분할 비율은 모두 `0.00`이었다([실제 응답 확인](../../../reference/api/kis/실제응답확인.md#국내주식기간별시세fhkst03010100)). 그래서 아래 가운데 하나라도 맞으면 그 종목의 전체 기간을 다시 받아 `replace`한다.

| 신호 | 어디서 | 놓치는 것 |
| --- | --- | --- |
| 락 구분이나 분할 비율이 있다 | 새로 받은 `AdjustedDay` | 액면분할 |
| 상장주식수가 앞 저장일과 다르다(주식만) | 원주가 저장소의 `read_listed_shares` | 주식 수가 그대로인 락(배당락 등). 원주가는 다음 영업일 오후에 올라오므로 하루 늦다. |
| 다시 받은 값이 저장한 값과 다르다 | 새로 받은 봉과 수정주가 저장소의 같은 날 봉 | 받은 범위에 저장한 봉이 겹치지 않으면 알 수 없다. |

- 셋째 신호가 수정 기준이 바뀐 것을 직접 본다. 그러려면 하루치를 더할 때 새 날만 받지 않고, 저장된 날 가운데 **거래가 있던** 마지막 날까지 거슬러 겹쳐 받는다. 분할 앞에는 며칠 거래가 멈추므로(카카오는 3거래일) 거래가 없던 날만 겹치면 비교할 봉이 없다.
- ETF는 상장주식수를 보지 않는다(사용자 결정 E227). 설정과 환매로 거의 날마다 바뀌어, 보면 거의 모든 ETF의 전체 기간을 날마다 다시 받게 되기 때문이다. ETF의 분할은 나머지 두 신호로 알아낸다.
  - 남는 빈틈: 분할된 날 저녁에 새 날은 새 기준으로 왔는데 지난 날은 아직 옛 기준이고 락 구분과 분할 비율도 없으면 알아내지 못한다. 다음 날부터는 분할된 날부터만 겹치기 때문이다. 이런 응답을 본 적은 없다.
- 주식의 상장주식수는 유상증자나 전환사채 전환으로도 바뀐다. 이때 다시 받는 것은 호출이 늘 뿐 값은 틀리지 않으므로 가리지 않는다.
- 상장주식수의 비율로 수정주가를 직접 계산하지 않는다. 카카오의 주식 수는 정확히 5배였지만 수정주가의 조정 비율은 호가 단위로 맞춘 기준가 때문에 4.982배였다.

## 7. 증권그룹과 지수 종가

백테스트가 주식만 고르고(리츠와 펀드를 빼고) KOSPI와 견주는 데 쓴다. [roboframework.storage.reference_data](../../../src/roboframework/storage/reference_data.py)에 있다. 값은 공급원에서 다시 받을 수 있다.

### 7.1 증권그룹

[SecurityGroupStore](../../../src/roboframework/storage/reference_data.py#SecurityGroupStore)`(data_dir)`. 종목 코드별 증권그룹(`ST` 주권, `RT` 리츠, `IF` 인프라펀드, `MF` 투자회사 등)을 시장마다 JSON 파일 하나에 둔다.

```json
{"version": 1, "groups": {"005930": "ST", "330590": "RT"}}
```

- `read(market) -> dict[str, str]`: 종목 코드 순서다. 파일이 없으면 비었다. 파일을 읽을 수 없거나 형식이 틀리면 `StorageError`다.
- `update(market, groups: Mapping[str, str]) -> None`: 준 종목만 바꾸고 나머지는 둔다. 빈 값이면 아무것도 쓰지 않는다.
- 증권그룹은 영문 대문자와 숫자 두 글자다. 종목 코드는 비지 않은 문자열이다. 값이 틀리면 쓰기 전에 `ValueError`, 타입이 틀리면 `TypeError`다.
- 표 하나가 수천 줄이고 늘 모두 읽으므로 Parquet가 아니라 사람이 볼 수 있는 JSON으로 둔다.

### 7.2 지수 종가

[IndexCloseStore](../../../src/roboframework/storage/reference_data.py#IndexCloseStore)`(data_dir)`. 지수 하나의 일별 종가 전체 기간을 Parquet 파일 하나에 둔다. 10년이 약 2,500줄이라 연도로 나누지 않는다. 그래서 쓰다가 멈춰도 일부 연도만 바뀐 상태가 없다.

| 열 | Parquet 타입 | 뜻 |
| --- | --- | --- |
| `day` | date32 | 시장 시간대의 날짜 |
| `close` | decimal(18, 4) | 종가 |

- 두 열 모두 빈 값이 없고 행은 날짜 순서다. 열이 다르면 `StorageError`다.
- `read(market, index, start, end) -> dict[date, Decimal]`: 양 끝을 포함한 기간의 종가를 날짜 순서로 돌려준다. 저장하지 않은 날은 넣지 않고, 파일이 없으면 비었다. `start`가 `end`보다 늦으면 `ValueError`다.
- `update(market, index, closes: Mapping[date, Decimal]) -> None`: 준 날만 바꾸고 나머지는 둔다. 빈 값이면 아무것도 쓰지 않는다.
- `index`는 파일 이름이 되므로 영문 대문자와 숫자만 된다. KOSPI는 `"KOSPI"`다. 종가는 0보다 크고 [4.2](#42-저장할-수-있는-봉)의 가격 규칙에 맞아야 한다. 값이 틀리면 쓰기 전에 `ValueError`, 타입이 틀리면 `TypeError`다.
- 이름 `"CD91"`에는 지수 종가가 아니라 **CD 91일물 금리의 연이율(%)**을 둔다. 3.42는 연 3.42%다. 백테스트의 무위험 수익률에 쓴다. 날짜별 값 하나라는 모양이 같아 새 파일 형식을 만들지 않고, 열 이름은 `close` 그대로다.
  - 금리는 0 이하일 수도 있지만 저장소는 0 이하를 거부한다. 그런 값이 오면 어떻게 되는지는 [9.5](#95-cd-91일-금리)에 있다.

## 8. 실패 처리

모든 수집기가 함께 쓴다. [roboframework.collector.failures](../../../src/roboframework/collector/failures.py)에 있다. 공급원은 실패를 [에러 종류](Connectors.md#63-에러-종류)로 알려 주고, 수집기는 종류만 보고 아래 표대로 한다.

### 8.1 처리표

| 종류 | 다시 시도와 간격 | 멈추는 횟수 | 언제 이어서 하는지 | 사용자가 할 일 |
| --- | --- | --- | --- | --- |
| `AUTH` | 안 함 | 1번(바로) | 사용자가 고친 뒤의 다음 실행 | 키, 만료일, 이용 신청, 허용 IP를 확인한다 |
| `RATE_LIMIT` | 2초, 10초 뒤 | 3번 | 다음 실행 | 없음. 되풀이되면 호출 간격을 늘린다 |
| `DAILY_LIMIT` | 안 함 | 1번(바로) | 한국 시각으로 다음 날 0시 뒤의 실행. 그 전에는 실행해도 공급원을 부르지 않는다 | 없음 |
| `TRANSIENT` | 5초, 30초 뒤 | 3번 | 다음 실행 | 없음. 되풀이되면 인터넷 연결과 공급원의 공지를 확인한다 |
| `INSTRUMENT` | 안 함. 실패로 적고 다음 종목으로 간다 | 다른 종목까지 이어서 3번 | 다음 실행. 실패한 종목만 다시 받는다 | 적힌 종목과 코드를 확인한다 |
| `MALFORMED` | 안 함. 저장하지 않는다 | 1번(바로) | 사용자가 고친 뒤의 다음 실행 | 공급원의 응답 형식이 바뀌었는지 확인하고 프로그램을 고친다 |
| `STORAGE` | 안 함 | 1번(바로) | 사용자가 고친 뒤의 다음 실행 | 디스크의 남은 공간, 폴더 권한, 로그에 적힌 깨진 파일을 확인한다 |
| `NOT_READY` | 안 함. 저장하지 않고 다음 날이나 종목으로 간다 | 멈추지 않고 세지도 않는다 | 다음 실행 | 없음 |
| `UNKNOWN` | 5초, 30초 뒤 | 3번 | 다음 실행 | 적힌 코드의 뜻을 찾아 에러 종류에 더한다 |

- 간격만 코드로 가리는 예외가 하나 있다. `EGW00133`(한국투자증권 접근 토큰 발급 횟수)은 `RATE_LIMIT`이지만 1분이 지나야 풀리므로([코드표](Connectors.md#63-에러-종류)) 61초씩 기다린다.
- 자료가 아직 올라오지 않은 것(빈 결과, 일부만 올라온 `NOT_READY`)은 실패가 아니다. 세지 않고 다음 실행에서 다시 받는다.
- 저장소의 `StorageError`와 `OSError`는 `STORAGE`다. 코드는 `OSError`면 `ENOSPC` 같은 오류 이름이고, `StorageError`면 그 이름이다. 공급원이 준 값을 저장소가 받지 않으면(`ValueError`) `MALFORMED`다.
- 사용자가 고쳐야 하는 종류도 다음 실행을 막지 않는다. 고쳤는지는 불러 봐야 알 수 있고, 안 고쳤으면 한 번 만에 다시 멈춘다.
- 하루 한도가 0시에 풀린다는 것은 추정이다. 아직 풀리지 않았으면 한 번 만에 다시 멈춘다.

### 8.2 횟수 세기

- 횟수는 이유마다 센다. 이유는 종류와 코드다. 한 이유가 표의 횟수에 이르면 멈춘다. 간격은 그 이유의 몇 번째 실패인지로 고른다.
- 공급원 호출이 성공했을 때만 모든 이유를 함께 0으로 되돌린다. 다른 이유의 실패는 되돌리지 않으므로, 두 이유가 번갈아 나도 끝난다. 빈 결과도 성공이다.
- 멈추면 세기가 끝나고, 다음 실행은 0부터 센다.

### 8.3 멈춤 기록

[roboframework.storage.collection_state](../../../src/roboframework/storage/collection_state.py)에 있다.

- [StopRecord](../../../src/roboframework/storage/collection_state.py#StopRecord): 멈춤 하나. `collector`(수집 단계), `kind`(에러 종류의 글자), `code`, `day`, `symbol`(멈춘 날과 종목. 해당이 없으면 `None`), `action`(사용자가 할 일), `stopped_at`, `resume_at`(다시 시작할 수 있는 시각. 사용자가 먼저 고쳐야 하면 `None`), `resolved_at`(풀린 시각. 아직이면 `None`). `is_open`은 풀리지 않았으면 참이다.
- [StopLog](../../../src/roboframework/storage/collection_state.py#StopLog)`(data_dir)`: 수집 단계마다 마지막 멈춤 하나를 JSON 파일에 둔다. `read(market, collector) -> StopRecord | None`, `read_all(market) -> tuple[StopRecord, ...]`, `write(market, record) -> None`. 시각은 UTC로 저장한다.
- 수집 단계의 이름: `minute_bars`, `daily_raw`, `index_close`, `interest_rate`, `security_group`, `daily_adjusted`, `master_theme`, `master_sector`, `master_kospi`, `master_kosdaq`.
- 다음 실행이 멈춘 곳(같은 날과 종목)을 성공하거나 끝까지 마치면 `resolved_at`을 적는다. 기록은 지우지 않는다. `STORAGE`는 끝까지 마쳤을 때만 푼다. 읽기가 된다고 쓰기도 되는 것은 아니기 때문이다.
- 멈춤 기록이 깨졌으면 `STORAGE`로 한 번 멈추면서 새 기록으로 바꿔 쓴다. 시세가 아니라 상태라서 잃어도 되고, 깨진 채로 두면 수집이 계속 막힌다.
- 멈춤 기록을 쓰지 못해도(디스크가 가득 찼을 때) 로그와 알림과 예외는 그대로 나간다.
- 공급원 예외의 글은 로그, 멈춤 기록, 수집 기록에 넣지 않는다. 종류와 코드만 적는다. 공급원이 키를 가리지만, 그것을 놓쳐도 파일에 남지 않게 하기 위해서다. 글은 `CollectionStopped`의 원인 예외(`__cause__`)에서 본다. 저장소 예외의 글은 깨진 파일의 경로를 알려야 하므로 로그에 남긴다.

### 8.4 알림

- `on_stop`을 주면 멈춤 기록을 쓴 뒤에 `StopRecord`를 넘겨 부른다. 이 함수가 예외를 내면 예외의 종류만 로그에 남기고 계속한다. 그 글에는 알림 서비스의 키가 있을 수 있다.
- 하루 한도의 알림은 그날 한 번만 보낸다. 같은 수집 단계가 그날 이미 알렸거나, 다른 단계가 그날 같은 코드로 멈췄으면 다시 부르지 않는다.

### 8.5 FailureGuard

- [CollectionStopped](../../../src/roboframework/collector/failures.py#CollectionStopped): 수집이 멈췄다는 예외. `record`가 `StopRecord`이고 `reason`이 종류와 코드만 담은 글이며, `may_be_item`은 그 날이나 종목 탓일 수 있는 종류면 참이다. 수집기의 공개 메서드는 멈출 때 이것을 낸다.
- [FailureGuard](../../../src/roboframework/collector/failures.py#FailureGuard)`(*, collector, stops, clock, sleep=None, on_stop=None, failures=None)`: 수집 단계 하나의 실패를 처리한다. `failures`는 [8.6](#86-실패한-것의-차례)의 `FailureLog`다.
  - `start()`: 실행을 시작할 때 부른다. 풀리지 않은 `DAILY_LIMIT`이 있고 `resume_at` 전이면 기록을 바꾸거나 알리지 않고 `CollectionStopped`를 낸다.
  - `call(fetch, *, day=None, symbol=None, key=None, skippable=False)`: `fetch()`를 부르고 `MarketDataError`를 표대로 처리한다. `skippable`이면 `INSTRUMENT`를 세고 그 예외를 그대로 내므로, 부르는 쪽이 실패로 적고 다음 종목으로 간다. 아니면 `INSTRUMENT`도 바로 멈춘다. `NOT_READY`는 늘 세지 않고 그대로 낸다. `key`를 주면 실패를 그 이름으로 적고 성공하면 지운다.
  - `storage(action, *, day=None, symbol=None, key=None)`: 저장소를 읽거나 쓰는 `action()`을 부르고 실패하면 멈춘다. 저장할 수 없는 값(`MALFORMED`)이면 `key`로 적는다.
  - `in_turn(items, key)`: 받을 것을 8.6의 차례로 늘어놓는다. `key(item)`이 적을 때의 이름이다.
  - `finish()`: 할 일을 끝까지 마쳤을 때 부른다. 이번 실행에서 성공한 호출이 있으면 멈춤을 푼다. `STORAGE`는 호출이 없어도 푼다.
- [failure_reason](../../../src/roboframework/collector/failures.py#failure_reason)`(error: MarketDataError) -> str`: `INSTRUMENT EGW00123`처럼 종류와 코드만 담은 글. 수집 기록의 `error`에 쓴다.
- [storage_failure](../../../src/roboframework/collector/failures.py#storage_failure)`(error) -> MarketDataError`: 저장소의 예외를 8.1의 종류와 코드로 바꾼다.

### 8.6 실패한 것의 차례

늘 실패하는 종목이나 날이 있으면 그 앞에서 멈춘다. 다음 실행이 같은 순서로 물으면 거기서 다시 멈춰 뒤의 것을 영영 받지 못한다. 그래서 분봉과 일봉 수집기가 모두 다음 차례를 따른다. 테마·업종 원본은 파일마다 따로 처리하므로 차례가 필요 없다([11.4](#114-실패)).

- 전에 실패하지 않은 것을 먼저, 원래 순서대로 묻는다.
- 그 뒤에 실패한 것을 마지막으로 실패한 지 오래된 것부터 묻는다. 다시 실패하면 맨 뒤로 간다.
- 건너뛴 실패뿐 아니라 멈추게 한 실패도 적는다. 적는 종류는 그 날이나 종목 탓일 수 있는 `INSTRUMENT`, `TRANSIENT`, `MALFORMED`, `UNKNOWN`이다. 한 종목에만 늘 서버 오류나 틀린 응답이 올 수도 있기 때문이다. `AUTH`, `RATE_LIMIT`, `DAILY_LIMIT`, `STORAGE`는 무엇을 물어도 같으므로 적지 않고, 멈춘 곳부터 이어 받는다.
- 차례는 [in_turn](../../../src/roboframework/collector/failures.py#in_turn)`(items, failed_at)`이 정한다. `failed_at(item)`은 마지막으로 실패한 시각이고, 실패하지 않았으면 `None`이다.
- 분봉은 같은 종목에 날마다 새로 받을 날이 생긴다. 늘 실패하는 종목의 새 날을 먼저 물으면 거기서 멈춰, 하루 한 번 실행으로는 옛 실패에 영영 이르지 못한다. 서버는 분봉을 1년만 보관하므로 그 날은 되살릴 수 없게 된다. 그래서 **실패가 풀리지 않은 종목**의 새 날은 처음 묻는 것이어도 실패한 것과 함께 세우고, 그 종목이 마지막으로 실패한 시각을 차례로 쓴다. 시각이 같으면 새 날이 실패한 날보다 먼저다.
  - 실패가 풀리지 않은 종목은 마지막 시도가 `FAILED`인 종목이다. 한 번이라도 다시 성공하면 건강한 종목이고, 옛 실패만 뒤에서 차례를 기다린다. 하루만 받으라고 해도 알 수 있게, 받을 기간보다 14일 앞의 수집 기록까지 본다.
- 하루 한 번만 실행해도 거듭하면 실패한 것을 모두 한 번씩 다시 묻는다. 물어서 실패한 것은 그때의 시각으로 맨 뒤로 가고, 늘 실패하는 종목의 새 날도 그 종목의 마지막 실패 시각을 받으므로, 어떤 실패의 앞에 선 것은 실행마다 줄어든다. 다음 경우에는 참이 아니다.
  - 전에 실패한 적이 없는 것이 실행마다 새로 실패해 먼저 멈출 때. 분봉은 날마다 다른 건강한 종목 셋이 잇따라 실패할 때, 원주가는 날마다 새 날이 실패할 때다. 이때는 공급원 전체의 문제로 본다.
  - 처음 실패하는 종목 셋이 붙어 있거나, 한 종목이 한 번에 멈추게 하는 종류(`MALFORMED`)나 다시 시도해도 같은 `UNKNOWN`, `TRANSIENT`로 처음 실패하면 그날은 거기서 멈추고, 뒤의 건강한 종목은 다음 실행에서 받는다. 그 종목들이 실패로 적힌 다음부터는 건강한 종목의 새 날을 그날 받는다.
  - `AUTH`처럼 무엇을 물어도 나는 실패로 멈춰 있는 동안.
- 일봉의 증권그룹과 수정주가는 종목마다 실행에 한 번만 묻고 성공할 때까지 실패로 남으므로, 늘 실패하는 종목이 새 것으로 앞에 서는 일이 없다.
- 분봉은 수집 기록의 `FAILED`와 `collected_at`을 쓴다. 일봉의 단계들은 [FailureLog](../../../src/roboframework/storage/collection_state.py#FailureLog)`(data_dir)`에 [FailureRecord](../../../src/roboframework/storage/collection_state.py#FailureRecord)(`failed_at`, `reason`: 종류와 코드)를 이름별로 둔다. 이름은 원주가, 지수 종가, 금리가 날짜(지수와 금리는 묻는 기간의 첫날), 증권그룹과 수정주가가 종목 코드다. `read(market, collector) -> dict[str, FailureRecord]`, `put(market, collector, key, record: FailureRecord | None) -> None`(`None`이면 지움)이다.

## 9. 일봉 수집기

[roboframework.collector.daily_bars](../../../src/roboframework/collector/daily_bars.py)에 있다. 국내 시장만 다룬다.

### 9.1 만들기

[DailyBarCollector](../../../src/roboframework/collector/daily_bars.py#DailyBarCollector)의 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 뜻 |
| --- | --- | --- |
| `raw_source` | [RawPriceSource](../../../src/roboframework/collector/daily_bars.py#RawPriceSource) | `get_daily_prices(day)`를 주는 공급원(`DataGoKrDailyPriceSource`) |
| `kis_source` | [KisPriceSource](../../../src/roboframework/collector/daily_bars.py#KisPriceSource) | `get_daily_records`, `get_security_group`, `get_kospi_closes`, `get_cd91_rates`를 주는 공급원(`KisMarketDataSource`, 실전 환경) |
| `data_dir` | `str \| os.PathLike` | 데이터 폴더. 이 문서의 저장소를 여기에 연다. 저장소가 일곱이라 하나씩 받지 않는다. |
| `clock`, `sleep`, `on_stop` | | [5.2](#52-만들기)와 같다. |
| `flush_every` | `int` | 수정주가와 증권그룹을 이만큼의 종목마다 저장한다. 기본 100. 1보다 작으면 `ValueError`다. |
| `raw_call_limit` | `int` | 원주가 공급원의 하루 호출 한도. 기본 10,000. 2보다 작으면 `ValueError`다. |

두 공급원의 타입은 필요한 메서드만 적은 `Protocol`이다.

`collect() -> DailyCollection`은 아래 다섯 단계를 원주가, 지수 종가, 증권그룹, 수정주가, 금리 순서로 한 번씩 한다. 매일 이것을 부른다. 단계마다 따로 부를 수도 있다.

- 앞 단계가 뒤 단계의 기준이 된다. 원주가가 종목과 상장주식수를, 지수 종가가 거래일을 알려 준다. 금리는 어느 단계의 기준도 아니라 맨 뒤에 둔다([9.5](#95-cd-91일-금리)).
- 한 단계가 멈추면 같은 문제에 걸리지 않을 단계는 계속하고, 끝에 처음 난 `CollectionStopped`를 낸다. 원주가는 공급원이 달라 다른 단계를 막지 않는다. 한국투자증권 단계가 `AUTH`, `RATE_LIMIT`, `DAILY_LIMIT`, `TRANSIENT`로 멈추면 나머지 한국투자증권 단계를 하지 않는다. `STORAGE`면 바로 모두 멈춘다.
- [DailyCollection](../../../src/roboframework/collector/daily_bars.py#DailyCollection): `raw: RawResult`, `index_days: tuple[date, ...]`, `groups: GroupResult`, `adjusted: AdjustedResult`, `rate_days: tuple[date, ...]`.

### 9.2 원주가

`collect_raw() -> RawResult`는 2020-01-02부터 오늘까지 받을 수 있는 평일 가운데 저장하지 않은 날을 오랜 날부터 하루씩 받는다. 전에 실패한 날은 [8.6](#86-실패한-것의-차례)대로 뒤로 간다.

- 받을 수 있는 날: [is_raw_day_published](../../../src/roboframework/collector/daily_bars.py#is_raw_day_published)`(day, now)`가 참인 날. 공급원은 다음 영업일 13시 뒤에 올린다. 다음 영업일을 다음 평일로 본다. 그날이 휴장일이면 이르게 물을 뿐이고, 빈 결과라 다음에 다시 받는다.
- 주식과 ETF 가운데 하나만 올라온 날은 공급원이 `NOT_READY`로 알린다. 빈 결과와 같이 저장하지 않고 다음 날로 가며, 다음 실행에서 다시 받는다.
- 빈 결과는 저장하거나 기록하지 않는다. 휴장일인지 늦게 올라오는지 알 수 없기 때문이다. 그래서 평일 휴장일은 실행할 때마다 다시 묻는다. 1년에 약 15일이라 7년치여도 약 200회다.
- 2020-01-02보다 이른 날은 공급원에 없으므로 묻지 않는다.
- [RawResult](../../../src/roboframework/collector/daily_bars.py#RawResult): `collected`(받아 저장한 날), `empty`(빈 결과이거나 일부만 올라온 날).

호출 수: [CallCountLog](../../../src/roboframework/storage/collection_state.py#CallCountLog)`(data_dir)`가 공급원마다 한국 날짜별 호출 수를 JSON 파일에 둔다. `read(market, source, day) -> int`, `add(market, source, day, count) -> None`이다.

- 하루치를 부르기 전마다(다시 시도할 때도) 2회를 먼저 적고 부른다. 부르다가 프로그램이 꺼져도 덜 세지 않기 위해서다. 실제로 덜 불렀어도 되돌리지 않는다. 주식과 ETF가 한 쪽씩이라 2회이고([호출 단위](Connectors.md#621-만들기와-호출-단위)), 하루 건수가 한 쪽(10,000건)을 넘게 되면 이 절을 고친다.
- 적으면 한도를 넘게 될 때는 부르지 않고 코드 `CALL_BUDGET`인 `DAILY_LIMIT`으로 멈춘다.
- 처음 받기는 약 1,800일 × 2회라 하루 한도 안이다.

### 9.3 지수 종가와 증권그룹

`collect_index_closes() -> tuple[date, ...]`는 KOSPI 종가의 빠진 날을 받아 [7.2](#72-지수-종가)에 쌓고, 새로 저장한 날을 돌려준다.

- 빠진 날: 원주가가 있는데 종가가 없는 날과, 저장된 마지막 종가 뒤의 평일 가운데 장이 끝난 날([5.1](#51-장이-끝난-날)). 처음에는 2020-01-02부터 모두다. 사이에 저장된 날이 없는 빠진 날끼리 묶어 한 번에 묻는다.
- 원주가가 있는 날의 종가가 오지 않으면 경고를 로그에 남기고 다음 실행에서 다시 묻는다.

`collect_security_groups() -> GroupResult`는 원주가에 있는 종목 가운데 증권그룹을 모르는 종목만 받아 [7.1](#71-증권그룹)에 쌓는다. ETF와 상장폐지된 종목도 받는다.

- 실패한 종목은 [8.6](#86-실패한-것의-차례)대로 적어 두고 나머지를 먼저 받는다.
- [GroupResult](../../../src/roboframework/collector/daily_bars.py#GroupResult): `collected`, `failed`(종목의 튜플).

### 9.4 수정주가

`collect_adjusted() -> AdjustedResult`는 원주가에 한 번이라도 나온 모든 종목의 수정주가를 받는다. 상장폐지된 종목도 들어 있다.

받을 마지막 날은 종목마다 다르다.

- 원주가의 마지막 날에 있는 종목(상장 중): 저장된 지수 종가의 마지막 날. 원주가는 하루 늦게 오지만 수정주가와 지수는 그날 저녁에 온다. 지수가 원주가보다 늦으면 원주가의 마지막 날이다. 거래일이 늘지 않으면 이 날도 그대로라, 휴장일에 종목마다 헛되이 부르지 않는다.
- 원주가의 마지막 날에 없는 종목(상장폐지): 그 종목이 원주가에 나온 마지막 날. 여기까지 받았으면 다시 부르지 않는다.

진행: [AdjustedProgress](../../../src/roboframework/storage/collection_state.py#AdjustedProgress)를 [AdjustedProgressLog](../../../src/roboframework/storage/collection_state.py#AdjustedProgressLog)`(data_dir)`가 종목 코드별로 JSON 파일 하나에 둔다. `read(market) -> dict[str, AdjustedProgress]`, `update(market, records) -> None`이다.

| 필드 | 뜻 |
| --- | --- |
| `since` | 전체 기간을 받은 첫날. 그때 원주가에 있던 그 종목의 첫날이다. |
| `through` | 여기까지 받았다. |
| `shares_through` | 상장주식수의 변화를 확인한 마지막 날. ETF는 적기만 하고 쓰지 않는다 |
| `is_empty` | 공급원에 시세가 없는 상장폐지 종목이면 참 |

종목마다 다음과 같이 한다.

1. **전체 기간을 받아 `replace`한다**: 받은 적이 없거나, `incomplete_symbols`에 있거나, 저장소에 그 종목이 없거나, 저장된 날에 거래가 있던 날이 없거나, 원주가의 첫날이 `since`보다 이르거나, `shares_through` 뒤로 상장주식수가 바뀐 주식(ETF는 보지 않는다, [6.6](#66-수정주가를-다시-받을-종목-찾기)). 전체 기간은 원주가에 처음 나온 날부터다. 상장 전은 물어도 비어 호출만 는다.
2. 아니면 저장된 날 가운데 거래가 있던 마지막 날부터 **겹쳐 받는다**. 겹친 날의 봉이 저장한 것과 하나라도 다르거나 없거나, 새 날에 락 구분이나 분할 비율이 있으면 1로 간다. 겹친 날의 락 구분은 보지 않는다. 그날을 더할 때 이미 처리했기 때문이다.
3. 아무 신호도 없으면 새 날만 `update`한다.

- 저장소에 쓴 뒤에 진행을 적는다. 사이에 멈추면 같은 종목을 다시 받아 같은 값을 쓴다. 멈춘 `update`도 이렇게 다시 불린다.
- 상장 중인 종목의 `through`는 실제로 받은 마지막 날이다. 공급원이 늦어 마지막 날이 빠졌으면 다음 실행에서 다시 받는다.
- 전체 기간이 빈 결과이면 저장소를 바꾸지 않는다. 상장폐지되었고 저장된 값도 없는 종목만 `is_empty`로 적어 다시 부르지 않고, 나머지는 다음 실행에서 다시 받는다.
- 저장할 수 없는 값(`DailyBarError`)이 온 종목은 [5.4](#54-하루-받기)와 같은 까닭으로 `INSTRUMENT`로 보고, 그 값을 저장하지 않는다.
- 실패한 종목의 진행은 바꾸지 않는다. 실패한 종목은 [8.6](#86-실패한-것의-차례)대로 적어 두고 나머지를 다 받은 뒤에 받는다.
- 저장소의 연도 파일을 손으로 지웠으면 진행 파일도 지운다. 종목의 일부 연도만 없는 것은 알아내지 못한다.
- [AdjustedResult](../../../src/roboframework/collector/daily_bars.py#AdjustedResult): `replaced`, `updated`, `empty`, `failed`(모두 종목의 튜플). 새 날이 없던 종목은 넣지 않는다.

### 9.5 CD 91일 금리

`collect_interest_rates() -> tuple[date, ...]`는 CD 91일 금리의 빠진 날을 `get_cd91_rates`로 받아 [7.2](#72-지수-종가)의 `"CD91"`에 쌓고, 새로 저장한 날을 돌려준다. 맨 마지막에 한다. 시세와 다른 API라 혼자 계속 실패할 수 있는데, 앞에 두면 `TRANSIENT` 하나가 뒤의 한국투자증권 단계를 날마다 막기 때문이다. 다른 단계는 받은 것을 다시 받지 않으므로, 이미 받은 시세 폴더에서 다시 실행하면 금리만 새로 받는다(평일 휴장일의 원주가를 다시 묻는 것은 [9.2](#92-원주가)대로다).

- 빠진 날은 둘이다. 처음에는 2020-01-02부터 모두다.
  - 저장된 마지막 금리 뒤의 평일 가운데 장이 끝난 날([5.1](#51-장이-끝난-날)).
  - 저장된 마지막 금리 앞 14일 안에서, KOSPI 종가는 있는데 금리가 없는 날. 하루의 값이 다음 날 값보다 늦게 올라와도 채우기 위해서다.
- 빠진 날이 있으면 가장 이른 날부터 마지막 날까지 한 번에 묻고, 없으면 부르지 않는다. 긴 기간은 공급원이 나눠 묻는다.
- 금리가 없는 거래일은 실패가 아니다. 값이 오지 않은 날은 저장하지도 적지도 않는다. 14일이 지나면 다시 묻지 않으므로 실행마다 전체를 다시 묻는 일이 없다. 쓰는 쪽은 그날까지의 가장 최근 값을 쓴다.
- 새 값이 없고 마지막 금리가 14일보다 오래되었으면 경고를 로그에 남긴다. 값이 끊긴 것을 알아채기 위해서다.
- 0 이하의 금리가 오면 저장소가 거부하므로 `MALFORMED`(코드 `ValueError`)로 멈추고 알린다. 함께 온 다른 날도 저장하지 않으며, 전에 저장한 금리는 그대로다. 다음 실행도 같은 곳에서 멈추므로 조용히 빠지는 날은 없다. 다른 단계는 계속한다. 실제로 0 이하가 나오면 저장 규칙을 사용자에게 물어 바꾼다.

## 10. 테스트

외부 API를 부르지 않고, 수집기 테스트의 공급원은 가짜 `MarketDataSource`를 쓴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_files](../../../tests/unit/roboframework/storage/test_files.py) | 3절: 경로, 바꿔치기 쓰기, 쓰다가 실패해도 원래 파일이 남음 |
| [test_minute_bars](../../../tests/unit/roboframework/storage/test_minute_bars.py) | 4.1~4.3절: 열과 타입, 쓰고 읽기, 종목별 바꾸기, 저장할 수 없는 봉, 깨진 파일 |
| [test_collection_log](../../../tests/unit/roboframework/storage/test_collection_log.py) | 4.4절: 기록의 규칙, 쓰고 읽기, 깨진 기록 |
| [test_minute_collector](../../../tests/unit/roboframework/collector/test_minute_collector.py) | 5절: 장이 끝난 날, 빠진 날, 실패와 빈 날의 구분, 멈춘 뒤 이어 받기 |
| [test_daily_bars](../../../tests/unit/roboframework/storage/test_daily_bars.py) | 6절: 원주가의 날짜 바꾸기와 상장주식수, 수정주가의 종목 바꾸기와 하루 더하기, 여러 종목의 기간 읽기, 연도 경계, 멈춘 뒤의 상태와 되살리기 |
| [test_reference_data](../../../tests/unit/roboframework/storage/test_reference_data.py) | 7절: 증권그룹과 지수 종가의 쓰고 읽기, 일부만 바꾸기, 저장할 수 없는 값, 깨진 파일 |
| [test_collection_state](../../../tests/unit/roboframework/storage/test_collection_state.py) | 8.3, 8.6, 9.2, 9.4절: 멈춤과 실패 기록, 호출 수, 수정주가 진행의 쓰고 읽기와 깨진 파일 |
| [test_failures](../../../tests/unit/roboframework/collector/test_failures.py) | 8절: 종류마다의 다시 시도와 멈춤, 횟수 세기, 멈춤 기록과 풀림, 알림, 키 숨기기 |
| [test_daily_collector](../../../tests/unit/roboframework/collector/test_daily_collector.py) | 9절: 원주가의 빠진 날과 호출 한도, 지수와 증권그룹, 금리, 수정주가를 다시 받는 신호, 멈춘 뒤 이어 받기 |
| [storage/test_master_files](../../../tests/unit/roboframework/storage/test_master_files.py) | 11.1, 11.2절: 바이트 그대로 쓰고 읽기, 한국 날짜, 덮어쓰지 않기, 깨진 파일과 받은 기록 |
| [test_master_collector](../../../tests/unit/roboframework/collector/test_master_collector.py) | 11.3, 11.4절: 하루 한 번 받기, 파일마다의 성공과 실패, 자정 넘기기, 빠진 날, 빠진 날 찾기와 멈춤 기록이 깨져도 받기, 다른 단계와의 독립 |

## 11. 테마·업종 원본

한국투자증권의 파일 넷(`theme_code.mst` 테마, `idxcode.mst` 업종 이름, `kospi_code.mst` 코스피 종목, `kosdaq_code.mst` 코스닥 종목)을 날마다 받은 압축 파일 그대로 쌓는다(사용자 결정 E436). 서버는 지금의 파일만 주므로, 받지 않은 날의 분류는 되살릴 수 없다. 내용은 여기서 해석하지 않는다. 해석을 잘못해도 원본이 남아 있으면 다시 읽을 수 있기 때문이다.

### 11.1 폴더와 파일

```text
marketdata/master_file/KR/2026/2026-12-17/
├── theme_code.mst.zip     # 서버가 준 바이트 그대로
├── theme_code.mst.json    # 받은 기록
├── idxcode.mst.zip
├── idxcode.mst.json
├── kospi_code.mst.zip
├── kospi_code.mst.json
├── kosdaq_code.mst.zip
└── kosdaq_code.mst.json
```

```json
{"version": 1, "received_at": "2026-12-17T11:40:03+00:00", "byte_count": 48213, "sha256": "<64자리 16진수>"}
```

- **폴더의 날짜**는 다 받은 순간의 한국 날짜다. 거래일이 아니라 받은 날이다. 주말과 휴장일에 받아도 그날 폴더에 둔다.
- **`received_at`**은 다 받은 순간이고 UTC로 적는다. 뜻은 "이 시각에 서버가 주고 있던 분류"뿐이다. 서버가 파일을 언제 바꾸는지 확인하지 못했으므로, 장 시작 전이나 자정 직후에 받은 파일이 그날의 분류인지 앞 거래일의 분류인지는 알 수 없다.
- 그래서 쓰는 쪽은 폴더의 날짜를 "그날의 분류"로 읽지 않는다. 어떤 시각의 판단에는 `received_at`이 그 시각보다 늦지 않은 파일만 쓴다. 예를 들어 12월 17일 20시 40분에 받은 파일은 17일 장중의 판단에 쓰지 않고 18일 장부터 쓴다. 이렇게 하면 서버가 언제 바꾸든 미래의 분류가 섞이지 않는다.
- **체크섬**은 압축 파일 바이트의 SHA-256이다.
- 파일 두 개의 순서: 받은 기록을 먼저, 압축 파일을 나중에 쓴다. 압축 파일이 있으면 받은 것이다. 사이에 멈추면 받은 기록만 남는데, 받지 않은 것으로 보고 다음에 둘 다 새로 쓴다.

### 11.2 저장소

[roboframework.storage.master_files](../../../src/roboframework/storage/master_files.py)에 있다. [MasterFileStore](../../../src/roboframework/storage/master_files.py#MasterFileStore)`(data_dir)`는 공급원을 모르고 파일 이름을 글자로 받는다. `name`은 영문 소문자, 숫자, `_`로 된 이름에 `.mst`를 붙인 것이고, 아니면 `ValueError`다.

- `write(market, name, content: bytes, received_at: datetime) -> date`: 받은 시각의 시장 날짜에 저장하고 그 날짜를 돌려준다. 그날 파일이 이미 있으면 바꾸지 않고 `FileExistsError`다. `content`가 비었으면 `ValueError`, `bytes`가 아니면 `TypeError`이고, `received_at`은 `require_aware`로 검사한다.
- `read(market, name, day) -> MasterFile | None`: 저장하지 않았으면 `None`이다. 받은 기록이 없거나 형식이 틀리거나, 크기나 체크섬이 다르거나, 받은 시각의 날짜가 폴더와 다르면 `StorageError`다.
- `stored_days(market, name, start, end) -> frozenset[date]`: 압축 파일이 있는 날(양 끝 포함). 파일이 있는지만 보고 깨졌는지는 보지 않는다. [11.1](#111-폴더와-파일)의 경로와 다른 이름의 폴더와 파일(`2026-12-17 copy`, `2026-12-17.bak` 등)은 건너뛴다. 사람이나 백업 프로그램이 만든 것 때문에 수집이 멈추지 않게 하기 위해서다. 읽을 권한이 없는 폴더의 날도 오류 없이 저장하지 않은 날로 보이므로, 받은 날이 빠진 날로 나오면 폴더 권한도 확인한다. `start`가 `end`보다 늦으면 `ValueError`다.
- [MasterFile](../../../src/roboframework/storage/master_files.py#MasterFile): `name`, `received_at`(시장 시간대), `content`.

### 11.3 수집기

[roboframework.collector.master_files](../../../src/roboframework/collector/master_files.py)에 있다. [MasterFileCollector](../../../src/roboframework/collector/master_files.py#MasterFileCollector)의 인자는 모두 키워드 전용이다. `source`는 [MasterFileSource](../../../src/roboframework/collector/master_files.py#MasterFileSource)(`download_master(file: KisMasterFile) -> bytes`를 주는 `Protocol`, `KisMarketDataSource`)이고, `data_dir`, `clock`, `sleep`, `on_stop`은 [9.1](#91-만들기)과 같다.

`collect() -> MasterCollection`은 파일 넷을 하나씩 본다. 매일 도는 서비스가 이것을 부른다. 오늘 것을 모두 본 뒤에 빠진 날을 찾는다.

- 오늘(한국 날짜) 것이 이미 있으면 공급원을 부르지 않고, 읽어서 깨지지 않았는지만 본다. 깨졌으면 `STORAGE`로 알린다. 오늘 안에 알아야 사용자가 그 파일을 지우고 다시 받을 수 있기 때문이다. 깨진 파일도 스스로 덮어쓰지 않는다.
- 없으면 받아서 저장한다. 하루에 처음 받은 것이 그날의 파일이고, 같은 날 다시 실행해도 바꾸지 않는다.
- 받는 사이에 자정이 지나면 다 받은 날에 저장한다. 앞 날은 빠진 날이 된다. 전날의 분류였다고 확신할 수 없기 때문이다.
- [MasterCollection](../../../src/roboframework/collector/master_files.py#MasterCollection): `collected`(이번에 저장함), `kept`(이미 있었음), `not_ready`(공급원이 `NOT_READY`로 알림), `missed`(아래의 빠진 날. 빠진 날이 있는 파일만).

빠진 날은 오늘보다 앞의 평일 가운데 파일이 없는 날이다. 평일 휴장일에 실행하지 않았으면 그날도 들어간다. 휴장일을 가리려면 다른 단계의 자료(지수 종가)가 있어야 하는데, 그러면 그 단계의 실패가 이 단계에 번지기 때문이다.

- `collect()`는 파일마다 처음 저장한 날 뒤의 최근 14일에서 빠진 날을 찾아 경고를 로그에 남기고 `missed`에 넣는다. 이미 받을 수 없는 날이라 실패로 세거나 멈추지 않는다. 찾다가 어떤 예외가 나도 로그에만 남기고 그 파일을 `missed`에서 뺀다. 알려 주는 기능이 받는 일을 막으면 안 되기 때문이다.
- `find_missed(start, end) -> dict[KisMasterFile, tuple[date, ...]]`는 준 기간(양 끝 포함)의 빠진 날을 파일 넷 모두에 대해 돌려준다. 오늘과 그 뒤는 넣지 않는다. `start`가 `end`보다 늦으면 `ValueError`다. 공급원을 부르지 않는다.

### 11.4 실패

[8.1의 표](#81-처리표)를 파일마다 따로 따른다. 수집 단계의 이름, 횟수, 멈춤 기록, 알림이 파일마다 하나다(`master_theme`, `master_sector`, `master_kospi`, `master_kosdaq`).

- 한 파일이 멈춰도 종류와 관계없이 나머지 파일을 모두 해 보고, 끝에 처음 난 `CollectionStopped`를 낸다. 그때까지 받은 파일은 저장되어 있다. 무엇이 멈췄는지는 `StopLog.read_all`로 모두 볼 수 있다.
  - 일봉 수집기는 `TRANSIENT`나 `STORAGE`면 나머지 단계를 건너뛰지만([9.1](#91-만들기)) 여기서는 하지 않는다. 오늘 못 받으면 되살릴 수 없고, 파일이 넷뿐이라 더 해 보는 데 드는 것이 적기 때문이다. 서버가 응답하지 않으면 알림이 파일마다 하나씩 네 번 가고, 끝날 때까지 8분 20초쯤 걸린다(파일마다 시간 초과 30초 × 3번과 기다리기 5초, 30초).
- 다시 시도할 수 있는 때는 그날 안뿐이다. 다음 실행이 다음 날이면 그날의 파일을 받을 뿐 멈춘 날은 빠진 날로 남는다. 그래서 서비스는 실패한 날에 몇 시간 간격으로 다시 부르는 편이 좋다. 이미 받은 파일은 다시 받지 않는다.
- 멈춤 기록이 깨져 있으면 [8.3](#83-멈춤-기록)대로 `STORAGE`로 알리고 새 기록으로 바꿔 쓰되, 그 실행에서 오늘 것을 마저 받는다. 예외는 끝에 낸다. 멈춤 기록은 잃어도 되는 상태지만 오늘의 파일은 되살릴 수 없기 때문이다. 끝까지 마치면 그 멈춤은 풀린 것으로 적는다.
- 공급원이 압축이 깨졌다고 알리면(`MALFORMED`) 저장하지 않는다.
- 다른 단계와 서로 막지 않는다. `DailyBarCollector.collect`에 넣지 않고 클래스를 따로 두며, 다른 단계의 자료나 멈춤 기록을 보지 않는다. 서비스는 이 수집기와 다른 수집기를 부를 때 `CollectionStopped`를 따로 잡아, 하나가 멈춰도 다음 것을 부른다. 되살릴 수 없는 자료이고 금방 끝나므로 이것을 먼저 부르는 편이 좋다.
