# Rust 확장 모듈 설계

이 문서는 엔진의 느린 계산을 옮기는 Rust 확장 모듈의 상세 설계다. 크레이트 구조, 빌드 방법, Rust가 없을 때의 동작, 옮긴 함수의 입출력과 테스트를 정한다. 엔진 패키지 전체는 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- Rust로 옮기는 것은 재어 보고 시간을 가장 많이 쓰는 계산뿐이다(E601, E605, S36). 어떤 계산을 하는지와 그 결과는 지금처럼 각 모듈의 설계 문서가 정하고, 이 문서는 그 계산을 Rust에서 어떻게 하는지만 정한다.
- Python 쪽 공개 인터페이스는 바꾸지 않는다. 확장 모듈은 엔진 안에서만 쓰는 비공개 모듈 `roboframework._native`를 거쳐서만 가져온다.
- 옮긴 함수마다 같은 결과를 내는 Python 구현을 둔다. Rust 모듈이 없어도 엔진이 돌고, 두 구현이 같은 결과를 내는지 테스트로 늘 견준다.
- 결과는 한 자리까지 같아야 한다. 부동소수 값을 더하거나 곱하는 순서를 바꾸지 않는 계산만 옮기거나, 바꾸면 그 사실과 차이의 크기를 이 문서에 적는다.

## 2. 크레이트 구조

```text
rust/
├── Cargo.toml        # 크레이트 roboframework-native. 라이브러리 이름 roboframework_native, cdylib
├── Cargo.lock        # cargo가 만든 잠금 파일. 손으로 고치지 않는다.
├── pyproject.toml    # 배포판 roboframework-native. 빌드 백엔드는 native_build(maturin을 감쌈)
├── native_build.py   # maturin 빌드 백엔드를 감싸 cargo를 찾는 빌드 백엔드
├── .gitignore        # 빌드 산출물 target/
└── src/
    └── lib.rs        # PyO3 모듈 roboframework_native와 QuoteColumns
```

- 크레이트는 하나다. Rust 2024 판이고 `rust-version`은 PyO3가 요구하는 1.85다. 이 컴퓨터의 rustc는 1.100.1이다.
- 의존성은 PyO3 하나다. 기능 `abi3-py312`를 켜 Python 3.12 이상의 모든 버전에서 같은 확장 파일을 쓴다. Python을 3.13으로 올려도 다시 빌드하지 않아도 된다.
- 기능 `extension-module`을 켠다. 확장 모듈이 libpython에 링크하지 않고 그것을 올린 Python의 것을 쓰게 한다.

## 3. 빌드

### 3.1 따로 된 배포판

확장 모듈은 엔진 배포판 `roboframework`가 아니라 따로 된 배포판 `roboframework-native`(`rust/`)로 만든다. 엔진의 빌드 백엔드 `uv_build`는 그대로 둔다.

| 선택지 | 결과 | 고르지 않은 까닭 |
| --- | --- | --- |
| 엔진의 빌드 백엔드를 maturin으로 바꿈(Rust와 Python을 한 배포판에) | Rust가 없는 곳에서는 엔진 자체를 설치하지 못한다. 엔진 코드만 고쳐도 uv가 Rust까지 다시 빌드할 수 있다. | 대체 구현으로 돌아갈 수 없다. |
| **따로 된 배포판(고름)** | 엔진은 지금처럼 `uv_build`로 설치된다. 확장 모듈만 Rust로 빌드하고, 빼고 설치하면 대체 구현을 쓴다. | |

- 확장 모듈은 최상위 모듈 `roboframework_native`로 설치된다. 엔진은 편집 가능 모드로 `src/roboframework/`에서 가져오므로, 다른 배포판이 `roboframework` 패키지 안에 파일을 넣으면 보이지 않기 때문이다. 엔진 코드는 이 이름을 [roboframework._native](../../../src/roboframework/_native.py)에서만 가져온다.
- 엔진의 `pyproject.toml`은 `roboframework-native`를 `dev` 그룹과 선택 설치 묶음 `native`에 넣고, `[tool.uv.sources]`에서 경로 `rust`로 받게 한다. 개발 환경은 `uv sync`만으로, `--no-dev`로 설치하는 컨테이너는 `--extra native`를 더해 설치한다.

