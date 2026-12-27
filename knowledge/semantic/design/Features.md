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
├── formula_text.py   # 식을 읽고 하나로 맞추기
├── formula_values.py # 식의 값 계산
├── market_track.py   # 종목 사이의 순위가 든 식의 계산
├── sequence.py       # 여러 날의 흐름을 담는 값
├── pairs.py          # 순위 점수와 알파 쌍의 값(8.9)
├── market_view.py    # 장세 지표가 쓰는 시장 전체의 요약 값(10)
├── tool_columns.py   # 격리 안에서 계산한 값을 담은 열 파일과 그것을 읽는 부품(13)
├── regime_parts.py   # 장세 지표와 종목 지표와 곱한 값(10)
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

[DailySeries](../../../src/roboframework/features/series.py#DailySeries)`(*, days, closes, volumes, share_factors, opens=None, highs=None, lows=None)`는 종목 하나의 일별 자료다. 인자는 길이가 같은 순서열이고 같은 자리가 같은 날이다. 튜플로 복사해 담고 만든 뒤 바꿀 수 없다.

| 인자 | 항목의 타입 | 뜻 |
| --- | --- | --- |
| `days` | `date` | 날짜. 이른 날부터 겹치지 않고 늘어난다. |
| `closes` | `Decimal \| None` | 정규장 **원주가** 종가. 거래가 없던 날은 `None` |
| `volumes` | `Decimal \| None` | 거래량. 거래가 없던 날은 `None` |
| `share_factors` | `Fraction` | [주식 수 배율](Backtest.md#42-dailyquote와-주식-수-배율). 사건이 없으면 1. 거래가 없던 날에도 줄 수 있다. |
| `opens`, `highs`, `lows` | `Decimal \| None` | 정규장 **원주가** 시가, 고가, 저가. 거래가 없던 날은 `None`. 셋을 모두 주거나 모두 주지 않는다. 이것을 쓰는 [식](#9-식으로-적는-통계량)이 있을 때만 필요하다. |

- `float`로 바꿔 담는다. 시가·고가·저가를 주지 않았으면 세 속성은 `None`이다.
- 시가·고가·저가는 종가와 같은 날에만 있어야 하고 `저가 ≤ 시가, 종가 ≤ 고가`여야 한다. 셋 가운데 일부만 주거나 이를 어기면 `ValueError`다.
- 타입이 틀리면 `TypeError`. 길이가 다르거나, 날짜가 늘어나지 않거나, 종가와 거래량 가운데 하나만 `None`이거나, 값이 0 이하이면 `ValueError`다. 거래가 없던 날을 앞 종가와 거래량 0으로 채운 자료가 섞이지 않게 하기 위해서다.
- 거래가 없던 날은 행을 빼도 되고 `None`으로 넣어도 된다. 계산 결과는 같다. 다만 배율이 1이 아닌 날은 거래가 없었어도 행을 넣어야 한다.
- **시세를 받지 못한 날과 거래가 없던 날을 구분하지 못한다.** 받지 못한 날이 남은 기간은 부르는 쪽이 넣지 않는다.
- **검사를 마친 값으로 만드는 비공개 길**(E611, [Rust 확장 모듈 설계 5.2절](Native.md#52-window)): `DailySeries._from_window(window, *, trading_days, share_factors=None)`. 엔진 안에서만 쓴다(backtest의 `QuoteHistory`).
  - `window`는 `QuoteColumns.window`가 내는 한 열 `(열 번호, 행, 종가, 거래량, 시가, 고가, 저가)` 그대로다. 열 번호는 쓰지 않는다(종목과 짝짓는 일은 부르는 쪽). 행은 날 번호의 튜플이고, 다섯 값은 행마다 하나인 `float | None` 튜플이거나 시가·고가·저가가 통째로 `None`이다.
  - `trading_days`는 날 번호로 가리키는 시장의 거래일(`trading_days[i]`가 i번째 날), `share_factors`는 배율이 1이 아닌 날 번호마다의 `Fraction`이다. 없는 날은 1이다.
  - `window`가 이미 [같은 검사](Native.md#52-window)를 했으므로 값을 다시 바꾸거나 검사하지 않고 그대로 담는다. 배율만 `Fraction`이고 0보다 큰지 본다(틀리면 `TypeError`, `ValueError`). 행이 늘어나지 않거나 거래일의 범위 밖이면 그대로 받아 쓰므로 부르는 쪽이 지킨다.
  - 같은 시세면 위 생성자로 만든 것과 같은 객체(`==`)다. 공개 생성자와 그 검사는 바뀌지 않는다.
- **검사한 행의 값과 맞춘 결과를 함께 받는 비공개 길**(E632, E644, [Rust 확장 모듈 설계 6.5절](Native.md#65-quotecolumnswindow_aligned)): `DailySeries._from_window_aligned(item, *, trading_days, first, stop, max_stale_days, share_factors=None)`. 엔진 안에서만 쓴다(backtest의 `QuoteHistory`).
  - `item`은 `QuoteColumns.window_aligned(first, stop, max_stale_days=…, full_bars=…)`이 내는 한 열의 16개 값 그대로다. 앞의 7개(`window`의 항목)는 `_from_window`에 그대로 넘기고, 뒤의 9개(종가, 거래량, 거래대금, 마지막 거래일, 배율 바뀐 날, 일수익률, 시가, 고가, 저가를 `[first, stop)`에 맞춘 것)는 맞춘 결과로 든다. 행의 값을 다시 고르거나 검사하지 않는다. `trading_days`, `share_factors`는 `_from_window`와 같고, `first`, `stop`, `max_stale_days`는 `window_aligned`에 준 값이다.
  - 그래서 `_from_window`나 공개 생성자로 만든 것과 같은 객체(`==`)다.
  - 맞춘 9개 값은 **그것을 맞춘 거래일 목록**(`trading_days[first:stop]`)과 `max_stale_days`와 함께 비공개로 든다. 비교(`==`)와 표시에는 들지 않는다.
  - **쓰는 규칙.** [align_all](#31-dailyseries)은 든 결과의 거래일 목록이 받은 `Calendar`의 거래일과 같고(같은 객체이거나 값이 같음), `max_stale_days`가 `MAX_STALE_DAYS`이고, 배율 바뀐 날이 `share_factors`의 1이 아닌 행과 같을 때만 그 값으로 `AlignedSeries`를 만들고 다시 계산하지 않는다. 그때 `AlignedSeries`는 일수익률도 들고, [StockTrack](#81-통계량)이 그것을 그대로 쓴다. 하나라도 다르면 지금처럼 계산한다. 공개 생성자로 만든 `DailySeries`는 들고 있지 않으므로 지금과 똑같다.
  - 쓸 때와 계산할 때 `AlignedSeries`의 값과 `StockTrack.returns`는 비트까지 같다. Rust와 대체 구현 둘 다 테스트한다([features/test_prealigned](../../../tests/unit/roboframework/features/test_prealigned.py)의 [TestPrealigned](../../../tests/unit/roboframework/features/test_prealigned.py#TestPrealigned)).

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
| `risk_free_return_20d` | t일에 알려진 연이율(%) ÷ 100 × 28 ÷ 365. 예측 기간 20거래일 동안 무위험 자산으로 얻는 수익률이다. `rates`를 줄 때만 있다. 다른 기간은 [8.5](#85-필요한-변경)의 식을 쓴다. |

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
- **20거래일 안에 거래가 끊기거나 상장폐지된 종목도 빼지 않는다.** 마지막으로 거래된 가격에 남은 기간 동안 들고 있던 것으로 계산하고, 평균에도 넣는다. 빼면 살아남은 종목만 배우게 된다. 정리매매가 있었으면 그 하락이 값에 들어간다. [백테스트 실행기](Backtest.md#522-상장폐지된-보유)도 폐지된 보유를 마지막 가격으로 현금으로 바꾸므로 값은 같다. 다만 실행기는 마지막 거래 뒤 40거래일을 넘게 정지된 채 폐지되면 0으로 두고, 긴 정지 뒤 다섯 배 넘게 뛴 가격을 자른다. 예측 대상은 둘 다 하지 않는다(R71).
- t일 뒤에 거래가 한 번도 없었으면 `G(t)`는 0이다. 빠진 값을 채운 것이 아니라 t일 가격에 묶여 있었다는 뜻이고, 예측 대상은 0에서 평균을 뺀 값이다.
- t+20일이 `trading_days`에 없으면 `ValueError`다. 아직 정답이 없는 날을 짧은 기간의 수익률로 계산하거나 조용히 빼지 않기 위해서다. 부르는 쪽이 마지막 20거래일을 넣지 않는다.
- 종목군의 종목이 `series`에 없거나 t일에 거래가 없었으면 `ValueError`다.

가리지 못하는 것은 다음과 같다.

- 정리매매 없이 거래정지 상태로 상장폐지되면 실제 손실보다 좋게 나온다. 입력만으로는 합병처럼 값을 받는 폐지와 값이 없어지는 폐지를 구분할 수 없어 −100%로 두지 않았다.
- 거래정지가 t+20일 뒤에 풀리며 크게 내린 것은 들어가지 않는다. 더 뒤를 보면 학습과 검증 사이의 간격(`PREDICTION_DAYS`)을 넘는다.
- t일 종가에서 재지만 백테스트는 다음 날 시가에 산다. 그 사이의 움직임은 예측 대상에만 들어간다. 예측 기간이 짧으면 이 하룻밤이 정답의 큰 몫이라 [5.1](#51-다음-날-시가에서-재는-예측-대상)을 쓴다.

### 5.1 다음 날 시가에서 재는 예측 대상

[compute_future_open_returns](../../../src/roboframework/features/future.py#compute_future_open_returns)`(trading_days, series, universes, *, horizon_days)`는 실제로 사고팔 수 있는 가격으로 잰 앞으로의 수익률을 준다(E439). t일 장이 끝난 뒤 예측하고, t+1일 시가에 사서 t+1+H일 시가에 판다. `O(i)`는 i일의 원주가 시가, `b = t+1`, `s = t+1+H`다.

`G(t) = O(s) × F(b, s) ÷ O(b) − 1`

들고 있는 날은 H일이지만 정답을 알려면 t일 뒤로 **H+1거래일**이 필요하다. 둘을 나눠 쓰는 곳은 [투자 모델 설계 15.1절](Models.md#151-들고-있는-날과-정답까지의-날)에 있다. 종목군의 모든 종목에 값을 주는 규칙은 위와 같다.

| 경우 | 값 | 이유 |
| --- | --- | --- |
| b일에 거래가 없음 | 0 | 살 수 없어 그 몫이 현금으로 남는다. [백테스트 실행기](Backtest.md#52-run_backtest)도 현금으로 두고 나중에 따로 사지 않는다. |
| b일에 상한가로 잠김 | 0 | 사려 해도 체결되지 않는다. 그 뒤의 상승을 정답으로 주면, 살 수 없는 종목을 고르도록 배운다. |
| s일에 거래가 없거나 그 전에 끊김 | b일부터 s일까지 가운데 마지막으로 거래된 날의 **종가**까지의 수익률 | 그 가격에 묶인 채 평가된다. 정리매매의 하락이 들어간다. |
| b일에 분할 | 값에 영향 없음 | 배율은 장이 열리기 전에 적용되어 `O(b)`가 이미 새 주식 수의 가격이다. |
| b일 뒤 s일까지(s일 포함) 분할 | `F(b, s)`로 이음 | 산 1주가 몇 주가 되었는지를 곱한다. |

- **살 수 없던 종목을 빼지 않고 0으로 둔다.** t일에는 다음 날 살 수 없을지 모르므로, 빼면 모델이 고를 때와 다른 종목으로 배우고 채점한다. 0은 "사려 했지만 돈이 그대로 남았다"는 뜻이다.
- **상한가로 잠긴 날**은 시가, 고가, 저가가 모두 같고 전날 종가보다 29% 이상 오른 날이다(분할은 배율로 맞춘다). 가격 제한은 30%([KRX](https://global.krx.co.kr/contents/GLB/06/0602/0602010201/GLB0602010201T5.jsp))지만 호가 단위로 내려 30%보다 조금 낮다. 호가 단위 표는 해마다 바뀔 수 있어 넣지 않고 29%로 잡는다. 장중에 한 번이라도 다른 가격에 거래되었으면 시가에 산 것으로 본다.
- 시가·고가·저가가 없는 자료면 `ValueError`다. 이 예측 대상을 고른 실험은 `Experiment.uses_full_bars`가 참이라 시세에 그 값이 든다.
- t+1+H일이 `trading_days`에 없으면 `ValueError`다. 부르는 쪽이 마지막 H+1거래일을 넣지 않는다.

가리지 못하는 것은 다음과 같다.

- 파는 날 하한가로 잠겨 팔 수 없던 종목도 그 시가에 판 것으로 잰다. 언제 팔렸는지 보려면 정답에 필요한 날이 늘어난다. [백테스트 실행기](Backtest.md#52-run_backtest)는 이런 종목을 팔지 못하고 풀린 첫날 시가에 판다. 그 사이에 더 내리면 정답이 백테스트보다 좋게 나온다. 상한가로 잠긴 종목은 둘 다 같은 규칙으로 사지 못한 것으로 본다.
- 시가에 상한가였다가 장중에 풀린 날은 시가에 산 것으로 보지만 일부만 체결될 수 있다. 호가와 잔량이 없어 알 수 없다.

## 6. 정한 것과 다른 선택지

| 결정 | 다른 선택지 | 고른 이유 |
| --- | --- | --- |
| 통계량을 모두 계산할 수 있는 종목 가운데 상위 200개를 고른다([4.3](#43-종목군)). | 상위 200개를 먼저 고르고 계산할 수 없는 종목을 뺌 | 종목군, 모델의 입력, 평균을 내는 종목이 늘 같다. |
| 기준 가격은 20거래일까지만 거슬러 올라간다([3.2](#32-기준-가격과-수익률)). | 그날 거래가 꼭 있어야 함, 끝없이 거슬러 올라감 | 앞의 것은 분할로 사흘 멈춘 종목이 126거래일 뒤에 이유 없이 빠진다. 뒤의 것은 하루를 계산하는 데 전체 과거가 필요하고 학습과 백테스트의 값이 달라질 수 있다. |
| 일수익률이 60개 가운데 40개 이상이어야 한다([2.1](#21-기간-길이와-이름)). | 60개 모두, 2개 이상 | 며칠의 정지는 받고, 몇 개로 잰 변동성은 쓰지 않는다. 40은 3분의 2로 정한 값이며 데이터로 고른 것이 아니다. |
| 다음 날 살 수 없던 종목의 정답은 0이다([5.1](#51-다음-날-시가에서-재는-예측-대상)). | 빼기, 처음 살 수 있는 날의 시가에서 재기 | 빼면 그날 알 수 없던 일로 종목을 고르게 된다. 늦게 사는 것으로 재면 들고 있는 날이 종목마다 달라지고 백테스트와 어긋난다. |
| 거래가 끊긴 종목의 예측 대상은 마지막 거래 가격으로 계산한다([5](#5-예측-대상)). | 빼기, −100%로 두기 | 빼면 살아남은 종목만 배우고, −100%는 합병과 일시 정지에서 틀리며 백테스트의 평가와 어긋난다. |

## 7. 테스트

단위 테스트는 `tests/unit/roboframework/features/` 아래에 둔다. 시세는 모두 가짜 자료다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [features/conftest](../../../tests/unit/roboframework/features/conftest.py) | 함께 쓰는 준비물: 거래일, 종목, 일별 자료를 만드는 함수 |
| [features/test_series](../../../tests/unit/roboframework/features/test_series.py) | [3. 입력과 가격](#3-입력과-가격): 값 검사, `float`로 바꾸기, 읽기 전용 |
| [features/test_past](../../../tests/unit/roboframework/features/test_past.py) | [4. 종목군과 통계량](#4-종목군과-통계량): 손으로 계산한 값, 분할, 미래 값을 바꿔도 같음, 마지막 147거래일만 넣어도 같음, 거래정지와 모자란 이력, 상장폐지된 종목, 종목 수와 순서, 종목군 전체의 수익률과 무위험 수익률, 금리의 검사, `Observation`에 넣기, 저장소와 백테스트를 가져오지 않음, 입력 오류 |
| [features/test_future](../../../tests/unit/roboframework/features/test_future.py) | [5. 예측 대상](#5-예측-대상): 손으로 계산한 값, 분할, 상장폐지와 거래정지, 정답이 없는 날, 입력 오류, 패키지 루트가 내보내지 않음. [5.1](#51-다음-날-시가에서-재는-예측-대상): 시가에서 시가까지의 값, 사는 날과 파는 날의 분할과 정지, 상한가로 잠긴 날 |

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

**부품의 공통 모양** [Part](../../../src/roboframework/features/parts.py#Part): `kind`([PartKind](../../../src/roboframework/features/parts.py#PartKind): 종목군, 통계량, 예측 대상, 모델 구조), `name`, `revision`(판), `parameters`(설정값마다의 [ParameterSpec](../../../src/roboframework/features/parts.py#ParameterSpec)), `data`(쓰는 자료의 종류 [DataKind](../../../src/roboframework/features/parts.py#DataKind): 일봉 `daily_bars`, 금리 `cd91_rate`, 지수 종가 `index_closes`. 실험 파일에는 적지 않고 여기서 저절로 나온다). `normalize(params)`는 설정값을 [하나로 맞추고](Models.md#112-실험-파일) 틀리면 `ValueError`다. `ParameterSpec`에 `default`가 있으면 실험 파일에 적지 않은 그 설정값을 기본값으로 채운 뒤 맞춘다(맞춘 값에는 기본값도 적힌다). `default`가 없는 설정값은 꼭 적어야 한다. 여러 설정값 사이의 조건은 `check_params(params)`가 본다.

통계량([Feature](../../../src/roboframework/features/parts.py#Feature))은 둘 가운데 하나를 채워 더한다. 학습 자료로 맞추는 통계량은 [8.9](#89-학습-자료로-맞추는-통계량)의 셋째 모양이다. 둘 다 `column(params)`(열 이름)와 `window(params)`(그날을 포함해 필요한 거래일 수)가 있다. 지수 종가를 쓰는 통계량은 `indexes(params) -> tuple[str, ...]`로 그 지수의 이름을 밝히고 `data`에 `index_closes`를 넣는다. 기본은 없음이다.

- [StockFeature](../../../src/roboframework/features/parts.py#StockFeature)(종목마다): `compute(history, params) -> float | None`. 계산할 수 없으면 `None`이고 0으로 채우지 않는다.
- [UniverseFeature](../../../src/roboframework/features/parts.py#UniverseFeature)(종목군 전체): `compute(histories, params) -> float`. 그날 종목군의 모든 종목의 것을 받아 값 하나를 낸다. `is_ready(history, params) -> bool`은 그 종목을 계산에 넣을 수 있는지다. 넣을 수 없는 종목은 종목군에 들지 않는다.

부품이 받는 [StockHistory](../../../src/roboframework/features/history.py#StockHistory)는 종목 하나의 마지막 `window`거래일이다. 종목 코드와 날짜는 없다. 날은 "며칠 전"으로만 가리키고, 그날 뒤나 `window`보다 앞을 물으면 `ValueError`다. **날 수는 진짜 `int`만, 식은 진짜 `Formula`만 받고 아니면 `TypeError`다.** `int`를 상속해 뺄셈을 바꾼 값은 "며칠 전"으로 그날 뒤를 가리킬 수 있고, 식처럼 꾸민 객체는 종목의 안쪽 자료를 넘겨받을 수 있기 때문이다. 참·거짓도 `int`가 아니라고 본다. 시장의 요약 값(`market`)의 날 수도 같다.

| 이름 | 뜻 |
| --- | --- |
| `window` | 볼 수 있는 거래일 수 |
| `closes` | 이른 날부터의 종가. 분할을 반영하고 그날 종가를 1로 맞춘 값이며, 거래가 없던 날은 `None` |
| `trading_values` | 이른 날부터의 거래대금. 거래가 없던 날은 0 |
| `return_between(start, end)` | `start`일 전부터 `end`일 전까지의 수익률. 두 날 모두 [기준 가격](#32-기준-가격과-수익률)을 쓰고, 없으면 `None` |
| `daily_returns(days)` | 마지막 `days`일 가운데 계산할 수 있는 일수익률. 이른 날부터 |
| `market` | 창 안에서 본 시장 전체의 요약 값([10.1](#101-시장의-요약-값)). 종목들을 모은 값만 준다. |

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

[compute_selected_features](../../../src/roboframework/features/selected.py#compute_selected_features)`(trading_days, series, days, *, universe, features, horizon_days, rates=None, indexes=None)`이 고른 부품([PartChoice](../../../src/roboframework/features/parts.py#PartChoice))으로 날마다의 종목군과 통계량을 계산한다. 결과의 모양은 [compute_features](#41-compute_features)와 같다. `rates`를 주면 무위험 수익률의 열이 든다. `indexes`는 지수 이름마다 날짜별 종가(`Decimal`, 0보다 큼)이고, 고른 통계량이 밝힌 지수가 없으면 계산 전에 `ValueError`다([10.1](#101-시장의-요약-값)).

### 8.3 예측 대상

| 부품 | 정답 | 매매 |
| --- | --- | --- |
| `forward_return`([ForwardReturn](../../../src/roboframework/features/builtin_parts.py#ForwardReturn))(`horizon_days`) | 앞으로의 수익률 | 된다. 예측에서 무위험 수익률을 뺀다. |
| `forward_open_return`([ForwardOpenReturn](../../../src/roboframework/features/builtin_parts.py#ForwardOpenReturn))(`horizon_days`) | [다음 날 시가에 사서](#51-다음-날-시가에서-재는-예측-대상) `horizon_days` 뒤의 시가에 판 수익률 | 된다. 예측에서 무위험 수익률을 뺀다. |
| `forward_excess_return`([ForwardExcessReturn](../../../src/roboframework/features/builtin_parts.py#ForwardExcessReturn))(`horizon_days`) | 종목군 평균과의 차이 | 안 된다. 순위 상관만 잰다. 무위험 자산보다 나은지 알 수 없기 때문이다. |

새 예측 대상은 [Target](../../../src/roboframework/features/parts.py#Target)을 채운 부품으로 더한다. `horizon_days(params)`(들고 있는 기간), `prediction_name(params)`(정답의 이름), `is_tradable`(매매할 수 있으면 참), `buys_at_next_open`(참이면 실행기가 [다음 날 시가에서 잰 수익률](#51-다음-날-시가에서-재는-예측-대상)을 준다. 기본은 거짓)과 다음 둘이다. 정답을 알기까지 필요한 거래일 수 `answer_days(params)`는 여기서 저절로 나오며 부품이 바꿀 수 없다([자동 검사](#84-자동-검사)). 예를 들어 변동성으로 나눈 수익률은 이렇게 들어간다.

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
- 그날 뒤에 처음 거래된 종목이 시장에 있어도 없어도 값이 같다. [종목 사이의 순위](#96-종목-사이의-순위)를 쓰는 부품 때문이다.
- 분할이 있어도 값이 뛰지 않는다.
- **바깥 입력은 밝힌 것만 읽는다(I82).** 종목의 지난 자료를 받는 부품의 가짜 자료에는 바깥 입력([11.1](#111-식에-들어가는-새-입력)의 여덟과 [12.8](#128-부품과-받는-입력)의 분기 재무 열)이 모두 들지만, 부품에는 `external_inputs(params)`로 밝힌 이름만 보인다. 밝히지 않은 이름을 물으면(`history.external_value`든 식의 값이든) 검사가 그 이름을 적어 두고 없는 열처럼 군다. 검사가 끝나면 적은 이름이 하나라도 있으면 그 이름을 담아 거절한다. 부품이 그 물음의 예외를 삼키거나 조건 안에 숨겨도, 검사 중에 그 길을 탔다면 잡힌다. 검사 중에 한 번도 타지 않은 길은 잡지 못한다(위의 "검사받는 줄 알고 다르게 행동하는 코드"와 같다). 실험은 밝힌 이름(`Experiment.external_inputs`)으로 채울 열을 정하므로, 그 길은 실제로 돌 때 열이 없다는 오류가 된다. `external_inputs`는 이름의 튜플이어야 하고, 모르는 이름은 거절한다. 종목군 규칙은 밝힐 길이 없어 바깥 입력을 읽지 못한다.
- **막은 입력을 밝히면 거절한다.** 밝힌 이름이 `BLOCKED_INPUTS`(11.5)에 있거나, 분기 재무 열인데 `fundamentals_blocked()`(12.8)가 까닭을 주면 그 까닭을 담아 거절한다. 그래서 식을 거치지 않고 코드로 막은 입력을 바로 읽는 새 부품도 막는 동안 등록되지 않는다(밝히지 않고 읽으면 위에서 거절). 막음은 검사를 부른 프로세스에서 본다. 새 프로세스의 같은 값 검사는 그 프로세스에서 밝힌 이름을 넘겨받는다. 시험: [TestExternalInputs](../../../tests/unit/roboframework/models/test_part_checks.py#TestExternalInputs)(밝힌 입력은 통과, 밝히지 않은 읽기는 그대로·예외를 삼켜도·조건 안이어도 거절, 밝힌 것 밖의 다른 이름, 막은 입력과 모르는 이름과 튜플이 아님, 분기 재무는 막음을 푼 뒤 통과).
- 학습 자료로 맞추는 통계량([8.9](#89-학습-자료로-맞추는-통계량)): 부모의 열과 이름에 뜻이 없는 열이 든 가짜 학습 자료로, 창이 1이고, 같은 자료에 같은 숫자를 맞추고, 맞춘 숫자가 유한하고, 줄마다 유한한 값 하나를 내고, 부르는 순서와 줄의 순서를 바꾸거나 새 프로세스에서 불러도 같은 값이다.
- 예측 대상: `answer_days`가 `horizon_days`와 `buys_at_next_open`에서 나온 값과 같다. 짧게 속이면 학습이 검증 구간의 정답을 본다.
- 예측 대상: 매매할 수 있으면 `label`로 만든 정답을 `to_returns`로 되돌린 값이 처음의 수익률과 같다.
- 모델 구조: 같은 자료와 씨앗이면 같은 모델이고, 저장하고 새로 읽은 모델의 예측이 같고, 시간 한도를 지킨다. 한도는 끝난 뒤에 잰다. 멈추지 않는 코드를 끊는 일은 격리 실행이 한다.
- 예측 대상과 모델 구조의 가짜 자료에는 부품이 `required_features`로 밝힌 열이 든다. 값은 가짜 시세로 그 통계량을 실제로 계산한 것에서 뽑는다.
- 부품의 소스 파일이 다음을 지킨다. [check_part_source](../../../src/roboframework/models/part_checks.py#check_part_source)`(source, *, package="")`가 **글을 문법 나무로 읽기만 하고 가져오거나 실행하지 않는다.** 그래서 부품을 만들기 앞에 글만으로도 볼 수 있다. `package`는 기본 제공 부품의 패키지 이름이고, 에이전트의 부품은 비워 둔다. **어떤 글을 주어도 통과하거나 `PartCheckError`로 끝난다.** 읽을 수 없는 글(문법 오류, 너무 깊은 괄호, 널 글자)과, 파이썬이 우리와 다르게 읽을 글(UTF-8이 아니라고 적은 글, `\n` 없이 홀로 선 `\r`)도 거절한다. 규칙은 막을 것이 아니라 **허락할 것의 목록**으로 적는다.
  - **모듈과 그 안의 이름**이 모두 [허락한 것](Models.md#114-부품의-판과-코드)뿐이다. `import math`든 `from math import …`든 같은 목록을 본다. 표준 모듈은 안에서 가져온 다른 모듈(`statistics.sys`, `collections._sys`)을 품고 있기 때문이다. 글을 코드로 돌리는 이름(`typing.get_type_hints`, `dataclasses.make_dataclass`)도 목록에 없다. `from __future__ import annotations`는 받는다.
  - 모듈은 `모듈.이름`으로만 쓴다. 다른 이름에 담거나 함수에 넘기면 목록을 볼 수 없다. 한 이름에 두 모듈을 담지 않는다. 별표(`*`)로 가져오지 않는다.
  - 이 프로젝트의 것은 `from roboframework.features import …`과 `from roboframework.models import …`로만, 부품을 만드는 데 쓰는 이름만 가져온다. 안쪽 모듈이나 저장 함수를 가져오면 그것을 거쳐 파일에 닿는다. 이 저장소의 기본 제공 부품은 패키지 안에 있어 맨 위에서 가져올 수 없으므로, 정해 둔 계산 모듈만 상대 경로로 가져온다. 그때도 밑줄 이름과 표준 모듈의 이름은 가져오지 않는다.
  - **밑줄로 시작하는 속성은 쓰지 않는다. `self`와 `cls`의 것도 그렇다**(`super().__init__`만 된다). `history`의 안쪽 값을 꺼내 그날 뒤를 보는 길을 막는다. `self`는 이름일 뿐이라, `self = history`나 `Gap.peek(history)`로 부르면 남의 안쪽 값이 된다. 부품의 자기 속성과 메서드는 밑줄 없이 짓는다. 모듈 맨 위의 `_days` 같은 이름은 된다.
  - 밑줄 이름을 글자나 다른 문법으로 닿지 않는다: `format`과 `format_map` 메서드(f-문자열을 쓴다. 그 안의 식은 위의 규칙으로 본다), `match`의 클래스 꼴(`case Name(…)`), 밑줄로 시작하는 이름붙은 인자.
  - 파이썬의 내장 이름은 계산에 쓰는 것(`len`, `sum`, `sorted`, `range`, 예외 등)만 쓴다. `open`, `eval`, `getattr`, `hasattr`, `vars`, `print` 등은 목록에 없고, 같은 이름의 변수나 인자를 새로 만들어도 거절한다. 가려진 이름인지 진짜인지를 가리지 않기 위해서다. 두 밑줄로 시작하는 이름은 `__name__`, `__slots__`, `__all__`만 된다.
  - **위의 이름 규칙은 이름이 적히는 모든 자리에 건다.** 변수와 인자뿐 아니라 `case … as 이름`, `case {**이름}`, `except … as 이름`, `import … as 이름`, 함수·클래스·타입 인자의 이름, `global`과 `nonlocal`도 같다. 자리마다 따로 보면 하나가 빠지므로(`case {**__annotations__}`가 그랬다), 문법의 마디마다 이름이 든 칸을 표 하나에 적고 거기서 한꺼번에 모은다. **표에 없는 문법은 거절하고**, 표가 지금 파이썬의 문법과 다르면 시험이 실패한다.
  - 실행 중인 코드의 안쪽을 여는 속성(제너레이터의 `gi_frame`, 프레임의 `f_globals`, `tb_frame` 등)을 쓰지 않는다. 밑줄로 시작하지 않지만 내장 이름 모두에 닿는다.
  - **속성을 바꾸거나 지우는 것은 `self.이름`만 된다.** 가져온 클래스나 모듈의 함수를 바꿔치기하는 길을 막는다. `self`와 `cls`는 class 문 바로 안의 함수의 첫 인자로만 만든다(대입, 반복, 람다와 보통 함수의 인자로는 못 만든다). **남는 길**: 메서드를 클래스에서 꺼내 `Gap.put(StockHistory, …)`로 부르면 `self`가 남의 것이 된다. 글만 보고는 가리지 못한다. 이 길은 값을 바꾸는 데서 그치지 않고 **코드를 돌리는 데까지 갈 수 있다.** 표준 라이브러리에는 제 속성에 적힌 글을 이어 붙여 코드로 돌리는 것이 있기 때문이다(`dataclass`가 `Field.name`을 그렇게 쓴다). 아는 길은 아래처럼 하나씩 막지만 다 막았다고 보지 않는다. 막는 것은 격리 실행이다.
  - **글을 이름으로 하는 클래스를 만들지 않는다.** `dataclass`는 칸의 이름을 이어 붙여 코드로 돌리므로, class 문에 바로 붙은(맨 아래의) 장식으로만 쓴다. `field(…)`는 그런 class 문 바로 안의 `이름: 타입 = field(…)` 자리에서만 부르고, 그 이름을 class 문의 몸에서 다시 읽지 않는다(메서드 안의 같은 이름은 된다). `Field`를 손에 넣어 `name`을 바꾸면 하위 `dataclass`가 그 글을 코드로 돌리기 때문이다. 같은 까닭으로 `KW_ONLY`는 쓰지 않는다(그 칸에는 `Field`가 클래스에 남는다). `dataclass`는 타입 표시의 글도 풀어 읽으므로(`"dataclasses.KW_ONLY"`), `field(…)`가 있는 줄의 타입 표시에는 글을 적지 않는다(`Literal["a"]`도 안 된다). 글을 변수에 담아 타입 자리에 적는 것(`이름: 변수 = field(…)`)은 타입에 붙인 다른 이름과 가리지 못해 남는 길이다. `dataclass(kw_only=True)`를 쓴다. `type`은 `type(x)`를 견주는 데만 쓴다(`type(x) is int`). 클래스의 클래스를 꺼내면 새 클래스를 만들 수 있기 때문이다. `metaclass=`와 `ABCMeta`, `TypedDict`는 쓰지 않는다.
  - 두 밑줄 메서드는 정해 둔 것(`__init__`, `__post_init__`, `__call__`, `__len__`, `__iter__`, `__getitem__`, 견줌, `__repr__` 등)만 정의한다. 클래스를 만드는 일이나 남의 셈에 끼어드는 것(`__new__`, `__init_subclass__`, `__rsub__`, `__index__` 등)은 없다.
  - **외운 답의 표를 숨기지 못하게 크기를 묶는다.** 개수가 아니라 길이로 센다. 4,000자리 수 하나나 긴 바이트 하나도 표가 되기 때문이다. 부품 하나인 파일(`package`가 빈 것)에만 건다. 기본 제공 부품은 한 파일에 여럿이 있고 사람이 검토한다.

    | 재는 것 | 한도 |
    | --- | --- |
    | 파일(UTF-8 바이트). 문법을 읽기 앞에 본다 | 32,768 |
    | 수, `True`·`False`·`None`을 적은 글자 수의 합 | 400 |
    | 글과 바이트 상수의 바이트 수의 합(설명 글도 듦. 한글은 한 글자에 3) | 2,000 |
    | 서로 다른 이름(변수, 속성, 인자, 함수, 클래스, 모듈)의 바이트 수의 합(한글은 한 글자에 3) | 2,000 |
    | 묶음 하나의 항목 수, 부르기 하나의 인자 수 | 64 |

    견줄 값: 부품 열다섯 남짓이 든 `builtin_parts.py`가 수 205자, 이름 1,401바이트, 묶음 14다. 짧은 이름 몇 개를 여러 문장에 되풀이해 적은 표처럼 식의 모양에 숨긴 것은 다 막지 못한다. 그것은 파일의 크기로만 묶인다.
  - **이 검사는 실수를 빨리 알려 주는 첫 거름이다.** 돌아가는 길이 더 있다고 보고, 막는 일은 격리와 밖의 판정에 맡긴다([에이전트 설계 19절](EngineAgents.md#19-코드-툴의-격리-검사와-계산8단계의-설계-m5-t2)). 이것을 지났다고 에이전트의 코드를 격리 밖에서 돌리지 않는다.
  - **거절의 까닭**은 [PartCheckError](../../../src/roboframework/models/part_checks.py#PartCheckError)의 `code`에 이름으로도 담는다. 글은 사람이 읽는 것이라 바뀔 수 있고, 코드는 `code`를 본다. `add_part`와 `check_part`를 거쳐도 남는다. 소스 검사 밖의 거절은 `None`이다. 파일에 부품이 하나인지(`not_one_part`)는 여기서 보지 않는다.

    | `code` | 거절한 것 |
    | --- | --- |
    | `source_too_big` | 파일의 크기 |
    | `source_syntax` | 읽을 수 없는 글, UTF-8이 아니라고 적은 글, 홀로 선 `\r` |
    | `module_not_allowed` | 가져올 수 없는 모듈 |
    | `name_not_allowed` | 모듈 안의 이름, 내장 이름, `format`과 실행 중인 코드의 속성, 모듈을 옮겨 담기, 남의 속성 바꾸기, `self`·`cls` 만들기, `type`, `dataclass`, `field`의 다른 쓰임, 메타클래스, 정하지 않은 두 밑줄 메서드 |
    | `private_attribute` | 밑줄 속성, 밑줄 인자, `match`의 클래스 꼴 |
    | `too_many_constants` | 수, 글, 이름, 묶음의 길이 한도 |
  - 시험은 [TestPartSource](../../../tests/unit/roboframework/models/test_part_checks.py#TestPartSource)다. 나쁜 소스는 문자열로만 넣고 실행하지 않는다.

**가짜 시세.** [make_fake_market](../../../src/roboframework/models/fake_market.py#make_fake_market)`(seed, days, *, stocks=12, redraw_after=None, redraw_seed=None) -> `[FakeMarket](../../../src/roboframework/models/fake_market.py#FakeMarket)이 만든다. `check_part`는 고정한 씨앗으로, 에이전트의 부품을 격리에서 검사하는 쪽([에이전트 설계 19.3](EngineAgents.md#193-무엇을-묻고-어떻게-견주나))은 검사마다 새 씨앗으로 쓴다.

- 씨앗이 같으면 어느 프로세스에서나 같은 자료다. 파일을 읽지 않는다. **날짜와 종목 코드는 들지 않는다.** 자리로만 가리키고, 날짜는 쓰는 쪽이 붙인다.
- 실제 시세의 모양을 흉내 낸다. 종목마다 가격대(처음 3,000~300,000원), 흔들림, 거래량이 다르고, 하루 움직임은 제한폭 안이다. 종목 셋에 하나는 거래 없는 날이 있고(며칠 이어지기도 함), 여섯에 하나는 도중에 상장하며, 바깥 입력과 지수에는 빈 날이 있다. 어느 종목이 그런지는 씨앗이 정한다. 종목이 셋보다 적으면 거래 없는 날이, 여섯보다 적으면 도중 상장이 없다. 나머지 종목은 빠진 날이 없고, 그 종목의 바깥 입력과 지수는 첫 7일에만 빈다. 창 전체가 차야 값을 내는 부품이 씨앗을 잘못 만나 "값을 낸 적이 없음"으로 거절되지 않게 하려는 것이다. 그래서 자료는 창보다 7일 넘게 길게 만든다(`check_part`는 15일).
- 가격은 늘 짝수라 2:1 분할 뒤에도 정수다.
- 격리 검사의 물음마다 쓰는 모양:

| 모양 | 부르는 법 |
| --- | --- |
| 그날 뒤만 새로 뽑음 | `redraw_after=<자리>, redraw_seed=<다른 씨앗>`. 그날까지는 바이트까지 같고, 뒤는 앞의 마지막 가격에서 같은 방법으로 이어진다. 그날까지 상장하지 않은 종목의 상장일도 새로 뽑는다 |
| 짧은 자료 | `cut(first, stop)` |
| 분할 | `split_at(position)` |
| 그날 뒤에 상장하는 종목 셋을 더함 | `list_later(position)`. 새로 지어낸 종목이고 맨 앞에 든다 |
| 종목의 차례를 뒤집음 | `backwards()` |

- `check_part`의 "그날 뒤의 자료를 바꾼다"는 새로 뽑지 않고 값을 곱해 바꾼다. 모든 값이 틀림없이 달라져 더 잘 잡는다. 티가 나는 것은 사람이 쓴 부품의 검사라 괜찮다.
- 시험은 [TestMakeFakeMarket](../../../tests/unit/roboframework/models/test_fake_market.py#TestMakeFakeMarket)이다.

`add_part(part, examples, time_limit=60.0)`가 검사하고 통과하면 등록한다. `examples`는 검사에 쓸 설정값 하나 이상이다. 어기면 [PartCheckError](../../../src/roboframework/models/part_checks.py#PartCheckError)이고 등록하지 않는다. 검사만 하려면 [check_part](../../../src/roboframework/models/part_checks.py#check_part)를 부른다. 새 프로세스에서도 불러야 하므로 부품은 가져올 수 있는 모듈의 최상위 클래스여야 한다.

**이 저장소에 부품을 넣을 때**는 모듈의 끝에서 `register_part`를 부르고, 패키지의 `__init__.py`에 그 모듈을 가져오는 한 줄을 더한다. 이 줄이 없으면 등록되지 않아 실험 파일이 부품을 찾지 못한다. `add_part`는 검사가 느려 가져올 때마다 부르지 않고, 대신 `check_part`를 단위 테스트에 더한다.

### 8.5 필요한 변경

- 예측 기간에서 나오는 이름과 길이는 [risk_premium_name](../../../src/roboframework/features/windows.py#risk_premium_name), [risk_free_name](../../../src/roboframework/features/windows.py#risk_free_name), [calendar_days](../../../src/roboframework/features/windows.py#calendar_days)가 계산한다.
- H거래일의 무위험 수익률은 `연이율(%) ÷ 100 × (H × 7 ÷ 5) ÷ 365`다. 달력 날짜를 정수로 내리지 않는다. 내리면 1거래일이 1.4일이 아니라 1일이 되어 금리를 29% 작게 본다. H가 5의 배수면(5일은 7일, 20일은 28일) 내린 것과 값이 완전히 같으므로 지금까지의 5일·20일 실험은 바뀌지 않는다. 사는 날과 파는 날 사이의 실제 달력 날짜는 쓰지 않는다. 주말과 연휴를 낀 날마다 값이 달라져, 종목군 전체의 예측이 요일에 따라 흔들리기 때문이다.
- `calendar_days`는 하루가 안 되는 몫을 버린 정수이고 설명서의 보유 주기에만 쓴다.
- `windows.py`의 길이와 종목 수 상수가 부품의 설정값이 된다. `MAX_STALE_DAYS`(20)와 `MIN_DAILY_RETURNS`의 비율(3분의 2)은 자료를 다루는 규칙이라 고정으로 남긴다.
- `FEATURE_WINDOW`는 쓴 통계량과 종목군의 `window` 가운데 가장 긴 것으로 계산하고, `PREDICTION_DAYS`는 예측 대상의 `horizon_days`가 된다. 무위험 수익률의 달력 날짜도 여기서 계산한다.
- 종목군과 통계량 목록을 받는 `compute_selected_features`를 새로 둔다. `compute_future_returns`는 `horizon_days`를 받는다(기본값은 지금의 20).
- 지금의 설정으로 만든 부품이 1~5절의 값과 같은지 테스트한다. 값은 상대 오차 10⁻⁹(0 가까이에서는 절대 오차 10⁻¹²) 안에서, 종목군은 완전히 같아야 한다.

### 8.6 테스트

| 테스트 | 확인하는 것 |
| --- | --- |
| [features/test_parts](../../../tests/unit/roboframework/features/test_parts.py) | [8.1](#81-통계량), [8.3](#83-예측-대상): 설정값 맞추기, 부품 목록, 창 밖을 볼 수 없음, 예측 대상의 값 |
| [features/test_selected](../../../tests/unit/roboframework/features/test_selected.py) | [8.2](#82-종목군), [8.5](#85-필요한-변경): 옛 계산과 같은 종목군과 값, 마지막 창만 넣어도 같음, 예측 기간 |
| [features/test_regime_parts](../../../tests/unit/roboframework/features/test_regime_parts.py) | [10](#10-장세-지표): 장세 지표와 쏠림, 네 쌍을 손으로 계산한 값과 견줌, 지수 이름의 기본값, 지수 종가가 부품에 닿음과 없을 때의 거부, 시장 전체와 창이 모자라면 `ValueError`, 틀린 설정값 |
| [features/test_pairs](../../../tests/unit/roboframework/features/test_pairs.py) | [8.9](#89-학습-자료로-맞추는-통계량): 순위 점수, 쌍의 세 모양, `pair_deviation`의 설정값과 부모 순서, 맞추기와 쓰기, 두 기울기가 0 |
| [models/test_part_checks](../../../tests/unit/roboframework/models/test_part_checks.py) | [8.4](#84-자동-검사): 기본 제공 부품의 통과, 기억하거나 미래를 보거나 금지한 모듈을 쓰는 부품을 찾아냄, 밝히지 않은 바깥 입력을 읽거나 막은 입력을 밝힌 부품을 거절, 통과한 것만 등록 |

### 8.7 여러 날의 흐름

[작은 CNN](Models.md#124-작은-cnn)이 받는 통계량이다. [SequenceFeature](../../../src/roboframework/features/parts.py#SequenceFeature)는 종목마다 숫자 하나가 아니라 길이가 정해진 묶음을 낸다.

- `length(params)`(묶음의 길이)와 `compute(history, params) -> Sequence[float] | None`(이른 날부터의 값)을 채운다. `column(params)`와 `window(params)`는 다른 통계량과 같다. 길이가 다르거나 유한하지 않은 값이 있으면 오류다.
- 값은 단정밀도의 읽기 전용 묶음 [FloatSequence](../../../src/roboframework/features/sequence.py#FloatSequence)로 담는다. 묶음 하나가 실험의 열 하나이고, 몇 개든 고를 수 있다.

| 부품 | 값 | 창 |
| --- | --- | --- |
| `price_path`([PricePath](../../../src/roboframework/features/builtin_parts.py#PricePath))(`days`) | 분할을 반영한 종가를 기간의 최저 0, 최고 1로 맞춘 것. 모두 같으면 0.5. 거래가 없던 날은 앞 가격 | `days + 20` |
| `trading_value_path`([TradingValuePath](../../../src/roboframework/features/builtin_parts.py#TradingValuePath))(`days`) | 거래대금을 기간의 최고 1로 맞춘 것. 거래가 없던 날은 0 | `days` |
| `return_path`([ReturnPath](../../../src/roboframework/features/builtin_parts.py#ReturnPath))(`days`) | 분할을 반영한 종가의 일수익률. 거래가 없던 날은 0이고, 다시 거래한 날의 수익률이 그 사이를 모두 담는다 | `days + 21` |
| `formula_path`([FormulaPath](../../../src/roboframework/features/builtin_parts.py#FormulaPath))(`days`, `text`) | [식](#9-식으로-적는-통계량)을 날마다 **그날 알던 자료로** 계산한 값 | `식의 창 + days − 1` |

- `price_path`, `trading_value_path`, `return_path`는 기간의 3분의 2 이상 거래가 있어야 하고, 모자라면 `None`이라 그 종목은 종목군에서 빠진다. `price_path`는 기간 첫날의 가격을 20거래일 앞까지 찾아도 없으면 `None`이다.
- **`return_path`의 앞 가격.** 그날의 수익률은 앞에서 마지막으로 거래한 날의 종가에 대한 것이고, 그날이 20거래일보다 앞이거나 없으면(상장 첫날, 긴 정지 뒤) 0으로 둔다. 창이 `days + 21`인 것은 기간 첫날의 앞 가격을 20거래일 앞까지 찾기 때문이다. 2층의 [전략 D](Portfolio.md#137-d-최소분산)가 공분산을 만드는 데 쓴다(`return_path_252d`, 창 273일). 예측의 실험이 받는 창의 한도(9.3의 210일)보다 길지만, 전략이 쓰는 통계량이라 그 한도를 받지 않는다.
- **`formula_path`의 빈 날**: 앞의 값으로 채우고, 기간의 처음부터 비었으면 그 뒤의 첫 값으로 채운다. 기간 앞의 값은 창 밖이라 보지 않는다. 오늘 값이 없거나 값이 있는 날이 3분의 2보다 적으면 `None`이다. 0으로 채우지 않는다.
- `formula_path`의 글은 `formula`와 똑같이 [하나로 맞춘다](#94-하나로-맞추기와-한도). 열 이름은 `formula_<식의 해시>_<days>d`다. 계산은 `StockHistory.evaluate_path(formula, days)`가 하고, 종목과 식마다 날짜별 값을 한 번만 담아 여러 날의 흐름이 함께 쓴다.
- `needs_scaling(params)`은 값의 크기가 정해져 있지 않아 구조가 학습 자료로 맞춰야 하는지다. `formula_path`에서 맨 바깥이 순위나 상관인 식과 `price_path`, `trading_value_path`는 거짓이고, `return_path`는 참이다([투자 모델 설계 12.9절](Models.md#129-알파-여러-개의-흐름을-채널로)).
- 테스트: [features/test_sequence](../../../tests/unit/roboframework/features/test_sequence.py)(묶음의 성질, 손으로 계산한 흐름과 일수익률, 거래정지와 분할, 종목군에서 빠짐, 식의 흐름이 그날까지의 자료만으로 계산한 값과 같음, 빈 날).

### 8.8 1일과 5일 예측의 실험 예

20일 예측의 통계량(6개월 모멘텀 등)은 하루나 한 주 안에서는 거의 움직이지 않아 날마다 같은 종목을 고르게 된다. 짧은 기간에는 며칠 안에 사라지는 되돌림과 거래량을 본다. 아래는 [공개 알파 목록](../../../reference/research/공개알파목록.md)에서 고른 **첫 실험의 예**이고, 우리 자료로 시험한 결과를 보고 고른 것이 아니다. 한국 개별 종목에서 확인된 것은 되돌림뿐이며 그것도 1개월 기간이다. 방향은 학습이 정한다.

1일 예측. 어제와 지난 5일의 되돌림, 장중과 밤사이의 움직임, 종가의 하루 안 위치, 거래량 충격, 크기를 가늠할 변동성과 거래대금이다.

```json
{
  "format": "roboframework.experiment",
  "format_version": 1,
  "periods": {"training_days": 504, "validation_days": 126},
  "universe": {"name": "top_trading_value", "params": {"days": 60, "size": 200}},
  "features": [
    {"name": "momentum", "params": {"days": 1, "skip_days": 0}},
    {"name": "momentum", "params": {"days": 5, "skip_days": 1}},
    {"name": "formula", "params": {"text": "close/open-1"}},
    {"name": "formula", "params": {"text": "mean(open/delay(close,1)-1, 5)"}},
    {"name": "formula", "params": {"text": "mean((close-low)/(high-low), 5)"}},
    {"name": "formula", "params": {"text": "log(volume/mean(volume,20))"}},
    {"name": "volatility", "params": {"days": 20}},
    {"name": "trading_value", "params": {"days": 20}}
  ],
  "target": {"name": "forward_open_return", "params": {"horizon_days": 1}},
  "architecture": {"name": "rank_linear_with_average", "params": {"uses_market_trend": false}},
  "calibration": {"name": "evidence"},
  "seed": 0
}
```

5일 예측. 지난주와 지난달의 되돌림, 거래량이 실린 되돌림, 거래량 충격, 고가 근접도, 복권 성향이다.

```json
{
  "format": "roboframework.experiment",
  "format_version": 1,
  "periods": {"training_days": 504, "validation_days": 126},
  "universe": {"name": "top_trading_value", "params": {"days": 60, "size": 200}},
  "features": [
    {"name": "momentum", "params": {"days": 5, "skip_days": 0}},
    {"name": "momentum", "params": {"days": 21, "skip_days": 5}},
    {"name": "formula", "params": {"text": "ts_rank(volume/mean(volume,20),20) * ts_rank(-(close/delay(close,7)-1),8)"}},
    {"name": "formula", "params": {"text": "mean((close-low)/(high-low), 5)"}},
    {"name": "formula", "params": {"text": "log(mean(volume,5)/mean(volume,60))"}},
    {"name": "formula", "params": {"text": "close/ts_max(high,120)"}},
    {"name": "formula", "params": {"text": "ts_max(returns,20)"}},
    {"name": "volatility", "params": {"days": 20}},
    {"name": "trading_value", "params": {"days": 60}}
  ],
  "target": {"name": "forward_open_return", "params": {"horizon_days": 5}},
  "architecture": {"name": "rank_linear_with_average", "params": {"uses_market_trend": false}},
  "calibration": {"name": "evidence"},
  "seed": 0
}
```

- 부스팅은 같은 통계량에 `architecture`만 바꾼다. 작은 CNN은 흐름만 받으므로 `price_path`, `trading_value_path`나 위의 식을 `formula_path`로 적는다.
- 종목군, 학습·검증 길이는 20일 실험과 같게 둔다. 함께 바꾸면 무엇이 결과를 바꿨는지 알 수 없다.
- 두 파일이 읽히고 가짜 자료로 학습되는지는 [models/test_short_horizons](../../../tests/unit/roboframework/models/test_short_horizons.py)가 이 문서에서 읽어 확인한다.

### 8.9 학습 자료로 맞추는 통계량

정답이 있어야 정할 수 있는 숫자로 같은 실험의 다른 통계량에서 계산하는 값이다. 지난 시세만 받는 부품으로는 만들 수 없어 따로 둔다. 쓰임새와 첫 부품은 [투자 모델 설계 13.4](Models.md#134-선을-맞추고-실험에-넣는-방법)에 있다.

[FittedFeature](../../../src/roboframework/features/parts.py#FittedFeature)는 종목마다의 열(`scope`는 종목마다) 하나를 내는 통계량이다.

| 메서드 | 내용 |
| --- | --- |
| `column(params)` | 열 이름 |
| `window(params)` | 1. 시세를 보지 않으므로 창은 부모의 것이 정한다. |
| `parents(params) -> tuple[str, ...]` | 계산에 쓰는 같은 실험의 다른 통계량의 열 이름. 시세에서 계산하는 종목마다의 열이어야 한다. |
| `fit(examples, params) -> Mapping[str, float]` | 학습 구간의 날([TrainingExamples](Models.md#113-모델-구조를-더하기). 열은 부모까지, 정답은 구조가 배우는 정답)로 맞춘 숫자. 이름마다 유한한 수다. |
| `apply(day, fitted, params) -> 줄마다의 값` | 맞춘 숫자로 하루의 줄마다 값을 낸다. 줄과 같은 순서다. |

- 실행기([compute_selected_features](#82-종목군))는 이 통계량을 건너뛴다. 모델이 학습할 때 맞추고 예측할 때 저장한 숫자로 계산한다.
- [자동 검사](#84-자동-검사)를 받는다.

**`pair_deviation`**([PairDeviation](../../../src/roboframework/features/builtin_parts.py#PairDeviation)): 설정값은 `first`, `second`(열 이름. 소문자로 시작하고 소문자·숫자·`_`만), `form`(`prediction_gap`, `prediction_distance`, `target_distance`)이다. 두 부모는 이름순으로 맞추고, 같으면 `ValueError`다. 계산은 [roboframework.features.pairs](../../../src/roboframework/features/pairs.py)에 있다.

- [PairForm](../../../src/roboframework/features/pairs.py#PairForm): 세 모양.
- [standard_ranks](../../../src/roboframework/features/pairs.py#standard_ranks)`(values)`: 순위(같은 값은 평균 순위)를 평균 0, 표준편차 1로 맞춘다. 줄이 둘보다 적거나 모두 같으면 모두 0이다.
- [daily_slope](../../../src/roboframework/features/pairs.py#daily_slope)`(scores, answers)`: 표준편차 1인 두 점수의 하루 기울기(곱의 평균). 줄이 없으면 0이다.
- [pair_values](../../../src/roboframework/features/pairs.py#pair_values)`(form, first_slope, second_slope, first, second)`: [13.3](Models.md#133-알파-쌍으로-만드는-후보)의 식. 두 기울기가 모두 0이거나 줄 수가 다르면 `ValueError`다.

## 9. 식으로 적는 통계량

에이전트가 코드를 쓰지 않고 알파(종목의 앞날을 짐작하는 지표)를 글로 적어 통계량으로 쓰는 방법이다(M2-T10, E324). 고른 알파를 검사하고 쌍으로 새 후보를 만드는 일은 [투자 모델 설계 13절](Models.md#13-알파의-검사와-알파-쌍)에 있다.

### 9.1 실험 파일에 적는 모양

통계량 부품 `formula`([FormulaFeature](../../../src/roboframework/features/builtin_parts.py#FormulaFeature)) 하나다. 실험 파일의 모양은 그대로다.

```json
{"name": "formula", "params": {"text": "close / ts_max(high, 120)"}}
```

- 설정값의 종류 가운데 **글**이다([ParameterSpec](../../../src/roboframework/features/parts.py#ParameterSpec)의 `to_canonical`에 [canonical_formula](../../../src/roboframework/features/formula_text.py#canonical_formula)를 준다). 부품이 글을 읽어 [하나로 맞춘 모양](#94-하나로-맞추기와-한도)으로 바꾸고, 실험에는 그 모양이 남는다.
- 열 이름은 `formula_<맞춘 글의 SHA-256 앞 12자>`다. 화면과 기록에는 이름 옆에 식을 함께 보인다.
- 지금 있는 실험의 ID는 바뀌지 않는다. 연산자의 계산을 고치면 부품 `formula`의 [판](Models.md#114-부품의-판과-코드)을 올린다.

### 9.2 문법과 연산자

```text
식   = 항 { ("+" | "-") 항 }
항   = 단항 { ("*" | "/") 단항 }
단항 = { "-" } ( 숫자 | 입력 | 연산자 "(" 식 { "," 식 } ")" | "(" 식 ")" )
숫자 = 12, 0.5처럼 소수 여섯째 자리까지. 1e5 같은 표기는 없다.
```

| 묶음 | 이름 | 뜻 |
| --- | --- | --- |
| 입력 | `open`, `high`, `low`, `close`, `volume` | 그날의 값. 분할에 맞춰 이어진다([9.5](#95-시세와-빈값)). |
| 줄임말 | `returns`, `value`, `delta(x, d)` | `close/delay(close,1)-1`, `close*volume`, `x-delay(x,d)`로 풀어 쓴 것과 같다. |
| 값 하나씩 | `abs(x)`, `log(x)`, `sign(x)`, `max(x, y, …)`, `min(x, y, …)` | `max`와 `min`은 둘 이상을 받아 그 가운데 하나를 낸다. 겹쳐 적은 `max(max(a,b),c)`는 `max(a,b,c)`로 맞춘다. 기간의 최대·최소는 `ts_max`, `ts_min`이다. |
| 지난 날 | `delay(x, d)` | `d`거래일 전의 값 |
| 종목 사이 | `rank(x)` | 같은 날 종목들 사이의 순위를 0~1로 낸 것([9.6](#96-종목-사이의-순위)) |
| 지난 기간 | `mean`, `sum`, `stddev`, `ts_max`, `ts_min`, `ts_rank`, `decay_linear`, `ema` `(x, d)`, `correlation`, `covariance` `(x, y, d)` | 그날을 포함한 `d`거래일로 계산한다. `ema`만 `3d`거래일이다(지수 평균, [9.8](#98-지수-평균과-공개-지표)). `decay_linear`는 오늘에 `d`, 첫날에 1의 무게를 주는 평균이다. `ts_rank`는 그날 값이 기간 안에서 몇 번째인지를 0~1로 낸다(같은 값은 가운데). `stddev`는 표본 표준편차다. |

- `d`는 정수 숫자만 된다. `delay`, `mean`, `sum`, `ts_max`, `ts_min`, `decay_linear`, `ema`는 1 이상, `ts_rank`와 `stddev`는 2 이상, `correlation`과 `covariance`는 3 이상, 모두 1,000 이하다. 음수와 0일 전은 쓸 수 없고 앞날을 가리키는 연산자가 없으므로, **식으로는 앞날을 볼 수 없다.**
- **코드로 실행되지 않는다.** 위 문법만 아는 읽기 함수 [parse_formula](../../../src/roboframework/features/formula_text.py#parse_formula)`(text) -> `[Formula](../../../src/roboframework/features/formula_text.py#Formula)가 연산자의 나무([Node](../../../src/roboframework/features/formula_text.py#Node))로 바꾸고, 계산기 [FormulaValues](../../../src/roboframework/features/formula_values.py#FormulaValues)가 그 나무를 따라간다. 파이썬의 `eval`이나 `ast`에 글을 넘기지 않는다. 표에 없는 이름과 글자(점, 대괄호, 따옴표, 대문자 등)는 몇 번째 글자가 틀렸는지 알리며 [FormulaError](../../../src/roboframework/features/formula_text.py#FormulaError)(`ValueError`의 하위 클래스)다.
- **비교와 조건은 따로 두지 않고 있는 연산자로 적는다.** 값이 1이나 0이라 다른 식에 곱할 수 있다. 조건의 값이 비면 전체도 빈다.

| 뜻 | 적는 글 |
| --- | --- |
| `x < y`면 1, 아니면 0 | `max(sign(y-x), 0)` |
| `x ≤ y`면 1, 아니면 0 | `1 - max(sign(x-y), 0)` |
| 조건 `c`가 1이면 `a`, 0이면 `b` | `c*a + (1-c)*b` |

**WorldQuant 101 가운데 되는 것.** 업종, 시가총액, 하루 평균 체결가 없이 쓰는 52개를 [논문](https://arxiv.org/abs/1601.00991)의 식으로 하나씩 봤다. 그 가운데 **31개**를 쓸 수 있다. 바로 되는 것이 25개(2, 3, 4, 6, 8, 13~17, 20, 22, 26, 30, 33~35, 38, 40, 43, 44, 53~55, 88번), 비교와 조건을 위처럼 적으면 되는 것이 6개(7, 10, 68, 92, 95, 99번)다. `rank` 없이 되는 것은 7개(6, 7, 26, 35, 43, 53, 54번)다. 31개를 모두 실제 코드로 읽었고, 7번을 뺀 30개는 따로 만든 계산과 값을 견줬다([9.7](#97-계산과-테스트)).

- 글자 그대로가 아니라 옮겨 적은 것이 있다. 2번의 `delta(log(volume),2)`는 `log(volume/delay(volume,2))`로, 소수인 기간(68, 88, 92번 등)은 내림한 정수로, `x^5`는 곱하기로 적는다.
- 못 쓰는 것의 까닭: 가격 단위가 결과에 남음(9, 12, 23번 등), 가격의 차이를 0.05 같은 숫자와 견줌(46, 49, 51번), 210일을 넘는 창(19, 24, 37, 39, 52번), 단위가 다른 값을 더함(18, 28, 101번 등), 2일의 상관(45번), 아직 없는 연산자(`scale`, `product`, `ts_argmax` 등).

[공개 알파 목록](../../../reference/research/공개알파목록.md) 5절의 10개는 모두 써진다. 창은 그날을 포함해 필요한 거래일 수다.

| 번호 | 알파 | 적는 글 | 창 | 저장한 값의 방향 |
| --- | --- | --- | --- | --- |
| 1 | 복권 성향 | `-ts_max(returns, 20)` | 41 | 반대 |
| 2 | 밤사이 수익률 | `-mean(open/delay(close,1)-1, 20)` | 41 | 반대 |
| 3 | 두 번째 달 되돌림 | `-(delay(close,20)/delay(close,40)-1)` | 61 | 반대 |
| 4 | 고가 근접도 | `close/ts_max(high,120)` | 120 | 같음 |
| 5 | 거래량 충격 | `log(mean(volume,5)/mean(volume,60))` | 60 | 같음 |
| 6 | 거래량이 실린 되돌림 | `ts_rank(volume/mean(volume,20),20) * ts_rank(-(close/delay(close,7)-1),8)` | 39 | 같음 |
| 7 | 가격·거래량 상관 | `-correlation(close, volume, 10)` | 10 | 반대 |
| 8 | 종가의 하루 안 위치 | `-mean((close-low)/(high-low), 5)` | 5 | 반대 |
| 9 | 변동성 수축(`TR`은 아래) | `-(mean(TR,5)/mean(TR,60))` | 81 | 반대 |
| 10 | 추세의 곧음 | `(close-delay(close,60)) / sum(abs(delta(close,1)),60)` | 81 | 같음 |

방향이 "반대"인 여섯은 맨 바깥의 `-`가 [맞추며 떨어져](#94-하나로-맞추기와-한도) 저장한 값이 클수록 적은 글의 값은 작다.

`TR`은 `(max(high,delay(close,1)) - min(low,delay(close,1)))`을 그대로 풀어 적는다. 변수는 두지 않는다. 예비로 둔 2일 RSI(단순 평균판)와 60일 궤양 지수의 제곱도 써진다. `rank(ts_max(returns,20)) * rank(volume/mean(volume,60))`처럼 순위끼리 곱하는 조합도 된다.

### 9.3 창의 길이

- 입력은 하루다. 기간 연산자는 안쪽 창에 `d − 1`을, `ema`는 `3d − 1`을, `delay`는 `d + 20`을 더한다. 여러 개가 모이면 가장 긴 것이다.
- `rank`는 순위를 매길 종목을 고르는 데 60일이 필요하므로, 안쪽 창과 60일 가운데 긴 것이다.
- `delay`에 20을 더하는 이유는 그날 거래가 없었으면 [기준 가격](#32-기준-가격과-수익률)처럼 20거래일까지 거슬러 올라가기 때문이다. 그래서 목록에 적힌 기간보다 20일쯤 길다.
- 상한은 따로 만들지 않는다. 식의 창도 `Experiment.window`에 들어가므로, **창 + 정답을 알기까지의 날이 210거래일을 넘는 실험**은 지금의 검사([연구 설정](Backtest.md#65-researchsettings)의 `gap_days`)가 시세를 읽기 전에 거부한다. 예측이 20일이면 식의 창은 190일까지다. 250일 고가는 쓸 수 없다.

### 9.4 하나로 맞추기와 한도

읽으면서 뜻이 같은 글을 하나로 맞춘다. 실험 ID는 맞춘 글로 계산한다. 맞춘 글을 다시 읽으면 늘 같은 글이 나온다. 저장한 실험 파일을 다시 읽을 수 있어야 하기 때문이다. 그래서 더 바뀌지 않을 때까지 맞춘다.

| 같은 실험이 된다 | 예 |
| --- | --- |
| 빈칸, 괄호, 숫자 표기 | `(close/open)-1.0`과 `close/open-1` |
| 더하기, 곱하기, `max`, `min`, `correlation`의 순서 | `volume*close`와 `close*volume` |
| 줄임말 | `delta(close,5)`와 `close-delay(close,5)` |
| 숫자끼리의 계산, 빼기와 음수 | `-(close/open)`과 `(-close)/open` |
| 더하기에 곱하거나 나눈 숫자 | `2*(close/open-high/low)`와 `2*close/open - 2*high/low` |
| 같은 항을 모은 것 | `returns+returns`와 `2*returns`, `max(close,close)`와 `close` |
| **맨 바깥에 곱하거나 더한 숫자** | `-returns`, `2*returns`, `returns+1`, `returns` |
| 맨 바깥이 더하기일 때의 전체 부호와 크기 | `open/close-high/close`와 `high/close-open/close` |

마지막 두 줄은 부호와 크기만 바꿔 새 실험으로 세는 일을 막는다. 방향은 모델이 배운다. 더하기는 계수를 뗀 글이 가장 앞인 항의 계수를 1로 맞춘다. 다른 식에 곱하거나 나누는 더하기도 안쪽을 이렇게 맞추고 숫자는 밖으로 꺼낸다. 그래서 [9.2](#92-문법과-연산자) 표의 여섯은 저장한 값의 방향이 적은 글과 반대다.

**적은 글의 방향으로 보여 주기.** 실험 파일에는 맞춘 글만 남아 원래 방향을 알 수 없다. 그래서 [알파의 검사](Models.md#13-알파의-검사와-알파-쌍)를 만들 때 이렇게 한다. 검사의 제안에는 적은 글과 맞춘 글을 함께 남긴다. 적은 글을 읽을 때 맨 바깥에서 뗀 숫자의 부호를 `Formula`에 담고, 음수였으면 예측력과 다른 알파와의 상관의 부호를 뒤집어 보인다. 계산과 시험한 수는 맞춘 글로 한다.

**막지 못하는 것**: `close/open-1`과 `(close-open)/open`처럼 수학으로 풀어야 같은 식, `x/x`의 약분, 20일을 21일로 바꾼 식. 모든 같은 식을 글만 보고 알아내는 방법은 쓰지 않는다. 대신 검사가 값의 순위 상관으로 찾고([투자 모델 설계 13.2](Models.md#132-검사-항목)), 실험은 [예측의 지문](Backtest.md#64-predictiontable)으로 찾는다.

| 한도 | 값 | 위 10개와 WorldQuant 25개의 최대 |
| --- | --- | --- |
| 글의 길이(적은 글과 맞춘 글 모두) | 1,000자 | 200자 |
| 나무의 서로 다른 마디 수(입력, 숫자, 연산자. 같은 가지를 여러 번 적으면 한 번 셈) | 64 | 40 |
| 나무의 깊이 | 16 | 11 |
| 괄호를 겹친 수(읽는 동안) | 40 | 10 |

마디는 **서로 다른 것만** 센다(M5-T4). 기간 연산자 안의 같은 가지는 계산도 한 번이고(맨 바깥쪽에 되풀이해 적은 가지는 적은 만큼 다시 계산한다, [9.7](#97-계산과-테스트)), ADX처럼 같은 평균을 분자와 분모에 함께 적는 지표가 나무로는 100마디를 넘기 때문이다([9.8](#98-지수-평균과-공개-지표)). 이 때문에 앞에서 거부되던 식 가운데 같은 가지를 여러 번 적은 것이 이제 받아들여진다(예: 서로 다른 기간의 `mean(low/open,d)` 24개의 곱). 앞에서 받아들인 식은 모두 그대로 받아들여지고 맞춘 글, 열 이름, 창이 바이트까지 같다(무작위 식 50,000개와 위 10개로 견줌). `delta`는 안의 식을 두 번 적은 것과 같아, 겹치면 크기가 겹칠 때마다 두 배가 된다. 그래서 줄임말을 풀어 나무를 만드는 동안에도 마디를 세어 512개(한도의 여덟 배)를 넘으면 바로 거부한다. 맞추며 항이 모여 64개 아래로 줄 수 있는 식을 너무 일찍 버리지 않으려고 넉넉하게 둔다.

한도는 우연에 맞춘 긴 식과, 읽다가 멈추는 글을 막는다. 숫자만 남는 식(`close-close`도), 0으로 나누거나 0을 곱하는 식은 거부한다. 숫자는 분수로 바꿔 분자와 분모가 10¹² 이하여야 한다.

### 9.5 시세와 빈값

**필요한 변경.** 저장소에는 이미 시가·고가·저가가 있고 [StoredDailyMarketData](Backtest.md#44-storeddailymarketdata)도 읽는다. 수집은 바꾸지 않는다.

| 어디 | 더하는 것 | 맡는 곳 |
| --- | --- | --- |
| [DailySeries](#31-dailyseries) | `opens`, `highs`, `lows` | models(만듦) |
| `Experiment.uses_full_bars -> bool` | 고른 통계량 가운데 시가·고가·저가를 쓰는 것이 있으면 참 | models(만듦) |
| `PastMarketData.daily_series(count=None, *, full_bars=False)` | 참이면 `DailySeries`에 세 값도 넣는다. 거짓이면 지금과 똑같다. 안 쓰는 실험을 느리게 하지 않기 위해서다. | backtest |
| `QuoteHistory` | 읽은 날의 시가·고가·저가 배열. `full_bars`를 처음 부를 때 만들어도 된다. 2,800종목 × 1,654일이면 약 111MB다(계산한 값). | backtest |
| 학습과 예측에서 `daily_series`를 부르는 곳 | `full_bars=experiment.uses_full_bars`. 정답(`compute_future_returns`)과 기준 바구니에는 필요 없다. | backtest |

backtest가 넘기는 모양은 이렇다. 값은 종가와 같은 [DailyQuote](Backtest.md#42-dailyquote와-주식-수-배율)의 원주가 봉에서 오고, 분할을 미리 반영하지 않는다.

```python
DailySeries(
    days=days, closes=closes, volumes=volumes, share_factors=share_factors,
    opens=opens, highs=highs, lows=lows,  # full_bars일 때만. 거래가 없던 날은 종가처럼 None
)
```

세 값이 없는 자료로 그것을 쓰는 식을 계산하면 빈값이 아니라 `ValueError`다. 모든 종목이 조용히 빠지지 않게 한다. 종가와 거래량만 쓰는 식은 backtest를 바꾸지 않아도 지금 된다.

**분할.** 하루의 네 가격은 배율이 같다(배율은 장이 열리기 전에 적용된다). 가격에는 자료 첫날부터 그날까지의 배율을 곱하고 거래량은 나눠 이어 붙인다. 뒤에 일어난 분할은 앞의 값에 들어가지 않는다.

- 이어 붙인 가격의 크기는 자료가 언제 시작하는지에 달려 있다. 그래서 **크기가 결과에 남는 식은 거부한다.** 가격은 −1, 거래량은 1, 숫자와 거래대금은 0으로 세어, 결과가 0이 아니거나 서로 다른 것을 더하고 견주면 오류다.
- `sign`, `ts_rank`, `correlation`, `rank`의 안에는 크기가 남는 식을 넣을 수 있다. 결과에는 크기가 남지 않기 때문이다.
- `delta(close,1)`, `volume/mean(value,20)`, `(close-open)/(high-low+0.001)`이 걸린다. 10만 원짜리와 1천 원짜리를 값 그대로 견주는 실수도 함께 막는다. 수익률이나 비율로 바꿔 적으면 된다.
- 배당락은 조정하지 않는다. 밤사이 수익률은 배당락일에 배당만큼 낮게 나온다.

**빈값.** 0으로 채우지 않는다.

| 경우 | 처리 |
| --- | --- |
| 거래가 없던 날 | 다섯 입력이 모두 빈값 |
| `delay`가 가리킨 날에 거래가 없음 | 그 앞 20거래일 안의 마지막 거래일로 간다. 없으면 빈값 |
| 0으로 나눔, 0 이하의 `log`, 무한대 | 빈값. 고가와 저가가 같은 날의 `(close-low)/(high-low)`가 이렇다. |
| 기간 안에 빈값이 있음 | 남은 값이 `d`의 3분의 2(올림) 이상이면 그것으로 계산하고, 모자라면 빈값. [변동성](#81-통계량)과 같은 비율이다. `ts_rank`는 그날 값이 있어야 한다. |
| 기간의 값이 모두 같음 | `correlation`은 빈값, `stddev`와 `covariance`는 0 |

- 빼서 남은 몫이 원래 값의 10⁻¹²보다 작으면 0으로 본다. `ts_rank`의 같은 값도 이 폭으로 가린다. 소수의 끝자리 때문에 0으로 나누거나 순위가 바뀌는 일을 막는다.
- **그날 식의 값이 빈 종목은 그날 종목군에서 빠지고 다음 종목이 들어온다**([8.2](#82-종목군)의 지금 규칙). 하루의 빈값은 기간 연산자가 대부분 받아 낸다. 식마다 빠진 종목의 비율을 검사 결과에 보이고, 2%를 넘으면 표시한다.

### 9.6 종목 사이의 순위

`rank(x)`는 그날 **정해 둔 종목들**(순위 종목) 가운데 `x`가 이 종목보다 작은 것의 비율이다. 같은 값은 반만 센다. 값은 0~1이다.

- **순위 종목은 식과 관계없이 정한다.** 그날 거래가 있던 주식 가운데, 그날까지 60일(`RANK_DAYS`)의 평균 거래대금이 큰 200개(`RANK_SIZE`)다. 거래가 없던 날은 0원으로 센다. 같으면 종목 코드 순이다. 통계량이 있어야 종목군이 정해지는데 `rank`는 종목들이 먼저 있어야 한다는 물림이 이렇게 풀린다.
- **200개와 60일은 고정한다.** 실험의 종목군 설정을 따르면 같은 식이 실험마다 다른 값이 되고, 검사한 값과 실험의 값도 달라진다. 설정값으로 두면 숫자만 바꿔 새 실험을 만드는 길이 된다. 바꾸려면 부품의 판을 올린다.
- **지난날의 순위는 그날의 순위 종목으로 매긴다.** `ts_rank(rank(low),9)`의 사흘 전 순위는 사흘 전까지의 자료로 고른 200개 안의 순위다. 오늘의 200개로 과거를 매기면 나중에 커진 종목을 미리 아는 셈이 된다. 뒤에 상장폐지된 종목도 그날 들었으면 들어간다.
- **순위 종목이 아닌 종목도 값이 있다.** 그 200개의 값 사이 어디에 놓이는지로 잰다. 오늘 종목군에 든 종목이 며칠 전에는 200위 밖이었어도 빈값이 되지 않는다.
- 순위 종목의 3분의 2 이상이 값을 가져야 하고, 모자라면 모두 빈값이다.

**가격 크기의 순위.** `rank(close)`처럼 가격이나 거래량의 크기를 그대로 매기는 알파가 많다(위 25개 가운데 14개). 이때 가격은 **계산하는 날(t일)의 주식 수에 맞춘다.** t일까지의 분할은 지난 가격에 반영하고, t일 뒤의 분할은 쓰지 않는다.

- 첫날부터 이어 붙인 값을 그대로 매기면 자료의 시작일에 따라 순위가 달라진다. 그날그날의 원주가로 매기면 분할한 날 순위가 갑자기 떨어져 `correlation(rank(close), …)`이 틀어진다.
- 분할은 주가를 실제로 낮추므로 t일의 가격 순위는 분할 전과 다르다. 가격이 싼지 비싼지를 묻는 식이라 그것이 맞다. 10만 원짜리와 1천 원짜리를 견주는 것이 쓸모 있는지는 검사가 가린다.

**부품과 자동 검사를 넓히는 방법**

- 부품의 모양은 바꾸지 않았다. `formula`도 `compute(history, params)`를 채우는 종목별 통계량이고, `history.evaluate(식)`을 부른다. `StockHistory`는 종목 코드도, 다른 종목의 값도 주지 않고 계산한 값 하나만 준다.
- 안에서는 종목마다의 `StockTrack`이 **시장 전체를 담은 [MarketTrack](../../../src/roboframework/features/market_track.py#MarketTrack)** 하나를 함께 가리킨다. 여기에 날마다의 순위 종목과, 식의 마디·날마다 줄 세운 값을 한 번만 계산해 둔다. 가격 크기의 순위는 순위 종목에 분할이 있을 때마다 다시 계산하고, 최근 분할 32번까지의 값을 남겨 지난 날을 되짚을 때 다시 쓴다. `MarketTrack` 없이 `rank`가 든 식을 계산하면 `ValueError`다.
- `compute_selected_features`에 시장의 모든 종목을 넣어야 한다. 지금도 종목군을 고르려면 그렇다. 순위 종목에는 주식만 든다.
- [자동 검사](#84-자동-검사)의 가짜 시장을 `MarketTrack`으로 묶었고, 종목마다의 통계량과 종목군 규칙에 셋을 본다: 종목의 순서를 바꿔도 같다, **다른 종목의** 그날 뒤 자료를 바꿔도 같다, 그날 뒤에 처음 거래된 종목을 빼도 같다. 지금의 "분할이 있어도 같다"는 모든 종목을 같은 날 나누므로 가격 크기의 순위에도 그대로 맞는다.
- 가짜 시장은 12종목이라 모두 순위 종목이 된다. 200개를 고르는 규칙은 순위 종목의 수를 줄인 단위 테스트로 따로 본다.

### 9.7 계산과 테스트

- 종목마다의 [StockTrack](../../../src/roboframework/features/history.py#StockTrack)이 [FormulaValues](../../../src/roboframework/features/formula_values.py#FormulaValues)를 들고, 기간 연산자 안에서 여러 날에 다시 쓰이는 마디의 값을 한 번만 계산해 둔다. 부품은 `StockHistory.evaluate(formula)`로만 부르고, 식의 창이 부품의 창보다 길면 `ValueError`다. 계산기는 그날이나 그 앞만 읽는다.
- **시간과 메모리**: 2,800종목의 가짜 시세로 484일을 학습할 때, 위의 10개를 모두 더하면 한 구간이 4.5초에서 10.9초로, 메모리가 약 180MB 는다.
- `rank`가 든 식은 같은 크기의 자료에서 하나에 1.3~4.4초, 메모리 50~90MB가 든다(다섯 개를 하나씩 쟀고, 분할 같은 일은 종목마다 7년에 한 번쯤으로 뒀다). **24개를 한 실험에 모두 넣으면 한 구간의 통계량 계산이 113초, 메모리가 2.6GB다.** 값이 비는 식이 여럿이면 종목군을 채우려고 2,800종목을 거의 다 계산하기 때문이다. 이때 하루의 종목군도 200개를 채우지 못했다(가장 적은 날 176개).
- **값이 자주 비는 식이 있다.** 순위가 며칠 동안 같으면 상관을 구할 수 없다. 15번(3일의 상관)은 종목군의 12%, 3번은 2.5%가 다른 종목으로 바뀌었다.
- `rank`의 값은 따로 만든 계산(시제품)과 견줬다. 40종목의 가짜 시장 여덟 개에서 WorldQuant 30개와 조합 하나의 값 약 78,000개가 같았고, 그날 뒤를 바꿔도, 창만큼만 줘도, 나중에 상장한 종목을 더해도 같았다.
- 식은 만들 때마다 자동 검사를 하지 않는다. 부품 `formula`를 위의 10개와, `rank`가 안과 밖에 든 식 셋(3, 15, 88번)으로 한 번 검사한다. 연산자가 모두 지난 자료만 보면 어떻게 묶어도 그렇기 때문이다.

| 테스트 | 확인하는 것 |
| --- | --- |
| [features/test_formula_text](../../../tests/unit/roboframework/features/test_formula_text.py) | [9.2](#92-문법과-연산자)~[9.4](#94-하나로-맞추기와-한도): 위 10개와 창, 거부할 글과 틀린 자리, 줄임말을 겹친 글을 1초 안에 거부, 앞날을 가리키는 기간, 같은 뜻과 다른 뜻, 무작위 식 20,000개의 맞춘 글을 다시 읽어도 같음 |
| [features/test_formula_values](../../../tests/unit/roboframework/features/test_formula_values.py) | [9.5](#95-시세와-빈값): 손으로 계산한 값, 비교와 조건, 거래정지, 0으로 나누기, 기간의 빈값, 그날 뒤를 바꾸거나 창만큼만 줘도 같음, 분할, 값이 빈 종목이 빠지고 다음 종목이 들어옴 |
| [models/test_part_checks](../../../tests/unit/roboframework/models/test_part_checks.py) | 부품 `formula`가 위 10개와 `rank`가 든 셋으로 [자동 검사](#84-자동-검사)를 통과 |
| [features/test_market_track](../../../tests/unit/roboframework/features/test_market_track.py) | [9.6](#96-종목-사이의-순위): 손으로 계산한 순위, 날마다 바뀌는 순위 종목, 순위 종목이 아닌 종목, 상장폐지, 값이 모자란 날, 가격 크기의 순위와 분할, 부르는 순서, 그날 뒤·창·나중에 상장한 종목, 종목군 밖의 종목과 ETF |
| [models/test_experiment](../../../tests/unit/roboframework/models/test_experiment.py) | [9.1](#91-실험-파일에-적는-모양): 식을 고른 실험의 창과 ID, 시가·고가·저가가 필요한지, 틀리거나 겹친 식 |
| [features/test_formula_indicators](../../../tests/unit/roboframework/features/test_formula_indicators.py) | [9.8](#98-지수-평균과-공개-지표): 지표 여덟의 글과 창, `ema`의 맞춘 글·부호·열 이름·크기 검사·기간, 서로 다른 마디만 셈, RSI(14)·RSI(2)·MACD(PPO)·ADX를 따로 만든 계산과 보통의 계산에 견줌, 거래일로 매긴 무게와 빈 날, 값이 모자란 날, 그날 거래정지, 앞날을 보지 않음, 창만큼만 줘도 같음 |
| [features/test_beta_parts](../../../tests/unit/roboframework/features/test_beta_parts.py) | [10.5](#105-지수에-대한-베타): 손으로 셈한 베타, 지수 종가가 빈 날과 모자란 쌍, 분산 0, 열 이름과 창, 등록이 마지막([TestBetaPart](../../../tests/unit/roboframework/features/test_beta_parts.py#TestBetaPart)) |

### 9.8 지수 평균과 공개 지표

공개 전략에 자주 나오는 RSI, MACD, ADX/DMI, 지수이동평균, MFI를 식 하나로 적게 하려고 연산자 **`ema(x, d)` 하나**를 더했다(M5-T4). 전략 수집 에이전트가 이런 지표를 식으로 쓸 수 없어 비워 두던 것이다([공개 알파 목록 B절](../../../reference/research/공개알파목록.md)).

**하나만 더한 까닭.** 지표들이 쓰는 평균은 둘이다. 보통의 지수 평균(오늘에 `α = 2 ÷ (n + 1)`, MACD와 지수이동평균)과 Wilder의 평균(`α = 1 ÷ n`, RSI와 ADX)이다. Wilder의 `n`일 평균은 보통의 지수 평균 `2n − 1`일과 무게가 똑같다(`2 ÷ (2n − 1 + 1) = 1 ÷ n`). 그래서 `ema(x, 2n − 1)`로 적는다. 예: RSI(14)는 `ema(…, 27)`, RSI(2)는 `ema(…, 3)`. 연산자를 둘 두면 같은 식을 두 글로 적을 수 있어 맞추기(9.4)도 늘어야 한다. MFI는 `sum`으로, 볼린저 %b와 Williams %R은 `mean`, `stddev`, `ts_max`, `ts_min`으로 이미 적힌다.

**정의.** `ema(x, d)`는 그날을 포함한 `L = 3d`거래일에서, `k`거래일 전의 값에 `(1 − 2 ÷ (d + 1))^k`의 무게를 준 가중 평균이다(무게의 합으로 나눔). 앞의 값이 끝없이 이어지는 보통의 계산을 `3d`일에서 자른 것이고, 그 앞의 날이 가진 무게는 처음부터의 무게의 1% 아래다(큰 `d`에서 `e^−6 ≈ 0.25%`). `pandas`의 `ewm(span=d, adjust=True)`를 마지막 `3d`일에만 돌린 값과 같다.

- **자른 길이를 `3d`로 고른 까닭**: 창의 상한(예측 20일이면 식의 창 190일, [9.3](#93-창의-길이)) 안에 ADX(14)가 들어가는 가장 긴 배수다. `4d`면 ADX의 창이 237일이 되어 쓸 수 없다.
- **자른 오차**(무작위 시세 3,000일, 1,000일 뒤의 날로 잼. 보통의 계산과의 차이):

| 지표 | `2d`에서 자름 | `3d`(씀) | `4d` |
| --- | --- | --- | --- |
| RSI(14), 0~100의 점 | 최대 1.11, 평균 0.26 | 최대 0.22, 평균 0.04 | 최대 0.03, 평균 0.005 |
| RSI(2), 0~100의 점 | 최대 8.8, 평균 0.70 | 최대 0.84, 평균 0.08 | 최대 0.23, 평균 0.01 |
| PPO(12, 26) | 최대 0.0060, 평균 0.0016 | 최대 0.0011, 평균 0.0003 | 최대 0.0002, 평균 0.00005 |

  PPO의 평소 크기(절댓값의 평균)는 0.019라 `3d`의 평균 오차가 그 1.5%다. 순위를 쓰는 모델에는 이보다 작은 영향이다.
- **창**: 안쪽 창에 `3d − 1`을 더한다(9.3). `ema(x, 1)`은 `x`다(9.4의 맞추기).
- **앞날**: 그날과 그 앞만 읽는다. 다른 기간 연산자와 같이 앞날을 가리킬 수 없다.
- **크기 검사**: `mean`과 같다. 값의 크기가 그대로 남으므로 `ema(close, 12)`나 `ema(close,12) − ema(close,26)`은 거부한다. 비율로 적는다.
- **빈값**: 다른 기간 연산자와 같다. `3d`일 가운데 값이 있는 날이 3분의 2(올림) 이상이면 그 날들로만 무게를 나눠 계산하고, 무게는 **거래일의 차이**로 매긴다(빈 날을 건너뛰어 당기지 않는다). 그날 거래가 없어도 지난 날로 계산된다. 그날의 가격을 함께 쓰는 식(`close/ema(close,20)`)은 그날 빈다.
- **계산의 판**: 연산자를 더한 것이라 이미 있는 식의 값은 바뀌지 않고 부품 `formula`의 판도 올리지 않는다.

**지표를 적는 글.** 맨 바깥의 숫자(`× 100`, `− 1`)는 맞추며 떨어지므로(9.4) RSI, ADX, MFI는 0~1의 값으로, PPO는 `빠른 평균 ÷ 느린 평균`으로 남는다. 방향과 크기는 모델이 배운다.

| 지표 | 적는 글 | 창 |
| --- | --- | --- |
| RSI(14) | `ema(max(delta(close,1),0),27)/ema(abs(delta(close,1)),27)` | 102 |
| RSI(2) | `ema(max(delta(close,1),0),3)/ema(abs(delta(close,1)),3)` | 30 |
| MACD(12, 26)를 가격으로 나눈 것(PPO) | `ema(close,12)/ema(close,26)-1` | 78 |
| MACD의 신호선(9) | `ema(ema(close,12)/ema(close,26)-1,9)` | 104 |
| MACD의 막대(MACD − 신호선) | `ema(close,12)/ema(close,26) - ema(ema(close,12)/ema(close,26),9)` | 104 |
| +DI(14) | `ema(PDM,27)/ema(TR,27)`. `TR`은 9.2의 글 | 102 |
| ADX(14) | `ema(abs(ema(PDM,27)-ema(MDM,27))/(ema(PDM,27)+ema(MDM,27)),27)` | 182 |
| MFI(14) | `sum(TP*volume*UP,14)/sum(TP*volume*(UP+DN),14)` | 35 |
| 지수이동평균과의 거리 | `close/ema(close,20)` | 60 |

글자로 줄여 쓴 것은 그대로 풀어 적는다(변수는 없다).

- `PDM` = `max(sign((high-delay(high,1))-(delay(low,1)-low)),0)*max(high-delay(high,1),0)`: 오른 고가가 내린 저가보다 크고 0보다 크면 그 크기, 아니면 0. `MDM`은 둘을 바꾼 것이다.
- `TP` = `(high+low+close)`(3으로 나누지 않아도 비율은 같다), `UP` = `max(sign(TP-delay(TP,1)),0)`, `DN` = `max(sign(delay(TP,1)-TP),0)`.

- **MACD 자체는 적을 수 없다.** 두 평균의 차이는 가격의 단위라 종목끼리 견줄 수 없고 자료의 시작일에 따라 달라진다(9.5). 그래서 느린 평균으로 나눈 PPO로 적는다. 종목 하나의 부호(교차)는 MACD와 같다.
- **ADX에서 `TR`이 빠지는 까닭**: `DX = |+DI − −DI| ÷ (+DI + −DI)`에서 분자와 분모의 `ema(TR,27)`이 약분된다. 그래서 나무가 짧아지고 값은 같다.
- 첫 값을 단순 평균으로 시작하는 Wilder의 원래 방식과는 처음 몇 달만 다르다. 위 오차는 그 차이를 포함한 보통의 계산과 견준 것이다.

**다른 방법과 견준 시험**([features/test_formula_indicators](../../../tests/unit/roboframework/features/test_formula_indicators.py)): RSI(14), RSI(2), PPO, ADX(14)를 (1) 같은 자름을 쓴 따로 만든 계산과 견줘 상대 오차 10⁻⁹ 안, (2) 첫날부터 이어 간 보통의 계산(RSI와 ADX는 Wilder의 `1 ÷ 14`)과 견줘 RSI(14) 0.5점, RSI(2) 2점, PPO 0.002, ADX 1점 안이다(700일, 400일째부터).

**계산 시간**(가짜 시세 100종목 × 484일을 날마다 하나씩 계산해 2,800종목으로 늘린 값. 실제 실행기는 필요한 날과 종목만 계산하므로 절대값은 9.7의 값보다 크다. 비율로 읽는다):

| 식 | 시간 | 견줌 |
| --- | --- | --- |
| `mean(close/open,20)` | 14초 | 바탕 |
| `ema(close/open,20)` | 26초 | 같은 `d`의 `mean`의 1.8배(창이 세 배) |
| 9.2 표의 9번(변동성 수축) | 28초 | 지금 목록에서 무거운 것 |
| RSI(14), RSI(2) | 67초, 21초 | 9번의 2.4배, 0.7배 |
| PPO, 신호선, 막대 | 41초, 53초, 89초 | |
| ADX(14) | 105초 | 9번의 3.7배 |
| MFI(14), 지수이동평균과의 거리 | 28초, 28초 | |

`ema`는 날마다 `3d`일을 다시 더한다. 지표를 여럿 넣어 느리면, 앞날의 합에서 빼고 더하는 계산(빈 날 처리 포함)이나 Rust로 옮기는 것을 따로 정한다. 지금은 하지 않았다.

## 10. 장세 지표

[장세 지표 조사](../../../reference/research/장세지표목록.md)의 (가)에서 고른 시장 전체 지표와, (라)의 종목 지표와 곱해 볼 네 쌍을 실험의 통계량 부품으로 둔다(M2-T11, E580). 부품은 [roboframework.features.regime_parts](../../../src/roboframework/features/regime_parts.py)에 있다. 지금의 부품 모양을 그대로 쓴다. 시장 지표는 종목군 전체에 하나인 통계량([UniverseFeature](#81-통계량))이고, 네 쌍은 종목마다의 통계량([StockFeature](#81-통계량))이다. 성과를 확인한 적이 없는 재료다.

### 10.1 시장의 요약 값

**시장의 값은 둘이다(E580).** 지수의 움직임만 보면 되는 지표(추세, 변동성, 변동성의 방향, 그리고 이것을 쓰는 두 쌍)는 **지수 종가**로, 종목을 하나하나 봐야 하는 지표(평균 상관, 횡단면 분산, 추세의 폭, 거래 과열, 투기 열기)는 **그날의 순위 종목**으로 계산한다. 쏠림은 둘의 차이다.

- **지수 종가.** 지수의 이름은 설정값 `index`이고 기본은 `KOSPI200`이다(대문자와 숫자만). 지수를 쓰는 부품은 `indexes(params)`로 그 이름을 밝히고 `data`에 `index_closes`를 넣는다. 실행기는 [compute_selected_features](#82-종목군)의 `indexes`로 날짜별 종가를 넘기고, 이것이 거래일 순서로 맞춰져 [MarketTrack](#96-종목-사이의-순위)에 붙는다. 거래일에 종가가 없는 날은 빈값이다. 실제 저장소에서 읽어 넘기는 일은 backtest가 한다. 지수를 쓰지 않는 실험은 아무것도 바뀌지 않는다.
- **순위 종목.** [종목 사이의 순위](#96-종목-사이의-순위)가 이미 쓰는 순위 종목(그날까지 60일 평균 거래대금이 큰 주식 200개)이다. 날마다 그날까지의 자료로 고르므로 나중에 커진 종목을 미리 알지 않고, 뒤에 상장폐지된 종목도 그날 들었으면 들어간다.

[MarketView](../../../src/roboframework/features/market_view.py#MarketView)가 그 값을 준다. 부품은 `history.market`으로 얻는다. 종목 코드도 다른 종목 하나하나의 값도 주지 않고 모은 값만 준다. [MarketTrack](#96-종목-사이의-순위) 없이 부르면 `ValueError`다. 계산한 값은 `MarketTrack`에 날마다 한 번만 남겨 두고 종목마다 다시 쓴다.

| 메서드 | 값 | 필요한 창 |
| --- | --- | --- |
| `index_returns(name, days)` | 마지막 `days`일의 지수 `name`의 일수익률 `종가 ÷ 앞 거래일 종가 − 1`. 두 날 가운데 하나라도 종가가 없으면 `None`. 그 지수의 종가를 받지 않았으면 `ValueError` | `days + 1` |
| `equal_weight_returns(days)` | 마지막 `days`일의 같은 비중 일수익률: 그날 순위 종목의 일수익률 평균. 그날 수익률이 있는 순위 종목이 없으면 `None` | `days + 60` |
| `dispersion(days)` | 날마다의 CSAD: 순위 종목의 일수익률과 그 평균의 차이의 절댓값 평균 | `days + 60` |
| `limit_balance(days)` | 날마다 (일수익률 ≥ 29%인 종목 수 − ≤ −29%인 종목 수) ÷ 수익률이 있는 순위 종목 수 | `days + 60` |
| `share_above_average(days)` | 그날 순위 종목 가운데 종가가 `days`일 평균 종가보다 높은 것의 비율. 종가가 기간의 3분의 2 이상 있는 종목만 센다. | `max(days, 60)` |
| `average_correlation(days)` | 그날 순위 종목 가운데 기간 내내 일수익률이 있는 것으로 구한 종목 쌍 상관의 평균. `ρ̄ = (σp² − Σw²σi²) ÷ ((Σwσi)² − Σw²σi²)`, 같은 비중 `w`, 표본 표준편차 | `max(days + 21, 60)` |
| `turnover_change(short_days, long_days)` | 그날 순위 종목마다 `ln(거래대금 ÷ 그날을 1로 맞춘 종가)`의 짧은 기간 평균 − 긴 기간 평균, 그 평균. 거래가 없던 날은 빼고, 두 기간 모두 3분의 2 이상 있어야 센다. 주식 수가 그대로인 동안 회전율(거래대금 ÷ 시가총액)의 로그 변화와 같다. | `max(long_days, 60)` |

- 창이 모자라면 `ValueError`다. 지수는 첫 수익률의 앞 거래일 하루가, 순위 종목은 가장 이른 날의 순위 종목을 고르는 60일이 더 필요하다. 창 밖의 자료로 고르면 넣어 준 자료의 길이에 따라 값이 달라진다.
- 상한가·하한가는 제한폭 30%를 호가 단위로 내린 값이라 29%로 어림한다(`LIMIT_RETURN`). 기준가가 전일 종가와 다른 날(권리락, 상장일)은 틀릴 수 있다.

### 10.2 장세 지표

모두 그날 종가까지의 자료만 쓰고, 종목군의 모든 종목에 같은 값이 든다. 값을 낼 수 없는 날은 그 부품의 `is_ready`가 거짓이라 **그날 종목군이 빈다**(실험의 날에서 빠진다). 열 이름에 기간이 든다.

| 조사의 # | 부품 | 설정값(권장) | 값 | 창(권장) |
| --- | --- | --- | --- | --- |
| 1 장기 추세 | [market_trend](../../../src/roboframework/features/regime_parts.py#MarketTrend) | `days`(120), `volatility_days`(120), `index` | `ln(I ÷ SMA_days(I)) ÷ (σ × √days)`. `I`는 지수 종가(그날을 1로 두고 일수익률로 되짚음), `σ`는 `volatility_days`일 지수 일수익률의 표본 표준편차 | 121 |
| 2 실현 변동성 | [market_volatility](../../../src/roboframework/features/regime_parts.py#MarketVolatility) | `days`(20), `index` | 지수 일수익률로 `ln(√(252 ÷ days × Σ r²))` | 21 |
| 3 변동성의 방향 | [volatility_trend](../../../src/roboframework/features/regime_parts.py#VolatilityTrend) | `short_days`(20), `long_days`(120), `index` | 지수 일수익률로 `ln(RV_short ÷ RV_long)` | 121 |
| 4 평균 상관 | [average_correlation](../../../src/roboframework/features/regime_parts.py#AverageCorrelation) | `days`(60) | `average_correlation(days)` | 81 |
| 5 횡단면 분산 | [cross_dispersion](../../../src/roboframework/features/regime_parts.py#CrossDispersion) | `days`(20) | `ln(CSAD의 days일 평균)` | 80 |
| 6 추세의 폭 | [breadth_above_average](../../../src/roboframework/features/regime_parts.py#BreadthAboveAverage) | `days`(60) | `share_above_average(days)` | 60 |
| 8 거래 과열 | [turnover_heat](../../../src/roboframework/features/regime_parts.py#TurnoverHeat) | `short_days`(20), `long_days`(120) | `turnover_change(short_days, long_days)` | 120 |
| 9 투기 열기 | [limit_balance](../../../src/roboframework/features/regime_parts.py#LimitBalance) | `days`(20) | `limit_balance`의 `days`일 평균 | 80 |
| 7 쏠림 | [concentration](../../../src/roboframework/features/regime_parts.py#Concentration) | `days`(20), `index` | `Σ_days (지수 일수익률 − 순위 종목 같은 비중 일수익률)`. 시가총액 가중 지수가 같은 비중보다 얼마나 앞섰는지 | 80 |

- 기간이 모자라 짧은 기간이 긴 기간 이상이면 `ValueError`다. 날 수의 하한은 표준편차가 필요한 것이 3, 나머지가 1 또는 2이고 상한은 1,000이다.
- 열 이름에는 지수 이름이 소문자로 든다(예: `market_volatility_kospi200_20d`).
- 하루라도 지수 수익률이나 CSAD가 없으면 그날 값이 없다. 실현 변동성이나 평균이 0이면 로그를 낼 수 없어 값이 없다.

### 10.3 종목 지표와 곱한 네 쌍

조사의 (라) 방법 1에서 7절에 근거가 있는 네 개다. 장세 쪽은 로그를 씌우지 않은 수준을 곱한다. 로그는 음수가 되어 곱한 값의 방향을 뒤집기 때문이다. 둘 가운데 하나라도 없으면 `None`이다.

| 부품 | 설정값(권장) | 값 | 창(권장) |
| --- | --- | --- | --- |
| [volatility_x_return](../../../src/roboframework/features/regime_parts.py#VolatilityReturn) | `market_days`(20), `days`(20), `index` | 지수의 실현 변동성(연율) × 이 종목의 `days`일 수익률. 되돌림과 변동성 | 41 |
| [bear_variance_x_momentum](../../../src/roboframework/features/regime_parts.py#BearVarianceMomentum) | `market_days`(126), `days`(126), `skip_days`(21), `index` | (지수의 `market_days`일 로그 수익률의 합 < 0이면 1, 아니면 0) × 지수 일수익률의 표본 분산 × 이 종목의 모멘텀. 모멘텀 폭락 | 147 |
| [turnover_heat_x_volatility](../../../src/roboframework/features/regime_parts.py#TurnoverHeatVolatility) | `short_days`(20), `long_days`(120), `days`(60) | 거래 과열 × 이 종목의 `days`일 변동성(표본 표준편차, 일수익률이 3분의 2 이상). 과열과 투기적 종목 | 120 |
| [dispersion_x_momentum](../../../src/roboframework/features/regime_parts.py#DispersionMomentum) | `market_days`(20), `days`(126), `skip_days`(21) | CSAD의 `market_days`일 평균 × 이 종목의 모멘텀 | 147 |

- **시장 지표를 받는 구조.** [부스팅 트리](Models.md#123-부스팅-트리)는 10.2의 시장 지표를 그날 모든 종목의 줄에 값 그대로 붙여 받는다. 순위로 바꾸는 선형 구조는 받지 않는다([투자 모델 설계 11.3](Models.md#113-모델-구조를-더하기)).
- **순위로 바꾸는 구조에서는 곱한 값이 종목 지표와 같아진다.** 같은 날 모든 종목에 같은 양수를 곱하므로 종목 사이의 순서가 그대로이기 때문이다(조사의 (라)). 값을 그대로 쓰는 구조(부스팅 트리)에서 뜻이 있다. 약세가 아닌 날의 `bear_variance_x_momentum`은 모두 0이다.

### 10.4 잠정으로 정한 것

| 정한 것 | 다른 선택지 | 까닭 |
| --- | --- | --- |
| 추세·변동성·변동성의 방향과 그것을 쓰는 두 쌍은 지수 종가(기본 KOSPI200)로, 종목을 봐야 하는 지표는 순위 종목 200개로 계산한다(사용자, E580). | 모두 순위 종목 200개의 같은 비중 | 지수는 시가총액 가중이라 시장 전체의 움직임에 맞고, 종목마다 보는 지표는 지수에 없는 정보다. |
| 7 쏠림은 지수 수익률과 순위 종목 같은 비중 수익률의 차이의 합이다(E580). | 상장주식 수로 시가총액 가중을 직접 계산 | 상장주식 수가 부품의 자료에 없다. 지수가 시가총액 가중이므로 같은 뜻이다. 지수의 종목과 순위 종목이 같지 않다. |
| 8은 시장 전체의 거래대금 ÷ 시가총액 대신 종목마다 회전율의 로그 변화를 평균한다. | 시가총액을 받아 합으로 나눔 | 주식 수가 같은 동안 종목마다 회전율의 로그 변화는 주식 수 없이 정확히 잰다. 합이 아니라 평균이라 대형주의 몫이 작다. |
| 기간을 조사보다 줄였다: 추세 200일·변동성 126일 → 120일, 회전율의 긴 기간 250일 → 120일, 약세의 24개월 → 126일. | 조사의 길이 | 통계량 창 + 정답까지의 날이 210거래일을 넘는 실험은 거부된다([9.3](#93-창의-길이), E308). 예측 20일이면 창은 190일까지라 권장값을 그 안에 둔다. 설정값이므로 더 긴 길이도 적을 수 있지만 지금은 거부된다. |
| 9의 상한가는 수익률 29%로 어림한다. | 기준가와 호가 단위로 계산 | 기준가가 자료에 없다. |
| 시간에 따른 표준화(250일)는 하지 않는다. | 그날까지의 250일로 표준화 | 같은 210일 한도. 트리는 표준화가 필요 없다. |
| 순위 종목은 실험의 종목군 설정과 관계없이 정한다. | 실험의 종목군 | [9.6](#96-종목-사이의-순위)과 같은 까닭. 조사의 "상위 300종목"은 200개로 둔다. |


### 10.5 지수에 대한 베타

2층의 후보 전략 G(낮은 베타, [포트폴리오 설계 13.3](Portfolio.md#133-g-낮은-베타))가 쓰는 종목마다의 통계량이다(M10-T4). 부품은 [roboframework.features.beta_parts](../../../src/roboframework/features/beta_parts.py)의 `beta`([BetaToIndex](../../../src/roboframework/features/beta_parts.py#BetaToIndex))이고, 지수 종가를 받는 다른 부품과 같은 모양(`indexes`, `data`에 `index_closes`)이다.

| 설정값(기본) | 값 | 열 이름 | 창 |
| --- | --- | --- | --- |
| `days`(252), `index`(KOSPI200) | 마지막 `days`일 가운데 종목과 지수의 일수익률이 함께 있는 날로 구한 `cov(종목, 지수) ÷ var(지수)`(보통의 최소제곱 기울기, 둘 다 N−1로 나눔) | `beta_<지수 소문자>_<days>d`(예: `beta_kospi200_252d`) | `days + 1` |

- 종목의 일수익률은 그날과 앞 거래일 모두 거래가 있던 날의 `종가 ÷ 앞 거래일 종가 − 1`(분할을 맞춘 종가)이다. 거래정지 뒤 다시 시작한 날의 수익률은 짝에 넣지 않는다. 그 하루가 정지 기간 전체의 움직임이라 지수의 하루와 짝이 맞지 않기 때문이다(4.2의 변동성은 그 하루를 넣는다는 점이 다르다).
- 지수의 일수익률은 [index_returns](#101-시장의-요약-값)이고, 종가가 없는 날은 짝에서 빠진다.
- 짝이 `days`의 3분의 2(올림)보다 적거나 지수 수익률의 분산이 0이면 `None`이다(0으로 채우지 않는다). 4.2의 변동성과 같은 3분의 2 규칙이다.
- `days`는 3 이상 1,000 이하다. 252일은 1년의 일봉이고 전략이 쓰는 값이다. 예측 실험의 통계량으로 쓰면 창이 9.3의 한도에 걸린다(예측 20일이면 `days` 189까지).
- 그날 뒤의 시세는 읽지 않는다(창 안의 값만 쓴다).
- 수익률은 가격만이다. 현금 배당은 넣지 않는다(사용자 결정). 지수도 가격 지수(KOSPI200)다.

## 11. 시세 밖의 자료로 만드는 통계량

곧 모을 새 자료 넷(투자자별 매매, 공매도, 신용 잔고, 대차)으로 만들 통계량을 **결과를 보기 전에** 정한 설계다(M10-T3). 코드는 자료의 저장 모양이 정해진 뒤에 만든다. 지금의 통계량 11개(1층 시도 33)는 모두 시세와 거래량에서 나와 새것을 찾아도 서로 닮는다. 시세 밖의 자료로 지금과 다르게 움직이는 예측을 찾는 것이 뜻이다(S72). 증거와 출처는 [새 자료 조사](../../../reference/research/새자료조사.md)에 있다.

- **자료.** 리드가 불러 보니 넷 모두 2016-01-04부터, 폐지 종목까지 온다. **수량은 넷 모두 그날의 원래 수량**이다(분할을 미리 맞추지 않은 그날의 주식 수, 리드가 불러 확인).
  - 투자자별 매매: 외국인·개인·기관(증권·투신·사모·은행·보험·기금)의 순매수와, 매수·매도의 수량과 금액.
  - 공매도: 그날의 수량, 금액, 비중. 순보유 잔고는 없다.
  - 신용: 융자와 대주의 신규·상환·잔고, 그리고 잔고율. 기준일은 매매일(`deal_date`)이다.
  - 대차: 신규·상환·잔고의 수량과 금액.
- **증거는 약하다.**
  - 투자자별 순매수가 표본 밖에서 수익을 맞힌다는 근거는 약하다. 공매도는 한 달 뒤를 맞힌다는 초록 하나뿐이다. 신용 잔고는 근거를 찾지 못했다.
  - 그래서 아래 통계량은 강한 가설이 아니라, 알파 검사(Models.md 13절)에 올릴 **다르게 움직일 만한 후보**의 목록이다.
  - 방향은 모델이 배우므로 아래의 "예측 방향"은 검사 결과를 읽을 때의 가설일 뿐이다. 식으로 적으면 바깥의 부호는 떨어진다(9.4).

### 11.1 식에 들어가는 새 입력

새 통계량은 모두 [식](#9-식으로-적는-통계량)으로 적는다. 숙제와 에이전트가 같은 입력으로 섞은 알파를 스스로 만들 수 있게 하려는 것이다. 9.2의 입력 다섯(`open`, `high`, `low`, `close`, `volume`)에 아래를 더한다.

| 입력 | 뜻 | 단위(9.5의 크기 검사) | 늦춤(11.2) |
| --- | --- | --- | --- |
| `foreign_net` | 외국인 순매수 수량(매수 − 매도, 주) | 1(거래량과 같음) | 1 |
| `individual_net` | 개인 순매수 수량 | 1 | 1 |
| `institution_net` | 기관 합계 순매수 수량 | 1 | 1 |
| `pension_net` | 기관 가운데 기금(연기금 등)의 순매수 수량 | 1 | 1 |
| `short_volume` | 그날 공매도 수량 | 1 | 1 |
| `credit_balance` | 신용 융자 잔고 수량(매매일 기준) | 1 | 3 |
| `credit_ratio` | 신용 융자 잔고율(잔고 ÷ 상장주식수, 비율로 바꿈) | 0(숫자) | 3 |
| `lending_balance` | 대차 잔고 수량 | 1 | 3 |

- **수량으로 준다. 금액은 주지 않는다.** 순매수와 잔고를 같은 날의 거래량으로 나누면 단위가 0이 되어 9.5의 크기 검사를 그대로 지난다. 그러면 큰 종목에 쏠리지 않는 비율이 된다. 금액(원)은 단위 0이라 크기 검사에 걸리지 않으므로, 넣으면 `foreign_value + returns` 같은 섞음을 막을 수 없다. 금액은 저장만 하고(11.6) 식의 입력에는 넣지 않는다.
- **상장주식수로 나누지 않는다.** 저장소의 상장주식수는 2019년까지 비어 있어([Data.md 16.8](Data.md#168-상장주식수가-빈-연도)) 확인 구간(2016~2019)에서 계산되지 않는다. 그래서 거래량으로 나눈다. 신용 잔고율만 자료가 상장주식수로 나눈 값을 직접 주므로 그대로 쓴다.
- **분할: 쓰는 날의 주식 수로 맞춰 넘기고, 계산기는 `volume`과 똑같이 나눈다.** 자료의 수량은 기준일의 원래 수량이다. backtest의 `daily_series`는 자리 `d`(쓰는 날)에 기준일 `t = d − L`의 원래 수량 × `F(t, d)`(기준일 다음 날부터 `d`일까지 배율의 곱, [3.2](#32-기준-가격과-수익률)의 `F`)를 둔다. 그러면 그 값은 `d`일의 원래 `volume`과 같은 주식 수이고, 계산기는 그것을 `volume`과 똑같이 나눠 이어 붙인다(9.5). 결과는 기준일의 값을 자료 첫날부터 `t`일까지의 배율로 나눈 것과 같다.
  - 차례가 틀리면 어긋난다. 기준일의 배율로 미리 나눠 넘기면 계산기가 한 번 더 나누어 두 번 나뉘고, 늦춘 값을 그대로 넘기면 분할한 날부터 `L`일 동안 분할 전의 수량이 분할 뒤의 배율로 나뉜다(50 대 1이면 사흘 동안 50분의 1). 계산기는 창 안의 배율만 알므로 창보다 앞선 분할도 `daily_series`가 맞춰 넘겨야 한다.
  - `credit_ratio`는 비율이라 둘 다 하지 않는다(곱하지도 나누지도 않는다).
  - 시험: 분할한 날과 그 뒤 `L`일 동안 `lending_balance/delay(volume,3)`이 분할 앞과 이어진다. 창보다 앞서 분할한 종목의 값이 맞다. `count`를 바꿔도 같은 날의 값이 같다. 두 번 나뉘지 않는다.
- **허락 목록.** 위 여덟이 식이 읽을 수 있는 새 입력의 전부다. 기관의 나머지 다섯(증권·투신·사모·은행·보험)과 대주, 신규·상환 수량은 저장만 한다. 시험할 가짓수를 늘리지 않으려는 것이다. 목록은 [EXTERNAL_INPUTS](../../../src/roboframework/features/formula_text.py#EXTERNAL_INPUTS)(이름 → 분할하면 배율의 몇 제곱으로 바뀌는지: 수량 1, `credit_ratio` 0)이고, 목록 밖의 이름은 `FormulaError`다. 더하려면 이 표와 그 목록을 고친다.
- **부품의 판은 올리지 않는다.** 입력을 더해도 이미 있는 식의 글, 값, 열 이름이 바뀌지 않는다(9.8에서 연산자를 더할 때와 같은 까닭). 판을 올리면 식을 고른 지금 실험의 ID가 모두 바뀐다. 새 입력을 쓰는 식은 글이 달라 저절로 다른 실험이다.
- **부품과 자료의 종류.** [DataKind](../../../src/roboframework/features/parts.py#DataKind)에 `investor_flows`, `short_selling`, `credit`, `lending`을 더한다. `formula`와 `formula_path` 부품은 `data_for(params)`로 식이 읽는 입력에 따라 이것들을 더해 밝히고(통계량의 기본은 부품의 `data`), `external_inputs(params)`로 읽는 입력의 이름을 밝힌다. 식은 [Formula.external_inputs](../../../src/roboframework/features/formula_text.py#Formula.external_inputs)로 안다. 새 입력을 쓰지 않는 식은 지금과 바이트까지 같다(열 이름, 창, 맞춘 글).
- **창.** 9.3의 규칙 그대로다. 새 입력도 하루다. 아래 통계량의 창은 가장 긴 것이 83일이라 예측 20일에서도 190일의 한도 안이다.

### 11.2 언제 알 수 있는가

결정은 그날 장이 끝난 뒤에 하고 매매는 다음 날 시가에 한다(5.1). 입력의 `t`일 값은 **자리 `t`의 정한 시각에 쓸 수 있는 가장 최근 값**이다. 늦춤 `L`이면 기준일 `t − L`의 값이다. 늦춤은 **시장의 거래일**로 센다(그 종목이 거래한 날이 아니다).

- **정한 시각.** 자리 `d`의 정한 시각은 **`d`의 다음 거래일 07:00(한국 시각)**이다. 매일 아침 07:30의 목표 만들기(배포의 목표 서비스) 앞이고, 주말과 휴장일 사이에 온 값도 든다. 그 뒤에 온 값은 목표를 08:30까지 다시 만들더라도 자리 `d`에 쓰지 않는다. 백테스트와 실제 목표가 같은 값을 보게 하려는 것이다. 이 절과 12절에서 "그때 알던"은 모두 이 시각을 뜻한다.

| 자료 | 공표 | 늦춤 `L`(처음 값) | 까닭 |
| --- | --- | --- | --- |
| 투자자별 매매 | 그날 장 마감 뒤. 잠정 값이 먼저 나오고 저녁에 확정된다고 알려져 있다(공식 시각은 확인하지 못함) | 1 | 한꺼번에 채운 지난 날에서는 정한 시각에 확정 값이 있었는지 가릴 수 없다. 하루 늦추면 늘 확정 값이다. |
| 공매도 그날 수량 | 그날 장 마감 뒤 | 1 | 위와 같다 |
| 대차 잔고 | 확인하지 못함 | 3 | 확인할 때까지 신용과 같게 둔다(리드) |
| 신용 융자 잔고, 잔고율 | 매매일(`deal_date`) 기준의 잔고가 결제일(이틀 뒤)에 알려진다 | 3 | 결제일에 알려지고, 다시 하루를 늦춘다 |

- **늦춤을 거는 곳은 한곳이다.** backtest의 `PastMarketData.daily_series`가 새 입력의 열을 만들 때, `count`로 날을 자르기 **앞에** 늦추고 11.1대로 쓰는 날의 주식 수로 맞춘다. 자른 뒤에 늦추면 창의 앞쪽 `L`일이 비기 때문이다. 식과 부품은 늦춤을 모르고, `delay`를 따로 적지 않아도 앞날을 보지 않는다.
- **구간은 자료마다 날마다 모으기를 시작한 날로 가른다.** 자료마다 그날을 저장한다(11.6). 기준일이 그날보다 앞이면 한꺼번에 채운 구간이고, 그날 이후면 값이 늦게 왔어도 날마다 모은 구간이다. 처음 받은 시각으로 가르면 늦게 온 줄이 한꺼번에 채운 구간처럼 읽혀 그날 밤에 없던 값을 쓰게 된다.
- **자리 `d`에는 기준일 `d − L`의 값만 둔다.** 한꺼번에 채운 구간은 그 줄의 마지막 값을 쓴다. 날마다 모은 구간은 자리 `d`의 정한 시각에 알던 판(11.6의 바뀐 값 기록)을 쓴다. 그때 그 줄이 없었으면 빈값이고, 나중에 와도 그 자리를 채우지 않는다. 그 뒤에 고쳐진 값도 그 자리에는 쓰지 않는다.
  - 시험: 늦게 온 줄(그 자리는 빈값이고 뒤의 자리도 그 값을 끌어 쓰지 않음), 고쳐진 줄(고치기 전의 자리는 앞 값), 시작한 날의 앞뒤.
- 실험이 새 입력을 쓰는데 저장소에 그 열이 없으면 빈값이 아니라 `ValueError`다(9.5의 시가·고가·저가와 같은 까닭: 모든 종목이 조용히 빠지지 않게).
- 늦춤 하루가 5일 예측에서 버리는 몫은 크지 않을 것이다. 투자자별 매매는 지난 수익을 따라 움직여(조사의 Choe·Kho·Stulz) 하루 사이에 크게 바뀌는 정보가 적다. 재 보지는 않았다.
- **늦춤을 줄이는 것은 나중의 일이다.** 날마다 모으며 처음 받은 시각을 적고, 63거래일 동안 늘 확정 값이 정한 시각 전에 왔으면 늦춤을 줄인 판을 새 입력(예: `foreign_net_same_day`)으로 따로 둔다. 같은 입력의 늦춤을 바꾸면 지난 실험의 값이 바뀌므로 입력의 이름을 바꾼다. 대차의 공표가 확인되면 같은 방법으로 줄인다.

### 11.3 비거나 할 수 없는 날

**0으로 채우지 않는다**(9.5와 같다). 빈값의 처리는 9.5 그대로다: 기간 안의 남은 값이 `d`의 3분의 2(올림) 이상이면 그것으로 계산하고, 그날 식의 값이 비면 그 종목은 그날 종목군에서 빠진다.

| 경우 | 새 입력의 값 |
| --- | --- |
| 그 종목이 그 기준일에 거래가 없음(거래정지) | 모두 빈값. 시세의 다섯 입력과 같다 |
| 거래는 있었는데 자료에 그 종목의 줄이 없음 | 빈값. "순매수 0"으로 보지 않는다 |
| 자료에 줄이 있고 값이 0 | 0(실제로 사고판 것이 없었다) |
| 새 상장 | 상장일부터 있다. 늦춤만큼 늦게 첫 값이 생기고, 기간 연산자는 3분의 2 규칙에 따라 그만큼 더 늦다 |
| 폐지 | 마지막 거래일까지 있다. 그 뒤의 날은 시세처럼 종목이 없다 |
| **공매도 금지 구간**(아래) | `short_volume`만 빈값. 금지된 날의 0은 "공매도가 없었다"가 아니라 "할 수 없었다"이다. 시장 조성자의 공매도는 금지 중에도 있어 0이 아닌 값이 올 수 있지만 그것도 빈값으로 둔다. 뜻이 다른 값이기 때문이다 |

**공매도 금지 구간**(금융위원회 발표).

| 구간 | 대상 | 이 설계에서 부르는 이름 |
| --- | --- | --- |
| 2020-03-16 ~ 2021-05-02 | 모든 종목 | 모두 금지 |
| 2021-05-03 ~ 2023-11-05 | KOSPI200·KOSDAQ150 구성 종목은 다시 허락되었고, 나머지 종목은 계속 금지 | 일부 허락 |
| 2023-11-06 ~ 2025-03-30 | 모든 종목. 2025-03-31에 모두 다시 허락 | 모두 금지 |
| 그 밖의 날 | 모든 종목 허락 | 허락 |

- **2020-03-16 ~ 2025-03-30은 모든 종목에서 금지로 본다**(리드의 정함: 지수 구성 종목의 이력은 지금 받지 않는다). 일부 허락 구간의 구성 종목을 가리려면 그날그날의 구성 종목이 있어야 하기 때문이다.
- **그래서 공매도 통계량은 열린 구간에서 검사할 수 없다.** 1층의 열린 구간은 2020-01-02에서 시작하므로 그 대부분이 금지 구간이다. 금지된 날은 모든 종목의 `short_volume`이 비고, 그날은 검사(Models.md 13.1: 그날 줄이 10개보다 적으면 뺌)와 실험의 종목군에서 빠진다. 공매도 둘(B1, B2)은 **모으기만 하고 시험은 미룬다**(리드의 정함, 11.5).
- **대차는 금지 중에도 있다.** 대차 잔고는 공매도 말고도 헤지, 시장 조성, 결제에 쓰여 금지 중에도 쌓인다. 그래서 대차 통계량은 빈값으로 두지 않는다. 다만 금지 중의 대차는 공매도의 대리값이 아니므로 뜻이 달라진다. 검사에서 **허락, 일부 허락, 모두 금지**의 세 구간마다 예측력을 따로 적는다(11.5).

### 11.4 통계량 13개

다섯 묶음이다. 식은 9.2의 문법 그대로이고 열 이름은 9.1의 `formula_<해시>`다. 아래의 이름은 설명과 카탈로그(Models.md 13.10)에 쓰는 이름이다. 창은 9.3대로 셈한 것이다. "지금과의 닮음"은 지금 11개와의 순위 상관을 문헌과 자료의 성질로 어림한 것이고, 검사 2(값의 순위 상관)가 실제로 잰다.

**분모는 같은 기준일의 거래량이다.** 입력은 늦춘 값이므로 `t`일의 `foreign_net`은 기준일 `t − 1`의 순매수다. 그래서 거래량도 같은 날로 맞춰 `delay(volume, L)`로 나눈다(늦춤 1이면 `delay(volume,1)`, 3이면 `delay(volume,3)`). 수익률과 견주는 X2도 같은 기준일끼리 견준다.

| 묶음 | 이름 | 식 | 창 | 예측 방향(가설)과 까닭 | 지금과의 닮음(어림) |
| --- | --- | --- | --- | --- | --- |
| F 투자자 흐름 | F1 외국인 20일 흐름 | `sum(foreign_net,20)/sum(delay(volume,1),20)` | 41 | +. 외국 기관이 정보를 더 빨리 반영한다(Park·Chung 2007). 표본 밖에서는 약하다(Kang 2026) | 0.2~0.4. 외국인은 지난 수익을 따라 산다(Choe·Kho·Stulz 1999). 21일 모멘텀과 겹친다 |
| F | F2 외국인 5일 흐름 | `sum(foreign_net,5)/sum(delay(volume,1),5)` | 26 | −. 큰 순매수 뒤에는 되돌림이 있다(Choe·Kho·Stulz). 하루 안의 결과라 5일에서는 가설일 뿐이다 | 0.3~0.4. 5일 모멘텀, 7일 되돌림 × 거래량과 겹친다 |
| F | F3 기관 20일 흐름 | `sum(institution_net,20)/sum(delay(volume,1),20)` | 41 | +. 기관 매수 강도의 상위 사분위가 50일 초과수익이 가장 컸다(고려대 2025, 심사 전) | 0.1~0.3 |
| F | F4 개인 20일 흐름 | `sum(individual_net,20)/sum(delay(volume,1),20)` | 41 | −. 개인의 매매 강도가 높을수록 뒤의 수익이 낮다(같은 글. 개인 심리는 단면 수익을 설명하지 못한다는 반대 보고도 있음) | 0.2~0.4. 개인은 대개 외국인·기관과 반대로 산다. F1·F3과 −0.5쯤일 것이다 |
| F | F5 기금 60일 흐름 | `sum(pension_net,60)/sum(delay(volume,1),60)` | 81 | +. 긴 기간을 보는 투자자다. 근거는 찾지 못했다 | 0.1 아래~0.2. 기금은 거래량에서 차지하는 몫이 작고 천천히 산다 |
| B 공매도 | B1 공매도 20일 비중 | `sum(short_volume,20)/sum(delay(volume,1),20)` | 41 | −. 공매도 활동이 한 달 뒤 수익을 맞힌다. 투자 등급 기업에서만 그렇다(Wang 2023) | 0.2~0.3. 변동성과 거래대금이 큰 종목에 몰린다 |
| B | B2 공매도 급증 | `sum(short_volume,5)/sum(delay(volume,1),5) - sum(short_volume,60)/sum(delay(volume,1),60)` | 81 | −. 갑자기 는 공매도는 새 나쁜 정보다(가설) | 0.1~0.3. 거래량 급증과 겹칠 수 있다 |
| C 신용 | C1 신용 잔고율 | `credit_ratio` | 1 | −. 빚으로 산 개인이 많은 종목은 뒤에 덜 번다(가설. 한국의 종목별 근거는 찾지 못함) | 0.2~0.4. 작고 흔들리는 종목에 몰려 변동성, 20일 최대 수익과 겹친다 |
| C | C2 신용 20일 변화 | `(credit_balance-delay(credit_balance,20))/mean(delay(volume,3),60)` | 83 | −. 오른 뒤 빚으로 따라 산 몫이다(가설) | 0.2~0.4. 21일 모멘텀과 겹친다 |
| L 대차 | L1 대차 잔고 일수 | `lending_balance/mean(delay(volume,3),60)` | 83 | −. 대차 잔고가 공매도 잔고의 대리값이다(공매도 잔고가 많을수록 뒤에 덜 번다는 넓은 근거. 한국의 크기는 확인하지 못함). 대여를 멈추자 수익이 떨어졌다는 국민연금 연구는 반대 방향이다 | 0.1~0.3. 분모가 60일 평균 거래량이라 거래대금과는 음의 상관이 생긴다. 20일 평균을 쓰면 거래량 급증(5일 ÷ 60일)과 겹쳐 60일로 둔다 |
| L | L2 대차 20일 변화 | `(lending_balance-delay(lending_balance,20))/mean(delay(volume,3),60)` | 83 | −. 늘어난 대차는 새 공매도 준비다(가설) | 0.1~0.2 |
| X 섞음 | X1 외국인 매수 속 하락 | `rank(sum(foreign_net,5)/sum(delay(volume,1),5)) * rank(-(delay(close,1)/delay(close,6)-1))` | 60 | +. 외국인이 사는데 값이 내린 종목은 정보 있는 매수가 값에 덜 들어간 것이다(가설). 같은 5일의 수익과 견준다 | 0.3~0.5. 5일 되돌림을 반 넣었다 |
| X | X2 개인의 추격 | `correlation(individual_net/delay(volume,1), delay(returns,1), 20)` | 62 | −. 오르는 날 사는 개인이 많은 종목은 과열이다(가설). 같은 기준일의 순매수와 수익을 견준다 | 0.1~0.3 |

- **큰 종목에 쏠리지 않게.** 모든 흐름과 잔고를 같은 종목의 같은 기준일 거래량으로 나눈다(신용 잔고율은 상장주식수로 나눈 값). 거래대금 상위 200종목 안에서도 큰 종목은 순매수의 크기가 수십 배라, 나누지 않으면 순위가 크기의 순위가 된다. 나눈 값의 분모가 0이면 빈값이다(9.5).
- **창의 까닭.** 20일은 예측 20일과, 5일은 예측 5일과 맞춘다. 60일은 9.6의 순위 종목, 4.2의 변동성과 같다. 표의 창은 9.3대로 셈한 것이라 분모의 `delay`가 20일을 더한다. 11.2의 늦춤은 읽는 쪽이 따로 거슬러 읽으므로 창에 더하지 않는다.
- **숫자 상수를 고르지 않았다.** 창은 5, 20, 60 셋뿐이고, 늦춤의 날 수는 11.2의 표에서 온다.

### 11.5 시험의 차례

새 통계량은 다른 알파와 같은 길로 간다: [알파 검사](Models.md#132-검사-항목)를 지나 [약한 알파 풀](Models.md#1312-두-단계-판정)에 들고, 다음 분기의 1층 계획([Models.md 17.4](Models.md#174-다음-분기에-늘-지킬-것))이 풀에서 고른다.

1. **공매도를 뺀 11개를 처음부터 함께 검사한다.** 13개를 [숙제의 알파 카탈로그](Models.md#1310-숙제의-알파-후보)에 계열 `new_data`로 더하고([new_data_catalog](../../../src/roboframework/models/homework.py#new_data_catalog), 공매도 둘은 `blocked`), 공매도 둘을 뺀 11개를 첫 검사에 올린다(시험한 수 M이 11 는다). 숙제는 계열마다 단계를 따로 둔다(13.10의 E698). 대표만 먼저 올리는 차례는 두지 않는다. M이 11 늘어도 FDR q ≤ 0.2의 문턱은 거의 엄해지지 않고, 차례를 두면 대표의 결과로 나머지를 고르는 길이 생긴다.
2. **자동 변형은 끈다.** 숙제가 이 계열에서 변형을 만들지 않게 `propose_alphas`의 `sources`에서 `variation`의 비율을 0으로 둔다(13.10). 카탈로그의 식만 검사한다.
3. **입력마다 빈 비율을 먼저 잰다.** 검사 전에 입력마다 거래대금 상위 200종목에서 값이 빈 비율을 **검사 기간 전체의 평균**으로 잰다(날마다의 비율을 평균한다). 2%를 넘는 입력을 쓰는 알파는 **그 알파만 따로** 그 입력이 있는 종목으로 줄여 잰다. 다른 알파의 종목(13.1의 "함께 검사하는 알파를 모두 계산할 수 있는 종목")은 바꾸지 않는다. 빈 입력 하나가 모든 알파의 종목을 줄이지 않게 하려는 것이다. 따로 잰 알파는 결과에 그렇게 적고, 따로 잰 알파와 나머지가 서로를 [references](Models.md#138-검사의-공개-인터페이스)로 주어 겹침(값의 순위 상관)을 잰다. 한계: 줄인 종목군에서는 거래정지가 있던 종목의 비율이 작아져, 따로 잰 결과가 정지가 드문 종목 쪽으로 기운다. 결과의 글에 적는다.
4. **공매도(B1, B2)는 미룬다.** 11.3대로 열린 구간 대부분이 금지 구간이다. 막는 곳은 [BLOCKED_INPUTS](../../../src/roboframework/features/formula_text.py#BLOCKED_INPUTS) 한곳이다: `short_volume`을 읽는 식은 글로 적든 숙제나 에이전트가 내든, 부품 `formula`·`formula_path`의 설정값 검사([require_unblocked](../../../src/roboframework/features/formula_text.py#require_unblocked))에서 까닭을 담은 `ValueError`로 거절된다. 실험을 만들 때와 검사 요청(experiments의 `ScreeningRequest`가 후보를 맞출 때)이 모두 이 검사를 거치므로, 검사 번호를 받기 전에 멈추고 시험한 수 M에 들지 않는다. 숙제는 그런 식을 내지 않는다. 식 자체는 읽히고 카탈로그의 B1·B2는 `blocked`로 남는다. 풀 때는 이 목록에서 지운다. 다시 허락된 2025-03-31 뒤의 날이 검사 기간에 504거래일 쌓이면 올린다. 그때까지 모으기는 계속한다.
5. **대차는 세 구간을 따로 적는다.** 검사 결과에 허락, 일부 허락, 모두 금지의 예측력을 따로 적는다(판정은 전체로 한다). 구간의 부호가 다르면 대리값의 뜻이 달라진 것이라 결과의 글에 적는다.
6. **풀에 든 것의 자리.** 17.4의 늘 지킬 것을 따른다: 통계량은 모두 16개까지, 이미 거른 알파(풀에 든 것)만. 새 자료의 알파는 지금 11개와 다르게 움직이는 것이 목적이므로, 같은 판정의 t값이면 기본11과의 값의 순위 상관이 낮은 쪽을 먼저 넣기를 다음 분기 계획에 권한다(정하는 것은 그 계획이다).
7. **풀에 들지 못한 알파의 탐색 자리**(S72). 풀에 들지 못했다고 새 자료의 알파를 모두 버리면 새로운 것을 찾는 시도가 0에 가까워진다. 이 자리는 [17.4](Models.md#174-다음-분기에-늘-지킬-것)의 '탐색의 자리, 한 분기에 하나'와 **같은 자리**다(하나를 더 두지 않는다). 고르는 법도 [13.9의 탐색](Models.md#139-탐색)의 무작위(`explore_candidates`)이고, 새 자료의 알파는 다른 알파와 같이 그 후보에 든다. 탐색이라고 적고, 그 실험도 시도로 센다. 정하는 것은 그 분기의 계획이다.
8. **확인 구간을 본 알파.** 위의 근거 가운데 2016~2019를 표본에 넣은 연구(Wang 2023 등)에서 온 생각은 확인 장부에 그렇게 적는다(Models.md 17.4의 표, 실험 설계 9.6).

### 11.6 data와 connectors에 필요한 것

| 자료 | 줄 하나 | 열 |
| --- | --- | --- |
| 투자자별 매매 | (기준일, 종목) | 투자자 10종(외국인, 개인, 기관 합계, 증권, 투신, 사모, 은행, 보험, 기금, 기타법인)마다 매수·매도·순매수의 수량과 금액. 외국인에 "기타 외국인"이 따로 오면 그것도 |
| 공매도 | (기준일, 종목) | 공매도 수량, 금액(자료가 준 비중은 믿을 수 없어 담지 않는다. 비중은 우리 거래량으로 셈한다) |
| 신용 | (매매일 `deal_date`, 종목) | 융자와 대주의 신규·상환·잔고 수량, 금액(오면), 잔고율. 자료가 결제일도 주면 함께 |
| 대차 | (기준일, 종목) | 신규·상환·잔고의 수량과 금액 |

- **수량은 그날의 원래 수량 그대로 저장한다**(리드가 불러 확인). 분할을 맞추는 일은 읽는 쪽이 시세의 배율로 한다(11.1).
- **자료마다 날마다 모으기를 시작한 날을 둔다.** 그날로 날마다 모은 구간과 한꺼번에 채운 구간을 가른다(11.2).
- **모든 줄에 받은 때를 함께 둔다**: 처음 받은 시각, 마지막으로 다시 받은 시각. 공급원은 지금 자료마다 하나(한국투자증권)라 줄에 두지 않고 Data.md 19절에 적는다. 둘째 공급원이 생기면 칸을 더한다. 날마다 모은 구간에서 정한 시각에 알던 판을 고르고, 늦춤을 줄일지 판단하는 데 쓴다.
- **다시 받으면 덮어쓰되 옛 값을 남긴다.** 잠정 값이 확정되며 바뀌는 일이 있으므로, 같은 줄의 값이 바뀌면 바뀐 시각과 앞 값을 따로 적는다. 날마다 모은 구간은 결정한 날에 알던 판을 읽는다(11.2).
- **종목 코드와 폐지 종목은 시세 저장소와 같은 열쇠**로 둔다. 폐지 종목의 줄이 마지막 거래일 뒤에 오면 버린다.
- **빈 줄과 0을 가린다.** 공급원이 그 종목의 줄을 주지 않은 날은 줄을 만들지 않는다(11.3의 "줄이 없음"). 0으로 채운 줄을 만들지 않는다.
- **크기**: 약 2,800종목 × 약 2,700거래일 ≈ 750만 줄이고, 투자자별 매매가 줄마다 약 60열로 가장 크다. 압축한 열 저장으로 넷을 합쳐 1GB 안팎일 것이다(어림).
- **backtest**: `PastMarketData.daily_series`가 `count`로 자르기 앞에 늦추고(11.2), 쓰는 날의 주식 수로 맞춰(11.1) `DailySeries`에 넘긴다. 9.5의 `full_bars`처럼 그 입력을 쓰는 실험에만 읽게 해 지금 실험을 느리게 하지 않는다(`Experiment.uses_external_data` 같은 표시). 쓰는데 열이 없으면 `ValueError`다.

### 11.7 정한 것과 남은 것

- 정한 것: 쓰는 날의 주식 수로 맞춰 넘김(11.1), 날마다 모으기를 시작한 날로 구간을 가름(11.2), 늦춤 1·1·3·3(11.2, 대차는 확인할 때까지 3), 2020-03-16~2025-03-30은 모든 종목이 공매도 금지(11.3, 리드), 같은 기준일의 거래량으로 나눔(11.4), 공매도를 뺀 11개를 함께 검사(11.5).
- 남은 것: 대차와 신용의 공표 시각. 날마다 모으며 처음 받은 시각으로 확인한 뒤 늦춤을 줄인다(리드).

### 11.8 DailySeries의 새 열

backtest가 채우고 계산기가 읽는 모양이다. 저장(data)과 늦춤·배율(backtest, 11.1·11.2)은 그쪽의 일이고, 여기는 받는 쪽의 약속이다.

- **열.** [DailySeries](../../../src/roboframework/features/series.py#DailySeries)`(…, external=None)`의 `external`은 `{입력 이름: 날마다의 값}`이다. 이름은 11.1의 여덟 가운데 실험이 읽는 것([Experiment](../../../src/roboframework/models/experiment.py#Experiment)의 `external_inputs`, 이름순)이고, 값은 `days`와 같은 길이의 `Decimal | None`이다. 0과 음수(순매수)도 된다. 빈값은 `None`이고 0으로 채우지 않는다(11.3). 이미 만든 자료에는 [DailySeries.with_external](../../../src/roboframework/features/series.py#DailySeries.with_external)`(external)`로 더한다. 맞춘 결과(3.1)는 그대로 들고 간다.
- **값의 모양.** 자리 `d`의 값은 기준일 `d − L`의 값(11.2)이고, 수량은 `d`일의 주식 수로 맞춘 것(× `F(t, d)`, 11.1)이다. `credit_ratio`는 비율(퍼센트가 아니라 0~1)이고 맞추지 않는다. 공매도 금지 구간의 `short_volume`은 `None`이다(11.3).
- **검사.** 목록 밖의 이름이면 `ValueError`, 길이가 다르면 `ValueError`, 값이 `Decimal`이 아니면 `TypeError`다. 들고 있으면 이름순의 튜플로 두고, 없으면 빈 튜플이라 지금의 자료와 같다(`repr`에도 나오지 않는다).
- **계산.** 거래일에 맞춘 값은 `AlignedSeries.external`에 있다. 식의 계산기는 수량을 `volume`과 똑같이 자료 첫날부터 그날까지의 배율로 **한 번** 나누고, `credit_ratio`는 그대로 쓴다. 식이 읽는 입력의 열이 없으면 `ValueError`다(모든 종목이 조용히 빠지지 않게, 9.5).
- **읽을지.** `Experiment.uses_external_data`가 참일 때만 backtest가 그 열을 읽는다. `Experiment.data`에 그 자료의 종류(11.1)가 든다. 새 입력을 쓰지 않는 실험의 `data`는 지금과 같다.
- **자동 검사.** [8.4](#84-자동-검사)의 가짜 시장에는 종목마다 여덟 입력이 있다(빈값, 0, 음수가 섞이고, 분할한 날부터 수량이 두 배, 시세와 따로 뽑아 지금의 가짜 시세가 바뀌지 않음). 그래서 새 입력을 쓰는 식도 같은 검사를 받는다.

| 테스트 | 확인하는 것 |
| --- | --- |
| [features/test_external_inputs](../../../tests/unit/roboframework/features/test_external_inputs.py) | [TestExternalInputs](../../../tests/unit/roboframework/features/test_external_inputs.py#TestExternalInputs): 허락 목록, 단위 검사, 창과 이름, 부품이 밝히는 자료, 새 열이 없는 자료는 지금과 같음. [TestExternalValues](../../../tests/unit/roboframework/features/test_external_inputs.py#TestExternalValues): 분할한 날에 뛰지 않음(두 번 나누지 않음), 창보다 앞선 분할과 자료의 길이를 바꿔도 같은 값, 잔고율은 나누지 않음, 빈값은 0이 아님, 열이 없으면 `ValueError` |
| [models/test_new_data](../../../tests/unit/roboframework/models/test_new_data.py) | [TestNewDataCatalog](../../../tests/unit/roboframework/models/test_new_data.py#TestNewDataCatalog): 13개와 창, 공매도 둘을 막음, 숙제가 막은 것을 고르지 않음. [TestNewDataChecks](../../../tests/unit/roboframework/models/test_new_data.py#TestNewDataChecks): 막지 않은 11개와 `formula_path`가 자동 검사를 지남. [TestBlockedInputs](../../../tests/unit/roboframework/models/test_new_data.py#TestBlockedInputs): 막은 입력은 한 목록이고 카탈로그의 `blocked`와 같음, 실험이 쉬운 글로 거절, 숙제가 내지 않음. [TestExperimentData](../../../tests/unit/roboframework/models/test_new_data.py#TestExperimentData): 실험의 자료와 입력 이름, 지금 실험은 같음 |

## 12. 분기 재무로 만드는 통계량

DART의 다중회사 주요계정(분기·반기·사업보고서)으로 만들 수익성과 실적 놀람의 통계량을 **결과를 보기 전에** 정한 설계다(I82). 코드는 자료가 모인 뒤에 만든다. 받는 모양은 [Connectors.md 6.5](Connectors.md#65-dart-공시-목록) 뒤의 분기 재무 절이 정한다. 11절과 같이 지금 11개와 다르게 움직이는 예측을 찾는 것이 뜻이다(S72).

- **자료.** 2015년은 사업보고서만, 2016년 1분기부터 분기·반기도 온다. 자료가 있는 회사는 2016년 1분기 1,772곳, 2018년 반기 1,965곳, 2023년 사업 2,671곳이다(리드가 불러 셈, 한 해 2,300곳쯤 가운데). **금융회사(은행, 보험, 증권, 지주)는 2023년 3분기 앞의 값이 없다**(12.2). 받는 계정은 자산총계, 부채총계, 자본총계, 매출액, 영업이익, 법인세차감전 순이익, 당기순이익이다. 매출총이익과 현금흐름은 없다. 시가총액은 상장주식수가 2019년까지 비어 있어([Data.md 16.8](Data.md#168-상장주식수가-빈-연도)) 쓰지 않는다. 그래서 장부가 대 시가 같은 가치 지표는 이 설계에 없다.
- **증거.** 수익성(Fama·French 2015의 RMW, Ball 외 2015의 영업 수익성), 분기 ROE(Hou·Xue·Zhang 2015), 실적 발표 뒤의 표류(Bernard·Thomas 1989. 한국에서도 2000년 뒤 미국과 비슷한 크기라는 보고가 있다), 매출 놀람(Jegadeesh·Livnat 2006), 자산 증가(Cooper·Gulen·Schill 2008)는 넓게 보고된 이상 현상이다. 다만 대부분 미국 표본이고 한국의 크기는 확인하지 않았다. 아래의 "예측 방향"은 결과를 읽을 때의 가설이다.

### 12.1 통계량 다섯

식의 문법(9절)으로 적지 않는다. 분기 값, 넉 분기의 합, 한 해 전 분기는 날마다의 연산자로 적을 수 없기 때문이다. 새 통계량 부품 하나(가칭 `fundamental`, 설정값 `name`)가 아래 다섯 가운데 하나를 낸다. 다섯 말고는 만들지 않아 시험할 가짓수를 늘리지 않는다. 기호: `q`는 자리의 정한 시각(11.2)에 알던 가장 최근 분기, `X(q)`는 그 분기의 값(손익은 석 달치, 재무상태는 분기 말), `TTM(X)`는 `q`까지 넉 분기의 합이다.

| 이름 | 식 | 예측 방향(가설)과 근거 | 지금과의 닮음(어림) |
| --- | --- | --- | --- |
| P1 영업 수익성 | `TTM(영업이익) ÷ 자산총계(q)` | +. 수익성이 높은 회사가 뒤에 더 번다(RMW, Ball 외 2015). 매출총이익이 없어 영업이익으로 대신한다 | 0.1~0.3. 변동성과 음의 상관 |
| P2 분기 ROE | `당기순이익(q) ÷ 자본총계(q−1)` | +. Hou·Xue·Zhang의 분기 ROE. 앞 분기 말 자본으로 나눈다. 자본이 0 이하면 빈값 | 0.1~0.3 |
| E1 이익 놀람 | `(당기순이익(q) − 당기순이익(q−4)) ÷ 자산총계(q)` | +. 실적 발표 뒤의 표류. 표준편차로 나누는 SUE는 8분기의 차이가 있어야 해 2019년 전에는 거의 계산되지 않아, 자산으로 나눈다 | 0.1~0.3. 접수 뒤의 1개월 모멘텀과 겹칠 수 있다 |
| E2 매출 놀람 | `(매출액(q) − 매출액(q−4)) ÷ 자산총계(q)` | +. 매출의 놀람도 표류한다(Jegadeesh·Livnat 2006) | 0.1~0.3. E1과 0.3~0.5 |
| G1 자산 증가 | `자산총계(q) ÷ 자산총계(q−4) − 1` | −. 자산을 빨리 늘린 회사가 뒤에 덜 번다(Cooper·Gulen·Schill 2008) | 0.1 아래~0.2 |

- 세전 순이익은 위 다섯에 쓰지 않는다(당기순이익과 거의 같은 정보다). 받아서 저장만 한다.
- 당기순이익은 받은 그대로(연결이면 비지배지분 포함)다. 계정 이름은 받은 글을 아래의 정한 이름과 정확히 맞춰 고르고, 맞는 것이 없으면 그 계정은 빈값이다(비슷한 이름을 추측해 맞추지 않는다). 주요계정 API의 이름 목록(리드가 실제 답으로 확인, 2015~2025년, 회사 600곳까지): 손익(`IS`)의 `매출액`, `영업이익`이나 `영업이익(손실)`, `당기순이익(손실)`, `법인세차감전 순이익`과 재무상태(`BS`)의 `자산총계`, `부채총계`, `자본총계`. `당기순이익(손실)`은 한 보고서에 늘 두 줄이 오는데 값이 모두 같았다(9,073건). 한 줄로 치고, 다르면 모름이다. `영업비용`, `이자수익` 등 다른 이름은 쓰지 않는다.
- 값의 크기는 비율이라 분할과 상관이 없다(9.5의 단위 검사가 필요 없다).

### 12.2 분기 값을 만드는 법

- **분기 값.** 분기·반기 보고서의 손익은 `thstrm_amount`가 석 달치, `thstrm_add_amount`가 그 사업연도의 누적이다(1분기는 둘이 같다, 리드가 실제 답으로 확인). 그래서 1~3분기의 값은 그 보고서의 석 달치를 그대로 쓴다. 사업보고서에는 누적 칸이 없고 `thstrm_amount`가 한 해치이므로, 4분기는 `한 해 − 3분기 누적`이다. 4분기 값은 사업보고서와 3분기 보고서에 함께 기대므로 둘이 모두 정한 시각에 알려져 있어야 하고, 같은 연결·별도와 통화여야 한다. 반기와 3분기는 `누적(k) − 누적(k−1)`과 석 달치를 견줘, 1원이라도 다르면 그 분기를 적어 둔다(값은 석 달치를 쓴다). 재무상태(자산·부채·자본)는 분기 말 값이라 빼지 않는다.
  - **석 달 칸에 누적이 든 줄.** 반기·3분기 보고서의 석 달 칸(`thstrm_amount`)에 누적과 같은 값이 든 줄이 있다. 위의 견줌에서 다르게 나오고, 저장한 자료의 점검은 `quarters_mismatched`로 센다([Data.md 20.8](Data.md#208-명령)). 그 줄의 석 달치는 실제보다 크므로(반기는 두 분기치, 3분기는 세 분기치) P2, E1, E2와 `TTM`이 그 분기에서 부풀 수 있다. 다루는 법은 셋이다.
    - 값을 쓰되 센다: 석 달 칸의 값을 그대로 쓰고 `quarter_check`로 적는다. 규칙이 하나라 단순하고 빈값이 늘지 않지만, 틀린 값이 순위에 든다.
    - 그 분기를 빈값으로 둔다: 어긋난 계정의 그 분기와, 그 분기에 기대는 `TTM`, 놀람을 비운다. 틀린 값은 없지만 빈값이 늘고, 어긋남이 반올림이나 고쳐 적기에서 온 줄(석 달치가 맞는 줄)도 함께 버린다.
    - 누적의 차로 바꾼다: `누적(k) − 누적(k−1)`을 쓴다. 값을 살리지만 앞 보고서가 같은 연결·별도와 통화로 있어야 하고, 어느 칸이 틀렸는지(석 달 칸인지 누적 칸인지)를 가정한다.
    - **처음 값**: 값을 쓰되 센다(지금의 셈이다). 리드가 자료를 채운 뒤 `quarters_mismatched`의 수와 `quarter_check`가 적힌 회사·날의 몫을 보고 셋 가운데 하나로 정한다. 그때까지 이 계열의 결과에는 그 몫을 함께 적는다. 앞 보고서가 없거나 그 판을 모르는 분기는 견줄 수 없어 세지 못한다.
- **연결과 별도.** 그 보고서에 연결(`CFS`)이 있으면 연결, 없으면 별도(`OFS`)를 쓴다. 다만 서로 빼거나 견주는 두 값(누적의 차이, `q`와 `q−4`, `q`와 `q−1`)은 같은 쪽이어야 한다. 다르면 둘 다 별도가 있을 때 별도로 바꾸고, 없으면 그 통계량은 빈값이다.
- **12월 결산이 아닌 회사.** `bsns_year`는 회계연도의 첫 해가 아니고 보고서마다 다르게 붙을 수 있다(3월 결산 039670: 2023년 1분기 보고서가 2023-04~06, 2023년 사업보고서가 2022-04~2023-03, 리드 확인). 그래서 `bsns_year`로 분기를 맞추지 않고 **기간 글(`thstrm_dt`)로만** 맞춘다: 끝날이 분기 말이고, 사업보고서의 기간이 회계연도를 정하며, 회계 분기(1~4)는 그 회계연도의 첫날에서 센다. `q−4`는 **끝달이 열두 달 앞인 분기**다(결산기를 바꾸지 않았으면 한 해 전의 같은 회계 분기와 같다. 바꿨으면 열두 달 앞의 끝달로 찾고, 그 분기가 석 달이 아니면 빈값이다). `TTM`은 연이은 넉 회계 분기다. 결산기를 바꿔 기간이 석 달이 아닌 분기가 생기면, 그 분기가 든 `TTM`과 놀람은 석 달짜리 넉 분기가 다시 쌓일 때까지 빈값이다.
- **금융회사는 이 계열의 가설에서 뺀다.** 은행, 보험, 증권, 지주 12곳에서 2015~2023년 반기의 답이 모두 비었다(리드 확인). 확인 구간(2016~2019)과 열린 구간의 거의 모두에서 금융회사는 다섯 모두 빈값이다.
  - 그대로 두면: 빈 비율이 다섯 모두 2%를 넘어(거래대금 상위 200종목에 금융회사가 여럿이다) 12.5의 규칙대로 알파마다 따로 종목을 줄여 재게 되고, 실험에서는 금융회사가 그 통계량을 쓰는 날마다 종목군에서 빠진다. 결과로는 금융회사를 뺀 종목의 가설이 되는데, 그 사실이 빈값의 규칙 뒤에 숨는다. 2023년 3분기 뒤에는 금융회사가 들어와 같은 통계량의 종목군이 기간 중에 바뀐다.
  - 가운데 순위로 채우면: 금융회사 전체에 같은 값을 주어, 알파가 일부 "금융회사냐 아니냐"를 재게 된다. 0으로 채우지 않는 원칙(9.5)과도 어긋난다. 그래서 채우지 않는다.
  - **정함**: 이 계열은 처음부터 **금융회사를 뺀 종목군의 가설**로 정한다. 금융회사는 DART 기업개황의 업종 코드(KSIC)로 가른다(리드가 불러 확인: 은행 64121, 보험 65121, 증권 66121은 모두 재무가 없고, 일반 지주회사(LG, SK, CJ, GS, 한진칼, HD현대)와 금융지주(KB, 신한, 우리, 메리츠)는 모두 64992인데 앞의 것만 2017·2022년 재무가 있다. 폐지 회사도 코드가 온다).
    - 코드가 64~66이고 64992가 아니면 금융회사다.
    - **64992는 재무로 가른다**: 자리 `d`의 정한 시각 앞에 접수된 2023년 3분기 앞의 정기보고서가 하나라도 있고, 그 모두에 받은 계정이 하나도 없으면 금융회사다(금융지주). 그런 보고서가 하나라도 재무가 있으면 금융회사가 아니다(일반 지주회사). 그때까지 낸 보고서만 보므로 미래를 보지 않고, 2023년 3분기 앞의 보고서만 보므로 그 뒤에 금융지주의 재무가 오기 시작해도 가름이 바뀌지 않는다. "2023년 3분기 앞"은 접수일이 아니라 **보고 기간**으로 본다(나중에 낸 옛 분기의 정정도 옛 분기다). 2023년 3분기 앞의 보고서가 하나도 없는 회사(아직 보고서가 없거나, 첫 보고서가 2023년 3분기이거나 그 뒤)는 **가르지 못함**으로 두어 빈값으로 하고, 그 수를 결과에 적는다. SK스퀘어(402340)는 64992이고 2022년 재무가 없어 금융회사로 갈린다(투자 지주라 뜻으로도 가깝다).
    - **한계**: 업종 코드는 지금 받은 값이라 과거의 업종이 아니다. 업종을 바꾼 회사는 지금의 업종으로 과거를 가른다. 그래서 코드는 받은 날과 함께 저장하고, 검사와 실험은 정한 날에 받은 코드를 굳혀 쓴다(다시 받아도 지난 검사의 종목이 바뀌지 않게). 업종을 바꾼 회사의 몫은 드물 것으로 보고 결과에 따로 세지 않는다. 금융회사는 모든 기간(2023년 3분기 뒤에도) 이 계열의 값이 빈값이다. 종목은 거래대금 상위 200종목에서 금융회사를 뺀 것이고 200개를 다시 채우지 않는다(12.5). 그래서 종목군이 기간 중에 바뀌지 않는다. 금융회사를 넣는 것은 2023년 3분기 뒤의 자료가 504거래일 쌓인 뒤 따로 세우는 가설이다.
  - 금융회사가 아닌데 매출액이나 영업이익이 없는 회사는 그 계정을 쓰는 통계량만 빈값이다.
- **통화.** 원이 아닌 통화로 보고하는 회사(중국, 미국 회사 몇 곳)가 있다. 비율은 **같은 통화끼리만** 셈한다: 한 통계량의 분자와 분모, 견주는 두 분기(`q`와 `q−4`, `q−1`)와 4분기를 만드는 두 보고서가 모두 같은 통화여야 하고, 아니면 빈값이다. 비율이라 통화가 원이 아니어도 값은 같은 뜻이다(환율을 쓰지 않는다).
- **빈 분기.** 보고서가 없거나 필요한 계정이 비면 그 분기는 빈값이다. 앞뒤 분기로 채우거나 0으로 두지 않는다. `TTM`은 넉 분기가 모두 있어야 한다. 그래서 2015년의 분기가 없는 동안(2016년 1~3분기)의 P1은 빈값이다. 2016년 4분기는 한 해치가 곧 `TTM`이다.

### 12.3 미래를 보지 않는다

- **쓰는 날.** 보고서의 값은 **접수일의 다음 거래일**부터 쓴다. 자리 `d`에는 접수일이 정한 시각(11.2)의 날짜보다 앞인 보고서만 든다. 접수일은 공시 목록의 `rcept_dt`다(접수번호의 앞 8자리는 하루 이른 것이 있다, [Connectors.md 6.5](Connectors.md#65-dart-공시-목록)). 공시 목록에 없는 접수번호는 앞 8자리의 날의 **다음 거래일**을 접수일로 본다(달력으로 하루면 금요일의 번호가 월요일 자리에 하루 먼저 든다). 한꺼번에 채운 지난 날에는 접수의 시각을 모르므로 하루를 늦추는 것이 늘 안전하다.
- **정정.** 정정 보고서는 새 접수번호와 접수일을 가진다. 자리 `d`에는 그 분기의 보고서 가운데 정한 시각 전에 접수된 마지막 판의 값을 쓴다. 정정 뒤의 값은 **정정의 접수일부터만** 쓴다. 정정 전 보고서의 접수번호와 접수일은 공시 목록(`last_reprt_at=N`)으로 안다.
- **주요계정은 마지막 정정판만 준다**(접수번호도 마지막 판의 것, 리드 확인). 정정의 몫이 크다: 2017년 사업 21%, 반기 7%, 분기 8%, 2023년 사업 26%, 반기 11%, 분기 6%. 그래서 판마다의 값을 따로 얻는 길에 따라 둘로 정한다. 정정 전후 판의 접수번호와 접수일은 공시 목록(`last_reprt_at=N`)으로 안다.
  - **원본을 받을 수 있을 때**: 2016년부터 처음 판과 정정판을 저마다의 접수번호로 XBRL(`fnlttXbrl.xml`)로 받을 수 있다(리드 확인. 2024년 정정 8건 가운데 3건은 처음 값이 달랐다). 파일이 없는 몫은 약 10%이고, 그 판은 아래의 받을 수 없을 때를 따른다. 받을 수 있는 판은 처음 판의 값은 처음 접수일의 다음 거래일부터, 정정 판의 값은 정정 접수일의 다음 거래일부터 쓴다. 정정이 여럿이면 판마다 같다. 원본에서 같은 일곱 계정을 같은 이름 규칙으로 고르고, 고를 수 없는 판은 아래 규칙을 따른다.
  - **원본을 받을 수 없을 때**: 처음 접수일부터 마지막 정정의 접수일 앞날까지 그 분기의 값은 모른다. 그 분기를 **빈값으로 두고 `q`를 그 앞 분기로 되돌린다**(200일 안이면 앞 분기의 값을 쓴다, 12.4). 정정된 값을 처음 접수일로 당겨 쓰면 그때 몰랐던 값을 쓰게 되기 때문이다. 그 분기에 기대는 다른 값(4분기, `q−4`, `q−1`)도 그동안 모른다. 정정 판의 접수일부터는 마지막 판의 값을 쓴다.
  - **E1에 주는 영향.** 사업보고서의 정정은 21~26%이고 주로 3~5월에 나온다. 원본이 없는 판(약 10%)에서는 그 회사들의 4분기 놀람이 발표 뒤 표류가 가장 큰 몇 주 동안 빠지고(사업보고서는 3~5월), 그동안 E1은 3분기의 놀람(묵은 값)을 낸다. 그래서 E1의 예측력은 낮게 재이고(0 쪽으로 기움), 정정하는 회사(대개 작고 공시가 바쁜 회사)가 덜 대표된다. 결과에 정정으로 되돌린 회사·날의 몫을 적는다. XBRL로 받은 판을 쓰므로 영향은 그 10%의 몫에만 남는다.
- **전기 비교 금액(`frmtrm`).** 나중 보고서의 전기 금액은 회계 변경이나 재분류로 고친 값일 수 있다. 그래서 `q−4`와 `q−1`은 **그 분기의 보고서에서** 읽고, 나중 보고서의 전기 금액으로 바꾸지 않는다. 예외는 2015년 분기의 **손익**(E1, E2의 `q−4`)뿐이다: 2015년 분기 보고서가 없으므로 2016년 각 분기 보고서의 손익 전기 금액(석 달치)을 2015년 같은 분기의 값으로 쓰되, **그 2016년 보고서의 접수일부터** 쓴다(그날 공개된 값이라 미래가 아니다). 결과에 "전기 금액으로 셈"이라고 적는다. 그 2016년 보고서가 정정되었으면, XBRL에서 읽는 처음 판에는 전기 금액이 없어 처음의 전기 값을 알 수 없다. 그래서 마지막 정정의 접수일 앞까지 그 분기의 E1, E2는 빈값이다. 처음 판의 당기 값에 정정판의 전기 금액을 붙이지 않는다.
  - **2015년 4분기의 손익**은 `2016년 사업보고서의 전기(2015년 한 해) − 2016년 3분기 보고서의 전기 누적(2015년 3분기 누적)`이다. 둘 다 2016 사업연도 보고서의 값이라, 2015년 사업보고서의 처음 값과 섞지 않는다. 쓰는 날은 두 보고서 가운데 늦은 접수일의 다음 거래일이다.
  - **재무상태에는 예외가 없다.** 분기 보고서의 재무상태 전기는 직전 사업연도 말이지 한 해 전 같은 분기 말이 아니다. 그래서 G1의 `자산총계(q−4)`는 그 분기의 보고서에서만 읽고, G1은 2016년 4분기(`q−4`가 2015년 사업보고서의 연말)부터 계산된다. P2의 `자본총계(q−1)`도 그 분기의 보고서(2016년 1분기의 앞 분기는 2015년 사업보고서)에서 읽는다.

### 12.4 묵은 값과 빈값

- **며칠까지 쓰나.** 자리 `d`의 값은 `q`의 분기 말에서 **200일(달력) 안**일 때만 쓴다. 분기 보고서는 분기 말 뒤 45일, 사업보고서는 90일 안에 내야 하므로, 다음 분기의 보고가 늦거나 빠져도 한 번은 넘기고 두 번 빠지면 빈값이 된다. 새 보고서가 오면 그날부터 그 값으로 바뀐다(분기 말이 더 늦은 것이 이긴다). 정정으로 값을 모르는 분기는 건너뛰고 그 앞 분기가 `q`다(12.3).
- **빈값.** 통계량이 빈값이면 9.5와 같이 그날 그 종목은 그 통계량을 쓰는 실험의 종목군에서 빠진다. 상장한 뒤 첫 보고서가 오기 전, 재무가 없는 종목(ETF, 리츠 일부), 위의 규칙으로 빈 분기가 그렇다. 0으로 채우지 않는다.
- **분모.** 자산총계·자본총계가 0 이하이거나 빈값이면 그 통계량은 빈값이다. P2의 자본이 음수인 회사는 빼는 것이 뜻이 맞다(음수로 나누면 부호가 뒤집힌다).

### 12.5 시험의 차례

11.5의 규칙을 그대로 따른다.

1. **검사 요청 둘.** 다섯을 [숙제의 알파 카탈로그](Models.md#1310-숙제의-알파-후보)에 계열 `fundamentals`로 더한다. 종목군이 달라(금융회사를 뺌) 새 자료의 11개(공매도 둘은 계속 미룸, 11.5)와 한 요청에 넣지 않고, **같은 때 요청 둘로** 나누어 서로의 알파를 `references`로 주어 겹침을 잰다. 시험한 수 M은 둘을 합쳐 16 는다. 기본11도 둘 다에 `references`로 준다. 짝 후보는 만들지 않는다(`make_pairs=False`). 대표만 먼저 올리지 않고, 자동 변형은 끈다(`sources`의 `variation` 0).
2. **빈 비율.** 이 요청의 종목은 거래대금 상위 200종목에서 금융회사를 뺀 것이고 200개를 다시 채우지 않는다(12.2). 새 자료 요청의 종목은 바꾸지 않는다. 검사 전에 다섯 각각의 빈 비율을 이 종목에서 검사 기간 전체의 평균으로 잰다. 2%를 넘는 것(첫 보고 전의 새 상장, 정정으로 되돌린 분기)은 그 알파만 따로 종목을 줄여 재고 다른 알파의 종목은 바꾸지 않는다. 따로 잰 알파는 서로를 `references`로 주어 겹침을 잰다.
3. **실험에 넣으면** 그 실험에서 금융회사가 통째로 빠진다(값이 늘 비어 종목군에서 빠짐, 12.4). 그래서 지금 모델과 종목군이 달라지고, 견줄 때 그 차이를 적는다.
4. **풀에 들지 못한 것**은 11.5의 탐색 자리(17.4의 한 분기에 하나와 같은 자리)의 후보에 다른 알파와 같이 든다.
5. **확인 구간.** 확인 구간(2016~2019)에는 P1과 G1이 2016년 4분기 보고서(2017년 봄)부터, 2016년의 놀람(E1, E2)은 손익의 전기 금액으로만 계산된다. 이 구간에서 값이 모자란 것은 결과에 적고, 확인 장부(Models.md 17.4의 표)에 위 근거의 연구 가운데 2016~2019를 표본에 넣은 것이 있으면 그렇게 적는다.

### 12.6 data, connectors, backtest, experiments에 필요한 것

- **connectors**: 줄마다 접수번호와 접수일, 연결·별도, 재무제표 종류, 계정 이름(받은 그대로), 기간 글, 당기·누적·전기 금액, 통화(I82 → connectors). 처음 판과 정정판의 XBRL(`fnlttXbrl.xml`)을 접수번호로 받는다(12.3).
- **data**: 보고서의 판마다(접수번호) 따로 저장하고 덮어쓰지 않는다. 회사마다의 업종 코드(KSIC, DART 기업개황)를 두어 금융회사를 가른다(12.2). 공시 목록의 정정 관계(처음 판과 정정 판의 접수번호)를 함께 둔다. 계정 이름의 정한 목록.
- **backtest**: 자리 `d`마다 정한 시각에 알던 판으로 12.2~12.4의 값을 만들어 넘긴다(넘기는 모양은 코드를 만들 때 11.8처럼 정한다). 이 통계량을 쓰는 실험에만 읽는다.
- **experiments**: 검사 요청 둘이 서로의 알파와 기본11을 `references`로 받는 길. 지금은 약한 알파 풀에서만 온다(`ScreeningJournal.reference_definitions`). 11.5의 3번(따로 잰 알파와 나머지의 겹침)에도 같은 길이 있어야 한다.

### 12.7 정한 것과 남은 것

- 정한 것: 통계량 다섯과 식(12.1), 1~3분기는 석 달치·4분기는 한 해 − 3분기 누적, 기간 글로만 분기를 맞춤, 연결 우선과 같은 쪽·같은 통화끼리만 견줌, 금융회사(KSIC 64~66, 64992는 2023년 3분기 앞 보고서의 재무로 가름)를 뺀 종목군의 가설(12.2), 접수일(`rcept_dt`)의 다음 거래일부터·정정은 판마다(XBRL)·파일이 없으면 앞 분기로 되돌림·전기 금액은 2015년 손익에만(12.3), 200일과 빈값(12.4), 새 자료 11개와 요청 둘로 16개 검사(12.5).
- 남은 것: XBRL에서 일곱 계정을 고르는 이름 규칙(connectors·data), 업종 코드를 받은 날과 함께 저장(data), 계정 이름의 정한 목록(data).

**출처**: Fama·French 2015 "A five-factor asset pricing model"(https://doi.org/10.1016/j.jfineco.2014.10.010), Ball·Gerakos·Linnainmaa·Nikolaev 2015 "Deflating profitability"(https://doi.org/10.1016/j.jfineco.2015.02.004), Hou·Xue·Zhang 2015 "Digesting anomalies"(https://doi.org/10.1093/rfs/hhu068), Bernard·Thomas 1989(https://doi.org/10.2307/2491062), Jegadeesh·Livnat 2006(https://doi.org/10.1016/j.jacceco.2005.10.003), Cooper·Gulen·Schill 2008(https://doi.org/10.1111/j.1540-6261.2008.01370.x), 한국의 표류: Eom·Hahn·Sohn 2019(https://econpapers.repec.org/RePEc:eee:pacfin:v:53:y:2019:i:c:p:379-398), DART 다중회사 주요계정 개발가이드(https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019017, 2026-12-26에 읽음).

### 12.8 부품과 받는 입력

12.1의 다섯을 내는 부품과, backtest가 채워 넘길 바깥 입력의 약속이다(I82). 11.8의 `DailySeries.external`을 같이 쓴다. 자료가 채워지기 전에는 막아 둔다.

- **부품.** [Fundamental](../../../src/roboframework/features/fundamental_parts.py#Fundamental)(`fundamental`, 설정값 `name`은 `p1`, `p2`, `e1`, `e2`, `g1` 가운데 하나, 열 이름 `fundamental_<name>`, 창 1). 그날의 분자와 분모 두 값만 읽어 `분자 ÷ 분모 − 뺄 값`을 낸다([FUNDAMENTAL_STATISTICS](../../../src/roboframework/features/fundamental_inputs.py#FUNDAMENTAL_STATISTICS)). 자료의 종류는 일봉과 `quarterly_financials`다. 식(9절)의 입력이 아니라서 숙제나 에이전트가 식으로 섞지 못한다.
- **받는 입력.** [FUNDAMENTAL_INPUTS](../../../src/roboframework/features/fundamental_inputs.py#FUNDAMENTAL_INPUTS)의 열 개다. 자리 `d`의 값은 **그날의 정한 시각(11.2)에 알던 값으로 채우는 쪽이 이미 맞춘 것**이다. 금액은 받은 그대로(원으로 바꾸지 않음)이고, 한 통계량의 분자와 분모는 같은 `q`에서 센 아래 표의 분기이고(P2의 분모는 `q−1`, G1의 분모는 `q−4`), 같은 연결·별도, 같은 통화에서 온다(12.2). 원화가 아닌 재무도 한 식 안의 값(지난 분기와 4분기를 만드는 두 보고서 포함)이 모두 같은 통화면 셈하고, 하나라도 통화가 다르면 빈값이다. 분할과 상관없어 배율로 나누지 않는다.

| 통계량 | 분자 입력 | 분모 입력 | 값 |
| --- | --- | --- | --- |
| P1 | `fundamental_p1_numerator` = `TTM(영업이익)` | `fundamental_p1_denominator` = `자산총계(q)` | 분자 ÷ 분모 |
| P2 | `fundamental_p2_numerator` = `당기순이익(q)` | `fundamental_p2_denominator` = `자본총계(q−1)` | 분자 ÷ 분모 |
| E1 | `fundamental_e1_numerator` = `당기순이익(q) − 당기순이익(q−4)` | `fundamental_e1_denominator` = `자산총계(q)` | 분자 ÷ 분모 |
| E2 | `fundamental_e2_numerator` = `매출액(q) − 매출액(q−4)` | `fundamental_e2_denominator` = `자산총계(q)` | 분자 ÷ 분모 |
| G1 | `fundamental_g1_numerator` = `자산총계(q)` | `fundamental_g1_denominator` = `자산총계(q−4)` | 분자 ÷ 분모 − 1 |

- **빈값(`None`)의 뜻**: 그날 그 통계량을 쓸 수 없다. 0으로 채우지 않는다. 채우는 쪽은 다음이면 분자와 분모를 모두 `None`으로 둔다: 금융회사와 가르지 못한 회사(12.2), 한 식 안의 통화가 다르거나 12.2의 연결·별도 규칙을 지킬 수 없음, 기간의 날 수가 석 달의 표준 범위(80~100일, 4분기를 만드는 사업보고서의 한 해는 350~380일, [Connectors.md 6.7](Connectors.md#67-dart-xbrl-원본-재무))를 벗어난 분기가 든 값, 고를 수 없거나 문제로 적힌 계정, 보고서가 없거나 계정이 빔, 200일이 지난 값(12.4), 정정으로 모르는 분기가 `q−1`, `q−4`, `TTM`, 4분기를 만드는 보고서에 든 값(12.3).
- **정정으로 모르는 분기가 `q`일 때**는 `None`이 아니라 `q`를 그 앞 분기로 되돌려 셈한다(200일 안일 때, 12.3과 12.4). 보고서는 있는데 필요한 계정만 비었으면 되돌리지 않고 `None`이다(12.2).
- **재무가 없는 종목**(ETF, 금융회사 등)도 열 개의 열을 모두 두고 값을 `None`으로 채운다. 열이 없으면 실험 전체가 `ValueError`로 멈춘다.
- **책임을 나눔.** 앞날을 쓰지 않는 규칙(접수일 `rcept_dt`의 다음 거래일부터, 정정은 정정의 접수일부터, XBRL의 판, 200일, 분기를 맞추기)은 **모두 채우는 쪽(backtest, data가 저장한 판으로)**의 몫이다. 부품의 몫은 셋이다: (1) 그날 자리의 값만 읽고 앞뒤 날을 보지 않는다(앞날을 바꿔도 값이 같고, 빈 날을 앞 값으로 채우지 않는다). (2) 분모가 0 이하이거나 둘 가운데 하나가 비면 `None`(G1은 분자인 자산총계도 0 이하면 `None`). (3) 쓰는 실험인데 자료에 열이 없으면 `ValueError`([StockHistory.external_value](../../../src/roboframework/features/history.py#StockHistory.external_value)).
- **막음.** [FUNDAMENTALS_BLOCKED](../../../src/roboframework/features/fundamental_inputs.py#FUNDAMENTALS_BLOCKED)([fundamentals_blocked](../../../src/roboframework/features/fundamental_inputs.py#fundamentals_blocked)가 읽음)가 `None`이 아니면 부품의 설정값 검사가 까닭을 담은 `ValueError`로 거절한다. 실험을 만들 때와 검사 요청이 모두 이 검사를 거치므로 자료를 켜지 않은 실험과 숙제는 바로 멈춘다(11.5의 막은 입력과 같은 방식). 숙제의 카탈로그([fundamentals_catalog](../../../src/roboframework/models/homework.py#fundamentals_catalog), 계열 `fundamentals`)에서도 다섯 모두 `blocked`다(Models.md 13.10). 막음을 풀면 숙제는 식이 아닌 카탈로그 알파를 부품의 설정값 검사로 받는다. 자료가 채워지면 이 값을 `None`으로 바꾸고 카탈로그의 `blocked`를 푼다.
- **부품의 판과 지난 실험.** 새 부품과 새 입력 이름만 더했고, 있는 부품의 판, 지난 실험의 ID, 막지 않은 숙제의 식 목록은 바뀌지 않는다. 자동 검사(8.4)의 가짜 시장에는 열 입력을 따로 뽑은 값으로 더했다(앞의 여덟 입력과 가짜 시세는 그대로).

| 테스트 | 확인하는 것 |
| --- | --- |
| [features/test_fundamentals](../../../tests/unit/roboframework/features/test_fundamentals.py) | [TestBlocked](../../../tests/unit/roboframework/features/test_fundamentals.py#TestBlocked): 막으면 까닭을 담아 거절. [TestInputs](../../../tests/unit/roboframework/features/test_fundamentals.py#TestInputs): 열 입력, 열 이름과 창, 자료의 종류, 식의 입력이 아님. [TestCompute](../../../tests/unit/roboframework/features/test_fundamentals.py#TestCompute): 손 계산한 비율, 앞뒤 날을 바꿔도 같은 값, 빈 날을 채우지 않음, 빈값과 0 이하의 분모, 열이 없으면 `ValueError` |
| [models/test_fundamentals_catalog](../../../tests/unit/roboframework/models/test_fundamentals_catalog.py) | [TestFundamentalsCatalog](../../../tests/unit/roboframework/models/test_fundamentals_catalog.py#TestFundamentalsCatalog): 다섯이 모두 막힘, 다른 카탈로그는 그대로, 막는 동안 숙제와 실험이 쓰지 못함, 풀면 숙제가 내고 실험이 자료를 밝힘, 자동 검사를 지남 |

### 12.9 저장한 재무에서 열 입력 셈하기

12.8의 열 입력을 저장한 분기 재무(판마다, [Data.md 20절](Data.md#20-dart-분기-재무))에서 자리 하나씩 셈하는 순수 함수다(I82). [fundamental_fill](../../../src/roboframework/features/fundamental_fill.py)에 있다. 저장소를 부르지 않고, 아래 모양으로 받는다. 저장소에서 읽어 이 모양으로 바꾸고 날마다 부르는 일(잇기)은 backtest의 몫이다.

**받는 모양.**

| 타입 | 칸 | 뜻 |
| --- | --- | --- |
| [CompanyFinancials](../../../src/roboframework/features/fundamental_fill.py#CompanyFinancials) | `industry_code`, `reports` | 정한 날에 굳힌 업종 코드(KSIC, 모르면 `None`)와 정기보고서들 |
| [PeriodicReport](../../../src/roboframework/features/fundamental_fill.py#PeriodicReport) | `report`, `period_end`, `versions`, `listed_month` | 보고서(`Q1`, `HALF`, `Q3`, `ANNUAL`, Data.md 20.1의 이름), 기간의 끝날(당기 글의 끝날), 그 무리(회사, 보고서 이름, 기간, Data.md 20.4)의 판들, 공시 목록 보고서명의 `(YYYY.MM)`인 `(해, 달)`(공시 목록에 없는 무리면 `None`, 처음 값) |
| [ReportVersion](../../../src/roboframework/features/fundamental_fill.py#ReportVersion) | `receipt_no`, `available_at`, `statements` | 판 하나. `available_at`은 Data.md 20.5의 쓸 수 있는 첫 시각(시간대가 있어야 함). `statements`는 `CFS`·`OFS` → 재무. **값 없음과 모름을 가른다**: 받았는데 줄이 없으면 빈 사전, 판의 값을 모르면(정정 앞 판의 XBRL이 없거나 거절됨, 그때 접수된 가장 늦은 판을 읽지 못함) `None` |
| [FinancialStatement](../../../src/roboframework/features/fundamental_fill.py#FinancialStatement) | `fiscal_start`, `quarter_start`, `amounts`, `prior` | 회계연도(누적 기간)의 첫날(모르면 `None`), 반기·3분기 손익 석 달 기간의 첫날(1분기는 쓰지 않고 늘 `fiscal_start`로 날 수를 센다. 사업보고서는 `None`), 계정 → 금액, 같은 보고서의 전기 금액(`frmtrm`, 2015년의 예외에만 씀) |
| [FinancialAmount](../../../src/roboframework/features/fundamental_fill.py#FinancialAmount) | `current`, `cumulative`, `currency`, `current_ok`, `cumulative_ok` | 원 단위 정수 금액(손익의 `current`는 1~3분기 보고서에서 석 달치, 사업보고서에서 한 해치), 누적, 통화, 그 칸을 셈에 써도 되는지(Data.md 20.2의 `*_comparable`, 아래 기간 글의 날 수로 정함. 처음 값이 없어 늘 준다. 전기 금액이면 전기의 글로 정한다). 고를 수 없거나 문제로 적힌 계정은 금액을 `None`으로 |

계정은 [FINANCIAL_ITEMS](../../../src/roboframework/features/fundamental_fill.py#FINANCIAL_ITEMS)의 일곱(Connectors.md 6.7의 이름)이다.

**함수** [fundamental_columns](../../../src/roboframework/features/fundamental_fill.py#fundamental_columns)`(company, *, day, known_at) -> FundamentalFill`. `known_at`(정한 시각, 시간대가 있어야 함) 이하에 쓸 수 있던 판만 보고, 보고서마다 그 가운데 가장 늦은 판(같으면 접수번호가 큰 판)을 쓴다. [FundamentalFill](../../../src/roboframework/features/fundamental_fill.py#FundamentalFill)은 열 개의 값(`Decimal`이나 `None`), 쓴 분기 `q`의 끝날, 결과에 적을 것(`notes`)이다.

- **금융회사**(12.2): 코드가 64~66이고 64992가 아니면 `financial`. 64992는 기간의 끝날이 2023-09-30 앞인 보고서 가운데 그때 쓸 수 있던 판의 값을 아는 것을 보아, 하나라도 계정이 있으면 금융회사가 아니고, 모두 줄이 없으면 `financial`, 볼 보고서가 없으면 `unclassified`다. 모르는 판(`None`)만 있는 보고서는 보지 않는다. 코드가 `None`이어도 `unclassified`다. 둘 다 열 개가 모두 `None`이다.
- **`q`**(12.3, 12.4): 그때 판이 있던 보고서 가운데 기간의 끝날이 가장 늦은 것. 고른 판의 값을 모르면(`None`) 건너뛰고 앞 분기로 되돌린다(`rolled_back:<끝날>`). 줄이 없는 판(빈 사전)은 되돌리지 않고 값이 `None`이다. 보고서가 하나도 없으면 `no_report`, `day − q의 끝날`이 200일을 넘으면 `stale`이고 모두 `None`이다.
- **글의 끝달과 보고서명**: 당기 글의 끝달이 공시 목록 보고서명의 `(YYYY.MM)`과 다른 판은 **모름**이다. 글의 해가 한 해 앞으로 잘못 적힌 판을 글대로 두면 한 해 전 분기의 자리를 차지해 그 분기의 값과 `q−4`를 틀리게 하기 때문이다. 채우는 쪽이 그런 판을 `statements=None`으로 넘기는 것이 규칙이고(아래 표), 함수도 한 번 더 막는다: `listed_month`를 주면 보고서를 `period_end`가 아니라 **그 달의 분기**로 두고, `period_end`의 달이 그와 다르면 그 보고서의 판을 모두 모름으로 보아 `period_mismatch:<글의 끝날>:<보고서명의 해-달>`을 적는다(그 분기가 `q`면 앞 분기로 되돌리고, `q−1`, `q−4`, `TTM`에 들면 `None`이다). `listed_month`가 `None`이면 견주지 않는다. `(해, 달)`의 모양이 아니면 `ValueError`다.
- **같은 끝달의 보고서 둘**: 한 회사에 끝달(`listed_month`를 주었으면 그 달)이 같은 사업보고서가 둘 이상이거나, 사업보고서가 아닌 보고서가 둘 이상이면 어느 것도 고르지 않고 **그 끝달만 모름**으로 두며 `duplicate_reports:<해-달>`을 적는다(그 분기가 `q`면 앞 분기로 되돌리고, 다른 분기와 다른 회사는 그대로 셈한다. 64992를 가를 때도 그 끝달의 보고서는 보지 않는다). `known_at`까지 쓸 수 있던 판이 있는 보고서끼리만 본다: 나중에 접수된 보고서가 지난 날의 값이나 적는 것을 바꾸지 않는다. 정정판은 같은 보고서의 판이므로 한 `PeriodicReport`의 `versions`에 넣고, 따로 나눠 넘기면 겹침이 된다. 같은 끝달의 사업보고서 하나와 분기 보고서 하나는 겹침이 아니고 아래대로 사업보고서가 이긴다.
- **분기 맞추기**(12.2): 보고서를 기간의 끝달로 찾는다. `q−1`은 석 달 앞, `q−4`는 열두 달 앞의 끝달이고, 같은 끝달에 사업보고서와 분기 보고서가 있으면 사업보고서다. `bsns_year`는 쓰지 않는다. 손익의 분기 값은 석 달 기간이 80~100일일 때만 쓴다. 1분기의 석 달 기간은 늘 `fiscal_start`부터 끝날까지다(2018-01-15에 세운 회사의 첫 1분기는 76일이라 쓰지 않는다). 반기·3분기는 `quarter_start`와 `fiscal_start` 가운데 **늦은 쪽**부터다(`fiscal_start`를 모르면 `quarter_start`). 2018-06-01에 세운 회사의 첫 반기는 30일이라 쓰지 않고, 그 반기에 기대는 P2, E1, E2, TTM이 빈값이다. 4분기는 `한 해 − 같은 회계연도(같은 fiscal_start)의 3분기 누적`이고(`fiscal_start`를 모르면 빈값), 사업보고서의 한 해가 350~380일이고 4분기(3분기 끝날의 다음 날부터)가 80~100일일 때만이다. 반기·3분기는 석 달치를 앞 보고서의 누적과의 차와 견줘 다르면 `quarter_check:<끝날>:<계정>`을 적고 석 달치를 쓴다. `TTM`은 `q`부터 넉 분기가 모두 있고 이어질 때(앞 분기의 끝날 다음 날이 다음 분기의 첫날)만이다.
- **연결·별도와 통화**(12.2, 12.8): 한 통계량의 분자와 분모가 기대는 모든 보고서(4분기를 만드는 3분기 보고서 포함)가 연결이 있으면 연결이고, 다르면 모두 별도가 있을 때 별도, 아니면 `None`이다. 모든 값의 통화가 같아야 한다(원화가 아니어도 된다).
- **모르는 판에 기대는 값**: `q−1`, `q−4`, `TTM`, 4분기를 만드는 보고서의 판을 모르면 그 통계량은 `None`이다(12.8).
- **2015년의 예외**(12.3): `q−4`의 끝달이 2016년 앞이고 그 보고서(4분기면 사업보고서나 3분기 보고서)가 없으면, E1과 E2의 `q−4` 손익을 `q` 보고서의 전기 금액으로 낸다(4분기는 `사업보고서의 전기 한 해 − 3분기 보고서의 전기 누적`). 전기 금액도 그 칸의 `*_ok`가 참일 때만 쓴다. 이렇게 셈한 값을 내면 `prior_amounts`를 적는다. XBRL로 읽은 판은 `prior`가 비어 있어 정정 앞에는 값이 없다(12.3과 같다). 재무상태에는 예외가 없다(G1은 2016년 4분기부터).
- **알고 둔 차이.** 2016년 4분기의 `TTM`은 1~4분기 석 달치의 합이라, 1~3분기의 석 달치 합이 3분기 누적과 다르면(위의 `quarter_check`) 사업보고서의 한 해와 조금 다르다.

**backtest가 넘길 것.** 저장소에서 읽어 받는 모양을 채울 때 칸마다 넘기는 값이다. 까닭과 실제 답의 모양은 표 아래에 있다.

| 칸 | 넘기는 값 | 어디서 |
| --- | --- | --- |
| `CompanyFinancials.industry_code` | 정한 날에 굳힌 KSIC 코드, 없으면 `None` | `CompanyStore.read(as_of=정한 날)` |
| `CompanyFinancials.reports` | 공시 목록의 무리(회사, 보고서 이름, 기간) 하나에 `PeriodicReport` 하나. 정정판을 따로 나누지 않는다. 끝달이 같은 사업보고서 둘이나 사업보고서가 아닌 보고서 둘은 그 끝달이 모름이 된다. 공시 목록에 없는 접수번호는 저장한 판의 (회사, 사업연도, 보고서)가 같은 무리가 있으면 **그 무리의 판**으로 넣고, 없을 때만 (회사, 사업연도, 보고서)로 묶어 새 무리로 둔다 | Data.md 20.4의 `report_editions`, `edition_groups` |
| `PeriodicReport.report` | `Q1`, `HALF`, `Q3`, `ANNUAL`. 무리에 저장한 판이 있으면 그 판의 보고서 코드를 쓴다. 저장한 판이 없을 때만 `report_kind`로 정하고, 그것이 `None`이면 그 무리를 넘기지 않는다(`report_kind`는 지금의 결산월로 세어, 결산기를 바꾼 회사의 옛 분기를 잃는다) | 저장한 판의 `report` 열(코드 → 이름은 `REPORT_CODES`), 없으면 Data.md 20.4의 `report_kind` |
| `PeriodicReport.listed_month` | 보고서명의 `(YYYY.MM)`인 `(해, 달)`. 공시 목록에 없는 무리만 `None` | Data.md 20.4의 `parse_report_name` |
| `PeriodicReport.period_end` | 당기 글의 끝날. 무리의 판 가운데 글의 끝달이 `listed_month`와 같은 판의 것을 쓰고, 그런 판이 없으면 아무 판의 것(그러면 함수가 무리 전체를 모름으로 본다) | 주요계정의 `current_period`, XBRL의 기간 |
| `PeriodicReport.versions` | 무리의 모든 판(정한 시각으로 거르지 않아도 된다. 함수가 `known_at`으로 거른다) | 주요계정과 XBRL의 판 |
| `ReportVersion.available_at` | 그 판을 쓸 수 있는 첫 시각 | Data.md 20.5의 `available_at` |
| `ReportVersion.statements` | 연결·별도 → 재무. 받았는데 줄이 없으면 빈 사전. **`None`(모름)**은 셋이다: 정정 앞 판의 XBRL이 없거나 거절됨, 그때 접수된 가장 늦은 판을 읽지 못함, **그 판의 당기 글의 끝달이 `listed_month`와 다름** | `current_editions(groups=…)`, `xbrl_outcomes`, `FinancialAskLog` |
| `ReportVersion.statements`(연결과 별도의 글이 다를 때) | 연결과 별도 가운데 한쪽 글의 끝달만 `listed_month`와 달라도 판 전체를 `None`으로 둔다(맞는 쪽만 남기지 않는다) | `current_period` |
| `FinancialStatement.fiscal_start` | 당기 손익 글의 첫날, 모르면 `None` | `current_period` |
| `FinancialStatement.quarter_start` | 반기·3분기만: 끝날이 든 달의 두 달 앞의 첫날과 글의 첫날 가운데 늦은 쪽. 그 밖은 `None` | `current_period` |
| `FinancialStatement.amounts`, `prior` | 일곱 계정의 당기 금액과, 주요계정에서 읽은 판의 전기 금액(XBRL의 판은 비움) | 계정 이름을 12.1의 목록과 정확히 맞춤. XBRL은 `item` |
| `FinancialStatement.amounts`, `prior`(값이 없는 계정) | 값이 없는 계정은 사전에서 뺀다. 통화가 빈 `FinancialAmount`는 만들 때 `ValueError`로 거절된다 | `current_amount`, `currency` |
| `FinancialAmount.current`, `cumulative`, `currency` | 받은 그대로의 정수 금액과 통화. 고를 수 없거나 문제로 적힌 계정은 `None` | `current_amount`, `current_cumulative_amount` |
| `FinancialAmount.current_ok`, `cumulative_ok` | 글의 날 수가 표준 범위일 때만 참. 전기는 전기의 글로 정하고 당기 끝달의 한 해 앞에서 끝날 때만 참 | Data.md 20.2의 `*_comparable` |

**저장소가 그대로 주지 않는 것**(backtest가 바꿀 때 메울 것, 리드에게 올림).

- 주요계정의 줄에는 계정 이름(`account_name`)만 있다. 일곱 계정은 12.1의 이름 목록과 정확히 맞춰 고른다. XBRL 줄은 `item`이 있어 그대로 쓴다.
- 주요계정의 줄에는 날짜 칸이 없고 기간이 글(`current_period`)이다. 리드가 실제 답으로 확인했다(2015, 2018, 2023, 2025년): 재무상태는 `'2018.06.30 현재'`처럼 날 하나이고, **손익은 늘 회계연도의 첫날부터의 누적 기간**이다(1분기 석 달, 반기 여섯 달, 3분기 아홉 달, 사업 열두 달). 반기와 3분기의 `current_amount`는 석 달치인데도 글은 누적이다. 그래서 `fiscal_start`는 글의 첫날, 끝날은 글의 끝날이고, `quarter_start`는 끝날이 든 달의 두 달 앞의 첫날과 글의 첫날 가운데 늦은 쪽이다(첫 보고서가 반기나 3분기인 새 회사는 거꾸로 셈하면 늘 90~92일이 되기 때문이다. 함수도 `fiscal_start`를 알면 늦은 쪽을 쓴다). `*_ok`는 달 수가 아니라 글의 날 수가 [Connectors.md 6.7](Connectors.md#67-dart-xbrl-원본-재무)의 범위(1분기 80~100, 반기 170~190, 3분기 260~280, 사업 350~380일)에 들 때만 참이다(반기·3분기의 `current`는 석 달치라 `quarter_start`부터의 80~100일로 본다). 2015년 사업보고서에는 결산기를 바꾼 3, 6, 8, 9달짜리가 있었다. XBRL로 읽은 판에 회계연도의 첫날이 없으면 `fiscal_start`를 `None`으로 둔다(그 판에 기대는 1분기와 4분기는 빈값).
- 전기의 글(`prior_period`)도 누적 기간이다(리드가 실제 답으로 확인, 2015, 2016, 2018, 2023, 2025년, 회사 600곳). 거의 모두 당기의 꼭 한 해 앞인데, 한 해에 몇 곳은 아니다: 결산기를 바꾼 회사(당기 1~3월에 전기 4~6월), 새로 세우거나 상장한 회사(글이 없고 금액이 `-`), 잘못 적은 글(전기에 당기와 같은 기간). 그래서 전기의 `*_ok`는 글의 날 수가 맞고 **당기의 끝달과 같은 달의 한 해 앞에서 끝날 때만** 참이며, 글이 없으면 거짓이다. 2015년 사업보고서의 값과 2016년 사업보고서의 전기 값은 794줄 가운데 56줄이 달랐다(나중에 고쳐 적은 것).
- 보고서가 접수되었는데 판의 값을 모른다는 것(`statements=None`)은 저장소의 판 줄만으로는 알 수 없고, 공시 목록의 판(`report_editions`)과 XBRL의 결과(`xbrl_outcomes`)를 함께 보아야 한다. 저장소가 "그때 접수된 가장 늦은 판을 읽지 못했으면 모름"으로 답하게 고치는 중이다.
- 받았는데 줄이 없는 판(빈 사전)은 물은 기록(`FinancialAskLog`)으로 안다.
- 업종 코드는 `CompanyStore.read(as_of=정한 날)`로 굳힌다.

| 테스트 | 확인하는 것 |
| --- | --- |
| [features/test_fundamental_fill](../../../tests/unit/roboframework/features/test_fundamental_fill.py) | [TestHandExample](../../../tests/unit/roboframework/features/test_fundamental_fill.py#TestHandExample): 손으로 셈한 열 개(4분기 빼기, TTM, 한 해 전, 앞 분기), 2015년의 전기 금액, 보고서가 없을 때. [TestFuture](../../../tests/unit/roboframework/features/test_fundamental_fill.py#TestFuture): 정한 시각 뒤의 판과 보고서를 바꾸거나 더해도 같은 값. [TestRules](../../../tests/unit/roboframework/features/test_fundamental_fill.py#TestRules): 정정으로 모르는 분기의 되돌림, 모르는 3분기가 4분기를 비움, 줄이 없는 판은 되돌리지 않음, 200일, 연결·별도, 통화, 석 달이 아닌 분기, 짧은 첫 1분기(`fiscal_start`로 셈), 짧은 첫 반기(늦은 쪽부터 셈), 모르는 `fiscal_start`, 전기의 `*_ok`가 거짓인 2015년 예외, 꼭 주는 두 표시, 누적의 견줌, 금융회사와 64992, 잘못된 모양. [TestPeriodLabel](../../../tests/unit/roboframework/features/test_fundamental_fill.py#TestPeriodLabel): 당기 글의 해가 한 해 앞으로 적힌 판에서 틀린 값이 0(그 분기를 모름으로 둔 것과 같은 값), 맞는 `listed_month`는 값을 바꾸지 않음, 같은 끝달의 분기 보고서 둘과 사업보고서 둘은 그 끝달만 모름(받은 차례와 상관없음, 다른 분기는 그대로), 나중에 접수된 겹친 보고서는 지난 날의 값과 적는 것을 바꾸지 않음, 정정판과, 사업보고서 하나와 분기 보고서 하나는 겹침이 아님, 잘못된 `listed_month` |

## 13. 격리 안에서 계산한 값을 읽는 통계량

에이전트가 쓴 통계량 부품은 호스트에서 돌리지 않는다. 격리 안에서 하루치씩 물어 받은 숫자를 **열 파일**로 쓰고([에이전트 설계 19.7](EngineAgents.md#197-합격한-부품으로-실제-계산하기)), 알파 검사와 실험은 그 파일의 숫자만 읽는다. 이 절은 파일의 모양과 읽는 부품을 정한다. 만들고 잇는 일은 engine, 두는 자리와 실험에 넘기는 일은 backtest의 몫이다. 코드는 [tool_columns](../../../src/roboframework/features/tool_columns.py)다.

### 13.1 열 파일

열 하나가 JSON 줄 파일 하나이고, 이름은 `<파일 전체의 SHA-256>.jsonl`이다. UTF-8이고 줄마다 `\n`으로 끝난다.

| 줄 | 칸 |
| --- | --- |
| 첫 줄(머리) | `format`(`roboframework.tool-column`), `format_version`(1), `key`, 아래의 [ToolColumnInfo](../../../src/roboframework/features/tool_columns.py#ToolColumnInfo) |
| 날마다 한 줄 | `date`, `fingerprint`(그날 안에 보낸 줄의 SHA-256), `values`(종목 코드 → 값) |
| 끝줄 | `days`(날의 수). 이것이 없으면 덜 쓴 파일이다 |

| `ToolColumnInfo`의 칸 | 뜻 | 열쇠에 드나 |
| --- | --- | --- |
| `tool` | 툴 ID(`part.py`의 SHA-256) | 듦 |
| `params` | 툴의 설정값 | 듦 |
| `calculation` | 계산 판([에이전트 설계 19.8](EngineAgents.md#198-툴의-파일과-상태))을 하나로 묶은 SHA-256 | 듦 |
| `universe`, `universe_revision` | 물은 종목을 고른 종목군 부품과 설정값, 그 판 | 듦 |
| `market` | 시장. 종목 코드는 이 시장의 주식이다 | 듦 |
| `window` | 툴이 밝힌 창(거래일). 실험의 창에 그대로 든다 | 툴과 설정값이 정하므로 안 듦 |
| `length`, `needs_scaling` | 흐름을 내는 툴이면 흐름의 길이와, 구조가 크기를 맞춰야 하는지. 숫자 하나를 내면 `null`, `false` | 위와 같음 |

- **열쇠**(`key`)는 표의 "듦"인 칸을 이름순 JSON으로 적은 것의 SHA-256이다. 날을 이어도 열쇠는 그대로이고 파일의 SHA-256만 바뀐다. 날의 구간은 열쇠에 넣지 않는다.
- **값**은 유한한 `float`이거나, 흐름이면 그 길이의 `float` 목록이거나, `null`이다. 정수와 참·거짓은 받지 않는다. 실수는 하나로 되돌릴 수 있게 적으므로 읽은 값이 쓴 값과 비트까지 같다(`-0.0`도).
- **없음은 둘이고 뜻이 다르다.**

| 파일의 모양 | 뜻 | 읽는 쪽 |
| --- | --- | --- |
| 종목이 있고 값이 `null` | 물었더니 부품이 계산할 수 없다고 답함 | 본래 부품이 `None`을 낸 것과 같다. 그 종목을 건너뛰고 다음 종목을 넣는다 |
| 날이나 종목이 없음 | **묻지 않음** | [ToolColumnError](../../../src/roboframework/features/tool_columns.py#ToolColumnError). 건너뛰면 종목군이 조용히 달라진다 |

- **어떤 종목을 물어야 하나.** 실험은 종목군 부품의 점수가 높은 종목부터 내려가며, 통계량이 하나라도 없는 종목을 건너뛰고 정한 수(200개)를 채운다([8.2](#82-종목군)). 그래서 200개만 물으면 하나라도 비는 날에 201번째가 없어 거절된다. 만드는 쪽은 [universe_candidates](../../../src/roboframework/features/selected.py#universe_candidates)`(trading_days, series, days, *, universe, limit) -> {날: 점수가 높은 차례의 종목}`으로 넉넉히 고른다(후보가 `limit`보다 적으면 모두). 얼마나 넉넉히 둘지는 만드는 쪽이 정한다.
- **쓰기**: [write_tool_column](../../../src/roboframework/features/tool_columns.py#write_tool_column)`(folder, info, days, *, expected_days) -> 파일의 SHA-256`. `days`는 이른 날부터의 [ToolColumnDay](../../../src/roboframework/features/tool_columns.py#ToolColumnDay)이고, 날들이 `expected_days`와 꼭 같아야 한다. 하나라도 빠지거나 겹치면 쓰지 않는다. 같은 폴더의 임시 파일에 다 쓰고 디스크까지 내린 뒤 이름을 바꾼다. 읽는 함수는 임시 이름을 열지 않으므로 끊겨도 반쯤 쓴 파일이 읽히지 않는다. 내용이 이름이라 다른 열을 덮지 않는다.
- **읽기**: [read_tool_column](../../../src/roboframework/features/tool_columns.py#read_tool_column)`(folder, sha256) -> `[ToolColumn](../../../src/roboframework/features/tool_columns.py#ToolColumn). 아래는 모두 `ToolColumnError`다: 파일이 없음, 심볼릭 링크나 보통 파일이 아닌 것, 내용의 해시가 이름과 다름, 읽을 수 없는 줄, 모르거나 빠진 칸과 겹친 칸, 모르는 판, 날의 차례가 틀리거나 겹침, 유한하지 않은 값, 길이가 다른 흐름, 끝줄이 없거나 수가 다름, 열쇠가 머리와 다름.
- 한도: 한 줄 4MiB, 파일 1GiB. 메모리에 모두 올린다. 쓰다가 넘으면 [ToolColumnTooLarge](../../../src/roboframework/features/tool_columns.py#ToolColumnTooLarge)(`ValueError`의 바로 아래)이고 쓰던 파일은 남지 않는다. 속성 `limit`이 넘은 한도다: `"line"`(한 줄. 둘 다 넘어도 이것) 또는 `"file"`. 읽다가 넘으면 다른 깨진 파일처럼 `ToolColumnError`다.
- **읽는 쪽은 지문을 견주지 않는다.** 시세가 바로잡힌 뒤에도 옛 파일은 그대로 읽힌다. 지금 자료와 맞는지는 만드는 쪽이 실험 앞에 지문을 견줘 잇는 일(19.7의 "잇기")로 지킨다. 옛 실험이 읽은 값을 다시 볼 수 있어야 하므로 파일은 지우지 않는다.

### 13.2 읽는 부품과 설정 파일

| 부품 | 값 | `params` |
| --- | --- | --- |
| `tool_column`([ToolColumnFeature](../../../src/roboframework/features/tool_columns.py#ToolColumnFeature)) | 종목마다 숫자 하나 | `tool`, `key`, `sha256`, `window` |
| `tool_path`([ToolPathFeature](../../../src/roboframework/features/tool_columns.py#ToolPathFeature)) | 종목마다 흐름 | 위의 넷과 `length`, `needs_scaling` |

- 실험 파일의 `features`에 다른 통계량처럼 적는다. 파일의 해시가 설정값이라 **실험 ID에 저절로 든다.** 실험 파일의 형식은 바뀌지 않고, 있던 실험의 ID와 결과는 그대로다. 열의 자리(폴더)는 적지 않는다. 컴퓨터마다 달라 ID가 달라지기 때문이다.
- `ToolColumnInfo.choice(sha256)`이 적을 `PartChoice`를 만든다. 읽을 때 머리와 설정값이 하나라도 다르면 거절한다.
- 열 이름은 `tool_<툴 ID 앞 16자>_<열쇠 앞 8자>`다. 같은 툴이라도 설정값이 다르면 이름이 다르고, 날을 이은 새 파일은 이름이 같다.
- 이 부품의 `compute`는 늘 `ToolColumnError`다. 종목 코드와 날짜를 모르는 `StockHistory`로는 파일의 자리를 찾을 수 없다. 값은 실행기([compute_selected_features](#82-종목군))가 `tool_columns={파일의 SHA-256: ToolColumn}`에서 꺼낸다. **넘기지 않은 곳은 모두 거절한다.** 그래서 이 길을 모르는 명령이 열을 쓰는 실험을 잘못 돌리지 못한다.
- 묻는 날이 열에 하나라도 없으면 계산을 시작하기 앞에 거절한다.
- [read_tool_columns](../../../src/roboframework/features/tool_columns.py#read_tool_columns)`(folder, features)`가 통계량들이 쓰는 열을 모두 읽어 위의 묶음을 준다. 쓰는 열이 없으면 폴더를 보지 않고 빈 묶음이다.
- **쓰는지 묻기**: [required_tool_columns](../../../src/roboframework/features/tool_columns.py#required_tool_columns)`(features)`와 [Experiment.tool_columns](../../../src/roboframework/models/experiment.py#Experiment.tool_columns)가 쓰는 파일의 SHA-256을 이름순으로 준다. [Experiment.uses_tool_columns](../../../src/roboframework/models/experiment.py#Experiment.uses_tool_columns)가 참이면 매일의 목표와 확인 명령이 거절한다(19.7, 19.10의 6단계).
- **종목군 전체에 하나인 통계량(`UniverseFeature`)은 아직 담지 않는다.** 그 값은 실험이 고른 200종목 모두로 계산하는데, 그 종목들은 같은 실험의 다른 통계량이 비는지에 따라 달라진다. 툴만 보고 미리 계산한 값은 실험마다의 종목과 어긋날 수 있다.
- 툴이 읽는 바깥 입력과 지수는 격리에 보낼 때 이미 쓰였다. 그래서 읽는 부품은 `external_inputs`와 `indexes`를 밝히지 않는다. 실험이 그 자료를 다시 읽을 일이 없다.

### 13.3 시험

| 테스트 | 확인하는 것 |
| --- | --- |
| [features/test_tool_columns](../../../tests/unit/roboframework/features/test_tool_columns.py) | 쓰고 읽은 값이 비트까지 같음, 거절하는 파일, 끊긴 쓰기, 본래 부품과 같은 종목군과 값, 없는 날과 종목의 거절 |
| [models/test_tool_columns_experiment](../../../tests/unit/roboframework/models/test_tool_columns_experiment.py) | 실험 ID, 학습과 예측이 본래 부품과 같음, 있던 실험의 ID가 그대로임, 넘기지 않으면 거절 |
