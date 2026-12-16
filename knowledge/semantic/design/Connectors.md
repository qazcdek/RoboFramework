# 외부 연결 설계

이 문서는 엔진이 갈아 끼우는 외부 연결 세 가지(LLM, 증권사, 시장 데이터)의 추상 클래스와 이들이 함께 쓰는 공통 시장 타입의 상세 설계다. 모듈 구조, 공개 심볼과 그 동작, 구현을 더하는 방법, 테스트를 정한다. 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 세 연결은 추상 클래스로만 정한다. 실제 구현(LLM은 Gemini, 증권사는 한국투자증권, 시장 데이터는 국내 KRX·한국투자증권과 미국 FMP)은 이용 조건을 확인하는 M2-T1 뒤에 이 클래스를 상속해 같은 패키지 안의 모듈로 더한다.
- 표준 라이브러리만 쓴다. 시간대는 `zoneinfo`로 다루므로 운영 체제의 시간대 데이터(tzdata)가 있어야 한다.
- 모든 호출은 동기다. 구현은 결과를 돌려줄 때까지 막는다. 비동기는 필요해질 때 이 문서를 먼저 고쳐 더한다.
- 금액, 가격, 수량은 모두 `decimal.Decimal`이다. `float`를 받으면 `TypeError`를 낸다. 반올림 오차가 잔고와 주문에 들어가지 않게 하기 위해서다. 토큰 수처럼 개수인 값만 `int`다.
- 시각은 모두 시간대가 있는 `datetime`이다. 시간대가 없는 값을 받으면 `ValueError`를 낸다. 국내와 미국 시장을 함께 다루면 시간대 없는 시각은 어느 시장의 시각인지 알 수 없기 때문이다.
- 값 타입은 모두 바꿀 수 없는 dataclass(`frozen=True`, 키워드 전용)이고, 만들 때 값을 검사해 잘못된 값이면 바로 예외를 낸다. 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다.
- 추상 클래스의 공개 메서드는 입력을 검사하고, 구현이 채우는 보호 메서드(`_` 접두사)를 부른 뒤, 결과가 약속을 지키는지 검사한다. 구현은 보호 메서드만 채운다. 그래서 입력 검사와 결과 검사, 실전 계좌 보호는 구현마다 다시 쓰지 않고 한곳에서 지킨다.
- 구현은 외부 서비스의 오류를 각 연결의 기본 예외(`LLMError`, `BrokerError`, `MarketDataError`)나 그 하위 예외로 감싸 낸다. 부르는 쪽이 공급자를 몰라도 실패를 다룰 수 있게 하기 위해서다.

## 2. 패키지 구조

```text
src/roboframework/
├── market.py              # 공통 시장 타입
├── llm/
│   ├── __init__.py        # client의 공개 심볼을 다시 내보냄
│   └── client.py          # LLMClient와 메시지·사용량 타입
├── broker/
│   ├── __init__.py
│   └── client.py          # BrokerClient와 주문·잔고 타입
└── marketdata/
    ├── __init__.py
    └── source.py          # MarketDataSource
```

