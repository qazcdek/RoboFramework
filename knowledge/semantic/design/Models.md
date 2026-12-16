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
└── top_equal.py       # 기본 제공 매매 정책 TopEqualWeightPolicy
```

- 패키지 루트 [roboframework.models](../../../src/roboframework/models/__init__.py)가 `_checks`와 `_ranks`를 뺀 모듈의 공개 심볼을 다시 내보내므로 `from roboframework.models import PredictionModel`처럼 가져온다. 학습 함수 안에서만 쓰는 `fit_coefficients`도 내보내지 않는다.
- 기본 제공 모델은 [10. 기본 제공 모델](#10-기본-제공-모델)에 있다.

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

- 종목군 평균과의 차이인 예측값으로 무위험 자산보다 기대수익이 높은 종목을 가리는 방법([10.6](#106-topequalweightpolicy)).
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
| [models/test_top_equal](../../../tests/unit/roboframework/models/test_top_equal.py) | [10.6 TopEqualWeightPolicy](#106-topequalweightpolicy): 종목 수 1·3·7·20의 정확한 비중, 종목이 모자란 날, 0 이하인 예측을 뺌, 동점, 확신도를 보지 않음, 다른 예측 거부, 설명서 |
| [models/test_model_folder](../../../tests/unit/roboframework/models/test_model_folder.py) | [10.5 저장](#105-저장): 읽은 모델의 같은 예측, 쓰다가 멈춤, 덮어쓰기 거부, 깨졌거나 설명서와 맞지 않는 파일, 두 파일의 값과 바이트를 하나씩 바꿔 보기 |

## 10. 기본 제공 모델

중기 모멘텀 전략에 쓰는 예측 모델 하나(선형 회귀)와 매매 정책 하나(상위 종목을 같은 비중으로 사기)다. 통계량, 종목군, 예측 대상은 [통계량 설계](Features.md)가 정한다. 목적은 돈을 버는 것보다 학습부터 추론까지 제대로 도는지 확인하는 것이라, 사람이 읽고 이해할 수 있는 가장 단순한 것으로 둔다.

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

[train_rank_linear_model](../../../src/roboframework/models/training.py#train_rank_linear_model)`(trading_days: Sequence[date], series: Mapping[Instrument, DailySeries], *, start: date, end: date, version: str) -> RankLinearModel`

- `start`와 `end`는 학습 기간의 첫날과 마지막 날(양 끝 포함)이다. [walk_forward](Backtest.md#62-워크포워드)의 `training_start`, `training_end`를 그대로 넣는다.
- **`end` 뒤의 자료는 학습에 들어가지 않는다.** 통계량을 재는 날은 `start`부터, 20거래일 뒤가 `end`를 넘지 않는 날까지다. 그래서 마지막 20거래일은 정답으로만 쓴다. `start` 앞의 시세는 통계량을 계산하는 데만 쓴다.
- 계수는 [fit_coefficients](../../../src/roboframework/models/training.py#fit_coefficients)`(features, targets) -> dict[str, float]`가 최소제곱으로 구한다. `compute_features`와 `compute_future_excess_returns`의 결과를 받아, 모든 날 모든 종목을 같은 무게로 놓고 예측과 정답의 차이를 제곱한 합이 가장 작은 계수를 정규방정식으로 푼다. 식으로 바로 풀고 무작위가 없으므로 같은 입력이면 같은 계수가 나온다. 정규화 같은 조절값도 없다.
- 이웃한 날의 정답은 19거래일이 겹친다. 그래서 자료의 수만큼 독립된 증거가 있는 것이 아니며, 계수의 유의성은 계산하지 않는다.
- 설명서는 이렇게 채운다: `name`은 `momentum-<시장 소문자>`(`momentum-kr`), `version`은 인자, `features`는 `FEATURE_NAMES`, `prediction_name`은 `PREDICTION_NAME`, 자산 종류는 주식, 필요한 데이터는 일봉 `FEATURE_WINDOW`개, 보유 주기는 최소와 최대가 모두 28일(20거래일을 한 주 5거래일로 바꾼 달력 날짜), `training_period`는 `start` 0시부터 `end` 다음 날 0시까지(시장 시간대)다. 성과 기록에 학습 구간의 `mean_rank_correlation`과 `day_count`를 넣고, 순위 상관을 잴 수 있는 날이 없으면 비운다.
- 다시 학습하면 부르는 쪽이 새 `version`을 준다. [홀드아웃 평가](Backtest.md#7-홀드아웃-잠금)가 버전마다 한 번이기 때문이다.
- `start`나 `end`가 거래일이 아니거나, `start`가 `end`보다 늦거나, 정답이 있는 종목군이 하루도 없거나, 계수를 하나로 정할 수 없으면(모든 종목의 통계량이 같거나 두 통계량의 순위가 늘 같음) `ValueError`다. 타입이 틀리면 `TypeError`다.

### 10.4 순위 상관

[measure_rank_correlation](../../../src/roboframework/models/training.py#measure_rank_correlation)`(model: PredictionModel, trading_days, series, *, start: date, end: date) -> RankCorrelation`은 날마다 종목군의 예측 순위와 실제 예측 대상의 순위가 얼마나 같은지(스피어만 상관, [rank_correlation](../../../src/roboframework/models/_ranks.py#rank_correlation)) 잰다. 1이면 순서가 똑같고, 0이면 관계가 없고, −1이면 거꾸로다.

- 학습 기간과 검증 기간에 똑같이 쓴다. `start`와 `end`의 뜻은 학습과 같아 `end` 뒤의 자료를 쓰지 않는다. 학습 기간의 값은 실제보다 좋게 나오므로 판단은 검증 기간의 값으로 한다.
- [RankCorrelation](../../../src/roboframework/models/training.py#RankCorrelation): `daily`(날짜별 상관, 읽기 전용), `undefined_days`(예측이나 정답이 모두 같거나 종목이 하나뿐이라 잴 수 없던 날), `mean`(`daily`의 단순 평균, 없으면 `None`).
- 모델에 넣는 `Observation`의 `as_of`는 그날 20시 30분(시장 시간대)이다. [백테스트의 as_of](Backtest.md#43-pastmarketdata)와 같다.
- 종목군이 빈 날(자료의 처음 약 6개월)은 어느 쪽에도 없다. 기간 안에 종목군이 있는 날이 하나도 없으면 `ValueError`다.
- 모델의 `prediction_name`이 `PREDICTION_NAME`과 다르거나 모델이 종목군의 일부만 예측하면 `ValueError`다. 자신 있는 종목만 골라 값이 좋아 보이는 일을 막는다. 기간의 오류는 학습과 같다.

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

- 둘 다 UTF-8 JSON이라 코드를 실행하지 않고 사람이 읽을 수 있다. 계수는 `float`를 그대로 되살리는 가장 짧은 십진수로 적으므로 읽은 모델의 예측은 저장 전과 똑같다.
- **체크섬**: `sha256`은 `manifest.json`의 바이트 전체에, 자기 값 자리를 `0` 64개로 둔 `coefficients.json`의 바이트 전체를 이어 붙인 것의 SHA-256이다. 자기 자신은 덮을 수 없어 그 자리만 0으로 두고 계산한다. 그래서 설명서의 학습 기간이나 버전이든 계수의 숫자든 공백이든, 두 파일에서 한 바이트만 달라져도 읽을 때 드러난다. 다른 모델의 설명서와 섞인 폴더도 드러난다.
  - 실수로 고쳤거나 디스크에서 손상된 것을 알아내기 위한 것이다. 파일을 고치고 체크섬까지 다시 계산해 넣는 사람은 막지 못한다. 그것을 막으려면 비밀 키로 하는 서명이 필요하다.
  - 줄바꿈이나 들여쓰기를 바꾸는 도구(편집기의 자동 정리 등)를 거친 파일도 읽지 못한다.
- [save_model](../../../src/roboframework/models/model_folder.py#save_model)`(model: RankLinearModel, folder: str | os.PathLike[str]) -> None`: 같은 상위 폴더에 이름이 `.`으로 시작하는 임시 폴더를 만들어 두 파일을 다 쓴 뒤 이름을 바꾼다. 쓰다가 멈추면 `folder`는 생기지 않는다. 상위 폴더가 없으면 만든다.
  - `folder`가 이미 있으면 `FileExistsError`다. 저장한 모델은 고치지 않고 새 버전으로 둔다. 평가한 모델과 실제로 쓰는 모델이 달라지지 않게 하기 위해서다.
  - 권하는 위치는 `<데이터 폴더>/models/<이름>/<버전>/`이다. 위치는 부르는 쪽이 정한다.
- [load_model](../../../src/roboframework/models/model_folder.py#load_model)`(folder) -> RankLinearModel`: 내용이 형식에 맞지 않거나, 모르는 키가 있거나, 이름·버전·통계량이 설명서와 다르거나, 체크섬이 맞지 않으면 [ModelFileError](../../../src/roboframework/models/model_folder.py#ModelFileError)(`ValueError`의 하위 예외)다. 설명서의 형식 오류도 이것으로 감싼다. 폴더나 파일이 없으면 `FileNotFoundError` 등 `OSError`를 그대로 낸다.

### 10.6 TopEqualWeightPolicy

[TopEqualWeightPolicy](../../../src/roboframework/models/top_equal.py#TopEqualWeightPolicy)`(*, count: int = 20)`는 예측값이 0보다 큰 종목 가운데 높은 `count`개를 같은 비중으로 사는 `TradingPolicy`다.

- **예측값이 0보다 큰 종목만 산다.** 0과 음수는 뺀다. 남은 종목에서 예측값이 큰 순서로 `count`개를 골라 `1 ÷ count`씩 준다. 예측값이 같으면 종목 코드가 앞선 종목이 먼저다.
- 0보다 큰 예측이 `count`개보다 적으면 그 종목들에 `1 ÷ count`씩만 주고 나머지는 원화 현금이다. 남은 종목에 몰아 주지 않는다. 종목이 적은 날 한 종목의 비중이 커지지 않게 하기 위해서다. 예측이 없거나 모두 0 이하이면 모두 원화 현금이다.
- 이 조건의 뜻은 무위험 자산보다 기대수익이 높은 것만 사는 것이지만, **지금 예측값으로는 그 뜻이 되지 않는다.** 예측값은 종목군 평균 수익률과의 차이([예측 대상](Features.md#5-예측-대상))라서, 0보다 크다는 것은 "종목군 평균보다 나은 종목"이라는 뜻이지 "무위험 자산보다 나은 종목"이라는 뜻이 아니다.
  - 시장 전체가 내릴 것 같은 때에도 평균보다 덜 내릴 종목은 0보다 커서 산다.
  - [RankLinearModel](#102-ranklinearmodel)의 예측값은 종목군 평균이 늘 0이다. 그래서 종목의 예측값이 모두 같지 않으면 0보다 큰 종목이 늘 있고, 종목군이 200개면 보통 `count`개가 다 찬다. 이 조건만으로 현금이 늘어나는 일은 드물다.
  - 그 차이를 메우는 방법은 아직 정하지 않았다([8](#8-잠정-결정과-아직-정하지-않은-것)).
- **확신도는 보지 않는다.** 종목을 거르지도 비중에 곱하지도 않는다. 지금 모델의 확신도는 [재지 않았다는 표시](#102-ranklinearmodel)다.
- 1/3처럼 나누어떨어지지 않는 비중은 공개 메서드 `decide`가 [1.1](#11-부동소수점과-decimal의-경계)대로 내리고 잘린 몫을 원화 현금에 둔다. `count`가 3이면 종목마다 0.333333, 현금 0.000001이다.
- 지금 보유한 종목과 전날의 결정은 보지 않는다. 언제 다시 고르는지(주기)는 정책이 아니라 정책을 부르는 쪽이 정한다.
- `count`가 정수가 아니면 `TypeError`(`bool`도), 1보다 작으면 `ValueError`다. `count` 속성으로 읽는다.
- 설명서: `name`은 `top-<count>-equal-weight-kr`(기본 `top-20-equal-weight-kr`), `version`은 `1.0.0`, `features`와 필요한 데이터는 비어 있고, `prediction_name`은 `PREDICTION_NAME`, 시장은 국내, 자산 종류는 주식, 보유 주기는 [학습](#103-학습)과 같은 28일이다. 다른 대상의 예측은 [decide](#54-tradingpolicy)가 `ValueError`로 거부한다. 종목 수가 다르면 다른 정책이므로 이름에 넣는다.
- 학습하는 것이 없어 저장하지 않는다. `count`만 있으면 똑같이 다시 만들 수 있다.

### 10.7 정한 것과 다른 선택지

| 결정 | 다른 선택지 | 고른 이유 |
| --- | --- | --- |
| 통계량은 그날 종목군 안의 순위로 바꾼다. | 평균을 빼고 표준편차로 나눔(거래대금은 로그) | 튄 값에 흔들리지 않고 통계량마다 다른 처리가 필요 없으며 계수를 바로 읽을 수 있다. 1등이 2등보다 얼마나 앞서는지는 잃는다. |
| 확신도는 0.5로 고정한다. | 1로 고정, 예측값의 크기나 순위 상관으로 계산 | 1은 완전히 믿는다는 뜻이고, 계산한 값은 종목별 정확도를 재지 않고 그럴듯한 숫자를 만드는 것이다. |
| 매매 정책은 예측값이 0보다 큰 종목만 산다. | 음수여도 순위에 들면 삼 | 사용자가 골랐다(E261). 지금 예측값으로는 "평균보다 나은 종목"이라는 뜻에 그친다([10.6](#106-topequalweightpolicy)). |
| 폴더에 JSON 파일 둘로 저장한다. | 한 파일, Parquet, pickle | 설명서를 다른 모델과 같은 파일로 읽을 수 있다. 숫자 넷이라 Parquet은 과하고, pickle은 읽을 때 코드를 실행한다. |
| 체크섬은 `coefficients.json` 안에 두고 두 파일의 바이트를 함께 덮는다. | 체크섬 파일을 따로 둠, 파일마다 체크섬, 값만 골라 덮음 | 파일이 둘로 남고, 설명서와 계수가 한 쌍인지도 함께 확인한다. 바이트를 그대로 덮으면 무엇이 빠졌는지 따질 것이 없다. |
| 저장한 모델은 덮어쓰지 않는다. | 덮어쓰기 | 한 버전이 늘 같은 모델이어야 홀드아웃 평가의 기록이 뜻을 갖는다. |