### 3.2 uv가 빌드하는 방법

- `uv sync`(그리고 그 앞에 sync를 하는 `uv run`)가 `rust/`를 빌드해 확장 파일을 가상 환경에 설치한다. 편집 가능 모드가 아니다. 빌드 백엔드는 `rust/pyproject.toml`의 `native_build`이고 maturin(1.16 이상, 2 미만)을 빌드 의존성으로 받는다.
- uv는 빌드한 결과를 캐시에 두고, `rust/pyproject.toml`의 `[tool.uv] cache-keys`에 적은 파일(`pyproject.toml`, `Cargo.toml`, `Cargo.lock`, `native_build.py`, `src/**/*.rs`)이 바뀌었을 때만 다시 빌드한다. Rust 코드를 고치면 다음 `uv run pytest`가 다시 빌드한다. 빌드 산출물은 `rust/target/`에 쌓이며 git에 넣지 않는다.
- [native_build](../../../rust/native_build.py)는 maturin의 빌드 백엔드를 그대로 내보내되 두 가지를 먼저 한다.
  1. `PATH`에 `cargo`가 없고 `~/.cargo/bin/cargo`가 있으면 `~/.cargo/bin`을 `PATH` 앞에 더한다. rustup이 설치하는 기본 위치이며, 이 컴퓨터처럼 셸의 `PATH`에 넣지 않았어도 빌드된다.
  2. `MATURIN_NO_INSTALL_RUST=1`을 준다. maturin은 `cargo`가 없으면 Rust를 임시 폴더에 내려받아 설치하는데, 수백 MB를 말없이 받지 않게 막는다.
