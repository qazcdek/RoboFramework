# 백테스트 설계

이 문서는 백테스트 `roboframework.backtest`의 상세 설계다. 성과 지표, 시세 입력, 일 단위 실행기, 검증 구간 나누기와 홀드아웃 잠금을 정한다. 목표 비중 타입은 [투자 모델 설계](Models.md#4-입출력-값)에, 주식 수 계산과 비용 모델은 [자금 배분 설계](Allocation.md)에, 종목과 봉 타입은 [외부 연결 설계의 공통 시장 타입](Connectors.md#3-공통-시장-타입)에, 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 지표는 매수만 하는 정책에 맞춰 직접 정의한다. 지표 계산(`metrics`)은 저장소, 정책, 백테스트 실행을 모르고 날짜별 값만 받는다. 그래서 `roboframework.market`과 표준 라이브러리만 가져온다.
- 실행기는 시세를 추상 클래스 [DailyMarketData](#41-dailymarketdata)로만 받아 시세 저장소의 종류를 모른다. 증권사와 LLM 패키지를 가져오지 않는다.
- 미래 정보를 쓰지 않는다. 전략은 결정하는 날까지의 시세만 볼 수 있고, 결정에 쓴 종가로 체결하지 않는다.
- 총자산, 현금, 거래 금액, 지수 값은 `Decimal`로 받는다. 성과 지표는 [투자 모델 설계 1.1](Models.md#11-부동소수점과-decimal의-경계)대로 `float`다. 금액의 합, 차, 비율은 `Decimal`로 계산한 뒤 `float`로 바꾼다.
- 외부 연결과 같은 관례를 따른다([외부 연결 설계의 원칙](Connectors.md#1-원칙)). 값 타입은 바꿀 수 없는 dataclass(키워드 전용)다. 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다.
- 계산할 수 없는 지표는 `None`이다. 0이나 `nan`으로 두면 나쁜 성과와 구분하지 못하거나 비교가 조용히 틀리기 때문이다.
- 합격선은 두지 않는다. M6에서 정한다.

## 2. 패키지 구조

```text
src/roboframework/backtest/
├── __init__.py        # 공개 심볼을 다시 내보냄
├── metrics.py         # 지표의 입력, 결과, 계산 함수
├── market_data.py     # 시세 입력, 볼 수 있는 날을 막는 시세, 주식 수 배율
├── history.py         # 한 번 읽은 날의 종가·거래량·배율 보관
├── stored_data.py     # 일봉 저장소로 채우는 시세 입력
├── runner.py          # 전략, 일 단위 실행기, 작은 종목군 검사
├── model_strategy.py  # 예측 모델과 매매 정책을 묶은 전략
├── splits.py          # 홀드아웃 경계, 워크포워드 구간
├── validation.py      # 워크포워드 실행: 학습, 예측, 매매, 지표
└── holdout.py         # 시도 장부, 잠금 평가
```

- 패키지 루트 [roboframework.backtest](../../../src/roboframework/backtest/__init__.py)가 위 모듈의 공개 심볼을 다시 내보낸다.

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

## 4. 시세 입력

[roboframework.backtest.market_data](../../../src/roboframework/backtest/market_data.py)에 있다.

### 4.1 DailyMarketData

[DailyMarketData](../../../src/roboframework/backtest/market_data.py#DailyMarketData)는 일 단위 시세를 주는 추상 클래스다. 저장소의 일봉으로 이것을 채우는 구현은 [StoredDailyMarketData](#44-storeddailymarketdata)다. 값 검사는 구현마다 하지 않고 [PastMarketData](#43-pastmarketdata)가 한곳에서 한다.

- `trading_days() -> Sequence[date]`: 시세가 있는 모든 거래일. 이른 날부터 늘어난다.
- `quotes(day: date) -> Mapping[Instrument, DailyQuote]`: 그날의 종목별 시세. 그날 시세가 없는 종목은 넣지 않거나 `bar=None`으로 넣는다.
- `index_close(day: date) -> Decimal`: 비교 지수(KOSPI)의 종가.
- `risk_free_rate(day: date) -> Decimal`: 그날까지 나온 가장 최근의 무위험 수익률. CD 91일 금리의 연이율(%)이라 3.42면 1년에 3.42%다. 0이나 음수일 수 있다. 그 뒤에 나온 값으로 채우지 않는다.

### 4.2 DailyQuote와 주식 수 배율

[DailyQuote](../../../src/roboframework/backtest/market_data.py#DailyQuote)는 한 종목의 하루 시세다.

| 필드 | 타입 | 뜻 |
| --- | --- | --- |
| `bar` | `Bar \| None` | **원주가** 일봉. 거래정지처럼 거래가 없던 날은 `None`이다. |
| `share_factor` | `Fraction` | 그날 장이 열리기 전에 보유 1주가 몇 주로 바뀌는지. 기본값 1. 50대 1 액면분할은 50, 10주를 1주로 합치는 병합은 1/10이다. 거래가 없던 날에도 줄 수 있다. |

- 타입이 틀리면 `TypeError`. 봉이 일봉이 아니거나, 가격이나 거래량이 0이거나, `share_factor`가 0 이하이면 `ValueError`다. 거래가 없던 날을 전날 가격이나 0으로 채운 봉으로 체결하지 않게 하기 위해서다.
- 주식 수는 원주가로 세고, 액면분할 날에는 보유 수량에 배율을 곱한다. 수정주가로 주식 수를 세지 않는 이유는, 수정주가에는 나중에 일어난 분할이 이미 들어 있어 그때 실제로 살 수 있던 수량과 다르고 미래 정보가 섞이기 때문이다. 통계량을 만드는 쪽도 원주가와 그때까지의 배율로 그날 기준 수정주가를 만들 수 있다.
- 배율은 분수다. 1/3 같은 값을 `Decimal`로 두면 3주가 1주가 아니라 0주로 잘리기 때문이다.
- 배율은 [estimate_share_factor](#421-배율-추정)로 추정한다.

#### 4.2.1 배율 추정

[estimate_share_factor](../../../src/roboframework/backtest/market_data.py#estimate_share_factor)`(*, previous_raw, previous_adjusted, raw, adjusted: Decimal, previous_shares, shares: int) -> Fraction`은 바로 앞에 **거래된** 날과 그날의 원주가 종가, 수정주가 종가, 상장주식수로 배율을 추정한다. 시세 구현이 쓴다. 분할 앞뒤에는 거래정지가 있으므로 정지된 날의 값과 비교하지 않는다. 타입이 틀리면 `TypeError`(`bool`도), 0 이하이면 `ValueError`다.

가격과 주식 수 하나만으로는 알 수 없다.

- 가격 비율 `p = (adjusted ÷ raw) ÷ (previous_adjusted ÷ previous_raw)`는 호가 단위로 올린 기준가로 만들어져 주식 수 비율과 조금 다르다. 카카오의 5대 1 분할(2021-04-15)에서 `p`는 279/56(약 4.982)이다.
- 상장주식수 비율 `s = shares ÷ previous_shares`는 이 분할에서 정확히 5다. 하지만 유상증자, 전환사채 전환, 소각, ETF의 설정·환매로도 바뀌고, 무상증자는 권리락일이 아니라 나중의 신주 상장일에 바뀐다.

그래서 사건이 있었는지는 가격으로 가리고, 몇 배인지는 주식 수로 정한다. 다음 말을 쓴다.

- 두 비율의 차이: 큰 쪽을 작은 쪽으로 나눈 값에서 1을 뺀 것.
- 가격 오차: `0.5% + 1원 ÷ previous_adjusted + 1원 ÷ adjusted`. 수정주가가 정확히 어떤 단위로 끊기는지 문서에 없고, 카카오에서는 111,600원이 호가 단위인 112,000원으로 올라 있었다. 그래서 1,000원 이상에서 호가 단위가 가격에서 차지하는 가장 큰 몫인 0.5%와, 싼 가격에서 커지는 원 단위 오차를 함께 허용한다.
- 쉬운 비율: 값이 1 이상이면 분모가, 1보다 작으면 분자가 10 이하인 가장 가까운 분수. 다만 정수이거나 정수의 역수이거나, 분자와 분모가 모두 20 이하일 때만 쉬운 비율로 본다(5, 1/10, 3/2, 13/10). 22/3 같은 값까지 넣으면 7.34대 1 감자처럼 실제로 쉽지 않은 비율이 잘못 맞춰진다.

다음을 차례로 본다.

1. `p`와 1의 차이가 가격 오차 이하면 배율은 1이다. 상장주식수만 바뀐 날(전환사채, 소각, 유상증자와 무상증자의 신주 상장일)은 보유 수량이 그대로이므로 주식 수를 보지 않는다.
2. `p`와 `s`의 차이가 가격 오차 이하면 주식 수 비율을 쓴다(분할, 병합, 감자). `s`에서 **주식 수 오차** 0.01% 안에 쉬운 비율이 있으면 그 비율이고, 없으면 `s`다. 병합에서 단주가 없어져 `s`가 조금 어긋난 경우를 바로잡는다.
3. 둘이 맞지 않으면 가격만 바뀐 날이다(무상증자와 유상증자의 권리락). `p`에서 가격 오차 안에 쉬운 비율이 있으면 그 비율이고, 없으면 `p`다.

주식 수 오차가 가격 오차보다 훨씬 작은 이유는 다음과 같다.

- 호가 단위는 가격의 오차이고 주식 수와는 관계가 없다. 주식 수는 정확한 정수라, 분할이나 병합 자체 때문에 `s`가 어긋나는 것은 1주 미만의 단주만큼이다. 0.01%는 100만 주에서 100주까지의 단주를 받아들인다.
- 넓게 잡으면 쉬운 비율이 아닌 실제 비율을 바꾼다. 0.5%면 0.1~1 사이의 감자 비율 가운데 39%, 0.5~0.9 사이의 인적분할 비율 가운데 49%가 다른 값으로 바뀌고 보유 수량이 많게는 0.5% 어긋난다(고르게 나눈 20,011개로 셈). 0.01%면 각각 0.9%, 1.0%만 바뀌고 많아야 0.01% 어긋난다.
- 대신 분할과 같은 날 전환사채 주식이 상장되면 `s`를 그대로 쓴다. 5대 1 분할에 주식이 0.2% 더 상장되면 5가 아니라 5.01이다. 드문 일이고, 2에 온 `s`는 `p`와 가격 오차 안에 있으므로 어긋남도 그 안이다.

락 구분과 `prtt_rate`는 쓰지 않는다. 위 카카오 분할에서 락 구분은 `00`, 분할 비율은 `0.00`이었다.

상장주식수의 출처(공공데이터포털)는 2020-01-02부터 있다. 처음에는 그날부터의 시세만 쓴다. 시세 구현은 그 전 날을 `trading_days`에 넣지 않으며, 종목의 첫 거래일은 견줄 앞 날이 없으므로 배율을 1로 둔다.

가리지 못하는 경우는 다음과 같다.

- 유상증자 권리락은 권리 가치만큼 주식이 늘어난 것으로 어림한다. 실제로는 돈을 내야 주식을 받는다. `p`가 우연히 쉬운 비율에 가까우면 그 비율이 되어 평가액이 많아야 가격 오차만큼 어긋난다.
- 무상증자는 권리락일에 새 주식을 받은 것으로 본다. 실제로는 신주 상장일까지 팔 수 없다.
- 쉬운 비율이 아닌 감자나 인적분할이 쉬운 비율에서 0.01% 안에 있으면 쉬운 비율로 본다.
- 인적분할은 감자와 구분하지 못한다. 남는 회사의 주식 수가 준 비율만큼 보유 수량을 줄일 뿐, 함께 받는 새 회사의 주식은 넣지 않는다. 그래서 새 회사 몫의 가치만큼 손실로 잡힌다. 주식 수와 가격이 다른 비율로 바뀌면 3의 가격 비율을 쓴다.
- 가격이 0.5% 안쪽으로 조정된 작은 권리락은 1로 보아 그만큼 손실로 잡힌다. 수정주가가 아주 싸면(나중에 크게 분할한 종목의 옛 가격) 가격 오차가 커서 더 큰 권리락도 1로 보고, 몇 원이면 분할도 놓칠 수 있다.
- 분할과 유상증자 권리락이 거래정지 동안 함께 있으면 3의 가격 비율만 쓴다.

### 4.3 PastMarketData

[PastMarketData](../../../src/roboframework/backtest/market_data.py#PastMarketData)`(source: DailyMarketData, last_day: date)`는 `last_day`까지만 보여 주는 `DailyMarketData`다. 전략에 주는 그날까지의 시세와, 진화에 주는 홀드아웃 밖의 시세가 모두 이것이다.

- `last_day`보다 늦은 날의 `quotes`, `index_close`, `risk_free_rate`는 [LockedDataError](../../../src/roboframework/backtest/market_data.py#LockedDataError)를 낸다. 원본을 부르지 않는다. `trading_days`는 `last_day`까지만 준다.
- `last_day`까지의 날인데 거래일이 아니면 `ValueError`다.
- 원본의 값도 검사한다. 거래일이 늘어나지 않거나, 시세의 종목이나 날짜가 요청과 다르거나, 지수가 0 이하이면 `ValueError`, 타입이 틀리면 `TypeError`다. 시세 매핑은 읽기 전용으로 준다.
- `as_of`는 `last_day` 20시 30분(한국 시각)인 `datetime`이다. 그날 시세가 정해진 때로 보는 시각이며 [시세 수집과 같다](Data.md#51-장이-끝난-날).
- `daily_series(count: int | None = None) -> Mapping[Instrument, DailySeries]`: `last_day`까지의 마지막 `count`거래일(주지 않으면 모든 날)의 [통계량 입력](Features.md#31-dailyseries). 그 기간에 거래도 배율 변화도 없던 종목은 없다. 거래가 없던 날은 배율이 1이 아닐 때만 행이 있다. `count`가 1보다 작으면 `ValueError`, `int`가 아니면 `TypeError`다.
  - 날마다 통계량 창을 새로 읽으면 같은 날을 백 번 넘게 읽는다. 그래서 원본을 직접 감싼 `PastMarketData`가 [QuoteHistory](../../../src/roboframework/backtest/history.py#QuoteHistory)([roboframework.backtest.history](../../../src/roboframework/backtest/history.py))에 읽은 날의 종가, 거래량, 배율을 배열로 보관하고, 그것을 다시 감싼 `PastMarketData`가 함께 쓴다. 보관한 날이 더 있어도 자기 `last_day`까지만 준다.
  - 원본은 같은 날에 늘 같은 값을 줘야 한다. 시세를 전략이 아니라 여기에 보관하므로, 전략을 다른 시세에 다시 써도 앞 시세의 값이 섞이지 않는다.
- `risk_free_rates(count: int | None = None) -> Mapping[date, Decimal]`: `last_day`까지의 마지막 `count`거래일(주지 않으면 모든 날)의 거래일별 금리. 모든 거래일에 값이 있고 날짜 순서다. `count`의 검사는 `daily_series`와 같다.
- `origin`: 같은 원본에서 나온 `PastMarketData`끼리만 같은(`is`) 빈 객체. 전략이 계산한 값을 다시 써도 되는지 가리는 데 쓴다. 시세에는 이어지지 않는다.
- Python은 비공개 속성(`_source`)을 읽는 코드까지 막지 못한다. 믿을 수 없는 코드는 격리 실행에서 잠긴 구간의 파일 자체를 주지 않아야 한다([9. 아직 정하지 않은 것](#9-아직-정하지-않은-것)).

### 4.4 StoredDailyMarketData

[StoredDailyMarketData](../../../src/roboframework/backtest/stored_data.py#StoredDailyMarketData)`(data_dir, *, end: date, start: date = 2020-01-02, include_etf: bool = False)`는 [시세 저장소](Data.md)의 국내 일봉으로 채운 `DailyMarketData`다. [roboframework.backtest.stored_data](../../../src/roboframework/backtest/stored_data.py)에 있다. 만들 때 `start`부터 `end`까지(양 끝 포함)를 모두 읽고, 그 뒤에는 파일을 읽지 않는다.

| 값 | 출처 |
| --- | --- |
| 거래일 | 원주가가 저장된 날 |
| `bar` | 원주가 일봉. 거래가 없던 종목은 `None`이다. 저장소에 [DailyQuote](#42-dailyquote와-주식-수-배율)가 받지 않는 봉(거래량이나 가격이 0)이 있어도 거래가 없던 것으로 본다. |
| `share_factor` | 원주가·수정주가 종가와 상장주식수를 [estimate_share_factor](#421-배율-추정)에 넣은 값. 바로 앞에 거래된 날과 견준다. 거래가 없던 날과 종목의 첫 거래일은 1이다. |
| `index_close` | 지수 종가 저장소의 `KOSPI` |
| `risk_free_rate` | 지수 종가 저장소의 `CD91`([금리 저장](Data.md#95-cd-91일-금리)). 그날 값이 없으면 그 앞의 가장 최근 값이다. |

**넣는 종목**

- 주식은 증권그룹이 `ST`(주권)인 것만 넣는다. 리츠(`RT`), 인프라펀드(`IF`), 투자회사(`MF`) 등 다른 그룹은 뺀다. 그룹은 지금 저장된 값 하나이며 날짜별로 다르지 않다.
- ETF는 `include_etf`가 참일 때만 넣는다. 자산 종류로 가리고 증권그룹은 보지 않는다.
- 그룹이 저장되지 않은 주식은 넣지 않고 `unknown_groups: frozenset[Instrument]`로 드러낸다.
- 남은 종목이 하나도 없으면 `ValueError`다. 증권그룹을 아직 받지 않았을 때 현금만 든 백테스트가 조용히 도는 것을 막는다.

**빠진 자료**

| 빠진 것 | 처리 |
| --- | --- |
| 기간에 원주가가 하루도 없음 | `MissingMarketDataError` |
| 원주가는 있는데 지수 종가가 없는 날 | `MissingMarketDataError`. 초과수익을 잴 수 없고, 그날을 빼면 매매일이 사라지기 때문이다. |
| 저장된 원주가의 첫날과 마지막 날 사이에 지수 종가만 있는 날 | `MissingMarketDataError`. 원주가를 받지 못한 거래일이다. 마지막 날 뒤는 원주가가 다음 영업일에 올라오므로 빠진 것으로 보지 않고, 거래일에 넣지도 않는다. |
| 거래된 종목이 있는데 어느 종목에도 수정주가가 없는 날 | `MissingMarketDataError`. 그날 수정주가를 통째로 받지 않은 것이다. |
| 일부 종목만 수정주가가 없는 날 | 그 종목의 그날을 `bar=None`으로 주고 `missing_adjusted: Mapping[Instrument, tuple[date, ...]]`로 드러낸다. |
| 저장된 금리가 하나도 없음 | `MissingMarketDataError`. 메시지가 일봉 수집기의 `DailyBarCollector.collect_interest_rates()`(또는 `collect()`)를 실행하라고 알려 준다. |
| 그날까지 나온 금리가 없거나 30일(달력)보다 오래된 거래일 | `MissingMarketDataError`. 하루 이틀 빠진 것은 앞의 값을 쓰지만, 금리 수집이 멈춘 것을 모르고 옛 금리로 계속 도는 것은 막는다. 30일은 긴 연휴보다 넉넉히 길게 정한 값이다. |
| 바꿔 쓰다가 멈춘 수정주가 | 저장소의 `StorageError`를 그대로 낸다. |

- 수정주가가 없으면 그날 분할이 있었는지 알 수 없다. 배율을 1로 두면 분할이 큰 손실로 보이므로 그날은 사고팔지 못하게 한다. 다음에 두 가격이 다 있는 날을 마지막으로 둘 다 있던 날과 견주므로 그 사이의 분할도 놓치지 않는다. 수정주가 종가가 0이어도 없는 것으로 본다.
- `missing_adjusted`가 크면 결과를 믿지 않는다. 특히 상장폐지된 종목의 수정주가가 통째로 없으면 살아남은 종목만 사는 치우침이 생긴다. 부르는 쪽이 확인한다.
- 원주가에 그날 행이 없는 종목은 상장되지 않은 것으로 보고 넣지 않는다. 수정주가만 있는 날은 쓰지 않는다.
- [MissingMarketDataError](../../../src/roboframework/backtest/stored_data.py#MissingMarketDataError)는 빠진 날 `days: tuple[date, ...]`를 담는다.
- `start`가 2020-01-02보다 이르거나 `end`보다 늦으면 `ValueError`다. 그 전에는 상장주식수가 없다. `start`를 늦추면 첫날 앞의 분할은 보지 않는다. 그때는 보유가 없으므로 주식 수가 틀리지 않는다.

**읽는 방법**

- 저장소의 공개 메서드만 쓴다. 저장소가 주는 봉 객체를 모두 들고 있으면 수 GB가 되므로, 나눠 읽어 종목마다 정수 배열(가격은 만 배)로 옮긴다. `quotes`를 부를 때 그날의 `Bar`를 만든다.
- 먼저 상장주식수를 달마다 읽어 종목을 알아내고, 봉은 종목 100개씩 전체 기간을 읽는다. 한 종목의 수정주가를 한 번에 읽어야, 읽는 사이에 저장소가 바뀌어도 한 종목 안에서 옛 기준과 새 기준이 섞이지 않는다.
- 1,700거래일 × 2,800종목(종목 절반은 나중에 5대 1 분할)의 가짜 자료로 잰 값은 만들기 약 115초, 최대 메모리 약 1.6GB, 모든 날의 `quotes` 한 번씩 약 17초, 날마다 그날 시세만 보는 전략의 `run_backtest` 약 28초다(10코어 Mac). 만들기 시간의 대부분은 저장소가 행마다 봉 객체를 만드는 시간이다. 그래서 한 번 만든 객체를 여러 백테스트에 다시 쓴다.
- `quotes`는 최근에 준 5일만 기억한다. 날마다 지난 여러 달을 다시 요청하는 전략은 느리다. 전략이 필요한 값만 배열로 이어 가는 편이 낫다.

## 5. 일 단위 실행기

[roboframework.backtest.runner](../../../src/roboframework/backtest/runner.py)에 있다. 국내 주식과 ETF만 다룬다.

### 5.1 Strategy

[Strategy](../../../src/roboframework/backtest/runner.py#Strategy)는 날마다 목표 비중을 내는 추상 클래스다. 예측 모델과 매매 정책을 묶는 구현은 [ModelStrategy](#55-modelstrategy)다.

- `decide(market: PastMarketData) -> TargetWeights`: `market.last_day` 장 마감까지의 시세로 다음 거래일의 목표 비중을 정한다. 결과의 `as_of`는 `market.as_of`와 같아야 한다.
- `trades_after(market: PastMarketData) -> bool`: `market.last_day`의 결정으로 다음 거래일에 매매하는지. 기본 구현은 늘 참이라 날마다 매매한다. 정한 날에만 매매하는 전략이 이것을 바꾼다.
- 두 메서드 모두 받은 시세에만 기대야 한다. 같은 전략 객체를 여러 번 실행에 쓰기 때문이다.

### 5.2 run_backtest

[run_backtest](../../../src/roboframework/backtest/runner.py#run_backtest)의 인자는 모두 키워드 전용이고 `BacktestResult`를 돌려준다.

| 인자 | 타입 | 뜻 |
| --- | --- | --- |
| `data` | `DailyMarketData` | 시세 |
| `strategy` | `Strategy` | 전략 |
| `start`, `end` | `date` | 평가할 기간(양 끝 포함) |
| `initial_cash` | `Decimal` | 시작할 때의 원화 현금. 0보다 크다. |
| `cost_model` | `CostModel` | 수수료와 세금. 기본값이 없다. |
| `universe` | `Collection[Instrument] \| None` | 주면 이 종목만 보이고 살 수 있다. 기본값 `None` |
| `skip_threshold` | `Decimal` | 자금 배분의 건너뛰기 기준. 기본값 0.005 |
| `annualization` | `int` | 연환산 계수. 기본값 252 |

- 기간 앞에 거래일이 하나 이상 있어야 한다. 첫 결정을 그날 종가로 하고, 그날 지수가 시작 값이 된다. 앞 거래일이 없거나 기간에 거래일이 없거나 `start`가 `end`보다 늦으면 `ValueError`다.
- 전략이 낸 예외는 그대로 올린다. 결과가 `TargetWeights`가 아니면 `TypeError`다. `as_of`가 다르거나, 원화가 아닌 현금·종목이나 옵션·선물의 비중이 0보다 크거나, `universe` 밖 종목의 비중이 0보다 크면 `ValueError`다.

기간의 거래일 t마다 다음을 차례로 한다.

1. **결정**: t−1일까지의 `PastMarketData`를 전략에 주고 목표 비중을 받는다. 전략의 `trades_after`가 거짓이면 결정을 부르지 않고 t일에는 3을 하지 않는다. 다만 기간의 첫 거래일에는 `trades_after`를 묻지 않고 늘 결정하고 체결한다. 그러지 않으면 다음에 매매하는 날까지 현금만 들고 있게 된다. `trades_after`의 결과가 `bool`이 아니면 `TypeError`다.
2. **주식 수 배율**: t일 시세의 `share_factor`를 보유 수량에 곱한다. 정수로 내리고, 1주가 안 되는 몫은 마지막 평가 가격을 배율로 나눈 값으로 현금에 더한다(단주 대금). 거래가 없는 날에도 한다.
3. **체결**: t일 **시가**로 [allocate](Allocation.md#42-allocate)를 불러 주식 수를 정하고 전량 체결한다. 비중은 전날까지의 정보로 정하고, 시가는 그 비중을 주문 수량으로 바꿀 때만 쓴다. 전날 종가로 수량을 정하면 시가가 뛴 날 현금이 모자라기 때문이다.
4. **평가**: t일 종가로 보유를 평가해 `DailyRecord`를 만든다. 거래 금액은 시가로 체결한 금액이다.

마지막 날의 종가로는 결정하지 않는다. 체결할 날이 없기 때문이다.

**가격이 없는 날**: 봉이 없는 종목은 그날 사고팔 수 없다.

- 보유 종목이면 수량을 그대로 두고 마지막 평가 가격(배율이 있으면 나눈 값)으로 평가한다. 거래가 다시 시작되면 그 뒤의 매매하는 날에 다시 사고판다.
- 사려던 종목이면 그 몫을 현금으로 둔다.
- 매매하는 날에 봉이 없어 사고팔지 못한 종목을 기억했다가 거래가 다시 시작된 날 따로 사고팔지 않는다. 날마다 매매하는 전략은 바로 다음 날의 결정으로 다시 맞추고, 정한 날에만 매매하는 전략은 다음에 매매하는 날까지 그대로 둔다(팔려던 종목은 보유, 사려던 몫은 현금). 매매하는 날이 아닌 날에 매매가 생기지 않고, 며칠 지난 결정으로 거래하지 않기 위해서다. 그 대신 정지됐던 종목을 많게는 한 주기 더 들고 있을 수 있다.
- 묶인 보유가 있으면 총자산 `E`에서 묶인 평가액을 뺀 `V`만 배분한다. 비중의 기준은 그대로 `E`이므로 나머지 비중에 `E ÷ V`를 곱해 넘기고, 합이 1을 넘으면 1이 되게 같은 비율로 줄인다. 건너뛰기 기준에도 `E ÷ V`를 곱한다(1을 넘지 않게).
- 상장폐지로 봉이 영영 없으면 마지막 가격으로 계속 평가한다. 자산을 실제보다 크게 볼 수 있으므로 결과의 `halted`로 드러낸다.

**다루지 않는 것**: 호가 차이, 거래량보다 큰 주문, 상한가·하한가에서 체결되지 않는 주문, 배당, 현금의 이자는 넣지 않는다. 앞의 셋은 성과를 실제보다 좋게, 배당과 이자는 나쁘게 만든다. 특히 현금을 많이 드는 전략은 이자가 빠진 만큼 낮게 보인다.

### 5.3 BacktestResult

[BacktestResult](../../../src/roboframework/backtest/runner.py#BacktestResult)는 사용자에게 보여 줄 자세한 결과다. 매핑은 읽기 전용이다.

| 필드 | 뜻 |
| --- | --- |
| `records` | 날짜별 `DailyRecord`의 튜플. 연도별 표와 초과수익은 이것으로 계산한다. 날마다의 현금 비중은 `record.cash ÷ record.equity`이고, 기간 평균은 지표의 `average_cash_ratio`다. |
| `initial_equity`, `initial_index` | 지표의 시작 값 |
| `metrics` | 전체 기간의 `PerformanceMetrics` |
| `trades` | 날짜별 종목별 매매 수량(양수 매수, 음수 매도). 매매가 없던 날은 넣지 않는다. |
| `total_cost` | 비용의 합 |
| `halted` | 봉이 없는데 보유하던 종목. 날짜별이고 없던 날은 넣지 않는다. |
| `holdings` | 마지막 날의 보유 주식 수 |

### 5.4 작은 종목군 검사

[check_universe](../../../src/roboframework/backtest/runner.py#check_universe)`(*, universe, …) -> UniverseCheck`는 같은 전략을 모든 종목과 `universe`(예: 코스피200)만으로 한 번씩 실행한다. 작은 종목 몇 개에 기댄 성과인지 보기 위해서다. 나머지 인자는 `run_backtest`와 같다.

- [UniverseCheck](../../../src/roboframework/backtest/runner.py#UniverseCheck)는 두 결과 `full`과 `restricted`(`BacktestResult`)를 담는다. 얼마나 떨어지면 불합격인지는 M6에서 정한다.
- `universe`가 비면 `ValueError`, 원소가 `Instrument`가 아니면 `TypeError`다. `run_backtest`의 `universe`도 같다.
- 종목군은 기간 내내 같다. 지금의 지수 구성을 과거에 쓰면 살아남은 종목만 보는 치우침이 생긴다.
- 통계량도 `universe`의 종목만으로 계산된다. 그래서 [ModelStrategy](#55-modelstrategy)처럼 종목군 안의 순위를 쓰는 전략은 순위가 `universe` 안에서 다시 매겨지고, 같은 종목의 예측값도 `full`과 다르다. `full`에서 고른 종목을 추려 낸 결과가 아니라, 같은 규칙을 작은 종목군에 새로 적용한 결과다.

### 5.5 ModelStrategy

[ModelStrategy](../../../src/roboframework/backtest/model_strategy.py#ModelStrategy)`(*, model: PredictionModel, policy: TradingPolicy, rebalance_days: int = 20)`는 예측 모델과 매매 정책을 묶은 `Strategy`다. [roboframework.backtest.model_strategy](../../../src/roboframework/backtest/model_strategy.py)에 있다.

- **고르는 날**: 시세의 첫 거래일을 0번으로 세어 번호가 `rebalance_days`의 배수인 날이다. 시세에만 달려 있어 백테스트를 언제 시작하든, 같은 객체를 몇 번 쓰든 같은 날에 고른다. 시세의 첫날(`StoredDailyMarketData`의 `start`)을 바꾸면 고르는 날도 바뀐다.
- 고르는 날 r에는 r까지의 시세로 다음을 한다.
  1. 마지막 `FEATURE_WINDOW`거래일의 시세와 r의 금리로 [compute_features](Features.md#41-compute_features)를 부른다.
  2. 그 결과의 종목군 **전체**를 `Observation` 하나에 넣는다. 예측 모델의 점수가 함께 넣은 종목에 따라 달라지기 때문이다([투자 모델 설계](Models.md#101-모델의-식)).
  3. `model.predict`의 결과와 같은 `Observation`을 `policy.decide`에 넘긴다.
- 다른 날에는 바로 앞의 고르는 날에 낸 목표 비중을 시각만 바꿔 낸다. 백테스트를 고르는 날 사이에서 시작하면, 시작하기 전의 고르는 날을 그날까지의 시세로 계산한다.
- `trades_after`는 고르는 날에만 참이다. 그래서 매매는 고르는 날의 다음 거래일에만 있고, 그 사이에 비중이 벌어져도 사고팔지 않는다. 백테스트의 첫 거래일만 예외로, 앞서 고른 목표 비중을 산다([5.2](#52-run_backtest)).
- 고르는 날의 종목군이 비면 모두 원화 현금이다. 통계량의 가장 긴 창이 126거래일이라 시세의 처음 126거래일은 늘 비고, 종목마다 이력이 모자라면 더 늦어진다.
- 마지막으로 고른 날의 목표 비중 하나만 기억하고, 시세의 `origin`과 고른 날이 모두 같을 때만 다시 쓴다. 모델과 정책은 같은 입력에 같은 값을 내야 한다.
- `model`이나 `policy`의 타입이 틀리면 `TypeError`. `rebalance_days`가 1보다 작거나 모델과 정책의 `prediction_name`이 다르면 `ValueError`다. 모델과 정책이 낸 예외는 그대로 올린다.

## 6. 검증 구간

[roboframework.backtest.splits](../../../src/roboframework/backtest/splits.py)에 있다. 길이는 모두 거래일 수이고 [require_length](../../../src/roboframework/backtest/splits.py#require_length)가 검사한다.

### 6.1 홀드아웃 경계

[split_holdout](../../../src/roboframework/backtest/splits.py#split_holdout)`(trading_days: Sequence[date], *, as_of: date, feature_window: int, prediction_horizon: int) -> HoldoutSplit`

- 쓸 수 있는 기간은 `as_of`가 든 분기가 시작하기 전의 거래일 전부다. 그래서 경계는 분기 안에서는 바뀌지 않고 분기가 바뀌면 다시 계산된다. 이번 분기의 시세는 경계 계산에도 평가에도 쓰지 않고 잠근다.
- 쓸 수 있는 거래일이 n개면 마지막 `ceil(n ÷ 5)`일(20%)이 홀드아웃이다. 그 앞 `feature_window + prediction_horizon`일(통계량 창 길이 + 예측 기간)이 간격이고, 나머지 앞부분이 열린 구간이다. 간격은 앞 80%에서 뗀다.
- 간격도 진화에 보여 주지 않는다. 열린 구간의 마지막 날 뒤는 모두 잠긴다.
- [HoldoutSplit](../../../src/roboframework/backtest/splits.py#HoldoutSplit): `open_start`, `open_end`, `holdout_start`, `holdout_end`(모두 양 끝 포함 `date`), `gap_days`. 날짜가 차례대로가 아니면 `ValueError`다.
- 거래일이 늘어나지 않거나, 창 길이·예측 기간이 1보다 작거나, 열린 구간이 하루도 남지 않으면 `ValueError`다.

### 6.2 워크포워드

[walk_forward](../../../src/roboframework/backtest/splits.py#walk_forward)`(trading_days, *, training_days: int, validation_days: int, gap_days: int) -> tuple[WalkForwardFold, ...]`는 열린 구간의 거래일(`open_data.trading_days()`)을 학습과 검증으로 거듭 나눈다.

- [WalkForwardFold](../../../src/roboframework/backtest/splits.py#WalkForwardFold): `training_start`, `training_end`, `validation_start`, `validation_end`(양 끝 포함).
- 구간 하나는 학습 `training_days`일, 간격 `gap_days`일, 검증 `validation_days`일이 이어진다. 다음 구간은 `validation_days`일 뒤로 옮겨, 검증 구간이 겹치지 않고 빈틈없이 이어진다. 이른 구간부터 돌려준다.
- 마지막 검증이 마지막 거래일에 끝나게 맞추고, 남는 날은 맨 앞에서 버린다. 최근 시세를 검증에 쓰기 위해서다.
- 길이가 1보다 작거나 거래일이 구간 하나보다 짧으면 `ValueError`다.

### 6.3 run_walk_forward

[run_walk_forward](../../../src/roboframework/backtest/validation.py#run_walk_forward)는 학습, 예측, 매매, 지표를 한 번에 돌려 `WalkForwardResult`를 돌려준다. [roboframework.backtest.validation](../../../src/roboframework/backtest/validation.py)에 있다. 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 뜻 |
| --- | --- | --- |
| `data` | `DailyMarketData` | 전체 시세 |
| `as_of` | `date` | 홀드아웃 경계를 정하는 날([6.1](#61-홀드아웃-경계)) |
| `train` | `TrainModel` | 학습 함수. `train_risk_premium_model`과 `train_rank_linear_model`을 그대로 넣을 수 있다([투자 모델 설계](Models.md#103-학습)). 다만 정책이 그 모델의 예측을 받아야 한다. `TopEqualWeightPolicy`는 앞의 것만 받는다. |
| `policy` | `TradingPolicy` | 매매 정책 |
| `training_days`, `validation_days` | `int` | 구간의 길이([6.2](#62-워크포워드)) |
| `rebalance_days` | `int` | [ModelStrategy](#55-modelstrategy)의 주기. 기본값 20 |
| `initial_cash`, `cost_model`, `skip_threshold`, `annualization` | | `run_backtest`와 같다. 구간마다 `initial_cash`로 새로 시작한다. |

1. `split_holdout`으로 경계를 정하고(통계량 창 `FEATURE_WINDOW`, 예측 기간 `PREDICTION_DAYS`) 시세를 `open_end`까지만 보이게 감싼다. 그 뒤의 일은 모두 이 시세로만 하므로 간격과 홀드아웃의 시세는 요청하지 않는다. 경계를 정하려고 거래일 목록만 전체를 본다.
2. 열린 구간의 거래일을 `walk_forward`로 나눈다. 간격은 1의 `gap_days`와 같다.
3. 구간마다 `train(trading_days, series, rates=…, start=training_start, end=training_end, version=…)`을 부른다. `rates`는 넘기는 거래일마다의 금리(연이율 %)다. 넘기는 거래일과 시세, 금리는 `training_end`에서 끝나므로, 학습 함수가 무엇이든 검증 구간의 시세가 들어갈 수 없다. `training_start` 앞은 통계량을 계산할 `FEATURE_WINDOW − 1`거래일까지만 넣는다.
4. 학습 구간과 검증 구간에서 각각 [measure_rank_correlation](Models.md#104-순위-상관)을 부른다. 모델이 `RiskPremiumModel`이면 [measure_universe_return_error](Models.md#1072-학습과-오차)도 부른다. 검증 구간은 `validation_end`까지의 시세와 금리만 넣는다.
5. `ModelStrategy`로 검증 구간을 `run_backtest`로 실행한다.

- 버전은 이른 구간부터 `0.0.1`, `0.0.2`, …다. 검증에만 쓰는 모델이라는 표시다. 실제로 쓰거나 홀드아웃을 평가할 모델은 부르는 쪽이 새 버전으로 따로 학습한다.
- [TrainModel](../../../src/roboframework/backtest/validation.py#TrainModel)은 위 모양으로 부를 수 있는 것(`Protocol`)이고 `PredictionModel`을 돌려준다. 아니면 `TypeError`다. 순위 상관을 재므로 예측 대상은 `PREDICTION_NAME`이나 `RISK_PREMIUM_NAME`이어야 하고 종목군 전체를 예측해야 한다.
- 시작하기 전에 설정을 검사한다. `validation_days`가 `PREDICTION_DAYS`보다 크지 않으면 정답이 있는 날이 없어 `ValueError`다. `rebalance_days`가 간격보다 길어도 `ValueError`다. 검증 첫날이 물려받는 목표 비중을 학습 구간 안의 날에 고르게 되어, 그날에는 없던 모델로 고른 것이 되기 때문이다.
- 학습 구간에 정답이 있는 종목군이 하루도 없으면 학습 함수의 `ValueError`가 그대로 올라온다.
- 1,700거래일 × 2,800종목의 가짜 자료로 학습 504일, 검증 126일(구간 넷)을 `train_risk_premium_model`로 돌린 시간은 약 90초다. 시세를 읽어 들이는 [4.4](#44-storeddailymarketdata)까지 넣으면 약 193초, 최대 메모리는 약 1.9GB다(10코어 Mac).
- [WalkForwardResult](../../../src/roboframework/backtest/validation.py#WalkForwardResult): `split`(`HoldoutSplit`), `folds`(`FoldResult`의 튜플, 이른 구간부터), `rebalance_days`(다시 고르는 주기, 거래일 수), `policy_name`과 `policy_version`(정책 설명서의 값). 정책의 설명서와 이름에는 주기가 없어, 결과에 적지 않으면 주기만 바꾼 결과를 나중에 구분할 수 없다.
- [FoldResult](../../../src/roboframework/backtest/validation.py#FoldResult): `fold`(`WalkForwardFold`), `model`(이름과 버전은 속성 `model_name`, `model_version`), `training_correlation`과 `validation_correlation`(`RankCorrelation`), `training_universe_error`와 `validation_universe_error`(`UniverseReturnError | None`), `backtest`(`BacktestResult`, 지표는 `backtest.metrics`). KOSPI와 견준 값은 속성 `total_return`(검증 구간의 총수익률), `index_return`(같은 기간 KOSPI 수익률), `excess_return`(둘의 차)이고, 날마다 견준 값은 지표의 정보비율이다.
  - `universe_error`의 `ratio`는 종목군 평균의 예측이 학습 기간의 평균만 쓰는 것보다 나은지다(1보다 작으면 낫다). 종목군 평균을 따로 예측하는 `RiskPremiumModel`에서만 잴 수 있어, 다른 모델이면 둘 다 `None`이고 나머지는 똑같이 돈다.

## 7. 홀드아웃 잠금

[roboframework.backtest.holdout](../../../src/roboframework/backtest/holdout.py)에 있다.

### 7.1 시도 장부

[HoldoutLedger](../../../src/roboframework/backtest/holdout.py#HoldoutLedger)`(directory)`는 잠금 평가의 시도를 파일로 남긴다. 폴더의 위치는 부르는 쪽이 주며, 진화와 에이전트가 쓸 수 없는 곳이어야 한다.

- 시도 하나가 `<폴더>/<모델 이름>/<버전>.json` 파일 하나다. 파일을 "없을 때만 만들기"(`open`의 `x`)로 만들므로 두 프로세스가 같은 버전을 함께 시작해도 하나만 성공하고, 시도 횟수는 파일 수라서 프로그램을 다시 켜도 남는다.
- 이름과 버전의 형식은 [설명서](Models.md#62-modelmanifest)와 같다. 어기면 `ValueError`다.
- `begin(model_name, model_version, split, started_at) -> None`: 시도를 적는다. 이미 있으면 [HoldoutAlreadyUsedError](../../../src/roboframework/backtest/holdout.py#HoldoutAlreadyUsedError)다.
- `finish(attempt: HoldoutAttempt) -> None`: 시작한 시도에 결과를 적는다. 시작하지 않았거나 이미 끝났으면 `ValueError`다. 쓰기는 [write_atomically](Data.md#3-파일)를 쓴다.
- `count() -> int`: 전체 시도 횟수. 실패하거나 멈춘 시도도 센다.
- `attempts() -> tuple[HoldoutAttempt, ...]`: 모든 기록을 시작한 순서로 준다. 읽을 수 없는 파일이 있으면 `StorageError`다. 그런 파일도 횟수에는 들어가고 같은 버전의 재평가를 막는다.
- [HoldoutAttempt](../../../src/roboframework/backtest/holdout.py#HoldoutAttempt): `model_name`, `model_version`, `split`, `started_at`(시간대 있음), `passed: bool | None`, `metrics: PerformanceMetrics | None`, `error: str | None`. 끝나지 않은 시도는 뒤의 셋이 모두 `None`이고, 평가한 시도는 `passed`와 `metrics`만, 실패한 시도는 `error`만 있다.

### 7.2 잠금 평가

[HoldoutEvaluator](../../../src/roboframework/backtest/holdout.py#HoldoutEvaluator)는 믿을 수 있는 쪽이 만들고, 진화에는 `open_data`와 평가 결과만 준다. 인자는 모두 키워드 전용이다.

| 인자 | 뜻 |
| --- | --- |
| `data`, `split`, `ledger` | 전체 시세, 경계, 시도 장부 |
| `initial_cash`, `cost_model`, `skip_threshold`, `annualization` | `run_backtest`와 같다. |
| `judge` | `Callable[[PerformanceMetrics], bool]`. 합격 판정 기준. 기본값이 없다(합격선은 M6). |
| `report` | `Callable[[HoldoutAttempt, BacktestResult], None]`. 사용자에게 보여 줄 자세한 결과를 받아 보관한다. 기본값이 없다. 같은 버전은 다시 평가할 수 없어, 이때 남기지 않은 날짜별 결과는 되살릴 수 없기 때문이다. |
| `clock` | 지금 시각. 기본값 `None`이면 UTC 지금이다. |

- 만들 때 실행 설정([require_run_settings](../../../src/roboframework/backtest/runner.py#require_run_settings)), `judge`와 `report`를 부를 수 있는지, 경계의 네 날짜가 `data`의 거래일인지 검사한다(`TypeError`, `ValueError`). 설정이 틀려 모델이 한 번뿐인 기회를 잃지 않게 하기 위해서다.
- `open_data`: `split.open_end`까지의 `PastMarketData`. 그 뒤 날을 요청하면 `LockedDataError`다.
- `evaluate(model_name, model_version, strategy) -> HoldoutVerdict`: 홀드아웃 구간을 한 번 실행한다.
  1. 장부에 시도를 먼저 적는다. 실행하다 멈춰도 같은 버전을 다시 평가하지 못하게 하기 위해서다.
  2. `run_backtest`를 홀드아웃 구간으로 실행하고 `judge`로 판정한다. 전략은 통계량을 만들려고 간격과 열린 구간의 시세도 본다.
  3. 장부에 합격 여부와 지표를 적고 `report`를 부른다.
- [HoldoutVerdict](../../../src/roboframework/backtest/holdout.py#HoldoutVerdict): `passed: bool`, `metrics: PerformanceMetrics`(전체 기간의 요약 지표), `attempt_count: int`(지금까지의 전체 시도 횟수). 날짜별 값과 매매는 넣지 않는다.
- 전략이나 `judge`에서 `SystemExit`처럼 `Exception`이 아닌 예외(`BaseException`)가 나와도 실패로 본다. `KeyboardInterrupt`만 다르다.
- 실행이나 판정이 실패하면 장부에 오류를 적고 [HoldoutEvaluationError](../../../src/roboframework/backtest/holdout.py#HoldoutEvaluationError)를 낸다. 예외에는 원래 오류의 타입, 메시지, 원래 예외를 달지 않는다. 전략이 만든 오류로 잠긴 시세가 새지 않게 하기 위해서다. 사용자는 장부에서 오류를 본다. 실패한 시도도 한 번으로 친다. `judge`의 결과가 `bool`이 아닌 것도 실패다.
- `KeyboardInterrupt`는 사용자가 멈춘 것일 수 있으므로 멈추게 둔다. 다만 전략도 잠긴 시세를 담아 낼 수 있으므로, 메시지와 원래 예외가 없는 새 `KeyboardInterrupt`를 낸다. 장부에는 끝나지 않은 시도로 남고 같은 버전은 다시 평가할 수 없다.
- 모델 이름과 버전은 평가하는 전략 전체(예측 모델과 정책의 묶음)를 가리킨다. 이름을 바꿔 다시 평가하는 일은 장부가 막지 못하고 전체 시도 횟수로 드러난다.
- 평가하는 동안 전략 객체는 잠긴 시세를 본다. 그래서 전략이 기억하거나 출력한 것이 진화로 돌아가지 않게, 믿을 수 없는 전략은 진화와 따로 격리해 평가해야 한다.

## 8. 계산 정밀도

금액은 정밀도 60자리의 `Decimal` 문맥에서 계산한다. [자금 배분](Allocation.md#43-계산-순서)과 같다. 묶인 보유 때문에 비중을 다시 계산할 때만 비중을 소수 20자리로 내린다. 합을 정확히 1로 맞추기 위해서다.

## 9. 아직 정하지 않은 것

- 믿을 수 없는 코드의 격리: 잠긴 구간의 파일을 주지 않는 일은 격리 실행 구성 요소가 맡는다.
- 지표와 작은 종목군 검사의 합격선: M6에서 정한다.
- 분봉 단위 실행, 호가 차이와 체결 한도, 배당, 상장폐지 손실.

## 10. 테스트

단위 테스트는 [엔진 설계의 테스트](Engine.md#4-테스트) 배치를 따른다. 가짜 시세와 가짜 전략은 [conftest](../../../tests/unit/roboframework/backtest/conftest.py)에 모아 함께 쓴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [backtest/test_metrics](../../../tests/unit/roboframework/backtest/test_metrics.py) | [3. 성과 지표](#3-성과-지표): 손으로 계산한 지표 값, CAGR·Sharpe·최대 하락률의 empyrical-reloaded 검산, 거래 없음·변동 없음·하루뿐인 경우, 연도별 표의 시작 값, 초과수익과 상관, 잘못된 입력 |
| [backtest/test_market_data](../../../tests/unit/roboframework/backtest/test_market_data.py) | [4. 시세 입력](#4-시세-입력): 거래가 없는 봉 거부, 배율 추정, 늦은 날 막기, 원본 값 검사, 한 번만 읽기와 보관한 값이 미래를 보여 주지 않음, 금리의 잠금 |
| [backtest/test_stored_data](../../../tests/unit/roboframework/backtest/test_stored_data.py) | [4.4 StoredDailyMarketData](#44-storeddailymarketdata): 저장소에서 채운 값, 거래정지를 건넌 분할, 종목 고르기, 빠진 지수·원주가·수정주가, 빠지거나 오래된 금리, 실행기와 잇기 |
| [backtest/test_runner](../../../tests/unit/roboframework/backtest/test_runner.py) | [5. 일 단위 실행기](#5-일-단위-실행기): 다음 날 시가 체결과 비용, 미래 시세가 앞 결과를 바꾸지 않음, 분할·병합, 거래정지, 정한 날에만 매매하기, 작은 종목군, 잘못된 입력 |
| [backtest/test_model_strategy](../../../tests/unit/roboframework/backtest/test_model_strategy.py) | [5.5 ModelStrategy](#55-modelstrategy): 종목군 전체를 넘김, 고르는 날과 매매하는 날, 다음 날 뒤의 시세와 금리를 바꿔도 같은 결정, 다른 기간과 다른 시세에 다시 쓰기, 종목이 없는 날, 잘못된 입력 |
| [backtest/test_validation](../../../tests/unit/roboframework/backtest/test_validation.py) | [6.3 run_walk_forward](#63-run_walk_forward): 구간마다의 결과, 홀드아웃을 읽지 않음, 검증 시세를 바꿔도 같은 계수, 검증 뒤의 금리를 바꿔도 같은 결과, `RiskPremiumModel`과 `TopEqualWeightPolicy`로 처음부터 끝까지 돌리기, 다른 학습 함수, 잘못된 설정 |
| [backtest/test_splits](../../../tests/unit/roboframework/backtest/test_splits.py) | [6. 검증 구간](#6-검증-구간): 20%와 간격, 분기마다 바뀌는 경계, 워크포워드, 짧은 기간 |
| [backtest/test_holdout](../../../tests/unit/roboframework/backtest/test_holdout.py) | [7. 홀드아웃 잠금](#7-홀드아웃-잠금): 잠긴 시세 요청, 결과에 담기는 것, 두 번째 평가 거부, 다시 켠 뒤의 횟수, 실패한 시도, 깨진 장부 |
