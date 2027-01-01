# 자금 배분 설계

이 문서는 매매 정책이 낸 목표 비중을 정수 주식 수와 매매 수량으로 바꾸는 자금 배분 `roboframework.allocation`의 상세 설계다. 모듈 구조, 공개 심볼과 그 동작, 계산 순서, 아직 정하지 않은 것, 테스트를 정한다. 입력인 목표 비중은 [투자 모델 설계의 입출력 값](Models.md#4-입출력-값)에, 종목과 통화 타입은 [외부 연결 설계의 공통 시장 타입](Connectors.md#3-공통-시장-타입)에, 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 주문은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐른다. 자금 배분은 목표 비중을 주식 수로 바꿀 뿐 주문을 내지 않는다. 그래서 `roboframework.allocation`은 `roboframework.market`, `roboframework.models`, 표준 라이브러리만 가져오고 `roboframework.broker`와 `roboframework.llm`을 가져오지 않는다. 증권사 키에 닿지 않게 하기 위해서다.
- 금액은 `Decimal`, 주식 수와 매매 수량은 `int`다. `float`를 쓰지 않는다([투자 모델 설계 1.1](Models.md#11-부동소수점과-decimal의-경계)). 비중에서 금액으로 넘어가는 경계는 `TargetWeights` 하나다.
- 외부 연결과 같은 관례를 따른다([외부 연결 설계의 원칙](Connectors.md#1-원칙)). 값 타입은 바꿀 수 없는 dataclass(`frozen=True`, 키워드 전용)이고 만들 때 값을 검사한다. 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다. 추상 클래스의 공개 메서드는 입력을 검사하고, 구현이 채우는 보호 메서드(`_` 접두사)를 부른 뒤, 결과가 약속을 지키는지 검사한다. 모든 호출은 동기다.
- 배분하는 자산은 원화 주식(주식과 ETF)과 원화 현금뿐이다. 원화가 아닌 종목과 현금은 M7 전까지, 옵션·선물은 M8 전까지 다루지 않는다. 이런 자산을 보유해도 오류를 내지 않고 그대로 둔다. 평가 금액, 목표 주식 수, 매매 수량에 넣지 않고 팔지도 않는다. 다만 정책이 이런 자산에 0보다 큰 비중을 주면 배분할 수 없으므로 오류로 거부한다. 환전은 M7에서 정한다([5. 아직 정하지 않은 것](#5-아직-정하지-않은-것)).
- 원화 현금이 음수(미수금)이면 오류를 내지 않고 매수와 매도를 모두 하지 않는다. 결과에 미수 금액을 담고, 사용자에게 알리는 일은 부르는 쪽이 한다. 자금 배분은 알림을 보내지 않는다.
- 수수료와 세금의 정확한 한국투자증권 기준은 M3-T7에서 [CostModel](../../../src/roboframework/allocation/costs.py#CostModel)의 구현으로 넣는다. 자금 배분은 비용 모델의 추상 클래스만 알고, 그래서 비용 기준이 바뀌어도 배분 계산은 바뀌지 않는다.

## 2. 패키지 구조

```text
src/roboframework/allocation/
├── __init__.py        # 공개 심볼을 다시 내보냄
├── costs.py           # 매매 방향, 비용 모델
├── kis_costs.py       # 한국투자증권 국내 주식의 수수료와 세금
├── allocator.py       # 원화 단일 통화 배분 결과와 배분 함수
└── fx.py              # 원화·달러 다중 통화 배분과 환전 계산(M7-T2)
```

- 패키지 루트 [roboframework.allocation](../../../src/roboframework/allocation/__init__.py)가 `costs`와 `allocator`의 공개 심볼을 다시 내보내므로 `from roboframework.allocation import allocate`처럼 가져온다.

## 3. 비용 모델

[roboframework.allocation.costs](../../../src/roboframework/allocation/costs.py)에 있다. 비용 모델은 주문 하나의 예상 수수료와 세금을 그 종목 통화의 `Decimal`로 낸다.

### 3.1 TradeSide

[TradeSide](../../../src/roboframework/allocation/costs.py#TradeSide)는 매매 방향이다. `BUY`(`"buy"`, 매수), `SELL`(`"sell"`, 매도). 자금 배분이 증권사 패키지를 가져오지 않으므로 증권사의 주문 타입과 따로 둔다.

### 3.2 CostModel

[CostModel](../../../src/roboframework/allocation/costs.py#CostModel)은 비용 모델의 추상 클래스다.

- [estimate](../../../src/roboframework/allocation/costs.py#CostModel.estimate)`(*, side: TradeSide, instrument: Instrument, quantity: int, price: Decimal) -> Decimal`: 주문 하나(매매 방향, 종목, 수량, 원주가)의 예상 비용을 그 종목 통화(`instrument.currency`)의 금액으로 돌려준다.
  - 입력 검사: `side`가 `TradeSide`가 아니거나, `instrument`가 `Instrument`가 아니거나, `quantity`가 `int`가 아니거나(`bool` 포함), `price`가 `Decimal`이 아니면(`require_decimal`) `TypeError`. `quantity`가 0 이하이거나 `price`가 0 이하이면 `ValueError`.
  - 검사를 통과하면 `_estimate`를 같은 인자로 부른다.
  - 결과 검사: 결과가 `Decimal`이 아니면 `TypeError`, 유한하지 않거나 음수면 `ValueError`. 비용이 음수면 매매로 현금이 생겨 매매 뒤 현금이 음수가 되지 않는다는 약속을 깰 수 있기 때문이다.
- `_estimate(*, side, instrument, quantity, price) -> Decimal`(추상): 구현이 채운다. 검사를 마친 값만 받는다.
- [on](../../../src/roboframework/allocation/costs.py#CostModel.on)`(day: date) -> CostModel`: 그날 체결하는 주문의 비용을 낼 모델. 기본은 자기 자신이다(날짜와 관계없는 모델). 세율이 날마다 다른 [KisCostModel](#35-kiscostmodel)은 그날의 모델을 돌려준다. 백테스트는 거래일마다 이것을 부른다.
- 자금 배분은 같은 방향·종목·가격에서 수량이 늘면 "수량 × 가격 + 비용"이 줄지 않는다고 기대한다. 이 기대를 어기는 구현에서도 매매 뒤 현금은 음수가 되지 않지만, 살 수 있는 수량보다 적게 살 수 있다([4.3](#43-계산-순서)).

### 3.3 ZeroCostModel

[ZeroCostModel](../../../src/roboframework/allocation/costs.py#ZeroCostModel)은 늘 `Decimal(0)`을 내는 구현이다. 비용을 빼고 배분을 보거나 테스트할 때 쓴다.

### 3.4 RateCostModel

[RateCostModel](../../../src/roboframework/allocation/costs.py#RateCostModel)은 거래 금액(수량 × 가격)에 비율을 곱하는 구현이다. 바꿀 수 없는 dataclass(키워드 전용)이다.

- 필드: `buy_fee_rate`(매수 수수료율), `sell_fee_rate`(매도 수수료율), `sell_tax_rate`(매도 세율). 모두 `Decimal`이고 기본값이 없다. 증권사와 시기마다 비율이 달라, 틀린 기본값이 조용히 쓰이지 않게 하기 위해서다.
- 검사: `Decimal`이 아니면 `TypeError`(`require_decimal`). 각 비율이 0 이상 1 미만이 아니거나, `sell_fee_rate + sell_tax_rate`가 1 이상이면 `ValueError`. 매도 비용이 매도 금액을 넘지 않게 하기 위해서다.
- 매수 비용은 `수량 × 가격 × buy_fee_rate`, 매도 비용은 `수량 × 가격 × (sell_fee_rate + sell_tax_rate)`다. 원 단위로 반올림하지 않는다. 증권사의 끝수 처리는 [3.5](#35-kiscostmodel)가 한다.

### 3.5 KisCostModel

한국투자증권 국내 주식·ETF 주문의 수수료와 세금이다(M3-T7, E825). [roboframework.allocation.kis_costs](../../../src/roboframework/allocation/kis_costs.py)에 있다.

**조사한 기준**(2026-12-23에 확인).

수수료(한국투자증권 [수수료 안내](https://securities.koreainvestment.com/main/customer/guide/_static/TF04ae010000.jsp), 표의 기준일 2025-10-27):

| 계좌 | 주식(코스피·코스닥·코넥스) HTS·홈페이지·모바일 | ETF·ETN | 영업점 주문 |
| --- | --- | --- | --- |
| 뱅키스(은행·다이렉트·비대면 BanKIS 개설) | 0.0140527% | 0.0146527% | — |
| 영업점 개설 계좌 | 0.147% | 0.147% | 0.491% |

- **Open API 주문**은 HTS 수수료와 같고 API 이용료는 따로 없다(한국투자증권 [Open API 안내](https://securities.koreainvestment.com/main/customer/systemdown/OpenAPI.jsp)). 그래서 API 주문에는 위 HTS 줄을 쓴다.
- **유관기관 제비용**(거래소·예탁원 등)은 고객이 부담하고, 주식 KRX 0.0036396%다(같은 안내, 2025년 10월 기준). 수수료율에 들었는지는 안내에 적혀 있지 않다. 수수료율이 유관기관 제비용처럼 소수 일곱째 자리까지 끊긴 값이라 제비용을 넣어 고시한 율로 보고 **따로 더하지 않는다**(추정, 확인하지 못함. 따로 붙는다면 매매마다 0.0036396%가 더 든다). NXT 주문(0.0130527%, 유관 0.0031833%)은 다루지 않는다. 주문은 KRX로 낸다고 본다.
- **모의투자 계좌의 수수료와 세금은 확인하지 못했다.** 모의투자 안내 화면이 조회되지 않았고 공식 수치를 찾지 못했다. 모의투자의 체결 내역에서 수수료를 확인하기 전까지는 실전과 같은 모델을 쓴다.

세금(매도에만. 매수에는 없다). 증권거래세법 시행령 제5조의 탄력세율과 농어촌특별세(코스피에만 0.15%):

| 시행 기간(양도일) | 코스피(거래세 + 농특세) | 코스닥 | 코넥스 | 근거 |
| --- | --- | --- | --- | --- |
| 2016-01-01 ~ 2019-06-02 | 0.15% + 0.15% = 0.30% | 0.30% | 0.30% | 2019년 인하 전의 세율(인하를 정한 대통령령 제29788호의 개정 전 값). 1층의 확인 구간(2016~2019, [Experiments.md 9.6](Experiments.md#96-폐지-종목까지-든-긴-자료와-거꾸로-시험의-치우침))에 쓰려고 더했다(M10-T3). 2016년 앞은 받지 않는다. |
| 2019-06-03 ~ 2020-12-31 | 0.10% + 0.15% = 0.25% | 0.25% | 0.10% | 코스피 0.15%→0.10%(농특세 그대로), 코스닥 0.30%→0.25%, 코넥스 0.30%→0.10%(대통령령 제29788호, 2019-05-28 공포, 2019-06-03 시행) |
| 2021-01-01 ~ 2022-12-31 | 0.08% + 0.15% = 0.23% | 0.23% | 0.10%(코넥스는 확인하지 못함) | 시행령 제5조(1만분의 8, 1만분의 23) |
| 2023-01-01 ~ 2023-12-31 | 0.05% + 0.15% = 0.20% | 0.20% | 0.10%(같음) | 시행령 제5조(1만분의 5, 1만분의 20) |
| 2024-01-01 ~ 2024-12-31 | 0.03% + 0.15% = 0.18% | 0.18% | 0.10%(같음) | 시행령 제5조(1만분의 3, 1만분의 18) |
| 2025-01-01 ~ 2025-12-31 | 0% + 0.15% = 0.15% | 0.15% | 0.10% | 시행령 제5조(영, 1만분의 15), KB 안내 |
| 2026-01-01 ~ | 0.05% + 0.15% = 0.20% | 0.20% | 0.10% | 2025년 세제개편에 따른 시행령 개정(금투세 폐지로 2023년 수준 환원), 한국투자증권 세금 표 |

- 출처: [시행령 제5조 게재본](https://www.nepla.ai/law/%EC%A6%9D%EA%B6%8C%EA%B1%B0%EB%9E%98%EC%84%B8%EB%B2%95-%EC%8B%9C%ED%96%89%EB%A0%B9)(제3자 게재본, 원문은 국가법령정보센터), [세정신문 2026년 세율](https://www.taxtimes.co.kr/mobile/article.html?no=272624), [KB 국내 주식 세금](https://kbthink.com/main/asset-management/wealth-manage-tip/kbthink-original/202410/kr-stocktax.html), 위 한국투자증권 안내의 세금 표.
- 2016-01-01 앞의 날은 받지 않는다(`ValueError`). 시세가 2016-01-04부터라 그 앞의 세율은 넣지 않았다.
- 2019년 인하의 출처: 증권거래세법 시행령 개정 대통령령 제29788호(2019-05-28 공포, 2019-06-03 시행, [국가법령정보센터의 대통령령 제29788호](https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=208731)). 세율 표는 [PwC 삼일 코멘터리 2019년 6월](https://www.pwc.com/kr/ko/publications/samil-commentary/samilcommentary_jun2019_kr.pdf)과 [비즈니스워치 2019-03-22](https://news.bizwatch.co.kr/article/market/2019/03/22/0006)로 맞춰 보았다.
- **체결일로 세는 것은 어림이다.** 거래세는 양도(결제)되는 때에 매기므로, 시행일 2019-06-03부터 결제된 체결분(2019-05-30 체결분은 06-03에, 05-31 체결분은 06-04에 결제)부터 낮은 세율이다. 표는 결제일이 아닌 체결일(`trade_day`)로 줄을 고르므로 그 이틀은 높은 세율로 센다. 다른 해의 경계(1월 1일)도 앞 해 마지막 이틀의 체결분이 새해에 결제되어 같은 어긋남이 있다. 어긋나는 날이 경계마다 이틀이고 세율 차이가 0.05%p 안팎이라 그대로 둔다.
- **ETF 매도에는 증권거래세가 없다**(국내 상장 ETF는 세법상 신탁형 수익증권. [KB자산운용](https://kbam.co.kr/insights/guide/etf-tax-guide-domestic-vs-other-types), [토스](https://toss.im/tossfeed/article/etf-and-tax)). 한국투자증권 세금 표의 '상장수익증권' 줄도 모두 '-'다. ETF의 매매차익·분배금 과세는 거래 비용이 아니라서 넣지 않는다.

끝수 처리:

- 수수료와 세금은 주문(체결) 하나마다 **원 미만을 버린다**. 거래세와 농특세는 따로 버린다. 국고금의 원 미만 끝수를 버리는 관행(국고금 관리법 제47조)과 증권사의 수수료 1원 미만 절사 안내([미래에셋증권](https://securities.miraeasset.com/imf/200/imf602.do))를 따른 것이다. **한국투자증권이 같은 날 같은 종목의 체결을 합쳐 한 번에 버리는지는 확인하지 못했다.** 합쳐 버리면 주문마다 버리는 것보다 많게는 원 몇 개 차이가 난다.

**모델** [KisCostModel](../../../src/roboframework/allocation/kis_costs.py#KisCostModel)`(*, trade_day: date | None = None, boards: Mapping[Instrument, KrxBoard] = {}, stock_fee_rate: Decimal, etf_fee_rate: Decimal)`. 바꿀 수 없는 dataclass(키워드 전용)이다.

- `trade_day`는 체결하는 날이다. 세율은 이 날의 시행 기간에서 고른다. `CostModel.estimate`가 날을 받지 않으므로 날마다 `on(day) -> KisCostModel`로 날만 바꾼 모델을 만든다. `None`이면(연구 설정이 드는 모델) 비용을 내지 않고 `ValueError`다. 날을 빠뜨린 채 조용히 어느 해의 세율을 쓰지 않게 하기 위해서다.
- `boards`는 종목마다 시장([KrxBoard](../../../src/roboframework/allocation/kis_costs.py#KrxBoard): `KOSPI`, `KOSDAQ`, `KONEX`)이다. 비어도 된다. 시장은 시세 쪽의 종목 정보 `InstrumentInfo.exchange`(한국투자증권 종목 마스터의 `"KOSPI"`, `"KOSDAQ"`)에서 받는다. [boards_from](../../../src/roboframework/allocation/kis_costs.py#boards_from)`(infos: Iterable[InstrumentInfo]) -> dict[Instrument, KrxBoard]`이 바꿔 주고, 거래소 이름을 모르는 종목은 `ValueError`다. 자금 배분은 증권사·시세 패키지를 가져오지 않으므로 표는 부르는 쪽이 만든다.
- 수수료율 두 개에는 기본값이 없다([3.4](#34-ratecostmodel)와 같은 까닭). [KisCostModel.bankis](../../../src/roboframework/allocation/kis_costs.py#KisCostModel.bankis)`(*, trade_day=None, boards={})`는 뱅키스 계좌의 HTS(=API) 수수료(주식 0.0140527%, ETF 0.0146527%)로 만든다. 각 비율은 0 이상 1 미만이어야 하고 아니면 `ValueError`다.
- 비용: 금액 `A = 수량 × 가격`. 매수는 `⌊A × 수수료율⌋`, 매도는 `⌊A × 수수료율⌋ + ⌊A × 거래세율⌋ + ⌊A × 농특세율⌋`(ETF는 세금이 0). 수수료율은 주식이면 `stock_fee_rate`, ETF면 `etf_fee_rate`다.
- **시장 표에 없는 주식**(상장폐지된 종목, 시장 정보가 없는 시세): 코스피와 코스닥의 매도 세금 합계가 모든 시행 기간에서 같으므로(위 표) 그 합계를 한 번에 곱해 원 미만을 버린다(`⌊A × 합계⌋`). 코스피 종목을 따로 버린 값보다 1원 많을 수 있다. 세율이 다른 코넥스 종목만 표에 적으면 된다. 모듈을 읽을 때 두 합계가 기간마다 같은지 확인한다.
- 원화 주식·ETF가 아닌 종목, 2016-01-01 앞의 날, 체결일이 없는 모델은 `ValueError`다. ETF는 시장을 보지 않는다.
- [sell_tax_rates](../../../src/roboframework/allocation/kis_costs.py#sell_tax_rates)`(board, day) -> (거래세율, 농특세율)`이 위 표를 낸다. [stock_sell_tax_rate](../../../src/roboframework/allocation/kis_costs.py#stock_sell_tax_rate)`(day) -> Decimal`은 코스피·코스닥 합계다.
- [trade_rates](../../../src/roboframework/allocation/kis_costs.py#KisCostModel.trade_rates)`() -> (buy, sell)`: 전략이 비용을 어림할 고정 비율. `buy`는 `stock_fee_rate`, `sell`은 `stock_fee_rate` + 가장 늦은 시행 기간의 `stock_sell_tax_rate`다(지금 0.2140527%). 체결일과 관계없다.
- 자금 배분의 Rust 경로([4.4](#44-rust로-세는-경로))는 비율 모델만 받으므로 이 모델은 Python 경로로 센다.

**연구 설정의 비율 비용과 견줌.** [연구 설정](Backtest.md#65-researchsettings)은 `RateCostModel`(한 쌍의 고정 비율)만 받는다. 이 모델과 다른 점:

- 세금이 날과 시장마다 다르다. 고정 매도 세율 0.20%로 두면 2021~2022년(0.23%)은 0.03%p 적게, 2024년(0.18%)은 0.02%p, 2025년(0.15%)은 0.05%p 많게, 코넥스(0.10%)는 0.10%p 많게 뗀다. ETF 매도의 세금(실제 0)도 0.20%만큼 많이 뗀다.
- 수수료가 주식과 ETF에서 다르고(0.0140527%와 0.0146527%), 원 미만을 버린다.
- 사용자가 연구 설정의 비용을 이 모델로 바꾸기로 했다(E830). 연구 설정의 `"kis"` 종류가 이 모델이다([ResearchSettings](Backtest.md#65-researchsettings)). 비율 설정(`"rate"`)은 그대로 읽고 결과도 같다.

## 4. 자금 배분

[roboframework.allocation.allocator](../../../src/roboframework/allocation/allocator.py)에 있다.

### 4.1 Allocation

[Allocation](../../../src/roboframework/allocation/allocator.py#Allocation)은 배분 결과다. 바꿀 수 없는 dataclass(키워드 전용)이고, 매핑 필드는 받은 매핑을 복사해 읽기 전용 매핑(`types.MappingProxyType`)으로 담는다. 비교(`==`)는 되지만 해시할 수 없다.

| 필드 | 타입 | 뜻 |
| --- | --- | --- |
| `target_shares` | `Mapping[Instrument, int]` | 매매 뒤 배분 대상 종목(원화 주식)의 주식 수. 0보다 큰 종목만 넣는다. 배분하지 않는 보유(원화가 아닌 종목, 옵션·선물)는 넣지 않는다. |
| `trades` | `Mapping[Instrument, int]` | 종목별 매매 수량. 양수는 매수, 음수는 매도다. 0은 넣지 않는다. |
| `total_cost` | `Decimal` | 모든 매매의 예상 비용의 합(원화). 0 이상이다. |
| `cash` | `Mapping[Currency, Decimal]` | 매매 뒤 통화별 현금. 원화는 늘 있다. 미수금이 있으면 원화가 음수이고, 원화가 아닌 현금은 받은 값 그대로라 음수일 수 있다. |
| `unpaid` | `Decimal` | 미수 금액. 원화 현금이 음수면 그 절댓값이고, 아니면 0이다. |

- 검사: 매핑이 아니거나, 키가 `Instrument`·`Currency`가 아니거나, 수량이 `int`가 아니거나(`bool` 포함), 금액이 `Decimal`이 아니면 `TypeError`. 금액이 유한하지 않거나, `target_shares`의 수량이 0 이하, `trades`의 수량이 0, `total_cost`가 음수, `cash`에 원화가 없음, `unpaid`가 원화 현금에서 정해지는 값(음수 원화 현금의 절댓값, 아니면 0)과 다름, `unpaid`가 0보다 큰데 `trades`가 비지 않았거나 `total_cost`가 0이 아니면 `ValueError`.

### 4.2 allocate

[allocate](../../../src/roboframework/allocation/allocator.py#allocate)`(*, target: TargetWeights, holdings: Mapping[Instrument, int], cash: Mapping[Currency, Decimal], prices: Mapping[Instrument, Decimal], cost_model: CostModel, skip_threshold: Decimal = Decimal("0.005"), kept: Collection[Instrument] = frozenset()) -> Allocation`은 목표 비중을 주식 수와 매매 수량으로 바꾼다.

| 인자 | 뜻 |
| --- | --- |
| `target` | 매매 정책이 낸 목표 비중 |
| `holdings` | 지금 보유. 종목별 주식 수(`int`, 0 이상). 없는 종목은 0이다. |
| `cash` | 통화별 지금 현금(`Decimal`). 원화가 없으면 0이다. 음수도 받는다: 원화가 음수면 미수금이고, 원화가 아닌 현금은 쓰지 않는다. |
| `prices` | 종목별 원주가(`Decimal`, 0보다 큼) |
| `cost_model` | 주문마다 예상 비용을 내는 [CostModel](#32-costmodel) |
| `skip_threshold` | 건너뛰기 기준. 목표 비중과 지금 비중의 차이가 이보다 작으면 매매하지 않는다. 0 이상 1 이하, 기본값 0.005(0.5%p) |
| `kept` | 주식 수를 그대로 둘 종목. [포트폴리오 전략](Portfolio.md#22-내는-것-portfoliodecision)이 낸 결정의 `kept`를 그대로 넘긴다. 기본값은 비어 있다. |

배분 대상 종목은 원화 주식(시장 통화가 원화이고 옵션·선물이 아닌 종목) 중 목표 비중이 0보다 크거나 보유가 0보다 큰 종목이다. 그 밖의 보유는 배분하지 않는 보유로, 그대로 두고 가격도 요구하지 않는다. 오류는 다음과 같다.

- `TypeError`: `target`이 `TargetWeights`가 아님. `holdings`·`cash`·`prices`가 매핑이 아님. `kept`가 컬렉션이 아니거나(문자열 포함) 원소가 `Instrument`가 아님. 키가 `Instrument`(`holdings`, `prices`)나 `Currency`(`cash`)가 아님. 보유가 `int`가 아님(`bool` 포함). 현금·가격·`skip_threshold`가 `Decimal`이 아님(`require_decimal`). `cost_model`이 `CostModel`이 아님.
- `ValueError`:
  - 보유가 음수, 가격이 0 이하, 현금이 유한하지 않음, `skip_threshold`가 0 이상 1 이하가 아님.
  - 원화가 아닌 종목의 목표 비중이 0보다 큼, 원화가 아닌 통화의 현금 비중이 0보다 큼.
  - 옵션·선물의 목표 비중이 0보다 큼. 주식 수로 배분하므로 승수가 있는 종목은 배분하지 않는다.
  - 배분 대상 종목의 가격이 `prices`에 없음.
  - 매도 비용이 매도 금액과 지금 원화 현금을 넘어, 매도만으로 원화 현금이 음수가 됨.
- 원화 현금이 음수인 것은 오류가 아니다([4.3](#43-계산-순서)의 2). 위 검사는 원화 현금이 음수여도 모두 한다.
- 비용 모델이 낸 오류는 그대로 올린다.

### 4.3 계산 순서

계산은 정밀도를 높인 `Decimal` 문맥에서 한다. 비중과 평가 금액의 곱이 반올림되면 건너뛰기 경계와 주식 수 내림이 어긋날 수 있기 때문이다.

1. 입력을 [4.2](#42-allocate)대로 검사한다.
2. 원화 현금이 음수(미수금)이면 여기서 끝낸다. `trades`는 비고, `target_shares`는 배분 대상 종목의 지금 보유(0보다 큰 것), `total_cost`는 0, `cash`는 받은 현금(원화가 없었으면 원화 0을 더함), `unpaid`는 음수 원화 현금의 절댓값이다. 미수금을 갚기 전에 매수로 빚을 늘리거나, 정책과 상관없는 매도를 하지 않기 위해서다.
3. 평가 금액 `V`는 원화 현금과 배분 대상 종목의 평가액(보유 × 가격)의 합이다. 원화가 아닌 현금과 배분하지 않는 보유는 넣지 않는다.
4. 배분 대상 종목마다 매매 뒤 주식 수를 정한다.
   - `kept`에 든 종목은 목표 비중과 건너뛰기 기준과 관계없이 지금 수량을 둔다. 목표 비중이 0이어도 팔지 않는다. 전략은 t일 종가의 비중을 보고 체결은 t+1일 시가에 하므로, 그대로 두기로 한 종목도 시가에서는 비중이 달라져 있다. 비중만 보면 이 차이를 되돌리는 매매가 생기기 때문이다([포트폴리오 설계 2.2](Portfolio.md#22-내는-것-portfoliodecision)). 보유가 없는 종목이나 배분 대상이 아닌 종목이 `kept`에 있으면 아무 일도 하지 않는다. 그대로 둔 종목도 평가 금액 `V`에는 든다.
   - 목표 비중이 0인 보유 원화 주식은 차이와 관계없이 0주로 모두 판다. 작은 잔량이 남아 정책이 뺀 종목을 계속 들고 있지 않게 하기 위해서다.
   - 그 밖에 `|목표 비중 × V − 보유 × 가격| < skip_threshold × V`이면(비중 차이가 기준보다 작으면) 지금 수량을 둔다. 차이가 기준과 같으면 매매한다. 나눗셈 없이 비교해 경계가 반올림으로 흔들리지 않게 한다.
   - 나머지는 목표 금액 `목표 비중 × V`를 가격으로 나눠 내린 정수가 주식 수다. 남는 돈은 원화 현금으로 남는다.
5. 매매 수량은 매매 뒤 주식 수에서 보유를 뺀 값이다. 매도(음수)를 먼저 계산한다. 매도마다 `cost_model.estimate(side=SELL, …)`로 비용을 구하고, 매도 금액에서 비용을 뺀 돈을 원화 현금에 더한다. 이 현금이 매수 예산 `B`다. `B`가 음수면 `ValueError`다.
6. 매수마다 필요한 돈(수량 × 가격 + `cost_model.estimate(side=BUY, …)`)을 구한다. 합이 `B` 이하면 그대로 산다.
7. 합이 `B`를 넘으면 매수마다 `B × 그 매수의 필요한 돈 ÷ 필요한 돈의 합`을 그 매수의 예산으로 나눈다. 이 나눗셈은 내림으로 반올림해 예산의 합이 `B`를 넘지 않게 한다. 매수마다 예산 안에서 "수량 × 가격 + 비용"이 들어가는 가장 큰 수량을 0과 원래 수량 사이에서 이분 탐색으로 찾는다. 탐색은 예산 안에 드는 수량만 받으므로 비용 모델이 [3.2](#32-costmodel)의 기대를 어겨도 매매 뒤 현금은 음수가 되지 않는다. 남는 예산은 원화 현금으로 남는다. 여러 종목의 매수를 같은 비율로 줄여, 한 종목만 매수에서 빠지지 않게 하기 위해서다.
8. 매매 수량이 0이 된 종목은 `trades`에서 빼고, 매매 뒤 주식 수는 보유와 같다. 원화 현금은 `B`에서 매수에 쓴 돈을 뺀 값이고, 원화가 아닌 현금은 받은 그대로 옮긴다. `total_cost`는 매도와 매수 비용의 합이고, `unpaid`는 0이다.

### 4.4 Rust로 세는 경로

4.3의 3–8은 [allocate_shares](Native.md#95-allocate_shares)(Rust 확장 모듈, 없으면 같은 계산의 대체 구현)로도 센다. 백테스트에서 모의 계좌마다 날마다 부르므로 빠르게 하기 위해서다(E750). 결과는 같다.

- `allocate`는 1의 검사를 모두 한 뒤, **원화 현금이 0 이상이고, 비용 모델의 타입이 정확히 `RateCostModel`이나 `ZeroCostModel`이며(하위 클래스는 `_estimate`를 바꿀 수 있어 빼다), 부른 쪽 문맥의 반올림이 `ROUND_HALF_EVEN`일 때** `allocate_shares`를 부른다. 아니면 지금의 Python 계산(`_rebalance`)으로 돈다. 2(미수금)는 두 경로에 같다.
- 넘기는 값은 배분 대상 종목의 차례(`_instruments_to_allocate`)대로의 보유, 가격, 목표 비중(없으면 0), 그대로 둘지와, 원화 현금, 건너뛰기 기준, 비용률(`RateCostModel`이면 `(buy_fee_rate, sell_fee_rate, sell_tax_rate)`, `ZeroCostModel`이면 `None`), 정밀도 60이다. 받은 매매(번호, 수량 변화)의 차례가 `trades`의 차례이고, 매매 뒤 주식 수, 비용의 합, 원화 현금으로 `Allocation`을 만든다. 원화가 아닌 현금은 받은 그대로 옮긴다.
- 두 경로가 `trades`(차례 포함), `target_shares`, `total_cost`, `cash`의 `Decimal.as_tuple()`까지 같은지는 [allocation/test_allocator](../../../tests/unit/roboframework/allocation/test_allocator.py)가 무작위 입력으로 본다. 4.3을 바꿀 때는 `_rebalance`와 `allocate_shares`의 두 구현을 함께 고친다.

## 5. 아직 정하지 않은 것

- 달러 종목과 환전: M7-T2에서 별도 순수 모듈 [fx.py](../../../src/roboframework/allocation/fx.py)로 다중 통화 배분과 단일 방향 환전 계산을 추가했다([7. 다중 통화·환전 배분](#7-다중-통화환전-배분)). 기존 [allocate](#42-allocate)는 S10·E3280에 따라 미국 매매가 명시적으로 켜지기 전까지 원화 전용으로 그대로 유지한다. 실제 환율 출처·기준 시각 연결과 해외 주문 집행은 다음 단계다.
- 옵션·선물: M8에서 정한다. 그때 승수를 넣어 배분한다.
- 한국투자증권의 비용([3.5](#35-kiscostmodel)): 모의투자의 수수료, 같은 날 체결을 합쳐 끝수를 버리는지는 확인하지 못했다.
- 레버리지와 종목·시장별 한도: 위험 관리가 정한다. 자금 배분은 원화 현금 안에서만 산다.
- 매수를 줄이고 남은 예산을 다른 매수에 다시 나누는 일: 지금은 하지 않는다. 남는 돈은 건너뛰기 기준과 내림으로 생기는 작은 금액이라서다.

## 6. 테스트

단위 테스트는 [엔진 설계의 테스트](Engine.md#4-테스트) 배치를 따라 `tests/unit/roboframework/allocation/` 아래에 둔다. 비용 모델의 추상 클래스는 테스트 파일 안의 가짜 구현으로 약속(입력 검사, 결과 검사)을 확인한다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [allocation/test_costs](../../../tests/unit/roboframework/allocation/test_costs.py) | [3. 비용 모델](#3-비용-모델): 추상 클래스의 입력·결과 검사, 비용 0 구현, 비율 구현의 매수·매도 값과 비율 검사, 비율에 기본값이 없음, `on(day)`의 기본은 자기 자신 |
| [allocation/test_kis_costs](../../../tests/unit/roboframework/allocation/test_kis_costs.py) | [3.5 KisCostModel](#35-kiscostmodel): 2019년 인하 전(2016-01-01부터)의 세율, 시장·날짜별 매도 세율(시행 기간의 경계 포함), 코스피·코스닥 합계가 기간마다 같음, 시장 표에 없는 주식은 합계로 잼, 체결일이 없으면 거부, 고정 비율(`trade_rates`), 매수에는 세금이 없음, 원 미만 버림(수수료와 거래세·농특세 따로), ETF는 세금이 없고 ETF 수수료율, 뱅키스 수수료, 날만 바꾼 모델, 종목 정보에서 시장 표 만들기, 옛날·틀린 비율 거부 |
| [allocation/test_allocator](../../../tests/unit/roboframework/allocation/test_allocator.py) | [4. 자금 배분](#4-자금-배분): 주식 수 내림과 남는 돈의 현금화, 비용을 뗀 뒤 매매 뒤 현금이 음수가 되지 않음(가격이 크고 예산이 빠듯한 경우, 여러 매수를 같은 비율로 줄임, 건너뛴 보유가 현금을 쓴 경우, 수량에 따라 비용이 단조롭지 않은 비용 모델 포함, 매도 비용이 매도 금액과 현금을 넘으면 거부), 0.5%p 미만 차이의 건너뜀과 기준값 경계, 목표 비중 0인 보유 종목의 전량 매도, `kept`의 종목은 시가가 뛰어도 목표 비중이 0이어도 수량을 둠, 달러 종목·달러 현금·옵션 비중 거부, 원화가 아닌 종목과 옵션 보유를 그대로 둠(평가 금액·목표 주식 수·매매 수량에 넣지 않고 가격을 요구하지 않음, 원화가 아닌 음수 현금도 받음), 원화 현금이 음수면 매매하지 않고 미수 금액을 담음(입력 검사는 그대로 함), 가격 누락·0 이하 가격·음수 보유 같은 잘못된 입력, 비용 0 구현과 비율 구현으로 낸 값, 결과 값의 검사와 읽기 전용 복사, Rust 경로와 Python 경로가 무작위 입력에서 `as_tuple()`까지 같은 결과를 냄과 경로를 고르는 조건([4.4](#44-rust로-세는-경로)), 증권사·LLM 패키지를 가져오지 않음 |
| [allocation/test_fx_allocation](../../../tests/unit/roboframework/allocation/test_fx_allocation.py) | [7. 다중 통화·환전 배분](#7-다중-통화환전-배분): `FxQuote`·`FxConversion`·`MultiCurrencyAllocation` 값 검사, 원화·달러 혼합 목표의 기준 환율 평가와 정수 주식 수, 매도 뒤 단일 방향 환전(KRW→USD, USD→KRW, 왕복 없음), 스프레드 반영과 보수적 반올림(현금이 음수가 되지 않음, 스프레드 비용이 0 이상), `allow_fx=False`·`min_fx_krw`·잉여 한도 제한과 매수 비례 축소, 통화별 비용 모델 필수 검사·통화별 비용 합산·원화 환산 총비용, KRW 또는 USD 미수금 시 전체 매매·환전 중단, 파생상품 보유 보존과 목표 거부, `kept`와 `skip_threshold` 경계, 기존 원화 전용 `allocate` 불변 |

## 7. 다중 통화·환전 배분

원화(`KRW`)와 달러(`USD`) 주식·ETF를 함께 배분하고 부족한 통화만 단일 방향으로 환전하는 순수 모듈이다(M7-T2). [roboframework.allocation.fx](../../../src/roboframework/allocation/fx.py)에 있으며, 기존 원화 전용 [allocate](#42-allocate)와 Rust 경로는 바꾸지 않는다(S10, E3280).

### 7.1 FxQuote

[FxQuote](../../../src/roboframework/allocation/fx.py#FxQuote)는 명시적으로 넘기는 원·달러 환율과 스프레드다. 기본 환율은 두지 않는다.

- 필드: `krw_per_usd`(매매기준율, `Decimal`, 0보다 크고 유한), `as_of`(시간대가 있는 시각), `source`(빈칸 아닌 출처 문자열), `buy_usd_spread_rate`(KRW→USD 환전 스프레드율, 기본 0, `[0, 1)`), `sell_usd_spread_rate`(USD→KRW 환전 스프레드율, 기본 0, `[0, 1)`).
- [effective_buy_usd_rate](../../../src/roboframework/allocation/fx.py#FxQuote.effective_buy_usd_rate)는 `krw_per_usd × (1 + buy_usd_spread_rate)`, [effective_sell_usd_rate](../../../src/roboframework/allocation/fx.py#FxQuote.effective_sell_usd_rate)는 `krw_per_usd × (1 - sell_usd_spread_rate)`다.

### 7.2 FxDirection과 FxConversion

- [FxDirection](../../../src/roboframework/allocation/fx.py#FxDirection)은 `KRW_TO_USD`(`"krw_to_usd"`)와 `USD_TO_KRW`(`"usd_to_krw"`)다.
- [FxConversion](../../../src/roboframework/allocation/fx.py#FxConversion)은 환전 한 건이다: `direction`, `from_amount`(차감 금액, > 0), `to_amount`(입금 금액, > 0), `mid_rate`(> 0), `effective_rate`(> 0), `spread_cost_krw`(기준율 대비 스프레드 비용, >= 0). KRW→USD면 `effective_rate >= mid_rate`, USD→KRW면 `effective_rate <= mid_rate`를 검사한다.

### 7.3 MultiCurrencyAllocation

[MultiCurrencyAllocation](../../../src/roboframework/allocation/fx.py#MultiCurrencyAllocation)은 다중 통화 배분 결과다. 매핑 필드는 읽기 전용 복사본(`MappingProxyType`)이다.

- `target_shares`, `trades`: 원화·달러 배분 대상 종목의 매매 뒤 보유 수량과 매매 수량.
- `fx_conversions`: 0건 또는 1건의 [FxConversion](#72-fxdirection과-fxconversion) 튜플(왕복 환전 없음).
- `costs`: 통화별 매매 비용(`KRW`, `USD` 포함, 0 이상).
- `total_cost_krw`: `costs[KRW] + costs[USD] × mid_rate + 환전 스프레드 비용 합`.
- `cash`: 매매·환전 뒤 현금(`KRW`, `USD` 포함).
- `total_value_krw`: 매매 전 기준율 환산 총평가액(원화).
- `unpaid`: 음수 현금 통화의 미수 금액. 하나라도 있으면 매매·환전을 모두 하지 않고 비용은 0이다.

### 7.4 allocate_multi_currency

[allocate_multi_currency](../../../src/roboframework/allocation/fx.py#allocate_multi_currency)`(*, target, holdings, cash, prices, fx, cost_models, skip_threshold=Decimal("0.005"), kept=frozenset(), allow_fx=True, min_fx_krw=Decimal(0)) -> MultiCurrencyAllocation`

1. 입력과 타입을 검사한다. 배분 대상은 `KRW`·`USD` 주식·ETF이고, 옵션·선물은 보유 시 그대로 두며 목표 비중이 0보다 크면 거부한다. 활성 종목이 있는 통화는 `cost_models`에 비용 모델이 반드시 있어야 한다.
2. `KRW` 또는 `USD` 현금이 음수(미수금)이면 매매·환전을 모두 중단하고 `unpaid`에 담는다.
3. 기준율(`fx.krw_per_usd`)로 전체 평가액 `V`(원화)를 계산하고, 종목마다 `kept`·전량 매도·`skip_threshold`·내림 규칙을 원화 환산 금액 기준으로 적용해 목표 수량을 정한다.
4. 통화별 매도를 먼저 계산해 매도 비용을 뺀 뒤 사용 가능한 현금 `available[c]`를 구한다. 매도만으로 현금이 음수가 되면 `ValueError`다.
5. `allow_fx=True`이고 한 통화가 부족하면서 다른 통화가 남으면 단일 방향으로 환전한다. 수취액은 통화 단위(KRW `1`, USD `0.01`)로 내림하고 차감액은 잉여 한도 안에서 보수적으로 절상해, 환전 뒤 현금이 음수가 되거나 허위 현금이 생기지 않게 한다. 환전 원화 규모가 `min_fx_krw`보다 작으면 건너뛴다.
6. 통화별 매수는 환전 뒤 `available[c]` 안에서 기존 `_buy` 로직(예산 초과 시 비례 축소와 이분 탐색)으로 계산한다.
