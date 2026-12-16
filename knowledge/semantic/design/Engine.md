# 엔진 설계

이 문서는 엔진 Python 패키지 `roboframework`의 상세 설계다. 패키지 구조, 공개 심볼과 그 동작, 테스트 위치와 실행 명령을 정한다. 엔진이 시스템에서 맡는 자리와 기술 스택은 [시스템 구조](../Architecture.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 프로젝트 구성

엔진은 uv 프로젝트다. 설정 파일은 모두 저장소 루트에 둔다.

| 파일 | 내용 |
| --- | --- |
| `pyproject.toml` | 배포판 이름 `roboframework`, 버전, `requires-python = ">=3.12"`, 빌드 백엔드 `uv_build`, 개발 의존성 그룹 `dev`(pytest), pytest 설정 |
| `uv.lock` | uv가 만든 잠금 파일. 손으로 고치지 않는다. |
| `.python-version` | 개발에 쓰는 Python 버전 `3.12`. 지원하는 가장 낮은 버전으로 개발해 그 위 버전 전용 문법이 섞이지 않게 한다. |

- 패키지는 src 배치다. `uv_build`가 `src/roboframework/`를 패키지로 묶고, `uv sync`(또는 `uv run`)가 가상 환경 `.venv/`에 편집 가능 모드로 설치한다. 그래서 테스트는 저장소의 소스를 그대로 임포트한다.
- 실행 의존성은 아직 없다. PyTorch는 모델 작업(M2)에서 더한다.
- pytest는 `[dependency-groups]`의 `dev` 그룹에 둔다. uv는 `dev` 그룹을 기본으로 설치하므로 `uv run pytest`가 따로 설정 없이 돈다.

## 2. 패키지 구조

```text
src/roboframework/
├── __init__.py        # 패키지 루트. 버전 조회
├── market.py          # 공통 시장 타입
├── llm/               # LLM 연결
├── broker/            # 증권사 연결
├── marketdata/        # 시장 데이터 연결
├── models/            # 투자 모델 명세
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
