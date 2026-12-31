# 시세 저장과 수집 설계

이 문서는 국내 1분봉과 일봉을 사용자 컴퓨터의 Parquet 파일로 저장하고 읽는 저장소 `roboframework.storage`와, 시장 데이터 공급원에서 1분봉과 일봉을 받아 쌓는 수집기 `roboframework.collector`의 상세 설계다. 한국투자증권의 테마·업종 파일을 날마다 원본 그대로 쌓는 일도 다룬다([11절](#11-테마업종-원본)). 국내 상장 ETF가 담은 종목을 날마다 쌓고, 테마 분류표와 함께 테마별 종목을 계산하는 일도 다룬다([12절](#12-etf-구성과-테마-분류표)). 장중 실시간 호가·체결([13절](#13-실시간-호가체결지수))과 DART 공시 목록([14절](#14-dart-공시-목록))을 쌓는 일과, 장중에 보유 종목과 지수를 지켜보는 감시([15절](#15-장중-감시))도 다룬다. 2020년 앞을 한 번 채우는 일과 그 명령도 다룬다([16절](#16-2016년부터-채우기)). 그 밖의 매일 정해진 때 돌리는 서비스, 명령줄 도구는 다루지 않는다. 봉과 종목 타입, 시장 데이터 공급원은 [외부 연결 설계](Connectors.md#6-시장-데이터-연결)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 시세는 사용자 데이터 폴더 아래 `marketdata/`에만 둔다. 데이터 폴더의 위치는 부르는 쪽이 준다(S15).
- `pyarrow`는 `roboframework.storage` 안에서만 가져온다([엔진 설계 1절](Engine.md#1-프로젝트-구성)). 공개 인터페이스에 `pyarrow` 타입을 내지 않는다.
- 저장소는 공급원을 모르고, 수집기는 시세 공급원과 저장소의 공개 인터페이스만 안다. 실패는 공급원마다 다른 코드가 아니라 종류(`FailureKind`)로 처리한다([8절](#8-실패-처리)).
- 서버는 분봉을 최근 1년치만 보관한다. 빠뜨린 날은 1년 뒤에 되살릴 수 없으므로, 확실하지 않은 것을 "받았다"나 "거래 없음"으로 적지 않는다. 테마·업종 파일과 ETF 구성은 지나간 날의 것을 아예 받을 수 없다([11절](#11-테마업종-원본), [12절](#12-etf-구성과-테마-분류표)).
- 한 데이터 폴더에는 수집기 하나만 쓴다(분봉과 일봉을 동시에 돌리지 않는다). 예외는 2016년부터 채우기([16절](#16-2016년부터-채우기))다. 매일 수집기와 같은 지수 종가 파일, 수정주가·원주가 연도 파일을 읽고 합쳐 쓰므로, 그 저장소는 읽고 합쳐 쓰는 동안 폴더의 잠금 파일 `.lock`에 배타 잠금([write_lock](../../../src/roboframework/storage/files.py#write_lock)`(folder)`, `fcntl.flock`)을 잡는다. 다른 쪽이 잡고 있으면 기다리되, [LOCK_TIMEOUT_SECONDS](../../../src/roboframework/storage/files.py#LOCK_TIMEOUT_SECONDS)(300초)를 넘으면 로그를 남기고 `StorageError`를 낸다(`write_lock(folder, timeout)`으로 바꿀 수 있다). 다른 쪽의 쓰기는 수정주가를 모두 바꿔 써도 1분 안이라, 그보다 길면 멈춘 프로세스로 본다. 폴더나 `.lock`에 쓰기 권한이 없으면(다른 사용자로 도는 옛 이미지가 만든 경우) 그 까닭을 담은 `StorageError`를 낸다. 잠금을 잡는 곳: [IndexCloseStore](#72-지수-종가)의 `update`, [AdjustedDailyBarStore](#64-수정주가)의 `replace`와 `update`, [RawDailyBarStore](#63-원주가)의 `replace_day`와 `update_backfill`. 이 잠금이 없는 옛 수집 이미지는 잠금을 모르므로, 채우기를 돌리기 전에 수집 이미지를 새 판으로 바꿔야 한다(16.7). 그 밖에는 여러 프로세스가 함께 쓰는 경우를 다루지 않는다. 읽기는 언제든 된다. 다만 수정주가를 바꿔 쓰는 동안의 읽기는 오류가 날 수 있다([6.5](#65-바꿔-쓰다가-멈췄을-때)).

## 2. 패키지 구조

```text
src/roboframework/
├── storage/
│   ├── __init__.py        # 공개 심볼을 다시 내보냄
│   ├── files.py           # 파일 경로, 바꿔치기 쓰기, 예외
│   ├── tables.py          # 저장소가 함께 쓰는 Parquet 쓰기·읽기와 값 검사
│   ├── minute_bars.py     # 1분봉 저장소
│   ├── daily_bars.py      # 일봉 저장소(원주가, 수정주가)
│   ├── fmp_daily.py       # 지정 미국 종목의 일봉 저장소
│   ├── reference_data.py  # 증권그룹과 지수 종가 저장소
│   ├── master_files.py    # 테마·업종 원본 저장소
│   ├── etf_components.py  # ETF 구성 저장소
│   ├── realtime.py        # 실시간 호가·체결·지수 저장소와 그날 기록
│   ├── realtime_summary.py # 실시간 수집의 하루를 읽기만 하며 요약하고 배포를 막는 것을 가림(13.9)
│   ├── disclosures.py     # DART 공시 목록·고유번호 목록 저장소와 날짜별 받은 기록
│   ├── intraday_alerts.py # 장중 감시가 그날 알린 것의 기록
│   ├── backfill.py        # 2016년부터 채우기의 폐지 종목 목록, 표시, 진행
│   ├── backfill_check.py  # 채운 폴더를 합치기 전에 읽기만 하며 점검(16.13)
│   ├── dividends.py       # 배당의 판들과 채우기의 진행(17절)
│   ├── flows.py           # 투자자별 매매, 공매도, 신용 잔고, 대차 거래의 판들과 받은 기간(19절)
│   ├── financials.py      # DART 분기 재무의 판들, 물은 기록, 정기보고서의 판 가리기, 기업개황(20절)
│   ├── read_benchmark.py  # 일봉 읽기의 시간과 메모리를 지어낸 자료로 잼(18절)
│   ├── theme_taxonomy.py  # 테마 분류표 읽기와 검사
│   ├── theme_membership.py # 테마별 종목과 겹치는 정도 계산
│   ├── theme_data/        # 테마 분류표(CSV)
│   ├── collection_log.py  # 분봉의 날짜·종목별 수집 기록
│   └── collection_state.py # 멈춤과 실패 기록, API 호출 수, 수정주가의 진행, 임시·확정 원주가의 차이
└── collector/
    ├── __init__.py        # 공개 심볼을 다시 내보냄
    ├── failures.py        # 실패 처리(다시 시도, 멈춤, 알림)
    ├── windows.py         # 창마다 다시 부르기(8.7)
    ├── minute_bars.py     # 1분봉 수집기
    ├── daily_bars.py      # 일봉, 증권그룹, 지수 종가 수집기
    ├── fmp_daily.py       # 지정 미국 종목의 일봉 수집기
    ├── master_files.py    # 테마·업종 원본 수집기
    ├── realtime.py        # 실시간 세션 나눠 쓰기, 종목 고르기, 장중 수집기
    ├── disclosures.py     # DART 공시 목록 수집기
    ├── intraday_watch.py  # 장중 감시 규칙과 감시기
    ├── backfill.py        # 2016년부터 채우기와 그 명령
    ├── delisted_import.py # 내려받은 상장폐지 목록 읽기(16.5.1)
    ├── dividends.py       # 배당 채우기와 하루 갱신, 락 구분 견주기(17절)
    ├── flows.py           # 시세 밖의 자료 넷의 채우기, 날마다의 수집, 명령(19절)
    ├── financials.py      # DART 분기 재무의 채우기, 날마다의 수집, 명령(20절)
    └── etf_components.py  # ETF 구성 수집기
```

[roboframework.storage](../../../src/roboframework/storage/__init__.py)와 [roboframework.collector](../../../src/roboframework/collector/__init__.py)는 부르는 쪽이 쓰는 심볼만 다시 내보낸다.

## 3. 파일

[roboframework.storage.files](../../../src/roboframework/storage/files.py)에 있다.

| 파일 | 경로(데이터 폴더 기준) |
| --- | --- |
| 1분봉 | `marketdata/minute/<시장>/<연도>/<YYYY-MM-DD>.parquet` |
| 1분봉 수집 기록 | `marketdata/minute_log/<시장>/<연도>/<YYYY-MM-DD>.json` |
| 원주가 일봉 | `marketdata/daily_raw/<시장>/<연도>.parquet` |
| 원주가의 임시 날 | `marketdata/daily_raw/<시장>/provisional.json` |
| 실시간 호가·체결·지수 | [13.1](#131-폴더와-파일) |
| DART 공시 목록과 고유번호 목록 | [14.1](#141-폴더와-파일) |
| 장중 감시가 알린 것 | `marketdata/intraday_alert/<시장>/<연도>/<YYYY-MM-DD>.json`([15.4](#154-중복-막기)) |
| 임시 원주가와 확정 원주가의 차이 | `marketdata/daily_raw_diff/<시장>/<연도>/<YYYY-MM-DD>.json` |
| 수정주가 일봉 | `marketdata/daily_adjusted/<시장>/<연도>.parquet` |
| 수정주가 쓰기 상태 | `marketdata/daily_adjusted/<시장>/state.json` |
| 증권그룹 | `marketdata/security_group/<시장>/groups.json` |
| 지수 종가 | `marketdata/index_daily/<시장>/<지수>.parquet` |
| 테마·업종 원본 | `marketdata/master_file/<시장>/<연도>/<YYYY-MM-DD>/<파일 이름>.zip` |
| 테마·업종 원본의 받은 기록 | `marketdata/master_file/<시장>/<연도>/<YYYY-MM-DD>/<파일 이름>.json` |
| ETF 구성 | `marketdata/etf_component/<시장>/<연도>/<YYYY-MM-DD>.parquet` |
| ETF 구성의 받은 기록 | `marketdata/etf_component_log/<시장>/<연도>/<YYYY-MM-DD>.json` |
| 멈춤 기록 | `marketdata/collection_stop/<시장>/<수집 단계>.json` |
| 실패 기록 | `marketdata/collection_failure/<시장>/<수집 단계>.json` |
| API 호출 수 | `marketdata/api_calls/<시장>/<공급원>.json` |
| 수정주가의 진행 | `marketdata/daily_adjusted_progress/<시장>/progress.json` |
| 2016년부터 채우기의 표시와 진행 | `marketdata/backfill/<시장>/status.json`, `progress.json`([16.6](#166-표시와-진행)) |
| 배당의 판들과 채우기의 진행 | `marketdata/dividend/<시장>/dividends.parquet`, `progress.json`([17.1](#171-폴더와-파일)) |
| 시세 밖의 자료 넷의 판들과 받은 기간 | `marketdata/flow/<시장>/<자료>/<연도>/<코드 앞 두 글자>.parquet`, `marketdata/flow/<시장>/<자료>/progress.json`([19.1](#191-폴더와-파일)) |
| DART 분기 재무의 판들과 물은 기록, 기업개황 | `marketdata/dart_financial/<시장>/…`([20.1](#201-폴더와-파일)) |
| 2016~2019년 폐지 종목 목록(사람이 넣음) | `marketdata/delisted/<시장>/delisted.csv`와 덮은 기간 `delisted.json`([16.5](#165-폐지-종목-목록)). 바꾸기 전의 것은 같은 폴더의 `delisted.<YYYYMMDDTHHMMSS>.csv`, `.json` |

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
- 거부(`EGW00201`)되면 그 종목의 하루치를 함께 다시 부른다. 창마다 다시 부르기([8.7](#87-창마다-다시-부르기))를 쓰지 않는 까닭: 공급원은 하루를 "넣은 시각 이하의 최근 120건"씩 거슬러 부르고(정규장 4번, 애프터마켓이 있는 날 6번, [Connectors 6.1.4](Connectors.md#614-1분봉)), 몇 번 부를지는 응답의 봉을 보고 정한다. 부르는 쪽이 시각으로 창을 나누면 창마다 한 번씩 불러야 해서, 봉이 드문 종목(지금은 한두 번)에서 호출이 늘어난다. 호출을 늘리지 않고 거부된 쪽만 다시 부르려면 연결 쪽이 바뀌어야 한다(한 쪽만 부르는 조회, 또는 거부된 요청만 다시 보내는 `max_rate_limit_retries`, [Connectors 6.1.2](Connectors.md#612-http와-호출-간격)). 연결은 바꾸지 않기로 했다.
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
| `listed_shares` (원주가만) | int64 | 없음(2019년까지의 연도 파일은 늘 빈 값, [16.8](#168-상장주식수가-빈-연도)) | 그날의 상장주식수. 거래가 없던 종목에도 있다. |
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

- `replace_day(market, day, bars: Iterable[Bar], untraded: Iterable[Instrument] = (), *, listed_shares: Mapping[Instrument, int], provisional_source: str | None = None) -> None`: 그날의 행을 모두 지우고 준 것으로 바꾼다. `untraded`는 그날 거래가 없던 종목이다. `listed_shares`는 `bars`와 `untraded`의 모든 종목의 상장주식수이고, 빠진 종목이나 남는 종목이 있으면 `DailyBarError`다. 하루라도 비면 그 앞뒤의 변화를 놓치기 때문이다. 둘 다 비었으면 `DailyBarError`다. 공급원의 빈 결과는 휴장일이거나 아직 올라오지 않은 날이라, 받아 둔 날을 지우는 데 쓰이면 안 된다. `day`가 [LISTED_SHARES_FROM_YEAR](../../../src/roboframework/storage/daily_bars.py#LISTED_SHARES_FROM_YEAR)(2020)보다 앞 해이면 그 연도 파일은 상장주식수가 빈 값을 허락하는 열([16.8](#168-상장주식수가-빈-연도))로 쓴다. 준 상장주식수는 그대로 적는다.
  - `provisional_source`를 주면 그날을 **임시**로 적는다(값은 공급원 이름, 예: `"kis"`. 영문 소문자·숫자·`_`). 주지 않으면 확정 값이고, 그날의 임시 표시를 지운다. 임시와 확정은 [6.7](#67-임시-원주가)에 있다.
- `stored_days(market, start, end) -> frozenset[date]`: 저장된 날(임시 날 포함). 수집기가 빠진 날을 찾는 데 쓴다.
- `provisional_days(market, start, end) -> dict[date, str]`: 그 기간의 임시 날과 그 공급원 이름을 날짜 순서로 돌려준다.
- `read_bars(market, start, end, symbols: Iterable[str] | None = None) -> dict[Instrument, tuple[Bar, ...]]`: 여러 종목의 기간을 한 번에, 종목별로 날짜 순서로 돌려준다. `symbols`를 주지 않으면 모든 종목이다. 봉이 없는 종목은 넣지 않는다. `start`는 시장 시간대다.
- `read_bar_columns(market, start, end, symbols=None) -> BarColumns`: `read_bars`와 같은 값을 봉을 만들지 않고 열 그대로([18.3](#183-열로-읽기)).
- `read_untraded(market, start, end, symbols=None) -> dict[Instrument, tuple[date, ...]]`: 거래가 없던 날.
- `read_listed_shares(market, start, end, symbols=None) -> dict[Instrument, dict[date, int]]`: 종목별로 날짜 순서의 상장주식수. 거래가 없던 날도 들어 있다. 상장주식수가 빈 날(2019년까지)은 넣지 않는다.
- `listed_ranges(market, start: date | None = None) -> dict[Instrument, tuple[date, date]]`: 종목별로 저장된 첫날과 마지막 날. 거래가 없던 날도 센다. 봉을 만들지 않고 열만 훑으므로 전체 기간이어도 빠르다. `start`를 주면 그날부터의 행만 센다. 일봉 수집기는 2020-01-02를 주어 앞쪽 채우기를 보지 않는다([16.1](#161-흐름)).
- `merge_backfill(market, source: RawDailyBarStore, exclude=()) -> tuple[int, ...]`: 다른 폴더의 저장소 `source`에서 `LISTED_SHARES_FROM_YEAR` 앞 해 파일의 행을 `exclude`의 종목만 빼고 모두 가져와 (종목, 날)마다 바꾸거나 더하고, 합친 해를 돌려준다. 2020년부터의 파일은 건드리지 않는다. 사본에서 합치기([16.12](#1612-사본에서-합치기))가 쓴다.
- `drop_backfill(market, symbols) -> tuple[int, ...]`: `LISTED_SHARES_FROM_YEAR` 앞 해 파일에서 `symbols`의 행을 잠금 안에서 지우고 바뀐 해를 돌려준다. 수정주가 저장소에도 같은 이름과 뜻으로 있다. 합치기가 이음매가 어긋난 종목에 쓴다.
- `update_backfill(market, days: Mapping[Instrument, Mapping[date, Bar | None]]) -> None`: 앞쪽 채우기([16.4](#164-원주가와-수정주가))가 쓴다. 준 종목의 준 날만 바꾸고(값이 `None`이면 거래가 없던 날) 상장주식수는 비운다. 모든 날이 `LISTED_SHARES_FROM_YEAR`보다 앞 해여야 하고 아니면 쓰기 전에 `DailyBarError`다. 그래서 2020년부터의 파일은 건드리지 않는다. 날이 빈 종목, 봉의 날이 틀림, 저장할 수 없는 봉도 `DailyBarError`다. 여러 종목을 함께 주면 연도 파일을 한 번씩만 다시 쓴다. 임시 표시와 상관없다.

### 6.4 수정주가

- [AdjustedDay](../../../src/roboframework/storage/daily_bars.py#AdjustedDay): 하루의 값. `day: date`, `bar: Bar | None = None`(거래가 없던 날은 `None`), `ex_code: str | None = None`, `split_rate: Decimal | None = None`(0보다 큼). 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다.
- [AdjustedDailyBarStore](../../../src/roboframework/storage/daily_bars.py#AdjustedDailyBarStore)`(data_dir)`. 날짜 범위와 `symbols`의 뜻은 6.3과 같다.
  - `replace(market, days: Mapping[Instrument, Sequence[AdjustedDay]]) -> None`: 준 종목의 **전체 기간**을 바꾼다. 준 날이 없는 연도의 파일에서도 그 종목의 옛 행을 지우므로 옛 값이 남지 않는다. 여러 종목을 함께 주면 연도 파일을 한 번씩만 다시 쓴다. 빈 기간을 준 종목이 있으면 `DailyBarError`다. 공급원의 빈 응답 하나로 전체 기간을 지우지 않기 위해서다.
  - `update(market, days) -> None`: 준 종목의 준 날만 바꾸고 다른 날은 둔다. 매일 하루치를 더할 때 쓴다. 이미 저장된 값과 같은 수정 기준의 값만 준다. 기준이 바뀌었으면 `replace`를 쓴다. 저장소는 기준이 바뀌었는지 알 수 없고, 부르는 쪽이 [6.6](#66-수정주가를-다시-받을-종목-찾기)으로 찾는다.
  - 쓰기 전에 종목마다 [check_adjusted_days](../../../src/roboframework/storage/daily_bars.py#check_adjusted_days)`(instrument, days) -> None`로 검사한다. 저장할 수 없으면 `DailyBarError`다. 부르는 쪽이 한 종목의 값만 먼저 검사할 때도 쓴다.
  - 두 쓰기 모두 한 종목의 날은 순서대로 늘어야 한다. 같은 날이 두 번 있으면 `DailyBarError`다.
  - `read_days(market, start, end, symbols=None) -> dict[Instrument, tuple[AdjustedDay, ...]]`: 거래가 없던 날과 락 구분, 분할 비율까지 돌려준다.
  - `read_bars(market, start, end, symbols=None)`: 원주가의 `read_bars`와 같은 모양으로 봉만 돌려준다. 그래서 통계량과 백테스트는 두 저장소를 바꿔 쓸 수 있다.
  - `read_bar_columns(market, start, end, symbols=None) -> BarColumns`: 원주가의 것과 같다([18.3](#183-열로-읽기)). 바꿔 쓰다 멈춘 종목과 읽는 사이의 바꿔 쓰기는 `read_bars`처럼 `StorageError`다(6.5).
  - `last_days(market) -> dict[Instrument, tuple[date, date | None]]`: 종목별로 저장된 마지막 날과, 그 가운데 거래가 있던 마지막 날(없으면 `None`). 봉을 만들지 않고 열만 훑는다. 값을 이어 쓰는 것이 아니므로 `incomplete`인 종목이 있어도 읽는다.
  - `incomplete_symbols(market) -> frozenset[str]`: 바꿔 쓰다가 멈춘 종목([6.5](#65-바꿔-쓰다가-멈췄을-때)).
  - `update_matching(market, days, expected: Mapping[Instrument, AdjustedDay]) -> frozenset[Instrument]`: `update`와 같되, 잠금 안에서 `expected`의 날에 저장된 봉이 `expected`의 봉과 다른 종목은 쓰지 않고 돌려준다. `expected`에 없는 종목은 견주지 않는다. 앞쪽 채우기가 받는 사이에 일봉 수집기가 그 종목을 `replace`했는지 쓰기 직전에 다시 보는 데 쓴다([16.4](#164-원주가와-수정주가)).
  - `merge_backfill(market, source: AdjustedDailyBarStore, symbols, basis: tuple[date, date]) -> tuple[tuple[int, ...], tuple[str, ...]]`: `source`의 `LISTED_SHARES_FROM_YEAR` 앞 해 파일에서 `symbols`의 행만 가져와 더한다. 잠금 안에서 `basis` 기간의 봉을 두 폴더에서 견주어 수정 기준이 같은 종목만 쓰고, 합친 해와 기준이 달라 쓰지 않은 종목을 돌려준다([16.12](#1612-사본에서-합치기)). 견주기와 쓰기 사이에 수집기의 `replace`가 끼지 못한다.
  - `basis_differences(market, source, symbols, basis) -> tuple[str, ...]`: 쓰지 않고 위와 같은 견주기만 해 기준이 다른 종목을 돌려준다. 합치기 전 점검([16.13](#1613-합치기-전-점검))이 쓴다.
  - `first_days(market) -> dict[Instrument, date]`: 종목별로 저장된 첫날. 열만 훑는다. 앞쪽 채우기가 일봉 수집기의 `replace`로 지워진 2020년 앞의 값을 알아내는 데 쓴다([16.6](#166-표시와-진행)).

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

### 6.7 임시 원주가

장 시작 전에 어제 종가가 있게 하려고, 저녁에 한국투자증권에서 받은 그날 원주가를 **임시**로 넣고 다음 날 공공데이터포털의 값(**확정**)으로 덮는다(사용자 결정 E858). 수집은 [9.6](#96-저녁의-임시-원주가)에 있다.

- 임시 값은 확정 값과 같은 연도 파일, 같은 열에 둔다. 그래서 읽는 쪽(통계량, 백테스트, `experiments targets`)은 출처를 모르고 `read_bars`, `read_untraded`, `read_listed_shares`, `listed_ranges`로 그날을 그대로 읽는다. 열을 더하지 않은 것은 이미 쌓인 연도 파일을 다시 쓰지 않기 위해서다.
- 어느 날이 임시인지는 상태 파일 `provisional.json`에 둔다: `{"version": 1, "days": {"2026-12-24": "kis"}}`. 날짜 순서이고 값은 공급원 이름이다. 파일이 없으면 임시 날이 없다. 읽을 수 없거나 형식이 틀리면 `StorageError`다.
- 쓰는 차례: 임시로 쓸 때는 표시를 먼저 적고 연도 파일을 바꾼다. 확정으로 쓸 때는 연도 파일을 먼저 바꾸고 표시를 지운다. 그래서 도중에 멈춰도 확정 값이 임시로 남지 않는다. 남는 것은 (가) 행이 없는 날의 표시나 (나) 확정 값인데 임시 표시가 남은 날뿐이다. 둘 다 수집기가 그날을 다시 받아 확정으로 쓰면 풀린다.
- 확정 값이 있는 날을 임시로 쓰려 하면 `DailyBarError`다. 덜 정확한 값이 확정 값을 덮지 않게 하기 위해서다.
- 임시 날의 상장주식수는 그 종목이 앞 저장일에 가졌던 값을 그대로 쓴다([9.6](#96-저녁의-임시-원주가)). 그래서 임시 날에는 상장주식수의 변화가 보이지 않는다.
- 수정주가와 배율: 수정주가는 원주가와 따로 한국투자증권의 수정주가로 받으므로([9.4](#94-수정주가)) 임시 원주가로 계산하지 않는다. 그날(가장 최근 거래일)의 수정주가는 원주가와 같으므로 원주가 ÷ 수정주가의 배율은 임시 날에 1이다. 수정주가를 다시 받을 신호 가운데 상장주식수는 임시 날을 보지 않는다(9.4의 `shares_through`는 확정 날까지만 나아간다).

[RawDayDiff](../../../src/roboframework/storage/collection_state.py#RawDayDiff)와 [RawDiffLog](../../../src/roboframework/storage/collection_state.py#RawDiffLog)`(data_dir)`: 임시 날을 확정 값으로 덮을 때의 차이를 그날 파일 하나에 둔다. 두 공급원이 얼마나 다른지 알기 위해서다.

| 필드 | 뜻 |
| --- | --- |
| `day` | 그날 |
| `provisional_source`, `final_source` | 임시와 확정의 공급원 이름(`"kis"`, `"data_go_kr"`) |
| `compared` | 두 값에 모두 있는 종목 수 |
| `only_provisional`, `only_final` | 한쪽에만 있는 종목 코드(순서대로) |
| `differences` | [RawValueDiff](../../../src/roboframework/storage/collection_state.py#RawValueDiff)의 튜플: `symbol`, `field`(`open`, `high`, `low`, `close`, `volume`, `traded`, `listed_shares`), `provisional`, `final`(값의 글. 거래가 없어 값이 없으면 `None`) |

- `write(market, diff) -> None`: 그날의 파일을 바꾼다. `read(market, day) -> RawDayDiff | None`: 없으면 `None`. 읽을 수 없으면 `StorageError`다.
- 한쪽만 거래가 없던 종목은 `traded` 한 줄로 적고 가격과 거래량은 비교하지 않는다. 둘 다 거래가 있던 종목만 가격과 거래량을 비교한다.

### 6.8 지정 미국 종목의 일봉

[미국 일봉 연결](Connectors.md#69-fmp-미국-일봉)로 지정한 종목의 과거 가격을 시험 저장한다(M7-T1). 경로는 `marketdata/fmp_daily/US/` 아래이며 기존 원주가·수정주가 저장소와 분리한다. 거래량은 받은 값이고 상장주식수는 만들지 않는다. 종목과 가격 기준별로 받은 봉만 담으며, 빈 응답은 해당 목록이 비었다는 뜻이다. 응답이 없는 날의 휴장·거래 없음·공급원 누락을 여기서 나누지 않는다.

- [FmpDailySeries](../../../src/roboframework/storage/fmp_daily.py#FmpDailySeries)는 미국 종목의 `instrument`와 두 일봉 튜플 `raw`, `split_adjusted`를 담는다. [FmpDailySnapshot](../../../src/roboframework/storage/fmp_daily.py#FmpDailySnapshot)은 양끝을 포함한 기간 `first_day`·`last_day`, 시간대가 있는 수집 시작 시각 `captured_at`, 종목별 `series`의 튜플이다. 종목은 고유하고 코드 순으로 정렬한다. 각 목록의 봉은 요청 종목과 기간에 속하며 뉴욕 현지 날짜가 증가해야 한다.
- [FmpDailyStore](../../../src/roboframework/storage/fmp_daily.py#FmpDailyStore)`(data_dir).write(snapshot) -> Path`는 요청 기간과 정렬한 종목 코드 집합으로 정한 파일 하나에 두 가격 기준을 함께 쓴다. 파일에 버전, 공급원 `fmp`, 시장 `US`, 범위 `selected_symbols`, 날짜와 시각, 요청 종목과 유형을 적는다. 행에는 종목, 일봉 시작 시각, 가격 기준, OHLCV가 있다. OHLCV는 유한한 Decimal의 문자열로 써 기존 소수 네 자리 제한 없이 값을 보존한다. 쓰기 잠금으로 같은 경로의 동시 교체를 직렬화한다. 예전 수집 시각이나 같은 시각의 다른 자료는 `StorageError`로 거절한다. 같은 수집 시각과 같은 자료의 재시도는 파일을 다시 쓰지 않는다.
- `FmpDailyStore.read(first_day, last_day, symbols) -> FmpDailySnapshot | None`은 정확히 같은 요청 범위를 읽는다. 파일을 한 번 열어 스키마, 범위와 행을 모두 같은 파일에서 읽는다. 파일이 없으면 `None`이다. 경로와 다른 범위, 모르는 형식, 틀린 종목·봉은 `StorageError`로 거절한다. 요청 순서는 파일 이름에 영향을 주지 않는다.
- [collect_fmp_daily](../../../src/roboframework/collector/fmp_daily.py#collect_fmp_daily)`(source, store, symbols, first_day, last_day, *, at) -> Path`는 시간대가 있는 `at`을 기준으로 미국 현지 당일보다 앞선 기간만 요청한다. 공급원에서 종목 설명과 두 가격을 모으고 모두 응답하면 파일 한 개를 원자적으로 교체한다. 어느 요청이든 실패하면 앞 파일을 보존한다. 일부 종목·기간을 다루는 수동 연결이다. 공휴일·조기 폐장과 데이터 공개 시각을 반영한 자동 수집은 별도 단계다.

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
- `index`는 파일 이름이 되므로 영문 대문자와 숫자만 된다. KOSPI 종합은 `"KOSPI"`, 코스피200은 `"KOSPI200"`이다. 코스피200 종가는 장세 지표가 추세와 변동성을 계산하는 데 쓴다(E580). 종가는 0보다 크고 [4.2](#42-저장할-수-있는-봉)의 가격 규칙에 맞아야 한다. 값이 틀리면 쓰기 전에 `ValueError`, 타입이 틀리면 `TypeError`다.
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
- **거절된 요청.** [DART_ERROR_PAGE](../../../src/roboframework/collector/failures.py#DART_ERROR_PAGE)(코드 `error1.html`, [Connectors 6.5.4](Connectors.md#654-오류와-한도))는 `UNKNOWN`으로 오지만 표의 횟수와 간격을 쓰지 않는다. DART가 그 요청을 거절했다는 뜻이고 같은 요청에는 같은 답이 오므로, 그 자리에서 되풀이하지 않는다.
  - 재무 수집(20절)은 그 요청만 못 받은 것으로 결과와 로그에 남기고 다음 요청으로 간다([20.7](#207-채우기와-날마다의-수집)). 수집 단계마다 서로 다른 요청이 잇따라 3번 거절되면 정말 막힌 것으로 보고 멈추며, 한국 시각으로 다음 날 0시 전의 실행은 부르지 않고 멈춘다. 성공이 하나라도 끼면 다시 센다.
  - 공시 목록과 고유번호 목록(14절)은 한 번 거절되면 바로 멈추고 알린다. 하루에 부르는 구간이 보통 하나라 지나갈 다음 구간이 없고, 받은 기록이 그 앞에서 멈춰 있어야 다음 실행이 거기부터 다시 받기 때문이다. 다음 실행은 기다리지 않고 한 번 불러 본다.
  - 사용자가 할 일의 글도 따로다. 요청의 모양 때문이거나 막혔거나 장애일 수 있고, 다음 실행이 다시 묻는다고 적는다.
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
- 수집 단계의 이름: `minute_bars`, `daily_raw`, `index_close`(KOSPI 종가), `kospi200_close`, `interest_rate`, `security_group`, `daily_adjusted`, `master_theme`, `master_sector`, `master_kospi`, `master_kosdaq`, `etf_component`, `dividend`(17절), `flow_investor`, `flow_short_sale`, `flow_credit`, `flow_loan`(19절), `dart_financial`, `dart_xbrl`, `dart_company`, `dart_disclosure_backfill`(20절).
- 다음 실행이 멈춘 곳(같은 날과 종목)을 성공하거나 끝까지 마치면 `resolved_at`을 적는다. 기록은 지우지 않는다. `STORAGE`는 끝까지 마쳤을 때만 푼다. 읽기가 된다고 쓰기도 되는 것은 아니기 때문이다.
- 멈춤 기록이 깨졌으면 `STORAGE`로 한 번 멈추면서 새 기록으로 바꿔 쓴다. 시세가 아니라 상태라서 잃어도 되고, 깨진 채로 두면 수집이 계속 막힌다.
- 멈춤 기록을 쓰지 못해도(디스크가 가득 찼을 때) 로그와 알림과 예외는 그대로 나간다.
- 공급원 예외의 글은 로그, 멈춤 기록, 수집 기록에 넣지 않는다. 종류와 코드만 적는다. 공급원이 키를 가리지만, 그것을 놓쳐도 파일에 남지 않게 하기 위해서다. 글은 `CollectionStopped`의 원인 예외(`__cause__`)에서 본다. 저장소 예외의 글은 깨진 파일의 경로를 알려야 하므로 로그에 남긴다.

### 8.4 알림

- `on_stop`을 주면 멈춤 기록을 쓴 뒤에 `StopRecord`를 넘겨 부른다. 이 함수가 예외를 내면 예외의 종류만 로그에 남기고 계속한다. 그 글에는 알림 서비스의 키가 있을 수 있다.
- 하루 한도와 거절(`error1.html`)의 알림은 그날 한 번만 보낸다. 같은 수집 단계가 그날 이미 알렸거나, 다른 단계가 그날 같은 코드로 멈췄으면 다시 부르지 않는다.
- 이미 아는 실패는 다시 알리지 않는다. 부르는 쪽이 `call`이나 `storage`에 전에 적은 까닭(`known`)을 주면, 같은 종류와 코드로 멈출 때 멈춤 기록과 로그만 남긴다. 까닭이 달라지면 알린다. 기업개황(20.6)과 이틀을 멈추게 해 이제 지나가는 XBRL 접수번호(20.7)가 쓴다.

### 8.5 FailureGuard

- [CollectionStopped](../../../src/roboframework/collector/failures.py#CollectionStopped): 수집이 멈췄다는 예외. `record`가 `StopRecord`이고 `reason`이 종류와 코드만 담은 글이며, `may_be_item`은 그 날이나 종목 탓일 수 있는 종류면 참이다. 수집기의 공개 메서드는 멈출 때 이것을 낸다.
- [FailureGuard](../../../src/roboframework/collector/failures.py#FailureGuard)`(*, collector, stops, clock, sleep=None, on_stop=None, failures=None)`: 수집 단계 하나의 실패를 처리한다. `failures`는 [8.6](#86-실패한-것의-차례)의 `FailureLog`다.
  - `start()`: 실행을 시작할 때 부른다. 풀리지 않은 `DAILY_LIMIT`이나 거절(8.1)의 멈춤이 있고 `resume_at` 전이면 기록을 바꾸거나 알리지 않고 `CollectionStopped`를 낸다.
  - `start_anyway()`: `start()`와 같되, 멈춤 기록이 깨졌으면 그 멈춤을 돌려주고 계속하게 한다. 없으면 `None`이다. 지나간 날을 되살릴 수 없는 수집기(테마·업종 원본, ETF 구성)가 쓴다.
  - `call(fetch, *, day=None, symbol=None, key=None, skippable=False, known=None, refusable=False)`: `fetch()`를 부르고 `MarketDataError`를 표대로 처리한다. `skippable`이면 `INSTRUMENT`를 세고 그 예외를 그대로 내므로, 부르는 쪽이 실패로 적고 다음 종목으로 간다. 아니면 `INSTRUMENT`도 바로 멈춘다. `NOT_READY`는 늘 세지 않고 그대로 낸다. `key`를 주면 실패를 그 이름으로 적고 성공하면 지운다. 거절(8.1)은 `refusable`이면 세고 그 예외를 그대로 내며 잇따라 3번이면 멈추고, 아니면 바로 멈춘다. `known`이 같은 거절이면 세지 않는다.
  - `storage(action, *, day=None, symbol=None, key=None, known=None)`: 저장소를 읽거나 쓰는 `action()`을 부르고 실패하면 멈춘다. 저장할 수 없는 값(`MALFORMED`)이면 `key`로 적는다.
  - `in_turn(items, key)`: 받을 것을 8.6의 차례로 늘어놓는다. `key(item)`이 적을 때의 이름이다.
  - `forget_except(keys)`: `in_turn` 뒤에 부른다. `keys`에 없는 실패 기록을 지운다. 받을 것의 이름을 회차마다 다시 정하는 지수 종가의 창(9.3)이 쓴다. 더는 받을 것이 아닌 옛 이름의 기록이 남지 않게 한다.
  - `in_turn_anyway(items, key)`: `in_turn`과 같되, 실패 기록이 깨졌으면 빈 기록으로 바꾸고 원래 순서와 그 멈춤을 돌려준다. 바꾸지도 못하면 그 수집기는 실패를 적지 않고 계속한다. ETF 구성만 쓴다. 일봉은 나중에 다시 받을 수 있으므로 `in_turn`을 쓰고, 깨진 기록에서 멈춘다.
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
- 분봉은 수집 기록의 `FAILED`와 `collected_at`을 쓴다. 일봉의 단계들과 ETF 구성은 [FailureLog](../../../src/roboframework/storage/collection_state.py#FailureLog)`(data_dir)`에 [FailureRecord](../../../src/roboframework/storage/collection_state.py#FailureRecord)(`failed_at`, `reason`: 종류와 코드)를 이름별로 둔다. 이름은 원주가, 지수 종가, 금리가 날짜(지수와 금리는 묻는 기간의 첫날), 증권그룹과 수정주가와 ETF 구성이 종목 코드다. `read(market, collector) -> dict[str, FailureRecord]`, `put(market, collector, key, record: FailureRecord | None) -> None`(`None`이면 지움), `clear(market, collector) -> None`(깨진 파일도 빈 기록으로 바꿈)이다.

### 8.7 창마다 다시 부르기

긴 기간을 한 번의 실패 처리로 부르면, 초당 거래건수 초과(`EGW00201`) 하나에 받은 창을 모두 다시 부른다. 그래서 공급원이 한 번에 부르는 창과 같은 크기로 기간을 나눠, 창마다 따로 [FailureGuard](#85-failureguard)의 `call`로 부른다(I56, I58). 창 크기가 공급원과 같으므로 거부가 없을 때 실제 호출 수는 전과 같다. [roboframework.collector.windows](../../../src/roboframework/collector/windows.py)에 있다.

- [split_windows](../../../src/roboframework/collector/windows.py#split_windows)`(first, last, days) -> list[tuple[date, date]]`: 양 끝을 포함한 기간을 달력 `days`일씩 나눈 창을 오랜 것부터 돌려준다. `days`가 1보다 작으면 `ValueError`다.
- [call_by_window](../../../src/roboframework/collector/windows.py#call_by_window)`(windows, fetch, call)`: 창마다 `call(창 하나를 부르는 함수, 첫날, 끝날)`로 부르고 `(첫날, 끝날, 받은 것)`을 차례로 낸다. 다시 시도와 멈춤은 `call`(보통 `FailureGuard.call`)이 맡으므로 거부된 창만 다시 부르고, 받은 창은 다시 부르지 않는다.
- 쓰는 곳: 수정주가([9.4](#94-수정주가), 100일 창), KOSPI·코스피200 종가([9.3](#93-지수-종가와-증권그룹), 50일 창). 2016년부터 채우기([16절](#16-2016년부터-채우기))는 같은 방식을 그 모듈 안에 두고 있다.
- 분봉([5.4](#54-하루-받기))은 쓰지 않고, 거부되면 그 종목의 하루치를 함께 다시 부른다(I58의 결정). 까닭은 5.4에 있다.

## 9. 일봉 수집기

[roboframework.collector.daily_bars](../../../src/roboframework/collector/daily_bars.py)에 있다. 국내 시장만 다룬다.

### 9.1 만들기

[DailyBarCollector](../../../src/roboframework/collector/daily_bars.py#DailyBarCollector)의 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 뜻 |
| --- | --- | --- |
| `raw_source` | [RawPriceSource](../../../src/roboframework/collector/daily_bars.py#RawPriceSource) | `get_daily_prices(day)`를 주는 공급원(`DataGoKrDailyPriceSource`) |
| `kis_source` | [KisPriceSource](../../../src/roboframework/collector/daily_bars.py#KisPriceSource) | `get_daily_records`, `get_security_group`, `get_kospi_closes`, `get_kospi200_closes`, `get_cd91_rates`를 주는 공급원(`KisMarketDataSource`, 실전 환경) |
| `data_dir` | `str \| os.PathLike` | 데이터 폴더. 이 문서의 저장소를 여기에 연다. 저장소가 일곱이라 하나씩 받지 않는다. |
| `clock`, `sleep`, `on_stop` | | [5.2](#52-만들기)와 같다. |
| `flush_every` | `int` | 수정주가와 증권그룹을 이만큼의 종목마다 저장한다. 기본 100. 1보다 작으면 `ValueError`다. |
| `raw_call_limit` | `int` | 원주가 공급원의 하루 호출 한도. 기본 10,000. 2보다 작으면 `ValueError`다. |

두 공급원의 타입은 필요한 메서드만 적은 `Protocol`이다.

`collect() -> DailyCollection`은 아래 여섯 단계를 원주가, KOSPI 종가, 코스피200 종가, 증권그룹, 수정주가, 금리 순서로 한 번씩 한다. 매일 이것을 부른다. 단계마다 따로 부를 수도 있다.

- 앞 단계가 뒤 단계의 기준이 된다. 원주가가 종목과 상장주식수를, KOSPI 종가가 거래일을 알려 준다. 코스피200 종가는 어느 단계의 기준도 아니지만 KOSPI 종가와 같은 조회라 그 바로 뒤에 둔다. 금리는 어느 단계의 기준도 아니라 맨 뒤에 둔다([9.5](#95-cd-91일-금리)).
- 한 단계가 멈추면 같은 문제에 걸리지 않을 단계는 계속하고, 끝에 처음 난 `CollectionStopped`를 낸다. 원주가는 공급원이 달라 다른 단계를 막지 않는다. 한국투자증권 단계가 `AUTH`, `RATE_LIMIT`, `DAILY_LIMIT`, `TRANSIENT`로 멈추면 나머지 한국투자증권 단계를 하지 않는다. `STORAGE`면 바로 모두 멈춘다.
- [DailyCollection](../../../src/roboframework/collector/daily_bars.py#DailyCollection): `raw: RawResult`, `index_days: tuple[date, ...]`(KOSPI), `kospi200_days: tuple[date, ...]`, `groups: GroupResult`, `adjusted: AdjustedResult`, `rate_days: tuple[date, ...]`.
- 저녁의 임시 원주가([9.6](#96-저녁의-임시-원주가)) `collect_provisional_raw()`는 `collect()`에 넣지 않고 따로 부른다. 한국투자증권을 종목마다 4천 번쯤 부르는 단계라, 언제 돌릴지(장이 끝난 저녁)를 부르는 쪽이 정하게 하기 위해서다. 수집 서비스에서는 단계 하나로 둔다(9.6).

### 9.2 원주가

`collect_raw() -> RawResult`는 2020-01-02부터 오늘까지 받을 수 있는 평일 가운데 저장하지 않았거나 **임시로만 저장한**([6.7](#67-임시-원주가)) 날을 오랜 날부터 하루씩 받는다. 전에 실패한 날은 [8.6](#86-실패한-것의-차례)대로 뒤로 간다.

- 임시 날을 받으면 그날의 저장된 임시 값을 먼저 읽어 받은 값과 견주고, 차이를 [RawDiffLog](#67-임시-원주가)에 적은 뒤 확정으로 덮는다(`provisional_source` 없이 `replace_day`). 차이가 없어도 파일을 남긴다(`compared`로 몇 종목을 견줬는지 알 수 있다). 차이는 로그에도 개수만 남긴다.
- 임시 날에 공급원이 빈 결과나 일부만 올라온 결과를 주면 임시 값을 그대로 두고 다음 실행에서 다시 받는다.

- 받을 수 있는 날: [is_raw_day_published](../../../src/roboframework/collector/daily_bars.py#is_raw_day_published)`(day, now)`가 참인 날. 공급원은 다음 영업일 13시 뒤에 올린다. 다음 영업일을 다음 평일로 본다. 그날이 휴장일이면 이르게 물을 뿐이고, 빈 결과라 다음에 다시 받는다.
- 주식과 ETF 가운데 하나만 올라온 날은 공급원이 `NOT_READY`로 알린다. 빈 결과와 같이 저장하지 않고 다음 날로 가며, 다음 실행에서 다시 받는다.
- 빈 결과는 저장하거나 기록하지 않는다. 휴장일인지 늦게 올라오는지 알 수 없기 때문이다. 그래서 평일 휴장일은 실행할 때마다 다시 묻는다. 1년에 약 15일이라 7년치여도 약 200회다.
- 2020-01-02보다 이른 날은 공급원에 없으므로 묻지 않는다.
- [RawResult](../../../src/roboframework/collector/daily_bars.py#RawResult): `collected`(받아 저장한 날), `empty`(빈 결과이거나 일부만 올라온 날), `overwritten`(`collected` 가운데 임시 값을 확정으로 덮은 날).

호출 수: [CallCountLog](../../../src/roboframework/storage/collection_state.py#CallCountLog)`(data_dir)`가 공급원마다 한국 날짜별 호출 수를 JSON 파일에 둔다. `read(market, source, day) -> int`, `add(market, source, day, count) -> None`이다.

- 하루치를 부르기 전마다(다시 시도할 때도) 2회를 먼저 적고 부른다. 부르다가 프로그램이 꺼져도 덜 세지 않기 위해서다. 실제로 덜 불렀어도 되돌리지 않는다. 주식과 ETF가 한 쪽씩이라 2회이고([호출 단위](Connectors.md#621-만들기와-호출-단위)), 하루 건수가 한 쪽(10,000건)을 넘게 되면 이 절을 고친다.
- 적으면 한도를 넘게 될 때는 부르지 않고 코드 `CALL_BUDGET`인 `DAILY_LIMIT`으로 멈춘다.
- 처음 받기는 약 1,800일 × 2회라 하루 한도 안이다.

### 9.3 지수 종가와 증권그룹

`collect_index_closes() -> tuple[date, ...]`는 KOSPI 종가의 빠진 날을 받아 [7.2](#72-지수-종가)에 쌓고, 새로 저장한 날을 돌려준다.

- 빠진 날: 원주가가 있는데 종가가 없는 날과, 저장된 마지막 종가 뒤의 평일 가운데 장이 끝난 날([5.1](#51-장이-끝난-날)). 처음에는 2020-01-02부터 모두다. 사이에 저장된 날이 없는 빠진 날끼리 묶고, 묶음을 공급원과 같은 달력 50일 창으로 나눠 창마다 따로 묻는다([8.7](#87-창마다-다시-부르기)).
  - 창 하나를 받으면 바로 저장한다. 거부된 창은 그 창만 다시 부른다. 끝내 실패한 창은 그 창의 첫 빠진 날을 이름으로 실패 기록([8.6](#86-실패한-것의-차례))에 남기고(창의 첫날은 주말일 수 있어 다음 회차에 창을 다시 나누면 바뀌지만, 첫 빠진 날은 그대로다). 다만 첫 빠진 날이 마지막 저장일 뒤의 평일 휴장일이면, 뒤 창을 받은 다음 회차에는 원주가가 없는 그날이 빠진 날에서 빠져 이름이 바뀐다. 그래서 차례를 정한 뒤 지금의 창 이름이 아닌 옛 기록을 `forget_except`로 지운다, 다음 실행은 다른 창을 먼저 받은 뒤 그 창을 다시 묻는다. 뒤 창이 먼저 저장되어도 그 창의 날은 원주가가 있는 거래일이라 빠진 날로 다시 잡힌다.
- 원주가가 있는 날의 종가가 오지 않으면 경고를 로그에 남기고 다음 실행에서 다시 묻는다.

`collect_kospi200_closes() -> tuple[date, ...]`는 코스피200 종가의 빠진 날을 받아 [7.2](#72-지수-종가)의 이름 `"KOSPI200"`에 쌓고, 새로 저장한 날을 돌려준다. 공급원의 `get_kospi200_closes(start, end)`([Connectors 6.1.11](Connectors.md#6111-지수-일별-종가))를 부른다.

- 빠진 날을 찾고 묻는 방법은 KOSPI 종가와 같다. 저장된 코스피200 종가만 보고 정하므로, 처음에는 KOSPI 종가가 이미 있어도 2020-01-02부터 장이 끝난 날까지 모두 채운다.
- 장이 끝난 날([5.1](#51-장이-끝난-날))까지만 묻는다. 공급원은 지금 시각을 보지 않아, 장 중에 물으면 그때의 지수가 종가 자리에 오기 때문이다.
- 실패 처리도 KOSPI 종가와 같되 수집 단계를 `kospi200_close`로 따로 둔다. 멈춤 기록과 실패 기록(이름은 묻는 기간의 첫날)이 KOSPI 종가의 것과 섞이지 않게 하기 위해서다. 한국투자증권 단계이므로 `AUTH`, `RATE_LIMIT`, `DAILY_LIMIT`, `TRANSIENT`로 멈추면 뒤의 한국투자증권 단계를 하지 않는다.
- KOSPI 종가의 저장과 동작은 바꾸지 않는다.

`collect_security_groups() -> GroupResult`는 2020-01-02부터의 원주가에 있는 종목 가운데 증권그룹을 모르는 종목만 받아 [7.1](#71-증권그룹)에 쌓는다. ETF와 상장폐지된 종목도 받는다.

- 실패한 종목은 [8.6](#86-실패한-것의-차례)대로 적어 두고 나머지를 먼저 받는다.
- [GroupResult](../../../src/roboframework/collector/daily_bars.py#GroupResult): `collected`, `failed`(종목의 튜플).

### 9.4 수정주가

`collect_adjusted() -> AdjustedResult`는 2020-01-02부터의 원주가에 한 번이라도 나온 모든 종목의 수정주가를 받는다. 상장폐지된 종목도 들어 있다. 종목의 첫날도 2020-01-02부터 센다(`listed_ranges(market, start=2020-01-02)`). 앞쪽 채우기([16절](#16-2016년부터-채우기))의 원주가로 첫날이 앞당겨져 모든 종목을 다시 받는 일이 없게 하기 위해서다.

받을 마지막 날은 종목마다 다르다.

- 원주가의 마지막 날에 있는 종목(상장 중): 저장된 지수 종가의 마지막 날. 원주가는 하루 늦게 오지만 수정주가와 지수는 그날 저녁에 온다. 지수가 원주가보다 늦으면 원주가의 마지막 날이다. 거래일이 늘지 않으면 이 날도 그대로라, 휴장일에 종목마다 헛되이 부르지 않는다.
- 원주가의 마지막 날에 없는 종목(상장폐지): 그 종목이 원주가에 나온 마지막 날. 여기까지 받았으면 다시 부르지 않는다.

진행: [AdjustedProgress](../../../src/roboframework/storage/collection_state.py#AdjustedProgress)를 [AdjustedProgressLog](../../../src/roboframework/storage/collection_state.py#AdjustedProgressLog)`(data_dir)`가 종목 코드별로 JSON 파일 하나에 둔다. `read(market) -> dict[str, AdjustedProgress]`, `update(market, records) -> None`이다.

| 필드 | 뜻 |
| --- | --- |
| `since` | 전체 기간을 받은 첫날. 그때 원주가에 있던 그 종목의 첫날이다. |
| `through` | 여기까지 받았다. |
| `shares_through` | 상장주식수의 변화를 확인한 마지막 날. ETF는 적기만 하고 쓰지 않는다. 임시 날([6.7](#67-임시-원주가))로는 나아가지 않는다: 원주가의 마지막 날과, 가장 이른 임시 날 앞의 마지막 확정 날 가운데 이른 날이다. 임시 날의 상장주식수는 앞 날의 것이라, 임시 날까지 확인했다고 적으면 다음 날 확정 값의 변화를 견줄 앞 날이 없어 놓치기 때문이다 |
| `is_empty` | 공급원에 시세가 없는 상장폐지 종목이면 참 |

종목마다 다음과 같이 한다.

1. **전체 기간을 받아 `replace`한다**: 받은 적이 없거나, `incomplete_symbols`에 있거나, 저장소에 그 종목이 없거나, 저장된 날에 거래가 있던 날이 없거나, 원주가의 첫날이 `since`보다 이르거나, `shares_through` 뒤로 상장주식수가 바뀐 주식(ETF는 보지 않는다, [6.6](#66-수정주가를-다시-받을-종목-찾기)). 전체 기간은 원주가에 처음 나온 날부터다. 상장 전은 물어도 비어 호출만 는다.
2. 아니면 저장된 날 가운데 거래가 있던 마지막 날부터 **겹쳐 받는다**. 겹친 날의 봉이 저장한 것과 하나라도 다르거나 없거나, 새 날에 락 구분이나 분할 비율이 있으면 1로 간다. 겹친 날의 락 구분은 보지 않는다. 그날을 더할 때 이미 처리했기 때문이다.
3. 아무 신호도 없으면 새 날만 `update`한다.

- 저장소에 쓴 뒤에 진행을 적는다. 사이에 멈추면 같은 종목을 다시 받아 같은 값을 쓴다. 멈춘 `update`도 이렇게 다시 불린다.
- 상장 중인 종목의 `through`는 실제로 받은 마지막 날이다. 공급원이 늦어 마지막 날이 빠졌으면 다음 실행에서 다시 받는다.
- 전체 기간이 빈 결과이면 저장소를 바꾸지 않는다. 상장폐지되었고 저장된 값도 없는 종목만 `is_empty`로 적어 다시 부르지 않고, 나머지는 다음 실행에서 다시 받는다.
- 저장할 수 없는 값(`DailyBarError`)이 온 종목은 [5.4](#54-하루-받기)와 같은 까닭으로 `INSTRUMENT`로 보고, 그 값을 저장하지 않는다.
- 기간을 달력 100일씩 나눠 오랜 창부터 `get_daily_records`를 부르고, 창마다 따로 [FailureGuard](#85-failureguard)의 `call`로 실패를 처리한다. 100일은 공급원이 한 번에 부르는 창([Connectors 6.1.5](Connectors.md#615-일봉수정주가))과 같아 창 하나가 호출 하나다.
  - 까닭: 2020년부터의 전체 기간은 창이 약 26개다. 종목을 통째로 다시 부르면 한 창의 초당 거래건수 초과(`EGW00201`) 하나에 받은 창을 모두 다시 부르고, 다시 부른 것이 또 실패할 확률도 창의 수만큼 커져 3번 연속 실패로 멈추기 쉽다. 한국투자증권은 한도 안에서도 서버의 분산 정책으로 일부 호출이 통과하지 못할 수 있다고 알린다([호출 유량 안내](../../../reference/api/kis/호출유량안내.md#rest-api)).
  - 실패한 창만 다시 부른다. 받은 창은 그 종목을 마칠 때까지 기억하고 다시 부르지 않는다. 종목이 실패로 끝나면 받은 창도 저장하지 않는다.
  - 저장할 수 있는지는 창마다 검사한다. 창이 겹치지 않고 오랜 것부터라 이어 붙인 전체를 검사한 것과 같다.
  - 창 하나가 성공하면 그 종목의 실패 기록([8.6](#86-실패한-것의-차례))을 지우고, 뒤 창이 실패하면 다시 적는다. 그 종목을 마친 뒤의 기록은 통째로 부를 때와 같다.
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

### 9.6 저녁의 임시 원주가

`collect_provisional_raw() -> ProvisionalResult`는 장이 끝난 뒤 한국투자증권 시세 조회(실전 키, 시세만, S79)로 가장 최근 거래일의 전종목 원주가 일봉을 받아 원주가 저장소에 **임시**(`provisional_source="kis"`)로 쓴다([6.7](#67-임시-원주가)). 공공데이터포털 원주가는 다음 영업일 13시 뒤에 오므로([9.2](#92-원주가)), 이것이 없으면 장 시작 전에 어제 종가가 없다(사용자 결정 E858). 다음 날 `collect_raw`가 확정 값으로 덮는다.

언제, 어느 날:

- 마지막 날은 장이 끝난 날([5.1](#51-장이-끝난-날)의 `is_session_settled`, 20시 30분)이다. 그 전에 부르면 어제가 마지막 날이다. 18시가 아니라 20시 30분인 것은 2026-09-14부터 16:00~19:59의 애프터마켓이 있어, 그 전에 받은 일봉이 마지막 값인지 확인하지 못했기 때문이다. 장 시작(9시) 전이면 된다.
- 받는 기간은 저장된 마지막 날(임시 포함)의 다음 날부터 마지막 날까지이고, 길어도 14일이다. 저장된 날이 없으면 아무것도 하지 않는다(종목 목록이 없다).
- 그 기간에 응답에 나온 가장 늦은 날 하루(**그날**)만 쓴다. 그날보다 이른 날은 공공데이터포털이 채운다. 공급원의 일봉은 수정주가이고(`FID_ORG_ADJ_PRC=0`, [Connectors 6.1.9](Connectors.md#619-일봉과-락-구분분할-비율)), 수정주가는 가장 최근 거래일의 값만 원주가와 같기 때문이다. 이른 날은 그 뒤에 락이나 분할이 있으면 원주가와 다르다.
- 응답에 아무 날도 없으면(휴장일이거나 아직 없음) 쓰지 않는다. 그날이 이미 저장되어 있으면 쓰지 않는다.

종목과 값:

- 종목 목록은 저장된 마지막 날의 원주가에 있던 종목(거래가 없던 종목 포함, 주식과 ETF, KONEX 포함)이다. 상장주식수도 그날의 값을 그대로 쓴다. 공급원의 일봉에는 날짜별 상장주식수가 없기 때문이다(`output1.lstn_stcn`은 지금 값 하나이고 `KisDailyRecord`에 없다).
  - 종목 마스터 파일을 쓰지 않은 까닭: 마스터에만 있는 새 상장 종목은 상장주식수가 없어 `replace_day`에 넣을 수 없고, 마스터 파일은 받지 못한 적이 있다([실제 응답 확인](../../../reference/api/kis/실제응답확인.md#종목-마스터-파일)). 새 상장 종목은 다음 날 확정 값에서 들어온다.
- 종목마다 `get_daily_records(instrument, 기간 첫날 0시, 마지막 날 다음 날 0시)`를 한 번 부른다(기간이 100일 안이라 호출 하나다). 그날의 기록에 봉이 있으면 봉, 봉이 없으면(거래량 0) 거래가 없던 종목이다. 그날의 기록이 없는 종목은 그날 넣지 않는다(상장폐지 등. 거래정지 종목은 공급원이 거래량 0인 행을 준다).
- 차례는 [8.6](#86-실패한-것의-차례)대로다. 종목만의 실패(`INSTRUMENT`, `skippable`)와 `NOT_READY`는 그 종목만 빼고 계속한다. 그 밖의 실패로 멈추면(`CollectionStopped`) 받은 것을 **쓰지 않는다**. 반쯤 받은 날을 쓰면 저장된 날이 되어 빠진 종목을 다시 받지 않기 때문이다. 다음 실행에서 처음부터 다시 받는다.
- 모두 받은 뒤 그날 하루를 `replace_day(..., provisional_source="kis")`로 한 번에 쓴다.
- [ProvisionalResult](../../../src/roboframework/collector/daily_bars.py#ProvisionalResult): `day`(쓴 날, 없으면 `None`), `collected`(그날 넣은 종목), `absent`(그날 기록이 없거나 `NOT_READY`인 종목), `failed`(종목만의 실패).
- 실패 처리의 수집 단계 이름은 `daily_raw_kis`다. 다른 단계의 멈춤·실패 기록과 섞이지 않는다.

호출 수와 시간: 2026-12-15의 원주가가 주식 2,879, ETF 1,199로 약 4,100종목이다. 한 종목에 한 번이라 약 4,100회다. 실전 한도는 초당 18건이고([호출 유량 안내](../../../reference/api/kis/호출유량안내.md#rest-api)) 시세 공급원의 기본 간격은 60ms라, 간격만으로 약 4분이다. 응답을 기다리는 시간이 더해져 10분 안팎으로 본다. 하루 한도는 공지가 없다. 실제 시간은 처음 돌릴 때 잰다.

검토한 다른 조회(지금 `marketdata/kis.py`에 없어 쓰지 않았다. 쓰려면 연결 설계에 먼저 더한다):

| 조회 | 한 번에 | 상장주식수 | 메모 |
| --- | --- | --- | --- |
| 국내주식기간별시세 `FHKST03010100`의 원주가(`FID_ORG_ADJ_PRC=1`) | 1종목 | 없음 | 지금 쓰는 조회의 원주가판. 쓰면 "가장 최근 거래일만" 제약이 없어진다 |
| 관심종목(멀티종목) 시세조회 `FHKST11300006` | 30종목 | 없음 | 약 137회로 1분 안. 시가·고가·저가·현재가·누적 거래량. 누적 값은 다음 영업일 5시 30분~6시에 초기화된다. 실전만. 장 뒤의 현재가가 정규장 종가인지는 확인해야 한다 |
| 주식현재가 시세 `FHKST01010100` | 1종목 | 있음(`lstn_stcn`) | 상장주식수까지 받으려면 이것. 호출 수는 지금과 같다 |

수집 서비스: 단계 이름 `daily_raw_kis`로 `DailyBarCollector.collect_provisional_raw()`를 부르게 한다(`ROBOFRAMEWORK_COLLECT`에 더하는 일은 [배포 설계](Deploy.md)가 정한다). 시각은 장이 끝난 뒤(20시 30분 뒤) 하루 한 번이다. 같은 날 다시 불러도 그날이 이미 저장되어 있어 부르지 않는다. 다음 날 13시 뒤의 `collect()`(원주가 단계)가 확정으로 덮는다.

## 10. 테스트

외부 API를 부르지 않고, 수집기 테스트의 공급원은 가짜 `MarketDataSource`를 쓴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_files](../../../tests/unit/roboframework/storage/test_files.py) | 3절: 경로, 바꿔치기 쓰기, 쓰다가 실패해도 원래 파일이 남음 |
| [test_minute_bars](../../../tests/unit/roboframework/storage/test_minute_bars.py) | 4.1~4.3절: 열과 타입, 쓰고 읽기, 종목별 바꾸기, 저장할 수 없는 봉, 깨진 파일 |
| [test_collection_log](../../../tests/unit/roboframework/storage/test_collection_log.py) | 4.4절: 기록의 규칙, 쓰고 읽기, 깨진 기록 |
| [test_minute_collector](../../../tests/unit/roboframework/collector/test_minute_collector.py) | 5절: 장이 끝난 날, 빠진 날, 실패와 빈 날의 구분, 멈춘 뒤 이어 받기 |
| [test_fmp_daily](../../../tests/unit/roboframework/collector/test_fmp_daily.py) | [지정 미국 종목의 일봉](#68-지정-미국-종목의-일봉)의 날짜, 가격 기준·정밀도, 빈 응답, 두 가격 기준을 담은 파일의 교체와 기존 파일 보호. 가짜 HTTP만 쓴다. |
| [test_daily_bars](../../../tests/unit/roboframework/storage/test_daily_bars.py) | 6절: 원주가의 날짜 바꾸기와 상장주식수, 수정주가의 종목 바꾸기와 하루 더하기, 여러 종목의 기간 읽기, 연도 경계, 멈춘 뒤의 상태와 되살리기, 임시 날의 표시와 지우기, 확정 날을 임시로 덮지 않기 |
| [test_reference_data](../../../tests/unit/roboframework/storage/test_reference_data.py) | 7절: 증권그룹과 지수 종가의 쓰고 읽기, 일부만 바꾸기, 저장할 수 없는 값, 깨진 파일 |
| [test_collection_state](../../../tests/unit/roboframework/storage/test_collection_state.py) | 6.7, 8.3, 8.6, 9.2, 9.4절: 멈춤과 실패 기록, 호출 수, 수정주가 진행, 임시와 확정의 차이 기록의 쓰고 읽기와 깨진 파일 |
| [test_windows](../../../tests/unit/roboframework/collector/test_windows.py) | 8.7절: 창 나누기, 창마다 따로 부르기 |
| [test_failures](../../../tests/unit/roboframework/collector/test_failures.py) | 8절: 종류마다의 다시 시도와 멈춤, 횟수 세기, 멈춤 기록과 풀림, 알림, 키 숨기기 |
| [test_daily_collector](../../../tests/unit/roboframework/collector/test_daily_collector.py) | 9절: 원주가의 빠진 날과 호출 한도, KOSPI·코스피200 종가와 증권그룹, 지수 종가의 50일 창과 거부된 창만 다시 부르기·끝내 실패한 창만 남기고 다음 회차가 잇기, 금리, 수정주가를 다시 받는 신호와 100일 창으로 나눠 부르기, 실패한 창만 다시 부르기, 멈춘 뒤 이어 받기, 저녁의 임시 원주가와 다음 날 확정으로 덮기·차이 기록, 임시 날의 상장주식수를 신호로 보지 않기 |
| [storage/test_master_files](../../../tests/unit/roboframework/storage/test_master_files.py) | 11.1, 11.2절: 바이트 그대로 쓰고 읽기, 한국 날짜, 덮어쓰지 않기, 깨진 파일과 받은 기록 |
| [test_master_collector](../../../tests/unit/roboframework/collector/test_master_collector.py) | 11.3, 11.4절: 하루 한 번 받기, 파일마다의 성공과 실패, 자정 넘기기, 빠진 날, 빠진 날 찾기와 멈춤 기록이 깨져도 받기, 다른 단계와의 독립 |
| [test_etf_components](../../../tests/unit/roboframework/storage/test_etf_components.py) | 12.2절: 세 상태의 구별, 받은 것을 바꾸지 않기, 남은 ETF, 쓰다가 멈춘 줄, 깨진 파일, 저장할 수 없는 값 |
| [test_theme_taxonomy](../../../tests/unit/roboframework/storage/test_theme_taxonomy.py) | 12.4, 12.5절: 그날 유효한 줄, 앞뒤가 맞지 않는 표의 거부, 새 ETF 찾기, 저장소에 든 분류표가 맞는지 |
| [test_theme_membership](../../../tests/unit/roboframework/storage/test_theme_membership.py) | 12.6~12.8절: 비율과 평균 비중, 비중을 쓸 수 있는지, 그 시각까지 받은 것만 쓰기, 실패와 안 온 목록, 지금의 분류를 과거에 쓰기, 겹치는 정도 |
| [test_realtime](../../../tests/unit/roboframework/storage/test_realtime.py) | 13.1~13.3절: 조각 쓰기와 합치기, 합치다 멈춘 뒤 다시 합치기, 합치지 않은 조각까지 읽기, 저장할 수 없는 값, 깨진 파일, 그날 기록 |
| [test_realtime_summary](../../../tests/unit/roboframework/storage/test_realtime_summary.py) | 13.9절: 세션·종목별 줄 수와 처음·마지막 받은 시각, 가장 긴 조용한 구간(창의 가장자리 포함), 빈 구간과 등록 거부, 줄이 없는 등록, 막는 것마다(기록 없음, 안 닫힘, 오류 종류, 줄 없음, 줄이 모자람, 깨진 파일), 등록 거부로 설명되는 `UNKNOWN`과 설명되지 않는 것(수가 남음, 옛 연결의 키 거절로 세션의 등록이 모두 거부됨, 한 종류가 모두 거부됨), 회복한 `AUTH`와 회복하지 못한 것(끝이 없는 구간, 회복 뒤 곧 끊김, 구간이 없음, 다른 세션이 끊김, 다시 뜬 뒤의 회복), 다른 세션에 줄이 있어도 줄이 없는 세션, 멎은 세션과 종류의 문턱(체결과 호가·지수, 늦은 합치기, 한 시간 늦은 날), 합치기 전·뒤·도중(하루 파일과 조각이 함께 있음)의 줄 수가 같음, 읽는 도중 조각이 합쳐져 사라지면 다시 읽음, 아무 파일도 바꾸지 않음, 명령의 표·JSON·종료 코드 |
| [test_realtime_collector](../../../tests/unit/roboframework/collector/test_realtime_collector.py) | 13.4~13.6절: 등록 나눠 쓰기와 한도, 끊김과 빈 구간, 어떤 실패든 처음 접속부터 빈 구간을 남김, 연결의 `retry_at`까지 그 세션만 건너뛰고 따로 늘리지 않음(`retry_at`이 없으면 `error_wait`마다), 진짜 `KisRealtimeClient`로 실전 정상 + 모의 거부(302, 403, 500)에서 실전이 잠들지 않고 받음과 끊긴 receive의 실패로 여는 빈 구간, 모의 거부 중에도 급락 알림과 30초마다의 저장이 늦지 않음, 모두 쉬어도 0.5초씩만 자서 15:40에 곧 끝남, 오래 이어진 실패를 한 번 로그로 알림, 한 번도 붙지 못한 날의 빈 구간, 붙자마자 끊기는 동안을 빈 구간 하나로 합침, 살아 있는 연결의 형식 오류(1초 20건 가운데 3분의 1)는 세기만 하고 모두 틀리면 5초 뒤에 엶, 붙었다 곧 끊기는 되풀이에서도 10분 ERROR 로그 한 번, 등록할 때 시계가 1ms씩 흘러도 두 시간의 붙었다 끊기기가 구간 하나, 지수와 보유 종목의 등록 거부가 WARNING과 `REJECTED` 구간과 9:00의 `SUBSCRIPTION_REJECTED` 두 묶음으로 남음, 호가만 모두 틀린 20분이 `MALFORMED order_book` 구간과 처음 한 건과 1분마다의 WARNING으로 드러남, 모두 틀리고 3초마다 `PINGPONG`이 와도 5초 뒤에 열고 조용한 세션은 열지 않음, 모의가 아침 내내 거부되면 9:15에 `SESSION_STALE` 한 번과 급락 알림이 5초 안에 나감, 종목 고르기와 거래대금 순위, 장 시작 전 기다리기와 15:40 끊기, 간격마다 쓰기, 다시 뜬 실행, 감시기에 넘기고 확인하기, 감시기가 실패해도 받기와 저장이 이어짐, 넘기다 실패하면 확인하지 않음, 느린 `on_alerts`의 경고 로그, 진짜 연결(접속 키 거절을 가리는 새 것과 가리지 못하는 옛 것)로 만든 하루의 기록을 하루 요약(13.9)이 가림: 정상, 1분 끊김, 종목 하나 거절, 회복한 키 거절은 `OK`, 한쪽이나 양쪽의 끊김, 오류 없는 조용함, 체결만 멎음, 지수가 안 옴, 15:26의 끊김, 끝까지 거절된 키는 막음 |
| [test_disclosures](../../../tests/unit/roboframework/storage/test_disclosures.py) | 14.2~14.3절: 쓰고 읽기, 같은 접수번호는 한 번만(처음 받은 행을 둠), 접수일별 파일, `available_at`과 종목과 보고서명으로 거르기, 깨진 파일, 날짜별 받은 기록, 고유번호 목록의 받은 날별 저장 |
| [test_disclosure_collector](../../../tests/unit/roboframework/collector/test_disclosure_collector.py) | 14.5~14.6절: 첫 실행의 시작일, 빈 날 기록, 이어 받기, 다시 받아도 중복 없음, 90일 이하로 나누기, 한도에서 멈추고 다음 날 이어 받기, 인증 오류, 건수가 바뀌는 구간, 일시 오류, 고유번호 목록의 간격, 호출 수 기록 |
| [test_intraday_alerts](../../../tests/unit/roboframework/storage/test_intraday_alerts.py) | 15.4절: 사건 적기와 확인, 보내지 않은 사건, 보낸 것까지 모든 사건, 같은 번호 막기, 틀린 값, 깨진 기록 |
| [test_intraday_watch](../../../tests/unit/roboframework/collector/test_intraday_watch.py) | 15절: 규칙마다 걸리는 경우와 걸리지 않는 경우, 단계가 깊어짐, 체결의 기준가, 전날 종가 없음, 5분 창, 지수, 하한가 어림, 거래정지, 다시 켬(적은 뒤 죽음, 돌려준 뒤 죽음, 확인 뒤 다시 켬, 전날의 확인 안 된 사건), 살아 있는 동안 다시 내기와 확인하면 멈춤, 날이 바뀐 뒤 전날 사건, `Trade.halted`의 `True`와 `None`, 보유 종목이 바뀜, 날이 바뀌면 전날 값 비우기, 체결이 아주 많은 종목의 5분 창, 시세 전체와 종목의 끊김, 한 세션만 조용할 때 한 번 알리고 돌아오면 알림과 둘 다 조용할 때 `FEED_STALE`과 겹치지 않음, 세션이 하나면 세션 끊김을 보지 않음, 등록 거부를 정규장 앞에 모았다가 묶음으로 알리고 보유가 아닌 종목과 호가는 넘김, 다시 켜도 같은 사건을 종목들과 함께 다시 냄, 이미 알린 이름은 다시 켠 뒤에도 알리지 않고 뒤늦게 거부된 이름만 담아 알림, 앞선 날짜의 체결·지수·거래정지·거부·check가 그날의 상태와 급락 알림을 바꾸지 않음, 날은 clock으로만 정해 다음 날 날짜의 체결 뒤에도 급락 알림이 나고 시계가 다음 날로 갔다 돌아와도 그날의 감시가 이어짐, 거부된 보유와 조용한 세션·시세 전체의 보유는 `SYMBOL_STALE`을 또 내지 않고 다시 받기 시작한 뒤의 조용함은 알림, 세션의 사건이 2~9분마다만 와도 보유만 조용하면 09:15에 알림, 실시간 사건 듣기, 저장소에서 전날 종가 읽기, 규칙 검사 |
| [test_backfill](../../../tests/unit/roboframework/storage/test_backfill.py) | 1, 16.5, 16.6, 16.8절: 다른 쪽이 잠금을 잡은 동안 지수·수정주가·원주가 쓰기가 기다림과 두 쓰기의 값이 모두 남음, 폐지 목록의 읽기와 틀린 목록, 목록 쓰기와 `replace`일 때만 바꾸고 앞의 것을 남김, 덮은 기간의 쓰고 읽기와 손으로 쓰거나 고친 목록은 부분 목록, 덮은 기간 키가 없는 옛 표시 파일(지운 표시를 참으로 읽음), 잠금을 기다리다 포기함과 쓰기 권한이 없을 때의 까닭, 겹친 날이 바뀐 종목은 쓰지 않음(`update_matching`), 표시와 진행의 쓰고 읽기, 깨진 파일, 상장주식수가 빈 연도 파일의 쓰고 읽기, 2020년부터의 파일을 건드리지 않음 |
| [test_delisted_import](../../../tests/unit/roboframework/collector/test_delisted_import.py) | 16.5.1: KRX CSV(EUC-KR, UTF-8)와 KIND의 HTML 표 `.xls`, 다 덮지 못한 목록(빠진 해, 한 시장, 3,000줄)은 `--partial`이 있어야 넣고 부분으로 적음, 시장 열 없는 파일은 `--no-market-column`이 있어야 받음, 깨진 CSV, 모르는 시장 이름의 경고, 사라진 앞자리 0과 코드의 여러 모양, 날짜의 여러 모양과 읽지 못하는 날짜, 코넥스·증권 구분·이전상장·2016년 앞 빼기, 겹친 코드, 열 없음과 본 열, 진짜 엑셀 거부, 명령의 쓰기·`--replace`·`--dry-run`·오류 |
| [test_backfill_check](../../../tests/unit/roboframework/collector/test_backfill_check.py) | 16.13: 깨끗한 채우기는 통과, 막는 문제마다 하나(표시 없음, 끝나지 않은 종목, 달력 없음, 휴장일의 봉, 봉 없는 거래일, 원주가·수정주가의 날 다름, 이음매 비율 다름), 첫날에 락이 있으면 이음매를 막지 않음, 어긋난 종목이 1% 아래면 막지 않고 1원 반올림은 어긋남이 아님, 합치기가 어긋난 종목의 2020년 앞을 옮기지 않고 `EXCLUDED`로 적음, 상하한가(±31% 안)는 셈하지 않음, 상장주식수가 다섯 배 넘게 바뀌고 원주가가 반대로 31% 넘게 움직였는데 수정주가 비율이 그대로인 종목(`--source-dir` 없이도), 가격이 그대로인 주식 수 변화(ETF 설정·환매)는 세지 않음, 배수가 큰 것부터, 까닭 글에 지수 명령, 이음매가 1%를 넘게 어긋나면 합치기가 쓰기 전에 멈춤, 앞서 옮긴 어긋난 종목의 2020년 앞 행을 지움, 진짜 폴더에서 수정 기준이 바뀐 종목을 미리 셈, 자료가 없는 사본은 점검도 실패, `UNCHECKED` 종목은 날이 달라도 막지 않음, 막지 않는 문제(빈 날이 많은 종목, 하루 변화의 설명별 수와 설명 없는 변화, 2020년부터의 파일이 다름), 명령의 종료 코드와 폴더를 바꾸지 않음 |
| [test_backfill_collector](../../../tests/unit/roboframework/collector/test_backfill_collector.py) | 16절: 지수만 채우기(원주가 없는 폴더), 지수의 빈 창을 받음으로 적지 않고 멈춤, 짧은 휴장과 금리의 빈 창은 정상, 두 지수의 다른 날 알림, 키가 없으면 키 이름만 담은 JSON과 2, 받는 사이의 `replace`를 잠금 안에서 알아챔, 짧은 마지막 지수 창 넓히기, 원주가·수정주가 기록의 종류 검사, 사본에서 합치기(2020년 파일을 그대로 둠, 기준이 다른 종목의 수정주가는 옮기지 않음, 빠진 지수 날만, 다시 돌려도 같음), 2020년부터의 자료를 그대로 둠, 창마다 이어 받기, 도는 때가 끝나면 멈추고 잇기, 종목의 원주가·수정주가 채우기와 빈 상장주식수, 겹친 날이 다르면 수정주가를 쓰지 않음, 폐지 목록 없음의 표시와 목록이 있을 때 지우기, 부분 목록이나 손으로 쓴 목록으로는 지우지 않음, 지워진 수정주가 다시 받기, 일봉 수집기가 앞쪽 자료를 보지 않음, 명령의 종료 코드, 사본에서 합치기(16.12): 바꿔치기 쓰기마다 끊어도 폐지 종목 없이 "다 있음"인 때가 없음(처음과 이미 "다 있음"인 폴더에 다시), 폐지 목록을 옮겨 그 뒤 `stocks`가 표시를 되돌리지 않음 |
| [test_daily_reading](../../../tests/unit/roboframework/storage/test_daily_reading.py) | 18.2~18.4절: 빠르게 한 읽기와 열로 읽기가 옛 읽기와 `repr`까지 같음(무작위 12벌), 그날까지 읽으면 뒤를 보지 않음, 틀린 줄은 같이 `StorageError`, 쓰는 중의 읽기, 해의 일부를 읽은 뒤 바뀐 파일 |
| [test_read_benchmark](../../../tests/unit/roboframework/storage/test_read_benchmark.py) | 18.1절: 비어 있지 않은 폴더를 거절하고 건드리지 않음, 작은 자료로 세 단계가 돌고 두 시작 단계의 수가 같음 |
| [test_flows](../../../tests/unit/roboframework/storage/test_flows.py) | 19.1~19.5절: 자료마다의 열, 행과 받은 것의 검사, 같은 값은 마지막으로 받은 시각만 늦춤, 바뀐 값은 앞 판을 남기고 그때 알던 값을 읽음, 한 번에 적은 것은 받은 시각 차례로 접음, 옛 소식은 적지 않음, 시계가 뒤로 가면 아무것도 쓰지 않음, 빈값과 0, 연도와 코드 앞 두 글자로 나눈 파일과 건드린 파일만 다시 씀, 거름과 열 고르기, 깨진 파일, 받은 기간과 모으기 시작한 날 |
| [test_etf_collector](../../../tests/unit/roboframework/collector/test_etf_collector.py) | 12.3절: 하루 한 번 모두 받기, 이어 받기, 이상한 응답과 서버 오류 하나, 형식 변경, 자정, 깨진 기록, 줄어든 목록 |
| [storage/test_dividends](../../../tests/unit/roboframework/storage/test_dividends.py) | 17.2~17.4, 17.6절: 쓰고 읽기, 같은 값은 받은 시각만 늦춤, 바뀐 값은 앞의 판을 남기고 `as_of`로 그때의 값, 금액 0은 180일이 지나 다시 받은 뒤에만 '없음'이고 그 전에는 다시 받을 목록, `as_of`로 읽은 상태가 나중의 받기로 바뀌지 않음(`settled_at`), 지금 처음 받은 옛 배당은 바로 '없음', 주식배당만·단주대금·금액 없이 현금배당률만 있는 줄은 정해진 배당, 사라진 열쇠의 판과 다시 나타남, 빈 답은 아무것도 바꾸지 않음, 다시 적어도 같음, 받은 것과 행의 검사, 깨진 파일, 진행의 쓰고 읽기, 휴장일 기준일의 배당락일, `roboframework.storage`가 다시 내보내지 않고 백테스트·실험·특성·모델을 가져와도 이 모듈이 올라오지 않음 |
| [collector/test_dividend_collector](../../../tests/unit/roboframework/collector/test_dividend_collector.py) | 17.5, 17.6, 17.8절: 원주가와 폐지 목록의 종목, 종목마다 한 번 채우기와 실패한 종목만 다시 묻기와 다시 돌려도 같음, 멈춰도 받은 것은 남고 이어 받기, 하루 갱신은 가까운 기준일과 다시 받을 종목만 묻고 채우기의 진행을 바꾸지 않음, 빈 답, 같은 열쇠가 다른 값으로 두 번 온 종목만 실패, 락 구분과 견주기(맞음, 어긋남, 설명 없는 락), 명령의 종료 코드와 JSON, 연결 쪽의 `zero_or_undecided`·`amount_missing`과 리츠·주식배당만·빈 종류·`2우선` 줄이 저장 뒤에도 같은 뜻 |
| [collector/test_flow_collector](../../../tests/unit/roboframework/collector/test_flow_collector.py) | 19.6~19.8절: 종목과 마지막 거래일, 창마다 한 번씩 받고 다시 돌리면 마지막 14일만 다시 물음, 늦게 오는 마지막 며칠의 줄을 다음 채우기와 하루 갱신이 받음(받은 기간은 마지막 날 − 14일까지), 폐지 종목에 마지막 거래일을 넘기고 그 뒤 줄이 없음, 시간 창 밖과 주말·휴장일의 수집 시각, 평일 06:30 뒤에는 부르지 않고 창이 끝나면 다음 실행이 이어 받음, 죽어도 적은 것은 남고 이어 받음, 한 종목의 실패가 나머지를 막지 않음, 날마다의 수집이 지난 14일을 다시 받고 바뀐 신용 값의 앞 값을 남기고 모으기 시작한 날을 한 번만 적음, 켜는 값이 없으면 부르지 않음, 실패와 `NOT_READY`가 많은 날은 모으기 시작한 날을 적지 않음, 자리마다 다른 시각의 판을 한 번에 읽음, 점검이 받은 기간 안의 빠진 날과 2020년 앞 원주가가 없는 종목을 냄, 어떤 실패도 밖으로 내지 않음, 연결의 줄을 바꾸는 것, 명령이 투자자별을 먼저 하고 종료 코드와 JSON |
| [storage/test_financials](../../../tests/unit/roboframework/storage/test_financials.py) | 20.2~20.6절: 같은 접수번호는 처음 받은 판을 두고 달랐으면 셈, 한 판 안의 똑같은 줄은 하나, 접수일의 다음 날부터 쓰는 판만 읽음과 모든 판, 접수일을 모르면 이틀 뒤, 정정 앞에는 XBRL의 처음 판이 마지막 판, 파일 없음과 거절의 까닭, 짧은 기간의 손익은 견줄 수 없다는 표시, 줄과 열쇠의 검사, 물은 회사와 없음(한 번 온 회사는 없음으로 되돌리지 않음), 보고서명의 머리말과 처음 판·정정판의 차례(`[기재정정]`, `[첨부정정]`, `[첨부추가]` 모두, 같은 날에도 앞말이 없는 판이 처음), `소액공모법인결산서류`는 뺌, 결산월로 보고서 정하기, 기업개황의 바뀐 값과 받은 시각 |
| [collector/test_financial_collector](../../../tests/unit/roboframework/collector/test_financial_collector.py) | 20.4, 20.7, 20.8절: 묻는 회사에 공시 목록의 폐지 회사를 더함, 사업연도·보고서마다 100곳씩 한 번 묻고 없음을 적고 다시 묻지 않음, 30일 뒤에는 굳지 않은 없음과 새로 끝난 기간만, 정정판의 처음 판을 XBRL로 받고 두 곳의 마지막 판, XBRL 거절의 까닭, 하루 한도에서 멈추고 그날은 부르지 않고 다음 날 이어 감, 호출 한도에서 멈추고 다음 실행이 이음과 명령의 종료 코드, 점검이 물은 것·판·처음 판이 없는 정정판·접수일을 모르는 판·`+` 개념·분기 합의 어긋남을 내고 파일을 바꾸지 않음, 날마다의 수집은 새 정기보고서의 회사만 묻고 어디까지 했는지 적음, 켜는 값의 처음은 끔, 2020년 앞은 정기공시만 채우고 받은 기록에 적지 않으며 채운 날에서 이어 감, 기업개황은 90일마다, `all`의 단계 차례, 날마다의 수집이 모르는 회사의 개황을 먼저 받아 옳은 보고서로 물음, 오래된 개황을 하루 몫만 새로 받음, 결산월이 바뀐 회사의 건너뛴 보고서를 한 번만 다시 물음(멈춘 뒤와 채우기에서도), 마지막 판이 첨부추가·첨부정정인 보고서의 셈, 개황이 늘 실패하는 회사가 날마다의 수집과 `all`을 막지 않음, 늘 실패하거나 없는 회사가 하루 몫을 차지하지 않음, 개황의 잇따른 실패, 개황이 없는 회사를 날마다의 수집이 다시 물음, 이미 아는 실패는 다시 알리지 않음, 거절된 묶음·접수번호·회사·공시 구간만 남기고 이어 가며 없음으로 적지 않고 다음 실행이 다시 물음, 되풀이하지 않음, 처음 거절된 셋에서 그날 멈춤, 늘 거절되는 묶음 셋이 있어도 뒤의 단계까지 돎, 아는 거절을 하루 20번까지만 다시 물음, 종료 코드 4, 늘 실패하는 접수번호(`TRANSIENT`, `UNKNOWN`, 둘이 함께)를 이틀 알리고 멈춘 뒤 지나가 `daily_through`가 나아감 |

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

## 12. ETF 구성과 테마 분류표

테마는 "그 테마의 ETF가 담은 종목"이다(사용자 결정 E469). 자료는 둘로 나눈다.

- **ETF 구성**: 날마다 받은 사실이다. 테마를 모른다. 사용자 데이터 폴더에 쌓는다.
- **테마 분류표**: 어떤 ETF가 어떤 테마인지 우리가 정한 판단이다. 날짜를 달아 저장소(repository)에 둔다.

둘을 나누면 분류를 바꿔도 쌓은 구성을 다시 받을 필요가 없다. 주가가 함께 움직이는 종목을 묶은 종목군과는 독립된 자료다(S30). 서로의 결과를 입력으로 쓰지 않는다.

정한 것은 다음과 같다.

- 국내 상장 ETF를 모두 날마다 받는다(E483).
- 날짜마다 구성 표 하나와 받은 기록 하나로 저장한다(E484).
- 은행, 증권, 건설 같은 업종은 테마로 넣고 그룹주는 뺀다(E483, E484). 많이 겹치는 테마도 합치지 않고 나눠 두며, 겹치는 정도를 계산해 함께 준다.
- 분류표는 저장소에 둔다. 우리가 쓴 이름과 정의, ETF 코드와 이름만 넣고 받은 구성은 넣지 않는다. 국내 ETF가 하나뿐이거나 목록이 안 오는 작은 테마도 둔다.
- 테마에 드는 정도는 "담은 ETF의 비율"과 "평균 비중"을 둘 다 준다.

### 12.1 공급원이 주는 것

2026-12-17에 국내 상장 ETF 1,201개를 모두 물어 확인했다. 조회는 [ETF 구성 종목](Connectors.md#6114-etf-구성-종목)이다.

| 사실 | 뜻 |
| --- | --- |
| 오류가 하나도 없었다. 레버리지, 채권, 선물 ETF도 응답이 온다 | 이름으로 거르지 않고 모두 묻는다 |
| 637개는 목록이 왔고 564개는 구성 종목 수만 오고 목록이 비었다 | 빈 목록은 "담은 종목이 없음"이 아니다 |
| 비중이 큰 30종목까지만 온다 | 목록에 없는 종목은 "담지 않음"일 수도, "31번째 아래"일 수도 있다 |
| 해외와 국내를 함께 담은 ETF는 국내 종목만 오고, 비중은 국내 종목끼리 100%로 맞춘 값이다 | 비중을 그대로 쓰면 안 된다([12.6](#126-비중을-쓸-수-있는-etf)) |
| 목록이 구성 종목 수와 같은 ETF는 없고, 가장 많이 온 것도 하나가 적다 | 하나는 현금으로 본다(추정) |
| 지금 값만 준다 | 지나간 날의 구성은 되살릴 수 없다 |

- 채권이나 레버리지처럼 테마가 될 리 없어 보이는 것도 받는다. 이름으로 거르는 규칙이 틀리면 그 ETF의 과거가 조용히 사라진다.
- 하루 1,201번 부른다. 호출 간격 0.06초만 더하면 약 72초이고, 응답을 기다리는 시간이 더 든다.

### 12.2 저장

[roboframework.storage.etf_components](../../../src/roboframework/storage/etf_components.py)에 있다.

| 파일 | 경로(데이터 폴더 기준) |
| --- | --- |
| 구성 종목 | `marketdata/etf_component/<시장>/<연도>/<YYYY-MM-DD>.parquet` |
| 받은 기록 | `marketdata/etf_component_log/<시장>/<연도>/<YYYY-MM-DD>.json` |

구성 종목은 담은 종목 하나가 한 줄이고, `etf` 순서, 그 안에서는 받은 순서다. 압축은 zstd다.

| 열 | Parquet 타입 | 뜻 |
| --- | --- | --- |
| `etf` | string | ETF 종목 코드 |
| `symbol` | string | 담은 종목의 코드. 공급원이 준 그대로다 |
| `name` | string | 그때의 종목 이름. 코드가 바뀌거나 없어져도 알아보기 위해서다 |
| `weight` | decimal(9, 6) | 공급원이 준 비중(0~1). 자릿수를 넘으면 반올림하지 않고 거부한다 |

받은 기록은 그날 받을 ETF의 코드와 이름(`etfs`)과, 물어본 ETF마다의 결과(`records`)다.

```json
{
  "version": 1,
  "etfs": {"069500": "KODEX 200", "091160": "KODEX 반도체", "381180": "TIGER 미국필라델피아반도체나스닥"},
  "records": {
    "069500": {"status": "failed", "received_at": "2026-12-17T11:50:04+00:00", "component_count": null, "listed_count": null, "error": "TRANSIENT"},
    "091160": {"status": "received", "received_at": "2026-12-17T11:50:02+00:00", "component_count": 22, "listed_count": 21, "error": null},
    "381180": {"status": "withheld", "received_at": "2026-12-17T11:50:03+00:00", "component_count": 31, "listed_count": 0, "error": null}
  }
}
```

[EtfStatus](../../../src/roboframework/storage/etf_components.py#EtfStatus)는 다음과 같다.

| 상태 | 뜻 | 테마 계산에서 |
| --- | --- | --- |
| `received` | 목록이 왔다 | 쓴다 |
| `withheld` | 목록이 비었다 | 구성을 모르는 ETF로 보고 세지 않는다 |
| `failed` | 그날 받지 못했다 | 앞서 받은 값 가운데 가장 최근 것을 쓴다 |
| 기록 없음 | 아직 묻지 않았다 | `failed`와 같다 |

- **날짜와 시각**: 날짜는 그 ETF를 다 받은 순간의 한국 날짜이고 `received_at`은 그 순간이다. 어떤 시각의 판단에는 `received_at`이 그 시각보다 늦지 않은 것만 쓴다. 지금 구성으로 과거를 채우지 않는다.
- `etfs`가 있어야 중간에 멈춘 날과 다 받은 날을 파일만 보고 가린다. 다른 ETF를 담은 ETF를 알아보는 데도 쓴다.
- 구성 종목을 먼저 쓰고 기록을 나중에 쓴다. 사이에 멈춰 기록 없이 남은 줄은 읽지 않고 다음 쓰기가 버린다.
- 크기: 2026-12-17의 구성으로 구성 표가 약 61KB, 기록이 약 243KB다. 1년(250일)에 약 76MB다.
- 받은 JSON 원본은 두지 않는다. 쓰는 항목이 위의 것뿐이고 형식이 정해진 API 응답이기 때문이다.

타입과 저장소는 다음과 같다.

- [EtfHolding](../../../src/roboframework/storage/etf_components.py#EtfHolding): `symbol`, `name`, `weight`. 비중이 0~1을 벗어나거나 소수 여섯째 자리를 넘으면 `ValueError`다.
- [EtfSnapshot](../../../src/roboframework/storage/etf_components.py#EtfSnapshot): `received_at`, `component_count`, `holdings`, `error`. `status`는 `error`가 있으면 `failed`, 목록이 비었으면 `withheld`, 아니면 `received`다. 실패에는 구성이 없고, 한 종목이 두 번 있으면 `ValueError`다.
- [EtfComponentStore](../../../src/roboframework/storage/etf_components.py#EtfComponentStore)`(data_dir)`
  - `start_day(market, day, etfs)`: 그날 받을 ETF를 적는다. 비었거나 이미 적은 날이면 `ValueError`다.
  - `read_etfs(market, day)`: 그날 받을 ETF의 코드와 이름. 시작하지 않은 날이면 `None`이다.
  - `add(market, day, snapshots)`: 받은 결과를 더한다. 그날 `received`나 `withheld`인 ETF, 목록에 없는 ETF, 다른 날 받은 것이면 `ValueError`다. 바꿀 수 있는 것은 `failed`뿐이다.
  - `pending(market, day)`: 아직 못 받은 ETF. 다 받았으면 비었고 시작하지 않았으면 `None`이다.
  - `read_day(market, day)`: 물어본 ETF의 구성. 기록의 `listed_count`와 줄 수가 다르면 `StorageError`다.
  - `stored_days(market, start, end)`: 받기 시작한 날. 경로의 모양이 다른 파일은 건너뛴다.

### 12.3 수집

[roboframework.collector.etf_components](../../../src/roboframework/collector/etf_components.py)에 있다. 되살릴 수 없으므로 테마·업종 파일 다음, 일봉과 분봉보다 먼저 부르는 편이 좋다.

- [EtfComponentSource](../../../src/roboframework/collector/etf_components.py#EtfComponentSource): `list_instruments(market)`와 `get_etf_components(instrument)`가 있는 공급원. `KisMarketDataSource`가 맞는다.
- [EtfComponentCollector](../../../src/roboframework/collector/etf_components.py#EtfComponentCollector)`(*, source, data_dir, clock=None, sleep=None, on_stop=None, flush_every=100)`의 `collect()`가 오늘 것을 받는다.
- [EtfCollection](../../../src/roboframework/collector/etf_components.py#EtfCollection): `day`, 이번에 물은 ETF의 `received`, `withheld`, `failed`, 그리고 그날 아직 못 받은 `remaining`.

차례는 다음과 같다.

1. 오늘 처음이면 종목 목록을 새로 받아 ETF를 모두 적는다. 새로 상장된 ETF는 그날부터 들어온다. 목록에 ETF가 하나도 없으면 다 받은 날로 보지 않고 `MALFORMED`로 멈춘다.
2. 못 받은 ETF만 묻는다. 다 받은 날은 공급원을 부르지 않는다. 전에 실패한 ETF는 [8.6](#86-실패한-것의-차례)대로 뒤에 묻는다.
3. `flush_every`개마다 저장한다. 멈추면 그때까지 받은 것은 남고, 같은 날 다시 부르면 나머지만 받는다.
4. 자정을 넘겨 받은 것은 버리고 끝낸다. 앞 날의 `remaining`은 빠진 채로 남고, 새 날의 실행이 목록부터 다시 받는다.
5. 14일 안의 가장 최근 날보다 목록이 비거나 절반 아래로 준 ETF를 경고 로그로 알린다. 공급원이 주는 범위가 바뀐 것을 알아채기 위해서다. 받은 뒤에 하고, 실패해도 받은 결과를 바꾸지 않는다.

실패는 [8절](#8-실패-처리)을 따르고 수집 단계의 이름은 `etf_component`다. 지나간 날을 되살릴 수 없으므로 ETF 하나가 나머지를 막지 않게 다음을 더한다.

- 구성의 형식이 틀리거나(`MALFORMED`) 저장할 수 없는 값이면 그 ETF만의 실패(`INSTRUMENT`, 코드는 `MALFORMED`나 예외 이름)로 바꿔 `failed`로 적고 넘어간다. 공급원의 형식이 정말 바뀌었으면 잇따라 세 번 나서 멈춘다.
- ETF 하나가 다시 시도해도 안 되는 `TRANSIENT`나 `UNKNOWN`으로 멈추면 `failed`로 적고 나머지를 받은 뒤 `CollectionStopped`를 낸다. 그런 ETF가 둘째로 나오면 공급원 전체의 문제로 보고 바로 멈춘다.
- 멈춤 기록이나 실패 기록이 깨졌어도 오늘 것을 모두 받은 뒤 `CollectionStopped`를 낸다. 실패 기록은 차례를 정하는 데만 쓰므로, 비우고 원래 차례로 묻는다. 비웠으므로 다음 실행은 막히지 않는다.

### 12.4 분류표

[roboframework.storage.theme_taxonomy](../../../src/roboframework/storage/theme_taxonomy.py)가 같은 패키지의 `theme_data/`에 있는 CSV 세 개를 읽는다. 사람이 읽고 고칠 수 있는 UTF-8 파일이고, 패키지를 설치하면 함께 들어간다.

**테마 표** `themes.csv`([Theme](../../../src/roboframework/storage/theme_taxonomy.py#Theme))

| 열 | 뜻 | 예 |
| --- | --- | --- |
| `theme_id` | 바뀌지 않는 영문 이름. 다른 테마에 다시 쓰지 않는다 | `nuclear` |
| `parent_id` | 큰 테마의 `theme_id`. 큰 테마면 비운다 | `energy` |
| `name_ko`, `name_en` | 한국어와 영어 이름 | 원자력·SMR, Nuclear & SMR |
| `definition` | 무엇이 드는지, 헷갈리면 무엇이 안 드는지 | 원자력 발전소와 소형 원자로의 설계, 기자재, 건설, 운영과 연료. |
| `valid_from`, `valid_to` | 쓰기 시작한 날과 끝난 날. 끝난 날부터는 쓰지 않는다. 쓰는 중이면 비운다 | `2026-12-18`, 빈 값 |

**잇는 표** `theme_links.csv`([ThemeLink](../../../src/roboframework/storage/theme_taxonomy.py#ThemeLink))

| 열 | 뜻 | 예 |
| --- | --- | --- |
| `source` | [ThemeSource](../../../src/roboframework/storage/theme_taxonomy.py#ThemeSource): `krx_etf`(국내 ETF), `us_fund`(SEC 공시의 펀드), `kis_theme`(한국투자증권 테마 파일) | `krx_etf` |
| `source_id` | 그 공급원의 코드. 미국은 다시 쓰일 수 있는 티커가 아니라 SEC의 펀드 시리즈 번호 | `434730` |
| `source_name` | 이을 때의 이름. 사람이 알아보는 데만 쓴다 | HANARO 원자력iSelect |
| `region` | [ThemeRegion](../../../src/roboframework/storage/theme_taxonomy.py#ThemeRegion): `domestic`(국내 종목만), `overseas`(해외 종목이 있음), `unknown`(알 수 없음). [12.6](#126-비중을-쓸-수-있는-etf)에 쓴다 | `domestic` |
| `theme_id` | 작은 테마 | `nuclear` |
| `valid_from`, `valid_to` | 위와 같다 | `2026-12-18`, 빈 값 |

**빼는 표** `theme_exclusions.csv`([ThemeExclusion](../../../src/roboframework/storage/theme_taxonomy.py#ThemeExclusion)): `source`, `source_id`, `source_name`, `reason`(빼는 까닭), `valid_from`, `valid_to`. 보고 나서 뺀 것과 새로 상장되어 아직 보지 않은 것을 가리려고 둔다.

- [load_theme_taxonomy](../../../src/roboframework/storage/theme_taxonomy.py#load_theme_taxonomy)`(folder=None) -> ThemeTaxonomy`: 폴더를 주지 않으면 패키지의 분류표다. 읽을 수 없거나 앞뒤가 맞지 않으면 `StorageError`다.
- [ThemeTaxonomy](../../../src/roboframework/storage/theme_taxonomy.py#ThemeTaxonomy)`(*, themes, links, exclusions=())`
  - `themes_on(day)`와 `links_on(day, source)`: 그날 유효한 줄.
  - `undecided(source_ids, day, source)`: 그날 잇지도 빼지도 않은 것. 새 ETF를 분류할 때 쓴다.
- 작은 테마는 큰 테마 하나에만 든다. ETF 하나는 같은 때에 작은 테마 하나에만 잇고, 큰 테마에 바로 잇지 않는다. 큰 테마의 종목은 그 작은 테마들의 ETF를 모두 모아 계산한다.
- 같은 것의 기간이 겹치거나, 가리키는 테마가 그 기간에 없거나, `valid_to`가 `valid_from`보다 늦지 않으면 오류다.
- **지난 줄은 고치지 않는다.** 이름, 정의, 잇는 곳을 바꾸려면 옛 줄에 `valid_to`를 적고 새 줄을 더한다. 지난 줄이 바뀌었는지는 파일만 보고는 알 수 없으므로 git 이력으로 본다.
- `valid_from`은 사실이 시작된 날이 아니라 **우리가 그렇게 정한 다음 날**이다. 정한 날 이른 시각의 판단이 그것을 미리 아는 일을 막는다.

### 12.5 첫 분류표

2026-12-18부터 유효하다. 국내 ETF 1,201개를 이름으로 나눈 뒤 2026-12-17의 실제 구성과 견줘 고쳤다. 335개를 잇고 866개를 뺐다. 큰 테마 10개, 작은 테마 50개다. 정의 문장은 `themes.csv`에 있다.

괄호는 그날 목록이 온 ETF 수 / 이은 ETF 수다.

| 큰 테마 | 온 수/이은 수 | 작은 테마 |
| --- | --- | --- |
| 반도체 | 38/63 | 반도체 전반(21/43), 반도체 소재·부품·장비(7/8), 메모리·HBM(6/8), 기판·MLCC(4/4) |
| AI·디지털 | 28/62 | AI 전반(9/26), 소프트웨어·플랫폼(8/15), 데이터센터·AI 인프라(3/6), 통신장비·광통신(2/5), 메타버스(4/4), 사이버보안(1/1), 양자컴퓨팅(1/5) |
| 전력·에너지 | 23/40 | 전력설비(7/11), 원자력·SMR(6/11), 신재생에너지·ESS(7/11), 수소(3/3), 원유·천연가스 기업(0/4) |
| 2차전지·미래차 | 24/34 | 2차전지 전반(5/7), 2차전지 소재·재활용(5/5), 전고체 배터리(2/2), 전기차·자율주행(8/16), 자동차·부품(4/4) |
| 로봇 | 12/19 | 로봇 전반(4/5), 휴머노이드·피지컬 AI(8/14) |
| 방산·우주·조선 | 16/29 | 방산(6/10), 우주항공(4/13), 조선(6/6) |
| 바이오·헬스케어 | 21/35 | 바이오·헬스케어 전반(13/21), 신약·기술이전(4/6), 비만치료제(1/4), 바이오시밀러·위탁생산(1/1), 의료기기·의료 AI(2/3) |
| 소비·문화 | 20/23 | 화장품(3/3), 식품(1/1), 엔터·콘텐츠(8/8), 게임(5/6), 여행·레저(1/1), 온라인 쇼핑(1/1), 중국 소비 수혜(1/1), 명품(0/2) |
| 금융 | 14/17 | 은행·금융지주(9/10), 증권(4/5), 보험(1/1), 핀테크(0/1) |
| 산업·소재 | 9/13 | 건설(2/2), 철강(2/2), 에너지화학(2/2), 운송(1/1), 기계장비(2/2), 농업(0/1), 희토류·자원·금광(0/3) |

- 작은 테마 5개(원유·천연가스 기업, 명품, 핀테크, 농업, 희토류·자원·금광)는 목록이 온 ETF가 없어, 미국 공시를 잇기 전에는 종목이 없다.
- 목록이 온 205개 가운데 비중을 쓸 수 있는 것은 158개다. 위의 5개와 사이버보안, 양자컴퓨팅, 비만치료제는 비중을 쓸 수 있는 ETF가 없다.
- 해외 종목을 함께 담은 ETF의 목록에는 테마와 먼 국내 종목만 남을 수 있다. 예를 들어 양자컴퓨팅에는 SK하이닉스와 삼성전자가 나온다. ETF 수가 적고 비중을 쓸 수 없는 테마의 종목은 그대로 믿지 않는다.

업종 지수를 따르는 ETF는 한 가지 사업이면 그 테마에 넣었다(E483). 괄호는 같은 테마의 다른 ETF와 견준 평균 비중의 코사인 유사도다.

| ETF | 넣은 곳 | 까닭 |
| --- | --- | --- |
| TIGER 200 건설 | 건설 | KODEX 건설과 같은 회사를 담았다(0.80) |
| TIGER 200 중공업 | 기계장비 | KODEX 기계장비처럼 발전, 전력, 조선 설비를 함께 담았다(0.83) |
| TIGER 200 헬스케어 | 바이오·헬스케어 전반 | 제약과 바이오의 큰 회사를 담았다(0.77) |
| TIGER 200 철강소재 | 철강 | 고려아연, POSCO홀딩스, 현대제철이 절반이다(0.67). 가장 큰 포스코퓨처엠은 배터리 소재라 조금 다르다 |
| TIGER 200 에너지화학 | 에너지화학 | SK, LG화학, SK이노베이션, HD현대, S-Oil이 크다(0.60). 한국전력도 10% 있다 |
| TIGER 200 금융, RISE 200금융 | 은행·금융지주 | 은행과 금융지주가 가장 크고 보험과 증권이 작게 섞였다(0.88). 정의가 여러 금융업을 함께 담은 것도 넣는다 |

이름과 실제 구성을 함께 보고 다시 이은 것이다. 구성이 다른 테마와 닮았다는 것만으로는 옮기지 않았다.

| ETF | 옮긴 곳 | 까닭 |
| --- | --- | --- |
| KoAct 수소전력ESS인프라액티브 | 신재생에너지·ESS | 배터리와 ESS 부품 회사가 위에 있고, 이름에도 ESS가 있다 |
| KoAct 광통신&위성네트워크액티브, HANARO Fn5G산업 | 통신장비·광통신(새 테마) | 통신사, 통신장비, 광부품 회사를 담았다. 데이터센터와 다르다. 이름에 광통신이 있는 해외 ETF 3개도 옮겼다 |
| KIWOOM 의료AI | 바이오·헬스케어 전반 | 셀트리온, 삼성바이오로직스가 가장 크고 의료 AI 회사는 작다 |
| KODEX 현대차로보틱스밸류체인TOP3플러스 | 자동차·부품 | 현대모비스, 기아, 현대차가 80%를 넘는다 |
| MIDAS 바이오헬스케어액티브, UNICORN K바이오액티브 | 신약·기술이전 | 신약 개발 회사를 주로 담았다 |
| TIGER AI반도체핵심공정 | 기판·MLCC | 삼성전기, LG이노텍, 이수페타시스, 대덕전자가 60%를 넘는다 |
| ACE 2차전지&친환경차액티브 | 전기차·자율주행 | 배터리 회사와 완성차, 자동차 부품 회사를 고르게 담았다 |

의심했지만 그대로 둔 것이다.

| ETF | 둔 곳 | 까닭 |
| --- | --- | --- |
| TIGER 코리아휴머노이드로봇산업 | 휴머노이드·피지컬 AI | 이름이 뚜렷하고 담은 것도 로봇 회사다. 로봇 전반과 닮은 것은 두 테마가 겹치기 때문이다 |
| KODEX K콘텐츠 | 엔터·콘텐츠 | 하이브, 제일기획, JYP Ent.가 들어 있다. 메타버스 ETF가 같은 콘텐츠 회사를 담아 닮았다 |
| RISE 네트워크인프라 | 데이터센터·AI 인프라 | 기판, 메모리, 통신장비를 함께 담아 한쪽으로 옮길 근거가 없다 |
| TIGER 여행레저 | 여행·레저 | 대한항공이 있어 운송과 닮았지만 강원랜드, 호텔신라, 파라다이스가 함께 있다 |
| TIGER 인터넷TOP10 | 소프트웨어·플랫폼 | 카카오, NAVER, 안랩이 52%로 절반을 넘고 이름도 맞는다. 통신장비·광통신 회사(서진시스템, 대한광통신, 케이엠더블유, 쏠리드, 인텔리안테크, 삼지전자)가 46%라 이 테마의 평균에 통신장비가 조금 섞인다. 그쪽이 절반을 넘으면 새 줄로 옮긴다 |

뺀 까닭은 다음과 같다. 뺀 ETF도 구성은 받아 두므로 나중에 넣을 수 있다.

| 까닭 | ETF 수 | 빼는 이유 |
| --- | --- | --- |
| 해외 시장 지수와 해외 전략 | 174 | 테마가 아니다 |
| 채권, 금리, 현금성 | 172 | 주식이 아니다 |
| 레버리지, 인버스 | 104 | 같은 테마를 겹쳐 세거나 선물을 담는다 |
| 시장 지수, 시가총액, 폭넓은 액티브 | 92 | 테마가 아니라 시장 전체다 |
| 채권 혼합, 자산배분 | 87 | 주식 비중이 낮고 테마가 흐려진다 |
| 배당, 주주환원, 가치, ESG, 밸류업 등 전략 | 80 | 사업이 아니라 고르는 방법이다 |
| 커버드콜, 버퍼 등 옵션 전략 | 62 | 원래 테마 ETF와 겹친다 |
| 원자재, 통화, 배출권 | 26 | 주식이 아니다 |
| 여러 테마를 섞은 것 | 22 | 어느 테마인지 가릴 수 없다. RISE K엔터&여행레저도 이름과 구성이 모두 두 테마라 여기에 넣었다 |
| 여러 사업이 섞인 업종 | 11 | IT(4개), 경기소비재(2개), 필수소비재와 생활소비재, 산업재, 커뮤니케이션서비스, 경기방어다. 예를 들어 산업재는 배터리, 방산, 항공, 해운을, 커뮤니케이션서비스는 통신사, 인터넷, 게임, 엔터를 함께 담는다. IT는 반도체 전반과 닮았지만(0.6~0.9) 삼성에스디에스 같은 IT 서비스와 전자부품이 함께 있다 |
| 그룹주 | 17 | 사업이 아니라 소유 관계다 |
| 리츠, 부동산 | 14 | 우리는 주식만 고른다 |
| AI로 종목을 고르는 상품 | 2 | TIGER AI코리아그로스액티브와 FOCUS AI코리아액티브. 인공지능 회사가 아니라 시장 전체를 담았다 |
| 구성이 이름과 다름 | 3 | 에셋플러스 코리아플랫폼액티브, HANARO Fn골프테마, HANARO 농업융복합산업. 기준은 아래에 있다 |

- **구성이 이름과 다르다고 보는 기준**: 가장 큰 두 종목의 주된 사업이 모두 테마의 정의 밖이고, 정의에 맞는 회사의 비중 합이 절반에 못 미치고, 옮길 다른 테마도 없을 때다. 목록이 온 국내 ETF 가운데 같은 테마의 다른 ETF와 덜 닮았거나(0.6 미만) 견줄 ETF가 없는 것을 사람이 보고 정했다.
  - 에셋플러스 코리아플랫폼액티브: 코스맥스와 셀트리온이 가장 크다. 플랫폼 회사는 NAVER 등 일부다.
  - HANARO Fn골프테마: DB하이텍과 두산에너빌리티가 가장 크다. 강원랜드, 하나투어 같은 여행·레저 회사는 절반에 못 미친다.
  - HANARO 농업융복합산업: LG화학과 KT&G가 41%다. 정의에 맞는 하림지주, 이지홀딩스, CJ제일제당, 오뚜기는 20%쯤이고, 동원산업과 CJ까지 넓게 세도 48%다. 골프테마와 같은 기준으로 뺐다.
- 한 ETF가 여럿에 해당하면 레버리지·인버스, 채권, 혼합, 옵션, 원자재, 리츠의 차례로 먼저 맞는 까닭에 넣었다.
- 배당이 이름에 있어도 한 업종만 담으면 그 업종에 넣었다(예: 은행고배당플러스).

### 12.6 비중을 쓸 수 있는 ETF

[has_usable_weights](../../../src/roboframework/storage/theme_membership.py#has_usable_weights)`(snapshot, region) -> bool`이 받은 비중이 ETF 전체에서의 비중인지 가린다. 아니면 비중은 쓰지 않고 담았는지만 쓴다. 위에서부터 먼저 맞는 줄을 따른다.

| 받은 모양 | 비중 | 예 |
| --- | --- | --- |
| 받은 개수가 구성 종목 수와 같거나 하나 적다 | 쓴다. 하나는 현금이다 | KODEX 반도체: 22개 중 21개 |
| 둘 이상 빠졌는데 합이 1이다 | 쓰지 않는다. 국내 종목끼리 다시 맞춘 값이다 | ACE 구글밸류체인액티브: 31개 중 1개, 합 100% |
| 둘 이상 빠졌고 합이 1보다 작으며 `region`이 `domestic`이다 | 쓴다. 30개에서 잘렸을 뿐이다 | KODEX 200: 201개 중 30개, 합 82% |
| 둘 이상 빠졌고 합이 1보다 작으며 `region`이 `overseas`나 `unknown`이다 | 쓰지 않는다 | KoAct 수소전력ESS인프라액티브: 60개 중 30개, 합 96% |

- 마지막 두 줄은 값만으로 가를 수 없다. 해외와 국내를 섞은 ETF인데 국내 종목이 30개를 넘으면, 다시 맞춘 값도 30개에서 잘려 합이 1보다 작다. 그래서 분류표의 `region`으로 가른다.
- `region`은 이름과 구성을 보고 사람이 정한다. 알 수 없는 6개는 `unknown`이다.
  - 이름에 나라가 없고 30개에서 잘린 것: KoAct AI인프라액티브, KoAct 광통신&위성네트워크액티브, KoAct 수소전력ESS인프라액티브, TIGER 퓨처모빌리티액티브.
  - 30개보다 적게 왔는데 셋이 빠진 것: KODEX 현대차로보틱스밸류체인TOP3플러스(11개 중 8개), TIGER 현대차LG전자고정피지컬AI밸류체인(16개 중 13개). 해외 종목이 섞였을 수 있다.
- 공급원의 비중은 %로 소수 둘째 자리까지라 한 종목의 반올림 오차가 0.00005까지다. 합이 1에서 `0.00005 × 받은 개수`를 뺀 값 이상이면 1로 본다.

### 12.7 종목이 테마에 드는 정도

[roboframework.storage.theme_membership](../../../src/roboframework/storage/theme_membership.py)에 있다. 저장하지 않고 쓸 때 계산한다. 그래야 방법을 바꿔 견줄 수 있다.

[theme_snapshot](../../../src/roboframework/storage/theme_membership.py#theme_snapshot)`(store, taxonomy, moment, *, market=KR, taxonomy_day=None, max_age_days=14) -> ThemeSnapshot`

- **분류**: `moment`의 한국 날짜에 유효한 줄만 쓴다. 그날 유효한 줄이 없으면 테마가 없다.
- **구성**: 이은 ETF마다 `received_at`이 `moment`보다 늦지 않은 것 가운데 가장 최근의 `received`나 `withheld`를 쓴다. `max_age_days`일 전까지만 거슬러 본다. 가장 최근이 `withheld`면 앞의 목록을 되살려 쓰지 않는다.
- **과거에 지금의 분류를 쓰기**: `taxonomy_day`를 따로 줄 때만 된다. 그날이 `moment`의 날짜보다 늦으면 결과의 `is_hindsight`가 참이다. 지금 살아남아 유행하는 테마를 미리 아는 것이므로 성과를 재는 데 쓰면 안 된다.

결과는 [ThemeSnapshot](../../../src/roboframework/storage/theme_membership.py#ThemeSnapshot)(`moment`, `taxonomy_day`, `is_hindsight`, `themes`)이고, 작은 테마와 큰 테마마다 [ThemeMembership](../../../src/roboframework/storage/theme_membership.py#ThemeMembership)이 있다.

| 값 | 뜻 |
| --- | --- |
| `etf_count` | 목록을 아는 ETF 수. 담은 ETF의 비율의 분모다 |
| `weighted_etf_count` | 그 가운데 비중을 쓸 수 있는 ETF 수. 평균 비중의 분모다 |
| `oldest_received_at` | 쓴 구성 가운데 가장 오래된 것을 받은 시각. ETF가 없으면 `None`이다 |
| `members` | 종목 코드별 [ThemeMember](../../../src/roboframework/storage/theme_membership.py#ThemeMember). 비율, 비중이 큰 순서다 |

| `ThemeMember`의 값 | 뜻 | 좋은 점 | 나쁜 점 |
| --- | --- | --- | --- |
| `holder_ratio` | 그 테마의 ETF 가운데 이 종목을 담은 비율 | 여러 운용사가 함께 그 테마로 본다는 뜻이다. 큰 회사에 쏠리지 않는다 | ETF가 하나뿐인 테마는 모두 1이 된다 |
| `average_weight` | 비중을 쓸 수 있는 ETF의 평균 비중. 담지 않은 ETF는 0이다. 그런 ETF가 없으면 `None`이다 | ETF가 하나여도 차이가 난다 | 시가총액이 큰 종목이 늘 높다 |

- 둘을 곱하거나 더해 점수 하나로 만들지 않는다. 섞는 비율을 정할 근거가 없다. 어느 쪽이 맞는지는 모델과 실험이 가린다.
- 담은 것이 다른 국내 ETF이면 종목으로 세지 않는다.
- 30종목을 넘는 ETF가 있는 테마는 작은 종목의 값이 실제보다 낮다.

### 12.8 테마끼리 겹치는 정도

`ThemeSnapshot.overlap(first, second)`는 두 테마의 평균 비중을 벡터로 본 코사인 유사도다. 0이면 함께 담은 종목이 없고 1이면 비중의 모양이 같다. 한쪽이라도 비중을 쓸 수 있는 ETF가 없으면 모르는 것이므로 `None`이다. `overlaps(theme_ids)`는 준 테마의 모든 쌍을 큰 것부터 돌려주고 모르는 쌍은 뺀다.

첫 분류표와 2026-12-17의 구성으로 0.7 이상인 쌍이다.

| 두 테마 | 겹치는 정도 |
| --- | --- |
| 반도체 전반, 메모리·HBM | 0.87 |
| 반도체 전반, 데이터센터·AI 인프라 | 0.84 |
| AI 전반, 데이터센터·AI 인프라 | 0.78 |
| 2차전지 전반, 전고체 배터리 | 0.78 |
| 로봇 전반, 휴머노이드·피지컬 AI | 0.78 |
| 바이오·헬스케어 전반, 바이오시밀러·위탁생산 | 0.78 |
| 전기차·자율주행, 자동차·부품 | 0.77 |
| 반도체 전반, AI 전반 | 0.74 |

- 초안에서는 반도체 전반과 AI 전반이 0.89였다. 인공지능으로 종목을 고르는 시장 전체 상품 둘을 AI 전반에서 뺀 뒤 낮아졌다.
- 구성은 날마다 바뀌므로 이 표는 예다. 쓸 때는 그날의 값을 계산한다. 겹치는 테마의 통계량을 서로 다른 근거 둘로 세지 않도록 쓰는 쪽이 이 값을 함께 본다.

## 13. 실시간 호가·체결·지수

고도화(M10)에 쓸 호가를 지금부터 쌓으려고(사용자 결정 E862), 한국투자증권 실시간 웹소켓([외부 연결 설계 6.4](Connectors.md#64-한국투자증권-실시간-시세))으로 장중에 받은 호가·체결·지수를 하루 파일로 쌓는다. 연결은 [KisRealtimeClient](../../../src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient)를 부르기만 하고, 받은 값을 이 절의 타입으로 바꿔 저장한다(1절, 저장소는 공급원을 모른다). 언제 돌릴지(평일, 장 시작 전)는 수집 서비스가 정한다.

### 13.1 폴더와 파일

| 파일 | 경로(데이터 폴더 기준) |
| --- | --- |
| 장중 조각 | `marketdata/realtime/<시장>/<연도>/<YYYY-MM-DD>/parts/<종류>-<번호 6자리>.parquet` |
| 하루 파일 | `marketdata/realtime/<시장>/<연도>/<YYYY-MM-DD>/<종류>.parquet` |
| 그날 기록 | `marketdata/realtime_log/<시장>/<연도>/<YYYY-MM-DD>.json` |

- `<종류>`는 `order_book`(호가), `trade`(체결), `index`(지수)다. 하루 파일 하나에 그날 모든 종목이 들어 있고 종목은 `symbol` 열로 가른다. 종목마다 파일을 나누면 하루 수십 개의 작은 파일이 생기고, 읽는 쪽은 열 필터로 종목을 고를 수 있기 때문이다.
- 장중에는 일정 간격(기본 60초)마다 그동안 받은 것을 **새 조각 파일 하나**로 쓴다([write_atomically](#3-파일)). 이미 쓴 파일을 고치지 않으므로, 도중에 꺼져도 깨진 파일이 없고 잃는 것은 마지막 간격의 메모리 속 값뿐이다. 번호는 그날 그 종류의 조각 가운데 가장 큰 번호 + 1이다.
- 장 뒤에 조각을 하루 파일로 합친다(13.3의 `merge_day`). 합친 뒤 조각을 지운다.
- 행은 받은 차례다(`part`, `row` 순서). 정렬하려면 하루치를 모두 메모리에 올려야 해서, 조각을 차례로 이어 쓰기만 한다.

### 13.2 열

모든 종류에 `at`(timestamp(us, UTC), 공급원이 준 시각. 초 단위), `received_at`(timestamp(us, UTC), 수집기가 받은 시각), `part`(int32, 조각 번호), `row`(int32, 조각 안의 차례)가 있다. 가격·지수·대비는 decimal(18, 4), 수량·거래량·금액은 int64다. 모두 빈 값이 없다.

| 종류 | 열 |
| --- | --- |
| `order_book` | `symbol`, `at`, `received_at`, `hour_class`(string), `ask_price_1`~`ask_price_10`, `ask_quantity_1`~`ask_quantity_10`, `bid_price_1`~`bid_price_10`, `bid_quantity_1`~`bid_quantity_10`, `total_ask_quantity`, `total_bid_quantity`, `part`, `row` |
| `trade` | `symbol`, `at`, `received_at`, `price`, `change`, `volume`, `cumulative_volume`, `best_ask`, `best_bid`, `side`(string), `part`, `row` |
| `index` | `index`(string, `KOSPI`·`KOSPI200`), `at`, `received_at`, `value`, `change`, `cumulative_volume`, `cumulative_amount`, `part`, `row` |

- 받은 그대로 둔다. 호가가 없는 단계의 가격 0도 그대로다. 값이 열의 타입에 맞지 않으면(소수인 수량, 넘치는 값) 쓰기 전에 [RealtimeValueError](../../../src/roboframework/storage/realtime.py#RealtimeValueError)(`ValueError`의 하위 예외)다.

### 13.3 저장소

[RealtimeStore](../../../src/roboframework/storage/realtime.py#RealtimeStore)`(data_dir)`. 받는 값은 [BookSnapshot](../../../src/roboframework/storage/realtime.py#BookSnapshot), [TradeTick](../../../src/roboframework/storage/realtime.py#TradeTick), [IndexValue](../../../src/roboframework/storage/realtime.py#IndexValue)다. 필드는 13.2의 열에서 `part`, `row`를 뺀 것이고 호가는 `asks`, `bids`가 `(가격, 수량)` 10개의 튜플이다. 시각은 시간대가 있어야 한다.

- `append(market, day, items: Sequence[BookSnapshot | TradeTick | IndexValue]) -> int`: 종류마다 조각 하나를 쓰고 쓴 행 수를 돌려준다. 비었으면 아무것도 쓰지 않는다. 시각(`at`)의 서울 날짜가 `day`와 다른 값이 있으면 `RealtimeValueError`다.
- `merge_day(market, day) -> None`: 종류마다 하루 파일과 조각을 이어 하루 파일을 다시 쓰고(바꿔치기) 조각을 지운다. 하루 파일에 이미 든 조각 번호(`part` 열)의 조각은 다시 넣지 않는다. 그래서 하루 파일을 쓴 뒤 조각을 지우기 전에 멈춰도, 다시 부르면 같은 결과다. 합친 뒤에 다시 `append`하면 이어지는 번호의 조각이 생기고 다음 `merge_day`가 덧붙인다.
- `read_order_books`, `read_trades`, `read_index_values`(`market, day, keys: Iterable[str] | None = None`): 하루 파일과 아직 합치지 않은 조각을 함께 받은 차례로 돌려준다. `keys`는 종목 코드(지수는 지수 이름)다. 없으면 빈 튜플이다. 파일이 깨졌거나 열이 다르면 `StorageError`다.
- `days(market) -> tuple[date, ...]`: 무엇이든 저장된 날.

[RealtimeDayLog](../../../src/roboframework/storage/realtime.py#RealtimeDayLog)`(data_dir)`: 그날 기록 [RealtimeDayRecord](../../../src/roboframework/storage/realtime.py#RealtimeDayRecord)를 JSON 파일 하나에 둔다. `write(market, record)`, `read(market, day) -> RealtimeDayRecord | None`.

| 필드 | 뜻 |
| --- | --- |
| `day` | 그날 |
| `selections` | [RealtimeSelection](../../../src/roboframework/storage/realtime.py#RealtimeSelection)의 튜플: `session`(`LIVE`·`PAPER`), `channel`(`order_book`·`trade`·`index`), `key`(종목 코드나 지수 이름), `reason`(`index`, `holding`, `target`, `turnover`) |
| `gaps` | [RealtimeGap](../../../src/roboframework/storage/realtime.py#RealtimeGap)의 튜플: `session`, `start`, `end`(끝까지 붙지 못했으면 `None`), `reason`(실패 종류) |
| `started_at`, `finished_at` | 붙기 시작한 때, 끊은 때(아직이면 `None`) |
| `saved_at` | 마지막으로 조각을 쓴(또는 기록을 쓴) 때. 다시 뜬 실행이 꺼져 있던 구간을 아는 데 쓴다 |
| `rows` | 종류별 저장한 행 수 |
| `errors` | 받기 중 넘긴 오류(형식 오류, 등록 실패)의 종류별 횟수 |

### 13.4 세션 나눠 쓰기

[RealtimeSessions](../../../src/roboframework/collector/realtime.py#RealtimeSessions)는 한 프로세스가 앱키별 세션(실전·모의 각 하나)을 맡고, 여러 쓰는 쪽(이 절의 수집기, 장중 감시 M3-T9)에게 등록을 나눠 준다. 앱키 하나에 세션 하나라(호출 유량 안내) 실전 키 세션을 두 프로세스가 따로 열 수 없기 때문이다.

- 만들기: `RealtimeSessions(*, environments=(LIVE, PAPER), make_client=None, connect=None, clock=None, sleep=None, error_wait=timedelta(seconds=5), alert_after=timedelta(minutes=10), slots=41)`. `environments`가 비었거나 겹치면 `ValueError`다. `environments` 속성이 맡은 세션의 환경이다. `make_client(environment=…, connect=…)`가 세션 하나를 만든다(기본은 `KisRealtimeClient.from_env`). 세션은 `subscribe`, `unsubscribe`, `receive`, `close`를 가진 [RealtimeClient](../../../src/roboframework/collector/realtime.py#RealtimeClient) 모양이면 된다. `connect`는 웹소켓을 여는 함수(기본 `open_websocket`)이고, 세션은 이것을 감싼 함수로 붙는다. 감싼 함수가 붙은 때를 세어 끊김을 안다.
- `assign(owner: str, environment, entries: Iterable[tuple[RealtimeChannel, str | KisIndexSeries]]) -> None`: `owner`의 그 세션 등록을 `entries`로 바꾼다. 여러 쓰는 쪽이 같은 등록을 원하면 한 번만 등록한다. 아무도 원하지 않게 된 등록은 해제한다. 한도를 넘으면 세션의 `RealtimeLimitError`를 그대로 내고, 그때까지 바꾼 것은 되돌린다.
- `capacity(environment) -> int`: 그 세션에 더 등록할 수 있는 건수.
- `add_listener(listener: Callable[[KisEnvironment, RealtimeEvent], None])`, `remove_listener(listener)`: 받은 사건을 모든 듣는 쪽에 준다. 듣는 쪽의 예외는 로그만 남기고 다른 쪽에 계속 준다.
- 맡지 않은 환경을 `assign`이나 `capacity`에 주면 `ValueError`다.
- `poll(timeout: float = 0.5) -> int`: 등록이 있는 세션마다 차례로 `receive`를 부르고 받은 사건 수를 돌려준다.
  - 두 한국투자증권 세션에 모두 등록이 있고 한쪽에서 시세를 받았으면, 그 순회의 남은 세션과 마지막 시세 뒤 1초 동안 각 세션이 새 메시지를 기다리는 시간을 `min(timeout, 0.01)`초로 줄인다(I115). 등록이 한 세션에만 있거나, 다른 구현의 세션을 쓰거나, 두 세션 모두 1초 동안 조용하면 기존 `timeout`을 쓴다. 순회마다 세션별 한 메시지를 읽는 순서를 유지하므로 어느 한쪽의 시세가 몰려도 다른 세션을 건너뛰지 않는다. 연결, 나눠 온 메시지를 끝까지 읽는 규칙, 실패와 다음 시도 시각은 그대로다.
  - 끊김: 세션이 처음이 아닌 연결을 열면, 그 세션에서 마지막으로 `receive`가 무사히 끝난 때부터 다시 붙은 때까지를 빈 구간으로 적는다.
  - 실패: `receive`가 `MarketDataError`를 내면 종류별로 `errors()`에 세고, 실패를 셋으로 나눈다.
    - 닫힘: 연결이 `retry_at`을 내놓으면 실패 뒤의 `retry_at`이 `None`이 아닌 때(연결이 닫혀 다음 시도를 기다림: 접속키 거부, 접속 실패, 끊김)다. `retry_at`이 없는 세션(옛 연결, 시험의 가짜)은 `MALFORMED`가 아닌 모든 실패다. 그 세션의 빈 구간을 열고(이미 열렸으면 그대로) `WARNING`(종류와 코드)을 남긴다. 시작은 그 세션에서 마지막으로 `receive`가 무사히 끝난 때이고, 그날 한 번도 무사히 끝난 적이 없으면 처음 `receive`를 부른 때(`started_at`)다. 그래서 처음 접속부터 한 번도 되지 않은 날도 빈 구간이 남는다. 다음 연결이나 다음에 무사히 끝난 `receive`가 그 구간을 닫는다.
    - 등록 거부: 연결이 살아 있는데(`MALFORMED`가 아님) 실패 뒤에 세션의 `subscriptions`에서 빠진 등록이 있으면, 거래소가 그 등록을 거부한 것이다(`KisRealtimeClient`는 거부된 등록을 목록에서 뺀다). 빠진 등록마다 늘 `WARNING`(환경, 채널, 종목 코드나 지수 이름, 실패의 종류와 코드. 앱키·접속키 값은 없음)을 남기고, `reason`이 `REJECTED <채널> <키>`(예: `REJECTED index KOSPI`)인 빈 구간을 연다. 그 등록의 사건이 다시 오거나 `close`가 그 구간을 닫는다. 거부는 `rejections()`에 남고, 수집기가 감시기의 `observe_rejection`으로 넘겨 `SUBSCRIPTION_REJECTED`(15.2)로 사람에게 알린다. 빠진 등록이 없는 그 밖의 실패도 `WARNING`으로 남긴다.
    - 형식 오류(`MALFORMED`, 연결은 살아 있음): 빈 구간 없이 세기만 한다. 로그는 세션마다 처음 한 건을 곧바로, 그 뒤로는 1분마다 그동안의 수를 채널별로 모아 `WARNING` 한 줄로 남긴다. 1초에 20건 가운데 3분의 1이 틀려도 기록과 로그가 부풀지 않는다.
      - 채널: 세션이 연 웹소켓을 감싸 마지막으로 받은 글의 TR_ID(`0|H0STASP0|…`)로 틀린 메시지의 채널(호가, 체결, 지수)을 안다. 시세 글이 아니어서 모르면 채널 없음이다.
      - 5초 규칙: 한 채널에서 마지막 정상 시세 뒤로 그 채널의 형식 오류만 5초 넘게 이어지면 `reason`이 `MALFORMED <채널>`(예: `MALFORMED order_book`)인 빈 구간을 연다. 시작은 그 채널의 마지막 정상 시세(그날 없었으면 `started_at`)이고, 그 채널의 정상 시세가 다시 오면 닫는다. 채널을 모르는 형식 오류는 세션의 마지막 정상 시세(어느 채널이든) 뒤로 이어진 시간으로 재고 `reason`이 `MALFORMED`인 구간을 연다. 잴 때는 사건이 나온 받기만 정상으로 본다. `PINGPONG`, 등록 답, 빈 `receive`는 시계를 되돌리지 않는다. 아무 메시지도 오지 않는 조용한 세션이나 채널은 형식 오류가 없으므로 열지 않는다. 형식 오류 사이가 1분 넘게 비면 이어짐을 새로 잰다(드문 형식 오류 둘이 그 사이의 조용한 시간을 구간으로 만들지 않게).
    - 합치기: 같은 세션, 같은 구간 종류(세션 전체, `MALFORMED <채널>`, `REJECTED <채널> <키>`)의 구간은 앞 구간이 끝난 뒤 3초 안에 다음 구간이 시작되면 하나로 합친다. 다시 붙는 데 드는 짧은 틈(접속과 등록 사이에 흐른 시간, 붙자마자 받은 빈 `receive`)으로 붙었다 곧 끊기는 되풀이가 짧은 구간 여럿으로 갈리지 않는다. 그 3초 안에 받은 시세가 있었어도 구간에 든다.
  - 쉬기(I76과 함께 지키는 계약): 다음 시도 때는 연결(`KisRealtimeClient`)이 정하고(5, 10, 20, 40, 60초, 한계 60초) `retry_at` 속성(`datetime | None`)으로 내놓는다. 그때가 되기 전의 `receive(timeout)`은 외부를 부르지 않고 길어야 `timeout`만 쉰 뒤 앞의 실패를 다시 낸다. `poll`은 `retry_at`이 지금보다 뒤인 세션은 `receive`를 부르지 않고 건너뛰고, 다른 세션은 그대로 받는다. 수집기는 자기 기다림을 따로 늘리지 않는다. `retry_at` 속성이 없는 세션(옛 연결, 시험의 가짜)만 실패 뒤 늘리지 않는 `error_wait`만큼 건너뛴다. 세션 하나의 실패가 다른 세션의 체결(급락 알림, S58)과 저장을 늦추지 않게 `sleep`으로 막지 않는다. 받을 세션이 모두 쉬는 중일 때만 `min(timeout, 가장 먼저 끝나는 쉬기까지)`를 잔다. 그래서 한 번에 `timeout`(기본 0.5초)보다 오래 막지 않아, 부르는 쪽의 감시 확인, 장의 끝(15:40), 멈춤 신호가 1초 안에 닿는다.
  - 알림: 한 세션의 이어진 실패가 `alert_after`(10분) 넘게 이어지면 그 이어짐마다 한 번 `ERROR` 로그를 남긴다. 이어진 실패에는 닫힘, 5초 규칙으로 구간을 열거나 늘린 형식 오류, 다시 붙은 끊김(처음이 아닌 연결)이 든다. 이어짐은 무사히 받기 시작해 1분 넘게 그런 실패 없이 이어져야 끝난다(연결의 실패 수가 처음으로 돌아가는 1분과 같다). 5초가 되지 않은 형식 오류와 등록 거부는 이어짐에 들지 않는다. 붙자마자 끊기는 되풀이도 10분이 지나면 로그가 남는다. 사람에게는 정규장의 감시기 알림으로 닿는다: 모든 세션이 조용하면 `FEED_STALE`, 한 세션만 조용하면 `SESSION_STALE`(15.2). 8:30~9:00의 실패는 빈 구간과 로그로만 남는다.
- `gaps() -> tuple[RealtimeGap, ...]`, `errors() -> dict[str, int]`(실패의 종류별 횟수), `started_at`, `rejections() -> tuple[tuple[KisEnvironment, RealtimeChannel, str, datetime], ...]`(거부된 등록: 환경, 채널, 종목 코드나 지수 이름(`KOSPI`, `KOSPI200`), 안 때. 등록마다 한 번).
- `close() -> None`: 세션을 모두 닫고, 열린 빈 구간을 닫은 때로 끝낸다(`end`는 그대로 `None`이 아니라 닫은 시각이고 `reason` 뒤에 `, closed`가 붙는다).

### 13.5 종목 고르기

[choose_realtime](../../../src/roboframework/collector/realtime.py#choose_realtime)`(*, holdings, targets, turnover, live_slots=41, paper_slots=41, live_reserved=0) -> tuple[RealtimeSelection, ...]`. R59 잠정안이다.

1. 실전 세션에 KOSPI, KOSPI200 지수(`index`). 모의 세션은 지수를 받지 못한다(Connectors 6.4.1).
2. 종목 하나는 호가와 체결 두 건이다. 보유 종목(`holding`), 그날 목표 종목(`target`), 전날 거래대금 상위(`turnover`) 차례로, 이미 고른 종목은 건너뛰며 실전 세션부터 채우고 실전이 차면 모의 세션을 채운다. 보유와 목표를 실전에 먼저 두는 것은 실전 세션이 장중 감시와 같은 시세를 받기 때문이다.
3. 실전 세션은 `live_slots - live_reserved`건까지만 쓴다. `live_reserved`는 장중 감시가 따로 쓸 자리다. 두 건이 들어가지 않는 남는 한 자리는 비워 둔다.

[turnover_ranking](../../../src/roboframework/collector/realtime.py#turnover_ranking)`(raw: RawDailyBarStore, market, before: date) -> tuple[str, ...]`: `before`보다 이른 마지막 저장일의 원주가(임시 포함, [6.7](#67-임시-원주가))에서 종가 × 거래량이 큰 종목 코드 순서다. 원주가 저장소에 거래대금 열이 없어 이것으로 어림한다. 거래가 없던 종목은 넣지 않는다. 저장된 날이 없으면 비었다.

### 13.6 수집기

[RealtimeQuoteCollector](../../../src/roboframework/collector/realtime.py#RealtimeQuoteCollector)`(*, sessions: RealtimeSessions, data_dir, clock=None, sleep=None, flush_every=timedelta(seconds=60), owner="quotes", poll_timeout=0.5, watcher=None, on_alerts=None, watch_every=timedelta(seconds=5))`. 장중 감시를 함께 돌리는 마지막 세 인자는 [15.9](#159-수집-서비스가-쓰는-법)에 있다.

`collect_day(*, holdings: Iterable[str] = (), targets: Iterable[str] = (), live_reserved: int = 0, end_at: time = time(15, 40)) -> RealtimeDayRecord`:

- `end_at`은 그날 끊는 시각(서울, 시간대 없는 `time`)이다. 기본은 15시 40분이고, 장이 늦게 끝나는 날(수능일 등)에 수집 서비스가 넘긴다. `time`이 아니면 `TypeError`, 시간대가 있거나 8시 30분보다 이르면(같아도) `ValueError`다. 아래의 15시 40분은 모두 `end_at`이다.


1. 지금(서울)이 그날 8시 30분 전이면 그때까지 기다린다. 동시호가가 8시 30분에 시작하기 때문이다. 15시 40분 뒤면 아무것도 하지 않고 그날 기록(있으면)을 돌려준다.
2. 13.5로 고르고 `assign`한다. 그날 기록에 고른 목록과 이유, `started_at`을 먼저 쓴다.
3. 15시 40분까지 `poll`을 되풀이한다. 받은 사건은 13.3의 타입으로 바꿔 메모리에 모으고, `flush_every`마다 `append`한 뒤 그날 기록(빈 구간, 오류, 행 수, `saved_at`)을 바꿔 쓴다. 그날 날짜가 아닌 사건은 버리고 오류 `other_day`로 센다. 저장할 수 없는 값(13.2)은 버리고 오류 `invalid`로 센다.
4. 15시 40분이 되면 남은 것을 `append`하고, 등록을 거두고(`assign(owner, …, ())`), `merge_day`한 뒤 그날 기록(빈 구간, 오류 수, 행 수, `finished_at`)을 쓴다. 세션은 닫지 않는다. 다른 쓰는 쪽이 있을 수 있어 세션을 연 쪽이 닫는다.

- **수신 지연 로그(I115).** 저장 간격마다 마지막 구간을 `realtime receive window`라는 INFO 한 줄로 남긴다. 받은 구간의 시작·끝, 저장한 행 수와 저장에 걸린 밀리초, 세션별 `receive` 호출 시간과 오류 수, 성공한 웹소켓 읽기 시간과 글·빈 읽기 수, 세션과 채널별 시세 지연을 담는다. 글 하나에는 시세 여러 행이 들 수 있고, 등록 응답과 `PINGPONG`도 글의 수에 든다. 빈 읽기는 연결이 열린 채로 읽을 글이 없었던 경우다. 시세 지연은 수신 호출이 끝난 시각에서 사건의 시각을 뺀 값이며 음수면 시계 차이도 보인다. 사건의 시각이 없거나 시간대가 없으면 지연에서만 뺀다. 시간은 구간별 수·평균·최댓값만 모으고, 처리 시간에는 단조 시계를 쓴다. 저장 시간은 조각과 중간 기록을 쓰는 데 걸린 시간이며, 마지막 구간에서는 남은 조각만 센다. 뒤의 일일 파일 합치기는 포함하지 않는다. 종목, 키, 메시지 본문, 연결 주소는 넣지 않는다. 이 로그는 세션의 수신 순서와 하루 판정을 바꾸지 않는다.
- 저장소가 실패하면(`StorageError`, `OSError`) 그 예외를 낸다. 장중 값은 되살릴 수 없지만, 디스크 문제를 숨기고 계속 받아 봐야 쓸 곳이 없다. 수집 서비스가 알린다.
- 같은 날 다시 부르면(프로세스가 죽고 다시 뜸) 그날 기록의 빈 구간, 오류, 행 수에 이어 적고 조각 번호도 이어 간다. 앞 실행이 끝나지 않았으면(`finished_at`이 없음) 앞 기록의 `saved_at`부터 이번에 시작한 때까지를 세션마다 빈 구간(`reason` `restart`)으로 적는다. `started_at`은 처음 것을 둔다.

### 13.7 하루 용량 어림

받아 본 적이 없어 어림이다. 실전과 모의 세션이 각 약 19~20종목(호가·체결 두 건)이라 약 39종목이다.

- 호가는 거래가 많은 종목에서 초당 수 번 바뀐다. 종목당 평균 초당 3건 × 장중 약 25,200초(8:30~15:30) × 39종목 ≈ 하루 약 300만 행이다. 행 하나가 숫자 46칸이라 zstd로 어림 60~100바이트면 하루 약 180~300MB다.
- 체결은 종목당 평균 초당 1건이면 하루 약 100만 행, 행당 20~30바이트로 약 20~30MB다. 지수는 수만 행으로 무시할 만하다.
- 그래서 하루 약 0.2~0.35GB, 한 해(약 250일) 약 50~90GB로 본다. 첫 며칠을 받아 보고 고친다. 장중 조각은 60초마다 종류별 하나라 하루 최대 약 1,200개이고 장 뒤 셋으로 합쳐진다.
- 합치기는 조각을 하나씩 읽어 이어 쓰므로 하루치를 메모리에 올리지 않는다.

### 13.8 수집 서비스

단계 이름 `realtime_quotes`로, 평일 장 시작 전(8시 30분 전)에 `RealtimeSessions`를 만들고 `RealtimeQuoteCollector.collect_day(holdings=…, targets=…)`를 부르게 한다. 보유 종목은 모의 계좌의 잔고에서, 목표 종목은 그날 목표 파일에서 서비스가 넘긴다. 장이 늦게 끝나는 날에는 그날의 끝 시각(장 마감 + 10분)을 `end_at`으로 넘긴다. 휴장일에는 등록해도 아무것도 오지 않으므로 빈 하루 파일이 생기지 않는다(받은 것이 없으면 조각을 쓰지 않는다). 서비스 쪽 일은 [배포 설계](Deploy.md)가 정한다.

### 13.9 하루 기록 읽기

장이 끝난 뒤(또는 장중에) 그날의 실시간 수집이 어땠는지 한 명령으로 읽고, 다음 판을 배포해도 되는지 판단하는 읽기 전용 요약이다(M3-T10). 그날 기록(13.3)과 시세 파일(13.1)만 읽는다. 어느 파일도 쓰지 않고, 잠금을 잡지 않고, 바깥 API를 부르지 않는다.

```text
uv run python -m roboframework.storage.realtime_summary --data-dir <데이터 폴더> --day 2026-12-28
uv run python -m roboframework.storage.realtime_summary --data-dir <데이터 폴더> --day 2026-12-28 --json
```

- `--day`가 없으면 오늘(서울)이다. `--json`은 아래 요약을 한 줄 JSON으로, 없으면 사람이 읽는 표로 낸다. 표의 마지막 줄이 판단이다: `deploy: OK` 또는 `deploy: BLOCKED <막는 것들>`.
- `--quiet-from`(기본 `09:00`), `--quiet-to`(기본 `15:20`): 조용한 구간을 재는 창(서울, `HH:MM`). 장이 늦게 열리는 날에는 둘을 함께 그날의 시각에 맞춘다. `--quiet-from`은 여는 시각, `--quiet-to`는 종가 동시호가가 시작하는 시각(닫는 시각의 10분 앞)이다. 여닫는 시각이 모두 한 시간 늦은 날(수능일)은 `--quiet-from 10:00 --quiet-to 16:20`이다. `--quiet-to`를 그대로 두면 마지막 한 시간의 끊김이 보이지 않고, 여는 시각만 늦은 날은 `--quiet-to`가 `15:20` 그대로다.
- 종료 코드: 막는 것이 없으면 0, 있으면 1, 인자가 틀렸으면 2다([main](../../../src/roboframework/storage/realtime_summary.py#main)).

[summarize_realtime_day](../../../src/roboframework/storage/realtime_summary.py#summarize_realtime_day)`(data_dir, market, day, *, now=None, quiet_from=time(9, 0), quiet_to=time(15, 20)) -> RealtimeDaySummary`가 요약을 만들고, [render_summary](../../../src/roboframework/storage/realtime_summary.py#render_summary)`(summary) -> str`이 표로, [RealtimeDaySummary](../../../src/roboframework/storage/realtime_summary.py#RealtimeDaySummary)`.to_json()`이 JSON으로 바꾼다. `now`(기본 지금)는 닫히지 않은 기록의 마지막 저장이 얼마나 지났는지 잴 때만 쓴다. `quiet_from`이 `quiet_to`보다 늦거나 같으면 `ValueError`다.

요약의 `sessions`는 [SessionSummary](../../../src/roboframework/storage/realtime_summary.py#SessionSummary), `keys`는 [KeySummary](../../../src/roboframework/storage/realtime_summary.py#KeySummary)의 튜플이고, `KeySummary.channels`는 종류 이름에서 [ChannelSummary](../../../src/roboframework/storage/realtime_summary.py#ChannelSummary)로 가는 사전이다.

요약에 든 것(JSON의 키):

| 키 | 뜻 |
| --- | --- |
| `day`, `market` | 본 날과 시장 |
| `record` | 그날 기록이 없으면 `null`. 있으면 `started_at`, `finished_at`, `saved_at`, `closed`(`finished_at`이 있는가), `saved_age_seconds`(닫히지 않았을 때만: `now`와 `saved_at`의 차이), `rows`(기록이 적은 종류별 줄 수), `errors`(종류별 수: `MALFORMED`, `UNKNOWN`, `TRANSIENT` 같은 실패 종류와 `other_day`, `invalid`, `watch`) |
| `stored_rows` | 시세 파일에서 센 종류별 줄 수(하루 파일 + 아직 합치지 않은 조각) |
| `sessions` | 세션마다 `session`, `selected`(등록 수), `rows`(종류별), `first_received`, `last_received`(그 세션의 줄 가운데 처음과 마지막 `received_at`), `gaps`(빈 구간 수), `gap_seconds`(빈 구간 길이의 합) |
| `keys` | 종목(지수)마다 `session`, `key`, `reason`, 그리고 종류(`trade`, `order_book`, `index`)마다 `rows`, `first_received`, `last_received`, `quiet_seconds`, `quiet_from`(가장 긴 조용한 구간의 길이와 시작). 등록한 종류만 든다 |
| `gaps` | 그날 기록의 빈 구간 그대로: `session`, `start`, `end`, `seconds`, `reason` |
| `rejections` | 등록 거부: `reason`이 `REJECTED <채널> <키>`로 시작하는 빈 구간에서 뽑은 `session`, `channel`, `key`, `at`(구간의 시작) |
| `silent` | 등록했는데 줄이 하나도 없는 `session`, `channel`, `key` |
| `blocking` | 배포를 막는 것의 이름(아래 표의 차례). 비었으면 `deploy_ok`가 `true`다 |
| `notes` | 막지 않지만 사람이 볼 것 |
| `problems` | 읽지 못한 파일의 까닭 글 |

- **세션.** 시세 줄에는 세션이 없다. 그날 기록의 `selections`에서 `(channel, key)`의 세션을 찾는다. 기록에 없는 키의 줄(다시 뜬 실행이 등록을 바꾼 경우. 13.6은 다시 뜰 때 `selections`를 새로 쓴다)은 세션 `?`로 모은다.
- **조용한 구간.** 종목과 종류마다, 받은 시각(`received_at`)이 창(`quiet_from`~`quiet_to`) 안인 줄을 시각 순서로 놓고 이웃한 줄 사이가 가장 긴 곳이다. 기록이 있으면 창의 처음(`started_at`이 더 늦으면 그때)부터 첫 줄까지와, 마지막 줄부터 창의 끝(`finished_at`, 없으면 `saved_at`이 더 이르면 그때)까지도 구간으로 센다. 그래서 오후에 끊긴 뒤 돌아오지 않은 종목과 창 안에 한 줄도 없는 종목(창 전체)이 드러난다. 창의 기본이 15:20까지인 것은 종가 동시호가(15:20~15:30)에 모든 종목의 체결이 10분 멈추어 가장 긴 구간을 가리기 때문이다. 조용하다고 틀린 것은 아니다(거래가 드문 종목, 정지). 막는 것에 넣지 않고 사람이 본다.
- **빈 구간의 길이.** `end`가 없는 구간(끝까지 붙지 못함. 수집기는 세션을 닫지 않으므로 장이 끝날 때 열려 있던 구간은 닫힌 기록에서도 `end`가 없다)은 `finished_at`, 없으면 `saved_at`까지로 잰다.

막는 것([BLOCKING](../../../src/roboframework/storage/realtime_summary.py#BLOCKING))과 문턱. 문턱은 모두 1건이다. 오류의 종류는 알고 막지 않는 것([TOLERATED_ERRORS](../../../src/roboframework/storage/realtime_summary.py#TOLERATED_ERRORS): `TRANSIENT`, `RATE_LIMIT`, `INSTRUMENT`)만 넘기고, 그 밖은 이름을 아는 것([BLOCKING_ERRORS](../../../src/roboframework/storage/realtime_summary.py#BLOCKING_ERRORS))도 모르는 것도 한 건이라도 있으면 막는다. 이름을 모르는 종류는 아는 것 뒤에 이름 차례로 온다. 첫 실제 수집에서는 한 건도 우리가 아는 꼴과 실제가 다르다는 뜻이라 사람이 원인을 보고 넘겨야 하기 때문이다. `UNKNOWN`과 `AUTH`만은 아래의 '설명되는 오류'면 `notes`로 보낸다. 표의 판단 줄과 `blocking`에는 `MALFORMED=3`처럼 막는 수(설명된 것을 뺀 수)를 붙인다.

| 이름 | 뜻 |
| --- | --- |
| `no_record` | 그날 기록 파일이 없다. 수집이 시작하지 않았다 |
| `unreadable` | 그날 기록이나 시세 파일을 읽을 수 없다(깨짐, 열이 다름). 기록 안의 `day`가 물은 날과 달라도 그렇다(그 기록은 버리고 `record`는 `null`이다). 까닭은 `problems`에 있다 |
| `not_finished` | 기록이 닫히지 않았다(`finished_at` 없음). 아직 도는 중이거나 도중에 죽었다 |
| `MALFORMED` | 모르는 꼴의 메시지(형식 오류)가 있었다 |
| `UNKNOWN` | 종류를 모르는 실패 가운데 등록 거부로 설명되지 않는 것이 있었다 |
| `AUTH` | 인증(접속 키) 실패가 있었고 회복한 것이 기록과 줄로 증명되지 않는다 |
| `STORAGE`, `DAILY_LIMIT`, `NOT_READY` | 저장, 하루 한도, 준비 안 됨의 실패가 있었다 |
| `invalid` | 저장할 수 없는 값(13.2)을 버렸다 |
| `other_day` | 그날 날짜가 아닌 사건을 버렸다(13.6) |
| `watch` | 장중 감시기가 예외를 냈다(15.9) |
| 그 밖의 오류 이름 | 이 요약이 모르는 종류의 오류가 있었다 |
| `no_stocks` | 기록이 닫혔는데 종목 등록이 하나도 없다. 등록이 아예 없는 날과 지수만 등록한 날이 모두 그렇다. 종목 시세를 받지 않은 날은 수집이 되는지 말해 주지 않기 때문이다 |
| `no_rows` | 기록이 닫혔고, 등록이 있는 세션과 종류(체결, 호가, 지수) 가운데 줄이 하나도 없는 것이 있거나(다른 세션에 그 종류의 줄이 있어도 막는다. 어느 것인지는 `notes`의 `sessions without rows`), 시세 파일의 줄이 모두 0이다 |
| `stopped` | 닫힌 기록에서 줄이 있었던 세션과 종류가 마감 기준을 넘기지 못했다. 호가와 지수는 닫는 시각의 15분 앞(15:25)부터 받은 줄이 있어야 한다. 체결은 10분 30초 앞(15:29:30)부터 거래소에서 발생하고 수신한 줄이 적어도 하나 있어야 한다. `stopped=3`은 (세션, 종류) 세 쌍을 뜻한다. `notes`에는 마지막 수신 시각을 적고, 마감 무렵에도 오래된 체결만 받았으면 `no closing trade received`를 덧붙인다. |
| `rows_lost` | 닫힌 기록이 적은 줄 수보다 파일의 줄이 적다(기록에 이 요약이 모르는 종류의 줄이 적힌 것도 든다) |

**멎음의 문턱.** 닫는 시각은 `finished_at`을 10분 단위로 내린 것이다(보통 15:40, 장이 한 시간 늦은 날 16:40). 조각을 합치느라 `finished_at`이 몇 분 늦어도 문턱이 밀리지 않는다. `--quiet-from`, `--quiet-to`와 무관하다. 종가 동시호가(15:20~15:30)에는 체결이 없고 마감 때 종가 단일가의 체결이 모든 거래 종목에 한 번씩 온다. 그래서 체결은 이 줄이 있어야 하고, 이것으로 15:25~15:30에 끊긴 날도 드러난다. 30초는 시계의 어긋남을 넘기는 몫이다. 정상인 날에는 세션마다 종목이 여럿이고 거래대금 상위라 막지 않는다. 세션에 등록한 종목이 하나뿐인데 그 종목이 정지되었거나, 실제 서버가 종가 단일가의 체결을 실시간으로 주지 않으면 정상인 날도 막히므로, 첫 실제 수집에서 `stopped`가 체결만이고 마지막 줄이 15:20 바로 앞이면 이것부터 본다. 종목 하나만 멎은 것과 15:30 뒤의 끊김은 막지 않는다(앞의 것은 `keys`의 조용한 구간에서 본다).
- 체결의 거래소 시각(`at`)과 받은 시각(`received_at`)은 같은 줄에서 본다. 장중 체결이 밀려 마감 뒤에 도착해도 종가 체결의 근거로 세지 않는다. `keys`와 `sessions`의 처음·마지막 받은 시각과 조용한 구간은 계속 실제 수신 시각으로 계산한다.
- 원인을 좁힐 때는 체결·호가의 마지막 수신 시각과 빈 구간을 함께 본다. 두 접속 모두 호가를 마감까지 받았고 빈 구간이나 `TRANSIENT`가 없다면 서버가 종가 체결을 전달했는지 확인한다. `no closing trade received`가 있으면 마감 무렵에도 수신은 있었으므로 거래소 시각과 수신 시각의 차이를 본다. 연결 끊김은 빈 구간과 재접속 기록으로 확인한다.
- `stopped`가 지수 하나뿐이면 끊김이 아니라 지수의 전송 방식일 수 있다. 장 끝에 지수가 언제까지 오는지는 첫 실제 기록에서 본다.

**설명되는 오류.** 막아야 할 것을 넘기는 잘못이 더 나쁘므로, 아래가 모두 증명될 때만 `notes`로 보내고 하나라도 모르면 막는다. '끝까지 받았다'는 그 세션의 그 종류가 위 표의 `stopped`에 들지 않고 줄이 있다는 뜻이다.

- **등록 거부의 `UNKNOWN`.** 연결은 거부된 등록 하나마다 `UNKNOWN` 하나를 내고 기록에는 `REJECTED <채널> <키>` 구간 하나가 남는다(13.4). 거부 뒤에도 같은 세션의 같은 종류를 끝까지 받은 거부만 `UNKNOWN` 하나를 설명한다. 설명하고 남은 수는 `UNKNOWN=<남은 수>`로 막는다. 접속 키의 거절을 가리지 못하던 옛 연결(2026-12-26 14:43 앞의 판)은 키가 거절되면 그 세션의 등록을 모두 거부로 적는다. 그날은 거부 뒤로 줄이 없으므로 수가 맞아도 막는다. 한 종류의 등록이 모두 거부된 때(TR_ID나 지수 코드가 틀림)도 같다.
- **회복한 `AUTH`.** 새 연결은 접속 키가 거절되면 `AUTH`를 내고 키를 새로 받아 다시 붙는다([Connectors 6.4.3](Connectors.md#643-접속-등록-받기)). 셋을 모두 본다. (가) `reason`에 `AUTH`가 든 빈 구간이 하나 이상 있다. (나) 그 구간마다 끝이 있고(프로세스가 죽어 끝이 없으면 그 뒤 첫 `restart` 구간의 끝을 쓴다), 끝난 뒤에 그 세션이 등록한 모든 종류를 끝까지 받았다. 마감 기준을 넘긴 체결도 그 구간 뒤에 도착해야 한다. (다) 등록이 있는 모든 세션의 모든 종류를 끝까지 받았다. 끊김으로 이미 열린 구간 안에서 난 `AUTH`는 구간의 `reason`에 남지 않아 어느 세션의 것인지 모르기 때문이다. 하나라도 아니면 `AUTH=<모든 수>`로 막는다. 포기했거나 다음 시도를 기다리다 장이 끝난 날은 구간의 끝이 없어 막힌다.

막지 않고 `notes`에 적는 것: 설명된 `UNKNOWN`과 회복한 `AUTH`의 수, 넘기는 실패 종류의 수(`TRANSIENT`, `RATE_LIMIT`, `INSTRUMENT`. 끊김은 빈 구간으로 본다), 빈 구간 수와 `end`가 없는 구간, 다시 뜬 수(`reason`이 `restart`인 구간. 세션마다 하나씩 생기므로 시작이 다른 것만 센다), 등록 거부, 줄이 없는 등록(`silent`), 기록보다 파일의 줄이 많음(조각을 쓴 뒤 기록을 쓰기 전에 죽으면 생긴다), 세션 `?`의 줄.

도는 수집기와 함께 돌려도 안전하다.

- 그날 기록과 조각은 바꿔치기로 쓰이므로([write_atomically](#3-파일)) 보이는 파일은 늘 다 쓴 파일이다. 쓰는 중인 임시 파일(`.`으로 시작)은 읽지 않는다.
- 그날 기록을 먼저 읽고 시세 파일을 읽는다. 수집기는 조각을 쓴 뒤에 기록을 쓰므로, 파일의 줄이 기록보다 적게 보이는 일이 읽는 차례 때문에 생기지 않는다.
- 종류마다 조각의 목록을 먼저 얻고, 하루 파일을 읽고, 하루 파일에 아직 없는 번호의 조각만 읽는다. `merge_day`(15:40)는 하루 파일을 바꿔 넣은 뒤에 조각을 지우므로, 목록에 있던 조각이 읽을 때 사라졌으면 그 사이 합쳐진 것이다. 그때는 그 종류를 처음부터 다시 읽는다(세 번까지. 그래도 안 되면 `unreadable`). 그래서 줄을 두 번 세거나 빠뜨리지 않는다.
- 공통으로 종목(지수) 이름, `received_at`, `part` 열을 읽고, 체결은 `at` 열도 읽는다. 배열로 셈한다.

`other_day`가 사람에게 닿는 길: 수집기가 버린 수는 그날 기록의 `errors["other_day"]`에 저장 간격(60초)마다 적히고(13.6), 이 요약의 `errors`와 막는 것에 나온다. 감시기가 따로 세는 `other_day` 속성(15.1)은 어디에도 저장되지 않고, 감시기의 알림 종류(15.2)에도 없다. 그래서 장중에 `other_day`만으로는 알림이 가지 않는다. 수집기가 장 끝에 남기는 로그 한 줄(`realtime <날> rows=… gaps=…`)에도 오류 수는 없다. 사람이 보는 곳은 이 요약이다.

## 14. DART 공시 목록

종목 분석 모델(M10)이 쓸 글 자료를 미래 정보 없이 지금부터 쌓으려고(E910, E916, S52), 금융감독원 DART의 공시 목록을 날마다 받아 쌓는다. 연결은 [외부 연결 설계 6.5](Connectors.md#65-dart-공시-목록)의 `DartDisclosureSource`를 부르기만 한다. 공시 원문(`document.xml`)은 받지 않는다. 행마다 접수번호가 있어 나중에 원문을 붙일 수 있다. 언제 돌릴지는 수집 서비스가 정한다(14.6).

### 14.1 폴더와 파일

| 파일 | 경로(데이터 폴더 기준) |
| --- | --- |
| 공시 목록 | `marketdata/disclosure/<시장>/<연도>/<YYYY-MM-DD>.parquet` |
| 날짜별 받은 기록 | `marketdata/disclosure_log/<시장>/days.json` |
| 고유번호 목록 | `marketdata/dart_corp_code/<시장>/<연도>/<YYYY-MM-DD>.parquet` |
| DART 호출 수 | `marketdata/api_calls/<시장>/dart.json`([CallCountLog](../../../src/roboframework/storage/collection_state.py#CallCountLog)) |

- 공시 목록의 날짜는 **접수일**(`rcept_dt`)이다. 하루 파일 하나에 그날 접수된 모든 회사(상장·비상장, 법인구분 넷)의 공시가 들어 있다. 하루 약 700건이라(Connectors 6.5.7) 종목·회사마다 나누지 않는다.
- 고유번호 목록의 날짜는 **받은 날**(한국 날짜)이다. 목록에는 상장폐지된 회사도 종목코드를 가진 채 남아 있으므로(Connectors 6.5.3), 이것을 "그날 상장된 종목 목록"으로 쓰지 않는다. 고유번호와 종목코드를 잇거나 회사 이름을 찾는 데만 쓴다.
- `<시장>`은 `KR`이다. DART는 국내 공시만 있다.

### 14.2 열

공시 목록(파일의 행 하나가 공시 하나, 접수번호 차례):

| 열 | 타입 | 빈 값 | 뜻 |
| --- | --- | --- | --- |
| `receipt_no` | string | 없음 | 접수번호 14자리. 키다. |
| `corp_code` | string | 없음 | 회사 고유번호 8자리 |
| `stock_code` | string | 있음 | 종목코드 6자리. 비상장이면 빈 값 |
| `corp_name` | string | 없음 | 회사명 |
| `report_name` | string | 없음 | 보고서명. `[기재정정]` 같은 머리말을 그대로 둔다. |
| `filer_name` | string | 없음 | 제출인 |
| `receipt_date` | date32 | 없음 | 접수일 |
| `remarks` | string | 없음 | 비고(`rm`)를 받은 그대로. 없으면 빈 글 |
| `market` | string | 없음 | 법인구분 `DartCorpClass`([Connectors 6.5.2](Connectors.md#652-공시-목록))의 이름(`KOSPI`, `KOSDAQ`, `KONEX`, `OTHER`) |
| `available_at` | timestamp(us, UTC) | 없음 | 쓸 수 있다고 보는 첫 시각. 접수일 다음 날 0시(한국 시각)다([Connectors 6.5.5](Connectors.md#655-공개-시각)). |
| `received_at` | timestamp(us, UTC) | 없음 | 이 행을 처음 받은 때 |

고유번호 목록: `corp_code`(string), `corp_name`(string), `english_name`(string, 빈 값 있음), `stock_code`(string, 빈 값 있음), `modify_date`(date32). 고유번호 차례다. 받은 날은 파일 이름이다.

저장소는 공급원을 모르므로([1절](#1-원칙)) `marketdata.dart`의 타입을 받지 않고 자기 행 타입을 받는다. 백테스트가 저장소를 가져와도 연결 모듈이 따라 들어오지 않게 하기 위해서이기도 하다. 바꾸는 일은 수집기가 한다(14.5).

- [DisclosureRow](../../../src/roboframework/storage/disclosures.py#DisclosureRow): 위 표의 열과 같은 필드다. 만들 때 검사한다. 접수번호는 숫자 14자리, 고유번호는 숫자 8자리, 종목코드는 영문 대문자·숫자 6자리(또는 `None`), 이름 셋은 빈 글이 아니고, `market`은 `MARKETS`(`KOSPI`, `KOSDAQ`, `KONEX`, `OTHER`) 가운데 하나, 두 시각은 시간대가 있어야 한다. 어긋나면 `ValueError`(타입이 틀리면 `TypeError`)다.
- [CorpCodeRow](../../../src/roboframework/storage/disclosures.py#CorpCodeRow): 고유번호 목록의 열과 같은 필드이고 같은 규칙으로 검사한다.

### 14.3 저장과 중복 처리

[DisclosureStore](../../../src/roboframework/storage/disclosures.py#DisclosureStore)`(data_dir)`.

- `add(market, rows: Iterable[DisclosureRow]) -> int`: 행을 접수일별로 나눠 그날 파일에 더하고, 새로 더한 행 수를 돌려준다.
  - **같은 접수번호는 한 번만 둔다.** 그날 파일에 이미 있는 접수번호는 건너뛰고 처음 받은 행을 그대로 둔다. 들어온 것 안에서 겹치면 앞의 것을 남긴다. 그래서 같은 기간을 다시 받아도 행이 늘지 않는다.
  - 처음 받은 행을 덮지 않는 까닭: 비고의 `정`(뒤에 정정 공시가 있음)과 `철`(철회)은 나중에 붙는 값이라, 다시 받은 값으로 덮으면 그때 몰랐던 정보가 섞인다. 정정 공시는 따로 접수번호가 있는 새 행으로 들어온다.
  - 새로 더할 것이 없는 날은 파일을 쓰지 않는다. 쓸 때는 그날 파일 전체를 바꿔치기로 다시 쓴다([write_atomically](#3-파일), zstd).
  - 접수번호는 접수일 하나에만 있다고 본다(DART의 키). 다른 날 파일에 같은 접수번호가 있는지는 보지 않는다.
  - `DisclosureRow`가 아닌 것이 있으면 `TypeError`다.
- `read(market, start, end, *, available_by: datetime | None = None, stock_codes: Iterable[str] | None = None, name_pattern: str | None = None) -> tuple[DisclosureRow, ...]`: 접수일이 `start`~`end`(둘 다 포함)인 공시를 접수일, 접수번호 차례로 돌려준다. `available_by`를 주면 `available_at`이 그 시각 이하인 행만, `stock_codes`를 주면 그 종목의 행만, `name_pattern`(정규식)을 주면 보고서명에 맞는 행만 준다(Parquet 열 필터). 파일이 깨졌거나 열이 다르면 `StorageError`다.
- `days(market) -> tuple[date, ...]`: 공시 파일이 있는 날.

[DisclosureDayLog](../../../src/roboframework/storage/disclosures.py#DisclosureDayLog)`(data_dir)`: 날짜별 받은 기록을 JSON 파일 하나에 둔다. 공시가 없는 날(주말, 휴일)도 받았으면 적으므로 "받았는데 없음"과 "아직 받지 않음"을 가른다.

- [DisclosureDay](../../../src/roboframework/storage/disclosures.py#DisclosureDay): `day`, `received`(그날 받은 건수), `added`(새로 저장한 건수), `received_at`(받은 때). 건수가 음수이거나 `added`가 `received`보다 크면 `ValueError`다.
- `put(market, days: Iterable[DisclosureDay]) -> None`: 그날들의 기록을 더하거나 바꾼다(같은 날은 새 것으로).
- `read(market) -> dict[date, DisclosureDay]`, `last_day(market) -> date | None`(기록이 있는 가장 늦은 날).

[CorpCodeStore](../../../src/roboframework/storage/disclosures.py#CorpCodeStore)`(data_dir)`: 고유번호 목록을 받은 날별로 둔다.

- `write(market, day, codes: Iterable[CorpCodeRow]) -> None`: 그날 목록을 쓴다(같은 날이면 바꿔 쓴다). 비었거나 고유번호가 겹치면 `ValueError`다.
- `read(market, day) -> tuple[CorpCodeRow, ...] | None`: 그날 받은 목록. 없으면 `None`.
- `latest(market, on_or_before: date | None = None) -> tuple[date, tuple[CorpCodeRow, ...]] | None`: 그날 이전에 받은 가장 늦은 목록과 받은 날.
- `days(market) -> tuple[date, ...]`.

### 14.4 읽는 쪽이 미래 정보를 거르는 방법

- 결정 시각 `t`(시간대 있음)에는 `read(..., available_by=t)`로 읽는다. 접수일이 `t`의 한국 날짜보다 앞선 공시만 남는다. 매일 아침 07:30의 목표에는 전날까지 접수된 공시가 들어간다.
- 백테스트는 같은 방법으로 지나간 날마다 `available_by`를 준다. 접수일로 거르므로 나중에 몰아 받은 기간(첫 실행)에도 그대로 쓸 수 있다.
- 다만 나중에 몰아 받은 행(`received_at`이 `available_at`보다 한참 뒤)의 비고 `정`·`철`은 받은 때의 값이라 그날에는 몰랐던 정보다. 그런 행에서는 이 두 글자를 쓰지 않는다. `received_at`이 `available_at` 뒤 하루 안인 행(매일 받은 행)은 받은 그때의 값이다. 정정·철회 여부가 필요하면 보고서명의 머리말과 뒤에 들어온 정정 공시 행으로 안다.
- 고유번호 목록은 `latest(on_or_before=t의 날짜)`로 그때까지 받은 목록을 쓴다. 첫 목록을 받은 날보다 이른 날에는 목록이 없다. 공시 행에 이미 고유번호와 종목코드가 있으므로 공시를 쓰는 데는 목록이 없어도 된다.

### 14.5 수집기

[DisclosureCollector](../../../src/roboframework/collector/disclosures.py#DisclosureCollector)`(*, source, data_dir, first_day=DISCLOSURE_FIRST_DAY, max_days=90, corp_code_every=timedelta(days=7), clock=None, sleep=None, on_stop=None)`. `source`는 [DisclosureSource](../../../src/roboframework/collector/disclosures.py#DisclosureSource) 모양(`list_disclosures(start, end)`, `get_corp_codes()`, `calls`)이면 된다. `max_days`가 1~90이 아니면 `ValueError`, `corp_code_every`가 `None`이면 고유번호 목록을 받지 않는다.

`collect(today: date) -> DisclosureCollection`:

1. **받을 기간**: 받은 기록의 마지막 날 다음 날부터 어제(`today` − 1일)까지다. 기록이 없으면(첫 실행) `first_day`부터다. 기록이 있으면 `first_day`는 보지 않는다. 시작이 어제보다 늦으면 공시는 부르지 않는다. 오늘은 받지 않는다. 오늘 공시는 아직 들어오는 중이고 어차피 내일 0시에야 쓸 수 있다(14.4).
2. **나누기**: 기간을 앞에서부터 `max_days`일(기본 90일, DART가 회사를 정하지 않은 검색을 3개월로 제한함) 이하의 구간으로 나눠 차례로 `list_disclosures(구간 첫날, 구간 끝날)`을 부른다. 법인구분은 주지 않고 전체를 받는다.
3. **구간마다 쓰기**: 받으면 [disclosure_row](../../../src/roboframework/collector/disclosures.py#disclosure_row)`(item, received_at)`로 행을 만들어(`market`은 `corp_class`의 이름, `available_at`은 `Disclosure.available_at`, `received_at`은 받은 때) `DisclosureStore.add`로 저장하고, 그다음 구간의 모든 날(공시가 없는 날 포함)을 `DisclosureDayLog.put`으로 적는다. 저장 뒤 기록 차례라, 그 사이에 멈추면 다음 실행이 그 구간을 다시 받고 중복 없이 더한다.
4. **고유번호 목록**: 공시를 다 받은 뒤, 가장 늦게 받은 목록이 `corp_code_every`보다 오래되었거나 없으면 `get_corp_codes()`로 받아 [corp_code_row](../../../src/roboframework/collector/disclosures.py#corp_code_row)로 바꿔 `today`의 목록으로 쓴다. 날마다 받지 않는 까닭은 하루 약 3MB(어림)의 파일이 날마다 쌓이고, 쓰는 곳(회사 찾기)에 일주일 묵은 목록이면 되기 때문이다.
5. 이번 실행의 DART 호출 수(`source.calls`의 늘어난 만큼)를 `CallCountLog`의 `dart`에 `today`로 더한다. 멈출 때도 더한다.

실패([8절](#8-실패-처리)의 [FailureGuard](#85-failureguard)):

- 수집 단계 이름은 공시 목록이 `dart_disclosure`, 고유번호 목록이 `dart_corp_code`다.
- **한도**(`DartLimitError`, `DAILY_LIMIT`): 바로 멈추고(`CollectionStopped`) 알린다. 멈춘 구간은 기록하지 않았으므로 다음 실행이 그 구간부터 받는다. `FailureGuard`가 다음 날 0시(한국)를 다시 시작할 때로 적어, 그 전의 실행은 부르지 않고 멈춘다. 그래서 한도에 걸린 날은 그 뒤로 그날 다시 부르지 않고, 다음 날 첫 실행이 이어 받는다. 구간 하나가 길면(90일 약 600쪽) 한도에 걸린 구간의 받은 쪽은 버려진다. 첫 실행의 전체 기간(2020년부터 약 7년)은 어림 1만 3천 번이라([14.7](#147-확인한-것)) 한도(일반 2만 번) 안에서 하루나 이틀이면 끝난다.
- 인증(`AUTH`), 거절(`error1.html`, 8.1), 형식 오류(`MALFORMED`), 저장소 실패는 바로 멈추고, 일시 오류는 8.1대로 다시 시도한 뒤 멈춘다. 멈추면 그때까지 기록한 구간은 남는다.
- **`NOT_READY`**(받는 동안 총 건수가 바뀜): 그 구간을 한 번 더 부른다. 또 그러면 이번 실행을 거기서 끝내고 `not_ready=True`인 결과를 돌려준다(멈춤이 아니다). 다음 실행이 그 구간부터 받는다.
- 공시 목록이 멈추면 고유번호 목록은 부르지 않는다.

[DisclosureCollection](../../../src/roboframework/collector/disclosures.py#DisclosureCollection): `start`, `end`(이번에 받으려던 기간, 없으면 `None`), `days`(이번에 적은 `DisclosureDay`의 튜플), `received`, `added`(합), `requests`(이번 실행의 HTTP 요청 수), `corp_codes`(받은 회사 수, 받지 않았으면 `None`), `not_ready`.

### 14.6 수집 서비스가 부를 함수

[collect_disclosures](../../../src/roboframework/collector/disclosures.py#collect_disclosures)`(data_dir, today: date, *, source=None, start=None, on_stop=None, corp_code_every=timedelta(days=7)) -> DisclosureCollection`. `source`가 없으면 `DartDisclosureSource.from_env()`(키 `DART_API_KEY`)이고, `start`가 없으면 [DISCLOSURE_FIRST_DAY](../../../src/roboframework/collector/disclosures.py#DISCLOSURE_FIRST_DAY)다. `DisclosureCollector(...).collect(today)`를 부른다.

- 첫 실행의 기본 시작일 `DISCLOSURE_FIRST_DAY`는 **2020-01-02**다. 백테스트 자료(원주가 일봉, [9.2](#92-원주가))가 시작하는 날과 같게 두어, 백테스트의 모든 날에 공시가 있게 한다.
- 수집 서비스는 단계 이름 `disclosures`로 하루 한 번 부른다. 시각은 0시 뒤면 언제든 되지만(전날까지를 받는다), 아침 목표(07:30) 전에 끝나게 새벽(예: 06:00)을 권한다. 하루치는 HTTP 열 번 안팎이다. 서비스 쪽 일은 [배포 설계](Deploy.md)가 정한다.

### 14.7 확인한 것

2026-12-24에 리드의 허락으로 실제 키로 한 번 돌렸다(`collect_disclosures(임시 폴더, 2026-12-24, start=2026-12-17, corp_code_every=None)`, 고유번호 목록은 받지 않음).

- 2026-12-17~2026-12-23(7일)을 구간 하나로 받았다. HTTP 요청 37번(100건씩), 3,625건, 중복 없이 모두 저장했다.
- 날짜별 건수: 12-17 915, 12-18 715, 12-19(토) 0, 12-20(일) 0, 12-21 541, 12-22 750, 12-23 704. 주말은 파일 없이 받은 기록에만 0건으로 남았다.
- 법인구분별: KOSPI 1,165, KOSDAQ 1,114, KONEX 26, OTHER 1,320.
- 파일 크기: 평일 하루 약 20~27KB(zstd), 5일 합 118,537바이트. 한 해(약 250일) 약 6MB로 본다. 받은 기록 JSON은 814바이트다.
- 그래서 첫 실행(2020-01-02부터 약 7년, 약 127만 건)은 약 1만 3천 번의 요청으로 어림한다. 고유번호 목록 파일의 크기는 아직 재지 않았다(하루 약 3MB는 어림).

## 15. 장중 감시

장중에 보유 종목과 지수를 지켜보다가 급락, 하한가, 거래정지, 시세 끊김을 찾아 **알릴 사건**을 만든다(S12). 알리기만 하고 주문하거나 매매를 멈추지 않는다. 장중 긴급 매도는 고도화(M10)의 일이다(E861). 텔레그램으로 보내기와 서비스에 잇기는 수집 서비스(infra)가 한다. 새 웹소켓 연결을 열지 않는다. 실시간 장중 수집기와 같은 [RealtimeSessions](#134-세션-나눠-쓰기)에 듣는 쪽으로 붙어 이미 받는 체결·지수를 본다.

### 15.1 들어오는 것

[IntradayWatcher](../../../src/roboframework/collector/intraday_watch.py#IntradayWatcher)는 공급원을 부르지 않고, 부르는 쪽이 넘긴 관측만 본다. 그래서 규칙은 시각과 값만으로 정해지는 순수한 계산이다.

| 관측 | 메서드 | 어디서 오나 |
| --- | --- | --- |
| 종목의 체결 | `observe_trade(symbol, at, price, change=None)` | 실시간 체결(`Trade`, `change`는 전일 대비이고 부호가 있다, [Connectors 6.4](Connectors.md#64-한국투자증권-실시간-시세)). 1분봉의 종가를 넣어도 된다(`change` 없이). |
| 지수 값 | `observe_index(index, at, value)` | 실시간 지수(`IndexTick`, 실전 세션만) |
| 거래정지 여부 | `observe_halt(symbol, at, halted)` | 부르는 쪽이 아는 거래정지 상태(15.6) |
| 그 밖의 사건 | `listen(environment, event)` | `RealtimeSessions.add_listener`에 그대로 넣는다. `Trade`, `IndexTick`은 위로 넘기고, 모든 사건(호가 포함)은 "시세가 오고 있다"는 표시로 센다. |

- 만들기: `IntradayWatcher(*, data_dir, rules=None, clock=None)`. `clock`은 아래 `day`의 기본값(오늘, 서울)을 정하는 시계이고 기본은 지금 시각이다.
- `at`은 시간대가 있어야 한다. 날짜(서울)가 바뀌면 그날의 상태(5분 창, 기준가, 받은 때, 중복 막기 기록)를 새로 읽고, **전날 종가·하한가·지수 종가 가운데 새 날보다 이른 날의 값을 비운다.** 그날 값이 다시 들어올 때까지 그 값이 필요한 판정(체결에 `change`가 없을 때의 하루 대비, 넘겨받은 하한가, 지수의 하루 대비)은 하지 않고 `NO_REFERENCE`를 낸다. 지난 날의 종가로 판정하면 하루 대비가 하루 어긋나기 때문이다.
- `set_holdings(symbols, *, previous_closes=None, limit_downs=None, day=None)`: 지켜볼 보유 종목을 바꾼다. `previous_closes`와 `limit_downs`는 `day`(기본은 `clock`의 오늘) 하루에 쓰는 값이다. 감시기의 지금 날보다 늦은 날의 값(예: 전날 밤에 넘긴 다음 날 값)은 그날이 될 때까지 쓰지 않고 남겨 둔다. 지금 날보다 이른 날의 값은 바로 버린다. 보유 종목은 부르는 쪽(모의 계좌 잔고)이 넘긴다. 빠진 종목은 더 알리지 않고, 같은 날 다시 들어오면 그날 이미 알린 것은 다시 알리지 않는다(기록이 남아 있다). `previous_closes`는 종목별 전날 종가, `limit_downs`는 종목별 그날 하한가(알면)다.
- `observe_rejection(environment, channel, key, at)`: 등록이 거부되었다(13.4). 지수(`RealtimeChannel.INDEX`, `key`는 `KOSPI`·`KOSPI200`)와 보유 종목의 체결(`RealtimeChannel.TRADE`, `key`가 보유 종목)만 모으고 나머지는 넘긴다. 수집기가 `rejections()`에서 새로 생긴 것을 넘긴다.
- `set_sessions(environments, *, symbols=None)`: 사건이 와야 할 실시간 세션(`KisEnvironment`)과, 알면 종목 코드별로 그 체결을 받는 세션(`Mapping[str, KisEnvironment]`). 수집기(13.6)가 그날 등록이 있는 세션과 체결 등록의 세션으로 부른다. 부르지 않으면 `SESSION_STALE`을 보지 않는다. `symbols`는 `SYMBOL_STALE`을 거를 때(15.5) 쓴다.
- 날: 감시기의 날은 감시기의 `clock`(한국 시간)으로만 정한다. 관측의 날짜로는 날을 넘기지 않는다. 그 날과 날짜가 다른 관측(앞선 날과 앞날 모두. 체결, 지수, 호가, 거래정지, 등록 거부)은 상태를 바꾸지 않고 넘기며 `other_day`(속성)에 센다. 그래서 09:10에 다음 날 날짜의 체결 하나가 섞여도 그날의 급락 알림이 그대로 난다. `check(now)`의 `now`가 그 날이 아니면 끊김을 보지 않고 앞서 생긴 사건과 다시 낼 사건만 돌려준다. 시계가 다른 날로 갔다 돌아오면 떠날 때의 그날 상태(마지막 사건, 세션별 마지막 사건, 모아 둔 거부와 알린 이름, 종목의 그날 값)를 다시 이어 쓴다(앞뒤 7일 안의 날만 남긴다). 알린 수는 날마다 기록에서 다시 읽는다.
- `set_index_closes(closes, *, day=None)`: 지수별 전날 종가. `day`의 뜻은 `set_holdings`와 같다. [IndexCloseStore](#72-지수-종가)에서 읽어 넘긴다.
- [previous_closes](../../../src/roboframework/collector/intraday_watch.py#previous_closes)`(data_dir, symbols, day) -> dict[str, Decimal]`과 [previous_index_closes](../../../src/roboframework/collector/intraday_watch.py#previous_index_closes)`(data_dir, day) -> dict[str, Decimal]`: 원주가 저장소(임시 포함, [6.7](#67-임시-원주가))와 지수 종가 저장소에서 `day`보다 이른 마지막 날의 종가를 읽는 도움 함수다. 14일 안에 없으면 그 종목은 넣지 않는다.

### 15.2 규칙과 처음 값

[WatchRules](../../../src/roboframework/collector/intraday_watch.py#WatchRules)로 모두 바꿀 수 있다. 비율은 `Decimal`이고 음수다(예: `-0.07`은 -7%).

| 사건 종류 | 규칙 | 처음 값 |
| --- | --- | --- |
| `STOCK_DAY_DROP` | 종목의 체결가가 기준가 대비 단계 이하 | `stock_day_steps=(-0.07, -0.15)` |
| `STOCK_FAST_DROP` | 종목의 체결가가 최근 창 안의 가장 높은 체결가 대비 단계 이하. 가장 높은 값은 단조 deque(창 안에서 값이 줄어드는 차례의 체결만 남김)로 구해, 체결이 아주 많은 종목에서도 체결 하나에 드는 일이 평균 상수 시간이다. `listen`이 수신 스레드를 늦추지 않게 하기 위해서다. | `stock_fast_steps=(-0.03,)`, `fast_window=5분` |
| `INDEX_DAY_DROP` | 지수 값이 전날 종가 대비 단계 이하 | `index_day_steps=(-0.02, -0.04)` |
| `LIMIT_DOWN` | 종목의 체결가가 그날 하한가 이하 | `limit_down=True` |
| `HALTED` | 거래정지로 관측됨 | `halted=True` |
| `FEED_STALE` | 정규장 안에서 어떤 실시간 사건도 `feed_stale_after` 동안 오지 않음 | `feed_stale_after=2분` |
| `FEED_RESUMED` | `FEED_STALE` 뒤에 사건이 다시 옴 | |
| `SESSION_STALE` | 정규장 안에서 `set_sessions`로 받은 세션 하나(`key`는 `LIVE`, `PAPER`)의 사건이 `session_stale_after` 동안 오지 않는데 다른 세션은 받고 있음. 모든 세션이 조용하면 `FEED_STALE`만 내고 이것은 내지 않는다(두 번 보내지 않음) | `session_stale_after=10분` |
| `SESSION_RESUMED` | `SESSION_STALE` 뒤에 그 세션의 사건이 다시 옴 | |
| `SUBSCRIPTION_REJECTED` | 지수나 보유 종목 체결의 실시간 등록이 거부됨. `key`는 `index`(지수) 또는 `holdings`(보유 종목)이고, `symbols`(지수 이름이나 종목 코드, 정렬)에 그 묶음에서 아직 알리지 않은 이름만 모아 낸다. 처음에는 그때까지 거부된 것을 모두 담고, 같은 날 뒤늦게 새로 거부된 이름이 생기면 그 이름만 담아 다시 낸다(`event_id`의 수가 하나씩 는다). 이미 알린 이름은 다시 알리지 않으며, 다시 켠 뒤에도 그날 기록의 사건(`events`)에서 알린 이름을 읽어 같다. `since`는 담은 이름의 첫 거부 때, `at`은 낸 때다. 정규장 앞(08:30~09:00)의 거부는 모아 두었다가 `session_open`(09:00)이 지난 첫 `check`에 낸다 | |
| `SYMBOL_STALE` | 정규장 안에서 보유 종목의 체결이 `symbol_stale_after` 동안 없음. 같은 까닭을 이미 알리는 것이 있으면 종목마다 또 내지 않는다(15.5) | `symbol_stale_after=10분` |
| `NO_REFERENCE` | 기준가(종목)나 전날 종가(지수)를 몰라 하루 대비 규칙을 볼 수 없음 | |
| (다시 내기) | 돌려준 사건에 확인이 오지 않으면 다시 냄(15.4) | `resend_after=1분` |

- **기준가**: 체결에 `change`가 있으면 `price - change`다. 이것이 거래소의 그날 기준가라서 권리락·분할 날에도 맞는다. `change`가 없으면 `previous_closes`의 전날 종가다. 둘 다 없으면 `NO_REFERENCE`이고, 5분 규칙·하한가(하한가를 넘겨받았으면)·거래정지는 그대로 본다.
- **지수의 전날 종가**: `set_index_closes`의 값만 쓴다. `IndexTick.change`의 부호는 아직 확인하지 않았기 때문이다(15.7).
- **하한가**: `limit_downs`에 있으면 그 값이다. 없으면 기준가로 어림한다([estimate_limit_down](../../../src/roboframework/collector/intraday_watch.py#estimate_limit_down)`(reference) -> Decimal`). 기준가 × 0.7을 그 가격대의 호가 단위로 올림한 값이다(호가 단위: 2,000원 미만 1원, 5,000원 미만 5원, 2만 원 미만 10원, 5만 원 미만 50원, 20만 원 미만 100원, 50만 원 미만 500원, 그 위 1,000원. 2023-01-25부터의 주식 표). 어림이다. 레버리지 ETF처럼 가격제한폭이 30%가 아닌 종목이나 ETF의 호가 단위에는 맞지 않으므로, 정확히 하려면 부르는 쪽이 하한가(국내주식기간별시세 `output1`의 `stck_llam`, 15.8)를 넘긴다.
- 단계 판정: 비율이 단계 이하인 단계 가운데 가장 깊은 것이 그 사건의 단계다. 단계는 만들 때 0보다 작은지 보고 깊어지는 차례로 정렬한다. 단계가 비었으면 그 규칙을 끈다.
- 정규장: 시세 끊김(`FEED_STALE`, `SESSION_STALE`, `SYMBOL_STALE`)은 거래일 달력의 `session_open`(보통 09:00)+`start_grace`(5분)부터 `session_close`(15:30)까지만 본다. 시세 수집을 개장 전에 시작해도 개장과 유예 시간은 달력으로 정한다. 감시를 시작한 때(첫 `check`)가 그보다 늦으면 그때부터 잰다. 가격 규칙은 받은 체결이면 언제든 본다(동시호가의 예상 체결은 실시간 체결에 오지 않는다).

### 15.3 사건 모양

[WatchEvent](../../../src/roboframework/collector/intraday_watch.py#WatchEvent): `kind`([WatchKind](../../../src/roboframework/collector/intraday_watch.py#WatchKind)), `key`(종목 코드, 지수 이름, 시세 끊김은 `feed`, 세션 끊김은 `LIVE`·`PAPER`, 등록 거부는 `index`·`holdings`), `at`(관측 시각, 끊김은 확인한 시각), `value`(체결가·지수 값, 없으면 `None`), `reference`(비교한 값: 기준가, 전날 종가, 창 안의 가장 높은 값, 하한가, 마지막으로 받은 때는 없음), `change`(비율, 없으면 `None`), `level`(걸린 단계, 없으면 `None`), `since`(끊김의 마지막으로 받은 때, 등록 거부의 첫 거부 때, 그 밖은 `None`), `symbols`(등록 거부의 지수 이름이나 종목 코드들, 그 밖은 빈 튜플. 기록에는 비지 않을 때만 적는다), `event_id`(사건 번호 `<YYYY-MM-DD>|<kind>|<key>|<수>`, 그날 그 열쇠의 몇 번째 사건인지라 같은 사건을 다시 내도 같다. 보내는 쪽은 이것으로 두 번 온 사건을 가려낼 수 있다).

- `text`(속성): 사람이 읽는 한 줄(예: `005930 하루 -7.2% (단계 -7%, 기준가 70,000 → 64,960)`). 알림 문구는 보내는 쪽이 바꿔도 된다.

### 15.4 중복 막기

- 같은 날 같은 `(kind, key)`는 한 번만 알린다. 단계가 있는 종류는 그날 알린 가장 깊은 단계보다 더 깊은 단계로 가면 다시 알린다(예: -7% 다음 -15%). 값이 다시 올랐다가 같은 단계로 내려와도 다시 알리지 않는다.
- `FEED_STALE`은 끊긴 구간마다 한 번, 다시 오면 `FEED_RESUMED` 한 번이다. `SESSION_STALE`과 `SESSION_RESUMED`도 세션마다 같다. 끊김을 푸는 데는 수신 시점에서 해당 끊김 기준보다 최신인 거래소 시각을 가진 사건을 쓴다. 오래 밀려 도착했거나 더 먼저 발생한 사건은 복구로 알리지 않는다. 체결과 지수의 가격 규칙은 거래소 시각을 사용한다.
- **알림은 두 번 가더라도 잃지 않는다**(사용자 결정 E1003).
  1. 규칙에 걸리면 사건을 [IntradayAlertLog](../../../src/roboframework/storage/intraday_alerts.py#IntradayAlertLog)(`marketdata/intraday_alert/<시장>/<연도>/<YYYY-MM-DD>.json`)에 열쇠의 수와 함께 **'아직 보내지 않음'으로 먼저 적고**(한 번의 바꿔치기 쓰기), 그다음 `check`가 돌려줄 목록에 넣는다.
  2. 부르는 쪽은 받은 사건을 텔레그램 보낼 함에 넣은 뒤 `acknowledge(events)`(사건이나 `event_id`의 목록)를 부른다. 그래야 '보냄'이 된다. 모르는 꼴의 번호는 `ValueError`다.
  3. 다시 켜진 감시기는 처음 날을 정할 때 그날과 앞 7일의 기록에서 '보냄'이 아닌 사건을 다음 `check`에서 다시 낸다(같은 `event_id`). 그래서 적은 뒤 꺼져도, 돌려준 뒤 확인 전에 꺼져도 사건은 남고, 대신 두 번 갈 수 있다.
  4. 열쇠의 수는 적을 때 늘어나므로, 확인했든 아니든 규칙이 같은 사건을 다시 만들지는 않는다. 확인된 사건은 다시 내지 않는다.
  - 살아 있는 동안에도: `check`가 돌려준 사건에 `rules.resend_after`(기본 1분) 동안 확인이 오지 않으면, 그 뒤의 `check`가 같은 `event_id`로 다시 낸다. 확인이 올 때까지 `resend_after`마다 되풀이한다. 감시기는 돌려준 것을 기억하므로 날이 바뀌어도 전날의 확인되지 않은 사건을 계속 다시 낸다(E1023).
- 기록의 메서드:
  - `read(market, day) -> dict[str, int]`: 열쇠(`<kind>|<key>`)별 알린 단계 수(단계가 없는 종류는 1, 끊김은 구간 수).
  - `record(market, day, key, count, event_id, content)`: 열쇠의 수와 아직 보내지 않은 사건 하나를 함께 적는다. `count`는 1 이상, 같은 `event_id`를 두 번 적으면 `ValueError`다. `content`는 JSON으로 쓸 수 있는 값이고 저장소는 그 뜻을 모른다(1절).
  - `acknowledge(market, day, event_ids) -> int`: 그 사건들을 보냄으로 바꾸고 바꾼 수를 돌려준다. 모르는 번호는 넘긴다.
  - `events(market, day) -> tuple[AlertRecord, ...]`: 그날 적은 사건 모두를 적은 차례로(보냄 포함). 감시기가 다시 켜질 때 알린 거부 이름을 읽는다.
  - `unsent(market, day) -> tuple[AlertRecord, ...]`: 보냄이 아닌 사건을 적은 차례로. [AlertRecord](../../../src/roboframework/storage/intraday_alerts.py#AlertRecord)는 `event_id`, `content`, `sent`다.
- 적다가 실패하면(`StorageError`, `OSError`) 그 예외를 낸다. 감시는 부르는 쪽이 이어서 다시 부른다.

### 15.5 자료가 끊겼을 때

- 받은 시세가 오래되었으면 값이 멀쩡해 보여도 정상으로 보지 않는다. `check(now) -> tuple[WatchEvent, ...]`을 자주(예: `poll`마다) 부른다. 이 메서드가 그때까지 관측에서 생긴 사건, 끊김 사건, 앞 실행이 확인받지 못한 사건(15.4)을 함께 돌려준다.
- 시세 전체: 마지막 사건(어느 종류든)의 거래소 시각에서 `feed_stale_after`가 지나면 `FEED_STALE`이다. `since`는 그 거래소 시각이다. 마지막 사건보다 새롭고 수신 시점까지의 지연이 기준보다 짧은 사건이 오면 `FEED_RESUMED`다.
- 세션 하나: `set_sessions`로 둘 이상의 세션을 받았으면, 다른 세션은 받는데 한 세션(예: 접속키가 거부된 모의)의 마지막 거래소 시각에서 `session_stale_after`(10분)가 지날 때 `SESSION_STALE`이다. `key`는 그 세션, `since`는 그 세션의 마지막 거래소 시각이다. 그 세션에 마지막 것보다 새롭고 지연이 기준보다 짧은 사건이 오면 `SESSION_RESUMED`다. 수집기가 그날 등록이 있는 세션으로 `set_sessions`를 부른다(13.6). 세션의 등록 종목이 10분 동안 체결도 호가도 없으면 잘못 알릴 수 있으나, 정규장의 등록 41개에서는 드물다.
- 종목 하나: 보유 종목의 체결이 `symbol_stale_after` 동안 없으면 `SYMBOL_STALE`이다. 거래정지일 수도, 등록되지 않았을 수도, 거래가 드문 종목일 수도 있으니 "확인할 수 없음"으로 알린다. 하루 한 번이다. 다만 까닭이 이미 다른 알림에 있으면 종목마다 또 내지 않는다.
  - 등록 거부: 그 종목의 체결 등록이 거부되었고(`observe_rejection`, `SUBSCRIPTION_REJECTED`의 `holdings`) 그 뒤로 체결이 오지 않았으면 내지 않는다. 거부 뒤 체결이 다시 오면 그 체결부터 잰다.
  - `FEED_STALE`이 열려 있으면(났고 아직 `FEED_RESUMED`가 나지 않음) 내지 않는다. 모든 세션이 2분 조용하면 같은 `check`에서 `FEED_STALE`이 먼저 나므로 종목 알림이 앞서지 않는다.
  - 그 종목을 받는 세션(`set_sessions`의 `symbols`로 받은 세션, 없으면 그 종목의 마지막 체결이 온 세션)이 있고 세션이 둘 이상이면, 그 세션의 `SESSION_STALE`이 열려 있을 때 내지 않는다. 그 세션이 지금 `feed_stale_after`(2분) 넘게 조용하고, 그 세션의 마지막 사건이 그 종목의 마지막 체결(또는 잼의 시작)보다 2분 넘게 늦지 않으면 `SESSION_STALE`이 곧(늦어도 2분 안에) 나므로 그때까지만 내지 않는다. 세션의 사건이 그 종목의 마지막 체결 뒤에도 왔으면(예: 모의의 사건이 2~9분마다 옴) 그 종목만의 조용함이라 그대로 알린다.
  - 다시 온 때: `FEED_STALE`이나 그 세션의 `SESSION_STALE`이 났다가 풀린 때(`FEED_RESUMED`, `SESSION_RESUMED`)만 새로 잡는다. 잼의 시작은 그 종목의 마지막 체결, 정규장의 시작(+`start_grace`), 다시 온 때 가운데 가장 늦은 때다. 그래서 숨김에는 끝이 있고, 다시 받기 시작한 뒤에도 그 종목만 조용하면 알린다.
- 끊겼던 동안의 가격 규칙은 되짚지 않는다. 다시 오면 그때의 값으로 본다.

### 15.6 거래정지와 지수를 아는 방법

지금 받는 실시간 자료로 알 수 있는 것과 없는 것이다(KIS 전체 문서 `H0STCNT0`, `reference/api/kis/한국투자증권_오픈API_전체문서_20261216.xlsx`).

- 지수: 실전 세션의 `H0UPCNT0`로 KOSPI, KOSPI200을 받는다. 모의 세션만 있으면 지수가 없어 `INDEX_DAY_DROP`을 볼 수 없다.
- 하한가: `Trade.change_sign`([Connectors 6.4.5](Connectors.md#645-돌려주는-값))에 전일 대비 부호가 생겼다. 감시기는 아직 이 값을 쓰지 않고, 하한가는 15.2처럼 어림하거나 넘겨받는다(`KisMarketDataSource.get_trading_status`의 `lower_limit`, [Connectors 6.1](Connectors.md#61-한국투자증권-시장-데이터)).
- 거래정지: `listen`이 받은 `Trade.halted`(`TRHT_YN`, Connectors 6.4.5)가 `True`면 `observe_halt(symbol, at, True)`로 넘겨 `HALTED`를 낸다(보유 종목만, 하루 한 번). `None`(모름, 옛 자료)은 정상으로 보지 않지만 알리지도 않는다. 거래정지 동안에는 체결이 없으므로 체결로는 정지 직전·재개 뒤만 보인다. 그래서 장중 정지는 `SYMBOL_STALE`(체결 없음)이 알리고, 부르는 쪽이 REST 조회(`get_trading_status`의 `halted`)로 확인해 `observe_halt`에 넘기면 `HALTED`가 된다.

### 15.7 확인하지 않은 것

- `IndexTick.change`(`bstp_nmix_prdy_vrss`)의 부호. 확인되면 지수도 체결처럼 전날 종가를 실시간 값에서 얻을 수 있다.
- 하한가 어림의 반올림 방향과 ETF의 호가 단위.

### 15.8 연결 쪽에 더해진 것

- `Trade.change_sign`, `Trade.halted`(Connectors 6.4.5)와 REST 조회 `KisMarketDataSource.get_trading_status(instrument) -> KisTradingStatus`(`halted`, `upper_limit`, `lower_limit`)가 더해졌다(E984). 근거 자료는 [발췌](../../../reference/api/kis/전체문서_국내주식시세발췌.md)의 주식기본조회 `tr_stop_yn`과 국내주식기간별시세 `output1`의 `stck_llam`이다.
- 감시기가 쓰는 것은 `Trade.halted`뿐이다. REST 조회는 수집 서비스가 보유 종목마다 장 시작 전과 장중 몇 분마다 불러 `observe_halt`와 `set_holdings(limit_downs=…)`로 넘긴다. 보유 종목은 수십 개 이하라 호출이 적다.

### 15.9 수집 서비스가 쓰는 법

장중 수집기([13.6](#136-수집기))가 감시기를 함께 돌린다. 새 웹소켓을 열지 않고, 수집기가 받은 체결·지수·호가를 그대로 감시기에 넘긴다.

- `RealtimeQuoteCollector(..., watcher=None, on_alerts=None, watch_every=timedelta(seconds=5))`. 셋 다 없으면 지금 동작 그대로다.
  - `watcher`: [IntradayWatcher](#151-들어오는-것). 받은 사건마다(저장할 버퍼에 넣은 다음) `watcher.listen`을 부른다. 그날이 아닌 사건도 넘긴다(감시기가 날을 가린다).
  - `on_alerts(events: tuple[WatchEvent, ...])`: 받기 루프에서 `watch_every`마다, 그리고 15시 40분에 끊기 직전에 `watcher.check(now)`를 불러 사건이 있으면 이것에 넘기고, 예외 없이 돌아오면 `watcher.acknowledge(events)`를 부른다. 텔레그램 보낼 함에 넣는 함수를 준다. `watcher` 없이 주면 `ValueError`다. `on_alerts`가 없으면 수집기는 `check`를 부르지 않는다(부르는 쪽이 따로 부른다).
  - 감시기나 `on_alerts`가 예외를 내면 로그를 남기고 그날 기록의 오류 `watch`로 센 뒤 계속한다. 예외로는 받기, 조각 쓰기, 합치기가 멈추지 않는다(넘기는 일은 저장할 값을 버퍼에 넣은 뒤에 한다). 넘기다 실패한 사건은 확인되지 않았으므로 감시기가 `resend_after` 뒤에 다시 낸다.
  - 다만 감시기와 `on_alerts`는 받기와 **같은 스레드**에서 돈다. 오래 걸리면 그동안 받기와 저장이 늦어진다. 그래서 `on_alerts`는 파일로 된 보낼 함에 넣기처럼 빨리 끝나야 하고, 텔레그램 같은 네트워크를 부르면 안 된다. 보내기는 다른 프로세스나 스레드가 그 함을 읽어 한다. `on_alerts`가 1초를 넘기면 수집기가 경고 로그를 남긴다.
- 보유 종목의 구독: 보유 종목은 [13.5](#135-종목-고르기)에서 목표·거래대금 종목보다 먼저 실전, 그다음 모의 세션에 호가·체결 두 건씩 등록된다. 그래서 따로 더할 것은 없고, 두 세션이 다 차도(약 40종목) 보유 종목이 남으면 그 종목은 체결이 오지 않아 감시기가 `SYMBOL_STALE`로 알린다. 수집기는 체결 구독이 없는 보유 종목을 로그에 남긴다. 장중 감시가 더 많은 종목을 봐야 하면 목표·거래대금 종목을 줄이는 쪽(`live_reserved`)을 먼저 쓴다.
- 서비스가 부를 순서(하루):
  1. 장 시작 전: `watcher = IntradayWatcher(data_dir=…)`, `watcher.set_holdings(보유, previous_closes=previous_closes(data_dir, 보유, 오늘), limit_downs=…)`, `watcher.set_index_closes(previous_index_closes(data_dir, 오늘))`. 하한가와 거래정지는 `get_trading_status`로 받아 넘길 수 있다(15.8).
  2. `RealtimeQuoteCollector(sessions=…, data_dir=…, watcher=watcher, on_alerts=텔레그램_함에_넣기)`를 만들고 `collect_day(holdings=보유, targets=…)`를 부른다. 같은 보유 종목을 감시기와 수집기에 함께 준다.
  3. 장중에 보유 종목이 바뀌면 `watcher.set_holdings`를 다시 부른다(구독은 그날 바꾸지 않는다).
  4. 보내는 쪽은 같은 `event_id`가 다시 오면 걸러도 된다. 다시 켜지면 감시기가 확인되지 않은 사건을 다시 낸다(15.4).

## 16. 2016년부터 채우기

일봉 수집기([9절](#9-일봉-수집기))는 2020-01-02부터 받는다. 지수 예측의 추가학습과 강화학습의 재학습에 쓸 자료를 늘리려고, 그 앞인 2016-01-04부터 2019년 끝까지를 한 번 채운다(I65). 출처는 한국투자증권 하나다([과거 시세 출처](../../../reference/research/과거시세출처.md#3-추천과-다른-선택지)). 공공데이터포털은 2020년 앞이 비어 있고, KRX Open API는 2027-01-29 뒤에 받은 정보를 쓸 수 없기 때문이다. [roboframework.collector.backfill](../../../src/roboframework/collector/backfill.py)과 [roboframework.storage.backfill](../../../src/roboframework/storage/backfill.py)에 있다.

### 16.1 흐름

1. **지수와 CD 91일만**([16.3](#163-지수와-cd-91일)): KOSPI, KOSPI200 종가와 CD 91일 금리를 채운다. 종목 자료가 없어도, 원주가가 한 줄도 없는 데이터 폴더에서도 돈다. 호출이 약 90번이라 1분 안에 끝난다.
2. **종목**([16.4](#164-원주가와-수정주가)): 종목마다 원주가와 수정주가를 받아 2019년까지의 연도 파일에 넣는다. 2020-01-02의 원주가에 있는 종목과, 사람이 넣은 2016~2019년 폐지 종목 목록([16.5](#165-폐지-종목-목록))의 종목이다.
3. 1과 2는 서로 기다리지 않는다. 1만 돌려도 되고, 순서를 바꿔도 된다.

- 지금 있는 2020년부터의 자료는 바꾸지도 다시 쓰지도 않는다. 원주가와 수정주가는 2019년까지의 연도 파일만 쓴다. 지수 종가와 금리는 파일 하나가 전체 기간이라([7.2](#72-지수-종가)) 파일은 다시 쓰지만 2020-01-01 뒤의 값은 넘기지 않으므로 그대로다. 공급원이 기간 밖의 날을 주어도 버린다.
- 일봉 수집기는 앞쪽 자료를 보지 않는다. 종목 목록과 기간을 원주가에서 정할 때 2020-01-02부터만 센다([6.3](#63-원주가)의 `listed_ranges(market, start=…)`, [9.3](#93-지수-종가와-증권그룹), [9.4](#94-수정주가)). 그래서 채운 뒤에도 일봉 수집기가 모든 종목의 수정주가를 2016년부터 다시 받는 일(약 13만 회)이 생기지 않는다.

### 16.2 시작일

- [BACKFILL_FIRST_DAY](../../../src/roboframework/storage/backfill.py#BACKFILL_FIRST_DAY)는 2016-01-04(2016년 첫 거래일)다. [Backfiller](#163-지수와-cd-91일)의 `first_day`와 명령의 `--first-day`로 바꾼다. 2019-12-31보다 늦으면 `ValueError`다.
- 앞당기면 진행 기록([16.6](#166-표시와-진행))의 첫날보다 이른 기간만 새로 받는다. 지수는 새 첫날부터 다시 받고(호출이 적다), 종목은 진행 기록의 첫날이 새 첫날보다 늦은 종목을 다시 받는다.
- 끝은 늘 2019-12-31이다. 2020년부터는 일봉 수집기의 몫이다.

### 16.3 지수와 CD 91일

[Backfiller](../../../src/roboframework/collector/backfill.py#Backfiller)`(*, data_dir, clock=None, sleep=None, on_stop=None, first_day=BACKFILL_FIRST_DAY, window=BackfillWindow(), flush_every=100)`. `clock`, `sleep`, `on_stop`은 [5.2](#52-만들기)와 같다. `flush_every`가 1보다 작으면 `ValueError`다.

`backfill_indexes(source: IndexHistorySource) -> IndexBackfillResult`는 KOSPI(`get_kospi_closes`), KOSPI200(`get_kospi200_closes`), CD 91일(`get_cd91_rates`)을 첫날부터 2019-12-31까지 받아 [7.2](#72-지수-종가)의 `"KOSPI"`, `"KOSPI200"`, `"CD91"`에 더한다. [IndexHistorySource](../../../src/roboframework/collector/backfill.py#IndexHistorySource)는 이 세 메서드만 적은 `Protocol`이다(`KisMarketDataSource`가 맞다).

- 공급원이 나눠 부르는 창(지수 달력 50일, 금리 60일, [Connectors 6.1.11](Connectors.md#6111-지수-일별-종가))과 같은 크기로 기간을 나눠 오랜 창부터 부르고, 창 하나를 받으면 바로 저장하고 진행을 적는다. 그래서 끊겨도 받은 창은 다시 부르지 않는다.
- 실패는 [FailureGuard](#85-failureguard)가 수집 단계 `backfill_index`로 처리한다. 창 하나가 실패로 끝나면 `CollectionStopped`를 내고, 다음 실행이 그 창부터 잇는다.
- KOSPI·KOSPI200의 마지막 창이 평일 7일 이하로 짧으면, 받은 날과 겹치게 앞으로 넓혀(창 크기만큼, 첫날 앞으로는 넓히지 않음) 묻는다. 짧은 창은 빈 답이 휴장인지 가려낼 수 없기 때문이다. 겹친 날은 같은 값을 다시 쓰고 새로 저장한 날로 세지 않는다. 호출 수는 그대로다.
- KOSPI·KOSPI200의 창이 평일을 7일보다 많이 담는데 값이 하나도 없으면 받음으로 적지 않는다. 코드 `EMPTY_WINDOW`인 `MALFORMED`로 멈추고 진행은 그 앞 창에 둔다. 2016~2019년의 가장 긴 휴장(2017-10-02~10-09)이 평일 6일이라, 그보다 긴 빈 창은 공급원의 빈 답이다. 다음 실행은 그 창부터 다시 묻는다.
- 금리는 값이 없는 날이 있어도 실패가 아니다([9.5](#95-cd-91일-금리)). 빈 창도 받음으로 적는다.
- 끝까지 마치면 첫날부터 2019-12-31까지 KOSPI와 KOSPI200 가운데 한쪽에만 있는 날을 경고 로그와 결과의 `mismatched_days`로 알린다. 두 지수는 같은 날 열리므로 그런 날은 공급원이 하루를 빠뜨린 것이다. 고치지 않고 알리기만 한다.
- [IndexBackfillResult](../../../src/roboframework/collector/backfill.py#IndexBackfillResult): `added: dict[str, tuple[date, ...]]`(이름별 새로 저장한 날), `finished: bool`(세 이름을 모두 2019-12-31까지 받았으면 참), `mismatched_days: tuple[date, ...]`(위). 도는 때가 끝나 멈췄으면([16.7](#167-도는-때와-이어-받기)) `finished`가 거짓이다.

### 16.4 원주가와 수정주가

`backfill_stocks(source: StockHistorySource) -> StockBackfillResult`. [StockHistorySource](../../../src/roboframework/collector/backfill.py#StockHistorySource)는 `get_daily_records`(수정주가), `get_raw_daily_records`(원주가), `get_security_group`을 적은 `Protocol`이다. 원주가 조회는 연결 쪽에 아직 없다([16.9](#169-연결-쪽에-필요한-것)).

받을 종목:

- 2020-01-02의 원주가에 있는 종목(주식과 ETF). 그날 원주가가 없으면 `ValueError`로 멈추고 아무것도 받지 않는다. 그날 상장된 종목만 2020년 앞의 시세가 있을 수 있기 때문이다. 2020-01-02 뒤에 상장한 종목은 앞쪽 시세가 없으므로 묻지 않는다.
- 폐지 종목 목록의 종목 가운데 폐지일이 첫날부터 2020-01-01 사이이고 위에 없는 종목. 그 종목은 폐지일까지만 묻는다.

종목마다 다음과 같이 한다. 종목 코드 순서이고, 전에 실패한 종목은 [8.6](#86-실패한-것의-차례)대로 뒤로 간다.

1. 원주가를 첫날부터 2019-12-31(폐지 종목은 폐지일)까지 달력 100일 창으로 받는다.
2. 수정주가를 첫날부터 받는다. 2020-01-02에 있던 종목은 저장된 수정주가 가운데 2020-01-02부터 31일 안의 첫 거래일(겹친 날)까지 받는다.
3. 겹친 날의 받은 봉과 저장된 봉이 같으면 2019년까지의 날을 수정주가 저장소에 `update`로 더한다. 다르거나, 겹친 날이 없거나(그 31일에 저장된 수정주가가 없음), 받은 것에 그날이 없으면 수정 기준이 같은지 알 수 없으므로 수정주가는 쓰지 않고 `UNCHECKED`로 적는다. 이어 붙여 없던 급등락을 만들지 않기 위해서다. 원주가는 수정 기준이 없으므로 쓴다. 폐지 종목은 저장된 2020년 값이 없어 겹쳐 보지 않는다.
4. 원주가와 수정주가가 모두 비었으면 `EMPTY`로 적고 아무것도 쓰지 않는다.
5. 폐지 종목은 증권그룹을 모르면 받아 [7.1](#71-증권그룹)에 더한다. 백테스트가 그 종목이 주권인지 가리게 하기 위해서다. 2020-01-02에 있던 종목은 일봉 수집기가 이미 받았다.

- 원주가 조회의 기록은 `adjusted`가 거짓, 수정주가 조회의 기록은 참이어야 한다([Connectors 6.1.9](Connectors.md#619-일봉과-락-구분분할-비율)). 아니면 코드 `WRONG_PRICE_KIND`인 `MALFORMED`로 멈춘다. 다른 가격을 이어 붙이지 않기 위해서다.
- 쓰기 직전에 수정주가 저장소의 잠금 안에서 2020년의 겹친 날을 다시 견준다(`update_matching`). 받는 사이에 매일 수집기가 그 종목을 `replace`했으면 겹친 날의 봉이 달라져 있으므로, 그 종목의 수정주가는 쓰지 않고 `UNCHECKED`로 적는다. 다음 실행이 새 기준으로 다시 받는다.
- 받은 값은 창마다 [check_adjusted_days](#64-수정주가)로 검사한다. 저장할 수 없으면 [9.4](#94-수정주가)처럼 그 종목을 `INSTRUMENT` 실패로 보고 쓰지 않는다.
- `flush_every` 종목마다 원주가([update_backfill](#63-원주가)), 수정주가, 증권그룹, 진행의 순서로 쓴다. 진행을 나중에 써야 멈춰도 받지 않은 것을 받았다고 남기지 않는다.
- 일봉 수집기가 그 종목의 수정 기준이 바뀐 것을 알아 전체 기간을 `replace`하면([9.4](#94-수정주가)) 2020년 앞의 수정주가도 지워진다(원주가는 남는다). 다음 채우기 실행이 이것을 알아 그 종목을 다시 받는다(16.6의 `wrote_adjusted`).
- [StockBackfillResult](../../../src/roboframework/collector/backfill.py#StockBackfillResult): `done`, `empty`, `unchecked`, `failed`(종목의 튜플), `finished: bool`(받을 종목을 모두 마쳤으면 참), `survivors_only: bool`(끝난 뒤의 표시, 16.6).

### 16.5 폐지 종목 목록

2016~2019년에 폐지된 종목 목록은 API로 받을 곳이 없다. 사람이 KRX 정보데이터시스템의 상장폐지현황이나 KIND에서 한 번 내려받는다. 화면에서 사람이 내려받는 것만 약관에 맞다([과거 시세 출처](../../../reference/research/과거시세출처.md#1-출처별-표)). 받은 파일은 손대지 않고 `import-delisted` 명령(16.5.1)으로 넣는다. 아래 모양으로 직접 써 넣어도 된다.

- 자리: `marketdata/delisted/<시장>/delisted.csv`(데이터 폴더 기준).
- 모양: UTF-8 CSV, 첫 줄이 머리글. 열 순서는 상관없다. 아래에 없는 열은 읽지 않는다.

| 열 | 꼭 | 뜻 |
| --- | --- | --- |
| `symbol` | 예 | 6자리 종목 코드 |
| `delisted_on` | 예 | 폐지일 `YYYY-MM-DD` |
| `name` | 아니오 | 회사 이름 |
| `asset_class` | 아니오 | `stock`(기본) 또는 `etf` |
| `market`, `reason` | 아니오 | 시장과 폐지 사유. `import-delisted`가 사람이 보라고 적고, 읽지 않는다 |

```text
symbol,delisted_on,name
051170,2018-06-29,예시회사
```

- [DelistedList](../../../src/roboframework/storage/backfill.py#DelistedList)`(data_dir).read(market) -> DelistedFile | None`. 파일이 없으면 `None`이다. [DelistedFile](../../../src/roboframework/storage/backfill.py#DelistedFile): `entries`([DelistedEntry](../../../src/roboframework/storage/backfill.py#DelistedEntry)의 튜플, 종목 코드 순서: `symbol`, `delisted_on`, `name`, `asset_class`), `sha256`(파일 내용의 해시), `coverage`.
- **덮은 기간.** [DelistedCoverage](../../../src/roboframework/storage/backfill.py#DelistedCoverage): `first_delisted_on`, `last_delisted_on`(목록의 첫·마지막 폐지일), `partial`(2016-01-01~2019-12-31을 다 덮지 못했을 수 있음), `reasons`(그렇게 본 까닭. `partial`이 참일 때만 있다). 같은 폴더의 `delisted.json`에 목록의 해시와 함께 둔다.
  - `delisted.json`이 없으면(손으로 쓴 목록) 첫·마지막 폐지일은 목록에서 구하고 `partial`은 참, 까닭은 `no_coverage_record`다. 사람이 쓴 목록이 그 기간을 다 덮는지 알 수 없기 때문이다.
  - 기록의 해시가 지금 목록과 다르면(넣은 뒤 손으로 고침, 또는 기간 기록을 쓰기 전에 멈춤) `partial`은 참, 까닭은 `list_changed_after_import`다.
  - `partial`이 참인 목록으로는 살아남은 종목만이라는 표시를 지우지 않는다(16.6). 목록의 종목은 그대로 받는다.
- `DelistedList(data_dir).write(market, entries, notes=None, *, coverage, replace=False, now) -> Path | None`: 목록을 위 모양으로 쓰고 `coverage`를 `delisted.json`에 적는다. `notes`는 종목 코드별 `market`, `reason` 값이다. 쓰기 전에 쓸 내용을 `read`와 같은 검사로 읽어 본다. 파일이 이미 있으면 `replace`가 참일 때만 바꾸고, 앞의 것을 `delisted.<now의 YYYYMMDDTHHMMSS>.csv`(와 `.json`)로 옮겨 남긴 뒤 그 CSV의 경로를 돌려준다. 거짓이면 `StorageError`다. 바꿔치기 쓰기(3절)로 목록을 먼저, 기간 기록을 나중에 쓴다. 그 사이에 멈추면 해시가 달라 부분 목록으로 읽힌다.
- `DelistedList(data_dir).copy_from(source_dir, market, *, now) -> bool`: 다른 폴더의 `delisted.csv`와 `delisted.json`을 바이트 그대로 옮긴다(합치기, 16.12). 두 파일이 이미 같거나 다른 폴더에 목록이 없으면 쓰지 않고 거짓을 돌려준다. 다르면 `write`처럼 앞의 것을 남기고 목록을 먼저, 기간 기록을 나중에 쓴 뒤 참을 돌려준다.
- 머리글에 꼭 있는 열이 없거나, 종목 코드가 숫자 6자리가 아니거나, 날짜가 틀리거나, 같은 종목이 두 번 있거나, `asset_class`가 다르면 줄 번호를 넣어 `StorageError`다. 틀린 목록으로 일부만 채우지 않기 위해서다.
- 목록은 `partial`이 거짓이면 그 기간의 **모든** 폐지 종목이라고 본다. 그래서 그런 목록이 있으면 모두 받은 뒤 살아남은 종목만이라는 표시를 지운다(16.6).
- 6자리 코드는 다시 쓰일 수 있다. 목록의 종목이 2020-01-02 원주가에도 있으면 그 종목으로 보고 목록의 줄은 쓰지 않는다. 경고를 로그에 남긴다.
- 종목 채우기를 돌린 뒤 목록을 바꾸면, 다음 `stocks` 실행이 새 목록으로 계획을 다시 세우고 표시의 `delisted_count`, `delisted_sha256`을 새 목록의 것으로 바꾼다(16.6).

#### 16.5.1 받은 파일 그대로 넣기

[read_delisted_download](../../../src/roboframework/collector/delisted_import.py#read_delisted_download)`(paths) -> DelistedImport`가 내려받은 파일 하나 이상을 읽어 한 목록으로 합치고, 명령이 그 결과를 `DelistedList.write`로 쓴다. 화면이 한 번에 조회하는 기간을 줄이면(KRX 정보데이터시스템을 부르는 공개 코드는 2년씩 나눠 부른다) 나눠 받은 파일을 함께 준다.

```text
uv run python -m roboframework.collector.backfill import-delisted <받은 파일> [<받은 파일> …] --data-dir <데이터 폴더> [--replace] [--dry-run]
```

받는 파일:

- KRX 정보데이터시스템의 CSV. 인코딩은 UTF-8(BOM 있어도 됨)을 먼저 보고, 안 되면 EUC-KR(CP949)로 읽는다.
- KIND의 `.xls`. 이름만 엑셀이고 내용은 HTML 표다. 시장 열이 없을 수 있다(아래). 표 가운데 종목 코드 열과 폐지일 열이 있는 첫 표를 읽는다. 인코딩은 CSV와 같다.
- 파일마다 모양과 열을 따로 찾는다. 줄 번호는 `<파일 이름>:<줄>`로 적는다.
- 진짜 엑셀 파일(`.xlsx`의 ZIP, 옛 `.xls`의 OLE)은 읽지 않는다. "CSV로 내려받아라"라는 까닭과 함께 멈춘다. 새 패키지를 더하지 않기 위해서다.

열 찾기: 머리글의 빈칸과 괄호 안의 글을 지운 이름으로 뜻을 찾는다. 앞쪽 10줄 가운데 종목 코드와 폐지일 열이 모두 있는 첫 줄을 머리글로 본다.

| 뜻 | 받는 이름 | 꼭 |
| --- | --- | --- |
| 종목 코드 | `단축코드`, `종목코드`, `코드`(그 밖에 `종목코드`·`단축코드`를 품은 이름. `이전`이 든 이름은 아니다) | 예 |
| 폐지일 | `폐지일`, `폐지일자`, `상장폐지일`, `상장폐지일자`(그 밖에 `폐지일`을 품은 이름) | 예 |
| 이름 | `종목명`, `회사명`, `기업명`, `한글종목명`, `종목약명`, `한글종목약명` | 아니오 |
| 시장 | `시장구분`, `시장`, `시장명` | 아니오 |
| 폐지 사유 | `폐지사유`, `상장폐지사유`, `사유` | 아니오 |
| 증권 구분 | `증권구분`, `증권그룹` | 아니오 |
| 비고 | `비고` | 아니오 |

- 꼭 있는 열을 못 찾으면 못 찾은 뜻과 **본 열 이름**을 모두 적고 멈춘다. 파일은 쓰지 않는다.
- CSV로 읽지 못하면(`csv.Error`, 예: 칸 하나가 너무 김) 파일 이름과 줄, 까닭을 적고 멈춘다.
- 시장 열이 없는 파일은 `--no-market-column`을 줄 때만 받는다. 코넥스를 가리지 못하므로 그 파일은 덮지 못한 까닭 `no_market_column:<파일>`이 되어 표시가 남는다(아래). 이 까닭 하나만은 `--partial` 없이도 받는다.

값 읽기:

- 종목 코드: 엑셀이 숫자로 바꿔 앞자리 0이 사라진 값(`5930`, `5930.0`)은 6자리로 0을 채운다. `A005930`의 `A`를 뗀다. 12자리 표준코드(`KR7005930003`)는 가운데 6자리를 쓴다. 그래도 숫자 6자리가 아니면(신주인수권, 수익증권의 8자리 코드 등) 뺀다.
- 폐지일: `2018-06-29`, `2018/06/29`, `2018.06.29`, `2018. 6. 29`, `2018년 6월 29일`, `20180629`, 뒤에 붙은 시각(`00:00:00`), 엑셀의 날짜 일련번호(2000~2099년 범위의 5자리 수)를 읽는다. 그 밖의 모양은 줄 번호와 값을 적고 멈춘다. 월과 일의 차례가 모호한 모양(`6/29/2018`)은 짐작하지 않는다.

남기는 종목: 지금 데이터의 종목 범위와 같게 한다. 원주가는 KOSPI·KOSDAQ 주식시세(KONEX 뺌)와 ETF다([Connectors 6.2](Connectors.md#62-공공데이터포털-일봉원주가)). 주식시세에는 보통주, 우선주, 스팩, 리츠, 선박투자회사·인프라펀드 같은 투자회사, 외국주권이 모두 있으므로 이것들은 남긴다(백테스트는 증권그룹으로 주권만 고른다, 7.1). 아래 차례로 처음 맞는 까닭 하나로 센다.

| 까닭(요약의 이름) | 뺄 줄 |
| --- | --- |
| `before_2016` | 폐지일이 2016-01-01 앞. 2016-01-01부터는 2020년 뒤의 것도 모두 둔다 |
| `konex` | 시장이 코넥스 |
| `other_market` | 시장 값이 KOSPI(유가증권)·KOSDAQ(코스닥)·KONEX(코넥스)가 아님 |
| `security_type` | 증권 구분이 신주인수권증서·신주인수권증권·수익증권·ETF·ETN·ELW. 주식시세에 없다 |
| `moved_market` | 폐지 사유나 비고에 `이전상장`이 있음. 시장을 옮긴 것은 폐지가 아니다 |
| `not_six_digits` | 종목 코드를 되살려도 숫자 6자리가 아님 |
| `duplicate` | 같은 종목 코드의 줄이 또 있음(아래) |

- 시장 열이 없는 파일(KIND의 표는 시장을 그림으로만 보여 줄 수 있다)은 코넥스를 가리지 못한다. `--no-market-column`이 있을 때만 모두 남기고 `warnings`에 적는다. KRX 정보데이터시스템의 CSV는 시장 열이 있어 가린다.
- 모르는 시장 이름(빈 값 포함)은 파일과 값마다 몇 줄을 뺐는지 `warnings`에도 적는다.

**다 덮었는지.** 일부 기간만 받았거나 잘린 목록으로 표시를 지우지 않기 위해, 남긴 줄로 아래를 본다. 하나라도 맞으면 그 까닭을 `partial_reasons`에 적는다.

| 까닭 | 뜻 |
| --- | --- |
| `no_delisting_in:<해>` | 2016~2019년 가운데 남긴 폐지가 한 건도 없는 해. 해마다 수십 건이 있으므로 그해를 받지 않은 것으로 본다 |
| `no_market:<시장>` | 시장 열이 있는데 남긴 줄의 시장에 KOSPI나 KOSDAQ이 없음. 한 시장만 골라 받은 것으로 본다 |
| `row_limit:<파일>` | 파일 하나의 줄이 정확히 3,000줄(`KIND_ROW_LIMIT`, KIND가 한 번에 내려주는 상한). 잘렸을 수 있다 |
| `no_market_column:<파일>` | 시장 열이 없어 코넥스를 가리지 못함(`--no-market-column`) |

- 까닭이 있으면 `--partial` 없이는 쓰지 않고 1을 돌려준다(`no_market_column`만 있으면 `--no-market-column`으로 받는다). `--partial`을 주면 쓰되 `delisted.json`에 `partial: true`와 까닭을 적어, 종목 채우기가 표시를 지우지 않게 한다(16.6).
- 첫·마지막 폐지일(`first_delisted_on`, `last_delisted_on`)은 남긴 줄의 것이다. 요약과 `delisted.json`, 표시(16.6)에 적는다.
- 같은 종목 코드가 두 번 나오면 요약의 `duplicates`에 코드, 두 줄의 줄 번호·이름·폐지일과 까닭을 적는다. 폐지일이 같으면 같은 줄이 두 번 든 것이고(나눠 받은 기간이 겹친 때도 그렇다), 다르면 코드가 다시 쓰였거나 다시 상장된 뒤 또 폐지된 것이다. 늦은 폐지일의 줄을 남긴다. 그날까지 받으면 앞 기간도 함께 받기 때문이다.

요약: 한 줄 JSON으로 낸다.

| 키 | 뜻 |
| --- | --- |
| `files` | 파일마다 `name`, `format`(`csv` 또는 `html`), `encoding`, `columns`(찾은 뜻별 열 이름), `read_rows` |
| `read_rows` | 모든 파일의 머리글 뒤의 빈 줄이 아닌 줄 수 |
| `kept` | 남긴 줄 수 |
| `dropped` | 까닭별 뺀 줄 수 |
| `per_year` | 폐지 연도별 남긴 종목 수 |
| `duplicates` | 겹친 코드(위) |
| `warnings` | 시장 열 없음, 모르는 시장 이름 |
| `first_delisted_on`, `last_delisted_on` | 남긴 줄의 첫·마지막 폐지일 |
| `partial`, `partial_reasons` | 다 덮지 못했을 수 있는지와 그 까닭(위) |
| `dry_run` | `--dry-run`이면 참 |
| `written` | 쓴 파일의 경로. 쓰지 않았으면 `null` |
| `previous` | `--replace`로 옮겨 남긴 앞의 목록. 없으면 `null` |

- 목록이 이미 있는데 `--replace`가 없으면 요약과 함께 까닭을 `error`에 적고 1을 돌려준다. 파일은 그대로다. `--replace`가 있으면 앞의 목록을 `delisted.<시각>.csv`로 남기고 바꾼다.
- `--dry-run`은 읽고 요약만 내며 아무것도 쓰지 않는다. 목록이 이미 있거나 덮지 못한 까닭이 있어도 0이다.
- 남긴 줄이 없으면 쓰지 않고 1이다. 읽지 못하거나 열을 못 찾거나 날짜가 틀려도 `{"error": …}`와 1이다. 끝까지 쓰면 0이다.
- 모든 줄은 `asset_class`가 `stock`이다. 두 화면 모두 ETF를 싣지 않는다.
- [DelistedImport](../../../src/roboframework/collector/delisted_import.py#DelistedImport): `entries`, `notes`, `files`([DownloadedFile](../../../src/roboframework/collector/delisted_import.py#DownloadedFile): `name`, `format`, `encoding`, `columns`, `read_rows`), `read_rows`, `dropped`, `per_year`, `duplicates`([DuplicateCode](../../../src/roboframework/collector/delisted_import.py#DuplicateCode): `symbol`, `kept`, `dropped`, `reason`), `warnings`, `first_delisted_on`, `last_delisted_on`, `partial_reasons`. `read_delisted_download(paths, *, no_market_column=False)`이다. [KIND_ROW_LIMIT](../../../src/roboframework/collector/delisted_import.py#KIND_ROW_LIMIT)은 3,000이다. 읽을 수 없으면 [DelistedImportError](../../../src/roboframework/collector/delisted_import.py#DelistedImportError)(`ValueError`)다.

#### 16.5.2 사용자가 따라 할 순서

사이트를 자동으로 긁지 않는다(약관). 사람이 화면에서 한 번 내려받는다. 아래 메뉴 이름은 2026-12-25에 검색에 잡힌 공식 화면의 경로로 확인했고 화면을 직접 열어 보지는 못했다. 사이트 개편으로 다를 수 있으니 화면에서 "상장폐지"로 찾는다.

1. 둘 가운데 하나를 고른다. 시장 열이 있어 코넥스를 가릴 수 있는 KRX 정보데이터시스템을 먼저 권한다.
   - KRX 정보데이터시스템 <https://data.krx.co.kr> → 통계 → 이슈 통계 → 상장폐지종목 → **상장폐지종목 현황**. 화면 번호는 `MDCSTAT238`이다(<https://data.krx.co.kr/contents/MDC/STAT/issue/MDCSTAT238.jsp>). 로그인을 요구할 수 있다.
   - KIND <https://kind.krx.co.kr> → 투자유의사항 → 기타사항 → **상장폐지현황**(확인하지 못함. 안내 글에 적힌 경로다). 한 번에 3,000줄까지 내려받힌다고 한다.
2. 시장은 **전체**, 기간은 **2016-01-01 ~ 오늘**로 고르고 조회한다. 기간이 길어 조회가 막히면 2년씩 나눠 받는다. 나눠 받은 파일은 붙이지 않고 명령에 함께 준다.
3. 표의 오른쪽 위 내려받기 버튼에서 **CSV**를 고른다(KRX). KIND는 **엑셀** 버튼으로 받은 `.xls`를 그대로 쓴다. 엑셀로 열어 저장하지 않는다(코드의 앞자리 0이 사라지거나 진짜 엑셀로 바뀐다. 사라진 0은 명령이 되살리지만 진짜 엑셀은 읽지 않는다).
4. 먼저 써 보지 않고 요약을 본다.

   ```text
   uv run python -m roboframework.collector.backfill import-delisted ~/Downloads/상장폐지현황.csv [~/Downloads/상장폐지현황2.csv …] --data-dir <데이터 폴더> --dry-run
   ```

5. 요약의 `per_year`(해마다 수십~백 남짓 종목), `partial_reasons`, `dropped`, `duplicates`, `warnings`를 본다. `partial_reasons`가 있으면 빠진 해나 시장을 다시 받거나, 3,000줄에서 잘렸으면 기간을 나눠 받는다. 괜찮으면 `--dry-run`을 빼고 다시 돌린다. 목록이 이미 있으면 `--replace`를 더한다. KIND 파일처럼 시장 열이 없으면 `--no-market-column`이 있어야 받고, 그때는 살아남은 종목만이라는 표시가 남는다.
6. 그 뒤 종목 채우기(`stocks`, 16.10)를 돌리면 폐지 종목도 받고, 모두 받으면 살아남은 종목만이라는 표시를 지운다(16.6).

### 16.6 표시와 진행

**살아남은 종목만이라는 표시.** [BackfillStatus](../../../src/roboframework/storage/backfill.py#BackfillStatus)를 [BackfillStatusLog](../../../src/roboframework/storage/backfill.py#BackfillStatusLog)`(data_dir)`가 `marketdata/backfill/<시장>/status.json`에 둔다. `read(market) -> BackfillStatus | None`, `write(market, status) -> None`이다.

| 필드 | 뜻 |
| --- | --- |
| `first_day` | 종목을 채운 첫날 |
| `survivors_only` | 참이면 2020년 앞의 종목 자료에 그때 폐지된 종목이 없다 |
| `delisted_count` | 받은 폐지 종목 목록의 줄 수. 목록이 없으면 0 |
| `delisted_sha256` | 그 목록의 해시. 없으면 `None` |
| `listed_shares_from` | 상장주식수가 있는 첫해(2020) |
| `first_delisted_on`, `last_delisted_on` | 목록이 덮은 첫·마지막 폐지일(16.5). 목록이 없으면 `None` |
| `delisted_partial` | 목록이 2016~2019년을 다 덮지 못했을 수 있으면 참(16.5) |

```json
{"version": 1, "first_day": "2016-01-04", "survivors_only": true, "delisted_count": 0, "delisted_sha256": null, "listed_shares_from": 2020, "first_delisted_on": null, "last_delisted_on": null, "delisted_partial": false}
```

- 종목 채우기는 원주가나 수정주가를 한 줄이라도 쓰기 **전에** 이 파일을 `survivors_only: true`로 쓴다. 그래서 표시 없이 앞쪽 종목 자료만 있는 때가 없다.
- 끝까지 마쳤고, 목록이 있고, 목록의 `partial`이 거짓이고(16.5), 목록의 종목이 모두 `DONE`이나 `EMPTY`이면 `survivors_only: false`로 쓴다. 아니면 참으로 둔다.
- 덮은 기간의 세 키가 없는 옛 표시 파일은 첫·마지막 폐지일을 `None`으로 읽는다. 그런 파일의 `survivors_only: false`는 목록이 다 덮는지 보지 않고 지운 것이므로 **참으로** 읽고, 목록이 있었으면(`delisted_count`가 0보다 큼) `delisted_partial`도 참으로 읽는다. 다음 종목 채우기가 지금 규칙으로 다시 쓴다.
- 읽는 쪽: [read_backfill_status](../../../src/roboframework/storage/backfill.py#read_backfill_status)`(data_dir, market) -> BackfillStatus | None`. 백테스트와 실험이 2020-01-02 앞의 종목 시세를 쓸 때는 이것을 읽어 `survivors_only`가 참이면 멈추거나, 살아남은 종목만이라는 것을 결과에 적어야 한다. 그 검사는 백테스트 쪽 몫이다(이 문서는 표시만 둔다). 지수 종가와 금리는 폐지와 상관없으므로 표시가 없다.

**진행.** [BackfillProgressLog](../../../src/roboframework/storage/backfill.py#BackfillProgressLog)`(data_dir)`가 `marketdata/backfill/<시장>/progress.json`에 둔다.

- `read_series(market) -> dict[str, SeriesProgress]`, `update_series(market, name, progress) -> None`. [SeriesProgress](../../../src/roboframework/storage/backfill.py#SeriesProgress): `first_day`, `through`(여기까지 받았다).
- `read_symbols(market) -> dict[str, SymbolProgress]`, `update_symbols(market, records) -> None`. [SymbolProgress](../../../src/roboframework/storage/backfill.py#SymbolProgress): `first_day`, `state`([BackfillState](../../../src/roboframework/storage/backfill.py#BackfillState): `DONE`, `EMPTY`, `UNCHECKED`, `EXCLUDED`), `wrote_adjusted`(2020년 앞의 수정주가를 썼으면 참). `EXCLUDED`는 합치기가 이음매가 어긋나 2020년 앞의 자료를 옮기지 않은 종목이다(16.12). 다시 받지 않고, 살아남은 종목만이라는 표시를 지울 때는 받은 것으로 센다.
- 다시 받는 종목: 진행이 없음, 진행의 첫날이 지금 첫날보다 늦음, `UNCHECKED`, 또는(`EXCLUDED`는 빼고) `wrote_adjusted`인데 수정주가 저장소의 그 종목 첫날([first_days](#64-수정주가))이 2020-01-01 뒤(일봉 수집기의 `replace`가 지웠다).
- 파일을 읽을 수 없으면 `StorageError`로 멈춘다. 진행 파일을 지우면 모두 다시 받는다(같은 값을 다시 쓴다).

### 16.7 도는 때와 이어 받기

- 수집 서비스와 매매가 같은 앱키로 한국투자증권을 부르므로, 그것들이 도는 때를 피한다. [BackfillWindow](../../../src/roboframework/collector/backfill.py#BackfillWindow)`(start=time(23), end=time(7), weekends=True)`: 한국 시각 `start`부터 다음 날 `end`까지와, `weekends`면 토·일 하루 종일이 도는 때다. `allows(now) -> bool`. `start`와 `end`가 같으면 `ValueError`다. 장중 수집(8:30~15:40), 매매, 저녁 일봉과 임시 원주가(장 끝난 뒤~밤)를 비켜 간다.
- 지수의 창마다, 종목마다 부르기 전에 `allows(clock())`를 본다. 거짓이면 받은 것을 저장하고 진행을 적은 뒤 `finished`가 거짓인 결과를 돌려준다. 다음에 다시 부르면 진행에서 잇는다. 처음부터 도는 때가 아니면 아무것도 부르지 않는다.
- 하루 한도는 공지가 없다. `DAILY_LIMIT`으로 멈추면 [8.1](#81-처리표)대로 다음 날 0시 뒤에 잇는다.
- 매일 수집기와 겹쳐 돌아도 같은 파일을 동시에 합쳐 쓰지 않는다([1절](#1-원칙)의 잠금). 지수 파일은 수집기가 2020년부터, 채우기가 2019년까지의 날을 넣지만 파일이 하나라 잠금 없이 겹치면 한쪽 값이 사라진다. 수정주가 연도 파일은 수집기의 `replace`가 모든 연도 파일을 다시 쓰므로 채우기의 `update`와 겹치면 안 된다.
- **수집 이미지를 먼저 새 판으로 바꾼다.** 옛 코드는 이 잠금을 모르고, 종목 채우기 뒤에는 2019년 원주가 파일(상장주식수가 빈 값을 허락하는 열, 16.8)을 읽으면 열이 다르다며 `StorageError`로 멈춘다. 그래서 지수 채우기든 종목 채우기든, 돌리기 전에 수집 서비스의 이미지를 이 코드의 판으로 바꾼다.

### 16.8 상장주식수가 빈 연도

2020년 앞의 상장주식수는 받을 곳이 없어 비워 둔다(한국투자증권 기간별시세의 `lstn_stcn`은 지금 값이다).

- 원주가 저장소의 2019년까지의 연도 파일은 `listed_shares`가 빈 값을 허락하는 열이다(그 밖은 [6.1](#61-열)과 같다). 2020년부터의 파일은 그대로 빈 값이 없다. 앞쪽 채우기는 [update_backfill](#63-원주가)로 그 연도 파일을 쓰고, 상장주식수를 늘 비운다.
- `read_listed_shares`는 빈 날을 넣지 않는다. 그래서 2019년까지만 있는 종목은 결과에 없다.
- 비어 있어 못 쓰는 것:
  - 시가총액과 그것으로 하는 것(시가총액 순위로 종목 고르기, 시가총액 가중, 회전율). 2020년 앞으로는 거래대금(종가 × 거래량)으로 대신하거나 그 기간을 빼야 한다.
  - 상장주식수의 변화로 수정 기준이 바뀐 것을 찾는 신호([6.6](#66-수정주가를-다시-받을-종목-찾기)). 2020년 앞의 수정주가는 겹친 날의 봉 비교(16.4의 3)로만 확인한다.
  - 원주가 ÷ 수정주가의 배율은 쓸 수 있다. 둘 다 있기 때문이다.

### 16.9 연결 쪽에 필요한 것

원주가를 종목마다 받는 조회가 `KisMarketDataSource`에 없다. 국내주식기간별시세(FHKST03010100)를 `FID_ORG_ADJ_PRC=1`(원주가)로 부르는 `get_raw_daily_records(instrument, start: datetime, end: datetime) -> tuple[KisDailyRecord, ...]`가 필요하다. 인자와 반환은 `get_daily_records`와 같고 가격만 원주가다. connectors가 더하기 전까지 종목 채우기 명령은 부르기 전에 까닭을 밝히고 멈춘다. 지수와 CD 91일 채우기는 지금 연결로 된다.

### 16.10 명령

[main](../../../src/roboframework/collector/backfill.py#main)`(argv=None) -> int`. 실전 앱키(`KIS_APP_KEY`, `KIS_APP_SECRET`, 시세 조회만)를 비밀 값에서 이름으로 읽어 `KisMarketDataSource`를 만든다. 주문·계좌 API는 부르지 않는다.

```text
uv run python -m roboframework.collector.backfill indexes --data-dir <데이터 폴더> --token-path <토큰 파일>
uv run python -m roboframework.collector.backfill stocks  --data-dir <데이터 폴더> --token-path <토큰 파일>
```

| 인자 | 기본 | 뜻 |
| --- | --- | --- |
| `indexes` / `stocks` / `merge` / `import-delisted` / `check` | | 지수와 CD 91일만, 종목, 사본에서 합치기([16.12](#1612-사본에서-합치기)), 내려받은 폐지 목록 넣기([16.5.1](#1651-받은-파일-그대로-넣기)), 또는 합치기 전 점검([16.13](#1613-합치기-전-점검)) |
| `<받은 파일> …` | `import-delisted`는 꼭 | 내려받은 상장폐지 목록 파일 하나 이상. 다른 대상에는 주지 않는다 |
| `--replace`, `--dry-run`, `--partial`, `--no-market-column` | | `import-delisted`만. 16.5.1 |
| `--data-dir` | 꼭 | 데이터 폴더(`merge`는 합쳐 넣을 운영 폴더) |
| `--token-path` | `indexes`, `stocks`는 꼭 | 한국투자증권 토큰을 둘 파일. 수집 서비스의 토큰 파일과 따로 둔다 |
| `--source-dir` | `merge`, `check`는 꼭 | 채우기를 돌린 사본 폴더 |
| `--first-day` | `2016-01-04` | 시작일(16.2) |
| `--window` | `23:00-07:00` | 도는 때(16.7). `00:00-23:59`처럼 넓히면 낮에도 돈다 |
| `--no-weekends` | | 토·일 낮에는 돌지 않는다 |
| `--call-interval` | `0.06` | 호출 사이 초. 새 앱키의 처음 3영업일은 0.4([Connectors 6.1.2](Connectors.md#612-http와-호출-간격)) |

- 결과를 한 줄 JSON으로 낸다. 끝까지 마쳤으면 0, 도는 때가 끝나 멈췄으면 3(다시 실행하면 잇는다), 실패로 멈췄으면 1, 종목 채우기를 할 수 없으면(원주가 조회 없음, 2020-01-02 원주가 없음) 2를 돌려준다. 비밀 값에 앱키가 없으면(`SecretNotFoundError`) 키 이름만 담은 한 줄 JSON `{"missing_key": "KIS_APP_SECRET"}`을 내고 2를 돌려준다. 키 값은 내지 않는다. 지수 채우기의 결과 JSON에는 `mismatched_days`가 함께 있다.

### 16.11 호출 수, 시간, 디스크

호출 간격 0.06초에 응답을 더해 초당 약 6건으로 본다(9.4의 첫 받기와 같은 어림).

| 단계 | 호출 수 | 시간 | 디스크 |
| --- | --- | --- | --- |
| 지수와 CD 91일 | KOSPI·KOSPI200 각 약 30, CD 91일 약 25, 모두 약 85 | 1분 안 | 지수 파일마다 약 1,000줄 더, 수십 KB |
| 종목(2020-01-02의 약 2,800종목) | 종목마다 원주가 15창 + 수정주가 15~16창, 약 8.7만 | 약 4시간 | 원주가·수정주가 각 약 280만 줄. 각 연도 파일 약 15~25MB, 모두 약 150~200MB |
| 폐지 종목(목록이 있을 때, 수백 종목) | 종목마다 폐지일까지, 수천 | 수십 분 | 수십 MB |

- 한 밤(23~07시, 8시간)에 다 받는다. 도는 때가 끝나면 멈췄다가 다음 밤에 잇는다.
- 받는 동안 2019년 연도 파일을 `flush_every`(100종목)마다 다시 쓴다. 파일이 커질수록 한 번에 1~2초다.

### 16.12 사본에서 합치기

운영 폴더 대신 사본 폴더에서 채운 뒤, 받은 2016~2019년 자료를 운영 폴더로 옮긴다. [merge_backfill](../../../src/roboframework/storage/backfill.py#merge_backfill)`(source_dir, target_dir, market=Market.KR, *, now=None) -> BackfillMerge`(`now`는 바꾼 폐지 목록을 남기는 이름에 쓰고, 없으면 지금 시각), 명령은 `uv run python -m roboframework.collector.backfill merge --source-dir <사본> --data-dir <운영>`(키를 쓰지 않는다)이다.

1. 쓰기 전에 멈추는 때(`StorageError`, 아무것도 쓰지 않음):
   - 사본에 2019년까지의 원주가, 수정주가, 지수와 금리가 하나도 없다(경로를 잘못 주었거나 채우기를 돌리지 않았다. 0으로 끝내면 합친 줄 안다).
   - 사본에 2020년 앞의 종목 자료가 있는데 표시(16.6)가 없다.
   - 이음매가 어긋난 종목(16.13)이 견준 종목의 1%([SEAM_BLOCKING_SHARE](../../../src/roboframework/storage/backfill_check.py#SEAM_BLOCKING_SHARE), 점검과 같은 상수)를 넘는다. 사본의 수정주가 기준이 통째로 틀렸을 수 있다.
   
   그 다음 표시를 **먼저** 운영 폴더에 쓰되 `survivors_only`를 참으로 쓴다(나머지 필드는 사본의 것). 표시 없는 앞쪽 종목 자료가 운영 폴더에 생기지 않게 하고, 도중에 끊겨도 폐지 종목이 없거나 일부인데 "다 있음"으로 읽히지 않게 하기 위해서다. 운영 폴더가 이미 "다 있음"이어도 같다. 사본의 표시 그대로는 8에서 마지막에 쓴다.
2. 원주가: 2019년까지의 해 파일의 행을 이음매가 어긋난 종목(3의 아래)만 빼고 모두 합친다(`RawDailyBarStore.merge_backfill`의 `exclude`). 원주가는 수정 기준이 없다.
3. 수정주가: 사본에서 첫날이 2020년 앞인 종목마다, 2020-01-01부터 31일 안의 수정주가를 두 폴더에서 견준다. 두 폴더에 모두 있는 거래일이 하나 이상이고 그날들의 봉이 모두 같으면 옮긴다. 두 폴더 모두 그 기간의 값이 없으면(2020년 앞에 폐지) 옮긴다. 그 밖에는 기준이 다르거나 견줄 수 없으므로 그 종목의 수정주가는 옮기지 않고, 경고 로그와 결과의 `mismatched_symbols`로 알린다. 옮기는 것은 2019년까지의 해 파일의 행뿐이다(`AdjustedDailyBarStore.merge_backfill`). 운영 폴더의 값은 수정주가 잠금 안에서 읽고 같은 잠금 안에서 쓴다. 견준 뒤 쓰기 전에 매일 수집기가 배당락 등으로 그 종목을 `replace`하면 옛 기준의 앞쪽 값이 새 기준 옆에 남고 진행은 `DONE`이 되기 때문이다. 잠금 안에서 견주므로 `replace`는 견주기 앞이거나(그러면 다르다고 보고 옮기지 않는다) 쓰기 뒤다(그러면 `replace`가 앞쪽 값을 지우고, 다음 종목 채우기가 첫날을 보고 다시 받는다).
   - 이음매가 어긋난 종목(16.13의 `seam_mismatch`와 같은 셈, 사본의 자료로 본다)은 2020년 앞의 원주가와 수정주가를 **모두** 옮기지 않고, 앞선 합치기로 운영 폴더에 이미 옮긴 그 종목의 2020년 앞 원주가·수정주가 행도 지우고(`drop_backfill`, 결과의 `dropped_symbols`), 진행을 `EXCLUDED`로 적고, 결과의 `excluded_symbols`와 경고 로그로 알린다. 그 종목의 2020년 앞 봉을 백테스트가 그대로 쓰면 이음매에서 가짜 수익이 생기기 때문이다. 비율을 맞추지 않는 까닭: 어긋남이 공급원이 빠뜨린 락(예: 002380의 인적분할 뒤 재상장)인지 틀린 기준인지 자료만으로는 가릴 수 없어, 맞춘 값이 틀릴 수 있다. 그 종목은 진짜 폴더에서 2020년부터만 있다. 원주가도 빼므로 상장 기간을 2020년부터로 본다.
4. 지수와 금리(`KOSPI`, `KOSPI200`, `CD91`): 2019-12-31까지 사본에 있고 운영에 없는 날만 더한다. 운영에 이미 있는 날은 값이 달라도 그대로 둔다.
5. 증권그룹: 운영에 없는 종목의 것만 더한다(폐지 종목).
6. 진행(16.6): 사본의 것을 옮기되, `excluded_symbols`의 종목은 `EXCLUDED`로, `mismatched_symbols`의 종목은 `UNCHECKED`로 적어 운영 폴더에서 종목 채우기를 다시 돌리면 그 종목만 운영의 기준으로 다시 받게 한다.
7. 폐지 목록(16.5): 사본의 `delisted.csv`와 `delisted.json`을 바이트 그대로 옮긴다. 운영 폴더의 것과 같으면 쓰지 않고, 다르면 앞의 것을 `delisted.<시각>.csv/.json`으로 남긴 뒤 바꾼다(16.5의 `write`와 같다). 그래야 합친 뒤 운영 폴더에서 종목 채우기(`stocks`)를 돌려도 같은 목록과 덮은 기간으로 표시를 다시 셈해 되돌아가지 않는다. 사본에 목록이 없으면 운영의 것을 그대로 둔다.
8. 표시: 마지막으로 사본의 표시를 그대로 쓴다. 이 쓰기가 끝나야 `survivors_only`가 거짓일 수 있다.

- 2020년부터의 파일은 바꾸지 않는다. 표시를 빼면 파일마다 원자적으로 바꿔 넣으므로, 어느 자리에서 끊겨도 다시 돌리면 같은 결과에 닿는다. 모든 쓰기는 저장소의 잠금(1절)을 잡으므로 매일 수집기가 도는 중에도 돌릴 수 있다.
- 돌리기 전에 수집 서비스의 이미지를 잠금을 아는 판으로 먼저 바꾼다. 옛 이미지는 잠금을 모르므로 합치기와 겹쳐 쓰면 한쪽의 값이 사라진다.
- 수집 컨테이너와 같은 사용자 번호로 돌린다(예: `docker compose run --rm` 으로 수집 이미지 안에서, 또는 `sudo -u` 로 그 사용자로). 다른 사용자로 돌리면 만든 `.lock`과 해 파일을 수집기가 열지 못해 `StorageError`로 멈춘다(1절).
- 다시 돌려도 결과가 같다. 같은 (종목, 날)의 행을 같은 값으로 바꾸고, 지수는 빠진 날만, 증권그룹은 없는 것만 더하기 때문이다.
- 합치는 동안에는 2020년 앞의 자료를 쓰는 실험(백테스트, 정책 시험)을 돌리지 않는다. 실험은 표시(16.6)를 처음에 한 번 읽으므로, 그 뒤에 합치기가 시작되면 합치기 앞의 자료와 뒤의 자료가 섞여 읽히고, 그 섞임이 결과에 드러나지 않는다.
- 도중에 끊기면(프로세스가 죽거나 `StorageError`) 표시가 "살아남은 종목만"(`survivors_only: true`)으로 남는다. 자료가 일부만 옮겨졌어도 "다 있음"으로 읽히지는 않는다. 같은 `merge` 명령을 한 번 더 돌리면 끝까지 옮기고 마지막에 사본의 표시를 쓴다.
- [BackfillMerge](../../../src/roboframework/storage/backfill.py#BackfillMerge): `raw_years`, `adjusted_years`(합친 해), `adjusted_symbols`(수정주가를 옮긴 종목), `mismatched_symbols`, `excluded_symbols`(이음매가 어긋나 2020년 앞을 옮기지 않은 종목), `dropped_symbols`(그 가운데 운영 폴더에 앞서 옮긴 2020년 앞의 행을 지운 종목), `delisted_copied`(폐지 목록을 바꿨으면 참), `index_added`(이름별 더한 날 수), `groups_added`. 명령은 이것을 한 줄 JSON으로 내고 0을, 실패하면 `{"error": …}`와 1을 돌려준다.

### 16.13 합치기 전 점검

채우기를 마친 사본 폴더를 진짜 폴더에 합치기(16.12) 전에 리드가 돌리는 읽기 전용 점검이다. 어느 폴더에도 쓰지 않고 바깥 API를 부르지 않는다. 사본에 2019년까지의 원주가, 수정주가, KOSPI 종가가 하나도 없으면 합치기(16.12)처럼 실패(종료 코드 2)로 끝난다. [check_backfill](../../../src/roboframework/storage/backfill_check.py#check_backfill)`(source_dir, target_dir, market=Market.KR) -> BackfillCheck`, 명령은 아래다.

```text
uv run python -m roboframework.collector.backfill check --source-dir <채운 폴더> --data-dir <진짜 폴더>
uv run python -m roboframework.collector.backfill check --data-dir <진짜 폴더>
```

- `--source-dir` 없이 돌리면 진짜 폴더의 2020년부터의 자료로 상장주식수 검사(`unadjusted_share_change`, 아래)만 한다.

- 해 파일을 Parquet으로 직접 열고 열 몇 개만 읽어 배열로 셈한다. 종목 2,800개, 1,000거래일(원주가·수정주가 각 약 280만 줄)을 만든 자료에서 약 4초 걸렸다(2026-12-25). 상장주식수 검사는 진짜 폴더의 2020년부터 같은 크기에서 약 3초, 수정주가 기준 견주기(`adjusted_basis_differs`)는 2,800종목의 2020년 첫 달에서 약 2초 걸렸다. 봉 객체를 만들지 않는다.
- 사본의 2019년까지의 원주가·수정주가와 2020년 첫 달의 원주가·수정주가, 지수 종가, 폐지 목록, 표시와 진행을 읽는다. 진짜 폴더는 2020년부터의 해 파일의 해시와, 2020년 첫 31일의 수정주가(`adjusted_basis_differs`)를 본다.
- 날은 봉의 시작 시각을 시장 시간대(KR, UTC+9)의 날짜로 바꾼 것이다.
- 거래일 달력은 사본의 KOSPI 종가가 있는 날이다(16.3). 평일인데 종가가 없는 날을 휴장일로 본다.

볼 것과 합치기를 막는지. 막는 문제가 하나라도 있으면 종료 코드 1, 없으면 0이다. 막는 것은 합친 뒤 고치기 어렵거나, 합치면 백테스트가 틀린 값을 쓰게 되는 것이다. 막지 않는 것은 실제 시장에서도 생기는 일이거나 합치기가 스스로 다루는 것이라 사람이 목록을 보고 판단한다.

| 문제 | 막음 | 뜻 |
| --- | --- | --- |
| `no_status` | 예 | 2020년 앞의 종목 자료가 있는데 표시(16.6)가 없다. 합치기도 거부한다 |
| `unfinished` | 예 | 채울 종목(2020-01-02 원주가의 종목과 폐지 목록의 종목, 16.4) 가운데 진행 기록이 없는 종목. 채우기가 끝나지 않았다 |
| `no_calendar` | 예 | 2020년 앞의 종목 자료가 있는데 사본에 2019년까지의 KOSPI 종가가 없다. 달력이 없어 날을 견줄 수 없다. 지수는 종목과 다른 단계로 채운다. 까닭 글에 돌릴 명령(`backfill indexes --data-dir <채운 폴더> --token-path <토큰 파일>`, 16.10)을 적는다 |
| `days_off_calendar` | 예 | 원주가가 있는데 KOSPI 종가가 없는 날(휴장일에 봉이 있음). 날짜를 잘못 받았다 |
| `missing_trading_days` | 예 | 표시의 첫날부터 2019-12-31까지 KOSPI 종가가 있는데 어느 종목의 원주가도 없는 날 |
| `day_mismatch` | 예 | 같은 종목의 2020년 앞 원주가와 수정주가의 날이 다르다. 진행이 `UNCHECKED`인 종목(수정주가를 쓰지 않음)은 뺀다 |
| `seam_mismatch` | 견준 종목의 1%를 넘을 때만 | 2020-01-02를 잇는 곳의 수정주가 비율이 다르다(아래). 몇 종목뿐이면 목록으로만 알린다. 합치기가 그 종목의 2020년 앞을 옮기지 않는다(16.12) |
| `mostly_empty` | 아니오 | 2020년 앞의 원주가 줄이 20줄 이상이고 그 가운데 봉이 빈 날(거래 없음)이 절반을 넘는 종목. 긴 거래정지에서도 생긴다 |
| `unexplained_jumps` | 아니오 | 하루 변화가 ±30%를 넘는 원주가 봉 가운데 아래의 설명이 없는 것. 첫 거래일 뒤의 큰 움직임, 감자 뒤 재상장처럼 실제로 생기는 일이 있다 |
| `unchecked` | 아니오 | 진행이 `UNCHECKED`인 종목. 합치기는 그 종목의 원주가만 옮기고 진짜 폴더에서 다시 받게 한다(16.12) |
| `unadjusted_share_change` | 아니오 | 상장주식수가 다섯 배 넘게 바뀌었는데(늘거나 줄거나) 그 앞뒤의 수정주가 ÷ 원주가 비율이 그대로다. 긴 정지 중의 병합·감자가 원주가와 수정주가 모두에 빠진 것이다(예: 052670, 2023-07-19 2,080원·29,129,064주 → 2026-02-09 625,000원·19,419주). `--data-dir`의 2020년부터의 원주가·수정주가로 본다. 2020년 앞은 상장주식수가 없어 보지 않는다 |
| `adjusted_basis_differs` | 아니오 | 합치기(16.12의 3)가 수정주가 기준이 달라 옮기지 않고 `UNCHECKED`로 적을 종목. 2020-01-01부터 31일 안의 수정주가를 사본과 진짜 폴더에서 같은 규칙으로 견준다([adjusted_basis_differences](../../../src/roboframework/storage/backfill.py#adjusted_basis_differences)). 그 뒤 진짜 폴더에서 다시 받아야 하는 수를 미리 안다 |
| `later_files_differ` | 아니오 | 2020년부터의 원주가·수정주가 해 파일이 진짜 폴더와 다르다. 매일 수집기가 쓰는 올해 파일과, 수집기가 종목을 바꿔 쓴 수정주가 파일은 대개 다르다. 합치기는 이 파일들을 옮기지 않는다 |

- **하루 변화.** 같은 종목의 거래가 있는 원주가 봉을 날 순서로 이어 종가의 비율이 1.30을 넘거나 0.70보다 작은 봉을 찾는다. 아래 차례로 처음 맞는 설명 하나로 센다.
  - `price_limit`: 원주가와 수정주가의 변화가 모두 ±31%([JUMP_LIMIT](../../../src/roboframework/storage/backfill_check.py#JUMP_LIMIT)) 안이다. 가격제한폭(±30%)의 상하한가가 호가 단위 때문에 30%를 조금 넘은 것이다(실제 복사본에서 설명 없는 470건이 거의 모두 이것이었다).
  - `adjustment`: 같은 두 날의 수정주가 종가 비율은 ±31% 안이다. 액면분할·병합·감자처럼 수정주가가 설명한다.
  - `liquidation`: 폐지 목록에 있는 종목의 마지막 10개 봉 안이다(정리매매는 가격 제한이 없다).
  - `long_halt`: 앞 봉과 31일 넘게 떨어져 있다(긴 정지 뒤 다시 거래).
  - 그 밖은 `unexplained_jumps`다. 설명별 수는 요약의 `counts`에 `jumps_<설명>`으로 낸다.
- **이음매의 수정주가 비율.** 종목마다 2020년 앞의 마지막 날(원주가와 수정주가의 종가가 모두 있는 날)의 수정주가 ÷ 원주가와, 2020년의 첫날(같음, 2020-01-31까지)의 수정주가 ÷ 원주가를 견준다. 수정주가가 하나의 기준이면 두 비율은 그 사이에 락이 없는 한 같다. 차이가 허용폭을 넘고 2020년 첫날의 `ex_code`가 비어 있으면 `seam_mismatch`다. 허용폭은 0.5%([SEAM_TOLERANCE](../../../src/roboframework/storage/backfill_check.py#SEAM_TOLERANCE))와, 두 날의 수정주가와 원주가가 각각 1원 다를 때 비율이 바뀌는 폭(1 ÷ 그 값) 가운데 가장 큰 것이다. 수정주가는 정수 원이라 값싼 종목은 반올림만으로 비율이 흔들린다(예: 096300은 2020-01-02에 원주가 357원, 수정주가 67원이라 1원에 1.5%). 견준 종목 수와 가장 큰 차이를 요약의 `seam`에 낸다. 2020년 앞에 폐지된 종목은 견줄 것이 없어 보지 않는다.
- **상장주식수.** 같은 종목의 상장주식수와 종가가 모두 있는 원주가 봉을 날 순서로 이어, 주식 수가 다섯 배를 넘게 바뀌고, 원주가 종가도 31%(`JUMP_LIMIT`)를 넘게 주식 수와 반대 방향으로 움직인(주식이 줄고 가격이 오름, 또는 그 반대) 곳에서 앞뒤 두 날의 수정주가 ÷ 원주가 비율의 차이가 위의 허용폭 안이면 `unadjusted_share_change`다. 가격이 그대로인 ETF의 설정·환매와 유상증자는 세지 않는다(진짜 폴더에서 158건이 거의 모두 이것이었다). 목록은 주식 수가 바뀐 배수가 큰 것부터 적는다.

요약: 한 줄 JSON으로 낸다.

| 키 | 뜻 |
| --- | --- |
| `blocking` | 합치기를 막는 문제 이름(위 표의 차례). `seam_mismatch`는 견준 종목의 1%를 넘을 때만 든다 |
| `status` | 표시의 `first_day`, `survivors_only`, `delisted_partial`. 표시가 없으면 `null` |
| `per_year` | 해마다 `weekdays`(평일), `trading_days`(KOSPI 종가가 있는 날), `closed_weekdays`(평일 휴장일), `raw_days`, `adjusted_days`(봉 줄이 있는 날), `raw_symbols`, `adjusted_symbols`(종목 수) |
| `counts` | 문제마다 모두 몇 건인지, 하루 변화의 설명별 수 |
| `problems` | 문제마다 앞의 50건([PROBLEM_LIMIT](../../../src/roboframework/storage/backfill_check.py#PROBLEM_LIMIT)). 한 건은 종목 코드나 날짜로 시작하는 한 줄 글이다 |
| `seam` | `checked`(견준 종목 수), `mismatched`(어긋난 종목 수), `max_deviation` |
| `later_files` | `same`, `different`, `only_source`, `only_target`: `daily_raw/2020` 꼴의 이름 |

- [BackfillCheck](../../../src/roboframework/storage/backfill_check.py#BackfillCheck): `blocking`, `status`, `per_year`([YearCount](../../../src/roboframework/storage/backfill_check.py#YearCount)), `counts`, `problems`, `seam_checked`, `seam_max_deviation`, `later_files`. [seam_result](../../../src/roboframework/storage/backfill_check.py#seam_result)`(source_dir, market) -> `[SeamResult](../../../src/roboframework/storage/backfill_check.py#SeamResult)은 견준 종목 수(`checked`)와 이음매가 어긋난 종목(`mismatched`), 막는지(`blocks`)를 돌려준다. 합치기(16.12)가 쓴다. 명령은 이것을 위 모양으로 낸다. 폴더를 읽을 수 없으면 `{"error": …}`와 2를 돌려준다.
- [BLOCKING](../../../src/roboframework/storage/backfill_check.py#BLOCKING)이 막는 문제의 이름들이다.

## 17. 배당 자료

**배당은 참고용으로 저장만 하며 정답, 특성, 백테스트, 보상에 쓰지 않는다(사용자의 결정, I42).** 1·2·3층 모델과 수익률 계산은 지금처럼 가격만 쓴다. 받는 곳은 한국투자증권 예탁원정보(배당일정)이고, 연결은 [외부 연결 설계 6.1.16](Connectors.md#6116-배당일정)의 `get_dividends`를 부르기만 한다. 2016년부터 오고 폐지 종목도 온다([배당 조사의 실제 응답](../../../reference/research/배당조사.md#리드가-실제로-불러-본-것-2026-12-26)). 저장소는 [roboframework.storage.dividends](../../../src/roboframework/storage/dividends.py)에, 채우기와 갱신은 [roboframework.collector.dividends](../../../src/roboframework/collector/dividends.py)에 있다. 운용 중인 수집 서비스의 하루 일에는 아직 넣지 않는다(28~30일의 이미지는 바꾸지 않는다). 지금 있는 자료 폴더는 바꾸지 않고 새 폴더 하나만 쓴다.

- **읽는 길을 섞지 않는다.** [roboframework.storage](../../../src/roboframework/storage/__init__.py)는 이 절의 심볼을 다시 내보내지 않는다. 배당은 `roboframework.storage.dividends`를 이름으로 가져와야만 읽히고, 일봉 저장소(6절)나 백테스트·특성·모델이 쓰는 시세 읽기는 이 파일을 열지 않는다. 시험(10절의 `test_dividends`)이 다시 내보내지 않음과, 백테스트·실험·특성·모델 패키지를 가져와도 이 모듈이 올라오지 않음을 본다. 나중에 쓰기로 정하면 그때 설계를 따로 고친다.

### 17.1 폴더와 파일

| 파일 | 경로(데이터 폴더 기준) |
| --- | --- |
| 배당의 판들 | `marketdata/dividend/<시장>/dividends.parquet` |
| 채우기의 진행 | `marketdata/dividend/<시장>/progress.json` |
| 멈춤과 실패 기록 | 8.3, 8.6의 파일. 수집 단계 이름은 `dividend` |

- 전체가 종목 약 4,000개 × 10년 × 한두 줄이라 수만 줄이다. 그래서 연도나 종목으로 나누지 않고 파일 하나에 둔다. 쓸 때마다 잠금([1절](#1-원칙)의 `write_lock`) 안에서 파일 전체를 바꿔치기로 다시 쓴다.

### 17.2 판과 열

배당 하나는 열쇠 (`symbol`, `record_date`, `kind`, `share_kind_text`)로 가린다. 값이 바뀌면 앞의 판을 지우지 않고 새 판을 더한다. 그래서 어느 시각에 알 수 있던 값을 되짚을 수 있다. 파일의 행 하나가 판 하나다.

| 열 | 타입 | 빈 값 | 뜻 |
| --- | --- | --- | --- |
| `symbol` | string | 없음 | 종목 코드(물은 코드. 우선주는 그 코드) |
| `name` | string | 없음 | 공급원이 준 종목 이름 |
| `record_date` | date32 | 없음 | 기준일 |
| `kind` | string | 공급원이 빈칸(ETF·리츠·펀드의 분배금에 많음) | `결산`, `분기`, `반기`, `중간` |
| `share_kind` | string | 공급원이 빈칸 | `보통`, `우선`(2우선~10우선도 `우선`) |
| `share_kind_text` | string | 없음(빈칸이면 빈 글) | 공급원이 준 주식 종류의 글 그대로 |
| `cash_per_share` | decimal(28, 8) | 공급원이 빈칸 | 주당 현금배당금(원). 그때의 주식 수 기준이다(17.7) |
| `cash_rate_percent` | decimal(28, 8) | 공급원이 빈칸 | 현금배당률(액면가 대비 %) |
| `face_value` | decimal(28, 8) | 공급원이 빈칸 | 그때의 액면가 |
| `stock_rate_percent` | decimal(28, 8) | 공급원이 빈칸 | 주식배당률(%) |
| `pay_date` | date32 | 아직 없음 | 현금배당 지급일 |
| `stock_pay_date` | date32 | 아직 없음 | 주식배당 교부일 |
| `odd_lot_pay_date` | date32 | 아직 없음 | 단주대금 지급일(주식배당의 단주). 공급원의 `odd_pay_date` |
| `withdrawn` | bool | 없음 | 참이면 받은 기간 안인데 공급원의 답에서 사라졌다는 판이다. 값 열은 사라지기 직전 판의 것을 둔다 |
| `received_at` | timestamp(us, UTC) | 없음 | 이 판을 처음 받은 시각 |
| `confirmed_at` | timestamp(us, UTC) | 없음 | 이 판과 같은 값을 마지막으로 받은 시각 |
| `settled_at` | timestamp(us, UTC) | 아직 180일이 지나 받은 적이 없음 | 기준일에서 180일(17.3)이 지난 뒤 이 판을 처음 받은 시각. 한 번 적으면 바꾸지 않는다 |

- 같은 값을 다시 받으면 판을 더하지 않고 마지막 판의 `confirmed_at`을 늦추고, `settled_at`이 비었고 180일이 지났으면 그때를 `settled_at`에 적는다. 판 가운데 이 두 열만 그 자리에서 고친다. 날마다 같은 값을 받아도 줄이 늘지 않는다. 17.3의 '없음'은 `settled_at`으로 정한다.
- 행은 `symbol`, `record_date`, `kind`, `share_kind_text`, `received_at` 순서다.
- [DividendRow](../../../src/roboframework/storage/dividends.py#DividendRow): 받은 값 하나. 위 표의 값 열과 같은 이름이고 `withdrawn`, `received_at`, `confirmed_at`은 없다. 저장소는 공급원의 타입을 모르므로 수집기가 이 행으로 바꿔 넘긴다. 타입이 틀리면 `TypeError`, 값이 틀리면(6자리가 아닌 코드, 음수, 모르는 종류) `ValueError`다. `key`가 열쇠, `undetermined`가 "주당 금액, 현금배당률, 주식배당률이 모두 0이나 빈칸이고 세 지급일이 모두 없음"이다. 값은 공급원이 준 그대로 둔다(종류와 주식 종류가 빈칸이면 빈 값, 주식 종류의 원래 글 `2우선` 등은 `share_kind_text`).
- [DividendVersion](../../../src/roboframework/storage/dividends.py#DividendVersion): 저장된 판 하나. `row`, `withdrawn`, `received_at`, `confirmed_at`, `settled_at`(`received_at` ≤ `settled_at` ≤ `confirmed_at`, 어기면 `ValueError`).

### 17.3 '없음'과 '아직 모름'

아직 정해지지 않은 배당은 금액 0, 지급일 없음으로 온다(삼성전자의 2026-12-31 결산). 지난 해의 배당 없음과 모양이 같다. 그래서 기준일에서 [UNDECIDED_DAYS](../../../src/roboframework/storage/dividends.py#UNDECIDED_DAYS)(180일)가 지난 뒤에도 같은 모양으로 받은 것만 '없음'으로 본다.

- **180일인 까닭.** 기준일의 주주가 권리를 행사할 날(배당을 정하는 주총·이사회)은 기준일 뒤 3개월 안이어야 한다(상법 제354조 제3항). 2023년부터 금액을 먼저 정하고 기준일을 뒤에 두는 회사도 이 안이다. 배당금은 결의한 날부터 1개월 안에 준다(상법 제464조의2 제1항). 그래서 기준일 뒤 약 120일이면 금액과 지급일이 정해진다. 결의에서 지급 시기를 따로 정할 수 있고(같은 항의 단서) 공급원이 늦게 고칠 수 있으므로 두 달을 더 둔다.
- [dividend_status](../../../src/roboframework/storage/dividends.py#dividend_status)`(version, as_of=None) -> DividendStatus`가 판 하나의 상태를 정한다.
- [DividendStatus](../../../src/roboframework/storage/dividends.py#DividendStatus): 읽을 때 판마다 붙는 상태.
  - `DECLARED`: `undetermined`가 아니다. 리드가 본 실제 답 10,341줄에서 정해진 배당의 모양은 셋이었다.
    - 현금배당금이 0보다 크다.
    - 주식배당만 했다. 금액은 0이지만 주식배당률, 주식배당 교부일, 단주대금 지급일이 있다.
    - 금액은 0인데 현금배당률이 0보다 크다(리츠: 액면가 5,000, 배당률 7.52). 금액을 모르는 것이지 없음이 아니므로 받은 값 그대로 두고 `DECLARED`로 읽는다. 금액이 필요하면 액면가 × 현금배당률로 어림할 수 있으나 저장소는 셈하지 않는다.
  - `NONE`: `undetermined`이고 `settled_at`이 있다. 곧 기준일에서 180일이 지난 날(받은 시각의 시장 날짜로 셈)에 같은 모양으로 받은 적이 있다.
  - `UNKNOWN`: `undetermined`이고 아직 180일이 지나서 받은 적이 없다. 다시 받을 목록(17.4의 `pending`)에 든다. 기준일이 180일 넘게 지났어도 그 뒤에 다시 받기 전에는 `UNKNOWN`이다.
  - `WITHDRAWN`: 공급원의 답에서 사라진 판.
- 연결 쪽의 `KisDividend`(Connectors 6.1.16)는 `zero_or_undecided`(없음이나 미정)와 `amount_missing`(현금 지급일이 있는데 금액이 0이나 빈칸)을 가린다. 저장소는 공급원의 타입을 모르므로 같은 뜻을 행에서 다시 본다.
  - `undetermined`는 `zero_or_undecided`이면서 현금배당률도 0이나 빈칸인 것이다. 지급일 없이 현금배당률만 있는 줄(리츠)을 '없음'으로 읽지 않기 위해 현금배당률을 더 본다.
  - [DividendRow](../../../src/roboframework/storage/dividends.py#DividendRow)의 `amount_missing`은 주당 금액이 0이나 빈칸이고 현금 지급일이나 0보다 큰 현금배당률이 있는 것이다. 연결 쪽의 `amount_missing`이면 늘 참이다. 상태는 `DECLARED`이고, 금액을 메울지(액면가 × 현금배당률)는 쓰는 쪽이 정한다.
- 실제 답에 똑같은 줄은 없었다. 한 답에 같은 열쇠가 같은 값으로 두 번 오면 한 번으로 보고, 다른 값이면 17.5대로 그 종목만 실패로 센다.
- 2016년의 배당을 지금 처음 받으면 받은 날이 기준일에서 한참 뒤이므로 바로 `NONE`이나 `DECLARED`다.
- `as_of`를 주어 읽으면 그 시각까지 받은 판 가운데 마지막 것을 쓰고, `settled_at`이 `as_of` 이전일 때만 `NONE`이다. 그래서 나중에 다시 받은 것이 앞 시각의 상태를 바꾸지 않는다. 예: 2025-12-31 기준일의 금액 0을 2026-01-05와 2026-12-26에 받았으면 2026-08-01로 읽어도 `UNKNOWN`이다(그 사이에 받은 적이 없어서). `confirmed_at`은 그 자리에서 늦춰지므로 상태에 쓰지 않는다.

### 17.4 저장소

[DividendStore](../../../src/roboframework/storage/dividends.py#DividendStore)`(data_dir)`.

- `record(market, fetches: Iterable[DividendFetch]) -> RecordResult`: 받은 것들을 한 번에 적는다. [DividendFetch](../../../src/roboframework/storage/dividends.py#DividendFetch)는 종목 하나를 물은 것으로 `symbol`, `start`, `end`(물은 기준일 기간, 양 끝 포함), `rows`, `received_at`이다. 행의 종목이 다르거나 기준일이 기간 밖이거나, 한 답에 같은 열쇠가 값이 다르게 두 번 있으면 쓰기 전에 `ValueError`다(같은 값이면 한 번으로 본다).
  - 열쇠마다 마지막 판과 값이 같으면 `confirmed_at`(과 처음이면 `settled_at`)만 늦추고, 다르거나 처음이면 새 판을 더한다. 마지막 판이 `withdrawn`인데 다시 오면 새 판이다.
  - 물은 기간 안에 마지막 판이 살아 있는 열쇠가 답에 없으면 `withdrawn` 판을 더한다. 다만 답에 줄이 하나도 없으면 사라졌다고 보지 않고 아무것도 바꾸지 않는다(그 종목을 `RecordResult.empty_replies`에 넣는다). 빈 답 하나로 받은 자료를 모두 지운 것처럼 만들지 않기 위해서다(6.3의 빈 결과와 같은 까닭).
  - [RecordResult](../../../src/roboframework/storage/dividends.py#RecordResult): `added`(새 판 수), `confirmed`(시각만 늦춘 수), `withdrawn`(사라진 판 수), `empty_replies`(종목 코드).
  - 같은 것을 다시 적어도 판이 늘지 않는다. 그래서 다시 돌려도 같다.
  - 받은 시각은 판마다 늘어야 한다. 시계가 뒤로 가서 바뀐 값(새 판이나 사라짐)의 `received_at`이 그 열쇠의 마지막 판의 받은 시각보다 늦지 않으면 쓰기 전에 `ValueError`이고 그 `record` 호출 전체가 아무것도 쓰지 않는다. 수집기에서는 8.1의 `MALFORMED`(저장소가 값을 받지 않음)로 그 묶음과 실행이 멈춘다. 같은 값이면 `confirmed_at`을 늦추지 않을 뿐 멈추지 않는다. 시계를 고친 뒤 다시 돌린다.
- `read(market, start=None, end=None, *, symbols=None, as_of=None) -> tuple[StoredDividend, ...]`: 열쇠마다 그 시각의 판 하나와 상태. 기준일이 `start`~`end`인 것만(주지 않으면 끝이 없음). `as_of`까지 받은 판이 없는 열쇠는 넣지 않는다. [StoredDividend](../../../src/roboframework/storage/dividends.py#StoredDividend): `version`, `status`와 편의 속성 `row`(`version.row`).
- `history(market, symbol) -> tuple[DividendVersion, ...]`: 한 종목의 모든 판을 열쇠, 받은 시각 차례로.
- `pending(market) -> dict[str, date]`: 다시 받을 목록. 마지막 판이 `UNKNOWN`인 열쇠가 있는 종목과 그 가운데 가장 이른 기준일.
- 깨진 파일은 `StorageError`다. 덮어쓰지 않는다.

[DividendProgressLog](../../../src/roboframework/storage/dividends.py#DividendProgressLog)`(data_dir)`: 채우기의 진행. 종목마다 [DividendProgress](../../../src/roboframework/storage/dividends.py#DividendProgress)(`start`, `end`, `fetched_at`: 통째로 받은 기간과 시각). `read(market) -> dict[str, DividendProgress]`, `put(market, records: Mapping[str, DividendProgress]) -> None`(더하거나 바꿈). 파일은 `{"version": 1, "symbols": {...}}`다.

### 17.5 채우기와 하루 갱신

[DividendCollector](../../../src/roboframework/collector/dividends.py#DividendCollector)`(*, data_dir, clock=None, sleep=None, on_stop=None, flush_every=100)`. 공급원은 [DividendSource](../../../src/roboframework/collector/dividends.py#DividendSource)(`get_dividends(instrument, start, end)`)다. 실패는 8절의 `FailureGuard`(수집 단계 `dividend`)로 처리한다. 종목 하나의 실패(`INSTRUMENT`)는 세고 다음 종목으로 가며, 한 종목의 답에 같은 열쇠가 다른 값으로 두 번 오면 그 종목만 실패로 센다(코드 `DIVIDEND_CONFLICT`). 원천이 고장 난 것이 아니므로 `FailureGuard`의 잇단 세 번 멈춤에 세지 않고(호출 자체는 성공으로 본다) 채우기를 멈추지 않는다. 그 종목은 적지 않고, 진행이 없으므로 다음 실행에서 다시 묻는다. `failed_so_far`는 마지막 실행에서 지금까지 실패한 종목이고 멈춘 뒤에도 남는다. 실패한 종목은 8.6의 차례로 다음 실행에서 뒤에 다시 묻는다. 받은 것은 `flush_every` 종목마다, 그리고 멈출 때 한 번 더 적고, 진행은 적은 뒤에 쓴다. 그래서 중간에 멈춰도 적은 종목은 다시 묻지 않고, 적지 않은 종목을 받았다고 남기지 않는다.

- **종목.** [dividend_universe](../../../src/roboframework/collector/dividends.py#dividend_universe)`(data_dir, market) -> tuple[tuple[Instrument, ...], bool]`: 원주가에 한 번이라도 있던 종목(`listed_ranges`, 2016년 채우기를 합쳤으면 그 앞도)과 폐지 목록(16.5)의 2016-01-01 뒤 폐지 종목을 합쳐 종목 코드 차례로 돌려준다. 원주가에는 보통주와 우선주, ETF가 모두 있으므로 우선주와 ETF의 분배금도 받는다. 2020년부터 폐지된 종목은 원주가에 있다. 2016~2019년에 폐지된 종목은 폐지 목록에만 있으므로, 목록이 없거나 부분 목록(16.5)이면 빠졌을 수 있다. 둘째 값이 그것이고 결과의 `universe_partial`이 된다.
- **채우기** `backfill(source) -> DividendResult`: 진행이 없거나 진행의 `start`가 [DIVIDEND_FIRST_DAY](../../../src/roboframework/collector/dividends.py#DIVIDEND_FIRST_DAY)(2016-01-01)보다 늦은 종목만, 종목마다 한 번 2016-01-01부터 오늘 + [FUTURE_DAYS](../../../src/roboframework/collector/dividends.py#FUTURE_DAYS)(366일)까지를 묻는다. 정해지기 전의 다음 기준일도 오므로 앞날을 넉넉히 묻는다. 종목마다 기간을 통째로 부르면 한 번에 끝난다(실제 응답). 다시 돌리면 끝난 종목은 묻지 않고, 실패한 종목만 다시 묻는다.
- **하루 갱신** `update(source) -> DividendResult`: 가까운 기준일만 받는다. 원주가의 마지막 날에 있는 종목과 다시 받을 목록(`pending`)의 종목을, 오늘 − 180일(그 종목의 `pending` 기준일이 더 이르면 그날)부터 오늘 + 366일까지 묻는다. 그래서 '아직 모름'은 180일이 지난 뒤 한 번 더 받아 '없음'이나 정해진 값이 된다. 약 2,700번 부르므로 1초 15번이면 3분쯤이다.
- [DividendResult](../../../src/roboframework/collector/dividends.py#DividendResult): `done`(적은 종목 수), `failed`(실패한 종목 코드), `empty_replies`, `added`, `confirmed`, `withdrawn`, `pending`(끝난 뒤 다시 받을 종목 수), `universe_partial`. 실패한 종목은 로그에도 수를 적는다.
- 실제 채우기는 리드가 수집 서비스가 쉬는 때에 돌린다. 같은 실전 앱키의 초당 한도를 나눠 쓰기 때문이다.

### 17.6 배당락일

세 길 모두 배당락일을 주지 않는다. 한국은 T+2 결제라 기준일까지 결제되려면 그 2거래일 전까지 사야 한다.

- [ex_dividend_date](../../../src/roboframework/storage/dividends.py#ex_dividend_date)`(record_date, trading_days) -> date | None`: 기준일이나 그 앞의 마지막 거래일을 찾고, 그 앞 거래일을 돌려준다. 기준일이 거래일이면 "기준일의 앞 거래일"이다. 기준일이 휴장일이면(12월 31일) 그 앞의 마지막 거래일의 앞 거래일이다. 2025-12-31(휴장) 기준일의 삼성전자는 2025-12-29가 배당락(`02`)이었다([실제 응답 확인](../../../reference/api/kis/실제응답확인.md)). 기준일이 거래일 목록의 끝보다 늦거나 처음 거래일 앞이면 `None`이다.
- 거래일 목록은 원주가가 저장된 날(`stored_days`)이다. 받지 못한 날이 있으면 틀리므로 아래 견주기로 드러낸다.
- **락 구분과 견주기.** 수정주가는 날마다의 락 구분(`ex_code`, 6.1)을 저장한다. [compare_ex_codes](../../../src/roboframework/collector/dividends.py#compare_ex_codes)`(data_dir, market, start, end) -> ExCodeCheck`가 기준일이 `start`~`end`인 `DECLARED` 배당 가운데 현금이 있는 것(현금배당금이나 현금배당률이 0보다 큼)마다 셈한 배당락일의 락 구분을 본다. 배당이 낀 락은 `02` 배당락, `03` 분배락, `04` 권배락, `05` 중간(분기)배당락, `06` 권리중간배당락, `07` 권리분기배당락이다([락 구분 코드](../../../reference/api/kis/전체문서_국내주식시세발췌.md)).
  - [ExCodeCheck](../../../src/roboframework/collector/dividends.py#ExCodeCheck): `matched`(셈한 날에 배당 락이 있음), `mismatched`(셈한 날에 배당 락이 없음: 종목, 기준일, 셈한 날, 그날의 코드), `unexplained`(배당 락이 있는데 그날을 배당락일로 셈한 배당이 없음: 종목, 날, 코드), `uncovered`(셈할 수 없거나 그날의 수정주가가 없어 견주지 못한 배당 수).
  - 어긋나면 일봉의 락 구분을 믿는다(배당 조사 2절). 견주기는 세기만 하고 고치지 않는다.

### 17.7 주당 금액과 수정주가

주당 현금배당금은 **그때의 주식 수 기준**이다(삼성전자의 2016년 결산 27,500원, 액면 5,000원. 2018년 50:1 분할 뒤의 주식 수로는 550원). 셈은 아직 하지 않는다. 수정주가와 함께 쓰려면 아래가 필요하다.

- 배당락일 앞 거래일의 원주가 종가와 수정주가 종가. 둘 다 이미 저장한다(6절). 2016~2019년은 앞쪽 채우기(16절)가 있어야 한다.
- 조정 계수 = 그날의 수정주가 종가 ÷ 원주가 종가. 한국투자증권의 수정주가는 액면분할·병합 같은 권리만 보정하고 현금 배당은 보정하지 않으므로(배당 조사 3절) 이 비율이 그 사이의 분할·병합·주식배당을 모두 담는다. 수정 기준 주당 배당금 = 주당 금액 × 계수.
- 수정주가의 기준이 바뀌면(6.6) 계수도 바뀐다. 그래서 계수는 저장하지 않고 읽을 때 셈한다.
- 맞춰 보는 길: 판의 액면가(`face_value`)와 지금의 액면가의 비가 계수의 역수와 같아야 한다(주식배당과 감자가 없을 때).
- 주식배당(`stock_rate_percent`)은 주식 수를 늘리므로 그 락일의 권리락으로 수정주가에 이미 들어 있다. 현금처럼 더하지 않는다.

### 17.8 명령

[main](../../../src/roboframework/collector/dividends.py#main): `python -m roboframework.collector.dividends <대상> --data-dir <폴더> [--token-path <파일>] [--call-interval 0.07] [--start YYYY-MM-DD] [--end YYYY-MM-DD]`.

| 대상 | 하는 일 |
| --- | --- |
| `backfill` | 17.5의 채우기. 실전 앱키를 비밀 값에서 이름으로 읽는 것과 토큰 파일은 16.10과 같다(`--token-path`가 있어야 한다) |
| `update` | 17.5의 하루 갱신 |
| `check-ex` | 17.6의 견주기를 `--start`(기본 2016-01-01)~`--end`(기본 오늘)로 하고 수만 낸다. 공급원을 부르지 않는다 |

- 결과를 한 줄 JSON으로 낸다. `backfill`, `update`는 `done`, `failed`(실패한 종목 코드), `empty_replies`, `added`, `confirmed`, `withdrawn`, `pending`, `universe_partial`이고, `check-ex`는 `matched`, `mismatched`, `unexplained`, `uncovered`와 어긋난 앞의 50건이다.
- 종료 코드: 0 끝까지 마침, 1 멈춤(`{"stopped": 이유, "failed": 그때까지 실패한 종목}`)이나 실패한 종목이 있음, 2 앱키가 없음(`{"missing_key": 이름}`)이나 공급원에 `get_dividends`가 없음.
- 실패한 종목이 있으면 같은 명령을 다시 돌린다. 끝난 종목은 묻지 않고 실패한 종목만 8.6의 차례로 다시 묻는다.

## 18. 시세 읽기를 빠르게

실험 한 번이 약 15분이고, 그 가운데 일봉 저장소(6절)를 읽는 데 약 5분이 든다(시작할 때 131초, 날마다 173초, I60). 읽기를 빠르게 하되 읽은 값은 비트까지 같고, 저장된 파일의 모양은 바꾸지 않는다.

### 18.1 재는 방법

[roboframework.storage.read_benchmark](../../../src/roboframework/storage/read_benchmark.py)가 실제와 비슷한 크기의 자료를 지어 읽기를 잰다. 실제 자료(`private/`)는 쓰지 않는다. 리드가 실제 자료로 다시 잰다.

- [make_data](../../../src/roboframework/storage/read_benchmark.py#make_data)`(data_dir, symbols=2900, first_year=2016, last_year=2025, seed=0)`: [BENCHMARK_SYMBOLS](../../../src/roboframework/storage/read_benchmark.py#BENCHMARK_SYMBOLS)(2,900)종목의 10년 일봉을 지금 저장 모양 그대로(6.1의 열, 연도 파일, `write_table`의 정렬과 행 묶음) 원주가와 수정주가 폴더에 쓴다. 거래일은 [trading_days](../../../src/roboframework/storage/read_benchmark.py#trading_days)(그해의 평일)다. 상장과 폐지(종목마다 다른 첫날과 끝날), 거래정지(빈 봉), 2020년 앞의 빈 상장주식수, 수정주가의 락 구분과 분할 비율이 들어 있다. 같은 `seed`면 같은 자료다. 진짜 자료 폴더의 해 파일을 덮어쓰지 않게, 비어 있지 않은 폴더(없는 폴더나 빈 폴더만 받음)는 쓰기 전에 `ValueError`로 거절하고 명령은 `{"error": …}`와 2를 낸다.
- [run_phase](../../../src/roboframework/storage/read_benchmark.py#run_phase)`(data_dir, phase, days=245)`: 한 단계를 재고 걸린 초와 프로세스의 최고 메모리(`ru_maxrss`)를 돌려준다. 단계마다 따로 프로세스를 띄워야 최고 메모리가 섞이지 않는다.
  - `start`(시작할 때): 백테스트의 `StoredData`가 부르는 모양이다. 2020년부터 달마다 전 종목의 상장주식수, 2020년 앞의 봉과 거래 없는 날을 전 종목 한 번, 종목을 코드 차례로 [BENCHMARK_BATCH](../../../src/roboframework/storage/read_benchmark.py#BENCHMARK_BATCH)(300, 백테스트의 `_SYMBOLS_PER_READ`를 몰라 `--batch`로 바꿈)개씩 묶어 원주가와 수정주가의 전 기간 봉.
  - `columns`: `start`와 같되 마지막 묶음 읽기를 `read_bar_columns`(18.3)로 한다.
  - `daily`(날마다): 마지막 해의 거래일마다 그날 하루의 원주가 봉, 수정주가 봉, 상장주식수.
  - 부르는 모양은 리드가 알려 준 백테스트의 것이다(이 역할은 백테스트 코드를 읽지 않는다). 날마다의 읽기는 백테스트가 자기 배열에서 하므로 `daily`는 저장소를 날마다 부를 때의 참고다.
- [main](../../../src/roboframework/storage/read_benchmark.py#main): `python -m roboframework.storage.read_benchmark make <폴더>`, `python -m roboframework.storage.read_benchmark run <폴더> --phase start|columns|daily [--days N] [--batch N]`. 한 줄 JSON(`seconds`, `peak_mb`, `count`)을 낸다.

### 18.2 빠르게 한 것

[18.1](#181-재는-방법)의 프로파일(한 해 60만 줄의 `read_bars`): 줄마다 `Bar`를 만들며 검사하는 몫이 약 60%, 줄을 파이썬 dict로 바꾸는 몫(`to_pylist`)이 약 30%였다. 파일을 푸는 몫은 한 해에 약 0.15초다. 날마다 하루를 읽으면 그때마다 그 해의 파일 전체를 다시 푼다(행 묶음이 종목, 날짜 차례라 날짜로는 건너뛰지 못한다).

- **열 전체로 검사하고 열 단위로 바꾼다.** 연도 파일에서 거른 표를 한 번에 검사한다. 검사는 `Bar`와 `Instrument`가 줄마다 하던 것과 같다: 값 다섯(시고저종, 거래량) 가운데 일부만 빈 줄, 음수, 저가 ≤ 시가·종가 ≤ 고가, 봉이 시장 시간대의 0시에 시작함, 종목 코드와 자산 종류. 어기면 전처럼 그 파일 경로를 담은 `StorageError`다. 종목은 (코드, 자산 종류)마다, 시각은 서로 다른 값마다 한 번씩만 바꾼다. 봉은 검사를 마친 값으로 `Bar`의 검사를 건너뛰어 만든다. 값은 전과 같은 `Decimal`(지수 −4), 같은 시간대의 시각이다. `Bar`에 검사가 더해지면 이 열 검사에도 더해야 한다.
- **필요한 것만 만든다.** `read_untraded`, `read_listed_shares`는 봉을 만들지 않고 검사만 한다. `read_days`와 수정주가의 `update_matching`은 락 구분과 분할 비율 열만 더 바꾼다.
- **해의 일부를 읽을 때 푼 해를 둔다.** 날짜 범위가 한 해를 다 덮지 않으면(달마다의 상장주식수, 날마다의 읽기) 그 해 파일을 거르지 않고 풀어 폴더(원주가, 수정주가)마다 마지막 하나를 두고, 걸러 쓴다. 파일의 inode, 크기, 수정 시각이 바뀌면(바꿔치기 쓰기는 늘 inode를 바꾼다) 다시 푼다. 푸는 사이에 바뀌었으면 두지 않는다. 새 해를 풀기 전에, 그리고 한 해를 다 덮는 읽기를 할 때 그 폴더의 것을 놓으므로, 한 폴더에서 두 해를 함께 들고 있지 않는다. 한 해는 약 65MB다. [clear_read_cache](../../../src/roboframework/storage/daily_bars.py#clear_read_cache)`()`가 모두 놓는다. 늘 도는 서비스에 푼 해가 남지 않게, 일봉 수집기의 `collect()`와 `collect_provisional_raw()`가 일을 마칠 때(멈춰도) 이것을 부른다.
- 저장된 파일의 모양, 옛 파일의 읽기, 쓰기는 바꾸지 않았다. 도는 수집 서비스가 같은 폴더를 써도 된다.
- Rust는 쓰지 않았다. 남은 시간의 대부분이 파이썬 `Bar`와 `Decimal`을 만드는 몫이라, 열로 읽기(18.3)를 쓰는 것이 더 크다.

### 18.3 열로 읽기

백테스트는 받은 `Bar`에서 날짜, 시고저종, 거래량만 자기 배열로 옮기고 버린다. 그래서 봉을 만들지 않고 열 그대로 주는 읽기를 둔다. 이것을 쓰게 바꾸는 것은 backtest의 일이다.

- [BarColumns](../../../src/roboframework/storage/daily_bars.py#BarColumns): 거래가 있던 줄만, `read_bars`가 주는 차례(종목은 거래가 있던 줄에서 처음 나온 차례, 한 종목 안은 날짜 차례)로 든다. 기간의 앞 해에 거래정지 줄만 있던 종목도 거래가 처음 있던 해의 차례에 들고, 거래정지 줄만 있는 종목은 `instruments`에 없다(`read_bars`에 없는 것과 같다).
  - `instruments: tuple[Instrument, ...]`, `instrument`(numpy int32, `instruments`의 번호), `day`(numpy `datetime64[D]`, 시장 날짜), `open`, `high`, `low`, `close`(numpy int64, 가격 × [PRICE_SCALE](../../../src/roboframework/storage/daily_bars.py#PRICE_SCALE)(10,000). decimal(18, 4)의 정수 그대로라 값이 같다), `volume`(numpy int64).
  - `bars() -> dict[Instrument, tuple[Bar, ...]]`: `read_bars`와 비트까지 같은 봉. 옮기는 동안 견주는 데 쓴다.
- 검사는 `read_bars`와 같다(18.2). 거래대금은 저장하지 않으므로 없다.

### 18.4 같은 값인지 보는 시험

[test_daily_reading](../../../tests/unit/roboframework/storage/test_daily_reading.py)이 빠르게 하기 전의 읽기(줄마다 dict로 바꾸고 `Bar`를 검사하며 만들던 길)를 시험 안에 그대로 두고, 무작위 자료 12벌로 다섯 읽기와 열로 읽기의 결과가 `repr`까지 같은지 본다. 자료에는 거래정지(빈 봉), 상장과 폐지, 2020년 앞의 빈 상장주식수, 수정주가의 락 구분·분할 비율과 다시 받은 판(`replace` 두 번)이 있고, 종목을 주지 않음·빈 목록·일부·없는 종목, 빈 날, 해의 경계, 자료가 없는 기간을 읽는다. 그 밖에 어느 날까지 읽으면 그 뒤를 보지 않음, 틀린 줄(저가가 높음, 음수, 일부만 빔, 0시가 아님, 모르는 자산 종류)은 두 길 모두 `StorageError`, 쓰는 중에 읽으면 옛 판이나 새 판 하나만 보거나 다시 읽으라는 `StorageError`, 해의 일부를 읽은 뒤 파일이 바뀌면 새 값을 읽음, 앞 해에 거래정지 줄만 있던 종목의 차례가 열로 읽기와 `read_bars`에서 같음을 본다. 일봉 저장소에는 `as_of`가 없고, 그날까지 알던 것만 읽는 것은 끝날을 그날로 주는 것이다.

### 18.5 잰 값

지어낸 자료(2,900종목, 2016~2025년, 해마다 약 60만 줄, 원주가·수정주가 각 134MB), 같은 컴퓨터에서 단계마다 따로 띄운 프로세스. 묶음은 300종목.

| 단계 | 전 | 뒤(`read_bars`) | 뒤(열로 읽기) |
| --- | --- | --- | --- |
| 시작할 때(`start`) | 232.6초, 최고 2,286MB | 86.3초, 2,085MB | 32.6초, 2,098MB |
| 날마다(`daily`, 245일) | 59.3초, 562MB | 20.9초, 535MB | — |
| 합 | 291.9초 | 107.2초(37%) | 53.5초(18%) |

- 시작할 때의 최고 메모리는 2020년 앞의 `read_bars`(4년치 봉을 한 번에)가 정한다. 열로 읽기의 32.6초 가운데 그 읽기가 약 8초, 달마다의 상장주식수가 약 4초다. 2020년 앞도 열로 읽으면 더 준다.
- 실제 날마다의 173초는 저장소가 아니라 백테스트가 배열에서 `Bar`를 만드는 몫일 수 있다. 리드가 실제 자료로 다시 잰다.

## 19. 시세 밖의 자료 넷

투자자별 매매, 공매도, 신용 잔고, 대차 거래를 저장하고, 2016년부터 채우고, 날마다 더한다(M10-T3, S72). 받는 함수는 [외부 연결 설계 6.1.17](Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래)의 넷이고, 이 절은 그 함수를 부르기만 한다. 저장소는 [roboframework.storage.flows](../../../src/roboframework/storage/flows.py)에, 채우기와 날마다의 수집은 [roboframework.collector.flows](../../../src/roboframework/collector/flows.py)에 있다. 판과 받은 시각의 규칙은 배당([17절](#17-배당-자료))을 다시 쓴다. 식이 이 자료를 어떻게 늦추고 맞춰 쓰는지는 특성 설계(Features.md 11절)와 backtest의 일이고, 이 절은 그 읽기에 필요한 열과 받은 시각을 남긴다. `roboframework.storage`는 이 절의 심볼을 다시 내보내지 않는다(이름으로 가져온다).

### 19.1 폴더와 파일

| 파일 | 경로(데이터 폴더 기준) |
| --- | --- |
| 판들 | `marketdata/flow/<시장>/<자료>/<연도>/<코드 앞 두 글자>.parquet` |
| 받은 기간과 모으기 시작한 날 | `marketdata/flow/<시장>/<자료>/progress.json` |
| 멈춤과 실패 기록 | 8.3, 8.6의 파일. 수집 단계 이름은 `flow_investor`, `flow_short_sale`, `flow_credit`, `flow_loan` |

- `<자료>`는 [FlowDataset](../../../src/roboframework/storage/flows.py#FlowDataset)의 값 `investor`, `short_sale`, `credit`, `loan`이다. 자료마다 폴더와 잠금([1절](#1-원칙)의 `write_lock`)이 따로라 자료끼리 서로 기다리지 않는다.
- **나눔.** 연도는 기준일(신용은 매매일)의 해다. 종목 코드의 앞 두 글자(예: `005930`은 `00`)로 한 해를 다시 나눈다. 채우기는 종목 코드 차례로 돌므로 한 번에 적는 묶음(50종목)이 건드리는 파일은 앞 두 글자 하나나 둘의 해마다 하나뿐이고, 날마다의 수집은 그해의 파일만 건드린다. 종목 하나를 적으려고 자료 전체나 한 해 전체를 다시 쓰지 않는다(19.9).
- 파일 안의 줄은 `symbol`, `day`, `received_at` 차례다. 쓸 때는 그 파일을 잠금 안에서 바꿔치기로 다시 쓴다. 적을 파일을 모두 맞춰 본 뒤에 쓰므로, 받을 수 없는 값이 하나라도 있으면 아무 파일도 쓰지 않는다.

### 19.2 열

모든 자료에 같은 열:

| 열 | 타입 | 빈 값 | 뜻 |
| --- | --- | --- | --- |
| `symbol` | string | 없음 | 종목 코드 |
| `day` | date32 | 없음 | 기준일. 신용은 매매일(`deal_date`) |
| `known_on` | date32 | 없음 | 이날 장 마감 뒤에 알 수 있다. 연결의 `known_after_close_of`다. 투자자별, 공매도, 대차는 `day`와 같고, 신용은 결제일(`stlm_date`, 매매일의 두 거래일 뒤)이다 |
| 값 열 | int64(신용의 잔고율은 decimal(28, 8)) | 공급원이 빈칸 | 아래 표 |
| `received_at` | timestamp(us, UTC) | 없음 | 이 판을 처음 받은 시각 |
| `confirmed_at` | timestamp(us, UTC) | 없음 | 이 판과 같은 값을 마지막으로 받은 시각 |

값 열([flow_value_names](../../../src/roboframework/storage/flows.py#flow_value_names)`(dataset)`, 파일의 열은 [flow_schema](../../../src/roboframework/storage/flows.py#flow_schema)`(dataset)`). 수량은 넷 모두 그날의 원래 수량(주)이다. 연결이 넘기지 않는 거래량, 종가, 공매도 비중은 저장하지 않는다.

| 자료 | 값 열 | 단위 |
| --- | --- | --- |
| `investor` | 투자자([INVESTOR_GROUPS](../../../src/roboframework/storage/flows.py#INVESTOR_GROUPS) 14: `foreign`, `foreign_registered`, `foreign_other`, `individual`, `institution`, `securities`, `trust`, `private_fund`, `bank`, `insurance`, `merchant_bank`, `pension`, `other_corporation`, `other_organization`)마다 `<투자자>_buy_qty`, `_sell_qty`, `_net_qty`, `_buy_value_mil`, `_sell_value_mil`, `_net_value_mil`. 모두 84열 | 주, 백만 원 |
| `short_sale` | `quantity`, `value_krw` | 주, 원 |
| `credit` | `loan_`(융자)와 `lending_`(대주)마다 `new_qty`, `repaid_qty`, `balance_qty`, `new_amount_10k`, `repaid_amount_10k`, `balance_amount_10k`, `balance_rate_percent`. 모두 14열 | 주, 만 원, % |
| `loan` | `new_qty`, `repaid_qty`, `balance_qty`, `balance_value_mil` | 주, 백만 원 |

- 투자자의 이름은 연결의 `KisInvestor` 값과 같다. 연결이 주는 칸을 모두 남긴다. 특성 설계가 쓰는 열이 그 가운데 일부여도, 나중에 다른 열을 쓰려고 다시 받지 않게 하기 위해서다.
- [FlowRow](../../../src/roboframework/storage/flows.py#FlowRow): 받은 줄 하나(`dataset`, `symbol`, `day`, `known_on`, `values`). `values`는 그 자료의 값 열을 모두, 더도 덜도 없이 가진 사전이다. 정수 칸은 `int`나 `None`(bool은 안 됨, int64에 들어가야 함), 잔고율은 `Decimal`이나 `None`(소수 8자리까지)이다. 순매수처럼 음수가 오는 칸이 있으므로 부호는 막지 않는다. `known_on`이 `day`보다 이르면 `ValueError`다. 수집기가 연결의 줄을 [flow_row](../../../src/roboframework/collector/flows.py#flow_row)`(dataset, item)`로 바꿔 넘긴다.

### 19.3 판과 받은 시각

(종목, `day`)가 열쇠다. 배당의 17.2, 17.3과 같이 값이 바뀌면 앞의 판을 지우지 않고 새 판을 더한다. 그래서 바뀐 값의 앞 값이 남고, 어느 시각에 알던 값을 되짚을 수 있다.

- 같은 값(`known_on`과 값 열이 모두 같음)을 다시 받으면 판을 더하지 않고 마지막 판의 `confirmed_at`만 늦춘다. 날마다 같은 날을 다시 받아도 줄이 늘지 않는다. 빈값에서 0으로, 0에서 빈값으로 바뀐 것도 바뀐 값이다.
- 다른 값을 마지막 판의 `confirmed_at`보다 늦게 받으면 새 판이다. 값이 앞 판으로 되돌아가도 새 판이다.
- **옛 소식.** 다른 값의 받은 시각이 마지막 판의 `received_at`보다 이르면, 그 뒤에 받은 판이 이미 있다는 뜻이다(채우기가 받아 두었다가 적기 전에 날마다의 수집이 더 새 값을 적은 때). 이 값은 적지 않고 `stale`로 센다. 앞 시각의 지식을 뒤늦게 바꾸지 않기 위해서다.
- **시계가 뒤로 감.** 다른 값의 받은 시각이 마지막 판의 `received_at`부터 `confirmed_at` 사이면 `ValueError`이고 그 `record` 호출 전체가 아무것도 쓰지 않는다. 수집기에서는 8.1의 `MALFORMED`로 그 자료의 실행이 멈춘다(17.4와 같다). 시계를 고친 뒤 다시 돌린다.
- 한 번의 `record`에 같은 열쇠가 여러 번 있으면 받은 시각 차례로 접는다.
- [FlowRecordResult](../../../src/roboframework/storage/flows.py#FlowRecordResult): `added`(새 판), `confirmed`(시각만 늦춤), `stale`(옛 소식), `files`(다시 쓴 파일 수).
- **그때 알던 값.** `as_of`를 주어 읽으면 그 시각까지 받은 판 가운데 마지막 것을 쓴다(17.3과 같다). `confirmed_at`은 그 자리에서 늦춰지므로 `as_of`에 쓰지 않는다. 2016년부터 채운 값은 받은 시각이 채운 날이라 그 앞의 `as_of`로는 보이지 않는다. 백테스트가 지난 날의 값을 쓸 때는 `as_of` 대신 `known_on`으로 늦춰 쓰고(늦춤 `L`은 특성 설계 Features.md 11.2가 정한다), 그 값이 나중에 받은 것이라는 것은 아래 모으기 시작한 날로 가린다(특성 설계의 몫).
- **자리마다 다른 시각.** [FlowStore.read_points](../../../src/roboframework/storage/flows.py#FlowStore.read_points)`(market, dataset, points, *, columns=None)`: `points`는 `(종목, 날, 시각)`들이고, 자리마다 그 시각까지 받은 마지막 판 하나를 준다. 여러 종목과 기간을 파일을 한 번 읽어 고른다. 판이 없는 자리는 빼고, 찾은 줄은 `as_of`(그 자리의 시각) 열을 더해 종목, 날, `as_of` 차례로 준다. 같은 (종목, 날)을 두 시각으로 물으면 두 줄이 된다.

### 19.4 저장소

[FlowStore](../../../src/roboframework/storage/flows.py#FlowStore)`(data_dir)`.

- `record(market, dataset, fetches: Iterable[FlowFetch]) -> FlowRecordResult`: 받은 것들을 한 번에 적는다(19.3). [FlowFetch](../../../src/roboframework/storage/flows.py#FlowFetch)는 종목 하나의 기간을 물은 것으로 `dataset`, `symbol`, `start`, `end`(양 끝 포함), `rows`, `received_at`이다. 자료나 종목이 다른 줄, 기간 밖의 날, 같은 날이 다른 값으로 두 번 있으면 쓰기 전에 `ValueError`다(같은 값이면 한 번으로 본다).
  - 파일마다 그 파일에 적을 줄의 종목과 날 범위에 드는 줄만 파이썬 값으로 바꿔 마지막 판과 견준다. 시각만 늦춘 판은 그 행의 `confirmed_at`만 바꾸고, 새 판은 뒤에 붙인 뒤 정렬한다.
- `read_table(market, dataset, start=None, end=None, *, symbols=None, as_of=None, columns=None) -> pyarrow.Table`: (종목, `day`)마다 그 시각까지 받은 마지막 판 하나를 종목, 날 차례로. `day`가 `start`~`end`인 것만(주지 않으면 끝이 없음). `columns`를 주면 `symbol`, `day`, `known_on`, 고른 값 열, `received_at`, `confirmed_at`만 읽는다. 모르는 열은 `ValueError`다. 백테스트가 종목 묶음으로 읽는 것에 맞춰, 종목을 주면 그 앞 두 글자의 파일만 연다. 표가 없으면 열만 있는 빈 표다.
- `history(market, dataset, symbol) -> pyarrow.Table`: 한 종목의 모든 판을 날, 받은 시각 차례로. 바뀐 값의 앞 값은 여기서 본다.
- 깨진 파일과 열이 다른 파일은 `StorageError`다. 덮어쓰지 않는다.

### 19.5 없음과 0

- **값의 빈칸과 0.** 공급원의 빈칸은 빈 값(`None`)으로 두고 0으로 바꾸지 않는다. 0은 0이다. 공매도 금지 구간의 0도 받은 그대로 둔다(뜻은 쓰는 쪽이 정한다).
- **줄이 없는 날.** 휴장일과 자료가 없는 날에는 줄을 만들지 않는다. 그 날이 '물었는데 없었다'인지 '아직 묻지 않았다'인지는 받은 기간으로 가린다. 받은 기간 안에 줄이 없으면 공급원에 그날의 줄이 없다는 뜻(없음)이고, 받은 기간 밖이면 모른다.
  - [FlowProgressLog](../../../src/roboframework/storage/flows.py#FlowProgressLog)`(data_dir)`: `read(market, dataset) -> FlowProgress`, `add(market, dataset, ranges: Mapping[str, Sequence[(첫날, 끝날)]], fetched_at)`(종목마다 받은 기간을 더함), `start_daily(market, dataset, day) -> date`(19.7). 파일은 `{"version": 1, "daily_since": "YYYY-MM-DD" | null, "symbols": {"005930": {"ranges": [["2016-01-04", "2026-12-24"]], "fetched_at": …}}}`다.
  - [FlowProgress](../../../src/roboframework/storage/flows.py#FlowProgress): `daily_since`, `symbols`, `coverage(symbol) -> FlowCoverage | None`.
  - [FlowCoverage](../../../src/roboframework/storage/flows.py#FlowCoverage): `ranges`(양 끝 포함, 날짜 차례, 겹치거나 붙지 않음), `fetched_at`(마지막으로 받은 시각). `covers(day)`, `gaps(start, end)`(아직 받지 않은 기간들), `with_range(첫날, 끝날, 시각)`. [merge_ranges](../../../src/roboframework/storage/flows.py#merge_ranges)`(ranges)`가 붙거나 겹치는 기간을 합친다.
  - 기간은 저장소에 적은 뒤에 더한다. 그래서 사이에 죽어도 적지 않은 기간을 받았다고 남기지 않는다.
  - **마지막 14일은 모름.** 받은 기간은 원주가의 마지막 날 − [RECHECK_DAYS](../../../src/roboframework/collector/flows.py#RECHECK_DAYS)(14일)까지만 적는다(채우기와 하루 갱신 모두). 그 뒤의 날은 받았어도 줄이 늦게 올 수 있어(신용은 결제일 뒤, 대차는 늦은 고침) 받은 기간에 넣지 않고, 다음 채우기와 하루 갱신이 늘 다시 묻는다. 그래서 마지막 14일에 줄이 없으면 '없음'이 아니라 '모름'이다. 그 앞에서 끝난 폐지 종목은 마지막 거래일까지 모두 적는다.
  - 빈 답(그 기간에 줄이 하나도 없음)도 받은 기간이 된다. 스팩처럼 신용과 대차의 줄이 없는 종목은 정상이기 때문이다. 공급원이 잘못 빈 답을 주면 그 기간이 '없음'으로 읽힌다.
- **폐지 뒤의 가짜 줄.** 연결은 폐지 뒤의 날에도 거래량 0과 마지막 종가의 줄이나 날짜가 빈 줄을 준다. 연결이 날짜가 빈 줄을 버리고, `last_trading_day`보다 늦은 줄을 버린다(Connectors 6.1.17). 수집기는 종목마다 마지막 거래일을 넘기고(19.6), 묻는 끝도 그날로 줄이며, 받은 줄 가운데 그날보다 늦은 것이 있으면 한 번 더 버리고 `dropped`로 센다. 그래서 가짜 줄은 저장되지 않는다. 상장 기간 안의 거래 정지로 0인 날은 받은 그대로 둔다.

### 19.6 채우기

[FlowCollector](../../../src/roboframework/collector/flows.py#FlowCollector)`(*, data_dir, clock=None, sleep=None, on_stop=None, flush_every=50, market=Market.KR)`. 공급원은 [FlowSource](../../../src/roboframework/collector/flows.py#FlowSource)(연결의 네 함수)다. 실패는 8절의 `FailureGuard`로 처리하고 수집 단계는 자료마다 따로다(19.1). 그래서 한 자료가 멈춰도 다른 자료의 멈춤 기록과 차례는 그대로다.

- **종목.** [flow_targets](../../../src/roboframework/collector/flows.py#flow_targets)`(data_dir, market, first_day=FLOW_FIRST_DAY) -> (종목들, 원주가의 마지막 날, 폐지 종목이 빠졌을 수 있는지)`. 원주가에 한 번이라도 있던 종목과 폐지 목록(16.5)의 `first_day` 뒤 폐지 종목을 합쳐 종목 코드 차례로 돌려준다. [FlowTarget](../../../src/roboframework/collector/flows.py#FlowTarget)은 `instrument`, `first_day`(묻기 시작할 날), `last_trading_day`다.
  - 묻기 시작할 날: 원주가의 첫날에 이미 있던 종목은 그 앞에도 있었을 수 있으므로 `first_day`, 그 뒤에 처음 나온 종목은 그날(새 상장)이다. 상장 전의 빈 창을 부르지 않는다.
  - 마지막 거래일: 원주가의 끝이 원주가 전체의 마지막 날이면 상장 중(`None`), 아니면 그 종목의 끝(`listed_ranges`의 끝)이다. 원주가에 없는 2016~2019년 폐지 종목은 폐지일의 앞날이다.
- **채우기** `backfill(source, dataset, *, window=None, first_day=FLOW_FIRST_DAY) -> FlowResult`: 자료 하나를 [FLOW_FIRST_DAY](../../../src/roboframework/storage/flows.py#FLOW_FIRST_DAY)(2016-01-04)부터 원주가의 마지막 날(폐지 종목은 마지막 거래일)까지, 받은 기간(19.5)에 없는 기간만 [FLOW_WINDOW_DAYS](../../../src/roboframework/collector/flows.py#FLOW_WINDOW_DAYS)(730일)의 창으로 나눠 오랜 창부터 받는다. 창마다 따로 `FailureGuard.call`로 부르므로(8.7) 초당 한도 거부 하나에 그 창만 다시 부른다. 2년 창은 투자자별·신용이 약 17번, 공매도·대차가 약 5번이라 한 번에 오는 줄(30, 100)과 잘 맞는다.
  - 받은 것은 `flush_every` 종목마다, 그리고 멈추거나 죽을 때(`finally`) 한 번 더 적고, 받은 기간은 적은 뒤에 쓴다. 그래서 **언제 죽어도** 다음 실행은 받은 기간에 없는 창부터 잇는다. 적지 못한 묶음(많아야 50종목)만 다시 받는다.
  - 종목 하나의 실패(`INSTRUMENT`)는 세고 그 종목의 남은 창을 건너뛰어 다음 종목으로 간다. 그 종목의 받지 못한 창은 받은 기간에 없으므로 다음 실행에서 8.6의 차례로 뒤에 다시 묻는다. `failed_so_far`는 멈춘 뒤에도 남는다.
- **시간 창.** [FlowWindow](../../../src/roboframework/collector/flows.py#FlowWindow)`(start=time(23), end=time(6, 30), weekends=True, holidays=frozenset(), day_off_breaks=((11:50, 15:00),), holiday_breaks=((20:20, 23:00),))`: 한국 시각 `start`부터 다음 날 `end`까지, `weekends`면 토·일, `holidays`의 날이 도는 때다. 토·일과 휴장일에도 `day_off_breaks`(그날의 수집이 도는 11:50~15:00)는 비켜 가고, 평일 휴장일은 `holiday_breaks`(저녁 수집이 도는 20:20~23:00)도 비켜 간다. 평일 창의 끝 06:30은 아침 준비보다 앞이다. 쉬는 때는 `(앞 시각, 뒤 시각)`이어야 한다(`ValueError`). `allows(now)`. 창마다 부르기 전에 보고, 끝났으면 받은 것을 적고 `finished`가 거짓인 결과를 돌려준다. 처음부터 도는 때가 아니면 아무것도 부르지 않는다. 휴장일 목록은 이 코드가 모르므로 부르는 쪽(명령의 `--holiday`)이 준다.
- **시세 수집과 한도를 나눔.** 같은 실전 앱키의 초당 한도(18건)를 나눠 쓴다. 채우기는 시간 창(평일 밤 23:00~06:30, 주말과 휴장일의 수집 시각 밖)에만 돌아, 장중 수집(8:30~15:40), 매매, 저녁 일봉과 임시 원주가, 주말·휴장일에 도는 수집(11:50~15:00, 평일 휴장일의 20:20~23:00)을 비켜 간다. 그 시각에 정해진 수집이 없으므로 시세 수집을 늦추지 않는다. 다만 수집의 다시 하기와 밀린 수집은 창 안에서도 돌 수 있어 겹칠 수 있다(아래 간격이 그때의 합을 막는다).
  - 수집이 늦어져 겹쳐도 두 쪽의 합이 초당 18건을 넘지 않게, 채우기의 기본 간격은 0.1초(많아야 초당 10건)다. 수집 쪽은 간격 0.06초에 응답을 기다리는 시간이 더해져 초당 약 6건이므로([16.11](#1611-호출-수-시간-디스크)의 어림) 합은 약 16건이다. 수집 쪽 간격의 상한(초당 16.7건)까지 더한 보장은 수집 서비스의 간격을 넓혀야 하며, 이것은 이 절 밖(infra)의 일이다. 토큰 파일은 16.10처럼 수집 서비스와 따로 둔다(같은 앱키라 6시간 안에는 같은 토큰이 온다, Connectors 6.1.3). 창을 낮으로 넓히면 이 보장이 없다.
- **자료마다 따로.** `backfill`은 자료 하나만 돈다. 명령(19.8)은 [FLOW_ORDER](../../../src/roboframework/collector/flows.py#FLOW_ORDER)(투자자별, 공매도, 신용, 대차) 차례로 돌고, 앞 자료를 끝까지 마쳐야 다음 자료로 간다. 그래서 투자자별 매매를 먼저 채운다.
- [FlowResult](../../../src/roboframework/collector/flows.py#FlowResult): `dataset`, `done`(적은 종목 수), `failed`, `finished`(창이 끝나 멈췄으면 거짓), `stopped`(멈춘 이유, 날마다의 수집에서만), `windows`(받은 창 수), `added`, `confirmed`, `stale`, `dropped`, `universe_partial`, `not_ready`(아직 준비되지 않아(`NOT_READY`) 건너뛴 창의 수. 실패한 종목으로 세지 않고 받은 기간에도 넣지 않는다). `summary()`가 한 줄 JSON에 넣을 값이다.
- **호출 수와 시간.** 종목 약 4,500개(주식, ETF, 폐지 종목)의 2016~2026년이면 투자자별·신용이 종목마다 약 90번, 공매도·대차가 약 27번, 모두 약 80만 번이다. 호출 간격 0.1초(초당 많아야 10건)면 약 22시간이라, 밤과 주말로 사흘 밤과 주말 하나쯤 걸린다. 투자자별만이면 약 40만 번, 약 11시간이다.

### 19.7 날마다의 수집

- **켜는 값.** 날마다의 수집에 더하는 것은 켜는 값이 있을 때만이다. 이름은 [FLOW_SETTING](../../../src/roboframework/collector/flows.py#FLOW_SETTING)(`ROBOFRAMEWORK_DAILY_FLOWS`)이고, [flow_datasets_setting](../../../src/roboframework/collector/flows.py#flow_datasets_setting)`(text) -> tuple[FlowDataset, ...]`이 글을 자료들로 바꾼다. 없음, 빈 글, `off`, `0`, `false`, `no`는 꺼짐(빈 튜플), `all`, `on`, `1`, `true`, `yes`는 넷 모두, `investor,credit`처럼 쉼표로 이은 이름은 그 자료들(차례는 `FLOW_ORDER`)이다. 모르는 이름은 `ValueError`다. 값을 읽어 넘기는 것은 수집 서비스의 몫이다.
- **부르는 함수.** [run_daily_flows](../../../src/roboframework/collector/flows.py#run_daily_flows)`(*, data_dir, source, datasets, clock=None, sleep=None, on_stop=None) -> dict`. 수집 서비스가 시세 수집과 목표 만들기를 **마친 뒤에** 부른다. `datasets`가 비면 아무것도 부르지 않고 `{"enabled": []}`다. 공급원에 함수가 없거나, 어떤 예외(`CollectionStopped`, `StorageError`, 그 밖의 것)가 나도 밖으로 내지 않고 결과의 `error`(예외의 이름만)에 적는다. 그래서 이 자료의 실패가 시세 수집과 목표 만들기를 막지 않는다. 결과는 `{"enabled": [...], "results": {자료: summary}}`다.
- **하루 갱신** `FlowCollector.update(source, datasets) -> list[FlowResult]`: 자료마다 원주가의 마지막 날에서 [RECHECK_DAYS](../../../src/roboframework/collector/flows.py#RECHECK_DAYS)(14일) 앞부터 마지막 날까지를 다시 받는다. 그 사이에 원주가에 있던 종목이 대상이고, 그 뒤에 끝난 종목은 끝난 날까지 마지막 거래일을 주어 묻는다. 자료 하나가 멈추면(`CollectionStopped`) 그 결과에 `stopped`를 적고 다음 자료로 간다.
  - **늦게 정해지는 값.** 신용은 결제일(두 거래일 뒤)에야 알고, 대차도 늦게 고쳐질 수 있다. 날마다 지난 14일(약 10거래일)을 다시 받으므로 늦게 정해지거나 고쳐진 값은 며칠 뒤에 다시 받아 새 판이 되고(앞 값은 남음), 같으면 `confirmed_at`만 늦춘다. 한 번에 오는 줄(30, 100)이 14일보다 넓어 자료마다 종목 하나에 한 번이다. 약 2,700종목 × 넷이면 약 1만 1천 번, 0.06초 간격으로 약 12분이다.
  - **멈춘 날과 다시 채우기.** 하루 갱신이 14일 넘게 멈추거나 휴장일로 건너뛴 날은 받은 기간 밖이라 모름으로 남는다. 그래서 한 달에 한 번쯤 채우기(19.6)를 다시 돌린다. 채우기는 받은 기간에 없는 기간만 묻는다.
  - **모으기 시작한 날.** 자료마다 날마다의 수집이 처음 끝까지 돈 날(그때 받은 원주가의 마지막 날)을 `daily_since`에 한 번만 적고 다시 바꾸지 않는다. 다만 실패한 종목과 `NOT_READY`의 합이 물은 종목의 [DAILY_SINCE_FAILURE_SHARE](../../../src/roboframework/collector/flows.py#DAILY_SINCE_FAILURE_SHARE)(5%)를 넘은 날은 적지 않고, 그런 날이 아닌 다음 날의 갱신이 적는다. 빠진 종목이 많은 날을 두 구간의 경계로 삼지 않기 위해서다. 그 앞의 값은 채우기가 나중에 받은 것이고, 그 뒤의 값은 그날 저녁에 받은 것이다. 특성 설계가 이 날로 두 구간을 가른다.
- 수집 서비스(`services/**`)에 이 호출과 켜는 값을 잇는 것은 infra의 일이다. 지금 도는 서비스는 바꾸지 않았다.

### 19.8 명령

[main](../../../src/roboframework/collector/flows.py#main): `python -m roboframework.collector.flows <backfill|update|check> --data-dir <폴더> [--token-path <파일>] [--dataset investor …] [--call-interval 0.1] [--window 23:00-06:30] [--no-weekends] [--holiday YYYY-MM-DD …] [--first-day 2016-01-04]`.

| 인자 | 기본 | 뜻 |
| --- | --- | --- |
| `backfill` / `update` / `check` | | 채우기(19.6), 하루 갱신(19.7), 또는 아래의 점검(공급원을 부르지 않음) |
| `--dataset` | 넷 모두(`check`는 투자자별) | `investor`, `short_sale`, `credit`, `loan`, `all`. 여러 번 줄 수 있고, 준 차례와 상관없이 `FLOW_ORDER` 차례로 돈다 |
| `--token-path` | `backfill`, `update`에 꼭 | 한국투자증권 토큰 파일. 실전 앱키를 비밀 값에서 이름으로 읽는 것은 16.10과 같다(시세 조회만) |
| `--window`, `--no-weekends`, `--holiday` | `23:00-06:30`, 주말에 돎, 없음 | 채우기의 시간 창(19.6). 주말과 휴장일의 쉬는 때는 늘 비켜 간다 |
| `--call-interval` | `0.1` | 호출 사이 초(19.6의 한도 나눔) |
| `--first-day` | `2016-01-04` | 채우기의 첫날 |

- 자료마다의 결과를 한 줄 JSON으로 낸다(`{"investor": summary, …}`). 멈추면 그 자료는 `{"stopped": 이유, "failed": 그때까지 실패한 종목}`이다.
- **점검** `check`: 자료마다 [flow_gaps](../../../src/roboframework/collector/flows.py#flow_gaps)`(data_dir, market, dataset=INVESTOR, *, first_day=FLOW_FIRST_DAY, migrated_from=RAW_COLLECTION_FIRST_DAY) -> FlowGaps`의 `summary()`를 목록 하나의 JSON으로 내고 0으로 끝난다.
  - 받은 기간(19.5) 안에서 원주가에 거래가 있던 (종목, 날)마다 그 자료의 줄이 있는지 보고, 없는 날을 종목마다 센다. 투자자별 매매는 거래가 있던 날마다 줄이 있어야 하므로 빠진 날이 곧 공급원이나 저장의 구멍이다. 공매도, 신용, 대차는 거래가 있던 날에도 정말 줄이 없는 날이 있을 수 있어(`--dataset`으로 줄 때) 빠진 날이 곧 구멍은 아니다. 마지막 14일은 받은 기간 밖이라 세지 않는다. 해마다 나눠 읽는다.
  - [FlowGaps](../../../src/roboframework/collector/flows.py#FlowGaps): `dataset`, `checked`(견준 (종목, 날)의 수), `missing`(종목 → 빠진 날 수), `unmigrated`. `summary()`는 `missing_days`(합)와 빠진 날이 많은 종목부터의 `missing_symbols`를 준다.
  - **2020년 앞 원주가를 옮기지 않은 종목.** 원주가 전체는 2020년 앞부터 있는데 그 종목의 첫날이 [RAW_COLLECTION_FIRST_DAY](../../../src/roboframework/collector/flows.py#RAW_COLLECTION_FIRST_DAY)(2020-01-02, 날마다 모은 원주가의 첫날)이면 `unmigrated`에 낸다. 16절의 채우기가 그 종목의 앞 원주가를 옮기지 않았을 수 있고, 채우기(19.6)는 그 종목을 그날 새로 상장한 것으로 보아 2016~2019년을 묻지 않는다. 그날 정말 새로 상장한 종목도 섞이므로 목록은 확인할 거리다.
- 종료 코드: 0 끝까지 마침, 3 시간 창이 끝나 멈춤(다시 실행하면 잇는다), 1 멈춤이나 실패한 종목이 있음, 2 앱키가 없음(`{"missing_key": 이름}`)이나 공급원에 그 자료의 함수가 없음.

### 19.9 크기와 쓰기 속도

지어낸 투자자별 자료(한 파일 300종목 × 248일 = 7만 4천 줄, 값을 무작위로 지어 실제보다 덜 줄어듦)로 잰 값이다.

| 자료 | 한 줄 | 줄 수(어림) | 크기(어림) |
| --- | --- | --- | --- |
| 투자자별(84열) | 약 220바이트 | 약 4,500종목 × 평균 2,000일 = 900만 | 약 2GB |
| 신용(14열) | 약 40바이트 | 약 900만 | 약 0.4GB |
| 대차(4열) | 약 25바이트 | 약 900만 | 약 0.2GB |
| 공매도(2열) | 약 15바이트 | 약 900만 | 약 0.1GB |

- 한 파일(코드 앞 두 글자의 한 해)은 투자자별이 수 MB에서 수십 MB다. 7만 4천 줄의 파일 하나에 50종목을 더해 다시 쓰는 데 약 0.4초, 그 파일을 읽는 데 약 0.06초였다.
- 채우기의 한 묶음(50종목, 약 5분의 호출)은 해마다 파일 한둘, 모두 열몇 개를 다시 써 몇 초다. 호출 시간의 몇 %다.
- 날마다의 수집은 자료마다 그해의 파일(앞 두 글자 수만큼, 수십 개)을 다시 쓴다. 투자자별의 한 해는 약 250MB라 몇 초다. 바뀐 판이 없으면(같은 값만 받음) `confirmed_at`만 바꿔도 그 파일은 다시 쓴다.
- 판이 쌓이는 것: 같은 값은 줄을 늘리지 않으므로 늘어나는 것은 실제로 고쳐진 값뿐이다.

## 20. DART 분기 재무

DART의 분기 재무(다중회사 주요계정, [Connectors 6.6](Connectors.md#66-dart-분기-재무))를 판(접수번호)마다 저장하고, 2015년부터 채우고, 새로 접수된 정기보고서를 날마다 받는다(I82). 다중회사 주요계정은 마지막 정정판만 주므로, 정정된 보고서의 앞 판(처음 판과 사이의 판)은 그 접수번호로 XBRL 원본에서 받는다([Connectors 6.7](Connectors.md#67-dart-xbrl-원본-재무)). 처음 판인지 정정판인지는 정기보고서의 공시 목록(14절)으로 가린다. 기업개황의 업종 코드와 결산월도 받은 때와 함께 둔다([Connectors 6.8](Connectors.md#68-dart-기업개황)). 저장소는 [roboframework.storage.financials](../../../src/roboframework/storage/financials.py)에, 채우기와 날마다의 수집은 [roboframework.collector.financials](../../../src/roboframework/collector/financials.py)에 있다. [roboframework.storage](../../../src/roboframework/storage/__init__.py)는 이 절의 심볼을 다시 내보내지 않는다. 특성이 이 값을 어떻게 쓰는지는 특성 설계(Features.md 12절)가 정한다.

### 20.1 폴더와 파일

모두 `marketdata/dart_financial/<시장>/` 아래다.

| 무엇 | 경로 |
| --- | --- |
| 주요계정의 판들 | `accounts/<사업연도>/<보고서 코드>.parquet` |
| XBRL로 받은 앞 판들 | `xbrl/<사업연도>/<보고서 코드>.parquet` |
| XBRL을 물은 결과(찾음, 파일 없음, 거절) | `xbrl/outcomes.parquet` |
| 물은 회사와 줄이 왔는지 | `asks/<사업연도>-<보고서 코드>.json` |
| 날마다의 수집과 정기공시 채우기가 어디까지 했는지, 주요계정 채우기를 처음 돈 날 | `state.json`(`daily_through`, `regular_disclosures_through`, `accounts_asked_since`) |
| 기업개황 | `companies.parquet` |
| 정기보고서의 공시 목록 | 14절의 공시 저장소 그대로(`marketdata/disclosure/…`) |
| 멈춤과 실패 기록 | 8.3, 8.6의 파일. 수집 단계 이름은 `dart_financial`, `dart_xbrl`, `dart_company`, `dart_disclosure_backfill` |

보고서 코드는 [REPORT_CODES](../../../src/roboframework/storage/financials.py#REPORT_CODES)다(`Q1` 11013, `HALF` 11012, `Q3` 11014, `ANNUAL` 11011). 쓰기는 폴더마다 `write_lock`을 잡고 파일 전체를 바꿔치기로 쓴다(3절).

### 20.2 열

열쇠는 회사(`corp_code`), 사업연도(`business_year`), 보고서(`report`), 접수번호(`receipt_no`)다. 두 Parquet 파일의 앞 여섯 열이 같다.

| 열 | 타입 | 뜻 |
| --- | --- | --- |
| `corp_code` | string | 고유번호 8자리 |
| `business_year` | int16 | 사업연도. 그 보고서의 기간이 끝나는 달력 해다(20.3) |
| `report` | string | 보고서 코드 |
| `receipt_no` | string | 접수번호 14자리(판) |
| `receipt_date` | date32, 빈값 가능 | 공시 목록의 접수일. 적을 때 공시 목록에 없었으면 빈값이고, 나중에 공시 목록에 들어오면 채운다(20.5) |
| `available_at` | timestamp(UTC) | 그 판을 쓸 수 있다고 보는 첫 시각(20.5) |
| `received_at` | timestamp(UTC) | 그 판을 처음 받은 시각 |

- 주요계정(`accounts`): 그 밖의 열은 [Connectors 6.6](Connectors.md#66-dart-분기-재무)의 `DartAccount`에서 회사·사업연도·보고서·접수번호·접수번호의 날을 뺀 것과 같은 이름이다(`stock_code`, `basis`, `statement`, `account_name`, `current_*`, `prior_*`, `before_prior_*`, `order`, `currency`). `basis`와 `statement`는 연결의 값 글(`CFS`·`OFS`, `BS`·`IS`)이다.
- XBRL(`xbrl`): [Connectors 6.7](Connectors.md#67-dart-xbrl-원본-재무)의 `DartXbrlAccount`의 `basis`, `item`(이름, `TOTAL_ASSETS` 등), `period_end`, `current_amount`, `current_cumulative_amount`, `currency`, `concept`, `current_start`, `current_days`, `cumulative_start`, `cumulative_days`, `report_length_ok`, `problem`에 아래 두 열을 더한다. `concept`는 받은 글 그대로다(당기와 누적을 두 개념이 나눠 가지면 `+`로 이은 이름).
  - `current_comparable`, `cumulative_comparable`(bool): 그 칸을 다른 줄과 견주거나 분기 값의 셈(앞뒤 누적의 차)에 써도 되는지. [xbrl_comparable](../../../src/roboframework/storage/financials.py#xbrl_comparable)`(report, item, current_days, cumulative_days) -> (당기, 누적)`이 정한다. 재무상태표 계정은 당기가 늘 참, 누적이 늘 거짓이다. 손익 계정은 그 칸의 날 수가 Connectors 6.7의 표준 범위(당기는 사업보고서 350~380, 나머지 80~100, 누적은 1분기 80~100, 반기 170~190, 3분기 260~280, 사업보고서는 없음)에 들 때만 참이다. 짧은 첫 회계 기간, 석 달 결산, 문맥이 모자란 파일(`report_length_ok`가 거짓)의 손익은 이 표시로 드러나고, 쓰는 쪽은 거짓인 칸을 분기 값의 셈에 쓰지 않는다.
- [FinancialEdition](../../../src/roboframework/storage/financials.py#FinancialEdition): 판 하나의 열쇠, `receipt_date`, `received_at`, `assumed_receipt_date`(접수일을 모를 때 접수일로 볼 날, 기본 `None`, 저장하지 않고 `available_at`에만 쓴다, 20.5). `key`, `available_at`. 모양이 틀리면 `ValueError`나 `TypeError`다.
- [AccountEdition](../../../src/roboframework/storage/financials.py#AccountEdition)`(edition, rows)`: 주요계정의 판 하나와 그 줄들(값 열 이름의 사전). [XbrlEdition](../../../src/roboframework/storage/financials.py#XbrlEdition)`(edition, status, reason, rows)`: XBRL의 판 하나. `status`는 `found`, `missing`(파일 없음, `014`), `rejected`(읽기 거절, `MALFORMED`)이고 `found`만 줄이 있다. 줄의 이름이 다르거나 타입이 틀리면 `ValueError`, `TypeError`다.

### 20.3 저장

[FinancialStore](../../../src/roboframework/storage/financials.py#FinancialStore)`(data_dir)`.

- `record_accounts(market, editions) -> RecordedEditions`, `record_xbrl(market, editions) -> RecordedEditions`.
  - **덮어쓰지 않는다.** 이미 있는 접수번호의 판은 다시 적지 않고 처음 받은 줄과 `received_at`을 그대로 둔다. 다시 받은 줄이 달랐으면 `differed`로 센다(공급원이 같은 접수번호의 값을 고친 것. 알리기만 한다).
  - **똑같은 줄이 두 번 오면 하나로 둔다.** 한 판 안에서 값이 모두 같은 줄은 하나만 적고 `duplicates`로 센다.
  - 줄이 없는 판(받았는데 빈 답)은 줄을 만들지 않는다. XBRL의 `missing`과 `rejected`는 줄 없이 `xbrl/outcomes.parquet`에 접수번호, 결과, 까닭(`reason`), 받은 시각을 남긴다. 한 접수번호는 한 번만 적는다.
  - [RecordedEditions](../../../src/roboframework/storage/financials.py#RecordedEditions): `added`(새 판), `rows`(새 줄), `same_receipt`(이미 있던 판), `differed`, `duplicates`.
- `receipts(market, part="accounts") -> {접수번호: (회사, 사업연도, 보고서)}`, `xbrl_outcomes(market) -> {접수번호: (결과, 까닭)}`.
- **물은 회사와 없음.** [FinancialAskLog](../../../src/roboframework/storage/financials.py#FinancialAskLog)`(data_dir)`: `read(market, year, report) -> {회사: (마지막으로 물은 시각, 줄이 온 적이 있는지)}`, `put(market, year, report, asked: {회사: 줄이 왔는지}, asked_at)`. 수집기는 물은 100곳과 온 회사를 견줘 오지 않은 회사를 없음으로 적는다. 줄이 온 적이 있는 회사는 없음으로 되돌리지 않는다. 판과 물은 기록은 판을 먼저 적고 물은 기록을 뒤에 적으므로, 사이에 멈추면 그 묶음을 다시 묻는다(같은 접수번호는 다시 적지 않는다).
  - 없음은 나중에 다시 묻는다. [MISSING_RECHECK_DAYS](../../../src/roboframework/collector/financials.py#MISSING_RECHECK_DAYS)(30일)가 지난 없음을, 기간의 끝에서 [MISSING_SETTLE_DAYS](../../../src/roboframework/collector/financials.py#MISSING_SETTLE_DAYS)(120일)가 지난 뒤에 한 번 물을 때까지 다시 묻는다. 그 뒤의 없음은 굳은 없음이다(그해에 상장하지 않았거나, 금융회사의 2023년 3분기 앞처럼 공급원에 없는 것). 늦게 낸 보고서는 날마다의 수집(20.7)이 공시 목록으로 찾아 묻는다.
- [FinancialStateLog](../../../src/roboframework/storage/financials.py#FinancialStateLog)`(data_dir)`: `read(market) -> {이름: 날}`, `put(market, name, day)`. 날마다의 수집이 `daily_through`(공시 목록을 어디까지 보았는지)를, 정기공시 채우기가 `regular_disclosures_through`(20.4)를, 주요계정 채우기가 처음 돈 날 `accounts_asked_since`([ACCOUNTS_SINCE_MARK](../../../src/roboframework/collector/financials.py#ACCOUNTS_SINCE_MARK), 20.7)를 둔다.
- 기간의 끝날: [period_end_of](../../../src/roboframework/storage/financials.py#period_end_of)`(business_year, report, fiscal_month=12) -> date`. **사업연도(`bsns_year`)는 회계연도가 끝나는 해가 아니라 그 보고서의 기간이 끝나는 달력 해다**(리드가 3, 6, 9, 11월 결산 회사의 2017, 2024, 2025년 네 보고서를 실제 DART로 확인). 결산월은 끝달만 정한다: 결산월에서 사업 0, 3분기 3, 반기 6, 1분기 9달 앞의 달이고 해는 사업연도 그대로다(3월 결산의 2025 1분기는 2025-06-30, 2024 사업보고서는 2024-03-31. 6월 결산의 2024 1분기는 2024-09-30, 3분기는 2024-03-31). 그래서 12월 결산이 아니면 한 회계연도의 보고서들이 두 사업연도에 걸친다. 주요계정 채우기는 회사마다 이 날이 지난 보고서만 묻고, "없음"이 굳는 날(`MISSING_SETTLE_DAYS`)도 이 날부터 센다. 결산월은 기업개황(20.6)에서 알고, 모르면 12월로 본다(그런 회사는 `check`의 `unknown_fiscal_month`에 드러나고, 결산월을 알게 된 뒤 굳는 날을 다시 센다).
- XBRL 결과의 다시 적기: `record_xbrl(market, editions, *, retry=False)`. `retry`면 이미 적힌 결과(파일 없음, 거절)를 새로 물은 결과로 바꾼다. 찾은 판의 줄은 처음 받은 것을 덮지 않는다.

### 20.4 처음 판과 정정판

- 정기보고서는 공시 목록(14절)에서 보고서명으로 고른다. 실제 목록의 앞말은 `[기재정정]`, `[첨부정정]`, `[첨부추가]` 셋이고, 셋 모두 처음 판의 뒤 판으로 본다(`[첨부정정]`, `[첨부추가]`는 대개 숫자가 그대로인 새 접수번호다). 정기공시 유형에 섞여 오는 `소액공모법인결산서류`는 정기보고서가 아니라 뺀다. [parse_report_name](../../../src/roboframework/storage/financials.py#parse_report_name)`(name) -> (사업·반기·분기보고서, 기간의 해, 달, 정정 머리말이 있는지) | None`이 `[기재정정]사업보고서 (2023.12)`처럼 머리말(`[…]`이 여럿일 수 있음), 이름, `(YYYY.MM)`으로 된 것만 읽는다. 저장소에서 먼저 [PERIODIC_REPORT_PATTERN](../../../src/roboframework/storage/financials.py#PERIODIC_REPORT_PATTERN)으로 거른다(14.3의 `name_pattern`).
- [report_editions](../../../src/roboframework/storage/financials.py#report_editions)`(rows) -> {접수번호: ReportEdition}`: 회사, 보고서 이름, 기간이 같은 것을 한 무리로 두고 접수일, 접수번호 차례로 놓는다. 머리말이 없는 가장 이른 것이 처음 판이다(없으면 가장 이른 것). [ReportEdition](../../../src/roboframework/storage/financials.py#ReportEdition)은 `receipt_no`, `corp_code`, `kind`, `period_year`, `period_month`, `receipt_date`, `amended`, `first_receipt_no`, `sequence`(처음 판이 0), `first_listed`(앞말이 없는 판이 목록에 있었는지. 거짓이면 처음 판이 목록에 없어 가장 이른 정정판을 처음 판으로 둔 것이다), `attachment_only`(앞말이 있고 모두 `[첨부추가]`나 `[첨부정정]`인지, 20.8의 점검이 쓴다), `group`이다.
- [report_kind](../../../src/roboframework/storage/financials.py#report_kind)`(kind, period_month, fiscal_month=12) -> 보고서 코드 | None`: 결산월에서 몇 달 떨어졌는지로 정한다(사업 0, 반기 6, 분기 3과 9). 결산월은 기업개황(20.6)에서 알고, 모르면 12월로 본다. 사업연도는 기간의 해다(20.3).
- 2020년 앞의 공시 목록은 14절의 수집기가 받지 않았으므로 채우기의 첫 단계(20.7의 `disclosures`)가 [DISCLOSURE_BACKFILL_FIRST_DAY](../../../src/roboframework/collector/financials.py#DISCLOSURE_BACKFILL_FIRST_DAY)(2015-01-01)부터 [REGULAR_DISCLOSURES_LAST_DAY](../../../src/roboframework/collector/financials.py#REGULAR_DISCLOSURES_LAST_DAY)(14절 수집의 첫날 2020-01-02의 앞날, 고정)까지 **정기공시만**(연결의 `disclosure_type=DartDisclosureType.REGULAR`, 정정 보고서도 함께 옴, [Connectors 6.5.2](Connectors.md#652-공시-목록)) 받아 같은 공시 저장소에 더한다.
  - **모든 공시를 받은 날로 적지 않는다.** 거른 목록이므로 14절의 받은 기록(`DisclosureDayLog`)에는 적지 않는다. 그래서 그 날들은 공시 저장소의 다른 쓰임에 '받았는데 공시가 없음'이 아니라 '아직 받지 않음'으로 남는다. 어디까지 채웠는지는 `state.json`의 [REGULAR_DISCLOSURES_MARK](../../../src/roboframework/collector/financials.py#REGULAR_DISCLOSURES_MARK)(`regular_disclosures_through`)에 따로 적고, 다음 실행은 그 다음 날부터 잇는다. 14절의 수집기는 받은 기록의 마지막 날만 보므로 흔들리지 않는다.
  - 나중에 그 날들의 모든 공시를 받아도(14절의 수집기를 앞으로 넓히는 경우) 같은 접수번호는 한 번만 두므로(14.3) 겹치지 않는다.
- 정정판(`sequence`가 1 이상)의 주요계정이 저장되어 있으면, 같은 무리에서 그보다 앞의 판들을 XBRL로 받는다. 앞의 판이 이미 주요계정으로 저장되어 있거나(날마다의 수집이 정정 앞에 받은 것) 전에 XBRL을 물었으면 묻지 않는다. 처음 판이 아닌 판만 있는 보고서(정정되지 않은 보고서)는 더 받지 않는다.
- 공시 목록에 없는 접수번호(`unknown_receipts`)는 판을 가리지 못해 XBRL을 묻지 않는다.

### 20.5 읽기

- **어느 때까지 접수된 판만.** [available_at](../../../src/roboframework/storage/financials.py#available_at)`(receipt_date, receipt_no, assumed_receipt_date=None) -> datetime`: 접수일의 다음 날 한국 시각 0시(14.4의 공시와 같은 규칙)다. 접수일을 모르면(적을 때 공시 목록에 없던 판) 접수번호 앞 여덟 자리의 날([receipt_day](../../../src/roboframework/storage/financials.py#receipt_day))의 **다음 거래일**([next_trading_day](../../../src/roboframework/storage/financials.py#next_trading_day), 원주가 저장소가 덮는 거래일로 셈)을 접수일로 보고 그다음 날부터 쓴다(Features.md 12.3). 수집기가 이 날을 `FinancialEdition.assumed_receipt_date`로 주고, `available_at`이 그 다음 날로 잡는다. 거래일을 모르면(원주가가 그날을 덮지 않음) 연휴를 넘기게 [UNKNOWN_RECEIPT_DELAY_DAYS](../../../src/roboframework/storage/financials.py#UNKNOWN_RECEIPT_DELAY_DAYS)(10일) 뒤로 늦춘다. 미래의 판이 새지 않게 이른 쪽으로 틀리지 않기 위해서다.
- **나중에 안 접수일.** `fill_receipt_dates(market, {접수번호: 접수일}) -> 채운 판의 수`: 공시 목록에 나중에 들어온 판의 빈 `receipt_date`를 채우고 `available_at`을 그 다음 날로 고친다. 빈 칸만 채우고 값과 이미 있는 접수일은 바꾸지 않는다. 공시 채우기, 주요계정 채우기, 날마다의 수집이 저장된 공시 목록으로 부른다(결과의 `dates_filled`).
- `read_accounts(market, *, available_by=None, as_of=None, years=None, reports=None, corp_codes=None, all_editions=False) -> pa.Table`: (회사, 사업연도, 보고서)마다 `available_at`이 `available_by` 이하인 판 가운데 가장 늦은 판(같으면 접수번호가 큰 판)의 줄만 준다. `as_of`는 그 시각까지 받은 판만 본다(`received_at`). `all_editions`면 모든 판을 준다. `read_xbrl`도 같다.
- `current_editions(market, *, available_by=None, as_of=None, groups=None, allow_outdated=False) -> {(회사, 사업연도, 보고서): (접수번호, "accounts" 또는 "xbrl") | None}`: 두 곳을 함께 보고 그때 쓸 수 있던 마지막 판이 어느 곳의 어느 판인지 준다. 정정판이 아직 접수되지 않은 때에는 XBRL로 받은 처음 판이 나온다. 쓰는 쪽은 이것으로 고른 판의 줄을 그 곳에서 읽는다. 값이 `None`(모름)인 열쇠를 앞 판의 값으로 채우지 않는다. `None`은 둘이다.
  - **더 늦은 판이 저장되지 않음.** 그때 이미 접수된 같은 무리의 가장 늦은 판이 저장되어 있지 않다(읽지 못했거나 아직 묻지 않음). 처음 값이 이 검사를 한다. 앞 판이라도 원할 때만 `allow_outdated=True`로 끈다.
  - **기간이 맞지 않음.** 판의 기간이 사업연도, 보고서, 결산월로 셈한 것([period_fits](../../../src/roboframework/storage/financials.py#period_fits)`(business_year, report, period, fiscal_month)`)과 다르거나, 한 열쇠에 기간이 다른 판이 함께 있다. 한 해에 결산이 두 번인 회사(부동산투자회사 등)는 사업보고서의 끝달이 결산월과 다르거나 같은 사업연도와 보고서에 기간이 둘이라, 틀린 기간으로 읽지 않고 모름으로 둔다. 결산월을 모르는 회사는 해만 본다. 결산월은 지금(`as_of`면 그때까지 받은) 기업개황의 값이라 결산월을 바꾼 회사의 앞 보고서도 모름이 된다. `allow_outdated`로 꺼지지 않는다.
- **무리.** `groups`는 [edition_groups](../../../src/roboframework/storage/financials.py#edition_groups)`(공시 목록의 줄) -> {(회사, 보고서 이름, 기간의 해, 달): ((접수번호, 쓸 수 있는 때), …)}`이고, 주지 않으면 저장된 공시 목록으로 만든다([financial_groups](../../../src/roboframework/storage/financials.py#financial_groups)`(data_dir, market=Market.KR, *, as_of=None)`. `as_of`면 그 시각까지 받은 공시만 본다). 공시 목록을 모두 읽으므로, 여러 날을 되풀이해 물을 때는 `financial_groups`를 한 번 만들어 준다. 공시 목록이 저장되지 않은 구간의 더 늦은 판은 알 수 없다.
  - 저장된 판이 공시 목록에 있으면 그 무리다. 없으면 `report_groups(market, listed, fiscal_months) -> {접수번호: 무리}`가 회사, 보고서 이름, 기간으로 잇는다. 기간은 저장된 줄(`current_period` 글의 마지막 날, XBRL은 `period_end`)에서 읽고, 줄에 없으면 `period_end_of`로 셈한다. 그래서 앞 판이 목록에 없고 정정판만 있어도 뒤처진 것을 안다.
  - 목록에 아직 없는 저장된 판이 접수번호로 목록의 가장 늦은 판보다 늦으면 뒤처진 것이 아니다([newest_is_missing](../../../src/roboframework/storage/financials.py#newest_is_missing)).

### 20.6 기업개황

[CompanyStore](../../../src/roboframework/storage/financials.py#CompanyStore)`(data_dir)`, [CompanyProfile](../../../src/roboframework/storage/financials.py#CompanyProfile)(`corp_code`, `corp_name`, `stock_code`, `corp_class`, `industry_code`, `fiscal_month`, `established`).

- `record(market, profiles, received_at) -> int`: 값이 앞과 같으면 `confirmed_at`만 늦추고, 다르면 앞의 줄을 남기고 새 줄(`received_at` = `confirmed_at` = 받은 시각)을 더한다. 기업개황은 부른 날의 값이라 지난 이력이 아니므로 받은 때가 곧 그 값을 안 때다.
- `read(market, *, as_of=None) -> {회사: CompanyProfile}`: 그 시각까지 받은 마지막 값. `confirmed(market) -> {회사: 마지막으로 받은 시각}`.
- `fiscal_month_changes(market) -> {회사: 시각}`: 지금의 결산월이 그 앞에 쓰던 값(앞의 줄, 첫 줄이면 모를 때 쓰는 12월)과 다른 회사와, 지금의 결산월을 처음 안 시각.
- `companies` 단계는 없거나 [COMPANY_REFRESH_DAYS](../../../src/roboframework/collector/financials.py#COMPANY_REFRESH_DAYS)(30일)가 지난 회사를 모두 받는다. 한 번에 1건이라 약 4,000번이다.
- 날마다의 수집은 개황이 없는 회사(20.7의 묻는 회사 가운데. 잇따른 실패로 묻지 못한 새 회사가 여기서 다시 물린다)와 30일이 지난 것을 이 차례로, 오래된 것부터 하루 [COMPANY_DAILY_REFRESH](../../../src/roboframework/collector/financials.py#COMPANY_DAILY_REFRESH)(300곳)까지 새로 받는다. 채우기로 한 날에 받은 약 4,000곳이 한 날에 몰리지 않게 나누므로 한 바퀴에 약 14일이 더 걸리고, 한 회사의 개황은 늦어도 약 한 달 반 안에 새로 받는다.
- **회사 하나의 실패.** 회사 하나 탓일 수 있는 실패(`CollectionStopped.may_be_item`)는 적고 다음 회사로 간다. 실패한 회사와 개황이 없다고(`None`) 온 회사는 `FailureLog`에 적어 다음부터 뒤에 묻는다(8.6의 `in_turn`). 그래서 늘 실패하는 회사가 하루 몫을 차지하거나 앞을 막지 않는다. 개황이 없다고 온 회사는 날마다의 수집이 30일 뒤에야 다시 묻는다. 하루 한도, 인증, 저장 실패는 그대로 멈춘다. 지나간 실패도 멈춤 기록(8.3)에는 남고, 알림은 처음이거나 까닭이 달라졌을 때만 간다(8.4).
- **잇따른 실패.** 세 곳이 잇따라 실패하면 공급원의 문제로 보고 그 실행에서 개황을 더 묻지 않는다. 날마다의 수집은 그대로 재무로 간다. `companies` 단계는 셋 가운데 처음 실패한 회사가 있으면 멈추고(다음 실행은 이들을 뒤로 돌린다), 전에도 실패한 회사만 뒤에 모인 것이면 마친 것으로 보아 `all`이 `accounts`로 간다.

### 20.7 채우기와 날마다의 수집

[FinancialCollector](../../../src/roboframework/collector/financials.py#FinancialCollector)`(*, source, data_dir, clock=None, sleep=None, on_stop=None, max_calls=DEFAULT_MAX_CALLS, first_year=FIRST_YEAR)`. 공급원은 [FinancialSource](../../../src/roboframework/collector/financials.py#FinancialSource)(Connectors 6.5~6.8의 네 함수와 `calls`)다. 실패는 8절의 `FailureGuard`로 처리하고 단계마다 수집 단계의 이름이 따로다(20.1).

- **묻는 회사.** 회사 분류(Y, K, N)로 거르지 않는다. 폐지 회사는 지금 분류가 `E`로 오지만 종목 코드가 있기 때문이다(2016년 3월에 454건). [financial_universe](../../../src/roboframework/collector/financials.py#financial_universe)`(data_dir)`: 가장 늦게 받은 고유번호 목록(14.3)에서 종목코드가 있는 회사와, 공시 목록에서 종목코드를 달고 정기보고서를 낸 회사(지금은 폐지된 회사)를 합친다. 고유번호 목록이 없으면 `ValueError`다.
- **단계.** 단계마다 [FinancialResult](../../../src/roboframework/collector/financials.py#FinancialResult)(`step`, `finished`, `calls`, `asked`, `added`, `rows`, `absent`(없음), `same_receipt`, `differed`, `duplicates`, `missing`, `rejected`, `unknown_receipts`, `days`, `behind`(가장 늦은 판이 저장되지 않은 보고서), `dates_filled`(나중에 접수일을 채운 판, 20.5), `odd_periods`(끝달이 결산월과 맞지 않아 날마다의 수집이 묻지 않은 정기보고서), `companies`(날마다의 수집이 물은 기업개황), `relabelled`(결산월을 새로 알아 다시 물은 보고서), `companies_failed`(기업개황을 받지 못하고 지나간 회사), `deferred`(맨 뒤로 돌린 접수번호가 또 막혀 남긴 수), `refused`(거절되어 못 받은 요청의 수), `refused_requests`(그 요청들. 예: `accounts 2024-11011 00100000~00199999 (100)`, `xbrl <접수번호>`, `company <고유번호>`, `disclosures <첫날>~<끝날>`), `out_of_budget`(호출 한도에서 멈춤). `finished`는 호출 한도에서 멈추지 않았고 거절된 요청도 없을 때만 참이다)를 돌려주고 `summary()`가 한 줄 JSON의 값이다.
  - `backfill_disclosures(first_day=DISCLOSURE_BACKFILL_FIRST_DAY)`: 2015년부터의 정기공시 목록(20.4). 채운 날(`regular_disclosures_through`)의 다음 날부터 고정된 끝날 `REGULAR_DISCLOSURES_LAST_DAY`(2020-01-01)까지를 90일씩 묶어 부른다. 호출 수: 리드가 실제로 불러 보니 2016년 3월 2,544건(26쪽), 5월 3,014건(31쪽), 2018년 1~3월 1,502건(16쪽)이라 2015~2019년 모두 약 500번이다(모든 공시를 받으면 약 9천 번). 정정 전후가 모두 오고 겹친 접수번호는 없었다.
  - `backfill_accounts(last_year=None)`: 기간이 끝나는 해인 사업연도 [FIRST_YEAR](../../../src/roboframework/collector/financials.py#FIRST_YEAR)(2015)~올해 × 보고서 넷을 100곳씩 묻는다. 기간이 아직 끝나지 않은 보고서는 건너뛴다. 물은 회사는 다시 묻지 않고 없음만 20.3대로 다시 묻는다. 약 40묶음 × 48 = 2,000번 안팎이다.
  - `backfill_xbrl()`: 정정판의 앞 판을 XBRL로(20.4). 정정이 드물어 수백 번 안팎으로 본다.
  - `collect_companies()`: 기업개황(20.6).
- **이어 받기와 한도.** 묻기마다 받은 것을 적고 나서 물은 기록과 받은 기록을 적으므로 언제 멈춰도 다음 실행이 남은 것부터 잇는다. 한 실행은 [DEFAULT_MAX_CALLS](../../../src/roboframework/collector/financials.py#DEFAULT_MAX_CALLS)(15,000번)에서 멈추고 `finished`가 거짓인 결과를 돌려준다(하루 한도 약 2만 번에서 14절의 날마다 공시 수집의 몫을 남긴다). 하루 한도(`020`, `DAILY_LIMIT`)를 만나면 8절대로 그 단계가 다음 날 0시까지 멈추고(`CollectionStopped`), 다음 실행이 멈춘 곳부터 잇는다.
- **거절된 요청**(`error1.html`, 8.1). 그 요청만 `refused`로 세고 이어 간다. 물은 기록, 없음, XBRL의 결과 어디에도 적지 않으므로 다음 실행이 다시 묻는다.
  - 거절된 주요계정 묶음은 다음 실행에서 다른 묶음 뒤에 묻는다(8.6). 한 단계 안에서는 다시 묻지 않는다.
  - 날마다의 수집은 새 보고서의 묶음이 거절되면 나머지를 마치되 `daily_through`를 적지 않아, 다음 실행이 같은 날들을 다시 본다. 그 밖의 거절(XBRL, 기업개황, 뒤처진 보고서)은 저장한 것만으로 다시 묻게 되므로 `daily_through`를 막지 않는다.
  - 정기공시 채우기는 거절된 구간 뒤의 것도 저장하지만 `regular_disclosures_through`는 그 앞에서 멈춘다. 다음 실행이 그 구간부터 다시 받는다.
  - 전에도 거절된 주요계정 묶음, 접수번호, 회사는 "잇따라 3번"에 세지 않는다. 늘 거절되는 것 셋이 뒤에 모여 날마다 멈추게 해 뒤의 단계(XBRL)에 가지 못하는 일을 막기 위해서다. 처음 거절되는 셋이 잇따르면 멈춘다. 묶음은 사업연도, 보고서, 첫 회사가 같으면 같은 것으로 본다. 공시 구간은 늘 센다.
  - 그날 물을 묶음이 모두 전에도 거절된 것이면, 정말 막힌 날에도 이 단계는 멈추지 않고 알리지도 않는다. 결과의 `finished`가 거짓이고 `refused`가 남으므로 자료를 잃지는 않는다. 이어지는 것은 서비스가 날수로 알린다.
  - 그 대신 전에도 거절된 요청이 또 거절되는 수에 단계마다 하루 [REFUSED_RETRY_LIMIT](../../../src/roboframework/collector/financials.py#REFUSED_RETRY_LIMIT)(20번)의 위 끝을 둔다. 세지 않는 만큼 정말 막힌 날 아는 거절을 모두 다시 묻게 되기 때문이다. 단계 셋을 합쳐 하루 60번, 1초 간격으로 1분이라 부담이 작고, 막힌 것이 적은 보통 날에는 모두 한 번씩 묻는다. 위 끝에 이르면 나머지는 부르지 않고 `refused`에 넣는다. 오래전에 거절된 것부터 물으므로(8.6) 날마다 돌아간다. 받은 것은 세지 않아, 풀린 날에는 모두 받는다. 수는 `CallCountLog`에 `dart_financial_refused`, `dart_xbrl_refused`, `dart_company_refused`로 두어 그날의 모든 실행이 나눠 쓴다. `retry-xbrl`은 사람이 시키는 일이라 이 끝을 보지 않는다.
  - 거절은 멈춤이 아니라서 알림을 부르지 않는다. 부르는 쪽은 결과의 `finished`와 `refused`로 안다. 잇따라 3번이면 멈춤이라 알린다.
- **접수번호 하나만 늘 막힐 때.** XBRL을 묻다 멈추면 멈춤 기록의 `symbol`에 접수번호를 남긴다. `TRANSIENT`, `UNKNOWN`(거절은 위의 규칙)으로 멈추게 한 접수번호는 `FailureLog`에 적어 다음 날부터 맨 뒤에 묻는다(8.6). 앞선 날에 멈추게 하고 성공한 적이 없는 접수번호가 다른 날 또 멈추면(이틀째) 까닭 앞에 `deferred `를 붙여 적고, 그다음부터는 또 막혀도 멈춤으로 내지 않고 `deferred`로 세고 마친다(날마다의 수집은 `daily_through`를 적는다). 멈춘 날은 모두 알리고, 지나가는 접수번호는 같은 까닭이면 다시 알리지 않는다(8.4). 정말 막힌 것일 수 있어 그날은 더 묻지 않고, 뒤로 돌린 것이 여럿이면 날마다 하나씩 돌아가며 묻는다. DART 전체가 막힌 날이면 앞의 다른 요청에서 이미 멈춘다.
- **뒤처진 보고서 다시 묻기.** 주요계정 채우기와 날마다의 수집은 끝에 공시 목록의 각 무리에서 가장 늦은 판과 저장된 접수번호를 견준다. 저장된 판이 공시 목록에 없으면 회사, 보고서 이름, 기간으로 무리를 잇는다(20.5). 저장된 판이 있는데 가장 늦은 판이 저장되지 않은 보고서(채우기와 첫 `daily()` 사이의 정정, 공시는 떴는데 주요계정이 아직 앞 판을 주는 날)는 그 회사만 다시 묻는다. 그 판이 쓸 수 있게 된 뒤 아직 묻지 않았으면 묻고, 물었는데 앞 판이 왔으면 접수 뒤 [BEHIND_RETRY_DAYS](../../../src/roboframework/collector/financials.py#BEHIND_RETRY_DAYS)(14일)까지 하루에 한 번 묻는다. 가장 늦은 판이 저장되지 않은 보고서의 수는 결과의 `behind`로 센다.
- **결산월을 새로 안 회사.** 결산월이 틀리면(모를 때는 12월로 본다) 보고서를 다른 보고서로 묻거나 `odd_periods`로 건너뛴다. 주요계정 채우기와 날마다의 수집은 `fiscal_month_changes`(20.6)의 회사마다, 공시 목록의 정기보고서 가운데 지금 결산월로 어느 보고서인지 정해지고, 그 (회사, 사업연도, 보고서)의 판이 하나도 저장되지 않았으며, 결산월을 안 뒤로 묻지 않은 것을 묻는다. 한 번도 묻지 않은 것은 채우기가 처음 돈 날(`accounts_asked_since`)부터 접수된 것만 묻는다. 그 앞의 것은 채우기의 몫이다. 저장한 기록만으로 정하므로 개황을 적은 뒤 멈춰도 다음 실행이 묻고, 한 번 물은 것은 되풀이하지 않는다.
- **날마다의 수집** `daily()`: 공시 목록에서 `daily_through`의 다음 날부터 어제(그리고 받은 공시 목록의 마지막 날)까지 새로 접수된 정기보고서의 회사만 그 사업연도·보고서로 묻는다(처음에는 주요계정 채우기가 처음 돈 날 `accounts_asked_since`부터, 그것도 없으면 지난 7일). 사업연도는 보고서명의 기간의 해, 보고서는 끝달과 결산월로 정한다(20.4의 `report_kind`). 끝달이 결산월과 맞지 않으면(한 해에 결산이 두 번인 회사 등) 어느 보고서인지 모르므로 묻지 않고 `odd_periods`로 센다. 새 정기보고서를 낸 회사의 기업개황이 없으면 결산월을 정하기 전에 개황부터 받는다. 받지 못한 회사는 12월 결산으로 보고 재무를 묻고, 나중에 결산월을 알면 다시 묻는다(위). 이어 정정판이면 앞 판을 XBRL로 받고, 모두 마쳐야 `daily_through`를 적는다. 그 뒤에 오래된 개황을 하루 몫만큼 새로 받고(20.6), 결산월이 바뀐 회사를 다시 묻는다. 개황 새로 받기가 멈춰도 그날의 재무는 이미 적혔고 남은 개황은 다음 날 잇는다. 14절의 공시 수집 뒤에 불러야 그날의 공시가 있다.
- **켜는 값.** [FINANCIAL_SETTING](../../../src/roboframework/collector/financials.py#FINANCIAL_SETTING)(`ROBOFRAMEWORK_DAILY_FINANCIALS`), [financials_setting](../../../src/roboframework/collector/financials.py#financials_setting)`(text) -> bool`: 없음, 빈 글, `off`, `0`, `false`, `no`는 끔(처음 값), `on`, `1`, `true`, `yes`는 켬, 그 밖은 `ValueError`다. [run_daily_financials](../../../src/roboframework/collector/financials.py#run_daily_financials)`(*, data_dir, enabled, source=None, clock=None, sleep=None, on_stop=None, max_calls=5000) -> dict`는 꺼져 있으면 아무것도 하지 않고 `{"enabled": False}`, 켜져 있으면 `daily()`를 돌려 `{"enabled": True, "result": …}`이고, 멈춤은 `stopped`, 그 밖의 예외는 `error`(이름만)에 적고 밖으로 내지 않는다. 수집 서비스에 잇는 것은 infra의 일이다.

### 20.8 명령

[main](../../../src/roboframework/collector/financials.py#main): `python -m roboframework.collector.financials <disclosures|accounts|xbrl|companies|all|daily|check|retry-xbrl> --data-dir <폴더> [--max-calls 15000] [--first-year 2015] [--last-year YYYY]`. 키는 14절처럼 비밀 값에서 읽는다(`DartDisclosureSource.from_env`).

- **거절된 원본 다시 묻기** `retry-xbrl`: [FinancialCollector.retry_xbrl](../../../src/roboframework/collector/financials.py#FinancialCollector.retry_xbrl)`(statuses=("rejected",))`가 거절된 XBRL 원본을 다시 묻고 결과를 `retry`로 바꿔 적는다(연결의 읽기를 고친 뒤 쓴다).
- **멈춘 뒤 잇기.** 공시 채우기의 끝날은 고정이라 호출 한도, 하루 한도, 강제 종료로 멈춰도 다음 실행이 `regular_disclosures_through`의 다음 날부터 끝날까지 받는다. 끝날까지 받아야 `finished`다.
- **점검** `check`: 키 없이 돈다. 공급원을 부르지 않고 저장한 것을 바꾸지 않으며, [financial_check](../../../src/roboframework/collector/financials.py#financial_check)`(data_dir, first_year=FIRST_YEAR, *, today=None) -> FinancialCheck`의 `summary()`를 한 줄 JSON으로 내고 0으로 끝난다. 물은 기록은 `today`(기본은 서울의 오늘)의 해까지 본다. 리드가 실제로 채운 뒤 돌린다. [FinancialCheck](../../../src/roboframework/collector/financials.py#FinancialCheck)의 칸:
  - `periods`: 사업연도·보고서마다 `asked`(물은 회사), `found`(줄이 온 적이 있는 회사), `none`(없음), `companies`(판이 있는 회사), `editions`(주요계정과 XBRL의 판 수).
  - `amended_without_first`: 정정판만 있고 처음 판을 아직 묻지 않은 정정판의 접수번호(XBRL 채우기가 남음). `first_unavailable`: 처음 판을 물었는데 파일이 없거나 거절된 것.
  - `several_editions`: 판이 둘 이상인 (회사, 사업연도, 보고서)의 수(정정 앞뒤의 판, 정상). `in_both`: 같은 접수번호가 주요계정과 XBRL에 함께 있는 것(없어야 한다).
  - `unknown_receipt_date`: 접수일을 모르는 판의 수(20.5에서 다음 거래일로 늦춰 쓰는 판).
  - `first_not_listed`: 처음 판(앞말이 없는 판)이 공시 목록에 없어 가장 이른 정정판을 처음 판으로 둔 저장된 접수번호. `unknown_fiscal_month`: 판이 있는데 기업개황이 없어 결산월을 12월로 본 회사.
  - `odd_periods`: 판의 기간이 사업연도, 보고서, 결산월과 맞지 않거나 기간이 둘이라 `current_editions`가 모름으로 두는 (회사, 사업연도, 보고서). 더 늦은 판이 없는 까닭의 모름은 세지 않는다.
  - `attachment_latest`: 판이 저장된 보고서 가운데 공시 목록의 마지막 판이 `[첨부추가]`나 `[첨부정정]`인 것의 수(`[기재정정]`이 함께 붙은 것은 뺀다). `attachment_unknown`: 그 가운데 마지막 판이 쓸 수 있게 된 뒤에 물었는데도 앞 판만 와, `current_editions`가 계속 모름으로 두는 마지막 판의 접수번호. `attachment_unasked`: 마지막 판이 저장되지 않았지만 그 뒤로 아직 묻지 않은 것의 수. DART가 이런 보고서에 어느 접수번호를 주는지 아직 모르므로, 채운 뒤 `attachment_unknown`이 `attachment_latest`에 견줘 많으면 첨부만 바뀐 판을 뒤처짐에서 뺄지 정한다.
  - `two_three_month_periods`: XBRL에서 석 달 기간 둘의 값이 달라 모르게 된 계정의 수(`problem`). `joined_concepts`: `concept`에 `+`가 있는 줄의 수.
  - `quarters_checked`, `quarters_mismatched`: 마지막 판의 주요계정에서 손익 계정마다 1분기, 반기, 3분기의 석 달 값(`current_amount`)의 합과 3분기 누적(`current_cumulative_amount`)을 견준 수와, 어긋난 (회사, 회계연도가 끝나는 해, 연결·별도, 계정 이름). 한 회계연도의 분기들은 두 사업연도에 걸칠 수 있어 회계연도로 모으고, `odd_periods`의 것은 뺀다.
- `all`은 `disclosures`, `companies`, `accounts`, `xbrl`의 차례다. 앞 단계를 마쳐야 다음으로 간다(거절된 요청만 남은 단계는 지나간다). 결산월을 먼저 알아야 주요계정을 옳은 기간으로 묻기 때문이다.
- 단계마다의 `summary()`와 `calls`를 한 줄 JSON으로 낸다. 멈추면 그 단계는 `{"stopped": 이유}`다.
- 종료 코드: 0 마침, 3 이번 실행의 호출 한도에서 멈춤(다시 실행하면 잇는다), 4 거절된 요청만 남음(다음 단계까지 모두 돌았다. 무엇인지는 단계의 `refused_requests`에 있고, 다시 실행하면 묻는다), 1 멈춤(하루 한도 포함), 2 키가 없거나 고유번호 목록이 없음.
- 실제 채우기는 리드가 한다. 날마다 하루 한도 안에서 `all`을 되풀이한다. 모두 약 7,000번(공시 목록 500, 주요계정 2,000, XBRL 수백, 기업개황 4,000)이라 하루 한도 안으로 어림한다.
