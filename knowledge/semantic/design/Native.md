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
    ├── lib.rs        # PyO3 모듈 roboframework_native, QuoteColumns, align_columns, allocate_shares
    ├── align.rs      # 거래일에 맞추고 일수익률을 구하는 계산과 배율의 분수 계산(Python을 모름)
    ├── decimal.rs    # Python decimal과 같은 결과를 내는 십진 계산(Python을 모름)
    └── allocate.rs   # 목표 비중을 정수 주식 수와 매매 수량으로 바꾸는 계산(Python을 모름)
```

- 거래일에 맞추는 계산은 [align](../../../rust/src/align.rs), 십진 계산은 [decimal](../../../rust/src/decimal.rs), 자금 배분은 [allocate](../../../rust/src/allocate.rs)에 두고 Python 값을 다루지 않는다. `lib.rs`는 Python 값을 검사해 바꾸고 이 계산을 부른다.
- 크레이트는 하나다. Rust 2024 판이고 `rust-version`은 PyO3가 요구하는 1.85다. 이 컴퓨터의 rustc는 1.100.1이다.
- 의존성은 PyO3와, 큰 정수를 다루는 `num-bigint`·`num-traits`다([9.4](#94-십진-계산)). PyO3는 기능 `abi3-py312`를 켜 Python 3.12 이상의 모든 버전에서 같은 확장 파일을 쓴다. Python을 3.13으로 올려도 다시 빌드하지 않아도 된다.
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

[roboframework._native](../../../src/roboframework/_native.py)는 Rust 확장 모듈을 가져오는 단 하나의 곳이다. 확장 모듈은 [roboframework_native](../../../rust/src/lib.rs#roboframework_native)가 만들며 `QuoteColumns`, `align_columns`, `allocate_shares`를 담는다.

- `roboframework_native`를 가져올 수 있으면 그 `QuoteColumns`, `align_columns`, `allocate_shares`를 내보내고 `NATIVE`가 참이다.
- 가져올 수 없으면(`ImportError`) [roboframework._native_fallback](../../../src/roboframework/_native_fallback.py)의 같은 이름 구현을 내보내고 `NATIVE`가 거짓이다. 이때 처음 가져올 때 한 번 `RuntimeWarning`으로 Rust 모듈이 없어 Python 구현을 쓴다는 것과 [3.4](#34-rust-도구가-없을-때)의 설치 방법을 알린다.
- 대체 구현은 표준 라이브러리만 쓴다. 두 구현의 공개 동작은 [5절](#5-quotecolumns), [6절](#6-거래일에-맞추기), [9.5](#95-allocate_shares)가 정하는 그대로 같다. 오류 메시지의 글은 같지 않아도 되고 예외의 종류는 같다.

- 시세 열의 원래 행 번호를 날짜와 주식 수 배율의 튜플로 옮기는 계산은 [Rust의 quote_window_labels](../../../rust/src/lib.rs#quote_window_labels)와 [Python 대체 구현](../../../src/roboframework/_native_fallback.py#quote_window_labels)이 한다. 주식 수 배율이 생략된 행은 기존과 같이 1을 쓴다. 날짜 객체와 `Fraction`은 기존 Python 값을 그대로 고른다. 백테스트가 시세 열을 읽는 곳에서만 이 경로를 부른다. 확장 모듈을 쓸 수 없으면 같은 계산을 Python에서 한다.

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
| `put_factor(column, position, numerator, denominator)` | 그날 배율의 값(분자, 분모)을 넣고 `mark_factor`처럼 표시한다. [window_aligned](#65-quotecolumnswindow_aligned)가 쓴다. 분자와 분모는 1 이상 2⁶³ 미만의 `int`이며, 어기면 `ValueError`다. |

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
- `QuoteHistory`와 `DailySeries`가 이것을 쓰게 바꾸는 일은 이 문서가 아니라 [백테스트 설계 4.3절](Backtest.md#43-pastmarketdata)과 [통계량 설계 3.1절](Features.md#31-dailyseries)이 정한다([8. 다음 단계](#8-다음-단계)).

## 6. 거래일에 맞추기

2단계다. 1단계 뒤 다시 잰 결과(공유 요약 "실험 시간 재기(2차)", 워크포워드 1,027초)에서 통계량 계산의 큰 몫을 견주어 골랐다.

### 6.1 고른 계산

| 계산 | 2차 측정 | 고름 | 까닭 |
| --- | --- | --- | --- |
| `align_all`과 `AlignedSeries` 생성: 종목마다 날짜를 거래일 번호로 바꾸고 종가·거래량·거래대금·마지막 거래일·배율이 바뀐 날을 거래일 길이의 목록으로 만든다. | 누적 206초(198만 번), 그 안의 `Calendar.position` 34초와 `_require_day` 35초 | **고름** | 날마다 모든 종목에 같은 일을 처음부터 다시 한다. 순수한 배열 계산이고 결과가 한 자리까지 같게 옮길 수 있다. |
| `StockTrack` 생성(`features/history.py`의 `StockTrack.__init__`): 모든 날의 일수익률 `returns`를 미리 구한다. | 자기 시간 62초(196만 번) | **고름** | `AlignedSeries`의 바로 뒤에 같은 배열로 하는 계산이다. 위와 한 번에 하면 마지막 거래일과 배율을 Python 객체로 다시 읽지 않는다. 나눗셈 한 번과 곱셈 한 번이라 순서를 그대로 지킬 수 있다. |
| 알파 식 계산(`formula_values.py`): 식의 나무를 마디마다 날마다 계산하고 다시 쓰는 마디의 값을 남긴다. | 누적 175초(`_at` 54초, `_over_period` 34초) | 고르지 않음 | 식의 나무(`Formula`, `Node`)와 그 해석을 Rust에 다시 만들어야 해 범위가 크다. `math.fsum`(정확한 합)과 `math.sumprod`(Python 3.12의 확장 정밀도 곱의 합)를 쓰므로, 한 자리까지 같게 하려면 두 함수의 계산 방법까지 옮겨야 한다. 위 둘(약 268초)보다 몫도 작다. 다음 단계에서 허용 차이를 정하고 옮긴다([8](#8-다음-단계)). |

### 6.2 align_columns

`align_columns(size: int, positions: Sequence[int], closes: Sequence[float | None], volumes: Sequence[float | None], share_events: Sequence[tuple[int, int, int]], *, max_stale_days: int, opens=None, highs=None, lows=None) -> Aligned`

[align_columns](../../../rust/src/lib.rs#align_columns)(대체 구현 [align_columns](../../../src/roboframework/_native_fallback.py#align_columns))는 종목 하나의 행을 길이 `size`인 거래일 번호에 맞추고 일수익률을 구한다. `DailySeries`와 `Calendar`로 `AlignedSeries`와 `StockTrack.returns`를 만드는 일과 같다.

- `positions`는 행마다의 거래일 번호이고, `closes`, `volumes`와 (주면) `opens`, `highs`, `lows`는 행마다의 값이다. 값은 [DailySeries](Features.md#31-dailyseries)가 이미 검사한 것으로 보고 다시 검사하지 않는다.
- `share_events`는 배율이 1이 아닌 날마다 `(거래일 번호, 분자, 분모)`다. 이른 날부터다.
- `max_stale_days`는 기준일을 거슬러 찾는 가장 긴 거래일 수다(통계량의 `MAX_STALE_DAYS`). 상수를 두 곳에 두지 않게 부르는 쪽이 준다.
- 결과 `Aligned`는 다음 9개의 튜플이다. 목록은 모두 길이가 `size`다.

| 자리 | 값 | 같은 Python 값 |
| --- | --- | --- |
| 0 | 종가 `list[float \| None]` | `AlignedSeries.closes` |
| 1 | 거래량 `list[float \| None]` | `AlignedSeries.volumes` |
| 2 | 거래대금 `list[float]`(종가 × 거래량, 거래가 없으면 0.0) | `AlignedSeries.trading_values` |
| 3 | 마지막 거래일 `list[int]`(없으면 -1) | `AlignedSeries.last_traded` |
| 4 | 배율이 바뀐 날 `list[int]` | `AlignedSeries.share_event_days` |
| 5 | 일수익률 `list[float \| None]` | `StockTrack.returns` |
| 6–8 | 시가, 고가, 저가 `list[float \| None]`, 주지 않았으면 `None` | `AlignedSeries.opens`, `highs`, `lows` |

- 일수익률은 [통계량 설계 3.2절](Features.md#32-기준-가격과-수익률)의 `R(r(i−1), i)`다. 그날 거래가 없거나, 전날의 기준일이 없거나 `max_stale_days`보다 오래됐으면 `None`이다. 계산은 `AlignedSeries.change_of_price`와 같은 순서다. 배율이 바뀐 날이 하나도 없으면 `after / before − 1`, 있으면 두 날 사이(앞날 제외, 뒷날 포함) 배율의 곱 `F`를 정확한 분수로 구해 `float`로 바꾸고 `after × F / before − 1`이다.
- 분수를 `float`로 바꿀 때 가장 가까운 값으로 반올림한다(짝수 쪽). Python의 `float(Fraction)`과 같다. 곱의 분자나 분모가 2¹²⁶ 이상이 되면 `ValueError`다. Python 구현에는 이 한계가 없지만 실제 배율로는 닿을 수 없다.
- `positions`가 늘어나지 않거나 `[0, size)` 밖이거나, 행 값들의 길이가 다르거나, 배율의 날이 늘어나지 않거나 범위 밖이거나, 분자·분모가 1 이상 2⁶³ 미만이 아니거나, `max_stale_days`가 음수이면 `ValueError`다. 번호와 분자·분모가 `int`가 아니거나 값이 `int`·`float`·`None`이 아니면 `TypeError`다.

### 6.3 QuoteColumns.align

2단계에서 낸 메서드이며 4단계에서 지웠다(R32). 맞춘 값만 주어 Python이 행의 값을 다시 골라야 했으므로, 같은 맞춘 값에 `window`의 행 값을 함께 주는 [window_aligned](#65-quotecolumnswindow_aligned)로 바꾸었다. 부르던 곳(`DailySeries._from_aligned`, `QuoteHistory.series`)이 모두 `window_aligned`로 옮긴 뒤 지웠다. 이 절의 제목은 다른 문서의 링크가 닿도록 남긴다.

- 맞춘 값은 `[first, stop)`을 거래일 `0`부터 `stop − first − 1`로 보고 맞춘 것이고, 배율의 값은 `put_factor`로 넣은 것을 쓴다. 행에 `mark_factor`만 하고 값을 넣지 않은 날이 있으면 `ValueError`다.
- **권하는 모양**: 시세를 `QuoteColumns`에 한 번 넣고, 날마다 `window_aligned`를 한 번 불러 모든 종목의 행 값, 맞춘 배열과 일수익률을 받는다. 1단계의 `window` → `DailySeries` → `Calendar.position` → `AlignedSeries` → `StockTrack`을 거치며 같은 값을 Python 객체로 네 번 다시 만드는 일이 Rust 안의 한 번으로 줄어든다.
- 공개 인터페이스 `compute_selected_features(trading_days, series, ...)`는 `DailySeries`를 받으므로, `DailySeries`가 맞춘 결과를 비공개로 들고 `align_all`이 그것을 쓴다. 이 연결은 [통계량 설계](Features.md)가 정한다. 들고 있지 않은 `DailySeries`는 [align_columns](#62-align_columns)로 같은 결과를 얻을 수 있다.

### 6.4 지금의 Python 구현과의 관계

- 같은 입력에서 `align_columns`와 `window_aligned`의 맞춘 값은 지금의 `AlignedSeries`와 `StockTrack.returns`와 한 자리까지 같다. 덧셈과 곱셈의 순서를 바꾸지 않았고, 분수를 `float`로 바꾸는 일도 같은 값을 낸다. 그래서 허용 차이를 두지 않는다.
- 300종목, 400거래일 가운데 250일 구간 하나를 이 컴퓨터에서 잰 시간이다.

2단계 때 잰 값이며, `QuoteColumns.align`은 지금의 `window_aligned`에서 행 값을 뺀 것이다.

| 방법 | 시간 |
| --- | --- |
| 2단계 전: `window` → `DailySeries` → `align_all` → `StockTrack` | 37.8ms |
| `window` 뒤 종목마다 `align_columns`(Rust) | 12.5ms |
| `QuoteColumns.align`(Rust) | 6.4ms |
| `QuoteColumns.align`(대체 구현) | 32.7ms |

- `align_columns`는 Python 튜플을 Rust 값으로 다시 읽는 몫 때문에 `QuoteColumns.align`보다 느리다. 그래서 `QuoteColumns`에서 바로 맞추는 모양(지금은 `window_aligned`)을 권한다.
- 결과가 Python 목록이라 Python 객체를 만드는 몫은 남는다. 다음 단계에서 식의 계산까지 Rust로 옮기면 이 목록을 Python에 꺼내지 않고 Rust 안에서 이어 쓸 수 있다.

### 6.5 QuoteColumns.window_aligned

3단계다. 2단계 뒤 다시 잰 결과(공유 요약 "실험 시간 재기(3차)", 워크포워드 818초)에서 `DailySeries._from_aligned`가 누적 198초를 썼다. `align`이 맞춘 값(길이 `stop − first`)만 주므로, Python이 그 안에서 행의 값(`closes[row − first]` 등)을 생성식으로 다시 골라 튜플을 만들기 때문이다(6.6억 번). Rust는 맞추기 전에 행의 값을 이미 들고 있으므로 그것도 함께 준다.

[QuoteColumns.window_aligned](../../../rust/src/lib.rs#QuoteColumns.window_aligned)(대체 구현 [QuoteColumns.window_aligned](../../../src/roboframework/_native_fallback.py#QuoteColumns.window_aligned))`(first: int, stop: int, *, max_stale_days: int, full_bars: bool = False) -> list[tuple]`

- 열마다 16개 값의 튜플을 준다. 앞의 7개는 같은 인자로 부른 [window](#52-window)의 항목 `(열 번호, 행, 종가, 거래량, 시가, 고가, 저가)`와 같고, 뒤의 9개는 [Aligned](#62-align_columns)의 9개 값이다. 뒤의 9개는 같은 행과 값으로 부른 `align_columns`의 결과와 같다.
- 행의 값은 `window`와 비트까지 같은 튜플이고, 맞춘 값은 `align_columns`와 비트까지 같다. 열과 값의 검사는 `window`와 같고, 값을 넣지 않은 배율과 음수 `max_stale_days`는 `ValueError`다.
- 그래서 `item[:7]`은 `DailySeries._from_window`에 그대로 넘기고 `item[7:]`은 맞춘 결과로 들면 된다. 값을 Python에서 다시 고르지 않는다.
- **바꾸는 순서**: `align`의 모양을 바꾸면 지금 부르는 `DailySeries._from_aligned`(models)와 `QuoteHistory.series`(backtest)가 깨진다. 그래서 새 메서드로 낸다.
  1. 이번 단계: `window_aligned`를 더한다. `align`은 그대로 둔다.
  2. 다음 단계: `_from_aligned`가 `window_aligned`의 항목을 받게 하고(models), `QuoteHistory.series`가 `window_aligned`를 부르게 한다(backtest). 두 칸이 한 번에 바꾸지 않아도 되게, models가 먼저 새 모양을 받는 경로를 더하고 backtest가 부르는 곳을 바꾼 뒤 옛 경로를 지운다.
  3. 그 뒤: 부르는 곳이 없어진 `align`을 지운다(engine). 4단계에서 지웠다([6.3](#63-quotecolumnsalign)).
- 행의 값은 맞춘 목록에 이미 만든 float 객체를 골라 담는다. 같은 값의 float를 새로 만들면 Python 생성식보다 느려졌기 때문이다(10.1ms).
- 300종목, 400거래일 가운데 250일 구간 하나(`full_bars` 거짓, 배율 있음)를 3단계 때 이 컴퓨터에서 잰 시간이다(`align`은 지금 없다). 행의 값을 만드는 몫이 약 1.9ms에서 약 0.2ms로 준다.

| 방법 | 시간 |
| --- | --- |
| `align`만 | 7.65ms |
| `align` 뒤에 Python이 행의 값을 고름(지금의 `_from_aligned`) | 9.58ms |
| `window_aligned` | 7.85ms |

## 7. 테스트

- 테스트는 `tests/unit/roboframework/native/`에 둔다. 실행 명령은 엔진과 같은 `uv run pytest`다. Rust 코드의 동작은 Python에서 부르는 테스트로 확인하고, `cargo test`는 두지 않는다.
- Rust 모듈이 설치되지 않았으면 Rust 구현을 부르는 테스트만 건너뛴다. 개발 환경의 `uv sync`는 Rust 모듈 없이 끝나지 않으므로([3.4](#34-rust-도구가-없을-때)) 보통은 건너뛰지 않는다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_native](../../../tests/unit/roboframework/native/test_native.py) | [4절](#4-확장-모듈과-대체-구현): Rust 모듈이 있으면 그것을 씀(정상), 없으면 대체 구현을 쓰고 `RuntimeWarning`(실패). [5절](#5-quotecolumns): Rust 구현과 대체 구현의 `window`가 무작위 시세 여러 벌에서, 구간의 값을 `Decimal`로 옮겨 공개 생성자로 새로 만든 `DailySeries`(QuoteColumns를 쓰기 전의 방법)와 한 자리까지 같음(정상), 잘못된 값과 범위·타입에서 같은 종류의 예외(실패) |
| [test_align](../../../tests/unit/roboframework/native/test_align.py) | [6절](#6-거래일에-맞추기): Rust 구현과 대체 구현의 `align_columns`와 `QuoteColumns.window_aligned`의 맞춘 값이 무작위 자료 여러 벌(큰 분자·분모의 배율이 겹치는 경우 포함)에서 `AlignedSeries`와 `StockTrack.returns`와 한 자리까지 같음(정상), 잘못된 번호·길이·배율·타입과 값을 넣지 않은 배율에서 정한 예외(실패). [6.5](#65-quotecolumnswindow_aligned): 두 구현의 `window_aligned`가 무작위 자료에서 앞 7개는 `window`, 뒤 9개는 같은 행과 값으로 부른 `align_columns`와 비트까지 같음(정상), 잘못된 구간, 음수 `max_stale_days`, 값을 넣지 않은 배율에서 `ValueError`(실패) |

| [test_allocate](../../../tests/unit/roboframework/native/test_allocate.py) | [9.5](#95-allocate_shares): Rust 구현과 대체 구현의 `allocate_shares`가 무작위 입력 400벌(60자리 가격과 현금, 비용 모델 셋, 건너뛰기, 그대로 두기, 매수를 줄이는 길)에서 공개 함수 `allocate`의 `trades`(차례 포함), `total_cost`, `cash`와 `as_tuple()`까지 같음, 입력이 그 길들을 모두 지남, 정밀도 3–12자리(거의 모든 계산이 반올림됨)에서 두 구현이 같음(정상, [9.4](#94-십진-계산)의 확인), 매도 비용이 현금을 넘음과 너무 큰 몫, 잘못된 정밀도·값·길이·타입에서 정한 예외(실패) |

## 8. 다음 단계

- 다시 재어, 알파 식 계산을 옮길지 정한다. 옮기면 `math.fsum`과 `math.sumprod`의 차이를 어디까지 허용할지 먼저 정한다.
- 3층 백테스트는 [9.3](#93-python-쪽에서-먼저-할-일)의 Python 쪽 일과 [9.5](#95-allocate_shares)를 잇는 일을 먼저 하고 다시 잰 뒤, 계좌 하나의 하루([9.2](#92-옮길-후보)의 후보 4)를 옮긴다.

## 9. 3층 백테스트의 계좌 계산

5단계다(M2-T14, E742). 3층 GRPO 그룹 하나를 다시 돌리는 데 실제 시세에서 포트폴리오·일 약 5.5밀리초가 든다(E740). 예측은 미리 낸 것을 쓰므로 남은 시간은 모의 계좌의 자금 배분과 평가, 전략의 결정이다(E734). 어떤 계산을 하는지는 [백테스트 설계 6.15절](Backtest.md#615-여러-포트폴리오를-함께-굴리기)과 [자금 배분 설계 4절](Allocation.md#4-자금-배분)이 정하고, 이 절은 재어 본 결과와 옮길 후보, 옮긴 계산을 정한다.

### 9.1 재기

- 실제 시세: 리드가 `uv run python -m cProfile -s tottime -m roboframework.backtest.group_timing <시세 폴더>`로 잰다. 시세 읽기까지 함께 재므로, 그룹 하나의 몫은 `Snapshot.replay` 아래(`_Engine._step`의 누적)만 본다.
- 가짜 시세(이 절의 값): 백테스트 테스트의 무작위 걷기 시세(`make_walk(250, 200)`, 날마다의 시세 묶음은 한 번 만들어 둠)로 `time_group(days=60, group=18, universe=200)`을 돌렸다. 포트폴리오는 셋(예측 상위 20종목 4몫, 저변동성, 시장 전체 200종목), 그룹은 18개 배분안 × 5일 = 270 포트폴리오·일이다. cProfile 없이 **포트폴리오·일 4.15밀리초**(그룹 1.12초)다.
- 부분마다의 시간은 함수의 앞뒤에서 벽시계를 잰 값이다(겹침이 있다. 예: `_record`는 `equity`와 `weights`를 부른다).

| 부분 | 시간 | 몫 |
| --- | --- | --- |
| `_Engine._step` 전체 | 1,117ms | 100% |
| `_Run.trade`(배율 적용, 매매, 평가, 기록) | 484ms | 43% |
| └ `_Portfolio.rebalance`(그 안의 `allocate` 124ms, 11%) | 206ms | 18% |
| └ `_record`(`equity`, `weights`를 부름) | 151ms | 14% |
| └ `_Portfolio.mark` / `apply_share_factors` | 55ms / 25ms | 5% / 2% |
| `_Run.decide`(전략의 결정. models와 `model_strategy`) | 316ms | 28% |
| `_portfolio_target`(몫의 목표를 합침. 거의 `equity`, `weights`) | 200ms | 18% |
| `_Portfolio.equity`(모든 부르는 곳. 포트폴리오·일마다 약 36번) | 268ms | 24% |
| `_Portfolio.weights`(모든 부르는 곳) | 149ms | 13% |

- cProfile의 자기 시간이 가장 큰 것은 `Instrument.__hash__`다(640만 번, 자기 시간의 39%). `Instrument`는 필드 8개(그 가운데 `Decimal`인 `multiplier`)의 얼린 dataclass라 해시를 부를 때마다 튜플을 만들어 다시 센다. 종목을 열쇠로 하는 사전을 찾을 때마다 부른다. `_Portfolio.value_of`의 생성식(84만 번)이 그 다음이다.
- `Instrument.__hash__`를 객체마다 한 번만 세게 바꿔 보면(실험) 포트폴리오·일 4.15밀리초가 3.39밀리초로 준다(−18%).

### 9.2 옮길 후보

시간 몫 순서다. 결과가 바뀌지 않아야 하므로(`Decimal`의 반올림과 정수 주식 수 포함) 모든 후보는 Python `decimal`과 자리와 지수까지 같은 값을 내야 한다([9.4](#94-십진-계산)).

| 순서 | 후보 | 몫 | Python과의 경계 | 같은지 보는 방법 | 판단 |
| --- | --- | --- | --- | --- | --- |
| 1 | 평가: `_Portfolio.equity`, `weights`, `value_of`, `mark` | 약 35%(겹침을 뺀 어림) | 계좌 상태(보유 주식 수, 평가 가격, 현금)가 Python 사전에 있다. 부를 때마다 `Decimal` 수백 개를 넘기고 `weights`는 `Decimal` 수백 개를 새로 만들어 돌려주므로, 상태를 Rust에 두지 않으면 경계를 넘는 값이 계산보다 많다. | 같은 계좌 상태에서 `equity()`, `weights()`의 값과 `Decimal.as_tuple()`이 같음 | 지금은 옮기지 않는다. 먼저 Python에서 같은 상태의 `equity`를 다시 세지 않게 한다([9.3](#93-python-쪽에서-먼저-할-일)). 그 뒤의 몫은 계좌 하나의 하루(후보 4)로 옮긴다. |
| 2 | 전략의 결정: `_Run.decide` 아래 `model_strategy.decide`, 포트폴리오 규칙 | 28% | 예측, 시세, 계좌를 보고 `PortfolioDecision`을 만든다. models의 객체와 규칙이 얽혀 있다. | `PortfolioDecision`이 같음 | 옮기지 않는다. 규칙이 models의 설계에 따라 계속 바뀌고, 값을 바꾸는 계산보다 객체를 만드는 몫이 크다. models에서 같은 날의 값을 다시 세지 않게 하는 쪽이 먼저다. |
| 3 | 자금 배분: `allocate`의 매매 계산(`_rebalance`) | 11%(`rebalance` 전체 18%) | 순수 함수다. 종목마다 (목표 비중, 보유, 가격, 그대로 둘지), 원화 현금, 건너뛰기 기준, 비용률을 받아 매매 수량과 비용, 현금을 돌려준다. 종목은 번호로만 가리킨다. | 무작위 입력에서 공개 함수 `allocate`의 `trades`(순서 포함), `total_cost`, `cash`와 `as_tuple()`까지 같음 | **이번에 옮긴다**([9.5](#95-allocate_shares)). 경계가 좁고, 후보 4가 쓸 십진 계산을 모두 쓴다. |
| 4 | 계좌 하나의 하루: `_Run.trade` 전체(배율, 매매, 평가, 기록) | 43%(후보 1, 3의 대부분을 포함) | 날마다의 시가·종가·배율을 종목 번호의 열로 한 번 넘기고(그날의 계좌 수백 개가 함께 씀), 계좌의 보유와 평가 가격, 현금을 Rust 객체에 둔다. Python에는 결정(목표 비중)만 넘기고 기록에 필요한 값만 받는다. | `BacktestResult`(기록, 체결, 비용, 막힌 주문)가 같음 | 다음 단계. `_Portfolio`를 종목 번호로 바꾸는 일이라 백테스트 설계가 먼저 정한다. 9.5의 계산을 그대로 쓴다. |

### 9.3 Python 쪽에서 먼저 할 일

Rust가 아니라 다른 칸의 파일에서 할 일이다. 결과는 바뀌지 않는다. 리드가 맡긴다.

- `Instrument`의 해시를 객체마다 한 번만 센다(`market.py`). 같은 필드의 튜플 해시이므로 값이 같다. 어림 −18%.
- `_Portfolio.equity()`를 계좌 상태(현금, 보유, 평가 가격)가 바뀔 때만 다시 센다(`backtest/runner.py`). 지금은 같은 상태에서 포트폴리오·일마다 약 36번 센다. 다만 `equity()`는 부르는 곳의 문맥 정밀도(`_step`과 `_account`는 기본 28자리, `trade` 안은 60자리)로 더하므로, 정밀도마다 따로 두거나 늘 60자리로 세어야 한다. 늘 60자리로 바꾸면 28자리에서 반올림되던 값이 달라질 수 있으므로 정밀도마다 둔다.

### 9.4 십진 계산

[decimal](../../../rust/src/decimal.rs)은 Python `decimal`(libmpdec)과 계수와 지수까지 같은 결과를 내는 유한 십진수 계산이다. 값은 부호, 계수(음이 아닌 정수), 지수다.

- 문맥은 정밀도(자릿수)와 반올림(짝수 쪽으로 반올림 `ROUND_HALF_EVEN`, 내림 `ROUND_FLOOR`)이다. 지수의 한계(`Emax`, `Emin`)는 다루지 않는다. 기본 문맥의 한계(±999999)에 닿는 값은 이 계산에 나오지 않는다.
- 더하기, 빼기, 곱하기는 정확한 결과를 구해 정밀도로 반올림한다. 정확한 결과의 지수는 더하기·빼기는 두 지수 가운데 작은 것, 곱하기는 두 지수의 합이다. 계수가 정밀도보다 길면 넘는 자리를 문맥의 반올림으로 버리고 지수를 그만큼 올리며, 올림으로 자리가 하나 늘면 한 자리를 더 버린다. Python의 결과도 이렇게 정의된다.
- 0의 부호: 더해서 0이 되면 `ROUND_FLOOR`에서는 음수, 아니면 양수다. 두 0을 더하면 둘 다 음수일 때만 음수다. 곱의 부호는 두 부호의 배타적 논리합이다.
- 나누기는 Python의 방법을 그대로 따른다. `shift = len(제수 계수) − len(피제수 계수) + 정밀도 + 1`만큼 피제수를 늘려(음수면 제수를 늘려) 정수 나눗셈을 하고, 나머지가 있으면 몫이 5의 배수일 때 1을 더한 뒤(정밀도보다 한 자리 긴 몫이 반올림을 바르게 하게) 정밀도로 반올림한다. 나머지가 없으면 이상적인 지수(두 지수의 차)에 닿을 때까지 몫의 끝 0을 지운다. 0으로 나누면 오류다.
- 정수 나눗셈 `//`는 0 쪽으로 버린 몫이다. 몫이 10^정밀도 이상이면 Python처럼 오류(`DivisionImpossible`)이고, `i128`에 들지 않아도 오류다.
- 절댓값은 부호를 지우고 정밀도로 반올림한다. 비교는 정확하며 부호가 다른 0은 같다.
- 계수는 `u128`에 들면 그대로, 넘치면 `num-bigint`의 큰 정수로 센다. 60자리 문맥의 곱은 120자리까지 가므로 큰 정수가 필요하다.
- Python과 주고받을 때는 `str(Decimal)`을 읽고, 돌려줄 때는 `"<부호><계수>E<지수>"` 글로 `Decimal`을 만든다. 글로 만든 `Decimal`은 문맥과 상관없이 계수와 지수를 그대로 둔다. 무한과 NaN은 받지 않는다(`ValueError`).

