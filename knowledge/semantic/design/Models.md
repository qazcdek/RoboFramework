# 투자 모델 설계

이 문서는 엔진이 갈아 끼우는 투자 모델(예측 모델과 매매 정책)의 입출력 명세와, 모델마다 붙는 설명서의 타입과 파일 형식의 상세 설계다. 모듈 구조, 공개 심볼과 그 동작, 아직 정하지 않은 것, 테스트를 정한다. 모델이 쓰는 시장·종목·봉 타입은 [외부 연결 설계의 공통 시장 타입](Connectors.md#3-공통-시장-타입)에, 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 투자 모델은 둘로 나눈다. 예측 모델 `PredictionModel`은 통계량을 받아 종목별 예측값과 확신도를 내고, 매매 정책 `TradingPolicy`는 통계량과 예측을 받아 종목별 목표 비중을 낸다. 둘을 나눠 같은 예측 모델에 다른 정책을, 같은 정책에 다른 예측 모델을 붙일 수 있게 한다.
- 다른 코드는 추상 클래스와 이 문서의 값 타입만 안다. 실제 모델(기본 제공 모델)은 M2에서 이 클래스를 상속해 만든다. 나중에 모델을 사고파는 플랫폼으로 넓혀도 모델은 설명서와 이 두 클래스로만 드러나므로 설계를 바꾸지 않아도 된다.
- 목표 비중은 주문이 아니다. 목표 비중은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로 자금 배분과 위험 관리를 거쳐서만 주문이 된다. 그래서 모델은 증권사와 LLM과 키에 닿지 않는다. `roboframework.models`는 `roboframework.market`, `roboframework.features`, 표준 라이브러리만 가져오고, `roboframework.broker`와 `roboframework.llm`을 가져오지 않는다. `roboframework.features`는 [기본 제공 모델](#10-기본-제공-모델)만 쓴다.
- 외부 연결과 같은 관례를 따른다([외부 연결 설계의 원칙](Connectors.md#1-원칙)). 값 타입은 바꿀 수 없는 dataclass(`frozen=True`, 키워드 전용)이고 만들 때 값을 검사한다. 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다. 추상 클래스의 공개 메서드는 입력을 검사하고, 구현이 채우는 보호 메서드(`_` 접두사)를 부른 뒤, 결과가 약속을 지키는지 검사한다. 구현은 보호 메서드와 설명서 속성만 채운다. 모든 호출은 동기다.
- 시각은 모두 시간대가 있는 `datetime`이고 `require_aware`로 검사한다.
- 설명서는 코드를 실행하지 않고 읽을 수 있는 JSON 파일로도 둔다([7. 설명서 파일](#7-설명서-파일)). 모델 코드는 나중에 격리해 실행하므로, 모델을 고르거나 검토하는 쪽이 모델 코드를 불러오지 않고도 무엇을 받고 내는지, 어떤 성과를 냈는지 알아야 하기 때문이다.

### 1.1 부동소수점과 Decimal의 경계

모델 안의 학습과 추론은 부동소수점을 쓴다. 금액·수량 계산으로 넘어가는 값만 `Decimal`이다. 경계는 목표 비중 하나다.

| 값 | 타입 | 이유 |
| --- | --- | --- |
| 통계량, 예측값, 확신도, 성과 지표 | `float` | 모델의 학습·추론과 평가 안에서만 쓴다. |
| 목표 비중 | `Decimal` | 자금 배분이 이 값에 금액을 곱해 주문 금액과 수량을 계산한다. |

- 통계량은 봉(`Decimal`)에서 만든다. `Decimal`을 `float`로 바꾸는 일은 통계량을 만드는 쪽(데이터 수집·추론 구성 요소)이 하고, 통계량 타입은 `float`만 담는다.
- 목표 비중을 `float`에서 `Decimal`로 바꾸는 일은 매매 정책 구현이 아니라 공개 메서드 [decide](#54-tradingpolicy)가 모든 정책에 같은 규칙으로 한다. 정책 구현은 `float` 비중을 낸다. 정책은 대부분 softmax처럼 `float`를 내고, 정책 코드는 격리해 실행하는 믿을 수 없는 코드라 반올림을 맡기지 않는다. 바꾼 결과는 `TargetWeights`의 엄격한 검사(`Decimal`, 0 이상 1 이하, 합이 정확히 1)를 다시 거친다.
- `decide`는 정책이 돌려준 종목·통화별 현금 `float` 비중을 다음처럼 바꾼다. 허용 오차는 0.000001, 자릿수는 소수 여섯째 자리(한 단위 0.000001)다.
  1. 값마다 `require_real`로 검사한다(`Decimal`, `bool`, `nan`, `inf`는 `ModelError`).
  2. 허용 오차보다 큰 음수(-0.000001 미만)가 있거나, 합(`math.fsum`)이 1에서 허용 오차보다 많이 벗어나면 `ModelError`다. 허용 오차 안의 작은 음수는 수치 오차로 보고 0으로 맞춘다.
  3. 값마다 그 `float`를 나타내는 가장 짧은 십진수(`repr`, 예: `0.6`)로 옮겨 정확한 유리수로 셈한다. `Decimal(w)`처럼 `float`의 이진 값을 그대로 옮기면 `0.6`이 `0.59999…`가 되어 내릴 때 한 단위가 잘리기 때문이다.
  4. 값을 통화별 묶음으로 나눈다. 묶음은 그 통화의 종목(`Instrument.currency`)들과 그 통화의 현금이다. 묶음마다 합을 구해 자릿수 단위로 내린다. 내린 묶음 합의 합이 1에 모자란 단위는 가장 많이 잘린 묶음부터 한 단위씩 더한다(최대 나머지 방식, 잘린 양이 같으면 통화 값 문자열 순). 그래서 묶음 몫의 합이 정확히 1이다. 허용 오차 안의 음수를 0으로 맞춘 탓에 내린 묶음 합의 합이 1을 넘으면 `ModelError`다.
  5. 묶음 안에서 종목 비중은 자릿수 단위로 내리고, 그 통화의 현금 비중은 묶음 몫에서 종목 비중의 합을 뺀 값으로 한다. 정책이 돌려준 그 통화의 현금 값은 묶음 합에만 쓰이고, 돌려주지 않았으면 현금 항목을 더한다. 그래서 종목을 내려 잘린 몫은 그 종목과 같은 통화의 현금에만 모이고, 반올림 때문에 통화 사이에 환전이 생기지 않는다. 한 통화 현금에 모이는 양은 많아야 그 통화의 종목 수 × 0.000001에 한 단위를 더한 것이라, 종목이 1,000개여도 0.001 안이다.
  6. 결과로 `TargetWeights`를 만든다. 검사를 어기면 `ModelError`다.
- 모델은 금액과 수량을 다루지 않는다. 계좌 금액, 현재 보유 수량, 주문 단위는 자금 배분과 위험 관리의 일이다.

## 2. 패키지 구조

```text
src/roboframework/models/
├── __init__.py        # 공개 심볼을 다시 내보냄
├── _checks.py         # 모델 패키지 안에서 함께 쓰는 값 검사 함수
├── values.py          # 통계량, 예측, 목표 비중
├── base.py            # PredictionModel, TradingPolicy, ModelError
├── manifest.py        # 설명서 타입
├── manifest_json.py   # 설명서를 JSON 파일로 쓰고 읽기
├── _ranks.py          # 종목군 안의 순위와 순위 상관
├── rank_linear.py     # 기본 제공 예측 모델 RankLinearModel
├── training.py        # RankLinearModel의 학습과 순위 상관 측정
├── model_folder.py    # RankLinearModel을 폴더에 저장하고 읽기
├── top_equal.py       # 기본 제공 매매 정책 TopEqualWeightPolicy
├── universe_return.py # 종목군 평균 수익률의 예측식과 그 학습
├── risk_premium.py    # 기본 제공 예측 모델 RiskPremiumModel
├── hyperparameters.py # 포트폴리오 전략의 하이퍼파라미터(포트폴리오 설계 2.5절)
├── portfolio.py       # PortfolioStrategy와 그 입출력 값, 옛 정책을 감싸는 전략
├── _portfolio_rules.py # 비용을 넘는 매매만 하는 하루의 순서
├── portfolio_strategies.py # 기본 제공 포트폴리오 전략 넷
├── index_forecast.py  # 지수 예측의 인터페이스, 견줄 대상, 재는 명령(16절)
├── index_foundation.py # 공개 지수 예측 모델 잇기(16절, 선택 의존성)
├── index_finetune.py  # Chronos-2의 구간별 LoRA 추가학습(16.5절, 선택 의존성)
└── index_baseline.py  # 강화학습에 쓰는 지수 평균: 0으로 당긴 과거 평균(16.8절)
```

- 패키지 루트 [roboframework.models](../../../src/roboframework/models/__init__.py)가 `_checks`와 `_ranks`를 뺀 모듈의 공개 심볼을 다시 내보내므로 `from roboframework.models import PredictionModel`처럼 가져온다. 학습 함수 안에서만 쓰는 `fit_coefficients`와 `fit_universe_return`도 내보내지 않는다.
- 기본 제공 모델은 [10. 기본 제공 모델](#10-기본-제공-모델)에 있다.
- 포트폴리오 전략(`hyperparameters`, `portfolio`, `_portfolio_rules`, `portfolio_strategies`)은 [포트폴리오 설계](Portfolio.md)가 정한다. `_portfolio_rules`는 내보내지 않는다.
- 지수 예측의 검사(`index_forecast`, `index_foundation`, `index_finetune`, `index_baseline`)는 연구용 명령이라 패키지 루트에서 내보내지 않고 모듈에서 가져온다([16](#16-지수-예측의-검사)).

## 3. 값 검사

[roboframework.models._checks](../../../src/roboframework/models/_checks.py)는 모델 패키지의 값 타입이 함께 쓰는 검사 함수를 둔다. `name`은 오류 메시지에 넣을 필드 이름이다. 시각과 `Decimal`과 식별자 문자열은 [공통 시장 타입의 검사 함수](Connectors.md#31-값-검사-함수)(`require_aware`, `require_decimal`, `require_text`)를 그대로 쓴다.

- [require_real](../../../src/roboframework/models/_checks.py#require_real)`(value: object, name: str) -> float`: `int`나 `float`가 아니면(`bool`, `Decimal` 포함) `TypeError`, 유한하지 않으면(`nan`, `inf`) `ValueError`를 낸다. 통과하면 `float`로 바꿔 돌려준다. JSON에서 읽은 `1`처럼 정수로 적힌 값도 받기 위해 `int`를 받는다. `Decimal`은 받지 않아 [1.1](#11-부동소수점과-decimal의-경계)의 경계가 흐려지지 않게 한다.
- [require_name](../../../src/roboframework/models/_checks.py#require_name)`(value: object, name: str) -> str`: 문자열이 아니면 `TypeError`, 소문자로 시작하고 소문자·숫자·`_`만 있는 이름(`^[a-z][a-z0-9_]*$`)이 아니면 `ValueError`를 낸다. 통계량, 예측 대상, 성과 지표의 이름에 쓴다. 이 이름은 JSON 키와 데이터 열 이름이 되므로 모양을 좁혀 둔다.
- [to_tuple](../../../src/roboframework/models/_checks.py#to_tuple)`(value: object, name: str) -> tuple`: 문자열·바이트이거나 반복할 수 없는 값이면 `TypeError`를 내고, 아니면 튜플로 바꿔 돌려준다. 항목의 타입은 부르는 쪽이 검사한다. 리스트나 집합을 받아도 바꿀 수 없는 값으로 담기 위해 쓴다.

## 4. 입출력 값

[roboframework.models.values](../../../src/roboframework/models/values.py)에 있다. 매핑을 담는 필드는 받은 매핑을 복사해 읽기 전용 매핑(`types.MappingProxyType`)으로 담는다. 그래서 만든 뒤 바깥에서 원본을 고쳐도 값이 바뀌지 않는다. 매핑을 담은 값은 비교(`==`)는 되지만 해시할 수 없다.

- [Observation](../../../src/roboframework/models/values.py#Observation)은 한 시각의 통계량 묶음이다. 두 모델이 받는 입력이다.
  - 필드: `as_of: datetime`(통계량이 기준으로 삼은 시각, 시간대 있음), `features: Mapping[Instrument, Mapping[str, FeatureValue]]`(종목별 통계량 이름과 값). 값은 숫자 하나이거나 [여러 날의 흐름](Features.md#87-여러-날의-흐름) [FloatSequence](../../../src/roboframework/features/sequence.py#FloatSequence)다(E341).
  - `features`가 매핑이 아니거나, 키가 `Instrument`가 아니거나, 종목별 값이 매핑이 아니면 `TypeError`. 통계량 이름은 `require_name`, 값은 `require_real`로 검사해 `float`로 담는다. 숫자의 묶음을 주면 하나씩 검사해 `FloatSequence`로 담는다. 빈 묶음은 `ValueError`다.
  - 종목이 하나도 없으면 `ValueError`. 종목마다 통계량 이름의 집합이 달라도 된다. 모델이 요구하는 통계량이 있는지는 모델의 공개 메서드가 설명서로 검사한다([5.2](#52-입력-검사)).
  - `as_of` 시점까지의 데이터만으로 만든 통계량이어야 한다. 이것을 지키는 것은 통계량을 만드는 쪽의 일이다.
  - 통계량의 이름과 계산 방법은 [통계량 설계](Features.md)가 정한다. 이 타입은 이름의 모양만 검사한다.
- [Prediction](../../../src/roboframework/models/values.py#Prediction)은 종목 하나에 대한 예측이다.
  - 필드: `value: float`(예측값), `confidence: float`(확신도).
  - 둘 다 `require_real`로 검사해 `float`로 담는다. `confidence`는 0 이상 1 이하여야 하고 어기면 `ValueError`다. 0은 전혀 믿지 않음, 1은 완전히 믿음이다.
  - 예측값이 무엇인지(예: 앞으로 5일의 수익률)는 설명서의 `prediction_name`이 정한다.
- [Forecast](../../../src/roboframework/models/values.py#Forecast)는 예측 모델이 한 시각에 낸 예측 묶음이다.
  - 필드: `as_of: datetime`(시간대 있음), `prediction_name: str`(`require_name`), `predictions: Mapping[Instrument, Prediction]`.
  - 키가 `Instrument`가 아니거나 값이 `Prediction`이 아니면 `TypeError`. 비어도 된다. 모델이 어느 종목도 예측하지 않을 수 있기 때문이다.
- [TargetWeights](../../../src/roboframework/models/values.py#TargetWeights)는 매매 정책이 낸 종목별·통화별 현금 목표 비중이다. [1.1](#11-부동소수점과-decimal의-경계)의 경계다.
  - 필드: `as_of: datetime`(시간대 있음), `weights: Mapping[Instrument, Decimal]`(종목 비중), `cash: Mapping[Currency, Decimal]`(통화별 현금 비중, `Currency`는 [공통 시장 타입](Connectors.md#32-시장과-통화)의 것). 둘 다 기본값이 없다.
  - 비중은 이 모델에 배분된 평가 금액에서 그 종목이나 그 통화의 현금이 차지할 몫이다. 현금은 무위험 자산 하나로 보고, 원화와 달러 현금을 따로 적는다. 종목 비중은 매수 보유만 표현하고 매도 포지션(음수 비중)은 없다. 하락에 거는 일은 인버스 ETF 같은 종목을 매수하는 것으로 한다. 없는 종목이나 통화의 비중은 0이다.
  - 어느 통화 현금을 얼마나 둘지는 정책이 정한다. 환전과 실제 금액 계산은 자금 배분의 일이다.
  - `weights`의 키가 `Instrument`가 아니거나 `cash`의 키가 `Currency`가 아니면 `TypeError`, 비중은 모두 `require_decimal`로 검사한다(`float`는 `TypeError`).
  - 종목 비중과 현금 비중은 모두 0 이상 1 이하이고, 종목 비중과 현금 비중을 모두 더하면 정확히 1이어야 한다. 어기면 `ValueError`다. 음수 비중은 `ValueError`이고, 0과 한 항목에 1(모두 그 종목이나 그 통화 현금)은 받는다. 합을 정확히 1로 해 현금이 암묵적인 나머지가 아니라 정책이 고른 항목이 되게 하고, 합이 1을 넘는 레버리지가 생기지 않게 한다. 레버리지와 종목·시장별 한도는 정책이 아니라 자금 배분과 위험 관리가 정한다. 정책의 목표가 레버리지를 가정하지 않게 해, 위험 관리가 막지 못한 레버리지가 정책에서 생기지 않게 하기 위해서다.
  - `weights`는 비어도 된다(모두 현금). 둘 다 비면 합이 0이라 `ValueError`다.

## 5. 추상 클래스

[roboframework.models.base](../../../src/roboframework/models/base.py)에 있다.

### 5.1 ModelError

[ModelError](../../../src/roboframework/models/base.py#ModelError)는 모델 구현이 실패했거나 약속을 어겼을 때 내는 예외다. 부르는 쪽(추론·백테스트 구성 요소)은 모델이 누가 만든 무엇이든 이 예외 하나로 실패를 다룬다. 모델 코드는 사용자나 에이전트가 만든 것일 수 있으므로, 공개 메서드는 보호 메서드 안에서 난 예외를 모두 `ModelError`로 감싼다(원래 예외는 `__cause__`에 남는다). 이미 `ModelError`면 그대로 낸다.

### 5.2 입력 검사

두 클래스의 공개 메서드는 보호 메서드를 부르기 전에 다음을 차례로 검사한다.

1. 설명서: `manifest`가 `ModelManifest`가 아니거나 `kind`가 클래스와 맞지 않으면(`PredictionModel`은 `ModelKind.PREDICTION`, `TradingPolicy`는 `ModelKind.POLICY`) `ModelError`. `manifest`를 읽다 예외가 나도 `ModelError`로 감싼다. 구현의 잘못이기 때문이다.
2. 통계량: `observation`이 `Observation`이 아니면 `TypeError`. 종목마다 시장이 설명서의 `markets`에, 자산 종류가 `asset_classes`에 없거나, 설명서의 `features`에 있는 통계량이 빠졌으면 `ValueError`. 설명서에 없는 통계량이 더 있는 것은 괜찮다. 여러 모델이 한 통계량 묶음을 함께 쓸 수 있게 하기 위해서다.

### 5.3 PredictionModel

[PredictionModel](../../../src/roboframework/models/base.py#PredictionModel)은 예측 모델 하나에 대한 추상 클래스다.

- `manifest`(추상 속성) `-> ModelManifest`: 이 모델의 설명서. `kind`는 `ModelKind.PREDICTION`이다.
- `predict(observation: Observation) -> Forecast`: [5.2](#52-입력-검사)대로 검사하고 `_predict(observation)`을 부른다.
  - `_predict`는 `Mapping[Instrument, Prediction]`을 돌려준다. `predict`는 이것을 `Forecast(as_of=observation.as_of, prediction_name=manifest.prediction_name, predictions=…)`로 묶어 돌려준다. 시각과 예측 대상 이름을 구현이 아니라 공개 메서드가 채워, 구현이 다른 시각이나 다른 이름을 붙일 수 없게 한다.
  - 돌려받은 값이 매핑이 아니거나, 값이 `Prediction`이 아니거나, 키가 `observation`에 없는 종목이면 `ModelError`. 일부 종목만 예측해도 된다.
- 구현은 `manifest`와 `_predict`만 채운다.

### 5.4 TradingPolicy

[TradingPolicy](../../../src/roboframework/models/base.py#TradingPolicy)는 매매 정책 하나에 대한 추상 클래스다.

- `manifest`(추상 속성) `-> ModelManifest`: 이 정책의 설명서. `kind`는 `ModelKind.POLICY`다. `prediction_name`은 이 정책이 받는 예측의 대상 이름이다.
- `decide(observation: Observation, forecast: Forecast) -> TargetWeights`: [5.2](#52-입력-검사)대로 검사한 뒤 예측을 검사하고 `_decide(observation, forecast)`를 부른다.
  - `forecast`가 `Forecast`가 아니면 `TypeError`. `forecast.as_of`가 `observation.as_of`와 다르거나, `forecast.prediction_name`이 설명서의 `prediction_name`과 다르거나, 예측의 종목이 `observation`에 없으면 `ValueError`. 다른 대상을 예측하는 모델의 출력을 정책이 잘못 받지 않게 하기 위해서다.
  - `_decide`는 종목 비중과 현금 비중을 한 매핑 `Mapping[Instrument | Currency, float]`으로 돌려준다. 합은 1이다. softmax처럼 현금 칸까지 한꺼번에 비중을 내는 정책이 그대로 돌려줄 수 있게 하기 위해서다.
  - `decide`는 [1.1](#11-부동소수점과-decimal의-경계)의 규칙으로 값을 `Decimal`로 바꾸고, 키가 `Currency`인 항목을 `cash`로, 나머지를 `weights`로 나눠 `TargetWeights(as_of=observation.as_of, weights=…, cash=…)`로 묶어 돌려준다.
  - 돌려받은 값이 매핑이 아니거나, 키가 `Currency`도 아니고 `observation`에 있는 종목도 아니거나, 값이 `require_real`을 어기거나, 허용 오차보다 큰 음수가 있거나, 합이 1에서 허용 오차보다 많이 벗어나거나, 바꾼 결과가 `TargetWeights`의 검사를 어기면 `ModelError`.
- 구현은 `manifest`와 `_decide`만 채운다.

## 6. 설명서

[roboframework.models.manifest](../../../src/roboframework/models/manifest.py)에 있다. 설명서는 모델 하나의 입출력 형식, 대상 시장, 보유 주기, 학습 기간, 필요한 데이터, 버전, 성과 기록을 담는다.

### 6.1 구성 타입

- [ModelKind](../../../src/roboframework/models/manifest.py#ModelKind)는 모델 종류다. `PREDICTION`(`"prediction"`, 예측 모델), `POLICY`(`"policy"`, 매매 정책).
- [Period](../../../src/roboframework/models/manifest.py#Period)는 기간이다. `start`, `end`(둘 다 `require_aware`). `start` 이상 `end` 미만의 반열린 구간이며 `start`가 `end`보다 늦거나 같으면 `ValueError`.
  - `overlaps(other: Period) -> bool`: 두 기간이 겹치면 참. 한쪽의 `end`가 다른 쪽의 `start`와 같으면 겹치지 않는다. `Period`가 아니면 `TypeError`.
  - `contains(other: Period) -> bool`: `other`가 이 기간 안에 들면 참. `Period`가 아니면 `TypeError`.
- [HoldingPeriod](../../../src/roboframework/models/manifest.py#HoldingPeriod)는 모델이 종목을 보유하려는 시간의 범위다. `minimum`, `maximum`(`timedelta`). 단타부터 몇 달까지 섞기 위해 범위로 둔다.
  - `timedelta`가 아니면 `TypeError`. 0 이하, 초 단위로 떨어지지 않음(마이크로초가 있음), `minimum`이 `maximum`보다 큼이면 `ValueError`.
- [DataRequirement](../../../src/roboframework/models/manifest.py#DataRequirement)는 모델이 필요한 데이터 하나다. `market: Market`, `interval: BarInterval`, `lookback: int`(`as_of`까지 몇 개의 봉이 필요한지).
  - 타입이 틀리면 `TypeError`(`lookback`에 `bool`도), `lookback`이 1보다 작으면 `ValueError`.
  - 데이터 수집 구성 요소가 이 값을 보고 어느 시장의 어느 주기 봉을 얼마나 모을지 정한다.
- [EvaluationSplit](../../../src/roboframework/models/manifest.py#EvaluationSplit)은 성과 기록이 어느 구간에서 났는지다.

| 값 | 뜻 |
| --- | --- |
| `TRAINING` (`"training"`) | 학습에 쓴 구간 |
| `VALIDATION` (`"validation"`) | 학습에 쓰지 않았지만 진화(모델을 고치고 고르는 과정)가 보는 검증 구간 |
| `HOLDOUT` (`"holdout"`) | 진화가 볼 수 없는 검증 구간 |
| `PAPER` (`"paper"`) | 모의투자 기록 |

- [Evaluation](../../../src/roboframework/models/manifest.py#Evaluation)은 성과 기록 하나다. 백테스트 결과와 모의투자 결과를 같은 모양으로 담는다.
  - 필드: `split: EvaluationSplit`, `period: Period`, `metrics: Mapping[str, float]`(지표 이름과 값).
  - 지표 이름은 `require_name`, 값은 `require_real`로 검사한다. 지표가 하나도 없으면 `ValueError`. 받은 매핑은 읽기 전용으로 복사해 담는다.
  - 지표 이름은 아직 고정하지 않는다. 권하는 이름은 `total_return`(기간 수익률), `sharpe_ratio`, `max_drawdown`(최대 낙폭, 0 이상의 비율), `trade_count`(매매 횟수)이며, 성과를 계산하는 백테스트 작업에서 정한다.

### 6.2 ModelManifest

[ModelManifest](../../../src/roboframework/models/manifest.py#ModelManifest)는 모델 하나의 설명서다.

| 필드 | 타입 | 뜻 |
| --- | --- | --- |
| `name` | `str` | 모델 이름. 소문자나 숫자로 시작하고 소문자·숫자·`_`·`-`만 쓴다(`^[a-z0-9][a-z0-9_-]*$`). 파일과 폴더 이름에 그대로 쓸 수 있게 한다. |
| `version` | `str` | 버전. `MAJOR.MINOR.PATCH`(앞에 0이 붙지 않는 0 이상의 정수 셋). 입출력 형식이 바뀌면 `MAJOR`를 올린다. |
| `kind` | `ModelKind` | 모델 종류 |
| `features` | `tuple[str, ...]` | 받는 통계량 이름. 각각 `require_name`. 같은 이름이 두 번 나오면 `ValueError`. 비어도 된다(예측만 보는 정책). |
| `prediction_name` | `str` | 예측 모델이면 내는 예측값의 대상, 매매 정책이면 받는 예측의 대상 이름(예: `forward_return_5d`). `require_name`. |
| `markets` | `frozenset[Market]` | 대상 시장. 비면 `ValueError`. |
| `asset_classes` | `frozenset[AssetClass]` | 대상 자산 종류. 비면 `ValueError`. |
| `holding_period` | `HoldingPeriod` | 보유 주기 |
| `data` | `tuple[DataRequirement, ...]` | 필요한 데이터. 같은 시장과 봉 주기가 두 번 나오면 `ValueError`. 비어도 된다. 대상 시장 밖의 데이터(예: 국내 종목을 예측하려고 미국 지수를 봄)도 적을 수 있다. |
| `training_period` | `Period \| None` | 학습 기간. 학습하지 않는 모델(규칙으로 된 정책)은 `None`. 기본값 `None` |
| `evaluations` | `tuple[Evaluation, ...]` | 성과 기록. 기본값 `()` |
| `description` | `str` | 사람이 읽는 설명. 비어도 된다. 기본값 `""` |

- 순서열과 집합 필드는 [to_tuple](#3-값-검사)로 받아 튜플이나 `frozenset`으로 바꿔 담으므로 리스트를 줘도 된다. 항목의 타입이 틀리면 `TypeError`다.
- 출력 형식은 종류가 정한다. 예측 모델은 `Forecast`(종목별 `float` 예측값과 0~1 확신도)를, 매매 정책은 `TargetWeights`(종목별·통화별 현금 `Decimal` 비중)를 낸다. 그래서 입출력 형식은 `kind`, `features`, `prediction_name`으로 모두 적힌다.
- 성과 기록의 구간 규칙: 학습 구간과 검증 구간이 섞이지 않게 만들 때 검사하고 어기면 `ValueError`를 낸다.
  - `TRAINING` 기록은 `training_period`가 있어야 하고 그 안에 들어야 한다.
  - `VALIDATION`, `HOLDOUT`, `PAPER` 기록은 `training_period`와 겹치면 안 된다.
  - `HOLDOUT` 기록은 어느 `VALIDATION` 기록과도 겹치면 안 된다. 진화가 본 구간이 진화가 볼 수 없는 구간에 섞이지 않게 하기 위해서다.
- 실전 투자에 쓸 수 있는지(`HOLDOUT`과 `PAPER`를 통과했는지) 판단하는 기준과 그 판단은 설명서가 아니라 모델을 실전에 올리는 구성 요소가 정한다. 설명서는 판단에 필요한 기록을 구간별로 나눠 담는 것까지 맡는다.

## 7. 설명서 파일

[roboframework.models.manifest_json](../../../src/roboframework/models/manifest_json.py)에 있다. 설명서는 UTF-8 JSON 파일로 쓰고 읽는다. 모델 폴더 안에 둘 때 권하는 파일 이름은 `manifest.json`이다.

### 7.1 형식

```json
{
  "format": "roboframework.model-manifest",
  "format_version": 1,
  "name": "momentum-kr",
  "version": "1.0.0",
  "kind": "prediction",
  "description": "",
  "features": ["return_20d", "volume_ratio_5d"],
  "prediction_name": "forward_return_5d",
  "markets": ["KR"],
  "asset_classes": ["etf", "stock"],
  "holding_period": {"minimum_seconds": 86400, "maximum_seconds": 864000},
  "data": [{"market": "KR", "interval": "1d", "lookback": 60}],
  "training_period": {"start": "2020-01-01T00:00:00+09:00", "end": "2023-01-01T00:00:00+09:00"},
  "evaluations": [
    {
      "split": "holdout",
      "period": {"start": "2024-01-01T00:00:00+09:00", "end": "2025-01-01T00:00:00+09:00"},
      "metrics": {"max_drawdown": 0.12, "total_return": 0.08}
    }
  ]
}
```

- `format`은 늘 `"roboframework.model-manifest"`이고 `format_version`은 지금 `1`이다. 형식을 바꾸면 `format_version`을 올리고 읽는 함수가 옛 판을 어떻게 다룰지 이 절에 정한다.
- 열거형은 값 문자열(`Market`은 `"KR"`, `AssetClass`는 `"stock"`, `BarInterval`은 `"1d"` 등)로 적는다. 집합 필드(`markets`, `asset_classes`)는 값 문자열의 사전 순으로 적는다. 같은 설명서는 늘 같은 바이트로 써져 차이를 비교하기 쉽게 하기 위해서다.
- 시각은 오프셋이 있는 ISO 8601 문자열(`datetime.isoformat()`)이다. 오프셋만 남고 시간대 이름(`Asia/Seoul`)은 남지 않지만, 시간대가 있는 `datetime`은 같은 순간이면 같다고 비교되므로 읽은 설명서는 쓴 설명서와 같다.
- 보유 주기는 초 단위 정수(`minimum_seconds`, `maximum_seconds`)다. JSON에 기간 타입이 없고, ISO 8601 기간 문자열은 표준 라이브러리로 읽지 못하기 때문이다.
- `training_period`가 없으면 `null`이다. 객체의 키 순서는 위 예시와 같고, 들여쓰기는 2칸, 한글은 그대로(`ensure_ascii=False`) 쓰고 파일 끝에 줄바꿈 하나를 둔다.

### 7.2 함수

- [ManifestFormatError](../../../src/roboframework/models/manifest_json.py#ManifestFormatError)는 설명서 JSON의 내용이 형식에 맞지 않을 때 내는 예외다. `ValueError`의 하위 예외다.
- [manifest_to_json](../../../src/roboframework/models/manifest_json.py#manifest_to_json)`(manifest: ModelManifest) -> str`: 설명서를 [7.1](#71-형식)의 JSON 문자열로 바꾼다. `ModelManifest`가 아니면 `TypeError`.
- [manifest_from_json](../../../src/roboframework/models/manifest_json.py#manifest_from_json)`(text: str) -> ModelManifest`: JSON 문자열에서 설명서를 만든다. `text`가 문자열이 아니면 `TypeError`. 다음이면 `ManifestFormatError`를 낸다.
  - JSON으로 읽을 수 없음, 최상위나 중첩 항목이 객체여야 할 자리에 객체가 아님.
  - `format`이나 `format_version`이 다름.
  - 필수 키가 빠짐, 모르는 키가 있음. 모르는 키를 무시하면 잘못 적은 키가 조용히 버려지기 때문이다.
  - 값의 타입이나 값이 설명서 타입의 검사를 어김(그 `TypeError`, `ValueError`를 감싼다). 정수 자리(`format_version`, `*_seconds`, `lookback`)에 `true`나 `1.0`이 오는 것도 여기에 든다.
- [write_manifest](../../../src/roboframework/models/manifest_json.py#write_manifest)`(manifest: ModelManifest, path: str | os.PathLike[str]) -> None`: `manifest_to_json`의 결과를 UTF-8로 파일에 쓴다. 파일이 있으면 덮어쓴다. `ModelManifest`가 아니면 파일을 건드리기 전에 `TypeError`. 폴더가 없는 등 파일 시스템 오류는 `OSError`를 그대로 낸다.
- [read_manifest](../../../src/roboframework/models/manifest_json.py#read_manifest)`(path: str | os.PathLike[str]) -> ModelManifest`: 파일을 UTF-8로 읽어 `manifest_from_json`으로 설명서를 만든다. 파일이 없으면 `FileNotFoundError` 등 `OSError`를 그대로 내고, UTF-8로 읽을 수 없으면 `ManifestFormatError`를 낸다.

## 8. 잠정 결정과 아직 정하지 않은 것

M1-T3에서 권하는 안으로 정한 것이다. 결정마다 고르지 않은 다른 선택지와 고른 이유를 함께 적는다. 바꾸려면 이 문서를 먼저 고친다.

| 결정 | 다른 선택지 | 고른 이유 |
| --- | --- | --- |
| 설명서 파일 형식은 JSON이다([7. 설명서 파일](#7-설명서-파일)). | TOML, YAML, pickle | 표준 라이브러리로 쓰고 읽을 수 있고, 코드를 실행하지 않으며, Supabase의 JSON 열과 데스크톱 앱(JavaScript)에서도 그대로 읽힌다. TOML은 표준 라이브러리로 쓰지 못하고, YAML은 의존성이 필요하며, pickle은 읽을 때 코드를 실행한다. |
| 목표 비중만 `Decimal`이고, 통계량·예측값·확신도·성과 지표는 `float`다. 정책 구현은 `float` 비중을 내고, `float`에서 `Decimal`로 바꾸는 일은 공개 메서드 `decide`가 모든 정책에 같은 규칙으로 한다([1.1](#11-부동소수점과-decimal의-경계)). | 정책 구현이 `Decimal`로 바꿔 냄(검토 대기 R3 전의 결정), 예측값까지 `Decimal` | 사용자가 검토 대기 R3에서 골랐다. 정책은 대부분 softmax처럼 `float`를 내고, 정책 코드는 격리해 실행하는 믿을 수 없는 코드라 반올림을 맡기지 않고 바깥의 믿을 수 있는 코드가 한 규칙으로 한다. 정책마다 반올림 코드를 되풀이하지 않아도 된다. 금액 계산으로 넘어가는 값은 여전히 `TargetWeights` 하나뿐이고 그 검사는 엄격한 그대로다. 모델 안의 학습·추론은 부동소수점을 그대로 쓸 수 있다. |
| 잘린 몫은 각 종목의 통화(`Instrument.currency`) 현금에 넣는다. 통화별 묶음의 합을 내리고 모자란 단위를 최대 나머지 방식으로 묶음에 나눈 뒤, 묶음 안에서 종목을 내리고 나머지를 그 통화 현금으로 한다([1.1](#11-부동소수점과-decimal의-경계)). | 정책 설명서에 기준 통화를 적고 잘린 몫을 모두 그 통화 현금에 넣음(검토 대기 R5 전의 결정), 가장 많이 잘린 종목에 더함, 통화를 고정(예: 늘 원화) | 사용자가 검토 대기 R5에서 골랐다. 기준 통화에 모으면 달러 종목에서 잘린 몫이 원화 현금이 되는 식으로 반올림 때문에 통화 사이에 환전이 생긴다. 묶음마다 몫을 정하면 각 통화에 둔 금액이 정책이 낸 값과 한 단위 안에서 같고, 설명서에 기준 통화를 적을 필요도 없다. 잘린 몫을 종목이 아니라 현금에 두는 것이 위험을 늘리지 않는 쪽이고, 종목에 더하면 결과가 값의 순서나 동점 처리에 따라 달라진다. |
| 허용 오차는 0.000001이다. 합이 1에서 이보다 많이 벗어나거나 이보다 큰 음수가 있으면 `ModelError`이고, 이 안의 음수는 0으로 맞춘다([1.1](#11-부동소수점과-decimal의-경계)). | 오차를 받지 않음(합이 `float`로 정확히 1), 큰 허용 오차(예: 0.001)나 합을 1로 다시 나눠 맞춤 | 사용자가 검토 대기 R6에서 골랐다. softmax의 `float` 합은 칸이 많아도 1에서 10⁻¹² 아래로만 벗어나므로 넉넉하다. 오차를 받지 않으면 맞는 정책도 실패한다. 허용 오차가 크거나 다시 나눠 맞추면 합이 틀린 정책의 잘못이 드러나지 않고 조용히 고쳐진다. 허용 오차 안의 음수를 0으로 맞춘 탓에 내린 묶음 합의 합이 1을 넘는 드문 경우는 `ModelError`로 끝낸다. |
| 자릿수는 소수 여섯째 자리(한 단위 0.000001)이고 내린다(`ROUND_DOWN`)([1.1](#11-부동소수점과-decimal의-경계)). | 넷째 자리(0.0001, 1bp, 검토 대기 R7 전의 결정), 가장 가까운 값으로 반올림 | 사용자가 검토 대기 R7에서 골랐다. 넷째 자리면 종목이 1,000개일 때 한 통화 현금에 0.1까지 쏠릴 수 있지만, 여섯째 자리면 0.001 안이다. 1억 원을 배분해도 한 단위가 100원이라 주식 한 주 가격보다 훨씬 작으므로, 자릿수를 늘려 자금 배분의 주문 수량 계산이 달라지지 않는다. 내리면 칸마다 원래 값 이하라 합이 1을 넘지 않고, 반올림하면 합이 1을 넘거나 모자랄 수 있다. |
| 매수만 허용하고 현금은 통화별 항목으로 적는다. 종목 비중과 통화별 현금 비중은 모두 0 이상 1 이하이고, 모두 더하면 정확히 1이다(레버리지 없음). 하락에 거는 일은 인버스 ETF 같은 종목을 매수하는 것으로 한다([4. 입출력 값](#4-입출력-값)). | 음수 비중으로 매도 포지션 허용(비중마다 -1 이상 1 이하, 절댓값의 합이 1 이하), 종목 비중의 합을 1 이하로 두고 나머지를 통화 구분 없는 현금으로 봄, 레버리지 허용(합이 1 초과) | 사용자가 검토 대기 R1에서 매수만 허용하기로, E64에서 현금을 무위험 자산 하나로 보고 원화와 달러 현금을 따로 적기로 골랐다. 국내 개인 투자자의 공매도는 주식 차입과 담보 등 제약이 커서 매도 포지션을 정책의 목표로 두기 어렵고, 매수만으로도 인버스 ETF로 하락에 걸 수 있다. 현금을 통화별 항목으로 적으면 정책이 어느 통화로 현금을 들고 있을지를 직접 정하고, 합을 정확히 1로 맞춰 빠진 몫이 어디로 갔는지 드러난다. 레버리지와 한도는 자금 배분과 위험 관리가 정하게 해, 위험 관리가 막지 못한 레버리지가 정책에서 생기지 않게 한다. |
| 예측 모델과 매매 정책을 나누고, 둘 사이를 `prediction_name`으로 맞춰 본다([5.4](#54-tradingpolicy)). | 모델 하나가 통계량에서 목표 비중까지 냄, 예측 대상을 자유 문장으로 설명 | 같은 예측 모델에 다른 정책을, 같은 정책에 다른 예측 모델을 붙일 수 있다. 이름이 같은지로 맞지 않는 짝을 코드가 자동으로 막는다. |
| 구현 안에서 난 예외는 모두 `ModelError`로 감싼다(원래 예외는 `__cause__`)([5.1](#51-modelerror)). | 외부 연결처럼 예외를 그대로 내고 구현이 기본 예외로 감싸게 함 | 모델 코드는 사용자나 에이전트가 만든 것일 수 있어 구현이 감싸기를 지킨다고 믿을 수 없다. 부르는 쪽은 모델이 무엇이든 예외 하나로 실패를 다룬다. |
| 성과 기록의 구간 규칙: `TRAINING`은 학습 기간 안, `VALIDATION`·`HOLDOUT`·`PAPER`는 학습 기간과 겹치지 않음, `HOLDOUT`은 `VALIDATION`과도 겹치지 않음. 실전에 올릴지 판단하는 일은 설명서 밖에 둔다([6.2](#62-modelmanifest)). | 구간 종류만 적고 겹침은 검사하지 않음, 통과 여부를 설명서에 적음 | 진화가 본 구간이나 학습 구간이 진화가 볼 수 없는 검증 구간에 섞이면 검증이 뜻을 잃으므로, 설명서를 만들 때 막는다. 통과 기준은 실전에 올리는 구성 요소가 정할 일이라 설명서는 기록만 나눠 담는다. |
| 이름 형식: 모델 이름은 `^[a-z0-9][a-z0-9_-]*$`, 버전은 `MAJOR.MINOR.PATCH` 정수 셋, 통계량·예측 대상·지표 이름은 `^[a-z][a-z0-9_]*$`다([3. 값 검사](#3-값-검사), [6.2](#62-modelmanifest)). | 아무 비지 않은 문자열, 버전을 자유 문자열이나 정수 하나로 | 모델 이름은 파일·폴더 이름에, 통계량과 지표 이름은 JSON 키와 데이터 열 이름에 그대로 쓰므로 모양을 좁힌다. 정해진 버전 형식은 입출력 형식이 바뀐 것을 `MAJOR`로 알리고 버전끼리 비교할 수 있게 한다. |

아직 정하지 않은 것이다.

- 기본 제공 모델이 아닌 모델의 학습 방법과 저장 형식. 추상 클래스는 학습된 모델의 추론만 정하고, 학습과 저장은 모델마다 정한다([10. 기본 제공 모델](#10-기본-제공-모델)).
- 성과 지표의 이름과 계산 방법은 백테스트 작업에서 정한다.
- 격리 실행 방식이 정해지면, 격리 경계를 넘는 값(통계량, 예측, 목표 비중)의 직렬화 형식을 정한다.

## 9. 테스트

단위 테스트는 [엔진 설계의 테스트](Engine.md#4-테스트) 배치를 따라 `tests/unit/roboframework/models/` 아래에 둔다. 추상 클래스는 테스트 파일 안의 가짜 구현으로 약속(입력 검사, 결과 검사, 예외 감싸기)을 확인한다. 파일 쓰기와 읽기는 pytest의 임시 폴더에서 한다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [models/conftest](../../../tests/unit/roboframework/models/conftest.py) | 여러 테스트 모듈이 함께 쓰는 준비물: 국내·미국 종목, 기준 시각, 일부 필드만 바꾼 설명서를 만드는 함수 |
| [models/test_checks](../../../tests/unit/roboframework/models/test_checks.py) | [3. 값 검사](#3-값-검사): 실수, 이름, 튜플 바꾸기 |
| [models/test_values](../../../tests/unit/roboframework/models/test_values.py) | [4. 입출력 값](#4-입출력-값): 통계량 묶음, 예측, 예측 묶음, 목표 비중의 검사와 읽기 전용 복사 |
| [models/test_base](../../../tests/unit/roboframework/models/test_base.py) | [5. 추상 클래스](#5-추상-클래스): 설명서와 통계량 검사, 예측과 결정의 결과 검사, 정책의 `float` 비중을 합이 정확히 1인 `Decimal` 비중으로 바꾸기(잘린 몫이 그 통화 현금에만 감, 통화마다 현금을 더함, 무작위 softmax에서 늘 유효함, 허용 오차 밖의 합과 음수는 `ModelError`), 예외 감싸기, 증권사·LLM 패키지를 가져오지 않음 |
| [models/test_manifest](../../../tests/unit/roboframework/models/test_manifest.py) | [6. 설명서](#6-설명서): 기간, 보유 주기, 필요 데이터, 성과 기록, 설명서 필드 검사와 성과 기록의 구간 규칙 |
| [models/test_manifest_json](../../../tests/unit/roboframework/models/test_manifest_json.py) | [7. 설명서 파일](#7-설명서-파일): 쓰고 읽어 같은 설명서가 됨, 정해진 바이트, 형식 오류 |
| [models/test_ranks](../../../tests/unit/roboframework/models/test_ranks.py) | [10.1 모델의 식](#101-모델의-식)과 [10.4 순위 상관](#104-순위-상관): 순위, 동점, 순위 상관 |
| [models/test_rank_linear](../../../tests/unit/roboframework/models/test_rank_linear.py) | [10.2 RankLinearModel](#102-ranklinearmodel): 손으로 계산한 예측, 고정한 확신도, 계수와 설명서의 검사 |
| [models/test_training](../../../tests/unit/roboframework/models/test_training.py) | [10.3 학습](#103-학습)과 [10.4 순위 상관](#104-순위-상관): 정답 계수 되찾기, 학습 기간 뒤의 값을 바꿔도 같은 계수, 같은 입력에 같은 계수, 설명서, 구할 수 없는 계수, 검증 기간의 순위 상관 |
| [models/test_top_equal](../../../tests/unit/roboframework/models/test_top_equal.py) | [10.6 TopEqualWeightPolicy](#106-topequalweightpolicy): 종목 수 1·3·7·20의 정확한 비중, 시장이 크게 내릴 예측이면 현금 100%, 종목이 모자란 날, 0 이하인 예측을 뺌, 동점, 확신도를 보지 않음, 다른 예측 거부, 설명서 |
| [models/test_universe_return](../../../tests/unit/roboframework/models/test_universe_return.py) | [10.7.1 종목군 평균의 예측](#1071-종목군-평균의-예측): 손으로 계산한 기울기와 당기기, 시장 흐름을 쓰지 않는 설정, 증거가 없는 경우, 오차의 비 |
| [models/test_risk_premium](../../../tests/unit/roboframework/models/test_risk_premium.py) | [10.7 RiskPremiumModel](#107-riskpremiummodel): 손으로 계산한 예측, 종목마다 다른 시장 값 거부, 학습 기간 뒤의 시세와 금리를 바꿔도 같은 모델, 시장 흐름을 쓰는 설정과 저장 뒤의 구분, 학습과 검증의 오차, 내리는 시장과 높은 금리에서 현금 100%, 저장과 읽기 |
| [models/test_model_folder](../../../tests/unit/roboframework/models/test_model_folder.py) | [10.5 저장](#105-저장): 읽은 모델의 같은 예측, 쓰다가 멈춤, 덮어쓰기 거부, 깨졌거나 설명서와 맞지 않는 파일, 두 파일의 값과 바이트를 하나씩 바꿔 보기 |

## 10. 기본 제공 모델

중기 모멘텀 전략에 쓰는 예측 모델 둘과 매매 정책 하나(상위 종목을 같은 비중으로 사기)다. 예측 모델 [RankLinearModel](#102-ranklinearmodel)은 종목이 종목군 평균보다 얼마나 더 오를지를, [RiskPremiumModel](#107-riskpremiummodel)은 거기에 종목군 평균의 예측을 더하고 무위험 수익률을 뺀 값을 낸다. 매매에는 뒤의 것을 쓴다. 통계량, 종목군, 예측 대상은 [통계량 설계](Features.md)가 정한다. 목적은 돈을 버는 것보다 학습부터 추론까지 제대로 도는지 확인하는 것이라, 사람이 읽고 이해할 수 있는 가장 단순한 것으로 둔다.

### 10.1 모델의 식

`예측값 = Σ 계수(통계량) × 점수(통계량)`

- **점수**는 그날 종목군 안의 순위를 −0.5(가장 작음)부터 0.5(가장 큼)까지 고르게 편 값이다. 종목이 n개이고 작은 쪽부터 센 순위가 r(0부터)이면 `r ÷ (n − 1) − 0.5`다. 값이 같은 종목은 순위의 평균을 함께 받는다. 종목이 하나이거나 모든 값이 같으면 0이다. 학습과 예측이 같은 [rank_scores](../../../src/roboframework/models/_ranks.py#rank_scores)로 계산한다.
- 거래대금은 수백억이고 수익률은 0.1이라 그대로는 계수를 견줄 수 없다. 순위로 바꾸면 통계량 넷이 같은 크기가 되고, 값이 몇 배 튄 종목 하나가 계수를 끌고 가지 않는다.
- 그래서 계수는 "다른 통계량이 같을 때, 그 통계량이 종목군에서 가장 큰 종목과 가장 작은 종목의 20거래일 예측 수익률 차이"로 읽는다. 0.02면 2%p다.
- 절편은 없다. 예측 대상이 그날 종목군 평균을 뺀 값이고 점수의 평균도 0이라 절편은 늘 0이다.
- 점수는 함께 넣은 종목에 따라 달라진다. 예측할 때도 그날의 종목군 전체를 `Observation` 하나에 넣어야 한다. 일부만 넣으면 오류 없이 다른 값이 나온다.

### 10.2 RankLinearModel

[RankLinearModel](../../../src/roboframework/models/rank_linear.py#RankLinearModel)`(*, manifest: ModelManifest, coefficients: Mapping[str, float])`은 위 식으로 예측하는 `PredictionModel`이다. 만든 뒤 바꿀 수 없다.

- `manifest`, `coefficients`(읽기 전용, 설명서의 `features` 순서) 속성이 있다.
- 타입이 틀리면 `TypeError`. 설명서가 예측 모델이 아니거나, `features`가 비었거나, 계수의 이름이 `features`와 다르거나, 계수가 유한하지 않으면 `ValueError`다.
- 종목 모두에 예측을 준다.
- **확신도는 모든 종목에 `UNMEASURED_CONFIDENCE`(0.5)다.** 이 모델은 종목마다 예측이 얼마나 믿을 만한지 재지 않는다. 0.5는 확률이 아니라 "재지 않았다"는 표시이고, 매매 정책은 이 모델의 확신도로 종목을 가리지 않는다. 얼마나 맞는지는 [순위 상관](#104-순위-상관)으로 본다.

### 10.3 학습

[train_rank_linear_model](../../../src/roboframework/models/training.py#train_rank_linear_model)`(trading_days: Sequence[date], series: Mapping[Instrument, DailySeries], *, start: date, end: date, version: str, rates: Mapping[date, Decimal] | None = None) -> RankLinearModel`

- `start`와 `end`는 학습 기간의 첫날과 마지막 날(양 끝 포함)이다. [walk_forward](Backtest.md#62-워크포워드)의 `training_start`, `training_end`를 그대로 넣는다.
- **`end` 뒤의 자료는 학습에 들어가지 않는다.** 통계량을 재는 날은 `start`부터, 20거래일 뒤가 `end`를 넘지 않는 날까지다. 그래서 마지막 20거래일은 정답으로만 쓴다. `start` 앞의 시세는 통계량을 계산하는 데만 쓴다.
- 계수는 [fit_coefficients](../../../src/roboframework/models/training.py#fit_coefficients)`(features, targets) -> dict[str, float]`가 최소제곱으로 구한다. `compute_features`와 `compute_future_excess_returns`의 결과를 받아, 모든 날 모든 종목을 같은 무게로 놓고 예측과 정답의 차이를 제곱한 합이 가장 작은 계수를 정규방정식으로 푼다. 식으로 바로 풀고 무작위가 없으므로 같은 입력이면 같은 계수가 나온다. 정규화 같은 조절값도 없다.
- 이웃한 날의 정답은 19거래일이 겹친다. 그래서 자료의 수만큼 독립된 증거가 있는 것이 아니며, 계수의 유의성은 계산하지 않는다.
- 설명서는 이렇게 채운다: `name`은 `momentum-<시장 소문자>`(`momentum-kr`), `version`은 인자, `features`는 `FEATURE_NAMES`, `prediction_name`은 `PREDICTION_NAME`, 자산 종류는 주식, 필요한 데이터는 일봉 `FEATURE_WINDOW`개, 보유 주기는 최소와 최대가 모두 28일(20거래일을 한 주 5거래일로 바꾼 달력 날짜), `training_period`는 `start` 0시부터 `end` 다음 날 0시까지(시장 시간대)다. 성과 기록에 학습 구간의 `mean_rank_correlation`과 `day_count`를 넣고, 순위 상관을 잴 수 있는 날이 없으면 비운다.
- `rates`는 없어도 되고, 주어도 모델이 달라지지 않는다. [RiskPremiumModel의 학습 함수](#1072-학습과-오차)와 같은 모양으로 부를 수 있게 하기 위해서다. [run_walk_forward](Backtest.md#63-run_walk_forward)에 둘 가운데 어느 것이든 넣을 수 있다.
- 다시 학습하면 부르는 쪽이 새 `version`을 준다. [홀드아웃 평가](Backtest.md#7-홀드아웃-잠금)가 버전마다 한 번이기 때문이다.
- `start`나 `end`가 거래일이 아니거나, `start`가 `end`보다 늦거나, 정답이 있는 종목군이 하루도 없거나, 계수를 하나로 정할 수 없으면(모든 종목의 통계량이 같거나 두 통계량의 순위가 늘 같음) `ValueError`다. 타입이 틀리면 `TypeError`다.
- 학습할 날은 [training_day_range](../../../src/roboframework/models/training.py#training_day_range)가, 최소제곱은 [roboframework.models._least_squares](../../../src/roboframework/models/_least_squares.py)의 [fit_rank_coefficients](../../../src/roboframework/models/_least_squares.py#fit_rank_coefficients)가 계산한다. [새 틀의 선형 구조](#113-모델-구조를-더하기)도 같은 함수를 쓴다.

### 10.4 순위 상관

[measure_rank_correlation](../../../src/roboframework/models/training.py#measure_rank_correlation)`(model: PredictionModel, trading_days, series, *, start: date, end: date, rates: Mapping[date, Decimal] | None = None) -> RankCorrelation`은 날마다 종목군의 예측 순위와 실제 예측 대상의 순위가 얼마나 같은지(스피어만 상관, [rank_correlation](../../../src/roboframework/models/_ranks.py#rank_correlation)) 잰다. 1이면 순서가 똑같고, 0이면 관계가 없고, −1이면 거꾸로다.

- 학습 기간과 검증 기간에 똑같이 쓴다. `start`와 `end`의 뜻은 학습과 같아 `end` 뒤의 자료를 쓰지 않는다. 학습 기간의 값은 실제보다 좋게 나오므로 판단은 검증 기간의 값으로 한다.
- [RankCorrelation](../../../src/roboframework/models/training.py#RankCorrelation): `daily`(날짜별 상관, 읽기 전용), `undefined_days`(예측이나 정답이 모두 같거나 종목이 하나뿐이라 잴 수 없던 날), `mean`(`daily`의 단순 평균, 없으면 `None`).
- 모델에 넣는 `Observation`의 `as_of`는 그날 20시 30분(시장 시간대)이다. [백테스트의 as_of](Backtest.md#43-pastmarketdata)와 같다.
- 종목군이 빈 날(자료의 처음 약 6개월)은 어느 쪽에도 없다. 기간 안에 종목군이 있는 날이 하나도 없으면 `ValueError`다.
- `rates`는 [compute_features](Features.md#41-compute_features)에 그대로 넘긴다. 금리 통계량이 필요한 모델([RiskPremiumModel](#107-riskpremiummodel))이면 주어야 하고, 없으면 `ValueError`다.
- 예측 대상이 무위험 수익률과의 차이인 모델도 똑같이 잰다. 하루 안에서는 모든 종목에서 같은 값을 뺄 뿐이라 순위가 같다.
- 모델의 `prediction_name`이 `PREDICTION_NAME`도 `RISK_PREMIUM_NAME`도 아니거나 모델이 종목군의 일부만 예측하면 `ValueError`다. 자신 있는 종목만 골라 값이 좋아 보이는 일을 막는다. 기간의 오류는 학습과 같다.
- 한계: 실력이 없어도 순위 상관의 평균이 0.04~0.06은 나온다(첫 실행의 평가에서 확인, E319). 이만한 값은 예측이 맞는다는 근거가 되지 않는다. 순위만 재므로 예측의 크기가 맞는지도 알려 주지 않는다.

### 10.5 저장

모델 하나는 폴더 하나다. [roboframework.models.model_folder](../../../src/roboframework/models/model_folder.py)에 있다.

| 파일 | 내용 |
| --- | --- |
| `manifest.json` | [설명서 파일](#7-설명서-파일) |
| `coefficients.json` | 계수와, 두 파일을 함께 덮는 체크섬. 아래 형식 |

```json
{
  "format": "roboframework.rank-linear-model",
  "format_version": 1,
  "name": "momentum-kr",
  "version": "1.0.0",
  "coefficients": {
    "return_126d_skip_21d": 0.0123,
    "return_21d": -0.0045,
    "volatility_60d": -0.0081,
    "trading_value_60d": 0.0007
  },
  "sha256": "<16진수 소문자 64자>"
}
```

- `RiskPremiumModel`은 `format`이 `"roboframework.risk-premium-model"`이고, `coefficients` 다음에 종목군 평균의 예측식 세 값이 더 있다. 나머지 규칙은 모두 같다.

```json
  "universe_return": {
    "average_return": 0.0081,
    "average_feature": 0.1523,
    "slope": 0.0214
  },
```

- 둘 다 UTF-8 JSON이라 코드를 실행하지 않고 사람이 읽을 수 있다. 계수는 `float`를 그대로 되살리는 가장 짧은 십진수로 적으므로 읽은 모델의 예측은 저장 전과 똑같다.
- **체크섬**: `sha256`은 `manifest.json`의 바이트 전체에, 자기 값 자리를 `0` 64개로 둔 `coefficients.json`의 바이트 전체를 이어 붙인 것의 SHA-256이다. 자기 자신은 덮을 수 없어 그 자리만 0으로 두고 계산한다. 그래서 설명서의 학습 기간이나 버전이든 계수의 숫자든 공백이든, 두 파일에서 한 바이트만 달라져도 읽을 때 드러난다. 다른 모델의 설명서와 섞인 폴더도 드러난다.
  - 실수로 고쳤거나 디스크에서 손상된 것을 알아내기 위한 것이다. 파일을 고치고 체크섬까지 다시 계산해 넣는 사람은 막지 못한다. 그것을 막으려면 비밀 키로 하는 서명이 필요하다.
  - 줄바꿈이나 들여쓰기를 바꾸는 도구(편집기의 자동 정리 등)를 거친 파일도 읽지 못한다.
- [save_model](../../../src/roboframework/models/model_folder.py#save_model)`(model: RankLinearModel | RiskPremiumModel, folder: str | os.PathLike[str]) -> None`: 같은 상위 폴더에 이름이 `.`으로 시작하는 임시 폴더를 만들어 두 파일을 다 쓴 뒤 이름을 바꾼다. 쓰다가 멈추면 `folder`는 생기지 않는다. 상위 폴더가 없으면 만든다.
  - `folder`가 이미 있으면 `FileExistsError`다. 저장한 모델은 고치지 않고 새 버전으로 둔다. 평가한 모델과 실제로 쓰는 모델이 달라지지 않게 하기 위해서다.
  - 권하는 위치는 `<데이터 폴더>/models/<이름>/<버전>/`이다. 위치는 부르는 쪽이 정한다.
- [load_model](../../../src/roboframework/models/model_folder.py#load_model)`(folder) -> RankLinearModel | RiskPremiumModel`: `format`을 보고 저장한 종류의 모델을 만든다. 내용이 형식에 맞지 않거나, 모르는 키가 있거나, 이름·버전·통계량이 설명서와 다르거나, 체크섬이 맞지 않으면 [ModelFileError](../../../src/roboframework/models/model_folder.py#ModelFileError)(`ValueError`의 하위 예외)다. 설명서의 형식 오류도 이것으로 감싼다. 폴더나 파일이 없으면 `FileNotFoundError` 등 `OSError`를 그대로 낸다.

### 10.6 TopEqualWeightPolicy

[TopEqualWeightPolicy](../../../src/roboframework/models/top_equal.py#TopEqualWeightPolicy)`(*, count: int = 20)`는 예측값이 0보다 큰 종목 가운데 높은 `count`개를 같은 비중으로 사는 `TradingPolicy`다.

- **예측값이 0보다 큰 종목만 산다.** 0과 음수는 뺀다. 남은 종목에서 예측값이 큰 순서로 `count`개를 골라 `1 ÷ count`씩 준다. 예측값이 같으면 종목 코드가 앞선 종목이 먼저다.
- 0보다 큰 예측이 `count`개보다 적으면 그 종목들에 `1 ÷ count`씩만 주고 나머지는 원화 현금이다. 남은 종목에 몰아 주지 않는다. 종목이 적은 날 한 종목의 비중이 커지지 않게 하기 위해서다. 예측이 없거나 모두 0 이하이면 모두 원화 현금이다.
- 이 조건은 "예상 수익률이 무위험 자산보다 높은 것만 산다"는 뜻이다. 그래서 무위험 수익률을 이미 뺀 예측(`RISK_PREMIUM_NAME`, [RiskPremiumModel](#107-riskpremiummodel))만 받는다. 종목군 평균과의 차이를 예측하는 [RankLinearModel](#102-ranklinearmodel)의 예측은 거부한다. 그 예측이 0보다 크다는 것은 평균보다 낫다는 뜻일 뿐이라, 시장 전체가 내릴 것 같은 때에도 사게 되기 때문이다.
- **확신도는 보지 않는다.** 종목을 거르지도 비중에 곱하지도 않는다. 지금 모델의 확신도는 [재지 않았다는 표시](#102-ranklinearmodel)다.
- 1/3처럼 나누어떨어지지 않는 비중은 공개 메서드 `decide`가 [1.1](#11-부동소수점과-decimal의-경계)대로 내리고 잘린 몫을 원화 현금에 둔다. `count`가 3이면 종목마다 0.333333, 현금 0.000001이다.
- 지금 보유한 종목과 전날의 결정은 보지 않는다. 언제 다시 고르는지(주기)는 정책이 아니라 정책을 부르는 쪽이 정한다.
- `count`가 정수가 아니면 `TypeError`(`bool`도), 1보다 작으면 `ValueError`다. `count` 속성으로 읽는다.
- 설명서: `name`은 `top-<count>-equal-weight-kr`(기본 `top-20-equal-weight-kr`), `version`은 `2.0.0`(받는 예측이 바뀌어 `1.0.0`에서 올렸다), `features`와 필요한 데이터는 비어 있고, `prediction_name`은 `RISK_PREMIUM_NAME`, 시장은 국내, 자산 종류는 주식, 보유 주기는 [학습](#103-학습)과 같은 28일이다. 다른 대상의 예측은 [decide](#54-tradingpolicy)가 `ValueError`로 거부한다. 종목 수가 다르면 다른 정책이므로 이름에 넣는다.
- 학습하는 것이 없어 저장하지 않는다. `count`만 있으면 똑같이 다시 만들 수 있다.

### 10.7 RiskPremiumModel

[RiskPremiumModel](../../../src/roboframework/models/risk_premium.py#RiskPremiumModel)`(*, manifest: ModelManifest, coefficients: Mapping[str, float], universe_return: UniverseReturnFit)`은 종목의 20거래일 예상 수익률이 무위험 수익률을 넘는 몫을 예측하는 `PredictionModel`이다.

`예측값 = 종목군 평균의 예측 + 종목이 평균보다 더 오르는 몫의 예측 − 무위험 수익률`

- 종목이 평균보다 더 오르는 몫은 [10.1](#101-모델의-식)의 식 그대로다. `coefficients`가 그 계수다. 두 모델이 같은 [predict_by_rank](../../../src/roboframework/models/rank_linear.py#predict_by_rank)로 계산하고 [check_coefficients](../../../src/roboframework/models/rank_linear.py#check_coefficients)로 계수를 검사한다. 둘은 패키지 안에서만 쓴다.
- 무위험 수익률은 통계량 `RISK_FREE_FEATURE`의 값을 그대로 뺀다. 그날 알려진 금리라서 배울 것이 없다.
- 설명서의 `features`는 계수의 통계량과 `UNIVERSE_RETURN_FEATURE`, `RISK_FREE_FEATURE`다. 뒤의 둘은 종목마다 값이 같아야 하고, 다르면 `ModelError`다.
- `features`나 계수의 이름이 이와 다르거나, 설명서가 예측 모델이 아니거나 `prediction_name`이 `RISK_PREMIUM_NAME`이 아니면 `ValueError`, 타입이 틀리면 `TypeError`다. 속성 `manifest`, `coefficients`, `universe_return`은 바꿀 수 없다. 확신도는 [같은 이유로](#102-ranklinearmodel) 0.5다.

#### 10.7.1 종목군 평균의 예측

[UniverseReturnFit](../../../src/roboframework/models/universe_return.py#UniverseReturnFit)`(*, average_return: float, average_feature: float, slope: float)`의 식은 이렇다. `predict(feature)`가 계산한다.

`종목군 평균의 예측 = average_return + slope × (그날의 universe_return_126d − average_feature)`

- `average_return`은 학습 기간에서 날마다의 종목군 평균 20거래일 수익률의 평균, `average_feature`는 같은 날들의 `universe_return_126d`의 평균이다. 지난 6개월이 보통 때와 같았으면 과거 평균을 예측하고, 다르면 그 차이에 `slope`를 곱해 더한다.
- 통계량은 하나만 쓴다. 정답이 20거래일짜리라 이웃한 날끼리 겹쳐, 2년(약 500거래일)에 겹치지 않는 표본이 약 25개뿐이다. 통계량을 늘리면 우연을 외운다. 종목의 모멘텀과 같은 126거래일을 써서 새 길이를 고르지 않는다.
- **시장 흐름(기울기)을 쓸지는 학습할 때 고른다.** 기본은 쓰지 않는 쪽이고, 그때 `slope`는 늘 0이라 예측은 과거 평균 하나다. 실제 시세에서 둘의 [오차](#1072-학습과-오차)를 잰 뒤 어느 쪽을 쓸지 정한다(E292).
- **쓸 때도 과거 평균 쪽으로 당긴다.** `slope`는 최소제곱 기울기에 `max(0, 1 − (1 − r²) ÷ (r² × (m − 2)))`를 곱한 값이다. `r`은 통계량과 정답의 상관계수, `m`은 겹치지 않는 표본 수(날 수 ÷ 20)다.
  - 이 값은 기울기의 t 값을 `t`라 할 때 `1 − 1 ÷ t²`다. 우연만으로 나올 만한 크기(`t²`이 1 이하)면 기울기가 0이 되어 과거 평균만 쓰고, 증거가 뚜렷할수록 최소제곱에 가까워진다.
  - 사람이 고르는 조절값이 없다. 표본이 적어 조절값을 자료로 고르는 것도 믿을 수 없기 때문이다.
  - `m`이 2 이하이거나 통계량이나 정답에 변동이 없으면 기울기는 0이다.
- [fit_universe_return](../../../src/roboframework/models/universe_return.py#fit_universe_return)`(features: Sequence[float], returns: Sequence[float], *, uses_trend: bool) -> UniverseReturnFit`가 날짜별 값에서 구한다. `uses_trend`가 거짓이면 기울기를 구하지 않고 0으로 둔다. 길이가 다르거나 비었으면 `ValueError`다.

알고 쓸 한계는 다음과 같다.

- **과거 평균 자체가 정확하지 않다.** 20거래일 수익률의 표준편차가 6%면 표본 25개의 평균은 1.2%p쯤 틀릴 수 있다. 무위험 수익률은 연 3.5%라도 20거래일에 0.27%다. 그래서 학습 기간이 오르던 때였는지 내리던 때였는지가 현금 비중을 크게 좌우한다.
- **직선을 더한 것이 과거 평균보다 나을 것이라는 근거는 아직 없다.** 500거래일로 학습하는 가짜 자료 300번에서, 시장에 관계가 없을 때 검증 오차는 과거 평균의 1.07배(당기지 않은 최소제곱은 1.17배)였고, 약한 관계를 넣어도 1.02배(1.14배)였다. 당기면 해가 줄지만 없어지지는 않는다. `universe_return_126d`도 이웃한 날끼리 125일이 겹쳐 `m`이 세는 것보다 실제 증거가 적기 때문이다. 그래서 기본은 시장 흐름을 쓰지 않는 것이다.
- **수익률에 현금 배당은 넣지 않는다(S71, 사용자의 결정).** 한국투자증권의 수정주가에도 배당이 들지 않는 것을 확인했다. 수익률은 원주가와 주식 수 배율로 계산하는데([기준 가격과 수익률](Features.md#32-기준-가격과-수익률)), 현금 배당은 입력에 없다. 그러면 배당락만큼이 손실로만 잡혀 종목군 평균이 실제로 얻는 수익보다 낮게 나온다. 무위험 수익률은 이자를 모두 담은 값이므로, 견주면 현금 쪽으로 치우친다. 배당이 한 해 2%라면 20거래일에 약 0.15%p로, 같은 기간 무위험 수익률의 절반이 넘는다.
- 지난 6개월이 학습 기간에 없던 크기로 오르거나 내리면 직선을 그대로 늘여 예측한다.

#### 10.7.2 학습과 오차

[train_risk_premium_model](../../../src/roboframework/models/training.py#train_risk_premium_model)`(trading_days, series, *, rates: Mapping[date, Decimal], start: date, end: date, version: str, uses_market_trend: bool = False) -> RiskPremiumModel`

- `uses_market_trend`가 참이면 종목군 평균의 예측에 시장 흐름([10.7.1](#1071-종목군-평균의-예측))을 쓴다. 기본값은 거짓(과거 평균만)이다. `bool`이 아니면 `TypeError`다. [run_walk_forward](Backtest.md#63-run_walk_forward)에는 `functools.partial(train_risk_premium_model, uses_market_trend=True)`로 넣는다.
- **어느 설정으로 학습했는지는 설명서의 이름으로 안다.** 쓰지 않으면 `risk-premium-<시장 소문자>`(`risk-premium-kr`), 쓰면 `risk-premium-trend-<시장 소문자>`(`risk-premium-trend-kr`)다. 시장 흐름을 썼는데 증거가 약해 기울기가 0이 된 모델은 계수만 보면 쓰지 않은 모델과 같으므로 이름으로 구분한다. 저장 형식은 바뀌지 않는다. 이름이 다르면 [홀드아웃 평가](Backtest.md#7-홀드아웃-잠금)의 횟수도 따로 센다.
- `rates`를 뺀 인자와 기간의 뜻, 오류는 [10.3](#103-학습)과 같다. `end` 뒤의 시세와 금리는 들어가지 않는다. 계수는 `train_rank_linear_model`과 똑같다.
- 금리는 계수를 구하는 데 쓰이지 않는다. 학습 구간의 순위 상관을 재며 예측할 때만 쓴다.
- 설명서는 10.3과 같되 `name`은 위와 같고, `prediction_name`은 `RISK_PREMIUM_NAME`이고 `features`에 두 통계량이 더 있다. 학습 구간의 성과 기록에 `universe_return_error_ratio`(아래)를 더한다. 순위 상관이나 비를 잴 수 없으면 그 이름만 뺀다.

[measure_universe_return_error](../../../src/roboframework/models/training.py#measure_universe_return_error)`(model: RiskPremiumModel, trading_days, series, *, start: date, end: date) -> UniverseReturnError`는 종목군 평균의 예측이 과거 평균만 쓰는 것보다 나은지 [measure_error](../../../src/roboframework/models/universe_return.py#measure_error)로 잰다. 학습 기간과 검증 기간에 똑같이 쓰며, `end` 뒤의 자료를 쓰지 않는다. 금리는 필요 없다.

- [UniverseReturnError](../../../src/roboframework/models/universe_return.py#UniverseReturnError): `day_count`(잰 날 수), `model_error`(예측의 평균 제곱 오차), `average_error`(늘 `average_return`이라고 예측했을 때의 평균 제곱 오차), `ratio`(`model_error ÷ average_error`. `average_error`가 0이면 `None`).
- `ratio`가 1보다 작으면 과거 평균보다 낫고, 1이면 같고, 1보다 크면 못하다. `slope`가 0이면 늘 1이다. 학습 기간에서는 1을 넘지 않게 되어 있으므로 검증 기간의 값으로 판단한다.
- 견주는 과거 평균은 검증 기간에서도 **학습 기간의** 평균이다. 검증 기간의 평균은 그때 알 수 없던 값이다.
- 날마다의 값이 겹치므로 검증 기간이 짧으면 이 비도 크게 흔들린다.

### 10.8 정한 것과 다른 선택지

| 결정 | 다른 선택지 | 고른 이유 |
| --- | --- | --- |
| 통계량은 그날 종목군 안의 순위로 바꾼다. | 평균을 빼고 표준편차로 나눔(거래대금은 로그) | 튄 값에 흔들리지 않고 통계량마다 다른 처리가 필요 없으며 계수를 바로 읽을 수 있다. 1등이 2등보다 얼마나 앞서는지는 잃는다. |
| 확신도는 0.5로 고정한다. | 1로 고정, 예측값의 크기나 순위 상관으로 계산 | 1은 완전히 믿는다는 뜻이고, 계산한 값은 종목별 정확도를 재지 않고 그럴듯한 숫자를 만드는 것이다. |
| 매매 정책은 무위험 수익률을 뺀 예측값이 0보다 큰 종목만 산다. | 음수여도 순위에 들면 삼, 평균과의 차이가 0보다 크면 삼 | 사용자가 골랐다(E261, E267). 무위험 자산보다 나은 것만 산다. |
| 시장 전체의 값과 금리는 종목마다 같은 값의 통계량으로 넣는다. | `Observation`에 시장 값 칸을 새로 둠 | 추상 클래스와 값 타입을 바꾸지 않는다. 같은 값이 200번 되풀이되지만 크기가 작고, 값이 서로 다르면 모델이 거부한다. |
| 종목군 평균은 기본으로 과거 평균만 쓰고, 고르면 통계량 하나의 직선을 더하되 증거가 약하면 과거 평균으로 당긴다([10.7.1](#1071-종목군-평균의-예측)). | 하나로 고정, 당기지 않은 최소제곱, 당기는 세기를 사람이 정함 | 사용자가 실제 시세로 둘 다 잰 뒤 정하기로 했다(E292). 당기는 까닭은 이렇다. 겹치지 않는 표본이 25개쯤이라 최소제곱은 우연을 배우고, 세기를 고를 자료도 모자란다. 증거가 없으면 저절로 과거 평균만 쓰게 된다. |
| 폴더에 JSON 파일 둘로 저장한다. | 한 파일, Parquet, pickle | 설명서를 다른 모델과 같은 파일로 읽을 수 있다. 숫자 넷이라 Parquet은 과하고, pickle은 읽을 때 코드를 실행한다. |
| 체크섬은 `coefficients.json` 안에 두고 두 파일의 바이트를 함께 덮는다. | 체크섬 파일을 따로 둠, 파일마다 체크섬, 값만 골라 덮음 | 파일이 둘로 남고, 설명서와 계수가 한 쌍인지도 함께 확인한다. 바이트를 그대로 덮으면 무엇이 빠졌는지 따질 것이 없다. |
| 저장한 모델은 덮어쓰지 않는다. | 덮어쓰기 | 한 버전이 늘 같은 모델이어야 홀드아웃 평가의 기록이 뜻을 갖는다. |

## 11. 실험과 자기 개선

모델 에이전트가 학습·검증 기간, 학습 데이터, 예측 대상, 모델 구조를 바꿔 가며 새 예측 모델을 계속 학습하게 하는 틀이다(E297). 사용자가 [11.12](#1112-정한-것)처럼 정했다. models와 features의 몫은 [11.13](#1113-다른-패키지가-쓰는-것)과 [11.14](#1114-구현의-배치)에 있고, 실행기와 연구 설정은 backtest가 만든다. 옛 학습 함수와 저장 형식([10](#10-기본-제공-모델))은 backtest가 새 틀로 바꾼 뒤에 없앤다. 통계량과 예측 대상 쪽은 [통계량 설계 8절](Features.md#8-통계량과-예측-대상을-바꾸고-더하기)에 있다.

### 11.1 한눈에 보기

- 실험 하나는 설정 파일 하나다. 에이전트는 이 파일을 써서 제안하고, 믿을 수 있는 실행기가 읽어 학습하고 검증하고 기록한다.
- 설정 파일은 부품을 이름으로 고르고 값을 준다. 부품은 종목군, 통계량, 예측 대상, 모델 구조 네 종류다. 파일에 없는 계산이 필요하면 부품을 코드로 더한다.
- 실행기가 자료를 잘라서 부품에 넘기고, 예측을 다 적은 뒤에야 채점한다. 사람이 **검토한 부품**은 실수로 미래 자료를 볼 수 없다. 일부러 속이는 코드는 이것으로 막지 못하고 **격리 실행**이 막는다([11.5](#115-미래-자료를-막는-방법)).
- 시도는 모두 남고, 에이전트는 그 기록을 읽고 다음 실험을 제안한다.

```text
제안(실험 파일) → 검사 → 시도 기록 시작 → 구간마다 학습·검증 → 결과 기록 → 다음 제안
                                  └→ 사용자가 고른 것만 홀드아웃 평가
```

### 11.2 실험 파일

[Experiment](../../../src/roboframework/models/experiment.py#Experiment)는 바꿀 수 없는 값이고 JSON으로 쓰고 읽는다. 지금의 `RiskPremiumModel`(과거 평균만)과 504일 학습, 126일 검증을 적으면 이렇다.

```json
{
  "format": "roboframework.experiment",
  "format_version": 1,
  "periods": {"training_days": 504, "validation_days": 126},
  "universe": {"name": "top_trading_value", "params": {"days": 60, "size": 200}},
  "features": [
    {"name": "momentum", "params": {"days": 126, "skip_days": 21}},
    {"name": "momentum", "params": {"days": 21, "skip_days": 0}},
    {"name": "trading_value", "params": {"days": 60}},
    {"name": "volatility", "params": {"days": 60}}
  ],
  "target": {"name": "forward_return", "params": {"horizon_days": 20}},
  "architecture": {"name": "rank_linear_with_average", "params": {"uses_market_trend": false}},
  "seed": 0
}
```

| 항목 | 뜻과 검사 |
| --- | --- |
| `periods` | 학습과 검증의 거래일 수. 날짜는 길이에서 [walk_forward](Backtest.md#62-워크포워드)가 정하고 직접 적을 수 없다. 좋게 나오는 날짜만 고르는 일을 막는다. 실험의 순위는 늘 같은 252일로 매기므로([11.7](#117-시도-기록과-결과)), `validation_days`를 바꾸면 **모델을 다시 학습하는 간격**과 함께 보는 앞 기간의 길이만 바뀐다. |
| `universe`, `features` | 종목군과 통계량([통계량 설계](Features.md#8-통계량과-예측-대상을-바꾸고-더하기)). 같은 통계량을 값만 바꿔 여러 번 쓸 수 있다. 구조가 쓰지 않는 통계량은 적을 수 없다. `uses_market_trend`가 참이면 `universe_return`을 더 적는다. |
| `target` | 배울 정답. `horizon_days`가 예측 기간이다. |
| `architecture` | 모델 구조와 그 설정값([11.3](#113-모델-구조를-더하기)) |
| `seed` | 난수 씨앗. 난수를 쓰지 않는 구조면 결과가 달라지지 않는다. |
| `calibration` | 선택. [예측의 크기를 맞추는](#145-어디에-두고-어떻게-켜나) 방법. 없으면 맞추지 않는다. |

- **자료의 종류는 적지 않는다.** 고른 부품이 무엇을 쓰는지 밝히므로 거기서 저절로 나온다(`Experiment.data`). 지금 쓸 수 있는 종류는 일봉과 금리 둘이다. 새 종류(분봉, 재무제표 등)는 수집기와 "언제 알려지는 값인지"의 규칙이 필요해 사람이 더한다.
- 모르는 키, 없는 부품, 부품이 모르는 설정값이나 범위를 벗어난 값은 `ValueError`다. 열린 구간에 들어가지 않는 길이도 시세를 읽기 전에 거부한다. 빠진 설정값을 기본값으로 채우지 않는다. 나중에 기본값이 바뀌면 같은 파일이 다른 실험이 되기 때문이다.

**하나로 맞추기.** 뜻이 같은 파일은 같은 값이 되게, 읽을 때 이렇게 맞춘다. 저장할 때도 맞춘 모양으로 쓴다.

- `features`는 부품 이름, 그다음 설정값을 적은 JSON의 순서로 정렬한다. 구조도 이 순서로 열을 받으므로 순서가 결과를 바꾸지 않는다. 완전히 같은 통계량을 두 번 적으면 `ValueError`다.
- 부품은 설정값마다 종류(정수, 실수, 참·거짓, 정해 둔 글)를 밝힌다. 정수 칸의 `126.0`은 `126`으로 바꾸고 `126.5`와 `true`는 거부한다. 실수 칸은 모두 실수로 바꾸고 `-0.0`은 `0.0`으로 바꾼다. 무한대와 `NaN`은 거부한다.

**실험 ID**는 맞춘 값을 키 순서대로 빈칸 없이 적은 JSON과 쓴 부품의 판([11.4](#114-부품의-판과-코드))을 이어 붙인 것의 SHA-256이다. 이름은 에이전트가 짓지 않는다.

- `seed`는 빼고 계산한다. 씨앗만 바꿔 좋은 결과가 나올 때까지 돌리는 것을 같은 실험으로 보기 위해서다.
- 왜 해 보는지와 어느 실험에서 나왔는지는 실험이 아니라 제안에 적는다. 설명만 바꿔 새 실험이 되지 않게 한다.

### 11.3 모델 구조를 더하기

모델 구조는 추상 클래스 둘을 채워 더한다.

- [Architecture](../../../src/roboframework/models/architecture.py#Architecture): `name`, 쓸 수 있는 설정값과 범위, 받을 수 있는 열의 검사 `check_columns(columns, params)`, 꼭 필요한 통계량 `required_features(params)`(기본값은 없음. [예측 대상](Features.md#83-예측-대상)과 같다), `fit(examples, params, seed) -> FittedModel`, `load(files: Mapping[str, bytes]) -> FittedModel`, 시장 전체의 통계량을 종목 사이의 차이에만 쓰면 참인 `market_features_for_stocks`(기본 거짓, [14.5](#145-어디에-두고-어떻게-켜나)). GPU를 쓸 수 있는 구조는 그 아래의 [AcceleratedArchitecture](#128-장치-선택)를 채운다.
- [FittedModel](../../../src/roboframework/models/architecture.py#FittedModel): `predict(day: FeatureDay) -> tuple[float, ...]`(받은 줄의 순서대로), `to_files() -> Mapping[str, bytes]`. 파일은 이름과 바이트로만 주고받고, 실제로 쓰고 읽는 일은 실행기가 한다.

구조가 받는 값은 셋이다.

| 값 | 내용 |
| --- | --- |
| [Column](../../../src/roboframework/features/table.py#Column) | `name`(열 이름), `scope`. `scope`는 `"stock"`(종목마다 다른 값) 또는 `"universe"`(종목군 전체에 값 하나)다. |
| [FeatureDay](../../../src/roboframework/features/table.py#FeatureDay) | 하루의 종목군 전체. `columns`(`Column`의 튜플), `stock_rows`(종목마다 한 줄, `"stock"` 열의 순서대로)와 `universe_values`(`"universe"` 열의 순서대로 하루에 하나) |
| [TrainingExamples](../../../src/roboframework/features/table.py#TrainingExamples) | `columns`, `horizon_days`(정답의 예측 기간), `answer_days`([정답을 알기까지의 날](#151-들고-있는-날과-정답까지의-날). 주지 않으면 `horizon_days`), `days`(이른 날부터. 하루는 [ExampleDay](../../../src/roboframework/features/table.py#ExampleDay)`(features: FeatureDay, targets)`이고 정답은 줄과 같은 순서) |

- `scope`를 나누는 이유는, 종목군 전체의 값을 종목마다의 열로 알고 순위를 매기거나 표본 200개로 세는 잘못을 막기 위해서다. `horizon_days`는 서로 겹치지 않는 정답이 몇 개인지 셀 때, `answer_days`는 학습 구간 안에서 다시 나눌 때 띄울 간격에 쓴다.
- `TrainingExamples`에는 학습 구간의 것만 있고 정답의 마지막 날도 학습 구간 안이다. 시세와 검증 구간은 주지 않는다.
- **종목 코드, 종목 이름, 날짜는 어느 부품에도 주지 않는다.** "2023년의 그 종목"을 외워 쓰는 일을 어렵게 한다. 줄은 열 값의 순서로 정렬해, 줄의 자리로 종목을 알 수도 없게 한다. 종목과 짝짓는 일은 실행기가 한다. 값 자체로 어느 날인지 짐작하는 것까지 막지는 못한다([11.9](#119-남는-한계)).

실행기가 `FittedModel`을 공통 `PredictionModel` 하나([ExperimentModel](../../../src/roboframework/models/experiment_model.py#ExperimentModel))로 감싼다. 감싼 쪽이 예측값을 수익률로 바꾸고 **무위험 수익률을 빼서** `forward_risk_premium_<기간>d`를 낸다. 그래서 구조가 무엇이든 정책은 같은 뜻의 값을 받고, 무위험 수익률을 빼는 일을 새 구조가 빠뜨릴 수 없다.

지금의 두 모델은 이렇게 들어간다.

| 지금 | 틀 안에서 |
| --- | --- |
| `RankLinearModel` | 구조 `rank_linear` + 예측 대상 `forward_excess_return`(종목군 평균과의 차이). 연구용이고 매매에는 쓰지 못한다([통계량 설계](Features.md#83-예측-대상)). |
| `RiskPremiumModel` | 구조 `rank_linear_with_average` + 예측 대상 `forward_return`. 순위의 몫과 종목군 평균을 나눠 배우는 일은 구조 안에서 한다. |

**크기 맞추기와 함께 쓰기(I62).** 시장 지표를 종목 사이의 차이에만 쓰는 구조(지금은 부스팅 트리)는 [크기 맞추기](#145-어디에-두고-어떻게-켜나)와 함께 쓸 수 있다. 시장의 몫에 쓰는 `rank_linear_with_average`의 `uses_market_trend`는 그대로 함께 쓸 수 없다.

**순위로 바꾸는 선형 구조와 시장 지표(M2-T11).** `rank_linear`는 시장 전체의 통계량을 받지 않고, `rank_linear_with_average`는 `uses_market_trend`가 참일 때 종목군 평균의 예측에 쓸 시장 흐름 하나만 받는다. 이대로 둔다. 순위의 몫은 날마다 종목 사이의 순서만 배우므로 하루에 하나인 값을 더해도 순서가 바뀌지 않아 쓸 데가 없다. 시장 지표를 종목 지표와 곱해 넣어도 같은 날 모든 종목에 같은 수를 곱하면 순위가 그대로다([통계량 설계 10.3](Features.md#103-종목-지표와-곱한-네-쌍)). 시장 지표로 종목 지표의 쓰임을 바꾸는 일은 [부스팅 트리](#123-부스팅-트리)로 시험한다.

그다음 구조는 **그래디언트 부스팅 트리**([12.3](#123-부스팅-트리))다. 통계량 몇 개와 10만 줄 안팎의 표에 맞고, 통계량끼리의 관계를 배운다. 새 구조를 넣을 때 바뀌는 것은 이렇다.

| | 트리 | 신경망 |
| --- | --- | --- |
| 새로 쓰는 것 | `Architecture`와 `FittedModel` 하나씩 | 같음 |
| 새 의존성 | 트리 라이브러리 하나(사람이 승인) | 학습 라이브러리 하나. 크고, GPU를 쓸지 정해야 한다. |
| 모델 파일 | 라이브러리의 글 형식 | `safetensors`처럼 코드를 실행하지 않는 가중치 형식 |
| 같은 입력에 같은 모델 | 씨앗과 스레드 수를 고정 | 씨앗을 고정해도 기계마다 다를 수 있다. 저장한 모델의 예측만 같다고 약속한다. |
| 일찍 멈추기 | 학습 구간 안에서 다시 나눈다. 그 사이에 `answer_days`만큼 띄운다. | 같음 |
| 바뀌지 않는 것 | 실험 파일의 모양, 저장 폴더, 워크포워드, 정책, 시도 기록, 홀드아웃 | 같음 |

여러 날의 흐름을 통째로 받는 구조(시계열 신경망)는 지금의 `FeatureDay`로 부족하다. 필요해지면 `FeatureDay`에 지난 날들을 더하는 새 판을 만든다. 지금은 만들지 않는다.

### 11.4 부품의 판과 코드

부품의 계산이 바뀌면 같은 설정 파일이 다른 결과를 낸다. 그래서 부품마다 판을 둔다.

- **기본 제공 부품**(이 저장소의 코드): 손으로 올리는 정수 `revision`. 결과가 달라지게 고치면 올린다. 종목군 선택, 수익률 계산, 학습 자료 만들기처럼 부품 밖의 공통 계산을 결과가 달라지게 고칠 때도, 영향을 받는 부품의 판을 올린다. 파일의 해시를 쓰지 않는 이유는, 주석만 고쳐도 저장한 모델을 모두 읽지 못하게 되기 때문이다.
- **에이전트가 만든 부품**: 파일 하나에 부품 하나이고, 판은 그 파일의 SHA-256이다. 고치면 저절로 다른 실험이 된다. **주석만 고쳐도 새 실험이 된다.** 계산이 같은지를 코드만 보고 판정할 수 없어서이고, 이렇게 홀드아웃을 다시 평가하는 일은 분기마다의 상한([11.8](#118-에이전트가-바꿀-수-없는-것))만 막는다. 시도 기록에 예측 전체의 지문(SHA-256)을 남겨, 예측이 같은 두 실험은 사용자가 알아볼 수 있게 한다.
- 부품을 더하는 절차는 둘이 같다: 코드 작성 → [자동 검사](Features.md#84-자동-검사) → 목록에 등록. 하나라도 어기면 등록되지 않는다.
- 부품이 가져올 수 있는 모듈은 계산에 쓰는 것(`math`, `statistics` 같은 표준 라이브러리, 이 프로젝트의 부품 도구, 승인한 학습 라이브러리)으로 정해 두고 검사한다. 표준 라이브러리 전체를 허락하면 파일과 네트워크에 닿는다. **모듈마다 쓸 수 있는 이름도 정해 둔다.** 허락한 모듈도 안에 `sys` 같은 다른 모듈을 품고 있기 때문이다. `math`와 `itertools`는 밑줄 없는 이름 모두, `statistics`와 `collections.abc`는 `__all__`에 적힌 것, 나머지는 [part_checks](../../../src/roboframework/models/part_checks.py)에 하나씩 적은 것이다. `dataclasses`의 `asdict`와 `replace`는 기본 제공 부품만 쓴다. 글자로 적은 이름을 읽는 함수라서다. 이 목록은 실수를 잡는 장치이고, 일부러 돌아가는 코드는 막지 못한다. 막는 것은 격리다.
- **에이전트가 쓴 코드는 격리 실행(M5-T2)이 생긴 뒤에만 실행한다.** 제품 비전에서 정한 것이다. 그때까지 새 부품은 사람이 검토한 이 저장소의 코드로만 더하고, 에이전트는 설정 파일로만 실험한다.

### 11.5 미래 자료를 막는 방법

지금의 `run_walk_forward`는 검증 구간의 모든 날을 예측하게 해 순위 상관을 잰 다음, 같은 모델 객체로 같은 구간을 백테스트한다. 그래서 앞에서 본 값을 기억하는 모델은 백테스트에서 미래를 안다. 평가자가 그런 모델을 만들어 보니 총수익률이 2.1%에서 94.4%로 뛰었다. 지금의 선형 모델은 아무것도 기억하지 않아 해당하지 않지만, 틀에서는 순서를 바꾼다.

1. **학습**: 구간마다 학습 구간의 자료로 `fit`을 부르고 폴더에 저장한 뒤 객체를 버린다.
2. **예측**: 저장한 모델을 새로 읽어, 검증 구간을 **날짜 순서로 하루에 한 번씩만** 예측하게 하고 `PredictionTable`(날짜와 종목마다의 예측)에 적는다. 하루를 부를 때 그날까지의 통계량만 준다. 이른 구간부터, **구간 하나의 학습과 예측을 마친 뒤에 다음 구간을 학습한다.** 모든 구간을 먼저 학습하면, 뒤 구간의 학습 자료에 든 앞 구간의 검증 기간을 기억할 수 있다.
3. **백테스트**: 모든 구간의 예측이 끝난 뒤에 한다. 모델이 아니라 다 적은 표만 읽는다.
4. **채점**: 모든 구간의 예측과 백테스트가 끝난 뒤에 정답을 계산해 표와 견준다. 정답을 계산하는 코드는 예측 단계에 값을 넘기지 않는다.
5. 학습 구간의 순위 상관은 맨 끝에 모델을 새로 읽어 잰다.

이 순서면 모델이 본 것을 모두 기억해도 그날까지의 것이다. 홀드아웃 평가도 1을 뺀 같은 순서다.

| 때 | 하는 것 | 막는 것 |
| --- | --- | --- |
| M2 | 위의 순서, 실험마다 새 프로세스, 저장한 모델을 새로 읽기, 허락한 모듈 검사, [자동 검사](Features.md#84-자동-검사), 사람의 검토 | 검토한 부품의 실수. 앞의 실험에서 남은 값도 새 프로세스라 사라진다. |
| M5-T2 | 단계마다 새 격리 프로세스. 파일, 네트워크, 키를 막고 시간과 메모리를 제한한다. 예측 프로세스에는 하루치씩 보내고, 답을 받아야 다음 날을 보낸다. | 일부러 속이는 코드. 앞 단계에서 본 것을 파일 같은 곳에 남겨 두는 일도 막는다. |

### 11.6 저장 형식

모델 하나는 지금처럼 폴더 하나이고, 구조마다 다른 파일을 담도록 바꾼다.

| 파일 | 내용 |
| --- | --- |
| `manifest.json` | [설명서](#7-설명서-파일). 형식은 그대로다. `name`은 `exp-<실험 ID 앞 12자>`이고 실행기가 채운다. |
| `experiment.json` | [실험 파일](#112-실험-파일)과 부품마다의 판, 실험 ID, 엔진 버전, [학습한 장치](#128-장치-선택) |
| `model/` | 구조가 낸 파일. 선형 모델은 `coefficients.json`, 트리는 트리 파일 |
| `components/` | 에이전트가 만든 부품의 코드 사본. 읽을 때 실행하지 않고 판을 견주는 데만 쓴다. 격리 실행(M5-T2)과 함께 만들고, 그때까지 이 폴더가 있으면 모르는 파일로 보고 거부한다. |
| `calibration.json` | [예측의 크기를 맞춘 값](#146-계산의-순서와-저장). 켠 실험만 |
| `checksums.json` | 위 모든 파일의 이름과 SHA-256 |

- E246의 규칙을 지킨다. 임시 폴더에 다 쓰고 이름을 바꾸며, 덮어쓰지 않고, 모델의 내용이 바뀌거나 파일이 빠지거나 늘면 `ModelFileError`다. 체크섬까지 고치는 사람을 막지 못하는 것도 같다.
- 지금 형식과 다른 점은 체크섬을 `coefficients.json` 안이 아니라 따로 두는 것이다. 트리나 가중치 파일 안에는 체크섬을 넣을 자리가 없다.
- pickle처럼 읽을 때 코드를 실행하는 형식은 쓸 수 없다. 허락한 확장자(`.json`, `.txt`, `.safetensors`)만 저장한다.
- `checksums.json`은 다시 만든 것과 바이트까지 같아야 한다. 그래서 모든 파일에서 한 바이트만 바뀌어도, 빈 폴더가 늘어도 알아낸다. 오류에 늘거나 빠지거나 바뀐 파일의 이름을 보인다.
- 읽을 때 부품이 없거나 판이 다르면 예측하지 않고 `ModelFileError`다. 조용히 다른 값을 내지 않게 한다.
- 학습한 날짜는 설명서의 `training_period`에 있다. 폴더만으로 어떤 실험을 언제의 자료로 학습했는지 알 수 있고, 같은 시세가 있으면 다시 학습할 수 있다. 시세 자체는 담지 않는다.

### 11.7 시도 기록과 결과

`ExperimentJournal`은 시도마다 폴더 하나를 둔다. 실행기만 쓰고 에이전트는 읽기만 한다. 열린 구간의 결과만 들어 있다.

| 파일 | 내용 |
| --- | --- |
| `proposal.json` | 실험, 제안한 이유(`reason`), 바탕이 된 실험 ID(`parent`), 제안한 쪽, 시각. 학습 **전에** 쓴다. |
| `result.json` | 상태(`succeeded`, `failed`), 걸린 시간, 예측의 지문, 아래 결과. 실패하면 오류 종류와 메시지 |

- 시작할 때 먼저 적으므로 중간에 멈춘 시도도 횟수에 들어간다. 지우는 기능은 없다.
- 같은 실험 ID를 같은 연구 설정([11.8](#118-에이전트가-바꿀-수-없는-것))으로 다시 제안하면 돌리지 않고 앞의 결과를 준다. 실패하거나 멈춘 것만 다시 돌릴 수 있고, 다시 돌린 것도 시도로 센다.

에이전트가 읽는 결과는 이렇다.

| 묶음 | 값 |
| --- | --- |
| 비교 기간 | 열린 구간의 마지막 252거래일에서 잰 `adjusted_sharpe`(시장 영향을 뺀 성과)와 Sharpe, 정보비율, 최대 하락률, 회전율, 현금 비중 평균. **모든 실험이 같은 날짜로 잰다.** 줄은 `adjusted_sharpe`로 세운다. |
| 구간마다 | 날짜, 학습과 검증의 순위 상관 평균, 예측 오차의 비(과거 평균만 쓸 때와 견줌), 예측의 치우침(예측 평균 − 실제 평균), 그 구간의 수익률 |
| 우연과 견주기 | 지금까지의 시도 수, 우연의 기준(`chance_threshold`), 기준을 넘었는지 |

**여러 구간을 잇는 방법.** 비교 기간은 검증 구간 여러 개에 걸친다. 구간마다 새 현금으로 시작하면 첫 매수 비용이 거듭 들어가고, 검증 길이가 짧은 실험일수록 손해를 본다. 그래서 구간마다의 예측을 표 하나로 잇고, 비교 기간의 첫날에 새 현금으로 한 번만 시작해 끝까지 잇는다. 구간이 바뀌어도 보유 종목과 현금은 그대로이고, 고르는 날에 그 날짜를 맡은 모델의 예측을 쓴다. 첫날에는 바로 앞 고르는 날의 예측으로 산다. 그날이 첫 검증 구간 앞이면 첫 모델이 예측하며, 간격 안의 날이라 학습 구간과 겹치지 않는다. 검증 구간 전체의 성과도 같은 방법으로 한 번 더 이어서 재고, 구간마다의 수익률은 거기서 잘라 낸다. 검증 구간이 비교 기간을 다 덮지 못하는 실험은 거부한다.

**시장 영향을 뺀 성과.** 실험은 모두 같은 시장을 타므로, 시장이 오르면 실력이 없어도 Sharpe가 높다. 날마다의 전략 수익률을 기준 바구니의 수익률로 직선 회귀하고, 남는 몫으로 잰다.

- `전략 = α + β × 기준 바구니 + 나머지`로 놓고 `adjusted_sharpe = α ÷ (나머지의 표준편차) × √252`다. 내내 현금이라 나머지가 없으면 0이다.
- 매매할 수 없는 예측 대상의 실험은 순위 상관만 적고 줄을 세우지 않는다. 시도 횟수에는 든다.
- 단순히 빼지 않는 이유는 현금 때문이다. 현금을 늘 들고 있는 전략은 시장이 내리기만 해도 단순 차이가 좋아 보인다.
- 기준 바구니는 거래대금 상위 200종목을 같은 비중으로 담고 20거래일마다 다시 고른 것이다. 비용은 빼지 않는다. 실험이 종목군을 바꿔도 이 바구니는 고정이다.

**우연의 기준.** 시도가 N번일 때 `chance_threshold = max(1, s) × Φ⁻¹(0.95^(1/N))`이다. `s`는 시도들의 `adjusted_sharpe`의 표준편차(두 번보다 적으면 0), Φ⁻¹은 표준정규분포의 역함수다.

- 뜻: 실력 없는 실험만 N번 했을 때 가장 좋은 것이 이 값을 넘을 확률이 5% 이하다. 값은 1번이면 1.64, 20번 2.80, 100번 3.28, 1,000번 3.88이다.
- 하한 1은 252일로 잰 연 Sharpe의 오차가 약 1이기 때문이다. 시도가 서로 비슷하면 `s`가 작아지는데, 하한이 없으면 기준까지 낮아진다.
- 실력 없는 최고값의 **평균**을 기준으로 쓰지 않는다. 절반 가까이는 평균을 넘기 때문이다. 아래 표의 "평균 기준"이 그것이다.

실력 없는 실험만 만들어 가장 좋은 것이 기준을 넘은 비율을 쟀다. 252일, 시장의 연 Sharpe −1·0·1, 실험끼리의 상관 0·0.5·0.9, 시도 20번(3,000회)과 100번(1,000회)이고, 주식 비중은 모두 100%이거나 실험마다 30~100%다. 칸은 그 안의 최소~최대다.

| 기준 | 주식 100% | 주식 30~100% |
| --- | --- | --- |
| Sharpe 그대로 + 평균 기준, 하한 없음(앞의 안) | 16~85% | 15~84% |
| 단순 차이 + 5% 기준 | 1~4% | 0.1~11% |
| 시장 영향을 뺀 성과 + 평균 기준, 하한 1 | 3~40% | 4~39% |
| **시장 영향을 뺀 성과 + 5% 기준, 하한 1** | **1~4%** | **0.4~4%** |

이 기준이 하지 못하는 것이 둘 있다.

- **앞 결과를 보고 고쳐 가면 5%가 지켜지지 않는다.** 가장 좋은 것을 조금씩 바꾸며 나아가는 모의실험에서, 바꿀 수 있는 방향이 5개면 4~6%였지만 20개면 시도 20번에 16%, 100번에 54%, 50개면 23%와 84%였다. 자기 개선 순환이 바로 이렇게 움직인다. 그래서 넘었다고 실력이 확인된 것이 아니고, 확인은 홀드아웃과 모의투자가 한다.
- **진짜 실력도 대부분 넘지 못한다.** 실제 값이 1인 실험이 넘을 확률은 시도 20번에 3%, 100번에 1%이고, 2여도 21%와 10%다. 252일이 짧아서다. 그래서 기준을 못 넘은 실험을 버리지 않고, "우연으로도 설명된다"는 표시로만 쓴다.

여러 번 시도하면 최고값이 부풀려진다는 생각은 Bailey와 López de Prado의 [Deflated Sharpe Ratio](https://papers.ssrn.com/abstract=2460551)와 같다. 식은 그 논문의 것이 아니라, 서로 독립인 N개의 최고값이 따르는 분포에서 바로 구한 것이다.

### 11.8 에이전트가 바꿀 수 없는 것

다음은 실험 파일에 자리가 없고 `ResearchSettings`(연구 설정) 하나에 모은다. 사람이 정하고 에이전트는 읽기만 한다. 결과마다 쓴 연구 설정을 남기고, 설정이 다른 결과는 서로 견주지 않는다.

| 항목 | 지키는 방법 |
| --- | --- |
| 홀드아웃 경계(R9) | 실행기가 [split_holdout](Backtest.md#61-홀드아웃-경계)으로 정하고, 부품에는 `open_end`까지의 자료만 잘라 넘긴다. |
| 홀드아웃 앞의 간격 | 실험과 관계없이 고정 210거래일이다. 통계량 창 + 정답까지의 날이 이보다 긴 실험은 거부한다([11.10](#1110-함께-바뀌는-것)). 학습과 검증 사이의 간격은 이것이 아니라 정답까지의 날이다. |
| 미래 자료 막기 | [11.5](#115-미래-자료를-막는-방법)의 순서 |
| 비용, 시작 현금 | 연구 설정의 값 |
| 매매 정책 | 상위 20종목 같은 비중으로 고정한다. 정책까지 함께 바꾸면 모델이 좋아진 것인지 알 수 없다. |
| 무위험 자산보다 나은 것만 사기(E261, E267) | `ExperimentModel`이 무위험 수익률을 빼고, 정책은 그 예측만 받는다([11.3](#113-모델-구조를-더하기)). |
| 비교 기간, 기준 바구니, 우연의 기준, 시도 기록, 실험 ID | 실행기가 정하고 쓴다. |

무위험 원칙에서 코드가 막지 못하는 것이 하나 있다. 예측을 늘 높게 내는 모델은 무위험 수익률을 빼도 양수다. 그래서 결과에 예측의 치우침을 넣어 드러낸다.

**홀드아웃 평가**

- 에이전트는 홀드아웃 평가를 시작할 수 없다. 사용자가 시도 기록에서 고른 것만 실행기가 올리고 분기마다 3번까지다. 자동으로 올리는 조건은 M6에서 본다.
- **이름을 바꿔 다시 평가하는 문제(I33)**: 평가기가 이름을 받지 않고 저장한 모델 폴더를 받아, 그 안의 실험에서 실험 ID를 **직접 다시 계산한다.** 장부는 실험 ID와 홀드아웃 경계로 한 번만 허락한다. 이름, 버전, 씨앗, 설명, 통계량의 순서를 바꿔도 같은 실험이다.
- 설정값을 126에서 125로 바꾸거나 부품 파일의 주석을 고치면 다른 실험이 되고, ID로는 막지 못한다. 그래서 **분기마다 평가 횟수의 상한**을 둔다. 실험과 관계없이 모두 합쳐 세고, 결과를 볼 때 전체 횟수를 함께 보인다.
- 분기가 바뀌어 경계가 옮겨지면 같은 실험을 다시 평가할 수 있다. 다만 새 홀드아웃의 대부분은 이미 본 기간이다. 이때도 분기마다의 상한에 든다.

### 11.9 남는 한계

- **LLM은 과거의 시장을 이미 안다.** 학습한 글에 어느 해에 무엇이 올랐는지 들어 있어, 시세를 보지 않고도 과거에 맞는 실험을 제안할 수 있다. 종목 코드와 날짜를 가리는 것은 부품이 외워 쓰는 일을 어렵게 할 뿐, 제안하는 쪽의 지식을 지우지 못한다. 홀드아웃 기간도 LLM이 배운 때보다 앞이면 홀드아웃으로도 다 막지 못한다.
- 그래서 마지막 확인은 **모의투자**다. 모델을 만든 뒤에 생긴 시세는 누구도 미리 볼 수 없다. 홀드아웃 합격은 모의투자를 시작할 자격으로만 쓴다.
- 부품은 코드 안에 과거를 적어 둘 수 있다(예: 거래대금이 어떤 값이면 크게 예측). 사람의 검토에서 이유를 알 수 없는 숫자를 본다.

### 11.10 함께 바뀌는 것

실험의 통계량 창 `W`는 가장 긴 통계량이 쓰는 거래일 수(지금 147), 예측 기간은 `H`(지금 20)다. 상수였던 값이 실험에서 계산된다.

| 값 | 지금 | 틀에서 |
| --- | --- | --- |
| 홀드아웃 앞의 간격 | 147 + 20 = 167 | 연구 설정의 고정값(210). `W + A`가 이 값 이하여야 한다. |
| 학습과 검증 사이의 간격 | 167 | 정답까지의 날 `A`([워크포워드](Backtest.md#62-워크포워드), E402, E439) |
| 다시 고르는 주기 | 20 | `H`. 예측한 기간만큼 들고 간다. 따로 적지 않는다. |
| 무위험 수익률의 기간, 보유 주기 | 28일 | `H × 7 ÷ 5`일(내림) |
| 예측 이름 | `forward_risk_premium_20d` | `forward_risk_premium_<H>d` |
| 매매 정책 | 20일짜리 예측만 받음 | `TopEqualWeightPolicy(count, horizon_days)`. 실행기가 실험의 `H`로 만든다. |
| 설명서의 필요한 일봉 수 | 147 | `W` |
| 최소 검증 길이 | 21 | `H`보다 커야 하고, 구간을 모두 합쳐 비교 기간 252일을 덮어야 한다. |

홀드아웃 앞의 간격을 고정하면 모든 실험이 같은 날짜로 검증된다. 실험마다 다르게 하면, 창이 짧은 실험으로 본 날이 창이 긴 실험에서는 잠긴 날이 된다. R9의 "창 길이와 예측 기간을 합한 만큼"보다 짧아지는 일은 없다.

| 홀드아웃 앞의 간격 | 지금 통계량으로 가능한 가장 긴 예측 기간 | 검증 구간 수(지금) | 2027년 1월 | 학습 기간의 상한(지금) |
| --- | --- | --- | --- | --- |
| 167 | 20일. **지금 설정이 이미 꽉 차 하루도 늘릴 수 없다.** | 5 | 5 | 884일 |
| **210**(정한 값) | 63일(약 석 달) | 4 | 5 | 841일 |
| 293 | 146일. 예측 20일이면 12개월 모멘텀(창 252 + 20 + 1 = 273일)도 쓸 수 있다. | 4 | 4 | 758일 |

- 구간 수는 학습 504일, 검증 126일, 예측 20일(학습과 검증 사이 20일)일 때다. 학습 기간의 상한은 검증 구간 둘(252일)을 남기는 길이다. 학습과 검증 사이도 간격과 같은 값을 띄우던 때는 210일에서 구간 3개, 상한 651일이었다. 홀드아웃 규칙이 이번 분기를 빼므로 지금(2026년 4분기) 쓸 수 있는 시세는 약 1,654거래일이고, 2027년 1월에는 4분기의 약 60일이 더해진다. `split_holdout`과 `walk_forward`에 날 수를 맞춘 가짜 거래일을 넣어 셌다.
- 학습 기간의 상한은 검증 126일로 비교 기간을 덮을 수 있는 가장 긴 `training_days`다. 시세가 쌓이면 늘어난다.
- 167은 예측 대상을 바꾸게 하자는 목적에 맞지 않고, 293은 지금 설정으로는 비교 기간을 채우지 못한다.

### 11.11 필요한 변경과 만드는 순서

**어디에 두나.** 가져오는 방향이 한쪽이라 순환 import가 없다: `features` ← `models` ← `backtest` ← `experiments`.

| 패키지 | 두는 것 |
| --- | --- |
| `features` | 종목군, 통계량, 예측 대상의 부품과 목록([통계량 설계 8.5절](Features.md#85-필요한-변경)) |
| `models` | `Experiment`와 실험 ID, `Architecture`와 `FittedModel`, `ExperimentModel`, 저장 형식, `horizon_days`를 받는 `TopEqualWeightPolicy` |
| `backtest` | `ResearchSettings`, `PredictionTable`, 워크포워드와 비교 기간, 우연의 기준, 홀드아웃 장부 |
| `experiments`(새 패키지) | 실행기와 시도 기록만. 맡을 역할은 리드가 정한다. |

**models로 옮기기.** 지금의 학습 함수와 모델 둘을 구조 둘로 옮긴다. 옮기기 전과 후의 계수와 예측은 상대 오차 10⁻⁹(0 가까이에서는 절대 오차 10⁻¹²) 안에서 같아야 하고, 정책이 고른 종목은 완전히 같아야 한다. 열과 줄을 더하는 순서가 바뀌어 마지막 자리가 달라질 수 있으므로 완전히 같음을 요구하지 않는다. 확인한 뒤 옛 함수와 옛 저장 형식을 없앤다.

**backtest**

- 사용자가 확정한 `run_walk_forward`의 공개 인터페이스(E269)가 바뀐다. `train`, `policy`, `training_days`, `validation_days`, `rebalance_days`, 비용과 현금 인자 대신 `run_walk_forward(*, data, as_of, experiment, settings)`를 받는다.
- 실행 순서를 [11.5](#115-미래-자료를-막는-방법)로 바꾼다. `ModelStrategy`는 모델 대신 `PredictionTable`을 읽고, 주기는 `H`다.
- `FEATURE_WINDOW`와 `PREDICTION_DAYS` 상수를 읽는 곳(간격, `_history`의 길이, 최소 검증 길이)을 실험과 연구 설정의 값으로 바꾼다.
- 결과에 이어서 잰 비교 기간과 전체 기간, `adjusted_sharpe`, 예측의 치우침을 더한다. `RiskPremiumModel`에서만 재던 종목군 평균의 오차는, 모든 모델에서 잴 수 있는 예측의 종목군 평균으로 바꿔 잰다.
- `HoldoutEvaluator`와 `HoldoutLedger`가 이름과 버전 대신 실험 ID와 경계로 한 번을 세고, 분기마다의 상한을 검사한다. 장부의 파일 형식이 바뀐다.

**꼭 만들 테스트**

- 실력 없는 가짜 실험([test_comparison](../../../tests/unit/roboframework/backtest/test_comparison.py#test_unskilled_experiments_rarely_beat_chance)): 예측을 난수로 낸 실험 20개를 시장이 오를 때, 그대로일 때, 내릴 때의 가짜 시세로 되풀이해, 가장 좋은 것이 우연의 기준을 넘는 비율이 10%를 넘지 않는다(목표 5%에 되풀이의 오차를 더한 것).
- 기억하는 모델([test_validation](../../../tests/unit/roboframework/backtest/test_validation.py#test_memory_of_the_future_is_useless)): 본 값을 모두 기억했다가 다시 만나면 써먹는 가짜 모델이, 기억하지 않는 모델과 같은 백테스트 결과를 낸다. 구간 사이로 새는 것도 잡도록 검증 구간이 셋 이상인 자료로 한다.
- 통계량의 순서를 바꾸거나 `126`을 `126.0`으로 적어도 실험 ID가 같고, 중복은 거부된다.
- 검증 길이만 다르고 예측이 같은 두 실험은 비교 기간의 성과가 같다([test_validation](../../../tests/unit/roboframework/backtest/test_validation.py#test_validation_length_does_not_change_the_comparison)).
- 뒤의 시세를 바꿔도 앞의 예측이 같다([test_validation](../../../tests/unit/roboframework/backtest/test_validation.py#test_later_prices_do_not_change_earlier_predictions)).

**구현하며 정할 것**

- 실제로 학습한 날 수(정답과 종목군이 있는 날)와 비교 기간에 종목을 고른 횟수를 결과에 넣는 모양. 예측 기간이 길면 고른 횟수가 몇 번뿐이라 결과를 덜 믿어야 한다.
- 가짜 실험 테스트의 되풀이 횟수. 10%의 한도를 우연히 넘지 않을 만큼 많고 테스트가 느려지지 않을 만큼 적어야 한다.
- 모두 현금일 때 `adjusted_sharpe`를 0으로 볼, 나머지의 표준편차의 기준값.

| 때 | 만드는 것 |
| --- | --- |
| 지금(M2) | 실험 파일, 부품 목록과 기본 제공 부품, 선형 구조 둘, 새 저장 형식, 11.5의 순서, 실행기와 시도 기록, 홀드아웃 장부의 변경. 사람이나 개발용 에이전트가 설정 파일을 쓰고 명령으로 돌린다. 이어서 트리 구조 하나를 넣어 틀이 맞는지 본다. |
| M5-T2 격리 실행 | 에이전트가 만든 부품 코드의 실행, 단계마다 격리 프로세스, 코드 사본과 파일 해시 판 |
| M5-T5 에이전트 | 시도 기록을 읽고 실험 파일과 부품을 쓰는 LLM 에이전트 |
| M6-T2 진화 | 자동으로 되풀이하기, 하루 시도 한도, 홀드아웃에 올리는 합격 조건, 앞 결과를 보고 고쳐 가는 탐색에 맞는 우연의 기준 |

### 11.12 정한 것

사용자가 여섯 가지를 모두 추천안으로 정했다(E307~E312).

| 정한 것 | 고르지 않은 것 | 이유 |
| --- | --- | --- |
| 에이전트는 설정 파일과, 정해진 모양의 부품을 코드로 더하는 방법으로 바꾼다. | 설정 파일로만, 학습 코드 전체를 자유롭게 | 앞의 것은 미리 만든 것 안에서만 돌고, 뒤의 것은 미래 자료를 보는지 검사하기 어렵다. 자료는 지금 일봉과 금리뿐이고 새 종류는 사람이 더한다. |
| 모델은 설명서, 실험, 모델 파일, 체크섬을 따로 저장한다. | 파일 둘을 유지 | 트리나 신경망 파일에는 체크섬을 넣을 자리가 없다. E246의 "파일 둘"을 대신하고, 덮어쓰기 금지와 변경 알아내기는 그대로다. |
| 통계량 창 + 정답까지의 날의 상한은 210거래일이다(홀드아웃 앞의 간격). | 167, 293, 실험마다 다르게 | 167은 이미 꽉 찼고, 293은 정할 때 비교 기간을 못 덮었고, 실험마다 다르면 같은 날짜로 견줄 수 없다([11.10](#1110-함께-바뀌는-것)). 학습과 검증 사이는 정답까지의 날만 띄우므로, 검증 126일이면 학습 기간은 지금 약 841일까지다. |
| 순위는 모두 같은 마지막 252거래일의, 시장 영향을 뺀 성과로 매긴다. | 실험이 고른 검증 구간 전체 | 검증 길이를 바꿔 좋아 보이게 할 수 없다. 이 성과는 수익의 크기를 보지 않으므로 Sharpe, 현금 비중과 함께 본다. |
| 홀드아웃 평가는 사용자가 고른 것만, 분기마다 3번까지다. | 자동, 1번, 10번 | 평가할수록 홀드아웃도 이미 본 자료가 된다. |
| `run_walk_forward`, `ModelStrategy`, `HoldoutEvaluator`의 모양을 새 틀로 바꾼다(E269를 대신함). | 지금 것을 남기고 새 함수를 둠 | 지금 것은 검증 구간을 먼저 보여 준 뒤 백테스트한다. |

그 전에 정한 것: 에이전트가 쓴 코드는 격리 실행(M5-T2) 뒤에만 실행하고, 매매 정책은 지금 고정하며, 다음 구조는 트리이고 라이브러리는 그때 묻는다.

### 11.13 다른 패키지가 쓰는 것

backtest와 실행기는 아래만 쓴다. 모두 `roboframework.models`에서 가져온다. `PartChoice`는 `roboframework.features`에, 마지막 줄은 `roboframework.features.future`에 있다. 채점에는 마지막 줄이 아니라 `compute_experiment_future_returns`를 쓴다. 다음 날 시가에서 재는 실험을 종가에서 잰 값으로 채점하지 않기 위해서다.

| 이름 | 모양과 뜻 |
| --- | --- |
| `Experiment` | 바꿀 수 없는 값. 필드는 `training_days: int`, `validation_days: int`, `universe`, `features`(튜플), `target`, `architecture`(모두 `PartChoice(name, params)`), `seed: int`. 만들 때 [하나로 맞추고](#112-실험-파일) 검사한다. |
| `Experiment.id` | 64자 16진수 실험 ID |
| `Experiment.window` | 통계량과 종목군에 필요한 거래일 수(그날을 포함). 지금 설정이면 147 |
| `Experiment.uses_full_bars` | 시가·고가·저가를 쓰는 통계량이나 [다음 날 시가에서 재는 예측 대상](Features.md#51-다음-날-시가에서-재는-예측-대상)을 골랐으면 참. 이때 시세를 [그 값까지 넣어](Features.md#95-시세와-빈값) 넘긴다. |
| `Experiment.horizon_days` | 들고 있는 기간(거래일). 다시 고르는 주기와 무위험 수익률에 쓴다. |
| `Experiment.answer_days` | [정답을 알기까지](#151-들고-있는-날과-정답까지의-날) 그날 뒤로 필요한 거래일 수. 학습과 검증의 간격, 정답이 있는 마지막 날에 쓴다. |
| `Experiment.is_tradable` | 매매할 수 있는 예측 대상이면 참. 거짓이면 순위 상관만 잰다. |
| `Experiment.prediction_name` | 모델이 내는 예측의 이름. 매매할 수 있으면 `forward_risk_premium_<H>d` |
| [experiment_from_json](../../../src/roboframework/models/experiment.py#experiment_from_json)`(text)`, [experiment_to_json](../../../src/roboframework/models/experiment.py#experiment_to_json)`(experiment)`, [read_experiment](../../../src/roboframework/models/experiment.py#read_experiment)`(path)`, [write_experiment](../../../src/roboframework/models/experiment.py#write_experiment)`(experiment, path)` | JSON으로 바꾸기와 파일. 읽기가 틀리면 [ExperimentError](../../../src/roboframework/models/experiment.py#ExperimentError)(`ValueError`의 하위 클래스). `write_experiment`는 있는 파일을 덮지 않는다(`FileExistsError`). 프로세스 사이에는 JSON 글로 넘긴다. |
| [train_experiment](../../../src/roboframework/models/experiment_model.py#train_experiment)`(experiment, trading_days, series, *, start, end, version) -> ExperimentModel` | `start`부터 `end`까지의 자료로 학습한다. 이름으로만 주는 `device`(기본값 `None`)로 [장치](#128-장치-선택)를 고를 수 있다. `rates`는 [크기를 맞추는](#146-계산의-순서와-저장) 실험에만 필요하다. 지수 종가를 쓰는 통계량이 있으면 이름으로만 주는 `indexes`(지수 이름마다 날짜별 종가 `Decimal`)가 있어야 한다([통계량 설계 10.1](Features.md#101-시장의-요약-값)). `trading_days`와 `series`에는 `start` 앞의 `window − 1`거래일이 더 있어야 한다. 정답이 `end` 안에 드는 날만 쓴다. 쓸 날이 없으면 `ValueError`. 그 밖의 실험은 금리를 학습에 쓰지 않는다. |
| `ExperimentModel` | [PredictionModel](#53-predictionmodel). `manifest`, `experiment`, `training_device`, `inference_device`, `calibration`을 읽을 수 있다. `predict(observation)`은 하루의 종목군 전체를 받는다. |
| [save_experiment_model](../../../src/roboframework/models/experiment_folder.py#save_experiment_model)`(model, folder)`, [load_experiment_model](../../../src/roboframework/models/experiment_folder.py#load_experiment_model)`(folder, *, device=None) -> ExperimentModel` | [11.6](#116-저장-형식)의 폴더. 있으면 `FileExistsError`, 깨졌거나 부품의 판이 다르면 `ModelFileError` |
| [compute_experiment_features](../../../src/roboframework/models/experiment_model.py#compute_experiment_features)`(experiment, trading_days, series, days, *, rates=None, indexes=None, tool_columns=None) -> dict[date, dict[Instrument, dict[str, float]]]` | 날짜별 통계량. 격리에서 계산한 열을 쓰는 실험이면 `tool_columns`에 그 열을 넘긴다([통계량 설계 13절](Features.md#13-격리-안에서-계산한-값을-읽는-통계량)). `train_experiment`도 같다. 지금의 [compute_features](Features.md#41-compute_features)와 같은 모양이라 그대로 `Observation.features`에 넣는다. 하루의 키가 그날의 종목군이고, 고를 종목이 없으면 빈 매핑이다. 매매할 수 있는 실험이면 `rates`가 있어야 한다(없으면 `ValueError`). 이름으로만 주는 `indexes`는 `train_experiment`와 같다. 실험이 종가를 쓰는 지수의 이름은 `Experiment.indexes`(이름순)이고, 그런 실험의 `data`에는 지수 종가(`index_closes`)가 든다. |
| [correlate_predictions](../../../src/roboframework/models/training.py#correlate_predictions)`(predictions, returns) -> RankCorrelation` | 날짜·종목마다의 예측과 실제 수익률의 [순위 상관](#104-순위-상관). 두 매핑의 날과 종목이 같아야 한다. 예측 표를 채점할 때 쓴다. |
| `TopEqualWeightPolicy(count=20, horizon_days=20)` | `forward_risk_premium_<horizon_days>d`를 받는 정책 |
| [compute_experiment_future_returns](../../../src/roboframework/models/experiment_model.py#compute_experiment_future_returns)`(experiment, trading_days, series, universes) -> dict[date, dict[Instrument, float]]` | **채점에 쓰는 앞으로의 수익률.** 실험의 예측 대상이 재는 방법(종가나 다음 날 시가)을 따르고, 학습의 정답도 이 함수로 구한다. `universes`는 날마다의 종목 모음이다. `uses_full_bars`가 참이면 `series`에 시가·고가·저가가 있어야 한다. 미래 자료이므로 모델의 입력으로 쓰지 않는다. |
| `compute_future_returns(trading_days, series, universes, *, horizon_days=20)` | 늘 그날 종가에서 재는 앞으로의 수익률 |

- 설명서의 학습 성과에 `day_count`(실제로 학습한 날 수)와 `average_universe_return`(그날들의 종목군 평균 수익률의 평균)이 있다. "과거 평균만 쓸 때"의 오차는 뒤의 값으로 잰다.
- 학습 구간의 순위 상관은 학습 함수가 재지 않는다. 실행기가 맨 끝에 잰다([11.5](#115-미래-자료를-막는-방법)).

구간 하나는 이렇게 돈다.

```python
model = train_experiment(experiment, days, series, start=start, end=end, version="0.0.1")
save_experiment_model(model, folder)
model = load_experiment_model(folder)
for day in validation_days:  # 날짜 순서로 한 번씩
    rows = compute_experiment_features(experiment, days_to(day), series_to(day), [day], rates=rates)[day]
    if rows:
        forecast = model.predict(Observation(as_of=as_of(day), features=rows))
```

통계량은 그날까지의 자료에만 달려 있으므로, 여러 날을 `days`에 함께 넣어 한 번에 계산해도 값이 같고 훨씬 빠르다. 모델에는 하루씩 넘긴다.

### 11.14 구현의 배치

| 모듈 | 내용 |
| --- | --- |
| `roboframework.features.parts` | 부품의 추상 클래스, 설정값의 종류, `PartChoice`, 부품 목록 |
| [roboframework.features.table](../../../src/roboframework/features/table.py) | `Column`, `FeatureDay`, `ExampleDay`, `TrainingExamples` |
| `roboframework.features.history` | 부품이 받는 종목 하나의 지난 자료 `StockHistory` |
| `roboframework.features.builtin_parts` | 기본 제공 종목군, 통계량, 예측 대상 |
| `roboframework.features.selected` | 고른 부품으로 날짜별 통계량을 계산 |
| [roboframework.models.architecture](../../../src/roboframework/models/architecture.py) | `Architecture`, `FittedModel` |
| [roboframework.models.rank_architectures](../../../src/roboframework/models/rank_architectures.py) | 선형 구조 둘 |
| [roboframework.models.experiment](../../../src/roboframework/models/experiment.py) | `Experiment`, JSON, 실험 ID |
| [roboframework.models.experiment_model](../../../src/roboframework/models/experiment_model.py) | `ExperimentModel`, `train_experiment`, `compute_experiment_features` |
| [roboframework.models.experiment_folder](../../../src/roboframework/models/experiment_folder.py) | 저장과 읽기 |
| `roboframework.models.part_checks` | 자동 검사와 등록 `add_part` |
| `roboframework.models.fake_market` | 씨앗으로 만드는 검사용 [가짜 시세](Features.md#84-자동-검사) `make_fake_market` |
| `roboframework.models.calibration` | [예측의 크기 맞추기](#14-예측의-크기-맞추기) |
| [roboframework.models.boosted_trees](../../../src/roboframework/models/boosted_trees.py) | [부스팅 트리 구조](#123-부스팅-트리) |
| `roboframework.models.devices` | [장치 선택기](#128-장치-선택) |
| `roboframework.models._xgboost` | XGBoost를 부르는 곳. 트리 모델의 학습, 예측, 바이트 바꾸기 |
| `roboframework.models.small_cnn` | [작은 CNN 구조](#124-작은-cnn) |
| `roboframework.models._torch` | PyTorch를 부르는 곳. 그물의 학습, 예측, 바이트 바꾸기 |
| [roboframework.models._time_blocks](../../../src/roboframework/models/_time_blocks.py) | [학습 구간을 네 토막으로 나누기](#122-표본이-적은-문제) |

| 테스트 | 확인하는 것 |
| --- | --- |
| [models/test_experiment](../../../tests/unit/roboframework/models/test_experiment.py) | [11.2](#112-실험-파일): 파일 왕복, 하나로 맞추기, 같은 뜻이면 같은 ID, 틀린 파일 |
| [models/test_experiment_model](../../../tests/unit/roboframework/models/test_experiment_model.py) | [11.3](#113-모델-구조를-더하기), [11.6](#116-저장-형식), [11.13](#1113-다른-패키지가-쓰는-것): 옛 모델 셋과 같은 예측과 선택, 학습 기간 뒤의 값을 바꿔도 같음, 무위험 수익률 빼기, 저장과 변경 알아내기, 예측 표의 채점 |
| [models/test_short_horizons](../../../tests/unit/roboframework/models/test_short_horizons.py) | [15](#15-짧은-예측-기간): 옛 실험의 ID와 예측값이 그대로, 1일과 5일 실험의 학습부터 예측까지(선형, 부스팅, 보정), 학습 기간 뒤의 시가를 바꿔도 같은 모델, 예측 대상에 맞는 정답, [통계량 설계](Features.md#88-1일과-5일-예측의-실험-예)의 예 |
| [models/test_boosted_trees](../../../tests/unit/roboframework/models/test_boosted_trees.py) | [12.2](#122-표본이-적은-문제), [12.3](#123-부스팅-트리): 토막과 간격, 모자란 날, 꺾인 관계를 배움, 일찍 멈추기, 같은 씨앗에 같은 파일, 저장과 깨진 파일, 라이브러리가 없을 때의 오류, 실험으로 끝까지 |
| [models/test_devices](../../../tests/unit/roboframework/models/test_devices.py) | [12.8](#128-장치-선택): 가짜 환경에서의 선택, 사람이 고른 것과 쓸 수 없을 때, 조용히 바뀐 장치, 남기는 기록, 실험 ID가 같음 |
| [models/test_small_cnn](../../../tests/unit/roboframework/models/test_small_cnn.py) | [12.4](#124-작은-cnn): 받는 열과 설정값, 선형과 트리가 흐름을 거부함, 실험의 창과 열, PyTorch가 없을 때. 아래 파일을 새 프로세스에서 돌린다. |
| [models/test_fitted_features](../../../tests/unit/roboframework/models/test_fitted_features.py) | [13.4](#134-선을-맞추고-실험에-넣는-방법): 맞추는 열과 관찰하는 열, 뒤집은 부모가 같은 실험, 없는 부모 거부, 학습 구간으로만 맞추고 예측할 때 다시 쓰기, `fitted_features.json`의 저장과 읽기와 틀린 파일 |
| [models/test_screening](../../../tests/unit/roboframework/models/test_screening.py) | [13.2](#132-검사-항목), [13.8](#138-검사의-공개-인터페이스), [13.9](#139-탐색), [13.12](#1312-두-단계-판정): 깎은 t값, 기준의 z, 쌍 후보, 예측력, 기본 지표를 뺀 예측력, 날마다 닮는 알파의 넓은 배율, 같은 알파와 다른 알파의 견줌, 선의 기울기, 같은 씨앗에 같은 결과, 빈값, 거부, 탐색: 같은 씨앗에 같은 고름, 확률 0과 1, 문턱을 넘은 것과 기본 지표는 고르지 않음, 고른 비율이 확률 근처, 두 단계: 빼기 전의 예측력만 큰 후보는 어느 단계도 못 넘음, 기본 지표는 참고, 판정의 t값이 없는 후보, BH의 예, 겹침으로 빠짐, 방향이 바뀌면 빠짐, 검사가 앞뒤 값을 냄, 비교용 알파: 앞 검사의 풀 알파와 같은 값의 후보가 풀에 들지 않음(열 하나와 쌍), 비교용 알파가 M과 후보의 결과를 바꾸지 않음, 열이 없으면 계산할 수 없음을 남김, 정의의 거부 |
| [models/test_homework](../../../tests/unit/roboframework/models/test_homework.py) | [13.10](#1310-숙제의-알파-후보), [13.11](#1311-숙제의-모델-변형): 카탈로그가 읽히고 상한 안임, 열쇠가 검사 기록과 같음, 같은 씨앗에 같은 후보, 우선순위, 열쇠가 겹치는 것과 상한을 넘는 것을 내지 않음, 단계 1~3, 겹치는 짝을 묶지 않음, 모자라면 채움, 변형의 폭과 종류, 구조 바꾸기, 아는 ID를 건너뜀, 거부 |
| [models/small_cnn_cases](../../../tests/unit/roboframework/models/small_cnn_cases.py) | [12.4](#124-작은-cnn), [12.8](#128-장치-선택): PyTorch를 가져오는 테스트. 채널 수가 달라도 모양을 배움, 일찍 멈추기, 합성곱과 같은 값, 같은 씨앗에 같은 파일, 깨진 파일, [채널의 크기 맞추기](#129-알파-여러-개의-흐름을-채널로), 장치 고르기와 장치 사이의 같은 예측, 자동 검사, 실험으로 끝까지 |

## 12. 부스팅 트리와 작은 CNN

[실험 틀](#11-실험과-자기-개선)에 더하는 구조 둘의 설계다(M2-T9, E322). 둘 다 만들었다. CNN에는 [알파 여러 개의 흐름](#129-알파-여러-개의-흐름을-채널로)도 채널로 줄 수 있다.

### 12.1 무엇을 배우나

| | 지금의 선형 | 부스팅 트리 `boosted_trees` | 작은 CNN `small_cnn` |
| --- | --- | --- | --- |
| 입력 | 종목별 통계량의 순위 | 같은 통계량의 순위 | 최근 60거래일의 가격과 거래대금의 흐름 |
| 배우는 것 | 순위와 수익률의 직선 | 꺾이거나 평평한 관계, 통계량끼리의 조합 | 사람이 통계량으로 정하지 않은 흐름의 모양 |
| 예측 대상 | `forward_return` | 같음 | 같음 |

둘 다 지금의 선형 구조처럼 예측을 둘로 나눈다.

- **종목의 몫**: 정답에서 그날 종목군의 평균을 뺀 값을 새 구조가 배운다. 제곱 오차로 배운다. 큰 값을 잘라 내면 평균이 달라져 예측의 크기가 틀어지므로 자르지 않는다.
- **종목군 평균**: 학습 구간의 과거 평균을 쓴다. 겹치지 않는 표본이 약 25개뿐이라 복잡한 구조로 배울 거리가 없다.

트리는 "낮은 변동성 쪽은 다 비슷하고 높은 쪽만 나쁘다"(I43) 같은 평평한 모양을 배울 수 있다. 그래도 예측의 크기가 맞는다는 보장은 없으므로 [크기 맞추기](#14-예측의-크기-맞추기)를 따로 둔다.

### 12.2 표본이 적은 문제

한 번의 학습은 약 484일 × 200종목으로 10만 줄쯤이다. 그러나 정답이 20일씩 겹치고 같은 날의 종목은 함께 움직여, 서로 다른 시기는 약 25개뿐이다. 줄 수를 믿고 큰 모델을 쓰면 우연을 외운다. 그래서 두 구조가 같은 방법으로 막는다.

- 학습 구간을 시간 순서로 **네 토막**으로 나눈다. 모델 넷을 만들되, 저마다 토막 하나를 빼고 배우고 그 토막에서 오차가 더 줄지 않으면 멈춘다. 예측은 넷의 평균이다.
- 뺀 토막의 앞뒤로 [정답을 알기까지의 날](#151-들고-있는-날과-정답까지의-날)(`answer_days`)만큼의 날도 배우는 쪽에서 뺀다. 정답이 겹쳐 멈출 때를 속이지 않게 하기 위해서다. 나누는 일은 [split_time_blocks](../../../src/roboframework/models/_time_blocks.py#split_time_blocks)가 하고 두 구조가 함께 쓴다.
- 정답이 있는 날이 `answer_days`의 네 배보다 적으면 필요한 날 수와 지금의 날 수를 적은 `ValueError`다. 그보다 적으면 토막 하나나, 가운데 토막을 빼고 배우는 날이 `answer_days`보다 짧아진다. 예측 20일이면 80일이고, `training_days`로는 100일이다.
- 줄을 무작위로 나누지 않는다. 겹친 정답이 양쪽에 들어가기 때문이다.
- 마지막 한 토막으로만 멈추지 않는 이유는, 토막 하나에 서로 다른 시기가 6개쯤뿐이라 그 시기의 운에 좌우되기 때문이다. 넷으로 나누면 모든 시기가 배우는 데도 멈추는 데도 쓰인다.
- 이 일은 모두 `fit` 안에서 학습 구간의 자료로만 한다. 검증 구간은 쓰지 않는다.

기대는 낮게 잡는다. CNN의 바탕이 된 [(Re-)Imag(in)ing Price Trends](https://economics.yale.edu/sites/default/files/2023-11/The%20Journal%20of%20Finance%20-%202023%20-%20JIANG%20-%20Re%25E2%2580%2590%20Imag%20in%20ing%20Price%20Trends_0.pdf)는 미국 주식 8년(1993~2000)으로 배웠고 우리는 2년, 하루 200종목이다. 설정값을 바꿔 가며 여러 번 시도한 것은 모두 [시도 횟수](#117-시도-기록과-결과)에 든다.

### 12.3 부스팅 트리

작은 트리를 하나씩 더하며 앞의 오차를 줄이는 구조 [BoostedTrees](../../../src/roboframework/models/boosted_trees.py#BoostedTrees)다. XGBoost로 배운다(E346). 종목마다의 통계량은 종목군 안의 순위 점수(−0.5~0.5)로 바꿔 넣는다. 거래대금처럼 해마다 크기가 변하는 값을 다른 날과 견줄 수 있게 하기 위해서다. 종목별 통계량이 하나 이상이어야 하고, 흐름은 받지 않는다.

**시장 전체의 통계량**(종목군 전체에 하나인 값. [장세 지표](Features.md#102-장세-지표) 등)도 받는다(M2-T11). 그날의 값을 **순위로 바꾸지 않고 그대로 그날 모든 종목의 줄에 붙인다.** 하루 안에서는 모두 같은 값이라 그것만으로는 종목의 순서를 바꾸지 못하지만, 트리가 시장 지표로 먼저 나누고 종목 지표로 다시 나누면 시장 상황에 따라 종목 지표를 다르게 쓸 수 있다. 학습과 예측이 같은 방식이다. 순위로 바꾸지 않는 까닭은 하루에 값이 하나뿐이라 순위가 늘 같기 때문이다. 줄의 열 순서는 종목 통계량, 그다음 시장 통계량이고 저마다 실험의 `columns` 순서다.

- 시장 통계량을 쓰지 않는 실험은 줄도, 저장한 파일도, 실험 ID도 전과 같다.
- 정답에서 그날 종목군 평균을 빼고 배우므로 시장 지표로 종목군 전체의 수준을 맞히지는 않는다. 그 몫은 학습 구간의 평균이다.

학습한 결과는 [BoostedTreesFit](../../../src/roboframework/models/boosted_trees.py#BoostedTreesFit)이다. 예측은 모델 넷의 평균에 학습 구간의 종목군 평균(날마다의 평균의 평균)을 더한 값이다. 무위험 수익률은 다른 구조처럼 [공통 코드](#113-모델-구조를-더하기)가 뺀다.

```json
"architecture": {
  "name": "boosted_trees",
  "params": {
    "depth": 2, "feature_share": 0.8, "l2": 1.0, "learning_rate": 0.03,
    "max_trees": 200, "min_rows_per_leaf": 1000, "row_share": 0.7
  }
}
```

| 설정값 | 예 | 범위 | 뜻 |
| --- | --- | --- | --- |
| `depth` | 2 | 1~6 | 트리 하나가 이어서 나누는 횟수. 2면 묶음이 많아야 4개다. |
| `learning_rate` | 0.03 | 0.005~0.3 | 트리 하나를 얼마나 믿나 |
| `max_trees` | 200 | 10~2,000 | 트리 수의 상한. 실제 수는 일찍 멈추기가 정한다. |
| `min_rows_per_leaf` | 1,000 | 20~20,000 | 묶음 하나의 최소 줄 수. 1,000줄은 닷새 치 종목군이다. 아래의 `row_share`로 뽑은 뒤의 줄을 센다. |
| `l2` | 1.0 | 0~1,000 | 묶음의 값을 0으로 당기는 세기 |
| `row_share` | 0.7 | 0.3~1 | 트리마다 무작위로 뽑는 줄의 몫 |
| `feature_share` | 0.8 | 0.3~1 | 트리마다 무작위로 뽑는 통계량의 몫 |

- **예의 값**은 리드가 학습 구간 안에서만 잰 결과로 골랐다(M2-T9의 측정, 비교 기간은 쓰지 않음). 깊이 우선으로 키운 것이 잎 우선보다 나았고, 얕을수록 나았다(순위 상관이 깊이 2에서 0.172, 5에서 0.145). 같은 자료에서 **선형 회귀는 0.186으로 더 나았다.** 그 측정에는 일찍 멈추기와 네 토막이 없었다.
- 깊이 우선(`depthwise`)과 `hist`는 고정하고 설정값에 두지 않는다.
- **일찍 멈추기**: 뺀 토막의 오차가 트리 30개를 더하는 동안 줄지 않으면 가장 좋았던 수에서 멈춘다. 적어도 1개는 남긴다.
- 어느 트리도 줄을 나누지 못하면 `ValueError`다. 모든 종목의 예측이 같아 종목 코드 순으로 사게 되기 때문이다. `min_rows_per_leaf`가 자료보다 크거나, 정답이 모두 같아 배울 것이 없으면 이렇게 된다.
- **장치**: NVIDIA GPU가 있으면 거기서, 아니면 CPU에서 배우고 예측한다([12.8](#128-장치-선택)).
- **재현성**: CPU 스레드는 하나로 고정한다. 모델마다의 씨앗은 `실험의 seed × 4 + 번호`다. 시작값(`base_score`)은 0으로 못박는다. 같은 기계, 장치, 라이브러리 버전에서 같은 입력과 씨앗이면 파일의 바이트까지 같다(CPU에서 확인).
- **저장**: 모델마다의 JSON `trees-0.json`~`trees-3.json`과, 열 이름·종목군 평균·라이브러리 버전을 담은 `training.json`. 시장 통계량을 쓰면 `training.json`에 `market_features`(그 열 이름)가 더 있고, 쓰지 않으면 이 키가 없어 전에 저장한 파일과 같다. 예측할 때 종목 열과 시장 열의 이름이 저장한 것과 다르면 `ValueError`다. 읽을 때 열의 수, 모델의 수, 목적 함수를 확인한다. 빈 파일을 XGBoost에 그대로 넘기면 오류가 아니라 프로그램이 죽으므로, 파이썬이 먼저 JSON으로 읽어 본다. **JSON은 맞지만 가지 번호가 깨진 트리 파일은 예측할 때 프로세스를 죽일 수 있다.** 실수로 바뀐 것은 폴더의 [체크섬](#116-저장-형식)이 먼저 찾는다. 체크섬까지 고친 파일은 막지 못하므로, 믿을 수 없는 곳에서 받은 모델은 읽지 않는다.
- XGBoost는 [roboframework.models._xgboost](../../../src/roboframework/models/_xgboost.py)만 부르고, `fit`과 `load`를 부를 때 가져온다. 구조의 코드는 이 모듈로만 라이브러리를 쓰므로, [자동 검사](Features.md#84-자동-검사)의 허락한 모듈에 `numpy`와 `xgboost`를 더하지 않아도 된다. 둘에는 파일을 여는 기능이 있다.

**잰 값**(가짜 자료, 484일 × 200종목 × 통계량 4개, 위의 예)

- 시간: 모델 넷의 학습이 0.3~0.7초, 하루 예측이 1밀리초 안쪽이다. 2,800종목의 시세에서 통계량 계산까지 한 구간의 학습은 4.2초이고, 같은 자료의 선형은 3.7초다. 파일은 모두 합쳐 0.1~0.3MB다.
- **예측이 같은 종목**: 트리는 같은 묶음에 든 종목에 같은 값을 준다. 20등과 21등의 예측이 같으면 정책이 [종목 코드 순](#106-topequalweightpolicy)으로 골라, 뜻 없는 선택이 된다. 100일 안팎을 예측해 그런 날의 비율을 쟀다.

| 가짜 자료 | 200종목 가운데 서로 다른 값 | 20등과 21등이 같은 날 |
| --- | --- | --- |
| 배울 것이 뚜렷함, 깊이 2 | 200개 | 0% |
| 배울 것이 약함, 깊이 2 | 197~198개 | 0~3% |
| 배울 것이 없음, 깊이 2 | 74~190개 | 1~40% |
| 깊이 1(평가자가 다른 자료로 잰 것 포함) | 127~193개 | 2~66%. 자료에 따라 크게 다르다. |

- **처리**: 정책과 예측을 바꾸지 않고 그대로 둔다. 깊이 2에서 배운 것이 있으면 드물고, 많이 나오는 때는 트리가 한두 개에서 멈춰 예측 자체에 내용이 없는 때다. 이때 다른 기준으로 순서를 매기면 없는 실력이 있는 것처럼 보인다. 남은 트리의 수는 `BoostedTreesFit.models`의 `tree_count`로 볼 수 있다. 깊이 1은 쓰지 않는 편이 낫다.

### 12.4 작은 CNN

종목 하나의 최근 60거래일을 채널로 받아, 5일짜리 창을 시간 방향으로 밀며 모양을 찾는 1차원 CNN [SmallCnn](../../../src/roboframework/models/small_cnn.py#SmallCnn)이다. 학습한 결과는 [SmallCnnFit](../../../src/roboframework/models/small_cnn.py#SmallCnnFit)이다. PyTorch로 배운다(E340).

```text
채널 2 × 60일 → 합성곱(8개, 폭 5) → 절반으로 줄이기 → 합성곱(16개, 폭 5) → 시간 평균 → 드롭아웃 50% → 값 하나
```

숫자(파라미터)는 761개다. 절반으로 줄이기는 이웃한 두 날 가운데 큰 값을 남기는 것이고, 합성곱 뒤에는 0보다 작은 값을 0으로 둔다(ReLU).

**채널은 몇 개든 된다.** 실험이 고른 흐름 통계량 하나가 채널 하나다. 길이가 같은 흐름만 하나 이상 있어야 하고, 숫자 하나짜리 통계량과는 함께 쓸 수 없다. 흐름이 너무 짧으면(`3 × width − 1`일보다) 실험을 만들 때 거부한다.

**채널.** 위의 논문은 1차원 CNN도 그림을 쓰는 2차원 CNN만큼 되었지만, 조건이 있었다고 적는다. 값을 **그 창의 최저와 최고에 맞춰** 줄였을 때이고, 누적 수익률이나 변동성으로 나눈 수익률을 넣으면 뚜렷이 나빴다. 그래서 수익률 대신 다음 둘을 기준으로 한다.

| 부품 | 값 |
| --- | --- |
| `price_path(days)` | 분할을 반영한 종가를 창의 최저 0, 최고 1로 맞춘 것. 거래가 없던 날은 앞 가격. 모두 같으면 0.5 |
| `trading_value_path(days)` | 거래대금을 창의 최고 1로 맞춘 것. 거래가 없던 날은 0 |

일수익률의 채널은 견줘 볼 실험으로 나중에 더할 수 있다. 논문은 시가·고가·저가도 썼다. 쓸모가 보이면 흐름 통계량을 더해 넓힌다.

| 설정값 | 시작값 | 범위 | 뜻 |
| --- | --- | --- | --- |
| `filters` | 8 | 2~32 | 첫 합성곱의 수. 둘째는 두 배다. |
| `width` | 5 | 3~15의 홀수 | 한 번에 보는 날 수 |
| `dropout` | 0.5 | 0~0.8 | 배울 때 무작위로 끄는 비율 |
| `learning_rate` | 0.001 | 0.00001~0.1 | 한 번에 고치는 크기 |
| `weight_decay` | 0.01 | 0~1 | 숫자를 0으로 당기는 세기 |
| `max_epochs` | 20 | 1~100 | 자료를 되풀이해 보는 횟수의 상한 |

- **정답**: 종목군 평균을 뺀 값을 그 표준편차로 나눠 배우고, 예측할 때 다시 곱한다. 배우는 빠르기가 예측 기간에 따라 달라지지 않게 하기 위해서다. 정답이 모두 같으면 `ValueError`다.
- **배우는 방법**: 1,024줄씩 무작위로 섞어 AdamW로 배운다.
- **일찍 멈추기**: 뺀 토막의 오차가 2번 연속 줄지 않으면 가장 좋았던 때로 돌린다. 오차가 유한하지 않으면 `learning_rate`를 낮추라는 `ValueError`다.
- **장치**: NVIDIA GPU, Mac GPU(`mps`), CPU 가운데 [장치 선택기](#128-장치-선택)가 준 것에서 배우고 예측한다.
- **재현성**: CPU 스레드는 하나로 둔다. 모델마다의 씨앗은 트리처럼 `실험의 seed × 4 + 번호`다. 처음 숫자, 섞는 순서, 드롭아웃은 장치와 관계없이 **CPU에서 뽑는다.** 그래서 장치가 달라도 같은 자료를 같은 순서로 배우고 소수의 끝자리만 다르다. [PyTorch 문서](https://docs.pytorch.org/docs/2.15/notes/randomness.html)는 버전, 기계, CPU와 GPU 사이의 같은 결과를 보장하지 않으므로, 같은 기계, 장치, 버전에서만 같은 모델이라고 약속한다.
- **예측의 정밀도**: CPU와 NVIDIA GPU는 배정밀도, Mac GPU는 단정밀도다. [Mac GPU에는 배정밀도가 없다](https://docs.pytorch.org/docs/2.15/notes/mps.html). 단정밀도는 줄의 자리에 따라 끝자리가 달라져, Mac GPU에서만 [자동 검사](Features.md#84-자동-검사)의 "줄의 순서를 바꿔도 같다"를 상대 오차 10⁻⁵으로 본다.
- **저장**: `weights.safetensors`(모델 넷의 숫자, 단정밀도)와 `training.json`(열 이름, 그물의 크기, 종목군 평균, 정답의 표준편차, 멈춘 횟수, PyTorch 버전, 맞춘 채널이 있으면 그 크기). PyTorch의 기본 저장은 pickle이라 쓰지 않는다. 읽을 때 숫자 묶음의 이름, 모양, 종류와 유한한지를 본다.
- PyTorch는 [roboframework.models._torch](../../../src/roboframework/models/_torch.py)만 부르고, `fit`과 `load`를 부를 때 가져온다.
- 합성곱은 `conv1d`가 아니라 같은 계산을 창과 곱셈으로 바꿔 쓴다. 이 크기의 그물에서 `conv1d`는 CPU에서 세 배쯤 느리다. 둘의 값이 같은 것을 테스트한다.

**잰 값**(이 Mac의 M5, 가짜 자료, 484일 × 200종목 × 채널 2개)

| | CPU(스레드 하나) | Mac GPU |
| --- | --- | --- |
| 모델 넷의 학습 | 49~50초 | 27~29초 |
| 하루 예측 | 4밀리초 | 6~7밀리초 |
| 두 번 학습한 파일 | 바이트까지 같음 | 바이트까지 같음 |
| 나중 자료에서의 순위 상관 | 0.098 | 0.098 |

- **학습은 Mac GPU가 두 배쯤 빠르고, 예측은 CPU가 조금 빠르다.** 예측은 하루에 몇 밀리초라 어느 쪽이든 된다.
- 같은 파일을 두 장치에서 읽은 예측은 상대 오차 10⁻⁶ 안에서 같다. 두 장치에서 따로 학습한 모델은 끝자리의 차이가 쌓여 멈춘 횟수가 하나에서 달랐고, 예측의 상관은 0.9995였다.
- 2,800종목의 시세에서 한 구간의 학습은 통계량 계산까지 Mac GPU에서 약 29초, CPU에서 약 34초이고 메모리는 1.2GB다.

### 12.5 여러 날의 흐름을 받는 방법

종목 하나의 하루는 숫자 몇 개와 **길이가 정해진 묶음**이다.

- `Column.scope`에 `sequence`가 있고 `Column.length`가 날의 수다(다른 열은 1). `Column.needs_scaling`은 [값의 크기를 구조가 맞춰야 하는지](#129-알파-여러-개의-흐름을-채널로)다.
- `FeatureDay.sequences`는 종목마다 한 줄, 흐름 열마다 묶음 하나다. 흐름 열이 없으면 빈 튜플이다. 숫자 하나짜리 열이 없으면 `stock_rows`의 줄은 빈 튜플이고 줄의 수는 그대로다.
- 통계량 부품은 [SequenceFeature](Features.md#87-여러-날의-흐름)다.
- `Observation`의 값이 실수 하나 또는 읽기 전용 실수 묶음이다. 사용자가 확정한 값 타입을 넓히는 것이라 물어서 정했다(E341, [12.7](#127-정한-것)).

60일 × 2채널을 이름이 다른 통계량 120개로 풀면 타입을 바꾸지 않아도 된다. 그러나 학습 자료가 숫자 1,200만 개라 파이썬 사전에 담으면 1GB를 넘고, 설명서의 통계량도 120개가 된다. 단정밀도 묶음이면 약 50MB에 묶음마다의 부담을 더한 정도다.

| 바뀌는지 볼 것 | 답 |
| --- | --- |
| 미래 자료 | 막는 방법이 같다. 묶음도 그날에서 끝나는 `StockHistory`로만 만든다. 종가의 60일 흐름의 창은 80일(60 + 20)이다. |
| 실험 파일과 ID | 모양이 그대로다. 새 부품을 고르고 설정값을 적는다. 지금 있는 실험의 ID는 바뀌지 않는다. |
| 종목군 | "통계량을 모두 계산할 수 있는 종목"이라는 규칙 때문에, 흐름만 쓰는 실험은 상장한 지 넉 달쯤 된 종목도 든다. 다른 실험과 종목군이 조금 다르지만 기준 바구니와 비교 기간은 같다. |
| 선형과 트리 | `sequence` 열이 있으면 실험을 만들 때 거부한다. |
| 자동 검사 | 구조에는 흐름 열이 있는 가짜 자료도 준다. 흐름 통계량은 단정밀도로 바꾸기 전의 값으로 견준다. 트리의 검사에는 가짜 자료(2,000줄)에 맞는 작은 `min_rows_per_leaf`(20)를 쓴다. |
| 허락한 모듈 | 트리처럼 PyTorch를 부르는 안쪽 모듈을 하나 두고 구조는 그것만 쓴다. 허락한 모듈에는 더하지 않는다. |
| 저장 형식 | 그대로다. `.txt`, `.json`, `.safetensors`는 이미 허락했다. |
| backtest | 실험 모델을 부르는 방법이 같아 바꿀 것이 없다. |

### 12.6 라이브러리

**트리는 XGBoost, CNN은 PyTorch로 정했다**([12.7](#127-정한-것)). 아래는 고르기 전에 견준 것이다. 2026-12-17에 PyPI와 공식 문서에서 확인했고 그때는 설치하지 않았다. 크기는 설치 파일(압축된 wheel)이며 설치하면 더 크다. 표의 라이브러리는 모두 Python 3.12의 macOS arm64와 Linux x86_64·arm64용 wheel이 있다.

**트리**

| | LightGBM 4.7.0 | XGBoost 3.4.1(정함) | scikit-learn 1.10.0 |
| --- | --- | --- | --- |
| 라이선스 | MIT | Apache-2.0 | BSD-3-Clause |
| 크기 macOS / Linux x86_64 | 1.5MB / 3.5MB | 2.4MB / 57.6MB(CPU 전용 `xgboost-cpu`는 5.8MB, macOS용은 없음) | 8.9MB / 9.6MB |
| 함께 깔리는 것 | numpy, scipy, narwhals | numpy, scipy(Linux 기본판은 NVIDIA 통신 라이브러리도) | numpy, scipy, joblib, narwhals, threadpoolctl |
| 안전한 저장 | 글 파일 | JSON. [옛 버전의 모델을 새 버전이 읽는다고 보장](https://xgboost.readthedocs.io/en/stable/tutorials/saving_model.html) | 없음. [pickle 계열이거나 skops이고, 다른 버전에서 읽는 것을 지원하지 않음](https://scikit-learn.org/stable/model_persistence.html) |
| 재현성 | 결과를 고정하는 설정이 문서에 있음 | 고른 뒤 확인함: 스레드 하나와 같은 씨앗이면 파일의 바이트까지 같음 | 씨앗(`random_state`)이 있음 |
| macOS에서 더 할 일 | [`brew install libomp`](https://github.com/microsoft/LightGBM/blob/master/python-package/README.rst) | `libomp`. 없으면 가져오지 못한다([엔진 설계 1.1절](Engine.md#11-xgboost)). | 확인하지 않음 |

CatBoost 1.2.10(Apache-2.0)은 macOS 28.9MB, Linux 97.1MB에 pandas, matplotlib, plotly까지 함께 깔려 뺐다. 처음에는 크기가 작은 LightGBM을 추천했다. 사용자가 우리 자료의 규모에서 어느 쪽이 나은지 보라고 했고, 리드가 학습 구간 안에서 재니 같은 방식으로 키우면 둘이 같고 깊이 우선이 나았다. XGBoost는 깊이 우선이 기본이다.

**CNN**

| | PyTorch 2.15.0(정함) | MLX 0.32.5 | NumPy로 직접 |
| --- | --- | --- | --- |
| 라이선스 | BSD-3-Clause, Apache-2.0 등 여러 개 | MIT | BSD-3-Clause 등 |
| 크기 macOS / Linux x86_64 | 138.6MB / 기본판 539.2MB에 CUDA 묶음이 더 깔림. [CPU 전용](https://download.pytorch.org/whl/cpu/torch/)은 209.5MB | 0.7MB + 45.8~80.3MB / 0.8MB + CPU 묶음 | 5.5~10.7MB / 15.7MB |
| 조건 | macOS 14 이상 | [macOS 14 이상의 Apple 칩. Linux는 glibc 2.35 이상](https://ml-explore.github.io/mlx/build/html/install.html) | 없음 |
| 안전한 저장 | `safetensors` 0.8.0(Apache-2.0, 0.5MB)을 더함 | `safetensors`를 쓰는 프로젝트로 올라 있음. 함수는 확인하지 않음 | JSON |
| 재현성 | 같은 기계와 버전에서. 막는 설정이 있음 | 확인하지 않음 | 단순해서 고정하기 쉬움 |
| 걱정 | 크다 | Linux 컨테이너에서 쓰는 예가 적을 것으로 본다(짐작) | 미분 계산을 손으로 쓰고 지켜야 하고, 구조를 바꿀 때마다 다시 써야 함 |

JAX 0.12.1(Apache-2.0, jaxlib macOS 58.5MB)은 신경망의 층과 학습 도구를 따로 더 들여야 해 뺐다. PyTorch를 고른 이유는 에이전트가 구조를 바꿔 가며 쓰기에 자료와 예가 가장 많고, 다음 구조에서도 쓸 수 있기 때문이다. 장치는 [12.8](#128-장치-선택)을 따른다. NVIDIA GPU가 있는 Linux에는 CUDA가 든 기본판을, GPU가 없는 Linux에만 작은 CPU 전용판을 설치한다.

**둘을 함께 쓸 때의 위험.** macOS에서 **PyTorch를 가져온 프로세스에서 XGBoost가 계산하면 프로그램이 죽는다.** 순서를 바꿔 XGBoost가 계산한 뒤 PyTorch를 가져오기만 해도 죽는다. 예외가 아니라 잡을 수 없다([엔진 설계 1.3절](Engine.md#13-xgboost와-pytorch를-한-프로세스에서-쓰지-않는다)). 그래서 다음을 지킨다.

- 라이브러리는 `fit`과 `load` 안에서만 가져온다. 패키지를 가져오는 것만으로는 올라오지 않는다.
- 실험마다 새 프로세스이므로([11.5](#115-미래-자료를-막는-방법)) 한 프로세스에는 하나만 올라온다. 두 구조를 한 프로세스에서 견주는 일은 하지 않고, 테스트도 프로세스를 나눈다.
- 둘 다 스레드 하나로 쓴다.

라이브러리는 기본 설치가 아니라 선택 설치 묶음(`trees`, `cnn`, GPU가 없는 Linux의 `cnn-cpu`)으로 둔다. 주문처럼 학습과 관계없는 컨테이너에 들이지 않기 위해서다. `fit`과 `load`는 묶음이 없으면 `uv sync --extra trees`나 `uv sync --extra cnn`을, macOS에 `libomp`가 없으면 `brew install libomp`를 알려 주는 `ImportError`를 낸다. 부스팅을 쓰지 않는 코드는 묶음이 없어도 돈다. 라이브러리의 버전은 잠그고, 버전을 올려 결과가 달라지면 구조의 [판](#114-부품의-판과-코드)을 올린다.

### 12.7 정한 것

| 정할 것 | 정한 값 | 고르지 않은 것 |
| --- | --- | --- |
| 만드는 순서 | 트리를 먼저 만들어 돌려 보고 CNN | 둘을 함께, 트리만 |
| 트리 라이브러리 | XGBoost(E346) | LightGBM, scikit-learn |
| CNN 라이브러리 | PyTorch(E340) | MLX, NumPy로 직접 |
| 모델이 받는 값의 모양 | 숫자 하나 또는 숫자 묶음으로 넓힘(E341) | 60일을 통계량 120개로 풀기 |

첫 CNN이 보는 것은 종가와 거래대금의 최근 60일을 창의 최저·최고에 맞춘 것이다([12.4](#124-작은-cnn)). 일수익률과 거래량은 바탕 논문에서 비슷한 입력이 뚜렷이 나빴다.

### 12.8 장치 선택

학습과 추론은 기계에 맞는 장치에서 한다(E350, S26). [roboframework.models.devices](../../../src/roboframework/models/devices.py)의 [choose_device](../../../src/roboframework/models/devices.py#choose_device)`(library, requested=None) -> DeviceUse` 하나를 모든 구조가 함께 쓴다. 구조를 알 때는 [choose_architecture_device](../../../src/roboframework/models/architecture.py#choose_architecture_device)`(architecture, requested=None)`를 부른다. 학습 전에 불러 쓸 장치를 미리 알 수 있고, 실험 실행기가 시도를 적기 전에 이것으로 확인한다.

**고르는 순서**

1. 사람이 고른 것: 함수의 `device` 인자, 없으면 환경 변수 `ROBOFRAMEWORK_DEVICE`. 값은 `auto`(기본), `cuda`, `mps`, `cpu`다. 실험은 새 프로세스에서 돌므로, 환경 변수면 실행기를 바꾸지 않아도 전해진다.
2. `auto`면 NVIDIA GPU(`cuda`), Mac GPU(`mps`), CPU 가운데 쓸 수 있는 첫 번째다.

| [Library](../../../src/roboframework/models/devices.py#Library) | `cuda` | `mps` |
| --- | --- | --- |
| `python`(선형 구조 둘) | 없음 | 없음 |
| `xgboost` | XGBoost가 CUDA용으로 만들어졌고, 작은 학습을 시켜 보니 실제로 GPU를 썼을 때 | 없음. [공식 설치 문서의 표](https://xgboost.readthedocs.io/en/stable/install.html)에서 macOS는 Apple 칩도 GPU를 지원하지 않는다. |
| `torch` | `torch.cuda.is_available()` | `torch.backends.mps.is_available()` |

- **GPU를 쓸 수 있는지는 라이브러리마다 스스로 답한다.** 드라이버에 GPU가 보여도 라이브러리는 못 쓸 수 있다. 예를 들어 [기본 `xgboost`는 CUDA 13용](https://xgboost.readthedocs.io/en/stable/install.html)이라, 드라이버가 CUDA 12까지만 지원하면 `xgboost-cu12`를 대신 설치해야 한다. 그래서 XGBoost에는 몇 줄짜리 자료를 `device=cuda`로 학습시키고 실제로 쓴 장치를 읽는다.
- 라이브러리를 부르는 안쪽 모듈(`_xgboost`, `_torch`)이 함수 둘을 갖춘다: 라이브러리를 열 수 있는지 보는 `check_library()`와, 쓸 수 없는 GPU와 까닭을 주는 `find_gpu_problems()`. 선택기는 이 둘만 부른다.
- **사람이 `cpu`를 골라도 라이브러리를 열 수 있는지 본다.** 설치되지 않았으면 `ImportError`다. 학습을 시작한 뒤에야 알면 설치 문제가 실패한 시도로 남는다.
- **장치를 고르는 프로세스에서는 계산을 시키지 않는다.** 실험 실행기는 부모 프로세스에서 트리와 CNN의 장치를 모두 묻는데, PyTorch를 가져온 프로세스에서 XGBoost가 계산하면 프로그램이 죽는다([12.6](#126-라이브러리)). 그래서 XGBoost의 작은 학습([try_cuda](../../../src/roboframework/models/_xgboost.py#try_cuda))은 CUDA용으로 만든 것일 때만 **새 프로세스에** 시키고, 그 답을 프로세스마다 한 번만 구한다. PyTorch에는 묻기만 한다. 둘을 가져오기만 하는 것은 된다.
- **조용히 바뀌지 않는다.** `auto`에서 CPU를 쓰면 까닭을 [DeviceUse](../../../src/roboframework/models/devices.py#DeviceUse)의 `note`에 남긴다. 사람이 고른 장치를 쓸 수 없으면 [DeviceError](../../../src/roboframework/models/devices.py#DeviceError)이고, `cuda`면 `xgboost-cu12`가 필요할 수 있다고 알린다. XGBoost는 GPU를 못 찾으면 경고만 하고 CPU로 바꾸므로, 학습과 읽기 뒤에 실제로 쓴 장치를 물어 고른 것과 다르면 `DeviceError`를 낸다.
- 선형 구조는 GPU용 계산이 아예 없다. 그래서 `cuda`나 `mps`를 골라도 오류가 아니라 CPU로 돌고 `note`에 적는다. 환경 변수 하나로 여러 실험을 돌릴 때 선형 실험만 모두 실패하지 않게 하기 위해서다.

**부품은 장치를 찾지 않고 받는다.** GPU를 쓸 수 있는 구조는 [AcceleratedArchitecture](../../../src/roboframework/models/architecture.py#AcceleratedArchitecture)를 채운다. `library`를 밝히고 `fit_on(examples, params, seed, device)`와 `load_on(files, device)`를 쓴다. 지금까지의 `Architecture`는 그대로이고 늘 CPU다.

**남기는 것.** 장치는 실험의 내용이 아니므로 실험 파일과 [실험 ID](#112-실험-파일)에 넣지 않는다.

| 어디 | 내용 |
| --- | --- |
| `experiment.json`의 `training_device` | 학습에 쓴 `device`, 고른 값 `requested`, 까닭 `note`. 이 키가 없는 옛 모델은 CPU로 읽는다. |
| 설명서의 `description` | 사람이 읽는 글 끝에 학습한 장치 |
| `ExperimentModel.training_device`, `inference_device` | 학습한 장치와, 이 객체가 예측하는 장치. 실험 결과에는 backtest가 옮겨 적는다. |

**장치가 달라도 되는 것과 안 되는 것**

- 어느 장치에서 저장한 모델이든 다른 장치에서 읽고 예측한다. 파일에 장치가 들어 있지 않고, [XGBoost 문서](https://xgboost.readthedocs.io/en/stable/gpu/index.html)도 GPU와 CPU 사이에 모델을 옮길 수 있다고 한다.
- 같은 실험을 다른 장치에서 학습하면 **모델이 조금 다를 수 있다.** 무작위로 줄을 뽑는 방법과 더하는 순서가 다를 수 있기 때문이다. 씨앗을 바꾼 것과 같은 종류의 차이로 본다.
- 그래서 같은 실험을 다른 장치에서 다시 제안해도 **앞의 결과를 준다.** 다시 돌리면 장치를 바꿔 가며 좋은 결과를 고르는 길이 된다. 씨앗을 실험 ID에서 뺀 것과 같은 까닭이다.
- 실제로 쓸 모델은 저장한 파일 그대로 쓰고, 다른 장치에서 다시 학습해 바꾸지 않는다.

**자동 선택은 하드웨어만 본다(정함).** 작은 모델은 자료를 옮기는 시간 때문에 GPU가 더 느릴 수 있다. CPU에서 트리의 학습은 한 구간에 1초가 안 걸린다([12.3](#123-부스팅-트리)).

| 선택지 | 좋은 점 | 나쁜 점 |
| --- | --- | --- |
| (가) 하드웨어만 본다(정함) | 사용자의 원칙 그대로이고, 어느 장치를 쓸지 미리 안다. | 작은 모델이 조금 느릴 수 있다. |
| (나) 줄 수가 기준보다 크면 GPU | 작은 모델도 빠르다. | 기준을 정하려면 NVIDIA 기계에서 재야 한다. 자료가 늘다가 장치가 바뀌어 결과가 달라질 수 있다. |

NVIDIA 기계가 생기면 재 보고 다시 정한다. 느리면 그동안은 `ROBOFRAMEWORK_DEVICE=cpu`로 고른다.

**확인하지 못한 것(I45).** 이 프로젝트의 컴퓨터는 Apple 칩이라 NVIDIA에서는 한 번도 돌려 보지 않았다. 선택 규칙은 가짜 환경으로 테스트했다. CUDA용으로 만들어졌다고 꾸민 XGBoost가 실제로는 GPU를 못 쓰는 경우는, 이 컴퓨터의 XGBoost에 진짜로 `cuda`를 시켜 확인했다. NVIDIA 기계에서 확인할 것은 GPU를 찾는지, CUDA 12 드라이버에서의 동작, 같은 씨앗에 같은 모델인지, CPU와 얼마나 다른지, 걸리는 시간, 부품의 자동 검사다.

### 12.9 알파 여러 개의 흐름을 채널로

약한 알파 여러 개의 최근 며칠 값을 CNN의 채널로 준다(E399, E415). 통계량 [formula_path](Features.md#87-여러-날의-흐름) 하나가 채널 하나다. 종가와 거래대금의 흐름과 섞어 쓸 수 있고, 길이(`days`)는 모두 같아야 한다.

```json
"features": [
  {"name": "price_path", "params": {"days": 60}},
  {"name": "formula_path", "params": {"days": 60, "text": "rank(close/ts_max(high,120))"}},
  {"name": "formula_path", "params": {"days": 60, "text": "volume/mean(volume,20)"}}
]
```

| 물음 | 정한 것 |
| --- | --- |
| 흐름의 값 | 날마다 **그날 알던 자료로 계산한 값**을 그대로 잇는다. 나흘 전의 값은 나흘 전에 계산한 값과 같다. 순위도 그날의 순위 종목과 그날의 주식 수로 매긴 것이다. |
| 순위로 줄지 | 식에 `rank`를 씌우면 순위다. **순위를 권한다.** 모두 0~1이고 종목 사이의 자리가 날마다 어떻게 바뀌었는지가 남는다. 시장 전체가 함께 움직인 것은 사라진다. |
| 그대로 줄 때의 크기 | **CNN이 학습 자료로 채널마다 맞춘다.** 가운데 값을 빼고 퍼진 정도로 나눈 뒤 −5와 5 사이로 자른다. 알파마다 크기가 달라(수익률은 0.01, 비율은 1) 맞추지 않으면 큰 채널이 배우는 것을 좌우하고, 극단값 하나가 오차를 끌고 간다. 창의 최저·최고에 맞추지 않는 이유는 알파의 높낮이 자체가 정보이기 때문이다. |
| 무엇으로 맞추나 | 학습 구간의 입력만 본다. 정답은 보지 않는다. 가운데는 중앙값, 퍼진 정도는 15%와 85% 자리의 차이의 절반이다. 평균과 표준편차는 극단값에 흔들려 쓰지 않는다. 값은 `training.json`의 `channel_scales`에 저장하고 예측할 때 그대로 쓴다. |
| 맞추지 않는 채널 | 값이 늘 −1과 1 사이인 것: 맨 바깥이 `rank`, `ts_rank`, `correlation`, `sign`인 식과, 기간에 맞춘 `price_path`·`trading_value_path`. `Column.needs_scaling`이 거짓이다. 맞출 채널이 없는 실험의 모델 파일은 전과 같다. |
| 빈 날 | [통계량 설계](Features.md#87-여러-날의-흐름)를 따른다. 오늘 값이 없으면 그 종목은 그날 빠진다. |
| 상한 210 | 창은 `식의 창 + days − 1`이다. 예측 20일이면 60일 흐름에는 식의 창이 131일까지, 20일 흐름에는 171일까지다. 공개 알파 10개(가장 긴 창 120일)는 60일로도 모두 들어간다(179일). 넘으면 [연구 설정의 검사](Backtest.md#65-researchsettings)가 시세를 읽기 전에 거부한다. |
| 숫자의 수 | 채널 하나에 첫 합성곱이 40개 늘어 12채널이면 1,161개다. 늘어난 만큼 우연을 외우기 쉬우므로, 알파 검사에서 서로 겹치지 않는 몇 개로 시작한다. |

**메모리.** 흐름은 날마다 하루씩 밀린 것이라 59일이 겹친다. 그래서 종목과 식마다 날짜별 값을 한 번만 담고, 흐름은 그 일부를 가리킨다(빈 날을 채운 흐름만 따로 담는다). 학습할 때 PyTorch에 넘기는 값도 한 번 더 복사하지 않는다.

2,800종목의 가짜 시세, 종목군 200개, 60일로 잰 값이다. 알파는 공개 알파 10개이고 종가와 거래대금의 흐름도 함께 넣었다. 다른 일이 함께 돌던 때라 시간은 거칠다.

| 채널 | 통계량 계산 | 한 구간의 학습(Mac GPU, 통계량 계산 포함) | 가장 많이 쓴 메모리 |
| --- | --- | --- | --- |
| 종가와 거래대금(551일) | 18초 | 37초 | 1.1GB |
| 여기에 알파 10개를 순위로(452일) | 62초 | 72초 | 1.5~1.7GB(줄이기 전 2.2GB) |
| 여기에 알파 10개를 그대로(452일) | 41초 | 59초 | 1.6GB(줄이기 전 2.5GB) |

순위와 그대로 가운데 어느 쪽이 잘 맞는지는 재지 않았다. 가짜 시세에는 배울 것이 없다.

## 13. 알파의 검사와 알파 쌍

알파를 실험에 넣기 전에 재는 검사와, 알파 둘로 새 후보를 만드는 방법이다(M2-T10, E328, E331, E338, E400). [13.7](#137-만드는-순서와-맡는-곳)의 순서 3과 4(models의 몫)는 만들었다: 쌍을 실험에 넣는 [pair_deviation](../../../src/roboframework/features/builtin_parts.py#PairDeviation)과 검사 [roboframework.models.screening](../../../src/roboframework/models/screening.py). 검사 기간을 자르고 입력을 만드는 일(5)은 [백테스트 설계 6.14](Backtest.md#614-알파-검사의-기간과-입력)에, 검사 기록과 명령(6)은 [실험 실행기 설계 5.4](Experiments.md#54-알파-검사)에 있다. 알파를 글로 적는 방법은 [통계량 설계 9절](Features.md#9-식으로-적는-통계량)에 있다. 숫자는 모두 가짜 자료로 잰 것이다.

```text
알파의 식 → 쌍으로 후보 더하기 → 검사(비교 기간보다 앞의 자료) → 고른 것을 실험 파일에 → 워크포워드
```

### 13.1 검사하는 기간

- 자료의 첫날부터 **비교 기간 첫날의 번호를 c라 할 때 c − A − 1번째 거래일**까지다(A는 정답까지의 날 `answer_days`, R18). 그날의 정답은 c − 1번째 거래일에 끝나 비교 기간 첫날 전에 끝난다. 학습과 검증 사이를 A만 띄우는 것과 같은 까닭이다([워크포워드](Backtest.md#62-워크포워드), E402, E439). 210거래일은 홀드아웃 앞의 간격이라 여기에 쓰지 않는다. 실험의 순위를 매기는 252일([11.7](#117-시도-기록과-결과))은 보지 않는다.
- 구간마다의 학습 자료로 따로 재어 한 번에 고르는 방법은 쓰지 않는다. 뒤 구간의 학습 자료에는 앞 구간의 검증 기간이 들어 있다.
- 예측 20일이면 지금 쓸 수 있는 날은 간격이 210일이던 때의 약 440~480일보다 190일쯤 많다. 서로 겹치지 않는 20일 묶음으로 치면 30개 남짓이다. 검사의 힘은 여기에 묶인다.
- **거래일을 모두 쓴다(E400).** 날마다의 값은 정답이 겹쳐 서로 닮으므로, 그 닮음만큼 t값을 깎는다([13.2](#132-검사-항목)). 종목군은 거래대금 상위 200종목이고, 함께 검사하는 알파와 기본 지표, 변동성을 모두 계산할 수 있고 정답이 있는 종목이다. 그래야 알파끼리 같은 종목으로 견준다. 그런 종목이 10개보다 적은 날은 뺀다.

### 13.2 검사 항목

알파와 정답(앞으로의 수익률)을 날마다 순위 점수로 바꾸고 평균 0, 표준편차 1로 맞춘다([standard_ranks](../../../src/roboframework/features/pairs.py#standard_ranks)). 그래서 두 점수의 하루 상관은 곱의 평균이다([daily_slope](../../../src/roboframework/features/pairs.py#daily_slope)). 기본 지표는 이미 있는 넷(6개월 모멘텀, 1개월 수익률, 변동성, 거래대금)이다.

| 검사 | 재는 방법 | 알려 주는 것 |
| --- | --- | --- |
| 1. 예측력 | 날마다 알파와 정답의 상관을 구해 평균 | 클수록 좋은지 나쁜지, 얼마나 |
| 2. 값의 순위 상관 | 날마다 두 알파의 상관을 구해 평균 | 0.7 이상이면 "겹침", 0.99 이상이면 "사실상 같은 알파" |
| 3. 날마다 예측력의 상관 | 1의 날마다 값끼리의 상관 | 함께 맞고 함께 틀리는지. 값은 달라도 이것이 높으면 나눠 담는 효과가 작다. |
| 4. 기본 지표를 뺀 예측력 | 날마다 알파에서 기본 지표 넷과 그 제곱으로 설명되는 몫을 빼고 1을 다시 잼 | 이미 아는 것 말고 더하는 것이 있는지. 제곱을 넣어 "변동성이 아주 크거나 작은 종목"의 영향도 뺀다. |
| 5. 틀어진 자료만의 상관 | 아래 | 예측이 빗나간 자료에서 둘의 닮음이 예상과 다른지 |

**믿을 만한지(E400).** 날마다의 값을 모두 쓰고, 정답이 겹쳐 이웃한 날이 닮는 만큼 t값을 깎는다. 날마다의 값을 그대로 세면 표본이 많아 보이기 때문이다.

- **깎은 t값**([daily_mean](../../../src/roboframework/models/screening.py#daily_mean)): 평균 ÷ √(분산 ÷ 날 수). 분산은 뒤로 `2A`일까지의 자기공분산을 `1 − k ÷ (2A + 1)`의 무게로 더한 것(Newey-West)이다. 더한 값이 0 이하이면 깎지 않는다. `날 수 × 그냥 분산 ÷ 깎은 분산`을 유효한 날 수로 함께 적는다. 20일 묶음으로 나누지 않으므로 묶음의 경계를 어디에 두느냐로 값이 흔들리지 않는다.
- **기준은 가짜 알파로 구한다.** 알파 자신도 날마다 닮으면(모멘텀처럼 천천히 바뀌는 값) 정답의 겹침과 만나 깎은 t값도 부푼다. 그래서 후보마다 이웃한 날 사이에 같은 종목의 점수가 닮은 정도 ρ(상관의 평균)를 재고, 같은 ρ로 날마다 이어지지만 정답과는 관계없는 가짜 알파(종목마다 `ρ × 어제 + √(1 − ρ²) × 잡음`)를 만들어 같은 정답으로 t값을 잰다. 그 t값들의 제곱평균제곱근이 그 후보의 배율 `null_scale`이다. ρ는 0~0.99로 자르고 0.05 단위로 묶어 같은 묶음은 가짜를 함께 쓴다. 가짜의 수는 기본 50개다.
- 판정에 쓰는 t값은 [13.12](#1312-두-단계-판정)대로 기본 지표가 아닌 후보는 **검사 4(기본 지표를 뺀 예측력)**의 것이다(E730). 넘어야 하는 t값의 크기는 `null_scale × z`이고, z는 시험한 서로 다른 후보의 수 M에 따라 양쪽 5%를 M으로 나눈 표준정규분포의 값이다([required_z](../../../src/roboframework/models/screening.py#required_z)). 배율이 1이면 깎은 t값이 이미 맞는 것이다.

| 시험한 후보 M | 1 | 10 | 55 | 100 | 300 |
| --- | --- | --- | --- | --- | --- |
| z | 1.96 | 2.81 | 3.32 | 3.48 | 3.76 |

- M은 볼 때마다 다시 세므로([13.5](#135-시험한-수를-남기는-방법)) 결과에는 t값과 배율만 적고 기준은 적지 않는다.
- 날이 많아졌어도 겹침을 깎으면 **진짜 알파도 대부분 넘지 못한다.** 그래서 떨어뜨리는 문턱이 아니라 "우연으로도 설명된다"는 표시로 쓴다. [우연의 기준](#117-시도-기록과-결과)과 같은 쓰임이다.

**틀어진 자료만의 상관(E328)**

1. 알파마다 정답과의 직선 `정답 = b × 알파`를 맞추고, 종목·날마다 벗어난 크기를 잰다. 날마다 크기가 절반보다 큰 쪽을 "틀어졌다"고 한다.
2. 두 알파가 모두 잘 맞은 줄을 빼고, 하나라도 틀어진 줄에서 두 알파의 상관을 잰다.
3. **같은 관계를 넣은 가짜 자료와 견준다.** 정답을 보고 줄을 골랐으므로 아무 일이 없어도 상관이 달라진다. 두 알파로 정답을 예측하고, 남은 오차를 같은 날 변동성이 비슷한 종목끼리(다섯 묶음) 섞어 가짜 정답을 40번 만든다. 관계와 변동성에 따른 오차의 크기는 남고 나머지는 사라진다.
4. 날마다의 `실제 − 가짜 평균`으로 위의 깎은 t값을 낸다. 양수면 틀어진 자료에서 둘이 예상보다 더 닮는다. 이 검사는 이미 같은 관계를 넣은 가짜와 견주므로 가짜 알파의 배율을 쓰지 않는다.
5. 1의 직선과 3의 예측은 모든 날을 묶은 최소제곱이고, 3의 가짜 정답도 날마다 순위 점수로 다시 바꾼다. 두 알파 모두 정답과 관계가 없으면 1의 직선은 0이고, 그때 "틀어졌다"는 정답 점수의 크기만으로 정해진다.

200번씩 모의시험한 결과다.

| 가짜 세계 | 전체 상관 | 틀어진 자료의 상관 | 견준 가짜의 상관 | 다르다고 한 비율 |
| --- | --- | --- | --- | --- |
| 특별한 일이 없음, 관계가 일정 | 0.385 | 0.364 | 0.366 | 6% |
| 특별한 일이 없음, 관계가 때에 따라 변함 | 0.385 | 0.370 | 0.367 | 4% |
| 함께 틀리는 종목에서만 둘이 닮음 | 0.490 | 0.507 | 0.476 | 98% |

**오차의 크기가 알파에 달려도 똑같이 표시된다.** 위의 4~6%는 오차의 크기가 변동성에만 달렸을 때다. 두 알파의 관계에 특별한 일이 없고 오차의 크기만 다른 것에 달리게 바꾸면 이렇다. 범위는 평가자와 설계자가 따로 잰 값이다.

| 오차의 크기가 달린 것 | t값의 평균 | 다르다고 한 비율 |
| --- | --- | --- |
| 변동성 | 0.2~0.4 | 3~6% |
| 첫 알파 | −1.4 | 27~30% |
| 두 알파의 합 | −5.3~−6.7 | 100% |
| 두 알파의 차이 | 4.4~6.2 | 98~100% |
| (견줌) 함께 틀리는 종목에서만 닮음 | 4.5 | 98% |

마지막 둘은 부호까지 같아 구별되지 않는다. 그래서 표시를 "둘이 함께 틀린다"로 읽지 않고 **"오차의 크기가 알파에 달렸거나, 함께 틀린다"**로 읽는다. 결과의 글에도 이렇게 적는다. 이 표시만으로 쌍을 버리거나 고르지 않는다.

첫 표의 첫 줄처럼 아무 일이 없어도 전체 상관보다 낮게 나오므로, 전체와 바로 견주지 않는다. 묶음 대신 가짜 40개의 흩어짐으로 판단하면 아무 일이 없을 때도 9~10%를 다르다고 해 쓰지 않는다.

### 13.3 알파 쌍으로 만드는 후보

두 알파가 저마다 정답과 맺은 선을 이으면 두 알파 사이의 선이 나온다. 그 선에서 벗어난 값이 새 후보다. 쓰임새는 미리 정하지 않고 다른 알파와 같은 검사로 고른다(E338).

두 알파의 점수를 `x₁`, `x₂`(표준편차 1), 정답과의 기울기를 `b₁`, `b₂`, 두 알파의 상관을 `ρ`라 한다. 선을 잇는 방법이 둘이고, 사용자가 둘 다 쓰기로 했다.

- **예측이 같아지는 선**: `정답 = b₁x₁`과 `정답 = b₂x₂`에서 정답을 지운 `b₁x₁ = b₂x₂`. 두 알파가 같은 예측을 내는 곳이다.
- **정답에서 이끌어 낸 선**: `x₁ = b₁ × 정답`과 `x₂ = b₂ × 정답`에서 정답을 지운 `x₂ = (b₂/b₁)x₁`. 정답 하나가 정해졌을 때 두 알파가 놓일 곳이다.

쌍마다 후보는 셋이다. 모두 `√(b₁² + b₂²)`로 나눈다.

| 후보(`form`) | 식 | 뜻 | 정답과의 상관 |
| --- | --- | --- | --- |
| `prediction_gap` | `b₁x₁ − b₂x₂` | 첫 알파가 둘째보다 얼마나 더 좋게 보는지. 방향이 있다. | `(b₁² − b₂²) ÷ √(b₁² + b₂² − 2ρb₁b₂)`. **두 알파의 힘이 같으면 0이다.** |
| `prediction_distance` | `b₁x₁ − b₂x₂`의 절댓값 | 두 예측이 얼마나 엇갈리는지 | 자료가 정한다. |
| `target_distance` | `b₁x₂ − b₂x₁`의 절댓값 | 정답 하나로 설명되는 자리에서 얼마나 벗어났는지 | 자료가 정한다. |

- 둘째 선의 방향이 있는 값은 정답과의 상관이 계산상 늘 0(`b₁b₂ − b₂b₁`)이라 후보에서 뺀다.
- 두 거리는 다른 정보일 수 있다. 기울기가 0.08과 0.04이고 `ρ`가 0.39면 둘의 상관은 0.32다. 기울기의 크기가 같으면 둘은 똑같고, 검사 2가 "사실상 같은 알파"로 표시한다.

**구조마다 새로 더하는 것**

| 구조 | `prediction_gap` | 두 거리 |
| --- | --- | --- |
| 선형 | **없다.** 두 알파를 더하고 뺀 값이라, 부모 둘을 빼면 남는 것이 없다. 순위로 다시 바꾸며 생기는 작은 차이뿐이고(모의시험에서 95~97%가 부모로 설명됨) 함께 넣으면 계수만 불안해진다. | 있다. 절댓값은 더하기로 만들 수 없다. |
| 부스팅 트리 | 조금. 트리는 알파를 하나씩 나누므로 비스듬한 경계를 만들려면 여러 번 나눠야 하는데, 한 번에 나누게 된다. | 조금. 여러 번 나눠 흉내 낼 수 있는 것을 쉽게 해 준다. 엇갈릴 때 어느 알파를 따를지도 배울 수 있다. |
| 작은 CNN | 쓰지 않는다. 흐름만 받는다. | 같음 |

- 거리는 한쪽 알파가 아주 크거나 작을 때도 커진다. 그래서 쌍 후보의 검사 4에서는 기본 지표와 함께 **부모 알파 둘과 그 제곱**도 뺀다. `prediction_gap`은 이 검사에서 남는 것이 없는 것이 당연하므로, 값 대신 "부모에 들어 있음"으로 적는다.
- 검사는 거리 **자체**가 수익률을 가리키는지만 본다. "엇갈릴 때 다른 알파를 덜 믿는다"처럼 조건으로 쓰는 값은 검사에 나타나지 않으며, 트리 실험에 넣었을 때와 뺐을 때를 견줘야 보인다.

### 13.4 선을 맞추고 실험에 넣는 방법

기울기는 정답이 있어야 나오므로 종목의 지난 시세만 받는 [통계량 부품](Features.md#81-통계량)으로는 만들 수 없다. 그렇다고 모델 구조마다 넣으면 구조가 늘 때마다 다시 써야 한다. 그래서 **통계량과 구조 사이에 한 단계**를 둔다.

```json
{"name": "pair_deviation", "params": {"first": "return_21d", "form": "prediction_distance", "second": "volatility_60d"}}
```

- 새 부품 모양 [FittedFeature](../../../src/roboframework/features/parts.py#FittedFeature)([통계량 설계 8.9](Features.md#89-학습-자료로-맞추는-통계량)): `fit(examples, params) -> 값`과 `apply(day, 값, params) -> 줄마다의 값`. `features`에 다른 통계량처럼 적는다. [pair_deviation](../../../src/roboframework/features/builtin_parts.py#PairDeviation)이 첫 부품이다. 맞춘 값은 `first_slope`, `second_slope`이고, 날마다 두 부모와 정답(구조가 배우는 정답)의 순위 점수로 구한 하루 기울기를 학습 구간에서 평균한 것이다. 열 이름은 `pair_<form>_<first>_vs_<second>`다.
- `first`와 `second`는 같은 실험이 고른 다른 통계량의 열 이름이다. 시세에서 계산하는 종목마다의 열이어야 하고, 없으면 `Experiment`를 만들 때 `ValueError`다. 둘이 같아도 `ValueError`다. 다른 쌍의 결과는 부모로 쓸 수 없다. `form`은 위의 셋 가운데 하나다. 부모의 순서는 이름순으로 맞춰, 뒤집어 적어도 같은 실험이다. 뒤집으면 `prediction_gap`의 부호만 바뀐다.
- `train_experiment`가 **그 구간의 학습 자료로만** `fit`을 불러 기울기를 구하고([fit_fitted_features](../../../src/roboframework/models/fitted_features.py#fit_fitted_features)), 열을 붙여([add_fitted_columns](../../../src/roboframework/models/fitted_features.py#add_fitted_columns)) 구조에 넘긴다. 맞춘 값은 [ExperimentModel](#1113-다른-패키지가-쓰는-것)의 `fitted_features`(열 이름마다 이름과 숫자)이고, 실험의 맞추는 통계량과 열이 꼭 같아야 한다([check_fitted](../../../src/roboframework/models/fitted_features.py#check_fitted)). `model/` 아래 `fitted_features.json`에 저장한다([fitted_to_bytes](../../../src/roboframework/models/fitted_features.py#fitted_to_bytes), [fitted_from_bytes](../../../src/roboframework/models/fitted_features.py#fitted_from_bytes)): `{"format": "roboframework.fitted_features", "format_version": 1, "features": {"<열 이름>": {"first_slope": 0.08, "second_slope": 0.04}}}`. 맞추는 통계량이 없는 실험에는 이 파일이 없고, 구조가 같은 이름의 파일을 내면 저장을 거부한다. 예측할 때는 저장한 기울기를 그대로 쓴다. **검증 구간에서 다시 맞추지 않는다.** 구간마다 선이 조금씩 다르다.
- 두 기울기가 모두 0이면 학습을 멈추고 `ValueError`다.
- 트리가 학습 구간을 네 토막으로 나눠 멈출 때를 정할 때([12.2](#122-표본이-적은-문제)), 선은 네 토막 전체로 맞춘 것이다. 멈출 때를 정하는 토막의 정답이 숫자 둘만큼 섞이지만 검증 구간과는 관계없다.
- 설명서의 필요한 통계량과 `Observation`에는 부모까지만 든다. `Experiment.observed_columns`(맞추는 열을 뺀 것)와 `computed_features`(시세에서 계산하는 통계량)가 이것을 주고, `fitted_features`가 맞추는 통계량이다. [compute_selected_features](Features.md#82-종목군)는 맞추는 통계량을 받아도 건너뛴다. 쌍의 값은 모델 안에서 계산하므로 **backtest는 바꿀 것이 없다.** 창의 길이도 부모의 것이다(맞추는 통계량의 창은 1).
- 크기를 맞추는 실험([14](#14-예측의-크기-맞추기))의 배우지 않은 날의 예측도 학습 구간 전체로 맞춘 선을 쓴다. 트리의 토막과 같은 까닭으로 숫자 둘만 섞인다.

**검사할 때**는 검사 기간을 시간 순서로 네 토막 내어, 한 토막의 값을 나머지 셋에서 맞춘 선으로 계산한다. 토막 앞뒤로 정답까지의 날 A만큼 띄운다(트리의 [네 토막](#122-표본이-적은-문제)과 같은 나눔). 두 기울기가 모두 0인 토막은 값이 모두 0이다. 선을 맞춘 자료로 다시 재면 좋게 나오기 때문이다. 두 기울기와 그 t값을 함께 보이고, 어느 쪽이든 t값이 1보다 작으면 "선이 흔들림"으로 표시한다.

관계가 때에 따라 변하고 거리에는 아무 뜻이 없는 가짜 자료에서, 두 거리의 t값은 모두 약 10%가 5% 기준을 넘었다. 쌍 후보의 t값은 조금 후하게 나온다고 읽는다.

### 13.5 시험한 수를 남기는 방법

쌍은 빠르게 는다. 쌍마다 후보가 셋이라, 알파 10개면 45쌍에 135개이고 기본 지표 넷까지 묶으면 91쌍에 273개다. 많이 만들수록 우연히 좋은 것이 나오므로 모두 센다.

- 검사 하나가 폴더 하나(`screenings/<번호>/`)다. [시도 기록](#117-시도-기록과-결과)처럼 **재기 전에** `proposal.json`(알파의 식, 만든 쌍, 예측 기간, 이유, 제안한 쪽, 시각, 검사 기간)을 쓰고 끝나면 `result.json`을 쓴다. 멈추거나 실패한 것도 남고, 지우는 기능은 없다.
- 쌍은 만든 순간 센다. 좋은 쌍만 골라 적는 길을 두지 않는다. 검사 도구가 쌍을 만들고 모두 적는다.
- **M은 지금까지 검사한 서로 다른 후보의 수다.** 맞춘 식(쌍이면 부모 둘과 `form`)과 예측 기간이 같으면 하나다. 분기가 바뀌어도 0으로 돌리지 않는다. 기준은 파일에 적지 않고 볼 때마다 지금의 M으로 다시 계산한다.
- 같은 후보를 같은 기간에 다시 검사하면 앞의 결과를 준다.
- 실험의 시도 수에는 더하지 않는다. 검사는 비교 기간을 보지 않으므로 비교 기간의 우연과 따로 센다. 실험의 결과를 볼 때 M도 함께 보인다.
- 검사를 거치지 않은 알파도 실험에 넣을 수 있다. 그런 알파는 실험 결과에 "검사하지 않음"으로 표시한다.

### 13.6 정한 것

| 결정 | 다른 선택지 | 정한 쪽과 까닭 |
| --- | --- | --- |
| 쌍의 후보는 두 선 모두에서 낸 셋이다. | 한 선만 | 사용자. 두 거리가 다른 정보일 수 있다. |
| `rank`를 처음부터 넣는다([통계량 설계 9.6절](Features.md#96-종목-사이의-순위)). | 10개를 돌려 본 뒤 | 리드. 사용자가 원하는 것이 WorldQuant식 알파이고 그 다수가 `rank`를 쓴다. |
| 그날 값이 빈 종목은 그날 종목군에서 뺀다. | 가운데 순위로 채움 | 리드. 지금의 규칙이고, 모르는 값을 지어내지 않는다. |
| 검사를 넘지 못한 알파는 표시만 한다. | 실험을 막음 | 리드. 20일 묶음이 24개뿐이라 진짜 알파도 대부분 넘지 못하고, 막으면 조건으로만 쓸모 있는 값도 잃는다. |

### 13.7 만드는 순서와 맡는 곳

| 순서 | 맡는 곳 | 할 일 |
| --- | --- | --- |
| 1 | models | `DailySeries`의 시가·고가·저가, 설정값의 종류 "글", 식 읽기와 맞추기, 계산기와 `MarketTrack`, 부품 `formula`와 넓힌 자동 검사([통계량 설계 9절](Features.md#9-식으로-적는-통계량)), `Experiment.uses_full_bars` |
| 2 | backtest | `QuoteHistory`와 `daily_series(full_bars=…)`에 시가·고가·저가. 실험이 쓸 때만 넣기. **여기까지 되면 식을 실험에 쓸 수 있다.** |
| 3 | models | `FittedFeature`와 `pair_deviation`, `fitted_features.json`. **만듦** |
| 4 | models | `roboframework.models.screening`: 쌍 만들기와 다섯 검사. 날마다의 통계량과 앞으로의 수익률을 받아 결과 값만 낸다. **만듦**([13.8](#138-검사의-공개-인터페이스)) |
| 5 | backtest | 검사 기간을 자르고([13.1](#131-검사하는-기간)), 그 안의 통계량과 수익률을 만들어 4에 넘기는 함수 |
| 6 | experiments | 검사 기록 `screenings/`, 서로 다른 후보의 수 M, 검사와 결과를 보는 명령, 실험 결과에 M과 "검사하지 않음" 표시 |

- 2는 1의 `DailySeries`가, 5는 4가, 6은 5가 있어야 한다. 3과 4는 2와 함께 할 수 있다.
- 가짜 자료와 견주는 검사 5는 쌍 후보를 뺀 알파끼리만 한다. 새 의존성은 필요 없다.
- 첫 실행은 [통계량 설계 9.2절](Features.md#92-문법과-연산자)의 10개로 한다.

### 13.8 검사의 공개 인터페이스

[screen_alphas](../../../src/roboframework/models/screening.py#screen_alphas)`(features, returns, *, alphas, base, volatility, answer_days, make_pairs=True, fake_alphas=50, fake_answers=40, seed=0, references=()) -> Screening`이 검사 하나를 한다. 파일을 읽거나 쓰지 않고, 시세도 보지 않는다.

| 받는 것 | 내용 |
| --- | --- |
| `features` | 날짜 → 종목 → 열 이름 → 값. 검사 기간 안의 날마다의 통계량이다. 숫자가 아닌 값(`None`, 흐름)은 그 종목을 그날 빼는 것으로 다룬다. |
| `returns` | 날짜 → 종목 → 앞으로의 수익률(정답). 두 매핑에 모두 있는 날만 쓴다. |
| `alphas`, `base` | 검사할 알파와 기본 지표의 열 이름. 알파가 하나도 없으면 `ValueError`다. |
| `volatility` | 검사 5에서 오차를 섞는 묶음을 정할 변동성의 열 이름 |
| `answer_days` | 정답까지의 날 A. t값을 깎는 길이(`2A`)와 쌍의 네 토막 사이의 간격에 쓴다. 날이 `4A`보다 적으면 `ValueError`다. |
| `make_pairs` | 참이면 알파와 기본 지표의 모든 두 열(이름순)마다 세 후보를 더한다. |
| `fake_alphas`, `fake_answers`, `seed` | 가짜 알파의 수, 검사 5의 가짜 정답의 수, 씨앗. 같은 입력과 씨앗이면 결과가 같다. |
| `references` | 비교용 알파([ReferenceAlpha](../../../src/roboframework/models/screening.py#ReferenceAlpha))의 모음. 이미 약한 알파 풀에 든 알파의 정의이고, 후보가 아니라 겹침만 잰다([13.12](#1312-두-단계-판정)). 이름이 겹치면 `ValueError`, `ReferenceAlpha`가 아니면 `TypeError`다. |

정수가 아니면 `TypeError`, 1보다 작으면 `ValueError`다. 결과는 모두 바꿀 수 없는 값이다.

| 타입 | 필드 |
| --- | --- |
| [Screening](../../../src/roboframework/models/screening.py#Screening) | `first_day`, `last_day`, `day_count`, `answer_days`, `candidates`, `comparisons`, `references`(비교용 알파의 결과, 주지 않았으면 빈 튜플) |
| [ReferenceAlpha](../../../src/roboframework/models/screening.py#ReferenceAlpha) | `name`(풀에서의 이름), `columns`(`features`의 열 이름 하나, 쌍이면 부모 둘), `form`(쌍의 모양, 하나면 `None`). 열이 하나면 `form`이 없고 둘이면 있어야 한다. 어기면 `TypeError`나 `ValueError`다. |
| [ReferenceResult](../../../src/roboframework/models/screening.py#ReferenceResult) | `name`, `columns`, `form`, `day_count`(값을 잴 수 있었던 날), `correlations`(후보 이름 → 값의 순위 상관, 바꿀 수 없는 매핑. 계산할 수 없으면 `None`), `is_computed` |
| [CandidateResult](../../../src/roboframework/models/screening.py#CandidateResult) | `name`(알파의 열 이름이거나 `pair_<form>_<first>_vs_<second>`), `is_base`, `pair`, `power`(검사 1), `null_scale`, `persistence`(ρ), `adjusted_power`(검사 4. 기본 지표와 `prediction_gap`은 `None`), `adjusted_halves`(검사 4의 날마다 값을 앞뒤 둘로 나눈 평균, 없으면 `None`), `in_parents`, `judged_t`, `p_value`, `required_t(M)`, `is_strong(M)`, `passes(M)`(`is_strong`의 옛 이름). 판정은 [13.12](#1312-두-단계-판정) |
| [PairLine](../../../src/roboframework/models/screening.py#PairLine) | `first`, `second`, `form`, `first_slope`, `second_slope`(모든 날의 하루 기울기의 깎은 t값), `is_unstable`(어느 쪽이든 \|t\| < 1) |
| [Comparison](../../../src/roboframework/models/screening.py#Comparison) | `first`, `second`, `value_correlation`(검사 2), `power_correlation`(검사 3. 셀 수 없으면 `None`), `twisted`(검사 5, 쌍 후보가 끼면 `None`), `overlaps`(0.7 이상), `is_same`(0.99 이상) |
| [TwistedCorrelation](../../../src/roboframework/models/screening.py#TwistedCorrelation) | `actual`, `fake`(날마다 값의 평균), `difference`(`실제 − 가짜 평균`의 깎은 t값) |
| [DailyMean](../../../src/roboframework/models/screening.py#DailyMean) | `mean`, `t`, `day_count`, `effective_count` |

- 검사 4는 날마다 상수와 기본 지표(자기 자신은 뺌)와 그 제곱으로, 쌍 후보면 부모 둘과 그 제곱도 더해 최소제곱으로 설명하고 남은 값과 정답 점수의 상관이다. 설명하는 값이 서로 겹쳐 풀 수 없는 날은 뺀다.
- 견주는 짝은 알파와 기본 지표끼리 모두, 쌍 후보와 알파·기본 지표 모두, 같은 부모의 쌍 후보끼리다. 쌍 후보끼리 모두 견주면 후보 273개에 짝이 3만 개를 넘기 때문이다.
- 계산은 표준 라이브러리만 쓴다. 가짜 알파와 검사 5가 시간의 대부분을 쓴다.

### 13.9 탐색

강한 알파도 약한 알파 풀도 아닌 후보도 낮은 확률로 골라 실험해 본다(E684, [13.12](#1312-두-단계-판정)). 문턱은 진짜 알파도 대부분 넘지 못할 만큼 높아([13.2](#132-검사-항목)), 넘은 것만 실험하면 조건으로만 쓸모 있는 값이나 짧은 표본에서 운이 나빴던 값을 영영 보지 못한다.

[explore_candidates](../../../src/roboframework/models/screening.py#explore_candidates)`(screening, tested, *, rate=0.05, seed, pool=None) -> tuple[str, ...]`

- `screening`은 [screen_alphas](#138-검사의-공개-인터페이스)의 결과, `tested`는 지금까지 시험한 서로 다른 후보의 수 M([13.5](#135-시험한-수를-남기는-방법)), `rate`는 탐색 확률(기본 0.05, R36), `seed`는 씨앗이다.
- **고르지 않는 것**: 강한 알파(`is_strong(tested)`), 약한 알파 풀에 든 후보(`pool`. 주지 않으면 `weak_pool(screening, tested)`), 기본 지표(실험에 늘 넣을 수 있는 이미 아는 값이라 탐색할 까닭이 없다), 부모에 들어 있는 쌍 후보(`in_parents`. 부모 둘이면 같은 것을 알 수 있다). 앞의 둘은 이미 고른 것이다. 남은 후보마다 따로, 결과의 후보 순서대로 `random.Random(seed)`에서 수 하나를 뽑아 `rate`보다 작으면 고른다.
- 결과는 고른 후보의 이름(알파의 열 이름이거나 쌍 후보의 이름)을 결과의 후보 순서로 담은 튜플이다. 같은 입력과 씨앗이면 늘 같다.
- `screening`이 `Screening`이 아니거나 `seed`가 정수가 아니면(`bool` 포함) `TypeError`, `rate`가 `require_real`을 어기면 `TypeError`나 `ValueError`, 0~1 밖이면 `ValueError`다. `tested`는 [required_z](#132-검사-항목)와 같이 검사한다.

**탐색의 원칙**

1. **표시한다.** 탐색으로 고른 후보는 결과와 실험 기록에 "탐색"으로 표시해, 검사를 넘은 근거처럼 읽히지 않게 한다. 탐색으로 넣은 알파로 좋아진 실험도 검사의 근거가 생긴 것이 아니다.
2. **세는 수를 줄이지 않는다.** 탐색으로 고른 후보도 검사한 후보이므로 M에서 빼지 않고, 그것을 넣은 실험도 실험의 시도 수에서 빼지 않는다. 그래서 우연의 문턱이 느슨해지지 않는다.
3. **기록한다.** 씨앗, 확률, 그때의 M, 고른 이름을 남겨 같은 고름을 다시 만들 수 있게 한다. 기록과 표시는 부르는 쪽(백테스트와 실험 실행기)이 한다.
4. 씨앗을 바꿔 가며 마음에 드는 고름이 나올 때까지 다시 뽑지 않는다. 그러면 탐색이 고르기가 된다.

### 13.12 두 단계 판정

검사의 판정을 둘로 나눈다(I64, E730, S41). 처음의 판정은 기본 지표를 빼기 전의 예측력(검사 1)으로 봐서, 기본 지표의 힘을 물려받은 후보가 무더기로 넘었다(2026-W52 숙제에서 157개, E728). 그래서 두 단계 모두 **기본 지표를 뺀 예측력**(검사 4)으로 본다.

**판정의 t값** [judged_t](../../../src/roboframework/models/screening.py#CandidateResult): 기본 지표가 아닌 후보는 `adjusted_power.t`, 기본 지표 자신은 참고로 `power.t`다. `adjusted_power`가 없는 후보(부모에 들어 있는 `prediction_gap`, 풀 수 없던 후보)는 `None`이고, 어느 단계에도 들지 않는다. `p_value`는 `judged_t ÷ null_scale`을 표준정규분포로 본 양쪽 p값이다. 그래서 강한 알파의 문턱(`null_scale × z`)은 `p ≤ 0.05 ÷ M`과 같다.

| 단계 | 기준 | 쓰임 |
| --- | --- | --- |
| **강한 알파** `is_strong(M)` | `|judged_t| ≥ null_scale × required_z(M)`(본페로니, 13.2). 기본 지표는 참고로만 본다. | **보고용.** "우연으로 설명하기 어렵다"는 표시다. |
| **약한 알파 풀** [weak_pool](../../../src/roboframework/models/screening.py#weak_pool) | 셋을 모두 지킨다. (1) 판정의 p값으로 **Benjamini–Hochberg FDR q ≤ 0.2**를 통과한다. (2) 이미 풀에 있는 알파와, 같은 검사에서 먼저 받은(판정의 t값이 더 큰) 후보와의 **값의 순위 상관 |ρ| < 0.7**. (3) 검사 기간을 앞뒤 둘로 나눠 **두 쪽의 방향(부호)이 같다**. | **모델에 넣을 재료.** |

- **약한 알파는 하나만으로 근거가 아니다.** 풀은 "버리기에는 아까운 것"의 모음이고, 쓸모는 그것을 넣은 모델 실험(시도로 센다, [11.7](#117-시도-기록과-결과))과 홀드아웃이 판정한다. 풀에 들었다는 것을 결과에 근거처럼 적지 않는다.
- **FDR**: 판정하는 때의 후보 전체 M에 대해 적용한다. 이 검사의 후보(기본 지표를 빼고 판정의 t값이 있는 것)의 p값을 작은 순서로 세워 `p_(k) ≤ q × k ÷ M`인 가장 큰 k까지 통과한다. M은 지금까지 시험한 서로 다른 후보의 수이고, 이 검사에 없는 후보의 p값은 모르므로 1로 본다(덜 넘기는 쪽). M이 이 검사의 후보 수보다 작으면 후보 수를 쓴다.
- **겹침**: 통과한 후보를 판정의 t값의 크기가 큰 순서로 하나씩 보고, 이미 받은 것(넘겨받은 `pool`, 검사 결과의 비교용 알파, 이번에 받은 것)과 하나라도 |ρ| ≥ 0.7이면 뺀다. 상관은 검사 결과의 [검사 2](#132-검사-항목), 비교용 알파의 상관, 부르는 쪽이 준 `overlaps`를 쓴다. 셋 모두에 없는 짝은 겹치지 않는 것으로 본다.
- **비교용 알파**(E744, S41): 앞 검사에서 풀에 든 알파는 이번 검사의 후보가 아니어서 검사 2에 없다. 그래서 [screen_alphas](#138-검사의-공개-인터페이스)가 `references`로 그 정의를 받아, 이번 검사의 날과 종목으로 값을 다시 계산하고 후보마다 값의 순위 상관만 잰다.
  - 값: 열 하나면 그 열의 날마다 순위 점수다. 쌍이면 부모 두 열로 후보의 쌍과 같은 네 토막의 선을 이번 날들에서 맞춰 값을 낸다([13.4](#134-선을-맞추고-실험에-넣는-방법)).
  - 줄: 후보의 줄(그날 모든 열과 정답이 있는 종목) 가운데 비교용 알파의 열도 숫자인 종목만 쓰고, 그 종목들로 후보의 점수와 정답을 다시 순위로 바꾼다. 그 종목이 10개보다 적은 날은 뺀다. 비교용 알파의 열은 후보의 줄을 정하지 않으므로, 비교용 알파를 주든 말든 후보의 결과는 같다.
  - 상관은 날마다의 상관의 평균이다(검사 2와 같다). 잴 수 있었던 날이 검사 날의 절반보다 적으면(열이 없거나 값이 모자람) 계산할 수 없는 것으로 보고 `correlations`를 `None`으로 남긴다. 그 비교용 알파와의 겹침은 모르는 것이므로 `overlaps`로 주지 않으면 겹치지 않는 것으로 본다. 부르는 쪽은 `is_computed`가 거짓인 것을 기록에 남긴다.
  - 비교용 알파는 후보가 아니다. 판정(강한 알파, FDR), 시도 수 M, 탐색에 들지 않는다. 이름이 이번 후보와 같아도(같은 알파를 다시 검사) 따로 두며, 그 후보는 자기 자신과 겹쳐 풀에 다시 들지 않는다.
- **방향**: [screen_alphas](#138-검사의-공개-인터페이스)가 검사 4의 날마다 값을 날의 순서로 앞뒤 둘로 나눈 평균 `adjusted_halves`를 함께 낸다. 두 평균의 곱이 0보다 커야 한다. 앞뒤가 다르면 한쪽 기간의 운으로 보인 것일 수 있다.

`weak_pool(screening, tested, *, q=0.2, pool=(), overlaps=None) -> tuple[str, ...]`: 받은 후보의 이름을 판정의 t값의 크기가 큰 순서로 낸다. `pool`은 이미 풀에 있는 알파의 이름이고, 검사 결과의 비교용 알파는 주지 않아도 풀에 있는 것으로 본다. `overlaps`는 두 이름의 `frozenset` → 값의 순위 상관이다(검사에도 비교용 알파에도 없는 짝을 줄 때만 쓴다). `screening`이 `Screening`이 아니면 `TypeError`, `q`가 0~1(0 제외) 밖이면 `ValueError`, `tested`는 `required_z`와 같이 검사한다.

- 탐색([13.9](#139-탐색))은 강한 알파도 풀도 아닌 후보에서 고른다.
- 숙제의 알파 칸([숙제 5.4](ExperimentsHomework.md#54-검사-뒤-실험에-넣는-규칙))과 검사 기록의 판정(`judge`)이 이 두 단계를 쓰게 바꾸는 일은 실험 실행기가 한다.

### 13.10 숙제의 알파 후보

[자기개선 숙제](ExperimentsHomework.md#5-알파-후보-만들기)가 검사에 넣을 알파를 만든다(E692, E699). [roboframework.models.homework](../../../src/roboframework/models/homework.py)에 있다.

**카탈로그** [alpha_catalog](../../../src/roboframework/models/homework.py#alpha_catalog)`() -> tuple[CatalogAlpha, ...]`. [공개 알파 목록](../../../reference/research/공개알파목록.md)의 식을 사람이 [식](Features.md#9-식으로-적는-통계량)으로 옮겨 고정한 21개다. [CatalogAlpha](../../../src/roboframework/models/homework.py#CatalogAlpha)`(name, choice, source, priority, note, blocked=False)`의 `choice`는 하나로 맞춘 `formula`다. 우선순위 1~10은 목록 5절의 10개, 11~21은 1.3절의 대표 15개 가운데 일봉만으로 되는 것이다. 옮기며 바꾼 곳은 `note`에 적었다. `blocked`가 참인 것은 숙제가 고르지 않는다. 시세 밖의 자료로 만든 13개는 따로 [new_data_catalog](../../../src/roboframework/models/homework.py#new_data_catalog)`()`의 계열 `new_data`다([Features.md 11.5](Features.md#115-시험의-차례)). 공매도 둘은 `blocked`로 막아 두었다.

- 가격의 차이를 종목끼리 견주는 곳(목록 1.2절의 함정 1)은 비율이나 수익률로 바꿨다: 20, 12, 34, 40번. 9번의 조건은 `sign`과 `max`로 적었다. 101번은 가격에 0.001을 더하는 것이 단위를 섞어 빼고, 고가=저가인 날은 빈값이다. 53번은 원래 delay-0이다.
- 뺀 것: 43번(5절의 6번과 같은 생각을 고친 것이라 겹침), 24·52번(210일 상한 초과), 42번(VWAP).
- **분기 재무의 계열 `fundamentals`**: [fundamentals_catalog](../../../src/roboframework/models/homework.py#fundamentals_catalog)`()`는 [Features.md 12.8](Features.md#128-부품과-받는-입력)의 다섯(P1, P2, E1, E2, G1)이고 식이 아니라 부품 `fundamental`의 설정값이다. 자료가 채워질 때까지 모두 `blocked`다. `propose_alphas`는 식이 아닌 카탈로그 알파를 막지 않았을 때 부품의 설정값 검사(막음 포함)와 210일 상한, 열쇠의 겹침만 보고 `public_list`로 낸다. 지금의 두 카탈로그는 모두 식이라 결과가 바뀌지 않는다.

**열쇠** [alpha_key](../../../src/roboframework/models/homework.py#alpha_key)`(choice, horizon_days) -> str`: 검사 기록의 [후보 열쇠](Experiments.md#54-알파-검사)와 같은 글이다(테스트가 둘을 견준다). 투자 모델 패키지가 실험 실행기를 가져오지 않으므로 여기 따로 둔다.

**후보** [propose_alphas](../../../src/roboframework/models/homework.py#propose_alphas)`(catalog, screened_keys, past_alphas, *, count, sources, level, horizon_days, seed, overlaps=None, answer_days=None, limit_days=210) -> tuple[ProposedAlpha, ...]`

| 인자 | 뜻 |
| --- | --- |
| `catalog` | 카탈로그(또는 그 일부) |
| `screened_keys` | 이미 검사한 후보의 열쇠. 이것과 겹치는 후보는 내지 않는다. |
| `past_alphas` | 지난 검사에서 잰 알파 [PastAlpha](../../../src/roboframework/models/homework.py#PastAlpha)`(choice, t)`. `t`는 예측력의 깎은 t값이다. 변형과 묶음의 바탕이며 `formula`만 쓴다(쌍과 기본 지표는 부르는 쪽이 빼도 되고, 여기서도 쓰지 않는다). |
| `count`, `sources`, `level` | 만들 수, `public_list`와 `variation`의 비율, 단계(1~3) |
| `horizon_days`, `answer_days` | 열쇠의 예측 기간과, 210일 상한을 볼 정답까지의 날(주지 않으면 `horizon_days`) |
| `seed` | 씨앗(정수나 글). 같은 입력과 씨앗이면 같은 결과다. |
| `overlaps` | 단계 3에서 묶지 않을 짝: 두 알파의 열 이름의 `frozenset` → 값의 순위 상관. 절댓값이 0.7 이상이면 묶지 않는다. 없는 짝은 겹치지 않은 것으로 본다. |
| `limit_days` | 식의 창 + 정답까지의 날의 상한(E308, 기본 210) |

결과 [ProposedAlpha](../../../src/roboframework/models/homework.py#ProposedAlpha)`(choice, origin, parents, change, level)`: `origin`은 `public_list`, `variation`, `combination`, `parents`는 바탕 식(공개 목록이면 비어 있음), `change`는 바꾼 것의 글, `level`은 그 후보를 만든 방법의 단계다.

순서: 단계가 2 이상이면 먼저 그 단계의 방법으로 `count`의 절반(내림)을 만든다. 남은 수를 `sources`의 비율로 나눠(반올림) 공개 목록을 우선순위대로, 그다음 단계 1의 변형을 만든다. 모자라면 공개 목록에서 채운다. 모든 후보는 [하나로 맞춘](Features.md#94-하나로-맞추기와-한도) 식이고, 읽을 수 없거나 상한을 넘거나 열쇠가 겹치면 버리고 다시 뽑는다(한 칸에 100번까지).

| 단계 | 만드는 법 |
| --- | --- |
| 1 | 바탕 알파를 `|t|`에 비례해 뽑고(모두 0이면 고르게), 바꿀 수 있는 것 가운데 하나를 고르게 뽑는다: 기간 연산자(`delay`, `ema` 포함) 하나의 기간을 0.5·0.75·1.5·2배(내림, 최소 2), `mean`↔`decay_linear`, `sum`→`mean`, `ts_max`↔`ts_min`(부호를 뒤집어 `-1 ×`), 가지 하나를 `rank`로 감싸거나 `rank`를 벗기기 |
| 2 | 새 연산자 묶음 하나(식 전체를 `decay_linear(·, 3·5·10)`로 감싸기, `mean`을 `stddev`로) 뒤에 단계 1의 바꿈 하나 |
| 3 | `|t|`에 비례해 뽑은 알파 둘(겹침 0.7 미만)을 `rank(a) × rank(b)`, `rank(a) − rank(b)`, `sign(b) × a` 가운데 하나로 묶는다. `sign(b) × a`는 설계의 `b > 0 ? a : −a`다. |

- **`ema`도 기간 연산자다(M10-T4).** 처음에는 기간 연산자의 목록에 `ema`가 빠져 있어, `ema(x, d)`가 든 식은 그 기간을 바꾸는 변형이 없었고(감싸기와 `rank` 바꿈만), 에이전트의 `features` 바꿈(통계량 하나의 창 길이)도 `ema`의 기간을 고르지 못했다. 이제는 다른 기간 연산자와 같이 센다. 달라지는 것: 바탕 식에 `ema`가 있으면 단계 1의 바꿀 수 있는 것이 기간 하나당 넷(0.5·0.75·1.5·2배, 같은 값은 빼고) 늘어 같은 씨앗에서도 고르는 변형이 바뀐다. `ema(x, d)`는 3d일에서 자르므로(Features.md의 9절) 기간을 2배로 하면 창이 6d일이 되어 210일 상한에 걸려 버려지기 쉽다. 카탈로그 21개에는 `ema`가 없으므로 공개 목록의 후보와 `ema`가 없는 바탕 식의 변형은 그대로다. 앞 숙제의 기록은 그때의 셈 그대로 두고 고치지 않는다.
- **만들지 않은 것.** `delta`↔수익률 바꾸기는 하나로 맞춘 식에서 `delta`가 `x − delay(x, d)`로 풀려 찾을 수 없어 뺐다. 단계 2의 `ts_argmax`, `ts_argmin`, `signedpower`, 비교와 `x ? y : z`는 [식의 문법](Features.md#92-문법과-연산자)에 없다. **단계 3의 장세 지표와의 곱**은 식이 장세 지표를 부를 길이 없어 만들지 않는다. 장세 지표는 따로인 부품(종목군 전체의 값)이고, 종목마다의 식에서 그날의 시장 값을 읽는 입력이 없다. 그 길을 만들면 [Features.md 10.3](Features.md#103-종목-지표와-곱한-네-쌍)의 네 쌍처럼 곱한 부품으로 더한다. 단계 4는 숙제가 만들지 않는다.
- **계열마다의 단계(E698).** 단계는 계열마다 따로 둔다. 공개 목록은 숙제 계획 파일의 `screening.level`, 다른 계열은 `screening.families`의 그 계열 줄에 있는 `level`이다([계열 검사](ExperimentsHomework.md#55-계열-검사)). 숙제는 계열마다 검사를 따로 두고, 그 계열의 카탈로그와 단계, 알파 수(`alphas`), 출처의 비율(`sources`)로 `propose_alphas`를 따로 부른다. 공개 목록의 `count`를 계열끼리 나누지 않는다. 함수의 모양은 계열이 늘어도 같다.

### 13.11 숙제의 모델 변형

[propose_variants](../../../src/roboframework/models/homework.py#propose_variants)`(base, *, count, width, kinds, architectures, extra_features, seed, known_ids) -> tuple[ProposedVariant, ...]`는 [숙제의 6절](ExperimentsHomework.md#6-모델-변형-만들기)대로 바탕 실험을 바꾼 실험을 `count`개까지 만든다. 같은 입력과 씨앗이면 같다.

- 칸마다 종류를 `kinds`(`hyperparameter`, `features`, `training`, `architecture`)의 비율로 뽑고 바꿀 곳을 뽑는다. `width`가 `small`이면 한 곳을, `wide`면 같은 종류의 서로 다른 두세 곳을 바꾼다. `small`은 `architecture`를 고르지 않는다.
  - `hyperparameter`: 구조의 설정값 하나를 범위 안에서 한 칸(정수 ±1, 실수 ×0.75나 ×1.25를 유효 숫자 여섯 자리로, 고르는 값은 옆의 값, 참·거짓은 뒤집기)
  - `features`: 통계량 하나 빼기, `extra_features`(기본 지표와 검사를 넘은 알파) 가운데 실험에 없는 것 하나 더하기, 통계량 하나의 창 길이 바꾸기(식은 기간 하나를 13.10처럼, 다른 부품은 이름이 `days`로 끝나는 정수 설정값 하나를 0.5·0.75·1.5·2배)
  - `training`: `training_days`나 `validation_days`를 0.75배나 1.5배
  - `architecture`: `architectures` 가운데 다른 구조로, 처음 설정값은 이 절의 예의 값(`rank_linear`, `rank_linear_with_average`, `boosted_trees`, `small_cnn`). 받지 못하는 종류의 통계량은 빼 본다(종목과 시장 → 종목만 → 흐름만).
- 만든 실험이 실험 파일의 검사에서 거부되거나, `known_ids`나 바탕의 ID와 같거나, 이미 낸 것과 같으면 버리고 같은 생성기로 다시 뽑는다. 100번 안에 못 만들면 그 칸은 내지 않는다.
- 결과 [ProposedVariant](../../../src/roboframework/models/homework.py#ProposedVariant)`(experiment, kind, width, change, tries)`: `change`는 바꾼 곳마다 `"architecture.<설정값>": [전, 후]`, `"features.add"`, `"features.remove"`, `"features.window": [전, 후]`, `"training_days"`·`"validation_days": [전, 후]`, `"architecture": [전, 후]`이고, `tries`는 그 칸에서 뽑은 횟수다.
- 예측 대상, 크기 맞추기, 씨앗은 바꾸지 않는다.

## 14. 예측의 크기 맞추기

예측의 **크기와 그 오차를 바르게 내는** 공통 단계다(I43, E360, E361, E373). "무위험 자산보다 기대수익이 높은 것만 산다"(E261, E267)는 원칙도, 켈리의 원칙으로 현금 비중의 참고 범위를 내는 일(E375, I46)도 순서가 아니라 크기가 맞아야 한다. 현금을 얼마나 드는지는 목표가 아니며 방법을 고르는 데 쓰지 않았다. [roboframework.models.calibration](../../../src/roboframework/models/calibration.py)에 있다. 실험마다 [켜고 끄며](#145-어디에-두고-어떻게-켜나) 기본은 끈 것이다. 숫자는 모두 가짜 자료로 잰 것이고, 검증 구간의 값을 보고 방법을 고르지 않았다.

`예측(무위험을 넘는 몫) = 시장의 몫 + 종목의 몫`

| | 지금 | 크기를 맞추면 |
| --- | --- | --- |
| 시장의 몫 | 학습 기간의 종목군 평균 − 오늘의 무위험 수익률 | 학습 기간에 종목군 평균이 무위험을 넘은 몫을 **증거만큼만** |
| 종목의 몫 | 구조가 낸 값 그대로 | 배우지 않은 날에서 맞던 크기로 줄이거나 늘린 것 |
| 오차 | 없음 | 예측마다의 표준오차 |

### 14.1 시장의 몫

기본은 시장의 기대수익이 무위험 수익률과 같다고 본다(0). 학습 기간의 날마다 `종목군 평균 수익률 − 그날 알려진 무위험 수익률`을 구하고, 그 평균 `a`에 남길 비율을 곱한다. [fit_market_share](../../../src/roboframework/models/calibration.py#fit_market_share)`(excess_returns, horizon_days) -> `[MarketShare](../../../src/roboframework/models/calibration.py#MarketShare)가 계산한다.

- `남길 비율 = max(0, 1 − 1 ÷ t²)`, `t² = a² × (m − 1) ÷ s²`. `s²`은 날마다의 값의 분산(날 수로 나눈 것), `m`은 겹치지 않는 표본 수(날 수 ÷ 예측 기간)다. [시장 흐름의 기울기](#1071-종목군-평균의-예측)를 당길 때와 같은 생각이고 사람이 고르는 값이 없다.
- 평균이 무위험보다 낮아도 같은 식이다. 우연으로 나올 만한 크기(`t²`이 1 이하)면 0이다. `m`이 1 이하이거나 값에 변동이 없어도 0이다.
- 무위험 수익률은 날마다의 것을 뺀다. 학습 기간과 지금의 금리가 다를 때 그 차이를 시장의 몫으로 세지 않게 하기 위해서다.

20거래일 수익률의 표준편차가 6.2%이고 표본이 24개일 때, 시장의 몫의 오차(평균 제곱 오차의 제곱근, %p)다.

| 진짜 시장의 몫(20거래일) | 0 | ±0.5% | ±1% | ±1.5% | ±2% | ±3% |
| --- | --- | --- | --- | --- | --- | --- |
| 과거 평균 그대로 | 1.26 | 1.26 | 1.26 | 1.26 | 1.26 | 1.26 |
| 증거만큼 | 0.74 | 0.84 | 1.06 | 1.27 | 1.43 | 1.54 |
| 늘 0 | 0 | 0.5 | 1 | 1.5 | 2 | 3 |

**진짜 몫이 ±1.5%를 넘으면 과거 평균보다 더 틀린다.** 20거래일에 1.5%는 한 해 약 20%다. 시장이 오래 그만큼 오르거나 내릴 때의 손해를 받아들이고 보통 때의 오차를 줄이는 선택이다.

`t² ÷ (1 + t²)`를 곱하는 방법과도 견줬다. 오차는 진짜 몫이 0이면 0.87(고른 것은 0.74), ±1%면 1.04(1.06), ±2%면 1.29(1.43)로 큰 몫에서는 그쪽이 낫다. 그래도 `1 − 1 ÷ t²`를 고른 까닭은 증거가 없으면(`t²`이 1 이하) 정확히 0이 되어, "기본은 무위험과 같고 증거만큼만 반영한다"는 사용자의 결정(E360)에 맞기 때문이다.

### 14.2 종목의 몫

**배우지 않은 날의 예측으로만 맞춘다.**

1. 학습 구간을 [네 토막](#122-표본이-적은-문제)으로 나눈다. 토막 하나와 그 앞뒤의 `answer_days`만큼을 빼고 구조를 새로 학습해, 뺀 토막을 예측한다. 네 번 하면 모든 날에 배우지 않은 예측이 생긴다.
2. 그 예측과 실제(둘 다 그날 종목군 평균을 뺀 것)를 견줘 배율을 정한다.
3. 실제로 쓸 모델은 학습 구간 전체로 한 번 더 학습하고, 2의 배율을 곱한다.

2의 계산은 [fit_stock_share](../../../src/roboframework/models/calibration.py#fit_stock_share)`(predictions, returns, horizon_days) -> `[StockShare](../../../src/roboframework/models/calibration.py#StockShare), 예측을 고치는 일은 [Calibration](../../../src/roboframework/models/calibration.py#Calibration)`.apply(returns)`가 한다.

**배율은 둘이다.** 평균보다 나쁘게 본 쪽(0 아래)과 좋게 본 쪽(0 위)에 따로 곱한다. 나쁜 종목은 크게 가려지는데 좋은 쪽은 평평할 수 있기 때문이다.

- 먼저 배율 하나 `c`를 최소제곱으로 구한다. 다음에 두 쪽의 배율을 함께 구하고, 둘의 차이도 증거만큼만 받아들인다. 끝으로 `c`의 증거만큼을 둘 다에 곱한다. 증거는 14.1과 같은 `max(0, 1 − 1 ÷ t²)`다.
- **`c`의 `t`값이 0 이하면 두 배율을 모두 0으로 둔다.** 위 식은 `t`의 제곱만 보아 부호를 잃는다. 그대로 두면 예측이 실제와 뚜렷이 반대인데도 한쪽의 배율이 남는다.
- `t`의 분모는 예측 기간 길이의 묶음마다 오차를 더해 구한다. 날과 종목을 하나하나 세면 정답이 겹치고 종목이 함께 움직여 증거가 부풀려진다.
- 배율은 0보다 작아지지 않는다. 1보다 커질 수는 있다. 트리는 조심스럽게 배워 크기가 작게 나올 수 있기 때문이다.
- 배우지 않은 날의 예측에 변동이 없으면 배율은 둘 다 0이다.
- **계산을 의심하는 확인.** 배율을 곱한 예측으로 같은 날의 실제를 다시 설명해 기울기를 잰다. 맞게 계산했으면 1쯤이거나 그보다 크다(증거만큼 줄였으므로). 배율 하나의 `t`값이 2 이상인데 기울기가 0.8보다 작으면 [CalibrationError](../../../src/roboframework/models/calibration.py#CalibrationError)를 내고 학습을 멈춘다([check_slope](../../../src/roboframework/models/calibration.py#check_slope)). 가짜 자료 300번에서 제대로 계산한 기울기는 0.96 이상, 배율을 두 배로 틀리면 0.68 이하였다. `t`값이 2보다 작으면 두 배로 틀려도 0.8을 넘을 수 있어 보지 않는다. 한쪽의 배율이 음수라 0으로 잘렸을 때도 보지 않는다. 계산이 맞아도 기울기가 1에서 벗어나기 때문이다.
- 두 쪽의 배율이 다르면 하루의 합이 0이 아니게 되므로 그날 평균을 다시 뺀다. 종목의 몫이 시장의 몫을 바꾸지 않게 하기 위해서다.

**순서.** 배율이 0 이상이라 종목의 순서는 뒤집히지 않는다. 배율이 0이면 여러 종목이 같은 값이 되는데, 이때는 **원래 예측의 순서**를 따른다. 정책은 값이 같으면 종목 코드 순으로 사므로, 값에서 `(1 − 원래 순위) × 10⁻⁹`을 빼 둔다(순위는 0~1, 가장 높은 종목이 1). 더하지 않고 빼는 이유는, 0인 값이 0보다 커져 사게 되는 일을 막기 위해서다. 그래서 같은 학습 모델이면 크기를 맞춰도 지금의 정책이 **사는 순서는 그대로이고, 0보다 큰 종목의 수만 달라진다.**

**학습한 날의 예측으로 맞추면 안 되는 까닭.** 부스팅에서 학습 구간의 예측 평균(0.83%)이 실제(2.34%)보다 작았던 것은 크기가 작다는 근거가 되지 않는다. 가짜 자료에서도 똑같은 모양이 나온다. 고른 20종목의 평균이다.

| 트리, 가짜 자료 | 학습한 날: 예측 → 실제 | 배우지 않은 날: 예측 → 실제 | 진짜 |
| --- | --- | --- | --- |
| 좋은 쪽이 평평함 | 0.93 → **1.94**% | 0.89 → 0.89% | 0.97% |
| 예측할 것이 없음 | 0.25 → **1.67**% | 0.32 → 0.02% | 0% |

학습한 날에는 그날 우연히 오른 종목을 골라 실제가 크게 나온다. 여기에 맞추면 배율이 평균 2배, 예측할 것이 없을 때는 14배가 되어 크기를 거꾸로 부풀린다. 배우지 않은 날로 재면 첫째는 거의 맞고 둘째는 0에 가깝다.

**부스팅의 네 토막을 다시 쓰지 않는다.** 트리 모델마다 빼 둔 토막의 예측이 이미 있지만, 그 토막으로 멈출 때를 골랐으므로 좋게 나온다. 예측할 것이 없을 때 배율의 평균이 새로 학습하면 0.12, 다시 쓰면 0.58이었다(맞는 값은 0). 예측할 것이 있을 때는 거의 같았다. 새로 학습하는 시간이 한 구간에 2~3초(어림)라 아낄 이유도 없다.

**한계: 관계가 천천히 바뀌면 배율이 크게 나온다.** 빼 둔 토막은 학습한 날과 가까운 시기라, 그때만 맞던 관계도 맞은 것으로 잰다. 실제로 쓰는 때는 학습이 끝나고 정답까지의 날 A 뒤부터 검증 길이(126일)만큼이라, 뒤로 갈수록 학습한 때에서 멀다. 아래 표는 학습과 검증 사이를 210일 띄우던 때의 조건으로 잰 것이다. 지금 조건으로 다시 재지는 않았다. 평균으로는 예측할 것이 없고 관계가 한동안 이어지다 바뀌는 가짜 자료에서 잰 배율이다(평가자의 값과 설계자가 따로 잰 값).

| 관계가 이어지는 기간 | 선형: 정한 배율 / 뒤에서 필요한 배율 | 트리: 정한 배율 / 뒤에서 필요한 배율 |
| --- | --- | --- |
| 20일 | 0.10 / 0.07 | 0.14 / 0보다 작음 |
| 60일 | 0.19 / 0.06 | 0.28 / 0보다 작음 |
| 125일 | 0.34 / 0.11 | 0.45 / 0보다 작음 |
| 250일 | 0.51~0.52 / 0.26~0.27 | 0.63~0.66 / 0.13~0.23 |

빼 둔 토막을 학습한 날에서 검증 구간만큼 멀리 두면 배우는 날이 모자라 고칠 수 없다. 그래서 **켠 뒤에도 구간마다 정한 배율과, 그 배율이 검증 구간에서 맞았는지를 함께 보인다.** 뒤의 것은 [measure_slope](../../../src/roboframework/models/calibration.py#measure_slope)`(predictions, returns)`다. 켠 실험의 검증 구간 예측으로 실제를 설명하는 최소제곱 기울기(둘 다 그날 평균을 뺀 것)이고, 1이면 맞고 0.5면 정한 배율의 절반만 필요했다는 뜻이다. 모델을 고치는 데 쓰지 않고 보기만 한다. 거듭 1보다 작으면 이 한계가 실제로 생긴 것이다.

### 14.3 예측의 표준오차

예측이 얼마나 틀릴 수 있는지를 함께 낸다. 종목마다 `√(시장의 몫의 오차² + 종목의 몫의 오차²)`다.

- **시장의 몫의 오차**: `√(s² ÷ (m − 1))`. 당기기 **전의** 값을 쓴다. 남길 비율이 0이면 당긴 뒤의 오차는 0으로 계산되는데, 시장의 몫을 정확히 안다는 뜻이 아니기 때문이다. 모든 종목에 똑같이 걸리는 오차다.
- **종목의 몫의 오차**: 배우지 않은 날의 남은 오차(실제 − 맞춘 예측)를 예측 순위의 열 묶음으로 나누고, 묶음마다 예측 기간 길이의 평균이 흩어진 정도를 묶음 수의 제곱근으로 나눈다. 예측할 종목에는 그 순위의 값을 쓴다. 하루의 종목이 10개보다 적으면 묶음도 그만큼만 둔다.

낸 표준오차와 진짜 오차(상위 20종목, %p)다.

| | 시장의 몫: 낸 것 / 진짜 | 종목의 몫: 낸 것 / 진짜 | 합: 낸 것 / 진짜 |
| --- | --- | --- | --- |
| 진짜 시장의 몫 0 | 1.30 / 0.79~0.86 | 0.37~0.44 / 0.16~0.75 | 1.35~1.37 / 0.81~1.06 |
| ±1.5%(선형만) | 1.30 / 1.30 | 0.37~0.44 / 0.24~0.55 | 1.35~1.37 / 1.35~1.38 |
| +3%(선형만) | 1.30 / 1.62 | 0.37~0.44 / 0.24~0.55 | 1.35~1.37 / 1.60~1.74 |

- **오차의 대부분은 시장의 몫이다.** 종목을 여럿 사도 줄지 않는다.
- 종목의 몫만 보면 예측할 것이 있을 때 25~50% 작게 낸다. 종목마다의 순위가 잘못된 오차를 담지 못해서다. 네 번 학습한 모델이 서로 어긋나는 정도를 더하면 맞지만, 모델 넷을 더 저장해야 하고 합은 거의 달라지지 않아 넣지 않는다. 종목끼리의 비중을 세밀하게 가를 때 다시 본다.
- 시장이 크게 한쪽으로 가는 때(±2% 이상)에는 합도 작게 낸다.

**어디에 담나.** 모델 폴더의 `calibration.json`과 `ExperimentModel.calibration`에만 둔다. 종목마다의 값은 `Calibration.standard_errors(returns)`가 준다. 시장의 몫의 오차(모든 종목에 함께 걸리는 것)와 순위 열 묶음의 오차를 나눠 담는다. `Prediction`과 `Forecast`에는 더하지 않는다. 정책이 이 값을 쓰게 될 때, 확정한 입출력 값을 넓힐지 사용자에게 묻는다. 확신도 0.5도 그대로다.

**켈리의 참고 범위(E375, I46).** 켈리는 비중을 정하는 정책이 아니라 현금 비중의 위아래를 가늠하는 참고로만 쓴다. 범위를 내는 일은 여기서 정하지 않고, 필요한 것만 적는다. 바탕은 [켈리 원칙 메모](../../../reference/research/켈리원칙.md)다.

| 필요한 것 | 어디서 오나 |
| --- | --- |
| 고른 종목들의 기대수익(무위험을 넘는 몫) | 이 단계의 예측. **이미 증거만큼 당긴 값**이라 메모 3절의 배수 `μ² ÷ (μ² + e²)`를 또 곱하면 두 번 줄인다. |
| 그 오차 | 시장의 몫의 오차와 종목의 몫의 오차. 앞의 것은 여러 종목을 사도, 같은 모델로 거듭 골라도 줄지 않는다. |
| 수익률의 분산과 종목 사이의 공분산 | 이 단계가 내지 않는다. 시세에서 따로 구한다. 시장 전체의 분산(`s²`)은 `calibration.json`에 있다. |

### 14.4 잰 것

484일로 학습하고 210일 뒤의 126일에 20일마다 예측이 높은 20종목을 골랐다(학습과 검증 사이를 210일 띄우던 때의 조건이다. 지금은 정답까지의 날만 띄운다)(선형 800번, 트리 40번). 관계와 시장은 때에 따라 변한다. 값은 고른 종목의 `예측 − 진짜 기대수익`이고, 화살표 앞은 지금, 뒤는 둘 다 맞춘 것이다. 현금은 예측이 0 이하인 종목의 몫이다. 좋고 나쁨이 아니라 크기가 바뀌면 따라 바뀌는 값으로만 적는다.

| 종목의 관계 | 진짜 시장의 몫 | 선형: 치우침(%p) | 선형: 오차의 크기(%p) | 선형: 현금 | 트리: 오차의 크기 | 트리: 현금 |
| --- | --- | --- | --- | --- | --- | --- |
| 좋은 쪽이 평평함 | 0 | 0.79 → −0.06 | 1.57 → 0.88 | 9 → 10% | 1.31 → 0.87 | 35 → 23% |
| 좋은 쪽이 평평함 | −1.5% | 0.79 → 0.52 | 1.57 → 1.34 | 42 → 41% | 1.31 → 1.34 | 81 → 56% |
| 좋은 쪽이 평평함 | +1.5% | 0.79 → −0.64 | 1.57 → 1.37 | 1 → 1% | 1.31 → 1.46 | 4 → 8% |
| 곧은 직선 | 0 | 0.25 → −0.16 | 1.38 → 0.92 | 4 → 3% | 1.53 → 0.99 | 18 → 3% |
| 곧은 직선 | −1.5% | 0.25 → 0.41 | 1.38 → 1.33 | 28 → 22% | 1.53 → 1.41 | 61 → 34% |
| 곧은 직선 | +1.5% | 0.25 → −0.74 | 1.38 → 1.44 | 0 → 0% | 1.53 → 1.53 | 0 → 0% |
| 예측할 것이 없음 | 0 | 0.76 → 0.10 | 1.51 → 0.78 | 28 → 61% | 1.14 → 0.68 | 60 → 85% |
| 예측할 것이 없음 | −1.5% | 0.76 → 0.67 | 1.51 → 1.34 | 71 → 85% | 1.14 → 1.20 | 90 → 92% |
| 예측할 것이 없음 | +1.5% | 0.76 → −0.49 | 1.51 → 1.24 | 4 → 30% | 1.14 → 1.31 | 12 → 48% |

- 시장의 몫이 0에 가까우면 오차가 3분의 1에서 절반쯤 준다. ±1.5%면 비슷하거나 조금 나빠지는 경우도 있다.
- **치우침의 방향이 바뀐다.** 시장이 실제로 나쁠 때는 여전히 높게, 좋을 때는 낮게 본다. 시장의 몫을 0 쪽으로 당기기 때문이다.
- 남는 오차는 대부분 시장의 몫이다. 표본 24개로는 더 줄일 방법이 없으므로, 이 단계가 원칙을 완전히 지켜 주지는 못한다. 그래서 14.3의 표준오차를 함께 낸다.

**견준 방법.** 종목의 몫의 오차(200종목 전체, 선형 800번, %p)로 골랐다.

| 방법 | 좋은 쪽이 평평함 | 곧은 직선 | 예측할 것이 없음 |
| --- | --- | --- | --- |
| 맞추지 않음 | 0.70 | **0.49** | 0.49 |
| 배율 하나, 증거만큼 | 0.75 | 0.53 | **0.15** |
| 배율 둘, 증거를 보지 않음 | **0.64** | 0.53 | 0.21 |
| **배율 둘, 증거만큼(고름)** | 0.68 | 0.54 | **0.15** |
| 열 묶음의 평균을 순서대로 맞추기(단조 회귀) | 0.67 | 0.57 | 0.28 |

어느 하나가 모든 경우에 낫지는 않다. 증거만큼 당기는 것은 실력이 있을 때 조금 손해를 보고, 없는 실력을 크게 말하는 일을 가장 많이 줄인다. 두 배율은 좋은 쪽이 평평할 때 고른 종목의 치우침을 0.39에서 0.11%p로 줄인다.

### 14.5 어디에 두고 어떻게 켜나

**실험 파일**에 선택 항목 하나를 둔다. 모델의 예측이 달라지므로 다른 실험이어야 한다.

```json
"calibration": {"name": "evidence"}
```

코드에서는 `Experiment.calibration`이 `"evidence"`(켬)이거나 `None`(끔)이다.

| 물음 | 정한 것 |
| --- | --- |
| 이미 적힌 시도 | 바뀌지 않는다. 이 항목이 **없으면 끈 것**이고, 앞으로도 그 뜻을 바꾸지 않는다. 끈 실험은 항목을 적지 않은 모양으로만 쓰므로 지금까지의 실험 ID가 그대로다. `format_version`도 1이다. |
| 실험 ID | 켜면 항목과 계산의 판(`revision`)이 ID에 든다. 켠 것과 끈 것은 다른 실험이고 홀드아웃도 따로 센다. |
| 연구 설정에 두지 않는 이유 | 설정의 `id`가 달라지면 결과를 서로 견줄 수 없어, 넣은 것과 넣지 않은 것을 나란히 볼 수 없다. |
| 켠 뒤 | 연구 설정에 `requires_calibration`을 더해, 참이면 실행기가 끈 실험을 거부한다. 에이전트가 켜고 끄며 시도를 두 배로 늘리는 길을 막는다. 이때 설정의 `id`가 바뀌어 순위가 새로 시작하고, 시도 횟수는 이어서 센다. |

**쓸 수 없는 실험**은 만들 때 거부한다: 매매할 수 없는 예측 대상, 그리고 시장 전체의 통계량을 **시장의 몫에** 쓰는 구조의 실험(I62).

- **왜 막았나.** 크기를 맞추면 시장의 몫은 학습 기간의 종목군 평균을 증거만큼 남긴 값 하나로 정하고([14.1](#141-시장의-몫)), 구조는 날마다 평균을 뺀 정답으로 종목의 몫만 배운다. 구조가 낸 값의 그날 평균도 [종목의 몫](#142-종목의-몫)을 맞출 때 빼 버린다. 그런데 `rank_linear_with_average`의 `uses_market_trend`는 시장 전체의 통계량(시장 흐름)을 **종목군 평균의 예측**, 곧 시장의 몫에만 쓴다. 함께 켜면 시장의 몫을 두 곳에서 정하게 되고, 실제로는 시장 흐름이 모두 버려져 켠 것이 아무 일도 하지 않는다. 그래서 막았고, 그때는 시장 지표를 받는 구조가 이것뿐이어서 "시장 전체의 통계량이 있으면 거부"로 적었다.
- **되는 구조.** [부스팅 트리](#123-부스팅-트리)는 시장 지표를 그날 모든 종목의 줄에 붙여 **종목 사이의 차이**에만 쓴다. 정답에서 그날 종목군 평균을 빼고 배우므로(E682) 시장의 수준을 맞히지 않는다. 시장의 몫을 정하는 곳이 보정 하나뿐이라 부딪치지 않는다. 그래서 크기 맞추기와 함께 쓸 수 있다.
- **규칙.** 구조의 [Architecture](../../../src/roboframework/models/architecture.py#Architecture)에 `market_features_for_stocks`(기본 거짓)를 둔다. 참이면 그 구조가 시장 전체의 통계량을 종목 사이의 차이에만 쓴다는 뜻이다. 크기를 맞추는 실험에 시장 전체의 통계량이 있으면 이 값이 참인 구조만 받고, 아니면 지금처럼 `ValueError`(실험 파일에서는 `ExperimentError`)다.

| 구조 | `market_features_for_stocks` | 크기 맞추기 + 시장 지표 |
| --- | --- | --- |
| `boosted_trees` | 참 | 된다 |
| `rank_linear_with_average`(`uses_market_trend` 참) | 거짓 | 거부(시장의 몫에만 쓴다) |
| `rank_linear`, `small_cnn` | 거짓 | 시장 지표를 받지 않으므로 해당 없음 |

- 시장 지표가 없는 실험과 지금 되는 보정 실험은 실험 ID도 결과도 바뀌지 않는다. 바뀐 것은 거부하던 조합을 받는 것뿐이다.

**견주는 방법.** 지금의 기본 설정으로 선형과 트리를 켜고 끈 네 실험을 같은 연구 설정에서 돌린다. 끈 둘이 이미 있으면 시도는 둘만 는다. 돌리기 전에 볼 것을 정해 둔다.

**켜는 기준(리드가 정함)**

1. 검증 구간의 날마다, 예측과 실제에서 그날 종목군 평균을 뺀 뒤 제곱 오차의 평균을 구한다. 시장의 움직임은 여기서 빠진다.
2. 켠 것의 오차에서 끈 것의 오차를 날마다 짝지어 뺀다.
3. 예측 기간 길이의 묶음으로 나눠 t값을 낸다. **1 이하이면 통과다.** 양수는 켠 쪽이 더 틀렸다는 뜻이다. [compare_errors](../../../src/roboframework/models/calibration.py#compare_errors)`(calibrated, plain, returns, horizon_days=…)`가 계산한다.
4. 선형과 트리를 따로 보고 이렇게 정한다. "모든 모델에 공통"(E361)이라 한쪽만 켜지 않는다.

| 선형 | 트리 | 정하는 것 |
| --- | --- | --- |
| 통과 | 통과 | 모든 모델에 켠다. |
| 한쪽만 통과 | | 켜지 않고 사용자에게 묻는다. |
| 떨어짐 | 떨어짐 | 켜지 않는다. |

고른 종목의 `예측 − 실제`(`selection.gap`)는 기준으로 쓰지 않고 보이기만 한다. 시장의 움직임이 그대로 들어가, 크기가 두 배로 틀린 구현도 32~97% 통과했다(평가자). 종목군 평균의 오차의 비(`universe.ratio`), 현금 비중, 수익률도 보이기만 한다.

이 기준이 무엇을 거르는지 가짜 자료(검증 구간 셋, 선형 200번, 트리 80번)로 쟀다. 칸은 통과한 비율이다.

| 종목의 관계 | 선형: 제대로 | 선형: 맞추지 않은 예측의 두 배 | 선형: 맞춘 배율의 두 배 | 트리: 제대로 | 트리: 맞추지 않은 예측의 두 배 | 트리: 맞춘 배율의 두 배 |
| --- | --- | --- | --- | --- | --- | --- |
| 좋은 쪽이 평평함 | 80% | 11% | 34% | 48% | 41% | 28% |
| 곧은 직선 | 70% | 8% | 13% | 60% | 32% | 19% |
| 예측할 것이 없음 | 96% | 6% | 94% | 86% | 40% | 80% |

- **선형에서는 예측을 통째로 두 배로 내는 잘못을 대부분 거른다(6~11%만 통과).**
- 맞춘 배율만 두 배로 틀린 것은 잘 거르지 못한다. 예측할 것이 없으면 배율이 0이라 두 배도 0이고, 배율이 0.6이면 두 배인 1.2가 끈 것과 비슷하기 때문이다.
- **트리에서는 약하다.** 제대로 만든 것이 48%만 통과하는 경우가 있고, 두 배로 틀린 것도 32~41% 통과한다. 트리는 예측을 조심스럽게 내서 두 배가 크게 틀린 값이 아닐 때가 많다.
- 그래서 계산이 맞는지는 이 기준이 아니라 손으로 계산한 값의 단위 테스트([14.7](#147-만드는-순서와-테스트))로 확인한다. 이 기준은 켜서 뚜렷이 나빠지는 경우를 막는 마지막 확인이다.

켜고 끈 두 실험의 순위 상관은 거의 같아야 한다. 구조가 배우는 정답에서 종목군 평균만 먼저 빼기 때문이다. 크게 다르면 구현이 틀린 것이다.

### 14.6 계산의 순서와 저장

학습(`train_experiment`)

1. 통계량은 지금처럼 한 번 계산한다. 정답이 있는 날이 `answer_days`의 여덟 배(종가에서 재는 20일이면 160일, `training_days`로 180일)보다 적으면 `ValueError`다. `training_days`가 모자란 것은 실험을 만들 때 거부한다. 토막을 뺀 나머지를 트리가 다시 네 토막으로 나누기 때문이다.
2. 앞으로의 수익률에서 그날 종목군 평균을 뺀 값을 예측 대상의 `label`에 넣는다. 그래서 구조는 종목의 몫만 배운다. 종목군 평균까지 배우는 지금의 구조들도 평균이 0이 되어 **구조의 코드는 바꾸지 않는다.**
3. 14.2의 네 번과 마지막 한 번을 학습한다. 씨앗과 [장치](#128-장치-선택)는 같다. 시간은 구조의 학습만 다섯 배이고, 통계량 계산은 그대로다.
4. 학습한 날의 금리로 14.1을 계산한다. 그래서 켠 실험은 `train_experiment`에 `rates`(학습한 날의 금리)를 주어야 하고, 없으면 `ValueError`다.

예측(`ExperimentModel`): 구조의 값 → `to_returns` → 그날 평균 빼기 → 배율 → 그날 평균 빼기 → 시장의 몫 더하기 → 같은 값의 순서. 무위험 수익률은 14.1에서 이미 뺐으므로 다시 빼지 않는다. 결과의 이름과 뜻(`forward_risk_premium_<H>d`)은 같다.

저장: 모델 폴더에 `calibration.json` 하나를 더한다. 시장의 몫(원래 값, 남긴 비율, 오차, `s²`), 두 배율과 `t`값들, 순위 열 묶음의 오차, 표본 수가 든다. [체크섬](#116-저장-형식)에 들고, 실험이 켜졌는데 없거나 꺼졌는데 있으면 `ModelFileError`다. 끈 모델의 폴더는 지금과 같다.

### 14.7 만드는 순서와 테스트

models의 몫은 만들었다. 다음은 다른 패키지가 쓰는 모양이다. 모두 `roboframework.models`에서 가져온다.

**backtest**

```python
# 켠 실험만. 학습에 넣은 거래일(앞의 창까지)의 금리를 넘긴다. 끈 실험에는 넘겨도 쓰지 않는다.
train_experiment(..., rates=past.risk_free_rates(length))

# FoldResult에 더할 것. 끈 실험이면 둘 다 None이다.
calibration: Calibration | None = model.calibration
calibration_slope: float | None = measure_slope(predictions, returns)  # 검증 구간의 표와 실제

# 켜는 기준. 같은 연구 설정의 켠 실험과 끈 실험의, 검증 구간 전체의 예측 표와 실제
t = compare_errors(calibrated, plain, returns, horizon_days=experiment.horizon_days)
```

- `predictions`, `calibrated`, `plain`, `returns`는 모두 `날짜 → 종목 → 값`이고 채점에 쓰는 것과 같다. 종목군이 빈 날은 빠지고, 날이나 종목이 다르면 `ValueError`다.
- 시도 기록에는 예측 표가 남지 않으므로([실험 실행기 설계](Experiments.md#4-결과의-요약)), 켜는 기준은 두 실험을 한 번에 돌리며 재는 함수나 명령이 필요하다.
- `ResearchSettings.requires_calibration`은 켜기로 정한 뒤에 더한다.

**experiments**: 요약의 `folds`마다 `calibration`을 적는다. 끈 실험이면 `null`이다.

| 키 | 값 |
| --- | --- |
| `market` | `average`(원래 값), `kept_share`(남긴 비율), `error` |
| `stock` | `low_scale`, `high_scale`, `scale_t`, `bend_t` |
| `slope` | 위의 `calibration_slope`. 1이면 크기가 맞았다. |

`Calibration.to_document()`가 `market`과 `stock`을 이 이름으로 준다(오차와 표본 수도 들어 있다).

| 테스트 | 확인하는 것 |
| --- | --- |
| [models/test_calibration](../../../tests/unit/roboframework/models/test_calibration.py) | 손으로 계산한 시장의 몫·배율·오차와 켜는 기준, 증거가 없으면 0, 두 배로 틀린 배율을 의심함, 순서와 0인 값, 끈 실험의 ID가 그대로, 거부할 실험, 배우지 않은 날만 쓰는지, 학습 기간 뒤의 시세와 금리를 바꿔도 같은 모델, 저장과 깨진 파일 |

## 15. 짧은 예측 기간

1거래일과 5거래일 뒤를 예측하는 실험(E439)을 위해 정한 것이다. 예측 대상은 [다음 날 시가에서 재는 것](Features.md#51-다음-날-시가에서-재는-예측-대상)이고, 실험 파일의 예는 [통계량 설계 8.8절](Features.md#88-1일과-5일-예측의-실험-예)에 있다.

### 15.1 들고 있는 날과 정답까지의 날

종가에서 재는 예측 대상은 둘이 같아 하나로 썼다. 다음 날 시가에 사서 H일 들고 있다가 팔면 정답은 H+1일 뒤에야 나온다.

| 이름 | 종가에서 재는 것 | 다음 날 시가에서 재는 것 | 쓰는 곳 |
| --- | --- | --- | --- |
| `horizon_days` | H | H | 다시 고르는 주기, 무위험 수익률, 보유 주기, 예측의 이름, 서로 겹치지 않는 정답의 수([시장의 몫](#141-시장의-몫)의 `m`, [시장 흐름의 기울기](#1071-종목군-평균의-예측)), 오차를 묶는 길이([종목의 몫](#142-종목의-몫)) |
| `answer_days` | H | H+1 | 정답이 학습 구간 안에 드는 마지막 날, [토막](#122-표본이-적은-문제) 앞뒤의 간격, 학습과 검증의 간격, 학습에 필요한 가장 적은 날 수 |

- 겹치지 않는 정답의 수에 H를 쓰는 이유: t일의 정답은 t+1일 시가부터 t+1+H일 시가까지라, H일 떨어진 두 정답은 겹치지 않는다.
- 앞으로 값을 하나만 쓰는 코드를 더할 때, 답을 **아는 때**가 걸리면 `answer_days`, 돈을 **들고 있는 길이**가 걸리면 `horizon_days`다.
- `training_days`와 `validation_days`는 `answer_days`보다 길어야 한다. 크기를 맞추는 실험은 `training_days`가 `answer_days`의 아홉 배 이상이어야 한다.
- 종가에서 재는 실험은 둘이 같아 실험 ID도 예측값도 바뀌지 않는다. 바뀌기 전의 코드로 구한 값을 테스트에 적어 두었다.

### 15.2 기간이 짧을 때 달라지는 것

20일을 가정한 곳을 찾아 본 결과다.

| 곳 | 1일과 5일에서 |
| --- | --- |
| 무위험 수익률 | 달력 날짜를 정수로 내려 1일이 29% 작게 나왔다. [내리지 않게 고쳤다](Features.md#85-필요한-변경). 종가에서 재는 예측 대상도 H가 5의 배수가 아니면 이만큼 바뀐다(연 3.5%, 1일이면 예측이 0.004%p 낮아진다). 5일과 20일은 같다. |
| 선형 | 순위 점수의 최소제곱이라 기간과 상관없다. |
| 부스팅 | 잎마다의 줄 수와 `l2`는 정답의 크기와 상관없다. 토막의 간격만 `answer_days`로 고쳤다. |
| 작은 CNN | 정답을 표준편차로 나눠 배우므로 크기가 작아도 같다. 토막의 간격만 고쳤다. |
| 예측의 크기 맞추기 | 겹치지 않는 표본이 는다. 484일이면 20일은 24개, 5일은 97개, 1일은 484개다. 종목의 몫은 증거를 더 많이 얻는다. 시장의 몫은 그렇지 않다. 평균 수익률의 증거는 자르는 길이가 아니라 전체 기간의 길이에 달려 있어 `t`값이 거의 같다. |
| 정책 | `TopEqualWeightPolicy(horizon_days=H)`가 이미 기간을 받는다. 이름과 보유 주기가 기간을 따른다. |
| 옛 선형 모델 셋([10](#10-기본-제공-모델)) | 20일로 고정돼 있다. 실험 틀로 바뀐 옛 길이라 고치지 않는다. |

### 15.3 비용보다 작은 매매를 막는 방법

**사용자가 정할 것이다. 아직 만들지 않았다.** 지금 정책은 예측이 무위험 수익률보다 높기만 하면 산다(E261, E267). 비용은 백테스트의 결과에서 빠질 뿐, 고를 때는 보지 않는다.

**왜 문제인가.** 한 번 사고팔 때 매도 세금 0.20%([공개 알파 목록](../../../reference/research/공개알파목록.md)의 2차 자료)와 수수료를 낸다. 수수료를 한쪽 0.015%로 치면 왕복 0.23%다. 호가 차이로 잃는 돈은 넣지 않았다. 다시 고를 때마다 모두 바꾸는 가장 나쁜 경우, 한 해(252거래일)의 비용은 이렇다.

| 들고 있는 날 | 한 해에 바꾸는 횟수 | 한 해 비용 |
| --- | --- | --- |
| 20일 | 12.6 | 약 2.9% |
| 5일 | 50.4 | 약 11.6% |
| 1일 | 252 | 약 58% |

실제로는 겹치는 종목이 있어 이보다 작다. 그래도 1일 예측은 종목마다 하루 0.23%를 넘게 벌 것으로 보여야 새로 살 까닭이 있다.

**선택지**

| | 가. 새로 살 때만 비용을 넘게 | 나. 목표 비중으로 조금씩 | 다. 가와 나를 함께 | 라. 지금대로 |
| --- | --- | --- | --- | --- |
| 하는 일 | 새로 사는 종목은 예상 수익(무위험을 넘는 몫)이 왕복 비용보다 커야 산다. 이미 든 종목은 예상 수익이 0보다 크면 그대로 든다. 갈아탈 때는 새 종목이 든 종목보다 왕복 비용만큼 더 나아야 한다. | 날마다 목표 비중을 정하고 지금 비중과의 차이 가운데 일부만 사고판다. 차이가 작으면 쉰다. | 목표 비중을 정할 때 가의 규칙을 쓰고, 그 목표로 나처럼 옮긴다. | 무위험보다 높으면 산다. 비용은 결과로만 본다. |
| 좋은 점 | 비용도 못 버는 매매를 바로 막는다. 규칙이 하나라 왜 샀고 왜 안 샀는지 설명할 수 있다. | 매매가 여러 날로 나뉘어 한 번에 바뀌는 양이 준다. 예측이 하루 흔들려도 덜 따라간다. 부분 매수·매도가 기본이라는 방향(E440)과 맞다. | 벌지 못할 매매를 막고 남은 매매도 나눈다. | 만들 것이 없다. |
| 나쁜 점 | 예상 수익의 **크기**가 맞아야 한다. 부풀려진 예측이면 막지 못하고, 너무 줄인 예측이면 아무것도 사지 않는다. | 비용을 못 버는 매매도 조금씩은 한다. 하루짜리 예측은 옮기는 동안 사라진다. 옮기는 속도라는 정할 값이 는다. | 정할 값과 시험할 것이 가장 많다. | 1일 예측은 비용에 묻힐 가능성이 크다. |
| 바꿀 것 | 정책이 지금 보유 비중과 비용을 받아야 한다. | 정책 뒤에 비중을 옮기는 단계, 몫으로 나눈 매매의 대체 | 둘 다 | 없음 |

**추천: 다를 목표로 하고 가부터 만든다.** 가는 "무위험 자산보다 나은 것만 산다"는 원칙을 비용까지 넣어 지키는 것이고, 나만으로는 그 원칙이 지켜지지 않는다. 가를 먼저 두면 다음에 나를 더했을 때 무엇이 좋아졌는지 따로 잴 수 있다. 매매 비용이 있을 때 목표로 단번에 가지 않고 일부만 옮기며, 빨리 사라지는 예측에는 덜 기대는 것이 낫다는 결과는 [Gârleanu·Pedersen](https://www.nber.org/papers/w15205)에 있다. 원자재 선물로 잰 것이라 우리 시장에서도 그런지는 시험해야 한다.

**정하면 이렇게 잇는다.**

1. 든 종목의 기준이 새로 사는 종목보다 낮은 것이 핵심이다. 비용을 모두에게서 똑같이 빼면, 어제 산 종목이 오늘 기준에 조금 못 미친다고 팔았다가 다시 사며 비용을 더 낸다.
2. 정책은 지금 보유를 보지 않는다([10.6](#106-topequalweightpolicy)). 가와 나 모두 [TradingPolicy](#54-tradingpolicy)의 입력에 지금의 비중을 더해야 하고, 확정한 입출력 값이 바뀌므로 정책의 판을 올린다. 포트폴리오 층을 만들 때 함께 한다.
3. 목표 비중은 예상 수익이 크고 덜 흔들리는 종목에 더 준다. 거기서 새 비중 = 지금 비중 + 속도 × (목표 − 지금)이고, 차이가 [건너뛰기 기준](Backtest.md#52-run_backtest)보다 작으면 쉰다. 속도가 1이면 가만 쓴 것과 같다.
4. 날마다 조금씩 옮기면 [몫으로 나눈 매매](Backtest.md#56-몫으로-나눈-매매)가 하던 일을 대신한다. 둘을 겹쳐 쓰지 않는다.
5. 비용은 연구 설정의 수수료율과 세율을 그대로 쓴다. 정책이 따로 적으면 채점하는 비용과 어긋난다.
6. [크기를 맞춘](#14-예측의-크기-맞추기) 실험에만 쓴다. 맞추지 않은 예측은 크기를 믿을 수 없어 비용과 견줄 수 없다.
7. 같은 예측으로 지금 정책과 새 정책을 나란히 돌려, 비용을 뺀 수익과 한 해 비용으로 견준다. 기준의 배수나 속도를 검증 구간의 결과를 보고 고르면 그것도 시도로 센다.

## 16. 지수 예측의 검사

공개된 시계열 예측 모델이 KOSPI200의 등락을 쉬운 예측보다 잘 맞히는지 재는 도구다(M10-T2, S60, E1020~E1022). 넘는 모델만 강화학습 운용의 기준값(B3의 μ̂)과 정책 입력에 쓴다. 조사는 [지수 예측 모델 검토](../../../reference/research/지수예측모델검토.md)에 있다. 코드는 [roboframework.models.index_forecast](../../../src/roboframework/models/index_forecast.py)(표준 라이브러리, 종가 파일을 읽을 때만 pyarrow)와 [roboframework.models.index_foundation](../../../src/roboframework/models/index_foundation.py)(공개 모델, 선택 의존성)에 있다.

### 16.1 인터페이스

- [IndexForecaster](../../../src/roboframework/models/index_forecast.py#IndexForecaster): `name`과 `forecast_many(histories, horizons) -> list[dict[int, IndexForecast]]`. `histories`는 날마다 **그날까지의** 종가(양수 `float`, 오래된 것부터)다. 부르는 쪽이 그날 뒤의 종가를 잘라 넘기므로 모델은 미래를 볼 수 없다. 구현은 `_forecast_many`를 채운다. 공개 메서드가 입력(비지 않음, 유한한 양수)과 결과(기간마다 하나, 유한한 평균, 0보다 큰 표준편차)를 검사하고, 어기면 `ModelError`다. 공개 모델은 여러 날을 한 번에 계산하려고 묶음으로 받는다.
- [IndexForecast](../../../src/roboframework/models/index_forecast.py#IndexForecast)`(mean, std)`: 앞으로 `h`거래일의 **누적 로그 수익률** `ln(종가_{t+h} ÷ 종가_t)`의 평균과 표준편차. 기간은 1, 5, 20거래일(`HORIZONS`)이다.
- 견줄 대상 셋도 같은 인터페이스다. 평균은 아래와 같고, 표준편차는 셋 모두 최근 252거래일(모자라면 있는 만큼)의 하루 로그 수익률의 표준편차 × √h다. 하루 수익률이 둘보다 적으면 표준편차는 0.01 × √h로 둔다.

| 이름 | 클래스 | 평균 |
| --- | --- | --- |
| `zero` | [ZeroForecaster](../../../src/roboframework/models/index_forecast.py#ZeroForecaster) | 0 |
| `recent_mean_5` | [RecentMeanForecaster](../../../src/roboframework/models/index_forecast.py#RecentMeanForecaster)`(days=5)` | 최근 5거래일 하루 로그 수익률의 평균 × h. 5일이 안 되면 있는 만큼, 하나도 없으면 0 |
| `history_mean` | [HistoryMeanForecaster](../../../src/roboframework/models/index_forecast.py#HistoryMeanForecaster) | 그날까지 모든 하루 로그 수익률의 평균 × h |

### 16.2 공개 모델

판(리비전 해시)을 고정한다. 받은 폴더에 `config.json`과 `model.safetensors`만 쓰고, 파이썬 파일이 있거나 `config.json`에 `auto_map`(원격 코드를 부르는 표시)이 있거나 pickle 형식의 가중치(`.bin`, `.pt`, `.pkl`)가 있으면 읽지 않고 `ValueError`다. `trust_remote_code`는 쓰지 않는다. 받기는 `huggingface_hub.snapshot_download(repo, revision=고정한 해시, allow_patterns=["config.json", "model.safetensors"])`이다.

| 이름 | 저장소와 판 | 라이선스 | 크기 | 학습 자료의 마지막 날 | 부르는 법 |
| --- | --- | --- | --- | --- | --- |
| `chronos-2` | `amazon/chronos-2` @ `915ec4364a8c2ad819c5cbfaf17fb092943969b0` | Apache-2.0 | 1.2억 개, 약 0.48GB(F32) | 적혀 있지 않음(카드와 [논문](https://arxiv.org/abs/2510.15821)). 학습 자료에 주가는 적혀 있지 않다 | `chronos.Chronos2Pipeline`(`chronos-forecasting>=3.0`) |
| `chronos-3-base` | `amazon/chronos-3-base` @ `b65dbfd2bd25406babf520e5da5a13a5e94beca2` | Apache-2.0 | 4.7억 개, 약 0.95GB(F16) | 2025-01-15(카드의 `TRAINING_DATA.md`) | `chronos.Chronos3Pipeline`(`chronos-forecasting>=3.0`) |
| `kronos-small`, `kronos-small-anchored` | `NeoQuasar/Kronos-small` @ `901c26c1332695a2a8f243eb2f37243a37bea320`, 토크나이저 `NeoQuasar/Kronos-Tokenizer-base` @ `0e0117387f39004a9016484a186a908917e22426` | MIT | 2,470만 개, 약 0.1GB | 2024-06([논문](https://arxiv.org/abs/2508.02739)). 한국 거래소(XKRX)가 학습 자료에 든다 | 공식 저장소 `shiyu-coder/Kronos` @ `67b630e67f6a18c9e9be918d9b4337c960db1e9a`의 `model` 모듈 |

- **Chronos**: 종가의 로그를 대상으로 넣고(최근 2,048거래일까지), 20거래일 앞까지의 분위 0.1, 0.5, 0.9를 받는다. 기간 `h`의 평균은 `h`번째 날의 `predictions` − 오늘의 로그 종가, 표준편차는 `(분위 0.9 − 분위 0.1) ÷ (2 × 1.2816)`이다(정규분포로 본 값). 날짜는 거래일 간격과 상관없이 하루 간격의 가짜 날짜를 붙인다. **서로 다른 날은 한 번에 넣지 않는다**(`batch_size`, 기본 1). 리드가 실제로 재 보니 Chronos-3은 한 번에 넣은 다른 날의 자료를 함께 보아, 64일씩 넣으면 하루 방향 적중이 91.9%, 하루씩 넣으면 47.9%였다(E1048). Chronos-2는 64와 1이 같았다. 묶음(`--batch-size`)은 아래의 엿보기 검사를 실제 모델로 통과할 때만 결과를 낸다.
- **Kronos**: PyPI에 공식 패키지가 없어 공식 저장소를 고정한 판으로 받은 폴더(`--kronos-source`)의 `model` 모듈을 가져온다. 가중치는 위의 고정한 판에서 safetensors로 읽는다.
- **Kronos에 넣는 봉**(E1078): Kronos는 봉으로 배운 모델이라 진짜 봉과 거래일 날짜를 넣는다. 첫 측정은 시가·고가·저가를 종가로 채우고 2000년의 이어진 가짜 날짜를 넣고 거래량 없이 20번만 뽑아, 모델이 본 적 없는 모양이었다. 그 결과는 판정에 쓰지 않는다.
  - 지수의 봉이 아직 없어 KOSPI200을 따르는 ETF 069500의 일봉([DailyBars](../../../src/roboframework/models/index_foundation.py#DailyBars), `--bars`, 열 `day`, `open`, `high`, `low`, `close`, `volume`, 있으면 `amount`)을 넣는다. 맞힐 답은 지금처럼 지수 종가 파일의 등락으로 잰다. 예측의 평균은 경로마다 `ln(ETF 예측 종가_h ÷ 그날 ETF 종가)`의 평균이다.
  - 예측하는 날 `t`(지수 종가의 날)마다 그날까지의 봉 최근 90개만 넣는다(E1090). 90은 공식 저장소의 일봉 추가학습 설정(고정한 판의 `finetune/config.py`, `lookback_window = 90`)을 따른 것이고, 결과를 보고 고르지 않는다. 그날까지의 봉이 90개보다 모자라면 그날은 예측하지 않고 `ValueError`로 멈춘다(`--skip`이나 `--start`로 시작을 늦춘다). 그날의 봉이 없으면 앞의 봉으로 대신하지 않고 `ValueError`로 멈춘다. 봉 파일이 없으면 종가로 채우지 않고 멈춘다.
  - 넣는 날짜는 봉의 진짜 거래일이다. 앞으로의 날짜는 그날 알 수 있는 달력으로 만든다([future_trading_days](../../../src/roboframework/models/index_foundation.py#future_trading_days)): `t` 다음의 평일 가운데 휴장일 목록(`--holidays`, 줄마다 `YYYY-MM-DD`)에 없는 날. 휴장일 목록은 한국거래소가 미리 알린 것만 쓰는 것이 원칙이다. 갑자기 쉰 날처럼 그날 몰랐던 것을 넣으면 미래가 샌다. 실제 봉 파일의 뒤 날짜는 쓰지 않는다.
    - **예외**: 지금 리드가 쓰는 휴장일 목록은 지수 종가가 실제로 없는 평일에서 만든 것이라, 며칠 전에야 정한 임시 공휴일(예: 선거일 외의 임시 공휴일)도 든다. 그런 날은 예측하는 날에 앞날의 날짜 하나가 미리 알 수 없던 쪽으로 정해지는 것이고, 값(봉이나 종가)이 새는 것은 아니다. 한 해 0~2일이고 영향은 앞날의 요일·날짜 특징뿐이라 받아들이고, 결과 JSON의 `inputs`에 쓴 목록을 그대로 남겨 나중에 확인할 수 있게 한다.
  - **배당락과 수정주가**: 수정주가는 뒤의 분배금과 분할을 앞의 가격에 소급한 값이라 그날 몰랐던 일이 들어 있다. 그래서 그날 거래된 원주가([Data.md 6.3](Data.md#63-원주가)) 봉만 받는다. 봉 파일에 `adjusted` 열이 있고 참인 줄이 있으면 거부한다. 원주가 ETF는 분배락 날 값이 떨어지고 지수는 떨어지지 않는다. 모델은 앞으로의 분배락을 모르므로 예측에 그것을 넣지 않는다. 대신 이미 지난 분배락이 넣은 90일 안에 있으면 그날의 하락이 봉에 그대로 들어가(한 번에 약 0.3~1%, 한 해 네 번) 모델이 그것을 흐름의 일부로 읽을 수 있다. 미래가 새는 것이 아니라 입력이 지수와 조금 다른 것이고, 모델에 유리한 쪽은 아니다.
  - 같은 날을 `samples`번(기본 100) 뽑는다. 한 호출에는 한 날만 넣고, 날마다 씨앗을 다시 정해 같은 날이면 같은 표본을 뽑는다. 표준편차는 경로들의 표준편차다. 진행 막대는 끈다(`verbose=False`).
  - **마지막 가격의 오차와 두 방식**(E1090): 토크나이저는 봉을 토큰으로 바꿨다가 되살리므로, 되살린 마지막 날 종가가 진짜와 0.34~0.54%(제곱평균) 다르고, 그 오차가 1일 예측과 상관 0.6~0.8로 섞인다. 재는 방식을 미리 둘로 정하고 이 둘만 잰다(둘 다 Holm 보정에 센다).

| 이름 | 등락 |
| --- | --- |
| `kronos-small` | `ln(예측 종가_h ÷ 진짜 마지막 종가)` |
| `kronos-small-anchored` | `ln(예측 종가_h ÷ 토크나이저가 되살린 마지막 종가)` |

  - **되살리기**([reconstruct_last_close](../../../src/roboframework/models/index_foundation.py#reconstruct_last_close)): 예측에 넣는 것과 같은 90일의 봉으로, predictor와 같은 정규화를 한다(열은 시가·고가·저가·종가·거래량·거래대금, 거래대금이 없으면 predictor처럼 `거래량 × 네 가격의 평균`, 단정밀도, 열마다 `(x − 평균) ÷ (표준편차 + 1e-5)`, `±clip`에서 자름). 그것을 `tokenizer.encode(x, half=True)`에서 `tokenizer.decode(…, half=True)`로 한 번 되살린 뒤 정규화를 되돌려 마지막 날의 종가를 쓴다. 날마다 한 번만 한다.
  - **predictor의 `max_context`는 공식 값 512로 둔다**([KRONOS_MAX_CONTEXT](../../../src/roboframework/models/index_foundation.py#KRONOS_MAX_CONTEXT)). 공식 predictor는 예측 끝에 입력과 생성 토큰 가운데 마지막 `max_context`개만 되살리고, 토크나이저는 앞만 보므로(인과) 되살리는 창의 시작이 바뀌면 마지막 입력 날의 값도 바뀐다. `max_context`가 90이면 넣은 90개와 예측 20개 가운데 마지막 90개만 되살려 앞의 20개가 빠지고, 되살린 종가가 위의 되살리기와 제곱평균 0.156% 달랐다(평가자가 고정한 판으로 확인, 512에서는 같음). 그래서 넣은 길이와 가장 긴 예측 기간의 합(90 + 20)이 `max_context`보다 크면 `ValueError`로 멈춘다. `max_context`를 512로 두어도 한 걸음은 실제 길이(110 이하)만 계산하므로 시간은 늘지 않는다.
  - 두 방식은 같은 날의 같은 경로를 함께 쓴다(날과 넣은 봉으로 기억). 그래서 한 번에 둘을 재도 뽑기는 한 번이고, 두 방식의 차이는 기준 가격뿐이다. 엿보기 검사는 기억을 끈 사본(`without_memory`)으로 하므로, 기억이 앞 호출의 상태가 섞이는 잘못을 가리지 않는다.
  - **걸리는 시간**: Kronos는 한 걸음마다 넣은 길이 전체를 다시 계산하므로, 길이 512에서 90으로 줄이면 한 걸음이 약 5배 가벼워진다. 리드가 잰 길이 512, 100번 뽑기의 하루 약 13초가 길이 90에서 약 2초로 줄었다(리드가 잼). 모든 날이 오래 걸리면 `--every`로 띄운다.
  - **뽑은 수가 모자라 생기는 오차**: `S`개 경로의 평균은 참 평균에서 `표준편차² ÷ S`만큼의 분산으로 흔들리고, 이것이 그대로 MSE에 더해진다. 표에 그 몫(`sampling_mse`, 그 기간의 MSE에서의 비율 `sampling_share`)을 함께 적는다([16.3](#163-재는-명령)).
- **Kronos 코드 폴더의 확인**: 가져오기 전에 그 폴더에서 `git rev-parse HEAD`가 고정한 판(`67b630e…`)과 같고 `git status --porcelain`이 비었는지(작업 트리가 깨끗한지) 본다. `sys.modules`에 이미 다른 `model` 모듈이 있으면 가져오지 않는다. 어기면 `ValueError`다.
- **받아 둔 가중치의 판 확인**([verify_revision](../../../src/roboframework/models/index_foundation.py#verify_revision)): `snapshot_download`가 폴더에 남기는 `.cache/huggingface/download/<파일>.metadata`(첫 줄 커밋 해시, 둘째 줄 etag)를 읽어, 두 파일의 커밋 해시가 고정한 판과 같고 `model.safetensors`의 SHA-256이 etag와 같은지 본다. 기록이 없거나 다르면 `ValueError`로 멈추고 폴더를 지우고 다시 받으라고 적는다. 그래서 네트워크가 없는 곳에서도 미리 받은 폴더를 붙여 확인한 뒤 쓸 수 있다.
- **엿보기 검사**([check_no_peeking](../../../src/roboframework/models/index_forecast.py#check_no_peeking)): 재는 명령은 견줄 대상이 아닌 모델마다 결과를 내기 전에 언제나 이것을 돌린다. 예측하는 날 가운데 셋(처음, 가운데, 끝 쪽)을 고른다. 고른 날 `t`마다 (1) 그날까지의 종가 하나만 넣은 예측과, (2) 그날의 종가와 그 뒤 날 일곱(그날 뒤의 종가를 모두 1.3배로 바꾼 것)을 한 번의 `forecast_many`로 넣은 예측을 견준다. (2)는 그날을 맨 앞에 둔 것과 맨 뒤에 둔 것 둘이다. 평균이나 표준편차가 `1e-6`(로그 수익률)보다 많이 다르면 [PeekingError](../../../src/roboframework/models/index_forecast.py#PeekingError)(`ModelError`)로 멈추고 결과를 쓰지 않는다(명령은 종료 코드 3). 모델이 다른 날을 볼 수 있는 길은 같은 호출에 함께 든 자료와 모델이 따로 든 자료(Kronos의 봉)뿐이다. 그래서 모델이 `future_changed(t, 배수)`로 그날 뒤의 자료를 바꾼 사본을 낼 수 있으면, (3) 그 사본으로 그날 하나만 넣은 예측도 (1)과 견준다. 모델이 `without_memory()`로 기억한 값을 쓰지 않는 사본을 낼 수 있으면 검사는 모두 그 사본으로 한다. Kronos는 그날 뒤의 봉의 모든 열(시가, 고가, 저가, 종가, 거래량, 거래대금)을 1.3배로 바꾼 사본을 낸다.
- 패키지가 없으면 [MissingPackageError](../../../src/roboframework/models/index_foundation.py#MissingPackageError)(`ImportError`)로 무엇을 깔아야 하는지 밝히며 멈춘다. 필요한 것: Chronos는 `chronos-forecasting>=3.0`(torch, transformers, pandas를 끌어옴), 받기는 `huggingface_hub`, Kronos는 공식 저장소의 `requirements.txt`(torch, pandas, einops, huggingface_hub, safetensors). `pyproject.toml`의 선택 묶음은 engine이 더한다.
- **학습 자료와 겹치는 날**: 학습 자료의 마지막 날을 아는 모델은 그날 뒤의 날만으로 잰 성적(`after_training`)을 따로 내고 그것으로 판정한다. 그 앞의 성적은 모델이 이미 본 날일 수 있어 부풀려졌을 수 있다. 마지막 날을 모르는 모델은 판정을 보류한다(16.3).

### 16.3 재는 명령

`python -m roboframework.models.index_forecast --closes <종가 Parquet> --end <YYYY-MM-DD> [--start <날>] [--skip 252] [--models zero,recent_mean_5,history_mean,chronos-2] [--every 1] [--batch-size 1] [--models-dir <받은 폴더>] [--kronos-source <폴더>] [--bars <ETF 069500 원주가 일봉 Parquet>] [--holidays <휴장일 목록>] [--samples 100] [--device auto] [--output <JSON>]`. `kronos-small`과 `kronos-small-anchored`는 `--bars`가 없으면 멈춘다.

- 종가 파일은 열이 `day`(날짜), `close`인 Parquet이다. 날짜 순으로 정렬하고, 같은 날이 두 번 있거나 종가가 양수가 아니면 `ValueError`다.
- `--end`는 꼭 받는다. 2025-05-23 이후면 홀드아웃이라 거부한다(E310, 종료 코드 2). 끝 날짜 뒤의 종가는 읽은 뒤 바로 버려 정답으로도 쓰지 않는다.
- 예측하는 날은 앞의 `--skip`거래일(기본 252)을 뺀 날부터 끝 날짜까지이고, `--every`일마다 하나다. 날마다 그날까지의 종가만 넘긴다. 기간 `h`의 정답은 그 날에서 `h`거래일 뒤의 종가가 끝 날짜 안에 있을 때만 있다.
- **`--every`와 겹침**: 예측하는 날이 `k`(= `--every`)거래일 간격이면, 기간 `h`의 정답 구간은 이웃한 `⌈h ÷ k⌉ − 1`개의 날과 겹친다. 그래서 Newey–West의 지연과 아래 보정의 기간은 `h`가 아니라 `q = ⌈h ÷ k⌉`로 쓴다(지연 `q − 1`). `k = 1`이면 지연이 `h − 1`이고, `k ≥ h`이면 겹치지 않아 지연이 0이다. 겹치는 날을 버리지 않으므로 `k = 1`이 표본을 가장 많이 쓴다.
- [evaluate_forecasters](../../../src/roboframework/models/index_forecast.py#evaluate_forecasters)가 모델과 기간마다 [HorizonScore](../../../src/roboframework/models/index_forecast.py#HorizonScore)를 낸다. 단위는 로그 수익률(표에는 %)이다.

| 값 | 뜻 |
| --- | --- |
| `count` | 정답이 있는 날 수 |
| `rmse` | 평균 예측의 오차의 제곱평균제곱근 |
| `r2_vs_zero`, `r2_vs_recent_mean_5`, `r2_vs_history_mean` | 표본 밖 R² = `1 − SSE(모델) ÷ SSE(견줄 대상)`. 0보다 크면 견줄 대상보다 잘 맞힌다 |
| `hit_rate` | 예측과 실제의 부호가 같은 비율. 예측이나 실제가 0인 날은 뺀다. 남는 날이 없으면 `None`(늘 0% 예측) |
| `sampling_mse`, `sampling_share` | 여러 경로를 뽑아 평균을 내는 모델(`samples`가 있는 모델, Kronos)만: 평균의 흔들림이 MSE에 더한 몫 `평균(표준편차²) ÷ S`와 그것의 MSE에서의 비율. 다른 모델은 `None` |
| `coverage_80` | 실제가 `평균 ± 1.2816 × 표준편차` 안에 든 비율. 0.8에 가까워야 한다 |
| `z_rms` | `(실제 − 평균) ÷ 표준편차`의 제곱평균제곱근. 1보다 크면 불확실성을 작게 본 것이다 |
| `dm_vs_zero`, `dm_vs_recent_mean_5` | Diebold–Mariano 검정: 제곱 오차의 차 `d_t = e_견줄대상² − e_모델²`의 평균 ÷ 그 표준오차. 표준오차는 기간이 겹쳐 생기는 자기상관을 Newey–West(지연 `q − 1`, Bartlett 가중)로 고친다. 작은 표본의 치우침은 Harvey–Leybourne–Newbold 보정 `DM × √((n + 1 − 2q + q(q − 1) ÷ n) ÷ n)`으로 고치고, 한쪽 p값은 자유도 `n − 1`의 t분포로 낸다 |
| `holm_p` | 아래의 Holm 보정을 한 p값. 견줄 대상은 `None` |

- **이김**([passes](../../../src/roboframework/models/index_forecast.py#HorizonScore.passes)): 기간마다 따로 본다. `r2_vs_zero > 0`이고 `r2_vs_recent_mean_5 > 0`이며, 보정한 p값 `holm_p`가 0.05보다 작아야 한다(E1022: 5거래일 평균과 늘 0% 둘 다 넘어야 함). 견줄 대상 자신은 이김으로 세지 않는다.
- **여럿을 견주는 보정**([holm_adjust](../../../src/roboframework/models/index_forecast.py#holm_adjust)): (모델, 기간)마다 두 검정의 p값 중 큰 것 `max(p_zero, p_recent5)`를 그 쌍의 p값으로 한다(둘 다 이겨야 하므로 큰 쪽이 그 쌍의 검정이다). 한 번의 재기에서 견줄 대상이 아닌 모든 모델 × 모든 기간의 쌍 `m`개에 Holm 보정을 한다: 작은 것부터 `p_(k)`에 `(m − k + 1)`을 곱하고 누적 최댓값을 취한 뒤 1에서 자른다. `after_training`의 성적은 따로 한 묶음으로 보정한다. 견준 횟수 `m`은 JSON의 `comparisons`(전체 기간)와 `after_training_comparisons`에 적는다. p값이 없는 쌍은 `m`에 세고 이기지 않는다.
- **판정**([verdict](../../../src/roboframework/models/index_forecast.py#ModelResult.verdicts)): 기간마다 `pass`(합격), `fail`(불합격), `hold`(보류) 가운데 하나다. 견줄 대상은 판정하지 않는다(`None`).

| 모델 | 판정 |
| --- | --- |
| 학습 자료의 마지막 날을 앎 | `after_training`이 이기면 `pass`, 아니면 `fail`. 그 뒤의 날이 하나도 없어도 `fail`이다 |
| 마지막 날을 모름 | 전체 기간에서 지면 `fail`, 이겨도 이미 본 날일 수 있어 `hold` |

- 판정마다 그 판정에 쓴 날 수(`judged_days`)를 함께 낸다.
- 출력: 표준 출력에 모델과 기간마다 한 줄의 표, `--output`에 JSON(`end`, `start`, `skip`, `every`, `days`, 모델마다 `spec`(공개 모델의 저장소, 판, 라이선스, 학습 자료의 마지막 날), 기간마다 위의 값과 `passes`, `after_training`, 판정 `verdicts`(기간마다 `verdict`와 `judged_days`), `comparisons`, `after_training_comparisons`, 엿보기 검사를 받은 모델과 날, 입력 `inputs`(종가·봉·휴장일 파일의 이름과 SHA-256, 쓴 휴장일 목록, 뽑는 수 `samples`)). 견줄 대상 셋은 늘 함께 잰다.
- 리드가 잰 기준선(1거래일 RMSE: 5거래일 평균 1.311%, 늘 0% 1.181%)과 같은 구간이면 견줄 대상의 값이 이와 비슷해야 한다. 로그 수익률로 재므로 끝자리는 다를 수 있다.

### 16.4 테스트

| 테스트 | 덮는 것 |
| --- | --- |
| [models/test_index_forecast](../../../tests/unit/roboframework/models/test_index_forecast.py) | 견줄 대상 셋을 손으로 계산한 값, 미래 종가를 바꿔도 그날까지의 예측이 그대로임, 묶음을 엿보는 가짜 모델을 엿보기 검사가 잡음(명령은 결과 없이 3으로 끝남), 앞 호출의 상태가 섞이는 모델을 기억을 끈 사본으로 잡음, 지표와 Diebold–Mariano(HLN, t분포, `--every`의 지연)와 Holm 보정과 뽑은 수의 오차 몫을 손으로 계산한 값, 따로 든 자료를 바꾼 사본으로 하는 엿보기 검사, 합격·불합격·보류, 홀드아웃 날짜 거부, 종가 파일 읽기, 명령의 표와 JSON(입력의 이름과 해시, 휴장일 목록, 뽑는 수) |
| [models/test_index_foundation](../../../tests/unit/roboframework/models/test_index_foundation.py) | 패키지가 없을 때 멈춤, 가짜 `chronos`와 가짜 Kronos 모듈로 평균과 표준편차의 계산, Kronos에 진짜 날짜와 봉이 들어가고 앞날은 평일과 휴장일 목록으로 정함, 봉이 없거나 그날 봉이 없거나 수정주가면 멈춤, 그날 뒤의 봉을 보는 Kronos를 엿보기 검사가 잡음, 길이 90과 모자란 날의 멈춤, 되살리기가 predictor와 같은 정규화를 쓰고 하루 한 번이며 두 방식이 같은 경로를 씀, 마지막 `max_context`개만 되살리는 가짜 predictor의 마지막 종가가 되살리기와 같음(512)과 다름(90), 넣은 길이와 예측 길이의 합이 `max_context`를 넘으면 멈춤, 앞 호출의 상태가 섞이는 가짜 predictor를 기억을 끈 엿보기 검사가 잡음, 기본은 하루씩 넣음, 묶음을 엿보는 가짜 Chronos와 가짜 Kronos를 엿보기 검사가 잡음, Kronos 코드 폴더의 판과 깨끗함과 `model` 모듈 충돌의 거부, 받아 둔 가중치의 판과 SHA-256 확인, 원격 코드나 pickle이 든 폴더 거부, 고정한 판으로 받기. 테스트는 아무것도 내려받지 않는다 |

### 16.5 Chronos-2의 추가학습

Chronos-2를 LoRA로 구간마다 추가학습해 같은 재는 틀로 잰다(E1054). 코드는 [roboframework.models.index_finetune](../../../src/roboframework/models/index_finetune.py)에 있다. 16.1~16.3의 코드는 그대로 쓰고 고치지 않는다.

**학습은 `Chronos2Pipeline.fit`**(`chronos-forecasting` 3.0.0, `finetune_mode="lora"`). `fit`은 모델의 사본을 학습해 새 파이프라인을 돌려주고 원래 모델은 바꾸지 않는다. `peft`가 없으면 `fit`이 경고만 내고 전체 학습으로 바꾸므로, `peft`가 없으면 부르기 전에 [MissingPackageError](../../../src/roboframework/models/index_foundation.py#MissingPackageError)로 멈춘다. LoRA 설정은 `fit`의 기본(r 8, alpha 16, 주의층의 q·k·v·o와 출력층)이다. 학습 자료는 계열마다 로그 종가 하나씩이고, 예측 길이는 가장 긴 기간(20)이다. 씨앗은 `seed`로 고정한다(`numpy`와 `Trainer`의 `seed`, `data_seed`). **`fit`은 학습 상태(`train()`)의 모델을 돌려주고 `predict`도 상태를 바꾸지 않아, 그대로 쓰면 드롭아웃(0.1)이 켜진 채 예측해 같은 날의 예측이 부를 때마다 달라진다.** 그래서 돌려받은 파이프라인의 모델을 곧바로 평가 상태(`eval()`)로 바꾸고([evaluation_mode](../../../src/roboframework/models/index_finetune.py#evaluation_mode)), 그래도 학습 상태이거나 파이프라인에 `model`(과 그 `eval()`)이 없으면(패키지가 바뀐 경우) `ValueError`로 멈춘다. 검증 점수와 구간의 예측 모두 이 상태로 잰다. 원래 모델도 같은 확인을 거친다. **`fit`은 학습 중 torch의 행렬 곱 정밀도 설정 셋(`torch.backends.fp32_precision`, `torch.backends.cuda.matmul.fp32_precision`, `torch.backends.cudnn.fp32_precision`)을 `tf32`로 바꾸고 뒤의 둘만 되돌린다. 뒤의 둘의 `none`은 앞의 전체 설정을 따르므로 셋 다 `tf32`로 남아, 가중치는 그대로인데 원래 모델의 예측이 약 3e-6 달라진다(리드가 PyTorch 2.15에서 확인).** 그래서 `fit` 앞의 세 값을 적어 두었다가 뒤에(예외가 나도) 되돌린다([kept_precision](../../../src/roboframework/models/index_finetune.py#kept_precision)). 속성이 없는 옛 torch나 torch가 없을 때는 아무것도 하지 않는다.

**구간**([ChronosLoraForecaster](../../../src/roboframework/models/index_finetune.py#ChronosLoraForecaster))

- 예측하는 날(16.3과 같이 `--skip`, `--start`, `--every`로 고른 날)을 앞에서부터 `--fold-days`(기본 252)**거래일**씩 구간으로 나눈다. 구간의 첫날에서 `fold_days`거래일 이상 지난 첫 예측일이 다음 구간의 첫날이므로, `--every`로 띄워도 구간은 252거래일이다. 구간 `f`의 첫 예측일의 자리를 `a_f`라 한다.
- 구간 `f`의 학습 자료는 자리 `a_f − gap`까지의 종가뿐이다. `--train-start`(날짜, 없으면 처음부터)를 주면 지수와 종목 모두 그날 이후만 학습에 쓴다. 자료를 채운 첫날(예: 2016년)을 넘기는 자리이고, 예측에 넣는 종가(16.2의 Chronos와 같이 최근 2,048일까지)는 바꾸지 않는다. JSON의 `finetune`에 `train_start`와 실제 첫날 `train_first_day`를 적는다. `gap`은 가장 긴 예측 기간(20)이다. 학습 자료의 정답은 모두 그 안에 있으므로, 사이를 띄우면 학습한 날과 잴 날 사이에 `gap`일이 빈다.
- 학습 자료는 부르는 쪽이 넘긴 그날까지의 종가의 앞부분에서 잘라 쓴다(모델이 다른 곳에서 미래를 얻지 않는다). 그래서 16.2의 엿보기 검사와 "미래 종가를 바꿔도 예측이 그대로" 검사를 그대로 받는다. 학습한 모델은 (구간, 학습 자료의 해시)로 기억한다.
- 예측은 그 구간의 모델로 하루씩 한다(16.2의 Chronos 예측과 같은 계산, `batch_size` 1).

**설정 고르기**([choose_setting](../../../src/roboframework/models/index_finetune.py#choose_setting))

- 후보는 추가학습하지 않은 원래 모델과, 학습 자료(`index`: 지수만, `stocks`: 지수와 국내 종목) × 단계 수(`--steps`, 기본 200, 1000) × 학습률(`--learning-rates`, 기본 1e-5, 1e-4)이다. 기본이면 1 + 2 × 2 × 2 = 9개다.
- 구간마다 학습 자료 안에서만 고른다. 학습 자료의 끝 `e = a_f − gap`에서, 검증 예측일은 `e − gap − V + 1`부터 `e − gap`까지 `V`(`--validation-days`, 기본 126)일이다(정답이 `e` 안에 든다). 후보는 검증 첫날 `− gap`까지의 종가로 학습해 검증일마다 하루씩 예측한다.
- 점수는 기간마다 `MSE(후보) ÷ MSE(늘 0%)`의 평균이고 가장 작은 것을 고른다. 같으면 앞의 것(원래 모델이 맨 앞)이다. 고른 설정으로 `e`까지의 자료로 다시 학습해 그 구간을 잰다.
- **고른 횟수**: 구간마다 후보 수만큼 시도한 것으로 센다. JSON의 `finetune.selection_trials`(= 구간 수 × 후보 수)와 구간마다 후보의 점수, 고른 설정, 학습 끝 날을 적는다. 학습 자료의 마지막 날을 모르는 Chronos-2를 바탕으로 하므로 판정은 16.3대로 `hold`나 `fail`이다.
- 검증 학습 자료(학습 시작부터 검증 첫날 `− gap`까지)가 `2 × gap`일보다 짧으면 그 구간은 고르지 않고 원래 모델을 쓰고 그 사실을 적는다(`fit`은 `min_past + 예측 길이`보다 짧은 계열을 쓰지 못한다).

**국내 종목을 함께 넣을 때**(`--stocks`, 열이 `day`, `symbol`, `close`인 Parquet)

- 종목마다 그 구간의 학습 끝 날(지수의 `e`번째 날) 이후의 종가를 버리고, 남은 것이 `2 × gap`일보다 짧은 종목은 뺀다(`fit`은 `min_past + 예측 길이`보다 짧은 계열을 쓰지 못한다). 학습 끝 날 뒤의 자료는 어느 종목에서도 들어가지 않는다.
- `fit`은 넘긴 계열마다 따로 무리를 정하므로(`group_ids`가 계열마다 다름) 학습 중에도 종목끼리 서로의 값을 보지 않는다. 예측할 때는 지수만 하루씩 넣는다.
- **살아남은 종목만 든 파일**: 지금 상장된 종목만 든 파일로 배우면, 그 사이 상장폐지되거나 빠진 종목이 없어 살아남은 종목의 오름세를 배운다(생존 편향). 그런 모델은 지수의 등락을 실제보다 높게 볼 수 있다. 그날 상장돼 있던 종목을 모두 든 파일(폐지 종목 포함)을 쓰는 것이 맞고, 그런 파일이 아니면 결과를 해석할 때 이 치우침을 적는다. 학습 자료를 고르는 검증도 같은 파일에서 하므로 이 치우침을 걸러 주지 못한다.
- 수정주가는 뒤의 액면분할·배당을 앞의 가격에 소급한 값이라 그 비율에 미래의 일이 들어 있다. 수익률은 거의 바뀌지 않지만, 종가 파일은 학습 끝 날까지의 수정만 반영한 것이 가장 안전하다(지금은 받은 파일을 그대로 쓴다).

**잔잔한 때와 출렁인 때**([regime_labels](../../../src/roboframework/models/index_finetune.py#regime_labels), [regime_scores](../../../src/roboframework/models/index_finetune.py#regime_scores))

- 성적을 전체와 함께 두 때로 나눠서도 낸다. 나누는 규칙은 결과를 보기 전에 정한 것이고, 예측하는 날 `t`에 아는 종가만 쓴다.
- `t`의 변동성은 `t`까지 최근 20거래일 로그 수익률의 표본 표준편차다. 그 앞 252거래일(`t − 252` ~ `t − 1`)의 변동성의 중앙값보다 크면 **출렁인 때**(`volatile`), 아니면 **잔잔한 때**(`calm`)다. 과거가 `20 + 252`거래일보다 짧은 날은 어느 쪽에도 넣지 않는다(`unknown`).
- 때마다 모델과 기간별로 16.3과 같은 값(RMSE, 늘 0%·5거래일 평균·지난 전체 평균에 대한 R², 방향 적중, 80% 구간 맞음, Diebold–Mariano)을 낸다. 견줄 대상 셋과 원래 Chronos-2도 같은 날로 나눈다. 나눈 성적은 **참고용**이고 합격 판정과 Holm 보정에는 쓰지 않는다(판정은 전체 성적으로만 한다).
- 예측은 재는 틀이 낸 그 예측을 그대로 쓴다(모델마다 예측을 기록하는 겉싸개로 받아 다시 예측하지 않는다).
- JSON의 `regimes`: 규칙(`window` 20, `lookback` 252), 때마다의 날 수, 모델마다 `calm`과 `volatile`의 기간별 값. 표준 출력에도 때마다 한 줄씩 적는다.
- 재는 날은 2025-05-22까지다. 그 뒤는 잠근 구간(홀드아웃, E310)이라 `--end`가 그날을 넘으면 거부한다.

**명령**: `python -m roboframework.models.index_finetune --closes <지수 종가> --end <YYYY-MM-DD> --models-dir <받은 폴더> --work-dir <학습 폴더> [--stocks <종목 종가>] [--fold-days 252] [--validation-days 126] [--steps 200,1000] [--learning-rates 1e-5,1e-4] [--data index,stocks] [--skip 252] [--every 1] [--start <날>] [--train-start <날>] [--seed 0] [--keep-models 2] [--device auto] [--output <JSON>]`. 홀드아웃 거부(종료 코드 2), 엿보기 검사(종료 코드 3), 표와 JSON은 16.3과 같다. JSON에는 `finetune` 묶음이 더해진다(후보, 구간, 고른 횟수와 함께 `seed`, `fold_days`, `train_batch`, 입력 파일 `inputs`의 종가·종목 파일 이름과 SHA-256). 견줄 대상 셋과 원래 Chronos-2(`chronos-2`)를 함께 잰다. 그래서 Holm 보정의 견준 수는 둘(원래와 추가학습) × 기간 수다.

**테스트**: [models/test_index_finetune](../../../tests/unit/roboframework/models/test_index_finetune.py)가 구간 나누기, 학습 자료가 `a_f − gap`까지이고 종목도 그날에서 잘림, `--train-start` 앞의 날은 지수와 종목 모두 학습에 넣지 않음과 짧으면 원래 모델, 미래 종가를 바꿔도 예측이 그대로임, 엿보기 검사 통과, 고르기가 학습 자료 안의 검증만 씀과 고른 횟수, 같은 점수면 원래 모델, `peft`가 없으면 멈춤, 명령의 JSON과 홀드아웃 거부, 학습 상태로 돌려주는 가짜 파이프라인으로도 같은 날의 반복 예측이 같음, `--every`를 써도 구간이 거래일로 세짐, 때 나누기를 손으로 계산한 값(그날까지의 종가만 씀, 과거가 짧으면 `unknown`)과 때마다의 성적이 재는 틀의 예측을 그대로 씀을 본다. 파이프라인은 가짜로 대신해 아무것도 내려받거나 학습하지 않는다.

### 16.6 결과

리드가 16.3과 16.5의 명령으로 잰 결과다(I74, E1173, E1245). 끝 날짜는 2025-05-22이고, 그 뒤는 잠근 구간이라 재지 않았다. 판정 규칙(5거래일 평균과 늘 0% 둘 다에 대해 Holm 보정한 p < 0.05)은 결과를 본 뒤에 바꾸지 않았다.

| 모델 | 기간 | RMSE | R²(늘 0%) | R²(최근 5일 평균) | 맞힌 비율 | p | 보정한 p | 판정 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| chronos-2 | 1일 | 1.221% | −6.8% | 13.3% | 50.9% | 0.9999 | 1.0 | 불합격 |
| chronos-2 | 5일 | 2.478% | +1.3% | 54.7% | 55.3% | 0.1757 | 0.8785 | 불합격 |
| chronos-2 | 20일 | 4.522% | 0.0% | 85.2% | 55.1% | 0.4978 | 1.0 | 불합격 |
| chronos-2-lora | 1일 | 1.211% | −5.2% | 14.6% | 52.0% | 0.9981 | 1.0 | 불합격 |
| chronos-2-lora | 5일 | 2.450% | +3.6% | 55.7% | 56.7% | 0.0093 | 0.0558 | 불합격 |
| chronos-2-lora | 20일 | 4.485% | +1.6% | 85.4% | 57.4% | 0.2339 | 0.9356 | 불합격 |
| kronos-small | 1일 | 1.234% | −9.2% | 11.4% | – | – | – | 불합격 |
| kronos-small | 5일 | 3.195% | −64.0% | 24.6% | – | – | – | 불합격 |
| kronos-small | 20일 | 8.873% | −284.8% | 43.1% | – | – | – | 불합격 |
| kronos-small-anchored | 1일 | 1.229% | −8.3% | 12.1% | – | – | – | 불합격 |
| kronos-small-anchored | 5일 | 3.226% | −67.2% | 23.2% | – | – | – | 불합격 |
| kronos-small-anchored | 20일 | 8.908% | −287.9% | 42.6% | – | – | – | 불합격 |
| chronos-2(앞 측정) | 1일 | 1.203% | −3.7% | 15.8% | 49.9% | – | – | 불합격 |
| chronos-2(앞 측정) | 5일 | 2.513% | −1.4% | 53.4% | 52.5% | – | – | 불합격 |
| chronos-2(앞 측정) | 20일 | 4.659% | −6.1% | 84.3% | 47.6% | – | – | 불합격 |
| chronos-3-base | 1일 | 1.217% | −6.2% | 13.8% | 47.9% | – | – | 불합격 |
| chronos-3-base | 5일 | 2.577% | −6.7% | 51.0% | 47.7% | – | – | 불합격 |
| chronos-3-base | 20일 | 4.892% | −17.0% | 82.7% | 47.7% | – | – | 불합격 |

- **chronos-2(앞 측정)과 chronos-3-base**는 처음 잰 결과다(2020-01-02 ~ 2025-05-22, 앞 252일을 뺀 날, 하루씩 넣음; 출처 [지수 예측 모델 검토 7절](../../../reference/research/지수예측모델검토.md#7-실제로-잰-결과-2026-12-25)). 그때는 p값을 내지 않았다(–). 둘 다 늘 0%보다 RMSE가 커 불합격이다. Chronos-3은 여러 날을 한 묶음으로 넣었을 때 미래가 샌 결과를 버리고 하루씩 다시 잰 값이다.
- **p**는 늘 0%와 최근 5일 평균에 대한 Diebold–Mariano 검정의 p 가운데 큰 값이다(16.3의 `pair_p`). 둘 다 이겨야 합격이기 때문이다. **보정한 p**는 그 재기 안의 모델 × 기간에 한 Holm 보정이다.
- **같은 구간의 바탕**: 지수가 오른 날의 비율은 1·5·20일 49.9%, 52.7%, 47.7%로 반쯤이다. 늘 0%가 최근 5일 평균을 크게 이긴다(늘 0%의 RMSE가 1·5·20일 모두 더 작고, 20일은 4.523% 대 11.758%). 그래서 최근 5일 평균에 대한 R²가 큰 것은 그 기준이 약해서이고, 판정은 늘 0%를 이기는지가 가른다.
- 같은 구간의 견줄 대상 RMSE(1·5·20일): 늘 0% 1.181%, 2.495%, 4.523%. 최근 5일 평균 1.311%, 3.680%, 11.758%.
- Kronos 두 방식은 1,072일을 모두 쟀다(E1173). 리드가 넘긴 값은 RMSE뿐이라, 두 R²는 같은 구간의 RMSE로 `1 − (RMSE_모델 ÷ RMSE_기준)²`를 계산한 것이다(반올림한 RMSE로 계산해 끝자리가 다를 수 있다). 맞힌 비율과 p값은 이 표에 옮기지 않았다(–). 늘 0%보다 RMSE가 크므로 p값과 상관없이 불합격이다. 학습 자료의 끝(2024-06-30) 뒤의 날만으로 잰 성적(`after_training`, 215일)에서도 늘 0%에 졌다(E1173). 늘 0%에 대한 R²는 1·5·20일에 `kronos-small`이 −2.7%, −6.0%, −162.5%이고 `kronos-small-anchored`가 −3.3%, −9.1%, −165.8%다.
- **추가학습의 5일**: 늘 0%보다 제곱 오차가 3.6%(RMSE로는 1.8%) 작았고 보정하지 않은 p는 0.0093이었다. 그러나 모델 둘 × 기간 셋을 함께 견준 Holm 보정의 p가 0.0558로, 미리 정한 기준 0.05를 넘어 **불합격**이다. 기준은 결과를 본 뒤에 바꾸지 않았다.
- **재는 구간이 사전학습 자료에 들었을 수 있다**: Chronos-2는 학습 자료의 마지막 날을 밝히지 않았고 공개일이 2025-10 뒤라, 재는 구간(2025-05-22까지)이 사전학습 자료에 들었을 수 있다. 그렇다면 위의 성적은 실제보다 좋게 나왔을 수 있고, 그래도 불합격이다. 학습 자료의 마지막 날을 모르는 모델은 16.3에 따라 이겨도 `hold`다. 여기서는 기준을 넘은 칸이 없어 모두 불합격으로 본다.
- 결론: 넘은 모델이 없으므로 강화학습의 기준값과 정책 입력에는 공개 모델의 예측을 쓰지 않고 16.8의 단순 규칙을 쓴다.

### 16.7 다시 재는 규칙

결과를 본 뒤에 유리한 것만 고르지 않도록 다음 시도를 미리 정한다(I74).

- 같은 구간에서 씨앗이나 설정(단계 수, 학습률, 길이, 뽑는 수 등)만 바꿔 다시 재지 않는다.
- 다음 시도는 **한 번**이다: 16.5의 추가학습에 2016~2019년 국내 종목(상장폐지된 종목 포함, 그날 상장돼 있던 종목 모두)을 학습 자료로 더한 것, **5일 하나만** 잰다.
- **보정하는 수는 25다.** 결과를 이미 본 비교를 모두 센다: Kronos 두 방식 6(E1173), Chronos-2와 추가학습 6(E1245), Chronos-3-base 3, Chronos-2의 앞 측정 3, `history_mean_shrunk` 3(16.8), 가짜 봉으로 잰 Kronos 3(E1078, 판정에 쓰지 않았지만 결과를 보았다)으로 24이고, 다음 시도가 1이다.
- **합쳐 보정하는 방법**: 재는 도구는 한 번의 재기 안에서만 Holm 보정을 한다. 그래서 다음 시도의 보정하지 않은 p(5일의 `pair_p`)를 앞의 24개의 보정하지 않은 p와 함께 [holm_adjust](../../../src/roboframework/models/index_forecast.py#holm_adjust)에 넣어 25개로 보정하고, 다음 시도의 보정한 값이 0.05보다 작아야 통과다. p를 내지 않은 앞의 비교(앞 측정, Chronos-3-base, 가짜 봉의 Kronos)와 결과 파일에 p가 없는 비교는 p = 1로 넣는다(보정을 느슨하게 하지 않는 쪽).
- **명령을 결과를 보기 전에 고정한다**(E1261). 구간, 입력의 첫날, 씨앗, 후보(원래 모델 + 종목 포함 × 단계 둘 × 학습률 둘)를 이대로 쓰고, 재고 나서 바꾸지 않는다. 도구는 세 기간을 모두 내지만 판정은 5일 하나만 본다.

```text
python -m roboframework.models.index_finetune \
  --closes <2016-01-04부터의 KOSPI200 종가> --end 2025-05-22 \
  --start 2021-01-08 --skip 252 --every 1 \
  --train-start 2016-01-04 --stocks <아래의 종목 파일> \
  --data stocks --steps 200,1000 --learning-rates 1e-5,1e-4 \
  --fold-days 252 --validation-days 126 --seed 0 --train-batch 64 \
  --models-dir <받은 가중치 폴더> --work-dir <학습 폴더> --output <JSON>
```

- **종목 파일을 고정한다**(열 `day`, `symbol`, `close`인 Parquet):
  - 종목: 지금 원주가 자료와 같은 범위의 KOSPI와 KOSDAQ 종목(주권), 그리고 Data.md 16.5의 2016~2019년 폐지 종목.
  - 가격: 수정주가 종가. 기간은 2016-01-04부터 마지막 구간의 학습 끝까지이며, 2020년 뒤의 날도 넣는다. 도구가 구간마다 그 구간의 학습 끝 날(지수의 `a_f − gap`번째 날, 검증 학습은 검증 첫날 `− gap`)에서 종목을 자르므로, 그 뒤의 날은 그 구간의 학습에 들어가지 않는다. 자른 뒤 40일(`2 × gap`)보다 짧은 종목은 그 구간에서 빠진다(코드: `ChronosLoraForecaster._series`가 `day <= days[end]`인 종가만 남김, 테스트: `test_training_stops_gap_days_before_each_fold`가 종목 계열의 길이가 지수의 학습 끝과 같음을 봄).
  - 폐지 종목은 마지막 봉에서 끝내고 손실 줄을 더하지 않는다. 긴 정지로 끝난 종목도 같다(16.9). 정리매매의 하락은 이미 봉에 들어 있고, 긴 정지는 셋뿐이며, 로그 종가에 0을 넣을 수 없기 때문이다.
  - 돌리는 환경은 컨테이너 `chronos-lora:local`이고, 이미지 ID(지금 5c039aa2d994)를 해시와 함께 기록에 적는다. 이미지가 바뀌면 이 시도로 세지 않는다.
  - 돌리기 전에 종목 파일과 지수 종가 파일의 SHA-256을 기록에 적는다. 결과 JSON의 `finetune.inputs`에도 이름과 SHA-256이 남는다(16.5). 적은 값과 다르면 그 결과는 이 시도로 세지 않는다.
- **넘어야 할 선**: 앞의 24개 p값을 함께 넣어 보정하면, 앞의 가장 작은 p가 0.0093이므로 다음 시도의 p가 그보다 작을 때 보정한 값은 `25 × p`다. 그래서 다음 시도의 5일 p가 **0.002**(= 0.05 ÷ 25)보다 작아야 통과다.
- 그 시도가 통과해도 곧바로 쓰지 않는다. 그 뒤의 새 날들(잠근 구간을 열지 않고, 결과를 낸 뒤에 쌓이는 날)에서 한 번 더 확인해 통과해야 쓴다. 지금 도구는 2025-05-23부터의 끝 날짜를 거부하므로(E310), 새 날의 확인을 어떻게 할지(구간, 명령)는 그때 따로 정한다.

### 16.8 강화학습에 쓰는 지수 평균

강화학습의 기준값과 입력에 지수 예측이 필요한 자리는 새 모델이 아니라 재는 틀에 있는 `과거 평균`을 0 쪽으로 당긴 규칙 하나로 채운다([index_baseline](../../../src/roboframework/models/index_baseline.py)). 늘 0%보다 나쁘지 않아야 하기 때문이다.

- **예측**([ShrunkHistoryMeanForecaster](../../../src/roboframework/models/index_baseline.py#ShrunkHistoryMeanForecaster), 이름 `history_mean_shrunk`): 그날까지 모든 하루 로그 수익률의 평균 `m`에 당기는 정도 `w`(0 ~ 1)를 곱해, 기간 `h`의 평균은 `w × m × h`, 표준편차는 견줄 대상 셋과 같은 최근 변동성 × `√h`다. `w = 0`이면 늘 0%, `w = 1`이면 과거 평균이다. 그날까지의 종가만 쓴다.
- **당기는 정도 정하기**([choose_shrink](../../../src/roboframework/models/index_baseline.py#choose_shrink)): 2021-01-01 앞의 종가만 쓴다(그 뒤의 종가는 읽은 뒤 바로 버린다). 앞의 252거래일을 뺀 날마다 예측하고, 정답도 2021-01-01 앞에 있는 날만 잰다. 후보 `w`는 0, 0.1, …, 1.0이고, 점수는 기간(1·5·20일)마다 `MSE(w) ÷ MSE(늘 0%)`의 평균이다. 가장 작은 `w`를 고르고, 같으면 작은 쪽(0에 가까운 쪽)이다. 고른 점수가 1보다 작지 않으면(늘 0%보다 나아지지 않으면) `w = 0`이다.
- 고르기와 "나아지는가"의 판단은 모두 2021년 앞의 자료로만 한다. 재는 구간(2021년 뒤)의 성적은 참고로 함께 내지만 `w`를 바꾸지 않는다.
- **명령**: `python -m roboframework.models.index_baseline --closes <지수 종가> --end <YYYY-MM-DD> [--cutoff 2021-01-01] [--skip 252] [--start <날>] [--every 1] [--output <JSON>]`. 고른 `w`, 후보마다의 점수, 쓴 마지막 날을 적고, 16.3의 재는 틀로 `history_mean_shrunk`를 견줄 대상 셋과 함께 잰 표를 참고로 낸다. 홀드아웃 거부(종료 코드 2)는 16.3과 같다. `--start`를 주지 않으면 `--cutoff`부터 잰다. `--cutoff`가 홀드아웃(2025-05-23)보다 늦거나 재는 첫날(`--start`)보다 늦으면 종료 코드 2로 거부하고([check_cutoff](../../../src/roboframework/models/index_baseline.py#check_cutoff)), `--end` 뒤의 종가는 고르기에도 넘기지 않는다. 그래서 홀드아웃이나 재는 구간의 종가로 `w`를 고르는 일이 없다. JSON에는 `shrink` 묶음(`weight`, `scores`, `cutoff`, `last_day`, `note`)이 더해진다.
- **쓰는 쪽**: 강화학습(backtest의 운용 정책)은 명령이 낸 `w`를 설정으로 받아 `ShrunkHistoryMeanForecaster(w)`를 쓴다. 날마다 그날까지의 종가만 넘긴다.
- **결과와 결정**(I74): 리드가 명령을 돌렸다.
  - 2021년 앞의 자료(974일, 2020-12-30까지)로 고른 `w`는 **0.3**이다.
  - 그러나 잰 구간(2021-01-08 ~ 2025-05-22)에서 `history_mean_shrunk`(`w` = 0.3)는 늘 0%보다 제곱 오차(MSE)가 1일 0.05%, 5일 0.28%, 20일 1.28% 컸다(늘 0%에 대한 R²가 그만큼 음수, 보정한 p 모두 1.0). RMSE로는 1일 1.182% 대 1.181%, 5일 2.498% 대 2.495%, 20일 4.551% 대 4.523%다.
  - 합격 규칙(S60)에 따라 불합격이므로 **`w`는 0으로 정한다.** 곧 강화학습이 쓰는 지수 예측은 늘 0%이고, `max(지수, 무위험)`을 예측으로 쓰는 자리는 무위험 수익률이 된다.
  - `w`를 잰 구간의 성적으로 다시 고르지 않는다(예: 0.1이나 0.2로 바꿔 보지 않는다). 다시 고르려면 16.7처럼 미리 정한 한 번의 시도로, 그 뒤의 새 날들에서 확인한다. 코드는 그대로 두고, 쓰는 쪽은 `w` = 0을 설정으로 넘긴다.
- **테스트**: [models/test_index_baseline](../../../tests/unit/roboframework/models/test_index_baseline.py)가 손으로 계산한 평균과 점수, 2021년 뒤의 종가를 바꿔도 고른 `w`가 그대로임, 미래 종가를 바꿔도 예측이 그대로이고 엿보기 검사를 통과함, 나아지지 않으면 0, 정한 날 앞의 자료가 모자라면 0, 명령의 JSON과 홀드아웃 거부, 늦은 `--cutoff`의 거부, `--start`의 기본이 `--cutoff`임, `--end` 뒤의 종가를 고르기에 넘기지 않음을 본다.

### 16.9 상장폐지될 때의 손실 셈하기

2016~2019년의 상장폐지 종목을 학습과 시험에 넣기 전에, 폐지될 때의 손실을 어떻게 셈할지 고르는 추천이다(I74, I32의 준비). 리드가 아래 규칙을 잠정 결정 R71로 정했다. 조사의 원문과 출처는 [상장폐지 손실의 조사](../../../reference/research/상장폐지손실조사.md)에 있다. 이 절은 models 쪽 코드를 바꾸지 않는다. 백테스트의 구현은 backtest가 한다([Backtest 5.2](Backtest.md#52-run_backtest)).

**실제 원주가에서 본 것**(리드의 확인, I74)

2020-01-02~2026-12-24에 원주가에서 사라진 주식 393개를 끝나는 모양으로 나눴다.

| 끝나는 모양 | 종목 수 | 본 것 |
| --- | --- | --- |
| 정리매매로 보이는 움직임 | 145 | 봉은 대부분 7개. 정지 앞에서 마지막 봉까지 중앙값 −91.7%, 열에 넷은 −95%보다 크게 내렸다 |
| 긴 정지 뒤의 봉 | 13 | |
| 평소처럼 끝남 | 105 | |
| 정지된 채 끝남 | 129 | 126개는 정지가 40거래일 이하(120개는 11~20거래일)이고, 셋이 62, 933, 1016거래일이다 |
| 봉 없음 | 1 | |

- **큰 손실은 이미 봉에 들어 있다.** 정리매매의 하락은 마지막 봉까지의 원주가에 담겨 있으므로, 손실을 따로 더할 필요가 없다.
- 짧게 정지된 채 끝난 것은 합병이나 주식 교환으로 보인다. 까닭은 폐지 목록(Data.md 16.5)이 들어오면 확인한다.
- 원주가로는 정지 중의 감자·병합이 큰 오름으로 보인다. 정리매매로 보이는 145개 가운데 14개가 정지 앞보다 높게 끝났고, 하나는 +15,285%다.
- **수정주가로도 확인했다**(리드). 정리매매로 보이는 145개 모두에 그 기간의 수정주가가 있다. 정지 앞에서 마지막 봉까지의 중앙값은 −94.3%이고, 정지 앞보다 높게 끝난 것은 14개에서 3개로 준다. 정지 중의 감자·병합은 거의 모두 수정주가에 들어 있고, 빠진 것은 052670 하나다. 이 종목은 620거래일의 긴 정지 중의 병합이 원주가와 수정주가 모두에 빠져, 정지 앞보다 +15,285% 높게 끝난다.

**추천: 까닭을 쓰지 않는 규칙(백테스트와 정책의 학습, R71)**

1. 보유 종목의 원주가 줄이 끝나면(폐지일은 `listed_ranges`의 끝), **줄이 끝난 다음 거래일**에 마지막 봉의 종가 그대로 현금이 된다. 정리매매가 있었으면 그 하락이 이미 값에 들어 있다.
2. 마지막 거래 뒤 40거래일을 넘게 정지된 채 줄이 끝났으면, 같은 날(줄이 끝난 다음 거래일)에 0이 된다(−100%). 40거래일은 위 129개에서 짧은 정지(합병·교환으로 보이는 것)와 긴 정지(62거래일 이상)를 가르는 자리다. 40거래일 다음이 62거래일이라, 41~61거래일 어디에 그어도 나뉘는 종목은 같다.
3. 까닭 칸(폐지 목록의 `reason`)은 셈에 쓰지 않는다. 나중에 규칙이 맞았는지 확인하는 데만 쓴다.

- **현금이 되는 날이 마지막 봉의 날이 아닌 까닭**: 마지막 봉의 날에 현금으로 바꾸면 그날 폐지를 미리 아는 셈이 되어, 그 현금으로 그날 다른 종목을 살 수 있다. 줄이 끝난 것은 다음 거래일에야 알 수 있으므로 그날 바꾼다. 값은 마지막 봉의 종가 그대로라 손실의 크기는 같다. 폐지가 확정된 날은 쓰지 않는다.
- **셈에만 쓰는 정보**: 폐지되리라는 것과 폐지일은 백테스트의 셈에만 쓰고, 전략, 정책, 특징값에는 보이지 않는다. 전략과 정책은 그날 알 수 있는 것(정지 여부, 그날의 가격)만 본다.
- **수량과 가격은 수정주가나 상장주식수로 맞춘다**(지금 백테스트의 권리 처리와 같게). 원주가를 그대로 쓰면 정지 중의 감자·병합이 오름으로 들어가 이익으로 세어진다. 정리매매 기간의 수정주가는 145개 모두에 있고 감자·병합도 거의 모두 담겨 있다(위 확인, 052670만 예외다). 052670처럼 긴 정지를 사이에 두고 크게 뛴 보유는 백테스트가 이익으로 세지 않게 자른다(`I74 → backtest`).
- 저장된 자료의 마지막 날에 줄이 끝난 것과, 줄이 다시 나타나는 종목(이전상장, 재상장)은 폐지가 아니다.
- 합병·교환으로 받는 존속회사의 주식은 마지막 종가로 판 것으로 근사한다. 그 뒤의 오르내림은 빠진다.

**예측 대상은 바꾸지 않는다**

- 예측 대상은 지금 규칙(R14, [Features 5절](Features.md#5-예측-대상))을 그대로 둔다: t+20일까지의 일만 보고, 그 창 안에서 마지막으로 거래된 가격에 남은 기간 동안 들고 있던 것으로 셈한다. 정리매매의 하락은 봉에 있으므로 이미 들어간다. [5.1](Features.md#51-다음-날-시가에서-재는-예측-대상)의 시가 예측 대상도 그대로다.
- 규칙 2(긴 정지 뒤 −100%)를 넣지 않는 까닭: 긴 정지로 끝난 것이 2020년 뒤 셋뿐이라 정답이 거의 바뀌지 않고, 바꾸면 모든 옛 예측 시도와 견줄 수 없게 된다.
- 정지된 날(봉이 없는 날)은 예측하는 날로 쓰지 않는다. 그날은 사고팔 수 없기 때문이다.
- **한계**: 정지 바로 앞의 날은, 창 안에서 가격이 묶여 있으면 정답이 0에 가깝게 나온다. 정지가 t+20일 뒤에 정리매매나 폐지로 끝나 큰 손실이 나도 그 표본에는 들어가지 않는다. 긴 정지 뒤 폐지된 셋은 정답이 실제보다 좋게 나온다. 셈의 배율 `F(t, e)`는 원주가와 수정주가의 비율로 추정하므로([Backtest 4.2.1](Backtest.md#421-배율-추정)), 수정주가에 든 정지 중의 감자·병합은 배율에도 들어간다. 052670은 수정주가에도 병합이 빠져 배율에서도 빠진다.
- 특징값은 그날까지의 정보만 쓴다. 폐지일과 까닭은 특징값과 종목 고르기에 쓰지 않는다.

**지금 규칙과 견주기**

| | 예측 대상(지금 규칙, 그대로) | 백테스트·정책 학습(지금) | 백테스트·정책 학습(위 규칙) |
| --- | --- | --- | --- |
| 정리매매가 있었던 폐지 | 창 안의 마지막 봉 종가까지 | 마지막 가격으로 계속 평가(`halted`) | 줄이 끝난 다음 거래일에 마지막 종가로 현금 |
| 평소처럼 끝남, 40거래일 이하로 정지된 채 끝남 | 마지막 거래 가격 | 마지막 가격으로 계속 평가 | 줄이 끝난 다음 거래일에 마지막 종가로 현금 |
| 40거래일을 넘게 정지된 채 폐지 | 마지막 거래 가격(실제보다 좋게 나옴) | 마지막 가격으로 계속 평가 | 줄이 끝난 다음 거래일에 0 |
| 창 밖의 일 | 넣지 않음 | 해당 없음 | 해당 없음 |
| 정지 중의 감자·병합 | 수정주가에서 추정한 `F(t, e)`에 들어감(052670은 빠짐) | 권리 처리대로 | 수정주가나 상장주식수로 맞춰 이익으로 세지 않음 |

- 바뀌는 것은 백테스트와 정책 학습뿐이다(backtest의 몫, `I74 → backtest`): 폐지된 보유가 현금이 되는 것, 긴 정지 뒤의 0, 그리고 결과에 폐지로 현금이 된 종목·날·값을 적는 것. 값은 마지막 종가 그대로라, 긴 정지 셋을 빼면 지금의 평가액과 같고 그 현금을 다시 쓸 수 있게 된다는 것만 다르다.

**추가학습의 종목 파일(16.7)**

- 종목 파일은 각 종목의 마지막 봉에서 끝내고, 손실 줄을 더하지 않는다. 긴 정지로 끝난 종목도 같다. 정리매매의 하락은 이미 봉에 있고, 손실 줄이 필요한 긴 정지는 셋뿐이며, 학습은 로그 종가를 쓰므로 −100%(종가 0)를 넣을 수 없기 때문이다.

**보도된 값**(참고)

- 보도된 정리매매 첫날의 하락은 −77.4%(MIT)부터 −96%대(이아이디)까지다. BF랩스의 −82%~−88%는 첫날 오전의 장중 가격이다. 보도는 눈에 띄는 사례를 고른 치우친 표본이라 참고로만 둔다. 위 추천은 실제 원주가의 확인에 기댄다.

**확인할 것**

- 052670처럼 원주가와 수정주가 모두에 병합·감자가 빠진 종목이 2016~2019년에도 있는지(data의 점검이 상장주식수의 변화로 찾는다).
- 짧게 정지된 채 끝난 종목이 정말 합병·주식 교환인지(폐지 목록이 들어오면 까닭으로 확인).
- 2016~2019년은 다른 공급원에서 받는다(Data.md 16.4). 채운 뒤 끝나는 모양(정리매매의 봉, 정지 길이)이 2020년 뒤와 같은지 다시 확인한다. 그때의 정리매매 기간과 방식이 지금(7매매일, 30분 단일가, 가격제한폭 없음)과 같았는지도 본다.

## 17. 1층의 첫 후보 계획

폐지 종목을 원래 자료에 합친 뒤(2026-12-30 뒤) 처음 돌릴 1층 후보와 그 차례를 **결과를 보기 전에** 적은 계획이다(M10-T3). 돌리지 않았고 코드도 바꾸지 않았다. 관문과 셈은 [실험 실행기 설계 9절](Experiments.md#9-1층의-합격-기준)을 그대로 따른다. 날짜와 길이는 2026Q4(열린 구간 1,114거래일)로 적는다.

**시도를 아끼는 까닭.** [우연의 기준](#117-시도-기록과-결과)은 같은 연구 설정의 숙제까지 모든 시도의 누적 N으로 세고 표시만 하므로, 시도 몇 개를 아낀다고 관문이 달라지지는 않는다. 참된 까닭은 둘이다. ① **가장 좋은 것을 고를 때의 부풀림.** 같은 고르기 구간에서 여럿을 돌려 가장 좋은 것을 고르면 그 성적은 우연만큼 부푼다. 고르는 수가 많을수록 관문 1을 지난 것 가운데 우연이 섞일 몫이 커지고, 그것이 확인(모두 10번, [9.4](Experiments.md#94-시험한-횟수의-셈))의 자리를 쓴다. 숙제가 매주 같은 구간(열린 구간의 나머지)을 보므로 이 구간은 이미 가장 많이 본 곳이다(9.2). ② **시간.** 이 컴퓨터 하나로 실험 한 번이 약 7~15분이다.

### 17.1 모든 후보에 같은 것

| 정한 것 | 값 | 까닭 |
| --- | --- | --- |
| 학습 길이 | `training_days` 504, `validation_days` 126 | 검증 구간 전체가 504일 이상이어야 한다(9.2). [walk_forward](Backtest.md#62-워크포워드)의 검증 전체는 `⌊(N − 학습 − 간격) ÷ 126⌋ × 126`이라, N = 1,114이면 5일(간격 6일)은 604일 → 504일, 20일(간격 21일)은 589일 → 504일이다. 2년의 일봉은 실험 파일의 예([11.2](#112-실험-파일))와 부스팅 트리를 잰 조건(484일, [12.3](#123-부스팅-트리))과 같다. 시도 33의 756일은 쓸 수 없다. 열린 구간은 분기마다 약 50일씩 늘어 여유도 그만큼 는다. |
| 첫 구간의 앞쪽 날 | 첫 학습 구간은 앞쪽 25~40일의 통계량을 계산하지 못해 그만큼 짧게 배운다. | 1층의 `run`은 2020-01-02 앞의 날을 쓰지 않으므로(9.2) 창이 긴 통계량(120일 고점 근접 등)이 첫날들에 없다. 첫 구간의 모델만 그렇고, 모든 후보가 같다. |
| 종목군 | 거래대금 상위 200(`top_trading_value`, 60일) | 연구 설정과 견줄 대상(9.5)이 모두 이것이다. 바꾸면 견줌이 어긋난다. |
| 예측 대상 | 다음 날 시가에서 재는 수익(5일 또는 20일, [Features.md 5.1](Features.md#51-다음-날-시가에서-재는-예측-대상)) | 시도 33과 같은 체결 시각이다. 배당은 넣지 않는다(가격만, 사용자 결정). |
| 보정 | `"calibration": {"name": "evidence"}` | 14.4에서 예측할 것이 없을 때 오차를 가장 크게 줄이고 없는 실력을 크게 말하는 일을 막는다. 2층의 비용 기준(Portfolio.md 3절)과 후보 C가 크기를 맞춘 예측을 받는다. 연구 설정 v5의 `calibrated_architectures`에 `boosted_trees`와 `rank_linear_with_average`가 모두 있어(리드) 두 구조 모두 켤 수 있다. 합친 예측도 모두 맞춘 것이어야 맞춘 것이다(Experiments.md 5.2). |
| 씨앗 | 0. 바꾸지 않는다. | 실험 ID가 씨앗을 빼고 계산되어 같은 ID를 다시 내면 앞 결과가 온다(11.7). 씨앗으로 고르는 길을 열지 않는다. 선형은 씨앗과 관계없다. |
| 통계량 묶음 기본11 | 시도 33의 11개 그대로(120일 고점 근접, 7일 되돌림 × 거래량, 종가·거래량 상관, 거래량 급증, 장중 위치 5일 평균, 밤사이 수익 20일 평균, 20일 최대 수익, 21일(5일 건너뜀)·5일 모멘텀, 거래대금, 변동성) | 이미 알파 검사와 실험을 지나 쓰는 묶음이다. 새 묶음을 고르는 일은 17.4로 미룬다. 묶음과 구조를 한꺼번에 바꾸면 무엇이 나았는지 알 수 없다. |
| 매매 | 연구 설정 그대로(상위 20종목, 몫으로 나눈 매매) | 관문의 돈(9.1)이 이 정책으로 잰다. 2층 전략은 1층 심사에 쓰지 않는다. |

**견줄 대상 시도 33.** 학습 756일이라 후보가 아니라 견줄 대상이다(9.5). 폐지 종목을 합쳐 2020년 뒤의 자료가 바뀌면 시도 33의 설정을 새 자료로 한 번 다시 돌려(시도로 센다) 그것을 견줄 대상으로 쓰고, 바뀌지 않으면 지금 기록을 그대로 쓴다(리드). 후보와 시도 33의 상관은 둘의 검증이 함께 있는 252일(2023-06-28~2024-07-08)로 잰다.

**상관을 재는 수익.** 이 절의 상관은 모두 **체결 씨앗 다섯의 평균인 날마다 수익**(초과수익)으로 잰다. 씨앗 하나의 수익은 체결의 우연이 섞여 상관이 낮게 나온다.

**같을 때와 경계.** 이 절의 모든 고르기에서 `m`이 같으면 S가 큰 것, S도 같으면 17.2의 차례가 앞선 것을 고른다. 경계(`m ≥ 0.5`, 상관 0.9와 0.7 등)는 **반올림하지 않은 값**으로 견준다.

### 17.2 첫 분기의 후보와 차례

**고르기 시도는 첫 분기에 많아야 다섯 번이다.** 시도 33을 새 자료로 다시 돌리면(17.1) 하나를 더 센다. 오류로 멈춘 실험을 같은 설정으로 다시 돌린 것은 이 상한에 넣지 않지만 시도로는 센다(11.7). 숙제와 에이전트의 실험은 이 상한 밖이다. 1~4는 결과와 관계없이 모두 돌린다(앞의 결과를 보고 다음을 고르면 고르는 길이 갈라진다). 5만 앞의 결과로 돌릴지 정하고, 그 조건도 여기서 정한다.

| 차례 | 이름 | 구조와 설정 | 예측 | 통계량 | 까닭 |
| --- | --- | --- | --- | --- | --- |
| 1 | L5 | `rank_linear_with_average`(`uses_market_trend` 거짓) | 5일 | 기본11 | 지금 쓰는 모델에서 학습 길이만 바꾼 것. 다른 후보를 읽는 바탕이다. 같은 자료에서 선형이 트리보다 순위 상관이 높았다(12.3의 측정 0.186 대 0.172). |
| 2 | B5 | `boosted_trees`, 12.3의 예의 값(깊이 2, `learning_rate` 0.03, `max_trees` 200, `min_rows_per_leaf` 1,000, `l2` 1, `row_share` 0.7, `feature_share` 0.8) | 5일 | 기본11 | 통계량끼리의 조합과 꺾인 관계(I43)를 배우는지 본다. 예의 값은 학습 구간 안에서만 잰 값이라 고르기 구간을 보지 않았다. 깊이 1은 같은 예측이 많아 쓰지 않는다(12.3). |
| 3 | L20 | L5와 같음 | 20일 | 기본11 | 정답이 길면 한 해 비용이 4분의 1이다(17.5). 같은 통계량이 긴 기간에도 맞는지 본다. |
| 4 | B20 | B5와 같음 | 20일 | 기본11 | 3과 같은 까닭 |
| 5 | B5M | B5에 장세 지표 둘을 더함: `market_volatility`(20일), `market_trend`(120일, 120일) | 5일 | 기본11 + 2 | 트리만 시장 지표를 종목 사이의 차이에 쓸 수 있고 보정과 함께 된다(14.5). 장세에 따라 알파의 쓰임이 바뀐다는 조사([Features.md 10절](Features.md#10-장세-지표))를 한 번만 시험한다. **조건: B5가 관문 1을 지났을 때만.** 바탕이 못 지나면 더한 것의 몫을 읽을 수 없다. |

- 시간: 1~5가 1~1.5시간이다. 트리가 선형보다 조금 길다(12.3에서 한 구간 4.2초 대 3.7초).
- **합친 예측(L5와 B5를 합친 것)은 첫 분기에 넣지 않는다.** 합친 것을 확인 구간에서 다시 내는 길이 아직 없고, 조건부라 고르는 길을 하나 더 연다.
- 작은 CNN과 지수 예측 모델은 첫 분기에 넣지 않는다. CNN은 2년 자료에 기대가 낮고(12.2), 지수 예측은 종목의 순위를 내지 않는다.
- 하이퍼파라미터를 고르기 구간의 결과로 바꾸지 않는다.

### 17.3 갈림: 무엇을 보고 확인에 올리고 그치나

고르기 구간의 값(관문 1: 검증 전체의 S, `m`, 그리고 후보끼리·시도 33과의 상관)만 본다. 확인 구간과 홀드아웃의 성적은 보지 않는다. **첫 분기의 확인은 많아야 둘, 5일에서 하나와 20일에서 하나다**(리드의 정함. 평가자의 모의에서 셋째는 하나라도 지날 확률을 6~11%p만 더하고, 확인은 모두 10번뿐이다).

1. **관문 1을 지난 것**(S > 0, `m ≥ 0.5`)만 남긴다.
2. **시도 33과 초과수익 상관 ≥ 0.9인 것을 먼저 뺀다**(사실상 같은 예측, 9.7). 무리로 묶기 전에 빼야, 시도 33과 같은 것(L5일 가능성이 높다)이 무리의 1등이 되어 다른 5일 후보까지 지우는 일이 없다. 빠진 것은 바탕으로만 쓴다.
3. **무리를 하나의 방법으로 거른다**: 남은 것 가운데 `m`이 가장 큰 것(같을 때는 17.1의 규칙)을 남기고, 그것과 상관 ≥ 0.7인 것을 모두 뺀다. 남은 것에서 되풀이한다.
   - 상관은 **초과수익의 상관**([3.6](Backtest.md#36-채택-전략과의-상관))으로 잰다. 예측의 순위 상관은 [compare_predictions](Backtest.md#611-예측-합치기)가 예측 대상이 다른 표(5일과 20일)를 거부하므로 모든 짝에 쓸 수 없다. 한 가지 값으로 견주기 위해 초과수익의 상관 하나만 쓴다.
4. 3에서 남은 것 가운데 **5일에서 `m`이 가장 큰 것 하나, 20일에서 `m`이 가장 큰 것 하나**를 확인에 올린다. 한쪽 기간에 남은 것이 없으면 확인은 하나다.
5. 둘은 차례로 돌리되 **앞의 확인 결과로 뒤의 것을 바꾸지 않는다.** 확인에 떨어진 것을 고친 것은 새 후보이고 이번 분기에 올리지 않는다.
6. **그침.** 1이나 2에서 남은 것이 없으면 이번 분기에는 확인을 쓰지 않는다. 같은 분기에 설정을 고쳐 다시 고르지 않는다(고르기 구간을 더 보는 것일 뿐이다). 다음 분기는 17.4대로 새 계획을 적는다.
7. 쓰지 않은 확인 자리는 다음 분기로 넘어가지 않는다.

### 17.4 다음 분기에 늘 지킬 것

**다음 분기의 계획은 이 절처럼 그 분기의 첫 시도 앞에 새로 적고 평가를 받는다.** 첫 분기의 결과에 따라 무엇을 돌릴지 여기서 미리 갈라 두지 않는다(갈림이 서로 어긋나 리드가 지웠다). 아래만 어느 분기에나 지킨다.

**새 후보로 세는 것.** 통계량, 구조, 설정값, 학습 길이, 예측 대상, 보정 가운데 하나라도 바뀌면 실험 ID가 달라 새 후보다. 합친 것은 구성 실험이 하나라도 다르면 새 후보다. 같은 후보(같은 ID)는 다시 확인하지 않는다(9.4).

| 늘 지킬 것 | 규칙 |
| --- | --- |
| 떨어진 후보 | 확인이나 잠근 시험(관문 4)에서 떨어졌거나, 보류·오류로 확인 장부를 쓴 후보는 다시 올리지 않고 다음 계획의 바탕으로도 쓰지 않는다. 고친 것은 새 후보로 처음부터 센다. |
| 한 분기의 상한 | 고르기 시도는 많아야 다섯(견줄 대상을 다시 돌리면 하나 더), 확인은 많아야 둘(기간마다 하나)이다. 리드가 바꾸지 않으면 그렇다. 쓰지 않은 자리는 넘어가지 않는다. |
| 통계량의 수 | 묶음은 **모두 16개까지**다. 2년 × 200종목이라도 서로 다른 5일 묶음이 약 100개뿐이라(12.2) 통계량을 늘릴수록 우연을 외운다. |
| 알파 | 이미 거른 것만 넣는다: [약한 알파 풀](#1312-두-단계-판정)에 든 알파(FDR q ≤ 0.2, 겹침 0.7 미만, 앞뒤 방향 같음). 풀은 공개 알파 카탈로그([13.10](#1310-숙제의-알파-후보))와 숙제의 변형이 [알파 검사](Experiments.md#54-알파-검사)를 지나 채운다. 에이전트의 카드도 먼저 풀에 들어야 하고 빨라야 다음 분기다(리드). **탐색의 자리(S72)**: 풀에 들지 못했지만 탐색으로 고른 알파(13.9)를 넣은 실험을 한 분기에 하나 둔다. 탐색이라고 적고, 시도의 상한과 관문은 같다. |
| 확인 구간 | 계획은 확인 구간과 홀드아웃의 값을 보고 정하지 않는다. 고르기 구간의 값과 확인 장부의 통과·떨어짐만 쓴다. |

- **섞는 값은 2층이 본다.** 1층은 예측 하나의 실력을 보는 곳이라 기간마다 `m`이 가장 큰 것을 올린다. 혼자서는 덜 좋아도 섞으면 나은 것은 2층의 심사([Portfolio.md 12절](Portfolio.md#12-2층의-합격-심사와-늘릴-전략))가 본다.
- **알파 하나를 후보로.** 강한 알파라도 그 하나로 순위를 매기는 실험을 따로 만들어야 1층 후보다(9.7). 이 계획에서는 만들지 않는다.
- **확인 구간을 본 알파.** 출처 연구의 표본이 2016~2019를 덮는 알파(예: 밤사이 수익률의 국내 연구)를 쓴 후보는 확인 장부에 그렇게 적고 관문 2의 통과를 약하게 읽는다(9.6). 기본11에도 밤사이 수익 20일 평균이 있어 첫 분기 후보 모두가 여기에 든다.
- 약한 알파 풀의 알파와 시도 33의 관문 1 값은 관문 1의 값을 내는 명령(17.6)이 생기면 리드가 준다. 다음 분기의 묶음은 그 뒤에 그 분기의 계획에서 정한다.

### 17.5 5일과 20일의 다름, 우리 계좌에서

| | 5일 | 20일 |
| --- | --- | --- |
| 몫의 수와 고르는 간격([Backtest.md 5.6](Backtest.md#56-몫으로-나눈-매매)) | 5몫, 날마다 한 몫 | 4몫, 5일마다 한 몫 |
| 다 바꿀 때의 한 해 비용(왕복 0.23%, 15.3) | 약 11.6% | 약 2.9% |
| 관문 5(비용 1.5배)에서 | 한 해 비용이 연 α의 90%쯤이라 민감하다(S 1.0·IC 0.03이 관문 4의 55%에서 54%) | 거의 떨어지지 않는다 |
| 확인 800일의 서로 겹치지 않는 정답 | 약 160 | 약 40. 관문 2의 힘이 작다(S 1.0·IC 0.03이 끝까지 35%, `null_scale` 1.49면 27%) |
| 1,000만 원에서 몫 하나의 한 종목 | 10만 원 | 12.5만 원 |
| 계좌에서 한 종목의 비중(한 몫만 고름) | 1% | 1.25% |

- **건너뛰기 0.5%.** 자금 배분은 목표와 지금의 차이가 계좌 금액의 0.5%보다 작으면 사고팔지 않는다([Allocation.md 4.2](Allocation.md#42-allocate)). 1층 혼자 굴리면 한 몫이 혼자 고른 종목도 1%(5일), 1.25%(20일)라 산다. 백테스트는 몫마다 따로 굴려 몫 안의 5%로 보므로 막히지 않는다(Backtest.md 5.6). 2층의 포트폴리오가 여럿이면 몫이 더 잘게 나뉘어 막히는 일이 생긴다(Portfolio.md 12.7). 그 일은 2층의 심사가 본다.
- **정수 주식.** 한 종목에 10만 원(5일)이면 주가 10만 원이 넘는 종목은 한 주도 살 수 없고, 평균으로 한 주 값의 절반쯤이 현금으로 남는다. 20일은 12.5만 원이라 조금 낫다. 연구 설정의 시작 현금이 1,000만 원과 다르면 백테스트가 이 몫을 덜 센다. 결과의 `cash_share`로 본다.
- **회전.** 20일 네 몫의 한 해 회전율(한쪽)은 가짜 시세에서 약 3.9배였다(Backtest.md 5.6). 5일은 날마다 한 몫이 다시 골라 그보다 몇 배 크다. 수수료에 최소 금액이 없어(Allocation.md 3.5) 비용은 금액에 비례한다.

### 17.6 통과할 기회, 시간, 모자란 것

**어림**(9.3의 표, 비용 1.5배, 다섯 관문 모두). 진짜 실력은 모르므로 두 경우로 적는다. 시도 33의 관문 1 값을 받으면 가까운 줄을 고른다.

| 후보 | 진짜 S 0.7·IC 0.03이면 | 진짜 S 1.0·IC 0.03이면 | 실력이 없으면 |
| --- | --- | --- | --- |
| 5일(L5, B5, B5M) | 30% | 54% | 0.13% |
| 20일(L20, B20) | 18.5%(`null_scale` 1.49면 더 낮음) | 35%(27%) | 0.27% |

- 5일 하나와 20일 하나를 확인할 때 하나라도 지날 확률은 평가자의 모의로 진짜 S 1.0이면 62~65%, S 0.7이면 40~43%다. 둘이 같은 기본11을 써서 함께 움직이므로 독립으로 셈한 값보다 낮다.
- 걸리는 시간: 고르기 1~1.5시간(17.2), 확인 하나에 약 1.5시간(예측 15~20분 × 셋 + 백테스트, 9.13), 둘이면 약 3시간. 잠근 시험은 사람이 고른 것만 한다.

**다음 분기 계획의 실마리.** 아래는 다음 분기의 계획을 적을 때 볼 것일 뿐이고 무엇을 돌릴지 정하지 않는다(17.4).

| 어디서 떨어졌나 | 실마리 |
| --- | --- |
| 관문 1에서 모두 | 지금의 묶음과 구조로는 고르기 구간에서도 모자란다. 묶음(풀의 알파)을 바꾸는 쪽을 본다. |
| 관문 2 | 확인 구간에서 버티지 못했다. 그 후보는 끝이다(17.4). |
| 관문 3(2020) | 확인할 저장 모델은 열린 구간의 마지막 504일(약 2022-06~2024-07)을 배워 2020년을 덮지 않으므로 잴 수 있다(9.2). 떨어지면 급락 국면에 약한 것이다. |
| 관문 4(잠근 시험) | 그 후보의 끝이다(17.4). |
| 관문 5(비용) | 비용에 민감하다. 같은 통계량의 20일 쪽이 실마리다(17.5). |
| 모두 지나지 못함 | 9.8대로 시도 33을 그 조건 안에서 그대로 쓰고, 어기면 현금이다. |

**모자란 것**(backtest에 맡김, 리드).

- **관문 1의 값을 내는 명령이 없다.** `m`과 그 `null_scale`을 내는 `choosing_gate`(experiments의 `acceptance`)를 부르는 곳이 없어, 시도 기록에서 관문 1의 통과를 바로 볼 수 없다. 17.3의 1을 하려면 시도(검증 전체의 날마다 수익과 IC)로 `m`, `null_scale`, S를 내는 명령이 필요하다.
- **초과수익의 상관을 짝마다 내는 길.** 17.3의 2·3은 후보끼리, 후보와 시도 33의 초과수익 상관(함께 있는 날)을 쓴다. 같은 명령이 짝마다 내면 된다.
- 그 밖의 후보는 지금 있는 구조, 통계량, 보정, 합치기로 적을 수 있다.
