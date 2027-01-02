# 엔진 설계

이 문서는 엔진 Python 패키지 `roboframework`의 상세 설계다. 패키지 구조, 공개 심볼과 그 동작, 테스트 위치와 실행 명령을 정한다. 엔진이 시스템에서 맡는 자리와 기술 스택은 [시스템 구조](../Architecture.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 프로젝트 구성

엔진은 uv 프로젝트다. 설정 파일은 모두 저장소 루트에 둔다.

| 파일 | 내용 |
| --- | --- |
| `pyproject.toml` | 배포판 이름 `roboframework`, 버전, `requires-python = ">=3.12"`, 실행 의존성(`dependencies`), 선택 설치 묶음(`optional-dependencies`), 빌드 백엔드 `uv_build`, 개발 의존성 그룹 `dev`, pytest 설정, uv 설정(함께 고를 수 없는 묶음, PyTorch CPU 전용판을 받는 곳, Rust 확장 모듈을 받는 경로 `rust`) |
| `rust/` | Rust 확장 모듈의 따로 된 배포판 `roboframework-native`. 구조와 빌드는 [Rust 확장 모듈 설계](Native.md)에 있다. |
| `uv.lock` | uv가 만든 잠금 파일. 손으로 고치지 않는다. |
| `.python-version` | 개발에 쓰는 Python 버전 `3.12`. 지원하는 가장 낮은 버전으로 개발해 그 위 버전 전용 문법이 섞이지 않게 한다. |

- 패키지는 src 배치다. `uv_build`가 `src/roboframework/`를 패키지로 묶고, `uv sync`(또는 `uv run`)가 가상 환경 `.venv/`에 편집 가능 모드로 설치한다. 그래서 테스트는 저장소의 소스를 그대로 임포트한다.
- 의존성은 `pyproject.toml`에 하한 버전(`>=`)으로 적고, 실제로 쓰는 버전은 `uv.lock`이 고정한다. 의존성을 더하거나 빼면 `uv add`·`uv remove`(또는 `pyproject.toml`을 고친 뒤 `uv lock`)로 잠금 파일을 다시 만들고, 아래 표도 고친다.
- 실행 의존성은 엔진을 설치하면 함께 설치되고, 선택 설치 묶음은 고른 환경에만 설치된다(`uv sync --extra <묶음>`). `dev` 그룹은 개발과 테스트에서만 쓴다. uv는 `dev` 그룹을 기본으로 설치하므로 `uv sync`와 `uv run pytest`가 따로 설정 없이 돈다.

| 의존성 | 구분 | 하한 | 쓰는 곳 | 이유 |
| --- | --- | --- | --- | --- |
| `pyarrow` | 실행(`dependencies`) | 26.0 | `roboframework.storage`만 | 시세를 사용자 데이터 폴더의 Parquet 파일로 쓰고 읽는다(시세 저장 결정 R12). 가격을 Parquet decimal로, 시각을 UTC로 저장하는 데 쓴다. |
| `numpy` | 실행(`dependencies`) | 2.5.5 | `roboframework.storage`의 일봉 읽기, `roboframework.backtest`, `roboframework.models`, `roboframework.experiments` | 일봉을 열로 읽어 검사한다. 주문 미리 보기도 이 길로 가격을 읽으므로 수집·매매·봇 이미지에도 있어야 한다. |
| `cryptography` | 실행(`dependencies`) | 51.0 | `roboframework.secrets`만 | 키 값을 AES-256-GCM으로 암호화한다([키 보관 설계 3.3절](EngineSecrets.md#33-저장-파일)). 표준 라이브러리에는 인증 암호화가 없다. |
| `fastapi` | 선택(`api` 묶음), 개발(`dev` 그룹) | 0.168 | `roboframework.api`만 | 데스크톱 화면이 부르는 로컬 HTTP API(R67, [엔진 API 설계](EngineApi.md)). 매매 컨테이너에는 설치하지 않으려고 선택 묶음으로 둔다. |
| `uvicorn` | 선택(`api` 묶음), 개발(`dev` 그룹) | 0.58 | `roboframework.api`만 | 엔진 API를 띄우는 ASGI 서버(R67) |
| `starlette` | 선택(`api` 묶음) | 1.11.2 | `roboframework.api`만 | FastAPI의 바탕이다. 요청과 응답의 타입을 바로 가져오므로 따로 적는다. |
| `httpx` | 개발(`dev` 그룹) | 0.29 | 테스트만 | FastAPI의 `TestClient`가 쓴다. |
| `xgboost` | 선택(`trees` 묶음), 개발(`dev` 그룹) | 3.4.1 | `roboframework.models`의 부스팅 트리 구조만 | 부스팅 트리를 학습하고 예측한다(E346, [투자 모델 설계 12.6절](Models.md#126-라이브러리)). |
| `torch` | 선택(`cnn`, `cnn-cpu` 묶음), 개발(`dev` 그룹, macOS만) | 2.15.0 | `roboframework.models`의 CNN 구조만 | CNN을 학습하고 예측한다(E340, [투자 모델 설계 12.6절](Models.md#126-라이브러리)). |
| `safetensors` | 선택(`cnn`, `cnn-cpu` 묶음), 개발(`dev` 그룹) | 0.8.0 | `roboframework.models`의 CNN 구조만 | CNN의 가중치를 코드를 실행하지 않는 형식으로 저장한다. `torch`에 딸려 오지 않는다. |
| `empyrical-reloaded` | 개발(`dev` 그룹) | 0.7.3 | 테스트만 | 백테스트 지표 가운데 표준 지표(Sharpe, 최대 하락률 등)를 테스트에서 검산한다(백테스트 지표 결정 S14). 지표는 `roboframework.backtest`가 직접 구현하고 엔진 코드는 이 라이브러리를 가져오지 않는다. |
| `pytest` | 개발(`dev` 그룹) | 8.3 | 테스트만 | 테스트 실행([4. 테스트](#4-테스트)) |
| `pytest-xdist` | 개발(`dev` 그룹) | 3.8 | 테스트만 | 테스트를 여러 프로세스에 나눠 돌림. 시험은 서로의 차례나 상태에 기대지 않아야 한다 |
| `roboframework-native` | 선택(`native` 묶음), 개발(`dev` 그룹) | 없음(경로 `rust`) | `roboframework._native`만 | 시간을 가장 많이 쓰는 계산을 Rust로 한다(E601, E605, S36). 없으면 같은 결과를 내는 Python 구현으로 돈다. 빌드에 Rust가 필요하다([Rust 확장 모듈 설계 3절](Native.md#3-빌드)). |

- `cryptography`는 `roboframework.secrets` 안에서만 가져온다.
- `fastapi`, `starlette`, `uvicorn`은 `roboframework.api` 안에서만 가져온다. 켜려면 `uv run --extra api python -m roboframework.api`다.
- `pyarrow`는 저장소 모듈 `roboframework.storage` 안에서만 가져온다. 다른 모듈은 저장소의 공개 인터페이스로 시세를 읽고 쓰며 `pyarrow`를 직접 가져오지 않는다. 그래서 저장 형식을 바꿔도 저장소 밖은 고치지 않는다.
- 외부 연결 모듈(`roboframework.market`, `roboframework.llm`, `roboframework.broker`, `roboframework.marketdata`)이 표준 라이브러리만 쓴다는 원칙([외부 연결 설계 1절](Connectors.md#1-원칙))은 그대로다. 실행 의존성이 생겨도 이 모듈들은 `pyarrow`, `xgboost`, `torch`를 가져오지 않는다.
- `empyrical-reloaded`는 `pandas`, `numpy`, `scipy` 등을 함께 설치하지만 `dev` 그룹을 거친 것이라 기본 실행 환경에는 들어가지 않는다. `scipy`는 `trees` 묶음을 고르면 `xgboost`와 함께 설치된다. `numpy`는 우리 코드가 바로 쓰므로 실행 의존성에 따로 적는다. 엔진 코드(`src/roboframework/`)는 `dev` 그룹에만 있는 패키지를 가져오지 않는다.
- 다른 모델 학습 의존성은 그것을 쓰는 작업에서 더한다.
- `roboframework-native`는 `dev` 그룹에 있어 개발 환경의 `uv sync`가 Rust로 빌드한다. `--no-dev`로 설치하는 컨테이너는 `--extra native`를 더한다. Rust가 없는 곳에서는 `uv sync --no-install-package roboframework-native`로 빼고 설치한다([Rust 확장 모듈 설계 3.4절](Native.md#34-rust-도구가-없을-때)).

### 1.1 XGBoost

- 기본 의존성이 아니라 `trees` 묶음에 둔다. 주문처럼 학습과 관계없는 컨테이너에 큰 파일을 들이지 않기 위해서다. 부스팅 트리를 학습하거나 저장한 모델을 읽는 환경은 `uv sync --extra trees`로 설치한다. `dev` 그룹에도 같은 하한으로 적어, 개발 환경은 `uv sync`만으로 테스트가 돈다. 하한을 바꾸면 두 곳을 함께 고친다.
- 그래서 `xgboost`는 없을 수 있다. 쓰는 코드는 모듈 맨 위가 아니라 학습하거나 읽는 함수 안에서 가져온다.
- **macOS에는 OpenMP 라이브러리 `libomp`가 있어야 한다.** 설치 파일에 들어 있지 않으며 `brew install libomp`로 설치한다. 없으면 느려지는 것이 아니라 `import xgboost`가 `XGBoostError`로 실패한다. 메시지는 `XGBoost Library (libxgboost.dylib) could not be loaded.`로 시작하고 `Library not loaded: @rpath/libomp.dylib`와 위 설치 명령을 담는다. `ImportError`가 아니므로 "설치하지 않음"과 따로 다룬다. 3.4.1의 arm64용 파일에서 확인했고, [공식 설치 문서](https://xgboost.readthedocs.io/en/stable/install.html)의 "없으면 코어 하나만 쓴다"는 설명과 다르다.
- **Linux**는 x86_64와 arm64용 설치 파일이 잠금 파일에 있고, 둘 다 glibc 2.28 이상이어야 한다(`manylinux_2_28`). musl을 쓰는 Alpine용은 없다.
- Linux에서는 GPU 여러 대의 통신에 쓰는 `nvidia-nccl-cu13`이 함께 설치된다. 학습과 추론을 Mac과 NVIDIA GPU에서 모두 되게 하므로(E350, S26) NVIDIA GPU를 쓰는 Linux에는 지금의 `xgboost`가 필요하다. CPU만 쓰는 컨테이너에서만 GPU 기능이 없는 작은 `xgboost-cpu`를 검토한다(I44).

| 설치 파일(압축된 크기) | macOS arm64 | Linux x86_64 | Linux arm64 |
| --- | --- | --- | --- |
| `xgboost` 3.4.1 | 2.4MB | 57.6MB | 57.2MB |
| `nvidia-nccl-cu13` 2.32.7 | 없음 | 206.6MB | 206.4MB |

`nvidia-nccl-cu13`은 PyTorch의 CUDA판도 쓰며 그쪽이 2.30.7을 요구한다. 그래서 잠금 파일의 버전은 2.30.7(216.0MB)이고, 표의 2.32.7은 `xgboost`만 있을 때의 값이다.

### 1.2 PyTorch

기본 의존성이 아니라 선택 설치 묶음에 둔다. 이유와 쓰는 방법은 [XGBoost](#11-xgboost)와 같다. 묶음은 둘이고 파이썬 코드는 같다. 어느 묶음인지는 설치할 때 사람이 고르고, 돌 때 쓸 장치는 [장치 선택기](Models.md#128-장치-선택)가 고른다(S26).

| 환경 | 설치 명령 | 설치되는 `torch` | 내려받는 크기(`torch`와 딸린 것) |
| --- | --- | --- | --- |
| macOS arm64(14 이상) | `uv sync` | 기본판. Mac GPU(`mps`)를 쓴다. | 약 0.15GB(`torch` 138.6MB), 설치하면 `torch`만 약 600MB |
| NVIDIA GPU가 있는 Linux | `uv sync --extra cnn` | CUDA 13이 든 기본판 | x86_64 약 3.0GB, arm64 약 3.2GB |
| GPU가 없는 Linux | `uv sync --extra cnn-cpu` | CPU 전용판(`2.15.0+cpu`) | x86_64 약 0.22GB, arm64 약 0.18GB |

- 컨테이너는 위 명령에 `--no-dev`를 더한다. 부스팅도 쓰면 `--extra trees`를 더한다.
- 두 묶음은 함께 고를 수 없다(`[tool.uv]`의 `conflicts`). 함께 고르면 설치하기 전에 오류가 난다. macOS에서는 두 묶음이 같은 파일을 설치한다.
- CPU 전용판은 PyPI에 없어 PyTorch의 저장소 `https://download.pytorch.org/whl/cpu`에서 받는다. `explicit = true`라 다른 패키지는 이곳에서 찾지 않는다.
- 두 판의 버전은 같게 잠근다. 두 저장소에 새 버전이 올라오는 때가 달라, 그냥 잠그면 어긋난다. 올릴 때는 `uv lock -P torch==<버전>`으로 함께 올린다.
- **Linux의 `uv sync`는 PyTorch를 설치하지 않는다.** 어느 판이 맞는지 모르는 채 3GB를 받지 않게 하기 위해서다. CI처럼 GPU가 없는 Linux에서 CNN을 테스트하려면 `--extra cnn-cpu`를 준다. NVIDIA GPU가 있는 Linux에서는 테스트를 `uv run --extra cnn pytest`로 돌린다.
- CUDA판에는 CUDA 13을 지원하는 NVIDIA 드라이버가 필요하다. Linux의 세 설치는 잠금 파일로 모의 실행만 했고 NVIDIA 기계에서 돌려 보지 않았다(I45).
- Mac GPU는 배정밀도(`float64`)를 지원하지 않는다. 만들면 `TypeError`가 난다.

### 1.3 XGBoost와 PyTorch를 한 프로세스에서 쓰지 않는다

macOS에서 둘을 한 프로세스에서 쓰면 **프로그램이 죽는다.** PyTorch는 제 폴더의 `libomp.dylib`를, XGBoost는 Homebrew의 것을 올려 OpenMP가 둘이 되기 때문이다. 2026-12-17에 이 Mac(macOS 26, Python 3.12, `xgboost` 3.4.1, `torch` 2.15.0)에서 확인했다. 파이썬 예외가 아니라서 `try`로 잡을 수 없다.

| 한 프로세스에서 한 일 | 결과 |
| --- | --- |
| 둘을 가져오기만 함. 버전과 `mps`를 쓸 수 있는지 물음 | 된다 |
| PyTorch를 가져온 뒤 XGBoost로 자료를 만들거나(`DMatrix`) 학습 | 죽는다(`OMP: Error #15`, 종료 코드 134) |
| XGBoost로 학습한 뒤 PyTorch를 가져옴 | 죽는다(같음) |
| XGBoost, PyTorch 순서로 가져온 뒤 PyTorch를 CPU 스레드 여러 개로 계산 | 죽는다(종료 코드 139). PyTorch를 먼저 가져오면 된다. |
| 둘을 가져온 뒤 PyTorch만 스레드 하나로 계산 | 된다 |

- 학습하는 순서, 스레드 수(1, 4), PyTorch의 장치(`cpu`, `mps`)를 바꾼 16가지 조합이 모두 죽었다. 스레드를 하나로 하는 것으로는 피할 수 없다.
- 그래서 프로세스를 나눈다. macOS에서는 XGBoost로 행렬을 만들거나 학습·예측하는 모델 시험에 `xgboost_process`를 붙인다. [모델 시험의 pytest 설정](../../../tests/unit/roboframework/models/conftest.py)은 표시한 시험의 전체 ID 하나를 새 파이썬으로 실행한다. 준비물과 매개변수는 자식 pytest가 다시 준비하고, 통과·건너뜀·실패와 프로세스 중단을 부모에 전한다. 여러 pytest 작업자로 나눠 돌릴 때도 각 XGBoost 시험은 PyTorch가 올라온 작업자 밖에서 돈다. Linux에서는 같은 시험을 기존 프로세스에서 돌린다.
- 오류 메시지가 알려 주는 `KMP_DUPLICATE_LIB_OK=TRUE`는 쓰지 않는다. 메시지 스스로 죽거나 조용히 틀린 결과가 나올 수 있다고 적는다.
- 프로세스를 시작하기 전에 `DYLD_LIBRARY_PATH=/opt/homebrew/opt/libomp/lib`를 주면 OpenMP가 하나만 올라와 둘 다 학습됐다. 설정을 빠뜨리면 다시 죽고 PyTorch가 시험한 것과 다른 OpenMP를 쓰게 되므로 기본으로 삼지 않는다.
- Linux에서는 확인하지 않았다. 같은 규칙을 지킨다.

### 1.4 가져오는 패키지와 설치 묶음

개발 환경에는 모든 패키지가 깔려 있어, 의존성에 적지 않은 패키지를 가져와도 단위 시험은 지나고 새로 만든 이미지에서만 `ModuleNotFoundError`가 난다(I100). [test_package](../../../tests/unit/roboframework/test_package.py)가 이것을 막는다.

- 소스가 가져오는 바깥 패키지는 함수 안의 것과 타입 검사용까지 모두 기본 의존성이나 선택 묶음에 있어야 한다. 다른 패키지에 딸려 오는 것에 기대지 않는다.
- 기본 이미지(수집, 매매, 봇)가 쓰는 폴더(`storage`, `collector`, `trading`, `services`, `risk`, `broker`, `notify`, `feedback`, `marketdata`, `secrets`)는 선택 묶음의 패키지를 가져오지 않는다. 예외는 시험의 목록에 까닭과 함께 적는다. 지금은 GPU 확인(`services/gpu_check.py`)뿐이다.
- 어느 묶음에도 없는 것은 밖의 예측 모델을 부르는 실험(`models/index_foundation.py`, `models/index_finetune.py`)뿐이고 같은 시험의 목록에 있다. 그 모델의 환경에서만 돌며, 없으면 무엇을 깔라고 말하고 끝난다.
- 시험은 기본 의존성(잠금 파일의 것) 밖의 패키지를 없는 것으로 만든 프로세스에서 위 폴더의 모듈을 모두 가져오고 일봉을 읽어 본다.
- 이름을 변수로 만들어 가져오는 것은 훑기로 찾지 못한다.

## 2. 패키지 구조

```text
src/roboframework/
├── __init__.py        # 패키지 루트. 버전 조회
├── _native.py         # Rust 확장 모듈을 가져오는 곳. 없으면 대체 구현
├── _native_fallback.py  # Rust 확장 모듈과 같은 결과를 내는 Python 구현
├── market.py          # 공통 시장 타입
├── llm/               # LLM 연결
├── broker/            # 증권사 연결
├── marketdata/        # 시장 데이터 연결
├── features/          # 종목군, 통계량, 예측 대상
├── models/            # 투자 모델 명세, 기본 제공 모델, 실험 파일
├── allocation/        # 자금 배분
├── risk/              # 위험 관리(주문 직전의 한도와 긴급 정지)
├── secrets/           # 키 암호화 보관과 키를 읽는 한 곳
├── notify/            # 텔레그램 봇(알림, 확인 요청, 명령 받기)
├── accounts/          # 회원 계정(Supabase 로그인과 세션)
├── trading/           # 주문 구성 요소(맞춰 보기, 자금 배분 → 위험 관리 → 주문, 주문 기록)
├── api/               # 데스크톱 화면이 부르는 로컬 HTTP API
├── backtest/          # 백테스트 성과 지표, 일 단위 실행기, 검증 구간과 홀드아웃 잠금
├── storage/           # 1분봉·일봉·증권그룹·지수 종가 저장소와 수집 기록
├── collector/         # 시세 수집기
├── experiments/       # 모델 실험의 실행과 시도 기록
└── services/          # 컨테이너 서비스 실행기
```

- 패키지 루트 모듈은 [roboframework](../../../src/roboframework/__init__.py)이다. 버전 조회만 하고 하위 모듈을 가져오지 않는다([3. 버전 조회](#3-버전-조회)).
- 구성 요소는 `src/roboframework/` 아래에 모듈이나 하위 패키지로 하나씩 둔다. 각 모듈의 구조, 공개 심볼과 동작은 그 모듈의 설계 문서가 정하고, 이 문서는 모듈 목록과 설계 문서로 가는 링크만 둔다. 모듈을 더하는 작업은 이 표에도 한 줄을 더한다.

| 모듈 | 담는 것 | 설계 문서 |
| --- | --- | --- |
| `roboframework._native`, `roboframework._native_fallback` | Rust 확장 모듈 `roboframework_native`를 가져오는 비공개 모듈과 같은 결과를 내는 Python 구현. 엔진 안에서만 쓴다. | [Rust 확장 모듈 설계](Native.md) |
| `roboframework.market` | LLM·증권사·시장 데이터 연결과 투자 모델 명세가 함께 쓰는 시장, 종목, 봉 타입. 세 연결 패키지를 가져오지 않는다. | [외부 연결 설계 3절](Connectors.md#3-공통-시장-타입) |
| `roboframework.llm` | LLM 공급자의 추상 클래스 `LLMClient`와 메시지·사용량 타입. 주문 경로와 이어지지 않도록 `roboframework.broker`를 가져오지 않는다. | [외부 연결 설계 4절](Connectors.md#4-llm-연결) |
| `roboframework.broker` | 증권사 계좌의 추상 클래스 `BrokerClient`와 주문·잔고 타입, 실전 계좌 보호 | [외부 연결 설계 5절](Connectors.md#5-증권사-연결) |
| `roboframework.marketdata` | 시장 데이터 공급원의 추상 클래스 `MarketDataSource`(종목 정보, 일봉, 분봉)와 한국투자증권 구현, 공공데이터포털의 원주가 일봉 | [외부 연결 설계 6절](Connectors.md#6-시장-데이터-연결) |
| `roboframework.features` | 일봉에서 계산하는 종목군, 통계량, 예측 대상. 미래 자료를 쓰는 예측 대상은 `roboframework.features.future`에만 둔다. 저장소와 백테스트를 가져오지 않는다. | [통계량 설계](Features.md) |
| `roboframework.models` | 갈아 끼우는 투자 모델의 입출력 명세: 예측 모델 `PredictionModel`, 매매 정책 `TradingPolicy`, 모델 설명서와 그 JSON 파일 쓰기·읽기. 기본 제공 모델과 그 학습, 실험 파일과 모델 구조의 등록도 둔다. `roboframework.broker`와 `roboframework.llm`을 가져오지 않는다. | [투자 모델 설계](Models.md) |
| `roboframework.allocation` | 목표 비중을 정수 주식 수와 매매 수량으로 바꾸는 자금 배분과 비용 모델. `roboframework.broker`와 `roboframework.llm`을 가져오지 않는다. | [자금 배분 설계](Allocation.md) |
| `roboframework.risk` | 주문 직전에 주문을 막는 위험 관리: 사용자 설정 파일의 한도, 계좌 상태와 제안 주문의 판정, 긴급 정지 파일과 명령줄(`python -m roboframework.risk`). `roboframework.models`와 `roboframework.llm`을 가져오지 않는다. | [위험 관리 설계](EngineRisk.md) |
| `roboframework.secrets` | 증권사·데이터·LLM·텔레그램 키를 사용자 컴퓨터에 암호화해 두는 저장소, 키를 읽는 한 곳 `get_secret`(없으면 환경 변수), 명령줄(`python -m roboframework.secrets`). `cryptography`는 이 모듈만 가져온다. | [키 보관 설계](EngineSecrets.md) |
| `roboframework.notify` | 텔레그램 봇 하나로 알림과 확인 요청을 보내고 사용자의 명령과 버튼 응답을 정해진 모양으로 받는 `TelegramBot`. 주문, 한도, 실전 사용을 직접 바꾸지 않으며 `roboframework.broker`, `roboframework.risk`, `roboframework.trading`을 가져오지 않는다. | [외부 연결 설계 8절](Connectors.md#8-텔레그램-봇) |
| `roboframework.accounts` | Supabase Auth로 가입, 로그인, 세션 갱신, 로그아웃, 현재 사용자 확인을 하는 `SupabaseAuth`. 공개 키만 쓰고 비밀 키·서비스 역할 키는 받지 않으며, 세션은 주인만 읽는 파일에 둔다. | [외부 연결 설계 9절](Connectors.md#9-회원-계정) |
| `roboframework.trading` | 주문 구성 요소: 다시 켜질 때 증권사 계좌와 기록을 맞춰 본 뒤 목표 비중 → 자금 배분 → 위험 관리 → 주문 순서로 하루 한 회 주문을 내고 모두 기록한다. 계좌 폴더 하나의 경로와 명령줄(`python -m roboframework.trading`), 주문 기록을 Supabase 투자 이력 표에 올리는 명령(`sync`, 로그인은 `roboframework.accounts`)도 둔다. `roboframework.llm`을 가져오지 않는다. | [주문 구성 요소 설계](EngineTrading.md) |
| `roboframework.api` | 데스크톱 화면이 엔진 상태를 읽고 긴급 정지를 거는 로컬 HTTP API와 명령줄(`python -m roboframework.api`). 계좌 상태는 파일만 읽고 증권사·Supabase를 부르지 않는다. 로그인 경로만 `roboframework.accounts`로 Supabase Auth를 부른다. `roboframework.broker.kis`, `roboframework.llm`을 가져오지 않는다. | [엔진 API 설계](EngineApi.md) |
| `roboframework.backtest` | 백테스트의 성과 지표, 일 단위 실행기, 검증 구간 나누기와 홀드아웃 잠금. 지표 계산은 날짜별 값만 받고, 실행기는 시세를 추상 클래스 `DailyMarketData`로만 받는다. `roboframework.broker`와 `roboframework.llm`을 가져오지 않는다. | [백테스트 설계](Backtest.md) |
| `roboframework.storage` | 국내 1분봉과 일봉(원주가, 수정주가)의 Parquet 저장소, 증권그룹, 지수 종가와 CD 금리의 저장소, 수집 기록. `pyarrow`는 이 모듈만 가져온다. | [시세 저장과 수집 설계](Data.md) |
| `roboframework.collector` | 시장 데이터 공급원에서 국내 1분봉과 일봉, 증권그룹, 지수 종가, CD 금리를 받아 저장소에 쌓는 수집기와 실패 처리 | [시세 저장과 수집 설계](Data.md) |
| `roboframework.experiments` | 모델 실험 하나를 새 프로세스에서 돌리고 시도를 모두 남기는 실행기와 명령줄(`python -m roboframework.experiments`). 다른 모듈은 파일의 머리에서 이 모듈을 가져오지 않는다. 기록을 읽거나 같은 셈을 써야 하는 `agents`, `services`, `trading.bundle_sources`(`bundle` 명령만), `api`의 자식 프로세스(`models_worker`)가 함수 안에서만 가져오고, 돌리는 일은 명령줄로 부른다. 그래서 매매 회차와 엔진 API의 프로세스에는 올라오지 않는다. | [실험 실행기 설계](Experiments.md) |
| `roboframework.services` | 학습·추론 컨테이너 안에서 서비스 하나를 돌리고 heartbeat로 살아 있음을 알리는 실행기와 명령줄(`python -m roboframework.services`) | [컨테이너 배치 설계 5·6절](Deploy.md#5-서비스-실행기) |

- `llm`, `broker`, `marketdata`의 패키지 루트는 추상 모듈의 공개 심볼을 다시 내보낸다([외부 연결 설계 2절](Connectors.md#2-패키지-구조)).
- 텔레그램 승인 요청에 자유 글로 준 피드백으로 그날 주문을 줄이는 변경안을 만들어 다시 승인받는 흐름은 [텔레그램 피드백 설계](EngineFeedback.md)에 있다. 그 순수 함수(변경의 검사, 가리기, 시스템 글, 메시지)는 `roboframework.feedback`이고, `roboframework.llm`의 메시지 타입만 가져오며 `broker`·`risk`·`trading`을 가져오지 않는다([피드백 설계 12절](EngineFeedback.md#12-피드백-패키지)).
- 실제 돈으로 매매하는 계좌를 켜고 멈추고 되돌리는 절차는 [실전 투자를 켜는 절차 설계](EngineLive.md)에 있다(설계만, 실전 주문은 코드로 막혀 있다).
- M5의 에이전트 넷(전략 수집, 통계량 툴 변환, 예측 모델 개발, 강화학습 트레이딩)이 함께 쓰는 틀과 전략 수집 에이전트는 [에이전트 설계](EngineAgents.md)에 있다(설계만, 새 패키지 `roboframework.agents`). 에이전트는 `broker`·`risk`·`trading`을 가져오지 않는다.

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
| [test_package](../../../tests/unit/roboframework/test_package.py) | [3. 버전 조회](#3-버전-조회): 설치된 버전이 `pyproject.toml`의 `version`과 같음(정상), 메타데이터가 없으면 `PackageNotFoundError`(실패). [1.4](#14-가져오는-패키지와-설치-묶음): 가져오는 패키지가 모두 묶음에 있음, `numpy` 따위를 빼거나 선택 묶음에만 두면 짐, 가져오기를 찾는 법, 기본 의존성만 있는 것처럼 해도 기본 이미지의 모듈이 가져와지고 일봉이 읽힘 |
