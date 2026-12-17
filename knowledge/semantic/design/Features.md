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
| `PREDICTION_CALENDAR_DAYS` | 28 | 예측 기간의 달력 날짜 수(한 주를 5거래일로 본다). 무위험 수익률과 설명서의 보유 주기에 쓴다. |
| `MAX_STALE_DAYS` | 20 | [기준 가격](#32-기준-가격과-수익률)으로 거슬러 올라갈 수 있는 거래일 수 |
| `MIN_DAILY_RETURNS` | 40 | 변동성을 계산하는 데 필요한 일수익률의 최소 개수 |
| `FEATURE_WINDOW` | 147 | 하루의 통계량이 쓰는 거래일 수(그날 포함). 가장 긴 창 + `MAX_STALE_DAYS` + 1로 계산한다. |

- 통계량 이름은 `MOMENTUM_FEATURE`(`return_126d_skip_21d`), `RECENT_RETURN_FEATURE`(`return_21d`), `VOLATILITY_FEATURE`(`volatility_60d`), `TRADING_VALUE_FEATURE`(`trading_value_60d`)이고, `FEATURE_NAMES`는 이 순서의 튜플이다. 종목마다 값이 같은 통계량은 `UNIVERSE_RETURN_FEATURE`(`universe_return_126d`)와 `RISK_FREE_FEATURE`(`risk_free_return_20d`)이고 `FEATURE_NAMES`에 넣지 않는다. 예측 대상 이름은 종목군 평균과의 차이가 `PREDICTION_NAME`(`forward_excess_return_20d`), 무위험 수익률과의 차이가 `RISK_PREMIUM_NAME`(`forward_risk_premium_20d`)이다.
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

[compute_features](../../../src/roboframework/features/past.py#compute_features)`(trading_days: Sequence[date], series: Mapping[Instrument, DailySeries], days: Iterable[date], *, rates: Mapping[date, Decimal] | None = None) -> dict[date, dict[Instrument, dict[str, float]]]`

`days`의 날마다 종목군을 고르고 종목군의 통계량을 계산한다. 결과의 키는 `days`의 날짜이고, 하루의 값은 평균 거래대금이 큰 순서의 종목별 통계량이다. **하루의 값의 키가 그날의 종목군이다.** 하루의 값은 `Observation(as_of=…, features=…)`의 `features`에 그대로 넣는다.

- 종목군에 들 수 있는 종목이 없는 날(자료의 처음 몇 달)은 빈 `dict`다. `Observation`은 빈 값을 받지 않으므로 부르는 쪽이 그날을 건너뛴다. 종목이 200개보다 적으면 있는 만큼 준다.
- t일의 값은 t일까지의 마지막 `FEATURE_WINDOW`거래일에만 달려 있다. 백테스트는 그만큼만 넣어도 전체 기간을 넣은 학습과 똑같은 값을 얻는다. t일 뒤의 자료가 들어 있어도 읽지 않는다.
- `rates`는 거래일별 무위험 금리(연이율 %, 예: `Decimal("3.42")`)다. 주면 통계량에 `risk_free_return_20d`가 들어간다. 주지 않으면 그 통계량이 **없고**, 그것이 필요한 모델은 [입력 검사](Models.md#52-입력-검사)에서 `ValueError`를 낸다. 0으로 채우지 않는다. `days`의 날의 값만 읽으므로 그 뒤의 금리는 결과에 영향을 주지 않는다. `days`의 날에 값이 없으면 `ValueError`, `Decimal`이 아니면 `TypeError`다. 금리는 0이나 음수일 수 있다.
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

다음 둘은 그날 종목군의 모든 종목에 같은 값으로 들어간다. 종목이 아니라 시장 전체의 상태라서다. 모델의 입력 타입을 바꾸지 않고 넣기 위해 종목마다 되풀이한다.

| 이름 | 식 |
| --- | --- |
| `universe_return_126d` | t일 종목군 종목들의 `R(t−126, t)`의 단순 평균. 최근 1개월을 빼지 않는다. |
| `risk_free_return_20d` | t일에 알려진 연이율(%) ÷ 100 × 28 ÷ 365. 예측 기간 20거래일 동안 무위험 자산으로 얻는 수익률이다. `rates`를 줄 때만 있다. |

- `universe_return_126d`는 **지금** 종목군에 든 종목의 과거 수익률이라, 최근에 올라 거래대금이 커진 종목이 많아 시장 지수보다 높게 나온다. 학습과 예측에서 똑같이 치우치므로 모델의 입력으로는 쓸 수 있지만, 시장의 실제 수익률로 읽지 않는다.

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

[compute_future_returns](../../../src/roboframework/features/future.py#compute_future_returns)는 같은 인자를 받아 평균을 빼지 않은 `G(t)`를 준다. 종목군 평균의 예측을 배우고 재는 데 쓴다. [to_excess_returns](../../../src/roboframework/features/future.py#to_excess_returns)`(returns)`는 그 결과에서 날마다 평균을 뺀다.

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
| [features/test_past](../../../tests/unit/roboframework/features/test_past.py) | [4. 종목군과 통계량](#4-종목군과-통계량): 손으로 계산한 값, 분할, 미래 값을 바꿔도 같음, 마지막 147거래일만 넣어도 같음, 거래정지와 모자란 이력, 상장폐지된 종목, 종목 수와 순서, 종목군 전체의 수익률과 무위험 수익률, 금리의 검사, `Observation`에 넣기, 저장소와 백테스트를 가져오지 않음, 입력 오류 |
| [features/test_future](../../../tests/unit/roboframework/features/test_future.py) | [5. 예측 대상](#5-예측-대상): 손으로 계산한 값, 분할, 상장폐지와 거래정지, 정답이 없는 날, 입력 오류, 패키지 루트가 내보내지 않음 |

## 8. 통계량과 예측 대상을 바꾸고 더하기

모델 에이전트가 종목군, 통계량, 예측 대상을 실험마다 바꾸게 하는 틀이다. [투자 모델 설계 11절](Models.md#11-실험과-자기-개선)의 일부다. 1~5절의 함수는 상수로 고정된 옛 길이고, backtest가 새 틀로 바꾼 뒤에 없앤다. 값의 뜻과 식은 두 길이 같다.

### 8.1 통계량

실험 파일은 통계량을 이름과 설정값으로 고른다. 기본 제공 부품은 [roboframework.features.builtin_parts](../../../src/roboframework/features/builtin_parts.py)에 있다. 열 이름은 설정값에서 만든다. 그래서 지금의 이름이 그대로 나온다.

| 부품 | 설정값 | 열 이름의 예 |
| --- | --- | --- |
| `momentum`([Momentum](../../../src/roboframework/features/builtin_parts.py#Momentum)) | `days`, `skip_days` | `return_126d_skip_21d`, `return_21d` |
| `volatility`([Volatility](../../../src/roboframework/features/builtin_parts.py#Volatility)) | `days` | `volatility_60d` |
| `trading_value`([TradingValue](../../../src/roboframework/features/builtin_parts.py#TradingValue)) | `days` | `trading_value_60d` |
| `universe_return`([UniverseReturn](../../../src/roboframework/features/builtin_parts.py#UniverseReturn))(종목군 전체) | `days` | `universe_return_126d` |

**부품의 공통 모양** [Part](../../../src/roboframework/features/parts.py#Part): `kind`([PartKind](../../../src/roboframework/features/parts.py#PartKind): 종목군, 통계량, 예측 대상, 모델 구조), `name`, `revision`(판), `parameters`(설정값마다의 [ParameterSpec](../../../src/roboframework/features/parts.py#ParameterSpec)), `data`(쓰는 자료의 종류 [DataKind](../../../src/roboframework/features/parts.py#DataKind). 실험 파일에는 적지 않고 여기서 저절로 나온다). `normalize(params)`는 설정값을 [하나로 맞추고](Models.md#112-실험-파일) 틀리면 `ValueError`다. 여러 설정값 사이의 조건은 `check_params(params)`가 본다.

통계량([Feature](../../../src/roboframework/features/parts.py#Feature))은 둘 가운데 하나를 채워 더한다. 둘 다 `column(params)`(열 이름)와 `window(params)`(그날을 포함해 필요한 거래일 수)가 있다.

- [StockFeature](../../../src/roboframework/features/parts.py#StockFeature)(종목마다): `compute(history, params) -> float | None`. 계산할 수 없으면 `None`이고 0으로 채우지 않는다.
- [UniverseFeature](../../../src/roboframework/features/parts.py#UniverseFeature)(종목군 전체): `compute(histories, params) -> float`. 그날 종목군의 모든 종목의 것을 받아 값 하나를 낸다. `is_ready(history, params) -> bool`은 그 종목을 계산에 넣을 수 있는지다. 넣을 수 없는 종목은 종목군에 들지 않는다.

부품이 받는 [StockHistory](../../../src/roboframework/features/history.py#StockHistory)는 종목 하나의 마지막 `window`거래일이다. 종목 코드와 날짜는 없다. 날은 "며칠 전"으로만 가리키고, 그날 뒤나 `window`보다 앞을 물으면 `ValueError`다.

| 이름 | 뜻 |
| --- | --- |
| `window` | 볼 수 있는 거래일 수 |
| `closes` | 이른 날부터의 종가. 분할을 반영하고 그날 종가를 1로 맞춘 값이며, 거래가 없던 날은 `None` |
| `trading_values` | 이른 날부터의 거래대금. 거래가 없던 날은 0 |
| `return_between(start, end)` | `start`일 전부터 `end`일 전까지의 수익률. 두 날 모두 [기준 가격](#32-기준-가격과-수익률)을 쓰고, 없으면 `None` |
| `daily_returns(days)` | 마지막 `days`일 가운데 계산할 수 있는 일수익률. 이른 날부터 |

- 종목마다의 전체 자료와 미리 구한 일수익률은 [StockTrack](../../../src/roboframework/features/history.py#StockTrack)이 들고, `StockHistory`는 그 위의 창이다.
- 기준 가격은 20거래일(`MAX_STALE_DAYS`) 앞까지 찾으므로, `n`일 전의 기준 가격을 쓰려면 `window`가 `n + 21` 이상이어야 한다. 모자라면 `ValueError`다. 그래서 `momentum`의 창은 `days + 21`, `volatility`는 `days + 21`, `trading_value`는 `days`다.
- `closes`와 `trading_values`는 자료가 시작하기 전의 날을 각각 `None`과 0으로 채워 늘 `window`개다. 부르는 쪽이 `window`거래일을 다 주면 생기지 않는다.
- `volatility`는 `days`의 3분의 2(올림) 이상 일수익률이 있어야 한다. 60일이면 지금의 40개와 같다.
- 검토한 부품은 실수로 미래를 볼 수 없다. 앞서 본 값을 기억하거나 안쪽 값을 억지로 꺼내는 코드까지 막는 것은 아니다([투자 모델 설계 11.5절](Models.md#115-미래-자료를-막는-방법)). 격리 실행(M5-T2)에서는 이 값만 잘라 보낸다.
- 무위험 수익률은 통계량 목록에 적지 않는다. 예측을 매매용으로 바꿀 때 늘 필요하므로 실행기가 `risk_free_return_<H>d` 열로 넣는다.

**부품 목록.** [find_part](../../../src/roboframework/features/parts.py#find_part)`(kind, name)`은 등록된 부품을 주고 없으면 `ValueError`다. [register_part](../../../src/roboframework/features/parts.py#register_part)`(part)`는 목록에 넣고, 같은 종류에 같은 이름이 있으면 `ValueError`다. 새 부품은 [자동 검사](#84-자동-검사)를 거치는 [add_part](../../../src/roboframework/models/part_checks.py#add_part)로 더한다.

### 8.2 종목군

지금의 규칙([4.3](#43-종목군))이 부품 `top_trading_value`([TopTradingValue](../../../src/roboframework/features/builtin_parts.py#TopTradingValue))다. 설정값은 `size`와 `days`다. "통계량을 모두 계산할 수 있는 종목 가운데 상위"라는 규칙은 그대로다. 그래서 통계량을 바꾸면 종목군도 조금 바뀐다.

지금은 모든 종목의 통계량 조건을 먼저 보지만, 부품이 늘면 2,800종목을 날마다 다 계산하게 된다. 새 길은 거래대금이 큰 순서로 내려가며 계산하고 `size`개가 차면 멈춘다. 결과가 같고 계산은 약 200종목으로 준다.

새 종목군 규칙은 [UniverseRule](../../../src/roboframework/features/parts.py#UniverseRule)을 채운다: `window(params)`, `size(params)`(고를 종목 수), `score(history, params) -> float | None`(클수록 먼저. `None`이면 뺀다). 점수가 같으면 종목 코드 순이고, 그날 거래가 없던 종목은 묻기 전에 뺀다.

[compute_selected_features](../../../src/roboframework/features/selected.py#compute_selected_features)`(trading_days, series, days, *, universe, features, horizon_days, rates=None)`이 고른 부품([PartChoice](../../../src/roboframework/features/parts.py#PartChoice))으로 날마다의 종목군과 통계량을 계산한다. 결과의 모양은 [compute_features](#41-compute_features)와 같다. `rates`를 주면 무위험 수익률의 열이 든다.

### 8.3 예측 대상

| 부품 | 정답 | 매매 |
| --- | --- | --- |
| `forward_return`([ForwardReturn](../../../src/roboframework/features/builtin_parts.py#ForwardReturn))(`horizon_days`) | 앞으로의 수익률 | 된다. 예측에서 무위험 수익률을 뺀다. |
| `forward_excess_return`([ForwardExcessReturn](../../../src/roboframework/features/builtin_parts.py#ForwardExcessReturn))(`horizon_days`) | 종목군 평균과의 차이 | 안 된다. 순위 상관만 잰다. 무위험 자산보다 나은지 알 수 없기 때문이다. |

새 예측 대상은 [Target](../../../src/roboframework/features/parts.py#Target)을 채운 부품으로 더한다. `horizon_days(params)`(예측 기간), `prediction_name(params)`(정답의 이름), `is_tradable`(매매할 수 있으면 참)과 다음 둘이다. 예를 들어 변동성으로 나눈 수익률은 이렇게 들어간다.

- `label(returns, day, params) -> 줄마다의 정답`(`day`는 [FeatureDay](Models.md#113-모델-구조를-더하기)): 실행기가 계산한 앞으로의 수익률과 그날의 통계량으로 정답을 만든다. 미래 자료를 쓰는 곳은 실행기가 계산한 수익률 하나뿐이다. 거래가 끊긴 종목을 빼지 않는 규칙([5](#5-예측-대상))도 실행기가 지킨다. 변동성 예: 수익률 ÷ 변동성. 종목별 열의 값은 `day.stock_column(이름)`으로 꺼낸다. 정답은 학습과 채점 때만 계산하고 예측 단계에는 넘기지 않는다.
- `to_returns(predictions, day, params) -> 줄마다의 예상 수익률`: 예측을 예상 수익률로 되돌린다. 그날까지의 통계량만 받는다. 변동성 예: 예측 × 변동성. 되돌릴 수 없으면 `is_tradable`이 거짓이고, 그런 실험은 매매와 홀드아웃 평가를 하지 않는다.
- `required_features(params) -> tuple[PartChoice, ...]`: 꼭 있어야 하는 통계량. 변동성 예라면 설정값 `volatility_days`로 고른 `volatility`다. 실험이 이 통계량을 고르지 않았으면 `Experiment`를 만들 때 `ValueError`다. 시세를 읽기 전에 알기 위해서다. 기본값은 없음이고, 모델 구조도 같은 방법으로 밝힌다. 둘의 공통 추상 클래스가 [TablePart](../../../src/roboframework/features/parts.py#TablePart)다.
- `to_returns`가 틀리면 무위험 자산보다 나은 것만 사는 원칙이 깨지므로, 에이전트가 만든 것이라도 사람이 검토한 뒤에만 매매에 쓴다.

5일 안의 최고가처럼 앞으로의 수익률 하나로 만들 수 없는 정답은 이 틀에 들어가지 않는다. 필요해지면 실행기가 주는 미래 값을 사람이 늘린다.

### 8.4 자동 검사

부품을 등록하기 전에 실행기가 가짜 자료로 검사한다. 모델 구조도 함께 검사한다. 검사는 실수를 잡는 장치이고, 검사받는 줄 알고 다르게 행동하는 코드는 찾지 못한다.

- 그날 뒤의 자료를 바꾸거나 없애도 통계량이 같다.
- `window`거래일만 준 값과 전체를 준 값이 같다. 창을 짧게 속이면 여기서 드러난다.
- 같은 입력에 같은 값이고, 값은 유한한 수이거나 `None`이다.
- **부르는 순서를 바꾸거나 새로 시작해도 같은 값이다.** 날짜 순서로, 거꾸로, 섞어서, 하루만 새 프로세스에서 부른 값이 모두 같다. 본 값을 기억하는 부품은 여기서 드러난다.
- 종목의 순서를 바꿔도 종목마다의 값이 같다.
- 분할이 있어도 값이 뛰지 않는다.
- 예측 대상: 매매할 수 있으면 `label`로 만든 정답을 `to_returns`로 되돌린 값이 처음의 수익률과 같다.
- 모델 구조: 같은 자료와 씨앗이면 같은 모델이고, 저장하고 새로 읽은 모델의 예측이 같고, 시간 한도를 지킨다. 한도는 끝난 뒤에 잰다. 멈추지 않는 코드를 끊는 일은 격리 실행이 한다.
- 예측 대상과 모델 구조의 가짜 자료에는 부품이 `required_features`로 밝힌 열이 든다. 값은 가짜 시세로 그 통계량을 실제로 계산한 것에서 뽑는다.
- 부품의 소스 파일이 다음을 지킨다.
  - 가져오는 모듈이 [허락한 것](Models.md#114-부품의-판과-코드)뿐이다.
  - 이 프로젝트의 것은 `from roboframework.features import …`과 `from roboframework.models import …`로만, 부품을 만드는 데 쓰는 이름만 가져온다. 안쪽 모듈이나 저장 함수를 가져오면 그것을 거쳐 파일에 닿는다. 이 저장소의 기본 제공 부품은 패키지 안에 있어 맨 위에서 가져올 수 없으므로, 정해 둔 계산 모듈만 상대 경로로 가져온다.
  - 밑줄로 시작하는 속성은 `self`와 `cls`의 것만 쓴다(`super().__init__`은 된다). `history`의 안쪽 값을 꺼내 그날 뒤를 보는 길을 막는다.
  - `open`, `eval`, `exec`, `compile`, `__import__`, `getattr`, `setattr`, `vars`, `globals`, `locals`를 쓰지 않는다.

`add_part(part, examples, time_limit=60.0)`가 검사하고 통과하면 등록한다. `examples`는 검사에 쓸 설정값 하나 이상이다. 어기면 [PartCheckError](../../../src/roboframework/models/part_checks.py#PartCheckError)이고 등록하지 않는다. 검사만 하려면 [check_part](../../../src/roboframework/models/part_checks.py#check_part)를 부른다. 새 프로세스에서도 불러야 하므로 부품은 가져올 수 있는 모듈의 최상위 클래스여야 한다.

**이 저장소에 부품을 넣을 때**는 모듈의 끝에서 `register_part`를 부르고, 패키지의 `__init__.py`에 그 모듈을 가져오는 한 줄을 더한다. 이 줄이 없으면 등록되지 않아 실험 파일이 부품을 찾지 못한다. `add_part`는 검사가 느려 가져올 때마다 부르지 않고, 대신 `check_part`를 단위 테스트에 더한다.

### 8.5 필요한 변경

- 예측 기간에서 나오는 이름과 길이는 [risk_premium_name](../../../src/roboframework/features/windows.py#risk_premium_name), [risk_free_name](../../../src/roboframework/features/windows.py#risk_free_name), [calendar_days](../../../src/roboframework/features/windows.py#calendar_days)가 계산한다.
- `windows.py`의 길이와 종목 수 상수가 부품의 설정값이 된다. `MAX_STALE_DAYS`(20)와 `MIN_DAILY_RETURNS`의 비율(3분의 2)은 자료를 다루는 규칙이라 고정으로 남긴다.
- `FEATURE_WINDOW`는 쓴 통계량과 종목군의 `window` 가운데 가장 긴 것으로 계산하고, `PREDICTION_DAYS`는 예측 대상의 `horizon_days`가 된다. 무위험 수익률의 달력 날짜도 여기서 계산한다.
- 종목군과 통계량 목록을 받는 `compute_selected_features`를 새로 둔다. `compute_future_returns`는 `horizon_days`를 받는다(기본값은 지금의 20).
- 지금의 설정으로 만든 부품이 1~5절의 값과 같은지 테스트한다. 값은 상대 오차 10⁻⁹(0 가까이에서는 절대 오차 10⁻¹²) 안에서, 종목군은 완전히 같아야 한다.

### 8.6 테스트

| 테스트 | 확인하는 것 |
| --- | --- |
| [features/test_parts](../../../tests/unit/roboframework/features/test_parts.py) | [8.1](#81-통계량), [8.3](#83-예측-대상): 설정값 맞추기, 부품 목록, 창 밖을 볼 수 없음, 예측 대상의 값 |
| [features/test_selected](../../../tests/unit/roboframework/features/test_selected.py) | [8.2](#82-종목군), [8.5](#85-필요한-변경): 옛 계산과 같은 종목군과 값, 마지막 창만 넣어도 같음, 예측 기간 |
| [models/test_part_checks](../../../tests/unit/roboframework/models/test_part_checks.py) | [8.4](#84-자동-검사): 기본 제공 부품의 통과, 기억하거나 미래를 보거나 금지한 모듈을 쓰는 부품을 찾아냄, 통과한 것만 등록 |

### 8.7 여러 날의 흐름

[작은 CNN](Models.md#124-작은-cnn)이 받을 새 통계량의 모양이다. **아직 만들지 않은 안이다.** `SequenceFeature`는 종목마다 숫자 하나가 아니라 길이가 정해진 묶음을 낸다.

- `length(params)`(묶음의 길이)와 `compute(history, params) -> Sequence[float] | None`을 채운다. `column(params)`와 `window(params)`는 다른 통계량과 같다. 길이가 다르거나 유한하지 않은 값이 있으면 오류다.
- 첫 부품은 `price_path`와 `trading_value_path`다. 기간의 3분의 2 이상 거래가 있어야 하고, 모자라면 `None`이라 그 종목은 종목군에서 빠진다.
- 값은 단정밀도의 읽기 전용 묶음으로 담는다.
