# 위험 관리 설계

이 문서는 주문 직전에 주문을 막는 위험 관리 단계 `roboframework.risk`의 상세 설계다. 한도의 종류와 뜻, 한도를 두는 설정 파일, 판정 결과, 긴급 정지, 한도에 걸렸을 때의 기록, 잠정 기본값, 테스트를 정한다. 주문 타입은 [외부 연결 설계의 증권사 연결](Connectors.md#5-증권사-연결)에, 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 주문은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐른다([외부 연결 설계 5절](Connectors.md#5-증권사-연결)). 위험 관리는 주문 구성 요소가 증권사에 주문을 내기 직전에 부르고, 통과한 주문만 나간다.
- 위험 관리는 모델·에이전트·LLM 밖에 있다. 그래서 `roboframework.risk`는 `roboframework.market`, `roboframework.broker`의 타입, 표준 라이브러리만 가져오고 `roboframework.models`, `roboframework.llm`을 가져오지 않는다. 한도를 바꾸는 함수도 두지 않는다. 한도는 사람이 고치는 설정 파일에서만 온다([3. 설정 파일](#3-설정-파일)).
- 판정은 순수 계산이다. 계좌 상태와 제안 주문을 받아 주문마다 통과나 거부를 낸다. 증권사를 부르지 않고 시계와 파일을 읽지 않는다. 주문 경로에서 파일을 읽는 일(설정, 긴급 정지 파일)은 [RiskGate](#6-riskgate)만 한다.
- 안전한 쪽으로 실패한다. 설정 파일이 없거나 읽을 수 없거나 망가졌으면, 긴급 정지 파일을 확인할 수 없으면, 판정에 필요한 최근가가 없으면 주문을 거부한다. 의심스러우면 내지 않는다.
- 금액, 가격, 수량, 비율은 모두 `Decimal`이다. 값 타입에 `float`를 주면 `TypeError`를 낸다([외부 연결 설계 1절](Connectors.md#1-원칙)). 개수(하루 주문 수)만 `int`다.
- 실전 계좌에 쓰기 앞에 고칠 것(모든 한도를 꼭 적기, 계좌 금액의 한도)은 [실전 투자를 켜는 절차 설계 2.3](EngineLive.md#23-막는-것처럼-보이지만-막지-못하는-것)과 [7.4](EngineLive.md#74-한도)에 있다. 아직 만들지 않았다. 하루 손실 한도의 기준은 고쳤다([3.2](#32-한도)).
- 다루는 계좌 통화는 하나다(지금은 원화). 계좌 통화와 다른 통화의 종목 주문은 거부한다. 원화가 아닌 종목은 M7에서 정한다.

## 2. 패키지 구조

```text
src/roboframework/risk/
├── __init__.py   # 공개 심볼을 다시 내보냄
├── __main__.py   # python -m roboframework.risk 진입점
├── limits.py     # 한도(RiskLimits)와 설정 파일 읽기
├── review.py     # 계좌 상태(AccountState)와 판정(review_orders)
├── emergency.py  # 긴급 정지 파일 켜기·끄기·확인
├── live_halt.py  # 실전의 정지를 볼 자리
├── gate.py       # 주문 구성 요소가 부르는 RiskGate
└── cli.py        # halt, resume, status 명령
```

[roboframework.risk](../../../src/roboframework/risk/__init__.py)는 아래 절의 공개 심볼을 다시 내보낸다.

## 3. 설정 파일

### 3.1 위치와 형식

- 한도는 사용자가 쓰는 TOML 설정 파일 하나에 둔다. 경로는 환경 변수 `ROBOFRAMEWORK_RISK_SETTINGS`([SETTINGS_ENV](../../../src/roboframework/risk/limits.py#SETTINGS_ENV))나 명령의 `--settings`로 준다. 기본 경로는 없다. 경로를 주지 않으면 주문을 낼 수 없다.
- 파일은 저장소 밖, 사용자의 설정 폴더에 둔다. 모델·에이전트가 쓰는 폴더(저장소, 실험 폴더, 데이터 폴더)에 두지 않으며, 주문 컨테이너에는 읽기 전용으로 붙인다(붙이는 방법은 주문 구성 요소 M3-T4가 배포 설계에 적는다). 엔진 코드에는 이 파일을 쓰는 함수가 없다.
- `RiskGate`는 판정할 때마다 파일을 새로 읽는다. 그래서 사람이 한도를 고치면 다시 켜지 않아도 다음 판정부터 적용된다.
- 모든 키는 맨 위에 둔다. 모든 키는 생략할 수 있고, 생략하면 [3.2](#32-한도)의 기본값이다. 빈 파일은 모든 기본값이다.
- 금액과 비율은 TOML 문자열(`"0.03"`)이나 정수(`10000000`)로 적는다. TOML 실수(`0.03`)는 이진 부동소수라 망가진 설정으로 본다.
- `halt_file`은 긴급 정지 파일의 경로 문자열이다([5. 긴급 정지](#5-긴급-정지)). 상대 경로면 설정 파일이 있는 폴더 기준이다. 생략하면 설정 파일과 같은 폴더의 `HALT`([DEFAULT_HALT_FILE_NAME](../../../src/roboframework/risk/limits.py#DEFAULT_HALT_FILE_NAME))다.

```toml
max_daily_loss = "0.03"
max_total_loss = "0.15"
max_order_value = 10000000
max_daily_order_value = 100000000
max_position_weight = "0.20"
max_daily_order_count = 100
max_price_deviation = "0.05"
halt_file = "HALT"
```

### 3.2 한도

[RiskLimits](../../../src/roboframework/risk/limits.py#RiskLimits)는 한도 묶음이다(바꿀 수 없는 dataclass, 키워드 전용). 필드 이름이 설정 파일의 키다. 기본값은 모두 잠정이다([8. 잠정 결정](#8-잠정-결정)).

| 필드 | 타입 | 뜻 | 적용 | 기본값 |
| --- | --- | --- | --- | --- |
| `max_daily_loss` | `Decimal`, 0 초과 1 이하 | 하루 손실 한도. 하루 손실률 `(하루 시작 평가액 − 평가액) ÷ 하루 시작 평가액`이 이 값 **이상**이면 걸린다. 하루 시작 평가액은 앞 거래일의 평가액에 그 뒤의 입출금을 더한 값이다([주문 5.1](EngineTrading.md#51-기준-평가액과-하루-시작-평가액)). | 매수만 | `0.03` |
| `max_total_loss` | `Decimal`, 0 초과 1 이하 | 누적 손실 한도. 누적 손실률 `(기준 평가액 − 평가액) ÷ 기준 평가액`이 이 값 **이상**이면 걸린다. | 매수만 | `0.15` |
| `max_order_value` | `Decimal`, 0 초과 | 주문 하나의 금액 한도. 주문 금액이 이 값을 **넘으면** 걸린다. | 매수·매도 | `10000000`(1천만 원) |
| `max_daily_order_value` | `Decimal`, 0 초과 | 하루 주문 금액 한도. 오늘 이미 낸 주문 금액 + 이번 판정에서 앞서 통과한 주문 금액 + 이 주문 금액이 이 값을 **넘으면** 걸린다. | 매수·매도 | `100000000`(1억 원) |
| `max_position_weight` | `Decimal`, 0 초과 1 이하 | 한 종목 비중 한도. 이 주문이 체결된 뒤의 그 종목 보유 금액(수량 × 최근가) ÷ 평가액이 이 값을 **넘으면** 걸린다. | 매수만 | `0.20` |
| `max_daily_order_count` | `int`, 1 이상 | 하루 주문 수 한도. 오늘 이미 낸 주문 수 + 이번 판정에서 앞서 통과한 주문 수 + 1이 이 값을 **넘으면** 걸린다. | 매수·매도 | `100` |
| `max_price_deviation` | `Decimal`, 0 초과 1 이하 | 가격 이탈 한도. 지정가 주문의 `|지정가 − 최근가| ÷ 최근가`가 이 값을 **넘으면** 걸린다. 시장가 주문에는 적용하지 않는다. | 매수·매도(지정가) | `0.05` |

- 만들 때 값을 검사한다. 금액·비율 필드가 `Decimal`이 아니면(`float`, `int` 포함) `TypeError`, 유한하지 않거나 범위 밖이면 `ValueError`. `max_daily_order_count`가 `int`가 아니면(`bool` 포함) `TypeError`, 1보다 작으면 `ValueError`.
- 하루 손실 한도는 하루 한 번 도는 회차에서 **앞 거래일 하루의 손실**(쉬었으면 쉬기 앞부터의 손실)을 본다. 닿으면 그 회차에 새로 사지 않는다. 장중에 떨어지는 것을 그 자리에서 끊지는 못한다. 막힌 날의 회차가 평가액을 기록하면 다음 거래일은 그 평가액부터 다시 센다.
- 손실 한도와 비중 한도는 매수만 막는다. 매도는 보유를 줄여 손실과 쏠림을 줄이는 쪽이라, 한도에 걸린 계좌에서도 팔 수 있어야 하기 때문이다. 주문 금액·주문 수·가격 이탈 한도는 고장 난 모델이 사고팔기를 되풀이하거나 터무니없는 가격을 내는 것을 막으므로 매도에도 적용한다.
- 주문 금액 한도는 주문 하나마다 건다. 이 한도를 넘는 매도는 주문 구성 요소가 [하루 한도 안에서 나눠 낸다](EngineTrading.md#64-한도를-넘는-매도-나누기). 나눈 조각도 하나하나 이 표의 한도를 모두 지나야 하고, 하루 금액과 주문 수에 그대로 든다. 매수는 나누지 않는다.
- 경계는 이렇다. 손실은 한도에 **닿으면** 막고(같으면 거부), 금액·비중·주문 수·가격 이탈은 한도를 **넘어야** 막는다(같으면 통과).

한도 말고도 판정은 늘 다음을 확인한다. 설정으로 끌 수 없다.

- 계좌 통화와 다른 통화의 종목 주문은 거부한다.
- 최근가가 없는 종목의 주문은 거부한다.
- 매수 금액이 쓸 수 있는 현금(현금 + 이번 판정에서 앞서 통과한 매도 금액 − 앞서 통과한 매수 금액)을 넘으면 거부한다. 빚을 내 사지 않는다. 비용(수수료·세금)은 넣지 않는다. 비용 때문에 모자라면 증권사가 거부한다.
- 매도 수량이 보유 수량(이번 판정에서 앞서 통과한 매도를 뺀 것)을 넘으면 거부한다. 공매도하지 않는다.

### 3.3 설정 읽기

- [load_settings](../../../src/roboframework/risk/limits.py#load_settings)`(path: Path) -> `[RiskSettings](../../../src/roboframework/risk/limits.py#RiskSettings)는 설정 파일을 읽어 한도(`limits: RiskLimits`)와 긴급 정지 파일의 절대 경로(`halt_file: Path`)를 돌려준다.
- 다음은 모두 [RiskSettingsError](../../../src/roboframework/risk/limits.py#RiskSettingsError)다. 메시지에 파일 경로와 문제를 담는다.
  - 파일이 없거나 읽을 수 없음, UTF-8이 아님, TOML 문법 오류.
  - 모르는 키(오타로 한도가 기본값으로 돌아가는 것을 막는다).
  - 금액·비율이 문자열이나 정수가 아님(실수, 불, 표 포함), 문자열이 수가 아님, 값이 범위 밖.
  - `max_daily_order_count`가 정수가 아님, `halt_file`이 비지 않은 문자열이 아님.
- `RiskGate`는 이 오류를 받으면 모든 주문을 거부한다([6. RiskGate](#6-riskgate)).

### 3.4 계좌의 이름과 실전의 한도

파일에 `account`(`"paper"`나 `"live"`)와 `max_account_value`를 더 적을 수 있다([실전 절차 설계 4.1](EngineLive.md#41-정한-것)). 둘 다 없는 모의의 파일은 앞과 똑같이 읽는다.

- `load_settings(path, account=None)`에 계좌를 주면 그 계좌의 파일인지 본다. `account`가 없는 파일은 모의의 것이다. 이름이 다르면 `RiskSettingsError`라 `RiskGate`가 모든 주문을 거부한다. 모르는 이름은 계좌를 주지 않아도 오류다.
- **실전은 [3.2](#32-한도)의 한도를 `max_account_value`까지 모두 적어야 한다.** 하나라도 빠지면 `RiskSettingsError`이고 기본값으로 채우지 않는다.
- 계좌를 주지 않는 곳은 긴급 정지 명령([5.2](#52-명령))과 엔진 API다. 한도가 빠지거나 이름이 달라도 정지는 켤 수 있어야 하기 때문이다.
- `max_account_value`(`Decimal`, 0 초과, 기본 `None`)는 엔진이 굴려도 되는 총자산이다. 평가액이 이 값을 **넘으면** 매수를 `ACCOUNT_VALUE`로 거부한다(같으면 통과). 매도는 막지 않는다. `None`이면 보지 않는다.

## 4. 계좌 상태와 판정

### 4.1 AccountState

[AccountState](../../../src/roboframework/risk/review.py#AccountState)는 판정할 때의 계좌 상태다(바꿀 수 없는 dataclass, 키워드 전용). 주문 구성 요소가 증권사 조회와 자기 기록으로 채운다.

| 필드 | 타입 | 뜻 |
| --- | --- | --- |
| `currency` | `Currency` | 계좌 통화. 기본값 `KRW` |
| `cash` | `Decimal` | 주문에 쓸 수 있는 현금. 음수일 수 있다(미수). |
| `equity` | `Decimal`, 0 이상 | 지금 평가액(현금 + 보유 평가 금액) |
| `day_start_equity` | `Decimal`, 0 초과 | 하루 손실의 기준. 앞 거래일의 평가액에 그 뒤의 입출금을 더한 값이고, 어떻게 정하는지는 [주문 구성 요소](EngineTrading.md#51-기준-평가액과-하루-시작-평가액)에 있다 |
| `baseline_equity` | `Decimal`, 0 초과 | 누적 손실의 기준 평가액. 어떻게 정하는지(운용 시작 평가액, 입출금 반영)는 주문 구성 요소가 정한다. |
| `holdings` | `Mapping[Instrument, Decimal]` | 종목별 보유 수량. 0은 넣지 않는다. 기본값 빈 것 |
| `last_prices` | `Mapping[Instrument, Decimal]` | 종목별 최근가. 0 초과. 기본값 빈 것 |
| `ordered_value_today` | `Decimal`, 0 이상 | 오늘 이미 낸 주문의 금액 합. 기본값 0 |
| `order_count_today` | `int`, 0 이상 | 오늘 이미 낸 주문 수. 기본값 0 |

- 타입이 틀리면 `TypeError`(`float`, 키가 `Instrument`가 아님, `order_count_today`가 `bool`), 값이 틀리면 `ValueError`(범위 밖, 보유 수량 0)다. 두 매핑은 읽기 전용 복사로 담는다.

### 4.2 판정 결과

- [RejectReason](../../../src/roboframework/risk/review.py#RejectReason)은 거부 이유다.

| 값 | 뜻 |
| --- | --- |
| `HALTED` | 긴급 정지가 켜져 있음 |
| `BAD_SETTINGS` | 설정 파일이 없거나 읽을 수 없거나 망가짐 |
| `CURRENCY` | 계좌 통화와 다른 통화의 종목 |
| `NO_PRICE` | 최근가가 없음 |
| `PRICE_DEVIATION` | 지정가가 최근가에서 한도보다 많이 벗어남 |
| `ORDER_VALUE` | 주문 하나의 금액 한도를 넘음 |
| `DAILY_ORDER_VALUE` | 하루 주문 금액 한도를 넘음 |
| `DAILY_ORDER_COUNT` | 하루 주문 수 한도를 넘음 |
| `DAILY_LOSS` | 하루 손실 한도에 닿음 |
| `TOTAL_LOSS` | 누적 손실 한도에 닿음 |
| `POSITION_WEIGHT` | 한 종목 비중 한도를 넘음 |
| `INSUFFICIENT_CASH` | 쓸 수 있는 현금을 넘는 매수 |
| `OVERSELL` | 보유보다 많은 매도 |
| `ACCOUNT_VALUE` | 평가액이 굴려도 되는 총자산(`max_account_value`)을 넘음 |

- [Rejection](../../../src/roboframework/risk/review.py#Rejection)은 거부 하나다. `reason: RejectReason`, `detail: str`(걸린 값과 한도를 담은 설명).
- [RiskDecision](../../../src/roboframework/risk/review.py#RiskDecision)은 주문 하나의 판정이다. `request: OrderRequest`, `rejections: tuple[Rejection, ...]`. `approved` 속성은 `rejections`가 비었을 때 참이다. 거부 이유는 걸린 것을 모두 담는다.

### 4.3 review_orders

[review_orders](../../../src/roboframework/risk/review.py#review_orders)`(limits: RiskLimits, state: AccountState, orders: Iterable[OrderRequest], *, halted: bool) -> tuple[RiskDecision, ...]`는 주문마다 판정해 받은 순서대로 돌려준다.

- 입력 검사: `limits`, `state`가 그 타입이 아니거나, 주문이 `OrderRequest`가 아니거나, `halted`가 `bool`이 아니면 `TypeError`. 같은 `client_order_id`가 두 번 나오면 `ValueError`.
- `halted`가 참이면 모든 주문을 `HALTED` 하나로 거부한다. 매도도 막는다([5.3](#53-켜져-있을-때)).
- 아니면 주문을 받은 순서대로 본다. 자금 배분이 매도를 먼저 내므로, 매도로 생긴 현금이 뒤의 매수에 쓰인다. 통과한 주문만 뒤 주문의 판정에 반영한다(하루 주문 금액·수, 쓸 수 있는 현금, 보유 수량). 거부한 주문은 반영하지 않는다.
- 주문 하나의 확인 순서는 이렇다. 걸린 것을 모두 모은다.
  1. 통화가 다르면 `CURRENCY`, 최근가가 없으면 `NO_PRICE`. 둘 중 하나라도 걸리면 금액을 셀 수 없으므로 나머지를 보지 않는다.
  2. 주문 가격은 지정가면 지정가, 시장가면 최근가다. 주문 금액은 `수량 × 주문 가격 × 승수(multiplier)`다.
  3. 지정가면 가격 이탈(`PRICE_DEVIATION`).
  4. 주문 금액(`ORDER_VALUE`), 하루 주문 금액(`DAILY_ORDER_VALUE`), 하루 주문 수(`DAILY_ORDER_COUNT`).
  5. 매수면 하루 손실(`DAILY_LOSS`), 누적 손실(`TOTAL_LOSS`), 총자산(`ACCOUNT_VALUE`), 한 종목 비중(`POSITION_WEIGHT`, 평가액이 0이면 거부), 현금(`INSUFFICIENT_CASH`).
  6. 매도면 보유 수량(`OVERSELL`).
- [reject_all](../../../src/roboframework/risk/review.py#reject_all)`(orders: Iterable[OrderRequest], reason: RejectReason, detail: str) -> tuple[RiskDecision, ...]`는 모든 주문을 한 이유로 거부한다. 설정이 망가졌을 때 쓴다. 입력 검사는 `review_orders`와 같다.

## 5. 긴급 정지

### 5.1 파일

긴급 정지는 파일 하나다. [설정](#31-위치와-형식)의 `halt_file`이 **있으면** 켜진 것이다. 내용은 판정에 쓰지 않는다. 파일만 만들면(손으로 `touch`해도) 켜지므로, 엔진 명령이 고장 나도 사람이 끌 수 있다.

- [is_halted](../../../src/roboframework/risk/emergency.py#is_halted)`(halt_file: Path) -> bool`: 파일(이나 폴더)이 있으면 참, 없으면(`FileNotFoundError`, `NotADirectoryError`) 거짓이다. 그 밖의 이유로 확인할 수 없으면(권한 등) 참이다. 안전한 쪽으로 실패한다. **주문을 막을지 정하는 데만 쓴다.** 사람에게 멈췄다고 답하는 데는 아래의 `halt_state`를 쓴다.
- [halt_state](../../../src/roboframework/risk/emergency.py#halt_state)`(halt_file: Path) -> bool | None`: 켜짐을 사람에게 알릴 때 쓴다. 파일을 **본 때만** 참, 없는 것을 본 때만 거짓, 볼 수 없으면(폴더의 권한이 없음 등) `None`이다.
- [halt](../../../src/roboframework/risk/emergency.py#halt)`(halt_file: Path, *, reason: str, now: datetime) -> bool`: 파일이 있는 것을 보면 건드리지 않고 거짓을 돌려준다. 없거나 볼 수 없으면 `{"halted_at": <now의 ISO 8601>, "reason": <reason>}` JSON을 같은 폴더의 임시 파일에 쓰고 이름을 바꿔 만들고, 파일이 있는지 다시 본 뒤 참을 돌려준다. 만들지 못했거나 다시 볼 수 없으면 `OSError`다. 그래서 참이든 거짓이든 돌아오면 정지 파일을 정말 본 것이다. 폴더를 볼 권한이 없는데 "이미 켜짐"으로 답하면, 멈추지 않은 매매를 멈췄다고 믿게 된다. `now`는 시간대가 있어야 한다(`require_aware`). 폴더가 없어도 `OSError`다.
- [resume](../../../src/roboframework/risk/emergency.py#resume)`(halt_file: Path) -> bool`: 파일을 지우고 참을, 없었으면 거짓을 돌려준다. 볼 수 없거나 지울 수 없으면 `OSError`를 그대로 낸다.
- [read_halt_note](../../../src/roboframework/risk/emergency.py#read_halt_note)`(halt_file: Path) -> str | None`: 상태를 보여 줄 때 쓴다. 파일 내용을 문자열로 돌려주고, 없으면 `None`이다. 읽을 수 없으면 그 이유를 담은 문자열이다.

### 5.2 명령

[main](../../../src/roboframework/risk/cli.py#main)`(argv=None, *, environ=None, now=None) -> int`는 `python -m roboframework.risk`([진입점](../../../src/roboframework/risk/__main__.py))의 명령을 실행하고 종료 코드를 돌려준다. 설정 파일 경로는 `--settings`, 없으면 `ROBOFRAMEWORK_RISK_SETTINGS`다.

| 명령 | 하는 일 |
| --- | --- |
| `halt [--reason TEXT]` | 긴급 정지를 켠다. 이미 켜져 있으면 그대로 두고 알린다. 기본 이유는 `manual`. |
| `resume` | 긴급 정지를 끈다. 이미 꺼져 있으면 알린다. |
| `status` | 설정이 읽히는지, 긴급 정지 파일의 경로와 켜짐 여부(`yes`, `no`, 볼 수 없으면 `unknown`. 켜졌으면 그 내용), 지금 적용되는 한도를 보여 준다. |

- 종료 코드는 성공 0, 설정 경로가 없거나 설정이 망가졌거나 파일을 쓰거나 지울 수 없거나, 정지 파일을 볼 수 없으면(`status`도) 2([EXIT_BAD_SETTINGS](../../../src/roboframework/risk/cli.py#EXIT_BAD_SETTINGS))다. 설정이 망가졌을 때는 이미 모든 주문이 거부된다는 것을 함께 알린다. 이때 `halt`는 긴급 정지 파일 경로를 알 수 없어 만들지 않는다.
- `halt`의 0은 정지 파일이 있는 것을 보았다는 뜻이다. 못 만들었거나 볼 수 없으면 까닭과 함께 `the halt is not confirmed; orders may still go out`을 표준 오류에 적고 2다. 텔레그램 봇의 `/halt`가 이 종료 코드와 글을 그대로 전한다.
- 설정 파일의 `account`가 `live`면 세 명령은 [5.4](#54-실전의-정지를-보는-자리)의 자리를 다룬다. `ROBOFRAMEWORK_ACCOUNT=live`인데 설정 파일이 실전의 것이 아니면 실전의 정지가 아니라고 표준 오류에 한 줄 말하고 하던 일을 한다.
- `--paper-only`는 봇의 모의 전용 호출에 쓴다. 모의 계좌와 모의 한도 파일을 확인하고 링크를 푼 정지 파일이 한도 폴더 안에 있을 때만 받는다. 실전 정지 폴더가 설정되어 있으면 두 정지 파일이 같은지 확인하며, 자리를 확인할 수 없거나 두 파일이 같으면 정지를 켜거나 풀지 않는다([배포 설계 14.10](Deploy.md#1410-정지-파일의-자리)). 이 검사는 명령이 실제로 쓸 설정을 읽은 뒤 적용한다.
- 켜기와 끄기는 `roboframework.risk` 로거에 경고로도 남긴다.

### 5.3 켜져 있을 때

켜져 있으면 매수·매도를 가리지 않고 모든 새 주문을 거부한다. 긴급 정지는 "엔진이 주문을 내는 것 자체를 멈춘다"는 뜻이고, 고장 난 엔진이 잘못된 매도를 되풀이하는 것도 사고이기 때문이다. 보유를 정리해야 하면 사람이 증권사 앱으로 판다. 이미 증권사에 들어간 미체결 주문을 취소하는 것은 새 주문이 아니므로 막지 않는다(취소는 주문 구성 요소가 정한다).

### 5.4 실전의 정지를 보는 자리

실전의 한도 파일이 가리키는 `halt/HALT`는 컨테이너 안의 자리다. 봇이 쓰고 매매 서비스가 읽는 폴더는 `ROBOFRAMEWORK_LIVE_HALT_DIR`([LIVE_HALT_DIR_ENV](../../../src/roboframework/risk/live_halt.py#LIVE_HALT_DIR_ENV))이고 컨테이너에서만 그 자리에 붙는다([배포 설계 13.15.1](Deploy.md#13151-띄우기와-끄기)). 컨테이너 밖에서 `halt_file`만 보면 정지가 걸렸는데 꺼짐으로 보인다. 그래서 **실전은 두 자리를 함께 본다**([look_at_live_halt](../../../src/roboframework/risk/live_halt.py#look_at_live_halt)`(folder, halt_file) -> `[LiveHalt](../../../src/roboframework/risk/live_halt.py#LiveHalt)).

| 본 것 | 답 |
| --- | --- |
| 두 자리 가운데 하나라도 파일이 있다(끊긴 링크도) | 켜짐 |
| 변수가 없거나 절대 경로가 아님, 그 폴더가 없거나 볼 수 없음, 한도 파일을 읽을 수 없음 | **모름**과 까닭 |
| 두 자리 모두 없는 것을 보았다 | 꺼짐 |

- 실전의 `RiskGate`가 이것을 쓴다. 모름이면 주문을 막고(`is_halted`가 참), 사람에게는 까닭과 함께 모른다고 말한다([RiskGate.live_halt](../../../src/roboframework/risk/gate.py#RiskGate.live_halt)).
- `python -m roboframework.risk`에 실전의 한도 파일을 주면([_live](../../../src/roboframework/risk/cli.py#_live)): `status`는 이 답을 보이고 모름이면 2다. `halt`와 `resume`은 쓰거나 지운 자리를 모두 말한다.
  - `halt`는 [live_halt_file](../../../src/roboframework/risk/live_halt.py#live_halt_file)의 자리(변수의 폴더의 `HALT`)에 쓴다. 그 자리를 모르거나 쓸 수 없으면 한도 파일의 `halt_file`에라도 쓰고, 그래도 멈춘 것이 확인되지 않았다고 말하며 2다. `halt_file`이 잘못 적혀 모의의 자리면 모의가 멈춘다. 멈추는 쪽이라 그대로 둔다.
  - `resume`은 `halt_file`이 실전의 자리일 때만 지운다([foreign_halt_problem](../../../src/roboframework/risk/live_halt.py#foreign_halt_problem)). 변수의 폴더의 `HALT`와 한도 파일 옆의 `halt/HALT` 둘뿐이고, 옆의 `halt`가 다른 폴더로 가는 링크여도 안 된다. 한도 파일은 상대 경로로 주어도 되고, 절대 경로로 바꿔 견준다(링크와 `..`은 풀지 않는다). 다른 자리면 **아무것도 지우지 않고** 까닭과 2다. 모의의 정지를 실전의 명령이 풀지 못하게 하는 것이다. 정지 폴더를 몰라도 지우지 않는다. 지울 때는 두 자리를 모두 지우고 다시 보아 꺼짐일 때만 0이다.
- 까닭의 글(`problem`)에는 경로가 없다. 회차가 텔레그램으로 보내는 글에 쓴다. 볼 수 없는 폴더의 경로는 터미널의 글([LiveHalt.detail](../../../src/roboframework/risk/live_halt.py#LiveHalt.detail))에만 넣는다.
- 변수가 틀린 다른 폴더를 가리키면 알 수 없다. 그 폴더가 모의의 것이면 `resume`이 모의의 정지를 푼다. 폴더가 겹치는지는 `live-check`가 본다.
- 실전의 한도 파일을 모의의 한도 폴더에 함께 두면, 그 옆의 `halt/HALT`가 모의의 정지 파일일 때 `resume`이 모의의 정지를 지울 수 있다. 명령은 모의의 설정을 모르므로 가려내지 못한다. 두 한도 파일은 다른 폴더에 둔다. 봇과 매매 서비스가 같은 폴더를 보는지는 매매 서비스가 뜰 때 본다. 터미널에서는 두 서비스에 준 것과 같은 환경 파일을 쓴다.
- 모의는 이 변수를 보지 않는다. 앞과 같다.

## 6. RiskGate

[RiskGate](../../../src/roboframework/risk/gate.py#RiskGate)는 주문 구성 요소가 부르는 위험 관리 단계다. 설정 파일과 긴급 정지 파일을 읽고 `review_orders`를 부른다.

- `RiskGate(settings_path: Path, account: AccountMode = AccountMode.PAPER, *, live_halt_dir: str | None = None)`: 타입이 아니면 `TypeError`. `live_halt_dir`는 실전에서만 쓰는 [5.4](#54-실전의-정지를-보는-자리)의 폴더이고 `from_env`가 환경에서 읽어 준다. 설정을 읽을 때마다 그 계좌의 파일인지 본다([3.4](#34-계좌의-이름과-실전의-한도)). 만들 때 파일을 읽지 않는다.
- [RiskGate.from_env](../../../src/roboframework/risk/gate.py#RiskGate.from_env)`(environ: Mapping[str, str], account=AccountMode.PAPER) -> RiskGate`: `ROBOFRAMEWORK_RISK_SETTINGS`에서 경로를 읽는다. 없거나 비었으면 `RiskSettingsError`다. 주문 구성 요소는 이때 시작하지 않는다.
- [RiskGate.review](../../../src/roboframework/risk/gate.py#RiskGate.review)`(state: AccountState, orders: Iterable[OrderRequest], *, account_cap: Decimal | None = None) -> tuple[RiskDecision, ...]`: `account_cap`(실전 허가의 금액)을 주면 `max_account_value`는 둘 가운데 작은 쪽이다. 판정할 때마다 설정을 새로 읽는다. 설정이 망가졌으면 모든 주문을 `BAD_SETTINGS`로 거부하고(`reject_all`), 아니면 긴급 정지 파일을 확인해 `review_orders`를 부른다. 판정을 [7. 기록](#7-기록)대로 로그에 남긴다.
- [RiskGate.limits](../../../src/roboframework/risk/gate.py#RiskGate.limits)`() -> RiskLimits | None`: 지금 설정의 한도를 읽는다. 설정이 망가졌으면 `None`이다. 주문 구성 요소가 [한도를 넘는 매도를 나눌](EngineTrading.md#64-한도를-넘는-매도-나누기) 크기를 정하는 데만 쓴다. 통과 여부는 늘 `review`가 설정을 새로 읽어 정한다.
- [RiskGate.settings_problem](../../../src/roboframework/risk/gate.py#RiskGate.settings_problem)`() -> str | None`: 설정을 읽을 수 없거나 그 계좌의 것이 아니면 까닭, 멀쩡하면 `None`이다. 실전 회차가 증권사를 부르기 앞에 본다([주문 구성 요소 8.2](EngineTrading.md#82-실전에서만-보는-것)).
- [RiskGate.is_halted](../../../src/roboframework/risk/gate.py#RiskGate.is_halted)`() -> bool`: 긴급 정지가 켜져 있으면 참이다. 설정이 망가졌으면 참이다. 주문 구성 요소는 판정과 실제 주문 사이에 시간이 걸리면 주문을 내기 직전에 이것을 다시 확인한다.
- [RiskGate.halt_state](../../../src/roboframework/risk/gate.py#RiskGate.halt_state)`() -> bool | None`: 켜짐을 사람에게 알릴 때 쓴다. 정지 파일을 볼 수 없으면 `None`이고, 그 밖은 `is_halted`와 같다(망가진 설정은 참). 주문을 막는 데는 쓰지 않는다. 실전은 [5.4](#54-실전의-정지를-보는-자리)의 답이고, 설정이 망가졌으면 켜짐을 본 때만 참이고 아니면 `None`이다.

## 7. 기록

- `RiskGate.review`는 거부한 주문마다 `roboframework.risk` 로거([LOGGER_NAME](../../../src/roboframework/risk/gate.py#LOGGER_NAME))에 경고 한 줄을 남긴다. 담는 것: `client_order_id`, 종목 코드, 매매 방향, 수량, 주문 종류, 지정가, 거부 이유 코드들과 설명. 판정마다 통과·거부 수를 담은 정보 한 줄도 남긴다.
- 주문 구성 요소(M3-T4)는 `RiskDecision`을 주문 기록에 그대로 남긴다. 계좌 상태(`AccountState`)도 함께 남겨, 왜 걸렸는지 나중에 다시 셀 수 있게 한다. 기록 파일의 형식과 위치는 M3-T4가 정한다.
- 긴급 정지를 켜고 끈 것은 명령이 로그에 남기고, 켠 시각과 이유는 긴급 정지 파일에 남는다.

## 8. 잠정 결정

아래는 이 작업에서 잠정으로 정한 것이다. 사용자 검토에 올린다.

- 기본 한도 값([3.2](#32-한도)의 기본값 열). 1억 원 안팎의 모의투자 계좌와 종목 20개 전략(종목당 비중 10% 안팎)을 가정해, 처음 매수를 하루에 끝낼 수 있게 했다. 계좌가 크면 금액 한도를 설정 파일에서 올린다.
- 손실 한도와 비중 한도는 매수만 막고 매도는 둔다([3.2](#32-한도)).
- 긴급 정지가 켜지면 매도도 막는다([5.3](#53-켜져-있을-때)).
- 설정 파일 경로에 기본값을 두지 않는다. 경로가 없으면 주문을 내지 않는다.
- 누적 손실의 기준 평가액은 설정이 아니라 계좌 상태로 받는다. 입출금을 반영해 기준을 맞추는 것은 주문 구성 요소의 기록이 할 일이기 때문이다.
- 시장가 주문의 금액은 최근가로 센다. 체결가가 최근가보다 높을 수 있어 실제 금액은 조금 다를 수 있다.

## 9. 테스트

`tests/unit/roboframework/risk/`에 둔다. 외부 API와 네트워크를 부르지 않고, 파일은 pytest의 임시 폴더에만 만든다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [risk/test_limits](../../../tests/unit/roboframework/risk/test_limits.py) | [3. 설정 파일](#3-설정-파일): 기본값, 빈 파일, 문자열·정수 값, `halt_file`의 상대·절대·기본 경로, `float`·`int`·`bool` 한도 값의 `TypeError`, 범위 밖 값의 `ValueError`, 없는 파일·TOML 문법 오류·UTF-8 아님·모르는 키·TOML 실수·수가 아닌 문자열·범위 밖 값·정수 아닌 주문 수의 `RiskSettingsError`, 계좌의 이름이 다르거나 모르는 이름, 실전에서 한도를 하나씩 빠뜨림 |
| [risk/test_review](../../../tests/unit/roboframework/risk/test_review.py) | [4. 계좌 상태와 판정](#4-계좌-상태와-판정): 한도마다 경계값(같으면 통과·넘으면 거부, 손실은 닿으면 거부), 손실·비중 한도에 걸려도 매도는 통과, 앞서 통과한 주문의 반영과 거부한 주문의 미반영, 통화·최근가·현금·공매도 거부, 걸린 이유를 모두 담음, 긴급 정지면 매도까지 거부, `float` 상태 값의 `TypeError`, 잘못된 입력 |
| [trading/test_live_guard](../../../tests/unit/roboframework/trading/test_live_guard.py) | [3.4](#34-계좌의-이름과-실전의-한도)를 주문 명령에서: 빠진 한도면 주문이 모두 거부됨, 허가와 한도 파일 가운데 작은 총자산을 넘으면 매도만 나감 |
| [risk/test_emergency](../../../tests/unit/roboframework/risk/test_emergency.py) | [5.1 파일](#51-파일): 켜기·끄기·확인, 이미 켜짐·꺼짐, 손으로 만든 빈 파일도 켜짐, 확인할 수 없으면 막는 쪽은 켜짐이고 알리는 쪽은 모름, 볼 권한이 없는 폴더에서 켜기와 끄기가 실패함, 시간대 없는 시각 거부 |
| [risk/test_gate](../../../tests/unit/roboframework/risk/test_gate.py) | [6. RiskGate](#6-riskgate), [7. 기록](#7-기록): 정상 설정에서의 판정, 긴급 정지 켜짐·꺼짐, 망가진·없는 설정이면 모두 거부, 설정을 고치면 다음 판정에 적용, 거부 기록, 환경 변수 없음, 총자산 한도가 매수만 막고 밖에서 준 금액은 낮추기만 함, 모델·LLM 패키지를 가져오지 않음 |
| [risk/test_cli](../../../tests/unit/roboframework/risk/test_cli.py) | [5.2 명령](#52-명령): `halt`·`resume`·`status`, 이미 켜짐·꺼짐, 볼 권한이 없는 폴더에서 세 명령이 모두 2, 설정 경로 없음과 망가진 설정의 종료 코드 2 |
| [risk/test_live_halt](../../../tests/unit/roboframework/risk/test_live_halt.py) | [5.4](#54-실전의-정지를-보는-자리): 호스트의 모양(빈 `halt`와 따로 된 정지 폴더)에서 켜짐·꺼짐·모름, 끊긴 링크, 변수 없음·상대 경로·없는 폴더·볼 수 없는 폴더, 망가진 한도, 판정이 같은 자리를 봄, 세 명령이 진짜 자리를 다루고 `resume`이 다른 자리의 `halt_file`이면 아무것도 지우지 않음과 지운 뒤 다시 봄, 상대 경로로 준 한도 파일, 자리를 모르는 `halt`는 확인되지 않음, 텔레그램에 갈 까닭에 경로가 없음, 모의는 자기 파일만 봄 |
