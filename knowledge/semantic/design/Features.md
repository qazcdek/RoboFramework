# 통계량 설계

이 문서는 첫 전략(중기 모멘텀)의 종목군, 통계량, 예측 대상을 일봉에서 계산하는 `roboframework.features`의 상세 설계다. 공개 인터페이스, 각 값의 식, 빠진 값의 처리를 정한다. 결과를 받는 타입은 [투자 모델 설계](Models.md#4-입출력-값)에, 시세와 주식 수 배율은 [백테스트 설계](Backtest.md#42-dailyquote와-주식-수-배율)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 학습과 백테스트가 같은 함수를 부른다. 둘이 따로 계산하면 배운 값과 실제로 받는 값이 조용히 어긋나기 때문이다. 그래서 저장소와 백테스트를 가져오지 않는 순수 함수이고, `roboframework.market`과 표준 라이브러리만 쓴다.
- **과거만 보는 계산과 미래를 보는 계산을 모듈로 나눈다.** 종목군과 통계량은 `past`, 예측 대상은 `future`에 있다. 패키지 루트는 `future`의 심볼을 내보내지 않는다. 추론하는 코드가 미래 자료를 쓰려면 `roboframework.features.future`라고 적어야 해서 코드를 읽을 때 드러난다.
- 계산할 수 없는 값은 0이나 평균으로 채우지 않는다. 그 종목을 그날 종목군에서 뺀다.
- 값은 `float`다([부동소수점과 Decimal의 경계](Models.md#11-부동소수점과-decimal의-경계)). `Decimal`에서 `float`로 바꾸는 일은 [DailySeries](#31-dailyseries)가 한곳에서 한다.

## 2. 패키지 구조

```text
src/roboframework/features/
├── __init__.py   # series, windows, past의 공개 심볼을 다시 내보냄
├── windows.py    # 기간 길이와 종목 수, 통계량 이름
├── series.py     # 입력 타입과 거래일에 맞춘 가격
├── past.py       # 종목군과 통계량(그날까지의 자료)
└── future.py     # 예측 대상(그날 뒤의 자료)
```

패키지 루트는 [roboframework.features](../../../src/roboframework/features/__init__.py)다.

### 2.1 기간 길이와 이름

[roboframework.features.windows](../../../src/roboframework/features/windows.py)에 모은다. 길이는 모두 시장의 거래일 수다.

| 상수 | 값 | 뜻 |
| --- | --- | --- |
| `UNIVERSE_SIZE` | 200 | 종목군의 종목 수 |
| `MOMENTUM_DAYS` | 126 | 6개월 수익률이 시작하는 날(며칠 전) |
| `RECENT_DAYS` | 21 | 6개월 수익률이 끝나고 최근 1개월 수익률이 시작하는 날 |
| `VOLATILITY_DAYS` | 60 | 변동성의 일수익률 창 |
| `TRADING_VALUE_DAYS` | 60 | 평균 거래대금의 창 |
| `PREDICTION_DAYS` | 20 | 예측 기간 |
| `MAX_STALE_DAYS` | 20 | [기준 가격](#32-기준-가격과-수익률)으로 거슬러 올라갈 수 있는 거래일 수 |
| `MIN_DAILY_RETURNS` | 40 | 변동성을 계산하는 데 필요한 일수익률의 최소 개수 |
| `FEATURE_WINDOW` | 147 | 하루의 통계량이 쓰는 거래일 수(그날 포함). 가장 긴 창 + `MAX_STALE_DAYS` + 1로 계산한다. |

- 통계량 이름은 `MOMENTUM_FEATURE`(`return_126d_skip_21d`), `RECENT_RETURN_FEATURE`(`return_21d`), `VOLATILITY_FEATURE`(`volatility_60d`), `TRADING_VALUE_FEATURE`(`trading_value_60d`)이고, `FEATURE_NAMES`는 이 순서의 튜플이다. 예측 대상 이름은 `PREDICTION_NAME`(`forward_excess_return_20d`)이다.
- 이름의 숫자는 상수에서 만든다. 길이를 바꾸면 이름도 바뀌므로, 옛 길이로 학습한 모델에 새 통계량을 넣으면 [설명서 검사](Models.md#52-입력-검사)가 막는다.
- `FEATURE_WINDOW`와 `PREDICTION_DAYS`를 [split_holdout](Backtest.md#61-홀드아웃-경계)의 `feature_window`와 `prediction_horizon`으로 쓴다.

## 3. 입력과 가격

[roboframework.features.series](../../../src/roboframework/features/series.py)에 있다.

### 3.1 DailySeries

[DailySeries](../../../src/roboframework/features/series.py#DailySeries)`(*, days, closes, volumes, share_factors)`는 종목 하나의 일별 자료다. 네 인자는 길이가 같은 순서열이고 같은 자리가 같은 날이다. 튜플로 복사해 담고 만든 뒤 바꿀 수 없다.

| 인자 | 항목의 타입 | 뜻 |
| --- | --- | --- |
| `days` | `date` | 날짜. 이른 날부터 겹치지 않고 늘어난다. |
| `closes` | `Decimal \| None` | 정규장 **원주가** 종가. 거래가 없던 날은 `None` |
| `volumes` | `Decimal \| None` | 거래량. 거래가 없던 날은 `None` |
| `share_factors` | `Fraction` | [주식 수 배율](Backtest.md#42-dailyquote와-주식-수-배율). 사건이 없으면 1. 거래가 없던 날에도 줄 수 있다. |

- 종가와 거래량은 `float`로 바꿔 담는다.
- 타입이 틀리면 `TypeError`. 길이가 다르거나, 날짜가 늘어나지 않거나, 종가와 거래량 가운데 하나만 `None`이거나, 값이 0 이하이면 `ValueError`다. 거래가 없던 날을 앞 종가와 거래량 0으로 채운 자료가 섞이지 않게 하기 위해서다.
- 거래가 없던 날은 행을 빼도 되고 `None`으로 넣어도 된다. 계산 결과는 같다. 다만 배율이 1이 아닌 날은 거래가 없었어도 행을 넣어야 한다.
- **시세를 받지 못한 날과 거래가 없던 날을 구분하지 못한다.** 받지 못한 날이 남은 기간은 부르는 쪽이 넣지 않는다.

아래 함수는 시장의 거래일 `trading_days`를 함께 받는다. 종목마다 자기 거래일을 세면 거래정지가 있던 종목만 다른 기간을 재게 되기 때문이다. 종목의 날짜가 `trading_days`에 없으면 `ValueError`다. 종목은 모두 한 시장이어야 하고 어기면 `ValueError`다. 이 검사와 거래일에 맞추는 일은 `past`와 `future`가 함께 쓰는 [Calendar](../../../src/roboframework/features/series.py#Calendar), [AlignedSeries](../../../src/roboframework/features/series.py#AlignedSeries), [align_all](../../../src/roboframework/features/series.py#align_all)이 한다. 셋은 패키지 안에서만 쓰고 패키지 루트가 내보내지 않는다.

### 3.2 기준 가격과 수익률

거래일에 차례로 번호를 붙이고, `C(i)`는 i일의 원주가 종가, `F(a, b)`는 a일 뒤부터 b일까지(a일 제외, b일 포함) 배율의 곱이다.

- i일의 **기준일** `r(i)`는 i일이나 그 앞에서 가장 가까운, 거래가 있던 날이다. `MAX_STALE_DAYS`거래일보다 더 거슬러 올라가야 하면 기준일이 없다. 며칠의 거래정지(분할 앞뒤 등) 때문에 종목이 빠지지 않게 하되, 오래전 가격을 그날 가격으로 쓰지 않기 위해서다.
- a일에서 b일까지의 수익률: `R(a, b) = C(r(b)) × F(r(a), r(b)) ÷ C(r(a)) − 1`. a일에 산 1주가 b일에 몇 주가 되었는지를 곱하므로 분할이 있어도 끊기지 않는다. b일 뒤의 배율은 들어가지 않아, 나중에 일어난 분할이 과거 값을 바꾸지 않는다.
- 배당은 넣지 않는다. 입력에 없기 때문이다.

## 4. 종목군과 통계량

### 4.1 compute_features

[compute_features](../../../src/roboframework/features/past.py#compute_features)`(trading_days: Sequence[date], series: Mapping[Instrument, DailySeries], days: Iterable[date]) -> dict[date, dict[Instrument, dict[str, float]]]`

`days`의 날마다 종목군을 고르고 종목군의 통계량을 계산한다. 결과의 키는 `days`의 날짜이고, 하루의 값은 평균 거래대금이 큰 순서의 종목별 통계량이다. **하루의 값의 키가 그날의 종목군이다.** 하루의 값은 `Observation(as_of=…, features=…)`의 `features`에 그대로 넣는다.

- 종목군에 들 수 있는 종목이 없는 날(자료의 처음 몇 달)은 빈 `dict`다. `Observation`은 빈 값을 받지 않으므로 부르는 쪽이 그날을 건너뛴다. 종목이 200개보다 적으면 있는 만큼 준다.
- t일의 값은 t일까지의 마지막 `FEATURE_WINDOW`거래일에만 달려 있다. 백테스트는 그만큼만 넣어도 전체 기간을 넣은 학습과 똑같은 값을 얻는다. t일 뒤의 자료가 들어 있어도 읽지 않는다.
- `days`의 날이 `trading_days`에 없으면 `ValueError`, 인자의 타입이 틀리면 `TypeError`다.

### 4.2 통계량

t는 계산하는 날이다.

| 이름 | 식 |
| --- | --- |
| `return_126d_skip_21d` | `R(t−126, t−21)` |
| `return_21d` | `R(t−21, t)` |
| `volatility_60d` | t−59일부터 t일까지 거래가 있던 날 i의 일수익률 `R(i−1, i)`의 표본 표준편차(N−1로 나눔). 연환산하지 않는다. |
| `trading_value_60d` | t−59일부터 t일까지 `C(i) × 거래량(i)`의 합 ÷ 60. 원 단위다. |

- 거래가 없던 날의 일수익률은 0으로 넣지 않고 뺀다. 0을 넣으면 거래정지가 길수록 덜 위험한 종목으로 보이기 때문이다. 거래가 다시 시작된 날의 수익률은 정지 앞 가격에서 잰 값 하나다.
- 거래가 없던 날의 거래대금은 0으로 센다. 빠진 값을 채운 것이 아니라 그날 실제로 거래된 금액이다. 거래된 날만으로 평균을 내면 자주 멈추는 종목의 거래대금이 커 보인다.

### 4.3 종목군

t일의 종목군은 다음을 모두 채운 종목 가운데 `trading_value_60d`가 큰 200개다. 같으면 종목 코드 순서다.

1. 자산 종류가 주식이다.
2. t일에 거래가 있었다.
3. t−126일과 t−21일의 기준일이 있다. 상장한 지 약 6개월이 안 된 종목이 여기서 빠진다.
4. 변동성에 쓸 일수익률이 `MIN_DAILY_RETURNS`개 이상이다.

- 2~4로 거른 **뒤에** 200개를 고른다. 먼저 고르고 거르면 종목군이 날마다 200개보다 적게 되고, 예측 대상의 평균을 내는 종목과 모델이 보는 종목이 달라진다. 그 대신 거래대금이 큰 새 상장 종목은 처음 약 6개월 동안 종목군에 없다.
- 나중에 상장폐지된 종목도 그날 조건을 채웠으면 들어간다. 나중 일을 보고 빼지 않는다.
- t일에 거래가 없던 종목은 t일 가격이 없고 다음 날 살 수 있는지도 모르므로 뺀다. 보유하던 종목이 빠지면 정책은 그 종목의 비중을 낼 수 없고, 묶인 보유는 [백테스트 실행기](Backtest.md#52-run_backtest)가 다룬다.

## 5. 예측 대상

[roboframework.features.future](../../../src/roboframework/features/future.py)에 있다. **미래 자료를 쓴다.** 학습과 평가의 정답으로만 쓰고 모델의 입력으로 쓰지 않는다.

[compute_future_excess_returns](../../../src/roboframework/features/future.py#compute_future_excess_returns)`(trading_days: Sequence[date], series: Mapping[Instrument, DailySeries], universes: Mapping[date, Collection[Instrument]]) -> dict[date, dict[Instrument, float]]`

`universes`는 날짜별 종목군이다. `compute_features`의 결과를 그대로 넣을 수 있다. 날마다 종목군의 **모든** 종목에 값을 준다. 종목군이 빈 날은 빈 `dict`다.

- t일 종가에서 t+20일까지의 수익률: `G(t) = C(e) × F(t, e) ÷ C(t) − 1`. `e`는 t일부터 t+20일까지 가운데 거래가 있던 마지막 날이다. 여기에는 `MAX_STALE_DAYS`를 쓰지 않는다.
- 예측 대상: `G(t)`에서 그날 종목군 전체의 `G(t)` 단순 평균을 뺀 값. 그래서 하루의 값을 모두 더하면 0이다(`float` 오차 제외).
- **20거래일 안에 거래가 끊기거나 상장폐지된 종목도 빼지 않는다.** 마지막으로 거래된 가격에 남은 기간 동안 들고 있던 것으로 계산하고, 평균에도 넣는다. 빼면 살아남은 종목만 배우게 된다. 마지막 가격으로 평가하는 것은 [백테스트 실행기](Backtest.md#52-run_backtest)와 같다. 정리매매가 있었으면 그 하락이 값에 들어간다.
- t일 뒤에 거래가 한 번도 없었으면 `G(t)`는 0이다. 빠진 값을 채운 것이 아니라 t일 가격에 묶여 있었다는 뜻이고, 예측 대상은 0에서 평균을 뺀 값이다.
- t+20일이 `trading_days`에 없으면 `ValueError`다. 아직 정답이 없는 날을 짧은 기간의 수익률로 계산하거나 조용히 빼지 않기 위해서다. 부르는 쪽이 마지막 20거래일을 넣지 않는다.
- 종목군의 종목이 `series`에 없거나 t일에 거래가 없었으면 `ValueError`다.

가리지 못하는 것은 다음과 같다.

- 정리매매 없이 거래정지 상태로 상장폐지되면 실제 손실보다 좋게 나온다. 입력만으로는 합병처럼 값을 받는 폐지와 값이 없어지는 폐지를 구분할 수 없어 −100%로 두지 않았다.
- 거래정지가 t+20일 뒤에 풀리며 크게 내린 것은 들어가지 않는다. 더 뒤를 보면 학습과 검증 사이의 간격(`PREDICTION_DAYS`)을 넘는다.
- t일 종가에서 재지만 백테스트는 다음 날 시가에 산다. 그 사이의 움직임은 예측 대상에만 들어간다.

## 6. 정한 것과 다른 선택지

| 결정 | 다른 선택지 | 고른 이유 |
| --- | --- | --- |
| 통계량을 모두 계산할 수 있는 종목 가운데 상위 200개를 고른다([4.3](#43-종목군)). | 상위 200개를 먼저 고르고 계산할 수 없는 종목을 뺌 | 종목군, 모델의 입력, 평균을 내는 종목이 늘 같다. |
| 기준 가격은 20거래일까지만 거슬러 올라간다([3.2](#32-기준-가격과-수익률)). | 그날 거래가 꼭 있어야 함, 끝없이 거슬러 올라감 | 앞의 것은 분할로 사흘 멈춘 종목이 126거래일 뒤에 이유 없이 빠진다. 뒤의 것은 하루를 계산하는 데 전체 과거가 필요하고 학습과 백테스트의 값이 달라질 수 있다. |
| 일수익률이 60개 가운데 40개 이상이어야 한다([2.1](#21-기간-길이와-이름)). | 60개 모두, 2개 이상 | 며칠의 정지는 받고, 몇 개로 잰 변동성은 쓰지 않는다. 40은 3분의 2로 정한 값이며 데이터로 고른 것이 아니다. |
| 거래가 끊긴 종목의 예측 대상은 마지막 거래 가격으로 계산한다([5](#5-예측-대상)). | 빼기, −100%로 두기 | 빼면 살아남은 종목만 배우고, −100%는 합병과 일시 정지에서 틀리며 백테스트의 평가와 어긋난다. |

## 7. 테스트

단위 테스트는 `tests/unit/roboframework/features/` 아래에 둔다. 시세는 모두 가짜 자료다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [features/conftest](../../../tests/unit/roboframework/features/conftest.py) | 함께 쓰는 준비물: 거래일, 종목, 일별 자료를 만드는 함수 |
| [features/test_series](../../../tests/unit/roboframework/features/test_series.py) | [3. 입력과 가격](#3-입력과-가격): 값 검사, `float`로 바꾸기, 읽기 전용 |
| [features/test_past](../../../tests/unit/roboframework/features/test_past.py) | [4. 종목군과 통계량](#4-종목군과-통계량): 손으로 계산한 값, 분할, 미래 값을 바꿔도 같음, 마지막 147거래일만 넣어도 같음, 거래정지와 모자란 이력, 상장폐지된 종목, 종목 수와 순서, `Observation`에 넣기, 저장소와 백테스트를 가져오지 않음, 입력 오류 |
| [features/test_future](../../../tests/unit/roboframework/features/test_future.py) | [5. 예측 대상](#5-예측-대상): 손으로 계산한 값, 분할, 상장폐지와 거래정지, 정답이 없는 날, 입력 오류, 패키지 루트가 내보내지 않음 |