### 9.5 allocate_shares

`allocate_shares(precision: int, cash: Decimal, holdings: Sequence[int], prices: Sequence[Decimal], weights: Sequence[Decimal], kept: Sequence[bool], skip_threshold: Decimal, costs: tuple[Decimal, Decimal, Decimal] | None) -> tuple[list[tuple[int, int]], Decimal, Decimal]`

[allocate_shares](../../../rust/src/lib.rs#allocate_shares)(대체 구현 [allocate_shares](../../../src/roboframework/_native_fallback.py#allocate_shares))는 [자금 배분 설계 4.3절](Allocation.md#43-계산-순서)의 3–8(원화 현금이 음수가 아닐 때의 매매 계산), 곧 `allocator._rebalance`를 한다. 종목은 배분 대상 종목의 차례(`_instruments_to_allocate`의 차례) 번호로만 가리킨다.

- `precision`은 문맥의 정밀도다(`allocator`의 `_PRECISION`, 60). 반올림은 `ROUND_HALF_EVEN`이고, 4.3절 7의 예산 나눗셈(`B × 필요한 돈 ÷ 필요한 돈의 합`의 곱과 나눗셈)만 `ROUND_FLOOR`다. 상수를 두 곳에 두지 않게 부르는 쪽이 준다.
- `cash`는 원화 현금(0 이상), `holdings`, `prices`, `weights`, `kept`는 종목마다의 보유 주식 수(0 이상), 가격(양수), 목표 비중(목표에 없으면 0), 그대로 둘지다. 넷의 길이는 같아야 한다.
- `costs`는 `RateCostModel`의 `(buy_fee_rate, sell_fee_rate, sell_tax_rate)`이고 `None`이면 `ZeroCostModel`이다. 매도율은 Python처럼 매도마다 `sell_fee_rate + sell_tax_rate`를 문맥에서 더하고, 비용은 `수량 × 가격 × 율`이다(곱 두 번). `ZeroCostModel`의 비용은 지수 0의 `Decimal(0)`이며, 율 0을 곱한 값과 지수가 달라 따로 다룬다. 그 밖의 비용 모델은 이 함수로 셀 수 없다.
- 결과는 `(매매, total_cost, 매매 뒤 원화 현금)`이다. 매매는 `(번호, 수량 변화)`이며 매도를 차례대로 먼저, 그 뒤에 매수를 차례대로 둔다. `allocate`의 `trades` 사전의 차례와 같다. 매매 뒤 주식 수는 부르는 쪽이 보유에 매매를 더해 구한다.
- 계산의 차례(더하는 차례 포함)는 `allocator._rebalance`, `_desired_shares`, `_sell`, `_buy`, `_largest_affordable`과 하나하나 같다. 합은 `Decimal(0)`(지수 0)에서 시작한다.
- 오류: 매도 비용이 매도 금액과 현금을 넘으면 `ValueError`(메시지는 `allocator._sell`과 같다. `RateCostModel`은 매도율의 합이 1 이상인 것을 받지 않으므로 `allocate`로는 닿지 않는다). 정수 나눗셈의 몫이 10^정밀도 이상이면 `decimal.InvalidOperation`이다. 길이가 다르거나, `holdings`가 음수이거나, 값이 유한하지 않거나, 가격이 양수가 아니거나, 현금·비중·기준·율이 음수이면 `ValueError`, 값이 `Decimal`이 아니거나 `holdings`가 `int`가 아니거나 `kept`가 `bool`이 아니면 `TypeError`다.
- 한계: 보유와 목표 주식 수는 2¹²⁷ 미만이어야 하고 넘으면 `ValueError`다. Rust 구현이 `i128`로 세기 때문이며, `allocate`에는 이 한계가 없지만 실제 주식 수로는 닿을 수 없다. 정밀도가 1보다 작으면 `ValueError`다.

**이을 곳**(allocation의 파일이라 리드가 맡긴다): `allocate`가 입력을 검사한 뒤 원화 현금이 음수가 아니고, 비용 모델의 타입이 정확히 `RateCostModel`이나 `ZeroCostModel`이며(하위 클래스는 `_estimate`를 바꿀 수 있다), 문맥의 반올림이 `ROUND_HALF_EVEN`이면 `_rebalance` 대신 `roboframework._native.allocate_shares`를 부르고 그 결과로 `Allocation`을 만든다. 아니면 지금의 `_rebalance`로 돈다. 그 밖의 비용 모델 때문에 `_rebalance`는 남으므로 같은 계산이 두 곳(`_rebalance`, 대체 구현)에 있게 된다. 둘이 어긋나지 않게 [test_allocate](../../../tests/unit/roboframework/native/test_allocate.py)가 `allocate`와 두 구현을 늘 견주고, 4.3절을 바꿀 때는 셋을 함께 고친다.

### 9.6 잰 시간

332번의 `allocate` 호출을 가짜 시세의 그룹 하나에서 그대로 모아(평균 114종목, `RateCostModel`) 이 컴퓨터에서 다시 돌린 호출 하나의 시간이다.

| 방법 | 호출 하나 |
| --- | --- |
| 지금의 `allocator._rebalance` | 240µs |
| 종목 사전에서 번호 목록 넷(보유, 가격, 비중, 그대로 둘지)을 만듦(이을 때 부르는 쪽의 일. 거의 `Instrument.__hash__`) | 69µs |
| Rust `allocate_shares` | 57µs |
| └ 그 가운데 값 바꾸기(`Decimal` 약 230개를 글로 읽음) | 23–28µs |
| 대체 구현 `allocate_shares` | 79µs |

- 이으면 `_rebalance` 몫이 240µs에서 약 126µs(목록 69 + Rust 57)로 준다. 그룹 하나에서 `allocate`는 11%이므로 전체로는 약 5%다. `Instrument`의 해시를 한 번만 세면([9.3](#93-python-쪽에서-먼저-할-일)) 목록을 만드는 몫도 준다.
- 대체 구현도 지금의 `_rebalance`보다 빠르다. 종목 대신 번호로 세어 `Instrument.__hash__`를 부르지 않기 때문이다.
- 몫이 작은 까닭은 값 바꾸기와 목록 만들기다. 계좌 상태를 Rust에 두는 후보 4에서는 가격이 날마다 한 번만 넘어가고, 이 계산은 그대로 쓴다.
