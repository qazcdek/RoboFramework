# 엔진 설계

이 문서는 엔진 Python 패키지 `roboframework`의 상세 설계다. 패키지 구조, 공개 심볼과 그 동작, 테스트 위치와 실행 명령을 정한다. 엔진이 시스템에서 맡는 자리와 기술 스택은 [시스템 구조](../Architecture.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 프로젝트 구성

엔진은 uv 프로젝트다. 설정 파일은 모두 저장소 루트에 둔다.

| 파일 | 내용 |
| --- | --- |
| `pyproject.toml` | 배포판 이름 `roboframework`, 버전, `requires-python = ">=3.12"`, 실행 의존성(`dependencies`), 빌드 백엔드 `uv_build`, 개발 의존성 그룹 `dev`, pytest 설정 |
| `uv.lock` | uv가 만든 잠금 파일. 손으로 고치지 않는다. |
| `.python-version` | 개발에 쓰는 Python 버전 `3.12`. 지원하는 가장 낮은 버전으로 개발해 그 위 버전 전용 문법이 섞이지 않게 한다. |

- 패키지는 src 배치다. `uv_build`가 `src/roboframework/`를 패키지로 묶고, `uv sync`(또는 `uv run`)가 가상 환경 `.venv/`에 편집 가능 모드로 설치한다. 그래서 테스트는 저장소의 소스를 그대로 임포트한다.
- 의존성은 `pyproject.toml`에 하한 버전(`>=`)으로 적고, 실제로 쓰는 버전은 `uv.lock`이 고정한다. 의존성을 더하거나 빼면 `uv add`·`uv remove`(또는 `pyproject.toml`을 고친 뒤 `uv lock`)로 잠금 파일을 다시 만들고, 아래 표도 고친다.
- 실행 의존성은 엔진을 설치하면 함께 설치되고, `dev` 그룹은 개발과 테스트에서만 쓴다. uv는 `dev` 그룹을 기본으로 설치하므로 `uv sync`와 `uv run pytest`가 따로 설정 없이 돈다.

| 의존성 | 구분 | 하한 | 쓰는 곳 | 이유 |
| --- | --- | --- | --- | --- |
| `pyarrow` | 실행(`dependencies`) | 26.0 | `roboframework.storage`만 | 시세를 사용자 데이터 폴더의 Parquet 파일로 쓰고 읽는다(시세 저장 결정 R12). 가격을 Parquet decimal로, 시각을 UTC로 저장하는 데 쓴다. |
| `empyrical-reloaded` | 개발(`dev` 그룹) | 0.7.3 | 테스트만 | 백테스트 지표 가운데 표준 지표(Sharpe, 최대 하락률 등)를 테스트에서 검산한다(백테스트 지표 결정 S14). 지표는 `roboframework.backtest`가 직접 구현하고 엔진 코드는 이 라이브러리를 가져오지 않는다. |
| `pytest` | 개발(`dev` 그룹) | 8.3 | 테스트만 | 테스트 실행([4. 테스트](#4-테스트)) |

- `pyarrow`는 저장소 모듈 `roboframework.storage` 안에서만 가져온다. 다른 모듈은 저장소의 공개 인터페이스로 시세를 읽고 쓰며 `pyarrow`를 직접 가져오지 않는다. 그래서 저장 형식을 바꿔도 저장소 밖은 고치지 않는다.
- 외부 연결 모듈(`roboframework.market`, `roboframework.llm`, `roboframework.broker`, `roboframework.marketdata`)이 표준 라이브러리만 쓴다는 원칙([외부 연결 설계 1절](Connectors.md#1-원칙))은 그대로다. 실행 의존성이 생겨도 이 모듈들은 `pyarrow`를 가져오지 않는다.
- `empyrical-reloaded`는 `pandas`, `numpy`, `scipy` 등을 함께 설치하지만 모두 `dev` 그룹을 거친 것이라 엔진 실행 환경에는 들어가지 않는다. 엔진 코드(`src/roboframework/`)는 `dev` 그룹의 패키지를 가져오지 않는다.
- PyTorch 등 모델 학습 의존성은 그것을 쓰는 작업에서 더한다.

## 2. 패키지 구조

```text
src/roboframework/
├── __init__.py        # 패키지 루트. 버전 조회
├── market.py          # 공통 시장 타입
├── llm/               # LLM 연결
├── broker/            # 증권사 연결
├── marketdata/        # 시장 데이터 연결
├── models/            # 투자 모델 명세
├── allocation/        # 자금 배분
├── backtest/          # 백테스트 성과 지표, 일 단위 실행기, 검증 구간과 홀드아웃 잠금
├── storage/           # 1분봉·일봉 저장소와 수집 기록
├── collector/         # 시세 수집기
└── services/          # 컨테이너 서비스 실행기
```

- 패키지 루트 모듈은 [roboframework](../../../src/roboframework/__init__.py)이다. 버전 조회만 하고 하위 모듈을 가져오지 않는다([3. 버전 조회](#3-버전-조회)).
- 구성 요소는 `src/roboframework/` 아래에 모듈이나 하위 패키지로 하나씩 둔다. 각 모듈의 구조, 공개 심볼과 동작은 그 모듈의 설계 문서가 정하고, 이 문서는 모듈 목록과 설계 문서로 가는 링크만 둔다. 모듈을 더하는 작업은 이 표에도 한 줄을 더한다.

| 모듈 | 담는 것 | 설계 문서 |
| --- | --- | --- |
| `roboframework.market` | LLM·증권사·시장 데이터 연결과 투자 모델 명세가 함께 쓰는 시장, 종목, 봉 타입. 세 연결 패키지를 가져오지 않는다. | [외부 연결 설계 3절](Connectors.md#3-공통-시장-타입) |
| `roboframework.llm` | LLM 공급자의 추상 클래스 `LLMClient`와 메시지·사용량 타입. 주문 경로와 이어지지 않도록 `roboframework.broker`를 가져오지 않는다. | [외부 연결 설계 4절](Connectors.md#4-llm-연결) |
| `roboframework.broker` | 증권사 계좌의 추상 클래스 `BrokerClient`와 주문·잔고 타입, 실전 계좌 보호 | [외부 연결 설계 5절](Connectors.md#5-증권사-연결) |
| `roboframework.marketdata` | 시장 데이터 공급원의 추상 클래스 `MarketDataSource`(종목 정보, 일봉, 분봉) | [외부 연결 설계 6절](Connectors.md#6-시장-데이터-연결) |
| `roboframework.models` | 갈아 끼우는 투자 모델의 입출력 명세: 예측 모델 `PredictionModel`, 매매 정책 `TradingPolicy`, 모델 설명서와 그 JSON 파일 쓰기·읽기. `roboframework.broker`와 `roboframework.llm`을 가져오지 않는다. | [투자 모델 설계](Models.md) |
| `roboframework.allocation` | 목표 비중을 정수 주식 수와 매매 수량으로 바꾸는 자금 배분과 비용 모델. `roboframework.broker`와 `roboframework.llm`을 가져오지 않는다. | [자금 배분 설계](Allocation.md) |
| `roboframework.backtest` | 백테스트의 성과 지표, 일 단위 실행기, 검증 구간 나누기와 홀드아웃 잠금. 지표 계산은 날짜별 값만 받고, 실행기는 시세를 추상 클래스 `DailyMarketData`로만 받는다. `roboframework.broker`와 `roboframework.llm`을 가져오지 않는다. | [백테스트 설계](Backtest.md) |
| `roboframework.storage` | 국내 1분봉과 일봉(원주가, 수정주가)의 Parquet 저장소와 수집 기록. `pyarrow`는 이 모듈만 가져온다. | [시세 저장과 수집 설계](Data.md) |
| `roboframework.collector` | `MarketDataSource`에서 국내 1분봉을 하루치씩 받아 저장소에 쌓는 수집기 | [시세 저장과 수집 설계](Data.md) |
| `roboframework.services` | 학습·추론 컨테이너 안에서 서비스 하나를 돌리고 heartbeat로 살아 있음을 알리는 실행기와 명령줄(`python -m roboframework.services`) | [컨테이너 배치 설계 5·6절](Deploy.md#5-서비스-실행기) |

- `llm`, `broker`, `marketdata`의 패키지 루트는 추상 모듈의 공개 심볼을 다시 내보낸다([외부 연결 설계 2절](Connectors.md#2-패키지-구조)).

## 3. 버전 조회

엔진 버전의 정본은 `pyproject.toml`의 `version` 하나다. 코드에 버전 문자열을 따로 적으면 두 곳이 어긋날 수 있으므로, 코드는 설치된 배포판 메타데이터에서 버전을 읽는다.

- `DISTRIBUTION_NAME`은 배포판 이름 `"roboframework"`이다.
- [get_version](../../../src/roboframework/__init__.py#get_version)`() -> str`은 `importlib.metadata.version(DISTRIBUTION_NAME)`로 설치된 배포판의 버전 문자열을 돌려준다. 결과는 `pyproject.toml`의 `version`과 같다.
- 배포판이 설치되지 않았으면(메타데이터가 없으면) `importlib.metadata.PackageNotFoundError`를 그대로 낸다. 버전을 지어내 돌려주면 설치가 잘못된 것을 감추기 때문이다.
- 임포트할 때 버전을 읽지 않는다. 그래서 설치하지 않은 소스 트리에서도 패키지 임포트는 실패하지 않는다.

## 4. 테스트

- 단위 테스트는 `tests/unit/roboframework/` 아래에 두고, 그 안은 `src/roboframework/`의 구조를 따른다. 파일 이름은 `test_<모듈>.py`이고, 패키지 루트 모듈 `__init__.py`의 테스트는 `test_package.py`다.
- 실행 명령은 저장소 루트에서 `uv run pytest`다. `pyproject.toml`의 pytest 설정이 `testpaths = ["tests"]`로 테스트 폴더만 찾고, `--import-mode=importlib`로 테스트 폴더에 `__init__.py`를 두지 않아도 같은 이름의 테스트 파일이 부딪치지 않게 한다.
- 테스트는 외부 API와 네트워크를 부르지 않는다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_package](../../../tests/unit/roboframework/test_package.py) | [3. 버전 조회](#3-버전-조회): 설치된 버전이 `pyproject.toml`의 `version`과 같음(정상), 메타데이터가 없으면 `PackageNotFoundError`(실패) |
