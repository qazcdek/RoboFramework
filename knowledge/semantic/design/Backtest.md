# 백테스트 설계

이 문서는 백테스트 `roboframework.backtest`의 상세 설계다. 성과 지표, 시세 입력, 일 단위 실행기, 검증 구간 나누기와 홀드아웃 잠금, 같은 예측으로 포트폴리오 전략을 견주는 일을 정한다. 포트폴리오 전략의 모양은 [포트폴리오 전략 설계](Portfolio.md)에, 목표 비중 타입은 [투자 모델 설계](Models.md#4-입출력-값)에, 주식 수 계산과 비용 모델은 [자금 배분 설계](Allocation.md)에, 종목과 봉 타입은 [외부 연결 설계의 공통 시장 타입](Connectors.md#3-공통-시장-타입)에, 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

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
├── price_limits.py    # 상한가·하한가로 잠긴 종목 찾기
├── fills.py           # 체결 모델: 매매하는 날의 체결 가격
├── model_strategy.py  # 예측 표와 매매 정책이나 포트폴리오 전략을 묶은 전략
├── tranches.py        # 돈을 몇 몫으로 나눠 다른 날에 고르기
├── predictions.py     # 날짜와 종목마다의 예측 표
├── combination.py     # 여러 예측 표를 견주고 하나로 합치기
├── research.py        # 연구 설정
├── comparison.py      # 기준 바구니, 시장 영향을 뺀 성과, 우연의 기준
├── scoring.py         # 예측과 정답을 견준 값
├── references.py      # 견줄 기준
├── base_universe.py   # 기본 종목군과 겹치는 비율
├── kelly.py           # 주식 비중의 켈리 참고 범위
├── splits.py          # 홀드아웃 경계, 워크포워드 구간
├── validation.py      # 워크포워드 실행: 학습과 예측, 백테스트, 채점
├── holdout.py         # 시도 장부, 잠금 평가
├── strategy_comparison.py  # 같은 예측으로 지금 정책과 포트폴리오 전략 견주기
├── portfolio_report.py     # 포트폴리오의 날마다의 줄과 명세
├── running_stats.py        # 이어 셈하는 평균, 표준편차, 묶음 오차
├── alpha_screening.py      # 알파 검사의 기간과 입력
├── feature_correlation.py  # 통계량끼리의 순위 상관
├── input_gaps.py           # 시세 밖의 입력이 빈 비율과 까닭
├── allocation_run.py       # 여러 포트폴리오를 한 계좌에서 함께 굴리기(운용 층)
├── allocation_state.py     # 운용 층의 시장 상태와 놀람
├── allocation_baselines.py # GRPO의 기준값 후보(B0~B6)
├── allocation_diagnosis.py # 얼린 정책으로 기준값 후보를 견주는 진단
└── group_timing.py         # GRPO 그룹 하나를 다시 돌리는 시간 재기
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

- [daily_returns](../../../src/roboframework/backtest/metrics.py#daily_returns)`(records, *, initial_equity) -> Mapping[date, float]`: 날짜별 일수익률.
- [excess_returns](../../../src/roboframework/backtest/metrics.py#excess_returns)`(records, *, initial_equity, initial_index) -> Mapping[date, float]`: 날짜별 `x_t`. 채택한 전략의 값을 보관해 두고 견줄 수 있다. 오류는 `compute_metrics`와 같다.
- [excess_correlation](../../../src/roboframework/backtest/metrics.py#excess_correlation)`(candidate: Mapping[date, float], adopted: Mapping[date, float]) -> float | None`: 둘 다 있는 날짜의 초과수익으로 잰 피어슨 상관계수. 단위는 없고 −1 이상 1 이하이며, 높을수록 나쁘다(채택 전략과 겹친다).
  - 겹치는 날짜가 3일 미만이거나 한쪽이라도 변동이 없으면 `None`. 이틀이면 값과 관계없이 늘 1이나 −1이기 때문이다.
  - 매핑이 아니거나 키가 `date`가 아니거나 값이 `float`가 아니면 `TypeError`, 값이 유한하지 않으면 `ValueError`.
- 채택 전략이 여럿이면 부르는 쪽이 전략마다 부른다.

### 3.7 비용의 크기

[measure_costs](../../../src/roboframework/backtest/metrics.py#measure_costs)`(records, costs, *, initial_equity, annualization=252) -> `[CostEffect](../../../src/roboframework/backtest/metrics.py#CostEffect)는 수수료와 세금이 수익을 얼마나 깎았는지 잰다. `costs`는 날짜별 비용이고 비용이 없던 날은 없어도 된다. 기간이 짧은 전략은 매매가 잦아, 비용을 빼기 전의 수익과 나란히 보아야 예측이 틀린 것인지 비용이 큰 것인지 알 수 있다.

| 필드 | 정의 |
| --- | --- |
| `total_return` | 비용을 뺀 총수익률. `마지막 총자산 ÷ 시작 총자산 − 1` |
| `gross_return` | 비용을 빼기 전 총수익률. 날마다 `(총자산 + 그날의 비용) ÷ 전날 총자산`을 모두 곱하고 1을 뺀다. |
| `annual_cost` | 한 해 비용. 날마다의 `비용 ÷ 전날 총자산`의 평균 × 연환산 계수. `annual_return`(지표)에 더하면 비용을 빼기 전의 한 해 수익률이다. |

- 비용이 0인 백테스트를 따로 돌리지 않는다. 그러면 사는 주식 수까지 달라져, 같은 매매에서 비용만 뺀 차이가 아니게 된다.
- 날짜가 `records`에 없는 비용이나 음수인 비용은 `ValueError`다.

## 4. 시세 입력

[roboframework.backtest.market_data](../../../src/roboframework/backtest/market_data.py)에 있다.

### 4.1 DailyMarketData

[DailyMarketData](../../../src/roboframework/backtest/market_data.py#DailyMarketData)는 일 단위 시세를 주는 추상 클래스다. 저장소의 일봉으로 이것을 채우는 구현은 [StoredDailyMarketData](#44-storeddailymarketdata)다. 값 검사는 구현마다 하지 않고 [PastMarketData](#43-pastmarketdata)가 한곳에서 한다.

- `trading_days() -> Sequence[date]`: 시세가 있는 모든 거래일. 이른 날부터 늘어난다.
- `quotes(day: date) -> Mapping[Instrument, DailyQuote]`: 그날의 종목별 시세. 그날 시세가 없는 종목은 넣지 않거나 `bar=None`으로 넣는다.
- `index_close(day: date) -> Decimal`: 비교 지수(KOSPI)의 종가.
- `risk_free_rate(day: date) -> Decimal`: 그날까지 나온 가장 최근의 무위험 수익률. CD 91일 금리의 연이율(%)이라 3.42면 1년에 3.42%다. 0이나 음수일 수 있다. 그 뒤에 나온 값으로 채우지 않는다.
- `named_index_closes(name: str, start: date, end: date) -> Mapping[date, Decimal]`: 지수 `name`(예: `KOSPI200`)의 날짜별 종가(양 끝 포함). [장세 지표](Features.md#10-장세-지표)처럼 지수 종가를 쓰는 통계량에 넘긴다. 값이 없는 날은 넣지 않는다. 추상 메서드가 아니고, 기본 구현은 어느 지수도 없어 [MissingIndexError](../../../src/roboframework/backtest/market_data.py#MissingIndexError)(`name` 속성에 지수 이름)를 낸다. 그래서 지수를 쓰지 않는 시세 구현은 고칠 것이 없다.
- `next_listed_day(instrument: Instrument, day: date) -> date | None`: `day` 뒤의 거래일 가운데 그 종목에 행이 있는(`quotes`에 든) 첫날. 없으면 `None`. [상장폐지된 보유](#522-상장폐지된-보유)를 가리는 데 실행기만 쓴다. 기본 구현은 뒤의 날의 `quotes`를 차례로 본다.
- `last_traded_day(instrument: Instrument, day: date) -> date | None`: `day`나 그 앞의 거래일 가운데 그 종목이 **원주가로** 마지막으로 거래된 날. 수정주가가 없어 `bar=None`으로 준 날도 거래된 날이다. 없으면 `None`. 기본 구현은 앞의 날의 `quotes`에서 봉이 있는 날을 찾는다(수정주가를 모르는 시세는 버린 봉이 없다).
- `history_rows(day: date) -> Sequence[HistoryRow] | None`: 통계량 입력을 `Bar` 없이 채울 그날의 행(I60). 기본은 `None`이고 그때 [QuoteHistory](#43-pastmarketdata)는 `quotes`를 읽는다. 주면 `quotes`에서 봉이 있는 종목마다 `quotes`와 같은 차례로 `(종목, 종가, 거래량, 시가, 고가, 저가, 배율)`이고, 값은 봉의 값을 `float`로 바꾼 것과 같아야 한다. 봉이 없는 종목의 배율은 1이어야 한다. 실행기가 정한 종목만 보이게 감싼 시세(`_UniverseMarketData`)는 원본의 행을 그 종목으로 걸러 준다.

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
- `daily_series(count: int | None = None, *, full_bars: bool = False) -> Mapping[Instrument, DailySeries]`: `last_day`까지의 마지막 `count`거래일(주지 않으면 모든 날)의 [통계량 입력](Features.md#31-dailyseries). 그 기간에 거래도 배율 변화도 없던 종목은 없다. 거래가 없던 날은 배율이 1이 아닐 때만 행이 있다. `count`가 1보다 작으면 `ValueError`, `int`가 아니면 `TypeError`다.
  - `full_bars`가 참이면 원주가의 시가·고가·저가(`opens`, `highs`, `lows`)도 넣는다([통계량 설계](Features.md#95-시세와-빈값)). 거짓이면 셋은 `None`이고 배열도 만들지 않는다. `bool`이 아니면 `TypeError`다. 실험의 학습과 예측은 실험이 쓸 때만(`experiment.uses_full_bars`) 참으로 부르고, 정답, 기준 바구니, 견줄 기준은 늘 거짓이다. 종가와 거래량만으로 먼저 읽은 날을 나중에 참으로 부르면 그날을 원본에서 한 번 더 읽는다.
  - **고가·저가가 시가나 종가와 맞지 않는 날**(`저가 ≤ 시가, 종가 ≤ 고가`를 어김)은 여기까지 올 수 없다. [Bar](Connectors.md#34-봉)가 만들어지지 않으므로, 수집할 때 오류가 나고 저장소에도 들어가지 않는다. 저장된 파일이 그렇게 바뀌었으면 [StoredDailyMarketData](#44-storeddailymarketdata)를 만들 때 `StorageError`로 멈춘다. 시가·고가·저가를 쓰지 않는 실험도 같다. 고가와 저가를 넓혀 맞추거나, 그날의 세 값만 비우거나, 거래가 없던 날로 바꾸지 않는다. 네 값 가운데 무엇이 틀렸는지 알 수 없고, 시가는 체결 가격이고 종가는 평가 가격이라 성과까지 틀릴 수 있기 때문이다. 그런 날이 생기면 시세를 다시 받아 고친다.
  - 날마다 통계량 창을 새로 읽으면 같은 날을 백 번 넘게 읽는다. 그래서 원본을 직접 감싼 `PastMarketData`가 [QuoteHistory](../../../src/roboframework/backtest/history.py#QuoteHistory)([roboframework.backtest.history](../../../src/roboframework/backtest/history.py))에 읽은 날의 종가, 거래량, 배율(필요하면 시가·고가·저가)을 배열로 보관하고, 그것을 다시 감싼 `PastMarketData`가 함께 쓴다. 보관한 날이 더 있어도 자기 `last_day`까지만 준다.
  - 원본이 `history_rows(day)`를 주면(지금은 [StoredDailyMarketData](#44-storeddailymarketdata)) `QuoteHistory`는 `quotes`로 `Bar`를 만들지 않고 그 행을 그대로 담는다. 값과 종목 차례가 `quotes`로 읽은 것과 같아 결과가 비트까지 같다(I60).
  - `QuoteHistory`는 모든 종목의 열을 [QuoteColumns](Native.md#5-quotecolumns) 하나에 `float`로 한 번 담는다(`roboframework._native`에서 가져오므로 Rust 확장 모듈이 없으면 같은 결과의 Python 구현을 쓴다). 날을 처음 읽을 때 종목마다 열을 하나 더하고, 거래가 있던 날은 종가와 거래량(시가·고가·저가를 달라고 할 때는 그것도)을, 배율이 1이 아닌 날은 `put_factor(열, 날 번호, 분자, 분모)`로 배율의 값을 넣는다. `DailySeries`에 담을 배율(`Fraction`)은 종목마다 날 번호별로 `QuoteHistory`도 든다.
  - 구간 `[first, stop)`을 요청받으면 `QuoteColumns.window_aligned(first, stop, max_stale_days=MAX_STALE_DAYS, full_bars=…)`([Native.md 6절](Native.md#6-거래일에-맞추기))를 한 번 불러, 그 구간의 모든 종목을 잘라 검사한 값(행마다의 값 7개)과 그 구간의 거래일에 맞춘 값과 일수익률(9개)을 한 항목으로 받는다. 행마다의 값을 맞춘 값에서 다시 고르지 않는다. 열마다 항목 16개를 그대로 `DailySeries._from_window_aligned(항목, trading_days=거래일, first=first, stop=stop, max_stale_days=MAX_STALE_DAYS, share_factors=그 종목의 배율 또는 None)`에 넘겨 [DailySeries](Features.md#31-dailyseries)를 만든다. 행은 늘어나는 날 번호이고 `[first, stop)` 안이라 `거래일[행]`이 그날이다(R27). 같은 날의 값을 날마다 `Decimal`로 다시 바꾸거나 다시 검사하지 않는다. `MAX_STALE_DAYS`는 통계량의 것이다.
  - **맞춘 결과가 쓰이는 조건.** `DailySeries`는 맞춘 결과를 그 구간의 거래일 목록(`거래일[first:stop]`)과 함께 든다. 통계량 계산(`align_all`)은 받은 `trading_days`가 그 목록과 같을 때만 맞춘 결과를 그대로 쓰고, 다르면 지금처럼 다시 맞춘다. 그래서 `daily_series(count)`를 넘기는 곳은 `trading_days()[-count:]`처럼 같은 구간을 함께 넘긴다. 지금 학습, 예측, 정답, 기본 종목군, 알파 검사가 모두 그렇다. 같은 튜플 객체면 날짜 비교도 건너뛰지만, 지금은 값으로 견준다.
  - 결과는 날마다 `Decimal`로 옮겨 `DailySeries`를 새로 만들고 통계량 계산이 다시 맞추던 때와 한 자리까지 같다. `float`를 `Decimal`로 옮겼다가 되돌리는 것은 값이 바뀌지 않기 때문이다. 틀린 값(0 이하, 고가·저가가 맞지 않음)은 `window`가 `ValueError`로 거부한다.
  - 원본은 같은 날에 늘 같은 값을 줘야 한다. 시세를 전략이 아니라 여기에 보관하므로, 전략을 다른 시세에 다시 써도 앞 시세의 값이 섞이지 않는다.
- **시세 밖의 입력**(I60의 둘째): `daily_series(count, *, full_bars=False, external=())`의 `external`에 [11.1](Features.md#111-식에-들어가는-새-입력)의 입력 이름(허락 목록 밖이면 `ValueError`, 분기 재무의 입력은 [12.8](Features.md#128-부품과-받는-입력)이 나오기 전까지 `ValueError`)을 주면, 종목마다 그 입력의 열을 [DailySeries.with_external](Features.md#118-dailyseries의-새-열)로 더해 준다. 비면 지금과 같다. 실험의 학습과 예측은 실험이 쓸 때만(`experiment.external_inputs`) 준다. 값은 [roboframework.backtest.external](../../../src/roboframework/backtest/external.py)의 [external_columns](../../../src/roboframework/backtest/external.py#external_columns)가 만든다.
  - **나눠 읽기.** [add_external](../../../src/roboframework/backtest/external.py#add_external)이 종목을 코드 차례로 100개씩 나눠 `external_columns`를 부르고, 그때마다 `float`의 열로 바꾼다. 자리마다의 계획과 `Decimal` 값을 모든 종목만큼 한꺼번에 들지 않으려는 것이다. 종목의 값은 다른 종목에 매이지 않으므로 나누는 수가 달라도 값과 종목의 차례가 같다. 종목을 거르지는 않는다. `rank()`가 든 식이 시장의 다른 종목을 보기 때문이다. 자료와 늦춤이 같은 입력(투자자 넷, 신용 둘)은 계획을 한 번만 세우고 열들을 한 번에 읽는다(`read_columns`).
  - 읽는 동안 수집기가 자료를 바꾸면 나눈 종목마다 자료의 때가 다를 수 있다. 값이 달라질 수 있는 것은 정한 시각이 아직 오지 않은 마지막 날과 한꺼번에 채운 옛 구간을 고치는 때뿐이다. 큰 채우기를 하는 동안에는 검사를 돌리지 않는다.
  - 구간이 자료의 첫날부터면 앞쪽에 더 읽을 날이 없으므로 앞쪽을 읽은 시세를 따로 만들지 않는다.
  - 학습([validation](../../../src/roboframework/backtest/validation.py)), 예측(`predict_days`), 통계량의 상관, [빈 비율](#620-시세-밖의-입력이-빈-비율), 알파 검사가 모두 이 길로 읽는다.
  - **원천.** 원본의 [external_source](../../../src/roboframework/backtest/market_data.py#DailyMarketData)`()`가 준다. 기본은 `None`이고, 그때 `external`을 주면 `ValueError`다. [StoredDailyMarketData](#44-storeddailymarketdata)는 같은 데이터 폴더의 [StoredExternalSource](../../../src/roboframework/backtest/external.py#StoredExternalSource)(Data.md 19절의 `FlowStore.read_points`와 `FlowProgressLog`)를 준다. `PastMarketData`와 실행기가 종목을 거른 시세는 원본의 것을 그대로 준다. 원천은 [ExternalSource](../../../src/roboframework/backtest/external.py#ExternalSource)의 `daily_since(dataset)`(날마다 모으기 시작한 날)와 `read(dataset, column, points)`(자리마다 그 시각까지 받은 마지막 판의 값), `read_columns(dataset, columns, points)`(여러 열을 함께. 기본은 열마다 `read`를 부르고, 저장소의 원천은 한 번에 읽는다)를 갖는다. 자료를 한 번도 받지 않은 원천이면(받은 종목이 없음) 빈값이 아니라 `ValueError`다(11.2).
  - **입력과 열.** [EXTERNAL_COLUMNS](../../../src/roboframework/backtest/external.py#EXTERNAL_COLUMNS)(입력마다 [ExternalColumn](../../../src/roboframework/backtest/external.py#ExternalColumn): 자료, 열, 늦춤, 나눌 수. 가장 긴 늦춤은 [MAX_DELAY](../../../src/roboframework/backtest/external.py#MAX_DELAY)): `foreign_net`·`individual_net`·`institution_net`·`pension_net`은 투자자별의 `<투자자>_net_qty`, `short_volume`은 공매도의 `quantity`, `credit_balance`는 신용의 `loan_balance_qty`, `credit_ratio`는 신용의 `loan_balance_rate_percent` ÷ 100(비율), `lending_balance`는 대차의 `balance_qty`다. 늦춤 `L`은 앞의 다섯이 1, 뒤의 셋이 3거래일이다(11.2).
  - **자리 `d`의 값**(그 종목의 행이 있는 날마다): 기준일 `t`는 `d`에서 시장의 거래일로 `L`일 앞(`QuoteHistory`의 거래일 목록)이다. 그 앞이 목록에 없으면 빈값이다. 그 종목이 `t`에 거래가 없었으면(행이 없거나 거래정지) 빈값이다. `short_volume`은 `t`가 공매도 금지 구간([SHORT_SALE_BAN](../../../src/roboframework/backtest/external.py#SHORT_SALE_BAN), 2020-03-16~2025-03-30)이면 빈값이다(11.3).
    - **판 고르기.** 그 자료의 `daily_since`가 없거나 `t`가 그 앞이면 한꺼번에 채운 구간이라 그 줄의 마지막 판을 쓴다. 그 뒤면 자리 `d`의 정한 시각, 곧 `d`의 다음 거래일 07:00(한국 시각)까지 받은 마지막 판을 쓴다. 다음 거래일은 같은 거래일 목록에서 고르고, `d`가 목록의 마지막 날이면 다음 평일로 본다. 그때 그 줄이 없었으면 빈값이고 나중에 온 판을 쓰지 않는다(11.2).
    - **주식 수 맞춤.** 수량은 `t` 다음 날부터 `d`까지 그 종목의 배율의 곱 `F(t, d)`를 곱한다(`Decimal`, 나눗셈은 28자리의 기본 정밀도). `credit_ratio`는 곱하지 않는다(11.1). 창보다 앞선 날의 배율과 거래 여부는 구간 앞쪽으로 `L`일 더 읽어 안다.
  - **자료가 있는지 미리 보기.** [require_stored_external](../../../src/roboframework/backtest/external.py#require_stored_external)`(data_dir, names)`는 입력들의 자료가 데이터 폴더에 한 번이라도 모였는지(`FlowProgressLog`의 종목이 있는지) 본다. 아니면, 모르는 이름이면, 분기 재무의 입력이면 까닭을 담은 `ValueError`다. 실험 실행기가 [알파 검사](Experiments.md#54-알파-검사)를 번호로 적기 전에 불러, 읽을 자료가 없는 검사를 시험한 수에 넣지 않는다.
  - **늦춤을 거는 곳은 여기 하나다.** 자리마다 기준일과 판을 정하므로 `count`를 바꿔도 같은 날의 값이 같다. 늦게 온 줄은 그 자리에서 빈값이고 뒤의 자리도 끌어 쓰지 않는다. 고쳐진 줄은 고치기 전의 자리에서 앞 값이다.
- `next_listed_day(instrument, day)`: 원본이 준 날이 `last_day`보다 늦으면 `None`이다. `last_day` 뒤에 행이 다시 나오는지는 알려 주지 않는다. `last_traded_day(instrument, day)`: `day`가 `last_day`보다 늦으면 `LockedDataError`다. 둘 다 그날까지의 사실만 주므로 전략에 넘어가도 미래 정보가 아니다.
- `named_index_closes(name, start, end)`: `end`가 `last_day`보다 늦으면 원본을 부르지 않고 `LockedDataError`다. 원본이 준 값도 검사한다(날짜가 범위 밖이거나 종가가 0 이하이면 `ValueError`, 타입이 틀리면 `TypeError`).
- `index_closes(names: Collection[str], count: int | None = None) -> Mapping[str, Mapping[date, Decimal]]`: 지수마다 `last_day`까지의 마지막 `count`거래일(주지 않으면 모든 날)의 종가. **그날까지의 값만 준다.** `count`의 검사는 `daily_series`와 같고, 이름 하나를 문자열로 주면 `TypeError`다.
- `risk_free_rates(count: int | None = None) -> Mapping[date, Decimal]`: `last_day`까지의 마지막 `count`거래일(주지 않으면 모든 날)의 거래일별 금리. 모든 거래일에 값이 있고 날짜 순서다. `count`의 검사는 `daily_series`와 같다.
- `origin`: 같은 원본에서 나온 `PastMarketData`끼리만 같은(`is`) 빈 객체. 전략이 계산한 값을 다시 써도 되는지 가리는 데 쓴다. 시세에는 이어지지 않는다.
- Python은 비공개 속성(`_source`)을 읽는 코드까지 막지 못한다. 믿을 수 없는 코드는 격리 실행에서 잠긴 구간의 파일 자체를 주지 않아야 한다([9. 아직 정하지 않은 것](#9-아직-정하지-않은-것)).

### 4.4 StoredDailyMarketData

[StoredDailyMarketData](../../../src/roboframework/backtest/stored_data.py#StoredDailyMarketData)`(data_dir, *, end: date, start: date = 2020-01-02, include_etf: bool = False, early_days: bool = False, accept_survivors_only: bool = False)`는 [시세 저장소](Data.md)의 국내 일봉으로 채운 `DailyMarketData`다. [roboframework.backtest.stored_data](../../../src/roboframework/backtest/stored_data.py)에 있다. 만들 때 `start`부터 `end`까지(양 끝 포함)를 모두 읽고, 그 뒤에는 파일을 읽지 않는다.

| 값 | 출처 |
| --- | --- |
| 거래일 | 원주가가 저장된 날 |
| `bar` | 원주가 일봉. 거래가 없던 종목은 `None`이다. 저장소에 [DailyQuote](#42-dailyquote와-주식-수-배율)가 받지 않는 봉(거래량이나 가격이 0)이 있어도 거래가 없던 것으로 본다. |
| `share_factor` | 원주가·수정주가 종가와 상장주식수를 [estimate_share_factor](#421-배율-추정)에 넣은 값. 바로 앞에 거래된 날과 견준다. 거래가 없던 날과 종목의 첫 거래일은 1이다. |
| `index_close` | 지수 종가 저장소의 `KOSPI` |
| `risk_free_rate` | 지수 종가 저장소의 `CD91`([금리 저장](Data.md#95-cd-91일-금리)). 그날 값이 없으면 그 앞의 가장 최근 값이다. |
| `named_index_closes` | 지수 종가 저장소의 그 이름(`KOSPI200` 등). 처음 부를 때 첫 거래일부터 마지막 거래일까지를 읽어 두고, 그 뒤에는 파일을 읽지 않는다. 다른 값과 달리 만들 때 읽지 않는 것은 어느 지수가 필요한지 실험이 정하기 때문이다. 거래일에 값이 없는 날은 빼고 주며 채우지 않는다(통계량은 빈값으로 다룬다). 그 기간에 하루도 없으면 `MissingIndexError`다. |
| `next_listed_day` | 그 종목의 행(원주가 행이나 2020년 앞의 거래 없음 행)이 있는 다음 날. 만들 때 든 배열에서 찾는다. |
| `last_traded_day` | 원주가로 거래된 마지막 날. 수정주가가 없어 `bar=None`으로 준 날(`missing_adjusted`)도 넣는다. |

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
| 거래된 종목이 있는데 어느 종목에도 수정주가가 없는 날 | [MissingAdjustedError](../../../src/roboframework/backtest/stored_data.py#MissingAdjustedError)(`MissingMarketDataError`의 하위 예외). 그날 수정주가를 통째로 받지 않은 것이다. 이 경우만 하위 예외로 내어, 부르는 쪽이 지수 종가나 금리가 빠진 것과 가려 잡을 수 있게 한다([실험 설계 5.6](Experiments.md#56-그날의-목표-비중)의 `stale_adjusted`). |
| 일부 종목만 수정주가가 없는 날 | 그 종목의 그날을 `bar=None`으로 주고 `missing_adjusted: Mapping[Instrument, tuple[date, ...]]`로 드러낸다. |
| 저장된 금리가 하나도 없음 | `MissingMarketDataError`. 메시지가 일봉 수집기의 `DailyBarCollector.collect_interest_rates()`(또는 `collect()`)를 실행하라고 알려 준다. |
| 그날까지 나온 금리가 없거나 30일(달력)보다 오래된 거래일 | `MissingMarketDataError`. 하루 이틀 빠진 것은 앞의 값을 쓰지만, 금리 수집이 멈춘 것을 모르고 옛 금리로 계속 도는 것은 막는다. 30일은 긴 연휴보다 넉넉히 길게 정한 값이다. |
| 바꿔 쓰다가 멈춘 수정주가 | 저장소의 `StorageError`를 그대로 낸다. |
| 실험이 쓰는 지수의 종가가 기간에 하루도 없음 | `MissingIndexError`. 메시지가 지수 종가를 먼저 수집하라고 알려 준다. |

- [stored_trading_days](../../../src/roboframework/backtest/stored_data.py#stored_trading_days)`(data_dir, *, end, start=2020-01-02) -> tuple[date, ...]`: 같은 기간의 `trading_days()`와 같은 날들이다. 원주가의 날만 읽고 시세는 읽지 않는다.
- [require_stored_indexes](../../../src/roboframework/backtest/stored_data.py#require_stored_indexes)`(data_dir, names, *, end, start=2020-01-02) -> None`: 지수마다 기간 안의 **종목 원주가가 저장된 모든 날**에 종가가 있는지 본다(M3-T12). 빠진 날이 있으면 `MissingIndexError`이고 메시지에 빠진 날의 수와 첫날, 마지막 날을 적는다. 하루라도 있으면 통과하던 예전 검사로는 50일 공백 뒤 일부만 채워진 지수나 가운데가 빈 KOSPI200을 놓쳤다. 원주가의 날만 읽고(`stored_days`) 시세 전체는 읽지 않으므로 [실험 실행기](Experiments.md#51-실험-하나-돌리기)가 시도로 세기 전에 부른다. 기간에 원주가가 하루도 없으면 견줄 날이 없어 지수가 하루라도 있는지만 본다.

- 수정주가가 없으면 그날 분할이 있었는지 알 수 없다. 배율을 1로 두면 분할이 큰 손실로 보이므로 그날은 사고팔지 못하게 한다. 다음에 두 가격이 다 있는 날을 마지막으로 둘 다 있던 날과 견주므로 그 사이의 분할도 놓치지 않는다. 수정주가 종가가 0이어도 없는 것으로 본다.
- `missing_adjusted`가 크면 결과를 믿지 않는다. 특히 상장폐지된 종목의 수정주가가 통째로 없으면 살아남은 종목만 사는 치우침이 생긴다. 부르는 쪽이 확인한다.
- 원주가에 그날 행이 없는 종목은 상장되지 않은 것으로 보고 넣지 않는다. 수정주가만 있는 날은 쓰지 않는다.
- [MissingMarketDataError](../../../src/roboframework/backtest/stored_data.py#MissingMarketDataError)는 빠진 날 `days: tuple[date, ...]`를 담는다.
- `start`가 `end`보다 늦으면 `ValueError`다. `early_days`가 거짓(기본)이면 2020-01-02보다 이른 `start`도 `ValueError`다. 그 전에는 상장주식수가 없고, 앞쪽 종목 자료가 살아남은 종목뿐일 수 있다([4.4.1](#441-2020년-앞의-날)). `start`를 늦추면 첫날 앞의 분할은 보지 않는다. 그때는 보유가 없으므로 주식 수가 틀리지 않는다.
- 기본으로 만든 시세는 2020-01-02 앞의 날을 주지 않으므로, 지수 종가와 금리를 2016년부터 채워도([Data.md 16](Data.md#16-2016년부터-채우기)) 거래일, 지수 종가, 금리, 종목 시세, 그것으로 만드는 특징값과 목표가 그대로다. 금리는 2020-01-02부터 읽고, 지수 종가는 거래일의 첫날부터 읽는다.

#### 4.4.1 2020년 앞의 날

2020년 앞의 종목 자료([Data.md 16.4](Data.md#164-원주가와-수정주가))는 그때 폐지된 종목이 빠진, 살아남은 종목뿐일 수 있다. 모르고 백테스트에 쓰면 성과가 부풀므로 기본으로는 주지 않고, 켤 때 표시를 확인한다(I65).

- **켜기.** `early_days=True`이고 `start`가 2020-01-02보다 이를 때만 앞쪽 날을 준다. `start`가 2020-01-02 뒤이면 `early_days`는 아무것도 바꾸지 않는다.
- **확인.** 켤 때 [check_early_days](../../../src/roboframework/backtest/stored_data.py#check_early_days)`(data_dir, start, *, accept_survivors_only=False) -> EarlyData`가 [read_backfill_status](Data.md#166-표시와-진행)`(data_dir, Market.KR)`를 읽는다.
  - 상태 파일이 없으면 [EarlyDataError](../../../src/roboframework/backtest/stored_data.py#EarlyDataError)로 멈춘다. 앞쪽 종목 자료가 어떤 것인지 모르기 때문이다. `accept_survivors_only`로도 넘기지 못한다.
  - 상태의 `first_day`보다 `start`가 이르면 `EarlyDataError`다. 채우지 않은 날이다.
  - `survivors_only`가 참이면 `EarlyDataError`로 멈춘다. `accept_survivors_only=True`(알고도 쓰겠다는 결정)이면 멈추지 않고 표시를 남긴다.
- **표시.** [EarlyData](../../../src/roboframework/backtest/stored_data.py#EarlyData)(`start`, `backfill_first_day`, `survivors_only`, `accepted_survivors_only`, `delisted_count`)를 시세의 `early_data`로 드러낸다. 앞쪽 날을 쓰지 않으면 `None`이다. `to_document()`가 JSON 값이다. 실험 기록에는 결과의 `early_data`로 남는다([Experiments.md 3절](Experiments.md#3-시도-기록)).
- **앞쪽 날의 종목과 배율.** 2020년 앞은 상장주식수가 비어 있으므로([Data.md 16.8](Data.md#168-상장주식수가-빈-연도)), 그날 원주가에 행(봉이든 거래 없음이든)이 있으면 상장된 것으로 본다. 주식 수 배율은 상장주식수 없이 가격 비율로만 정한다. 앞뒤 어느 한쪽의 상장주식수를 모르면 둘을 같다고 놓고 [estimate_share_factor](#421-배율-추정)에 넣는다. 금리는 `start`부터 읽는다.

**읽는 방법**

- 저장소의 공개 메서드만 쓴다. 봉은 [열로 읽기](Data.md#183-열로-읽기)(`read_bar_columns`, 가격은 [PRICE_SCALE](Data.md#183-열로-읽기)(만) 배의 정수, 날짜는 `datetime64[D]`)로 읽어 `Bar`를 만들지 않고 종목마다 정수 배열(가격은 만 배)로 옮긴다(I60). 저장소의 정수가 그대로 들어가므로 `read_bars`로 읽던 때와 값이 비트까지 같다. 배율을 추정할 때만(두 날의 가격 비율이 다를 때) 그 정수를 `Decimal`(지수 −4, 저장소가 주던 것과 같은 값)로 바꾼다.
- 먼저 상장주식수를 해마다 읽어 종목을 알아내고(해의 일부를 읽으면 저장소가 그 해를 통째로 풀어 두므로, 달마다 열두 번 거르는 것보다 한 번이 싸다), 2020년 앞은 거래된 행을 한 번의 열로 읽기와 거래 없음 읽기로 안다. 봉은 종목 100개씩 전체 기간을 원주가와 수정주가 모두 열로 읽는다. 한 종목의 수정주가를 한 번에 읽어야, 읽는 사이에 저장소가 바뀌어도 한 종목 안에서 옛 기준과 새 기준이 섞이지 않는다.
- `quotes`를 부를 때 그날의 `Bar`를 만든다. 값은 저장소가 검사한 것과 이 클래스가 거른 것(가격과 거래량이 0보다 큼)이라 `Bar`의 검사를 다시 하지 않고 만든다(`DailyQuote`는 그대로 만든다).
- 통계량 입력([QuoteHistory](#43-pastmarketdata))은 `Bar`를 거치지 않는다. [history_rows](../../../src/roboframework/backtest/stored_data.py#StoredDailyMarketData.history_rows)`(day)`가 그날 거래된 종목마다 `(종목, 종가, 거래량, 시가, 고가, 저가, 배율)`의 `float`(가격은 정수 ÷ 만, 올바르게 반올림되어 `float(Decimal)`과 같다)을 `quotes`와 같은 종목 차례로 준다. 가격의 정수(가격 × 10,000)가 2^53(약 9.007 × 10^15)보다 작아야 `float`로 바꿔도 값이 같다. 소수 넷째 자리까지 있는 가격으로 약 9,007억 원이 한도이고, 국내 주식의 가격은 이보다 훨씬 작다.
- **거래일에 없는 날의 행.** 읽기를 시작할 때 정한 거래일(원주가가 저장된 날)에 없는 날의 행(상장주식수, 봉, 2020년 앞의 거래 없음)이 나오면 다음 거래일에 넣지 않고 저장소의 `StorageError`(바뀌었으니 다시 읽으라는 글)를 낸다. 읽는 사이에 수집이 빠진 날을 채우면 생긴다.
- 잰 값(I60, 지어낸 자료 600종목 2016~2025년, `early_days`로 2016-01-04부터, 한 프로세스): 만들기 27초 → 4~6초, 모든 날의 통계량 입력 채우기(`daily_series(full_bars=True)`) 30초 → 2.6초. 최고 메모리는 만들기만 1,100MB → 840~880MB, 통계량 입력까지 1,410~1,430MB → 1,220~1,470MB로 잴 때마다의 흔들림(약 ±40MB) 안이다. 종목 수 × 거래일의 정수 배열의 크기는 전과 같다. 실제 자료의 견줌과 재기는 리드가 한다.
- 1,700거래일 × 2,800종목(종목 절반은 나중에 5대 1 분할)의 가짜 자료로 잰 값은 만들기 약 115초, 최대 메모리 약 1.6GB, 모든 날의 `quotes` 한 번씩 약 17초, 날마다 그날 시세만 보는 전략의 `run_backtest` 약 28초다(10코어 Mac). 만들기 시간의 대부분은 저장소가 행마다 봉 객체를 만드는 시간이다. 그래서 한 번 만든 객체를 여러 백테스트에 다시 쓴다.
- `quotes`는 최근에 준 5일만 기억한다. 날마다 지난 여러 달을 다시 요청하는 전략은 느리다. 전략이 필요한 값만 배열로 이어 가는 편이 낫다.

## 5. 일 단위 실행기

[roboframework.backtest.runner](../../../src/roboframework/backtest/runner.py)에 있다. 국내 주식과 ETF만 다룬다.

### 5.1 Strategy

[Strategy](../../../src/roboframework/backtest/runner.py#Strategy)는 날마다 목표 비중을 내는 추상 클래스다. 예측 표와 매매 정책을 묶는 구현은 [ModelStrategy](#55-modelstrategy)다.

- `decide(market: PastMarketData) -> TargetWeights`: `market.last_day` 장 마감까지의 시세로 다음 거래일의 목표 비중을 정한다. 결과의 `as_of`는 `market.as_of`와 같아야 한다.
- `trades_after(market: PastMarketData) -> bool`: `market.last_day`의 결정으로 다음 거래일에 매매하는지. 기본 구현은 늘 참이라 날마다 매매한다. 정한 날에만 매매하는 전략이 이것을 바꾼다.
- 두 메서드 모두 받은 시세에만 기대야 한다. 같은 전략 객체를 여러 번 실행에 쓰기 때문이다.

[HoldingStrategy](../../../src/roboframework/backtest/runner.py#HoldingStrategy)는 지금 보유를 보고 [포트폴리오 결정](Portfolio.md#22-내는-것-portfoliodecision)을 내는 추상 클래스다. `Strategy`와 나란히 두고 실행기가 둘 다 받는다. `Strategy`를 고치지 않으므로 지금 정책과 그 결과는 그대로다. 예측 표와 [포트폴리오 전략](Portfolio.md#2-전략이-받는-것과-내는-것)을 묶는 구현은 [PortfolioModelStrategy](#57-portfoliomodelstrategy)다.

- `decide(market: PastMarketData, account: Account) -> PortfolioDecision`: `market.last_day` 장 마감까지의 시세와 그 계좌의 상태로 결정한다. 목표의 `as_of`는 `market.as_of`와 같아야 한다.
- `trades_after(market) -> bool`: `Strategy`와 같다.
- 전략 객체는 아무것도 기억하지 않는다. 옮기는 중인 종목은 실행기가 계좌마다 들고 있다가 다음 결정에 `account.moving`으로 넘긴다([포트폴리오 설계 4.1](Portfolio.md#41-옮기는-중인-종목)).

[Account](../../../src/roboframework/backtest/runner.py#Account)는 계좌(몫) 하나의 그날 장 마감 상태다. 바꿀 수 없는 값이다.

| 필드 | 뜻 |
| --- | --- |
| `holdings` | [HeldWeights](Portfolio.md#21-받는-것-portfolioinputs). 종목마다 `주식 수 × 마지막 평가 가격 ÷ 총자산`을 소수 20자리에서 내리고, 나머지를 현금으로 적어 합이 정확히 1이다. 거래가 없던 보유는 마지막 평가 가격이다. |
| `shares` | 종목마다 주식 수 |
| `prices` | 보유 종목마다 마지막 평가 가격 |
| `equity` | 총자산 |
| `moving` | 앞 결정이 낸 옮기는 중인 종목. 첫 결정에는 비어 있다. |
| `skip_threshold` | 이 실행의 건너뛰기 기준 |

- `smallest_step(price) -> Decimal`: 한 번에 옮길 수 있는 가장 작은 비중 `min(1, max(skip_threshold, price ÷ equity))`. 건너뛰기 기준과 한 주의 비중 가운데 큰 쪽이다([포트폴리오 설계 2.1](Portfolio.md#21-받는-것-portfolioinputs)의 `smallest_steps`).

### 5.2 run_backtest

[run_backtest](../../../src/roboframework/backtest/runner.py#run_backtest)의 인자는 모두 키워드 전용이고 `BacktestResult`를 돌려준다.

| 인자 | 타입 | 뜻 |
| --- | --- | --- |
| `data` | `DailyMarketData` | 시세 |
| `strategy` | `Strategy \| HoldingStrategy` | 전략 |
| `start`, `end` | `date` | 평가할 기간(양 끝 포함) |
| `initial_cash` | `Decimal` | 시작할 때의 원화 현금. 0보다 크다. |
| `cost_model` | `CostModel` | 수수료와 세금. 기본값이 없다. 거래일마다 그날의 모델(`cost_model.on(day)`, [CostModel](Allocation.md#32-costmodel))로 비용을 잰다. 날짜와 관계없는 모델은 자기 자신을 돌려주므로 계산이 같다. |
| `universe` | `Collection[Instrument] \| None` | 주면 이 종목만 보이고 살 수 있다. 기본값 `None` |
| `skip_threshold` | `Decimal` | 자금 배분의 건너뛰기 기준. 기본값 0.005 |
| `annualization` | `int` | 연환산 계수. 기본값 252 |
| `fill` | `FillModel` | [체결 모델](#521-체결-모델). 기본값은 시가에 체결(`open`) |

- `run_tranches`와 `check_universe`도 같은 `fill`을 받는다. 몫마다 같은 체결 모델을 쓴다.
- 기간 앞에 거래일이 하나 이상 있어야 한다. 첫 결정을 그날 종가로 하고, 그날 지수가 시작 값이 된다. 앞 거래일이 없거나 기간에 거래일이 없거나 `start`가 `end`보다 늦으면 `ValueError`다.
- 전략이 낸 예외는 그대로 올린다. 결과가 `TargetWeights`가 아니면(`HoldingStrategy`는 `PortfolioDecision`이 아니면) `TypeError`다. `HoldingStrategy`의 결과는 그 `target`을 아래처럼 검사한다. `as_of`가 다르거나, 원화가 아닌 현금·종목이나 옵션·선물의 비중이 0보다 크거나, `universe` 밖 종목의 비중이 0보다 크면 `ValueError`다.

기간의 거래일 t마다 다음을 차례로 한다.

1. **결정**: t−1일까지의 `PastMarketData`를 전략에 주고 목표 비중을 받는다. 전략의 `trades_after`가 거짓이면 결정을 부르지 않고 t일에는 3 대신 [하한가로 못 판 주문](#52-run_backtest)이 남았을 때 그것만 판다. 다만 기간의 첫 거래일에는 `trades_after`를 묻지 않고 늘 결정하고 체결한다. 그러지 않으면 다음에 매매하는 날까지 현금만 들고 있게 된다. `trades_after`의 결과가 `bool`이 아니면 `TypeError`다.
2. **주식 수 배율**: t일 시세의 `share_factor`를 보유 수량에 곱한다. 정수로 내리고, 1주가 안 되는 몫은 마지막 평가 가격을 배율로 나눈 값으로 현금에 더한다(단주 대금). 거래가 없는 날에도 한다. 그다음 [상장폐지된 보유](#522-상장폐지된-보유)를 현금이나 0으로 바꾸고, 긴 정지 뒤 크게 뛴 보유의 가격을 자른다.
3. **체결**: t일 **시가**로 [allocate](Allocation.md#42-allocate)를 불러 주식 수를 정하고, [체결 모델](#521-체결-모델)이 정한 가격에 전량 체결한다(`open`이면 시가). 비중은 전날까지의 정보로 정하고, 시가는 그 비중을 주문 수량으로 바꿀 때 쓴다. 전날 종가로 수량을 정하면 시가가 뛴 날 현금이 모자라기 때문이다.
4. **평가**: t일 종가로 보유를 평가해 `DailyRecord`를 만든다. 거래 금액은 체결한 가격으로 잰 금액이다.

마지막 날의 종가로는 결정하지 않는다. 체결할 날이 없기 때문이다.

**포트폴리오 결정**(`HoldingStrategy`): 위의 1에서 t−1일 장 마감의 [Account](#51-strategy)를 함께 넘기고, 결정의 `moving`을 그 계좌의 표시로 바꿔 든다. 3에서 결정의 `kept`를 [allocate](Allocation.md#42-allocate)의 `kept`로 넘겨 그 종목의 주식 수를 둔다(거래가 있는 보유만. 거래가 없는 보유는 원래 묶인다). 체결 뒤에 표시를 다음처럼 고친다.

- **막힌 주문의 표시를 되돌린다**([포트폴리오 설계 4.1](Portfolio.md#41-옮기는-중인-종목)). 결정이 표시를 지웠어도 주문이 막히면 덜 사거나 덜 판 채 남기 때문이다. 이미 적힌 표시는 그대로 둔다.
  - 상한가로 못 산 보유 종목: 사는 중.
  - 하한가로 못 판 종목과, 봉이 없어 사고팔지 못한 보유 종목(`kept`는 뺌): 목표 비중이 0이면 파는 중, 결정할 때의 비중보다 작으면 줄이는 중, 크면 사는 중.
- **보유에 없는 종목의 표시는 지운다.** 상한가로 첫걸음을 못 산 종목은 보유에 없으므로 지우고 다음 결정에서 새로 고른다.
- 매매하지 않는 날에는 표시를 바꾸지 않는다. 하한가로 못 판 주문은 지금처럼 판다.

**가격이 없는 날**: 봉이 없는 종목은 그날 사고팔 수 없다.

- 보유 종목이면 수량을 그대로 두고 마지막 평가 가격(배율이 있으면 나눈 값)으로 평가한다. 거래가 다시 시작되면 그 뒤의 매매하는 날에 다시 사고판다.
- 사려던 종목이면 그 몫을 현금으로 둔다.
- 매매하는 날에 봉이 없어 사고팔지 못한 종목은(아래의 하한가로 못 판 종목과 달리) 기억했다가 거래가 다시 시작된 날 따로 사고팔지 않는다. 날마다 매매하는 전략은 바로 다음 날의 결정으로 다시 맞추고, 정한 날에만 매매하는 전략은 다음에 매매하는 날까지 그대로 둔다(팔려던 종목은 보유, 사려던 몫은 현금). 매매하는 날이 아닌 날에 매매가 생기지 않고, 며칠 지난 결정으로 거래하지 않기 위해서다. 그 대신 정지됐던 종목을 많게는 한 주기 더 들고 있을 수 있다.
- 묶인 보유가 있으면 총자산 `E`에서 묶인 평가액을 뺀 `V`만 배분한다. 비중의 기준은 그대로 `E`이므로 나머지 비중에 `E ÷ V`를 곱해 넘기고, 합이 1을 넘으면 1이 되게 같은 비율로 줄인다. 건너뛰기 기준에도 `E ÷ V`를 곱한다(1을 넘지 않게).
- 행(봉이 없는 날의 행 포함)이 끝나 다시 나오지 않으면 [상장폐지된 보유](#522-상장폐지된-보유)로 셈한다. 행이 남아 있는 정지는 위처럼 마지막 가격으로 평가하고 결과의 `halted`로 드러낸다.

**상한가·하한가로 잠긴 날**: 하루 내내 한 가격으로만 거래되어 한쪽 주문이 체결되지 않는 날이다. 상한가로 잠긴 종목은 **사지 못하고** 팔 수는 있으며, 하한가로 잠긴 종목은 **팔지 못하고** 살 수는 있다.

- 잠긴 종목은 [find_locked](../../../src/roboframework/backtest/price_limits.py#find_locked)`(quotes, before) -> `[LockedInstruments](../../../src/roboframework/backtest/price_limits.py#LockedInstruments)가 찾는다. `up`이 상한가, `down`이 하한가로 잠긴 종목이다. 시가·고가·저가가 모두 같고 전날 종가보다 29% 이상 올랐으면 상한가, 29% 이상 내렸으면 하한가다(분할은 배율로 맞춘다). 바로 전 거래일에 거래가 없었으면 잠긴 것으로 보지 않는다. 상한가의 판단은 [예측 대상](Features.md#51-다음-날-시가에서-재는-예측-대상)과 같은 기준 값과 같은 계산을 쓴다. 다르면 모델이 배운 정답과 백테스트가 어긋난다. 종가까지 알아야 정해지는 사실이지만 전략에는 주지 않고 체결만 막으므로 미래 정보가 새지 않는다.
- 먼저 모두 거래되는 것으로 보고 수량을 정한 뒤, 잠겨서 안 되는 주문이 있으면 그 종목을 지금 수량에 묶고 다시 나눈다. 묶인 보유는 그날 시가로 평가하고, 위의 거래가 없는 보유와 같은 방법으로 나머지를 맞춘다. 다시 나눠서 안 되는 주문이 또 생기면 되풀이한다. 다만 처음 나눌 때 없던 매도는 나머지를 줄이느라 생긴 것이지 결정이 원한 것이 아니므로, 막기만 하고 아래의 남은 주문으로 두거나 막힌 횟수로 세지 않는다. 그래서 **못 산 돈은 현금으로 남고** 다른 종목을 더 사지 않으며, 못 판 만큼 돈이 모자라면 나머지를 덜 산다. 안 되는 주문이 없으면 다시 나누지 않으므로 잠긴 날이 없는 시세의 결과와 같다.
- 하한가로 **못 판 주문은 남겨 두었다가 팔 수 있는 첫날 시가에 판다.** 매매하는 날이 아니어도 판다. 일부만 줄이려던 주문이면 남기려던 수량만 남긴다(그 사이의 분할은 배율로 맞춘다). 판 돈은 다음에 매매하는 날까지 현금이다. 파는 일은 이미 정해졌고 실제로도 주문을 날마다 다시 내면 되기 때문이다. 그 전에 매매하는 날이 오면 새 결정이 이긴다. 다만 그날 봉이 없고 새 결정도 담지 않는 종목이면 주문을 계속 남긴다.
- 상한가로 못 산 주문은 남기지 않는다. 예측은 정한 날에 사는 것을 전제로 하므로 며칠 뒤의 다른 가격에 사지 않는다.
- 막힌 주문을 결과의 `blocked_buys`와 `blocked_sells`로 센다. 하한가가 며칠 이어지면 못 판 날마다 한 번씩 센다.

**다루지 않는 것**: 호가 차이, 거래량보다 큰 주문, 장중에 풀린 상한가·하한가의 일부 체결(체결 모델이 정한 가격에 모두 체결된 것으로 본다), 배당, 현금의 이자는 넣지 않는다. 앞의 셋은 성과를 실제보다 좋게, 배당과 이자는 나쁘게 만든다. 특히 현금을 많이 드는 전략은 이자가 빠진 만큼 낮게 보인다. 하루 안의 체결 가격의 흔들림은 [체결 모델](#521-체결-모델)로 넣을 수 있다. 다만 가격이 우리 주문과 상관없이 뽑히므로, 우리 주문이 가격을 움직이는 일(시장 충격)은 여전히 없다.

#### 5.2.1 체결 모델

매매하는 날 종목 하나를 어떤 가격에 사고파는지 정한다(E799). [roboframework.backtest.fills](../../../src/roboframework/backtest/fills.py)의 [FillModel](../../../src/roboframework/backtest/fills.py#FillModel)`(*, kind="open", seed=0)`이다. `kind`는 [FILL_KINDS](../../../src/roboframework/backtest/fills.py#FILL_KINDS)의 하나다.

| `kind` | 체결 가격 |
| --- | --- |
| `open` | 그날 시가(이 모델이 생기기 전과 같음) |
| `triangular` | 저가 a, 시가 c, 고가 b의 삼각 분포에서 뽑음. 시가 근처가 가장 흔하고 저가·고가로 갈수록 드물다. |
| `uniform` | 저가~고가에서 고르게 뽑음 |

- `price(*, day, instrument, side, bar) -> Decimal`이 가격을 낸다. 뽑는 수 u는 `seed`, 날, 종목(시장과 코드), 방향(`buy`, `sell`)의 SHA-256 앞 8바이트를 2⁶⁴로 나눈 [0, 1)의 수다. 그래서 **종목·날짜·매수와 매도마다 따로** 뽑히고, 실행 순서나 다른 종목과 상관없이 **씨앗에서만** 나온다. 같은 씨앗이면 같은 가격이다. 같은 날 같은 종목을 사는 계좌가 여럿이면(몫, 운용 층의 모의 계좌와 계좌) 모두 같은 가격에 산다.
- 삼각 분포는 역누적분포로 뽑는다: `u < (c − a) ÷ (b − a)`이면 `a + √(u(b − a)(c − a))`, 아니면 `b − √((1 − u)(b − a)(b − c))`. 원 단위로 반올림하고(짝수 쪽) 저가~고가 안에 둔다. 호가 단위는 보지 않는다.
- 저가나 고가가 0 이하이거나 고가가 저가보다 크지 않은 봉은 시가다. 상한가·하한가로 잠긴 날은 시가·고가·저가가 같아 늘 그 가격이고, 잠긴 날의 처리([위](#52-run_backtest))는 그대로다.
- `OPEN_FILL`은 `FillModel()`이다. `open`이면 실행기는 이 모델이 생기기 전과 같은 계산을 그대로 한다(결과가 같다).

**주식 수와 현금**(E799의 (2)). **주식 수는 결정 때 쓰는 가격(시가)으로 정하고, 체결 금액만 뽑은 가격으로 한다.** 실제로도 주문 수량은 체결 가격을 알기 전에 내기 때문이다. 뽑은 가격으로 주식 수를 다시 정하면 그날의 가격을 미리 안 셈이 된다.

1. 시가로 [allocate](Allocation.md#42-allocate)를 불러 주식 수를 정한다(상한가·하한가로 막혀 다시 나누는 일도 시가로 한다).
2. 파는 종목마다 뽑은 매도 가격으로 금액과 비용(`cost_model.estimate`)을 다시 재어 현금에 더한다.
3. 사는 종목마다 뽑은 매수 가격으로 금액과 비용을 잰다. 그 합이 2 뒤의 현금보다 크면 **사는 수량을 줄인다**: 모든 매수 수량에 `현금 ÷ 필요한 돈`을 곱해 내리고, 그래도 모자라면 금액이 가장 큰 매수(같으면 종목 코드 순)에서 한 주씩 뺀다. 그래서 **현금이 음수가 되지 않는다**. 줄인 만큼은 현금으로 남는다.
4. 체결한 종목의 평가 가격은 체결 가격이고, 같은 날 종가로 다시 평가한다. 하한가로 못 판 주문을 나중에 파는 날도 뽑은 매도 가격에 판다.

시가로 정한 수량이라 뽑은 가격이 시가보다 높은 날 매수가 많으면 현금이 모자랄 수 있고, 그때만 3에서 줄인다. 시가보다 낮게 체결되면 남는 돈은 현금이다.

**시간.** 가짜 시세(60종목 × 280일, 비교 기간 40일)에서 예측 표만으로 실행하는 3단계([run_predictions](#63-run_walk_forward))는 `open` 0.44초, `triangular` 씨앗 하나 0.45초, 씨앗 다섯 0.70초였다. 씨앗 하나를 더할 때마다 실험의 백테스트 한 번(약 0.06초)이 더 든다. 견줄 기준과 바구니는 한 번만 돌리므로 다섯 배가 되지 않는다. 운용 시도는 씨앗마다 처음부터 굴리므로 시험 부분이 씨앗 수만큼 늘어난다.

**씨앗 여럿의 값.** [measure_spread](../../../src/roboframework/backtest/fills.py#measure_spread)`(fills, values: Mapping[str, Sequence[float]]) -> FillSpread | None`은 체결 모델마다 잰 값(이름마다 모델 순의 값)을 [FillSpread](../../../src/roboframework/backtest/fills.py#FillSpread)(`kind`, `seeds`, 이름마다 [FillValues](../../../src/roboframework/backtest/fills.py#FillValues): `values`(씨앗 순), `mean`, `spread`(표본 표준편차, 씨앗이 하나면 0))로 묶는다. 모델이 `open` 하나면 `None`이다. 값의 수가 모델의 수와 다르면 `ValueError`다. `to_document()`로 결과 파일에 적는다.

#### 5.2.2 상장폐지된 보유

보유 종목이 원주가 행에서 사라져 다시 나오지 않으면 상장폐지로 보고 현금으로 바꾼다(R71, I74, [조사 2.1](../../../reference/research/상장폐지손실조사.md#21-우리-원주가에서-확인한-것)). 그 전에는 마지막 가격으로 계속 평가해, 폐지된 주식의 돈을 다시 쓰지 못하고 긴 정지 뒤 폐지된 것을 실제보다 크게 보았다. 백테스트([run_backtest](#52-run_backtest), [run_tranches](#56-몫으로-나눈-매매))와 운용 층의 굴리기와 정책 학습([6.15](#615-여러-포트폴리오를-함께-굴리기))이 같은 실행기를 쓰므로 모두 같다.

**폐지로 보는 때.** 거래일 t에 보유 종목의 행이 없으면(그날 `quotes`에 없으면), 실행기가 받은 **시세 전체**에서 t 뒤에 그 종목의 행이 다시 나오는지 본다(`data.next_listed_day`).

- 다시 나오면(이전상장, 재상장, 하루 이틀 빠진 행) 폐지가 아니다. 지금처럼 마지막 가격으로 평가하고 `halted`에 든다. 그런 종목을 결과의 `reappeared`에 모은다.
- 다시 나오지 않으면 t가 **현금이 되는 날**이다. 행이 끝난 다음 거래일이다. 행이 끝난 날에 바꾸면 그날 폐지를 미리 알아 그 돈으로 그날 다른 종목을 사는 셈이 되기 때문이다.
- 시세의 마지막 날에 행이 끝난 것은 다음 거래일이 없으므로 폐지로 보지 않는다(보유 그대로). "시세 전체"는 실행기가 받은 `data`다. 열린 구간만 보이는 [PastMarketData](#43-pastmarketdata)면 그 `last_day`까지이고, 그 뒤에 행이 다시 나와도 폐지로 본다. 실행 기간의 끝(`end`)에는 매이지 않는다.
- **잘린 자료의 끝에서는 폐지로 잘못 볼 수 있다.** 정책의 학습처럼 시세를 어느 날까지만 잘라 주면, 그 끝에 걸쳐 행이 비었다가 끝 뒤에 다시 나오는 종목(이전상장, 재상장, 며칠 빠진 행)은 잘린 시세 안에서 다시 나오지 않으므로 폐지로 보인다. 잘린 끝 바로 앞의 며칠에만 생기는 일이고, 홀드아웃이나 뒤의 날을 보지 않으려면 피할 수 없다. 같은 날을 더 긴 시세로 다시 굴리면 폐지가 아니고 `reappeared`에 든다.

**값.** 현금이 되는 날 장이 열리기 전에(배율을 적용한 뒤, 체결 앞에) 바꾼다. 그날의 결정(전날 장 마감)은 이 일을 모르고 정해졌고, 바뀐 현금은 그날의 체결에 쓰인다. 비용은 매기지 않고 매매로 세지 않는다(`trades`, 매매 금액, 회전율에 들지 않음).

- **마지막 가격.** 값은 `수량 × 마지막 평가 가격`이다. 마지막 평가 가격은 마지막으로 봉이 있던 날의 종가에 그 뒤의 배율을 나눈 값이다(위 2). 수량과 가격은 지금의 권리 처리(수정주가와 상장주식수로 추정한 배율)를 그대로 따르므로, 정지 중의 감자·병합이 수정주가에 들어 있으면 정리매매의 큰 오름으로 세지 않는다. 정리매매의 하락은 마지막 봉까지의 가격에 이미 들어 있다.
- **긴 정지 뒤의 폐지는 0이다.** 원주가로 마지막 거래된 날(`data.last_traded_day`, 수정주가가 없어 버린 봉의 날도 넣음) 다음 날부터 현금이 되는 날 앞날까지의 거래일 수가 [DELISTED_HALT_DAYS](../../../src/roboframework/backtest/runner.py#DELISTED_HALT_DAYS)(40)를 넘으면 값을 0으로 둔다(−100%). 40은 2020년 뒤 정지된 채 끝난 129개에서 짧은 정지(합병·교환으로 보이는 것, 11~40거래일)와 긴 정지(62거래일 이상)를 가르는 자리다. 정확히 40이면 마지막 가격이다.
- **버린 마지막 봉.** 마지막 거래된 날의 봉이 수정주가가 없어 버려졌으면([4.4](#44-storeddailymarketdata)의 `missing_adjusted`), 그날의 종가가 아니라 그 앞의 가격으로 바꾼 것이다. 이것을 조용히 쓰지 않고 그 기록의 `unpriced_day`에 버린 봉의 날을 적는다. 정리매매 끝에서 수정주가가 빠지면 하락이 빠진 값이라 결과를 믿기 전에 확인한다.
- 까닭(폐지 목록의 `reason`)은 셈에 쓰지 않는다. 합병·교환으로 받는 주식은 마지막 종가로 판 것으로 본다.

**긴 정지 뒤 크게 뛴 보유는 자른다.** 원주가와 수정주가 모두에 정지 중의 병합이 빠진 종목(실제 자료의 052670: 620거래일 정지 뒤 +15,285%)은 위의 권리 처리로도 이익으로 세어진다. 그래서 보유 종목이 봉 없이 지내다 봉이 다시 생긴 날, 원주가로 마지막 거래된 날 다음 날부터 그날 앞날까지의 거래일 수가 40을 넘고 그날의 시가나 종가가 마지막 평가 가격의 [JUMP_LIMIT](../../../src/roboframework/backtest/runner.py#JUMP_LIMIT)(5)배를 넘으면, 그 계좌에서 그 종목의 가격을 **마지막 평가 가격(정지 앞의 값)으로 자른다.**

- 자른 가격은 그 계좌가 그 종목을 다 팔거나 폐지로 바꿀 때까지 시가(체결), 뽑은 체결 가격, 종가(평가) 모두에 쓴다(그보다 낮으면 낮은 쪽). 배율이 생기면 평가 가격처럼 나눈다. 자르는 동안 더 사는 것도 자른 가격으로 산다. 그 종목을 다 판 뒤 새로 사면 자르지 않는다.
- 결과의 `capped`에 종목, 날, 정지한 거래일 수, 정지 앞의 가격, 그날의 원주가 시가와 종가를 적는다.
- 같은 시세를 보는 다른 계좌(몫)도 저마다 같은 규칙으로 자른다. 그날 처음 사는 계좌는 보유가 없으므로 자르지 않는다.

**전략에 보이지 않는다.** 폐지되리라는 것과 폐지일은 셈에만 쓴다. 전략과 운용 규칙이 받는 시세([PastMarketData](#43-pastmarketdata))의 두 메서드는 그날까지의 사실만 주고, 특징값은 그것을 쓰지 않는다. 그래서 행이 끝난 날까지의 결정은 그 뒤의 자료와 관계없이 같다. 한계: 현금이 되는 날 장 마감의 계좌에는 그 종목이 현금으로 보인다. 행이 그날 없다는 것은 그날 알 수 있지만, 다시 나오지 않는다는 것은 시세 전체를 본 것이다. 다시 나오는 종목은 드물고 결과의 `reappeared`로 수를 센다.

**결과.** 결과의 `delisted`에 [Delisting](../../../src/roboframework/backtest/runner.py#Delisting)마다 종목(`instrument`), 현금이 된 날(`day`), 원주가로 마지막 거래된 날(`last_traded`, 모르면 `None`), 그 뒤 정지한 거래일 수(`halted_days`), 수량(`quantity`), 한 주의 마지막 평가 가격(`price`), 현금이 된 값(`value`, 긴 정지면 0), 0으로 두었는지(`is_zeroed`), 버린 마지막 봉의 날(`unpriced_day`, 없으면 `None`)을 적는다. 자른 것은 [CappedJump](../../../src/roboframework/backtest/runner.py#CappedJump)(`instrument`, `day`, `halted_days`, `before`, `open`, `close`)다. 둘 다 `to_document()`가 JSON 값이다. 실험 결과의 요약에는 [delisting_document](../../../src/roboframework/backtest/runner.py#delisting_document)`(result) -> dict`가 있는 것만 넣는다(`delisted`, `capped`, `reappeared_count`, [실험 설계 4절](Experiments.md#4-결과의-요약)).

**바이트까지 같은 결과.** 보유 종목의 행이 끝나지도 다시 나오지도 않고 자른 것도 없으면 실행기는 이 절이 생기기 전과 같은 계산을 하고, 요약에도 키를 더하지 않는다. 그래서 그런 백테스트의 결과와 기록은 바이트까지 같다.

**옛 기록을 보는 법.** 실행기의 판 번호를 따로 두지 않고, 시도의 ID에도 넣지 않는다. 바뀌는 것이 2층 전략의 결정이 아니라([규칙의 판](Portfolio.md#36-2층-규칙의-판)을 올리는 때가 아님) 폐지된 보유의 셈뿐이고, 값은 마지막 가격 그대로라 긴 정지 뒤의 폐지(2020년 뒤 셋)와 자른 것(052670)을 빼면 평가액이 같기 때문이다. 다른 것은 그 현금을 다시 쓸 수 있게 된 것이다.

- **견주는 기준인 바구니도 바뀐다.** [run_benchmark](#67-시장-영향을-뺀-성과)도 같은 실행기로 굴리므로 바구니가 든 종목이 폐지되면 그 셈도 바뀐다. 실제 자료(2020-01-03~2024-07-08)에서 잰 크기는 작다. 바구니의 폐지는 041140, 000060, 091990 셋이고, 누적 수익률은 −23.07%에서 −23.18%로, 연 Sharpe는 −0.1126에서 −0.1125로 바뀌었으며, 하루 수익률의 상관은 0.99998이다. 그래서 바구니로 잰 옛 결과(초과수익, 시장 영향을 뺀 성과)도 새 결과와 그대로 견준다.
- 이 절이 생기기 전(2026-12-25 앞)에 끝난 시도의 결과는 다시 세지 않고 그대로 둔다. 같은 설정을 다시 부르면 ID가 같아 이미 있는 시도로 본다.
- 옛 결과와 새 결과는 바구니를 거친 작은 차이를 빼면 폐지된 종목을 들었던 시도에서만 다르다. 새 결과에서 그런 시도는 요약에 `delisted`가 있다. 옛 결과에는 이 키가 없으므로, 견주기 전에 그 시도가 폐지 종목을 들었는지 알고 싶으면 새로 돌린다. 2020년 앞의 날을 쓴 시도는 폐지 종목을 사는 일이 잦아 차이가 크다.

### 5.3 BacktestResult

[BacktestResult](../../../src/roboframework/backtest/runner.py#BacktestResult)는 사용자에게 보여 줄 자세한 결과다. 매핑은 읽기 전용이다.

| 필드 | 뜻 |
| --- | --- |
| `records` | 날짜별 `DailyRecord`의 튜플. 연도별 표와 초과수익은 이것으로 계산한다. 날마다의 현금 비중은 `record.cash ÷ record.equity`이고, 기간 평균은 지표의 `average_cash_ratio`다. |
| `initial_equity`, `initial_index` | 지표의 시작 값 |
| `metrics` | 전체 기간의 `PerformanceMetrics` |
| `trades` | 날짜별 종목별 매매 수량(양수 매수, 음수 매도). 매매가 없던 날은 넣지 않는다. |
| `total_cost` | 비용의 합 |
| `costs` | 날짜별 비용. 비용이 없던 날은 넣지 않는다. 모두 더하면 `total_cost`다. |
| `halted` | 봉이 없는데 보유하던 종목. 날짜별이고 없던 날은 넣지 않는다. |
| `blocked_buys`, `blocked_sells` | [상한가·하한가로 잠겨](#52-run_backtest) 막힌 주문 수. 날짜별 종목별이고 없던 날은 넣지 않는다. 몫마다 다른 주문으로 세어 더한다. |
| `blocked_buy_count`, `blocked_sell_count` | 위를 모두 더한 횟수 |
| `holdings` | 마지막 날의 보유 주식 수 |
| `delisted` | [상장폐지로](#522-상장폐지된-보유) 현금이나 0이 된 보유(`Delisting`)의 튜플. 몫마다 따로 적고 몫의 순서다. 없으면 빈 튜플. |
| `capped` | 긴 정지 뒤 크게 뛰어 가격을 자른 보유(`CappedJump`)의 튜플. 없으면 빈 튜플. |
| `reappeared` | 행이 끊겼다 다시 나와 폐지로 보지 않은 보유 종목. 없으면 빈 집합. `reappeared_count`가 그 수다. |
| `moving` | 계좌(몫)마다, 날짜별로 그날 체결 뒤의 옮기는 중인 종목. 표시가 없던 날은 넣지 않는다. 몫의 순서이고, `Strategy`로 돌렸으면 계좌마다 빈 매핑이다. |

### 5.4 작은 종목군 검사

[check_universe](../../../src/roboframework/backtest/runner.py#check_universe)`(*, universe, …) -> UniverseCheck`는 같은 전략을 모든 종목과 `universe`(예: 코스피200)만으로 한 번씩 실행한다. 작은 종목 몇 개에 기댄 성과인지 보기 위해서다. 나머지 인자는 `run_backtest`와 같다.

- [UniverseCheck](../../../src/roboframework/backtest/runner.py#UniverseCheck)는 두 결과 `full`과 `restricted`(`BacktestResult`)를 담는다. 얼마나 떨어지면 불합격인지는 M6에서 정한다.
- `universe`가 비면 `ValueError`, 원소가 `Instrument`가 아니면 `TypeError`다. `run_backtest`의 `universe`도 같다.
- 종목군은 기간 내내 같다. 지금의 지수 구성을 과거에 쓰면 살아남은 종목만 보는 치우침이 생긴다.
- [ModelStrategy](#55-modelstrategy)는 이미 적은 예측 표를 읽으므로, 표에 `universe` 밖의 종목이 있으면 고르다가 `ValueError`가 날 수 있다. 이런 전략은 작은 종목군의 시세로 예측한 표를 따로 만들어 각각 실행해 견준다. 그러면 종목군 안의 순위도 다시 매겨져, 같은 종목의 예측값도 모든 종목으로 예측한 것과 다르다.

### 5.5 ModelStrategy

[ModelStrategy](../../../src/roboframework/backtest/model_strategy.py#ModelStrategy)`(*, predictions: PredictionTable, policy: TradingPolicy, rebalance_days: int, offset: int = 0)`는 다 적은 [예측 표](#64-predictiontable)와 매매 정책을 묶은 `Strategy`다. 모델은 받지 않는다. 백테스트하는 동안 모델을 부르지 않아야 모델이 본 값을 기억해 써먹을 수 없기 때문이다([투자 모델 설계](Models.md#115-미래-자료를-막는-방법)). 모듈은 [roboframework.backtest.model_strategy](../../../src/roboframework/backtest/model_strategy.py)다.

- **고르는 날**: 시세의 첫 거래일을 0번으로 세어 번호를 `rebalance_days`로 나눈 나머지가 `offset`인 날이다. 시세에만 달려 있어 백테스트를 언제 시작하든 같은 날에 고른다. 시세의 첫날(`StoredDailyMarketData`의 `start`)을 바꾸면 고르는 날도 바뀐다. [find_choice_day](../../../src/roboframework/backtest/model_strategy.py#find_choice_day)`(trading_days, rebalance_days, offset=0)`가 마지막 거래일에 쓸 고르는 날(그날 포함)을 준다. 아직 고른 날이 없으면 `ValueError`다.
- 목표 비중은 고르는 날의 예측 전체를 `policy.decide`에 넘겨 정한다. 순서 점수가 있는 표는 [make_strategies](../../../src/roboframework/backtest/validation.py#make_strategies)가 먼저 [추린다](#64-predictiontable). 다른 날에는 바로 앞의 고르는 날의 것을 시각만 바꿔 낸다.
- `trades_after`는 고르는 날에만 참이다. 첫 고르는 날보다 앞이면 거짓이다. 그래서 매매는 고르는 날의 다음 거래일에만 있고, 그 사이에 비중이 벌어져도 사고팔지 않는다. 백테스트의 첫 거래일만 예외로, 앞서 고른 목표 비중을 산다([5.2](#52-run_backtest)).
- 고르는 날의 예측이 비면(종목군이 없던 날) 모두 원화 현금이다. 표에 없는 날이면 `ValueError`다. 빠뜨린 예측을 현금으로 넘기지 않기 위해서다.
- 통계량은 표에 없으므로, 통계량이 필요한 정책(설명서의 `features`가 비지 않음)은 `ValueError`다. `rebalance_days`가 1보다 작거나, `offset`이 0 이상 `rebalance_days` 미만이 아니거나, 표와 정책의 `prediction_name`이 달라도 `ValueError`, 타입이 틀리면 `TypeError`다. 정책이 낸 예외는 그대로 올린다.

### 5.6 몫으로 나눈 매매

예측 기간이 20일이면 20일마다 한 번 고르게 되어, 성과가 어느 날에 골랐는지의 운에 크게 달려 있다. 그래서 돈을 몇 몫으로 나눠 서로 다른 날에 고른다(E401). [roboframework.backtest.tranches](../../../src/roboframework/backtest/tranches.py)에 있다.

- [TrancheSchedule](../../../src/roboframework/backtest/tranches.py#TrancheSchedule)`(*, horizon_days: int, count: int)`: 예측 기간 H와 몫의 수로 고르는 날을 정한다. `step_days`는 `H ÷ count`이고, 이 간격마다 한 몫이 차례로 다시 고른다. 몫 하나는 H일마다 고르고 H일을 든다. `count`가 H를 나누지 못하면 `ValueError`다. 들고 있는 기간이 예측 기간과 달라지기 때문이다.
- **몫의 수는 예측 기간에 맞춘다(E439).** 연구 설정의 `tranche_count`는 적어도 이만큼 나누라는 뜻이고, `TrancheSchedule.at_least(horizon_days, count)`가 실제 수를 정한다. H의 약수 가운데 `count` 이상인 가장 작은 수이고, H가 `count`보다 짧으면 H다(날마다 한 몫씩 고르므로 더 나눌 수 없다). 어떤 H에서나 몫 하나가 정확히 H일을 든다. `tranche_count`가 4일 때의 값이다.

| 예측 기간 H | 1 | 2 | 3 | 5 | 10 | 20 | 63 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 몫의 수 | 1 | 2 | 3 | 5 | 5 | 4 | 7 |
| 몫이 고르는 간격(일) | 1 | 1 | 1 | 1 | 2 | 5 | 9 |

  H가 큰 소수(예: 19)면 몫이 H개가 되어 한 몫의 돈이 작아진다. 주식 수를 정수로 자른 영향이 커지므로 그런 기간은 쓰지 않는 편이 낫다.
- [make_schedule](../../../src/roboframework/backtest/validation.py#make_schedule)`(horizon_days, settings) -> TrancheSchedule`이 연구 설정의 `tranche_count`를 `at_least`에 넘겨 실험의 일정을 만든다.
- `choice_days(trading_days)`는 마지막 거래일의 다음 날에 들고 있을 몫들이 고른 날이다. 모두 마지막 거래일에서 H일 안이다.
- **몫은 서로 다른 계좌처럼 따로 굴린다.** 한 몫이 다시 고르는 날에는 그 몫의 종목과 현금만 사고판다. 나머지 몫은 주식 수를 그대로 둔다. [run_tranches](../../../src/roboframework/backtest/runner.py#run_tranches)가 몫마다의 `Strategy`를 같은 날짜로 함께 실행하고 합친 `BacktestResult` 하나를 준다.
- **첫날.** 시작 현금을 몫의 수로 똑같이 나눈다(1원 미만은 첫 몫에). 몫마다 그 전에 마지막으로 고른 날의 예측으로 첫날 모두 산다. 전부터 이렇게 굴리던 것을 첫날에 새로 사는 셈이다. 첫날부터 주식을 다 들고 있어 비교 기간이 짧아지지 않지만, 가장 오래된 예측은 H일에 가깝다. 하루에 한 몫씩 채우면 처음 15일의 현금이 성과에 섞인다.
- **흘러간 비중.** 몫끼리는 다시 맞추지 않는다. 오른 몫은 커진 채로 그 돈을 모두 굴린다. 4분의 1로 되돌리려면 고르는 날이 아닌 몫도 팔아야 해 "나머지는 그대로 든다"에 어긋나고 매매가 는다. 결과는 시작일만 다른 같은 전략 넷을 나눠 든 것과 같다. 몫 안에서는 다시 고를 때 그 몫의 돈을 정책의 비중대로 맞춘다.
- 건너뛰기 기준도 몫마다 본다. 그래서 종목 하나의 목표가 전체의 1.25%여도 몫 안에서는 5%라, 기준 0.5%p가 매매를 막지 않는다.
- 합치기: 총자산, 현금, 매매 금액, 비용, 주식 수, 날마다의 매매는 더하고, 비중은 합친 총자산으로 다시 센다. 지표는 합친 날짜별 값으로 계산한다. 여러 몫이 든 종목은 하나로 세므로 `average_holdings`는 20보다 커질 수 있다.
- 몫의 수가 1이면 나누지 않은 것과 결과가 완전히 같다.
- **잰 것.** 1,200종목 가짜 시세, 20일 예측, 20종목, 시작 현금 1억 원, 수수료 0.015%와 매도세 0.2%로 검증 구간 전체(504일)를 돌렸다. 마지막 줄만 100억 원으로, 고르는 날을 하루씩 옮겨 가며 483일을 돌린 것이다.

| | 한 몫 | 네 몫 |
| --- | --- | --- |
| 한 해 회전율(한쪽) | 4.02배 | 3.94배 |
| 한 해 비용(평균 자산 대비) | 0.94% | 0.93% |
| 평균 현금 비중 | 34.8% | 36.1% |
| 날마다 든 종목 수의 평균 | 13.2 | 20.9 |
| 고르는 날을 옮겼을 때 총수익률의 표준편차(최대 − 최소) | 2.4%p(8.8%p) | 0.8%p(2.3%p) |

  매매하는 날이 네 배여도 한 번에 4분의 1만 바꾸므로 회전율과 비용은 거의 같고, 고르는 날의 운은 3분의 1로 준다. 현금이 조금 느는 것은 몫이 작아 생기는 나머지 때문으로 보인다.
- 실제 돈으로는 몫이 작아 주식 수를 정수로 자른 영향이 커진다. 1억 원을 네 몫, 20종목으로 나누면 한 번에 사는 돈이 125만 원이라, 한 주가 그보다 비싼 종목은 사지 못하고 현금으로 남는다.

### 5.7 PortfolioModelStrategy

[PortfolioModelStrategy](../../../src/roboframework/backtest/model_strategy.py#PortfolioModelStrategy)`(*, predictions: PredictionTable, strategy: PortfolioStrategy, costs: TradeCosts, is_calibrated: bool, horizon_days: int, rebalance_days: int, offset: int = 0)`는 다 적은 예측 표와 [포트폴리오 전략](Portfolio.md#24-공개-메서드와-검사)을 묶은 [HoldingStrategy](#51-strategy)다. [ModelStrategy](#55-modelstrategy)와 같이 모델을 받지 않는다. `Portfolio.md` [8절](Portfolio.md#8-만드는-순서와-함께-고칠-곳)의 4다.

- **고르는 날**과 `trades_after`는 `ModelStrategy`와 같다(`find_choice_day`).
- 고르는 날의 예측 전체로 [PortfolioInputs](Portfolio.md#21-받는-것-portfolioinputs)를 만들어 `strategy.decide`에 넘기고 낸 결정을 그대로 돌려준다.

| 입력 | 값 |
| --- | --- |
| `observation` | 그날 예측이 있는 종목마다, 전략이 밝힌 통계량(아래). 밝힌 것이 없으면 빈 통계량이다. 시각은 `market.as_of`다. |
| `forecast` | 예측을 쓰는 전략이면 그날의 예측(확신도는 재지 않음), 아니면 `None` |
| `order_scores` | 예측을 쓰는 전략이고 표에 [순서 점수](#64-predictiontable)가 있으면 그날의 것(`observation`의 종목만). 표를 추리지 않고 넘긴다. 전략이 순서 점수를 스스로 쓴다([포트폴리오 설계 5.5](Portfolio.md#55-크기를-맞추지-않은-예측)). |
| `is_calibrated`, `costs`, `horizon_days` | 만들 때 받은 값 |
| `holdings`, `moving` | 계좌의 것 |
| `smallest_steps` | 보유와 그날 예측이 있는 종목마다 `account.smallest_step(가격)`. 가격은 보유면 마지막 평가 가격, 아니면 그날 종가다. 그날 거래가 없던 후보는 건너뛰기 기준이다. |
| `halted` | 결정하는 날(`market.last_day`)에 거래가 없던(행이 없거나 봉이 없는) 보유 종목. [Portfolio.md 13.8](Portfolio.md#138-정지한-보유-종목)의 새 후보 전략만 이것을 써서 정지한 보유를 그대로 두고, 앞 전략의 결과는 넘겨도 같다. 폐지된 보유는 [실행기](#522-상장폐지된-보유)가 먼저 현금으로 바꾸므로 들지 않는다. |

- 고르는 날의 예측이 비면(종목군이 없던 날) 모두 원화 현금이고 표시를 모두 지운다. 예측이 없는 보유는 판다([포트폴리오 설계 2.3](Portfolio.md#23-tradingpolicy에서-바뀌는-것)).
- **전략이 밝힌 통계량**(설명서의 `features`, 예: 저변동성과 예측 크기에 따른 비중의 `volatility_60d`)은 백테스트가 계산해 넣는다(`Portfolio.md` 8절의 5). 표에는 통계량이 없기 때문이다.
  - 이름마다 계산할 부품은 [strategy_feature_choices](../../../src/roboframework/backtest/model_strategy.py#strategy_feature_choices)`(names) -> tuple[PartChoice, ...]`가 [기본 지표 넷](#69-기본-종목군과-겹치는-비율)(`BASE_FEATURES`)과 [STRATEGY_FEATURES](../../../src/roboframework/backtest/model_strategy.py#STRATEGY_FEATURES)(KOSPI200에 대한 252일 베타 `beta_kospi200_252d`, 창 253일. 전략 G, [Portfolio.md 13.3](Portfolio.md#133-g-낮은-베타). 252일의 일수익률 흐름 `return_path_252d`, 창 273일. 전략 D, [Portfolio.md 13.7](Portfolio.md#137-d-최소분산))의 열 이름에서 찾는다. 전략은 열 이름만 밝히고 부품과 설정값을 밝히지 않으므로, 지금은 이 여섯만 계산할 수 있다. 없는 이름이면 만들 때 `ValueError`다.
  - 숫자 하나인 값은 `float`로 바꿔 넘기고, 여러 날의 흐름(`return_path`의 `FloatSequence`)은 바꾸지 않고 그대로 넘긴다. 숫자 하나만 쓰는 앞 전략의 값은 앞과 같다.
  - **고르는 날까지의 시세로** 계산한다. 고르는 날의 `PastMarketData`에서 기본 종목군(`BASE_UNIVERSE`)과 그 통계량을 `compute_selected_features`로 그날 하루만 계산한다. 예측과 같은 날의 정보다. 읽는 앞쪽 날 수는 `history_days`(종목군과 통계량의 창 가운데 큰 것, 베타면 253, 일수익률 흐름이면 273)다. `needs_long_history`는 기본 지표 넷 밖의 통계량(베타, 일수익률 흐름)을 쓰는지다.
  - 통계량이 지수를 밝히면(`index_names`, 베타는 `KOSPI200`) 그 창의 첫날부터 고르는 날까지의 지수 종가를 `named_index_closes`로 읽어 `indexes`로 넘긴다. 지수를 쓰지 않는 전략은 지수를 읽지 않고 넘기지도 않아 앞과 같다. 지수 종가가 없는 날은 그날 베타가 없어 후보가 빠진다.
  - 그날 통계량을 계산할 수 없는 종목(기본 종목군에 들지 않음)은 그날 후보에서 뺀다. 남는 종목이 없으면 모두 원화 현금이다. 밝힌 통계량이 없는 전략은 예전과 같다.
- 예측을 쓰는 전략인데 표와 전략의 `prediction_name`이 다르거나, 크기를 맞춘 예측만 받는 전략(`requires_calibrated`)인데 `is_calibrated`가 거짓이면 `ValueError`다. `offset`의 검사는 `ModelStrategy`와 같고, 타입이 틀리면 `TypeError`다. 전략이 낸 예외는 그대로 올린다.
- **같은 날의 값을 다시 쓴다.** 전략이 밝힌 통계량과 그날의 종가는 시세의 `origin`과 날을 열쇠로 전략 객체 안에 64개까지 남겨 둔다. 같은 `origin`의 시세는 같은 날에 늘 같은 값을 주므로([4.3](#43-pastmarketdata)) 결과는 바뀌지 않는다. 결정 시점에서 여러 배분안을 다시 돌릴 때([6.15](#615-여러-포트폴리오를-함께-굴리기)) 같은 날의 통계량을 다시 계산하지 않기 위해서다.
- 옛 정책을 감싼 [TradingPolicyStrategy](Portfolio.md#23-tradingpolicy에서-바뀌는-것)로 돌리면 `ModelStrategy`로 돌린 것과 결과가 한 자리까지 같다(합친 예측이면 `ModelStrategy`처럼 먼저 [추린](#64-predictiontable) 표를 넘길 때). `kept`와 `moving`이 비어 있고 같은 목표를 내기 때문이다.

## 6. 검증 구간

[roboframework.backtest.splits](../../../src/roboframework/backtest/splits.py)에 있다. 길이는 모두 거래일 수이고 [require_length](../../../src/roboframework/backtest/splits.py#require_length)가 검사한다.

### 6.1 홀드아웃 경계

[split_holdout](../../../src/roboframework/backtest/splits.py#split_holdout)`(trading_days: Sequence[date], *, as_of: date, gap_days: int) -> HoldoutSplit`

- 쓸 수 있는 기간은 `as_of`가 든 분기가 시작하기 전의 거래일 전부다. 그래서 경계는 분기 안에서는 바뀌지 않고 분기가 바뀌면 다시 계산된다. 이번 분기의 시세는 경계 계산에도 평가에도 쓰지 않고 잠근다.
- **센 거래일은 2020-01-02부터다**([HOLDOUT_COUNT_FROM](../../../src/roboframework/backtest/splits.py#HOLDOUT_COUNT_FROM), M10-T3). 2016년부터의 시세를 받아도 그 앞의 날은 20%를 셀 때 넣지 않고 열린 구간의 앞에만 붙는다. 그래서 같은 분기에는 시세의 첫날과 관계없이 홀드아웃과 간격, 열린 구간의 끝이 같다(`run`, `screen`, `policy-test`, 홀드아웃 평가 모두). 2020-01-02부터의 시세만 받으면 앞과 똑같다. 그날부터의 거래일이 하나도 없으면(가짜 자료) 받은 거래일을 모두 센다.
- 그 쓸 수 있는 거래일이 n개면 마지막 `ceil(n ÷ 5)`일(20%)이 홀드아웃이다. 그 앞 `gap_days`일이 간격이고, 나머지 앞부분이 열린 구간이다. 간격은 [연구 설정](#65-researchsettings)의 고정값이고, 통계량 창 길이 + 정답에 필요한 날 수가 이보다 긴 실험은 [run_walk_forward](#63-run_walk_forward)가 거부한다. 간격은 앞 80%에서 뗀다.
- 간격도 진화에 보여 주지 않는다. 열린 구간의 마지막 날 뒤는 모두 잠긴다.
- [HoldoutSplit](../../../src/roboframework/backtest/splits.py#HoldoutSplit): `open_start`, `open_end`, `holdout_start`, `holdout_end`(모두 양 끝 포함 `date`), `gap_days`. 날짜가 차례대로가 아니면 `ValueError`다.
- [quarter_of](../../../src/roboframework/backtest/splits.py#quarter_of)`(day) -> str`은 경계가 바뀌지 않는 분기의 이름이다(예: `2026Q4`). 시도 장부와 실험의 시도 기록이 쓴다.
- 거래일이 늘어나지 않거나, 간격이 1보다 작거나, 열린 구간이 하루도 남지 않으면 `ValueError`다.

### 6.2 워크포워드

[walk_forward](../../../src/roboframework/backtest/splits.py#walk_forward)`(trading_days, *, training_days: int, validation_days: int, gap_days: int) -> tuple[WalkForwardFold, ...]`는 열린 구간의 거래일(`open_data.trading_days()`)을 학습과 검증으로 거듭 나눈다.

- [WalkForwardFold](../../../src/roboframework/backtest/splits.py#WalkForwardFold): `training_start`, `training_end`, `validation_start`, `validation_end`(양 끝 포함).
- 구간 하나는 학습 `training_days`일, 간격 `gap_days`일, 검증 `validation_days`일이 이어진다. 다음 구간은 `validation_days`일 뒤로 옮겨, 검증 구간이 겹치지 않고 빈틈없이 이어진다. 이른 구간부터 돌려준다.
- 마지막 검증이 마지막 거래일에 끝나게 맞추고, 남는 날은 맨 앞에서 버린다. 최근 시세를 검증에 쓰기 위해서다.
- 길이가 1보다 작거나 거래일이 구간 하나보다 짧으면 `ValueError`다.
- **이 간격은 홀드아웃 앞의 간격과 다르다.** 여기서는 정답에 필요한 날 수 A만 띄운다(E402, E439). 학습의 정답은 `training_end`까지의 시세로 끝나므로, 검증 첫날의 정답이나 가격과 겹치지 않는다. 검증 날의 통계량이 학습 기간의 시세를 보는 것은 그날 이미 알던 값이라 새는 것이 아니다. 들고 있는 날 수 H보다 짧으면 안 되는 까닭은 검증 첫날에 물려받을 종목을 고른 날이 그만큼 앞에 있기 때문이다([5.6](#56-몫으로-나눈-매매)). 그날들이 학습 구간과 겹치면 그때는 없던 모델로 고른 것이 된다. A는 늘 H 이상이다. 홀드아웃 앞의 210일은 그대로다([6.1](#61-홀드아웃-경계)).
- **A와 H.** A(`experiment.answer_days`)는 정답을 알기까지 그날 뒤로 필요한 거래일 수이고, H(`experiment.horizon_days`)는 들고 있는 거래일 수다. 종가에서 재는 예측 대상은 둘이 같고, 다음 날 시가에서 재는 `forward_open_return`은 A가 H + 1이다. 학습과 검증의 간격, 정답이 있는 마지막 날, 통계량 창과 더해 홀드아웃 간격에 들어가는지 볼 때는 A를, 몫과 다시 고르는 주기, 무위험 수익률, 오차를 묶는 길이에는 H를 쓴다.

### 6.3 run_walk_forward

[run_walk_forward](../../../src/roboframework/backtest/validation.py#run_walk_forward)`(*, data: DailyMarketData, as_of: date, experiment: Experiment, settings: ResearchSettings, tool_columns=None) -> WalkForwardResult`는 실험 하나를 열린 구간에서 학습하고 채점한다. [roboframework.backtest.validation](../../../src/roboframework/backtest/validation.py)에 있다. `as_of`는 홀드아웃 경계를 정하는 날이다. 실험은 [투자 모델 설계](Models.md#112-실험-파일)의 타입이다.

**검사**(시세를 읽고 학습하기 전. 어기면 `ValueError`):

- 통계량 창 W(`experiment.window`) + 정답에 필요한 날 수 A(`experiment.answer_days`)가 `settings.gap_days`보다 길지 않다([require_fitting_gap](../../../src/roboframework/backtest/validation.py#require_fitting_gap)).
- `validation_days`가 A보다 크다(실험을 만들 때 본다). 아니면 마지막 구간에 정답이 있는 날이 없다.
- 구간 수 × `validation_days`가 `settings.comparison_days` 이상이다. 아니면 비교 기간을 다 덮지 못한다.

**순서**([투자 모델 설계의 미래 자료를 막는 방법](Models.md#115-미래-자료를-막는-방법)):

1. 홀드아웃 경계를 정하고 시세를 `open_end`까지만 보이게 감싼다. 간격과 홀드아웃의 시세는 요청하지 않는다. 경계를 정하려고 거래일 목록만 전체를 본다. 열린 구간을 `walk_forward`로 나눈다. 학습과 검증의 간격은 [A](#62-워크포워드)다.
2. 이른 구간부터, 구간 하나의 **학습과 예측을 마친 뒤** 다음 구간을 학습한다.
   - 학습 함수에는 `training_end`에서 끝나는 시세만 넣는다. `training_start` 앞은 W − 1거래일까지다. 같은 거래일의 금리도 넘긴다. 실험이 지수 종가를 쓰면(`experiment.indexes`가 비지 않음) 같은 거래일의 그 지수 종가를 `index_closes`로 읽어 `indexes`로 넘긴다. 쓰지 않으면 `indexes`를 넘기지 않아 예전과 똑같다. [예측의 크기를 맞추는](Models.md#14-예측의-크기-맞추기) 실험만 쓴다.
   - 모델을 임시 폴더에 저장하고 객체를 버린 뒤 새로 읽는다.
   - 새로 읽은 모델에 검증 구간의 날을 이른 날부터 하루에 한 번씩만 넘긴다. 통계량은 `validation_end`까지의 시세로 계산한다. 예측은 [PredictionTable](#64-predictiontable) 하나에 이어 적는다.
   - 첫 구간은 검증 첫날에 물려받을 목표 비중이 있어야 하므로, 그 앞에 [몫마다](#56-몫으로-나눈-매매) 마지막으로 고르는 날(네 몫이면 나흘)을 먼저 예측한다. 간격 A일 안의 날이라 학습 구간과 겹치지 않는다.
3. 모든 예측이 끝난 뒤 표만 읽어 백테스트한다. 돈을 `settings.tranche_count`와 H로 [정한 수의 몫으로 나눠 차례로 다시 고르고](#56-몫으로-나눈-매매), 정책은 `TopEqualWeightPolicy(count=settings.holding_count, horizon_days=H)`다([make_strategies](../../../src/roboframework/backtest/validation.py#make_strategies)). 비교 기간(열린 구간의 마지막 `comparison_days`거래일)과 검증 구간 전체를 각각 새 현금으로 한 번씩, 구간을 이어서 실행한다.
4. 정답을 실험의 예측 대상이 재는 방법대로(`compute_experiment_future_returns`) 계산해 예측과 견준다([6.6](#66-예측의-채점)). 정답이 `open_end`까지 나온 날만 쓴다. 정답이 다음 구간의 날에 걸쳐도 모든 예측이 끝난 뒤라 쓸 수 있다.
5. 맨 끝에 구간의 모델을 새로 읽어 학습 구간의 순위 상관과 오차를 잰다.

예측 대상이 매매할 수 없는 것이면(`experiment.is_tradable`이 거짓) 3을 건너뛰고 순위 상관만 잰다.

**결과**

- [WalkForwardResult](../../../src/roboframework/backtest/validation.py#WalkForwardResult): `experiment`, `settings`, `split`, `folds`(이른 구간부터), `predictions`(예측 표), `returns`(검증 구간에서 정답이 나온 날의, 종목군마다의 실제 수익률), `comparison`과 `whole`(`PeriodResult | None`. 비교 기간과 검증 구간 전체. 매매할 수 없으면 `None`).
- [PeriodResult](../../../src/roboframework/backtest/validation.py#PeriodResult): `backtest`(`BacktestResult`. 첫 체결 씨앗의 것), `adjusted_sharpe`([6.7](#67-시장-영향을-뺀-성과). 체결 씨앗이 여럿이면 씨앗마다의 값의 평균), `costs`(비용을 뺀 수익과 빼기 전 수익, 한 해 비용. [3.7](#37-비용의-크기)), `references`([견줄 기준](#68-견줄-기준)), `choice_count`(그 기간의 매매에 쓴 고르는 날의 수. 예측 기간이 길면 몇 번뿐이라 결과를 덜 믿어야 한다. 네 몫이면 한 몫일 때의 약 네 배가 되지만, 몫끼리 들고 있는 기간이 서로 겹치므로 믿을 만한 정도가 네 배가 되는 것은 아니다), `fills`(아래 `FillSpread`. 체결 씨앗이 하나(`open`)면 `None`).
- **체결 씨앗 여럿**(E799). 3의 백테스트를 연구 설정의 `fills()`마다 한 번씩 돌린다. `fills`는 `adjusted_sharpe`와 `total_return`(비용을 뺀 수익)의 [FillSpread](#521-체결-모델)다. **순위와 우연의 기준, 깎기에 쓰는 값은 `adjusted_sharpe`, 곧 씨앗마다의 시장 영향을 뺀 Sharpe의 평균이다.** 나머지 값(`backtest`, `costs`, 막힌 횟수, 구간마다의 수익)과 견줄 기준은 첫 씨앗(0)의 실행 하나로 잰다.
- [FoldResult](../../../src/roboframework/backtest/validation.py#FoldResult): `fold`, `model_version`, `training_day_count`(정답과 종목군이 있어 실제로 학습한 날 수), `training`과 `validation`([PredictionScore](#66-예측의-채점)), `total_return`과 `index_return`(검증 구간 전체의 백테스트에서 이 구간만 잘라 낸 총수익률과 KOSPI 수익률. 매매할 수 없으면 `None`), `training_device`와 `inference_device`(이 구간의 모델을 학습한 장치와 예측한 장치. [DeviceUse](Models.md#128-장치-선택)), `calibration`과 `calibration_slope`(예측의 크기를 맞춘 값과, 그 크기가 검증 구간에서 맞았는지 잰 [기울기](Models.md#142-종목의-몫). 맞추지 않는 실험이면 둘 다 `None`. 두 배율이 모두 0인 구간은 기울기만 `None`이다. 이때 종목끼리의 차이는 순서를 지키려고 뺀 10⁻⁹ 크기뿐이라 기울기에 뜻이 없다), `base_universe_share`와 `is_universe_changed`([6.9](#69-기본-종목군과-겹치는-비율)), `kelly`([켈리 참고 범위](#610-켈리-참고-범위). 예측의 크기를 맞추지 않는 실험이면 `None`).
- 구간의 모델 버전은 이른 구간부터 `0.0.1`, `0.0.2`, …다. 검증에만 쓰는 모델이라 임시 폴더와 함께 지운다.

1,654거래일 × 2,800종목의 가짜 시세(메모리에서 만듦)로 학습 504일, 검증 126일(구간 셋)을 돌린 시간은 약 148초, 최대 메모리는 약 1.0GB다(10코어 Mac). 저장소에서 읽는 시간([4.4](#44-storeddailymarketdata))은 따로 든다. 뒤에 같은 크기로 다시 잰 값에서, 시가·고가·저가를 함께 넘기는 것만으로는 시간이 잴 수 있을 만큼 늘지 않고(약 110초) 메모리가 약 0.6GB 는다(1.1GB에서 1.6GB). [통계량 설계 9.2절](Features.md#92-문법과-연산자)의 식 열 개까지 더하면 약 119초와 1.2GB가 약 217초와 2.3GB가 된다.

**실제로 쓸 모델.** [train_final_model](../../../src/roboframework/backtest/validation.py#train_final_model)`(*, data, as_of, experiment, settings, folder, version) -> None`은 열린 구간의 마지막 `training_days`거래일로 학습해 `folder`에 저장한다. 홀드아웃 평가([7.2](#72-잠금-평가))에는 이 폴더를 넘긴다. 검사는 위와 같다.

**그날의 목표 비중.** [make_live_targets](../../../src/roboframework/backtest/validation.py#make_live_targets)`(*, data: DailyMarketData, close_day: date, experiment: Experiment, settings: ResearchSettings, history: TrainingHistory | None = None) -> LiveTargets`는 모의 매매가 다음 거래일 장 시작에 맞출 목표 비중을 낸다(M3-T5, [그날의 목표 비중](Experiments.md#56-그날의-목표-비중)). `close_day`는 결정하는 날, 곧 그 종가까지의 시세를 보는 마지막 거래일이다. 백테스트가 고르는 날 종가로 정하고 다음 거래일 시가에 체결하는 것과 같은 자리다.

- 시세를 `close_day`까지만 보이게 감싼다(`PastMarketData`). 그 뒤의 시세는 요청하지 않는다. `close_day`가 시세의 거래일이 아니면 `ValueError`다.
- **학습.** `close_day`에서 끝나는 마지막 `training_days`거래일로 구간의 학습과 똑같이 학습한다. 정답이 `close_day`까지 나온 날만 학습에 들므로 마지막 A일은 저절로 빠진다. 홀드아웃과 간격, 이번 분기의 시세도 학습에 든다. 평가가 아니라 매매에 쓸 모델이라 가장 최근 자료로 학습한다. 이 모델로 낸 값은 채점하지 않고 시도와 순위, 홀드아웃 장부에 넣지 않는다. 그래서 홀드아웃을 여는 것이 아니다. 모델은 임시 폴더에 저장하고 새로 읽어 쓴 뒤 지운다(버전 `1.0.0`).
- **모든 날로 다시 배우기.** `history`([TrainingHistory](../../../src/roboframework/backtest/validation.py#TrainingHistory): `data` 학습에만 쓰는 긴 시세, `first_day` 배우기 시작하는 날)를 주면 마지막 `training_days`일 대신 `first_day`부터 `close_day`까지 모두 배운다([Experiments.md 5.6.2](Experiments.md#562-모든-날로-다시-배운-모델)). 학습의 첫날은 `first_day`부터 통계량의 창 W가 찬 날이고, 실험의 다른 값과 씨앗은 그대로다. 예측, 고르는 날, 정책은 `data`로만 한다. 고르는 날은 시세의 첫 거래일부터 센 번호라, 긴 시세로 정하면 실험의 백테스트와 날이 어긋나기 때문이다. `first_day`나 `close_day`가 긴 시세의 거래일이 아니거나, 배울 날이 `training_days`보다 적으면 `ValueError`다. 주지 않으면 앞과 같다.
- **고르는 날.** [몫](#56-몫으로-나눈-매매)마다 `close_day`(그날 포함) 앞의 마지막 고르는 날이다(`make_schedule(H, settings).choice_days`). 시세의 첫 거래일부터 센 번호라 실험의 백테스트와 같은 날이다. 그 날들을 이른 날부터 [predict_days](#64-predictiontable)로 예측한다. 날마다 그날까지의 시세만 본다.
- **목표 비중.** 몫마다 [make_strategies](#63-run_walk_forward)의 전략에 `close_day`까지의 시세를 넘겨 몫의 목표 비중을 얻는다(실험의 백테스트와 같은 정책과 추리기). 계좌의 목표는 몫의 목표를 같은 무게(1 ÷ 몫의 수)로 더한 것이다. 비중은 10⁻¹²보다 작은 자리를 버리고, 원화 현금은 1에서 비중의 합을 뺀 값이다. 그래서 합이 1을 넘지 않는다.
- [LiveTargets](../../../src/roboframework/backtest/validation.py#LiveTargets): `close_day`, `experiment`, `predictions`(고르는 날들의 [예측 표](#64-predictiontable)), `tranches`(이른 고르는 날부터 [TrancheTarget](../../../src/roboframework/backtest/validation.py#TrancheTarget): `choice_day`, `target`(`TargetWeights`), `chooses_today`(고르는 날이 `close_day`이면 참)), `target`(계좌의 `TargetWeights`. 시각은 `close_day`의 `as_of`).
- **백테스트와 다른 점.** 백테스트에서는 몫마다 고른 날에 있던 모델로 골랐고 몫끼리의 비중이 흘러간다. 여기서는 오늘의 모델로 모든 몫의 고르는 날을 다시 예측하고 몫을 같은 무게로 더한다. 몫마다의 목표와 오늘 고르는 몫을 함께 내므로, 백테스트처럼 오늘 고르는 몫만 바꿀지는 주문하는 쪽이 정한다.
- 매매할 수 없는 예측 대상이거나 `close_day`까지의 거래일이 `training_days + window − 1`보다 적으면 `ValueError`, 타입이 틀리면 `TypeError`다.

**홀드아웃 뒤의 워크포워드 예측.** [predict_forward](../../../src/roboframework/backtest/validation.py#predict_forward)`(*, data: DailyMarketData, experiment: Experiment, first: date, last: date, retrain_days: int = 20, models_dir: Path | None = None, history: TrainingHistory | None = None) -> ForwardPredictions`는 `first`부터 `last`까지의 거래일마다, 그날보다 정답까지의 날 A 이상 앞에서 끝난 학습으로 예측한다. 그날의 목표를 3층 운용 정책으로 정할 때 포트폴리오들을 굴릴 배우지 않은 예측이다([Experiments.md 5.6.1](Experiments.md#561-3층-운용-정책으로-정하기)).

- 시세를 `last`까지만 보이게 감싼다. `first`의 거래일 번호를 `s`라 하면, 구간 `k`(0부터)는 번호 `s + k × retrain_days`부터 `retrain_days`거래일이고, 그 구간의 모델은 번호 `s + k × retrain_days − A`의 날에서 끝나는 마지막 `training_days`거래일로 구간의 학습과 똑같이 학습한다(버전 `1.0.0`). 그래서 예측한 날의 번호 ≥ 학습 마지막 날의 번호 + A이고, [명세 역사](#615-여러-포트폴리오를-함께-굴리기)의 배우지 않은 줄의 조건을 늘 지킨다. 구간의 경계는 `first`로 정하므로 `last`가 늘어나도 앞 구간의 모델과 예측이 바뀌지 않는다.
- `history`를 주면 구간마다 위의 [make_live_targets](#63-run_walk_forward)처럼 `first_day`부터 그 구간의 학습 마지막 날까지 모두 배운다. 학습이 끝나는 날과 예측하는 날은 같다. 폴더의 이름에 학습 첫날이 들므로 `models_dir`에서 시험한 길이의 모델과 섞이지 않는다.
- 구간마다 학습을 마치고 그 구간의 날을 [predict_days](#64-predictiontable)로 예측한 뒤 다음 구간으로 간다.
- `models_dir`를 주면 구간의 모델을 `<models_dir>/<실험 파일의 SHA-256 앞 16자>-<학습 첫날>-<학습 마지막 날>/`에 두고, 있으면 다시 학습하지 않고 읽는다. 임시 폴더에 저장한 뒤 이름을 바꿔 넣으므로 반쯤 쓴 모델을 읽지 않는다. 주지 않으면 임시 폴더에 두고 지운다.
- [ForwardPredictions](../../../src/roboframework/backtest/validation.py#ForwardPredictions): `predictions`(날마다의 [예측 표](#64-predictiontable)), `model_days`(날마다 그 예측을 낸 모델의 학습 마지막 날).
- 이 예측은 채점하지 않고 시도와 순위, 홀드아웃 장부에 넣지 않는다. `first`가 홀드아웃 뒤인지는 부르는 쪽이 본다.
- `first`부터 `last`까지 거래일이 없거나, `retrain_days`가 양의 정수가 아니거나, 첫 구간의 학습에 `training_days + window − 1`거래일이 모자라면 `ValueError`다.

**예측 표만으로 실행하기.** [run_predictions](../../../src/roboframework/backtest/validation.py#run_predictions)`(*, data, as_of, predictions: PredictionTable, horizon_days, start, settings) -> `[PredictionRun](../../../src/roboframework/backtest/validation.py#PredictionRun)은 학습 없이, 이미 적은 예측 표를 위의 3과 똑같이 실행한다. 여러 예측을 [합친 표](#611-예측-합치기)를 평가할 때 쓴다.

- `start`는 검증 구간의 첫날이다. 그 앞에 물려받을 고르는 날의 예측도 표에 있어야 한다. 없으면 `ValueError`다.
- 경계는 똑같이 `as_of`로 정하고 시세를 `open_end`까지만 보이게 감싼다. 표의 마지막 날이 `open_end`와 다르면 `ValueError`다. 홀드아웃이나 간격의 예측이 든 표는 실행하지 않는다.
- `start`부터 `open_end`까지가 `settings.comparison_days`보다 짧아도 `ValueError`다.
- 결과는 `split`, `comparison`, `whole`이다.
- 경계와 위의 두 검사는 [open_prediction_period](../../../src/roboframework/backtest/validation.py#open_prediction_period)`(data, as_of, predictions, start, settings) -> (HoldoutSplit, PastMarketData)`가 한다. [전략 견주기](#612-전략-견주기)도 쓴다.

### 6.4 PredictionTable

[PredictionTable](../../../src/roboframework/backtest/predictions.py#PredictionTable)`(*, prediction_name: str, days: Mapping[date, Mapping[Instrument, float]], order=None)`은 날짜와 종목마다의 예측이다. [roboframework.backtest.predictions](../../../src/roboframework/backtest/predictions.py)에 있고 바꿀 수 없다.

- 날짜는 이른 날부터이고 값은 유한한 실수다. 종목군이 없던 날은 빈 매핑으로 적는다. 어기면 `ValueError`, 타입이 틀리면 `TypeError`다.
- `order: Mapping[date, Mapping[Instrument, float]] | None`은 고르는 순서가 예측값의 순서와 다른 표(지금은 [합친 예측](#611-예측-합치기)뿐)에만 있는 순서 점수다. 클수록 먼저 고른다. 날과 종목이 예측과 다르면 `ValueError`다. 기본값 `None`이면 예측값의 순서로 고른다.
- `on(day)`은 그날의 예측, `order_on(day)`은 순서를 정하는 값(순서 점수, 없으면 예측)이다. 표에 없는 날이면 `ValueError`다.
- `shortlist(count)`는 순서 점수가 있는 표에서 정책에 넘길 종목만 남긴 표다. 날마다 예측이 0보다 큰 종목 가운데 순서 점수가 높은 `count`개이고, 점수가 같으면 예측이 큰 것, 그다음 종목 코드 순서다. 예측값은 바꾸지 않는다. 순서 점수가 없으면 표를 그대로 준다.
- `fingerprint`는 이름과 모든 예측(있으면 순서 점수도)의 SHA-256이다. 종목의 순서에는 달려 있지 않다. 예측이 같은 두 실험을 알아보는 데 쓴다.
- [predict_days](../../../src/roboframework/backtest/predictions.py#predict_days)`(model, data, days, *, tool_columns=None) -> dict[date, PredictedDay]`는 실험 모델로 정한 날을 이른 날부터 한 번씩 예측한다. 실험이 지수 종가를 쓰면 마지막 날까지의 그 종가를 통계량 계산에 함께 넘긴다(학습과 같다). [PredictedDay](../../../src/roboframework/backtest/predictions.py#PredictedDay)는 그날의 `predictions`와, 모델이 예측에서 뺀 무위험 수익률 `risk_free`(빼지 않았으면 `None`)다. 종목군의 일부만 예측하면 `ValueError`다. 워크포워드와 홀드아웃 평가가 함께 쓴다. 시세는 마지막 날까지만 본다.

### 6.5 ResearchSettings

[ResearchSettings](../../../src/roboframework/backtest/research.py#ResearchSettings)는 모든 실험에 똑같이 쓰는 설정이다. 사람이 정하고 에이전트는 읽기만 한다([투자 모델 설계](Models.md#118-에이전트가-바꿀-수-없는-것)). [roboframework.backtest.research](../../../src/roboframework/backtest/research.py)에 있다.

| 필드 | 기본값 | 뜻 |
| --- | --- | --- |
| `cost_model: RateCostModel \| KisCostModel` | 없음 | 수수료와 세금. 파일로 남길 수 있는 [RateCostModel](Allocation.md#34-ratecostmodel)(비율, `"rate"`)이나 시장 표가 비고 뱅키스 수수료인 [KisCostModel](Allocation.md#35-kiscostmodel)(`"kis"`, E830)만 받는다. 아래 비용 모델의 종류를 본다. |
| `initial_cash: Decimal` | 없음 | 시작 현금 |
| `gap_days: int` | 210 | 홀드아웃 앞의 간격(E308). 학습과 검증의 간격은 이것이 아니라 정답에 필요한 날 수다([6.2](#62-워크포워드)). 통계량 창 + 정답에 필요한 날 수의 상한이다. |
| `comparison_days: int` | 252 | 실험을 줄 세우는 비교 기간(E309) |
| `holding_count: int` | 20 | 정책이 사는 종목 수(몫마다) |
| `tranche_count: int` | 4 | [돈을 적어도 몇 몫으로 나눌지](#56-몫으로-나눈-매매)(E401). 실제 수는 예측 기간에 맞춘다. 1이면 나누지 않는다. |
| `calibrated_architectures: tuple[str, ...]` | 없음 | [예측의 크기 맞추기](Models.md#14-예측의-크기-맞추기)를 켤 모델 구조의 이름(E438). 빈 목록이면 어느 구조에도 켜지 않는다. 이름 순으로 맞추고, 없는 구조나 겹친 이름은 `ValueError`다. |
| `holdout_limit: int` | 3 | 분기마다 홀드아웃 평가 횟수의 상한. 사용자가 정한 값이라 줄일 수만 있고 3보다 크면 `ValueError`다(E310). |
| `skip_threshold: Decimal`, `annualization: int` | 0.005, 252 | [run_backtest](#52-run_backtest)와 같다. |
| `fill_model: str` | `"open"` | [체결 모델](#521-체결-모델)의 `kind`(E799) |
| `fill_seeds: int` | 5 | 평가를 돌릴 체결 씨앗의 수. `open`이면 보지 않는다. |

- `fills() -> tuple[FillModel, ...]`: 평가에 쓸 체결 모델들. `open`이면 `(OPEN_FILL,)` 하나, 아니면 씨앗 0부터 `fill_seeds − 1`까지의 `FillModel(kind=fill_model, seed=i)`다. 모든 실험이 같은 씨앗들을 쓰므로(같은 난수로 견줌) 두 실험의 차이에 체결의 운이 덜 섞인다. 백테스트를 부르는 곳은 모두 이것을 쓴다([6.3](#63-run_walk_forward), [6.8](#68-견줄-기준), [6.12](#612-전략-견주기), [7.2](#72-잠금-평가), [운용 시도](Experiments.md#55-운용-시도)). 시장 영향을 뺀 성과의 바구니([6.7](#67-시장-영향을-뺀-성과))는 지수를 대신하는 것이라 늘 시가다.

- `trade_costs`는 [포트폴리오 전략](Portfolio.md#21-받는-것-portfolioinputs)에 넘길 [TradeCosts](Portfolio.md#21-받는-것-portfolioinputs)다. `buy`는 매수 수수료율, `sell`은 매도 수수료율과 세율의 합이다(`float`). `"kis"`면 [KisCostModel.trade_rates](Allocation.md#35-kiscostmodel)의 값(주식 수수료와, 주식 수수료 + 가장 늦은 시행 기간의 코스피·코스닥 매도 세금 합계)이다. 전략이 비용을 어림하는 데만 쓰고 실제 비용은 날마다의 모델이 잰다.
- **비용 모델의 종류**(E830). `cost_model_kind`는 `"rate"`나 `"kis"`다.
  - `"rate"`: JSON에 `buy_fee_rate`, `sell_fee_rate`, `sell_tax_rate`를 적고 `cost_model` 키는 적지 않는다. `format_version`은 3 그대로다. 그래서 종류가 생기기 전의 파일과 글과 `id`가 같고 결과도 같다(백테스트는 날마다 `on(day)`를 부르지만 `RateCostModel`은 자기 자신을 돌려준다).
  - `"kis"`: JSON에 `"cost_model": "kis"`를 적고 세 비율은 적지 않으며 `format_version`은 4다. 비용의 계산이 달라졌으므로 판을 올려, 비율 설정의 결과와 견주지 않는다. 읽으면 `KisCostModel.bankis()`(체결일과 시장 표가 없는 모델)다.
  - 읽을 때 판 3이면 비율 키를, 판 4이면 `"cost_model": "kis"`를 요구한다. 판 4에 비율을 적거나 판 3에 `cost_model`을 적은 글은 `ValueError`다(같은 설정의 글이 둘이 되지 않게).
  - 실험의 시세에는 시장(코스피·코스닥) 정보가 없다. 저장한 일봉은 코스피·코스닥 종목만 담고(공공데이터포털 수집이 코넥스를 빼므로) 두 시장의 매도 세금 합계가 해마다 같아, 시장 표 없이 주식은 그 합계로 잰다([3.5](Allocation.md#35-kiscostmodel)). ETF는 종목의 `asset_class`(저장한 일봉의 `asset_class` 열, `AssetClass.ETF`)로 가린다. 매도 세금이 없고 ETF 수수료율을 쓴다.
  - 연구 설정을 받는 실험([6.3](#63-run_walk_forward)), 견줄 기준([6.8](#68-견줄-기준)), 전략 견주기([6.12](#612-전략-견주기)), 운용 시도([6.15](#615-여러-포트폴리오를-함께-굴리기)와 GRPO 학습·검증·시험), 홀드아웃([7.2](#72-잠금-평가))은 모두 `cost_model`을 그대로 넘기므로 같은 비용 모델을 쓴다.
- `id`는 값 전체의 SHA-256이다. `0.0050`과 `0.005`는 같은 값으로 본다. 이 값이 다른 결과는 서로 견주지 않는다. 그래서 **체결 모델이나 씨앗 수를 바꾸면 다른 연구 설정**이고, 시도도 새로 센다.
- `fill_model`이 `open`이면 JSON에 `fill_model`과 `fill_seeds`를 적지 않는다. 그래서 체결 모델이 생기기 전의 파일과 글과 `id`가 같고 앞의 결과를 그대로 쓴다(계산이 같으므로 판을 올리지 않았다). `open`이 아니면 둘 다 적고 `id`에 든다. 읽을 때 두 키는 없어도 되고(없으면 `open`과 5), `open`인데 `fill_seeds`를 적은 파일은 `ValueError`다(같은 설정의 글이 둘이 되지 않게).
- `to_json() -> str`과 `from_json(text)`로 JSON 글로 바꾸고 되돌린다. 모르는 키, 빠진 키, 틀린 값이면 `ValueError`다. 기준 바구니나 성과의 계산을 바꾸면 글에 든 `format_version`을 올린다. 그러면 `id`도 달라진다. 지금은 3이다. 몫으로 나눈 매매와 짧아진 학습·검증 간격이 2에서, 크기를 맞출 구조의 목록, 예측 기간에 맞춘 몫의 수, [상한가·하한가로 잠긴 날의 체결](#52-run_backtest)이 3에서 들어왔다. 앞의 판의 파일은 읽지 않고, 그 결과와는 견주지 않는다.
- `require_calibration_choice(experiment) -> None`: 목록에 있는 구조인데 크기를 맞추지 않거나, 목록에 없는 구조인데 맞추는 실험이면 `ValueError`다. 켜고 끄며 시도를 두 배로 늘리는 길을 막는다. 매매할 수 없는 예측 대상은 보지 않는다. 켤 수 없는 실험이고 순위에도 들지 않기 때문이다. 종목군 전체의 통계량을 쓰는 실험은 켤 수 없지만 순위에 들므로, 목록에 있는 구조면 거부된다.
- 이 검사는 시도로 적기 전에 [실험 실행기](Experiments.md#5-실행기)와 [홀드아웃 평가](#72-잠금-평가)가 부른다. `run_walk_forward`는 보지 않는다. 켠 것과 끈 것을 견주는 일도 이 함수로 하기 때문이다.

### 6.6 예측의 채점

[roboframework.backtest.scoring](../../../src/roboframework/backtest/scoring.py)에 있다. [score_predictions](../../../src/roboframework/backtest/scoring.py#score_predictions)`(predictions, returns, *, risk_free, average_return, picks) -> `[PredictionScore](../../../src/roboframework/backtest/scoring.py#PredictionScore)는 예측을 적은 뒤에 계산한 정답과 견준다.

- `correlation`: 날짜별 순위 상관([투자 모델 설계](Models.md#104-순위-상관))
- `universe`: 종목군 평균의 채점 [UniverseScore](../../../src/roboframework/backtest/scoring.py#UniverseScore)` | None`. 매매할 수 없는 예측 대상이면 예측이 수익률이 아니라서 `None`이다.
  - `day_count`, `model_error`와 `average_error`(종목군 평균 수익률의 예측과, 학습 기간의 평균만 쓴 예측의 평균 제곱 오차), `ratio`(앞의 것 ÷ 뒤의 것. 1보다 작으면 과거 평균보다 낫다. 뒤의 것이 0이면 `None`), `bias`(예측 평균 − 실제 평균).
  - 예측은 무위험 수익률을 뺀 값이므로 그날의 무위험 수익률을 다시 더해 견준다.
- `selection`: 정책이 실제로 고른 종목의 채점 [SelectionScore](../../../src/roboframework/backtest/scoring.py#SelectionScore)` | None`(E319). 예측이 높은 것만 고르면 예측이 부풀려진 종목이 뽑히기 쉬워, 종목군 전체의 치우침보다 크게 어긋날 수 있다. `picks`는 고르는 날(몫들이 고르는 모든 날)마다 정책이 비중을 준 종목이다. 고른 날과 종목을 가리지 않고 모두 모아 평균을 낸다. 학습 구간도 같은 주기로 골라 잰다.
  - `pair_count`(날과 종목의 쌍의 수), `predicted_return`(예상 수익률의 평균. 무위험 수익률을 다시 더한 값), `actual_return`(실제 수익률의 평균), `gap`(앞의 것 − 뒤의 것. 0보다 크면 부풀려졌다).
  - 고른 종목이 없거나 매매할 수 없는 예측 대상이면 `None`이다.
- 종목군이 빈 날은 뺀다.

### 6.7 시장 영향을 뺀 성과

[roboframework.backtest.comparison](../../../src/roboframework/backtest/comparison.py)에 있다. 정의와 이유는 [투자 모델 설계](Models.md#117-시도-기록과-결과)에 있다.

- **기준 바구니** [run_benchmark](../../../src/roboframework/backtest/comparison.py#run_benchmark)`(data, start, end) -> Mapping[date, float]`: 날짜별 수익률이다. 시세의 0번 거래일부터 20거래일마다, 그날 거래가 있던 주식 가운데 최근 60거래일 평균 거래대금이 큰 200개를 같은 비중으로 고른다([choose_largest](../../../src/roboframework/backtest/comparison.py#choose_largest), [EqualWeightStrategy](../../../src/roboframework/backtest/comparison.py#EqualWeightStrategy)). 거래가 없던 날은 0원으로 세고, 거래대금이 같으면 종목 코드 순서다. 실험의 통계량 조건은 보지 않는다. 실험에 따라 바구니가 달라지지 않게 하기 위해서다.
- 바구니도 [run_backtest](#52-run_backtest)로 실행한다. 체결 시각, 분할, 거래정지, 상한가·하한가로 잠긴 날의 처리가 실험과 같아야 차이가 성과로 잡히지 않는다. 비용은 0이고, 주식 수를 정수로 자르는 영향이 없도록 시작 현금을 10조 원으로 둔다.
- [adjusted_sharpe](../../../src/roboframework/backtest/comparison.py#adjusted_sharpe)`(returns, benchmark, *, annualization=252) -> float`: `전략 = α + β × 바구니 + 나머지`의 최소제곱 회귀에서 `α ÷ (나머지의 표준편차) × √annualization`이다. 나머지의 표준편차는 자유도 `n − 2`로 낸다. 나머지의 표준편차가 10⁻¹² 이하면(내내 현금) 0이다. 바구니가 움직이지 않았으면 β는 0이다. 두 날짜가 다르거나 3일보다 짧으면 `ValueError`다.
- [chance_threshold](../../../src/roboframework/backtest/comparison.py#chance_threshold)`(trial_count, scores) -> float`: `max(1, s) × Φ⁻¹(0.95^(1/trial_count))`. `s`는 `scores`의 표본 표준편차이고 둘보다 적으면 0이다.

- **배당은 넣지 않는다**(사용자의 결정, 2026-12-26). 백테스트의 수익률, 정답, 지수 견줌은 모두 가격만으로 재고, 견줄 지수는 배당을 뺀 코스피(가격 지수)다.

### 6.8 견줄 기준

실험이 이미 알려진 손쉬운 방법과 다른 일을 하는지 보려고, 셋의 성과를 같은 기간에 나란히 잰다(E319). [run_references](../../../src/roboframework/backtest/references.py#run_references)`(data, settings, backtest, *, schedule, benchmark) -> `[References](../../../src/roboframework/backtest/references.py#References)가 낸다. [roboframework.backtest.references](../../../src/roboframework/backtest/references.py)에 있다. 순위에는 쓰지 않는다. 순위의 [기준 바구니](#67-시장-영향을-뺀-성과)는 실험과 관계없이 고정이지만, 견줄 기준은 실험과 똑같이 [몫으로 나눠](#56-몫으로-나눈-매매) 같은 날에 고르고 같은 비용을 낸다. KOSPI는 지수라 매매가 없다.

| 이름 | 내용 |
| --- | --- |
| `kospi` | KOSPI 지수. 배당과 비용이 없다. |
| `equal_weight` | 거래대금 상위 200종목을 같은 비중으로 담은 것. 종목이 많아 주식 수를 정수로 자른 영향이 크므로 시작 현금은 기준 바구니처럼 10조 원이고, 건너뛰기 기준은 설정과 관계없이 0이다. |
| `low_volatility` | 거래대금 상위 200종목 가운데 최근 60거래일 변동성이 가장 낮은 `holding_count`(20)개를 같은 비중으로 담은 것. 시작 현금도 실험과 같다. |

- `equal_weight`의 목표 비중은 종목마다 0.5%라서, 설정의 `skip_threshold`(0.005)를 쓰면 새로 고른 종목을 사는 주문까지 대부분 건너뛴다. 고른 종목을 다 담지 못하고 현금이 쌓여 다른 전략이 된다. `low_volatility`는 목표 비중이 커서 실험과 같은 설정을 쓴다.
- 변동성은 통계량 부품 `volatility`로 잰다. 변동성을 계산할 수 없는 종목은 200개를 고를 때 뺀다. 값이 같으면 종목 코드 순서다.
- `equal_weight`와 `low_volatility`는 연구 설정의 첫 [체결 모델](#521-체결-모델)(`fills()[0]`)로 체결한다. 실험의 첫 씨앗과 같은 가격이다.
- [ReferencePerformance](../../../src/roboframework/backtest/references.py#ReferencePerformance): `total_return`, `metrics`([성과 지표](#33-지표-정의)), `adjusted_sharpe`, `excess_correlation`([실험과의 초과수익 상관](#36-채택-전략과의-상관). 1에 가까우면 실험이 그 방법과 거의 같은 전략이다. 잴 수 없으면 `None`이고 `kospi`는 초과수익이 0이라 늘 `None`이다), `blocked_buy_count`와 `blocked_sell_count`([잠겨서 막힌 횟수](#53-backtestresult). `kospi`는 매매가 없어 0이다).

[InverseVolatilityStrategy](../../../src/roboframework/backtest/references.py#InverseVolatilityStrategy)는 같은 거래대금 상위 200종목을 60일 변동성의 역수에 비례해 담는 전략이다. 2층의 확인([Portfolio.md 12.4](Portfolio.md#124-넘어야-할-단순한-기준))만 견줄 기준으로 쓰고, 실험의 결과에는 넣지 않는다.

### 6.9 기본 종목군과 겹치는 비율

통계량을 계산할 수 없는 종목은 종목군에서 빠지고 다음 종목이 들어온다([통계량 설계](Features.md#82-종목군)). 그래서 통계량을 바꾼 실험은 다른 종목들을 놓고 고른 것이고, 성과의 차이가 통계량 때문인지 종목군 때문인지 섞인다. 얼마나 바뀌었는지 구간마다 적는다(I47). [roboframework.backtest.base_universe](../../../src/roboframework/backtest/base_universe.py)에 있다.

- **기본 종목군**은 실험과 관계없이 고정이다. [실험 파일의 예](Models.md#112-실험-파일)와 같은, 거래대금 상위 200종목(60일)과 통계량 넷으로 고른 종목군이다.
- 기본 종목군의 규칙과 통계량은 상수 `BASE_UNIVERSE`, `BASE_FEATURES`이고 [알파 검사](#614-알파-검사의-기간과-입력)도 쓴다.
- [find_base_universes](../../../src/roboframework/backtest/base_universe.py#find_base_universes)`(data, days)`가 날마다의 기본 종목군을, [measure_universe_share](../../../src/roboframework/backtest/base_universe.py#measure_universe_share)`(universes, base) -> float | None`이 겹치는 비율을 준다. 하루의 비율은 `겹치는 종목 수 ÷ 두 종목군 가운데 큰 쪽의 종목 수`이고, 검증 구간의 날들로 평균을 낸다. 큰 쪽으로 나누므로 종목군의 크기를 바꾼 것도 드러난다. 기본 종목군이 빈 날은 빼고, 남는 날이 없으면 `None`이다.
- 비율이 98%보다 낮으면(2%를 넘게 바뀌었으면) `FoldResult.is_universe_changed`가 참이다. 보이기만 하고 실험을 거부하거나 순위에서 빼지 않는다.

### 6.10 켈리 참고 범위

고르는 날마다 실제 주식 비중 옆에, 켈리의 원칙으로 본 비중의 위아래를 적는다(E375, I46). **참고로 보이기만 하고 매매, 순위, 통과 여부에 쓰지 않는다.** 예측의 크기가 맞아야 뜻이 있으므로 [예측의 크기를 맞추는](Models.md#14-예측의-크기-맞추기) 실험에서만 낸다. 원칙과 출처는 [켈리 원칙 메모](../../../reference/research/켈리원칙.md)에 있다. [roboframework.backtest.kelly](../../../src/roboframework/backtest/kelly.py)의 [measure_kelly](../../../src/roboframework/backtest/kelly.py#measure_kelly)가 계산한다.

`위 = min(1, μ ÷ (σ² + e²))`, `아래 = 위 ÷ 2`. 셋 다 예측 기간 H 동안의 값이다. 여러 종목으로 나누면 σ²가 작아 위가 거의 늘 1로 잘리므로, **자르기 전의 값** `raw_upper = μ ÷ (σ² + e²)`, `raw_lower = raw_upper ÷ 2`도 적는다(I50).

| 값 | 뜻 |
| --- | --- |
| μ | 그날 고른 종목들의 예측(무위험 수익률을 넘는 몫)의 평균. 이미 증거만큼 당긴 값이라 메모 3절의 배수를 또 곱하지 않는다. |
| e | μ의 표준오차. 고른 종목의 [표준오차](Models.md#143-예측의-표준오차)(시장의 몫의 오차와 종목의 몫의 오차를 합친 것)의 평균이다. 종목의 몫의 오차는 예측 순위가 비슷한 종목에 함께 걸리므로, 여러 종목을 샀다고 줄이지 않는다. |
| σ² | 고른 종목을 같은 비중으로 담은 묶음의, 그날까지 60거래일 일수익률의 표본 분산 × H. 거래가 없던 날은 값이 그대로이므로 0으로 세고, 상장 전이라 가격이 없는 종목은 그날의 평균에서 뺀다. |

- 고른 종목이 없거나 μ가 0 이하면 위와 아래가 모두 0이다. 60일 가운데 수익률이 이틀도 없으면 범위를 내지 않는다(`None`).
- **자르기 전의 값.** 위가 1보다 작으면 `raw_upper`는 `upper`와 같고, 위가 0이면(고른 종목이 없거나 μ가 0 이하) 이것도 0이다. 1을 넘는 값은 "빌려서라도 더 사라"가 아니라 예측이 위험에 견줘 얼마나 큰지를 견주는 눈금일 뿐이다. 다음은 값이 뜻이 없으므로 자르거나 채우지 않고 둘 다 `None`(잴 수 없음)으로 둔다. `lower`와 `upper`는 그때도 앞의 규칙 그대로다.
  - 수익률이 [MIN_RAW_DAYS](../../../src/roboframework/backtest/kelly.py#MIN_RAW_DAYS)(20)일보다 적다. 표본이 적으면 σ²가 우연히 작게 나온다.
  - σ² + e²가 0이거나 나눈 값이 [MAX_RAW_SHARE](../../../src/roboframework/backtest/kelly.py#MAX_RAW_SHARE)(100, 곧 10,000%)를 넘는다. 거래가 멈춘 종목뿐이라 σ²가 0에 가까운 때다. 한도에서 자르면 잰 값처럼 보이므로 자르지 않는다. 20일과 100은 잠정으로 정한 값이다.
- [몫으로 나눈 매매](#56-몫으로-나눈-매매)에서는 고르는 날마다, 그날 고른 몫에 대해 낸다. [KellyReference](../../../src/roboframework/backtest/kelly.py#KellyReference)에 `day`, `lower`, `upper`, `raw_lower`, `raw_upper`, `premium`(μ), `error`(e), `variance`(σ²)와 실제 비중 둘이 있다.
  - `chosen_stock_share`: 그날 정책이 그 몫에서 주식에 준 비중. **범위와 견줄 값은 이것이다.**
  - `portfolio_stock_share`: 네 몫을 합친 전체의, 다음 거래일 장 마감의 주식 비중. 검증의 마지막 날에 고른 것은 다음 날이 없어 `None`이다.
- 검증 구간의 고르는 날만 적는다. 첫 구간 앞에서 물려받은 날은 뺀다.
- **참고로만 남는다.** 자르기 전의 값도 결과의 기록에만 적는다. 백테스트, 주문, 목표 비중, 순위는 이 값을 읽지 않는다. I50 앞의 기록에는 `raw_lower`와 `raw_upper`의 칸이 없고, 있던 칸의 값은 그대로다.
- **읽을 때 조심할 것.** 범위는 예측의 오차에 민감하다. 일수익률의 분산에 H를 곱하는 것은 날마다의 수익률이 서로 관계없다고 보는 어림이다. 고른 종목을 같은 비중으로 담을 때만의 값이고, 종목마다의 비중을 켈리로 정한 것이 아니다.

### 6.11 예측 합치기

서로 다른 모델의 예측을 하나로 합친다(E435). 이미 적은 [예측 표](#64-predictiontable)만 읽고 모델을 부르거나 학습하지 않는다. [roboframework.backtest.combination](../../../src/roboframework/backtest/combination.py)에 있다.

**맞추기.** 모든 표에 있는 날만, 그날 모든 표에 있는 종목만 쓴다. 통계량이 다른 모델은 종목군도 조금 다를 수 있기 때문이다([6.9](#69-기본-종목군과-겹치는-비율)). 예측의 이름(`prediction_name`)이 다르면 `ValueError`다. 표는 둘 이상이어야 한다.

**합치기** [combine_predictions](../../../src/roboframework/backtest/combination.py#combine_predictions)`(tables) -> PredictionTable`

1. 날마다 모델마다 종목의 순위를 매겨 점수(−0.5~0.5)로 펴고, 종목마다 같은 무게로 평균을 낸다. 평균은 소수 12자리로 반올림한다. 순위의 평균이 같은 종목이 실수 계산의 오차로 갈리지 않게 하기 위해서다. **종목의 순서는 이 평균만으로 정한다.** 크기가 큰 모델이 합친 것을 좌우하지 않게 하기 위해서다.
2. 종목의 **값**은 그 종목에 대한 모델들의 예측의 평균이다. 그래서 값은 종목마다의 기대수익(무위험 수익률을 뺀 것)을 뜻한다.
3. 1을 [순서 점수](#64-predictiontable)로, 2를 예측으로 담는다. 살 때는 값이 0보다 큰 종목 가운데 순서 점수가 높은 것부터 `holding_count`개를 산다.

2와 3이 있는 까닭은, 순위 점수를 그대로 예측으로 쓰면 가운데보다 위인 종목이 늘 0보다 커서 "무위험 자산보다 기대수익이 높은 것만 산다"는 정책(E261, E267)이 사라지기 때문이다. 순위가 높아도 모델들의 평균이 0 이하인 종목은 사지 않고, 모두 나쁘게 보는 날에는 아무것도 사지 않는다. 순서와 값이 어긋날 수 있다. 한 모델만 아주 높게 본 종목은 값이 커도 순위 평균이 낮으면 뒤로 밀린다. 값의 크기가 큰 모델은 값이 0보다 큰지에는 더 크게 작용한다. 순서 점수가 이미 있는(합친) 표를 다시 합치면 `ValueError`다.

**견주기** [compare_predictions](../../../src/roboframework/backtest/combination.py#compare_predictions)`(tables, returns) -> `[PredictionAgreement](../../../src/roboframework/backtest/combination.py#PredictionAgreement). `returns`는 표마다의 실제 수익률이고, 실제가 모두 있는 날만 쓴다. 실제가 서로 다르면(어긋남이 10⁻⁹보다 큼) 그 사이에 시세가 바뀐 것이라 `ValueError`다.

| 필드 | 뜻 |
| --- | --- |
| `day_count` | 견준 날의 수 |
| `shared_universe` | 날마다 `모두에게 있는 종목 수 ÷ 가장 큰 종목군의 종목 수`의 평균. 1보다 많이 작으면 합친 것이 다른 종목군에서 고른 것이다. 종목이 있는 날이 없으면 `None` |
| `rank_correlations` | 표마다의 순위 상관(예측과 실제)의 평균. 맞춘 날과 종목으로 잰다. |
| `pairs` | 두 표씩의 [PairAgreement](../../../src/roboframework/backtest/combination.py#PairAgreement): `first`, `second`(표의 자리), `prediction_correlation`(두 예측의 날마다의 순위 상관의 평균. 1에 가까우면 같은 종목을 고르므로 합쳐도 얻을 것이 적다), `co_movement`(두 모델의 날마다의 순위 상관이 함께 오르내리는 정도. 피어슨 상관. 1에 가까우면 같은 때에 함께 틀린다) |

잴 수 없는 값은 `None`이다. 예측 기간이 여러 날이면 이웃한 날의 정답이 겹치므로, `co_movement`는 날 수만큼 독립된 표본에서 나온 값이 아니다.

### 6.12 전략 견주기

같은 예측으로 지금 정책과 포트폴리오 전략들을 나란히 돌려 비용을 뺀 수익과 한 해 비용으로 견준다(`Portfolio.md` [8절](Portfolio.md#8-만드는-순서와-함께-고칠-곳)의 4). 전략 비교는 예측을 고정하고, 모델 비교는 정책을 고정한다. [roboframework.backtest.strategy_comparison](../../../src/roboframework/backtest/strategy_comparison.py)에 있다.

- [make_portfolio_strategies](../../../src/roboframework/backtest/strategy_comparison.py#make_portfolio_strategies)`(predictions, horizon_days, settings, strategy, *, is_calibrated) -> list[PortfolioModelStrategy]`: 지금 정책의 [make_strategies](#63-run_walk_forward)와 같은 [몫과 고르는 날](#56-몫으로-나눈-매매)로, 몫마다 [PortfolioModelStrategy](#57-portfoliomodelstrategy) 하나다. 비용은 `settings.trade_costs`다. 몫은 서로의 보유를 모르고, 전략은 그날 다시 고르는 몫의 보유만 본다([포트폴리오 설계 4.2](Portfolio.md#42-몫으로-나눈-매매와의-관계)의 첫 단계).
  - [DAILY_SINGLE_TRANCHE](../../../src/roboframework/backtest/strategy_comparison.py#DAILY_SINGLE_TRANCHE)의 전략(지금은 C. [SlowTradeStrategy](Portfolio.md#131-c-느린-옮김))은 몫을 나누지 않고 몫 하나, 날마다 고르기(`rebalance_days` 1)로 만든다. 늦춤을 전략이 스스로 하므로 몫으로 나누면 늦춤이 두 번 걸리기 때문이다([Portfolio.md 13.5](Portfolio.md#135-다른-역할에-필요한-것)). 다른 전략은 지금 정책과 같은 몫과 고르는 날이다.
- [compare_strategies](../../../src/roboframework/backtest/strategy_comparison.py#compare_strategies)`(*, data, as_of, predictions, horizon_days, start, settings, strategies: Mapping[str, PortfolioStrategy], is_calibrated: bool, experiment: str, parameters=None, model_days=None, trial_count=0, returns=None, answer_days=None, chosen_on=None) -> StrategyComparison`
  - 경계와 기간 검사는 [run_predictions](#63-run_walk_forward)와 같다(`open_prediction_period`). `start`는 검증 구간의 첫날이다.
  - 이름 `policy`(`POLICY`)로 지금 정책(`make_strategies`)을, 준 이름마다 전략을 비교 기간과 검증 구간 전체에서 저마다 새 현금으로 `run_tranches`로 돌린다. 체결 씨앗이 여럿이면 [6.3](#63-run_walk_forward)과 같이 씨앗마다 돌려 `adjusted_sharpe`는 평균, `backtest`·`costs`·줄·명세는 첫 씨앗의 것이고, `fills`에 씨앗마다의 값을 둔다. 지금 정책의 결과는 `run_predictions`의 백테스트와 똑같다. 그래서 옛 실험의 결과가 바뀌지 않는다.
  - 견줄 기준([6.8](#68-견줄-기준))은 돌리지 않는다. 순위에 쓰지 않고, 정책과 전략이 같은 예측을 쓰므로 둘의 차이만 보면 되기 때문이다. 시장 영향을 뺀 성과의 바구니는 기간마다 한 번 돌린다.
  - `experiment`는 예측을 낸 실험(이나 [합친 것](Experiments.md#52-예측-합치기))의 ID, `parameters`는 이름마다 전략을 만들 때 정한 값이다. 둘 다 명세의 만드는 법에 든다. `model_days`는 예측한 날마다 그 예측을 낸 모델의 학습 마지막 날, `trial_count`는 명세에 적을 시도 수다. `returns`는 예측한 날마다의 실제 수익률(예측 파일의 것)이고, 주면 명세의 예측 쪽 값(`rank_correlation`, `outlook.error_per_day`, `outlook.kept_periods`)을 잰다. `answer_days`는 정답까지의 날 A(주지 않으면 H), `chosen_on`은 이름마다 고른 날이다(지금 정책은 늘 `null`).
  - 기본 지표 넷 밖의 통계량(베타, 일수익률 흐름)을 밝힌 전략(`needs_long_history`)은 `start` 앞의 거래일이 `history_days`(G는 253, D는 273)보다 적으면 돌리기 전에 `ValueError`다. 모자란 채 돌리면 앞쪽 날이 모두 현금이라 전략의 성적이 아니게 된다. 기본 지표만 쓰는 전략은 보지 않는다.
  - `strategies`가 매핑이 아니거나 이름이 문자열이 아니면 `TypeError`, 비었거나 이름이 비었거나 `policy`이면 `ValueError`다. 시세를 읽기 전에 본다. 전략을 묶을 수 없으면 [PortfolioModelStrategy](#57-portfoliomodelstrategy)의 오류가 난다.
- [StrategyComparison](../../../src/roboframework/backtest/strategy_comparison.py#StrategyComparison): `split`, `comparison`과 `whole`([ComparedPeriod](../../../src/roboframework/backtest/strategy_comparison.py#ComparedPeriod): `start`, `end`, `runs`. `runs`는 정책이 맨 앞인 이름별 [StrategyRun](../../../src/roboframework/backtest/strategy_comparison.py#StrategyRun): `backtest`, `costs`([비용을 뺀 수익과 빼기 전 수익, 한 해 비용](#37-비용의-크기)), `adjusted_sharpe`, `fills`(`FillSpread | None`)), `lines`와 `reports`(이름별로, 검증 구간 전체의 [날마다의 줄과 마지막 날의 명세](#613-포트폴리오의-날마다의-줄과-명세)).

### 6.13 포트폴리오의 날마다의 줄과 명세

[포트폴리오 설계 6절](Portfolio.md#6-포트폴리오-명세)의 날마다의 줄과 명세다(8절의 7). 명세는 언제든 줄에서 똑같이 다시 만든다. [roboframework.backtest.portfolio_report](../../../src/roboframework/backtest/portfolio_report.py)에 있다.

**날마다의 줄** [make_daily_lines](../../../src/roboframework/backtest/portfolio_report.py#make_daily_lines)`(backtest, *, data: PastMarketData, settings, model_days=None) -> tuple[dict, ...]`는 백테스트의 기록마다 JSON 값 하나를 낸다.

| 키 | 값 |
| --- | --- |
| `day` | 거래일(ISO 날짜) |
| `equity`, `cost`, `buy_amount`, `sell_amount` | 장 마감 총자산, 그날 비용, 매수·매도 금액. `Decimal`을 그대로 적은 문자열 |
| `cash_share` | 현금 ÷ 총자산 |
| `return` | 전날 총자산에 대한 수익률(비용을 뺀 것) |
| `risk_free` | 그날의 무위험 수익률. [daily_risk_free](../../../src/roboframework/backtest/portfolio_report.py#daily_risk_free)가 연이율(%) ÷ 100 × 7 ÷ 5 ÷ 365로 바꾼다. 한 주 5거래일을 7일로 보는 [예측 기간의 환산](Features.md#85-필요한-변경)과 같은 비율이다. |
| `net_return` | `return − risk_free` |
| `cost_share`, `turnover` | 비용 ÷ 전날 총자산, `(매수 + 매도) ÷ 2 ÷ 전날 총자산` |
| `holdings` | 종목마다 비중. 종목의 이름은 [instrument_key](../../../src/roboframework/backtest/portfolio_report.py#instrument_key)로 정하고, M2는 국내만 다뤄 종목 코드다. |
| `moving` | 몫마다 그날 체결 뒤의 옮기는 중인 종목(종목 이름 → `buying`, `reducing`, `selling`)의 목록 |
| `settings` | 그날 쓴 하이퍼파라미터의 값. 3층이 생기기 전에는 전략의 `settings`가 날마다 같다. 지금 정책은 빈 값이다. |
| `training_end` | 바로 전 거래일의 예측을 낸 모델의 학습 마지막 날. 그날까지의 결정에 쓴 모델 가운데 가장 늦게 학습을 마친 것이라, 이 날짜와 정답까지의 날로 [배우지 않은 기간](Portfolio.md#61-지키는-것)인지 검사한다. 모르면 `null` |

- 줄은 고치지 않는다. 같은 백테스트에서 늘 같은 줄이 나온다. 하루의 줄은 그날의 기록과 전날 총자산만으로 정해지므로([make_line](../../../src/roboframework/backtest/portfolio_report.py#make_line)), 굴리는 도중에도 날마다 하나씩 더할 수 있다.
- 지금은 백테스트의 줄만 만든다. 실제 운용의 줄(돈을 맡기지 않은 모의 계좌 포함)과 하루가 빠진 날의 표시, 정답이 막 나온 예측의 채점 줄은 나중에 한다.

**명세** [make_report](../../../src/roboframework/backtest/portfolio_report.py#make_report)`(lines, *, recipe, benchmark, annualization, trial_count, chosen_on=None, premium=None, correlations=()) -> dict`는 [포트폴리오 설계 6.2](Portfolio.md#62-형식)의 모양이다. 줄이 비면 `ValueError`다.

| 키 | 정하는 방법 |
| --- | --- |
| `portfolio` | [portfolio_id](../../../src/roboframework/backtest/portfolio_report.py#portfolio_id): 만드는 법의 SHA-256(키 순서를 맞춘 JSON) |
| `recipe` | [make_recipe](../../../src/roboframework/backtest/portfolio_report.py#make_recipe)`(strategy, *, experiment, horizon_days, is_calibrated, parameters)`: 전략의 설명서 이름, 실험 ID, 예측 기간, 예측을 쓰는지, 크기를 맞췄는지, 만들 때 정한 값, 밝힌 하이퍼파라미터([describe_hyperparameter](../../../src/roboframework/backtest/portfolio_report.py#describe_hyperparameter)). 하이퍼파라미터의 **값**은 들지 않는다. 지금 정책의 만드는 법은 정책의 이름과 `holding_count`이고 하이퍼파라미터가 없다. |
| `as_of`, `settings` | 마지막 줄의 날과 설정 |
| `chosen_on`, `trial_count` | 받은 값. 고른 날까지(그날 포함)의 줄이 `before_choice`, 그 뒤의 줄이 `after_choice`다. 고른 날이 없으면 `null`이고 모든 날이 고르기 전이다. 전략 시도의 고른 날은 [실험 실행기](Experiments.md#53-전략-견주기)가 정한다. |
| `is_new` | 고른 뒤의 날이 60거래일보다 적으면 참 |
| `holdings` | 마지막 줄의 주식 비중, 종목 수, 가장 큰 비중 |
| `outlook` | `premium`(마지막 날의 종목마다의 예측)이 있으면, 지금 담은 종목의 예측을 비중으로 평균해 H로 나눈 `premium_per_day`. `error_per_day`는 [measure_outlook_error](../../../src/roboframework/backtest/portfolio_report.py#measure_outlook_error)의 값, `kept_periods`는 [measure_kept_periods](../../../src/roboframework/backtest/portfolio_report.py#measure_kept_periods)의 L이다(아래). 실제 수익률을 받지 않았으면 둘은 `null`이다. 예측을 쓰지 않으면 `outlook`이 `null`이다. |
| `before_choice`, `after_choice` | 고른 날까지와 그 뒤의 줄마다 `all`, `recent_252`, `recent_60`(마지막 252일, 60일)의 같은 모양. 줄이 없으면 `null` |
| `correlations` | 받은 값. 전략 견주기는 함께 돌린 다른 포트폴리오마다 최근 60일 수익률의 상관([recent_correlation](../../../src/roboframework/backtest/portfolio_report.py#recent_correlation). 3일보다 적거나 변동이 없으면 `null`)을 `source: "returns"`로 넣는다. |

기간마다의 값:

| 키 | 정하는 방법 |
| --- | --- |
| `day_count` | 줄 수 |
| `net_return` | `net_return`의 평균 `mean`, 그 표준오차 `error`, `kept_mean`. `error`는 H일과 5일 가운데 긴 쪽의 묶음으로 나눠(최근 날을 버리지 않게 앞에서 남는 날을 버림) 묶음 평균의 표본 표준편차 ÷ √묶음 수다. 묶음이 둘보다 적으면 표본 표준편차 ÷ √날 수이고, 하루뿐이면 `null`이다. `kept_mean`은 `mean × max(0, 1 − 1 ÷ t²)`(`t = mean ÷ error`)이고, `error`가 0이면 `mean`, 평균이 0이면 0이다. |
| `market_adjusted` | `return = α + β × 바구니 + 나머지`의 최소제곱 α(`mean`)와 그 표준오차 `error`, `kept_mean`. 바구니는 [기준 바구니](#67-시장-영향을-뺀-성과)의 날짜별 수익률이고 둘 다 있는 날만 쓴다. 3일보다 적으면 모두 `null`이다. 바구니가 움직이지 않으면 β는 0이다. |
| `volatility` | `return`의 표본 표준편차. 하루뿐이면 `null` |
| `annual_cost`, `annual_turnover` | `cost_share`, `turnover`의 평균 × 연환산 계수 |
| `max_drawdown` | 첫 줄의 전날 총자산부터 잰 최대 하락률 |
| `rank_correlation` | 그 기간의 날에 **정답이 나온** 예측의 순위 상관([known_rank_correlations](../../../src/roboframework/backtest/portfolio_report.py#known_rank_correlations))의 `mean`, `error`(`net_return`과 같은 묶음 오차), `day_count`. 그런 날이 없으면 `mean`과 `error`는 `null`, `day_count`는 0이다. 실제 수익률을 받지 않았거나 예측을 쓰지 않는 포트폴리오면 `null`이다. |

### 6.14 알파 검사의 기간과 입력

[알파 검사](Models.md#13-알파의-검사와-알파-쌍)의 기간을 자르고, 그 안의 통계량과 앞으로의 수익률을 만들어 [screen_alphas](Models.md#138-검사의-공개-인터페이스)에 넘긴다(`Models.md` 13.7절의 순서 5). [roboframework.backtest.alpha_screening](../../../src/roboframework/backtest/alpha_screening.py)에 있다. 기록은 [실험 실행기](Experiments.md#54-알파-검사)가 남긴다.

**기간** [find_screening_period](../../../src/roboframework/backtest/alpha_screening.py#find_screening_period)`(trading_days, *, as_of, answer_days, window, settings) -> ScreeningPeriod`

- 경계는 [split_holdout](#61-홀드아웃-경계)으로 `as_of`에서 정하고, 비교 기간 첫날(`comparison_start`)은 열린 구간의 마지막 `comparison_days`거래일의 첫날이다.
- 첫날(`first_day`)은 열린 구간의 `window`번째 거래일이다. 통계량 창이 차는 첫날이다.
- 마지막 날(`last_day`)은 비교 기간 첫날 앞에 정답까지의 날 A만큼 띄운 날이다. 비교 기간 첫날의 번호를 c라 하면 c − A − 1번째 거래일이다. 그날의 정답은 c − 1번째 거래일(`data_end`)에 끝난다. 학습과 검증 사이를 A만 띄우는 [워크포워드](#62-워크포워드)와 같다. 그 사이의 모든 거래일을 쓴다.
- 날이 4A일보다 적으면 `ValueError`다. 쌍의 네 토막 사이를 A일씩 띄우기 때문이다. 열린 구간이 비교 기간보다 짧아도 `ValueError`다.
- [find_alpha_period](../../../src/roboframework/backtest/alpha_screening.py#find_alpha_period)`(trading_days, *, as_of, alphas, target, settings) -> ScreeningPeriod`: `window`(후보, 기본 지표, 종목군의 창 가운데 가장 긴 것)와 A를 셈해 위의 것을 부른다. 아래 검사가 쓰는 기간이고, 실행기가 검사 앞에 같은 기간을 알 때도 쓴다. 비교용 알파의 창은 들지 않는다.
- [ScreeningPeriod](../../../src/roboframework/backtest/alpha_screening.py#ScreeningPeriod): `split`, `comparison_start`, `first_day`, `last_day`, `data_end`

**검사** [run_screening](../../../src/roboframework/backtest/alpha_screening.py#run_screening)`(*, data, as_of, alphas: Sequence[PartChoice], target: PartChoice, settings, make_pairs=True, fake_alphas=50, fake_answers=40, seed=0, references=(), reference_features=(), tool_columns=None) -> ScreeningRun`

1. 알파의 열 이름을 [alpha_columns](../../../src/roboframework/backtest/alpha_screening.py#alpha_columns)로 정한다. 알파는 시세에서 계산하는 종목마다의 숫자(`StockFeature`)여야 한다. 흐름, 종목군 전체의 값, 학습 자료로 맞추는 통계량은 `ValueError`이고, 알파가 없거나 열 이름이 겹쳐도 `ValueError`다. 원소가 `PartChoice`가 아니면 `TypeError`다.
2. 예측 대상은 매매할 수 있어야 한다(아니면 `ValueError`). A와 H는 그 부품에서 정한다.
3. 통계량은 알파와 [기본 지표 넷](#69-기본-종목군과-겹치는-비율)(`BASE_FEATURES`)이고, 종목군은 기본 종목군(`BASE_UNIVERSE`, 거래대금 상위 200종목)이다. 창은 그 가운데 가장 긴 것이다. 알파가 기본 지표와 같으면 한 번만 계산하고 알파로 검사한다.
4. 시세를 `data_end`까지만 보이게 감싸([PastMarketData](#43-pastmarketdata)) 검사 기간의 날마다 통계량을 계산한다(`compute_selected_features`). 그날 모든 통계량을 계산할 수 있는 종목이 종목군이다. 앞으로의 수익률은 예측 대상이 재는 방법으로 그 종목군에서 잰다. 시가·고가·저가는 쓰는 통계량이나 예측 대상이 있을 때만 읽는다. [시세 밖의 입력](#43-pastmarketdata)도 그것을 읽는 알파가 있을 때만([required_external_inputs](../../../src/roboframework/backtest/alpha_screening.py#required_external_inputs)가 알파와 기본 지표가 읽는 입력의 이름을 이름순으로 낸다) `daily_series(…, external=이름들)`로 읽는다. 그런 알파가 없으면 원천을 부르지 않고 결과가 앞과 같다. 원천이 없는 시세로 그런 알파를 검사하면 `ValueError`다. 입력이 빈 날의 종목은 그 알파를 계산할 수 없어 그날의 종목군에서 빠진다(Features.md [11.5](Features.md#115-시험의-차례)의 3. 빈 비율이 큰 알파를 따로 재는 것은 사람이 요청을 나누어 한다).
5. 변동성은 기본 지표의 `volatility_60d`로 넘긴다. 나머지 값은 받은 그대로 넘긴다.
6. 알파가 지수 종가를 쓰면([required_indexes](../../../src/roboframework/backtest/alpha_screening.py#required_indexes)가 그 이름을 이름순으로 낸다) `data_end`까지의 그 종가를 4의 계산에 넘긴다.
7. **비교용 알파**(E744, `Models.md` [13.12](Models.md#1312-두-단계-판정)). `references`는 models의 `ReferenceAlpha`(이미 약한 알파 풀에 든 알파의 열 이름과 쌍의 모양)이고, `reference_features`는 그 열을 계산할 통계량(`PartChoice`)이다. 이 열은 **4와 따로**, 통계량마다 하나씩(함께 계산하면 한 열이라도 없는 종목의 줄이 빠진다) 같은 날과 같은 기본 종목군으로 계산해, 4의 종목의 줄에 그 종목의 값이 있으면 더한다. 4의 통계량에 이미 있는 열은 다시 계산하지 않는다. 그래서 비교용 알파는 기간(창), 종목군, 후보의 결과를 바꾸지 않는다. 비교용 알파가 4에서 읽지 않은 시세 밖의 입력을 읽으면 그 입력을 더한 시세를 한 번 더 읽어 그 알파들만 그것으로 계산한다. 그 읽기가 실패하면(원천이 없음, 모은 적 없는 자료) 그 알파들의 열을 비워 두고 아래처럼 오류의 글을 남긴다. 계산이 `ValueError`, `LookupError`, 저장소에 지수가 없는 `MissingIndexError`인 통계량은 열을 비워 두고, 그 오류의 글(`<예외 이름>: <내용>`)을 열 이름마다 `ScreeningRun.reference_errors`에 남긴다(E764). 실험 실행기는 이것을 검사 결과의 `references`에 함께 적는다. 열이 비거나 모자라면 `screen_alphas`가 그 비교용 알파를 계산할 수 없는 것(`is_computed` 거짓)으로 낸다. 원소가 `ReferenceAlpha`·`PartChoice`가 아니면 `TypeError`다.

- **잠긴 기간과 비교 기간을 읽지 않는다.** 경계를 정할 때 거래일 목록만 보고, 시세는 `data_end`까지만 요청한다. 그 뒤의 시세를 바꿔도 결과가 같다.
- **메모리와 시간.** 통계량과 수익률을 계산한 뒤에는 시세를 놓고 `screen_alphas`를 부른다. 지어낸 자료(2,700종목, 2016-01-04~2026-12-18), 가짜 알파 3, 가짜 정답 3으로 잰 값이다.

  | 검사 | 앞 | 지금 |
  | --- | --- | --- |
  | 새 자료의 알파 11개(입력 일곱), 전체 기간 | 재지 않음(메모리가 모자랄 수 있음) | 736초, 6.18GB |
  | 새 자료의 알파 11개, 2020-01-02~2023-12-28 | 106초, 3.57GB | 73초, 1.86GB |
  | 시세 알파 3개, 전체 기간 | 114~116초, 3.94GB | 112~113초, 3.13GB |

  기본 수(가짜 알파 50, 가짜 정답 40)로 새 자료의 알파 11개를 전체 기간에서 검사하면 2,672초(약 45분), 6.22GB다. 가짜를 하나씩 셈하므로 수가 늘어도 메모리는 거의 같고, 시간의 대부분(2,368초)은 시세를 읽은 뒤의 셈이다.
- [ScreeningRun](../../../src/roboframework/backtest/alpha_screening.py#ScreeningRun): `period`, `screening`(검사의 결과 값), `alphas`(알파의 열 이름), `base`(기본 지표의 열 이름), `volatility`, `reference_errors`(비교용 알파의 열 이름 → 계산하지 못한 오류의 글. 없으면 빈 사전)

**예측 쪽 값**(`Portfolio.md` [3.4](Portfolio.md#34-예측-기간이-1-5-20일일-때), [6.1](Portfolio.md#61-지키는-것), 6.2). 모두 **명세의 날(`last_day`)까지 정답이 나온 것만** 쓴다. 예측한 날 d의 정답은 d에서 A거래일 뒤에 나온다. 그래서 t일의 명세에는 t일까지 채점된 예측만 든다.

- [known_rank_correlations](../../../src/roboframework/backtest/portfolio_report.py#known_rank_correlations)`(predictions, returns, *, trading_days, answer_days, last_day) -> dict[date, float]`: 예측한 날마다 예측과 실제의 순위 상관(두 쪽에 모두 있는 종목, 셋 이상)을, 정답이 나온 날(d + A거래일)을 키로 적는다. 명세의 기간 나누기는 이 날로 한다.
- [measure_kept_periods](../../../src/roboframework/backtest/portfolio_report.py#measure_kept_periods)`(predictions, returns, *, trading_days, horizon_days, answer_days, last_day, limit_days=20) -> float | None`: L. k번째 뒤 기간(k = 1, 2, …, `limit_days ÷ H`)의 수익은 (k−1)×H거래일 뒤에 예측한 날의 실제 수익률로 잰다. 날마다 종목 사이의 최소제곱 기울기(예측 → 수익)를 구해 평균한 것이 기간 k의 기울기다. L은 1에 기간 2, 3, …의 기울기 ÷ 첫 기간의 기울기를 0 이하가 처음 나오기 전까지 더한 값이다. 첫 기간의 기울기가 0 이하면 1이고, 잴 날이 없으면 `null`이다. H가 20이면 기간이 하나라 L은 1이다.
- [measure_outlook_error](../../../src/roboframework/backtest/portfolio_report.py#measure_outlook_error)`(predictions, returns, weights, rates, *, trading_days, horizon_days, answer_days, last_day, days=60) -> float | None`: 전망의 오차. 정답이 나온 마지막 60일 동안, 날마다 그날 장 마감에 든 종목의 예측을 비중으로 평균한 값(`premium_per_day`를 구하는 식과 같다)과 같은 비중의 실제 초과수익(실제 − 연이율 ÷ 100 × 달력일(H) ÷ 365)의 차이를 구하고, 그 제곱평균제곱근을 H로 나눈다. 잴 날이 없으면 `null`이다.
- **잠정으로 정한 것.** `Portfolio.md` 3.4는 L을 "학습 구간 안에서만" 잰다고 했다. 전략 견주기는 예측 파일(검증 구간의 배우지 않은 예측)만 가지므로 그 예측으로 재되, 명세의 날까지 정답이 나온 것만 쓴다. 학습 구간의 배우지 않은 날의 예측을 받게 되면 그것으로 바꾼다. 전망의 오차는 모델의 표준오차(`ForecastErrors`)가 예측 표에 없어, 지금 비중의 실제 적중으로 잰 값으로 둔다.

### 6.15 여러 포트폴리오를 함께 굴리기

[운용 층](Portfolio.md#11-운용-층)의 만드는 순서 2(`Portfolio.md` 11.9)다. 여러 포트폴리오를 한 계좌에서 맡긴 비중으로 함께 굴리고, 포트폴리오마다 명세 역사를 남기며, 결정 시점에서 여러 배분안을 다시 돌린다. [roboframework.backtest.allocation_run](../../../src/roboframework/backtest/allocation_run.py)에 있다. 운용 규칙의 입출력은 models의 모양([AllocationInputs, AllocationDecision, AllocationRule](Portfolio.md#111-받는-것))을 그대로 쓴다(E726, E744). 이 모듈에 따로 배분안의 모양을 두지 않는다. 계좌와 포트폴리오의 모의 계좌는 백테스트와 같은 실행기로 굴리므로 [상장폐지된 보유](#522-상장폐지된-보유)도 같게 셈한다.

**입력**

- [PortfolioSpec](../../../src/roboframework/backtest/allocation_run.py#PortfolioSpec)`(*, name, make, settings={}, report={}, model_days=None, answer_days=1, hyperparameters=None, predictions=None)`: 포트폴리오 하나. `make(settings)`는 하이퍼파라미터의 값으로 몫들의 전략(보통 [make_portfolio_strategies](#612-전략-견주기))을 만든다. `report`는 명세를 만들 때의 나머지 값(`recipe`, `trial_count` 등), `model_days`와 `answer_days`는 배우지 않은 날의 줄만 쓰는 데 쓴다.
  - `hyperparameters`는 전략이 밝힌 하이퍼파라미터다. `None`이면 처음 만든 몫의 전략이 [PortfolioModelStrategy](#57-portfoliomodelstrategy)일 때 그 포트폴리오 전략의 `hyperparameters`이고, 아니면 없음이다. `settings`에 밝히지 않은 이름이 있거나 `check`를 어긴 값이 있으면 시세를 읽기 전에 `ValueError`다.
  - `predictions`는 예측한 날마다 종목마다의 예측(보통 `PredictionTable.days`)이다. 예측을 쓰는 포트폴리오만 준다. 주면 결정 시점의 명세에 전망(`outlook`, 그날의 예측)이 들고 놀람(아래)을 잰다. 없으면 전망과 놀람이 `None`이다.
- `rule`: [AllocationRule](Portfolio.md#112-내는-것)(아니면 `TypeError`). 결정 시점마다 `rule.decide(inputs)`를 부르고, 받은 [AllocationDecision](Portfolio.md#112-내는-것)대로 맡긴 비중과 하이퍼파라미터를 바꾼다. 규칙의 검사(모든 포트폴리오에 비중, 잠긴 하이퍼파라미터를 바꾸지 않음 등)를 어기면 models의 `ModelError`다.

**결정 시점의 입력**([AllocationInputs](Portfolio.md#111-받는-것)). 그날 장 마감까지의 값으로 만든다.

| 값 | 만드는 법 |
| --- | --- |
| `portfolios` | 포트폴리오마다 [PortfolioInput](Portfolio.md#111-받는-것): `report`는 그날까지의 배우지 않은 줄로 만든 명세(줄이 없으면 `None`. 아래 명세 역사와 같은 줄), `weight`는 그날 장 마감의(움직인 뒤의) 맡긴 비중, `settings`는 지금 값, `hyperparameters`, `settings_locked_days`(마지막으로 바꾼 뒤 `settings_days`가 지나지 않았으면 남은 날 수, 아니면 0), `surprise`(아래) |
| `cash` | `1 − Σ 맡긴 비중` |
| `market` | [시장 상태](#6151-시장-상태와-놀람) |
| `risk_free` | 그날의 하루 무위험 수익률([daily_risk_free](#613-포트폴리오의-날마다의-줄과-명세)) |
| `costs` | 받은 `costs`. 주지 않으면 `cost_model`에서 만든다: `RateCostModel`이면 사는 수수료율과 파는 수수료율 + 세율, `ZeroCostModel`이면 0과 0, `KisCostModel`이면 `trade_rates()`, 그 밖이면 `ValueError` |

**실행** [run_allocation](../../../src/roboframework/backtest/allocation_run.py#run_allocation)`(*, data: PastMarketData, portfolios, rule, start, end, initial_cash, cost_model, costs=None, skip_threshold=0.005, annualization=252, rebalance_days=5, settings_days=20, risk_aversion=2, benchmark=None, keep_snapshots=False, keep_history=True, market_index="KOSPI200", fill=OPEN_FILL) -> AllocationResult`

- `fill`은 [체결 모델](#521-체결-모델)이다. 모의 계좌들과 계좌가 모두 같은 모델로 체결하고, 스냅숏의 다시 돌리기도 같은 모델(같은 씨앗)을 쓴다. 그래서 그룹의 배분안들은 같은 체결 가격 아래에서 견주어진다.

- **시세는 `PastMarketData`만 받는다**(아니면 `TypeError`). 부르는 쪽이 열린 구간의 끝까지만 보이게 감싸 넘기므로 홀드아웃의 줄은 만들어지지 않는다(E310). 이름이 겹치거나 비었거나, 주기가 양의 정수가 아니면 `ValueError`다.
- 포트폴리오마다 **모의 계좌**(시작 현금이 계좌와 같은 따로인 계좌, [6.3](Portfolio.md#63-날마다-갱신))를 몫으로 나눠 [run_tranches](#56-몫으로-나눈-매매)와 똑같이 굴린다. 포트폴리오의 줄과 명세는 이 모의 계좌의 것이고, 비용은 지우기 전의 것이다.
- **결정 시점**은 처음 날과 그 뒤 `rebalance_days`(5)거래일마다다. 그날 장 마감의 입력으로 `rule.decide`를 부르고 맡긴 비중과 하이퍼파라미터를 바꾼다. 하이퍼파라미터는 포트폴리오마다 `settings_days`(20)거래일에 한 번까지만 바꾼다(입력의 `settings_locked_days`로 규칙에 알리고, 그 안의 바꿈은 받지 않는다). 바꾸면 `make(새 값)`으로 몫들의 전략만 갈아 끼우고 모의 계좌와 옮기는 중인 종목은 그대로 둔다. 결정이 `AllocationDecision`이 아니면 `TypeError`, 포트폴리오의 이름이 맞지 않거나 밝히지 않은 하이퍼파라미터나 `check`를 어긴 값이면 `ValueError`다(다시 돌리기에서 규칙을 거치지 않은 결정도 같은 검사를 받는다).
- **사이의 날에는 맡긴 금액을 그대로 둔다.** 맡긴 비중은 포트폴리오의 모의 계좌의 수익률대로 움직인다(`w_k ← w_k × 성장_k ÷ (Σ w_j × 성장_j + 현금)`, 소수 20자리에서 내림).
- **계좌의 목표**(11.7): 포트폴리오마다 그날 고르는 몫의 목표와 고르지 않는 몫의 지금 보유를 몫의 크기로 합친 것이 그 포트폴리오의 목표이고, 계좌의 목표는 `Σ 맡긴 비중 × 포트폴리오의 목표 + 현금`이다. 종목마다 이 합으로 계좌 전체에 [자금 배분](Allocation.md#42-allocate)을 **한 번** 부른다. 그래서 한 포트폴리오가 팔고 다른 포트폴리오가 사는 몫은 주문이 되지 않는다. 그대로 둘 종목(`kept`)은 맡긴 포트폴리오가 모두 그대로 두는 종목만이다. 어느 포트폴리오도 매매하지 않고 결정 시점도 아닌 날은 계좌도 매매하지 않는다(하한가로 못 판 것만 판다). 상한가·하한가, 거래정지, 분할은 [run_backtest](#52-run_backtest)와 같다.
- 포트폴리오 하나에 비중 1, 현금 0이고 몫이 하나이면 계좌의 결과가 그 포트폴리오의 백테스트와 같다.

**결과** [AllocationResult](../../../src/roboframework/backtest/allocation_run.py#AllocationResult): `account`(계좌의 `BacktestResult`), `lines`, `portfolios`(포트폴리오마다 모의 계좌의 `BacktestResult`), `portfolio_lines`(포트폴리오마다 [날마다의 줄](#613-포트폴리오의-날마다의-줄과-명세), `settings`는 그날의 하이퍼파라미터 값), `histories`(명세 역사, 아래), `decisions`(결정 시점마다 [DecisionRecord](../../../src/roboframework/backtest/allocation_run.py#DecisionRecord)`(inputs, decision)`: 규칙에 준 입력과 받은 결정), `snapshots`(`keep_snapshots`일 때 결정 시점마다의 상태).

[AccountLine](../../../src/roboframework/backtest/allocation_run.py#AccountLine)은 계좌의 하루다.

| 필드 | 뜻 |
| --- | --- |
| `equity`, `daily_return` | 장 마감 총자산과 전날에 대한 수익률 |
| `risk_free` | 그날의 하루 무위험 수익률([daily_risk_free](#613-포트폴리오의-날마다의-줄과-명세)) |
| `reward` | `(R − f) − (γ ÷ 2)(R − f)²`(γ = `risk_aversion`, 기본 2, [11.5](Portfolio.md#115-강화학습)) |
| `cost` | 계좌의 실제 비용(반대 매매를 지운 뒤) |
| `cost_before_netting` | 지우기 전의 비용: 포트폴리오마다 모의 계좌의 그날 비용 ÷ 전날 모의 계좌 총자산 × 맡긴 비중 × 전날 계좌 총자산의 합 |
| `saved_cost` | 아낀 비용 = `cost_before_netting − cost` |
| `weights`, `cash_weight` | 그날 장 마감의(움직인 뒤의) 맡긴 비중과 현금 비중 |
| `decided` | 그날 시가의 매매가 결정 시점의 배분을 따랐는지 |

[estimate_rewards](../../../src/roboframework/backtest/allocation_run.py#estimate_rewards)`(lines, *, block_days=5) -> dict`는 계좌의 줄에서 `reward`와 `net_return`(`daily_return − risk_free`)마다 평균 `mean`과 [명세의 묶음 오차](#613-포트폴리오의-날마다의-줄과-명세)와 같은 `error`(`block_days`일 묶음, 하루뿐이면 `None`), `day_count`를 낸다. [운용 시도](Experiments.md#55-운용-시도)의 결과와 깎은 평균에 쓴다.

**탐색 자리가 쓰는 두 인자**(`run_allocation`과 `decide_allocation_day`, 기본값이면 결과가 같다). `clock`([DecisionClock](../../../src/roboframework/backtest/allocation_run.py#DecisionClock))은 `AllocationInputs`에 없는 날짜를 규칙에 알린다. 실행기가 입력을 만들 때마다 그날로 고치고, 다시 돌리기에서도 같다. `watch`(포트폴리오의 이름)를 주면 배분한 날마다(종목을 시장, 종류, 코드 차례로 더해) `AccountLine.watched`에 그 포트폴리오가 바란 금액과 사지 못한 금액을 적는다([Portfolio.md 12.1](Portfolio.md#121-무엇을-합격으로-보나)의 식, 금액은 전날 장 마감의 계좌 금액, 든 것은 그날 시가로 잼). 쓰임은 [Experiments.md 5.8](Experiments.md#58-탐색-자리)이다.

**결정하는 날의 목표** [decide_allocation_day](../../../src/roboframework/backtest/allocation_run.py#decide_allocation_day)`(*, data: PastMarketData, portfolios, rule, start, end, …run_allocation과 같은 나머지 인자) -> AllocationDay`. 모의 매매가 쓸 그날의 계좌 목표다([Experiments.md 5.6.1](Experiments.md#561-3층-운용-정책으로-정하기)). `end`는 결정하는 날이고, 그 뒤의 시세는 읽지 않는다(다음 거래일의 시세가 없어도 된다).

1. `run_allocation(start=start, end=end)`와 같은 계좌로 `end`까지 굴린다. 그래서 `end`까지의 줄과 결정은 `run_allocation`의 것과 같다.
2. `end` 장 마감이 결정 시점이면(굴리기의 처음 날부터 센 번호가 `rebalance_days`의 배수) `run_allocation`처럼 그날의 입력으로 `rule.decide`를 부르고 맡긴 비중과 하이퍼파라미터를 바꾼다.
3. 포트폴리오마다 `run_allocation`이 다음 거래일에 할 것과 같이 몫마다 결정하고(고르지 않는 몫은 모의 계좌의 지금 보유), 그것을 몫의 크기로 합쳐 포트폴리오의 목표로, `Σ 맡긴 비중 × 포트폴리오의 목표 + 현금`을 계좌의 목표로 낸다(위의 계좌의 목표와 같은 식). 백테스트는 어느 포트폴리오도 매매하지 않고 결정 시점도 아닌 날에 계좌를 매매하지 않지만, 여기서는 그날도 목표를 내고 그 사실을 `trades`로 알린다.

[AllocationDay](../../../src/roboframework/backtest/allocation_run.py#AllocationDay): `day`, `target`(계좌의 `TargetWeights`, 소수 20자리에서 내림, 시각은 `end`의 `as_of`), `portfolio_targets`(포트폴리오마다 `TargetWeights`), `tranches`(포트폴리오마다 몫의 차례대로 `(TargetWeights, 오늘 고르는지)`), `weights`, `cash_weight`(목표에 쓴 맡긴 비중과 현금 비중), `decided`(`end`가 결정 시점인지), `last_decision`(마지막 [DecisionRecord](../../../src/roboframework/backtest/allocation_run.py#DecisionRecord)), `first_decision_day`(굴리기의 처음 결정 날), `settings`(포트폴리오마다 지금 하이퍼파라미터 값), `trades`, `lines`(`end`까지의 계좌의 줄), `decisions`(`end`의 것까지 모든 결정).

**명세 역사** [report_history](../../../src/roboframework/backtest/allocation_run.py#report_history)`(lines, *, trading_days, answer_days, report, benchmark, annualization) -> tuple[dict, ...]`: 날마다 그날까지의 줄로 다시 만든 [명세](#613-포트폴리오의-날마다의-줄과-명세)다. **배우지 않은 날의 줄만** 쓴다: 줄의 `training_end`에서 정답까지의 날 A가 지나지 않은 줄(`학습 마지막 날의 번호 + A > 그날의 번호`)은 모델이 배운 기간의 성적이라 빼고, 그날의 명세도 만들지 않는다(`training_end`를 모르는 줄은 쓴다). 결정 시점의 `PortfolioView.report`도 같은 줄로 만든다. 3층이 배우는 과거가 이것이다([11.4](Portfolio.md#114-같은-날을-여러-번-보지-않기)).

**이어 셈하기**(I86). 결정할 때마다 첫날부터의 줄과 지표를 다시 셈하면 시간이 날 수의 제곱으로 는다. 그래서 포트폴리오마다 줄과 [RunningReport](../../../src/roboframework/backtest/portfolio_report.py#RunningReport)를 두고 새로 생긴 날만 더한다. `report_history`도 이것을 쓴다.

- **결과는 `make_report`로 다시 만든 것과 바이트까지 같다.** 합과 제곱합을 반올림하지 않은 정수로 두고 마지막에 한 번만 반올림한다([RunningSpread](../../../src/roboframework/backtest/running_stats.py#RunningSpread)). `statistics`의 평균과 표준편차도 정확한 합을 한 번만 반올림하기 때문이다. 묶음 오차는 날이 하루 늘면 묶음의 경계도 밀리므로, 날 수를 묶음의 길이로 나눈 나머지마다 묶음 평균을 따로 모은다([RunningBlocks](../../../src/roboframework/backtest/running_stats.py#RunningBlocks)).
- 최근 252일과 60일의 창은 길이가 정해져 있어 그 줄만 다시 센다. **`market_adjusted`의 전체 창만은 결정마다 모든 날을 다시 본다.** 평균이 바뀔 때마다 날마다의 차이를 새로 반올림해야 앞과 같은 값이 나오기 때문이다. 포트폴리오의 하루에 약 0.5마이크로초라 전체 시간에서 작다.
- 앞을 보지 않는다: 그날까지 생긴 기록만 더한다. 다시 돌리는 복사본은 자기 줄을 마지막 하루부터 새로 시작하고 원래 계좌의 것을 고치지 않는다.

**결정 시점에서 다시 돌리기**(GRPO 그룹, 11.5와 11.9 순서 4). [Snapshot](../../../src/roboframework/backtest/allocation_run.py#Snapshot)은 결정 시점(그날 장 마감, 배분을 바꾸기 전)의 모의 계좌들과 계좌의 현금·보유·평가 가격·하한가로 못 판 주문·옮기는 중인 종목, 맡긴 비중, 하이퍼파라미터 값과 바꾼 날을 복사해 든다. 전략 객체와 시세는 함께 쓰고 복사하지 않는다. `day`는 결정한 날, `inputs`는 그때 규칙에 준 `AllocationInputs`다.

- `replay(decision: AllocationDecision) -> float`: 그 상태에서 결정 하나를 적용해 다음 결정 시점(5거래일 뒤, 기간 끝이면 거기까지)까지 다시 돌리고 날마다 `reward`의 합을 낸다. `AllocationDecision`이 아니면 `TypeError`다. 규칙의 결정(`rule.decide(snapshot.inputs)`)이든 정책이 뽑은 배분안(`AllocationDecision.from_shares`)이든 받는다. 처음 날의 매매(지금 보유에서 그 결정으로 옮기는 것)의 비용도 든다. 원래 결과와 다른 복사본은 바뀌지 않는다. 우리 매매가 가격을 바꾸지 않는다고 보므로, 원래 결정과 같은 결정을 다시 돌리면 원래 줄의 보상과 같다.
- 시가·종가·잠긴 종목과 전략의 통계량은 처음 계산한 것을 다시 쓴다(시세의 `origin`이 같다). 그래서 그룹의 둘째 결정부터는 전략의 결정과 자금 배분만 다시 돈다.
- 그룹을 프로세스 여럿에 나누는 일은 아직 하지 않는다([6.15.2](#6152-grpo-학습-고리)는 프로세스 하나로 돈다). 스냅숏은 시세를 담지 않으므로, 나눌 때는 프로세스마다 시세를 열고 같은 날까지 굴려 스냅숏을 만든 뒤 나눠 돌린다.

**시간 재기** [time_group](../../../src/roboframework/backtest/group_timing.py#time_group)`(source, *, days=60, group=18, universe=200, seed=0)`: 포트폴리오 셋(예측 상위 20, 저변동성 20, 시장 전체 200종목, 예측 기간 5일, 다섯 몫)을 마지막 60거래일 동안 함께 굴리고, 가운데 결정 시점에서 무작위 배분안 18개를 다시 돌린 시간을 잰다. 예측은 무작위다. `python -m roboframework.backtest.group_timing <시세 폴더>`로 실제 시세에서 잰다([main](../../../src/roboframework/backtest/group_timing.py#main)). 가짜 시세(2,800종목 × 400일, 10코어 Mac이 아닌 이 개발 컴퓨터)에서 그룹 하나는 약 1.6초, 포트폴리오·일 하나에 약 6밀리초였다. 시간의 대부분은 모의 계좌마다의 자금 배분과 평가, 전략의 결정이다.

#### 6.15.1 시장 상태와 놀람

결정 시점의 입력에 넣는 두 값이다([Portfolio.md 11.1](Portfolio.md#111-받는-것)). [roboframework.backtest.allocation_state](../../../src/roboframework/backtest/allocation_state.py)에 있다. 그날 장 마감까지의 값만 쓰고, 낼 수 없으면 `None`이다(규칙과 정책은 `None`을 "모름"으로 받는다).

**시장 상태** [measure_market_state](../../../src/roboframework/backtest/allocation_state.py#measure_market_state)`(data: PastMarketData, *, index="KOSPI200", volatility_days=20, trend_days=120, correlation_days=60, rank_size=200, rank_days=60) -> MarketState`. 그날은 `data.last_day`다.

| 값 | 계산 |
| --- | --- |
| `index_volatility` | 지수 `index`의 마지막 `volatility_days`(20)개 일수익률 `r`로 `√(252 ÷ n × Σ r²)`(연율). [장세 지표의 실현 변동성](Features.md#102-장세-지표)에서 로그를 씌우지 않은 값이다. |
| `trend` | [장기 추세](Features.md#102-장세-지표)와 같은 식: 지수의 마지막 `trend_days`(120)개 일수익률로, 그날 지수를 1로 두고 되짚은 `trend_days`일의 평균을 `A`, 일수익률의 표본 표준편차를 `σ`라 하면 `−ln(A) ÷ (σ × √trend_days)`(`= ln(I ÷ SMA(I)) ÷ (σ√days)`). `σ`가 0이면 `None` |
| `average_correlation` | [평균 상관](Features.md#102-장세-지표)과 같은 식: 순위 종목의 마지막 `correlation_days`(60)개 일수익률로 같은 비중 바구니의 분산에서 종목 쌍의 평균 상관을 되짚은 값 `(Var(바구니) − Σ(w σ_i)²) ÷ ((Σ w σ_i)² − Σ(w σ_i)²)`. 순위 종목은 그날 봉이 있는 종목 가운데 마지막 `rank_days`(60)일의 거래대금(종가 × 거래량, 빈 날은 0)의 합이 큰 `rank_size`(200)개(같으면 종목 코드 순)다. 그 기간에 하루라도 수익률이 없는 종목은 뺀다. 둘보다 적으면 `None` |

- 지수 수익률은 이웃한 두 거래일의 종가가 모두 있을 때만 있다. 필요한 날에 하나라도 없거나 그 지수가 저장소에 없으면(`MissingIndexError`) 지수의 두 값이 `None`이다. 자료가 모자라면(앞쪽의 날) 역시 `None`이다.
- 종목의 일수익률은 원주가와 주식 수 배율로 `종가_t × 배율_t ÷ 종가_{t−1} − 1`이다(분할을 건너도 이어짐).
- 장세 지표(통계량)는 실험의 종목군 위에서 날마다 계산하는 부품이라 백테스트의 결정 시점에 다시 부르지 않고, 같은 식을 여기서 직접 계산한다. 순위 종목을 고르는 법은 통계량의 순위 종목과 조금 다를 수 있다(잠정).

**놀람** [measure_surprise](../../../src/roboframework/backtest/allocation_state.py#measure_surprise)`(lines, predictions, *, horizon_days, days=20) -> tuple[float, float] | None`. 포트폴리오의 줄(결정 시점의 명세에 쓴 배우지 않은 줄)의 마지막 `days`(20)거래일마다 `net_return − 그 전날의 premium_per_day`를 구해 평균과 표본 표준편차를 낸다. 전날의 `premium_per_day`는 전날 줄의 `holdings`(종가의 비중)와 전날의 예측으로 [명세의 outlook](#613-포트폴리오의-날마다의-줄과-명세)과 같이 계산한다(담은 종목의 예측을 비중으로 평균해 H로 나눔). 전날의 예측이 없거나 예측이 있는 종목을 담지 않은 날은 뺀다. 남은 날이 둘보다 적거나 `predictions`가 없으면(예측을 쓰지 않는 포트폴리오) `None`이다. 상태로만 쓰고 보상이나 기준에는 쓰지 않는다(11.5).

#### 6.15.2 GRPO 학습 고리

[운용 층](Portfolio.md#11-운용-층)의 만드는 순서 4 가운데 backtest 몫이다(`Portfolio.md` [11.5](Portfolio.md#115-강화학습), 11.9, E723, E760). models의 [AllocationPolicy](Portfolio.md#1111-숫자-묶음과-정책의-코드)(`sample_group`, `update`, `begin_round`)와 위의 [run_allocation](#615-여러-포트폴리오를-함께-굴리기)의 결정 시점 스냅숏과 `replay`를 잇는다. [roboframework.backtest.allocation_training](../../../src/roboframework/backtest/allocation_training.py)에 있다. 정책은 PyTorch가 있어야 만들 수 있고, 이 모듈은 PyTorch 없이도 가져올 수 있다.

**학습** [train_allocation](../../../src/roboframework/backtest/allocation_training.py#train_allocation)`(*, data: PastMarketData, portfolios, policy, start, end, validation_start, validation_end, rounds, seed, initial_cash, cost_model, costs=None, skip_threshold=0.005, annualization=252, rebalance_days=5, settings_days=20, risk_aversion=2, benchmark=None, market_index="KOSPI200", episode_days=120, validation_starts=5, patience=10, history=(), on_round=None, fill=OPEN_FILL, reward_days=None, discount=1.0, baseline="B0", premium_per_day=0.0002, cash_range=None, reward_scale=1.0) -> tuple[TrainingRound, ...]`. 뒤의 여섯은 [6.15.3](#6153-장기-보상-기준값-후보와-진단)이고 기본값이면 아래 그대로다.

`fill`은 [체결 모델](#521-체결-모델)이다. `open`이 아니면 바퀴마다 씨앗을 `fill.seed`와 바퀴 번호로 새로 정해(같은 씨앗이면 같음) 에피소드를 굴리고, 그룹의 다시 돌리기도 그 씨앗을 쓴다. 바퀴마다 다른 체결 가격을 겪어 한 가격 경로에 맞춰 배우지 않게 한다. 검증은 받은 `fill` 그대로 굴린다(바퀴끼리 같은 가격으로 견줌).

학습 구간은 `start`부터 `end`까지, 검증 구간은 `validation_start`부터 `validation_end`까지다(E796). 둘 사이의 간격은 부르는 쪽이 둔다(`end < validation_start`가 아니면 `ValueError`). `data`는 `validation_end`까지 보이게 감싸 넘기고, 학습은 `end`까지만 본다. 바퀴 하나는 다음과 같다. 바퀴의 번호는 `history`(앞서 끝낸 바퀴들)의 다음부터다.

**검증 없이 정한 바퀴만큼 배우기**(I74, [6.15.4](#6154-두-구간-시험의-기간과-성적)). `validation_start`와 `validation_end`를 둘 다 `None`으로 주면 검증하지 않는다. 바퀴를 `rounds`번 그대로 돌고(`patience`로 멈추지 않음), 바퀴마다 `validation_reward`와 `validation_error`는 0, `is_best`는 참이라 마지막 바퀴의 정책이 결과다. `data`는 `end`까지 보이게 감싸 넘긴다. 하나만 `None`이면 `ValueError`다. 운용할 정책을 모든 구간으로 다시 배울 때 쓴다. 바퀴 수는 그 방법을 검증할 때 고른 값이다.

1. **에피소드.** 바퀴의 난수는 `seed`와 바퀴 번호로 정한다. 학습 구간 안에서 길이 `episode_days`(120)거래일의 연속한 기간을 고르게 무작위로 뽑는다(학습 구간이 그보다 짧으면 전체). 포트폴리오는 `max(2, ⌈n ÷ 2⌉)`개 이상 `n`개 이하(`n`이 1이면 1개)를 뽑아 순서를 섞는다(`Portfolio.md` 7절, 11.5의 6, E770). 하나만 뽑으면 "현금 대 그 하나"만 배워 학습이 흔들리기 때문이다(E768).
2. `policy.begin_round()`로 지금 정책을 KL의 기준 정책으로 삼는다.
3. 뽑은 포트폴리오들을 [run_allocation](#615-여러-포트폴리오를-함께-굴리기)과 같은 계좌로 에피소드의 첫날부터 끝날까지 굴린다. **결정 시점마다**:
   1. 그 시점의 [Snapshot](#615-여러-포트폴리오를-함께-굴리기)과 입력으로 `policy.sample_group(inputs, seed=…)`이 G개를 뽑는다. 씨앗은 `seed`, 바퀴, 결정 시점의 번호로 정한다.
   2. 뽑은 G개와 단순 규칙 둘(`EqualWeightRule()`, `InverseVolatilityRule()`, 현금 0, 하이퍼파라미터는 지금 값)의 결정을 각각 `snapshot.replay`로 다음 결정 시점까지 다시 돌려 보상의 합을 잰다.
   3. `GroupOutcome(samples, rewards, rule_rewards)`로 `policy.update([…])`를 부른다. **결정 시점마다 한 번 갱신한다**(그룹 하나마다 `steps`번 내림).
   4. 계좌는 **정책이 뽑은 G개 가운데 첫째**의 결정을 따라 다음 결정 시점으로 간다(11.5의 6).
4. **검증.** 갱신한 정책의 가장 그럴듯한 결정(`GrpoRule`, `most_likely`)으로 **모든** 포트폴리오를 검증 구간에서 굴린다. 시작 날은 검증 구간의 처음 `rebalance_days`일 안에서 고르게 고른 `validation_starts`(5)개(같은 날은 한 번)이고, 날마다 그 시작 날부터 `validation_end`까지 따로 굴린다. 굴림마다 [estimate_rewards](#615-여러-포트폴리오를-함께-굴리기)로 하루 보상의 평균과 묶음 오차(`rebalance_days`일 묶음)를 재고, **검증 보상**은 그 평균들의 평균, **검증 오차**는 오차들의 평균이다. 굴림들은 거의 같은 날들을 겹쳐 보므로 오차를 √K로 나누지 않는다.
5. **최선 고르기.** 첫 바퀴는 최선이다. 그 뒤 바퀴는 검증 보상이 **지금까지의 최선의 검증 보상 + 최선의 검증 오차보다 클 때만** 최선이 된다(`is_best`). 우연히 조금 나은 것으로 최선을 바꾸지 않기 위해서다.
6. [TrainingRound](../../../src/roboframework/backtest/allocation_training.py#TrainingRound)를 만들고 `on_round(round, policy)`를 부른다. 부르는 쪽은 `round.is_best`이면 그 정책을 최선으로 저장한다. 이어 가기 위해 마지막 정책도 저장한다.

- [TrainingRound](../../../src/roboframework/backtest/allocation_training.py#TrainingRound): `number`, `seed`, `start`·`end`(에피소드), `portfolios`(뽑은 이름, 섞은 순서), `decision_count`, 갱신마다의 `loss`, `kl`, `entropy`, `clipped_share`의 평균, `reward`(정책이 뽑은 모든 조합의 보상의 평균), `rule_reward`(규칙 둘의 보상의 평균), `path_reward`(따라간 계좌의 날마다 보상의 평균), `validation_reward`, `validation_error`, `is_best`, `seconds`. `to_document()`와 `from_document(…)`로 JSON에 적고 읽는다.
- **멈춤**: 최선이 `patience`(10)바퀴 동안 바뀌지 않으면(마지막 최선 뒤로 `patience`바퀴가 지나면) 멈춘다. `rounds`바퀴를 돌아도 멈춘다. [should_stop](../../../src/roboframework/backtest/allocation_training.py#should_stop)`(rounds, patience=10) -> bool`가 가르고, [best_round](../../../src/roboframework/backtest/allocation_training.py#best_round)`(rounds) -> TrainingRound | None`이 마지막 최선 바퀴를 낸다. 앞의 `reward − rule_reward`로 멈추던 것(R49)은 학습 구간 자신의 보상이라 과적합을 볼 수 없어(E795) 이것으로 바꿨다.
- **이어 가기**: 부르는 쪽이 저장한 마지막 바퀴의 정책을 `AllocationPolicy.from_files`로 읽어 `policy`로, 그때까지의 바퀴를 `history`로 넘기면 다음 바퀴부터 이어 간다. 최선은 `history`의 `is_best`로 이어진다. 바퀴의 난수는 `seed`와 번호로 정하므로 같은 바퀴는 같은 에피소드와 포트폴리오를 뽑는다. `history`의 바퀴의 `seed`가 받은 `seed`와 다르면 이어 가지 않고 `ValueError`다(E769). Adam의 상태는 저장하지 않으므로(models의 `from_files`), 이어 간 결과는 멈추지 않고 돈 결과와 조금 다를 수 있다.
- 같은 정책(같은 씨앗으로 만든 것), 같은 입력과 `seed`면 같은 결과다(CPU의 배정밀도).
- `rounds`, `episode_days`, `validation_starts`, `patience`가 1보다 작거나, `policy`가 `AllocationPolicy`가 아니거나, 학습 구간의 거래일이 둘보다 적거나, 검증 구간이 비면 `ValueError`나 `TypeError`다. 나머지 인자는 `run_allocation`과 같이 검사한다.
- 정책은 포트폴리오마다 같은 망을 쓰고 평균과 최댓값으로 묶으므로(Deep Sets, `Portfolio.md` 11.11), 셋으로 배운 정책을 다섯으로 굴려도 된다.
- 홀드아웃은 열지 않는다. 그룹을 프로세스 여럿에 나누는 일은 이번에 하지 않는다.
- `Portfolio.md` 11.5와 다른 점: 바퀴의 시작 날을 처음 `rebalance_days`일에서 고르던 것을 에피소드로, 일찍 멈춤을 검증 보상으로 바꿨다(E796).

#### 6.15.3 장기 보상, 기준값 후보와 진단

I74(E1007, E1009, E1015)의 backtest 몫이다. 결정 주기와 보상 기간을 나누고, 바퀴마다 조건을 바꿔 학습 자료를 늘리며, 시장 몫을 빼는 기준값 후보를 견주는 진단을 둔다. **기본값은 지금 동작 그대로다**(보상 기간을 주지 않으면 다음 결정 시점까지, 할인 1, 기준값 B0, 시작 금액 고정). 홀드아웃은 쓰지 않는다(E310).

**이어 굴리기** [Snapshot.rollout](../../../src/roboframework/backtest/allocation_run.py#Snapshot.rollout)`(decision, *, days=None, discount=1.0, follow=None) -> Rollout`.

- 결정 시점의 상태에서 `decision`을 처음 날에 적용하고 굴린다. `days`가 없으면 다음 결정 시점(`rebalance_days`거래일 뒤)까지이고 `replay`와 같다(`replay(decision)`은 `rollout(decision).reward`).
- `days = H`이면 H거래일을 굴리되 계좌의 마지막 날(학습이면 학습 구간의 끝)을 넘지 않는다. 그 사이 결정 시점(굴리기의 처음 날부터 센 번호가 `rebalance_days`의 배수인 날, `rebalance_days`가 1이면 날마다)에는 `follow`(학습에서는 그때의 정책의 `GrpoRule`)가 정한다. `follow`가 없으면 처음 결정을 그대로 둔다.
- 보상은 날마다 보상 `r_t`(t = 0부터)의 할인 합 `Σ γ^t r_t`(γ = `discount`, 0 초과 1 이하)다. γ가 1이면 `math.fsum`으로 더해 `replay`와 같은 값이다.
- [Rollout](../../../src/roboframework/backtest/allocation_run.py#Rollout): `reward`, `discount`, 날마다 `days`, `rewards`, `stock_shares`(그날 시가의 매매 뒤 계좌의 종목 비중 합 `w_t`. 시가로 잰 보유 ÷ (그것 + 현금)이고, 시가가 없는 종목은 앞의 값으로 잰다. 그날의 수익률이 들지 않아 `R_{m,t}`와 함께 움직이는 치우침이 없다), `market_returns`(그날 지수 `index_close`의 수익률 `R_{m,t}`), `risk_free`(그날의 하루 무위험 수익률 `f_t`), 처음 결정의 `cash`(정책이 정한 현금 비중).
- 계좌의 `run_days`는 이것을 위해 `follow`와 `shares`(날마다 시가의 매매 뒤 계좌의 종목 비중을 모을 목록)를 받는다. 둘 다 없으면 전과 같다.

**기준값 후보** [roboframework.backtest.allocation_baselines](../../../src/roboframework/backtest/allocation_baselines.py). `w_t`, `R_{m,t}`, `f_t`, `c_t`는 날마다의 값이고, 보상 기간이 여러 날이면 같은 할인으로 더한다(E1015 뒤 리드의 지시).

| 후보 | 조합 i의 어드밴티지 |
| --- | --- |
| `B0` | 지금 방식: `(r_i − 평균) ÷ 모표준편차`, 평균과 표준편차는 규칙 둘을 포함한 `G + 2`개로 잼, 표준편차가 0이면 모두 0([GroupOutcome.advantages](Portfolio.md#1111-숫자-묶음과-정책의-코드)와 같음) |
| `B1` | `r_i − 평균`(표준편차로 나누지 않음) |
| `B2` | `r_i − 자기를 뺀 G + 1개의 평균` |
| `B3` | 보상을 `Σ γ^t (r_t − w_t·(R_{m,t} − f_t − μ̂))`로 바꾼 뒤 B0. μ̂는 하루의 시장 초과수익의 기대값 `premium_per_day`(기본 [DEFAULT_PREMIUM_PER_DAY](../../../src/roboframework/backtest/allocation_baselines.py#DEFAULT_PREMIUM_PER_DAY) = 0.0002, 한 해 약 5%) |
| `B4_0.5`, `B4_1` | `Σ γ^t (r_t − λ·w_t·(R_{m,t} − f_t))`(λ = 0.5, 1) 뒤 B0. B3의 μ̂ = 0은 B4의 λ = 1과 같다. |
| `B5` | `Σ γ^t (r_t − (R_{m,t} − f_t))`(모두에게서 같은 값을 뺌) 뒤 B0. 점검용이고 B0과 같아야 한다. |
| `B6` | `Σ γ^t (r_t − w_t·(max(R_{m,t} − f_t, 0) − c_t))` 뒤 B0. `c_t`는 학습 구간의 첫날부터 t 전날까지의 `max(R_m − f, 0)`의 평균(그날 이후의 값을 쓰지 않음, 앞선 날이 없으면 0) |
| `B6_0` | B6에서 `c_t = 0`. 진단에서만 잰다. |
| `B3+B1`, `B4_0.5+B1`, `B4_1+B1`, `B6+B1`, `B6_0+B1` | 앞의 바꾼 보상(규칙 포함)에 B0 대신 B1(`group_mean`, 표준편차로 나누지 않음). 진단에서 잰다. 학습에서는 `baseline`과 `GrpoSettings.advantage = group_mean`을 함께 주면 같다. |

- 규칙 둘의 보상도 같은 식으로 바꿔 평균과 표준편차에 넣는다.
- B0~B2는 models가 `GroupOutcome`에 방식을 더하는 중이라(I74 → models) 그 전에는 여기서 같은 식으로 계산한다([group_advantages](../../../src/roboframework/backtest/allocation_baselines.py#group_advantages)`(rewards, rule_rewards, mode)`). 바꾼 보상은 [adjusted_reward](../../../src/roboframework/backtest/allocation_baselines.py#adjusted_reward)`(rollout, kind, *, premium_per_day, floors)`, 후보의 어드밴티지는 [baseline_advantages](../../../src/roboframework/backtest/allocation_baselines.py#baseline_advantages)`(kind, samples, rules, *, premium_per_day, floors)`, `c_t`는 [market_floors](../../../src/roboframework/backtest/allocation_baselines.py#market_floors)`(data, start, end) -> dict[date, float]`가 낸다. 후보 이름은 [BASELINES](../../../src/roboframework/backtest/allocation_baselines.py#BASELINES), 학습에 쓸 수 있는 보상 바꾸기는 [TRAINING_BASELINES](../../../src/roboframework/backtest/allocation_baselines.py#TRAINING_BASELINES)(`B0`, `B3`, `B4_0.5`, `B4_1`, `B6`)다. B1·B2는 보상을 바꾸지 않고 어드밴티지의 방식만 바꾸므로, 학습에서는 models의 `GrpoSettings.advantage`(`group_mean`, `leave_one_out`, [Portfolio.md 11.11](Portfolio.md#1111-숫자-묶음과-정책의-코드))로 고르고 보상 바꾸기(B3·B4·B6)와 함께 쓸 수 있다. 진단은 models와 같은 식을 여기서 계산한다.

**학습에 더한 값**([train_allocation](#6152-grpo-학습-고리)의 인자, 기본값은 지금 동작).

- `reward_days`(기본 `None`): 주면 그룹의 조합과 규칙 둘을 `rollout(days=reward_days, discount=discount, follow=GrpoRule(지금 정책))`으로 잰다. 이때 계좌는 에피소드의 날(`episode_days`)만 굴리고, 이어 굴리기는 에피소드 끝을 넘어 학습 구간 끝까지 갈 수 있다.
- 지금 방식(`reward_days`가 `None`)의 계좌는 시세가 보이는 학습 구간 끝까지의 날을 가지므로, 실제로는 에피소드의 첫날부터 **학습 구간 끝까지** 굴린다(`episode_days`는 시작 날을 뽑는 범위와 바퀴 기록의 `end`만 정함. I74에서 확인). 옛 결과를 바꾸지 않으려고 그대로 둔다.
- `discount`(기본 1), `baseline`(기본 `"B0"`), `premium_per_day`: 위와 같다. B0이 아니면 바꾼 보상을 `GroupOutcome`에 넘긴다(models가 B3·B4를 받는 방식, I74 → models).
- `reward_scale`(기본 1): 그룹의 모든 보상(조합과 규칙 둘)에 곱해 `GroupOutcome`에 넘기는 수(0보다 큼). B1·B2의 어드밴티지는 보상 단위라 작으므로(하루 보상이 0.001 안팎) 학습률에 맞게 키울 때 쓴다. B0은 곱해도 어드밴티지가 같다. 바퀴 기록의 `reward`, `rule_reward`는 곱하기 전의 값이다.
- `cash_range`(기본 `None`): `(낮은 값, 높은 값)`을 주면 바퀴마다 시작 금액을 그 범위에서 로그 균등으로 뽑아 원 단위로 내린다(씨앗과 바퀴 번호로 정해짐, 바퀴의 다른 뽑기와 따로인 난수). 시작 날과 체결 씨앗은 전부터 바퀴마다 바뀐다. backtest에는 주문 실패의 모형이 따로 없어, 실패의 씨앗은 체결 모델의 씨앗이 맡는다.
- 같은 그룹의 조합은 같은 스냅숏에서 굴리므로 같은 금액·날·체결 씨앗을 쓴다. 검증은 늘리지 않으며(받은 시작 금액, 시작 날들), 늘린 굴림을 검증 오차의 독립된 표본으로 세지 않는다.
- **계좌 크기의 뽑기**(I73, [Portfolio.md 11.12](Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫)): 정책의 `settings.starting_equity`가 있으면 바퀴마다 `settings.draw_starting_equity(바퀴의 씨앗)`의 금액으로 계좌와 모의 계좌를 시작한다. 바퀴의 씨앗은 학습의 씨앗과 바퀴 번호로 정하고 바퀴의 다른 뽑기와 따로여서, 이어 간 바퀴도 같은 금액이다. 그룹의 다시 돌리기는 그 계좌의 스냅숏에서 하므로 조합마다, 규칙 둘도 같은 금액과 보유에서 시작한다. `None`이면 아무것도 뽑지 않아 전과 바이트까지 같다. `cash_range`와 함께 주면 어느 금액인지 정할 수 없으므로 굴리기 전에 `ValueError`다. 검증과 시험은 이때도 받은 시작 금액으로 굴린다.

**계좌의 상태**(I73, models의 상태 판 2, [Portfolio.md 11.1](Portfolio.md#111-받는-것)). 규칙이 정책을 가졌고(`policy` 속성) 그 `settings.state_version`이 2면, 계좌는 결정 시점마다 `AllocationInputs`의 `equity`(장 마감 계좌의 총자산), `held_cash`(계좌에 실제로 든 현금 ÷ 총자산), `unbought`(계좌의 마지막 목표의 종목 비중 합 − 실제 종목 비중, 0 아래면 0)를 채운다. 그 밖의 규칙(판 1의 정책, 단순 규칙)에는 전처럼 `None`으로 두어 입력과 결정이 그대로다. 스냅숏은 마지막 목표도 저장해 다시 돌릴 때 같은 값을 낸다.

**진단** [roboframework.backtest.allocation_diagnosis](../../../src/roboframework/backtest/allocation_diagnosis.py). 정책을 얼려 두고(갱신하지 않음) 후보마다 학습 신호가 어떤지 잰다.

- [plan_episodes](../../../src/roboframework/backtest/allocation_diagnosis.py#plan_episodes)`(trading_days, *, start, end, count, seed, episode_days, cash_range, initial_cash) -> tuple[EpisodePlan, ...]`: 에피소드 k(1부터)마다 `씨앗, k`로 정한 난수로 학습 구간 안의 시작 날, 시작 금액(`cash_range`가 있으면 로그 균등, 없으면 `initial_cash`), 체결 씨앗을 뽑는다. [EpisodePlan](../../../src/roboframework/backtest/allocation_diagnosis.py#EpisodePlan): `number`, `start`, `last`(에피소드의 마지막 결정 날), `cash`, `fill_seed`.
- [diagnose_episode](../../../src/roboframework/backtest/allocation_diagnosis.py#diagnose_episode)`(*, data, portfolios, policy, plan, training_start, training_end, horizons, discount, seed, fill_kind, rebalance_days, …run_allocation의 값) -> dict`: 계좌를 `plan.start`부터 학습 구간 끝까지 만들고 정책의 가장 그럴듯한 결정으로 굴린다. `plan.last`까지의 결정 시점(`rebalance_days`마다. 1이면 날마다 정하는 학습의 신호를 잰다)마다 정책이 G개를 뽑고(씨앗은 `씨앗, k, 결정 번호`), 조합마다와 규칙 둘마다 `horizons`(기본 5, 20, 60)의 보상 기간마다 `rollout(follow=GrpoRule(정책))`을 한다. JSON으로 적을 값(`format_version`, `rebalance_days`, 결정 날마다 이름, 조합마다 `logits`와 현금 비중, 기간마다 [Rollout](#6153-장기-보상-기준값-후보와-진단)의 날마다 값과 `c_t`)을 낸다.
- **에피소드 기록의 판** [EPISODE_VERSION](../../../src/roboframework/backtest/allocation_diagnosis.py#EPISODE_VERSION) = 2. 판 1은 `w_t`가 장 마감 비중이었다. 파일의 값이 바뀌면 판을 올리고, 요청의 ID에도 넣어 옛 파일과 한 폴더에 섞이지 않게 한다. 요약은 판이 다른 에피소드를 함께 받으면 `ValueError`다.
- [summarize_diagnosis](../../../src/roboframework/backtest/allocation_diagnosis.py#summarize_diagnosis)`(episodes, *, premium_per_day) -> dict`: 후보마다(위 표의 모든 이름), 보상 기간마다 셋을 잰다.
  - `snr`(경사의 신호 대 잡음): 결정마다 출력 공간의 경사 `g = (1/G) Σ A_i (z_i − z̄)`(z는 조합의 `logits`, 포트폴리오 이름과 현금마다)를 낸다. 같은 날의 결정들은 먼저 평균한다(에피소드가 같은 날을 겹쳐 보거나 늘린 굴림이 있어도 한 표본). **겹치는 보상 기간을 독립 표본으로 세지 않도록**, 날의 차례(에피소드의 결정 날과 이어 굴린 날을 모두 모은 거래일 순서)로 보상 기간 H거래일씩 묶어 묶음마다 평균한다. 이웃한 묶음은 보상 기간이 겹쳐 서로 기대므로(겹친 합이면 상관 약 1/4), 오차는 묶음 평균의 분산에 바로 이웃한 묶음끼리의 공분산을 더한 값(바틀렛 가중, 지연 1)으로 잰다. 자리마다 `|평균| ÷ √(그 값 ÷ 묶음 수)`를 내고 그 가운데값이다. 묶음이 [LEAST_BLOCKS](../../../src/roboframework/backtest/allocation_diagnosis.py#LEAST_BLOCKS)(4)보다 적은 자리는 빼고, 모두 빠지면 `None`이다. 신호가 없으면 결정 주기와 보상 기간에 관계없이 `|t|`의 가운데값(약 0.67) 근처다(고치기 전에는 겹침을 세지 않아 √(H ÷ 결정 주기)만큼 커졌다). 다만 이 약 0.67은 묶음이 많을 때의 값이다. 묶음이 적으면 오차를 적은 수로 재는 탓에 신호가 없어도 커져서, 묶음이 4~10개면 0.8~1.05까지 나온다(평가에서 잰 값, 30개면 약 0.68). 그래서 요약은 자리마다 묶음 수 `block_count`(`{자리: 수}`)와 **신호 없는 기준값** `null_snr`(`{median, p95, draws}`)을 `snr` 곁에 함께 낸다. 기준값은 같은 날과 같은 결정 수, 같은 묶음(같은 자리들)에 결정마다 표준정규 난수를 넣어(그날 결정 k개의 평균은 표준편차 1/√k) 같은 `snr`을 [NULL_DRAWS](../../../src/roboframework/backtest/allocation_diagnosis.py#NULL_DRAWS)(200)번 잰 가운데값과 95% 자리다. 씨앗은 [NULL_SEED](../../../src/roboframework/backtest/allocation_diagnosis.py#NULL_SEED)와 보상 기간으로 정해 같은 에피소드면 같은 값이고, 날과 결정 수만 보므로 보상 기간마다 한 번 재어 후보끼리 같다. `snr`은 `null_snr`의 `median`과 견주고, `p95`를 넘어야 신호가 있다고 읽는다. 다만 기준값은 결정마다 독립인 난수로 재므로, 실제 경사 자체가 날끼리 겹치거나 자리끼리 함께 움직이면 기준값이 조금 낮게 나올 수 있다(평가에서 잰 최악의 경우 신호가 없어도 `p95`를 넘는 비율이 5%가 아니라 5.4~8.8%). 그래서 `p95`를 겨우 넘는 값은 신호로 읽지 않는다. 에피소드 파일과 그 판(`EPISODE_VERSION`)은 바뀌지 않으므로 이미 쓴 에피소드로 `summarize-diagnosis`만 다시 돌리면 이 값들이 나온다. 망의 숫자에 대한 경사가 아니라 정책의 평균이 움직일 쪽의 경사다(models에 경사를 내는 공개 함수가 없어서, 잠정).
  - `market_sign_share`: 조합마다 `A_i`의 부호가 `(w_i − w̄)·M`(w는 1 − 현금 비중, M은 기간의 `Σ γ^t (R_{m,t} − f_t)`)의 부호와 같은 비율(둘 다 0이 아닌 것만). 1에 가까우면 어드밴티지가 시장의 오르내림을 따른다.
  - `flips`: 보상 기간의 쌍(예: `5-20`)마다 같은 조합의 어드밴티지 부호가 바뀐 비율(둘 다 0이 아닌 것만).
  - `episode_version`, `rebalance_days`(에피소드들의 결정 주기 목록), `decision_count`, `day_count`도 낸다.
- 같은 씨앗과 계획이면 같은 결과다. 에피소드는 서로 따로이므로 어느 프로세스에서 돌려도 같다(나누기와 이어 가기는 [Experiments.md 5.5](Experiments.md#55-운용-시도)).

#### 6.15.4 두 구간 시험의 기간과 성적

강화학습 운용 정책 하나를 학습 구간의 **앞**(2020년)과 **뒤**(잠근 최근 구간) 두 곳에서 시험할 때의 기간, 예측이 배운 날의 검사, 구간마다의 성적이다(I74). [roboframework.backtest.policy_periods](../../../src/roboframework/backtest/policy_periods.py)에 있다. 시험과 운용할 정책을 만드는 순서는 [Experiments.md 5.5.1](Experiments.md#551-두-구간-시험과-운용할-정책)이다.

**기간** [plan_policy_periods](../../../src/roboframework/backtest/policy_periods.py#plan_policy_periods)`(trading_days, *, split, horizon_days, reward_days, validation_days, least_training_days, early_reason=None) -> PolicyPeriods`

- **앞 시험 구간**은 [EARLY_TEST_START](../../../src/roboframework/backtest/policy_periods.py#EARLY_TEST_START)(2020-01-02)부터 [EARLY_TEST_END](../../../src/roboframework/backtest/policy_periods.py#EARLY_TEST_END)(2020-12-30)까지의 거래일이다.
- **간격** `g = max(20, horizon_days + reward_days)`거래일이다. 예측 기간과 보상 기간을 합친 것 이상이라, 2020년의 결정이 낳은 수익과 정답이 학습 구간의 날에 걸치지 않는다(`reward_days`가 0이면 보상은 다음 결정까지라 `horizon_days`만 본다).
- **학습 구간**은 앞 시험 구간의 마지막 날에서 `g`일을 띄운 다음 날부터, 검증 구간 앞에 다시 `g`일을 띄운 날까지다. **검증 구간**은 열린 구간의 끝(`split.open_end`, 2026Q4에는 2024-07-08)에서 끝나는 `validation_days`일이다. 그래서 정책의 학습, 검증, 고르기는 모두 2021년 이후 열린 구간 안이고 2020년의 계좌 결과와 간격의 날을 보지 않는다. 학습과 검증은 [train_allocation](#6152-grpo-학습-고리)이 계좌를 에피소드와 검증의 시작 날부터 굴리므로, 그 앞의 날은 시장의 통계량(그날 이미 알던 값)으로만 쓰인다.
- **뒤 시험 구간**은 홀드아웃(`split.holdout_start`부터 `split.holdout_end`까지)이다. 지금의 [잠금](#7-홀드아웃-잠금)을 그대로 쓴다.
- 시험마다 계좌는 시험 구간 첫날보다 [WARMUP_DAYS](../../../src/roboframework/backtest/policy_periods.py#WARMUP_DAYS)(60)거래일 앞에서 굴리기 시작해 명세 역사를 쌓고, 성적은 시험 구간의 줄로만 잰다. `PolicyPeriods.early_run`과 `late_run`이 그 굴리는 기간이다.
- **앞쪽 자료가 없을 때.** `early_reason`(예: [check_early_days](#441-2020년-앞의-날)가 멈춘 까닭)을 주거나, 2020-01-02 앞에 `WARMUP_DAYS`일의 거래일이 없으면 앞 시험은 하지 않는다. `early_test`와 `early_run`은 `None`이고 `early_reason`에 까닭을 적는다. 학습 구간은 앞 시험이 있을 때와 같다(뒤 시험의 결과가 같은 정책의 것이 되게).
- 2020년의 거래일이 없거나, 학습 구간이 `least_training_days`일보다 짧거나, 홀드아웃의 날이 거래일에 없으면 무엇이 모자란지 적은 `ValueError`다.
- [PolicyPeriods](../../../src/roboframework/backtest/policy_periods.py#PolicyPeriods): `early_test`, `early_run`, `early_reason`, `early_cutoff`(2019년의 마지막 거래일. 앞 시험이 없으면 `None`), `gap_days`, `training`, `validation`, `late_test`, `late_run`(모두 양 끝 포함 `(date, date)`). `to_document()`는 날짜를 ISO 글로 적은 `dict`다.

**예측이 배운 날의 검사.** 둘 다 어기면 [LearnedTooLate](../../../src/roboframework/backtest/policy_periods.py#LearnedTooLate)(`ValueError`)이고 처음 어긴 날과 그 모델의 학습 마지막 날을 적는다. `model_days`는 [ForwardPredictions](#63-run_walk_forward)의 것(예측한 날마다 그 예측을 낸 모델의 학습 마지막 날)이다.

- [require_learned_before](../../../src/roboframework/backtest/policy_periods.py#require_learned_before)`(model_days, days, cutoff)`: `days`의 모든 날에 예측이 있고, 그 모델의 학습 마지막 날이 `cutoff` 이하여야 한다. 앞 시험의 예측은 `cutoff`가 `early_cutoff`라, 2019년까지의 자료로만 배운 모델이어야 한다. 학습 함수는 학습 마지막 날까지의 시세만 받고 정답이 그날까지 나온 날만 배우므로([6.3](#63-run_walk_forward)), 학습 마지막 날이 2019년이면 2020년의 시세는 보지 않았다.
- [require_walk_forward](../../../src/roboframework/backtest/policy_periods.py#require_walk_forward)`(model_days, trading_days, answer_days, days=None)`: `days`(없으면 `model_days`의 모든 날)의 날마다 예측이 있고, 학습 마지막 날의 번호 + `answer_days` ≤ 그날의 번호여야 한다. 그날 앞의 자료로만 배운 워크포워드 예측이고 [명세 역사](#615-여러-포트폴리오를-함께-굴리기)의 배우지 않은 줄의 조건과 같다. 학습에 넣는 예측과 모든 구간으로 다시 배울 때의 예측이 이것을 지난다.

**구간의 성적** [period_performance](../../../src/roboframework/backtest/policy_periods.py#period_performance)`(lines, *, index_closes, start, end, regime_days=20) -> dict`

- `lines`는 이름마다 계좌의 줄([AccountLine](#615-여러-포트폴리오를-함께-굴리기))이다. `start`부터 `end`까지의 줄만 쓴다. 이름마다 `total_return`(곱한 수익률 − 1), `mean_daily_return`, `max_drawdown`(가장 큰 하락, 0 이하), `calm`과 `turbulent`(그 날들의 `mean_daily_return`과 `days`)를 낸다.
- 견줄 것을 함께 낸다. `kospi200`은 `index_closes`(KOSPI200 종가)의 날마다의 수익률이고, `cash`는 첫 이름의 줄의 무위험 수익률(`risk_free`)이다. 똑같이 나누기는 부르는 쪽이 `EqualWeightRule`의 줄을 `lines`에 넣는다.
- **평온한 때와 거친 때.** 날마다 그 전날까지의 `regime_days`일 KOSPI200 로그 수익률의 표준편차를 재고, 구간 안의 그 값의 가운데값보다 크면 거친 때, 아니면 평온한 때다. 그날 이미 알던 값으로만 나눈다. 앞의 종가가 모자라 잴 수 없는 날은 어느 쪽에도 넣지 않고 `regimes.unknown_days`로 센다. `regimes`에는 `threshold`, `calm_days`, `turbulent_days`, `unknown_days`가 있다.
- 줄이 없거나 날이 어긋나면(이름마다 날이 다름) `ValueError`다.

**지수 예측은 쓰지 않는다.** 공개된 지수 예측 모델이 모두 기준(5거래일 평균과 늘 0%)을 넘지 못했으므로(M10-T2) 정책 입력과 기준값에 지수 예측을 넣지 않는다. 지수의 예측이 필요한 자리는 늘 0%로 두므로, max(지수 예측, 무위험)처럼 쓰는 자리는 무위험 수익률이 된다. 지금 기준값 후보([6.15.3](#6153-장기-보상-기준값-후보와-진단))는 지나간 실제 값만 쓰므로 바뀌는 것이 없다.

### 6.16 1층의 견줄 대상

1층 후보를 견주는 대상(Experiments.md 9.5) 가운데 예측이 아닌 다섯을 [PredictionTable](#64-predictiontable)로 만든다(M10-T3 단계 4). 후보와 같은 매매 정책(상위 `holding_count`종목, 몫으로 나눈 매매), 같은 비용, 같은 날로 돌리려고 예측 표의 모양으로 둔다. 예측만 다르다. [roboframework.backtest.baselines](../../../src/roboframework/backtest/baselines.py)에 있다. [6.8 견줄 기준](#68-견줄-기준)은 순위 옆에 적는 참고이고, 이것은 1층 관문 2의 ④에 쓴다.

| 이름 | 날마다의 순서(앞일수록 먼저 산다) |
| --- | --- |
| `baseline:constant_rank` | 표의 날 가운데 기본 종목군이 처음 비지 않은 날(보통 첫날)의 60거래일 거래대금이 큰 순. 그날 뒤로는 바꾸지 않는다(늘 같은 순위). 그날의 종목 가운데 그 뒤의 날에 상장된(그날 시세에 행이 있는) 종목만 남으므로 종목 수는 폐지로만 준다. 첫날에 없던 종목은 들지 않는다. |
| `baseline:momentum` | 6개월 모멘텀(최근 한 달을 뺀 `momentum`)이 높은 순 |
| `baseline:reversal` | 1개월 수익률이 낮은 순(단기 되돌림) |
| `baseline:low_volatility` | 60거래일 변동성이 낮은 순 |
| `baseline:trading_value` | 60거래일 거래대금이 큰 순 |

- **표의 값은 그날의 순위(1, 2, …, 종목 수)다.** 가장 먼저 살 종목이 가장 큰 값이다. 같으면 종목 코드 순서다. 매매 정책(`TopEqualWeightPolicy`)은 값이 0보다 큰 종목만 사므로(예측한 초과수익이 없으면 현금, E261, E267) 통계량을 그대로나 부호만 바꿔 넣으면 낮은 변동성은 한 종목도 사지 않고, 모멘텀은 내리는 시장에서 대부분 현금이 된다. **후보는 예측이 음수면 현금을 들 수 있지만 견줄 대상은 늘 상위 `holding_count`종목을 산다.** 견줄 대상은 그 순서의 종목을 고르는 힘을 재려는 것이고, 현금을 드는 판단은 예측의 몫이기 때문이다. 그래서 후보가 견줄 대상을 이기는 데에는 내리는 때에 현금을 든 몫도 든다.

- [baseline_tables](../../../src/roboframework/backtest/baselines.py#baseline_tables)`(data, days, *, horizon_days) -> dict[str, PredictionTable]`: 키가 위의 이름([BASELINE_NAMES](../../../src/roboframework/backtest/baselines.py#BASELINE_NAMES)의 차례)이고, 표의 `prediction_name`은 후보와 같은 정책이 읽도록 `horizon_days`의 예측 대상 이름(`risk_premium_name`)이다. 이른 날부터인 거래일 `days`(빈 것, 늘지 않는 것, 거래일이 아닌 날은 `ValueError`)마다 [기본 종목군](#69-기본-종목군과-겹치는-비율)(`BASE_UNIVERSE`, `BASE_FEATURES`)의 통계량의 순위로 다섯 표를 만든다. 시세는 `days`의 마지막 날까지만 읽고, 그날의 값은 그날까지의 시세로만 정한다(앞날을 보지 않음). 기본 종목군이 빈 날은 빈 매핑이다. 같은 시세와 같은 날이면 늘 같은 표다.
- 기간을 가리지 않는다. 고르기 구간(열린 구간), 확인 구간(2016~2019), 잠근 시험에 똑같이 쓴다. 날을 고르는 것과 그 날의 시세를 여는 것은 부르는 쪽이 한다. 확인과 잠근 시험에서 돌리는 일은 확인 명령(Experiments.md 9.9의 단계 5)과 잠근 시험(단계 6)이 한다.
- [run_baselines](../../../src/roboframework/backtest/baselines.py#run_baselines)`(*, data, as_of, start, horizon_days, settings) -> dict[str, PredictionRun]`: 고르기 구간에서 `start`부터 열린 구간의 끝까지의 모든 거래일에, 워크포워드의 첫 구간처럼 `start`에 물려받을 몫마다의 고르는 날을 앞에 더해 다섯 표를 만들어 [run_predictions](#63-run_walk_forward)로 돌린다. 열린 구간 밖의 시세는 읽지 않는다.
- 2020-01-02 앞의 날의 성적은 가짜 시세로만 시험한다. 실제 자료로 확인 구간의 성적을 내는 것은 확인 명령뿐이다(Experiments.md 9.2).

### 6.17 관문의 값을 재는 실행

1층의 확인(Experiments.md 9.13)과 잠근 시험의 관문 판정(7.4)이 함께 쓰는 실행이다(M10-T3 단계 5·6). 판정은 하지 않고 값만 낸다. [roboframework.backtest.gate_measure](../../../src/roboframework/backtest/gate_measure.py)에 있다. 관문 1의 값을 보는 명령(Experiments.md 9.14)도 `measure_table`과 배율을 쓴다.

- [predict_table](../../../src/roboframework/backtest/gate_measure.py#predict_table)`(model, data, days)`: 저장 모델로 날을 이른 날부터 예측한 [표](#64-predictiontable). 값은 모델의 예측 그대로라 음수면 그날 현금이다(후보와 시도 33은 현금을 들 수 있다. 견줄 대상과 다른 점은 6.16).
- [period_days](../../../src/roboframework/backtest/gate_measure.py#period_days)`(data, start, end, *, horizon_days, settings)`: 표에 적을 날. 워크포워드의 첫 구간처럼 첫날에 물려받을 고르는 날을 앞에 더한다.
- [future_returns](../../../src/roboframework/backtest/gate_measure.py#future_returns)`(data, experiment, table, *, start, end, answer_end)`: 정답이 `answer_end` 안에서 나오는 날의 정답. 잠근 시험은 홀드아웃의 마지막 날, 견딤은 학습 첫날의 앞날을 준다.
- [daily_ic](../../../src/roboframework/backtest/gate_measure.py#daily_ic), [estimate_null_scale](../../../src/roboframework/backtest/gate_measure.py#estimate_null_scale)`(table, returns, *, lag, count=NULL_SCALE_COUNT, seed=0)`: 날마다의 IC와, 알파 검사와 같은 방법의 가짜 예측 배율(예측의 이웃한 날의 닮음 ρ로 만든 가짜 예측 [NULL_SCALE_COUNT](../../../src/roboframework/backtest/gate_measure.py#NULL_SCALE_COUNT)개의 깎은 t값의 제곱평균의 제곱근).
- [measure_table](../../../src/roboframework/backtest/gate_measure.py#measure_table)`(data, table, *, horizon_days, settings, start, end, returns=None, null_scale=None, fills=None) -> GateMeasure`: 연구 설정의 체결 씨앗마다 몫으로 나눠 돈다. `fills`를 주면 그 체결 모델들로 돈다. [GateMeasure](../../../src/roboframework/backtest/gate_measure.py#GateMeasure)는 씨앗마다의 날마다 수익, 기준 바구니의 날마다 수익, 씨앗마다의 한 해 비용, 날마다의 IC, 배율, 첫 씨앗의 결과다. `returns_document()`가 날마다의 수익 파일의 값이다.
- [measure_strategies](../../../src/roboframework/backtest/gate_measure.py#measure_strategies)`(data, strategies, *, settings, start, end, initial_cash=None, skip_threshold=None, …) -> GateMeasure`: 몫들의 전략을 그대로 받아 같은 값을 낸다. `measure_table`이 이것을 쓰고, 2층의 확인([Experiments.md 9.17](Experiments.md#917-2층의-확인-명령))이 포트폴리오 전략과 견줄 기준을 돌린다. 현금과 건너뛰기를 주지 않으면 연구 설정의 것이다.
- [measure_account](../../../src/roboframework/backtest/gate_measure.py#measure_account)`(data, portfolios, rule, *, settings, start, end, rebalance_days, watch=None) -> `[AccountMeasure](../../../src/roboframework/backtest/gate_measure.py#AccountMeasure): 여러 포트폴리오를 [한 계좌](#615-여러-포트폴리오를-함께-굴리기)에서 [OUR_ACCOUNT_CASH](../../../src/roboframework/backtest/gate_measure.py#OUR_ACCOUNT_CASH)(1,000만 원)로 씨앗마다 돌린 것과, `watch`의 포트폴리오가 사지 못한 몫(Portfolio.md 12.1의 식)의 씨앗 평균이다.
- [market_adjusted](../../../src/roboframework/backtest/gate_measure.py#market_adjusted): 바구니로 회귀한 시장 몫을 뺀 날마다의 수익(시도 33과 견주는 날마다 차이에 쓴다).
- [index_returns](../../../src/roboframework/backtest/gate_measure.py#index_returns)`(result)`: 백테스트 기록의 지수 값(배당을 뺀 코스피)으로 잰 날마다 지수 수익률. [excess_mean](../../../src/roboframework/backtest/gate_measure.py#excess_mean)`(measure)`: 씨앗 평균의 날마다 수익 − 지수 수익률([3.6](#36-채택-전략과의-상관)의 `x_t`). 관문 1의 명령이 시도끼리의 상관을 잰다.
- [check_delistings](../../../src/roboframework/backtest/gate_measure.py#check_delistings)` -> DelistingCheck`: Experiments.md 9.6의 표. 폐지는 시세의 마지막 날 앞에서 행이 끝나고 다시 나오지 않은 것이고, 이것은 평가에만 쓴다.
  - 정리매매 안의 매수: 폐지 전 마지막 [LIQUIDATION_BARS](../../../src/roboframework/backtest/gate_measure.py#LIQUIDATION_BARS)(7)봉 안에 산 것. 손익은 `수량 × (마지막 거래 종가 − 산 날 종가)`로 어림한다(R71이 0으로 센 것은 마지막 값 0). 전체 손익은 `마지막 총자산 − 처음 총자산 + 총비용`이다.
  - 다음 가격이 없는 정답: 마지막 거래 뒤 40거래일을 넘게 정지된 채 끝난 종목의 정답 가운데, 정답의 날이 마지막 거래와 행의 끝 사이에 든 줄을 −100%로 바꾼 날마다의 IC와 바꾼 줄의 수.
  - 수정주가가 없는 종목의 몫: 시세의 `missing_adjusted`가 구간 안에 가진 (종목, 날)의 수 ÷ (200 × 날 수). 거래대금 상위 200에 들었을지 보지 않고 모두 세므로 실제보다 크게 잰다(보수적).
  - 버린 마지막 봉의 몫: `unpriced_day`가 있는 폐지 보유의 값 ÷ 그날 총자산의 가장 큰 값. 자른 뜀의 수.
- 시간과 메모리: 표 하나를 4년(약 1,000거래일)에서 씨앗 다섯으로 돌리면 백테스트 다섯 번이다. 예측은 모델마다 지금 워크포워드의 예측과 비슷하게 15~20분이다.

### 6.18 통계량끼리의 순위 상관

[roboframework.backtest.feature_correlation](../../../src/roboframework/backtest/feature_correlation.py)에 있다. 두 통계량이 거의 같은 것을 재는지 본다. 쓰는 곳은 [에이전트가 읽는 1단계의 값](Experiments.md#915-에이전트가-읽는-1단계의-값)이다.

- [correlatable_features](../../../src/roboframework/backtest/feature_correlation.py#correlatable_features): 종목마다 숫자 하나인 통계량만 열 이름으로 고른다. 시장 공통, 흐름(시퀀스), 학습 자료로 맞추는 통계량은 뺀다. [에이전트의 코드가 계산한 숫자](#619-에이전트의-코드가-계산한-열)도 든다.
- [measure_feature_correlations](../../../src/roboframework/backtest/feature_correlation.py#measure_feature_correlations)`(data, features, *, start, end, known=(), tool_columns=None)`: `start`부터 `end`까지 [CORRELATION_STEP](../../../src/roboframework/backtest/feature_correlation.py#CORRELATION_STEP)(5)거래일마다 [기본 종목군](#69-기본-종목군과-겹치는-비율) 안에서 순위 상관을 재고 평균한다. 5일마다 재는 것은 이웃한 날의 순위가 거의 같아서다. 통계량을 하나씩 계산하므로 한 통계량이 빈 종목이 다른 짝에서 빠지지 않는다. `known`의 짝은 다시 재지 않는다. 자료(지수 종가, 시세 밖의 입력)가 없는 통계량과 잴 날이 없는 짝은 뺀다. `end` 뒤의 시세는 읽지 않는다.

### 6.19 에이전트의 코드가 계산한 열

에이전트가 짠 코드는 격리된 상자에서만 돌고, 여기서는 그 값의 [열 파일](Features.md#131-열-파일)만 읽는다([EngineAgents.md 19.7](EngineAgents.md#197-합격한-부품으로-실제-계산하기)). 받는 것은 연구의 계산 셋뿐이다. 폴더와 기록은 [실험 실행기](Experiments.md#59-에이전트의-코드가-계산한-열)가 맡는다.

**받는 곳.** [run_screening](#614-알파-검사의-기간과-입력), [run_walk_forward](#63-run_walk_forward), [measure_feature_correlations](#618-통계량끼리의-순위-상관)의 `tool_columns`(SHA-256마다의 열)다. [predict_days](#64-predictiontable)는 받은 것을 그대로 넘긴다. 열을 읽지 않는 통계량뿐이면 결과가 바이트까지 앞과 같다.

**빠뜨리면 멈춘다.** [require_tool_columns](../../../src/roboframework/backtest/predictions.py#require_tool_columns)가 시세를 읽기 앞에 모든 열이 있고 머리가 설정값과 같은지 보고, 아니면 `ToolColumnError`를 낸다. 이 오류는 `ValueError`라, 계산할 수 없는 통계량을 건너뛰는 자리에서 그 통계량만 조용히 빠질 수 있다. 그래서 그런 자리의 앞에서 본다.

| 자리 | 열이 없거나 다름 | 열은 맞는데 물은 날이나 종목이 없음 |
| --- | --- | --- |
| 실험의 통계량, 검사의 후보 | 멈춘다 | 멈춘다 |
| 검사의 비교용 알파 | 멈춘다 | 그 알파만 `reference_errors`에 까닭을 적고 경고를 낸다 |
| 통계량끼리의 상관 | 멈춘다 | 멈춘다 |

비교용 알파만 다른 까닭: 약한 알파 풀에는 앞 분기의 열이 남는다. 실행기가 [같은 열쇠의 가장 새 파일](Experiments.md#59-에이전트의-코드가-계산한-열)로 바꾸지만, 날을 아직 잇지 않은 열에는 새 날이 없다. 그때 멈추면 열이 하나라도 풀에 든 뒤로는 모든 검사가 영영 멈춘다. 계산하지 못한 비교용 알파는 지금처럼 검사 기록과 판정의 `uncomputed_references`에 이름이 남는다.

**열에 있어야 할 날.** 시세의 첫 거래일부터 열린 구간의 끝까지면 모자라지 않는다. 실험의 첫 학습일은 통계량의 창이 차기 앞일 수 있으므로, 창이 차지 않은 날도 값을 비운 채 담는다. 그런 날을 빼면 실험이 `ToolColumnError`로 실패한다.

**알파 검사는 흐름을 받지 않는다.** 검사는 종목마다의 숫자 하나로 순위를 매기므로 `tool_column`만 받고, 흐름인 `tool_path`는 그 까닭과 함께 `ValueError`다. 흐름은 실험의 통계량으로만 쓴다.

**매매와 확인은 거절한다.** 실제 매매와 확인은 에이전트의 코드를 쓰지 않는다. [refuse_tool_columns](../../../src/roboframework/backtest/predictions.py#refuse_tool_columns)`(experiment, use)`가 열을 읽는 실험이면 `ValueError`를 낸다. `train_final_model`(모델 저장), `make_live_targets`(매일의 목표), `predict_forward`(홀드아웃 뒤의 예측. 이 둘은 모든 날로 다시 배우기도 한다), [predict_table](#617-관문의-값을-재는-실행)(확인과 잠근 시험), [HoldoutEvaluator](#72-잠금-평가)의 `evaluate`가 **시세를 읽고 장부에 적기 앞에** 부른다. 명령은 그 앞에서 한 번 더 거절한다([Experiments.md 5.9](Experiments.md#59-에이전트의-코드가-계산한-열)).

시험은 [experiments/test_tool_columns](../../../tests/unit/roboframework/experiments/test_tool_columns.py)에 있다.

### 6.20 시세 밖의 입력이 빈 비율

[알파 검사](#614-알파-검사의-기간과-입력) 앞에 입력마다 값이 얼마나 비어 있는지 잰다([Features.md 11.5](Features.md#115-시험의-차례)의 3). [roboframework.backtest.input_gaps](../../../src/roboframework/backtest/input_gaps.py)에 있고, 부르는 명령은 [실험 실행기](Experiments.md#541-새-자료의-입력이-빈-비율)에 있다. 앞으로의 수익률을 계산하지 않고, 저장된 자료를 읽기만 한다.

[measure_input_gaps](../../../src/roboframework/backtest/input_gaps.py#measure_input_gaps)`(data_dir, start, end, *, inputs=MEASURED_INPUTS, accept_survivors_only=False, on_progress=None) -> InputGaps`

- **입력.** [MEASURED_INPUTS](../../../src/roboframework/backtest/input_gaps.py#MEASURED_INPUTS): 막은 입력(공매도)을 뺀 일곱. 그래서 공매도 금지 구간은 까닭에 나오지 않는다.
- **종목군.** 날마다의 [기본 종목군](#69-기본-종목군과-겹치는-비율)(`find_base_universes`, 거래대금 상위 200종목)이다. 검사의 종목군은 알파를 계산할 수 없는 종목을 건너뛰고 다음 종목으로 200을 채우므로, 여기서는 알파를 넣지 않고 고른다. 넣으면 빈 종목이 재기 앞에 빠진다. 창이 모자라 종목군이 없는 날은 재지 않고 `days_without_universe`에 적는다.
- **새 상장.** 새로 상장한 종목은 기본 지표(6개월 모멘텀)를 셈할 수 있을 때까지 종목군에 없으므로, 상장 직후의 빈값은 세지 않는다. 검사도 같다.
- **증권그룹을 모르는 주식**은 [시세](#44-storeddailymarketdata)에서 빠져 종목군에 들 수 없다. 비율에 들지 않으므로 종목을 `unknown_groups`에 따로 적는다.
- **값.** 검사와 같은 [PastMarketData.daily_series](#43-pastmarketdata)`(external=[이름])`가 준 그날의 값이 `None`이면 빈 것이다. 늦춤, 거래정지, 폐지, 정한 시각에 알던 판의 규칙을 여기서 다시 셈하지 않는다. 메모리를 줄이려고 해마다, 입력마다, 그해 종목군에 든 적이 있는 종목만 읽는다. 자리마다의 값이 `count`와 다른 종목에 매이지 않으므로 한 번에 읽은 것과 같다.
- **날.** `start`가 2020-01-02부터면 그 앞의 시세를 읽지 않는다(검사와 같다). 그래서 2020년 앞쪽은 창이 차지 않아 종목군이 없다. 더 앞이면 [2020년 앞의 날](#441-2020년-앞의-날)의 조건을 따른다.
- **비율.** 날마다 `빈 종목 수 ÷ 그날 종목군의 수`이고, 기간과 해의 값은 그 비율의 평균이다.

**까닭** [GapReason](../../../src/roboframework/backtest/input_gaps.py#GapReason). 빈 자리마다 위에서부터 먼저 맞는 것 하나다. 기준일은 쓰는 날에서 늦춤만큼 앞의 거래일이다.

| 까닭 | 뜻 |
| --- | --- |
| `before_start` | 기준일이 시세의 첫날이나 자료의 첫날(2016-01-04)보다 앞 |
| `halted` | 기준일에 그 종목의 거래가 없었다(거래정지) |
| `late` | 줄과 값이 있지만 정한 시각 뒤에 왔다(날마다 모은 구간만) |
| `empty_value` | 줄은 있는데 공급원이 그 칸을 비웠다 |
| `not_collected` | 줄이 없고, 그 기준일을 아직 묻지 않았다(받은 기간 밖). 없는지 모른다 |
| `no_row_ever` | 물었는데 그 종목의 줄이 자료에 한 번도 없다 |
| `missing_day` | 물었는데 그날의 줄만 없다 |

- 어느 것도 0으로 보지 않는다. 대차에 줄이 없는 종목도 "잔고 0"이 아니라 빈값이다.
- 까닭은 비율이 정해진 뒤에 `FlowStore.read_table`과 받은 기간(`FlowProgressLog`)으로만 가른다. 비율을 바꾸지 않는다. `no_row_ever`는 재는 기간 밖의 줄까지 본다.
- 결과: [InputGaps](../../../src/roboframework/backtest/input_gaps.py#InputGaps)(`universe_sizes`, `days_without_universe`, `inputs`, `early_data`, `unknown_groups`), 입력마다 [InputGap](../../../src/roboframework/backtest/input_gaps.py#InputGap)(`total`, `years`, `days`, `without_any_row`: 줄이 한 번도 없던 종목), [GapShare](../../../src/roboframework/backtest/input_gaps.py#GapShare)(`share`, `reasons`: 더하면 `share`).
- **시간과 메모리.** 지어낸 자료(2,700종목, 2016-01-04~2026-12-18, 입력 일곱)로 137초, 가장 많이 쓴 메모리 2.3GB였다.
- 기간이 거꾸로거나, 시세가 없거나, 잴 날이 하나도 없거나, 한 번도 모으지 않은 자료의 입력이면 `ValueError`다. 모으지 않은 자료는 시세를 읽기 앞에 본다.

## 7. 홀드아웃 잠금

[roboframework.backtest.holdout](../../../src/roboframework/backtest/holdout.py)에 있다. 평가는 사용자가 고른 것만 하고, 분기마다 모두 합쳐 3번까지다(E310).

### 7.1 시도 장부

[HoldoutLedger](../../../src/roboframework/backtest/holdout.py#HoldoutLedger)`(directory, *, limit: int)`는 잠금 평가의 시도를 파일로 남긴다. 폴더의 위치는 부르는 쪽이 주며, 진화와 에이전트가 쓸 수 없는 곳이어야 한다. `limit`은 분기마다의 상한이다.

- 시도 하나가 `<폴더>/<분기>/<실험 ID>.json` 파일 하나다(분기의 예: `2026Q4`. 시작한 한국 날짜로 정한다). 같은 실험은 한 분기에 한 번만 평가한다. 경계의 날짜 대신 분기를 쓰므로, 시세의 첫날을 바꾸거나 마지막 며칠을 빼 경계를 조금 옮겨도 다시 평가할 수 없다. 모델의 이름, 버전, 씨앗은 보지 않는다(I33).
- `begin(attempt: HoldoutAttempt) -> None`: 시도를 적는다. 이미 있으면 [HoldoutAlreadyUsedError](../../../src/roboframework/backtest/holdout.py#HoldoutAlreadyUsedError), 그 분기의 시도가 `limit`만큼 있으면 [HoldoutLimitError](../../../src/roboframework/backtest/holdout.py#HoldoutLimitError)다. 세기와 적기 사이에 다른 프로세스가 끼어들지 못하게 폴더의 잠금 파일(`flock`)을 쥐고 한다.
- `require_open(attempt) -> None`: 적지 않고, 지금 `begin`하면 거부될지(같은 실험이 있거나 상한)만 보고 같은 오류를 낸다. 오래 걸리는 준비(예: [두 구간 시험](Experiments.md#551-두-구간-시험과-운용할-정책)의 학습) 앞에서 쓴다. 보는 것과 적는 것 사이에 다른 프로세스가 끼어들 수 있으므로 `begin`이 다시 본다.
- `finish(attempt) -> None`: 시작한 시도에 결과를 적는다. 시작하지 않았거나 이미 끝났으면 `ValueError`다. 쓰기는 [write_atomically](Data.md#3-파일)를 쓴다.
- `count() -> int`: 전체 시도 횟수. 실패하거나 멈춘 시도, 읽을 수 없는 파일도 센다. 프로그램을 다시 켜도 남는다.
- `attempts() -> tuple[HoldoutAttempt, ...]`: 모든 기록을 시작한 순서로 준다. 읽을 수 없는 파일이 있으면 `StorageError`다.
- `find(experiment_id) -> tuple[HoldoutAttempt, ...]`: 이 ID의 모든 분기의 기록을 시작한 순서로 준다. 읽을 수 없으면 `StorageError`다. [2층의 잠근 시험](Experiments.md#918-2층의-잠근-시험과-비용-견딤)이 분기가 바뀌어도 한 번만 시험하는 데 쓴다. 2층은 `experiment_id`에 2층 후보의 ID를 적는다.
- `readable_attempts() -> tuple[tuple[HoldoutAttempt, ...], int]`: 읽을 수 있는 기록을 시작한 순서로, 읽을 수 없는 파일의 수와 함께 준다. 보기만 하는 [모델 관리 자료](Experiments.md#57-모델-관리-화면이-읽을-자료)가 쓴다. 평가를 시작하는 쪽은 상한을 지키도록 `count()`와 `attempts()`를 쓴다.
- [HoldoutAttempt](../../../src/roboframework/backtest/holdout.py#HoldoutAttempt): `experiment_id`, `model_name`, `model_version`(사람이 알아보기 위한 값), `split`, `started_at`(시간대 있음), `passed: bool | None`, `metrics: PerformanceMetrics | None`, `error: str | None`. 끝나지 않은 시도는 뒤의 셋이 모두 `None`이고, 평가한 시도는 `passed`와 `metrics`만, 실패한 시도는 `error`만 있다.

### 7.2 잠금 평가

[HoldoutEvaluator](../../../src/roboframework/backtest/holdout.py#HoldoutEvaluator)는 믿을 수 있는 쪽이 만들고, 진화에는 `open_data`와 평가 결과만 준다. 인자는 모두 키워드 전용이다.

| 인자 | 뜻 |
| --- | --- |
| `data`, `settings` | 전체 시세와 [연구 설정](#65-researchsettings) |
| `directory` | [시도 장부](#71-시도-장부)의 폴더 |
| `judge` | `Callable[[PerformanceMetrics], bool]`. 합격 판정 기준. 기본값이 없다(합격선은 M6). |
| `report` | `Callable[[HoldoutAttempt, BacktestResult], None]`. 사용자에게 보여 줄 자세한 결과를 받아 보관한다. 기본값이 없다. 같은 실험은 다시 평가할 수 없어, 이때 남기지 않은 날짜별 결과는 되살릴 수 없기 때문이다. |
| `clock` | 지금 시각. 기본값 `None`이면 UTC 지금이다. |
| `load_data` | `Callable[[], DailyMarketData] \| None`. 주면 평가를 [새 프로세스](#73-새-프로세스에서-평가하기)에서 하고, 그 프로세스가 이것으로 시세를 연다. 기본값 `None`이면 지금처럼 이 프로세스에서 한다. |

- 경계는 만들 때의 시각(한국 날짜)으로 직접 정한다. 부르는 쪽이 지난 분기의 경계를 넘겨 그 분기의 상한을 피하지 못하게 하기 위해서다. 만든 뒤 분기가 바뀌면 평가하지 않고 `ValueError`다.
- `open_data`: 열린 구간의 마지막 날까지의 `PastMarketData`. 그 뒤 날을 요청하면 `LockedDataError`다.
- `evaluate(folder) -> HoldoutVerdict`: 저장한 [실험 모델](Models.md#116-저장-형식)을 홀드아웃에서 한 번 실행한다.
  1. 폴더를 읽는다. 깨졌으면 `ModelFileError`다. 실험 ID는 그 안의 실험에서 다시 계산한다. 매매할 수 없거나, W + A가 간격보다 길거나, 예측의 크기를 맞추는지가 [연구 설정](#65-researchsettings)과 다르거나, 모델이 열린 구간 뒤의 자료로 학습했으면 `ValueError`다. 여기까지는 시도로 세지 않는다.
  2. 장부에 시도를 먼저 적는다. 실행하다 멈춰도 다시 평가하지 못하게 하기 위해서다.
  3. 홀드아웃의 날을 이른 날부터 한 번씩 예측해 [표](#64-predictiontable)에 다 적고, 그 표로 백테스트한 뒤 `judge`로 판정한다. 홀드아웃 첫날에 물려받을, 몫마다 마지막으로 고르는 날도 먼저 예측한다. 매매는 워크포워드와 같이 몫으로 나눈다. 체결은 연구 설정의 첫 [체결 모델](#521-체결-모델)(`fills()[0]`) 하나로 한다. 판정 기준(M6)이 정해지면 씨앗 여럿의 평균으로 바꿀지 정한다.
  4. 장부에 합격 여부와 지표를 적고 `report`를 부른다.
- [HoldoutVerdict](../../../src/roboframework/backtest/holdout.py#HoldoutVerdict): `passed: bool`, `metrics: PerformanceMetrics`(전체 기간의 요약 지표), `attempt_count: int`(지금까지의 전체 시도 횟수). 날짜별 값과 매매는 넣지 않는다.
- 모델이나 `judge`에서 `SystemExit`처럼 `Exception`이 아닌 예외(`BaseException`)가 나와도 실패로 본다. `KeyboardInterrupt`만 다르다.
- 실행이나 판정이 실패하면 장부에 오류를 적고 [HoldoutEvaluationError](../../../src/roboframework/backtest/holdout.py#HoldoutEvaluationError)를 낸다. 예외에는 원래 오류의 타입, 메시지, 원래 예외를 달지 않는다. 모델이 만든 오류로 잠긴 시세가 새지 않게 하기 위해서다. 사용자는 장부에서 오류를 본다. 실패한 시도도 한 번으로 친다. `judge`의 결과가 `bool`이 아닌 것도 실패다.
- `KeyboardInterrupt`는 사용자가 멈춘 것일 수 있으므로 멈추게 둔다. 다만 모델도 잠긴 시세를 담아 낼 수 있으므로, 메시지와 원래 예외가 없는 새 `KeyboardInterrupt`를 낸다. 장부에는 끝나지 않은 시도로 남고 같은 실험은 다시 평가할 수 없다.
- 설정값을 조금 바꾼 실험은 다른 실험이라 ID로 막지 못하고, 분기마다의 상한과 전체 시도 횟수로 다룬다.
- 평가하는 동안 모델은 잠긴 시세의 통계량을 본다. 그래서 모델이 기억하거나 출력한 것이 진화로 돌아가지 않게, 믿을 수 없는 모델은 진화와 따로 격리해 평가해야 한다.

### 7.3 새 프로세스에서 평가하기

트리와 CNN을 한 프로세스에서 이어 평가하면 프로그램이 죽을 수 있고(E425), 그러면 분기에 세 번뿐인 기회(E310) 하나를 잃는다. 그래서 평가를 모델마다 새 프로세스에서 한다(I49). 실험 실행기가 시도를 돌리는 방법([실험 실행기 설계 5.1](Experiments.md#51-실험-하나-돌리기))을 따른다.

- `HoldoutEvaluator`를 `load_data`와 함께 만든다. `load_data`는 새 프로세스로 넘길 수 있어야 하므로 모듈의 함수나 `functools.partial`(예: `partial(StoredDailyMarketData, data_dir, end=today)`)이다. 넘길 수 없거나 부를 수 없으면 **만들 때** `TypeError`다. 시도를 적은 뒤에 알면 기회 하나를 잃기 때문이다.
- `evaluate(folder)`의 순서는 [7.2](#72-잠금-평가)와 같다. 폴더와 모델의 검사는 부른 쪽에서 하고(시도로 세지 않음), 장부에 시도를 적은 뒤 3만 새 프로세스(`spawn`)에서 한다. 그 프로세스는 `load_data`로 시세를 열고 폴더에서 모델을 새로 읽어, 부른 쪽이 정한 경계(`split`)로 홀드아웃을 예측하고 백테스트한다. 시세는 지금처럼 `PastMarketData`로 `holdout_end`까지만 보인다. 합격 판정(`judge`)과 `report`는 부른 쪽에서 한다. 부른 쪽은 검사를 마친 모델을 버려, 학습 라이브러리를 두 프로세스에 함께 들지 않게 한다.
- 결과(`BacktestResult`)는 프로세스 사이로 넘긴다. 읽기 전용 매핑은 dict로 바꿔 보내고 되돌린다(`copyreg`). 값은 이 프로세스에서 계산한 것과 같다.
- **새 프로세스가 오류를 내면** 오류의 종류와 메시지를 글로만 보낸다. 부른 쪽은 그 글을 장부에 적고 원래 예외를 달지 않은 `HoldoutEvaluationError`를 낸다(7.2의 실패와 같다).
- **새 프로세스가 결과 없이 죽으면**(메모리 부족, 강제 종료) 부른 쪽은 살아서 `the evaluation process ended without a result, exit code N`을 장부에 적고 `HoldoutEvaluationError`를 낸다.
- **죽거나 오류를 낸 평가도 기회 하나로 센다.** 시도는 3 앞에서 이미 적었으므로 횟수에 들고, 같은 실험은 그 분기에 다시 평가할 수 없다. 죽기 전에 모델이 잠긴 시세를 얼마나 보았는지 알 수 없고, 다시 하게 두면 좋은 결과가 나올 때까지 되풀이하는 길이 생기기 때문이다. 그래서 새 프로세스는 기회를 지키는 것이 아니라 **부른 쪽이 죽어 다른 실험의 평가나 장부의 기록까지 잃는 것**을 막는다.
- 사용자가 멈추면(`KeyboardInterrupt`) 새 프로세스를 끝내고, 7.2처럼 메시지 없는 `KeyboardInterrupt`를 낸다. 장부에는 끝나지 않은 시도로 남는다. 부른 쪽이 다른 까닭으로 끝나면 새 프로세스도 스스로 끝난다.
- 실제 시세 폴더와 학습 라이브러리로 새 프로세스를 띄워야 하므로 테스트는 실험 실행기의 테스트 폴더에 둔다: [experiments/test_holdout_process](../../../tests/unit/roboframework/experiments/test_holdout_process.py)(같은 결과, 오류, 죽음, 넘길 수 없는 시세 함수).

### 7.4 관문의 값으로 판정하기

1층 관문 4(Experiments.md 9.3)를 위해 `HoldoutEvaluator`에 `judge_measure`를 더했다(M10-T3 단계 6). 주지 않으면 지금과 똑같다(장부의 쓰기도 바이트까지 같다).

- `judge_measure: Callable[[GateMeasure], tuple[bool, Mapping]]`: 주면 실행이 첫 씨앗 하나가 아니라 [6.17](#617-관문의-값을-재는-실행)의 `measure_table`로 씨앗마다 돌고, 정답(홀드아웃의 마지막 날 안에서 나오는 것만)으로 날마다의 IC와 가짜 예측 배율을 잰다. 합격은 `judge_measure`가 돌려준 첫 값이고 `judge`는 부르지 않는다. 둘째 값(관문의 값)은 시도의 `measures`로 장부에 적는다. 1층은 Experiments.md 9.13의 `holdout_gate_judge`를 준다. `metrics`는 지금처럼 첫 씨앗의 지표다.
- **날마다의 수익 파일.** 판정한 뒤, 장부에 결과를 적기 **전에** [write_returns](../../../src/roboframework/backtest/holdout.py#write_returns)로 `<폴더>/<분기>/`[RETURNS_FOLDER](../../../src/roboframework/backtest/holdout.py#RETURNS_FOLDER)`/<실험 ID>.json`을 원자적으로 쓴다(`returns_path(attempt)`). 장부의 시도를 세는 곳(`<분기>/*.json`) 밖이라 횟수에 들지 않는다. 그 사이에 죽으면 시도는 끝나지 않은 채 남아 한 번으로 세고 다시 평가할 수 없다. 파일이 있으면 관문 5는 그 파일로 재고, 없으면 관문 5를 잴 수 없어 지나지 못한다. 이미 있는 파일은 덮어쓰지 않는다. [read_returns](../../../src/roboframework/backtest/holdout.py#read_returns)가 읽는다(없으면 `None`, 깨졌으면 `StorageError`).
- **옛 기록.** `HoldoutAttempt.measures`(JSON 매핑이나 `None`)가 늘었다. 판 2의 옛 파일은 `measures` 키가 없어 `None`으로 그대로 읽는다. `measures`가 없는 시도는 키를 쓰지 않는다.

## 8. 계산 정밀도

금액은 정밀도 60자리의 `Decimal` 문맥에서 계산한다. [자금 배분](Allocation.md#43-계산-순서)과 같다. 묶인 보유 때문에 비중을 다시 계산할 때만 비중을 소수 20자리로 내린다. 합을 정확히 1로 맞추기 위해서다.

**모의 계좌의 평가 캐시**(E750, [Native.md 9.3](Native.md#93-python-쪽에서-먼저-할-일)). 실행기의 계좌(`runner._Portfolio`)는 총자산(`equity()`)과 보유 비중(`weights()`)을 상태가 바뀔 때만 다시 센다. 같은 상태에서 포트폴리오·일마다 수십 번 불리기 때문이다.

- 상태는 현금, 보유 주식 수, 평가 가격이다. 셋 가운데 하나라도 바뀌면(매매, 배율 적용, 평가 가격 표시, 현금이나 보유·평가 가격의 사전을 통째로 바꿈) 캐시를 비운다. 사전의 값은 계좌의 메서드로만 바꾸고 밖에서 고치지 않는다.
- 값은 부른 쪽 문맥의 정밀도와 반올림으로 더하고 나눈다(`_step`은 기본 28자리, `trade` 안은 60자리). 그래서 캐시는 (정밀도, 반올림)마다 따로 두고, 캐시가 없을 때와 자리와 지수까지 같은 값을 준다.
- `weights()`는 캐시의 복사본을 준다.

## 9. 아직 정하지 않은 것

- 믿을 수 없는 코드의 격리: 잠긴 구간의 파일을 주지 않는 일은 격리 실행 구성 요소가 맡는다.
- 지표와 작은 종목군 검사의 합격선: M6에서 정한다.
- 분봉 단위 실행: [11. 분봉 단타 실행 뼈대](#11-분봉-단타-실행-뼈대)에 정규장 필터·미래 정보 차단·장 마감 강제 청산 뼈대를 두었다(M7-T3). 호가 차이와 체결 한도, 배당, 상장폐지 손실은 남아 있다.

## 10. 테스트

단위 테스트는 [엔진 설계의 테스트](Engine.md#4-테스트) 배치를 따른다. 가짜 시세와 가짜 전략은 [conftest](../../../tests/unit/roboframework/backtest/conftest.py)에 모아 함께 쓴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [backtest/test_metrics](../../../tests/unit/roboframework/backtest/test_metrics.py) | [3. 성과 지표](#3-성과-지표): 손으로 계산한 지표 값, CAGR·Sharpe·최대 하락률의 empyrical-reloaded 검산, 거래 없음·변동 없음·하루뿐인 경우, 연도별 표의 시작 값, 초과수익과 상관, 비용을 빼기 전 수익과 한 해 비용, 잘못된 입력 |
| [backtest/test_market_data](../../../tests/unit/roboframework/backtest/test_market_data.py) | [4. 시세 입력](#4-시세-입력): 거래가 없는 봉 거부, 배율 추정, 늦은 날 막기, 원본 값 검사, 한 번만 읽기와 보관한 값이 미래를 보여 주지 않음, 시가·고가·저가를 달라고 할 때만 넣기, 금리의 잠금 |
| [backtest/test_stored_data](../../../tests/unit/roboframework/backtest/test_stored_data.py) | [4.4 StoredDailyMarketData](#44-storeddailymarketdata): 저장소에서 채운 값, 거래정지를 건넌 분할, 종목 고르기, 빠진 지수·원주가·수정주가, 빠지거나 오래된 금리, 고가가 종가보다 낮게 바뀐 파일, 실행기와 잇기, `next_listed_day`와 `last_traded_day`(행이 끝난 종목, 다시 나온 종목, 수정주가가 없어 버린 봉의 날을 넣음) |
| [backtest/test_stored_columns](../../../tests/unit/roboframework/backtest/test_stored_columns.py) | [4.4](#44-storeddailymarketdata)의 열로 읽기(I60): 봉으로 읽던 길(`read_bars`로 종목마다, 상장주식수는 달마다, `Bar`를 검사하며 만듦)을 시험 안에 두고, 지어낸 자료 세 벌(상장과 폐지, 거래정지, 2020년 앞의 빈 상장주식수, 분할, 수정주가가 빠진 날, 리츠와 그룹을 모르는 종목, ETF)로 시작 날 셋에서 날마다의 `quotes`가 `repr`까지(종목 차례 포함) 같음, `missing_adjusted`, `unknown_groups`, `next_listed_day`, `last_traded_day`가 같음, `history_rows`로 채운 통계량 입력이 `quotes`로 채운 것과 같음, 종목을 거르는 감싼 시세가 행도 거름, 거래일에 없는 날의 행(2020년 뒤와 앞)은 `StorageError` |
| [backtest/test_early_days](../../../tests/unit/roboframework/backtest/test_early_days.py) | [4.4.1 2020년 앞의 날](#441-2020년-앞의-날): 기본은 2020-01-02 앞을 주지 않고 `early_days` 없이 이른 `start`는 `ValueError`, 2020-01-02부터면 켜도 표시가 없음, 채우기 표시가 없으면 알고 쓰겠다고 해도 멈춤, 살아남은 종목뿐이면 멈추고 알고 쓰면 표시를 남김, 다 채웠으면 살아남은 종목뿐이 아니라는 표시, 앞쪽은 원주가의 행으로 상장을 보고 폐지 종목은 그 뒤로 없음, 앞쪽 분할을 가격 비율로 찾음, 채운 첫날보다 이른 `start`는 멈춤; [4.4](#44-storeddailymarketdata): 지수(KOSPI, KOSPI200)와 금리를 2016년부터 채워도 기본 시세의 거래일·지수·금리와 지수를 쓰는 특징값·목표가 같음 |
| [backtest/test_runner](../../../tests/unit/roboframework/backtest/test_runner.py) | [5. 일 단위 실행기](#5-일-단위-실행기): 다음 날 시가 체결과 비용, 미래 시세가 앞 결과를 바꾸지 않음, 분할·병합, 거래정지, 정한 날에만 매매하기, 작은 종목군, 잘못된 입력, 날마다의 비용 모델(`on(day)`)과 비율 모델의 결과가 종류가 생기기 전과 같음, 한국투자증권 모델에서 해가 바뀌는 날 매도 세율이 바뀜·시장 정보 없는 주식·ETF 매도세 0 |
| [backtest/test_delisting](../../../tests/unit/roboframework/backtest/test_delisting.py) | [5.2.2 상장폐지된 보유](#522-상장폐지된-보유): 정리매매로 끝남, 짧은 정지 뒤 끝남, 긴 정지 뒤 0(40과 41의 경계, 버린 봉의 날부터 셈), 감자 뒤 정리매매가 이익이 되지 않음, 시세의 끝(실행 끝이 아니라 받은 시세의 끝), 다시 나타남과 그 수, 앞날을 바꿔도 행이 끝난 날까지의 결정과 기록이 같음, 버린 마지막 봉을 드러냄, 긴 정지 뒤 다섯 배 넘게 뛴 보유를 자름(파는 값과 평가 모두, 다섯 배 이하는 그대로), 몫 여럿과 운용 층의 굴리기에서도 같음, 폐지 종목이 없으면 요약에 키가 없음, 기본 구현과 `PastMarketData`의 두 메서드 |
| [backtest/test_price_limits](../../../tests/unit/roboframework/backtest/test_price_limits.py) | [5.2의 잠긴 날](#52-run_backtest): 예측 대상과 같은 판단(경계와 분할), 상한가에 못 사고 팔 수는 있음, 하한가에 못 팔고 팔 수 있는 첫날 팖, 일부만 줄이는 주문과 분할, 새 결정이 이김, 거래정지가 이어진 경우, 묶인 종목이 있을 때의 나머지, 줄이느라 생긴 매도는 남기지 않음, 몫과 견줄 기준과 바구니, 막힌 횟수 |
| [backtest/test_fills](../../../tests/unit/roboframework/backtest/test_fills.py) | [5.2.1 체결 모델](#521-체결-모델): 뽑은 가격이 저가~고가 안의 원 단위이고 같은 씨앗이면 같음, 삼각·균등 분포의 평균, 잠긴 날과 저가·고가가 없는 봉은 시가, 씨앗 여럿의 평균과 표본 표준편차, `open`은 지금 결과와 같음, 같은 씨앗이면 같은 실행이고 거래 금액이 저가~고가 안, 돈이 모자라면 사는 수량을 줄이고 현금이 음수가 되지 않음, 몫으로 나눠도 같은 모델, [연구 설정](#65-researchsettings)의 체결 값(`open`이면 앞의 글과 같음, 다른 모델은 `id`에 듦) |
| [backtest/test_model_strategy](../../../tests/unit/roboframework/backtest/test_model_strategy.py) | [5.5 ModelStrategy](#55-modelstrategy), [6.4 PredictionTable](#64-predictiontable): 고르는 날의 예측 전체를 넘김, 고르는 날과 매매하는 날, 빈 날과 빠진 날, 지문, 잘못된 입력 |
| [backtest/test_tranches](../../../tests/unit/roboframework/backtest/test_tranches.py) | [5.6 몫으로 나눈 매매](#56-몫으로-나눈-매매): 고르는 날, 한 몫만 바뀜, 몫마다 따로 돌린 것의 합과 같음, 한 몫이면 나누지 않은 것과 같음, 첫날, 나누어떨어지지 않는 돈, 예측 기간마다의 몫의 수, 20일 실험의 결과가 전과 같음 |
| [backtest/test_validation](../../../tests/unit/roboframework/backtest/test_validation.py) | [6.3 run_walk_forward](#63-run_walk_forward): 이어서 실행한 결과와 구간, 홀드아웃을 읽지 않음, 학습의 정답이 처음 예측하는 날보다 앞에서 끝남, 본 값을 기억하는 모델이 이득을 보지 못함, 뒤의 시세와 금리를 바꿔도 같은 예측, 검증 길이만 다른 실험의 같은 비교 기간, 매매할 수 없는 예측 대상, 시가·고가·저가를 쓰는 식 열 개로 끝까지 돌기, 예측의 크기를 맞춘 실험의 값과 기울기, 다음 날 시가에서 재는 1일과 5일 예측, 예측 표만으로 실행하기, 배율이 0인 구간에는 기울기가 없음, 마지막 모델, 잘못된 설정, 체결 씨앗 여럿의 평균(순위 값)과 퍼짐, 나머지는 첫 씨앗의 실행 |
| [backtest/test_live_targets](../../../tests/unit/roboframework/backtest/test_live_targets.py) | [6.3](#63-run_walk_forward)의 그날의 목표 비중: 결정하는 날 뒤의 시세가 바뀌어도 결과가 같음(미래 정보 차단), 몫마다의 고르는 날과 오늘 고르는 몫, 계좌의 목표가 몫의 평균이고 합이 1 이하, 거래일이 아닌 날·짧은 시세·매매할 수 없는 대상 거부 |
| [backtest/test_forward_predictions](../../../tests/unit/roboframework/backtest/test_forward_predictions.py) | [6.3](#63-run_walk_forward)의 홀드아웃 뒤의 워크포워드 예측: 날마다의 학습 마지막 날이 A일 이상 앞이고 구간 경계가 `first`로 정해짐, 마지막 날을 늘려도 앞의 예측이 같음, 모델 폴더를 다시 씀, 짧은 시세·틀린 주기 거부 |
| [backtest/test_research](../../../tests/unit/roboframework/backtest/test_research.py) | [6.5 ResearchSettings](#65-researchsettings): 글로 바꾸고 되돌리기, ID, 크기를 맞출 구조, 틀린 값, 비용 모델의 종류(비율은 판 3과 옛 ID 그대로, `kis`는 판 4와 다른 ID, 저장할 수 없는 모델 거부, 전략에 줄 비율) |
| [backtest/test_comparison](../../../tests/unit/roboframework/backtest/test_comparison.py) | [6.7 시장 영향을 뺀 성과](#67-시장-영향을-뺀-성과): 손으로 계산한 바구니와 회귀, 거래대금 상위 200개, 우연의 기준 값, 시장이 오를 때·그대로일 때·내릴 때 난수로 고른 실험이 기준을 넘는 비율 |
| [backtest/test_references](../../../tests/unit/roboframework/backtest/test_references.py) | [6.8 견줄 기준](#68-견줄-기준): 같은 종목을 같은 비용으로 직접 산 것과 같음, KOSPI의 성과 |
| [backtest/test_base_universe](../../../tests/unit/roboframework/backtest/test_base_universe.py) | [6.9 기본 종목군과 겹치는 비율](#69-기본-종목군과-겹치는-비율): 손으로 센 비율, 2%의 경계, 기본 실험이면 1 |
| [backtest/test_kelly](../../../tests/unit/roboframework/backtest/test_kelly.py) | [6.10 켈리 참고 범위](#610-켈리-참고-범위): 손으로 계산한 범위, 위쪽 한도와 0, 자르기 전의 값과 잴 수 없는 때(표본이 적음, 위험이 0에 가까움), 값이 터무니없어도 백테스트가 같음, 거래정지와 상장 전, 그날 뒤의 시세를 바꿔도 같음, 실제 비중과 나란히 적기, 크기를 맞추지 않는 실험이면 없음 |
| [backtest/test_combination](../../../tests/unit/roboframework/backtest/test_combination.py) | [6.11 예측 합치기](#611-예측-합치기): 손으로 계산한 순서와 값, 순위 평균이 같으면 점수도 정확히 같음, 순위가 높아도 값이 0 이하면 사지 않음, 순서대로 추리기, 다른 종목군과 날, 견준 값, 바뀐 실제, 잘못된 입력 |
| [backtest/test_halted_runs](../../../tests/unit/roboframework/backtest/test_halted_runs.py) | [5.7](#57-portfoliomodelstrategy)의 `halted`: 5·19·45거래일의 정지를 몫 하나 날마다와 몫 다섯의 겹친 일정으로 돌려([TestShortHalt](../../../tests/unit/roboframework/backtest/test_halted_runs.py#TestShortHalt)) 새 후보는 풀린 날 팔고 다시 사지 않고 앞 전략은 그대로임, 정지 중의 액면분할, 정지 뒤 폐지는 앞 규칙 그대로 |
| [backtest/test_portfolio_run](../../../tests/unit/roboframework/backtest/test_portfolio_run.py) | [5.1](#51-strategy)의 `HoldingStrategy`와 계좌, [5.7 PortfolioModelStrategy](#57-portfoliomodelstrategy), [6.12 전략 견주기](#612-전략-견주기), [6.13 줄과 명세](#613-포트폴리오의-날마다의-줄과-명세): 전략이 밝힌 통계량을 고르는 날까지로 계산함과 크기 비례 전략, 종가의 비중과 그대로 둘 종목, 다음 결정까지 두는 표시, 막힌 걸음의 표시, 틀린 결정, 옛 정책을 감싸도 결과가 같음, 비용 기준과 몫마다의 표시, 순서 점수와 시장 전체, 빈 날, 쓰지 않음(`skip`), 지금 정책의 결과가 워크포워드와 같음, 옛 20일 실험의 값이 그대로, 손으로 계산한 명세 값과 묶음 오차, 잘못된 입력, 전략 견주기의 체결 씨앗 여럿, 전략 G의 베타를 지수 종가로 계산함과 창이 차지 않은 견주기의 거부([TestLowBeta](../../../tests/unit/roboframework/backtest/test_portfolio_run.py#TestLowBeta)), 전략 D의 일수익률 흐름을 바꾸지 않고 넘김과 창(273일)이 차지 않은 견주기의 거부([TestMinimumVariance](../../../tests/unit/roboframework/backtest/test_portfolio_run.py#TestMinimumVariance)), C가 몫 하나로 날마다 돎([test_slow_trade_runs_as_one_daily_tranche](../../../tests/unit/roboframework/backtest/test_portfolio_run.py#test_slow_trade_runs_as_one_daily_tranche)) |
| [backtest/test_alpha_screening](../../../tests/unit/roboframework/backtest/test_alpha_screening.py) | [6.14 알파 검사의 기간과 입력](#614-알파-검사의-기간과-입력): 비교 기간 앞에 A일을 띄운 기간, 비교 기간과 잠긴 기간을 읽지 않고 그 뒤를 바꿔도 같은 결과, 잘못된 알파, 비교용 알파(따로 계산해 후보의 결과가 같음, 같은 알파는 상관 1, 쌍, 창이 길어 계산할 수 없음, 계산하지 못한 열의 오류의 글), 시세 밖의 입력을 읽는 알파(원천에서 그 열을 받아 검사, 그런 알파가 없으면 원천을 읽지 않고 결과가 같음, 원천이 없으면 거부, 비교용 알파만 그 입력을 읽으면 후보의 결과는 그대로이고 원천이 없으면 그 알파만 계산할 수 없음) |
| [backtest/test_index_closes](../../../tests/unit/roboframework/backtest/test_index_closes.py) | 지수 종가: 마지막 날까지만 주고 그 뒤는 원본을 부르지 않음, 워크포워드의 학습과 예측이 잠긴 기간의 종가를 읽지 않고 그것을 바꿔도 결과가 같음, 지수를 쓰지 않는 실험은 지수를 묻지 않음, 알파 검사, 없는 지수, 저장소의 확인 |
| [backtest/test_external](../../../tests/unit/roboframework/backtest/test_external.py) | [4.3](#43-pastmarketdata)의 시세 밖의 입력: 입력마다 늦춤(1, 3거래일)과 열, 잔고율은 비율이고 맞추지 않음, 분할한 날과 그 뒤 `L`일 동안 수량이 쓰는 날의 주식 수, `count`를 바꿔도 같은 날의 값이 같음, 기준일에 거래가 없으면 빈값, 공매도 금지 구간의 `short_volume`은 빈값, 모으기 시작한 날의 앞(마지막 판)과 뒤(정한 시각에 알던 판), 늦게 온 줄은 그 자리에서 빈값, 고쳐진 줄은 고치기 전의 자리에서 앞 값, 원천이 없거나 자료를 받지 않았거나 모르는 이름이나 분기 재무의 이름이면 `ValueError`, 입력을 주지 않으면 지금과 같음, 감싼 시세가 원본의 원천을 줌, 저장소(`FlowStore`)를 읽는 원천(여러 열을 함께 읽기도), 종목을 나누는 수가 달라도 값과 차례가 같음, 학습과 예측이 실험이 쓰는 입력만 넘김 |
| [backtest/test_input_gaps](../../../tests/unit/roboframework/backtest/test_input_gaps.py) | [6.20 시세 밖의 입력이 빈 비율](#620-시세-밖의-입력이-빈-비율): 검사의 길로 한 번에 읽은 값과 빈 자리가 같음, 까닭 일곱과 그 합, 해마다의 값, 종목군이 없는 날, 줄이 없는 것은 0이 아님, 기간 뒤의 시세를 바꿔도 같음, 2020년 앞의 기간, 읽기만 하고 다시 재면 같음, 거절 |
| [backtest/test_history](../../../tests/unit/roboframework/backtest/test_history.py) | [4.3](#43-pastmarketdata)의 `QuoteHistory`: Rust 확장 모듈과 대체 구현에서 거래정지·분할·상장 전과 폐지 뒤가 섞인 시세의 어느 구간이든 날마다 `Decimal`로 다시 만든 자료와 같음, 날마다 한 번만 읽음, 같은 구간의 거래일이면 맞춘 결과를 다시 계산하지 않고 그 값이 같음, 워크포워드에서 다시 맞추는 일이 없음 |
| [backtest/test_allocation_training](../../../tests/unit/roboframework/backtest/test_allocation_training.py) | [6.15.2 GRPO 학습 고리](#6152-grpo-학습-고리): 검증으로 멈춤과 최선 바퀴, 바퀴의 기록 읽고 쓰기(씨앗이 없는 기록은 거부), 틀린 인자. PyTorch가 있으면 [allocation_training_cases](../../../tests/unit/roboframework/backtest/allocation_training_cases.py)를 새 프로세스에서 돌린다 |
| [backtest/test_allocation_baselines](../../../tests/unit/roboframework/backtest/test_allocation_baselines.py) | [6.15.3](#6153-장기-보상-기준값-후보와-진단)의 이어 굴리기와 기준값 후보: 할인 합이 날마다 보상으로 손으로 계산한 것과 같음, 보상 기간이 없으면 `replay`와 같음, 계좌의 마지막 날에서 멈춤, 다음 결정 시점부터 `follow`가 정함, 날마다의 종목 비중·지수 수익률·무위험, B0·B1·B2와 B3·B4·B5·B6·B6_0을 손으로 계산한 값, 지수 상수를 모두에게서 뺀 B5가 B0과 같음, `c_t`가 그날 뒤의 지수를 보지 않음, 내리는 지수에 하루 1.5%의 초과수익을 심은 가짜 시세에서 B4(λ=1)가 그 초과수익을 찾고 B0은 지수에 끌림, `w_t`가 시가의 매매 뒤 비중(첫날 0.5, 그 뒤는 전날 장 마감의 비중), `+B1` 짝이 바꾼 보상의 B1과 같음, 겹친 보상 기간의 신호 없는 난수에서 `snr`이 결정 주기 1·5와 보상 기간 5·20·60에 관계없이 약 0.7, 심은 신호는 큼, 같은 날을 두 번 넣어도 같음, 묶음이 모자라면 `None`, 묶음이 4·10·30개일 때 신호 없는 기준값의 가운데값이 줄고(약 0.87·0.78·0.68) 95% 자리가 그보다 크며 같은 씨앗이면 같은 값이고 묶음 수를 셈, 상태 판 2의 정책일 때만 계좌 금액·실제 현금 비중·못 산 비중을 채우고(판 1과 단순 규칙은 `None`) 돈이 모자라 못 산 몫이 `unbought`에 듦, 스냅숏이 결정 시점의 값을 그대로 냄 |
| [backtest/allocation_training_cases](../../../tests/unit/roboframework/backtest/allocation_training_cases.py) | [6.15.2 GRPO 학습 고리](#6152-grpo-학습-고리)(PyTorch, 새 프로세스): [6.15.3](#6153-장기-보상-기준값-후보와-진단)의 기본값이면 옛 학습과 같은 바퀴와 정책, 지금 방식이 에피소드의 첫날부터 학습 구간 끝까지 굴림, 장기 보상·할인·기준값·시작 금액이 있어도 같은 씨앗이면 같고 에피소드의 날만 굴림, 시작 금액의 로그 균등 뽑기, 정책의 `starting_equity`가 바퀴마다 계좌의 시작 금액이 되고 그룹의 다시 돌리기가 모두 같은 금액·보유에서 시작하며 결정마다 `equity`·`held_cash`·`unbought`가 참(받은 시작 금액과 같은 금액 하나면 `None`과 같은 바퀴와 가중치, 이어 가도 같은 금액, `cash_range`와 함께면 거부), `group_mean`·`leave_one_out`에서 `reward_scale`이 학습을 바꿈, 상태 판 2의 정책이 같은 씨앗이면 같게 배움, 틀린 값 거부, 진단의 에피소드 계획과 같은 씨앗이면 같은 기록, 에피소드 기록의 판과 결정 주기(날마다 결정 포함), 판이 다른 에피소드를 섞으면 거부, 얼린 정책이 바뀌지 않음, 이어 굴리기가 학습 구간 끝을 넘지 않음, 요약에서 B5가 B0과 같음, 자리마다 묶음 수와 후보끼리 같은 신호 없는 기준값, 판 번호가 없는 옛 에피소드로 요약만 다시 냄; 바퀴가 돌고 바퀴마다 부름을 받음, 같은 씨앗이면 같은 결과, 저장한 정책과 바퀴로 이어 감, 다른 씨앗의 바퀴는 이어 가지 않음, 에피소드가 학습 구간 안의 `episode_days`일이고 같은 씨앗이면 같음, 검증이 나빠지는 바퀴에서 최선이 그대로 남음, 셋으로 배운 정책을 다섯으로 굴림, 포트폴리오가 둘이면 모든 바퀴에 둘 다 들고 셋이면 둘 이상·하나면 그 하나, 오르는·내리는·현금만 두는 포트폴리오 셋의 가짜 시세에서 학습 구간 뒤의 보상이 처음 정책보다 큼(셋을 쓰는 까닭: 둘이면 바퀴의 절반쯤 하나만 뽑혀 배우는 것이 흔들림), 바퀴 수가 1보다 작으면 거부, 검증 구간을 주지 않으면 patience로 멈추지 않고 정한 바퀴를 다 돌고 마지막 바퀴가 결과(하나만 주면 `ValueError`) |
| [backtest/test_policy_periods](../../../tests/unit/roboframework/backtest/test_policy_periods.py) | [6.15.4 두 구간 시험의 기간과 성적](#6154-두-구간-시험의-기간과-성적): 학습이 2020년과 간격(예측 기간 + 보상 기간, 최소 20일) 뒤에서 시작해 검증 앞의 간격까지이고 검증은 열린 구간 끝, 뒤 시험은 홀드아웃, 미리 굴리는 60일, `early_cutoff`는 2019년의 마지막 거래일, 앞쪽 자료가 없으면 까닭을 적고 학습 구간은 같음, 틀린 입력; 2019년 뒤로 배운 예측과 그날의 자료로 배운 예측의 거부; 이름마다와 KOSPI200·현금의 성적, 가장 큰 하락, 평온한 때·거친 때 |
| [backtest/test_running_stats](../../../tests/unit/roboframework/backtest/test_running_stats.py) | [6.13](#613-포트폴리오의-날마다의-줄과-명세)과 [6.15](#615-여러-포트폴리오를-함께-굴리기)의 이어 셈하기: 날마다 더한 평균·표준편차·묶음 오차·명세가 모든 날을 다시 셈한 것과 바이트까지 같음(고른 날의 앞뒤, 5일과 날마다의 결정, 몫 여럿, 다시 배우는 모델), 뒤의 시세를 바꿔도 앞의 입력이 같음, 복사본에서 이어 굴려도 원래 계좌가 같음, 하루의 줄을 한 번만 만듦 |
| [backtest/test_allocation_run](../../../tests/unit/roboframework/backtest/test_allocation_run.py) | [6.15 여러 포트폴리오를 함께 굴리기](#615-여러-포트폴리오를-함께-굴리기): 반대 매매를 지우고 아낀 비용, 포트폴리오 하나에 모두 맡기면 그 백테스트와 같음, 사이의 날에 움직이는 비중과 5일마다의 결정과 규칙이 받는 입력, 20일에 한 번만 바뀌는 하이퍼파라미터와 `settings_locked_days`, 틀린 규칙과 결정과 하이퍼파라미터, 배우지 않은 날의 줄만 쓰는 명세 역사, 같은 결정을 다시 돌리면 같은 보상이고 원래 결과는 그대로, 단순한 규칙 둘로 예측 상위·저변동성·시장 전체를 함께 굴리고 입력에 시장 상태와 놀람이 듦, 시간 재기, 체결 모델이 모든 계좌와 다시 돌리기에 닿음, 한국투자증권 비용 모델이 계좌와 모든 포트폴리오에 날마다 닿음, 결정하는 날의 목표가 `run_allocation`의 결정·줄과 같고 다음 날 시세 없이 나옴(결정 시점인 날과 아닌 날) |
| [backtest/test_portfolio_cache](../../../tests/unit/roboframework/backtest/test_portfolio_cache.py) | [8. 계산 정밀도](#8-계산-정밀도)의 모의 계좌의 평가 캐시: 매매, 배율, 가격 표시, 현금, 사전을 통째로 바꿈 뒤에 캐시가 없을 때와 28자리·60자리 문맥마다 `as_tuple()`까지 같음, 같은 상태에서는 다시 세지 않음, 돌려준 비중을 고쳐도 캐시가 그대로 |
| [backtest/test_allocation_state](../../../tests/unit/roboframework/backtest/test_allocation_state.py) | [6.15.1 시장 상태와 놀람](#6151-시장-상태와-놀람): 손으로 계산한 지수 변동성과 추세, 두 종목의 평균 상관이 두 종목의 상관과 같음, 분할을 건넌 수익률, 그날 뒤를 바꿔도 같음, 모르면 None, 손으로 계산한 놀람 |
| [backtest/test_baselines](../../../tests/unit/roboframework/backtest/test_baselines.py) | [6.16 1층의 견줄 대상](#616-1층의-견줄-대상): 규칙 넷이 기본 종목군의 통계량과 같음, 늘 같은 순위가 처음 순위를 끝까지 씀, 같은 입력이면 같은 표, 뒤의 시세를 바꿔도 앞의 표가 같음, 가짜 2016년 시세, 고르기 구간을 run_predictions로 돌리고 열린 구간 밖을 읽지 않음, 틀린 날 |
| [backtest/test_splits](../../../tests/unit/roboframework/backtest/test_splits.py) | [6. 검증 구간](#6-검증-구간): 2020-01-02 앞의 날이 경계를 옮기지 않음, 20%와 간격, 분기마다 바뀌는 경계, 워크포워드, 짧은 기간 |
| [backtest/test_gate_measure](../../../tests/unit/roboframework/backtest/test_gate_measure.py) | [6.17 관문의 값을 재는 실행](#617-관문의-값을-재는-실행): 씨앗마다의 수익과 지수·초과수익, 시장 몫을 뺀 수익, 겹치는 정답에서 닮은 예측의 배율, 정리매매 안의 매수, 긴 정지 뒤 폐지의 정답 바꾸기, [7.4](#74-관문의-값으로-판정하기)의 날마다의 수익 파일(한 번만 씀, 없음, 깨짐) |
| [backtest/test_holdout](../../../tests/unit/roboframework/backtest/test_holdout.py) | [7. 홀드아웃 잠금](#7-홀드아웃-잠금): 잠긴 시세 요청, 결과에 담기는 것, 같은 실험의 두 번째 평가 거부, 분기마다의 상한, 쓸 수 없는 모델, 실패한 시도, 함께 시작하기, 깨진 장부 |
| [backtest/test_intraday](../../../tests/unit/roboframework/backtest/test_intraday.py) | [11. 분봉 단타 실행 뼈대](#11-분봉-단타-실행-뼈대): 정규장·애프터마켓 필터, 진입 마감 시각 제한, 다음 봉 시가 진입(미래 정보 차단), 같은 봉 손절 우선 판정, 장 마감 강제 청산(`eod_flat`), 비용 모델 차감, 입력 검증 |

## 11. 분봉 단타 실행 뼈대

M7-T3의 첫 단계로 [roboframework.backtest.intraday](../../../src/roboframework/backtest/intraday.py)에 순수 분봉 단타 하루 시뮬레이터를 둔다. 저장된 1분봉에는 애프터마켓 봉(16:00~19:59)이 섞여 있으므로([데이터 설계 5절](Data.md#5-1분봉-수집기)), 반드시 정규장 시간대로 걸러 쓴다.

- [IntradaySession](../../../src/roboframework/backtest/intraday.py#IntradaySession): `market`, `regular_open`, `regular_close`, `entry_cutoff`(신규 진입 마감), `force_flat_at`(당일 강제 청산). 기본값 [KR_REGULAR_SESSION](../../../src/roboframework/backtest/intraday.py#KR_REGULAR_SESSION)(09:00~15:30, 진입 마감 15:00, 청산 15:20), [US_REGULAR_SESSION](../../../src/roboframework/backtest/intraday.py#US_REGULAR_SESSION)(09:30~16:00, 진입 마감 15:30, 청산 15:50).
- [IntradayTrade](../../../src/roboframework/backtest/intraday.py#IntradayTrade): 진입·청산 시각/가격, 수량, `gross_pnl`, `cost`, `net_pnl`, `exit_reason`(`"stop_loss"`, `"take_profit"`, `"eod_flat"`, `"signal"`).
- [simulate_intraday_day](../../../src/roboframework/backtest/intraday.py#simulate_intraday_day):
  1. 정규장 봉만 시간순으로 정렬·필터한다(`is_regular_bar`).
  2. 봉 `t` 마감에서 진입 신호가 나면 봉 `t+1` **시가**로만 진입해 미래 정보 누수를 막는다.
  3. 같은 1분봉 안에서 손절가와 익절가가 모두 닿으면 보수적으로 **손절을 먼저** 적용한다.
  4. `force_flat_at` 시각 이상이거나 마지막 정규장 봉에 이르면 전량 청산(`eod_flat`)해 오버나이트 위험이 남지 않게 한다.
  5. 모든 금액 계산은 `Decimal`이며 매수·매도 비용은 [CostModel](Allocation.md#32-costmodel)을 그대로 쓴다.
