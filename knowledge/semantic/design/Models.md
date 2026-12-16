# 투자 모델 설계

이 문서는 엔진이 갈아 끼우는 투자 모델(예측 모델과 매매 정책)의 입출력 명세와, 모델마다 붙는 설명서의 타입과 파일 형식의 상세 설계다. 모듈 구조, 공개 심볼과 그 동작, 아직 정하지 않은 것, 테스트를 정한다. 모델이 쓰는 시장·종목·봉 타입은 [외부 연결 설계의 공통 시장 타입](Connectors.md#3-공통-시장-타입)에, 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 투자 모델은 둘로 나눈다. 예측 모델 `PredictionModel`은 통계량을 받아 종목별 예측값과 확신도를 내고, 매매 정책 `TradingPolicy`는 통계량과 예측을 받아 종목별 목표 비중을 낸다. 둘을 나눠 같은 예측 모델에 다른 정책을, 같은 정책에 다른 예측 모델을 붙일 수 있게 한다.
- 다른 코드는 추상 클래스와 이 문서의 값 타입만 안다. 실제 모델(기본 제공 모델)은 M2에서 이 클래스를 상속해 만든다. 나중에 모델을 사고파는 플랫폼으로 넓혀도 모델은 설명서와 이 두 클래스로만 드러나므로 설계를 바꾸지 않아도 된다.
- 목표 비중은 주문이 아니다. 목표 비중은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로 자금 배분과 위험 관리를 거쳐서만 주문이 된다. 그래서 모델은 증권사와 LLM과 키에 닿지 않는다. `roboframework.models`는 `roboframework.market`과 표준 라이브러리만 가져오고, `roboframework.broker`와 `roboframework.llm`을 가져오지 않는다.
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
- `decide`는 정책이 돌려준 종목·통화별 현금 `float` 비중을 다음처럼 바꾼다. 허용 오차는 0.000001, 자릿수는 소수 넷째 자리(0.0001)다.
  1. 값마다 `require_real`로 검사한다(`Decimal`, `bool`, `nan`, `inf`는 `ModelError`).
  2. 허용 오차보다 큰 음수(-0.000001 미만)가 있거나, 합(`math.fsum`)이 1에서 허용 오차보다 많이 벗어나면 `ModelError`다. 허용 오차 안의 작은 음수는 수치 오차로 보고 0으로 맞춘다.
  3. 정책 설명서의 기준 통화(`base_currency`, [6.2](#62-modelmanifest))의 현금을 뺀 모든 칸(종목과 다른 통화의 현금)을 `Decimal(w)`(값을 그대로 옮긴다)로 바꿔 `quantize(Decimal("0.0001"), rounding=ROUND_DOWN)`으로 넷째 자리에서 내린다. 가장 가까운 값으로 반올림하면 올라간 칸과 내려간 칸이 섞여 합이 정확히 1이 되지 않기 때문이다.
  4. 기준 통화의 현금 비중은 `Decimal(1)`에서 3의 합을 뺀 값으로 한다. 정책이 돌려준 기준 통화의 값은 2의 검사에만 쓰고 이 값으로 바뀌며, 돌려준 매핑에 기준 통화가 없으면 더한다. 내리면 칸마다 원래 값 이하이므로 내려서 빠진 몫이 모두 기준 통화 현금에 모여 합이 정확히 1이 된다. 모이는 양은 많아야 내린 칸 수 × 0.0001이다.
  5. 결과로 `TargetWeights`를 만든다. 검사를 어기면 `ModelError`다.
- 모델은 금액과 수량을 다루지 않는다. 계좌 금액, 현재 보유 수량, 주문 단위는 자금 배분과 위험 관리의 일이다.

## 2. 패키지 구조

```text
src/roboframework/models/
├── __init__.py        # 공개 심볼을 다시 내보냄
├── _checks.py         # 모델 패키지 안에서 함께 쓰는 값 검사 함수
├── values.py          # 통계량, 예측, 목표 비중
├── base.py            # PredictionModel, TradingPolicy, ModelError
├── manifest.py        # 설명서 타입
└── manifest_json.py   # 설명서를 JSON 파일로 쓰고 읽기
```

- 패키지 루트 [roboframework.models](../../../src/roboframework/models/__init__.py)가 `values`, `base`, `manifest`, `manifest_json`의 공개 심볼을 다시 내보내므로 `from roboframework.models import PredictionModel`처럼 가져온다. `_checks`는 내보내지 않는다.
- 기본 제공 모델(M2)은 이 패키지 아래에 하위 모듈이나 하위 패키지로 더한다.

## 3. 값 검사

[roboframework.models._checks](../../../src/roboframework/models/_checks.py)는 모델 패키지의 값 타입이 함께 쓰는 검사 함수를 둔다. `name`은 오류 메시지에 넣을 필드 이름이다. 시각과 `Decimal`과 식별자 문자열은 [공통 시장 타입의 검사 함수](Connectors.md#31-값-검사-함수)(`require_aware`, `require_decimal`, `require_text`)를 그대로 쓴다.

- [require_real](../../../src/roboframework/models/_checks.py#require_real)`(value: object, name: str) -> float`: `int`나 `float`가 아니면(`bool`, `Decimal` 포함) `TypeError`, 유한하지 않으면(`nan`, `inf`) `ValueError`를 낸다. 통과하면 `float`로 바꿔 돌려준다. JSON에서 읽은 `1`처럼 정수로 적힌 값도 받기 위해 `int`를 받는다. `Decimal`은 받지 않아 [1.1](#11-부동소수점과-decimal의-경계)의 경계가 흐려지지 않게 한다.
- [require_name](../../../src/roboframework/models/_checks.py#require_name)`(value: object, name: str) -> str`: 문자열이 아니면 `TypeError`, 소문자로 시작하고 소문자·숫자·`_`만 있는 이름(`^[a-z][a-z0-9_]*$`)이 아니면 `ValueError`를 낸다. 통계량, 예측 대상, 성과 지표의 이름에 쓴다. 이 이름은 JSON 키와 데이터 열 이름이 되므로 모양을 좁혀 둔다.
- [to_tuple](../../../src/roboframework/models/_checks.py#to_tuple)`(value: object, name: str) -> tuple`: 문자열·바이트이거나 반복할 수 없는 값이면 `TypeError`를 내고, 아니면 튜플로 바꿔 돌려준다. 항목의 타입은 부르는 쪽이 검사한다. 리스트나 집합을 받아도 바꿀 수 없는 값으로 담기 위해 쓴다.

## 4. 입출력 값

[roboframework.models.values](../../../src/roboframework/models/values.py)에 있다. 매핑을 담는 필드는 받은 매핑을 복사해 읽기 전용 매핑(`types.MappingProxyType`)으로 담는다. 그래서 만든 뒤 바깥에서 원본을 고쳐도 값이 바뀌지 않는다. 매핑을 담은 값은 비교(`==`)는 되지만 해시할 수 없다.

- [Observation](../../../src/roboframework/models/values.py#Observation)은 한 시각의 통계량 묶음이다. 두 모델이 받는 입력이다.
  - 필드: `as_of: datetime`(통계량이 기준으로 삼은 시각, 시간대 있음), `features: Mapping[Instrument, Mapping[str, float]]`(종목별 통계량 이름과 값).
  - `features`가 매핑이 아니거나, 키가 `Instrument`가 아니거나, 종목별 값이 매핑이 아니면 `TypeError`. 통계량 이름은 `require_name`, 값은 `require_real`로 검사해 `float`로 담는다.
  - 종목이 하나도 없으면 `ValueError`. 종목마다 통계량 이름의 집합이 달라도 된다. 모델이 요구하는 통계량이 있는지는 모델의 공개 메서드가 설명서로 검사한다([5.2](#52-입력-검사)).
  - `as_of` 시점까지의 데이터만으로 만든 통계량이어야 한다. 이것을 지키는 것은 통계량을 만드는 쪽의 일이다.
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
  - `decide`는 [1.1](#11-부동소수점과-decimal의-경계)의 규칙으로 값을 `Decimal`로 바꾸고, 키가 `Currency`인 항목을 `cash`로, 나머지를 `weights`로 나눠 `TargetWeights(as_of=observation.as_of, weights=…, cash=…)`로 묶어 돌려준다. 기준 통화는 설명서의 `base_currency`다.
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
| `base_currency` | `Currency \| None` | 기준 통화. 매매 정책에만 있고, `decide`가 비중을 `Decimal`로 바꿀 때 내려서 빠진 몫을 받는 현금 통화다([1.1](#11-부동소수점과-decimal의-경계)). 매매 정책인데 `None`이거나 예측 모델인데 `None`이 아니면 `ValueError`, `Currency`도 `None`도 아니면 `TypeError`. 기본값 `None` |
| `markets` | `frozenset[Market]` | 대상 시장. 비면 `ValueError`. |
| `asset_classes` | `frozenset[AssetClass]` | 대상 자산 종류. 비면 `ValueError`. |
| `holding_period` | `HoldingPeriod` | 보유 주기 |
| `data` | `tuple[DataRequirement, ...]` | 필요한 데이터. 같은 시장과 봉 주기가 두 번 나오면 `ValueError`. 비어도 된다. 대상 시장 밖의 데이터(예: 국내 종목을 예측하려고 미국 지수를 봄)도 적을 수 있다. |
| `training_period` | `Period \| None` | 학습 기간. 학습하지 않는 모델(규칙으로 된 정책)은 `None`. 기본값 `None` |
| `evaluations` | `tuple[Evaluation, ...]` | 성과 기록. 기본값 `()` |
| `description` | `str` | 사람이 읽는 설명. 비어도 된다. 기본값 `""` |

- 순서열과 집합 필드는 [to_tuple](#3-값-검사)로 받아 튜플이나 `frozenset`으로 바꿔 담으므로 리스트를 줘도 된다. 항목의 타입이 틀리면 `TypeError`다.
- 출력 형식은 종류가 정한다. 예측 모델은 `Forecast`(종목별 `float` 예측값과 0~1 확신도)를, 매매 정책은 `TargetWeights`(종목별·통화별 현금 `Decimal` 비중)를 낸다. 그래서 입출력 형식은 `kind`, `features`, `prediction_name`과 정책의 `base_currency`로 모두 적힌다.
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
  "format_version": 2,
  "name": "momentum-kr",
  "version": "1.0.0",
  "kind": "prediction",
  "description": "",
  "features": ["return_20d", "volume_ratio_5d"],
  "prediction_name": "forward_return_5d",
  "base_currency": null,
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

- `format`은 늘 `"roboframework.model-manifest"`이고 `format_version`은 지금 `2`다. 형식을 바꾸면 `format_version`을 올리고 읽는 함수가 옛 판을 어떻게 다룰지 이 절에 정한다.
  - 판 2는 판 1에 `base_currency`를 더했다. 판 1은 매매 정책의 기준 통화를 담지 못하고, 개발 중(M1)의 형식이라 밖에 내보낸 파일이 없으므로 읽지 않는다(`ManifestFormatError`).
- 열거형은 값 문자열(`Market`은 `"KR"`, `AssetClass`는 `"stock"`, `BarInterval`은 `"1d"` 등)로 적는다. 집합 필드(`markets`, `asset_classes`)는 값 문자열의 사전 순으로 적는다. 같은 설명서는 늘 같은 바이트로 써져 차이를 비교하기 쉽게 하기 위해서다.
- 시각은 오프셋이 있는 ISO 8601 문자열(`datetime.isoformat()`)이다. 오프셋만 남고 시간대 이름(`Asia/Seoul`)은 남지 않지만, 시간대가 있는 `datetime`은 같은 순간이면 같다고 비교되므로 읽은 설명서는 쓴 설명서와 같다.
- 보유 주기는 초 단위 정수(`minimum_seconds`, `maximum_seconds`)다. JSON에 기간 타입이 없고, ISO 8601 기간 문자열은 표준 라이브러리로 읽지 못하기 때문이다.
- `base_currency`는 통화 값 문자열(`"KRW"`, `"USD"`)이고, 예측 모델이면 `null`이다. `training_period`가 없으면 `null`이다. 객체의 키 순서는 위 예시와 같고, 들여쓰기는 2칸, 한글은 그대로(`ensure_ascii=False`) 쓰고 파일 끝에 줄바꿈 하나를 둔다.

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
| 내려서 빠진 몫은 정책 설명서의 기준 통화(`base_currency`) 현금에 더한다([1.1](#11-부동소수점과-decimal의-경계), [6.2](#62-modelmanifest)). | 가장 큰 칸이나 가장 많이 내려간 칸에 더함(최대 나머지 방식), 통화를 고정(예: 늘 원화) | 남는 몫은 많아야 칸 수 × 0.0001로 작아, 현금에 두는 것이 위험을 늘리지 않는 쪽이다. 어느 통화로 둘지는 정책마다 다르므로(미국 주식만 다루는 정책은 달러) 설명서에 적어 코드를 실행하지 않고도 알 수 있게 한다. 종목에 더하면 결과가 값의 순서나 동점 처리에 따라 달라진다. |
| 허용 오차는 0.000001이다. 합이 1에서 이보다 많이 벗어나거나 이보다 큰 음수가 있으면 `ModelError`이고, 이 안의 음수는 0으로 맞춘다([1.1](#11-부동소수점과-decimal의-경계)). | 오차를 받지 않음(합이 `float`로 정확히 1), 큰 허용 오차(예: 0.001)나 합을 1로 다시 나눠 맞춤 | softmax의 `float` 합은 칸이 많아도 1에서 10⁻¹² 아래로만 벗어나므로 넉넉하다. 오차를 받지 않으면 맞는 정책도 실패한다. 허용 오차가 크거나 다시 나눠 맞추면 합이 틀린 정책의 잘못이 드러나지 않고 조용히 고쳐진다. 0.000001은 자릿수 단위(0.0001)보다 충분히 작아, 내린 칸의 합이 1을 넘어 기준 통화 현금이 음수가 되는 일이 사실상 없다(넘으면 `TargetWeights`의 검사에서 `ModelError`). |
| 자릿수는 소수 넷째 자리(0.0001, 1bp)이고 내린다(`ROUND_DOWN`)([1.1](#11-부동소수점과-decimal의-경계)). | 더 많은 자릿수(예: 여섯째 자리), 가장 가까운 값으로 반올림 | 1bp는 자금 배분이 주문 수량을 정할 때 무시할 만한 크기이고 사람이 읽기 쉽다. 내리면 칸마다 원래 값 이하라 합이 1을 넘지 않고, 반올림하면 합이 1을 넘거나 모자랄 수 있다. 자릿수를 늘려도 되지만, 기준 통화에 모이는 양이 줄어드는 것 말고 얻는 것이 없다. |
| 매수만 허용하고 현금은 통화별 항목으로 적는다. 종목 비중과 통화별 현금 비중은 모두 0 이상 1 이하이고, 모두 더하면 정확히 1이다(레버리지 없음). 하락에 거는 일은 인버스 ETF 같은 종목을 매수하는 것으로 한다([4. 입출력 값](#4-입출력-값)). | 음수 비중으로 매도 포지션 허용(비중마다 -1 이상 1 이하, 절댓값의 합이 1 이하), 종목 비중의 합을 1 이하로 두고 나머지를 통화 구분 없는 현금으로 봄, 레버리지 허용(합이 1 초과) | 사용자가 검토 대기 R1에서 매수만 허용하기로, E64에서 현금을 무위험 자산 하나로 보고 원화와 달러 현금을 따로 적기로 골랐다. 국내 개인 투자자의 공매도는 주식 차입과 담보 등 제약이 커서 매도 포지션을 정책의 목표로 두기 어렵고, 매수만으로도 인버스 ETF로 하락에 걸 수 있다. 현금을 통화별 항목으로 적으면 정책이 어느 통화로 현금을 들고 있을지를 직접 정하고, 합을 정확히 1로 맞춰 빠진 몫이 어디로 갔는지 드러난다. 레버리지와 한도는 자금 배분과 위험 관리가 정하게 해, 위험 관리가 막지 못한 레버리지가 정책에서 생기지 않게 한다. |
| 예측 모델과 매매 정책을 나누고, 둘 사이를 `prediction_name`으로 맞춰 본다([5.4](#54-tradingpolicy)). | 모델 하나가 통계량에서 목표 비중까지 냄, 예측 대상을 자유 문장으로 설명 | 같은 예측 모델에 다른 정책을, 같은 정책에 다른 예측 모델을 붙일 수 있다. 이름이 같은지로 맞지 않는 짝을 코드가 자동으로 막는다. |
| 구현 안에서 난 예외는 모두 `ModelError`로 감싼다(원래 예외는 `__cause__`)([5.1](#51-modelerror)). | 외부 연결처럼 예외를 그대로 내고 구현이 기본 예외로 감싸게 함 | 모델 코드는 사용자나 에이전트가 만든 것일 수 있어 구현이 감싸기를 지킨다고 믿을 수 없다. 부르는 쪽은 모델이 무엇이든 예외 하나로 실패를 다룬다. |
| 성과 기록의 구간 규칙: `TRAINING`은 학습 기간 안, `VALIDATION`·`HOLDOUT`·`PAPER`는 학습 기간과 겹치지 않음, `HOLDOUT`은 `VALIDATION`과도 겹치지 않음. 실전에 올릴지 판단하는 일은 설명서 밖에 둔다([6.2](#62-modelmanifest)). | 구간 종류만 적고 겹침은 검사하지 않음, 통과 여부를 설명서에 적음 | 진화가 본 구간이나 학습 구간이 진화가 볼 수 없는 검증 구간에 섞이면 검증이 뜻을 잃으므로, 설명서를 만들 때 막는다. 통과 기준은 실전에 올리는 구성 요소가 정할 일이라 설명서는 기록만 나눠 담는다. |
| 이름 형식: 모델 이름은 `^[a-z0-9][a-z0-9_-]*$`, 버전은 `MAJOR.MINOR.PATCH` 정수 셋, 통계량·예측 대상·지표 이름은 `^[a-z][a-z0-9_]*$`다([3. 값 검사](#3-값-검사), [6.2](#62-modelmanifest)). | 아무 비지 않은 문자열, 버전을 자유 문자열이나 정수 하나로 | 모델 이름은 파일·폴더 이름에, 통계량과 지표 이름은 JSON 키와 데이터 열 이름에 그대로 쓰므로 모양을 좁힌다. 정해진 버전 형식은 입출력 형식이 바뀐 것을 `MAJOR`로 알리고 버전끼리 비교할 수 있게 한다. |

아직 정하지 않은 것이다.

- 통계량 이름의 목록(어떤 이름이 어떻게 계산되는지)은 통계량을 만드는 작업(M2)에서 정한다. 지금은 설명서와 통계량 묶음의 이름이 같은지만 본다.
- 모델의 학습 방법, 학습한 가중치를 저장하고 불러오는 방법은 학습 구성 요소와 기본 제공 모델을 만드는 작업(M2)에서 정한다. 이 문서의 추상 클래스는 학습된 모델의 추론만 정한다.
- 성과 지표의 이름과 계산 방법은 백테스트 작업에서 정한다.
- 격리 실행 방식이 정해지면, 격리 경계를 넘는 값(통계량, 예측, 목표 비중)의 직렬화 형식을 정한다.

## 9. 테스트

단위 테스트는 [엔진 설계의 테스트](Engine.md#4-테스트) 배치를 따라 `tests/unit/roboframework/models/` 아래에 둔다. 추상 클래스는 테스트 파일 안의 가짜 구현으로 약속(입력 검사, 결과 검사, 예외 감싸기)을 확인한다. 파일 쓰기와 읽기는 pytest의 임시 폴더에서 한다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [models/conftest](../../../tests/unit/roboframework/models/conftest.py) | 여러 테스트 모듈이 함께 쓰는 준비물: 국내·미국 종목, 기준 시각, 일부 필드만 바꾼 설명서를 만드는 함수 |
| [models/test_checks](../../../tests/unit/roboframework/models/test_checks.py) | [3. 값 검사](#3-값-검사): 실수, 이름, 튜플 바꾸기 |
| [models/test_values](../../../tests/unit/roboframework/models/test_values.py) | [4. 입출력 값](#4-입출력-값): 통계량 묶음, 예측, 예측 묶음, 목표 비중의 검사와 읽기 전용 복사 |
| [models/test_base](../../../tests/unit/roboframework/models/test_base.py) | [5. 추상 클래스](#5-추상-클래스): 설명서와 통계량 검사, 예측과 결정의 결과 검사, 정책의 `float` 비중을 합이 정확히 1인 `Decimal` 비중으로 바꾸기(기준 통화를 더함, 허용 오차 밖의 합과 음수는 `ModelError`), 예외 감싸기, 증권사·LLM 패키지를 가져오지 않음 |
| [models/test_manifest](../../../tests/unit/roboframework/models/test_manifest.py) | [6. 설명서](#6-설명서): 기간, 보유 주기, 필요 데이터, 성과 기록, 설명서 필드 검사(정책에만 있는 기준 통화 포함)와 성과 기록의 구간 규칙 |
| [models/test_manifest_json](../../../tests/unit/roboframework/models/test_manifest_json.py) | [7. 설명서 파일](#7-설명서-파일): 쓰고 읽어 같은 설명서가 됨, 정해진 바이트, 형식 오류 |