- `cargo`를 끝내 찾지 못하면 빌드는 [3.4](#34-rust-도구가-없을-때)의 안내를 담은 `RuntimeError`로 실패한다.
- 잠금 파일 `uv.lock`에는 `roboframework-native`가 경로 의존성으로 들어간다. 버전이 `rust/pyproject.toml`에 고정되어 있어 잠글 때는 빌드하지 않는다.

### 3.3 Mac과 Ubuntu

| | macOS arm64 | Ubuntu(x86_64, arm64) |
| --- | --- | --- |
| Rust | rustup(`~/.cargo/bin`), rustc 1.85 이상 | rustup(`~/.cargo/bin`), rustc 1.85 이상. 배포판의 `cargo` 패키지는 버전이 낮을 수 있다. |
| 링커 | Xcode Command Line Tools(`xcode-select --install`) | C 컴파일러와 링커(`build-essential`) |
| 확장 파일 | `roboframework_native.abi3.so` | `roboframework_native.abi3.so` |
| 명령 | `uv sync` | `uv sync`(PyTorch와 부스팅이 필요하면 `--extra cnn --extra trees`처럼 묶음을 더함) |

- 두 곳 모두 같은 소스와 같은 명령으로 빌드한다. 플랫폼에 따라 다른 코드는 없다.
- Ubuntu의 이 컴퓨터(rustc 1.100.1, uv 0.9.6)에서 빌드하고 테스트했다. Mac에서는 아직 빌드해 보지 않았다.
- 컨테이너는 빌드 단계에 Rust와 C 링커를 두고 `--extra native`로 설치한다. 실행 단계에는 Rust가 필요 없다. 확장 파일이 가상 환경 안에 들어 있기 때문이다.

### 3.4 Rust 도구가 없을 때

- 개발 환경의 `uv sync`는 `roboframework-native`를 빌드하려다 실패한다. 메시지는 Rust를 설치하거나, `uv sync --no-install-package roboframework-native`로 빼고 설치하라고 알린다. 말없이 느린 구현을 쓰지 않게 하기 위해서다.
- 빼고 설치했거나 `--no-dev`로 `native` 묶음 없이 설치했으면 엔진은 [대체 구현](#4-확장-모듈과-대체-구현)으로 돈다. 결과는 같고 느리다.
- `uv run`은 실행하기 전에 모든 패키지를 다시 맞추며 패키지를 빼는 옵션이 없다. 그래서 빼고 설치한 환경에서는 `uv run --no-sync pytest`처럼 `--no-sync`(또는 `UV_NO_SYNC=1`)를 준다.
- `rust/native_build.py`가 낸 오류는 Rust가 없는 셸(`PATH`와 `HOME`에 cargo가 없음)에서 `uv build rust`로 확인했다.

## 4. 확장 모듈과 대체 구현

[roboframework._native](../../../src/roboframework/_native.py)는 Rust 확장 모듈을 가져오는 단 하나의 곳이다. 확장 모듈은 [roboframework_native](../../../rust/src/lib.rs#roboframework_native)가 만들며 `QuoteColumns` 하나를 담는다.

- `roboframework_native`를 가져올 수 있으면 그 `QuoteColumns`를 내보내고 `NATIVE`가 참이다.
- 가져올 수 없으면(`ImportError`) [roboframework._native_fallback](../../../src/roboframework/_native_fallback.py)의 같은 이름 구현을 내보내고 `NATIVE`가 거짓이다. 이때 처음 가져올 때 한 번 `RuntimeWarning`으로 Rust 모듈이 없어 Python 구현을 쓴다는 것과 [3.4](#34-rust-도구가-없을-때)의 설치 방법을 알린다.
- 대체 구현은 표준 라이브러리만 쓴다. 두 구현의 공개 동작은 [5절](#5-quotecolumns)이 정하는 그대로 같다. 오류 메시지의 글은 같지 않아도 되고 예외의 종류는 같다.

## 5. QuoteColumns

실험 시간의 약 55%는 날마다 시세 묶음을 다시 만드는 데 쓴다(공유 요약 "실험 시간 재기"). `QuoteHistory`([백테스트 설계 4.3절](Backtest.md#43-pastmarketdata))가 종목마다 `[first, stop)` 구간을 잘라 `Decimal`로 바꾸고, `DailySeries`([통계량 설계 3.1절](Features.md#31-dailyseries))가 그것을 다시 검사하며 `float`로 바꾼다. 거래일마다, 종목마다 같은 값을 다시 바꾸는 일이다.

[QuoteColumns](../../../rust/src/lib.rs#QuoteColumns)(대체 구현 [QuoteColumns](../../../src/roboframework/_native_fallback.py#QuoteColumns))는 모든 종목의 값을 `float` 배열로 한 번 들고 있다가, 구간 하나의 모든 종목 자료를 한 번 불러 잘라 검사해 준다. 결과의 모양은 `DailySeries`가 담는 값과 같아 다시 바꾸지 않아도 된다.

### 5.1 값 넣기

`QuoteColumns(day_count: int)`는 거래일 `day_count`개의 빈 표를 만든다. 거래일은 0부터 번호로 가리키며, 날짜와 주식 수 배율(`Fraction`)은 부르는 쪽이 든다. `day_count`가 0보다 작으면 `ValueError`다.

| 메서드 | 하는 일 |
| --- | --- |
| `add_column() -> int` | 종목 열을 하나 더하고 그 번호를 돌려준다. 0부터 차례로 붙는다. 새 열의 값은 모두 0이고 배율 표시가 없다. |
| `put(column, position, close, volume)` | 그날의 종가와 거래량. 종가가 0이 아니면 거래가 있던 날이다. |
| `put_bars(column, position, open, high, low)` | 그날의 시가, 고가, 저가. 그 열에서 처음 부르면 세 배열을 0으로 만든다. 거의 모든 실험이 쓰지 않아 미리 만들지 않는다. |
| `mark_factor(column, position)` | 그날 주식 수 배율이 1이 아님을 표시한다. 거래가 없던 날에도 행이 생기게 하는 표시다. |

- 열 번호나 날 번호가 범위 밖이면(음수 포함) `IndexError`다. 번호가 `int`가 아니거나 값이 `int`·`float`가 아니면 `TypeError`다.
- 값은 넣을 때 검사하지 않는다. 지금처럼 구간을 꺼낼 때 그 구간의 값만 검사해, 쓰지 않는 날의 값 때문에 멈추지 않게 한다.

### 5.2 window

`window(first: int, stop: int, *, full_bars: bool = False) -> list[tuple[int, tuple[int, ...], tuple[float | None, ...], tuple[float | None, ...], tuple[float | None, ...] | None, tuple[float | None, ...] | None, tuple[float | None, ...] | None]]`

번호가 `first` 이상 `stop` 미만인 날의, 행이 하나라도 있는 열마다 `(열 번호, 행, 종가, 거래량, 시가, 고가, 저가)`를 열 번호 순서로 준다.

- **행**은 종가가 0이 아니거나 배율 표시가 있는 날의 번호다. 이른 날부터다.
- 종가, 거래량, 시가, 고가, 저가는 행마다 하나씩이다. 그날 종가가 0이면 다섯 값 모두 `None`이고, 아니면 넣은 값 그대로다.
- `full_bars`가 거짓이면 시가, 고가, 저가는 `None`이다. 참이면 `put_bars`를 부른 적 없는 열도 0으로 본다.
- 검사는 [DailySeries](Features.md#31-dailyseries)와 같다. `None`이 아닌 값이 유한한 양수가 아니거나(0, 음수, NaN, 무한), `full_bars`일 때 `저가 ≤ 시가, 종가 ≤ 고가`를 어기면 `ValueError`다. 메시지는 값의 이름과 날 번호를 담는다.
- `0 ≤ first ≤ stop ≤ day_count`가 아니면 `ValueError`, `full_bars`가 `bool`이 아니면 `TypeError`다.

### 5.3 지금의 Python 구현과의 관계

같은 시세를 넣으면 `window`의 결과는 `QuoteHistory.series`가 돌려주는 `DailySeries`와 한 자리까지 같다.

| `window`의 값 | 같은 `DailySeries`의 값 |
| --- | --- |
| 열 번호 | 종목(부르는 쪽이 열 번호와 종목을 짝지음) |
| 행 | `days`(`days[i] for i in 행`), `share_factors`(행의 배율, 없으면 1) |
| 종가, 거래량 | `closes`, `volumes` |
| 시가, 고가, 저가 | `opens`, `highs`, `lows` |

- 지금은 `float`를 `Decimal`로 옮겼다가 다시 `float`로 바꾸는데, 이 왕복은 값이 바뀌지 않으므로 `float`를 그대로 넘겨도 같다.
- 지금의 구현이 오류를 내는 입력에서는 `window`도 `ValueError`를 낸다.
- `QuoteHistory`와 `DailySeries`가 이것을 쓰게 바꾸는 일은 이 문서가 아니라 [백테스트 설계 4.3절](Backtest.md#43-pastmarketdata)과 [통계량 설계 3.1절](Features.md#31-dailyseries)이 정한다([7. 다음 단계](#7-다음-단계)).

## 6. 테스트

- 테스트는 `tests/unit/roboframework/native/`에 둔다. 실행 명령은 엔진과 같은 `uv run pytest`다. Rust 코드의 동작은 Python에서 부르는 테스트로 확인하고, `cargo test`는 두지 않는다.
- Rust 모듈이 설치되지 않았으면 Rust 구현을 부르는 테스트만 건너뛴다. 개발 환경의 `uv sync`는 Rust 모듈 없이 끝나지 않으므로([3.4](#34-rust-도구가-없을-때)) 보통은 건너뛰지 않는다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_native](../../../tests/unit/roboframework/native/test_native.py) | [4절](#4-확장-모듈과-대체-구현): Rust 모듈이 있으면 그것을 씀(정상), 없으면 대체 구현을 쓰고 `RuntimeWarning`(실패). [5절](#5-quotecolumns): Rust 구현과 대체 구현이 무작위 시세 여러 벌에서 `QuoteHistory.series`와 한 자리까지 같음(정상), 잘못된 값과 범위·타입에서 같은 종류의 예외(실패) |

## 7. 다음 단계

- `QuoteHistory`가 `_Columns` 대신 `QuoteColumns`에 값을 넣고, `series`가 `window`를 한 번 불러 `DailySeries`를 만들게 한다(backtest).
- `DailySeries`에 이미 검사한 `float` 값을 받는 비공개 생성 경로를 더해 `_to_floats`의 다시 검사하는 일을 없앤다(models).
- 두 일 뒤에 다시 재어, 남는 큰 몫(`AlignedSeries`, 통계량 계산)을 옮길지 정한다.