- [roboframework.market](../../../src/roboframework/market.py)은 세 연결과 투자 모델 명세(M1-T3)가 함께 쓰는 타입을 둔다. 세 연결 패키지를 가져오지 않는다.
- 연결마다 하위 패키지를 둔다. 추상 클래스는 [llm.client](../../../src/roboframework/llm/client.py), [broker.client](../../../src/roboframework/broker/client.py), [marketdata.source](../../../src/roboframework/marketdata/source.py)에 있고, 나중에 더할 구현(예: `llm/gemini.py`)도 같은 패키지 안의 모듈로 둔다. 패키지 루트 [llm](../../../src/roboframework/llm/__init__.py), [broker](../../../src/roboframework/broker/__init__.py), [marketdata](../../../src/roboframework/marketdata/__init__.py)는 추상 모듈의 공개 심볼을 다시 내보내므로 `from roboframework.broker import BrokerClient`처럼 가져온다.
- `roboframework.llm`은 `roboframework.broker`를 가져오지 않는다. LLM이 주문 경로와 이어지지 않게 하기 위해서다([4. LLM 연결](#4-llm-연결)).

## 3. 공통 시장 타입

### 3.1 값 검사 함수

세 연결의 값 타입이 함께 쓰는 검사 함수다. 통과하면 받은 값을 그대로 돌려준다. `name`은 오류 메시지에 넣을 필드 이름이다.

- [require_decimal](../../../src/roboframework/market.py#require_decimal)`(value: object, name: str) -> Decimal`: `Decimal`이 아니면(`int`, `float`, `bool` 포함) `TypeError`, 유한하지 않으면(`NaN`, `Infinity`) `ValueError`를 낸다.
- [require_aware](../../../src/roboframework/market.py#require_aware)`(value: object, name: str) -> datetime`: `datetime`이 아니면 `TypeError`, 시간대가 없으면(`utcoffset()`이 `None`) `ValueError`를 낸다.
- [require_text](../../../src/roboframework/market.py#require_text)`(value: object, name: str) -> str`: 문자열이 아니면 `TypeError`, 비었거나 앞뒤에 공백이 있으면 `ValueError`를 낸다. 종목 코드나 주문 번호처럼 식별자인 문자열에 쓴다.

### 3.2 시장과 통화

- [Currency](../../../src/roboframework/market.py#Currency)는 통화다. `KRW`, `USD`.
- [Market](../../../src/roboframework/market.py#Market)은 종목이 거래되는 나라 단위 시장이다. `KR`(국내), `US`(미국).
  - `timezone` 속성은 그 시장의 시간대(`zoneinfo.ZoneInfo`)다. `KR`은 `Asia/Seoul`, `US`는 `America/New_York`.
  - `currency` 속성은 그 시장의 거래 통화다. `KR`은 `KRW`, `US`는 `USD`.
  - 거래소(NASDAQ, NYSE 등)가 아니라 나라 단위로 나눈다. 미국 종목은 거래소를 옮겨도 종목 코드가 같으므로, 거래소를 종목의 정체에 넣으면 같은 종목이 다른 종목이 되기 때문이다. 주문에 거래소가 필요한 구현은 [InstrumentInfo](#33-종목)의 `exchange`를 쓴다.
  - 시장을 더할 때는 시간대와 통화도 함께 정한다. 정하지 않은 시장은 단위 테스트가 잡는다.

### 3.3 종목

- [AssetClass](../../../src/roboframework/market.py#AssetClass)는 자산 종류다. `STOCK`(주식), `ETF`, `OPTION`(옵션), `FUTURE`(선물). `is_derivative` 속성은 옵션과 선물에서 참이다.
- [OptionRight](../../../src/roboframework/market.py#OptionRight)는 옵션의 권리다. `CALL`, `PUT`.
- [Instrument](../../../src/roboframework/market.py#Instrument)는 거래할 수 있는 종목 하나의 정체다. 같은 필드면 같은 종목이며, 해시할 수 있어 딕셔너리 키로 쓴다.

| 필드 | 타입 | 뜻 |
| --- | --- | --- |
| `market` | `Market` | 시장 |
| `symbol` | `str` | 그 시장의 종목 코드(예: `005930`, `AAPL`). `require_text`로 검사한다. |
| `asset_class` | `AssetClass` | 자산 종류 |
| `underlying` | `str \| None` | 파생상품의 기초자산 종목 코드. 기본값 `None` |
| `expiry` | `date \| None` | 파생상품의 만기일. `datetime`이 아닌 날짜다. 기본값 `None` |
| `strike` | `Decimal \| None` | 옵션의 행사가. 기본값 `None` |
| `right` | `OptionRight \| None` | 옵션의 권리. 기본값 `None` |
| `multiplier` | `Decimal` | 계약 하나가 기초자산 몇 단위인지(승수). 0보다 크다. 기본값 `Decimal(1)` |

  - 주식과 ETF는 `underlying`, `expiry`, `strike`, `right`가 모두 `None`이고 `multiplier`가 1이어야 한다.
  - 옵션은 `underlying`, `expiry`, `right`가 있어야 하고 `strike`는 0보다 커야 한다.
  - 선물은 `underlying`, `expiry`가 있어야 하고 `strike`, `right`는 `None`이어야 한다.
  - 어기면 `ValueError`, 필드의 타입이 틀리면 `TypeError`를 낸다.
  - `currency` 속성은 시장의 통화다.
  - 옵션과 선물의 필드를 처음부터 두어, 나중에 파생상품을 다룰 때 종목 타입을 바꾸지 않아도 되게 한다.
- [InstrumentInfo](../../../src/roboframework/market.py#InstrumentInfo)는 시장 데이터가 알려 주는 종목의 설명이다. 종목의 정체에 들지 않는, 바뀔 수 있는 정보를 담는다.
  - `instrument: Instrument`, `name: str`(종목 이름, 비면 `ValueError`), `lot_size: Decimal`(주문 단위 수량, 0보다 큼, 기본값 1), `exchange: str | None`(상장 거래소 코드, 기본값 `None`, 있으면 `require_text`로 검사).

### 3.4 봉

- [BarInterval](../../../src/roboframework/market.py#BarInterval)은 봉의 주기다. 분봉 `MINUTE_1`(`"1m"`), `MINUTE_5`, `MINUTE_10`, `MINUTE_15`, `MINUTE_30`, `MINUTE_60`과 일봉 `DAY`(`"1d"`). `is_intraday` 속성은 분봉에서 참이다.
- [Bar](../../../src/roboframework/market.py#Bar)는 한 종목의 한 주기 시세다.
  - 필드: `instrument: Instrument`, `interval: BarInterval`, `start: datetime`(봉이 시작하는 시각, 시간대 있음), `open`, `high`, `low`, `close`, `volume`(모두 `Decimal`).
  - 가격과 거래량은 0 이상이고, `low ≤ open ≤ high`, `low ≤ close ≤ high`여야 한다.
  - 일봉의 `start`는 그 거래일 0시(시장 시간대)다. 그 시장 시간대로 바꿨을 때 0시가 아니면 `ValueError`를 낸다. 국내와 미국의 일봉이 같은 규칙으로 날짜를 갖게 하기 위해서다.
  - 어기면 `ValueError`, 필드의 타입이 틀리면 `TypeError`를 낸다.

## 4. LLM 연결

[roboframework.llm.client](../../../src/roboframework/llm/client.py)에 있다. LLM은 전략과 모델을 만드는 데만 쓰고 실시간 주문을 정하지 않는다. 그래서 이 패키지는 증권사 연결을 가져오지 않고, `LLMClient`는 주문과 이어지는 인자나 결과를 갖지 않는다.

- [Role](../../../src/roboframework/llm/client.py#Role)은 메시지를 쓴 쪽이다. `SYSTEM`, `USER`, `ASSISTANT`.
- [Message](../../../src/roboframework/llm/client.py#Message)는 대화 메시지 하나다. `role: Role`, `content: str`(빈 문자열이면 `ValueError`).
- [Usage](../../../src/roboframework/llm/client.py#Usage)는 호출 하나가 쓴 토큰 수다. 비용 한도는 이 값으로 센다.
  - `input_tokens: int`, `output_tokens: int`. 0 이상의 `int`여야 한다(`bool`은 `TypeError`).
  - `total_tokens` 속성은 두 값의 합이다.
  - `+`로 두 사용량을 더한 새 `Usage`를 만든다. 하루·한 달 사용량을 모으는 데 쓴다.
- [Completion](../../../src/roboframework/llm/client.py#Completion)은 호출 결과다. `text: str`, `usage: Usage`, `model: str`(실제로 응답한 모델 이름, `require_text`로 검사).
- [LLMError](../../../src/roboframework/llm/client.py#LLMError)는 LLM 호출 실패다. `usage: Usage | None` 속성에 실패한 호출에서도 공급자가 센 사용량을 담는다. 실패한 호출도 비용이 들 수 있으므로 한도 계산에서 빠지지 않게 하기 위해서다.
- [LLMClient](../../../src/roboframework/llm/client.py#LLMClient)는 LLM 공급자 하나에 대한 추상 클래스다.
  - `complete(messages: Sequence[Message], *, max_output_tokens: int) -> Completion`은 메시지를 보내 응답 하나를 받는다.
    - `messages`가 비면 `ValueError`, `Message`가 아닌 항목이 있으면 `TypeError`를 낸다.
    - `max_output_tokens`가 `int`가 아니면(`bool` 포함) `TypeError`, 0 이하면 `ValueError`를 낸다.
    - 검사를 통과하면 `_complete(messages: tuple[Message, ...], max_output_tokens: int) -> Completion`을 부른다. 구현이 `Completion`이 아닌 값을 돌려주면 `LLMError`를 낸다. 그래서 성공한 호출은 반드시 사용량을 돌려준다.
  - 구현은 `_complete`만 채운다. 비용 한도를 넘었는지 판단하고 에이전트를 멈추는 것은 이 클래스가 아니라 에이전트 구성 요소의 일이다. 이 클래스는 그 판단에 필요한 사용량을 빠짐없이 돌려주는 것까지 맡는다.

## 5. 증권사 연결

[roboframework.broker.client](../../../src/roboframework/broker/client.py)에 있다. 증권사 키를 가진 주문 구성 요소만 `BrokerClient`를 만든다. 주문은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐르며, 이 순서를 지키는 것은 엔진 구성 요소의 일이다.

### 5.1 주문과 계좌 타입

- [AccountMode](../../../src/roboframework/broker/client.py#AccountMode)는 계좌 종류다. `PAPER`(모의투자), `LIVE`(실전 투자).
- [OrderSide](../../../src/roboframework/broker/client.py#OrderSide)는 `BUY`, `SELL`. [OrderType](../../../src/roboframework/broker/client.py#OrderType)은 `MARKET`(시장가), `LIMIT`(지정가).
- [OrderStatus](../../../src/roboframework/broker/client.py#OrderStatus)는 주문 상태다. `PENDING`(접수, 체결 없음), `PARTIALLY_FILLED`(일부 체결), `FILLED`(전부 체결), `CANCELLED`(취소), `REJECTED`(거부). `is_open` 속성은 아직 체결될 수 있는 상태(`PENDING`, `PARTIALLY_FILLED`)에서 참이다.
- [OrderRequest](../../../src/roboframework/broker/client.py#OrderRequest)는 엔진이 내려는 주문이다.
  - 필드: `instrument: Instrument`, `side: OrderSide`, `quantity: Decimal`(0보다 큼), `order_type: OrderType`, `limit_price: Decimal | None`(기본값 `None`), `client_order_id: str`(`require_text`로 검사).
  - 지정가는 `limit_price`가 0보다 커야 하고, 시장가는 `limit_price`가 `None`이어야 한다.
  - `client_order_id`는 엔진이 정하는 주문 식별자다. 엔진이 다시 켜졌을 때 증권사의 주문을 엔진의 기록과 짝짓는 데 쓴다. 구현은 이 값을 증권사에 함께 보내거나, 보낼 수 없으면 증권사 주문 번호와의 짝을 남겨 조회할 때 되살려야 한다.
- [Order](../../../src/roboframework/broker/client.py#Order)는 증권사가 받은 주문과 그 상태다.
  - 필드: `order_id: str`(증권사 주문 번호, `require_text`), `request: OrderRequest`, `status: OrderStatus`, `filled_quantity: Decimal`, `submitted_at: datetime`(시간대 있음).
  - `filled_quantity`는 상태와 맞아야 한다. `PENDING`과 `REJECTED`는 0, `PARTIALLY_FILLED`는 0보다 크고 주문 수량보다 작음, `FILLED`는 주문 수량과 같음, `CANCELLED`는 0 이상 주문 수량 미만. 어기면 `ValueError`.
  - `remaining_quantity` 속성은 주문 수량에서 체결 수량을 뺀 값이다.
- [Position](../../../src/roboframework/broker/client.py#Position)은 보유 종목 하나다. `instrument: Instrument`, `quantity: Decimal`(0이 아님. 음수는 매도 포지션), `average_price: Decimal`(0 이상).
- [CashBalance](../../../src/roboframework/broker/client.py#CashBalance)는 통화 하나의 현금이다. `currency: Currency`, `cash: Decimal`(예수금), `available: Decimal`(주문 가능 금액).
- [AccountSnapshot](../../../src/roboframework/broker/client.py#AccountSnapshot)은 한 시점의 계좌 상태다. 엔진이 다시 켜졌을 때 자기 기록과 맞춰 보는 데 쓴다.
  - 필드: `mode: AccountMode`, `balances`, `positions`, `open_orders`(각각 `CashBalance`, `Position`, `Order`의 튜플. 다른 순서열을 주면 튜플로 바꿔 담는다), `taken_at: datetime`(시간대 있음).
  - 같은 통화의 잔고, 같은 종목의 보유, 같은 주문 번호가 두 번 나오면 `ValueError`, `open_orders`에 `is_open`이 거짓인 주문이 있으면 `ValueError`를 낸다.

### 5.2 BrokerClient

[BrokerClient](../../../src/roboframework/broker/client.py#BrokerClient)는 증권사 계좌 하나에 대한 추상 클래스다. 구현 하나가 계좌 하나에 연결된다. 실패는 [BrokerError](../../../src/roboframework/broker/client.py#BrokerError)나 그 하위 예외로 낸다.

- `__init__(*, allow_live: bool = False)`: 실전 계좌 사용을 켤지 받는다. `bool`이 아니면 `TypeError`. `allow_live` 속성으로 읽는다. 구현이 이 생성자를 부르지 않았으면 `allow_live`는 거짓이다.
- `mode`(추상 속성): 연결된 계좌가 모의인지 실전인지. 설정이 아니라 연결된 계좌로 구현이 판단해 돌려준다.
- `get_balances() -> tuple[CashBalance, ...]`, `get_positions() -> tuple[Position, ...]`, `get_open_orders() -> tuple[Order, ...]`: 잔고, 보유 종목, 미체결 주문을 조회한다. 각각 `_get_balances()`, `_get_positions()`, `_get_open_orders()`를 불러 튜플로 돌려준다. 구현이 그 타입이 아닌 값을 섞어 돌려주거나 `get_open_orders`에 `is_open`이 거짓인 주문이 섞여 오면 `BrokerError`를 낸다.
- `place_order(request: OrderRequest) -> Order`: 주문을 낸다. `OrderRequest`가 아니면 `TypeError`. `_place_order(request)`를 부르고, 돌려받은 값이 `Order`가 아니거나 그 `request`가 보낸 것과 다르면 `BrokerError`를 낸다.
- `cancel_order(order_id: str) -> Order`: 주문을 취소한다. `order_id`를 `require_text`로 검사하고 `_cancel_order(order_id)`를 불러 취소 요청 뒤의 주문 상태를 돌려준다. 돌려받은 값이 `Order`가 아니거나 주문 번호가 다르면 `BrokerError`를 낸다.
- `snapshot() -> AccountSnapshot`: 잔고, 보유 종목, 미체결 주문을 차례로 조회해 [AccountSnapshot](#51-주문과-계좌-타입)으로 묶는다. `taken_at`은 조회를 시작한 UTC 시각이다. 세 조회는 원자적이지 않으므로, 그 사이의 체결은 맞춰 보는 쪽이 다시 조회해 확인한다.
- 구현은 `mode`와 다섯 보호 메서드만 채운다.

### 5.3 실전 계좌 보호

모의투자가 기본이고 실전 투자는 사용자가 직접 켜야 한다. 그래서 `BrokerClient`의 모든 공개 조회·주문 메서드(`get_balances`, `get_positions`, `get_open_orders`, `place_order`, `cancel_order`, `snapshot`)는 보호 메서드를 부르기 전에 계좌를 확인한다.

- `mode`가 `AccountMode`가 아니면 `BrokerError`를 낸다.
- `mode`가 `LIVE`이고 `allow_live`가 거짓이면 [LiveTradingDisabledError](../../../src/roboframework/broker/client.py#LiveTradingDisabledError)(`BrokerError`의 하위 예외)를 내고 증권사를 부르지 않는다.
- 실전 키를 넣었지만 실전 사용을 켜지 않은 설정도 주문 한 건 나가지 않는다. 계좌 종류를 설정이 아니라 연결된 계좌로 판단하기 때문이다.

### 5.4 다시 켜질 때 맞춰 보기

엔진이 다시 켜지면 주문 구성 요소는 새 주문을 내기 전에 `snapshot()`으로 증권사의 실제 잔고, 보유 종목, 미체결 주문을 받아 자기 기록과 맞춰 본다. 미체결 주문은 `client_order_id`로 엔진의 기록과 짝짓는다. 맞춰 보는 규칙(어긋나면 무엇을 따르는지)은 주문 구성 요소를 만드는 작업에서 정한다.

## 6. 시장 데이터 연결

[roboframework.marketdata.source](../../../src/roboframework/marketdata/source.py)에 있다. 종목 정보, 일봉, 분봉을 국내와 미국 시장에서 함께 다룬다. 시세 조회에 증권사 API를 쓰는 구현도 이 클래스를 따로 상속하며, 주문 기능은 갖지 않는다.

- [MarketDataError](../../../src/roboframework/marketdata/source.py#MarketDataError)는 시장 데이터 실패의 기본 예외다. [UnsupportedRequestError](../../../src/roboframework/marketdata/source.py#UnsupportedRequestError)는 구현이 다루지 않는 시장이나 봉 주기를 요청했을 때, [InstrumentNotFoundError](../../../src/roboframework/marketdata/source.py#InstrumentNotFoundError)는 없는 종목을 요청했을 때 낸다. 둘 다 `MarketDataError`의 하위 예외다.
- [MarketDataSource](../../../src/roboframework/marketdata/source.py#MarketDataSource)는 시장 데이터 공급원 하나에 대한 추상 클래스다.
  - `markets`(추상 속성) `-> frozenset[Market]`: 다루는 시장.
  - `intervals`(추상 속성) `-> frozenset[BarInterval]`: 줄 수 있는 봉 주기.
  - `list_instruments(market: Market) -> tuple[InstrumentInfo, ...]`: 시장의 종목 목록. `market`이 `Market`이 아니면 `TypeError`, 다루지 않는 시장이면 `UnsupportedRequestError`. `_list_instruments(market)`의 결과에 `InstrumentInfo`가 아닌 값이나 다른 시장의 종목이 있거나 같은 종목이 두 번 나오면 `MarketDataError`.
  - `get_instrument(market: Market, symbol: str) -> InstrumentInfo`: 종목 하나의 정보. `symbol`은 `require_text`로 검사하고, 시장 검사는 `list_instruments`와 같다. 없는 종목이면 구현이 `InstrumentNotFoundError`를 낸다. `_get_instrument(market, symbol)`의 결과가 `InstrumentInfo`가 아니거나 요청한 시장과 종목 코드가 아니면 `MarketDataError`.
  - `get_bars(instrument: Instrument, interval: BarInterval, start: datetime, end: datetime) -> tuple[Bar, ...]`: `start` 이상 `end` 미만에 시작하는 봉을 시각 순서로 돌려준다.
    - `instrument`, `interval`의 타입이 틀리면 `TypeError`. `start`, `end`는 `require_aware`로 검사하고, `start`가 `end`보다 늦거나 같으면 `ValueError`.
    - 종목의 시장이나 `interval`을 다루지 않으면 `UnsupportedRequestError`.
    - `_get_bars(instrument, interval, start, end)`의 결과에 `Bar`가 아닌 값, 다른 종목이나 주기의 봉, 범위 밖의 봉이 있거나, 시작 시각이 순서대로 늘지 않으면(같은 시각 포함) `MarketDataError`. 공급원의 데이터 오류가 학습 데이터에 조용히 섞이지 않게 하기 위해서다.
    - 거래가 없던 구간의 봉은 빠질 수 있다. 빈 튜플도 올바른 결과다.
  - 구현은 두 추상 속성과 세 보호 메서드만 채운다.

## 7. 테스트

단위 테스트는 [엔진 설계의 테스트](Engine.md#4-테스트) 배치를 따른다. 추상 클래스는 테스트 파일 안의 가짜 구현으로 약속(입력 검사, 결과 검사, 실전 계좌 보호)을 확인한다. 테스트는 외부 API와 실전 계좌를 부르지 않는다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_market](../../../tests/unit/roboframework/test_market.py) | [3. 공통 시장 타입](#3-공통-시장-타입): 검사 함수, 시장의 시간대와 통화, 종목의 자산 종류별 필드 규칙, 종목 설명, 봉의 가격 관계와 일봉 시각 |
| [llm/test_client](../../../tests/unit/roboframework/llm/test_client.py) | [4. LLM 연결](#4-llm-연결): 메시지와 사용량 검사, 사용량 더하기, `complete`의 입력 검사와 결과 검사, 실패 사용량, 증권사 패키지를 가져오지 않음 |
| [broker/test_client](../../../tests/unit/roboframework/broker/test_client.py) | [5. 증권사 연결](#5-증권사-연결): 주문 요청과 주문 상태 규칙, 계좌 상태 검사, 조회와 주문, 실전 계좌 보호 |
| [marketdata/test_source](../../../tests/unit/roboframework/marketdata/test_source.py) | [6. 시장 데이터 연결](#6-시장-데이터-연결): 종목 조회, 봉 조회의 입력 검사와 결과 검사 |
