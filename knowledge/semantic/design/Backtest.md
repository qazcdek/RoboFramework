# 백테스트 설계

이 문서는 백테스트 `roboframework.backtest`의 상세 설계다. 지금은 성과 지표 계산만 정한다. 입력에 쓰는 종목 타입은 [외부 연결 설계의 공통 시장 타입](Connectors.md#3-공통-시장-타입)에, 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 지표는 매수만 하는 정책에 맞춰 직접 정의한다. 지표 계산은 저장소, 정책, 백테스트 실행을 모르고 날짜별 값만 받는다. 그래서 `roboframework.market`과 표준 라이브러리만 가져온다.
- 총자산, 현금, 거래 금액, 지수 값은 `Decimal`로 받는다. 성과 지표는 [투자 모델 설계 1.1](Models.md#11-부동소수점과-decimal의-경계)대로 `float`다. 금액의 합, 차, 비율은 `Decimal`로 계산한 뒤 `float`로 바꾼다.
- 외부 연결과 같은 관례를 따른다([외부 연결 설계의 원칙](Connectors.md#1-원칙)). 값 타입은 바꿀 수 없는 dataclass(키워드 전용)다. 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다.
- 계산할 수 없는 지표는 `None`이다. 0이나 `nan`으로 두면 나쁜 성과와 구분하지 못하거나 비교가 조용히 틀리기 때문이다.
- 합격선은 두지 않는다. M6에서 정한다.

## 2. 패키지 구조

```text
src/roboframework/backtest/
├── __init__.py        # 공개 심볼을 다시 내보냄
└── metrics.py         # 지표의 입력, 결과, 계산 함수
```

- 패키지 루트 [roboframework.backtest](../../../src/roboframework/backtest/__init__.py)가 `metrics`의 공개 심볼을 다시 내보낸다.

## 3. 성과 지표

[roboframework.backtest.metrics](../../../src/roboframework/backtest/metrics.py)에 있다.

### 3.1 DailyRecord

[DailyRecord](../../../src/roboframework/backtest/metrics.py#DailyRecord)는 거래일 하루의 백테스트 결과다.

| 필드 | 타입 | 뜻 |
| --- | --- | --- |
| `day` | `date` | 거래일 |
| `equity` | `Decimal` | 그날 매매와 비용을 반영한 장 마감 총자산(현금 포함). 0보다 크다. |
| `cash` | `Decimal` | 장 마감 현금. 미수금이면 음수일 수 있다. |
| `buy_amount` | `Decimal` | 그날 매수 금액의 합. 0 이상이다. |
| `sell_amount` | `Decimal` | 그날 매도 금액의 합. 0 이상이다. |
| `weights` | `Mapping[Instrument, Decimal]` | 장 마감 보유 종목의 평가액 ÷ 총자산. 보유한 종목만 넣고 모두 0보다 크다. 복사해 읽기 전용으로 담는다. |
| `index_value` | `Decimal` | 비교 지수(KOSPI)의 종가. 0보다 크다. |

- 타입이 틀리면(`day`가 `datetime`인 경우 포함) `TypeError`, 위 범위를 벗어나거나 유한하지 않으면 `ValueError`다.
- `weights`의 합과 `cash`가 `equity`와 맞는지는 검사하지 않는다. 맞춰 넣는 것은 백테스트 실행의 일이다.

### 3.2 기간과 기호

- 기간의 시작 값 `initial_equity`(첫날 매매 전 총자산)와 `initial_index`(첫날 전 거래일의 지수 종가)를 기록과 따로 받는다. 그래서 기록 N개에서 일수익률 N개가 나오고, 첫날의 손익과 비용도 지표에 들어간다.
- 기간 중에 돈을 넣거나 빼지 않는다고 본다. 총자산의 변화는 모두 손익이다.
- `E_t`는 t일의 총자산(`E_0`은 `initial_equity`), `I_t`는 지수 값, `N`은 일수, `K`는 연환산 계수다.
- 일수익률 `r_t = E_t ÷ E_(t−1) − 1`, 지수 수익률 `i_t = I_t ÷ I_(t−1) − 1`, 초과수익 `x_t = r_t − i_t`다.
- 표준편차는 표본 표준편차(N−1로 나눔)다. 표준편차가 1e-12 이하면 **변동 없음**으로 본다. `float` 반올림 오차로 나눠 터무니없이 큰 값이 나오지 않게 하기 위해서다.

### 3.3 지표 정의

[PerformanceMetrics](../../../src/roboframework/backtest/metrics.py#PerformanceMetrics)는 한 기간의 지표다. 계산 함수가 만드는 결과라서 만들 때 값을 검사하지 않는다.

| 필드 | 정의 | 단위 | 높을수록 | 계산할 수 없을 때와 경계 |
| --- | --- | --- | --- | --- |
| `annual_return` | Returns: `mean(r) × K` | 비율/년(0.1 = 10%) | 좋다 | 하루뿐이어도 계산한다. |
| `cagr` | `(E_N ÷ E_0)^(K ÷ N) − 1` | 비율/년 | 좋다 | 하루뿐이어도 계산한다. 기간이 짧아 값이 `float` 범위를 넘으면 `None`. |
| `sharpe` | `mean(r) ÷ std(r) × √K`. 무위험 수익률은 빼지 않는다. | 없음 | 좋다 | 하루뿐이거나 `r`에 변동이 없으면 `None` |
| `information_ratio` | `mean(x) ÷ std(x) × √K` | 없음 | 좋다 | 하루뿐이거나 `x`에 변동이 없으면 `None` |
| `turnover` | 날마다 `((매수 금액 + 매도 금액) ÷ 2) ÷ E_(t−1)`을 구해 평균 | 비율/일(0.1 = 하루 10%) | 나쁘다(거래가 많고 비용이 크다) | 거래가 없으면 0 |
| `fitness` | `sharpe × √(abs(annual_return) ÷ max(turnover, 0.125))` | 없음 | 좋다 | `sharpe`가 `None`이면 `None` |
| `max_drawdown` | `E_0`부터 t일까지의 최고점 `P_t`에 대해 `max((P_t − E_t) ÷ P_t)` | 비율(0.2 = 20% 하락), 0 이상 | 나쁘다 | 하락이 없으면 0 |
| `margin_bps` | `(E_N − E_0) ÷ (매수 금액 + 매도 금액의 기간 합) × 10000` | bps | 좋다 | 거래가 없으면 `None` |
| `average_holdings` | 날마다 센 보유 종목 수의 평균 | 종목 | 좋고 나쁨이 없다(분산 정도를 본다) | 보유가 없으면 0 |
| `average_cash_ratio` | 날마다 `현금 ÷ E_t`의 평균 | 비율 | 좋고 나쁨이 없다(투자하지 않은 몫을 본다) | 늘 계산한다. 미수금이 있으면 음수일 수 있다. |
| `max_weight` | 모든 날, 모든 종목의 비중 중 가장 큰 값 | 비율 | 나쁘다(한 종목에 몰린다) | 보유가 없으면 0 |

- `turnover`의 "한쪽 거래 금액"은 매수와 매도의 평균이다. 종목 하나를 모두 팔고 다른 종목을 그만큼 사면 한 번 바꾼 것으로 센다. `margin_bps`의 거래 금액은 매수와 매도의 합이다.
- `turnover`는 연환산하지 않는다. `fitness`의 하한 0.125가 하루 거래 비율이기 때문이다.

### 3.4 compute_metrics

[compute_metrics](../../../src/roboframework/backtest/metrics.py#compute_metrics)`(records: Sequence[DailyRecord], *, initial_equity: Decimal, initial_index: Decimal, annualization: int = 252) -> PerformanceMetrics`는 한 기간의 지표를 [3.3](#33-지표-정의)대로 계산한다.

- `TypeError`: `records`가 시퀀스가 아니거나 원소가 `DailyRecord`가 아님, 시작 값이 `Decimal`이 아님, `annualization`이 `int`가 아님(`bool` 포함).
- `ValueError`: `records`가 빔, 날짜가 앞에서 뒤로 늘지 않음(같은 날 포함), 시작 값이나 `annualization`이 0 이하.

### 3.5 compute_yearly_metrics

[compute_yearly_metrics](../../../src/roboframework/backtest/metrics.py#compute_yearly_metrics)는 `compute_metrics`와 같은 인자를 받아 연도별 표 `Mapping[int, PerformanceMetrics]`를 이른 연도부터 돌려준다.

- 기록을 `day`의 연도로 나눠 연도마다 `compute_metrics`를 부른다. 첫 연도의 시작 값은 받은 값이고, 다음 연도부터는 앞 기록의 마지막 총자산과 지수 값이다. 기록이 없는 연도는 넣지 않는다.
- 최대 하락률의 최고점은 연도마다 새로 잡는다. 그래서 해를 넘긴 하락은 전체 기간의 지표에서 봐야 한다.
- 오류는 `compute_metrics`와 같다.

### 3.6 채택 전략과의 상관

이미 채택한 전략과 얼마나 같은 움직임인지 잰다. 매수만 하는 전략은 모두 지수를 따라 움직여 그대로 재면 늘 비슷해 보이므로, 지수 몫을 뺀 초과수익 `x_t`로 잰다. 지수에 대한 민감도(베타)는 추정하지 않고 지수 수익률을 그대로 뺀다. 정보비율과 같은 초과수익을 쓰기 위해서다.

- [excess_returns](../../../src/roboframework/backtest/metrics.py#excess_returns)`(records, *, initial_equity, initial_index) -> Mapping[date, float]`: 날짜별 `x_t`. 채택한 전략의 값을 보관해 두고 견줄 수 있다. 오류는 `compute_metrics`와 같다.
- [excess_correlation](../../../src/roboframework/backtest/metrics.py#excess_correlation)`(candidate: Mapping[date, float], adopted: Mapping[date, float]) -> float | None`: 둘 다 있는 날짜의 초과수익으로 잰 피어슨 상관계수. 단위는 없고 −1 이상 1 이하이며, 높을수록 나쁘다(채택 전략과 겹친다).
  - 겹치는 날짜가 3일 미만이거나 한쪽이라도 변동이 없으면 `None`. 이틀이면 값과 관계없이 늘 1이나 −1이기 때문이다.
  - 매핑이 아니거나 키가 `date`가 아니거나 값이 `float`가 아니면 `TypeError`, 값이 유한하지 않으면 `ValueError`.
- 채택 전략이 여럿이면 부르는 쪽이 전략마다 부른다.

## 4. 아직 정하지 않은 것

- 백테스트 실행, 학습·워크포워드·홀드아웃 구간 구분과 잠금, 작은 종목군 검사: 시세 저장소(M2-T2)가 생긴 뒤 이 문서에 더한다.
- 지표의 합격선: M6에서 정한다.

## 5. 테스트

단위 테스트는 [엔진 설계의 테스트](Engine.md#4-테스트) 배치를 따른다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [backtest/test_metrics](../../../tests/unit/roboframework/backtest/test_metrics.py) | [3. 성과 지표](#3-성과-지표): 손으로 계산한 지표 값, CAGR·Sharpe·최대 하락률의 empyrical-reloaded 검산, 거래 없음·변동 없음·하루뿐인 경우, 연도별 표의 시작 값, 초과수익과 상관, 잘못된 입력 |
