# 외부 연결 설계

이 문서는 엔진이 갈아 끼우는 외부 연결 세 가지(LLM, 증권사, 시장 데이터)의 추상 클래스와 이들이 함께 쓰는 공통 시장 타입의 상세 설계다. 모듈 구조, 공개 심볼과 그 동작, 구현을 더하는 방법, 테스트를 정한다. 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 세 연결은 추상 클래스로 정한다. 실제 구현(LLM은 Gemini, 증권사는 한국투자증권, 시장 데이터는 국내 공공데이터포털·한국투자증권과 미국 FMP)은 이 클래스를 상속해 같은 패키지 안의 모듈로 더한다. 첫 구현은 한국투자증권 시장 데이터다([6.1 한국투자증권 시장 데이터](#61-한국투자증권-시장-데이터)). 호출 단위가 추상 클래스와 맞지 않는 공급원은 상속하지 않고 이유를 적는다([6.2 공공데이터포털 일봉](#62-공공데이터포털-일봉원주가)).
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
│   ├── __init__.py        # client·gemini·budget·settings의 공개 심볼을 다시 내보냄
│   ├── client.py          # LLMClient와 메시지·사용량·오류 타입
│   ├── gemini.py          # Gemini 구현(GeminiClient)
│   ├── budget.py          # 비용 한도 겉싸개(BudgetedLLM)와 비용 기록(CostLedger), 무료 등급의 허락 목록
│   ├── settings.py        # 한도·모델·값 표·무료 등급 설정(LLMSettings, LLMTier)
│   ├── check.py           # 연결 시험 명령(4.9)
│   └── __main__.py        # python -m roboframework.llm
├── broker/
│   ├── __init__.py
│   ├── client.py          # BrokerClient와 주문·잔고 타입
│   ├── kis_account.py     # 한국투자증권 계좌의 조회와 응답 읽기. 모의와 실전이 함께 씀(KisAccount)
│   ├── kis.py             # 한국투자증권 모의투자 계좌 구현(KisPaperBroker)과 확인 명령
│   ├── kis_orders.py      # 주문, 취소, 주문 기록. 모의와 실전이 함께 씀(KisOrderAccount, 5.5.11)
│   ├── kis_live.py        # 한국투자증권 실전 계좌 구현(KisLiveBroker, 5.6)과 주문의 자물쇠
│   └── kis_us.py          # 한국투자증권 미국 모의 보유 조회
├── notify/
│   ├── __init__.py
│   ├── live.py            # 모의와 실전을 가르는 글과 버튼(8.7)
│   └── telegram.py        # 텔레그램 봇(TelegramBot)과 시험 명령
├── accounts/
│   ├── __init__.py
│   └── supabase.py        # Supabase 회원 계정의 가입·로그인·세션(SupabaseAuth)
├── papers/
│   ├── __init__.py
│   └── arxiv.py           # arXiv 새 논문의 메타데이터 받기(ArxivClient, 11절)
supabase/                  # 저장소 루트. Supabase에 붙여 넣는 SQL(10절)
├── README.md              # 사용자가 실행하는 순서
└── migrations/            # 투자 이력 표와 행 수준 보안
└── marketdata/
    ├── __init__.py
    ├── source.py          # MarketDataSource
    ├── http.py            # 구현들이 함께 쓰는 HTTP 요청·응답과 키 검사
    ├── pacing.py          # 구현들이 함께 쓰는 호출 간격
    ├── files.py           # 연결들이 함께 쓰는 주인만 읽는 파일 쓰기
    ├── kis.py             # 한국투자증권 구현(KisMarketDataSource)과 토큰·호출 간격(KisSession)
    ├── kis_realtime.py    # 한국투자증권 실시간 웹소켓(KisRealtimeClient)
    ├── kis_dividends.py   # 한국투자증권 배당일정의 값과 읽기(KisDividend, 6.1.16)
    ├── kis_flows.py       # 한국투자증권 투자자별 매매, 공매도, 신용 잔고, 대차 거래(6.1.17)
    ├── dart_financials.py # DART 다중회사 주요계정의 값과 읽기(DartAccount, 6.6)
    ├── dart_xbrl.py       # DART 재무제표 원본(XBRL)의 일곱 계정 읽기(DartXbrlAccount, 6.7)
    ├── datagokr.py        # 공공데이터포털 원주가 일봉(DataGoKrDailyPriceSource)
    ├── fmp.py             # FMP 미국 주식·ETF의 일봉(FmpMarketDataSource)
    └── dart.py            # DART 공시 목록과 회사 고유번호(DartDisclosureSource)와 확인 명령
```

- [roboframework.market](../../../src/roboframework/market.py)은 세 연결과 투자 모델 명세(M1-T3)가 함께 쓰는 타입을 둔다. 세 연결 패키지를 가져오지 않는다.
- 연결마다 하위 패키지를 둔다. 추상 클래스는 [llm.client](../../../src/roboframework/llm/client.py), [broker.client](../../../src/roboframework/broker/client.py), [marketdata.source](../../../src/roboframework/marketdata/source.py)에 있고, 나중에 더할 구현(예: `llm/gemini.py`)도 같은 패키지 안의 모듈로 둔다. 패키지 루트 [llm](../../../src/roboframework/llm/__init__.py), [broker](../../../src/roboframework/broker/__init__.py), [marketdata](../../../src/roboframework/marketdata/__init__.py)는 추상 모듈의 공개 심볼을 다시 내보내므로 `from roboframework.broker import BrokerClient`처럼 가져온다.
- `roboframework.llm`은 `roboframework.broker`(와 `trading`, `risk`)를 가져오지 않는다. redirect를 따라가지 않는 처리기를 함께 쓰려고 `roboframework.marketdata.http`만 가져온다(표준 라이브러리와 `market`, `marketdata.source`만 따라 올라온다). LLM이 주문 경로와 이어지지 않게 하기 위해서다([4. LLM 연결](#4-llm-연결)).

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
  - 해시는 객체마다 처음 부를 때 한 번 세어 두고 다시 쓴다. 백테스트에서 종목을 딕셔너리 키로 수백만 번 찾으므로, 부를 때마다 필드 8개의 튜플을 새로 만들지 않게 하기 위해서다(E750). 값은 데이터클래스가 만드는 해시와 같은 `hash((market, symbol, asset_class, underlying, expiry, strike, right, multiplier))`라서, 같은 값이면 같은 해시이고 집합과 딕셔너리의 순서도 그대로다.
    - 세어 둔 값은 필드가 아닌 슬롯(`_hash_value`)에 둔다. 그래서 `==`, `repr`, `dataclasses.fields`·`asdict`에 들지 않는다.
    - pickle과 복사는 필드만 옮기고 세어 둔 값은 옮기지 않는다. 문자열 해시는 프로세스마다 달라서, 다른 프로세스에서 읽은 객체는 그곳에서 다시 세야 하기 때문이다. `dataclasses.replace`는 새 객체를 만들므로 새로 센다.
    - 얼린 객체라 필드와 세어 둔 값 모두 보통의 대입으로 바꿀 수 없다. 필드는 `FrozenInstanceError`, 세어 둔 값은 슬롯 데이터클래스의 얼린 `__setattr__`가 내는 `TypeError`로 막힌다.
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

[roboframework.llm.client](../../../src/roboframework/llm/client.py)에 있다. LLM은 전략과 모델을 만드는 데만 쓰고 실시간 주문을 정하지 않는다. 그래서 이 패키지는 증권사 연결과 주문 코드(`broker`, `trading`, `risk`)를 가져오지 않고, `LLMClient`는 주문과 이어지는 인자나 결과를 갖지 않는다. M5의 에이전트는 모두 [4.3 비용 한도](#43-비용-한도)의 `BudgetedLLM`으로만 LLM을 부른다.

- [Role](../../../src/roboframework/llm/client.py#Role)은 메시지를 쓴 쪽이다. `SYSTEM`, `USER`, `ASSISTANT`.
- [Message](../../../src/roboframework/llm/client.py#Message)는 대화 메시지 하나다. `role: Role`, `content: str`(빈 문자열이면 `ValueError`).
- [Usage](../../../src/roboframework/llm/client.py#Usage)는 호출 하나가 쓴 토큰 수다. 비용 한도는 이 값으로 센다.
  - `input_tokens: int`는 값을 매기는 입력 토큰 모두(캐시에서 읽은 것 포함), `output_tokens: int`는 값을 매기는 출력 토큰 모두(생각 토큰 포함)다.
  - `cached_input_tokens: int = 0`은 `input_tokens` 가운데 캐시에서 읽은 것, `thought_tokens: int = 0`은 `output_tokens` 가운데 생각 토큰이다. 각각 그 전체를 넘으면 `ValueError`다.
  - 모두 0 이상의 `int`여야 한다(`bool`은 `TypeError`).
  - `total_tokens` 속성은 `input_tokens + output_tokens`다.
  - `+`로 두 사용량을 더한 새 `Usage`를 만든다.
- [Completion](../../../src/roboframework/llm/client.py#Completion)은 호출 결과다. `text: str`, `usage: Usage`, `model: str`(실제로 응답한 모델 이름, `require_text`로 검사).
- [LLMError](../../../src/roboframework/llm/client.py#LLMError)는 LLM 호출 실패다.
  - `usage: Usage | None`: 실패한 호출에서도 공급자가 센 사용량. 실패한 호출도 비용이 들 수 있으므로 한도 계산에서 빠지지 않게 하기 위해서다.
  - `kind: str`: 실패의 종류([LLMFailure](../../../src/roboframework/llm/client.py#LLMFailure)의 값, `StrEnum`). `blocked`(안전 차단 등으로 막힘), `truncated`(길이 끝 등으로 잘림), `empty`(글이 없는 응답), `rate_limit`(429), `server`(5xx), `auth`(401·403), `bad_request`(그 밖의 4xx), `network`(연결 실패·시간 초과), `malformed`(응답 모양이 틀림), `budget`(비용 한도), `ledger`(비용 기록을 읽거나 쓰지 못함), `not_allowed`(무료 등급을 허락하지 않은 `caller`나 무료 등급에 없는 모델, [4.8](#48-무료-등급)), `unknown`.
  - `retryable: bool`: 다시 불러도 되는 실패인지. 429와 5xx만 참이다.
  - `cause: LLMCause | None`: 실패의 원인을 우리가 고른 낱말로 나눈 것([LLMCause](../../../src/roboframework/llm/client.py#LLMCause)): `busy`(붐빔, 503), `daily_quota`(하루 한도, 429), `minute_quota`(분 한도, 429), `timeout`(시간 초과). 모르면 `None`이다. 글에도 "붐빔(busy)"처럼 넣는다. `retry_after_seconds: float | None`은 공급자가 알려 준 다시 불러도 되는 때까지의 초(`RetryInfo.retryDelay`)다.
  - `lost: bool`: 요청이 공급자에 닿았을 수 있는데 답을 잃어 사용량을 모르는지(연결이 끊김, 시간 초과, 5xx, 읽을 수 없는 200 응답). 비용 한도는 이때 잡아 둔 만큼 쓴 것으로 센다.
  - [LLMBudgetError](../../../src/roboframework/llm/client.py#LLMBudgetError)는 `LLMError`의 하위 예외다. 한도를 넘어서(`kind="budget"`)나 기록을 읽거나 쓰지 못해서(`kind="ledger"`) 부르지 않았을 때 낸다. 이때는 공급자를 부르지 않았다.
- [LLMClient](../../../src/roboframework/llm/client.py#LLMClient)는 LLM 공급자 하나에 대한 추상 클래스다.
  - `model: str` 속성은 부를 모델 이름이다. 비용 한도가 값 표에서 이 이름을 찾는다.
  - [default_timeout_seconds](../../../src/roboframework/llm/client.py#LLMClient.default_timeout_seconds) 속성은 부를 때 한 시도의 한도를 주지 않았을 때 구현이 쓰는 시간(초)이다. 모르면 `None`(기본)이고, `GeminiClient`는 만들 때의 `timeout_seconds`다.
  - `complete(messages: Sequence[Message], *, max_output_tokens: int, timeout_seconds=None, total_timeout_seconds=None, response_schema=None, thinking_level=None) -> Completion`은 메시지를 보내 응답 하나를 받는다. 뒤의 넷을 주지 않으면 넣기 전과 요청과 결과가 같다.
    - `timeout_seconds: float | None`은 한 시도의 시간 한도(초), `total_timeout_seconds: float | None`은 다시 부르기와 그 사이의 기다림까지 합친 전체의 한도(초)다. 둘 다 0보다 크고 [MAX_TIMEOUT_SECONDS](../../../src/roboframework/llm/client.py#MAX_TIMEOUT_SECONDS)(3,600초) 이하인 수여야 하고(`bool`은 `TypeError`, 위쪽 끝을 넘으면 `ValueError`), 없으면 한 시도는 구현의 기본(Gemini 120초), 전체는 한도가 없다. 전체 한도는 다시 부르기를 하는 [4.3](#43-비용-한도)의 겉싸개가 지킨다. 다시 부르지 않는 구현에서는 한 시도의 한도와 같이 쓰인다(둘 중 짧은 것).
    - `response_schema: Mapping[str, object] | None`은 JSON 답의 스키마([JSON Schema](https://json-schema.org/)의 부분 집합)다. 주면 공급자의 JSON 출력 모드로 보내고 답의 글(JSON 글)을 그대로 `Completion.text`로 돌려준다. **답이 JSON인지, 스키마에 맞는지는 연결이 보지 않고 부르는 쪽이 다시 본다.** JSON으로 바꿀 수 없는 값이 있으면 `TypeError`다.
    - `thinking_level: ThinkingLevel | str | None`은 생각의 깊이([ThinkingLevel](../../../src/roboframework/llm/settings.py#ThinkingLevel): `minimal`, `low`, `medium`, `high`, `xhigh`)다. 모델마다 받는 값이 다르다([4.1](#41-공식-문서에서-확인한-것)).
    - 이 넷은 [CallOptions](../../../src/roboframework/llm/client.py#CallOptions)로 묶여 구현의 `_complete`에 넘어간다. 스키마는 칸의 차례를 준 대로 보낸다(가나다순으로 바꾸지 않는다. 까닭을 먼저 쓰게 하는 스키마처럼 차례가 뜻을 가질 수 있다).
  - [check_options](../../../src/roboframework/llm/client.py#LLMClient.check_options)`(options)`는 보내기 전에 알 수 있는 틀린 인자를 거절한다. 기본은 아무것도 하지 않고, `GeminiClient`는 모델 표가 받지 않는 생각 값을 `bad_request`로 거절한다. [4.3](#43-비용-한도)의 겉싸개는 기록에 잡기 전에 이것을 부른다.
    - `messages`가 비면 `ValueError`, `Message`가 아닌 항목이 있으면 `TypeError`를 낸다.
    - `max_output_tokens`가 `int`가 아니면(`bool` 포함) `TypeError`, 0 이하면 `ValueError`를 낸다.
    - 검사를 통과하면 `_complete(messages: tuple[Message, ...], max_output_tokens: int, options: CallOptions) -> Completion`을 부른다. 구현이 `Completion`이 아닌 값을 돌려주면 `LLMError`를 낸다. 그래서 성공한 호출은 반드시 사용량을 돌려준다.
  - 구현은 `_complete`만 채운다. 막히거나 잘린 응답은 성공으로 돌려주지 않고 `LLMError`(쓴 토큰은 `usage`)를 낸다. 다시 부르기는 구현이 하지 않고 [4.3](#43-비용-한도)의 겉싸개가 한다. 다시 부를 때마다 비용을 따로 잡고 세기 위해서다.

### 4.1 공식 문서에서 확인한 것

본 날짜: 2026-12-25. 출처는 Google AI Studio의 Gemini API 문서다(`ai.google.dev`의 문서 주소가 `aistudio.google.com/docs`로 옮겨졌다).

- [generateContent 참조](https://aistudio.google.com/api-reference/generate-content): 경로 `POST /v1beta/models/{model}:generateContent`. 요청 `contents[]`(각 `Content`는 `role`이 `user`나 `model`, `parts[].text`), `generationConfig.maxOutputTokens`(후보 하나의 최대 토큰), `generationConfig.thinkingConfig`(`includeThoughts`, `thinkingBudget`, `thinkingLevel`). 응답 `candidates[].content.parts[]`, `candidates[].finishReason`(`STOP`은 정상 끝, `MAX_TOKENS`는 길이 끝, `SAFETY`·`RECITATION`·`BLOCKLIST`·`PROHIBITED_CONTENT`·`SPII`·`LANGUAGE`·`OTHER` 등은 막힘, `CONTINUATION`은 요청 한도에서 멈춤), `promptFeedback.blockReason`(`SAFETY`, `OTHER`, `BLOCKLIST`, `PROHIBITED_CONTENT`, `IMAGE_SAFETY`), `modelVersion`, `responseId`.
- 같은 문서의 `usageMetadata`: `promptTokenCount`(입력, 캐시 포함), `cachedContentTokenCount`(입력 가운데 캐시), `candidatesTokenCount`(후보 출력), `toolUsePromptTokenCount`(도구 쓰기 입력), `thoughtsTokenCount`(생각 토큰), `totalTokenCount`(입력, 도구 쓰기 입력, 생각, 후보의 합).
- [API 키](https://aistudio.google.com/docs/api-key): 키는 머리 `x-goog-api-key`로 보낸다. 기본 주소 `https://generativelanguage.googleapis.com/v1beta/`.
- [API 오류](https://aistudio.google.com/docs/api-errors)와 [문제 해결](https://aistudio.google.com/docs/troubleshooting): 400·401·402·403·404는 그대로 다시 부르지 말 것, 429와 500·503은 지수적으로 늘리는 간격으로 다시 부를 것, 504는 기한을 늘릴 것. 오류 본문은 `{"error": {"code": <글>, "message": <글>}}`이다. 옛 모양 `{"error": {"code": <수>, "message", "status": "RESOURCE_EXHAUSTED"}}`도 읽는다(추정: 옛 v1beta의 모양).
- [가격](https://aistudio.google.com/docs/pricing)(유료, Standard, 100만 토큰당 달러, 출력은 생각 토큰 포함): `gemini-3.5-flash-lite` 입력 0.30, 출력 2.50, 캐시 0.03. `gemini-3.1-flash-lite` 입력 0.25, 출력 1.50, 캐시 0.025. `gemini-3.6-flash`와 `gemini-3.8-flash` 입력 0.75, 출력 3.75, 캐시 0.075(2026-12-31까지), 2027-01-01부터 입력 1.50, 출력 7.50, 캐시 0.15. `gemini-2.5-flash`와 `gemini-2.5-pro`는 지금 가격 표에 없다.
- [가격](https://aistudio.google.com/docs/pricing)의 무료 등급(Free Tier, 2026-12-25에 원문으로 다시 봄): 무료 등급의 줄은 "Used to improve our products"가 "Yes"다(보낸 글과 답이 제품 개선에 쓰인다). 글 모델 가운데 입력·출력이 "Free of charge"인 것은 `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-3-flash-preview`, `gemini-2.5-flash-lite`다. Gemma 4도 "Free of charge"이지만 그 절에 모델 ID가 적혀 있지 않다. `gemini-4-carbon`, `gemini-4-neon`, `gemini-3.1-pro-preview`는 "Not available"이다. 등급은 키가 아니라 그 키의 프로젝트에 결제가 이어졌는지로 정해지고, 하루 한도는 태평양 시각 자정에 새로 세며, 한도 숫자는 모델마다 AI Studio의 화면에서만 보인다(리드가 rate-limits, billing, terms 문서에서 봄).
- [generateContent 참조](https://aistudio.google.com/api-reference/generate-content)의 JSON 답과 생각(2026-12-25에 봄): `generationConfig.responseMimeType`이 `"application/json"`이면 후보의 글이 JSON이다. 스키마는 `generationConfig.responseJsonSchema`(객체)로 준다(`responseSchema`는 "internal detail"이니 `responseJsonSchema`를 쓰라고 적혀 있다). `generationConfig.thinkingConfig.thinkingLevel`은 `MINIMAL`(little to no thinking), `LOW`, `MEDIUM`, `HIGH`, `XHIGH`이고 Gemini 3 이후 모델에 권하며, 생각을 지원하지 않는 모델에 주면 오류다.
- [구조화된 출력](https://aistudio.google.com/docs/structured-output): 받는 스키마 낱말은 `type`(string, number, integer, boolean, object, array, null), `title`, `description`, `properties`, `required`, `additionalProperties`, `enum`, `format`, `minimum`, `maximum`, `items`, `prefixItems`, `minItems`, `maxItems`, `anyOf`, `oneOf`(anyOf처럼 다룸)다. `minLength`, `maxLength`, `minProperties`, `maxProperties`, `uniqueItems`, `contains` 등은 오류 없이 지워지고, `allOf`는 지키지 않는다. 너무 크거나 깊은 스키마는 `400 INVALID_ARGUMENT`다(이 연결에서는 `bad_request`). 그래서 지켜지지 않는 낱말이 있어도 부르는 쪽이 다시 검사해야 한다. (이 문서의 REST 예는 `interactions` 끝점의 `response_format`이다. 이 연결은 `generateContent`의 칸을 쓴다.)
- [생각](https://aistudio.google.com/docs/thinking)의 모델 표(2026-12-25에 봄). 문서에 생각을 완전히 끄는 값은 없고, 가장 적은 것은 `minimal`("Near-off thinking")이다:

| 모델 | 기본 | 받는 값 |
| --- | --- | --- |
| `gemini-3.8-flash` | 켬(medium) | low, medium, high (`minimal`은 받지 않음) |
| `gemini-3.6-flash` | 켬(medium) | minimal, low, medium, high |
| `gemini-3.5-flash-lite` | 켬(minimal) | minimal, low, medium, high |
| `gemini-3.1-flash-lite` | 켬(minimal) | minimal, low, medium, high |

- [생각](https://aistudio.google.com/docs/thinking): 최대 출력 토큰은 "생각 토큰을 포함해 응답이 만들 수 있는 최대 토큰 수"이고, 생각 토큰은 출력 값으로 매긴다. 그래서 최악의 출력은 `maxOutputTokens`이고 생각 여유의 기본은 0이다.
- 추정(문서에서 확인하지 못함):
  - 토큰 수가 UTF-8 바이트 수를 넘지 않는다는 것. 입력 어림에 쓴다.
  - 실패한 요청(4xx, 429)은 값을 매기지 않는다는 것. 5xx와 끊긴 답은 넉넉히 잡아 둔 만큼 쓴 것으로 센다.
  - `toolUsePromptTokenCount`는 입력 값으로, `totalTokenCount`가 나머지의 합보다 크면 그 차이는 출력 값으로 센다(넉넉히).

### 4.2 Gemini 구현

[roboframework.llm.gemini](../../../src/roboframework/llm/gemini.py)의 [GeminiClient](../../../src/roboframework/llm/gemini.py#GeminiClient)다. 표준 라이브러리(`urllib`)만 쓴다.

- **3xx를 따라가지 않는다.** urllib은 301·302·303(POST)과 301~308(GET)을 따라가며 머리(`x-goog-api-key` 포함)를 다른 호스트에도 그대로 보낸다. 그래서 [urllib_http](../../../src/roboframework/llm/gemini.py#urllib_http)는 연결들이 함께 쓰는 [open_without_redirects](../../../src/roboframework/marketdata/http.py#open_without_redirects)로 열고 3xx를 응답으로 돌려준다. 3xx는 `bad_request`이고 값이 들지 않는다.
- 만들기: `GeminiClient(*, api_key: str, model: str, tier=LLMTier.PAID, http=None, timeout_seconds=120, base_url="https://generativelanguage.googleapis.com/v1beta/")`. `tier`는 그 키의 등급이고 `tier` 속성으로 읽는다([4.8](#48-무료-등급)). `http`는 [HttpRequest](../../../src/roboframework/llm/gemini.py#HttpRequest)를 받아 [HttpResponse](../../../src/roboframework/llm/gemini.py#HttpResponse)를 돌려주는 함수이고 테스트가 바꾼다. 기본은 [urllib_http](../../../src/roboframework/llm/gemini.py#urllib_http)다(HTTP 오류 상태도 응답으로 돌려준다). 모델 이름은 영숫자와 `.`, `-`, `_`만 된다([require_model_name](../../../src/roboframework/llm/settings.py#require_model_name)). `repr`은 `GeminiClient(model='…')`이고 키를 넣지 않는다.
- [from_env](../../../src/roboframework/llm/gemini.py#GeminiClient.from_env)`(model, *, tier=LLMTier.PAID, lookup=None, **options)`: 유료는 키를 `get_secret("GEMINI_API_KEY")`([KEY_NAME](../../../src/roboframework/llm/gemini.py#KEY_NAME))로만, 무료는 `get_secret("GEMINI_FREE_API_KEY")`([FREE_KEY_NAME](../../../src/roboframework/llm/gemini.py#FREE_KEY_NAME))로만 읽는다. 한 등급은 다른 등급의 키 이름을 읽지 않는다. 없거나 읽지 못하면 `LLMError(kind="auth")`이고 글에는 키 이름만 넣고 값이나 원인 예외의 글을 넣지 않는다.
- 요청: `SYSTEM` 메시지들은 줄바꿈으로 이어 `systemInstruction.parts[0].text`에, 나머지는 차례대로 `contents[]`(`USER`는 `user`, `ASSISTANT`는 `model`)에 넣는다. `SYSTEM` 메시지뿐이면 `ValueError`다. `generationConfig.maxOutputTokens`는 `max_output_tokens`다. 키는 머리 `x-goog-api-key`로만 보내고 주소에 넣지 않는다.
- 응답:
  - 200이고 `promptFeedback.blockReason`이 있으면 `blocked`. 후보가 없으면 `empty`.
  - 첫 후보에 글(생각 부분을 뺀 글, 공백만은 아님)이 있는데 `usageMetadata`의 `promptTokenCount`나 `candidatesTokenCount`가 없거나 0이면, 끝난 까닭(`STOP`, 잘림, 막힘)과 상관없이 성공이 아니라 `malformed`이고 `lost=True`다(사용량은 담지 않고 잡아 둔 만큼 센다). `usageMetadata`가 `{}`이거나 한 칸만 있는 때도 같다. 글이 없고 생각만 한 답과 입력이 막힌 답은 받은 사용량으로 센다.
  - 첫 후보의 `finishReason`이 `STOP`이 아니면: `MAX_TOKENS`·`CONTINUATION`은 `truncated`, 그 밖은 `blocked`(모르는 값 포함).
  - 글은 첫 후보의 `parts[].text`를 잇되 `thought: true`인 부분은 뺀다. 빈 글(공백만 포함)이면 `empty`.
  - `usageMetadata`가 `{}`이거나 토큰이 모두 0이면 사용량이 없는 것으로 본다(글도 생각도 없는 빈 답이어도 0원이 아니라 잡아 둔 만큼 센다).
  - 모두 `usageMetadata`가 있으면 그 사용량을 `LLMError.usage`에 담는다. 200인데 `usageMetadata`가 없으면 공급자가 처리해 값이 들었을 수 있으므로 막힘·잘림·빈 응답도 `lost=True`다(0원으로 세지 않고 잡아 둔 만큼 센다). 성공이면 `Completion(model=modelVersion 또는 부른 모델)`. 글은 있는데 `usageMetadata`가 없으면 셀 수 없으므로 성공으로 돌려주지 않고 `malformed`(`lost=True`)다.
  - JSON이 아니거나 모양이 틀린 200은 `malformed`이고 `lost=True`(사용량을 모름).
- 부를 때의 인자([CallOptions](../../../src/roboframework/llm/client.py#CallOptions)):
  - `response_schema`를 주면 `generationConfig`에 `responseMimeType: "application/json"`과 `responseJsonSchema: <스키마>`를 더한다. 답의 글은 그대로 돌려준다. **JSON 답 형식을 주지 않으면 JSON을 달라고 해도 답이 코드 울타리(```json … ```)로 싸여 올 수 있다**(2026-12-25에 리드가 재니 12번 가운데 6번쯤). 답을 JSON으로 읽을 곳은 `response_schema`를 준다.
  - `thinking_level`을 주면 `generationConfig.thinkingConfig.thinkingLevel`에 대문자 값(`MINIMAL` 등)을 넣는다. 위 표([4.1](#41-공식-문서에서-확인한-것))의 모델([THINKING_LEVELS](../../../src/roboframework/llm/gemini.py#THINKING_LEVELS))이 받지 않는 값이면 보내지 않고 `bad_request`다(값이 들지 않음). 표에 없는 모델은 그대로 보내고 공급자의 답을 따른다.
  - `timeout_seconds`(없으면 만들 때의 `timeout_seconds`)를 요청의 `timeout_seconds`로 쓴다. 부를 때 `timeout_seconds`나 `total_timeout_seconds`를 주면 둘 중 짧은 것을 **벽시계 한도**로도 지킨다: `http` 함수를 따로 띄운 스레드에서 부르고 그 시간 안에 끝나지 않으면 기다리지 않고 `network`(`lost=True`, "timed out after <초> s")를 낸다(urllib의 시간 초과는 한 번의 읽기마다라, 조금씩 오는 답은 그것만으로는 끝나지 않는다). 그 스레드는 기다리지 않고 버린다(`daemon`). 기본 HTTP(`urllib_http`)면 아래의 전체 한도도 이 값이라 연결이 끊기고 스레드가 끝난다. 인자를 주지 않으면 `http` 함수를 부르는 스레드에서 부른다.
  - **요청 하나의 전체 한도**(I82): 부를 때 시간을 주지 않아도, 조금씩 끝없이 오는 답에 붙들리지 않게 `urllib_http`가 이름 찾기부터 본문을 다 받을 때까지를 묶는다. 한도는 `HttpRequest.total_seconds`이고, 비었으면 `timeout_seconds`(기본 120초)에 [BODY_SECONDS](../../../src/roboframework/llm/gemini.py#BODY_SECONDS)(60초)를 더한 것(기본 180초)이다. 답은 한 번에 오므로(스트리밍을 쓰지 않음) 생각하는 모델은 첫 바이트까지가 오래 걸린다. 그 기다림(`timeout_seconds`)은 줄이지 않고, 첫 바이트 뒤 본문을 받을 시간만 더한다. 벽시계 한도를 주었으면 그 값이다.
  - 한도를 넘으면 소켓의 시간 초과와 같은 `TimeoutError`라 `network`의 `timeout`, `lost=True`, `retryable=False`다. 비용은 잡아 둔 만큼, 부른 수는 한 번으로 남는다(요청이 닿았는지 모름). 연결을 끊고, 한도 뒤에 이어진 연결로는 요청을 보내지 않는다. 방법은 [6.1.2](#612-http와-호출-간격)의 `within_total`을 함께 쓴다.
- 사용량([usage_from](../../../src/roboframework/llm/gemini.py#usage_from)): `input_tokens = promptTokenCount + toolUsePromptTokenCount`, `cached_input_tokens = cachedContentTokenCount`(입력보다 크면 입력으로 자름), `output_tokens = candidatesTokenCount + thoughtsTokenCount`에 `totalTokenCount`가 이 합들보다 크면 그 차이를 더함, `thought_tokens = thoughtsTokenCount`. 빠진 칸은 0으로 읽는다(다만 글이 있는 답은 위의 규칙대로 입력과 후보 칸이 0보다 커야 한다). 수가 아닌 칸은 `malformed`.
- 오류 응답: 429는 `rate_limit`, 5xx는 `server`(`lost=True`), 401·403은 `auth`, 그 밖은 `bad_request`. 원인([LLMCause](../../../src/roboframework/llm/client.py#LLMCause))은 오류 본문의 정해진 칸으로만 정한다([error_cause](../../../src/roboframework/llm/gemini.py#error_cause)):
  - 503은 `busy`(붐빔). 2026-12-25의 실제 답은 `{"error": {"code": 503, "message": "This model is currently experiencing high demand…", "status": "UNAVAILABLE"}}`였다.
  - 429는 `error.details[]`의 `@type`이 `type.googleapis.com/google.rpc.QuotaFailure`인 것의 `violations[].quotaId`에 `PerDay`가 있으면 `daily_quota`(하루 한도), `PerMinute`가 있으면 `minute_quota`(분 한도), 둘 다 없으면 원인 없음이다. 실제 답의 `quotaId`는 `GenerateRequestsPerDayPerProjectPerModel-FreeTier`, `quotaValue`는 `"20"`(글)이었다. `quotaValue`는 `0`~`9`로만 된 9자리까지의 글일 때만 수로 읽고, 그 밖(`"²"` 같은 다른 숫자 글자, 아주 긴 숫자)은 버린다. 같은 `details[]`의 `type.googleapis.com/google.rpc.RetryInfo`의 `retryDelay`(`"78604s"` 꼴)를 `retry_after_seconds`로 읽는다. 하루 한도의 429는 다시 불러도 안 되므로 `retryable=False`다.
  - 우리 시간 한도에 걸린 것(아래 벽시계 한도)과 소켓의 `TimeoutError`는 `network`의 `timeout`(시간 초과)이다.
  - 본문이 JSON이 아니거나 `details`의 모양이 틀린 429도 `rate_limit`인 `LLMError`(원인 없음, 다시 부를 수 있음)다. 모양이 틀린 칸은 건너뛴다.
  - 글에는 상태, 오류 코드, 원인 낱말, 하루 한도의 수(`quotaValue`가 숫자일 때)만 넣는다. 공급자의 `message`는 넣지 않는다. 둘 다 다시 부를 수 있는 것은 429와 5xx뿐이다. 글에는 상태 번호와 오류 코드(영숫자와 `_`만, 64자까지)만 넣고 공급자의 오류 글은 넣지 않는다(요청을 되풀이해 담을 수 있다).
- 연결 실패와 시간 초과는 `network`이고 `retryable=False`, `lost=True`다. 요청이 닿았는지 모르므로 다시 부르지 않는다. 글에는 예외의 이름만 넣고, 원인 예외를 잇지 않는다(`from None`).

### 4.3 비용 한도

[roboframework.llm.budget](../../../src/roboframework/llm/budget.py)의 [BudgetedLLM](../../../src/roboframework/llm/budget.py#BudgetedLLM)이다. `LLMClient`를 상속한 겉싸개로, 안의 클라이언트를 부르기 전에 비용을 잡아 두고 부른 뒤 실제 사용량으로 바꾼다.

- 만들기: `BudgetedLLM(inner: LLMClient, *, settings: LLMSettings, ledger: CostLedger, caller: str, sleep=time.sleep, clock=None)`. `caller`는 부른 쪽의 이름(영숫자와 `.`, `-`, `_`, 64자까지)이다. `inner.model`이 값 표에 없으면 만들 때 `LLMBudgetError(kind="budget")`를 낸다.
- 한 번의 시도(`_complete`가 시도마다 되풀이):
  1. 최악의 비용을 셈한다. 입력 어림([estimate_input_tokens](../../../src/roboframework/llm/budget.py#estimate_input_tokens))은 메시지 글의 UTF-8 바이트 수에 메시지마다 16을 더한 것, 출력은 `max_output_tokens + thinking_reserve_tokens`다. 값은 부르는 때(KST)의 값 표, 캐시 할인 없이 센다. 비용은 [cost_krw](../../../src/roboframework/llm/budget.py#cost_krw)로 `(입력 − 캐시 입력) × 입력 값 + 캐시 입력 × 캐시 값 + 출력 × 출력 값`을 100만으로 나누고 환율을 곱한다.
  2. 기록을 잠그고, 오늘(KST)과 이번 달(KST)에 이미 쓴 것(잡아 둔 것 포함)에 최악의 비용을 더해 하루 한도나 한 달 한도를 넘으면 잡지 않고 `LLMBudgetError(kind="budget")`를 낸다. 넘지 않으면 잡아 둔 것을 기록에 쓰고(디스크까지) 잠금을 푼다. 기록을 읽거나 쓰지 못하면 `LLMBudgetError(kind="ledger")`이고 부르지 않는다.
  3. 안의 클라이언트를 부른다.
  4. 결과를 기록에 쓴다(잡아 둔 것을 바꿈). 성공이면 `Completion.usage`, `LLMError`이면 `usage`가 있으면 그것, 없고 `lost`면 잡아 둔 만큼, 없고 `lost`가 아니면 0이다. 그 밖의 예외(구현의 버그 등)도 잡아 둔 만큼이다. 실제 비용이 잡아 둔 것보다 크면 실제 비용을 쓰고 `over_reserve`를 표시한다(다음 부르기부터 한도가 막는다).
  5. 결과를 쓰지 못하면 잡아 둔 것이 그대로 남아(쓴 것으로 센다) 한도를 넘지 않는다.
- 시간 한도: `total_timeout_seconds`를 주면 처음 시도를 시작할 때부터 잰다(`monotonic`). 시도마다 안 클라이언트에 넘기는 `timeout_seconds`는 주어진 한 시도의 한도(없으면 안 클라이언트의 기본 [LLMClient.default_timeout_seconds](../../../src/roboframework/llm/client.py#LLMClient.default_timeout_seconds))와 남은 전체 시간 가운데 짧은 것이다. 시도가 시간을 넘으면 안 클라이언트가 `network`(`lost=True`)를 내므로 비용은 잡아 둔 만큼 남는다. 다시 부르기 전에 기록에 잡은 뒤에도 남은 시간을 다시 본다(잠금을 기다리느라 시간이 갔을 수 있다). 없으면 0원으로 끝맺고 부르지 않는다. 남은 시간이 기다림보다 짧거나 없으면 다시 부르지 않고 `LLMError(kind="network", lost=False)`("total time limit … reached")를 낸다(그 앞 시도의 셈은 이미 끝났다).
- 다시 부르기: `retryable`인 `LLMError`(429, 5xx)만 `max_retries`번(0~10)까지 다시 부른다. 유료에서도 하루 한도의 429(`cause="daily_quota"`)는 `retryable=False`라 다시 부르지 않는다(다시 불러도 다음 초기화까지 같은 답이므로, I80에서 바뀜, 리드가 허락함). 실패의 글 끝에는 원인 낱말(예: " 붐빔(busy)", " 하루 한도(daily_quota) limit 20")이 붙는다([4.2](#42-gemini-구현)). 시간 초과의 글도 바뀌었다: 벽시계 한도면 "Gemini request failed: timed out after <초> s 시간 초과(timeout)", 소켓의 `TimeoutError`면 전의 "Gemini request failed: TimeoutError" 대신 "Gemini request failed: timed out 시간 초과(timeout)"다(`cause="timeout"`). 유료는 시간 초과를 전처럼 다시 부르지 않는다. 이것들 말고는 유료의 다시 부르기가 I80 전과 같다. 다시 부르는 도중 한도가 차면 거기서 `LLMBudgetError`다. 기다림은 `retry_base_seconds × 2^(n-1)`에 0~1배의 흔들림을 더한다. 다시 부를 때마다 1~4를 새로 한다. 다 써도 실패하면 마지막 `LLMError`를 낸다.
- 부르는 곳 무리의 한도(M5-T3): `caller`가 `caller_group_limits`([4.4](#44-설정))의 앞부분으로 시작하는 무리마다, 기록을 잠근 채 그 무리의 합에 이번 호출의 최악 값을 더해 견준다. 유료는 무리의 오늘(KST) 비용 합과 이번 달 합을 `daily_limit_krw`, `monthly_limit_krw`와, 무료는 무리의 오늘 그림자 값 합을 `free_shadow_daily_limit_krw`와 견주고, 넘으면 잡지 않고 `LLMBudgetError(kind="budget")`다(글에 무리의 앞부분). 잠금 안에서 세고 잡으므로 두 프로세스가 함께 불러도 넘지 않는다. 여러 무리에 드는 `caller`(예: `agent.collect.x`는 `agent.`과 `agent.collect.`)는 모든 무리의 한도를 지킨다. 어느 무리에도 들지 않는 `caller`(예: `feedback`)는 전과 같다. 무료의 무리 한도에 걸리면 모든 무료 모델에 같으므로 다음 모델로 넘어가지 않는다([4.8.1](#481-무료의-다시-부르기와-모델-넘기기)). 무리의 합은 [CostLedger.spent_by_prefix](../../../src/roboframework/llm/budget.py#CostLedger.spent_by_prefix)`(now, prefix)`로도 본다. 이것은 `caller`가 그 앞부분(`.`로 끝나야 함, 아니면 `ValueError`)으로 시작하는 줄만 더한 [Spent](../../../src/roboframework/llm/budget.py#Spent)다. 무료 허락 목록([4.8](#48-무료-등급)의 `FREE_TIER_CALLERS`)은 이 일에서 바꾸지 않았다. 사용자의 답이 오면 그 집합에 `caller` 이름 한 줄을 더하면 된다.
- `caller`마다 하루 부르는 수: 설정의 `caller_daily_limits`([4.4](#44-설정))에 그 `caller`가 있으면, 기록에서 오늘(KST) 그 `caller`의 `reserve` 줄 수(등급 상관없이, 다시 부르기도 한 번씩)를 잠근 채 세어(다만 무료로 부르는 쪽 `FREE_TIER_CALLERS`는 무료 `reserve` 줄만 세고, 그 쪽이 무료 한도에서 잇는 유료는 이 수로 막지 않는다. 무료 몫이 찬 것은 무료 한도로 보아 잇기를 켠 쪽은 같은 모델의 유료로 잇고, 켜지 않은 쪽은 지금처럼 `budget`(`limit="day"`)이다. 그 유료는 [4.8.1](#481-무료의-다시-부르기와-모델-넘기기)의 S73 셈과 돈의 한도가 막는다) 한도 이상이면 잡지 않고 `LLMBudgetError(kind="budget")`를 낸다. 공급자를 부르지 않는다. 설정에 없는 `caller`는 수의 한도가 없다(돈의 한도는 그대로). 처음 값은 `feedback` 6번, 수집 `agent.collect.read` 200번(무료 호출만), 제안하는 에이전트 `agent.model.propose` 12번과 `agent.trade.propose` 6번이다. 제안하는 에이전트는 하루에 약 6번과 3번 성공해 제안한다(EngineAgents.md 7절). 이 수는 성공한 부름만이 아니라 다시 부른 시도도 한 번씩 센다. 그래서 제안마다 한 번 다시 부르는 몫을 더해 두 배로 둔다. 돈의 한도(무리의 `agent.` 하루 500원, 한 달 10,000원)는 그대로라 횟수를 올려도 돈의 한도는 늘지 않는다. 사용자의 `llm.toml`에 `[caller_daily_limits]`를 적으면 다른 표처럼 처음 값의 표를 통째로 바꾼다. 그래서 거기에 없는 `caller`는 수의 한도가 없어진다.
- 한도의 종류: 한도로 잡지 않은 `LLMBudgetError`의 `limit`이 `money`(하루·한 달 원화, 무리의 원화, 그림자 값), `day`(`caller`의 하루 부르는 수, 무료 모델의 하루 수)이고, 무료 모델의 분 수는 `minute`이다([4.8.1](#481-무료의-다시-부르기와-모델-넘기기)).
- 날과 달은 잡아 둔 때의 KST로 정한다. 23:59에 잡고 00:01에 끝난 호출은 앞날에 센다.
- 등급: `BudgetedLLM(..., tier=LLMTier.PAID)`가 기본이다. `tier=LLMTier.FREE`의 셈과 막기는 [4.8](#48-무료-등급)을 따른다.
- 이 겉싸개도 `complete`의 입력 검사를 지나므로 에이전트는 겉싸개의 `complete`만 부른다. [spent](../../../src/roboframework/llm/budget.py#BudgetedLLM.spent)`()`는 오늘과 이번 달에 쓴 원화([Spent](../../../src/roboframework/llm/budget.py#Spent), 잡아 둔 것 포함)를 돌려준다.

### 4.4 설정

[LLMSettings](../../../src/roboframework/llm/settings.py#LLMSettings)와 [load_settings](../../../src/roboframework/llm/settings.py#load_settings)`(path)`(TOML)에 있다. 파일이 없으면 기본값([DEFAULT_SETTINGS](../../../src/roboframework/llm/settings.py#DEFAULT_SETTINGS))을 쓴다. 틀린 값은 `ValueError`이고 부르지 않는다.

```toml
model = "gemini-3.5-flash-lite"   # 기본 모델
daily_limit_krw = "1000"          # 하루 한도(R73)
monthly_limit_krw = "20000"       # 한 달 한도(R73)
krw_per_usd = "1600"              # 원·달러 환율의 고정값. 넉넉히 잡는다
max_retries = 2
retry_base_seconds = "2"
thinking_level = "low"            # 부르는 쪽이 주지 않을 때의 생각 수준(S66). 빈 글이면 보내지 않는다

[[prices]]                        # 100만 토큰당 달러. since(KST 날짜)부터의 값
model = "gemini-3.6-flash"
since = "2027-01-01"
input = "1.50"
cached_input = "0.15"
output = "7.50"
thinking_reserve_tokens = 0       # 최대 출력 밖의 여유. 생각 토큰은 최대 출력 안에 든다

# 무료 등급(4.8)
free_model = "gemini-3.5-flash-lite"    # 무료 등급의 기본 모델. free_models 안에 있어야 한다
free_models = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
free_shadow_daily_limit_krw = "800"     # 무료 호출이 유료였다면 들었을 값의 하루(KST) 한도
free_default_requests_per_minute = 5    # 숫자를 모르는 무료 모델의 호출 수 한도(지난 60초, 모델마다)
free_default_requests_per_day = 20      # 숫자를 모르는 무료 모델의 호출 수 한도(태평양 시각의 하루, 모델마다)
free_attempt_timeout_seconds = 45       # 무료 한 시도의 기본 시간 한도(4.8.1)
free_total_timeout_seconds = 180        # 무료 전체(다시 부르기와 모델 넘기기 포함)의 기본 시간 한도
free_max_retries = 3                    # 무료가 한 모델에서 다시 부르는 최대 횟수
free_minute_wait_seconds = 65           # 분 한도면 기다리기를 켠 부르는 쪽이 한 호출에서 기다리는 합의 최대(4.8.1)

[free_model_requests_per_minute]        # 무료 모델마다 지난 60초의 호출 수 한도. 없는 모델은 free_default_requests_per_minute
"gemini-3.5-flash-lite" = 12            # AI Studio 화면의 15번에 여유를 둠

[free_model_requests_per_day]           # 무료 모델마다 하루(태평양 날짜) 호출 수 한도. 없는 모델은 free_default_requests_per_day
"gemini-3.5-flash-lite" = 450           # AI Studio 화면의 500번에 여유를 둠
"gemini-3.8-flash" = 20                 # 공급자의 429 원문의 quotaValue

[free_model_max_retries]                # 무료 모델마다 다시 부르는 최대 횟수. 없는 모델은 free_max_retries
"gemini-3.8-flash" = 2

[caller_daily_limits]                   # caller마다 하루(KST) 부르는 수의 한도. 없는 caller는 한도 없음
feedback = 6
"agent.collect.read" = 200              # 공개 글을 읽는 수집 에이전트(EngineAgents.md 10절, 무료)
"agent.model.propose" = 12              # 예측 모델을 제안하는 에이전트(EngineAgents.md 10절)
"agent.trade.propose" = 6               # 매매 모델을 제안하는 에이전트

[caller_group_limits."agent."]          # 부르는 곳 무리(caller의 앞부분)의 원화 한도(M5-T3). 없는 값은 한도 없음
daily_limit_krw = "500"                 # 유료 하루(KST)
monthly_limit_krw = "10000"             # 유료 한 달(KST)

[caller_group_limits."agent.collect."]
free_shadow_daily_limit_krw = "600"     # 무료의 그림자 값 하루(KST)

[caller_group_limits."agent.convert."]
free_shadow_daily_limit_krw = "100"

[caller_group_limits."agent.model."]    # 예측 모델 개발 에이전트(EngineAgents.md 17.6, 유료만)
daily_limit_krw = "300"
monthly_limit_krw = "5000"

[caller_group_limits."agent.trade."]    # 강화학습 트레이딩 에이전트(EngineAgents.md 18절, 유료만)
daily_limit_krw = "150"
monthly_limit_krw = "3000"
```

- `caller_group_limits`(M5-T3, EngineAgents.md 10절의 2단계): 이름은 무리의 앞부분이고 `caller`의 모양이면서 `.`로 끝나야 한다(`agent.`, [require_group_prefix](../../../src/roboframework/llm/settings.py#require_group_prefix)). 값은 [GroupLimit](../../../src/roboframework/llm/settings.py#GroupLimit)이고 `daily_limit_krw`, `monthly_limit_krw`(유료), `free_shadow_daily_limit_krw`(무료의 그림자 값) 가운데 적은 것만 한도가 된다(0보다 큰 금액, 하나는 있어야 한다). 이 표를 적으면 기본 표를 통째로 바꾼다(빈 표 `caller_group_limits = {}`면 무리 한도가 없다). 기본값은 위의 다섯이다. 설정 파일이 없거나 이 키가 없는 옛 설정이면 기본값을 쓴다. 비용 기록의 형식은 바뀌지 않는다(줄마다 이미 `caller`가 있다).
- 무리 `agent.model.`(하루 300원, 한 달 5,000원)과 `agent.trade.`(하루 150원, 한 달 3,000원)는 M5-T5에서 더했다(EngineAgents.md 17.6과 18절의 추천 값). 두 무리의 합(하루 450원, 한 달 8,000원)은 에이전트 전체 `agent.`의 몫(하루 500원, 한 달 10,000원, S69) 안이고, 두 무리의 `caller`는 `agent.`의 한도도 함께 지킨다. 두 에이전트(`agent.model.propose`, `agent.trade.propose`)는 우리 실험 결과를 보내므로 **유료만** 쓴다. 무료 허락 목록([4.8](#48-무료-등급))에 넣지 않으므로 `tier="free"`로 만들면 키를 보기 전에 `LLMError(NOT_ALLOWED)`다. S73(무료의 답보다 유료가 많지 않게, `paid_backup`)은 무료를 부르는 일의 규칙이라 이 둘에는 걸리지 않는다(`paid_backup`은 무료 등급에만 줄 수 있다). 이 둘을 막는 것은 무리의 원화 몫과 `caller_daily_limits`의 하루 호출 수(12, 6)다. 앞의 호출자의 몫과 비용 기록의 모양은 바뀌지 않는다.

- `thinking_level`(S66)은 [ThinkingLevel](../../../src/roboframework/llm/settings.py#ThinkingLevel)의 값이거나 빈 글이다. [4.3](#43-비용-한도)의 겉싸개가 시도마다 넣는다: 부르는 쪽이 `thinking_level`을 주면 그 값이 이긴다. 주지 않았으면 안 클라이언트가 [accepts_thinking_level](../../../src/roboframework/llm/client.py#LLMClient.accepts_thinking_level)로 그 값을 받는다고 할 때만 넣는다. `GeminiClient`는 모델이 [THINKING_LEVELS](../../../src/roboframework/llm/gemini.py#THINKING_LEVELS)에 있고 그 값을 받을 때만 그렇다고 한다([GeminiClient.accepts_thinking_level](../../../src/roboframework/llm/gemini.py#GeminiClient.accepts_thinking_level)). 표에 없는 모델이나 받지 않는 모델에는 보내지 않는다. 그래서 유료의 요청이 이 일(I80) 전과 달라지는 것은 `thinkingConfig.thinkingLevel` 칸뿐이다. 2026-12-25에 리드가 재니 `low`가 `medium`과 같은 답을 절반쯤의 시간과 40%의 값으로 냈다.
- 값 표의 줄 하나는 [ModelPrice](../../../src/roboframework/llm/settings.py#ModelPrice)다. 값 표를 적으면 기본 값 표를 통째로 바꾼다. 같은 모델과 `since`의 줄이 둘이면 `ValueError`다.
- 금액은 `Decimal`로 읽는다(글이나 정수만, 실수는 `TypeError`). 한도는 0보다 커야 하고, 값은 0 이상이다.
- 값 표에 없는 모델과, 오늘(KST)보다 늦은 `since`만 있는 모델은 부르지 않는다(`LLMBudgetError(kind="budget")`).
- 무료 모델 표(`free_models`)는 값 표와 따로 둔다. 기본은 [4.1](#41-공식-문서에서-확인한-것)에서 무료 등급이 "Free of charge"로 확인되고 값 표에도 있는 네 모델이다. `gemini-3-flash-preview`, `gemini-2.5-flash-lite`, Gemma 4는 무료이지만 값 표에 유료 값이 없어(유료였다면 들었을 값을 셀 수 없어) 넣지 않는다. `free_model`이 `free_models`에 없거나, 호출 수 한도가 1보다 작으면 `ValueError`다. `thinking_level`은 위의 값이거나 빈 글, 무료 시간 한도는 0보다 큰 수(초), `free_max_retries`와 `free_model_max_retries`의 값은 0~10, `free_model_requests_per_minute`와 `free_model_requests_per_day`의 이름은 모델 이름의 모양, 값과 두 기본 호출 수 한도는 1 이상의 정수여야 한다. `caller_daily_limits`의 이름은 `caller`의 모양(영숫자와 `.`, `-`, `_`, 64자까지), 값은 1 이상의 정수여야 한다. 기본값은 `{"feedback": 6}`이다.
- 기본 값 표는 [4.1](#41-공식-문서에서-확인한-것)의 네 모델(3.6과 3.8 flash는 날짜별 두 줄)이고 생각 여유는 모두 0이다. 환율 1,600원은 2026-12의 환율보다 넉넉하다(추정).

### 4.5 비용 기록

[CostLedger](../../../src/roboframework/llm/budget.py#CostLedger)`(path)`다. 한 줄에 JSON 하나인 파일에 덧붙여 쓴다. 파일은 주인만 읽고 쓴다(0600, 폴더 0700).

- 줄의 모양: `{"v": 2, "id": <글>, "kind": "reserve" | "settle", "at": <KST ISO 시각>, "tier": "paid" | "free", "caller", "model", "input_tokens", "cached_input_tokens", "output_tokens", "thought_tokens", "cost_krw": <글>, "shadow_cost_krw": <글>, "over_reserve": <참·거짓>}`. 메시지 글, 응답 글, 키, 오류 글은 두지 않는다.
  - 무료의 `settle` 줄에는 원인이 하루 한도일 때만 `"cause": "daily_quota"`가 더 붙는다([4.8.1](#481-무료의-다시-부르기와-모델-넘기기)).
  - `tier`는 등급, `shadow_cost_krw`는 무료 호출이 유료였다면 들었을 원화(유료 줄은 `"0"`)다. 무료 줄의 `cost_krw`는 `"0"`이다.
  - 옛 줄(`"v": 1`, `tier`와 `shadow_cost_krw`가 없음)은 그대로 읽고 유료(`shadow_cost_krw` 0)로 센다. 새 줄은 늘 `"v": 2`로 쓴다.
  - **같은 LLM 폴더를 쓰는 서비스와 컨테이너는 함께 올린다.** 옛 코드는 `"v": 2` 줄을 모르는 판으로 보아 `ledger` 실패로 멈추고 LLM을 부르지 않는다(한도를 넘지는 않지만 그 서비스의 LLM이 모두 멈춘다).
- 쓴 것의 셈: 같은 `id`에 `settle`이 있으면 그 비용, 없으면 `reserve`의 비용이다. 날과 달은 `reserve`의 `at`으로 정한다. 유료의 하루·한 달 한도는 `cost_krw`만 센다(무료 줄은 0). 무료의 한도는 [4.8](#48-무료-등급)이 무료 줄만 센다.
- 잠금: 같은 폴더의 `<이름>.lock`을 `fcntl.flock`으로 잠근 채 읽고 셈하고 쓴다. 그래서 여러 프로세스가 함께 써도 잡은 것의 합이 한도를 넘지 않는다. `fcntl`을 쓰므로 POSIX(리눅스, macOS, 컨테이너)에서만 돈다. 같은 기록을 네트워크 파일 시스템에 두지 않는다(추정: 그곳의 `flock`은 믿을 수 없다).
- 꺼져도 깨지지 않음: 한 줄을 `O_APPEND`로 한 번에 쓰고 `fsync`한다. 마지막 줄이 줄바꿈 없이 끝나면 잠근 채 고친다. 그 줄이 온전한 기록이면(줄바꿈만 빠짐) 버리지 않고 줄바꿈을 채운다(잡아 둔 것을 잃으면 덜 세게 된다). 온전하지 않으면(쓰다 끊김) 쓰지 못한 것이므로 잘라 낸다. 잡아 두기가 끊겼으면 부르기 전이라 비용이 없다. 결과 쓰기가 끊겼으면 잡아 둔 것이 남는다.
- 읽을 수 없는 기록(가운데의 깨진 줄, 모르는 판, 틀린 값, 권한)은 `LLMBudgetError(kind="ledger")`이고 부르지 않는다. 기록을 손으로 고치거나 옮기는 것은 사용자의 일이다.

#### 4.5.1 호출마다의 비용

에이전트가 쓴 비용을 카드마다 보이려고(EngineAgents.md 10절 5a), [BudgetedLLM](../../../src/roboframework/llm/budget.py#BudgetedLLM)은 호출마다 그 호출이 쓴 비용 기록 줄을 답과 오류에 붙인다.

- 답([Completion](../../../src/roboframework/llm/client.py#Completion)):
  - `ledger_id`: 답을 낸 시도의 줄 `id`다.
  - `cost_krw`: 답을 낸 줄 하나의 확정된 원화다(`settle`의 `cost_krw`). 무료는 0이다. 확정 줄을 쓰지 못했으면 기록에 남는 잡아 둔 원화다. **호출 전체의 비용이 아니다.** 앞서 실패해 다시 부른 시도가 돈을 썼으면 그 값은 들지 않는다.
  - `total_cost_krw`: 호출 전체의 비용이다. 이 호출이 쓴 모든 줄의 확정 원화를 더하고, 확정하지 못한 줄은 잡아 둔 원화로 센다(기록의 셈과 같다). 무료는 0이다. 카드의 비용은 이 값을 쓴다.
  - `ledger_ids`: 이 호출이 쓴 모든 줄의 `id`를 쓴 차례대로 담는다. 붐벼서 다시 부른 시도와 무료에서 넘어간 모델의 시도도 들고, 마지막이 `ledger_id`다. 그 줄들의 확정 원화의 합이 `total_cost_krw`다.
  - 기본값은 `None`, `None`, `()`, `None`이다. `GeminiClient` 같은 안 클라이언트는 채우지 않는다.
  - 이미 있는 값은 그대로 둔다. 안 클라이언트가 `ledger_id`를 채워 돌려주면 겉싸개는 그 `ledger_id`와 `cost_krw`를 바꾸지 않는다. `ledger_ids`와 `total_cost_krw`도 이미 있으면 바꾸지 않는다.
- 오류([LLMError](../../../src/roboframework/llm/client.py#LLMError)):
  - `ledger_ids`, `ledger_id`(마지막 줄), `total_cost_krw`(그 줄들의 합)를 담는다.
  - 비용 한도나 호출 수 한도, 허락 목록 때문에 기록에 잡기 전에 거절된 호출은 `()`, `None`, 0이다.
- 부르는 곳의 동작은 그대로다. 연결 시험과 피드백은 새 값을 읽지 않는다. 기록의 줄 모양도 바뀌지 않는다.

### 4.6 테스트

[llm/test_gemini](../../../tests/unit/roboframework/llm/test_gemini.py), [llm/test_budget](../../../tests/unit/roboframework/llm/test_budget.py), [llm/test_settings](../../../tests/unit/roboframework/llm/test_settings.py), [llm/test_free_tier](../../../tests/unit/roboframework/llm/test_free_tier.py), [llm/test_minute_wait](../../../tests/unit/roboframework/llm/test_minute_wait.py), [llm/test_options](../../../tests/unit/roboframework/llm/test_options.py), [llm/test_free_retry](../../../tests/unit/roboframework/llm/test_free_retry.py)는 가짜 HTTP와 가짜 안 클라이언트만 쓴다. 실제 Gemini는 부르지 않는다.

### 4.7 만드는 함수

에이전트는 [create_llm](../../../src/roboframework/llm/budget.py#create_llm)`(caller, *, tier=LLMTier.PAID, model=None, wait_for_minute_limit=False, paid_backup=False)`으로만 LLM을 얻는다. `wait_for_minute_limit`은 무료의 분 한도에서 기다렸다 부르기를, `paid_backup`은 무료 한도에서 같은 모델의 유료로 잇기를 켠다([4.8.1](#481-무료의-다시-부르기와-모델-넘기기)). 기본은 유료이고, 무료는 부르는 쪽이 `tier=LLMTier.FREE`(또는 `"free"`)를 적은 때만 쓴다([4.8](#48-무료-등급)). 경로와 설정과 키를 이 한곳에서 정해, 에이전트마다 다른 기록이나 한도를 쓰는 일이 없게 하기 위해서다.

- 경로([llm_paths](../../../src/roboframework/llm/budget.py#llm_paths)): 환경 변수 [ROBOFRAMEWORK_LLM_DIR](../../../src/roboframework/llm/budget.py#LLM_DIR_ENV)의 절대 경로 폴더에 설정 `llm.toml`과 비용 기록 `cost-ledger.jsonl`을 둔다. 변수가 없거나, 상대 경로거나, 폴더가 없으면 `LLMBudgetError(kind="ledger")`이고 부르지 않는다. 폴더는 만들지 않는다(잘못 적은 경로에 새 기록이 생기면 한도가 따로 세어진다).
- **폴더가 다른 프로세스는 한도를 따로 센다. 모든 서비스와 컨테이너에 같은 폴더를 준다.** 컨테이너면 같은 호스트 폴더를 같은 자리에 붙인다.
- `GeminiClient`는 `llm` 안에서만 쓴다. `llm` 밖의 `src` 모듈이 `GeminiClient`나 `llm.gemini`를 가져오면 테스트가 실패한다(한도를 거치지 않는 길을 막는다).
- 설정은 `llm.toml`을 읽고(없으면 기본값), 틀리면 `LLMBudgetError(kind="budget")`다. 모델은 `model` 인자가 없으면 유료는 설정의 `model`, 무료는 설정의 `free_model`이다.
- `create_llm`의 `environ`, `lookup`, `http`, `clock`은 테스트만 쓴다. 에이전트와 서비스는 `create_llm(caller)`나 `create_llm(caller, model=...)`만 부른다. `llm` 밖의 `src`가 이 인자를 주거나 `BudgetedLLM`, `CostLedger`를 쓰면 테스트가 실패한다.
- 키는 [GeminiClient.from_env](../../../src/roboframework/llm/gemini.py#GeminiClient.from_env)로 그 등급의 이름만 읽는다. 돌려주는 것은 `BudgetedLLM(GeminiClient)`다. 무료면 키를 읽기 전에 `caller`와 모델을 [4.8](#48-무료-등급)대로 검사한다.
- 에이전트의 실행기(EngineAgents.md 13.2, 13.8)는 llm의 안쪽 이름을 쓰지 않고 아래 두 공개 함수만 쓴다. 두 함수는 `agents/` 안에서만 부른다([4.8](#48-무료-등급)의 시험이 막는다).
  - [agent_key_names](../../../src/roboframework/llm/gemini.py#agent_key_names)`() -> frozenset[str]`: 에이전트 키 보관소에 들어도 되는 Gemini 키의 이름, 곧 유료 `GEMINI_API_KEY`와 무료 `GEMINI_FREE_API_KEY` 둘이다. 이름만 주고 값은 주지 않는다. 이 집합은 보관소에 둘 수 있는 이름일 뿐이고, 무료 키를 누가 쓰는지는 지금처럼 [4.8](#48-무료-등급)의 허락 목록 `FREE_TIER_CALLERS`가 막는다. 실행기는 이것을 `child_environment`의 `key_names`로 넘긴다.
  - [open_spend_source](../../../src/roboframework/llm/budget.py#open_spend_source)`(environ=None) -> `[SpendReader](../../../src/roboframework/llm/budget.py#SpendReader): `create_llm`과 같은 경로 규칙(`llm_paths`)으로 비용 기록을 연다. 폴더가 없거나 상대 경로면 `LLMBudgetError(kind="ledger")`다. 돌려주는 것은 [spent_by_prefix](../../../src/roboframework/llm/budget.py#SpendReader.spent_by_prefix)`(now, prefix) -> Spent` 하나만 갖고, 실행기의 `SpendSource`와 모양이 같다. `reserve`와 `settle`이 없으므로 기록을 쓸 수 없다.
  - `SpendReader`는 읽기만 한다. 폴더, 기록, 잠금 파일을 만들지 않는다. 기록 파일이 없으면 0으로 본다. 쓰는 쪽이 잠금 파일을 만들었으면 그 파일을 `O_NOFOLLOW`로 열어 함께 읽는 잠금(`LOCK_SH`)을 쥐고 읽는다. 줄바꿈 없이 끝난 마지막 줄은 고치지 않는다. 온전하면 세고, 쓰다 끊긴 것이면 빼고 센다(고치는 일은 다음에 쓰는 `CostLedger`가 한다). 가운데 줄이 깨졌으면 `LLMBudgetError(kind="ledger")`다.
  - 두 함수의 이름에는 위 테스트가 막는 글자(`CostLedger`, `BudgetedLLM`, `GeminiClient`, 무료 키의 이름)가 없다. 그래서 llm 밖에서 써도 막는 것은 그대로 막힌다.

### 4.8 무료 등급

무료 등급(Free Tier)의 키 `GEMINI_FREE_API_KEY`를 유료 키 `GEMINI_API_KEY`와 따로 둔다. 시험과 공개 글만 읽는 작업만 무료로 부른다.

- 등급은 [LLMTier](../../../src/roboframework/llm/settings.py#LLMTier)(`PAID` `"paid"`, `FREE` `"free"`)다. [require_tier](../../../src/roboframework/llm/settings.py#require_tier)는 `LLMTier`나 그 값의 글만 받고 그 밖은 `ValueError`다(대문자 `"FREE"`도 받지 않는다). 무료를 써도 되는지는 [check_free_tier](../../../src/roboframework/llm/budget.py#check_free_tier)`(caller, model, settings)`가 본다. [BudgetedLLM.tier](../../../src/roboframework/llm/budget.py#BudgetedLLM.tier)는 만든 뒤 바뀌지 않는다.

- **까닭**: 무료 등급은 보낸 글과 답을 구글의 제품 개선에 쓰고 사람이 읽을 수 있으며, 민감한 정보를 보내지 말라고 한다([4.1](#41-공식-문서에서-확인한-것)). 그래서 무료로 보낼 수 있는 것을 코드가 막는다.
- **허락 목록**: [FREE_TIER_CALLERS](../../../src/roboframework/llm/budget.py#FREE_TIER_CALLERS)에 있는 `caller`만 무료를 쓴다. 목록은 코드에만 있고 설정으로 늘리지 않는다(늘리려면 이 문서와 코드를 함께 고치고 검토받는다). 목록은 연결 시험 `llm.connection-test`([4.9](#49-연결-시험))와, 공개 글만 읽는 에이전트의 이름 다섯 `agent.collect.read`, `agent.convert.formula`, `agent.convert.repair`, `agent.convert.code`, `agent.convert.code_repair`다. 뒤의 둘은 변환이 계산 코드를 받고, 거절된 코드를 고쳐 받을 때 쓴다(M5-T2, EngineAgents.md 19.8.1). 사용자가 공개 글은 무료 LLM으로 읽기로 정했다(Facts.md S69). 다섯은 공개 알파 목록과 arXiv 요약 같은 공개 글, 그 글에서 만든 식과 코드, 코드에 적어 둔 고정한 글(작성 규칙, 거절의 까닭)만 보낸다. 다섯은 무리 한도([4.3](#43-비용-한도))의 `agent.collect.`와 `agent.convert.`에 들어 무료 그림자 값의 하루 한도도 따로 받는다.
  - `agent.convert.`로 시작하는 넷은 한도의 일부를 나눠 쓴다. **나눠 쓰는 것**: 무리의 무료 그림자 값(하루 100원), 무료 전체의 그림자 값, 무료 모델의 분·하루 호출 수, 유료로 이을 때의 `agent.` 무리와 전체의 돈 한도. **이름마다 따로인 것**: S73의 셈(그날 그 이름이 무료로 받은 답의 수까지만 유료). 넷 모두 `caller_daily_limits`의 처음 값이 없어 이름마다의 하루 수는 막지 않는다. 코드는 답이 길어 식보다 몫을 빨리 쓴다. `gemini-3.5-flash-lite`에 입력 1만, 출력 한도 8,192토큰이면 부르기 앞에 잡는 값이 약 38원이라, 코드를 먼저 부르면 그날의 식이 몫을 받지 못할 수 있다. 그림자 값의 한도는 돈의 한도라 유료로 잇지 않는다.
  - **계좌, 주문, 보유 종목, 사용자가 쓴 글(텔레그램의 피드백 포함), 키, 이메일을 다루는 `caller`는 이 목록에 넣지 않는다.** 그런 글이 들어갈 수 있는 에이전트는 유료만 쓴다.
  - 목록에 없는 `caller`가 무료를 고르면 `create_llm`과 `BudgetedLLM`이 키를 읽거나 부르기 전에 `LLMError(kind="not_allowed")`를 낸다.
  - 허락된 이름을 빌려 쓰는 길도 막는다: `llm` 밖의 `src`에 `llm.connection-test`, `CONNECTION_TEST_CALLER`, `FREE_TIER_CALLERS`가 나오면 테스트가 실패한다. 에이전트의 이름 다섯(`agent.collect.read`, `agent.convert.formula`, `agent.convert.repair`, `agent.convert.code`, `agent.convert.code_repair`)과 에이전트용 공개 함수 둘([4.7](#47-만드는-함수)의 `agent_key_names`, `open_spend_source`)은 `src/roboframework/agents/` 안에서만 쓴다. 그 밖의 `src`에 나오면 테스트가 실패한다.
- **무료 모델만**: 모델은 설정의 `free_models`([4.4](#44-설정)) 안에 있어야 한다. 아니면 부르지 않고 `LLMError(kind="not_allowed")`다. 유료 값 표(`prices`)와 무료 모델 표는 따로이고, 무료 모델도 유료 값 표에 있어야 한다(아래 그림자 값을 세기 위해).
- **클라이언트도 등급을 갖는다**: [LLMClient.tier](../../../src/roboframework/llm/client.py#LLMClient.tier)는 기본 유료이고, `GeminiClient`는 만들 때 받은 등급(`from_env`면 읽은 키의 등급)을 갖는다. `BudgetedLLM`은 자기 등급과 다른 안 클라이언트를 만들 때 `LLMError(kind="not_allowed")`로 거절한다. 그래서 무료 키의 클라이언트를 유료로 감싸 허락되지 않은 글이 무료로 나가거나, 유료 키를 무료로 감싸 유료 호출이 0원으로 적히는 일이 없다.
- **바로 부르는 길을 막음**: 무료 등급의 `GeminiClient`는 허락 목록을 지나 기록에 잡아 둔 `BudgetedLLM`의 한 시도 안에서만 보낸다. 그 밖에서 `complete`를 부르면 보내지 않고 `LLMError(kind="not_allowed")`다(겉싸개가 시도 동안만 그 클라이언트에 허락 표시를 켠다. 표시는 `contextvars`라 다른 스레드나 다른 클라이언트에 새지 않는다). 그리고 `llm` 밖의 `src`(엔진 키 목록 `src/roboframework/api/keys.py`는 이름을 보여야 하므로 뺀다)에 `GeminiClient`, `FREE_KEY_NAME`, `GEMINI_FREE_API_KEY`가 나오면 테스트가 실패한다.
- **붐빌 때 무료 안에서 다시 부르기**([4.8.1](#481-무료의-다시-부르기와-모델-넘기기)).
- **유료로 넘어가지 않음**: 무료 키가 없거나(`auth`, 글에 `GEMINI_FREE_API_KEY`), 공급자가 429를 주거나(`rate_limit`), 아래 한도에 걸리거나(`budget`), 그 밖에 실패해도 유료로 다시 부르지 않는다. 한 `BudgetedLLM`은 한 등급만 갖고, 등급을 바꾸는 길은 새로 `create_llm`을 부르는 것뿐이다. 다시 부르기([4.3](#43-비용-한도))도 같은 등급으로만 한다.
- **기록과 셈**: 무료 호출도 같은 비용 기록([4.5](#45-비용-기록))에 `"tier": "free"`로 남긴다. `cost_krw`는 0이고, `shadow_cost_krw`에 유료 값 표로 센 값(잡을 때는 최악, 끝나면 실제, 답을 잃으면 잡아 둔 만큼)을 적는다. 무료 호출은 유료의 하루·한 달 한도를 쓰지 않고, 유료 한도가 찼는지도 보지 않는다(유료 한도가 차도 무료는 무료 한도 안에서 부른다).
- **그림자 값의 하루 한도**: 무료 줄의 `shadow_cost_krw`의 오늘(KST) 합에 이번 호출의 최악을 더해 `free_shadow_daily_limit_krw`를 넘으면 부르지 않고 `LLMBudgetError(kind="budget")`다. 기본값은 하루 800원이고, 그 안에서 수집 무리(`agent.collect.`)가 600원, 변환 무리가 100원이다([4.4](#44-설정)). 2026-12-26에 300원(수집 200원)에서 올렸다: 무료라 실제 돈은 들지 않고, 옛 한도로는 하루 50~90편이라 받은 논문 6,657편을 읽는 데 석 달이 넘었다. 하루 호출 수의 한도와 유료의 한도는 그대로다. 까닭: 등급은 키가 아니라 프로젝트의 결제 연결로 정해지므로, 무료라고 넣은 키가 사실은 결제가 이어진 프로젝트의 것이면 무료 호출도 돈이 든다. 그때 들 수 있는 돈을 이 한도로 묶는다.
- **호출 수의 한도**: 공급자는 프로젝트와 모델마다 세므로 우리도 모델마다 센다. 그 모델의 무료 줄의 `reserve` 수가 지난 60초에 `free_model_requests_per_minute`(없으면 `free_default_requests_per_minute`) 이상이거나, 오늘(태평양 시각 `America/Los_Angeles`의 날, 공급자가 하루 한도를 새로 세는 때)에 `free_model_requests_per_day`(없으면 `free_default_requests_per_day`) 이상이면 그 모델을 부르지 않고 다음 무료 모델로 넘어간다([4.8.1](#481-무료의-다시-부르기와-모델-넘기기)). 남은 모델이 없으면 `LLMError(kind="budget")`이고 글에 모델마다 "분 한도"나 "하루 한도"를 적는다. 공급자의 숫자는 AI Studio 화면에서만 보이므로 아는 것(lite의 1분 15번, 하루 500번; 3.8의 하루 20번)은 여유를 두어 적고 모르는 모델은 낮게 잡는다(5번, 20번, 추정). 다시 부르기와 실패한 요청도 한 번으로 센다. 모든 모델을 묶는 호출 수 한도는 없다.
- **`http` 함수 안에서 맥락을 떠 두지 않는다.** 시간 한도를 주면 `http` 함수는 다른 스레드에서 돈다([4.2](#42-gemini-구현)). 그래서 무료 허락 표시(`contextvars`)는 `http`를 부르기 전에 부르는 스레드에서 본다. `http` 함수(테스트의 가짜 포함)는 맥락 변수나 스레드에 묶인 값에 기대지 않는다.
- **키가 섞이지 않음**: 무료는 `GEMINI_FREE_API_KEY`만, 유료는 `GEMINI_API_KEY`만 읽는다. 키는 오류 글, 로그, 기록, `repr`에 남지 않는다. 두 이름에 같은 값을 넣는 것은 사용자의 실수이고 코드가 다른 이름을 읽어 견주지는 않는다(한 등급이 다른 등급의 키를 읽지 않기 위해).

#### 4.8.1 무료의 다시 부르기와 모델 넘기기

무료 등급은 붐빌 때 답하지 않거나 늦게 답한다(2026-12-25 19시에 리드가 잼: 같은 요청에 유료는 5번 모두 약 2초, 무료는 503, 18~30초 걸린 답, 60초 안에 답 없음이 섞임. 생각 깊이 `low`와 `serviceTier: priority`도 무료에서는 나아지지 않음). 비용이 없으므로 무료 안에서 다시 부르고 다른 무료 모델로 넘어간다. 유료의 다시 부르기는 [4.3](#43-비용-한도)대로이고 바뀌지 않는다.

- **시간 한도**: 무료는 부를 때 한도를 주지 않으면 한 시도 `free_attempt_timeout_seconds`(기본 45초), 전체 `free_total_timeout_seconds`(기본 180초)를 쓴다. 전체는 모든 모델과 기다림을 합친 것이다.
- **다시 부르기**: 무료는 `retryable`인 실패(503 등 5xx, 분 한도의 429)와 시간 초과(`cause="timeout"`)를 한 모델에서 `free_max_retries`번(기본 3)까지, `free_model_max_retries`에 있는 모델은 그 수까지(기본 `gemini-3.8-flash` 2번, 합쳐 3번) 다시 부른다. 503과 시간 초과도 공급자의 하루 수에 든다(2026-12-25: 답은 5번 받았는데 AI Studio의 하루 수가 20/20으로 참). 그래서 하루 수가 적은 모델은 다시 부르기를 줄인다. 다른 무료 모델의 숫자를 알게 되면 `free_model_requests_per_minute`, `free_model_requests_per_day`, `free_model_max_retries`의 설정값만 바꾼다. 기다림은 `retry_base_seconds × 2^(n-1) × (1 + 흔들림 0~1)`이고, 공급자가 `retry_after_seconds`를 주면 그보다 짧게 기다리지 않는다. 시간 초과와 늦은 503(시도를 시작하고 10초를 넘겨 온 붐빔)은 한 모델에서 많아야 1번 다시 부른다(위 수가 더 크더라도). 무료의 기다림은 한 번에 많아야 30초다. 기다림이 30초를 넘으면(예: `retryDelay` 60초) 뒤에 부를 무료 모델이 있을 때 기다리지 않고 바로 다음 모델로 간다. 뒤에 모델이 없으면 남은 전체 시간 안에서는 기다린다(예: 180초 가운데 60초를 기다린 뒤 다시 부름). 기다림이 남은 전체 시간 이상이면(예: `retryDelay` 200초) 기다리지 않고 다음 모델로 가거나, 뒤에 모델이 없으면 끝낸다.
  - **다음 모델이 쓸 시간을 남김**: 뒤에 부를 모델이 남아 있으면 한 시도의 한도를 남은 전체 시간의 절반 이하로 줄인다. 그래서 기본값(한 시도 45초, 전체 180초)에서 고른 모델만 답이 없으면 그 모델에 약 45초×2와 기다림을 쓰고, 다음 모델이 80초 넘게 남은 시간 안에 답한다.
  - 그 밖의 실패(키, 막힘, 잘림, 모양 틀림, `bad_request` 등)는 다시 부르지도 넘어가지도 않고 그대로 낸다.
- 넘어갈 모델들은 `BudgetedLLM(..., fallbacks=(…))`의 안 클라이언트들이다(모두 같은 등급, 무료 모델 표 안). 부를 때 넘어갈 모델이 주어진 인자(생각 값 등, `check_options`)를 받지 않거나 오늘 날짜의 값 표 줄이 없으면 그 모델은 부르지 않고 건너뛴다(글에 "건너뜀(skipped)"). 고른 모델(첫 모델)이 받지 않으면 전처럼 부르지 않고 거절한다(`bad_request`, 값이 없으면 `budget`). `create_llm`이 같은 무료 키로 [GeminiClient.with_model](../../../src/roboframework/llm/gemini.py#GeminiClient.with_model)을 불러 만든다. 유료의 `BudgetedLLM`은 `fallbacks`를 받지 않는다(`ValueError`).
- **다음 무료 모델로**: 한 모델에서 다시 불러도 안 되거나(붐빔, 시간 초과, 분 한도), 하루 한도의 429를 받거나, 아래 하루 수가 찼으면 다음 무료 모델로 넘어간다. 차례는 고른 모델(기본 `free_model`) 다음 `free_models`의 차례다. 유료로는 넘어가지 않는다. `create_llm(..., fallback=False)`(연결 시험은 `--no-fallback`)면 고른 모델만 부른다.
- **어느 모델이 답했는지**: `Completion.model`(답의 `modelVersion`, 없으면 부른 모델), 비용 기록의 줄마다의 `model`, 연결 시험의 출력에 남는다. 모든 모델이 실패하면 마지막 실패의 종류로 `LLMError`를 내고, 글에 모델마다 무엇 때문이었는지를 적는다(예: "free tier gave no answer: gemini-3.5-flash-lite 붐빔(busy) x4; gemini-3.8-flash 하루 한도(daily_quota)").
- **하루 한도를 기억함**: 하루 한도의 429를 받으면 그 시도의 `settle` 줄에 `"cause": "daily_quota"`를 적는다. 그 시도의 `reserve` 줄의 시각(요청을 보낸 때)이 오늘(태평양 날짜)인 그런 줄이 있는 모델은 다음 초기화(태평양 자정)까지 부르지 않는다(넘어가기만 한다). 다른 프로세스도 같은 기록으로 안다.
- **모델마다 분과 하루 수**: [4.8](#48-무료-등급)의 호출 수 한도에 걸린 모델은 부르지 않고 넘어간다. 실패한 요청도 `reserve` 줄이 있으므로 센다(503과 시간 초과도 공급자의 하루 수에 든다). 공급자는 프로젝트와 모델마다 세므로, 같은 키(프로젝트)를 쓰는 곳은 모두 같은 LLM 폴더를 써야 맞게 센다.
- 그림자 값의 하루 한도([4.8](#48-무료-등급))에 걸리면 모든 모델에 같으므로 넘어가지 않고 그대로 `budget`이다.
- **분 한도면 기다리기**(M4-T1): `create_llm(..., wait_for_minute_limit=True)`(안에서 `BudgetedLLM(..., minute_wait_seconds=<설정의 free_minute_wait_seconds>)`)로 켠 부르는 쪽만 쓴다. 에이전트처럼 기다려도 되는 쪽이 켠다. 켜지 않으면 지금과 같다.
  - 무료 모델이 분 한도에 걸리면(우리가 센 지난 60초의 수가 `free_model_requests_per_minute`에 닿았거나, 공급자가 분 한도의 429를 줌) 다음 모델로 넘어가거나 실패하지 않고 기다렸다가 같은 모델을 다시 부른다. 이 기다림은 다시 부르기의 횟수에 세지 않는다.
  - 기다리는 시간: 우리가 센 수면 지난 60초 안의 그 모델의 가장 이른 `reserve` 줄이 60초를 넘길 때까지와 1초. 공급자의 429면 `retry_after_seconds`, 없으면 다시 부르기의 기다림(`retry_base_seconds × (1 + 흔들림)`). 어느 쪽이든 가장 짧은 기다림은 1초다.
  - 한 호출에서 기다린 합이 `free_minute_wait_seconds`(기본 65초)를 넘게 되면 더 기다리지 않고 지금처럼 다음 모델로 넘어간다.
  - 기다린 시간은 전체 시간 한도에 넣지 않는다(그만큼 늘린다). 기다리는 동안 기록의 잠금을 쥐지 않는다: 잡기가 거절되면 잠금을 놓은 뒤에 기다리고, 다시 잠가 센다. 그래서 다른 프로세스가 그 사이에 불러도 한도를 넘지 않는다.
  - 하루 한도(모델의 하루 수, 하루 한도의 429, `caller`의 하루 부르는 수)와 돈의 한도는 기다리지 않는다.
- **무료 한도에서 유료로 잇기**(M4-T1, 사용자 결정 S73): `create_llm(..., tier="free", paid_backup=True)`로 켠 무료 부르는 쪽(`agent.collect.read`, `agent.convert.formula`, `agent.convert.repair`, `agent.convert.code`, `agent.convert.code_repair`)만 쓴다. 켜지 않으면 지금과 같다.
  - 길은 하나다: 무료 → (무료의 분 한도나 하루 한도에 걸리면) 같은 모델의 유료 → (유료도 안 되면) 분 한도일 때만 위의 기다리기 → 다시 무료. 켜면 다른 무료 모델로 바꿔 부르기는 끈다(글을 읽는 질이 흔들린다). 무료 한도란 우리가 센 분·하루 수에 닿음, 공급자의 분 한도나 하루 한도의 429다.
  - 유료는 그 때마다 한 번만 부른다(다시 부르지 않는다). 유료 키(`GEMINI_API_KEY`)는 `create_llm`에서 함께 읽는다. 없으면 유료 없이 만들고, 무료 한도에 걸릴 때 `(paid) skipped`와 키가 없다는 글을 적는다(키 값은 적지 않는다).
  - 지킬 셈: 부르는 이름(`caller`)마다 하루(KST)에 유료 호출 수가 무료 호출 수를 넘지 않는다. 무료 수는 그날 그 이름의 무료 `reserve` 줄 가운데 확정 줄에 `"answered": true`가 있고 토큰이 하나라도 있는 것만 센다. `answered`는 공급자의 답을 받아 쓴 양을 알 때(성공, 또는 막힘·잘림처럼 답의 본문에 쓴 양이 온 실패) 무료의 확정 줄에만 적는다(유료 줄은 전과 같다). 연결 거절, 이름을 찾지 못함, 시간 초과, 503처럼 답을 받지 못한 실패는 원인이 없는(`cause`가 `None`인) 것도 있어 원인으로 가리지 않고 이 표시로 가린다. 표시가 없는 옛 줄, 보내지 못했거나 아직 끝나지 않은 무료 호출은 세지 않는다. 유료 수는 그날 그 이름의 유료 `reserve` 줄을 모두 센다(잡아 둔 것까지). 그래서 늘 넘지 않는 쪽으로 센다. 셈과 잡아 두기는 비용 기록의 같은 잠금 안에서 하므로 여러 프로세스가 함께 불러도 넘지 않는다. 넘게 되면 유료를 잡지 않고 `LLMBudgetError`(`limit="day"`)다.
  - 유료의 돈의 한도(전체 하루·한 달, `agent.` 무리의 하루·한 달)와 `caller_daily_limits`는 그대로 지킨다. 유료 줄은 비용 기록에 `"tier": "paid"`로 남는다.
  - 무료 키의 실패와 유료 키의 실패를 나누어 적는다: 끝의 실패 글에 모델마다 `(free)`·`(paid)`를 붙여 무엇 때문이었는지 적는다. 유료가 잡기를 거절당했으면 `(paid) refused`와 까닭을 적는다.
- **한도의 까닭**(M4-T1): 부르는 쪽은 `LLMError.limit`([LLMLimit](../../../src/roboframework/llm/client.py#LLMLimit))으로 한도의 종류를 구분한다. `minute`은 무료 모델의 분 한도, `day`는 하루의 한도(무료 모델의 하루 수와 하루 한도의 429, `caller_daily_limits`의 하루 부르는 수), `money`는 돈의 한도(유료의 하루·한 달, 무리의 원화, 무료의 그림자 값)다. 한도가 아닌 실패(설정을 읽지 못함, 값이 없는 모델, 연결 실패 등)는 `None`이다. 무료 모델 모두가 한도로 넘어가 답이 없으면 끝의 실패는 `LLMBudgetError`(`kind="budget"`)이고 `limit`은 마지막 모델의 까닭이다. 전에는 이것이 `LLMError`여서 부르는 쪽이 연결 실패와 나누지 못했다. 붐빔이나 시간 초과가 섞여 끝나면 지금처럼 `LLMError`다.

### 4.9 연결 시험

```text
python -m roboframework.llm check [--tier paid|free] [--model <모델>] [--no-fallback]
```

- [main](../../../src/roboframework/llm/check.py#main)`(argv=None, **testing)`이 이 명령이고([__main__.py](../../../src/roboframework/llm/__main__.py)가 부른다), `caller`는 [CONNECTION_TEST_CALLER](../../../src/roboframework/llm/check.py#CONNECTION_TEST_CALLER)(`llm.connection-test`)다. 정해 둔 글 하나("Reply with the single word OK.")만 보내고(`max_output_tokens` 512), 계좌·주문·사용자 글을 보내는 길이 없다. **생각하는 모델에 작은 `max_output_tokens`를 주면 생각 토큰에 다 쓰여 답이 잘린다(`truncated`, `MAX_TOKENS`).** 생각 토큰도 `maxOutputTokens` 안에 들기 때문이다([4.1](#41-공식-문서에서-확인한-것)). `gemini-3.8-flash`는 생각을 끌 수 없고(가장 적은 값이 `low`) 이 글에도 생각에 45~81토큰을 썼다(2026-12-25, 16일 때 세 번 모두 잘림). 그래서 512를 쓴다.
- 성공하면 등급, 답한 모델, 토큰 수, 원화 비용(무료면 그림자 값)을 한 줄로 찍고 0, `LLMError`면 종류와 글을 표준 오류에 찍고 1이다. 답의 글은 찍지 않는다.
- `testing`(`environ`, `lookup`, `http`, `clock`)은 테스트만 쓴다.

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
- [DayOrder](../../../src/roboframework/broker/client.py#DayOrder)는 하루의 주문 하나다. `order: Order`와 `original_order_id: str | None`(정정·취소 요청이면 원주문 번호, 자기 번호와 같으면 `ValueError`). 정정·취소 요청 줄의 상태 `CANCELLED`는 "이 줄에 살아 있는 수량이 없다"는 뜻이고, 요청이 받아들여졌는지는 원주문 줄로 본다.
- [Position](../../../src/roboframework/broker/client.py#Position)은 보유 종목 하나다. `instrument: Instrument`, `quantity: Decimal`(0이 아님. 음수는 매도 포지션), `average_price: Decimal`(0 이상).
- [CashBalance](../../../src/roboframework/broker/client.py#CashBalance)는 통화 하나의 현금이다. `currency: Currency`, `cash: Decimal`(예수금), `available: Decimal`(주문 가능 금액).
- [AccountSnapshot](../../../src/roboframework/broker/client.py#AccountSnapshot)은 한 시점의 계좌 상태다. 엔진이 다시 켜졌을 때 자기 기록과 맞춰 보는 데 쓴다.
  - 필드: `mode: AccountMode`, `balances`, `positions`, `open_orders`(각각 `CashBalance`, `Position`, `Order`의 튜플. 다른 순서열을 주면 튜플로 바꿔 담는다), `taken_at: datetime`(시간대 있음).
  - 같은 통화의 잔고, 같은 종목의 보유, 같은 주문 번호가 두 번 나오면 `ValueError`, `open_orders`에 `is_open`이 거짓인 주문이 있으면 `ValueError`를 낸다.
- [OrderFillSummary](../../../src/roboframework/broker/client.py#OrderFillSummary)는 **주문 하나의 체결을 합친 것**이다. 체결 한 건마다가 아니다. 한국투자증권의 조회가 주문마다 합친 값만 주기 때문이다([5.5.8](#558-하루-체결-내역)).
  - `order_id: str`(증권사 주문 번호, 비지 않음), `instrument: Instrument`, `side: OrderSide`, `filled_quantity: Decimal`(그 날까지 합친 체결 수량, 0보다 큼), `average_price: Decimal`(체결 수량으로 가중한 평균 체결 가격, 0보다 큼), `filled_amount: Decimal | None`(합친 체결 금액, 주면 0보다 큼), `original_order_id: str | None`(원주문 번호 `orgn_odno`. 정정 주문이면 그 원래 주문, 아니면 `None`. 기본값 `None`), `ordered_at: datetime`(주문 시각), `notified_at: datetime | None`(증권사의 마지막 체결 통보 시각. 주지 않으면 `None`), `fee: Decimal | None`, `tax: Decimal | None`(그 주문의 수수료와 세금. 증권사가 주문마다 주지 않으면 `None`이다. 0으로 적지 않는다).
  - 시각은 시간대가 있어야 하고, 수수료·세금은 주면 0 이상이어야 한다. 어기면 `ValueError`, 타입이 틀리면 `TypeError`다.

### 5.2 BrokerClient

[BrokerClient](../../../src/roboframework/broker/client.py#BrokerClient)는 증권사 계좌 하나에 대한 추상 클래스다. 구현 하나가 계좌 하나에 연결된다. 실패는 [BrokerError](../../../src/roboframework/broker/client.py#BrokerError)나 그 하위 예외로 낸다.

- `__init__(*, allow_live: bool = False)`: 실전 계좌 사용을 켤지 받는다. `bool`이 아니면 `TypeError`. `allow_live` 속성으로 읽는다. 구현이 이 생성자를 부르지 않았으면 `allow_live`는 거짓이다.
- `mode`(추상 속성): 연결된 계좌가 모의인지 실전인지. 설정이 아니라 연결된 계좌로 구현이 판단해 돌려준다.
- `get_balances() -> tuple[CashBalance, ...]`, `get_positions() -> tuple[Position, ...]`, `get_open_orders() -> tuple[Order, ...]`: 잔고, 보유 종목, 미체결 주문을 조회한다. 각각 `_get_balances()`, `_get_positions()`, `_get_open_orders()`를 불러 튜플로 돌려준다. 구현이 그 타입이 아닌 값을 섞어 돌려주거나 `get_open_orders`에 `is_open`이 거짓인 주문이 섞여 오면 `BrokerError`를 낸다.
- `place_order(request: OrderRequest) -> Order`: 주문을 낸다. `OrderRequest`가 아니면 `TypeError`. `_place_order(request)`를 부르고, 돌려받은 값이 `Order`가 아니거나 그 `request`가 보낸 것과 다르면 `BrokerError`를 낸다.
- `cancel_order(order_id: str) -> Order`: 주문을 취소한다. `order_id`를 `require_text`로 검사하고 `_cancel_order(order_id)`를 불러 취소 요청 뒤의 주문 상태를 돌려준다. 돌려받은 값이 `Order`가 아니거나 주문 번호가 다르면 `BrokerError`를 낸다.
- `snapshot() -> AccountSnapshot`: 잔고, 보유 종목, 미체결 주문을 차례로 조회해 [AccountSnapshot](#51-주문과-계좌-타입)으로 묶는다. `taken_at`은 조회를 시작한 UTC 시각이다. 세 조회는 원자적이지 않으므로, 그 사이의 체결은 맞춰 보는 쪽이 다시 조회해 확인한다.
- `get_fill_summaries(day: date) -> tuple[OrderFillSummary, ...]`: 그 날(거래소 날짜) 체결이 있던 주문마다 합친 체결을 조회한다. `date`가 아니거나 `datetime`이면 `TypeError`. 실전 계좌 보호(5.3)를 거친 뒤 `_get_fill_summaries(day)`를 부르고, `OrderFillSummary`가 아닌 값이 섞이거나 같은 주문 번호가 두 번 나오면 `BrokerError`를 낸다. 체결이 없으면 빈 튜플이다. 읽기만 하는 조회라 부르는 쪽이 다시 불러도 된다.
- `get_day_orders(day: date) -> tuple[DayOrder, ...]`: 그 날의 주문을 **누가 어디서 냈든 모두** 조회한다(체결, 일부 체결, 미체결, 취소, 거부, 정정·취소 요청). 인자 검사와 실전 계좌 보호, 같은 번호의 거절은 `get_fill_summaries`와 같다. **빈 튜플은 0건이라는 뜻이고, 다 읽지 못했거나 모르는 꼴이 있으면 `BrokerError`다.** 부르는 쪽은 예외를 0건으로 보지 않는다. 보호 메서드 `_get_day_orders`는 추상이 아니고 기본은 `BrokerError`("not supported")다.
- 구현은 `mode`와 다섯 보호 메서드를 채운다. `_get_fill_summaries`는 추상이 아니고 기본은 [BrokerError](../../../src/roboframework/broker/client.py#BrokerError)("not supported")다. 체결 조회가 없는 구현(테스트의 가짜 증권사 등)을 깨지 않기 위해서다.

### 5.3 실전 계좌 보호

모의투자가 기본이고 실전 투자는 사용자가 직접 켜야 한다. 그래서 `BrokerClient`의 모든 공개 조회·주문 메서드(`get_balances`, `get_positions`, `get_open_orders`, `place_order`, `cancel_order`, `snapshot`, `get_fill_summaries`, `get_day_orders`)는 보호 메서드를 부르기 전에 계좌를 확인한다.

- `mode`가 `AccountMode`가 아니면 `BrokerError`를 낸다.
- `mode`가 `LIVE`이고 `allow_live`가 거짓이면 [LiveTradingDisabledError](../../../src/roboframework/broker/client.py#LiveTradingDisabledError)(`BrokerError`의 하위 예외)를 내고 증권사를 부르지 않는다.
- 실전 키를 넣었지만 실전 사용을 켜지 않은 설정도 주문 한 건 나가지 않는다. 계좌 종류를 설정이 아니라 연결된 계좌로 판단하기 때문이다.

### 5.4 다시 켜질 때 맞춰 보기

엔진이 다시 켜지면 주문 구성 요소는 새 주문을 내기 전에 `snapshot()`으로 증권사의 실제 잔고, 보유 종목, 미체결 주문을 받아 자기 기록과 맞춰 본다. 미체결 주문은 `client_order_id`로 엔진의 기록과 짝짓는다. 맞춰 보는 규칙(어긋나면 무엇을 따르는지)은 주문 구성 요소를 만드는 작업에서 정한다.

### 5.5 한국투자증권 모의투자 계좌

[KisPaperBroker](../../../src/roboframework/broker/kis.py#KisPaperBroker)는 한국투자증권 모의투자 계좌 하나에 연결하는 `BrokerClient`다. [roboframework.broker.kis](../../../src/roboframework/broker/kis.py)에 있다. 이 구현에는 실전 계좌로 가는 길을 두지 않고 `mode`는 늘 `PAPER`다. 실전 계좌는 다른 구현([5.6](#56-한국투자증권-실전-계좌))이 맡는다(S79). 조회와 응답 읽기([5.5.9](#559-모의와-실전이-함께-쓰는-조회)), 주문과 주문 기록([5.5.11](#5511-모의와-실전이-함께-쓰는-주문))은 둘이 함께 쓴다. 토큰, 호출 간격, 응답 검사, 다시 부르기는 시세 쪽의 [KisSession](#612-http와-호출-간격)을 바탕으로 하고, 모의 계좌의 연결은 아래 조회 세 개에 일시 오류 재시도를 더한다.

#### 5.5.1 만들기

인자는 모두 키워드 전용이다.

| 인자 | 타입 | 기본값 | 뜻 |
| --- | --- | --- | --- |
| `app_key`, `app_secret` | `str` | 없음 | 모의투자 앱키와 앱시크릿 |
| `account_number` | `str` | 없음 | 종합계좌번호 앞 8자리(숫자 8개) |
| `product_code` | `str` | `"01"` | 계좌상품코드(숫자 2개) |
| `token_path` | `str \| os.PathLike` | 없음 | 접근 토큰을 보관할 파일. 시세 쪽 실전 토큰 파일과 다른 파일을 준다([6.1.3](#613-접근-토큰)과 같은 방식). |
| `order_journal_path` | `str \| os.PathLike` | 없음 | 주문 기록 파일([5.5.5](#555-주문-기록과-client_order_id)) |
| `instrument_for` | `Callable[[str], Instrument] \| None` | `None` | 잔고와 남이 낸 주문의 종목 코드를 `Instrument`로 바꾸는 함수. `None`이면 국내 주식(`STOCK`)으로 본다. 응답만으로는 주식과 ETF를 가를 수 없기 때문이다. |
| `call_interval` | `timedelta \| None` | `None` | 호출 사이 최소 간격. `None`이면 1.1초(모의 한도 초당 1건) |
| `rate_limit_wait` | `timedelta` | 1초 | 재시도 대기의 기준 시간. `EGW00201`은 매번 그대로 기다리고 모의 조회의 다른 재시도는 이 시간에 재시도 번호를 곱한다. |
| `max_rate_limit_retries` | `int` | 3 | 요청 하나의 재시도 한도. `EGW00201`과 모의 조회의 다른 재시도가 같은 횟수를 쓴다. |
| `http`, `clock`, `monotonic`, `sleep` | | `None` | [6.1.1](#611-만들기)과 같다. 테스트는 가짜를 넣는다. |

- 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다. 키와 계좌 번호를 검사하는 예외 메시지에는 그 값을 넣지 않는다.
- 앱키, 앱시크릿, 접근 토큰, 계좌 번호는 로그, 예외 메시지, `repr`에 나오지 않는다. `repr`은 `KisPaperBroker(mode=PAPER)`다.
- [from_env](../../../src/roboframework/broker/kis.py#KisPaperBroker.from_env)`(*, token_path, order_journal_path, lookup=None, **options) -> KisPaperBroker`는 키를 이름으로 읽어 만든다. 이름은 `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET`, `KIS_PAPER_ACCOUNT_NO`다. `lookup`은 이름을 받아 값을 돌려주는 함수이고, `None`이면 [키 보관 설계](EngineSecrets.md)의 `roboframework.secrets.get_secret`이다(저장소에 없으면 환경 변수). `options`는 생성자의 나머지 인자다.
  - `KIS_PAPER_ACCOUNT_NO`는 `12345678`(상품코드는 `01`), `12345678-01`, `1234567801` 가운데 하나다. 뒤의 두 모양이면 뒤 2자리를 상품코드로 쓴다.
  - 값이 없거나 비었거나 `lookup`이 예외를 내면 이름만 담은 `BrokerError`를 낸다. 값과 원인 예외의 글은 넣지 않는다.

#### 5.5.2 모의만 부르기

- 주소는 모의 `https://openapivts.koreainvestment.com:29443` 하나다. 환경을 고르는 인자가 없고, 만든 `KisSession`의 환경이 `PAPER`가 아니면 만들기에서 `BrokerError`다.
- 부르는 API는 아래 다섯이다. 모두 [API 목록](../../../reference/api/kis/API목록.csv)의 모의 TR_ID다. 정정취소가능주문조회는 모의투자 미지원이라 미체결은 주식일별주문체결조회로 본다.

| 일 | API | TR_ID | 방법 | 경로 |
| --- | --- | --- | --- | --- |
| 현금·보유 | 주식잔고조회 | `VTTC8434R` | GET | `/uapi/domestic-stock/v1/trading/inquire-balance` |
| 주문 가능 금액 | 매수가능조회 | `VTTC8908R` | GET | `/uapi/domestic-stock/v1/trading/inquire-psbl-order` |
| 오늘의 주문 | 주식일별주문체결조회(3개월 이내) | `VTTC0081R` | GET | `/uapi/domestic-stock/v1/trading/inquire-daily-ccld` |
| 매도·매수 | 주식주문(현금) | `VTTC0011U`(매도), `VTTC0012U`(매수) | POST | `/uapi/domestic-stock/v1/trading/order-cash` |
| 취소 | 주식주문(정정취소) | `VTTC0013U` | POST | `/uapi/domestic-stock/v1/trading/order-rvsecncl` |

- 위 여섯 줄(방법, 거래 ID, 경로)이 이 구현의 허용 표 [PAPER_CALLS](../../../src/roboframework/broker/kis.py#PAPER_CALLS)이고 `KisSession`에 넘긴다. 표에 없는 요청은 HTTP를 부르기 전에 끝난다([6.1.2](#612-http와-호출-간격)). 시세의 표와 따로 둔다.
- 테스트가 지킨다: 모듈 소스에 실전 거래 코드(`TTTC`)와 실전 주소, `KisEnvironment.LIVE`가 없고, 모든 공개 메서드의 요청이 모의 주소로 가며 토큰 말고는 거래 ID가 `V`로 시작한다.
- 실패는 [KisBrokerError](../../../src/roboframework/broker/kis_account.py#KisBrokerError)(`BrokerError`의 하위 예외)다. 읽기 속성 `kind: FailureKind`([6.3](#63-에러-종류))와 `code: str | None`(응답 코드)를 갖는다. `KisSession`이 낸 `MarketDataError`를 같은 글, 종류, 코드로 바꿔 내고 원인 예외는 잇지 않는다. 증권사가 주문을 거부한 응답 코드는 6.3의 코드표에 없으면 `UNKNOWN`이고 코드는 그대로 담긴다.
- 공통 재시도: `EGW00201`은 `max_rate_limit_retries`번까지, 거부된 토큰은 한 번 새로 받아 같은 요청을 다시 보낸다([6.1.2](#612-http와-호출-간격), [6.1.3](#613-접근-토큰)). 두 경우는 게이트웨이에서 요청을 받기 전에 거부한 것으로 다룬다. 주문이나 취소에서 접수 여부가 불명확한 실패를 만나면 그대로 오류를 돌려주고 `snapshot()`으로 맞춰 본다([5.4](#54-다시-켜질-때-맞춰-보기)).
- 모의 계좌 조회: 위 표의 `GET` 세 줄에서 원장 한도 초과(`EGW00215`), 증권사 응답 코드가 없는 HTTP 429, `TRANSIENT`로 분류된 실패를 다시 시도한다. 연결 끊김·시간 초과, 일시 오류로 분류되는 증권사 코드, 응답 코드가 없는 HTTP 5xx가 `TRANSIENT`에 들어간다. 중지 코드(`stopped`), 토큰 발급 한도, 권한·업무 거절, 리다이렉트, 정상 HTTP 상태의 깨진 응답은 그대로 실패한다. `EGW00201`과 합쳐 같은 요청에서 기본 최대 세 번만 다시 보내고, 추가 경로의 대기는 기본 1·2·3초다. 호출 간격을 매번 지킨다. 끝까지 조회를 마치지 못한 주문 회차는 계좌를 확인하지 못한 오류로 끝난다.

#### 5.5.3 조회

- `_get_balances`: 주식잔고조회의 첫 쪽 `output2`(배열이면 첫 항목)와 매수가능조회의 `output`으로 원화 [CashBalance](#51-주문과-계좌-타입) 하나를 만든다.
  - `cash`는 `prvs_rcdl_excc_amt`(D+2 예수금)다. 오늘 체결한 매매가 보유 수량에는 바로 들어가므로, 결제가 끝난 뒤의 예수금을 써야 현금과 보유를 더한 평가액이 맞는다(증권사의 `tot_evlu_amt`도 유가증권 평가액과 D+2 예수금의 합이다).
  - `available`은 `nrcvb_buy_amt`(미수 없는 매수 금액)다. 미수를 쓰지 않는다. 매수가능조회는 `PDNO`와 `ORD_UNPR`를 비우고 `ORD_DVSN=00`, `CMA_EVLU_AMT_ICLD_YN=N`, `OVRS_ICLD_YN=N`으로 부른다. 공식 문서는 이때 수량 없이 금액만 온다고 적었다.
- `_get_positions`: 주식잔고조회를 끝까지 넘겨 `output1`의 행마다 [Position](#51-주문과-계좌-타입)을 만든다. 종목은 `instrument_for(pdno)`, 수량은 `hldg_qty`, 평균가는 `pchs_avg_pric`다. 보유 수량이 0인 행(당일 전량 매도한 종목이 며칠 남는다고 공식 문서에 적혀 있다)은 뺀다. 같은 종목이 여러 행으로 오면(공식 문서의 예는 현금과 자기융자를 따로 보인다) 수량을 더하고 평균가는 수량으로 가중한 평균이다. 수량이 더해 0이 되는 일은 없다고 본다(매도 포지션이 없다).
  - 조회 인자: `AFHR_FLPR_YN=N`, `OFL_YN=`(빈 값), `INQR_DVSN=02`(종목별), `UNPR_DVSN=01`, `FUND_STTL_ICLD_YN=N`, `FNCG_AMT_AUTO_RDPT_YN=N`, `PRCS_DVSN=00`(전일 매매 포함).
  - [모의 보유 종목 내보내기](Deploy.md#1377-모의-보유-종목의-분석-자료)는 [get_positions_for_export](../../../src/roboframework/broker/kis.py#KisPaperBroker.get_positions_for_export)로 같은 조회를 한다. 명시적인 빈 `output1` 배열은 빈 보유로 받고, `output1`이 빠졌거나 끝까지 읽었는지 확인할 수 없으면 `MALFORMED`다. 주문 엔진의 보유 조회는 기존 응답 규칙을 따른다.
- `_get_open_orders`: 오늘(시계의 한국 날짜)의 주식일별주문체결조회를 끝까지 넘겨 아직 체결될 수 있는 주문만 돌려준다.
  - 조회 인자: `INQR_STRT_DT`와 `INQR_END_DT`는 오늘, `SLL_BUY_DVSN_CD=00`, `PDNO`·`ORD_GNO_BRNO`·`ODNO`는 빈 값, `CCLD_DVSN=00`(전체), `INQR_DVSN=00`, `INQR_DVSN_1`은 빈 값, `INQR_DVSN_3=00`, `EXCG_ID_DVSN_CD=KRX`.
  - `orgn_odno`(원주문번호)가 있는 행은 정정·취소 주문 자체이므로 주문으로 세지 않는다. 그 결과는 원주문 행의 수량에 나타난다.
  - 주문 번호는 `odno`, 주문 시각은 `ord_dt`와 `ord_tmd`의 한국 시각이다.
- 연속 조회: 응답 헤더 `tr_cont`가 `F`나 `M`이면 다음 쪽이 있다. 요청 헤더 `tr_cont: N`과 앞 응답의 `ctx_area_fk100`, `ctx_area_nk100`을 `CTX_AREA_FK100`, `CTX_AREA_NK100`에 넣어 다음 쪽을 부른다. `D`, `E`, 빈 값이면 끝이다. 100쪽을 넘으면 `MALFORMED`다(끝나지 않는 응답을 막는다).
- 주문 상태는 행의 `ord_qty`(주문 수량), `tot_ccld_qty`(체결 수량), `rmn_qty`(잔여 수량), `rjct_qty`(거부 수량), `cncl_yn`(취소 여부)으로 위에서부터 정한다. 체결 수량이 주문 수량보다 크면 `MALFORMED`다.

| 조건 | 상태 |
| --- | --- |
| 잔여 수량 > 0이고 `cncl_yn`이 `Y`가 아님 | 체결 0이면 `PENDING`, 아니면 `PARTIALLY_FILLED` |
| 체결 수량 = 주문 수량 | `FILLED` |
| 체결 0이고 거부 수량 > 0 | `REJECTED` |
| 그 밖 | `CANCELLED` |

- 주문의 `request`는 주문 기록에 같은 날짜·주문 번호의 항목이 있고 종목 코드와 수량이 맞으면 그 항목에서 되살린다(엔진이 보낸 `OrderRequest`와 같다). 없거나 맞지 않으면 행에서 만든다. 종목은 `instrument_for(pdno)`, 매수·매도는 `sll_buy_dvsn_cd`(`01` 매도, `02` 매수), 주문구분 `ord_dvsn_cd`가 `01`이거나 `ord_unpr`가 0이면 시장가, 아니면 `ord_unpr`의 지정가다. `client_order_id`는 `kis:<주문일자>:<주문 번호>`다. 이 구현 밖(HTS 등)에서 낸 주문도 맞춰 보기에서 보이게 하기 위해서다.

#### 5.5.4 주문과 취소

- `_place_order`: HTTP를 부르기 전에 검사한다. 국내 시장의 주식이나 ETF가 아니거나, 수량이 정수가 아니거나, 지정가가 정수(원)가 아니면 [UnsupportedOrderError](../../../src/roboframework/broker/kis_account.py#UnsupportedOrderError)(`BrokerError`의 하위 예외)다. 주문 기록에 같은 `client_order_id`가 있으면 [DuplicateOrderError](../../../src/roboframework/broker/kis_orders.py#DuplicateOrderError)(`BrokerError`의 하위 예외)를 내고 보내지 않는다. 엔진이 같은 주문을 두 번 내지 않게 하는 마지막 막이다.
  - 본문: `CANO`, `ACNT_PRDT_CD`, `PDNO`(종목 코드), `ORD_DVSN`(`00` 지정가, `01` 시장가), `ORD_QTY`(정수 문자열), `ORD_UNPR`(지정가는 정수 문자열, 시장가는 `"0"`), `EXCG_ID_DVSN_CD=KRX`, 매도면 `SLL_TYPE=01`(일반 매도). 모두 문자열이다.
  - 응답 `output`의 `ODNO`(주문 번호), `KRX_FWDG_ORD_ORGNO`(한국거래소 전송 주문 조직 번호), `ORD_TMD`(주문 시각 `HHMMSS`)를 쓴다. `ODNO`가 없으면 `MALFORMED`다. `ORD_TMD`가 없거나 형식이 다르면 시계의 지금 시각을 쓴다.
  - 주문 기록에 항목을 더한 뒤 상태 `PENDING`, 체결 0인 `Order`를 돌려준다. 체결은 조회로 확인한다.
  - 주문은 접수됐는데 기록을 쓰지 못하면 주문 번호를 담은 `KisBrokerError`(`STORAGE`)를 낸다. 주문은 나갔으므로 부르는 쪽은 맞춰 보기로 확인해야 한다.
- `_cancel_order(order_id)`: 오늘의 주문 조회에서 그 주문 번호의 행을 찾는다. 없으면 `KisBrokerError`(`UNKNOWN`), 이미 체결될 수 없는 상태면 `BrokerError`를 내고 취소를 보내지 않는다.
  - 본문: `CANO`, `ACNT_PRDT_CD`, `KRX_FWDG_ORD_ORGNO`(주문 기록의 값, 없으면 행의 `ord_gno_brno`), `ORGN_ODNO`(주문 번호), `ORD_DVSN`(행의 `ord_dvsn_cd`), `RVSE_CNCL_DVSN_CD=02`(취소), `ORD_QTY`(잔여 수량), `ORD_UNPR="0"`, `QTY_ALL_ORD_YN=Y`(잔량 전부), `EXCG_ID_DVSN_CD=KRX`.
  - 취소가 접수되면 오늘의 주문을 다시 조회해 그 주문의 상태를 돌려준다. 취소가 아직 반영되지 않았으면 열린 상태 그대로 돌려준다.

#### 5.5.5 주문 기록과 client_order_id

한국투자증권 주문에는 부르는 쪽의 식별자를 담을 칸이 없다. 그래서 `client_order_id`와 증권사 주문 번호의 짝을 `order_journal_path`의 파일에 남겨 조회할 때 되살린다([5.1](#51-주문과-계좌-타입)).

- 파일은 JSON 객체 `{"orders": [...]}`이고 항목([JournalEntry](../../../src/roboframework/broker/kis_orders.py#JournalEntry))은 `date`(주문일자 `YYYYMMDD`, 한국 날짜), `order_id`, `orgno`(한국거래소 전송 주문 조직 번호, 없으면 `null`), `client_order_id`, `symbol`, `asset_class`, `side`, `quantity`, `order_type`, `limit_price`(문자열이나 `null`)다. 증권사 주문 번호는 날마다 새로 매겨질 수 있으므로 날짜와 주문 번호를 함께 열쇠로 쓴다.
- 쓰기는 토큰 파일과 같다(권한 `0600` 임시 파일을 `os.replace`, 폴더는 `0700`). 쓸 때 30일보다 오래된 항목은 버린다. 그래서 같은 `client_order_id`를 막는 기간도 30일이다.
- 파일이 없으면 빈 기록이다. 읽지 못하거나 형식이 틀리면(UTF-8이 아님, 너무 깊은 JSON, UTF-8로 다시 쓸 수 없는 글자 포함) `KisBrokerError`(`STORAGE`)이고 주문도 취소도 보내지 않는다. 주문은 증권사를 부르기 앞에 본다. 모의와 실전이 같다. 시세 토큰과 달리 무시하고 덮어쓰면 짝과 중복 막기를 잃기 때문이다.
- 여러 프로세스가 같은 파일을 함께 쓰는 경우는 다루지 않는다(주문 구성 요소 하나가 쓴다).

#### 5.5.6 확인 명령

리드가 모의 계좌로 연결을 확인하는 명령이다. 조회만 하고 주문은 내지 않는다.

```text
python -m roboframework.broker.kis check --token-path <토큰 파일> --journal-path <주문 기록 파일>
```

- [main](../../../src/roboframework/broker/kis.py#main)`(argv=None, *, lookup=None, http=None) -> int`이 이 명령이다. `lookup`과 `http`는 테스트가 가짜를 넣는 자리다.
- `from_env`로 만들어 `snapshot()`을 한 번 부르고 계좌 종류, 원화 현금과 주문 가능 금액, 보유 종목(종목 코드, 수량, 평균가), 미체결 주문(주문 번호, 종목 코드, 매수·매도, 수량, 체결 수량, 상태)을 찍는다. 키와 계좌 번호는 찍지 않는다.
- 성공하면 종료 코드 0, `BrokerError`면 그 종류와 글을 표준 오류에 찍고 1이다.

#### 5.5.7 응답 필드와 확인 정도

모든 필드는 [전체 문서](../../../reference/api/kis/한국투자증권_오픈API_전체문서_20261216.xlsx)의 시트(주식잔고조회, 매수가능조회, 주식일별주문체결조회, 주식주문(현금), 주식주문(정정취소))에서 왔다. 우리 모의 키로 불러 본 것은 아직 없다. 테스트의 고정 응답(`tests/unit/roboframework/broker/fixtures/`의 JSON 파일)은 공식 문서의 응답 예에서 계좌 번호 같은 값을 바꿔 만들었다.

| API | 쓰는 필드 | 값 |
| --- | --- | --- |
| 주식잔고조회 | `output1[].pdno`, `hldg_qty`, `pchs_avg_pric`, `output2[0].prvs_rcdl_excc_amt`, `ctx_area_fk100`, `ctx_area_nk100`, 응답 헤더 `tr_cont` | 수량과 금액은 숫자 문자열 |
| 매수가능조회 | `output.nrcvb_buy_amt` | 숫자 문자열 |
| 주식일별주문체결조회 | `output1[].ord_dt`, `ord_gno_brno`, `odno`, `orgn_odno`, `sll_buy_dvsn_cd`, `pdno`, `ord_qty`, `ord_unpr`, `ord_tmd`, `tot_ccld_qty`, `cncl_yn`, `ord_dvsn_cd`, `rmn_qty`, `rjct_qty`, `ctx_area_fk100`, `ctx_area_nk100`, 응답 헤더 `tr_cont` | 날짜 `YYYYMMDD`, 시각 `HHMMSS` |
| 주식주문(현금) | `output.ODNO`, `KRX_FWDG_ORD_ORGNO`, `ORD_TMD` | 대문자 이름(문서의 예) |
| 주식주문(정정취소) | 성공 여부(`rt_cd`)만 | 문서의 표는 소문자, 예는 대문자 이름이라 읽지 않는다 |

| 응답 코드 | 뜻 | 확인 정도 |
| --- | --- | --- |
| `APBK0013` | 주문 전송 완료(주문, 정정취소) | 공식 문서의 예 |
| `KIOK0510` | 조회 완료(매수가능조회) | 공식 문서의 예 |
| `EGW…` 등 | [6.3의 코드표](#한국투자증권-코드표)를 따른다 | 6.3과 같다 |

확인하지 못한 것(리드가 모의 계좌로 확인할 것):

- 모의 계좌에서 `prvs_rcdl_excc_amt`(D+2 예수금)와 `nrcvb_buy_amt`가 실제 현금과 맞는지, 매수가능조회를 종목 없이 불러도 `nrcvb_buy_amt`가 오는지.
- 취소 본문의 `ORD_QTY`에 잔여 수량을 넣는 것이 맞는지(공식 예는 정정만 보인다). `QTY_ALL_ORD_YN=Y`이면 수량은 보지 않는다고 짐작한다.
- 주식일별주문체결조회에서 취소된 원주문 행의 `cncl_yn`과 `rmn_qty`가 어떻게 바뀌는지, 취소가 얼마나 빨리 반영되는지.
- 주문 응답의 `KRX_FWDG_ORD_ORGNO`와 조회의 `ord_gno_brno`가 같은 값인지(공식 예에서는 둘 다 `06010`).
- 연속 조회 응답 헤더 `tr_cont`의 실제 값과 모의 계좌의 쪽 크기(공식 문서: 잔고 20건, 주문체결 15건).
- 주문 거부(잔고 부족, 호가 단위 틀림 등)의 응답 코드. 지금은 코드표에 없으므로 `UNKNOWN`으로 낸다.

#### 5.5.8 하루 체결 내역

`_get_fill_summaries(day)`는 [주식일별주문체결조회](#553-조회)(`GET /uapi/domestic-stock/v1/trading/inquire-daily-ccld`, 모의 `VTTC0081R`)를 그 날 하루로 부른다. 새 API가 아니라 미체결 주문 조회와 같은 API다. 모의 주소와 모의 거래 ID만 쓰므로 실전 계좌로는 부를 수 없다([5.5.2](#552-모의만-부르기)).

- 인자: `INQR_STRT_DT`·`INQR_END_DT`는 `day`(YYYYMMDD), `CCLD_DVSN=01`(체결만), `INQR_DVSN=01`(정순), `SLL_BUY_DVSN_CD=00`, `INQR_DVSN_3=00`, `EXCG_ID_DVSN_CD=KRX`, 나머지는 미체결 조회와 같다. 연속 조회(`tr_cont`, `CTX_AREA_*`)로 끝까지 읽는다. 100쪽을 넘으면 `MALFORMED`다.
- 날짜: 오늘(시계의 한국 날짜)보다 뒤면 `ValueError`, 90일보다 앞이면 `ValueError`다. 이 거래 ID는 공식 문서상 "3개월 이내"만 주고 그 전은 다른 거래 ID(`VTSC9215R`)라서다. 90일은 3개월을 안전하게 줄여 잡은 값이다.
- 행마다(`output1`):

| 필드 | 쓰는 곳 | 규칙 |
| --- | --- | --- |
| `odno` | `order_id` | 비면 `MALFORMED` |
| `orgn_odno` | `original_order_id` | 비면 `None` |
| `ord_dt` | | `day`와 같아야 한다 |
| `pdno` | `instrument`(`instrument_for`) | |
| `sll_buy_dvsn_cd` | `side`(`01` 매도, `02` 매수) | 그 밖은 `MALFORMED` |
| `tot_ccld_qty` | `filled_quantity` | 0이면 그 행을 뺀다(체결 없음) |
| `avg_prvs` | `average_price` | 체결이 있는데 0이거나 비면 `MALFORMED` |
| `tot_ccld_amt` | `filled_amount` | 비거나 0이면 `None` |
| `ord_tmd` | `ordered_at`(HHMMSS, 한국 시각) | 틀리면 `MALFORMED` |
| `infm_tmd` | `notified_at` | 비거나 틀리면 `None` |

- 원주문 번호(`orgn_odno`)가 있는 행(정정·취소 주문)도 체결이 있으면 담고 `original_order_id`에 원주문 번호를 둔다(E989). 같은 주문의 정정 전후는 이 번호로 잇는다. 취소 행은 체결이 0이라 빠진다. 같은 주문 번호가 두 번 나오면 `MALFORMED`다.
- 수수료·세금: 응답의 행에는 주문마다의 수수료·세금이 없다. 그래서 `fee`, `tax`는 늘 `None`이다. `output2`의 `prsm_tlex_smtl`은 공식 표의 이름 칸이 한 줄씩 어긋나 있어 "총체결금액"인지 "추정제비용합계"인지 확실하지 않고, 하루 전체의 값이라 주문마다 나눌 수 없어 쓰지 않는다.
- 실패: 응답 오류와 HTTP 실패는 조회와 같다([5.5.3](#553-조회), `KisBrokerError`). 초당 한도 초과는 `max_rate_limit_retries`만큼 다시 부른다. 읽기 요청이라 다시 불러도 주문이 다시 나가지 않는다. 메시지에 키, 계좌 번호, 접근 토큰이 있으면 가린다.

확인한 것(공식 문서, `reference/api/kis/`의 전체문서 xlsx 주식일별주문체결조회 시트): 주소, 모의 거래 ID(3개월 이내 `VTTC0081R`), 인자와 `CCLD_DVSN`의 값, 응답 행의 필드 이름(`tot_ccld_qty` 총체결수량, `avg_prvs` 평균가, `tot_ccld_amt` 총체결금액, `infm_tmd` 통보시각), 행마다 수수료·세금 필드가 없다는 것, 연속 조회.

짐작한 것(리드가 2026-12-28 첫 모의 주문 뒤 실제 응답으로 확인할 것):

- 한 주문이 여러 번 나눠 체결돼도 한 행에 합쳐 나온다는 것(체결 한 건마다 행이 따로 오지 않는다는 것).
- `avg_prvs`가 체결 수량으로 가중한 평균 체결 가격이고 `tot_ccld_amt`가 그 금액의 합이라는 것(`avg_prvs × tot_ccld_qty ≈ tot_ccld_amt`인지 본다).
- `infm_tmd`가 마지막 체결 통보 시각이라는 것. 모의에서 비어 오면 `notified_at`은 `None`이다.
- `CCLD_DVSN=01`이 체결이 하나라도 있는 주문(일부 체결 포함)을 모두 준다는 것.
- 모의 계좌의 `output2`에 비용 값이 오는지, 오면 어느 필드인지.

#### 5.5.9 모의와 실전이 함께 쓰는 조회

[KisAccount](../../../src/roboframework/broker/kis_account.py#KisAccount)([roboframework.broker.kis_account](../../../src/roboframework/broker/kis_account.py))는 잔고, 보유, 하루 체결, 하루의 주문을 부르고 읽는 `BrokerClient`의 바탕이다. 주문을 보내는 코드와 거래 코드는 없다. 구현이 아래를 정한다.

| 정하는 것 | 모의 | 실전 |
| --- | --- | --- |
| 거래 ID 셋([KisQueryCodes](../../../src/roboframework/broker/kis_account.py#KisQueryCodes): 잔고, 매수가능, 주문체결) | `VTTC…` | `TTTC…` |
| 주문체결조회의 거래소 `EXCG_ID_DVSN_CD` | `KRX`(공식 문서: 모의는 KRX만) | `ALL` |
| 한 번에 오는 줄 수(공식 문서): 잔고 / 주문체결 | 20 / 15 | 50 / 100 |
| 끝까지 읽었는지의 엄격한 검사 | 하루의 주문만 | 모든 연속 조회 |

엄격한 검사는 아래 가운데 하나라도 있으면 `MALFORMED`다. 모의의 다른 조회는 지금의 동작([5.5.3](#553-조회))을 바꾸지 않으려고 하지 않는다.

- `output1`이 목록이 아니거나 없다(0건은 빈 목록으로 온다고 본다).
- `tr_cont`가 `F`, `M`, `D`, `E`, 빈 값이 아니다.
- `tr_cont`가 비었는데 줄이 한 번에 오는 수만큼 꽉 찼다(더 있는지 모른다).
- 다음 쪽이 있다면서 `ctx_area_nk100`이 비었거나 앞에서 쓴 열쇠와 같다.
- `tr_cont`가 비었는데 `ctx_area_nk100`이 있다. 끝이라는 말 없이 다음 쪽의 열쇠만 온 것이라, 더 있는데 머리만 빠졌을 수 있다. `D`나 `E`가 오면 열쇠가 남아 있어도 끝으로 본다(답이 끝이라고 말했다). `ctx_area_fk100`은 물은 조건을 되돌려 주는 칸이라 보지 않는다.
- HTTP 상태가 200이 아니다. `rt_cd`가 `0`이어도 같다. 실전은 연속 조회가 아닌 매수가능조회와 잔고의 첫 쪽에도 본다.

수는 자릿수가 30을 넘으면(`1E+999999999` 등) `MALFORMED`다. 깊게 겹쳐 읽지 못하는 JSON은 JSON 객체가 아닌 답과 같이 `KisBrokerError`다.

#### 5.5.10 하루의 주문을 모두 읽기

`_get_day_orders(day)`는 주식일별주문체결조회를 `CCLD_DVSN=00`(전체), `INQR_DVSN=01`(정순)으로 부른다. 나머지 인자와 날짜 범위(오늘까지, 90일 안)는 [5.5.8](#558-하루-체결-내역)과 같다. 정순으로 읽는 까닭은 읽는 동안 새 주문이 생겨도 앞쪽이 밀리지 않게 하려는 것이다. 늘 엄격하게 읽는다([5.5.9](#559-모의와-실전이-함께-쓰는-조회)). 모의에서는 주문 기록에 있는 주문의 `client_order_id`를 되살리고, 나머지는 `kis:<날짜>:<주문 번호>`다. 실전 구현은 주문을 내지 않아 기록이 없으므로 모두 `kis:…`다.

줄마다 아래를 보고, 하나라도 어긋나면 그 날 전체가 `MALFORMED`다. 일부만 돌려주지 않는다.

- `odno`가 있고 하나뿐이다. `ord_dt`가 물은 날이다. `orgn_odno`가 있으면 그 원주문도 목록에 있다.
- `ord_qty`, `tot_ccld_qty`, `rmn_qty`, `rjct_qty`, `cncl_cfrm_qty`가 모두 숫자만으로 적은 15자리까지의 정수 글이고(빈칸은 0으로 읽지 않는다), 주문 수량은 0보다 크며 체결 + 잔여 + 거부가 주문 수량을 넘지 않는다.
- `cncl_yn`은 빈칸, `N`, `Y` 가운데 하나다.
- 주문 수량에서 체결, 잔여, 거부를 뺀 것이 남으면 까닭이 있어야 한다: `cncl_cfrm_qty`가 그 남은 수와 같음, `cncl_cfrm_qty`가 0이고 `cncl_yn=Y`임, 이 주문을 원주문으로 가리키는 줄이 있음, 이 줄이 정정·취소 요청임. `cncl_cfrm_qty`가 그 남은 수보다 많으면 어느 줄이든 어긋난 것이다.
- **총주문수량**: 쪽마다 `output2.tot_ord_qty`가 숫자 글로 있어야 한다. 쪽마다의 값 가운데 가장 큰 것을 모든 쪽의 `ord_qty` 합과 견준다. 이것이 빈 목록이나 일부만 온 목록을 0건이나 전부로 보지 않게 하는 검사다.
  - 모든 줄의 합보다 크면 `MALFORMED`다(읽지 못한 주문이 있다).
  - 정정·취소 요청(`orgn_odno`가 있는 줄)의 수량을 총수량에 넣는지 모른다. 그래서 요청을 넣은 합과 같거나, 요청을 뺀 합 이하이면 받는다. 둘 사이의 값이면 요청의 수량이 빠진 주문을 가렸을 수 있으므로 `MALFORMED`다.
  - 읽은 것이 더 많으면 받는다. 빠진 주문이 있다는 표시가 아니고, 거부된 주문을 빼고 세거나 쪽마다 따로 세는 답일 수 있기 때문이다.
- `sll_buy_dvsn_cd`는 `01`이나 `02`, `ord_tmd`는 시각이다.

| 조건(위에서부터) | 상태 |
| --- | --- |
| 잔여 > 0(`cncl_yn=Y`이거나 거부가 있으면 `MALFORMED`) | 체결 0이면 `PENDING`, 아니면 `PARTIALLY_FILLED` |
| 체결 = 주문 수량 | `FILLED` |
| 거부 = 주문 수량 | `REJECTED`(일부만 거부면 `MALFORMED`) |
| 그 밖 | `CANCELLED` |

**담기지 않는 것**: 아직 주문으로 나가지 않은 예약주문은 다른 API(`CTSC0004R`)라 오지 않는다.

#### 5.5.11 모의와 실전이 함께 쓰는 주문

[KisOrderAccount](../../../src/roboframework/broker/kis_orders.py#KisOrderAccount)([roboframework.broker.kis_orders](../../../src/roboframework/broker/kis_orders.py))는 [KisAccount](#559-모의와-실전이-함께-쓰는-조회)에 주문과 취소([5.5.4](#554-주문과-취소)), 주문 기록([5.5.5](#555-주문-기록과-client_order_id))을 더한 바탕이다. 구현은 거래 ID 셋([KisOrderCodes](../../../src/roboframework/broker/kis_orders.py#KisOrderCodes): 매수, 매도, 취소)과, 오늘의 주문 하나를 그 응답 줄과 함께 찾는 법을 정한다. 실전 주문을 보내도 되는지는 여기서 보지 않는다([5.6.6](#566-주문의-자물쇠)). 주문과 취소의 시험은 두 구현으로 똑같이 돈다.

### 5.6 한국투자증권 실전 계좌

[KisLiveBroker](../../../src/roboframework/broker/kis_live.py#KisLiveBroker)([roboframework.broker.kis_live](../../../src/roboframework/broker/kis_live.py))는 한국투자증권 실전 계좌 하나의 `BrokerClient`다. `mode`는 늘 `LIVE`다. 사용자가 허락한 것은 실전 계좌의 조회와, 잠가 둔 주문 코드를 만드는 것까지다. **실전 주문은 허락하지 않았다**(S79). 그래서 지금의 코드는 주문과 취소를 한 건도 보내지 않는다([5.6.6](#566-주문의-자물쇠)). 이 구현을 만드는 자리와 허가를 읽는 일은 엔진이 맡는다.

#### 5.6.1 만들기

인자는 [KisPaperBroker](#551-만들기)와 같고 다른 점은 아래뿐이다.

- `order_permit: Callable[[], str | None] | None = None`이 있다. 허가를 묻는 함수이고 [5.6.6](#566-주문의-자물쇠)에 적는다.
- `order_journal_path`는 주지 않아도 된다(`None`). 그때는 조회만 되고 주문과 취소는 거절이다. 주면 모의와 같은 모양의 주문 기록([5.5.5](#555-주문-기록과-client_order_id))이고, 모의와 다른 파일을 준다.
- `allow_live: bool = False`가 있다. 거짓이면 조회도 하지 않는다([5.3](#53-실전-계좌-보호)). `call_interval`의 기본은 실전의 0.06초다.
- [from_env](../../../src/roboframework/broker/kis_live.py#KisLiveBroker.from_env)`(*, token_path, lookup, **options)`는 `KIS_LIVE_ORDER_APP_KEY`, `KIS_LIVE_ORDER_APP_SECRET`, `KIS_LIVE_ORDER_ACCOUNT_NO`를 `lookup`으로 읽는다. `lookup`은 기본값이 없다. 이 모듈이 키를 스스로 찾지 않게 하려는 것이다. 계좌 번호의 모양과 오류는 모의와 같다.
- 계좌 번호, 키, 토큰은 글, 로그, 예외, `repr`에 나오지 않는다. `repr`은 `KisLiveBroker(mode=LIVE)`다.

#### 5.6.2 조회와 주문의 표

| 일 | API | TR_ID | 방법 | 경로 |
| --- | --- | --- | --- | --- |
| 현금·보유 | 주식잔고조회 | `TTTC8434R` | GET | `/uapi/domestic-stock/v1/trading/inquire-balance` |
| 주문 가능 금액 | 매수가능조회 | `TTTC8908R` | GET | `/uapi/domestic-stock/v1/trading/inquire-psbl-order` |
| 미체결, 하루 체결, 하루의 주문 | 주식일별주문체결조회(3개월 이내) | `TTTC0081R` | GET | `/uapi/domestic-stock/v1/trading/inquire-daily-ccld` |
| 매도·매수 | 주식주문(현금) | `TTTC0011U`(매도), `TTTC0012U`(매수) | POST | `/uapi/domestic-stock/v1/trading/order-cash` |
| 취소 | 주식주문(정정취소) | `TTTC0013U` | POST | `/uapi/domestic-stock/v1/trading/order-rvsecncl` |

- 주문 코드 셋은 `reference/api/kis/`의 공식 전체 문서(2026-12-16에 받음)에 적힌 "실전 TR_ID"다. 예전 번호(`TTTC0801U`, `TTTC0802U`, `TTTC0803U`)는 알림 없이 막힐 수 있다고 적혀 있어 쓰지 않는다.
- `GET` 세 줄이 조회의 표 [LIVE_ACCOUNT_QUERIES](../../../src/roboframework/broker/kis_live.py#LIVE_ACCOUNT_QUERIES), `POST` 세 줄이 주문의 표 [LIVE_ORDER_CALLS](../../../src/roboframework/broker/kis_live.py#LIVE_ORDER_CALLS)다. 주문의 표는 조회의 표에 섞지 않고, 상수가 풀렸을 때만 본다([5.6.6](#566-주문의-자물쇠)). 두 표에 없는 코드, 경로, 방법과 모의 코드는 보내지 않는다. 실전 계좌의 거래 코드는 이 모듈에만 있다. 이 모듈의 연결은 시세를 보내지 못하고, 시세의 연결은 이 표를 보내지 못한다([6.1.2](#612-http와-호출-간격)).
- `allow_live`가 거짓이면 공개 메서드뿐 아니라 요청을 보내는 자리에서도 한 번 더 `LiveTradingDisabledError`로 막는다. 토큰도 받지 않는다.
- 미체결은 모의와 달리 [하루의 주문](#5510-하루의-주문을-모두-읽기)에서 고른다. 증권사 앱에서 정정한 주문은 새 번호의 줄(`orgn_odno`가 있음)에 살아 있는데, 모의의 방식은 그 줄을 세지 않기 때문이다.

#### 5.6.3 토큰

- 토큰은 `token_path`의 파일에 둔다(권한 `0600`, [6.1.3](#613-접근-토큰)). 명령이 짧은 사이에 여러 번 돌 때 발급 한도에 걸리지 않게 하려는 것이다. 시세, 모의와 다른 파일을 준다.
- 파일의 표시(`fingerprint`)를 시세와 다르게 만들어, 앱키가 같아도 섞이지 않는다. 파일에 다른 연결의 토큰이 있으면 쓰지도 덮지도 않고 HTTP를 부르기 전에 `STORAGE`로 끝난다. 실전 계좌의 앱키를 바꾼 뒤에도 같으므로, 그때는 사람이 그 파일을 지운다.
- 실전의 파일에는 `"owner": "live-account"`도 적는다. 실전 연결은 주인과 표시가 모두 자기 것인 파일만 쓰고 덮고 지운다. 읽지 못하는 파일도 남의 것으로 본다. 시세와 모의의 연결은 주인이 적힌 파일을 쓰지도 덮지도 지우지도 않고 `STORAGE`로 끝난다. 주인이 없는 파일은 앞과 같이 다룬다([6.1.3](#613-접근-토큰)).
- 이 검사는 읽기, 덮기, 지우기 앞마다 한다. 그래서 도는 사이에 파일이 바뀐 뒤 서버가 토큰을 거부해도(`EGW00123` 등) 남의 파일을 지우지 않고, 새 토큰을 받기 전에 끝난다.

#### 5.6.4 진짜 서버를 부르지 않는 시험

모든 시험은 [tests/conftest.py](../../../tests/conftest.py)로 [막기](../../../tests/unit/roboframework/broker/kis_guard.py) 안에서 돈다. `koreainvestment.com`과 그 아래 이름을 찾거나 그곳으로 HTTP 연결이나 소켓 연결을 맺으려 하면(HTTP는 프록시를 거쳐도) 그 자리에서 실패하고, 코드가 예외를 삼켜도 시험의 끝에서 다시 실패한다.

막지 못하는 길:

- 다른 프로세스로 띄운 자식. 자식을 띄우는 시험 가운데 하나는 가짜 키를 준다. 진짜 키는 어느 시험에도 주지 않는다.
- 이름이 아니라 IP 주소로 바로 맺는 연결.
- 막기를 걸기 전에 `from socket import getaddrinfo`처럼 함수를 따로 잡아 둔 코드, 파이썬의 `socket`을 거치지 않는 C 확장(`_socket`을 바로 쓰는 것 포함).
- 시험 밖에서 도는 코드(모듈을 가져올 때, 이 막기보다 먼저 걸리는 session 범위의 fixture).

같은 `tests/conftest.py`가 키 저장 파일의 두 경로를 없는 자리로 돌려, 경로를 정하지 않은 시험이 이 컴퓨터의 진짜 키를 읽지 못하게 한다. 시험 밖에서 코드를 돌려 견줄 때는 막아 주지 않으므로 `HOME`과 두 경로를 지어낸 자리로 정하고 돌린다.

#### 5.6.5 실전의 주문과 취소

본문, 주문 전의 검사, 주문 기록은 모의와 같은 코드다([5.5.4](#554-주문과-취소), [5.5.11](#5511-모의와-실전이-함께-쓰는-주문)). 다른 점은 아래다.

- 취소할 주문은 [하루의 주문](#5510-하루의-주문을-모두-읽기)에서 찾는다. 목록이 "모름"이면 취소도 보내지 않는다.
- 우리는 KRX로만 낸다. 우리 주문 기록에 없고 거래소가 `KRX`라고 오지도 않은 주문의 취소는 [UnsupportedOrderError](../../../src/roboframework/broker/kis_account.py#UnsupportedOrderError)다. 앱에서 대체거래소로 낸 주문을 KRX의 것으로 취소하지 않으려는 것이다.
- **답이 없거나 알아볼 수 없으면 모름이고 저절로 다시 보내지 않는다**(모의와 같음). 시간 초과와 연결 끊김은 `TRANSIENT`, 3xx는 `UNKNOWN`, HTTP 상태가 200이 아닌 성공의 답과 주문 번호가 없는 답은 `MALFORMED`다. 이때 주문 기록에 남지 않으므로 같은 `client_order_id`로 다시 부르면 또 나간다. 부르는 쪽이 하루의 주문으로 맞춰 본 뒤에만 다시 낸다.

#### 5.6.6 주문의 자물쇠

주문과 취소는 아래가 모두 맞을 때만 나간다. 하나라도 아니면 그 주문은 나가지 않는다. 예외는 [LiveOrderRefusedError](../../../src/roboframework/broker/kis_live.py#LiveOrderRefusedError)(`UnsupportedOrderError`의 하위 예외)이고, 따로 적은 것만 다르다.

| 자물쇠 | 맞는 것 | 거절 |
| --- | --- | --- |
| 코드 안의 상수 `roboframework.trading.live_release.LIVE_ORDERS_RELEASED` | 정확히 `True` | 거짓, `1`이나 `"True"` 같은 다른 타입, 모듈이나 상수를 불러오지 못함 |
| 허가(`order_permit()`의 답) | `"ask"`와 `"run"`은 모두, `"sell"`은 매도와 취소만 | 함수를 주지 않음, `None`, `"read"`, 그 밖의 값, 예외, `"sell"`인데 매수 |
| 주문 기록의 자리 | `order_journal_path`를 주었음 | 주지 않음 |
| [allow_live](#53-실전-계좌-보호) | 참 | `LiveTradingDisabledError` |

- **지금 상수는 거짓이고, 푸는 것은 사용자의 결정이다.** 환경 변수, 인자, 설정으로 푸는 길은 없다. 상수가 거짓이면 주문과 취소를 불러도 토큰 발급과 조회를 하지 않으므로 나가는 요청이 0건이다.
- **두 번 본다.** 요청을 만들기 앞에 한 번, 호출 간격을 다 기다린 뒤 HTTP로 보내기 바로 앞에 또 한 번이다. 한도 초과나 토큰 거부로 다시 보낼 때도 그때마다 본다. 볼 때마다 상수와 허가를 새로 읽고 앞의 답을 기억하지 않는다. 두 번째 검사는 연결(`KisSession`의 하위 클래스)에 있어, 공개 메서드를 거치지 않고 연결을 바로 불러도 걸린다. 여기서 연결의 표에 먼저 걸리면 `KisBrokerError`(`code`는 `not_allowed`)다.
- **서버의 주소도 본다.** 실전 계좌의 연결은 보내기 바로 앞에, 주소가 정해진 실전 서버의 주소(방식, 서버, 포트)에 표의 경로를 이은 글자와 똑같은지 본다. 조회는 뒤에 `?`로 붙는 인자만 더 있을 수 있고, 주문과 취소와 토큰 발급은 아무것도 붙을 수 없다. 대소문자, 포트, `@`, `..`처럼 꾸민 주소는 같은 서버로 가는 것이어도 거절한다. 상수와 허가가 맞아도 같고, 키와 토큰이 다른 서버로 가지 않게 조회(`GET`)와 토큰 발급도 본다.
- 허가의 기간과 계좌의 짝은 `order_permit`을 주는 쪽이 본다. 오늘 쓸 수 있는 허가가 아니면 `None`을 주거나 예외를 낸다. `PermitLevel`(글자 열거형)을 그대로 주어도 된다. 예외의 글은 옮기지 않고 종류만 적는다.
- 긴급 정지, 승인, 시간대, 금액의 한도는 여기서 보지 않는다. 회차가 본다. 취소는 긴급 정지로 막지 않는다.
- 시세와 모의의 연결은 상수와 상관없이 실전 주문을 보내지 못한다([6.1.2](#612-http와-호출-간격)).
- 막지 못하는 것:
  - 연결의 공개 속성 `KisSession.http`(HTTP를 보내는 함수)를 꺼내 `session.http(...)`로 바로 부르는 것. 이 함수는 표도 자물쇠도 거치지 않는다. 지금 쓰는 곳은 키를 쓰지 않는 마스터 파일 받기 하나이고, 쓰는 자리의 수를 시험이 지킨다. HTTP 함수를 스스로 만들어 부르는 것도 같다.
  - 같은 프로세스에서 도는 파이썬 코드가 상수나 연결의 안쪽을 일부러 바꾸는 것. `src`에 상수를 바꾸는 코드가 없음은 시험이 지킨다.

#### 5.6.7 확인하지 못한 것

실전 키로 불러 본 것은 없다. 모두 공식 문서의 표와 예에서 온 **추정**이다. 처음 실제로 볼 때 아래를 확인한다. 어긋나면 틀린 값을 내지 않고 `MALFORMED`(모름)로 실패하는 쪽이다.

- 0건인 날의 `output1`이 빈 목록인지(칸이 없거나 빈 글이면 늘 "모름"이 된다).
- 응답 헤더 `tr_cont`의 실제 값, 특히 마지막 쪽이 `D`나 `E`인지 빈 값인지. 한 번에 오는 줄 수가 50과 100인지.
- `EXCG_ID_DVSN_CD=ALL`이 KRX, 대체거래소(NXT), SOR의 주문을 모두 주는지. SOR로 나뉜 주문이 같은 `odno`의 두 줄로 오는지(오면 지금은 "모름").
- 증권사 앱에서 낸 주문이 모두 오는지. 소수점 주문처럼 다른 통로의 주문이 오는지, 오면 수량이 정수인지.
- 원주문이 없는 줄의 `orgn_odno`가 빈칸인지(`0000000000`처럼 오면 "모름"이 된다).
- 취소된 원주문, 취소 요청, 정정된 원주문, 정정 요청, 장이 끝나 사라진 주문의 `ord_qty`, `rmn_qty`, `cncl_yn`, `cncl_cfrm_qty`. 취소 요청의 `ord_qty`가 0으로 오면 "모름"이 된다.
- 거부된 주문의 `rjct_qty`가 주문 수량과 같은지.
- `rmn_qty`, `rjct_qty`, `cncl_cfrm_qty`가 빈칸이 아니라 `0`으로 오는지.
- `prvs_rcdl_excc_amt`와 `nrcvb_buy_amt`가 증권사 앱의 D+2 예수금과 미수 없는 주문 가능 금액과 같은지. 신용, 외화가 있으면 어떻게 다른지.
- `output2.tot_ord_qty`가 모든 쪽을 합친 총주문수량인지 그 쪽만의 값인지, 정정·취소 요청과 거부된 주문의 수량을 넣는지. 쪽만의 값이면 여러 쪽일 때 빠진 줄을 이 검사로 찾지 못한다. 요청의 일부만(정정은 넣고 취소는 뺌) 넣으면 "모름"이 된다. 0건인 날에도 `0`이 오는지(없으면 "모름").
  - **먼저 볼 값이다.** 공식 문서의 예는 줄 둘의 합이 20인데 `tot_ord_qty`가 281이라 지금의 규칙으로는 "모름"이 된다. 실제 값이 줄의 합과 다른 뜻이면 주문이 있는 날마다 "모름"이 된다.
  - 총수량이 요청이나 거부를 빼고 센 값이면, 거부의 수량 이하로 빠진 주문이나 요청의 수량과 꼭 같은 수로 빠진 주문이 가려진다. 이어보기의 표시와 줄 수의 검사도 함께 지나야 생기는 일이다.
- 마지막 쪽에서 `tr_cont`가 비고 `ctx_area_nk100`이 남아 있는지(그러면 늘 "모름"이 된다).
- 취소된 주문의 `cncl_cfrm_qty`가 취소된 수량과 같은지, 0인지.
- 증권사 앱의 그날 주문 수와 `get_day_orders`의 줄 수가 같은지.

실전의 주문과 취소는 불러 본 적이 없다. 답은 모의와 같다고 **추정**한다. 아래는 확인하지 못했다.

- **해시키**(`hashkey` 헤더): 가진 전체 문서의 두 주문 API의 헤더 목록에는 없다. 그래서 모의처럼 보내지 않는다. 실전이 요구하는지는 모른다.
- 실전에서 한도 초과(`EGW00201`)와 토큰 거부의 답이 오면 그 주문이 접수되지 않은 것이 맞는지. 모의와 같이 맞다고 보고 다시 보낸다([5.5.2](#552-모의만-부르기)).
- 계좌의 증거금 설정. 공식 문서는 매수 코드로 **미수 매수**가 된다고 적었다(증거금 40% 계좌일 때). 이 구현은 막지 못한다. 계좌를 증거금 100%로 두면 증권사가 막을 것으로 본다.
- 시장가는 상한가로 금액을 잡고 체결 뒤 정산한다고 적혀 있다. 그래서 돈이 있어도 거부될 수 있다.
- 주문 응답의 `ODNO`와 주문체결조회의 `odno`가 앞의 0까지 같은 글자인지. 다르면 우리 주문을 남의 것으로 본다.
- 주문체결조회의 거래소 칸이 `KRX`로 오는지. 문서에 `excg_id_dvsn_Cd`로 적혀 있어 대소문자를 가리지 않고 읽는다.
- 일부 체결된 주문의 취소 수량이 잔여 수량이 맞는지.

### 5.7 연습용 가짜 증권사와 가짜 텔레그램

실전의 연습(M7-T4 11단계)에서 진짜 증권사와 텔레그램 대신 답하는 서버 둘이다. [tests/rehearsal/](../../../tests/rehearsal/fake_kis.py)에 있고 이미지에는 들지 않는다. 우리 실전 연결([5.6](#56-한국투자증권-실전-계좌))과 텔레그램 봇([8](#8-텔레그램-봇))의 코드를 고치지 않고, 이름(`openapi.koreainvestment.com`의 9443 문, `api.telegram.org`의 443 문)이 이 서버를 가리키게 하고 연습용 인증서만 믿게 해서 붙인다. **연습을 지났다는 것은 진짜 응답을 읽을 수 있다는 뜻이 아니다.** 답은 공식 문서의 예로 만든 고정 응답과 칸이 같을 뿐이다.

| 파일 | 하는 일 |
| --- | --- |
| [practice_http.py](../../../tests/rehearsal/practice_http.py) | 두 서버가 함께 쓰는 HTTPS 서버([PracticeServer](../../../tests/rehearsal/practice_http.py#PracticeServer)), 장부([Ledger](../../../tests/rehearsal/practice_http.py#Ledger)), 고장의 차례([Schedule](../../../tests/rehearsal/practice_http.py#Schedule)) |
| [fake_kis.py](../../../tests/rehearsal/fake_kis.py) | 가짜 증권사([FakeKis](../../../tests/rehearsal/fake_kis.py#FakeKis)). 계좌 하나의 현금, 보유, 주문, 체결을 스스로 센다 |
| [fake_telegram.py](../../../tests/rehearsal/fake_telegram.py) | 가짜 텔레그램([FakeTelegram](../../../tests/rehearsal/fake_telegram.py#FakeTelegram)). 봇이 보낸 글을 적고, 정한 때에 사용자처럼 글과 버튼을 보낸다 |
| [practice_setup.py](../../../tests/rehearsal/practice_setup.py) | 시작하는 쪽이 쓰는 준비: 인증서([make_certificates](../../../tests/rehearsal/practice_setup.py#make_certificates))와 주문의 거래 코드([order_codes](../../../tests/rehearsal/practice_setup.py#order_codes)) |
| [drive_engine.py](../../../tests/rehearsal/drive_engine.py) | 시험이 우리 연결을 두 서버에 붙여 보는 프로세스 |

앞의 셋은 표준 라이브러리만 쓰고 밖으로 연결하는 코드가 없다. 그래서 이 폴더만 붙인 컨테이너에서 돈다. `practice_setup.py`는 `cryptography`와 우리 코드를 쓰므로 시작하는 쪽에서 돌린다.

```text
python fake_kis.py --config <설정> --folder <기록 폴더> --certificate <인증서> --key <개인 키> --host 0.0.0.0 --port 9443
python fake_telegram.py (같은 인자) --port 443
```

- 받을 준비가 되면 `{"ready": true, "port": <문>}` 한 줄을 찍는다. `--host`의 기본은 `127.0.0.1`이고 `--port 0`이면 빈 문을 고른다. SIGTERM이면 0으로 끝난다. 설정이 틀리면 2, 모르는 요청이 와서 멈추면 3, 서버 안의 오류면 4다.
- **모르는 요청이 오면 멈춘다.** 표에 없는 길·거래 코드·방법, 칸이 우리 연결과 다른 요청, 서버의 이름이 다른 요청이면 장부에 적고 404를 답한 뒤 끝난다. 같은 폴더로는 다시 시작하지 못한다. 잘못된 키, 토큰, 계좌번호는 모르는 요청이 아니라 거절이다.
- 받는 것: 증권사는 토큰, 조회 셋, 주문 셋([5.6.2](#562-조회와-주문의-표)), 휴장일조회(`CTCA0903R`). 텔레그램은 우리가 쓰는 메서드 넷([8](#8-텔레그램-봇)). 휴장일조회는 우리 코드가 아직 부르지 않는다. 그래서 장부에 `holiday`가 있으면 코드가 바뀐 것이다.
- **인증서**는 시작할 때마다 새로 만든다. 발급 기관의 개인 키는 파일로 남기지 않고, 서버의 개인 키는 `0600`이다. 지금(또는 `around`)의 앞뒤 한 해 동안 맞아 시계를 옮겨도 쓸 수 있다. 엔진 쪽은 `SSL_CERT_FILE`에 `authority`, `SSL_CERT_DIR`에 `empty`를 준다.
- **진짜 것으로는 시작하지 않는다.** 앱키, 시크릿, 봇 토큰에 `PRACTICE`가 들어 있고 계좌번호가 `0000`으로 시작해야 한다.
- 실전 주문의 거래 코드는 저장소에서 `broker/kis_live.py`에만 적으므로([5.6.2](#562-조회와-주문의-표)), 서버의 소스에 적지 않고 설정의 `order_codes`로 받는다. 그래서 **코드의 값이 틀렸는지는 이 서버로 찾지 못한다.**

**설정**(JSON). 모르는 칸이나 틀린 값이 있으면 시작하지 않는다.

- 증권사: `app_key`, `app_secret`, `account_number`(8자리), `order_codes`, `cash`(원), `prices`(종목마다 가격, 또는 날짜마다의 가격. 오늘까지의 가장 새것을 쓴다)는 꼭 있어야 한다. `product_code`, `holdings`(`{"005930": {"quantity": 10, "average_price": 70000}}`), `names`, `page_rows`(`balance` 50, `orders` 100), `holidays`, `fee_rate`와 `sell_tax_rate`(숫자의 글, 기본 0), `other_account`는 없어도 된다.
- 텔레그램: `bot_token`, `chat_id`.
- 둘 다 `faults`(고장의 차례).

**계좌의 셈.** 시장가와, 가격이 맞는 지정가는 바로 모두 체결된다. 맞지 않는 지정가는 열린 채 남는다. 지정가 주문은 고장으로 체결시켜도 지정가보다 나쁜 값에 체결되지 않는다. 산 돈과 수수료는 곧바로 D+2 예수금(`prvs_rcdl_excc_amt`)에서 빠지고, 열린 매수는 그 돈과 수수료만큼 주문 가능 금액(`nrcvb_buy_amt`)만 줄인다. 돈이나 주식이 모자라면 거절하므로 받아들인 주문이 체결돼 현금이 음수가 되지는 않는다. 고장으로 넣은 것(`overfilled`, `app_order`, 줄이는 `cash`)은 음수를 만들 수 있다. 주문 시각과 휴장일은 보지 않는다(장부로 판정한다). 설정, 시각, 요청의 차례가 같으면 답이 바이트까지 같다. 같은 **주문**을 두 번 보내면 진짜처럼 주문이 둘이다.

**장부**(`<기록 폴더>/kis-ledger.jsonl`, `telegram-ledger.jsonl`)는 답하기 **앞에** 디스크에 쓴다. 쓰지 못하면 답하지 않고 멈춘다(종료 코드 4). 줄마다 `at`(서버의 시계, 한국 시각)과 `event`가 있다.

| `event` | 다른 칸 |
| --- | --- |
| `request` | `seq`, `method`, `path`, `tr_id`, `call`(아래의 이름), `key`·`token`·`account`(`match`, `other`, `absent` 등 같은지만), `page`, `order`(종목, 매수·매도, 시장가·지정가, 수량, 가격, 받았으면 `order_id`와 `result`), 텔레그램은 `message`(글, 버튼, 번호), `updates`, `presses`, `answer`(`kind`, `status`, `code`, `applied`), `faults`(이번에 낸 고장의 이름), 모르는 요청이면 `unexpected` |
| `change` | 시작할 때 넣은 고장의 이름 |
| `incomplete` | 보내다 끊긴 요청. 셈하지 않는다 |
| `start`, `stop` | 이어서 시작했는지, 종료 코드와 **한 번도 내지 않은 고장**(`unused_faults`) |

- 주문이 나갔는지는 `call`이 `buy`, `sell`, `cancel`인 줄로 본다. `answer.applied`는 그 요청이 계좌에 들어갔는지다. 답이 끊겨도 바르게 적힌다.
- 가짜 버튼의 `presses` 증거는 콜백을 온전한 `getUpdates` 답에 담을 때 같은 줄에 적는다. 각 항목의 `fault`는 예약한 이름, `at`은 실제로 누름을 적용한 시뮬레이션 한국 시각, `request_id`는 누른 버튼 값에서 읽은 전체 요청 번호, `choice`는 누른 선택, `update_id`는 답의 `updates`에도 있는 번호, `chat`은 정한 대화와 일치하는지(`match`, `other`)다.
- 키, 토큰, 계좌번호의 값은 적지 않는다. 모르는 경로는 긴 숫자와 긴 글자를 가리고, 정한 꼴이 아닌 칸은 `(이상함)`이다. 텔레그램에 보낸 글은 그대로 적으므로, 하이픈이 있는 계좌번호(`12345678-01`)와 봇의 토큰만 가린다.
- 가짜 증권사는 **판정이 읽는 장부** `requests.jsonl`도 같은 때에 적는다([FakeKis.judged](../../../tests/rehearsal/fake_kis.py#FakeKis.judged)). 칸과 갈래의 이름은 [연습의 판정](../../../src/roboframework/trading/rehearsal.py#ANSWERS)이 정한 것이고, 요청의 줄만 있다. 옮기는 규칙: 받아들이고 답을 끊은 주문은 `order_cut`, 둘째 쪽부터 끊긴 조회는 `page_cut`, 거절한 주문과 취소는 `order_rejected`, 키나 토큰의 거절은 `token_refused`, `outcome`의 `rejected`는 `order_dead`, `overfilled`는 그 주문의 줄에 `fills_over`, 그 밖의 조회 거절은 `server_error`다. 주문의 길에 알아볼 수 없는 본문이 오면 `order`가 비어 판정이 장부를 깨진 것으로 본다(지나지 못한다).
- **바퀴마다 엔진 쪽에 앞 바퀴의 토큰 파일이 없어야 한다.** 새 기록 폴더로 시작하는 바퀴면 엔진의 토큰 파일(`token_path`)을 먼저 지운다. 새 서버는 그 토큰을 준 적이 없어 거절하고, 장부에 `same_key`가 거짓으로 남아 그 줄이 지나지 못한다. 텔레그램 봇의 상태 파일도 같이 지운다. 남기면 앞 바퀴의 위치부터 물어 새 서버의 단추와 글을 받지 못한다. 같은 폴더로 이어서 시작할 때는 둘 다 지우지 않는다.
- 계좌와 고장의 차례는 `<이름>-state.json`에 남아, 같은 설정과 폴더로 다시 띄우면 이어진다. 설정이 바뀌었거나 상태 파일이 서버의 다른 판이 만든 것(칸이 다름)이면 새 폴더를 쓰라고 말하고 시작하지 않는다.

**고장의 차례.** 하나는 `{"name": <이름>, "when": <언제>, "do": <무엇>, …}`이다.

- `when.call`(꼭): 증권사는 `any`, `token`, `query`, `balance`, `buyable`, `orders`, `holiday`, `order`(매수와 매도), `buy`, `sell`, `cancel`. 텔레그램은 `any`와 메서드의 이름. 요청 없이 처음에 넣을 것은 `start`다.
- 더 좁히기: `page`(몇째 쪽), `date`(`YYYY-MM-DD`)와 `not_before`(`HH:MM`, 한국 시각), `after`(`{"call": "order", "count": 2}`: 그런 요청이 둘 지나간 뒤), `prefix`(텔레그램의 요청 번호의 앞). **조건이 모두 맞은 요청만 세어** `nth`째(기본 1)부터 `times`번(기본 1, `"always"`면 늘) 낸다.
- 답을 바꾸는 고장은 요청 하나에 하나만 난다. 몇째인지는 고장마다 따로 세므로 서로 영향을 주지 않는다. 같은 요청에 둘이 겹치면 앞에 적은 것만 나고, 끝내 나지 못한 것은 `unused_faults`에 남는다.
- [PracticeServer.exchange](../../../tests/rehearsal/practice_http.py#PracticeServer.exchange)는 텔레그램의 `getUpdates`가 긴 폴링으로 기다리는 동안과 최종 응답을 만들기 직전에 사용자의 `say`, `press` 조건을 다시 확인한다. 시각과 버튼 등 조건이 모두 맞으면 [Schedule.pick](../../../tests/rehearsal/practice_http.py#Schedule.pick)이 그 요청을 고장마다 한 번만 센다. `after_seconds`가 있으면 적용 시각에서 그만큼 지난 뒤 [FakeTelegram.answer](../../../tests/rehearsal/fake_telegram.py#FakeTelegram.answer)가 업데이트를 답에 담는다.

| `do` | 하는 일 | 인자 |
| --- | --- | --- |
| `no_answer` | 답 없이 기다리다 끊음 | `seconds`(기본 90), `apply` |
| `late` | 바른 답을 늦게 보냄 | `seconds`(기본 2) |
| `cut` | 답의 본문을 절반만 보내고 끊음 | `apply` |
| `accepted_then_cut` | 요청을 받아들이고 한 바이트도 답하지 않고 끊음 | |
| `http_error` | 빈 5xx | `status`(기본 500), `apply` |
| `broken_json` | 반쪽짜리 JSON | `apply` |
| `rate_limit` | 한도 초과(`EGW00201`, 텔레그램은 429) | |
| `token_rejected` | 그때까지 준 토큰을 모두 버림. 다시 물으면 6시간 안이어도 새 토큰을 준다(`EGW00123`, 텔레그램은 401) | |
| `token_stuck`(증권사) | 그때까지 준 토큰을 거절하고, 발급한 지 6시간 안에 다시 물으면 **거절된 그 토큰을 또 준다**. 6시간이 지나면 새 토큰이다. 우리 연결은 `AUTH`로 끝나고 조회 한 번에 발급을 한 번만 묻는다 | |
| `refuse` | 정한 코드로 거절 | `code`, `message`, `status`(기본 200) |
| `outcome`(증권사) | 받은 주문의 끝 | `result`: `filled`, `partial`, `open`, `rejected`(번호를 받고 거부된 상태), `overfilled`(주문보다 많이 체결). `quantity`: 일부 체결의 수, 넘친 수 |
| `account_change`(증권사) | 답하기 앞에 계좌를 바꿈. 하나만 | `app_order`(앱에서 낸 주문. `result`는 `filled`, `open`, `cancelled`, `modified`), `holding`(`symbol`, `delta`), `cash`, `fill_open`(열린 주문을 모두 체결), `revoke_key`(앱키를 없앰) |
| `drop_field`(증권사) | 답에서 칸 하나를 뺌 | `field` |
| `other_account`(증권사) | 설정의 `other_account`의 잔고로 답함 | |
| `say`(텔레그램) | 사용자가 글을 씀. `getUpdates` 때 | `text`, `after_seconds`, `other_chat` |
| `press`(텔레그램) | 사용자가 버튼을 누름. 그런 버튼이 올 때까지 기다림 | `choice`(`approve`, `reject`), `request`(요청 번호의 앞. `live-`, `trade-`), `after_seconds` |

`apply`(기본 거짓)가 참이면 주문이나 보내기를 받아들인 뒤에 그 고장을 낸다. 계좌를 바꾸는 고장도 맞는 요청이 와야 들어간다. 시각만 되었다고 저절로 들어가지 않는다.

**연습의 고장과 짝.** 서버가 내는 것만 적는다. 계좌 폴더, 정지 파일, 엔진의 주문 기록, 엔진에 줄 키는 연습을 돌리는 쪽이 바꾼다.

| 연습의 고장 | 적는 법 |
| --- | --- |
| 주문을 증권사가 거절 | `order`에 `refuse` |
| 주문을 받고 답 없이 끊음 | `order`에 `accepted_then_cut` |
| 받자마자 거부 상태 | `order`에 `outcome`의 `rejected` |
| 첫 조회 뒤, 둘째 주문 앞에서 컨테이너를 죽임 | `query`나 첫 `order`에 `late`(넉넉한 `seconds`). 장부에 그 줄이 생기면 밖에서 죽인다 |
| 보유가 하나 많음, 적음 | `account_change`의 `holding` |
| 기록에 없는 오늘 주문(체결, 취소, 정정) | `account_change`의 `app_order` |
| 회차 뒤의 조회가 실패, 그 뒤에 모르는 주문 | `orders`에 `after`를 붙인 `http_error`, 이어서 `app_order` |
| 장 마감 앞에 앱에서 낸 주문 | `not_before`를 붙인 `app_order` |
| 저녁의 체결 조회가 실패 뒤 됨 | `orders`에 `not_before`를 붙인 `http_error`와 `times` |
| 체결 수량이 주문보다 많음 | `outcome`의 `overfilled` |
| 둘째 쪽이 끊김, 칸이 빠짐 | `page_rows`를 작게 하고 `page` 2에 `cut`, 또는 `drop_field` |
| 앱키를 없앤 뒤 모든 요청이 거절 | `account_change`의 `revoke_key` |
| 승인, 거절, 늦은 답, 모의의 단추, `/halt` | `press`(`after_seconds`나 `not_before`), `say` |

**흉내이고 확인하지 못한 것.** [5.6.7](#567-확인하지-못한-것)에 적은 것은 모두 여기서도 추정이다. 더해서 아래도 추정이거나 지어낸 것이다.

- **토큰**: 거절하는 까닭이 무엇이든(만료, 버림, 발급한 적 없음, 헤더 없음) `EGW00123`과 HTTP 500으로 답한다. 진짜는 `EGW00121`, `EGW00122`로 나눌 수 있다. 앱키가 없으면 `EGW00102`, 다르거나 없앤 것이면 `EGW00103`, 시크릿이 다르면 `EGW00105`이고 HTTP는 403, 글은 모두 같다. 없앤 앱키의 진짜 코드는 모른다. 토큰은 진짜처럼([6.1.3](#613-접근-토큰)) 24시간 유효하고, 발급한 지 6시간이 되기 앞에 다시 물으면 같은 토큰과 같은 만료 시각을, 그 뒤에는 새 토큰을 준다. **새 토큰을 준 뒤에도 옛 토큰이 되는지는 모른다**(잰 것도 공식 문서의 글도 없다). 여기서는 제 만료 때까지 되게 두었다. 서버가 토큰을 거절한 뒤 6시간 안에 다시 물으면 새 토큰이 오는지(`token_rejected`) 거절된 토큰이 또 오는지(`token_stuck`)도 모르므로 둘 다 연습한다. 꼭 6시간인 때와, 다시 준 답의 `expires_in`(남은 초로 두었다)도 모른다. 엔진은 코드의 갈래([코드표](#한국투자증권-코드표))로 움직이므로, 그 갈래가 진짜와 다르면 연습과 다르게 움직인다.
- **그 밖의 거절**: `PRACTICE1`~`PRACTICE4`는 지어낸 것이고 진짜의 코드를 모른다. 계좌번호가 틀릴 때의 `OPSQ2000`, 조회의 `msg_cd`와 `msg1`, 코드마다의 HTTP 상태도 추정이다. 거절한 주문은 주문 목록에 줄이 없다고 두었다.
- **휴장일조회**: 고정 응답이 없어 공식 문서의 예만 보고 만들었다. 한 번에 24일, `ctx_area_nk`는 다음 날짜, `ctx_area_fk`는 물은 날짜(둘 다 20자로 채움), `msg_cd`는 `KIOK0500`, `tr_cont` 헤더는 없음, `tr_day_yn`은 늘 `Y`, `bzdy_yn`·`opnd_yn`·`sttl_day_yn`은 늘 서로 같음으로 두었다. 진짜는 셋이 다른 날이 있을 수 있다.
- **이어보기**: 앞쪽의 `tr_cont`는 늘 `M`(진짜는 `F`일 수 있다), 마지막 쪽은 늘 `D`, `ctx_area_nk100`은 다음 줄의 번호로 두었다. 둘째 쪽과 견준 `balance_page2.json`은 우리가 첫 쪽을 고쳐 만든 것이지 공식 문서의 예가 아니다. 잔고의 둘째 쪽에도 `output2`가 오고 그 값이 첫 쪽과 같다는 것은 추정이다. 주문의 둘째 쪽은 고정 응답도 없다.
- **주문의 줄**: 주문 번호는 `0005000001`부터 하나씩 커진다(가린 계좌번호와 겹치지 않게 고른 값이다). `tot_ord_qty`는 취소와 정정의 요청을 뺀 모든 쪽의 합, 취소 요청의 줄은 원주문의 번호와 취소한 수량을 가지고, 정정된 원주문은 잔여가 0이 되고 새 번호의 줄이 남은 수량을 갖는다고 두었다. 조직 번호는 늘 `06010`이다.
- **잔고**: 체결이 보유에 바로 보이고, 모두 판 종목의 줄은 바로 사라진다고 두었다. 진짜는 수량 0인 줄이 그날 남을 수 있다. 평가액, 전일·금일 금액, 결제일에 따른 예수금의 나뉨처럼 우리 코드가 읽지 않는 칸은 채워만 둔다. 매매의 결제(D+2)를 흉내 내지 않는다.
- **돈**: 주문 가능 금액에서 열린 매수의 수수료까지 빼는지는 모른다. 수수료와 세금은 주문마다 모아 원 단위로 반올림한다.
- **체결**: 지정가가 시세보다 좋으면 시세에, 아니면 지정가에 체결된다. 호가의 단위와 상·하한가는 보지 않는다.
- 토큰을 1분에 한 번만 주는 제한, 초당 거래건수, 장이 끝난 뒤의 미체결 주문, 상한가로 잡는 시장가의 증거금은 흉내 내지 않는다. 앞의 둘은 `refuse`와 `rate_limit`으로 낸다.
- 텔레그램은 두 곳에서 함께 받을 때의 409, MarkdownV2의 문법 오류를 흉내 내지 않는다. 실패의 글(`description`)도 추정이다.

### 5.8 한국투자증권 미국 모의 보유 조회

미국 주식의 매매 창구는 한국투자증권으로 한다(S87). 이 절은 미국 보유 화면과 해외 매매를 위한 첫 계좌 조회다(M7-T1). 일봉 연구 자료는 [FMP](#69-fmp-미국-일봉)를 쓴다. 근거는 [KIS 해외주식 잔고 예제](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/overseas_stock/inquire_balance/inquire_balance.py)와 [로컬 공식 명세](../../../reference/api/kis/한국투자증권_오픈API_전체문서_20261216.xlsx)의 해외주식 잔고 시트다.

- [KisUsPaperHoldings](../../../src/roboframework/broker/kis_us.py#KisUsPaperHoldings)는 지정한 모의 계좌와 토큰 경로를 쓰는 읽기 전용 연결이다. `from_env(token_path=..., lookup=None)`에서 기존 `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET`, `KIS_PAPER_ACCOUNT_NO`를 읽는다. 생성자에서는 `app_key`, `app_secret`, 8자리 `account_number`, 두 자리 `product_code`(기본 `01`), `token_path`를 받는다. 전송·시계·호출 간격과 대기는 가짜로 바꿀 수 있다. 사용할 때에는 조회용 토큰 파일의 자리를 별도로 지정한다.
- 모의 도메인에서 접근 토큰 발급과 `GET VTTS3012R /uapi/overseas-stock/v1/trading/inquire-balance`만 허용한다. [US_PAPER_QUERIES](../../../src/roboframework/broker/kis_us.py#US_PAPER_QUERIES)에 해외 조회 한 줄을 둔다. 거래소 `NASD`, `NYSE`, `AMEX` 각각에 `TR_CRCY_CD=USD`로 조회한다. 첫 요청의 `CTX_AREA_FK200`·`CTX_AREA_NK200`은 공란이다. 응답 `F`·`M`이면 반환한 두 키와 `tr_cont=N`으로 이어가고 `D`·`E`일 때 그 거래소가 끝난다. 끝을 확인할 수 없거나 키가 비거나 반복되거나, 거래소 하나가 100쪽 안에 끝나지 않으면 조회 전체를 실패로 처리한다. FK200은 공란일 수 있다. 이 GET에만 기존 모의 계좌의 유한한 일시 오류 재시도를 적용한다.
- `read_snapshot()`은 세 거래소를 모두 읽고 [KisUsHoldingsSnapshot](../../../src/roboframework/broker/kis_us.py#KisUsHoldingsSnapshot)의 `started_at`·`finished_at`(엔진의 UTC 조회 시작·완료 시각), `positions`를 돌려준다. 거래소·종목 코드 순서다. 공급원이 제공한 시세 기준 시각은 이 응답에 없다. 공식 명세상 미국 주간거래 시간대에는 API의 가격·평가금액이 HTS와 다를 수 있다. 잘못된 HTTP 상태와 누락된 `output1`은 실패다. 명시적으로 빈 목록을 받았을 때는 해당 거래소 보유가 없다.
- [KisUsHolding](../../../src/roboframework/broker/kis_us.py#KisUsHolding)은 `symbol`(`ovrs_pdno`), `name`(`ovrs_item_name`), `exchange`(`ovrs_excg_cd`), `quantity`(`ovrs_cblc_qty`), USD `average_price_usd`(`pchs_avg_pric`), `price_usd`(`now_pric2`), `value_usd`(`ovrs_stck_evlu_amt`)를 담는다. 보유 수량은 Decimal로 읽고 명시적 0이면 목록에서 뺀다. 이름과 가격·평가액의 빈 값은 `None`으로 남긴다. 같은 거래소의 종목 중복, 다른 거래소·통화, 행의 틀린 수량·가격은 `KisBrokerError`의 `MALFORMED`다. 계좌 번호와 연속조회 키를 전송 로그와 오류에서 가린다. 통신 실패는 종류와 안전한 코드만 전달하고 공급원의 자유 문구는 전달하지 않는다. 결과에는 종목을 읽는 데 필요한 값만 담는다.
- [체결기준현재잔고 예제](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/overseas_stock/inquire_present_balance/inquire_present_balance.py) 명세의 모의 응답은 `output3`만 제공한다. 통화 단위가 보장되지 않는 집계나 [매수가능금액](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/overseas_stock/inquire_psamount/inquire_psamount.py)을 USD 예수금으로 쓰지 않는다. 앱에서는 참조할 USD 예수금이나 원화 환산액이 없으면 조회 불가로 표시한다. 환율의 출처·기준 시각과 원화 환산은 M7-T2, 공개 앱 응답 연결은 앱 담당과 확인한 뒤에 한다.
- 해외 주문 구현은 별도 검증을 거친다. [공식 주문 예제](https://github.com/koreainvestment/open-trading-api/blob/main/examples_user/overseas_stock/overseas_stock_functions.py)의 미국 모의 매수·매도는 지정가 지원부터 확인한다. 실제 계좌 접근과 주문은 각각 기존 [실전 계좌 보호](#53-실전-계좌-보호)와 [실전 절차](EngineLive.md)를 따른다.

## 6. 시장 데이터 연결

[roboframework.marketdata.source](../../../src/roboframework/marketdata/source.py)에 있다. 종목 정보, 일봉, 분봉을 국내와 미국 시장에서 함께 다룬다. 시세 조회에 증권사 API를 쓰는 구현도 이 클래스를 따로 상속하며, 주문 기능은 갖지 않는다.

- [MarketDataError](../../../src/roboframework/marketdata/source.py#MarketDataError)는 시장 데이터 실패의 기본 예외다. [UnsupportedRequestError](../../../src/roboframework/marketdata/source.py#UnsupportedRequestError)는 구현이 다루지 않는 시장이나 봉 주기를 요청했을 때, [InstrumentNotFoundError](../../../src/roboframework/marketdata/source.py#InstrumentNotFoundError)는 없는 종목을 요청했을 때 낸다. 둘 다 `MarketDataError`의 하위 예외다. 모든 실패는 `kind`로 종류를 알려 준다([6.3](#63-에러-종류)).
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

### 6.1 한국투자증권 시장 데이터

[roboframework.marketdata.kis](../../../src/roboframework/marketdata/kis.py)에 있다. 한국투자증권 Open API와 종목 마스터 파일로 국내 주식·ETF의 종목 목록, 1분봉, 수정주가 일봉, 증권그룹, KOSPI·KOSPI200 일별 종가, CD 91일 금리, 테마·업종을 비롯한 마스터 파일의 원본, ETF의 구성 종목을 준다. 수집기(M2-T2)가 이 구현으로 매일 분봉을 받는다. 근거 자료는 [국내 주식 시세 API](../../../reference/api/kis/국내주식시세.md)(마스터 파일 주소), [호출 유량 안내](../../../reference/api/kis/호출유량안내.md)(호출 한도), [전체문서 발췌](../../../reference/api/kis/전체문서_국내주식시세발췌.md)(토큰, 기간별 시세, 일별·당일 분봉의 필드), [API 목록](../../../reference/api/kis/API목록.csv)(모의 지원 여부), [실제 응답 확인](../../../reference/api/kis/실제응답확인.md)(실전 키로 부른 결과)이다.

#### 6.1.1 만들기

[KisMarketDataSource](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource)는 `MarketDataSource`를 상속한다. 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 기본값 | 뜻 |
| --- | --- | --- | --- |
| `app_key`, `app_secret` | `str` | 없음 | 앱키와 앱시크릿. 값으로 받는다. 어디서 읽을지는 부르는 쪽의 일이다(M3-T2). |
| `token_path` | `str \| os.PathLike` | 없음 | 접근 토큰을 보관할 파일([6.1.3](#613-접근-토큰)) |
| `environment` | [KisEnvironment](../../../src/roboframework/marketdata/kis.py#KisEnvironment) | `LIVE` | 실전(`LIVE`, `https://openapi.koreainvestment.com:9443`)이나 모의(`PAPER`, `https://openapivts.koreainvestment.com:29443`). `domain` 속성이 그 주소다. |
| `call_interval` | `timedelta \| None` | `None` | API 호출 사이의 최소 간격. `None`이면 실전 0.06초, 모의 1.1초다. 새 실전 앱키는 처음 3영업일 동안 0.4초를 준다([6.1.2](#612-http와-호출-간격)). |
| `rate_limit_wait` | `timedelta` | 1초 | 초당 거래건수 초과(`EGW00201`) 뒤 다시 부르기 전에 기다리는 시간 |
| `max_rate_limit_retries` | `int` | 0 | 초당 거래건수 초과로 같은 요청을 다시 부르는 최대 횟수. 기본은 다시 부르지 않고 바로 실패를 알린다. 횟수를 세고 기다리는 것은 수집기의 일이기 때문이다. |
| `http` | `Callable[[HttpRequest], HttpResponse] \| None` | `None` | HTTP를 보내는 함수. `None`이면 [urllib_http](../../../src/roboframework/marketdata/http.py#urllib_http)다. 테스트는 가짜를 넣는다. |
| `clock` | `Callable[[], datetime] \| None` | `None` | 지금 시각(시간대 있음). `None`이면 UTC 지금이다. 토큰 만료 판단에 쓴다. |
| `monotonic`, `sleep` | `Callable[[], float]`, `Callable[[float], None]` | `time.monotonic`, `time.sleep` | 호출 간격과 기다리기에 쓴다. 테스트는 가짜를 넣는다. |

- 타입이 틀리면 `TypeError`, 값이 틀리면(키가 비었거나 앞뒤에 공백, 간격이 음수, 횟수가 음수) `ValueError`다. 키를 검사하는 예외 메시지에는 키 값을 넣지 않는다.
- 키는 HTTP 요청의 헤더와 토큰 발급 본문에만 들어간다. 로그, 예외 메시지, `repr`에 키와 접근 토큰이 나오지 않는다. `repr`은 `KisMarketDataSource(environment=LIVE)`처럼 환경만 보인다. 로그에는 거래 ID, 종목 코드, 날짜, 다시 부른 횟수만 남긴다.
- `markets`는 `{KR}`이다. `intervals`는 실전이면 `{MINUTE_1, DAY}`, 모의면 `{DAY}`다. 주식일별분봉조회(FHKST03010230)가 모의투자 미지원이기 때문이다([API 목록](../../../reference/api/kis/API목록.csv)). 그래서 모의 환경에서 `MINUTE_1`을 요청하면 [MarketDataSource](#6-시장-데이터-연결)가 HTTP를 부르기 전에 `UnsupportedRequestError`를 낸다.
- `get_bars`는 주식과 ETF만 받는다. 옵션과 선물은 HTTP를 부르기 전에 `UnsupportedRequestError`다.

#### 6.1.2 HTTP와 호출 간격

- HTTP 타입과 기본 구현, 생성자 인자 검사는 공공데이터포털 구현([6.2](#62-공공데이터포털-일봉원주가))도 쓰므로 [roboframework.marketdata.http](../../../src/roboframework/marketdata/http.py)에 둔다. `roboframework.marketdata.kis`에서도 같은 이름으로 가져올 수 있다.
  - [require_secret](../../../src/roboframework/marketdata/http.py#require_secret)`(value: object, name: str) -> str`: 문자열이 아니면 `TypeError`, 비었거나 앞뒤에 공백이 있으면 `ValueError`. `require_text`와 달리 메시지에 값을 넣지 않는다.
  - [require_callable](../../../src/roboframework/marketdata/http.py#require_callable)`(value, name: str)`: `None`도 아니고 부를 수도 없으면 `TypeError`.
- [HttpRequest](../../../src/roboframework/marketdata/http.py#HttpRequest)는 보낼 요청이다. `method`, `url`, `headers`, `body: bytes | None`, `total_seconds: float`(요청 하나 전체의 한도, 아래). 헤더와 본문에는 키와 토큰이 있으므로 `repr`에 넣지 않는다. [HttpResponse](../../../src/roboframework/marketdata/http.py#HttpResponse)는 받은 응답이다. `status: int`, `body: bytes`, `headers: Mapping[str, str]`(이름은 소문자, 기본값 빈 사전). 헤더는 한국투자증권 계좌 조회의 연속 조회 표시(`tr_cont`)를 읽는 데 쓴다([5.5.3](#553-조회)). `urllib_http`는 오류 상태의 응답에도 헤더를 채운다.
- [urllib_http](../../../src/roboframework/marketdata/http.py#urllib_http)`(request: HttpRequest) -> HttpResponse`는 표준 라이브러리 `urllib.request`로 보내는 기본 구현이다. 한 번 기다림(연결, 읽기 한 번)의 제한 시간은 30초이고, 요청 하나 전체의 한도가 따로 있다(아래). **redirect를 따라가지 않는다**([open_without_redirects](../../../src/roboframework/marketdata/http.py#open_without_redirects)). urllib은 기본으로 3xx를 따라가며 머리(키, 토큰)를 다른 호스트에도 그대로 보내기 때문이다. 3xx와 HTTP 오류 상태(4xx, 5xx)도 예외 없이 응답으로 돌려준다. 한국투자증권은 오류 내용을 본문 JSON에 담기 때문이다. 연결 실패, 제한 시간 초과(`OSError`), 응답을 받다가 끊김(`http.client.HTTPException`)은 종류가 `TRANSIENT`인 `MarketDataError`로 감싼다.
- **요청 하나의 전체 한도**(I82): 읽기 한 번의 30초는 1바이트만 와도 다시 센다. 2초에 1바이트씩 주는 서버면 끝나지 않아 수집 전체가 멈춘다. 그래서 `urllib_http`는 이름 찾기부터 연결, 머리글, 본문을 다 받을 때까지를 `HttpRequest.total_seconds`로 묶는다.
  - 값: 처음 값은 [TOTAL_SECONDS](../../../src/roboframework/marketdata/http.py#TOTAL_SECONDS)(60초), 큰 답은 [LARGE_TOTAL_SECONDS](../../../src/roboframework/marketdata/http.py#LARGE_TOTAL_SECONDS)(300초)다. 앞에서도 첫 답을 30초까지 기다렸으므로 그 30초를 그대로 두고, 나머지로 본문을 받는다. 60초면 1MB를 초당 35KB로, 300초면 10MB를 초당 40KB로 받아도 끝난다. 정상인 답은 몇 초이므로 이보다 느린 것은 멈춘 것으로 보고 다시 받는 편이 빠르다. 답의 크기와 속도는 재지 않은 어림이다. 정상인 답이 끊기면 이 값을 늘린다.
  - 큰 답: 공공데이터포털의 일봉(한 쪽에 10,000줄까지), 한국투자증권 마스터 파일, DART의 고유번호 목록·XBRL 원본·다중회사 주요계정(100곳의 줄). 그 밖(시세, 조회, 토큰, 주문, 공시 목록 한 쪽, 텔레그램, Supabase, 투자 이력)은 60초다. 텔레그램의 긴 폴링은 25초라 들어간다.
  - 넘으면 연결 실패와 같은 `TRANSIENT`인 `MarketDataError`다. 그래서 다시 하기와 주문의 다룸("결과를 모르는 실패")이 연결 실패와 같다. 글에는 메서드, 경로, 한도만 있고 주소의 인자(키)는 없다. `send_request`를 거치면 경로의 토큰도 가려진다.
  - 방법: 요청을 따로 도는 스레드(daemon)에서 하고 한도까지만 기다린다. 이름 찾기와 TLS 맺기는 소켓의 제한 시간만으로 묶이지 않기 때문이다. 한도를 넘으면 연결을 끊어 그 스레드도 끝나게 한다. 아직 연결 중이었다면 연결된 뒤에 요청을 보내지 않고 끊는다. 부른 쪽이 실패로 안 주문이 늦게 나가지 않게 하기 위해서다. 한도와 거의 같은 때에 이미 보낸 요청은 서버에 닿았을 수 있다(연결 실패와 같다).
  - 본문은 받은 바이트 그대로다. 압축을 요청하지 않고, 압축되어 와도 풀지 않는다.
  - 이 방법은 [within_total](../../../src/roboframework/marketdata/http.py#within_total)`(work, total_seconds, *, stopping=None)` 하나에 있고 LLM 연결([4.2](#42-gemini-구현))도 함께 쓴다. `work(open)`을 따로 도는 스레드에서 부르고, `open(request, timeout)`은 `open_without_redirects`와 같되 연 연결을 끊을 수 있게 붙잡아 둔다. `work`는 한 번만 부르고, 그 결과나 예외를 그대로 돌려준다. 한도를 넘으면 `TimeoutError`다.
- **받는 중의 멈춤**(I82): 큰 답의 한도가 300초라, 그동안 멈춤 신호(SIGTERM)가 와도 컨테이너의 유예(60초) 안에 끝나지 못한다. 신호를 받은 쪽이 표시만 하고 돌아오면 기다림이 그대로 이어지기 때문이다. 그래서 부르는 쪽이 멈출지를 알려 주는 함수를 넘긴다.
  - [stoppable_http](../../../src/roboframework/marketdata/http.py#stoppable_http)`(stopping: Callable[[], bool]) -> Callable[[HttpRequest], HttpResponse]`가 만드는 함수를 연결의 `http` 인자로 준다(예: `DartDisclosureSource.from_env(http=stoppable_http(stop.is_set))`, `stop`은 신호 처리기가 켜는 `threading.Event`). 연결의 다른 인자와 동작은 같다. 넘기지 않으면 `urllib_http`이고 지금과 같다. `stopping`이 예외를 내면 연결을 끊고 그 예외를 그대로 낸다.
  - 기다리는 동안 0.25초마다 `stopping()`을 본다. 참이면 연결을 끊고 `TRANSIENT`인 `MarketDataError`를 내며 `code`는 [STOPPED_CODE](../../../src/roboframework/marketdata/http.py#STOPPED_CODE)(`"stopped"`)다. 그때 이미 다 받은 답은 그대로 돌려준다. 이미 멈추는 중이면 요청을 보내지 않고 같은 오류를 낸다. 그래서 부르는 쪽이 멈춤을 모르고 다시 불러도 외부에 닿지 않는다. 부르는 쪽은 `code`가 `"stopped"`면 실패로 세거나 다시 하지 않고 끝낸다.
  - 보낸 요청을 끊은 것은 서버에 닿았을 수 있으므로 다른 연결 실패와 같이 결과를 모르는 것이다. 스스로 다시 보내지 않는다. 자료를 받는 연결에 쓰고, 주문을 보내는 연결에는 넘기지 않는다(60초 안에 끝나고, 답을 끝까지 받는 편이 낫다).
- [send_request](../../../src/roboframework/marketdata/http.py#send_request)`(http, request, *, label: str, hide: Callable[[str], str]) -> HttpResponse`는 두 구현이 HTTP 함수를 부르는 유일한 길이다. HTTP 함수가 낸 예외를 모두 `MarketDataError`로 바꾼다.
  - 종류: `MarketDataError`면 그 `kind`와 `code`, `OSError`와 `HTTPException`이면 `TRANSIENT`, 그 밖은 `UNKNOWN`이다. `HttpResponse`가 아닌 값을 돌려주면 `MALFORMED`다.
  - 3xx 응답은 돌려주지 않고 `UNKNOWN`인 `MarketDataError`("<label> request was redirected (HTTP <상태>); not followed")를 낸다. 본문이 성공 모양이어도 성공이 아니다. `Location`의 주소(키가 들어 있을 수 있다)는 글과 로그에 넣지 않는다. 모든 연결이 이 함수를 거치므로 연결마다 3xx는 실패가 된다. 연결은 그 요청을 한 번만 보내고 스스로 다시 부르지 않는다(다시 부를지, 얼마나 쉴지는 아래 "다시 부르기와 기다림"을 따른다): 한국투자증권 시세·조회·토큰은 `MarketDataError`·`KisBrokerError`(`UNKNOWN`), **주문은 결과를 모르는 실패**(`KisBrokerError`, 다시 보내지 않고 주문 기록에 쓰지 않는다. 매매 실행기는 `place_failed`로 남기고 맞춰 보기에서 미체결일 수 있는 주문으로 센다), 공공데이터·DART는 빈 날이 아닌 실패(DART의 `error1.html`로의 302만 `DAILY_LIMIT`이다, [6.5.4](#654-오류와-한도)), 텔레그램은 `TelegramError`, Supabase는 `AccountError`(`UNKNOWN`, 세션을 쓰지 않음), 투자 이력 올리기는 `SyncError`다.
  - 키 숨기기: 예외의 글은 `hide`로 키를 가린 뒤 넣고, 원인 예외를 잇지 않는다. 종류가 `UNKNOWN`인 다른 예외는 글 없이 이름만 넣는다. 헤더 값이 틀렸다는 예외처럼 키가 가릴 수 없는 모양으로 바뀌어 들어 있을 수 있기 때문이다.
- [http_failure_kind](../../../src/roboframework/marketdata/http.py#http_failure_kind)`(status: int) -> FailureKind`는 응답 코드가 없는 실패의 종류를 HTTP 상태로 정한다([6.3](#63-에러-종류)).
- 다시 부르기와 기다림(누가 얼마나 쉬는가):
  - 연결(`send_request`를 부르는 함수)은 실패를 부르는 쪽으로 돌려준다. 자체 재시도는 한국투자증권의 `EGW00201`과 모의 계좌 조회의 일시 오류([5.5.2](#552-모의만-부르기)), LLM의 `retryable` 실패([4.3](#43-비용-한도)의 `max_retries`)에 적용한다.
  - 수집기(일봉·공시 등 정해진 날을 받는 쪽)는 실패한 날을 정한 횟수만큼 다시 받고, 그 사이에 쉬는 시간도 수집기가 정한다. 연결은 이 횟수를 세지 않는다.
  - 실시간([6.4.3](#643-접속-등록-받기))은 접속키 발급, 접속, 받기·보내기가 어떤 까닭으로든(3xx, 4xx, 5xx, 모양이 틀린 200, 네트워크, 끊김) 실패하면 연결이 다음 시도 때 `retry_at`을 정해 기억한다. 기다림은 `reconnect_wait`에서 시작해 실패가 이어질 때마다 두 배로 늘고 `max_reconnect_wait`에서 멈춘다(기본 5, 10, 20, 40, 60초). 그때가 되기 전의 `receive(timeout)`은 외부를 부르지 않고 길어야 `timeout`초만 쉰 뒤 앞의 실패를 다시 낸다. 연결은 한 번에 `timeout`을 넘게 막지 않는다. 수집기는 `retry_at`까지 그 세션만 건너뛰고 다른 세션은 쉬지 않고 받으며, 자기 기다림을 따로 늘리지 않는다.
- 호출 간격: 토큰 발급과 시세 조회 사이를 `call_interval` 이상 띄운다. 앞 호출을 보낸 뒤 그만큼 지나지 않았으면 남은 시간만큼 기다린다. 마스터 파일은 다른 서버에서 받으므로 간격을 두지 않는다.
  - 기본값은 공식 한도([호출 유량 안내](../../../reference/api/kis/호출유량안내.md#rest-api))인 실전 초당 18건, 모의 초당 1건을 넘지 않게 정한다. 실전 0.06초는 초당 약 16.7건, 모의 1.1초는 초당 약 0.9건이다.
  - 새로 받은 실전 앱키는 처음 3영업일 동안 한도가 3건이다. 공지에 단위가 없어 초당 3건으로 본다. 이 구현은 앱키를 언제 받았는지 모르므로, 그동안은 부르는 쪽이 `call_interval`을 0.4초(초당 2.5건)로 주어야 한다.
- 간격을 지키는 일은 [CallPacer](../../../src/roboframework/marketdata/pacing.py#CallPacer)가 한다. `CallPacer(interval, *, monotonic=None, sleep=None)`의 `wait()`를 호출 직전마다 부르면, 앞 호출 뒤 `interval`이 지나지 않았을 때 남은 시간만큼 기다린다. 기간 검사 [require_duration](../../../src/roboframework/marketdata/pacing.py#require_duration)`(value: object, name: str) -> timedelta`는 `timedelta`가 아니면 `TypeError`, 음수면 `ValueError`를 낸다. 둘 다 [roboframework.marketdata.pacing](../../../src/roboframework/marketdata/pacing.py)에 있다.
- 주인만 읽는 파일 쓰기: [write_private_file](../../../src/roboframework/marketdata/files.py#write_private_file)`(path: Path, text: str) -> None`은 같은 폴더에 권한 `0600`(사용자만 읽고 씀)인 임시 파일을 만들어 글을 쓰고 `os.replace`로 바꿔 넣는다. 폴더가 없으면 권한 `0700`으로 만든다. 실패하면 임시 파일을 지우고 `OSError`를 그대로 낸다. 쓰는 도중에 끊겨도 반쯤 쓴 파일이 남지 않고, 내용이 다른 사용자에게 보이는 순간이 없다. 한국투자증권 접근 토큰([6.1.3](#613-접근-토큰)), 모의투자 주문 기록([5.5.5](#555-주문-기록과-client_order_id)), 텔레그램 상태 파일([8.4](#84-상태-파일)), 회원 계정 세션 파일([9.4](#94-세션-파일))이 이 함수로 쓴다. 연결 여럿이 함께 쓰므로 [roboframework.marketdata.files](../../../src/roboframework/marketdata/files.py)에 둔다.
- 토큰, 호출 간격, 응답 검사, 다시 부르기는 [KisSession](../../../src/roboframework/marketdata/kis.py#KisSession)이 맡는다. `KisMarketDataSource`와 모의투자 계좌 구현([5.5](#55-한국투자증권-모의투자-계좌))이 함께 쓴다. 이 절과 [6.1.3](#613-접근-토큰)의 규칙이 모두 `KisSession`의 동작이다.
  - `KisSession(*, app_key, app_secret, token_path, environment, call_interval=None, rate_limit_wait=timedelta(seconds=1), max_rate_limit_retries=0, http=None, clock=None, monotonic=None, sleep=None, hidden=(), allowed=MARKET_QUERIES, logger=None)`: 인자 뜻과 검사는 [6.1.1](#611-만들기)과 같다. `environment`는 기본값이 없다. `hidden`은 키 말고도 로그와 예외 글에서 가릴 문자열(계좌 번호 등)이다. `logger`는 거래 ID를 남길 로거이고 `None`이면 `roboframework.marketdata.kis`의 로거다. `allowed`는 아래의 허용 표다.
  - **허용 표에 있는 요청만 보낸다**: 표의 한 줄은 (방법, 거래 ID, 경로)이고 셋이 모두 글자까지 같아야 한다. `call`은 표에 없는 거래 ID, 짝이 맞지 않는 경로, 표에 없는 방법(시세 표에서는 모든 `POST`)이면 토큰을 읽거나 받기 전에, HTTP를 하나도 부르지 않고 `UnsupportedRequestError`로 끝난다. 예외의 `code`는 `not_allowed`([NOT_ALLOWED_CODE](../../../src/roboframework/marketdata/kis.py#NOT_ALLOWED_CODE))라, 코드만 남기는 수집의 글에서도 까닭이 보인다. 실전 주소와 실전 앱키를 쓰는 연결이 주문을 보낼 수 있던 길을 닫는 것이다.
    - 기본 표 [MARKET_QUERIES](../../../src/roboframework/marketdata/kis.py#MARKET_QUERIES)는 [6.1.4](#614-1분봉)~[6.1.17](#6117-투자자별-매매-공매도-신용-잔고-대차-거래)이 부르는 조회 11개이고 모두 `GET`이다. 새 조회를 더할 때 이 표에도 더한다. 빠뜨리면 그 조회는 늘 실패한다.

      | 거래 ID | 경로 | 쓰는 곳 |
      | --- | --- | --- |
      | `FHKST03010230` | `/uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice` | 1분봉 |
      | `FHKST03010100` | `/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice` | 일봉, 락 구분, 가격 제한폭 |
      | `CTPF1002R` | `/uapi/domestic-stock/v1/quotations/search-stock-info` | 증권그룹, 거래정지 |
      | `FHKST121600C0` | `/uapi/etfetn/v1/quotations/inquire-component-stock-price` | ETF 구성 종목 |
      | `FHKUP03500100` | `/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice` | 지수 종가 |
      | `FHKST03030100` | `/uapi/overseas-price/v1/quotations/inquire-daily-chartprice` | CD 91일 금리 |
      | `HHKDB669102C0` | `/uapi/domestic-stock/v1/ksdinfo/dividend` | 배당일정 |
      | `FHPTJ04160001` | `/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily` | 투자자별 매매 |
      | `FHPST04830000` | `/uapi/domestic-stock/v1/quotations/daily-short-sale` | 공매도 |
      | `FHPST04760000` | `/uapi/domestic-stock/v1/quotations/daily-credit-balance` | 신용 잔고 |
      | `HHPST074500C0` | `/uapi/domestic-stock/v1/quotations/daily-loan-trans` | 대차 거래 |

    - 실전 계좌의 조회([5.6.2](#562-조회와-주문의-표))는 `KisSession`의 하위 클래스가 `MARKET_QUERIES` 대신 자기 표를 쓴다. 표를 바꾸는 자리는 `broker/kis_live.py` 하나뿐임을 시험이 지킨다. **어떤 표를 쓰든 `KisSession`은 실전 환경에서 `GET`만 보낸다.** 아래의 규칙은 그 표로 똑같이 본다. 주문은 그 하위 클래스가 다른 표와 자물쇠로 따로 본다([5.6.6](#566-주문의-자물쇠)). 시세의 연결은 상수가 풀려도 주문을 보내지 못한다.
    - 환경이 `LIVE`인데 `allowed`에 `MARKET_QUERIES`에 없는 줄이 있으면 만들기에서 `ValueError`다. `call`도 부를 때마다 환경이 `LIVE`면 `MARKET_QUERIES`에 있는지 다시 본다. 그래서 표를 넘기거나 만든 뒤에 표를 바꿔도 실전 연결을 넓힐 수 없다. 국내 모의 계좌와 [미국 모의 보유 조회](#58-한국투자증권-미국-모의-보유-조회)는 각각 자기 표를 넘긴다([5.5.2](#552-모의만-부르기)).
    - **보내기 바로 앞에도 본다.** 표는 `call`이 보고, 그와 따로 연결의 가장 안쪽이 호출 간격을 기다린 뒤 주소를 한 번 더 본다. 주소는 자기 환경의 정해진 서버(방식, 서버, 포트까지 글자 그대로)로 시작해야 하고, 조회(`GET`)도 같다. 키와 토큰이 다른 서버로 가지 않게 하려는 것이다. 그 가운데 `GET`이 아닌 요청은 자기 환경의 토큰 발급(`POST /oauth2/tokenP`)과 모의 연결이 모의 주소로 보내는 것만 나간다. 나머지는 `not_allowed`다. 그래서 `call`을 거치지 않고 지어낸 실전 주문을 시세나 모의의 연결에 바로 넘겨도 나가지 않고, 이것은 주문의 상수가 풀려도 같다. 실전 계좌의 연결만 주문을 자물쇠로 따로 본다([5.6.6](#566-주문의-자물쇠)).
    - `src`에서 한국투자증권에 `POST`하는 자리는 토큰 발급, 실시간 접속키 발급, 모의와 실전의 주문뿐이다. 접속키 발급은 `KisSession`을 거치지 않고 자기 HTTP 함수로 보내므로 이 검사에 걸리지 않는다. 자리의 수를 시험이 지킨다.
    - 표를 거치지 않고 나가는 요청은 셋이다. 접근 토큰 발급(`POST /oauth2/tokenP`, `KisSession` 안에 주소가 정해짐), 실시간 접속키 발급(`POST /oauth2/Approval`, [6.4.3](#643-접속-등록-받기), 주소가 정해짐), 키를 쓰지 않는 마스터 파일([6.1.13](#6113-마스터-파일-원본), 다른 서버). 실시간 등록은 [6.4.1](#641-받는-시세와-받지-않는-것)의 세 시세만 되고 체결 통보는 없다. 휴장일은 한국투자증권에 묻지 않는다.
    - **실전 주문·정정·취소의 거래 코드는 `broker/kis_live.py` 하나에만 둔다.** 저장소의 다른 코드와 설정에는 없어야 한다(문서와 `reference/`는 뺀다). 시험이 지킨다.
    - 거래 코드를 이어 만들면 글자로는 찾지 못한다. 그래서 주문을 보내려면 꼭 있어야 하는 것도 시험이 지킨다. `src`에서 한국투자증권의 주소(`koreainvestment.com`)를 적는 모듈은 `marketdata/kis.py`와 `marketdata/kis_realtime.py`뿐이고, 환경의 `domain`과 연결의 `http`를 쓰는 자리는 수까지 정해져 있다: `kis.py`의 `domain` 넷(`call`의 `GET`과 `POST`, 토큰, 보내기 앞의 검사)과 `http` 하나(마스터 파일), `kis_realtime.py`의 `domain` 하나(접속키), `broker/kis_live.py`의 `domain` 하나(보내기 앞에 주소를 견줌, [5.6.6](#566-주문의-자물쇠)), `broker/kis_us.py`의 `domain` 하나(모의의 토큰 발급 주소를 견줌, [5.8](#58-한국투자증권-미국-모의-보유-조회)). 자리를 더하면 시험을 함께 고쳐야 한다.
  - `call(tr_id, path, *, method="GET", params=None, body=None, tr_cont="") -> KisReply`: 요청 하나를 보내고 성공한 응답을 돌려준다. `GET`은 `params`를 주소에 붙이고 `POST`는 `body`를 JSON 본문으로 보낸다. `tr_cont`가 비지 않으면 같은 이름의 요청 헤더로 보낸다(연속 조회). [KisReply](../../../src/roboframework/marketdata/kis.py#KisReply)는 `payload: dict[str, object]`와 응답 헤더의 `tr_cont: str`(없으면 빈 문자열), HTTP 상태 `status: int`다. `call`은 `rt_cd`가 `"0"`이면 상태를 가리지 않고 돌려주고, 엄격한 계좌 조회([5.5.9](#559-모의와-실전이-함께-쓰는-조회))가 상태를 본다. `repr(HttpRequest)`는 주소의 물음표 뒤를 `***`로 가린다(계좌 번호나 키가 들 수 있다).
  - `hide(text: str) -> str`: 앱키, 앱시크릿, 접근 토큰, `hidden`의 문자열을 `***`로 가린다.
  - `environment` 속성은 연결한 환경이다.
- 시세 조회는 `GET` 주소에 인자를 붙여 보내고, 헤더는 `content-type: application/json; charset=utf-8`, `authorization: Bearer <접근 토큰>`, `appkey`, `appsecret`, `tr_id`, `custtype: P`(개인)다. 연속 조회(`tr_cont`)는 쓰지 않는다.
- 계좌 API의 `POST`도 같은 헤더에 JSON 본문을 보낸다. `hashkey` 헤더는 보내지 않는다([5.6.7](#567-확인하지-못한-것)).
- 응답 본문은 JSON 객체여야 하고 `rt_cd`가 `"0"`이면 성공이다.
  - `msg_cd`가 `EGW00201`(초당 거래건수 초과)이면 `rate_limit_wait`만큼 기다렸다 같은 요청을 다시 보낸다. `max_rate_limit_retries`번(기본 0번) 다시 보내도 같으면 `KisApiError`를 낸다.
  - 국내 모의 계좌 연결의 [조회 세 줄](#552-모의만-부르기)과 [미국 모의 보유 조회](#58-한국투자증권-미국-모의-보유-조회)는 `EGW00215`, 코드 없는 HTTP 429, 중지 코드가 없는 `TRANSIENT`도 같은 재시도 횟수에 포함한다. 이때 `rate_limit_wait`에 이번 요청의 재시도 번호를 곱해 기다린다.
  - 그 밖의 실패는 [KisApiError](../../../src/roboframework/marketdata/kis.py#KisApiError)(`MarketDataError`의 하위 예외)다. `code` 속성에 응답 코드(`msg_cd`, 없으면 `None`)를 담고 메시지에는 거래 ID, 응답 코드, 응답 메시지(`msg1`)만 넣는다. 본문이 JSON 객체가 아니면 `code`가 `None`이고 메시지에 HTTP 상태를 넣는다. `kind`는 [6.3의 코드표](#한국투자증권-코드표)를 따른다.
  - 서버가 보낸 글(`msg1`, `error_description`)과 응답 코드에 앱키, 앱시크릿, 접근 토큰이 있으면 `***`로 가린다.

#### 6.1.3 접근 토큰

- 발급: `POST /oauth2/tokenP`에 JSON 본문 `{"grant_type": "client_credentials", "appkey": …, "appsecret": …}`을 보낸다. 응답의 `access_token`과 `access_token_token_expired`(`YYYY-MM-DD HH:MM:SS`, 한국 시각)를 쓴다. 만료 일시가 없거나 형식이 다르면 `expires_in`(초)을 지금 시각에 더한다. `access_token`이 없으면 `KisApiError`이고, `code`는 응답의 `error_code`다. 토큰은 왔는데 만료를 알 수 없으면(날짜로 나타낼 수 없이 큰 `expires_in` 포함) 종류가 `MALFORMED`다.
- 접근 토큰은 24시간 유효하고, 6시간 안에 다시 받으면 같은 토큰이 오며, 하루 1회 발급이 원칙이다([전체문서 발췌의 접근토큰발급](../../../reference/api/kis/전체문서_국내주식시세발췌.md#접근토큰발급p)). 그래서 받은 토큰을 부르는 쪽이 준 `token_path`에 보관해 다시 쓰고, 만료가 다가올 때만 새로 받는다.
  - 순서: 메모리에 둔 토큰 → 파일의 토큰 → 새로 발급. 쓸 수 있는 토큰은 지금이 만료 5분 전보다 이른 것이다. 조회 도중 만료되지 않게 5분을 남긴다.
  - 파일은 JSON 객체 `{"access_token": …, "expires_at": <시간대 있는 ISO 8601>, "key_fingerprint": …}`다. `key_fingerprint`는 환경과 앱키를 이은 문자열의 SHA-256(16진수)이다. 키를 파일에 두지 않고도, 키나 환경이 바뀌면 다른 키의 토큰을 쓰지 않고 새로 받기 위해서다.
  - 파일이 없거나, 읽지 못하거나, 형식이 틀리거나, 지문이 다르거나, 만료가 다가왔으면 새로 받아 덮어쓴다. 실전 계좌의 토큰 파일은 예외로, 건드리지 않고 실패한다([5.6.3](#563-토큰)).
- 파일 쓰기: [write_private_file](#612-http와-호출-간격)로 쓴다(권한 `0600`, 임시 파일을 바꿔 넣음). 그래서 쓰는 도중에 끊겨도 반쯤 쓴 파일이 남지 않고, 토큰이 다른 사용자에게 보이는 순간이 없다. 파일을 쓰지 못하면 종류가 `STORAGE`인 `MarketDataError`를 낸다. 경로 설정이 틀린 것을 부르는 쪽이 알게 하기 위해서다. 받은 토큰은 메모리에 남아 같은 객체는 다시 발급하지 않고 쓴다. 여러 프로세스가 같은 파일을 함께 쓰는 경우는 다루지 않는다(수집기 하나가 쓴다).
- 토큰이 거부됐을 때: 조회의 `msg_cd`가 `EGW00121`(유효하지 않은 토큰), `EGW00122`(토큰을 찾을 수 없음), `EGW00123`(기간이 만료된 토큰)이면 서버가 토큰을 거부한 것으로 본다. 보관한 만료 시각이 남아 있어도 서버가 토큰을 먼저 끊을 수 있고, 그대로 두면 매일 도는 수집이 사람이 파일을 지울 때까지 멈추기 때문이다.
  - 메모리와 파일의 토큰을 버리고, 한 번만 새로 받아 보관한 뒤 같은 요청을 다시 보낸다. 조회 한 번(HTTP 요청 하나와 그것을 다시 보낸 것)에 새로 받는 일은 한 번뿐이다.
  - 그 조회에서 새로 받은 토큰도 거부되면 다시 받지 않고 종류 `AUTH`인 `KisApiError`를 낸다. 보관한 토큰이 없어 이번 조회에서 처음 받은 토큰이 거부된 때도 같다. 거부된 토큰은 이때도 버리므로 다음 조회는 새로 받는 것부터 시작한다. 6시간 안에는 새로 받아도 같은 토큰이 올 수 있어, 서버가 그 토큰을 끊었으면 이 경우가 된다.
  - 새로 받는 일이 실패하면 그 실패를 그대로 낸다. 발급 횟수 초과(`EGW00133`)면 `RATE_LIMIT`이고, 버린 토큰은 되살리지 않으므로 부르는 쪽이 1분 넘게 기다렸다 다시 부르면 새로 받는다.
  - 파일을 지우지 못하면 경고 로그만 남기고 계속한다. 새 토큰을 쓸 때도 실패하면 그때 `STORAGE`로 알린다.
  - 근거: `EGW00123`은 실전 조회에서 `rt_cd`가 `1`, `msg1`이 "기간이 만료된 token 입니다."로 온 [다른 사람의 응답 기록](https://www.inflearn.com/questions/1649505)이 있다. `EGW00121`은 토큰 유효성 문제라는 [다른 사람의 글](https://algolab.co.kr/blog/kis-api-access-token-expiry-refresh-2026)이 있고, `EGW00122`는 [코드표](#한국투자증권-코드표)의 출처뿐이다. 셋 다 공식 문서나 우리 키의 응답으로 확인하지 못한 추정이다.
  - 다른 `AUTH` 코드(앱키 `EGW00103`, 앱시크릿 `EGW00105`, 권한, IP 등)와 코드 없는 401·403은 토큰 거부로 보지 않는다. 토큰을 새로 받아도 풀리지 않기 때문이다. 공식 오류코드 표의 빠른 참조는 토큰 만료에 `EGW00103`과 `EGW00105`를 적었지만, 같은 문서의 표는 두 코드를 키가 틀린 것으로 정의하므로 표를 따른다.

#### 6.1.4 1분봉

주식일별분봉조회(FHKST03010230, `GET /uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice`)로 받는다. 인자는 `FID_COND_MRKT_DIV_CODE=J`(KRX), `FID_INPUT_ISCD`(종목 코드), `FID_INPUT_DATE_1`(`YYYYMMDD`), `FID_INPUT_HOUR_1`(`HHMMSS`), `FID_PW_DATA_INCU_YN=Y`(문서의 요청 예), `FID_FAKE_TICK_INCU_YN`은 빈 문자열(문서의 "공백 필수 입력")이다.

- 봉 시각: 응답 행의 체결 시각(`stck_cntg_hour`)은 **봉이 시작하는 분**이다. 그래서 `Bar.start`는 영업일자(`stck_bsop_date`)와 체결 시각을 한국 시각(`Asia/Seoul`)으로 이은 값이다. 실제 응답으로 확인했다. 하루의 첫 봉이 `090000`이고, 거래가 이어진 마지막 봉이 `151900`, 종가 단일가가 `153000`이다([실제 응답 확인](../../../reference/api/kis/실제응답확인.md)). 시각은 늘 분 단위이므로 초가 `00`이 아니면 `MarketDataError`다.
- 하루의 범위: 2026-09-11까지는 `090000`~`153000`(정규장, 최대 381개)이다. 2026-09-14부터는 `160000`~`195900`(애프터마켓, 최대 240개)이 더 온다. 09시 전의 봉은 시장 구분 `J`에 없다. 두 시간대를 가르지 않고 모두 준다. 정규장만 쓰려면 부르는 쪽이 시각으로 거른다.
- 가격과 거래량: 시가 `stck_oprc`, 고가 `stck_hgpr`, 저가 `stck_lwpr`, 종가 `stck_prpr`(그 분의 마지막 현재가), 거래량 `cntg_vol`(그 분의 체결 거래량).
- 나눠 부르기: 한 번에 넣은 시각 이하의 봉을 최근 것부터 최대 120건 준다. 연속 조회 대신 날짜와 시각을 바꿔 다시 부른다.
  1. 요청 범위 `[start, end)`를 한국 시각으로 바꿔, `end`가 든 날부터 `start`가 든 날까지 하루씩 거슬러 간다(주말과 휴장일도 한 번 부른다).
  2. 그날 첫 커서는 그날 23시 59분과 `end` 직전 분 가운데 이른 쪽이다. 장이 끝나는 시각을 커서로 쓰면 거래 시간이 늘었을 때 뒤쪽 봉이 조용히 빠진다(18시를 쓰면 `180100`~`195900`이 빠진다). 하루의 끝을 넣어도 20시를 넣은 것과 결과와 호출 횟수가 같다.
  3. 응답에서 영업일자가 그날인 행만 봉으로 만든다. 그날 행이 없거나, 다른 날 행이 섞였거나(그날 첫 봉까지 왔다는 뜻), 그날 가장 이른 봉이 범위의 시작(그날 0시와 `start` 가운데 늦은 쪽) 이하이면 그날을 마친다. 아니면 가장 이른 봉의 1분 전을 커서로 다시 부른다. 다음 커서가 앞 커서보다 이르지 않으면 같은 요청을 끝없이 되풀이하지 않게 `MarketDataError`를 낸다.
  4. 정규장만 있는 날(381봉)은 4번, 애프터마켓이 있는 날(621봉)은 6번 부른다.
- 서버는 최근 1년 남짓만 보관한다. 그보다 오랜 날은 빈 응답이 오므로 봉이 없다.

#### 6.1.5 일봉(수정주가)

국내주식기간별시세(FHKST03010100, `GET /uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice`)의 **수정주가**로 받는다. 인자는 `FID_COND_MRKT_DIV_CODE=J`, `FID_INPUT_ISCD`, `FID_INPUT_DATE_1`(시작일), `FID_INPUT_DATE_2`(종료일), `FID_PERIOD_DIV_CODE=D`(일봉), `FID_ORG_ADJ_PRC=0`(수정주가)이다. 원주가는 공공데이터포털에서 받는다([6.2](#62-공공데이터포털-일봉원주가)).

- 봉: `start`는 영업일자(`stck_bsop_date`) 0시(한국 시각)다. 시가 `stck_oprc`, 고가 `stck_hgpr`, 저가 `stck_lwpr`, 종가 `stck_clpr`, 거래량 `acml_vol`.
- 나눠 부르기: 한 번에 최대 100건을 준다. 요청 범위가 든 날짜를 달력 100일씩 나눠 오랜 창부터 부른다. 100일 안의 거래일은 100일을 넘을 수 없으므로 응답이 잘리지 않는다. 1년은 4번이다.
- 락 구분(`flng_cls_code`)과 분할 비율(`prtt_rate`)은 `Bar`에 담지 않는다. [6.1.9](#619-일봉과-락-구분분할-비율)의 메서드가 봉과 함께 준다.

#### 6.1.6 봉 응답의 공통 규칙

- 영업일자가 빈 행은 건너뛴다. 응답에 빈 객체가 올 수 있기 때문이다.
- 일봉에서 거래량이 0인 행은 체결이 없던 날로 보고 봉을 만들지 않는다. 거래가 멈춘 날은 시가·고가·저가·종가가 모두 앞 종가이고 거래량만 0으로 오므로([실제 응답 확인](../../../reference/api/kis/실제응답확인.md)), 가격만 보면 사고팔 수 없던 날이 거래된 날로 보인다. `get_bars`는 그날 봉을 주지 않고 `get_daily_records`는 `bar=None`을 준다.
  - 거래량을 가격보다 먼저 본다. 거래량이 0이면 가격은 읽지도 검사하지도 않는다. 거래가 없던 날은 종가가 고가보다 높게 오기도 하기 때문이다(ETF 0113P0의 2026-12-16은 시가·고가·저가 103465, 종가 103480). 거래량이 빈 값이거나 숫자가 아니면 `MALFORMED`다.
  - 분봉은 거래량을 먼저 보지 않는다. 거래량이 0인 분봉도 가격이 봉 규칙에 맞으면 봉으로 준다. 이미 저장한 분봉과 뜻이 달라지지 않게 하기 위해서다. 맞지 않으면 일봉처럼 체결이 없던 구간으로 보고 봉을 만들지 않는다. 그런 행 하나 때문에 수집이 멈추지 않게 하기 위해서다. 그런 분봉은 아직 보지 못했고, 일봉에 있었으므로 분봉에도 올 수 있다고 본 것이다(추정). 거래량이 0이 아니면서 가격이 맞지 않는 행과, 가격이나 거래량이 숫자가 아닌 행은 `MALFORMED`다.
- 시가·고가·저가·종가 가운데 0이 있는 행은 체결이 없던 구간으로 보고 봉을 만들지 않는다. 기간별 시세의 `mod_yn`이 "체결이 발생하지 않아 시가가 없을 경우"를 따로 알리기 때문이다. 거래가 없던 구간의 봉은 빠질 수 있다는 [MarketDataSource](#6-시장-데이터-연결)의 약속 안이다.
- 가격과 거래량은 응답 문자열을 그대로 `Decimal`로 바꾼다. `float`를 거치지 않는다. 숫자가 아니거나, 거래량이 0이 아닌데 봉 규칙(`low ≤ open, close ≤ high` 등)을 어기면 `MarketDataError`다.
- 같은 시각의 봉이 두 번 오면 값이 같을 때 하나만 두고, 다르면 `MarketDataError`다. 범위 밖 봉은 버리고 시각 순서로 돌려준다.

#### 6.1.7 종목 목록

- 한국투자증권 종목 마스터 파일에서 읽는다. API가 아니라 파일이고 키와 토큰이 필요 없다([국내 주식 시세 API의 호출 한도와 토큰](../../../reference/api/kis/국내주식시세.md#호출-한도와-토큰)).
  - 코스피: `https://new.real.download.dws.co.kr/common/master/kospi_code.mst.zip`, 압축 안의 `kospi_code.mst`
  - 코스닥: `https://new.real.download.dws.co.kr/common/master/kosdaq_code.mst.zip`, 압축 안의 `kosdaq_code.mst`
- 형식은 공식 예제(`koreainvestment/open-trading-api` 커밋 f098dc7의 `stocks_info/kis_kospi_code_mst.py`, `stocks_info/kis_kosdaq_code_mst.py`)를 따른다. 이 예제는 참고 자료 폴더에 없다. 넣는 것은 리드의 일이다.
  - 파일은 CP949이고 한 줄이 한 종목이다. 줄바꿈을 뺀 줄의 끝 고정 길이 부분(코스피 227자, 코스닥 221자)과 그 앞부분으로 나눈다.
  - 앞부분: `[0:9]` 단축 코드(오른쪽 공백 제거), `[9:21]` 표준 코드, `[21:]` 한글 이름(앞뒤 공백 제거).
  - 끝부분에서 쓰는 칸(끝부분 첫 글자가 0):

| 칸 | 코스피 | 코스닥 |
| --- | --- | --- |
| 증권 그룹 코드 | `[0:2]` | `[0:2]` |
| 지수 구성 | `[18:19]` KOSPI200 섹터 업종 | `[35:36]` KOSDAQ150 지수 여부 |
| 매매 수량 단위 | `[50:55]` | `[45:50]` |

- 그룹 코드 `ST`(주권)는 `STOCK`, `EF`(ETF)는 `ETF`로 낸다. 그 밖의 그룹(ETN `EN`, ELW `EW`, 리츠 `RT`, 외국 주권 `FS`, 주식예탁증서 `DR` 등)은 내지 않는다. 코드의 뜻은 주식기본조회의 증권그룹ID코드를 따른다([전체문서 발췌의 주식기본조회](../../../reference/api/kis/전체문서_국내주식시세발췌.md#주식기본조회)).
- `InstrumentInfo`는 이름이 한글 이름, `lot_size`가 매매 수량 단위(비었거나 0이면 1), `exchange`가 `KOSPI`나 `KOSDAQ`이다.
- `get_instrument`는 같은 목록에서 종목 코드로 찾고, 없으면 `InstrumentNotFoundError`다.
- 부를 때마다 새로 받는다. 파일을 받지 못하거나(HTTP 상태가 200이 아님 포함) 압축이나 줄 형식이 틀리면 `MarketDataError`다. 받기와 압축 검사는 [6.1.13](#6113-마스터-파일-원본)과 같다.

#### 6.1.8 지수 구성 종목

- [KisIndex](../../../src/roboframework/marketdata/kis.py#KisIndex)는 `KOSPI200`, `KOSDAQ150`이다.
- [KisMarketDataSource.list_index_members](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.list_index_members)`(index: KisIndex) -> tuple[InstrumentInfo, ...]`는 지수 구성 종목을 종목 코드 순서로 돌려준다. `KisIndex`가 아니면 `TypeError`다.
  - `KOSPI200`: 코스피 마스터의 KOSPI200 섹터 업종 칸이 비지 않고 `0`이 아닌 종목.
  - `KOSDAQ150`: 코스닥 마스터의 KOSDAQ150 지수 여부 칸이 `Y`인 종목.
  - 마스터 파일은 받은 날의 구성만 담는다. 과거의 편입·편출 이력은 알 수 없다. 처음 1년을 받을 종목(공유 요약 R10)은 받는 날의 구성으로 정한다.

#### 6.1.9 일봉과 락 구분·분할 비율

[KisMarketDataSource.get_daily_records](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_daily_records)`(instrument: Instrument, start: datetime, end: datetime) -> tuple[KisDailyRecord, ...]`는 수정주가 일봉과 그날의 락 구분, 분할 비율을 날짜 순서로 함께 준다. 수집기가 수정주가를 저장할 때는 `get_bars`를 부르지 않고 이 메서드만 부른다. 같은 API를 두 번 부르지 않게 하기 위해서다. 요청 인자와 나눠 부르기는 [6.1.5](#615-일봉수정주가)와 같고, 호출 횟수도 같은 범위의 `get_bars`와 같다.

- 범위와 입력 검사는 `get_bars`에 `DAY`를 준 것과 같다. 그날 0시가 `start` 이상 `end` 미만인 날만 준다.
- [KisDailyRecord](../../../src/roboframework/marketdata/kis.py#KisDailyRecord)는 하루의 기록이다. 만들 때 값을 검사한다.

| 필드 | 타입 | 뜻 |
| --- | --- | --- |
| `day` | `date` | 영업일자(`stck_bsop_date`) |
| `bar` | `Bar \| None` | 그날의 수정주가 일봉. `get_bars`가 주는 봉과 같다. 체결이 없던 날([6.1.6](#616-봉-응답의-공통-규칙))은 `None`이다. 있으면 일봉이고 날짜가 `day`여야 한다. |
| `ex_code` | `str \| None` | 락 구분 코드(두 자리 숫자). 응답이 `00`이거나 비었으면 `None` |
| `split_rate` | `Decimal \| None` | 분할 비율(기준가 ÷ 전일 종가). 0보다 크다. 응답의 백분율을 바꾼 값이다. 응답이 0이거나 비었으면 `None` |
| `adjusted` | `bool` | 봉이 수정주가면 참(기본값), 원주가면 거짓. `get_daily_records`는 참, `get_raw_daily_records`는 거짓을 준다. `bool`이 아니면 `TypeError` |

- 체결이 없던 날도 기록을 준다. 거래가 멈춘 날에 권리 변동이 있으면 봉만으로는 알 수 없기 때문이다.
- 락 구분 코드: `01` 권리락, `02` 배당락, `03` 분배락, `04` 권배락, `05` 중간(분기)배당락, `06` 권리중간배당락, `07` 권리분기배당락([전체문서 발췌의 필드 표](../../../reference/api/kis/전체문서_국내주식시세발췌.md)). 문서에 없는 두 자리 코드도 그대로 준다. 새 코드 하나 때문에 시세를 받지 못하는 일이 없게 하기 위해서다. 두 자리 숫자가 아니면 `MarketDataError`다.
- 분할 비율: 문서에는 `prtt_rate`가 "기준가/전일 종가"로 적혀 있지만, 실제 값은 기준가가 바뀐 백분율 `(기준가 ÷ 전일 종가 − 1) × 100`으로 온다. 그래서 `1 + 값 ÷ 100`으로 바꿔 `split_rate`에 "기준가 ÷ 전일 종가"인 비율을 담는다. `-0.17`은 0.9983, `-74.93`은 0.2507이다.
  - 응답의 0은 기준가가 바뀌지 않았다는 뜻이라 `None`으로 준다.
  - `Decimal`로 정확히 계산한다. 저장 열이 decimal(20, 10)이므로 백분율은 소수 8자리까지, 크기는 10의 11제곱 미만만 받는다.
  - 숫자가 아니거나, 위 범위를 벗어나거나, 바꾼 비율이 0 이하이면(백분율이 -100 이하) 종류가 `MALFORMED`인 `MarketDataError`다.
- 두 필드가 응답 행에 아예 없으면 `MarketDataError`다. `get_bars`는 두 필드를 읽지 않으므로 영향이 없다.
- 같은 날이 두 번 오면 기록이 같을 때 하나만 두고, 다르면 `MarketDataError`다.
- **원주가**(I65): [KisMarketDataSource.get_raw_daily_records](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_raw_daily_records)`(instrument, start, end) -> tuple[KisDailyRecord, ...]`는 같은 API(`FHKST03010100`)를 `FID_ORG_ADJ_PRC=1`(원주가, [전체문서 발췌의 요청 표](../../../reference/api/kis/전체문서_국내주식시세발췌.md))로 불러 액면분할·병합으로 보정하지 않은 그날의 가격을 준다. 그 밖의 요청 인자, 100일 창으로 나눠 부르기, 입력 검사, 날짜 범위, 체결 없는 날, 락 구분·분할 비율 읽기, 같은 날 두 번, 오류는 `get_daily_records`와 같고 기록의 `adjusted`만 거짓이다. 2016~2019년처럼 KRX가 원주가를 주지 않는 기간의 종목 원주가를 채우는 데 쓴다([과거 시세 출처 조사](../../../reference/research/과거시세출처.md)). `get_daily_records`의 동작은 그대로다.
- 실제 응답으로 확인한 것([실제 응답 확인](../../../reference/api/kis/실제응답확인.md)):
  - `00`은 락이 없다는 뜻이고, `02`(배당락)는 배당락 날에 온다.
  - **액면분할은 이 두 필드에 나오지 않을 수 있다.** 카카오의 5:1 액면분할(2021-04-15) 앞뒤로 락 구분은 모두 `00`, 분할 비율은 모두 `0.00`이었다. 그래서 분할을 알아내거나 수정주가를 다시 받을 종목을 찾는 데 이 두 필드만 쓰면 안 된다. 상장주식수의 변화([6.2.2](#622-요청과-응답)의 `listed_shares`)와, 다시 받은 수정주가가 저장한 값과 다른지를 함께 본다.
  - 원주가와 수정주가의 비율도 주식 수 비율과 정확히 같지 않다(카카오는 4.982배, 상장주식수는 5배). 보유 수량은 이 비율이 아니라 상장주식수로 맞춘다.
  - 분할 비율이 0이 아닌 응답은 락이 있는 날에만 왔고 모두 음수였다(14종목의 2020-01-02~2026-12-15에서 70개). KODEX 200의 분배락 2020-01-30은 `-0.17`, 에코프로비엠의 권리락 2022-06-27은 `-74.93`이다. 현금 배당락(`02`, `05`)은 대부분 `0.00`이지만 값이 있는 날도 있다.
- 분할 비율의 뜻은 이 응답들로 짐작한 것이고 공식 설명과 다르다. 이 값으로 가격을 보정하지 않는다.

#### 6.1.10 증권그룹

[KisMarketDataSource.get_security_group](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_security_group)`(instrument: Instrument) -> str`은 종목의 증권그룹 두 글자 코드를 준다. 원주가 일봉에는 리츠나 인프라펀드를 주식과 가를 필드가 없어([6.2.4](#624-확인한-것과-남은-추정)), 백테스트가 이 값으로 주식만 남긴다.

- 주식기본조회(CTPF1002R, `GET /uapi/domestic-stock/v1/quotations/search-stock-info`)를 인자 `PRDT_TYPE_CD=300`, `PDNO=<종목 코드>`로 한 번 부르고 `output.scty_grp_id_cd`를 돌려준다.
- 코드는 응답 그대로다: `ST` 주권, `EF` ETF, `RT` 부동산투자회사(리츠), `IF` 사회간접자본투융자회사(인프라펀드), `MF` 투자회사 등([전체문서 발췌의 주식기본조회](../../../reference/api/kis/전체문서_국내주식시세발췌.md#주식기본조회)). 문서에 없는 두 글자 코드도 그대로 준다. 상장폐지된 종목도 된다.
- **상장 종목만 묻는다.** 상장된 적이 없는 회사의 코드도 `ST`로 올 수 있다(`999999`로 확인, [실제 응답 확인](../../../reference/api/kis/실제응답확인.md)). 그래서 `ST`가 왔다는 것만으로 상장 주식이라고 판단할 수 없다. 이 메서드는 상장 여부를 확인하지 않으므로, 부르는 쪽이 원주가 일봉([6.2](#62-공공데이터포털-일봉원주가))처럼 상장 종목만 있는 자료에 나온 종목을 묻는다.
- 실전만 된다(모의투자 미지원). 모의 환경, 국내가 아닌 종목, 주식과 ETF가 아닌 종목은 HTTP를 부르기 전에 `UnsupportedRequestError`다. `Instrument`가 아니면 `TypeError`다.
- 코드를 주지 못하는 경우는 모두 예외다.

| 경우 | 종류 |
| --- | --- |
| 없는 종목 코드나 틀린 상품번호(`KIER2620`) | `INSTRUMENT`(`KisApiError`) |
| 증권그룹이 빈 문자열 | `INSTRUMENT`. 그 종목만 값이 없는 것으로 본다. 모든 종목이 그렇다면 수집기가 같은 이유의 연속 실패로 멈춘다. |
| `output`이나 필드가 없음, 영문 대문자 두 글자가 아님 | `MALFORMED` |

#### 6.1.11 지수 일별 종가

[KisMarketDataSource.get_index_closes](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_index_closes)`(index: KisIndexSeries, start: date, end: date) -> dict[date, Decimal]`은 `start`부터 `end`까지(양 끝 포함) 지수 하나의 일별 종가를 날짜 순서로 준다. 거래일만 있다. 장세 지표(M2-T11, 사용자 결정 E580)가 KOSPI200 종가로 추세·변동성을 계산하고 KOSPI 종합 종가는 수집기가 쓴다.

- [KisIndexSeries](../../../src/roboframework/marketdata/kis.py#KisIndexSeries)는 종가를 받을 수 있는 지수다. `code` 속성이 업종 코드다. 구성 종목을 고르는 [KisIndex](#618-지수-구성-종목)와 따로 둔다. KOSPI 종합은 마스터 파일의 구성 종목 표시가 없고, KOSDAQ150의 업종 코드는 확인하지 않았기 때문이다.

| 값 | 지수 | 업종 코드 | 근거 |
| --- | --- | --- | --- |
| `KOSPI` | KOSPI 종합 | `0001` | 실전 키로 부른 결과([실제 응답 확인](../../../reference/api/kis/실제응답확인.md)) |
| `KOSPI200` | 코스피200 | `2001` | 한국투자증권 공식 예제의 업종 코드 설명 `0000:전체, 0001:거래소, 1001:코스닥, 2001:코스피200`([open-trading-api `market_cap.py`](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/market_cap/market_cap.py)). 실전 키로 불러 2020-01-02 290.35, 01-03 290.74, 01-06 288.43을 받았고 응답 모양이 KOSPI 종합과 같다([실제 응답 확인](../../../reference/api/kis/실제응답확인.md)). |

- 같은 꼴의 바로 가기 둘을 둔다. [get_kospi_closes](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_kospi_closes)`(start, end)`는 `get_index_closes(KisIndexSeries.KOSPI, start, end)`이고 [get_kospi200_closes](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_kospi200_closes)`(start, end)`는 `get_index_closes(KisIndexSeries.KOSPI200, start, end)`다. 지수마다 메서드를 늘리지 않고 인자로 고르게 하되, 이미 `get_kospi_closes(start, end)`를 쓰는 수집기와 `(start, end)`만 받는 부르는 쪽이 그대로 쓰게 하기 위해서다.
- 국내주식업종기간별시세(FHKUP03500100, `GET /uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice`)를 인자 `FID_COND_MRKT_DIV_CODE=U`, `FID_INPUT_ISCD=<업종 코드>`, `FID_INPUT_DATE_1`, `FID_INPUT_DATE_2`, `FID_PERIOD_DIV_CODE=D`로 부르고 `output2`의 `stck_bsop_date`와 `bstp_nmix_prpr`을 쓴다. 두 지수가 같은 조회와 같은 응답 필드를 쓴다.
- 나눠 부르기: 한 번에 최근 것부터 50건까지만 온다. 그래서 기간을 달력 50일씩 나눠 오랜 창부터 부른다. 50일 안의 거래일은 50일을 넘을 수 없으므로 응답이 잘리지 않는다. 1년은 8번이다.
- 종가는 응답 문자열을 그대로 `Decimal`로 바꾼다. `float`를 거치지 않는다.
- 거래일만: 영업일자가 빈 행과 기간 밖의 행은 버린다. 휴장일은 응답에 없으므로 결과에도 없다. 거래일이 없는 기간은 빈 딕셔너리다. `output2`가 없거나 배열이 아님, 숫자가 아니거나 0 이하인 종가, 같은 날의 다른 종가는 `MALFORMED`다. 예외 메시지에 지수 이름이 들어간다.
- 장이 끝난 날까지만 부름: 장이 열려 있는 날을 넣으면 그때의 지수가 종가 자리에 올 수 있다. 이 메서드는 지금 시각을 보지 않으므로 부르는 쪽이 장이 끝난 날까지만 요청한다.
- 실전만 된다. 모의 환경은 HTTP를 부르기 전에 `UnsupportedRequestError`다. `index`가 `KisIndexSeries`가 아니면 `TypeError`, `start`와 `end`가 `date`가 아니거나 `datetime`이면 `TypeError`, `start`가 `end`보다 늦으면 `ValueError`다. 모두 HTTP를 부르기 전이다.

#### 6.1.12 CD 91일 금리

[KisMarketDataSource.get_cd91_rates](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_cd91_rates)`(start: date, end: date) -> dict[date, Decimal]`은 `start`부터 `end`까지(양 끝 포함) CD 91일 금리를 날짜 순서로 준다. 값은 연이율(%)이다(예: `3.4200`). 무위험 수익률로 쓴다. 값이 있는 날만 있으므로 주식의 거래일과 다를 수 있다.

- 해외주식 종목/지수/환율기간별시세(FHKST03030100, `GET /uapi/overseas-price/v1/quotations/inquire-daily-chartprice`)를 인자 `FID_COND_MRKT_DIV_CODE=I`, `FID_INPUT_ISCD=Y0112`, `FID_INPUT_DATE_1`, `FID_INPUT_DATE_2`, `FID_PERIOD_DIV_CODE=D`로 부르고 `output2`의 `stck_bsop_date`와 `ovrs_nmix_prpr`을 쓴다. 해외주식 API이지만 국내 금리도 준다. 코드 `Y0112`는 공식 문서에 없고 응답의 이름으로 찾은 것이다([실제 응답 확인](../../../reference/api/kis/실제응답확인.md)).
- 이름 확인: 공식 문서에 없는 코드라 뜻이 바뀌어도 알 수 없다. 그래서 응답마다 `output1.hts_kor_isnm`이 `C D (91일)`인지 본다(공백 차이는 무시). 다른 이름이면 `MALFORMED`다. 이름이 없거나 비었으면 자료가 있는 행이 하나도 없을 때만 빈 결과로 보고, 행이 있으면 `MALFORMED`다.
- 나눠 부르기: 한 번에 오는 건수의 한도를 모르고, 62건이 한 번에 온 것만 확인했다. 그래서 기간을 달력 60일씩 나눠 오랜 창부터 부른다. 60일 안의 값은 60건을 넘을 수 없으므로 확인한 건수 안이다. 1년은 7번이다.
- 금리는 응답 문자열을 그대로 `Decimal`로 바꾼다. 0과 음수도 올바른 값으로 준다. 빈 값이나 숫자가 아닌 값은 `MALFORMED`다.
- 그 밖(빈 행과 기간 밖의 행, `output2`가 없음, 같은 날의 다른 값, 입력 검사)은 [6.1.11](#6111-지수-일별-종가)과 같다. 실전에서만 확인했으므로 모의 환경은 `UnsupportedRequestError`다. 오늘 값은 아직 정해지지 않았을 수 있으므로 부르는 쪽은 끝난 날까지만 요청한다.

#### 6.1.13 마스터 파일 원본

테마와 업종 분류는 지난 날의 것을 다시 받을 수 없다. 그래서 수집기가 날마다 원본을 그대로 저장하도록 서버가 준 바이트를 준다.

- [KisMasterFile](../../../src/roboframework/marketdata/kis.py#KisMasterFile)은 받을 수 있는 파일이다. 값은 압축 안의 파일 이름이고, 주소는 `https://new.real.download.dws.co.kr/common/master/<값>.zip`이다.

| 이름 | 값 | 내용 |
| --- | --- | --- |
| `THEME` | `theme_code.mst` | 테마와 그 종목 |
| `SECTOR` | `idxcode.mst` | 업종 코드와 이름 |
| `KOSPI` | `kospi_code.mst` | 코스피 종목([6.1.7](#617-종목-목록)) |
| `KOSDAQ` | `kosdaq_code.mst` | 코스닥 종목([6.1.7](#617-종목-목록)) |

- [KisMarketDataSource.download_master](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.download_master)`(file: KisMasterFile) -> bytes`는 서버가 준 압축 파일의 바이트를 그대로 돌려준다. 풀거나 다시 압축하지 않는다. 키와 토큰을 쓰지 않으며, 환경(실전·모의)과 관계없이 같다. 부를 때마다 새로 받고 다시 시도하지 않는다. `KisMasterFile`이 아니면 `TypeError`다.
- 돌려주기 전에 압축을 풀어 본다. 깨졌거나(체크섬 포함), 암호나 모르는 압축 방식이거나, 안에 그 이름의 파일이 없거나, 파일이 비었으면(공백과 줄바꿈뿐인 것 포함) 종류가 `MALFORMED`다. 되살릴 수 없는 날의 원본이 깨진 채 저장되지 않게 하기 위해서다. 줄 형식은 검사하지 않는다. 형식이 바뀌어도 원본은 남겨야 하기 때문이다.
- 받지 못했을 때의 종류는 [6.3](#63-에러-종류)의 마스터 파일 규칙을 따른다.
- 테마와 업종 파일의 주소와 이름은 공식 예제 [theme_code.py](https://github.com/koreainvestment/open-trading-api/blob/main/stocks_info/theme_code.py), [sector_code.py](https://github.com/koreainvestment/open-trading-api/blob/main/stocks_info/sector_code.py)에서 확인했다(2026-12-17). 실제로 받아 보지는 못했다.

#### 6.1.14 ETF 구성 종목

[KisMarketDataSource.get_etf_components](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_etf_components)`(instrument: Instrument) -> EtfComponents`는 국내 상장 ETF가 지금 담은 종목과 비중을 준다. 테마 ETF가 담은 종목으로 테마를 만드는 데 쓴다. 날짜를 고를 수 없고 지난 날의 구성은 다시 받을 수 없으므로, 부르는 쪽이 받은 시각과 함께 쌓는다.

- ETF 구성종목시세(FHKST121600C0, `GET /uapi/etfetn/v1/quotations/inquire-component-stock-price`)를 인자 `FID_COND_MRKT_DIV_CODE=J`, `FID_INPUT_ISCD=<종목 코드>`, `FID_COND_SCR_DIV_CODE=11216`으로 한 번 부른다. 연속 조회가 없는 API다.
- [EtfComponent](../../../src/roboframework/marketdata/kis.py#EtfComponent)는 담은 종목 하나다. 만들 때 값을 검사한다.

| 필드 | 타입 | 응답 항목 | 뜻 |
| --- | --- | --- | --- |
| `symbol` | `str` | `output2`의 `stck_shrn_iscd` | 종목 코드 |
| `name` | `str` | `output2`의 `hts_kor_isnm` | 한글 이름 |
| `weight` | `Decimal` | `output2`의 `etf_cnfg_issu_rlim`(%) | 공급원이 준 비중, 0 이상 1 이하. 응답의 백분율을 100으로 나눈 값이다. **ETF 전체에서 차지하는 비중이 아닐 수 있다.** 해외 종목이 섞인 ETF는 국내 종목만 오고, 비중은 국내 종목끼리 100%로 맞춘 값이다. |

- [EtfComponents](../../../src/roboframework/marketdata/kis.py#EtfComponents)는 받은 구성 전체다. 받은 목록이 전부가 아닐 수 있으므로 다음 값으로 빠진 정도를 알린다.

| 이름 | 타입 | 뜻 |
| --- | --- | --- |
| `component_count` | `int` | 공급원이 말한 구성 종목 수(`output1`의 `etf_cnfg_issu_cnt`) |
| `components` | `tuple[EtfComponent, ...]` | 받은 종목. 비중이 큰 순서이고 비중이 같으면 종목 코드 순서다. 같은 종목은 한 번만 있다. |
| `components_withheld` | `bool` 속성 | 목록이 비었으면 참. 담은 것이 없다는 뜻이 아니라 **구성을 알 수 없다**는 뜻이다. |
| `missing_count` | `int` 속성 | `component_count`에서 받은 개수를 뺀 수. 음수면 0이다. |
| `weight_sum` | `Decimal` 속성 | 받은 종목의 비중 합. 1보다 작으면 목록에 없는 몫이 있다. **1이어도 다 받았다는 뜻이 아니다.** 해외 종목이 섞인 ETF도 1이 되므로 `missing_count`를 함께 본다. |

- 실제 응답으로 확인한 것(2026-12-17, 리드, 일부는 [테마 공급원 조사](../../../reference/research/테마공급원.md)에 있다):
  - **비중이 큰 30종목까지만 온다.** KODEX 200은 201개 가운데 30개이고 비중 합은 82.12%다. 30은 관찰한 값이므로 코드로 막지 않는다. 더 오면 온 대로 준다.
  - **해외 주식을 담은 국내 ETF는 구성 종목 수만 오고 목록이 빈다.** TIGER 미국필라델피아반도체나스닥은 수가 31이고 목록이 0개다. 오류가 아니라 `components_withheld`가 참인 정상 값으로 준다.
  - **해외와 국내 종목을 함께 담은 ETF는 국내 종목만 오고, 비중은 국내 종목끼리 100%로 맞춘 값이다.** TIGER 구글밸류체인은 수가 21인데 목록은 삼성전자 하나이고 비중이 100%다. `missing_count`는 20, `weight_sum`은 1이다.
  - 국내 상장 ETF 1,201개(레버리지, 채권, 선물 포함)를 모두 불렀을 때 오류, 음수 비중, 100%를 넘는 비중이 없었고 목록은 많아야 30개였다.
  - 30개보다 적게 담은 ETF도 수와 목록이 다를 수 있다. KODEX 반도체는 수가 22이고 목록이 21개(99.96%)다. 하나는 현금으로 보인다(추정). 그래서 수와 목록이 달라도 오류로 보지 않는다.
- 확인하지 못한 것: 상장되지 않은 코드의 응답. 수가 0이고 목록이 빈 응답도 정상 값으로 주며 `components_withheld`가 참이다. 이것만으로 그 ETF가 없는지 구성을 주지 않는지 가를 수 없다.
- 종목 코드가 빈 행은 종목에 이을 수 없으므로 건너뛴다. 빠진 것은 `missing_count`에 드러난다. 같은 종목이 같은 값으로 두 번 오면 하나만 둔다.
- 형식이 다르면 `MALFORMED`다: `output1`이나 `output2`가 없음, 종목 수가 0 이상의 정수가 아님, 항목이 없음, 이름이 빔, 비중이 숫자가 아니거나 0~100% 밖, 같은 종목의 다른 값. 다른 실패의 종류는 다른 조회와 같다([6.3](#63-에러-종류)).
- 실전만 된다(모의투자 미지원). 모의 환경, 국내가 아닌 종목, ETF가 아닌 종목은 HTTP를 부르기 전에 `UnsupportedRequestError`다. `Instrument`가 아니면 `TypeError`다.

#### 6.1.15 거래정지와 가격 제한폭

[KisMarketDataSource.get_trading_status](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_trading_status)`(instrument: Instrument) -> KisTradingStatus`는 종목 하나가 지금 거래정지인지와 그날의 상한가·하한가를 준다. 장중 감시가 거래정지와 하한가를 가격으로 어림하지 않게 하려는 것이다(E984).

- 시세 조회 두 번이다. 주문·계좌 API는 부르지 않으며 시세 조회 키(`KisMarketDataSource`의 키)로만 부른다.
  1. 주식기본조회(CTPF1002R, `GET /uapi/domestic-stock/v1/quotations/search-stock-info`, `PRDT_TYPE_CD=300`, `PDNO=<종목 코드>`)의 `output.tr_stop_yn`(거래정지여부).
  2. 국내주식기간별시세(FHKST03010100, `GET /uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice`, `FID_COND_MRKT_DIV_CODE=J`, 날짜는 오늘 한국 날짜의 7일 전부터 오늘까지, `FID_PERIOD_DIV_CODE=D`, `FID_ORG_ADJ_PRC=0`)의 `output1`(한 개)에서 `stck_mxpr`(상한가), `stck_llam`(하한가), `stck_prdy_clpr`(전일 종가), `prdy_vrss_sign`(전일 대비 부호). `output2`의 일봉은 쓰지 않는다.
- 실전만 된다(주식기본조회가 모의투자 미지원). 모의 환경, 국내가 아닌 종목, 주식과 ETF가 아닌 종목은 HTTP를 부르기 전에 `UnsupportedRequestError`, `Instrument`가 아니면 `TypeError`다.
- [KisTradingStatus](../../../src/roboframework/marketdata/kis.py#KisTradingStatus)(얼린 데이터클래스):

| 필드 | 타입 | 값 |
| --- | --- | --- |
| `symbol` | `str` | 종목 코드 |
| `checked_at` | `datetime` | 조회를 시작한 시각(시계, 시간대 있음) |
| `halted` | `bool \| None` | `tr_stop_yn`이 `Y`면 참, `N`이면 거짓, 비었거나 다른 값이면 `None`(모름) |
| `upper_limit` | `Decimal \| None` | `stck_mxpr`. 비었거나 0이면 `None` |
| `lower_limit` | `Decimal \| None` | `stck_llam`. 비었거나 0이면 `None` |
| `previous_close` | `Decimal \| None` | `stck_prdy_clpr`. 비었거나 0이면 `None` |
| `change_sign` | `KisChangeSign \| None` | `prdy_vrss_sign`([6.4.5](#645-돌려주는-값)와 같은 값). 비었거나 모르면 `None` |

- 실패: `output`이나 `output1`이 객체가 아니면 `MALFORMED`, 가격 칸이 숫자 글이 아니거나 음수면 `MALFORMED`다. 없는 종목 코드 등 응답 오류와 HTTP 실패는 다른 조회와 같다([6.3](#63-에러-종류)). 두 조회 가운데 하나라도 실패하면 값을 반만 주지 않고 예외를 낸다. 읽기만 하므로 부르는 쪽이 다시 불러도 된다.
- 확인한 것(전체문서 xlsx의 주식기본조회, 국내주식기간별시세 시트): 주소, 거래 ID, 인자, 필드 이름과 뜻, 주식기본조회는 모의투자 미지원, 기간별시세 `output1`은 한 개(single).
- 짐작한 것(리드가 실제 응답으로 확인할 것): `tr_stop_yn`이 그날 장중의 정지를 바로 반영하는지(정지 지정일의 장중에 `Y`가 되는지, 아니면 다음 날부터인지). `output1`의 상한가·하한가가 조회 날짜와 상관없이 지금 거래일의 값인지, 장 시작 전에는 전날 값인지 그날 값인지. 휴장일에도 `output1`이 오는지.

#### 6.1.16 배당일정

[KisMarketDataSource.get_dividends](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_dividends)`(instrument: Instrument, start: date, end: date) -> tuple[KisDividend, ...]`는 주식이나 ETF 하나의 기준일이 `start`부터 `end`까지(양 끝 포함)인 배당과 분배금을 준다. 배당을 수익률에 넣을지는 사용자가 정한다. 그 전에 자료를 미리 받아 두려고 만든 것이다(I42, `reference/research/배당조사.md`). 읽기와 검사는 [kis_dividends](../../../src/roboframework/marketdata/kis_dividends.py)에 있다.

- **부르는 것**: 예탁원정보(배당일정)(HHKDB669102C0, `GET /uapi/domestic-stock/v1/ksdinfo/dividend`) 하나다. 인자는 `CTS` 빈칸, `GB1=0`(배당 전체), `F_DT`, `T_DT`(`YYYYMMDD`), `SHT_CD=<종목 코드>`, `HIGH_GB` 빈칸이다. 시세·종목 정보 조회만 부르고 주문·계좌 API는 부르지 않는다. 토큰, 호출 간격, 한도 초과의 다시 부르기는 [KisSession](#612-http와-호출-간격)이 맡는다.
- **실전만 된다**(모의투자 미지원). 모의 환경, 국내가 아닌 종목, 주식과 ETF가 아닌 종목은 HTTP를 부르기 전에 `UnsupportedRequestError`다. `Instrument`나 `date`가 아니면 `TypeError`, `start > end`면 `ValueError`다.
- **ETF의 분배금**: 같은 조회로 온다(069500의 2026-10-30 기준 136원, 지급 2026-11-03, 액면가 0). 액면가 0도 그대로 `0`으로 돌려준다. 채권 ETF(예: 0000Y0)는 102,849원처럼 주식 배당보다 훨씬 큰 금액이 오는데, 손대지 않고 그대로 돌려준다. 쓰는 쪽이 금액의 크기로 이상을 짐작하지 않는다.
- **우선주**: 우선주 코드(예: 005935)로 물으면 우선주 줄이 그 코드로 온다.
- **폐지된 종목**: 종목 코드로 그대로 받는다. 마스터 파일에 없어도 된다(리드가 2026-12-26에 메리츠화재 000060, 옛 우리은행 000030으로 확인).
- **잘린 답**: 한 번에 많아야 100줄이 오고, 더 있으면 응답 머리의 `tr_cont`가 `F`나 `M`이다(끝은 `E`). `F`나 `M`이면 잘린 답이다. 줄이 100개 이상이고 `tr_cont`가 `E`가 아니면(빈칸, `D`) 그것도 잘린 답으로 본다. 실제로 100줄에 `tr_cont`가 빈칸인 답이 한 번 왔기 때문이다. 100줄보다 적으면 빈칸과 `D`도 끝으로 본다. 응답에 이어 받을 `cts` 값이 없고 이어 받는 방법이 문서로 확인되지 않는다. 그래서 이어 받지 않고 기간을 반으로 나눠 다시 받는다. 하루짜리 기간도 잘리면 `MALFORMED`다. 모르는 `tr_cont` 값도 `MALFORMED`다. 잘린 답을 다 받은 것으로 하지 않는다. 종목을 주고 부르면 보통 한 번에 끝난다. 종목을 비우면 12월 31일 하루도 100줄에서 잘리므로 이 함수는 늘 종목을 주고 부른다.
- **돌려주는 값** [KisDividend](../../../src/roboframework/marketdata/kis_dividends.py#KisDividend)(얼린 데이터클래스). 기준일, 종류(없으면 앞), 주식 종류의 원래 글 차례로 돌려준다(같으면 받은 차례). 물은 기간(나눠 받았으면 그 기간) 밖의 기준일인 줄은 `MALFORMED`다. 나눠 받는 기간은 서로 겹치지 않으므로 같은 줄이 두 기간에서 두 번 올 수 없다. 그래서 똑같은 줄이 오면 말없이 합치지 않고 받은 대로 모두 돌려주며 경고 로그를 남긴다(리드가 본 실제 답 10,341줄에는 똑같은 줄도, 기간 밖의 줄도 없었다):

| 필드 | 타입 | 값 |
| --- | --- | --- |
| `symbol` | `str` | 종목 코드(`sht_cd`). 물은 종목과 다르면 `MALFORMED` |
| `name` | `str` | 종목명(`isin_name`) |
| `record_date` | `date` | 기준일(`record_date`). 꼭 있어야 한다 |
| `kind` | [KisDividendKind](../../../src/roboframework/marketdata/kis_dividends.py#KisDividendKind)` \| None` | `divi_kind`: `결산`, `분기`, `반기`, `중간`. **빈칸은 `None`(종류 없음)**이다. ETF·리츠·펀드의 분배금에 많다(069500, 251600 등). `중간`은 실제 호출에서 한 번도 오지 않았지만 받아 둔다 |
| `share_kind` | [KisShareKind](../../../src/roboframework/marketdata/kis_dividends.py#KisShareKind)` \| None` | `stk_kind`: `보통`은 `COMMON`, `우선`과 `2우선`~`10우선`은 `PREFERRED`(끝에 `주`가 붙어도 같다). 빈칸은 `None` |
| `share_kind_text` | `str` | `stk_kind`의 원래 글(앞뒤 공백을 뗌). `2우선`처럼 몇째 우선주인지는 여기서 본다. 빈칸은 `""` |
| `cash_per_share` | `Decimal \| None` | 주당 현금배당금이나 분배금(`per_sto_divi_amt`, 원). 빈칸은 `None`. **`0`은 배당 없음만이 아니다**: 아직 정해지지 않은 배당도 `0`과 지급일 빈칸으로 온다(삼성전자·SK하이닉스·KB금융·현대차의 2026-12-31 결산). 지난 기준일의 배당 없음도 모양이 같다. 그때의 주식 수 기준이라 액면분할 뒤의 수정주가와 쓰려면 분할을 맞춰야 한다 |
| `cash_rate_percent` | `Decimal \| None` | 현금배당률(`divi_rate`, %). 빈칸은 `None` |
| `face_value` | `Decimal \| None` | 액면가(`face_val`, 원). 앞의 0은 떼어 읽는다. ETF는 `0`이다. 빈칸은 `None` |
| `stock_rate_percent` | `Decimal \| None` | 주식배당률(`stk_divi_rate`, %). 빈칸은 `None` |
| `pay_date` | `date \| None` | 배당금지급일(`divi_pay_dt`). 빈칸은 `None` |
| `stock_pay_date` | `date \| None` | 주식배당지급일(`stk_div_pay_dt`). 빈칸은 `None` |
| `odd_pay_date` | `date \| None` | 단주대금 지급일(`odd_pay_dt`). 빈칸은 `None` |

- **배당 없음과 아직 정해지지 않음은 답만으로 가릴 수 없다.** 속성 `zero_or_undecided`는 금액이 `0`이나 빈칸이고, 현금 지급일이 없고, 주식배당이 없을 때(주식배당률이 없거나 0이고, 주식배당지급일과 단주대금 지급일이 없음) 참이다. 주식배당만 있는 줄(001210 금호전기 2017-12-31 주식배당 1%, 080010은 주식배당 22.06%에 단주대금 지급일만 있음. 실제 19줄)은 거짓이다. 이 줄을 배당 없음으로 단정하지 않는다. 언제부터 배당 없음으로 볼지(예: 기준일에서 몇 달 지나도 그대로면)는 쓰는 쪽이 기준일에서 지난 날로 정한다. 같은 기준일을 나중에 다시 받으면 금액이 바뀌어 있을 수 있다.
- **금액을 모르는 줄**: 속성 `amount_missing`은 금액이 `0`이나 빈칸인데 현금 지급일이 있을 때 참이다. 현금을 주었다는데 주당 금액이 없다는 뜻이므로 0원으로 읽지 않는다. 실제 347줄이 있었다.
  - 현금배당률이 0보다 큰 줄(139410 리츠: 금액 0, 배당률 7.52, 액면가 5,000)은 액면가 × 배당률 ÷ 100으로 메울 수 있으나, 메울지는 쓰는 쪽이 정한다. 이 함수는 메우지 않고 받은 값을 그대로 준다.
  - 배당률도 0이고 지급일만 있는 줄(083030)은 뜻을 모른다.

- **엄격히 읽음**: 모르는 모양은 말없이 버리지 않고 `MALFORMED`다.
  - 날짜는 `YYYYMMDD`, `YYYY/MM/DD`, `YYYY-MM-DD` 셋만 받는다. 실제로 기준일은 `20161231`, 지급일은 `2017/04/24`처럼 섞여 온다. 앞뒤 공백은 뗀다. 없는 날(`20230230`)과 다른 모양(`2017.04.24`, `00000000`)은 실패다.
  - 숫자는 앞뒤 공백을 뗀 뒤 `0`~`9`와 소수점 하나만 받는다. 쉼표, 부호, 지수는 실패이고, 음수도 실패다.
  - 빈칸이 아닌 모르는 배당 종류와 주식 종류(예: `특별`, `기타`, `1우선`, `11우선`)는 실패다. 줄이 객체가 아니거나 `output1`이 목록이 아니어도 실패다.
  - 위 표의 필드가 줄에 없거나 글이 아니면 실패다. 값이 `null`이면 빈칸으로 읽는다.
- **배당락일은 주지 않는다.** 답에 없다. 쓰는 쪽은 기준일의 앞 거래일로 셈하고, 일봉의 락 구분([6.1.9](#619-일봉과-락-구분분할-비율))으로 맞춰 본다.
- **확인한 것**: 전체문서 xlsx의 예탁원정보(배당일정) 시트(주소, 거래 ID, 인자, 필드, 모의투자 미지원, "tr_cont를 이용한 다음조회 불가 API"). 리드의 실제 호출로 본 것:
  - 2026-12-26 첫 호출: 2016년부터 오고 폐지 회사도 오는 것, 종목을 비우면 100줄과 `F`, 끝은 `E`, `cts` 값 없음, 섞인 날짜 모양.
  - 2026-12-26 두째 호출(2016~2027년 276번, 종목 125개): 아직 정해지지 않은 배당이 금액 `0`과 지급일 빈칸으로 옴. `stk_kind`는 `보통`, `우선`, `2우선`~`10우선`, 빈칸(코드 `000000`과 몇 종목). `divi_kind`는 결산·분기·반기와 빈칸(5,525줄, 거의 ETF·리츠·펀드), `중간`은 없음. ETF 분배금이 같은 조회로 옴(액면가 0, 채권 ETF는 큰 금액). 우선주 코드로 물으면 우선주 줄이 바르게 옴. 종목을 비우면 12월 31일 하루도 잘림.
- **짐작한 것**: 빈칸이 `""`인지 공백인지는 따로 보지 않았다(둘 다 빈칸으로 읽는다). 금액이 빈칸으로 오는 줄은 보지 못했다(오면 `None`으로 읽는다).

#### 6.1.17 투자자별 매매, 공매도, 신용 잔고, 대차 거래

시세 밖의 자료 넷을 종목 하나, 기간 하나로 받는 함수다(M10-T3, S72). 지금 통계량은 모두 시세와 거래량에서 나와, 전혀 다른 자료를 미리 모은다(`reference/research/새자료조사.md`). 저장과 수집 명령은 data가 맡는다. 읽기와 이어 받기는 [kis_flows](../../../src/roboframework/marketdata/kis_flows.py)에 있다.

| 함수 | 부르는 것(`/uapi/domestic-stock/v1/quotations/` 아래) | 한 번에 | 돌려주는 줄 |
| --- | --- | --- | --- |
| [get_investor_trades](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_investor_trades) | 종목별 투자자매매동향(일별) `FHPTJ04160001` `investor-trade-by-stock-daily`. `FID_COND_MRKT_DIV_CODE=J`, `FID_INPUT_ISCD`, `FID_INPUT_DATE_1`(끝날), `FID_ORG_ADJ_PRC`와 `FID_ETC_CLS_CODE`는 빈 글(리드가 실제로 부른 대로). 줄은 `output2` | 끝날에서 뒤로 30거래일 | [KisInvestorTrades](../../../src/roboframework/marketdata/kis_flows.py#KisInvestorTrades) |
| [get_short_sales](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_short_sales) | 국내주식 공매도 일별추이 `FHPST04830000` `daily-short-sale`. `FID_COND_MRKT_DIV_CODE=J`, `FID_INPUT_ISCD`, `FID_INPUT_DATE_1`(첫날), `FID_INPUT_DATE_2`(끝날). 줄은 `output2` | 끝에서 뒤로 100거래일 | [KisShortSale](../../../src/roboframework/marketdata/kis_flows.py#KisShortSale) |
| [get_credit_balances](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_credit_balances) | 국내주식 신용잔고 일별추이 `FHPST04760000` `daily-credit-balance`. `FID_COND_MRKT_DIV_CODE=J`, `FID_COND_SCR_DIV_CODE=20476`, `FID_INPUT_ISCD`, `FID_INPUT_DATE_1`(끝 결제일). 줄은 `output` | 끝 결제일에서 뒤로 30줄 | [KisCreditBalance](../../../src/roboframework/marketdata/kis_flows.py#KisCreditBalance) |
| [get_loan_trades](../../../src/roboframework/marketdata/kis.py#KisMarketDataSource.get_loan_trades) | 종목별 일별 대차거래추이 `HHPST074500C0` `daily-loan-trans`. `MRKT_DIV_CLS_CODE=3`(종목), `MKSC_SHRN_ISCD`, `START_DATE`, `END_DATE`, `CTS` 빈 글. 줄은 `output1`(전체문서의 응답 예는 `output2`라 적었으나 리드가 받은 실제 답은 `output1`) | 끝에서 뒤로 100거래일, 더 있으면 `tr_cont`가 `F` | [KisLoanTrade](../../../src/roboframework/marketdata/kis_flows.py#KisLoanTrade) |

- **부르는 모양**: `(instrument: Instrument, start: date, end: date, *, last_trading_day: date | None) -> tuple[…, ...]`. 기준일(신용은 매매일)이 `start`부터 `end`까지(양 끝 포함)인 줄을 날짜 차례로 준다.
- **실전 시세 조회만**: 넷 모두 모의투자 미지원이다. 모의 환경, 국내가 아닌 종목, 주식과 ETF가 아닌 종목은 HTTP를 부르기 전에 `UnsupportedRequestError`다. 주소는 모두 `quotations/` 아래의 시세 조회이고, 주문·계좌 주소를 부르는 길이 이 함수들에 없다. 토큰, 초당 호출 간격, 한도 초과의 다시 부르기는 지금의 [KisSession](#612-http와-호출-간격)이 맡는다. `Instrument`나 `date`가 아니면 `TypeError`, `start > end`면 `ValueError`다.
- **이어 받기**: 넷 모두 끝에서 뒤로 정해진 줄 수만 온다. 그래서 받은 줄 가운데 가장 이른 날(신용은 가장 이른 결제일)의 앞날을 새 끝으로 다시 부른다. 받은 줄의 가장 이른 날이 `start` 이하이거나, 받은 줄이 한 번에 오는 수(30, 100)보다 적거나(그 앞에는 자료가 없음, 대차는 `tr_cont`가 `F`·`M`이 아니고 100줄보다 적을 때), 줄이 없으면 그친다. 새 끝은 늘 앞의 끝보다 이르므로 끝나지 않는 일이 없다. 끝보다 늦은 날의 줄이 오면 `MALFORMED`다. 이어 받은 답끼리 겹친 날은 줄이 같으면 하나로 두고, 다르면 `MALFORMED`다(겹치거나 빠지지 않는다).
  - 신용의 첫 끝 결제일은 `end` + 31일이다. 결제일은 매매일의 두 거래일 뒤라, 10일로 두었을 때 `end`가 긴 연휴 바로 앞(2017-09-29 추석, 2025-10-02)이면 마지막 매매일이 소리 없이 빠졌다(평가에서 찾음). 31일이면 어떤 연휴가 끼어도 `end`의 매매일의 결제일보다 늦고, 한 번에 오는 30줄 안에 `end`의 매매일까지 온다(31일은 많아야 약 23거래일). `end`보다 늦은 매매일의 줄은 버린다. 앞날의 결제일을 주어도 되는지는 리드가 실제로 볼 것이다.
  - 꽉 찬 답(한 번에 오는 수)이 모두 날짜가 빈 줄이면 이어 받을 날을 모르므로, 그친다고 보지 않고 끝을 그 수만큼의 달력 날 앞으로 옮겨 다시 부른다. 달력의 날이 거래일보다 많으므로 빠지지 않고, 겹친 줄은 하나로 둔다. 새 끝이 `start`보다 이르면 그친다.
  - 칸이 없는 줄 `{}`이 든 답은 한 번에 오는 수보다 한 줄 적어도 꽉 찬 답으로 본다. 위의 실제 답이 3년을 물어도 100줄이 아니라 99줄이었으므로, 99줄을 "그 앞에는 자료가 없음"으로 보면 앞의 자료를 소리 없이 잃을 수 있다. 대신 상장 앞을 물으면 호출이 는다(공매도 1년에 많아야 4번쯤).
  - 휴장일과 자료가 없는 날은 줄이 오지 않는다. 그런 날에 줄을 만들지 않고 0으로 채우지 않는다. 날짜를 차례로 세어 빠진 것으로 보지 않는다. 그치는 조건은 날의 수가 아니라 받은 줄로 정한다.
- **폐지 뒤의 가짜 줄**: 폐지된 종목도 종목 코드로 그대로 받는다(리드가 우리은행 000030 등으로 확인). 다만 폐지 뒤의 날에도 줄이 온다.
  - 날짜가 빈 줄(공매도에서 봄)은 늘 버린다.
  - **칸이 하나도 없는 줄 `{}`**도 날짜가 빈 줄처럼 버린다(넷 모두 같다). 공매도는 상장 앞의 날을 이렇게 준다. 리드가 실제로 본 답: 2019년 12월에 상장한 우선주 00279K를 2016~2018년으로 물으면 `rt_cd`는 정상이고 `output2`가 `{}` 99줄이며, 2019년으로 물으면 진짜 줄 3개와 `{}` 96줄이다. 칸이 하나라도 있는데 날짜나 수의 칸이 빠지거나 틀린 줄은 버리지 않고 `MALFORMED`다.
  - 투자자별처럼 거래량 0과 마지막 종가로 채운 줄은 **거래 정지로 0인 날과 답만으로는 가를 수 없다**(둘 다 거래량 0, 같은 종가다). 그래서 부르는 쪽이 `last_trading_day`로 그 종목의 마지막 거래일(원주가 저장소의 `listed_ranges`의 끝)을 준다. 그날보다 늦은 줄은 버린다(넷 모두 같은 규칙, 신용은 매매일로 본다). `None`은 아직 상장 중이라는 뜻이고 버리지 않는다. 상장 기간 안의 거래량 0인 날은 거래 정지이고, 그날의 줄은 받은 그대로(대개 0) 둔다. 버린 줄의 수는 디버그 로그에 남긴다.
  - 거래량은 이 가름에도 쓰지 않는다. 그래서 거래량, 종가, 비중은 줄에 넘기지 않는다(리드: 같은 줄의 거래량·종가·공매도 비중은 믿을 수 없음).
- **수량은 그날의 원래 수량**이다(넷 모두 리드가 확인). 지금 주식 수로 맞춘 값이 아니다. 수정주가와 함께 쓰려면 쓰는 쪽이 분할을 맞춘다.
- **언제 알 수 있는가**: 줄마다 속성 `known_after_close_of`(그날 장 마감 뒤에 알 수 있는 날)를 둔다. 투자자별, 공매도, 대차는 기준일이다(투자자별은 전체문서에 "해당일 조회는 장 종료 후 정상 조회 가능"). 신용은 결제일(`stlm_date`, 매매일의 두 거래일 뒤)이다. 통계량은 이 날의 다음 거래일 결정부터 쓴다. 잠정 값이 저녁에 확정되는지는 확인하지 않았다(`새자료조사.md` 4절).
- **엄격히 읽음**: 줄이 객체가 아니거나 목록이 아니면, 아래 칸이 없거나 글이 아니면 `MALFORMED`다. 값이 `null`이거나 빈칸이면 `None`이다(0으로 읽지 않는다). 날짜는 `YYYYMMDD`만 받는다. 수량과 금액은 부호(`-`)를 붙일 수 있는 정수만, 잔고율은 소수만 받는다. 쉼표와 지수는 실패다.

**투자자별**([KisInvestorTrades](../../../src/roboframework/marketdata/kis_flows.py#KisInvestorTrades)): `symbol`, `date`(`stck_bsop_date`), `groups`(투자자마다 [KisInvestorFlow](../../../src/roboframework/marketdata/kis_flows.py#KisInvestorFlow)). 한 투자자의 값은 `buy_qty`, `sell_qty`, `net_qty`(주), `buy_value_mil`, `sell_value_mil`, `net_value_mil`(백만 원)이다. 투자자([KisInvestor](../../../src/roboframework/marketdata/kis_flows.py#KisInvestor))와 칸:

| 투자자 | 매수·매도·순매수 수량 | 매수·매도·순매수 금액 |
| --- | --- | --- |
| `FOREIGN` 외국인 | `frgn_shnu_vol`, `frgn_seln_vol`, `frgn_ntby_qty` | `frgn_shnu_tr_pbmn`, `frgn_seln_tr_pbmn`, `frgn_ntby_tr_pbmn` |
| `FOREIGN_REGISTERED` 외국인 등록 | `frgn_reg_bidp_qty`, `frgn_reg_askp_qty`, `frgn_reg_ntby_qty` | `frgn_reg_bidp_pbmn`, `frgn_reg_askp_pbmn`, `frgn_reg_ntby_pbmn` |
| `FOREIGN_OTHER` 기타 외국인(비등록) | `frgn_nreg_bidp_qty`, `frgn_nreg_askp_qty`, `frgn_nreg_ntby_qty` | `frgn_nreg_bidp_pbmn`, `frgn_nreg_askp_pbmn`, `frgn_nreg_ntby_pbmn` |
| `INDIVIDUAL` 개인 | `prsn_shnu_vol`, `prsn_seln_vol`, `prsn_ntby_qty` | `prsn_shnu_tr_pbmn`, `prsn_seln_tr_pbmn`, `prsn_ntby_tr_pbmn` |
| `INSTITUTION` 기관 합계 | `orgn_…`(같은 모양) | `orgn_…` |
| `SECURITIES` 증권 | `scrt_…` | `scrt_…` |
| `TRUST` 투신 | `ivtr_…` | `ivtr_…` |
| `PRIVATE_FUND` 사모 | `pe_fund_shnu_vol`, `pe_fund_seln_vol`, `pe_fund_ntby_vol` | `pe_fund_shnu_tr_pbmn`, `pe_fund_seln_tr_pbmn`, `pe_fund_ntby_tr_pbmn` |
| `BANK` 은행 | `bank_…` | `bank_…` |
| `INSURANCE` 보험 | `insu_…` | `insu_…` |
| `MERCHANT_BANK` 종금 | `mrbn_…` | `mrbn_…` |
| `PENSION` 기금 | `fund_…` | `fund_…` |
| `OTHER_CORPORATION` 기타법인 | `etc_corp_shnu_vol`, `etc_corp_seln_vol`, `etc_corp_ntby_vol` | `etc_corp_shnu_tr_pbmn`, `etc_corp_seln_tr_pbmn`, `etc_corp_ntby_tr_pbmn` |
| `OTHER_ORGANIZATION` 기타단체 | `etc_orgt_shnu_vol`, `etc_orgt_seln_vol`, `etc_orgt_ntby_vol` | `etc_orgt_shnu_tr_pbmn`, `etc_orgt_seln_tr_pbmn`, `etc_orgt_ntby_tr_pbmn` |

- `…`는 `X_shnu_vol`, `X_seln_vol`, `X_ntby_qty`와 `X_shnu_tr_pbmn`, `X_seln_tr_pbmn`, `X_ntby_tr_pbmn`이다. 금액이 백만 원이라는 것은 전체문서의 `acml_tr_pbmn`과 `frgn_reg_ntby_pbmn`의 단위 글에서 왔다. 등록·비등록의 매수·매도 금액도 백만 원이라고 보았다(짐작). 전체문서의 `etc_…`(기타)는 받지 않는다.

**공매도**([KisShortSale](../../../src/roboframework/marketdata/kis_flows.py#KisShortSale)): `symbol`, `date`(`stck_bsop_date`), `quantity`(`ssts_cntg_qty`, 주), `value_krw`(`ssts_tr_pbmn`, 원. 리드가 5,362,041,500 ÷ 30,596주 ≈ 17만 5천 원으로 확인). 공매도 순보유 잔고는 이 API에 없다. 공매도 금지 구간(2020-03~2021-05, 2023-11~2025-03)의 0은 "할 수 없었다"이고, 그 뜻은 쓰는 쪽이 정한다.

**신용 잔고**([KisCreditBalance](../../../src/roboframework/marketdata/kis_flows.py#KisCreditBalance)): `symbol`, `deal_date`(매매일 `deal_date`), `settle_date`(결제일 `stlm_date`), `loan`(융자, 돈을 빌려 산 것)과 `lending`(대주, 주식을 빌려 판 것)의 [KisCreditSide](../../../src/roboframework/marketdata/kis_flows.py#KisCreditSide). 한 쪽의 값은 `new_qty`, `repaid_qty`, `balance_qty`(주, `whol_loan_new_stcn` 등), `new_amount_10k`, `repaid_amount_10k`, `balance_amount_10k`(만 원, `whol_loan_new_amt` 등), `balance_rate_percent`(잔고율 `whol_loan_rmnd_rate`, %)다. 대주는 `whol_stln_…`이다. 같은 매매일이 두 번 오면 위의 겹침 규칙이다.

**대차 거래**([KisLoanTrade](../../../src/roboframework/marketdata/kis_flows.py#KisLoanTrade)): `symbol`, `date`(`bsop_date`), `new_qty`(당일 증가 주수, 체결 `new_stcn`), `repaid_qty`(당일 감소 주수, 상환 `rdmp_stcn`), `balance_qty`(당일 잔고 주수 `rmnd_stcn`), `balance_value_mil`(당일 잔고 금액 `rmnd_amt`, 백만 원. 리드가 2,840,769주 × 558,000원 = 1,585,149백만 원으로 확인). 대차 잔고는 공매도 말고도 헤지, 시장 조성, 결제에 쓰여 공매도 잔고와 같지 않다.

- **리드가 실제로 불러 볼 것**: (가) 신용에 앞날의 결제일(`end` + 31일)을 주어도 답하는지 (나) 거래 정지 중의 날에 넷이 줄을 주는지와 그 값 (다) 빈칸이 오는 칸이 있는지(오면 `None`) (라) 등록·비등록 외국인의 매수·매도 금액의 단위가 백만 원인지 (마) 대차에서 `tr_cont`가 `F`인 답을 앞날을 끝으로 이어 받아도 줄이 빠지지 않는지.
- **확인한 것**: 전체문서 xlsx의 네 시트(주소, 거래 ID, 인자, 칸 이름과 단위 글, 모의투자 미지원, 대차의 "한 번의 조회에 최대 100건, start_date, end_date를 수정하여 다음 조회"). 리드의 실제 호출(2026-12-26): 넷 모두 2016-01-04까지와 폐지 종목까지 옴, 한 번에 오는 줄 수, 폐지 뒤의 가짜 줄, 수량이 그날의 원래 값, 공매도와 대차의 금액 단위, 공매도가 상장 앞의 날을 `{}`로 주는 것(00279K).

### 6.2 공공데이터포털 일봉(원주가)

[roboframework.marketdata.datagokr](../../../src/roboframework/marketdata/datagokr.py)에 있다. 공공데이터포털의 금융위원회 시세정보로 하루치 KOSPI·KOSDAQ 주식과 ETF 전종목의 원주가 일봉을 준다. 근거 자료는 [금융위원회 시세정보](../../../reference/api/data-go-kr/금융위원회_시세정보.md)다.

#### 6.2.1 만들기와 호출 단위

[DataGoKrDailyPriceSource](../../../src/roboframework/marketdata/datagokr.py#DataGoKrDailyPriceSource)의 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 기본값 | 뜻 |
| --- | --- | --- | --- |
| `service_key` | `str` | 없음 | 포털의 인증키. 인코딩된 것과 디코딩된 것을 모두 받는다. 값으로 받는다. |
| `call_interval` | `timedelta` | 0.04초 | 호출 사이의 최소 간격([CallPacer](#612-http와-호출-간격)). 초당 25건이라 한도(30건) 안이다. |
| `http` | `Callable[[HttpRequest], HttpResponse] \| None` | `None` | HTTP를 보내는 함수. `None`이면 `urllib_http`다. |
| `monotonic`, `sleep` | `Callable[[], float] \| None`, `Callable[[float], None] \| None` | `None` | 호출 간격에 쓴다. 테스트는 가짜를 넣는다. |

- 인증키의 형식: 포털은 같은 키를 인코딩된 것(`%2B`, `%3D` 등이 있음)과 디코딩된 것으로 준다. 디코딩된 키에는 `%`가 없으므로, `%`가 있으면 인코딩된 키로 보고 만들 때 한 번 디코딩한다. 주소에 넣을 때는 늘 디코딩된 키를 한 번만 인코딩하므로 어느 쪽을 받아도 같은 주소가 나가고 이중 인코딩되지 않는다.
  - `require_secret`으로 검사한다. 디코딩한 뒤에도 `%`가 남거나(두 번 인코딩된 키, 깨진 키) 공백이나 ASCII가 아닌 문자가 있으면 `ValueError`다.
- 인증키 숨기기: 키가 헤더가 아니라 주소의 인자로 나간다. 그래서 다음을 지킨다.
  - 보내는 요청의 `repr`에 주소를 넣지 않는다. `DataGoKrDailyPriceSource`의 `repr`에도 키가 없다. 로그에는 기능 이름, 날짜, 페이지만 남긴다.
  - HTTP 함수가 낸 예외는 `MarketDataError`로 바꿔 내고 원인 예외를 잇지 않는다(`__cause__`, `__context__` 모두 없음). 원인 예외의 글에 주소가 들어 있을 수 있기 때문이다.
  - 예외 메시지에 넣는 글(원인 예외의 글, 서버의 오류 글, 응답 값)에 디코딩된 키, 인코딩된 키, 받은 그대로의 키가 있으면 `***`로 가린다.
- `MarketDataSource`를 상속하지 않는다. 그 클래스의 `get_bars`는 종목 하나의 기간을 주지만, 이 API에서 우리가 쓰는 단위는 날짜 하나의 전종목이다. 상속하면 종목마다 부르게 되고, 종목 목록(`list_instruments`)도 다른 API라 이 구현이 채울 수 없다. 예외는 같은 `MarketDataError` 계열을 쓴다.
- [DataGoKrDailyPriceSource.get_daily_prices](../../../src/roboframework/marketdata/datagokr.py#DataGoKrDailyPriceSource.get_daily_prices)`(day: date) -> DataGoKrDailyPrices`는 날짜 하나를 받는다. `date`가 아니거나 `datetime`이면 `TypeError`다.
- 호출 한도: 개발계정은 하루 10,000회, 초당 30건이다. 날짜 하나에 보통 2회(주식 1쪽, ETF 1쪽)를 부르므로 1년은 거래일 약 250일에 약 500회다. 하루 횟수는 세지 않고 실패해도 스스로 다시 부르지 않는다. 다시 켜도 이어지는 횟수 기록은 부르는 쪽의 일이다.
- 갱신: 기준일의 **다음 영업일 오후 1시 이후**에 올라온다. 부르는 쪽은 그 뒤에 부른다.

#### 6.2.2 요청과 응답

`GET https://apis.data.go.kr/1160100<경로>`를 아래 순서로 부른다. 인자는 `serviceKey`, `numOfRows=10000`(최대), `pageNo`, `resultType=json`, `basDt=YYYYMMDD`다.

| 기능 | 경로 | 자산 종류 |
| --- | --- | --- |
| 주식시세 | `/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2` | `STOCK` |
| ETF시세 | `/GetSecuritiesProductInfoService_V2/getETFPriceInfo_V2` | `ETF` |

- 페이지: 1쪽부터 받은 행이 `totalCount`에 이를 때까지 부른다. 응답의 `pageNo`가 요청과 다르거나, 쪽마다 `totalCount`가 다르거나, 아직 남았는데 빈 쪽이 오거나, 받은 건수가 `totalCount`보다 많으면 `MarketDataError`다. 행은 쪽마다 바로 검사한다. 서버가 날짜 조건을 무시해도 전체 기간을 끝까지 받지 않고 첫 쪽에서 멈추기 위해서다.
- 행은 `response.body.items.item`이다. 실제 응답은 한 건이어도 배열이고 없으면 빈 배열이다. 배열이 아니라 객체 하나가 와도 한 건으로 본다. `items`나 `item`이 없거나 `null`, 빈 문자열이면 0건이다.
- 실제 응답의 값은 모두 문자열이다. 명세의 타입에는 숫자도 있으므로 JSON 문자열이든 JSON 숫자든 받은 글자 그대로 `Decimal`로 읽는다. `float`를 거치지 않는다.

| 응답 필드 | 쓰는 곳 |
| --- | --- |
| `basDt` | 요청한 날짜와 같은지 확인한다. `Bar.start`는 그날 0시(한국 시각)다. |
| `srtnCd` | `Instrument.symbol`. 영문 대문자와 숫자 6자리여야 한다. 앞의 0이 빠진 코드를 짐작해 채우지 않는다. |
| `mrktCtg` | 주식시세만. `KOSPI`와 `KOSDAQ`만 쓰고 `KONEX` 행은 뺀다. 그 밖의 값은 `MarketDataError`다. 건수는 빼기 전의 행으로 센다. |
| `mkp`, `hipr`, `lopr`, `clpr` | `open`, `high`, `low`, `close` |
| `trqu` | `volume`. 정수여야 하고, `Bar`의 타입에 맞춰 정수값인 `Decimal`로 담는다. |
| `lstgStCnt`(주식), `stLstgCnt`(ETF) | `listed_shares`. 0보다 큰 정수여야 한다. |

- [DataGoKrDailyPrices](../../../src/roboframework/marketdata/datagokr.py#DataGoKrDailyPrices)는 하루치 결과다.
  - `day: date`, `bars: tuple[Bar, ...]`(거래가 있던 종목의 일봉), `untraded: tuple[Instrument, ...]`(봉을 만들지 않은 종목). 둘 다 종목 코드 순서다.
  - `listed_shares: Mapping[Instrument, int]`: 종목별 상장주식수. 거래가 없던 종목도 들어 있다. 바꿀 수 없는 사본으로 둔다. 액면분할은 주식 수가 바뀌는 날 드러난다(카카오는 2021-04-14에 88,761,861, 2021-04-15에 443,809,305).
  - 만들 때 타입과, 봉이 모두 `day`의 일봉인지, 한 종목 코드가 두 번 나오지 않는지, `listed_shares`의 종목이 `bars`와 `untraded`의 종목과 정확히 같고 값이 0보다 큰 `int`인지 검사한다.
  - `is_empty` 속성은 두 튜플이 모두 비었을 때 참이다.
- 거래가 없던 종목: 실제 응답은 시가·고가·저가·거래량이 `0`이고 종가는 앞 종가다. 시가, 고가, 저가 가운데 하나라도 없거나(`null`, 빈 문자열, 필드 없음) 0이면 봉을 만들지 않고 `untraded`에 넣는다. 종가를 시가·고가·저가로 베껴 채우지 않는다. 그날 실제로 사고팔 수 있던 가격이 아니기 때문이다. 종목을 조용히 버리지 않으므로, 거래가 없던 것과 상장되어 있지 않은 것을 구분할 수 있다. 거래량이 0보다 커도 같다.
- 행이 있는데 봉이 하나도 없는 기능이 있으면 `MarketDataError`다. 필드 이름이 바뀌어 모든 종목이 거래 없음으로 보이는 일을 막기 위해서다.

#### 6.2.3 오류와 빈 응답

각 실패의 `kind`는 [6.3](#공공데이터포털-코드표)에 있다. 응답 코드는 게이트웨이 오류의 `OpenAPI_ServiceResponse.cmmMsgHeader.returnReasonCode`나, 정상 형식의 `response.header.resultCode`다. 게이트웨이 오류는 HTTP 상태와 관계없이 먼저 본다. JSON을 달라고 해도 게이트웨이가 XML로 답할 수 있으므로, JSON이 아니면 본문에서 같은 이름의 XML 요소를 찾는다.

| 경우 | 결과 |
| --- | --- |
| 코드 `20`(키 없음·활용신청 안 됨), `30`(등록되지 않은 키), `31`(기한 만료), 또는 코드 없이 HTTP 401 | [DataGoKrAuthError](../../../src/roboframework/marketdata/datagokr.py#DataGoKrAuthError). 키나 활용신청을 고치기 전에는 다시 불러도 소용없다. |
| 코드 `22`(하루 한도), `23`(초당 한도), 또는 코드 없이 HTTP 429 | [DataGoKrLimitError](../../../src/roboframework/marketdata/datagokr.py#DataGoKrLimitError). `code`로 둘을 가른다. `22`면 그날은 멈추고, `23`이면 잠시 뒤 다시 부를 수 있다. |
| 그 밖의 코드(`00` 제외), 또는 코드 없이 HTTP 200이 아님 | [DataGoKrApiError](../../../src/roboframework/marketdata/datagokr.py#DataGoKrApiError)(`MarketDataError`의 하위 예외이고 위 두 예외의 부모). `status`는 HTTP 상태, `code`는 응답 코드(없으면 `None`)다. |
| HTTP 200인데 형식이 틀림(JSON이 아님, 필드가 없거나 틀림, 날짜가 다름, 봉 규칙을 어김, 종목 코드가 두 번 나옴, 건수가 다름) | `MarketDataError`(`DataGoKrApiError`가 아님) |
| 주식과 ETF 가운데 하나만 0건 | `MarketDataError`. 아직 다 올라오지 않은 날을 완성된 하루로 저장하지 않게 하기 위해서다. 형식이 틀린 것도 서버 오류도 아니고 나중에 다시 받으면 되므로 종류는 `NOT_READY`다. |
| 둘 다 0건 | 오류가 아니라 `is_empty`가 참인 결과 |
| 연결 실패와 제한 시간 초과 | `MarketDataError` |

- 하나라도 실패하면 그날 전체가 실패다. 일부만 담은 결과를 주지 않는다.
- 빈 결과는 휴장일, 아직 올라오지 않은 날, 제공 기간(2020-01-02부터)보다 이른 날 가운데 하나다. 이 구현은 이들을 구분하지 못한다. 부르는 쪽은 다음 영업일 오후 1시가 지나지 않은 날의 빈 결과를 휴장일로 굳히지 않고 다시 받는다.

#### 6.2.4 확인한 것과 남은 추정

인증키로 부른 결과([실제 응답](../../../reference/api/data-go-kr/금융위원회_시세정보.md#실제-응답))로 확인한 것이다.

- 응답 모양(`response.header`, `response.body`, `items.item` 배열, 문자열 값)과 거래가 없던 종목의 표기는 [6.2.2](#622-요청과-응답)와 같다.
- 주식과 ETF 모두 2020-01-02부터 있다. 하루 건수는 주식 약 2,500~2,900건, ETF 약 450~1,200건이라 각각 한 쪽에 들어온다.
- 상장폐지된 종목도 그때의 날짜에는 들어 있다. 그래서 지난 날짜의 종목군을 지금 살아남은 종목만으로 만들지 않을 수 있다.

아래는 아직 추정이다. 어긋나면 이 절을 먼저 고친다.

- 게이트웨이 오류가 XML로 올 수 있다는 것. 확인한 것은 키 없이 부른 JSON 응답뿐이다.
- 상장주식수가 빠지거나 0인 행이 없다는 것. 있으면 그날이 `MarketDataError`로 드러난다.
- 주식시세에 리츠 등 [6.1.7](#617-종목-목록)의 종목 목록이 빼는 종목이 들어 있는지. 들어 있어도 가를 필드가 없어 `STOCK`으로 준다. 주식만 필요한 쪽은 그 목록으로 거른다.

### 6.3 에러 종류

[FailureKind](../../../src/roboframework/marketdata/source.py#FailureKind)는 시장 데이터 실패의 종류다. 부르는 쪽(수집기)은 공급원과 코드를 몰라도 종류만 보고 처리를 고른다. 다시 시도하기, 횟수 세기, 멈추기는 부르는 쪽의 일이다. `roboframework.marketdata`에서 가져온다.

| 종류 | 뜻 |
| --- | --- |
| `AUTH` | 키나 토큰이 거부됨(한국투자증권 토큰은 한 번 새로 받은 뒤에도), 만료, 이용 신청 안 됨, IP 차단. 사용자가 고치기 전에는 다시 불러도 소용없다. |
| `RATE_LIMIT` | 초당 호출 한도 초과 |
| `DAILY_LIMIT` | 하루 호출 한도 초과 |
| `TRANSIENT` | 연결 끊김, 시간 초과, 서버 오류 |
| `INSTRUMENT` | 그 종목만의 실패 |
| `MALFORMED` | 응답이나 구현의 결과가 약속한 형식과 다름 |
| `STORAGE` | 파일에 쓰지 못함 |
| `NOT_READY` | 그날 자료가 일부만 올라옴. 실패가 아니라 아직 이른 것이므로 나중에 다시 받는다. 전부 올라오지 않은 날은 예외가 아니라 빈 결과다. |
| `UNKNOWN` | 그 밖. 코드표에 없는 코드도 여기에 든다. |

- [MarketDataError](../../../src/roboframework/marketdata/source.py#MarketDataError)`(*args, kind: FailureKind | None = None, code: str | None = None)`의 읽기 속성:
  - `kind: FailureKind`: 실패의 종류. 주지 않으면 `UNKNOWN`이다. `InstrumentNotFoundError`는 주지 않으면 `INSTRUMENT`다.
  - `code: str | None`: 공급원의 응답 코드. 없으면 `None`이다.
  - `kind`가 `FailureKind`가 아니거나 `code`가 문자열이 아니면 `TypeError`다.
- `UnsupportedRequestError`는 부르는 쪽이 요청을 잘못한 것이라 `UNKNOWN`이다.
- `MarketDataSource`의 공개 메서드가 구현의 결과를 검사해 내는 `MarketDataError`는 `MALFORMED`다. 이 예외는 [malformed_error](../../../src/roboframework/marketdata/source.py#malformed_error)`(message: str) -> MarketDataError`로 만들며, 구현들도 형식이 틀린 응답에 쓴다.

종류를 정하는 순서:

1. 응답 코드가 있으면 아래 코드표만 본다. 표에 없는 코드는 HTTP 상태와 관계없이 `UNKNOWN`이다. 한국투자증권은 초당 한도 초과도 HTTP 500으로 보내므로, 코드가 있을 때 상태로 짐작하면 틀린다.
2. 응답 코드가 없으면 HTTP 상태로 정한다.

| HTTP 상태(코드 없음) | 종류 | 까닭 |
| --- | --- | --- |
| 500 이상 | `TRANSIENT` | 서버 오류 |
| 401, 403 | `AUTH` | 인증 거부. 접속이 막힌 IP도 코드 없이 403일 수 있다(추정). |
| 429 | `RATE_LIMIT` | 호출 과다. 하루 한도인지 알 수 없으므로 초당 한도로 본다(추정). |
| 200 | `MALFORMED` | 성공 상태인데 약속한 형식이 아니다. |
| 300~399 | `UNKNOWN` | 따라가지 않은 redirect. 코드표를 보기 전에 [send_request](#612-http와-호출-간격)가 낸다. DART의 오류 쪽으로의 302도 `UNKNOWN`이고 `code`가 `error1.html`이다([6.5.4](#654-오류와-한도)). |
| 그 밖 | `UNKNOWN` | |

응답을 받지 못한 실패는 [send_request](#612-http와-호출-간격)가 정한다. 종목 마스터 파일은 키를 쓰지 않으므로 받지 못했을 때 상태가 500 이상이면 `TRANSIENT`, 아니면 `UNKNOWN`이고, 압축을 풀지 못하거나(깨짐, 암호, 모르는 압축 방식), 안의 파일이 없거나 비었거나, 줄 형식이 틀리면 `MALFORMED`다.

코드표의 확인 정도:

- **실제 응답**: 우리 키로 불러 확인했다. 근거는 `reference/`의 실제 응답 기록이다.
- **공식 문서**: 공급원이 낸 문서에서 코드와 뜻을 확인했다.
- **추정**: 공식 근거를 직접 보지 못했다. 다른 사람이 공개한 기록이나 코드 이름으로 정했다.
- HTTP 상태의 "모름"은 근거가 없다는 뜻이다. "(추정)"이 붙은 상태는 다른 사람이 공개한 실제 응답 기록이다. 종류를 정하는 데는 쓰지 않는다.

#### 한국투자증권 코드표

공식 문서는 한국투자증권 저장소 `koreainvestment/kis-ai-extensions`의 [오류코드 표](https://github.com/koreainvestment/kis-ai-extensions/blob/main/shared/commands/kis-help.md)다(2026-12-16에 읽음). 포털의 [오류코드 페이지](https://apiportal.koreainvestment.com/faq-error-code)는 표가 스크립트로 그려져 직접 읽지 못했다. 그래서 저장소 표에 없는 토큰 코드는 포털 표를 옮겨 적은 [다른 사람의 기록](https://github.com/mochafreddo/stock-scout/issues/246)에 기대며 추정이다.

| 코드 | HTTP 상태 | 뜻 | 종류 | 확인 정도 |
| --- | --- | --- | --- | --- |
| `EGW00001` | 모름 | 일시적 오류 | `TRANSIENT` | 공식 문서 |
| `EGW00002` | 500(추정) | 서버 에러 | `TRANSIENT` | 공식 문서 |
| `EGW00003` | 모름 | 접근 거부. 앱키와 앱시크릿을 확인한다. | `AUTH` | 공식 문서 |
| `EGW00004` | 모름 | 권한 없는 고객. 권한을 신청해야 한다. | `AUTH` | 공식 문서 |
| `EGW00102` | 모름 | 앱키 누락 | `AUTH` | 공식 문서 |
| `EGW00103` | 403(추정) | 유효하지 않은 앱키 | `AUTH` | 공식 문서 |
| `EGW00104` | 모름 | 앱시크릿 누락 | `AUTH` | 공식 문서 |
| `EGW00105` | 모름 | 유효하지 않은 앱시크릿 | `AUTH` | 공식 문서 |
| `EGW00121` | 모름 | 유효하지 않은 토큰 | `AUTH` | 추정 |
| `EGW00122` | 모름 | 토큰을 찾을 수 없음 | `AUTH` | 추정 |
| `EGW00123` | 500(추정) | 기간이 만료된 토큰 | `AUTH` | 추정 |
| `EGW00133` | 403(추정) | 토큰 발급 횟수 초과(1분에 1회). 1분이 지나야 풀린다. | `RATE_LIMIT` | 추정 |
| `EGW00201` | 500(추정) | 초당 거래건수 초과 | `RATE_LIMIT` | 공식 문서 |
| `EGW00202` | 500(추정) | 게이트웨이 라우팅 오류 | `TRANSIENT` | 공식 문서 |
| `EGW00203` | 모름 | OPS 라우팅 오류 | `TRANSIENT` | 공식 문서 |
| `EGW00205` | 모름 | 자격 증명 유형 오류(`Bearer` 토큰이 아님) | `AUTH` | 공식 문서 |
| `EGW00206` | 모름 | API 사용 권한 없음. 서비스 이용을 신청해야 한다. | `AUTH` | 공식 문서 |
| `EGW00207` | 모름 | IP 주소 오류. 허용된 IP인지 확인한다. | `AUTH` | 공식 문서 |
| `EGW00215` | 모름 | 원장에서 허용하는 초당 거래건수 초과 | `RATE_LIMIT` | 공식 문서(`reference/api/kis/`의 전체문서 xlsx) |
| `EGW00300` | 모름 | 게이트웨이 라우팅 오류 | `TRANSIENT` | 공식 문서 |
| `EGW00301` | 모름 | 연결 시간 초과 | `TRANSIENT` | 추정 |
| `EGW00302` | 모름 | 거래 시간 초과 | `TRANSIENT` | 추정 |
| `EGW00304` | 모름 | 고객 식별 키(개인은 앱시크릿)가 유효하지 않음 | `AUTH` | 추정 |
| `EGW00316` | 모름 | 조회 처리 중 오류. 다시 조회하라고 안내한다. | `TRANSIENT` | 추정 |
| `OPSQ0001` | 모름 | 호출 전처리 오류 | `TRANSIENT` | 공식 문서 |
| `OPSQ0002` | 200 | 없는 서비스 코드(거래 ID) | `UNKNOWN` | 실제 응답 |
| `OPSQ0010`, `OPSQ0011` | 모름 | 호출 결과를 처리할 자원 부족 | `TRANSIENT` | 공식 문서 |
| `OPSQ1002` | 모름 | 세션 연결 오류. 공식 안내는 다시 인증하는 것이다. | `UNKNOWN` | 공식 문서 |
| `OPSQ2003` | 모름 | 내부 전송 데이터 오류 | `TRANSIENT` | 공식 문서 |
| `OPSQ3001`, `OPSQ3002`, `OPSQ3004` | 모름 | 서버 안에서 응답을 처리하지 못함 | `TRANSIENT` | 공식 문서 |
| `KIER2620` | 200 | 조회할 자료가 없음(주식기본조회). 없는 종목 코드나 틀린 상품번호다. | `INSTRUMENT` | 실제 응답 |

- `TRANSIENT`는 공식 안내가 "재시도"인 코드다. `OPSQ0002`는 다시 불러도 같지만 키나 종목의 문제가 아니므로 `UNKNOWN`이다. `OPSQ1002`는 키가 틀린 것인지 잠깐의 연결 문제인지 알 수 없어 `UNKNOWN`으로 둔다.
- 요청 인자가 틀렸다는 코드(`EGW00101`, `EGW00208`, `OPSQ2001` 등)는 표에 넣지 않았으므로 `UNKNOWN`이다. 코드를 고쳐야 하는 문제다.
- 해외에서 접속했을 때만 오는 코드는 공식 문서와 웹에서 찾지 못했다. IP와 관련한 코드는 `EGW00207`뿐이다.
- 하루 호출 한도는 공식 안내에 없다. 그래서 `DAILY_LIMIT`인 코드가 없다.

#### 공공데이터포털 코드표

공식 문서는 포털의 [오픈API 에러코드 안내](https://www.data.go.kr/tcs/dss/selectErrCodePopupView.do)다(2026-12-16에 읽음).

| 코드 | HTTP 상태 | 뜻 | 종류 | 확인 정도 |
| --- | --- | --- | --- | --- |
| `01` | 모름 | 게이트웨이 내부 오류 | `TRANSIENT` | 공식 문서 |
| `04` | 모름 | 허용되지 않은 HTTP 요청이거나 기관 응답 처리 실패. 요청은 늘 같은 모양이므로 기관 쪽 실패로 본다. | `TRANSIENT` | 공식 문서 |
| `05` | 모름 | 기관 연결 실패나 시간 초과 | `TRANSIENT` | 공식 문서 |
| `10` | 모름 | 요청 인자가 틀림 | `UNKNOWN` | 공식 문서 |
| `12` | 모름 | 서비스가 없거나 폐기됨 | `UNKNOWN` | 공식 문서 |
| `20` | 401 | 키가 없거나 활용신청·승인이 안 됨 | `AUTH` | 실제 응답(키 없음), 공식 문서 |
| `22` | 모름 | 하루 호출 한도 초과 | `DAILY_LIMIT` | 공식 문서 |
| `23` | 모름 | 초당 호출 한도 초과 | `RATE_LIMIT` | 공식 문서 |
| `29` | 모름 | 차단된 IP. 예외 타입은 `DataGoKrApiError` 그대로다. | `AUTH` | 공식 문서 |
| `30` | 403 | 등록되지 않은 키이거나 활용신청이 안 됨 | `AUTH` | 실제 응답 |
| `31` | 모름 | 키 기한 만료 | `AUTH` | 공식 문서 |

### 6.4 한국투자증권 실시간 시세

[roboframework.marketdata.kis_realtime](../../../src/roboframework/marketdata/kis_realtime.py)은 한국투자증권 실시간 웹소켓으로 국내 주식의 호가와 체결, 국내 지수의 체결을 받는다. 장중 감시(M3-T9)와 호가 쌓기(고도화)가 같은 연결을 쓴다. 받은 값을 저장하는 일은 이 모듈의 일이 아니다. 근거는 [전체 문서](../../../reference/api/kis/한국투자증권_오픈API_전체문서_20261216.xlsx)의 "실시간 (웹소켓) 접속키 발급", "국내주식 실시간호가 (KRX)", "국내주식 실시간체결가 (KRX)", "국내지수 실시간체결" 시트와 [API 목록](../../../reference/api/kis/API목록.csv)이다.

#### 6.4.1 받는 시세와 받지 않는 것

[RealtimeChannel](../../../src/roboframework/marketdata/kis_realtime.py#RealtimeChannel)은 받을 수 있는 실시간 시세 셋뿐이다.

| 값 | TR_ID | 등록 키(`tr_key`) | 모의 주소 |
| --- | --- | --- | --- |
| `ORDER_BOOK` | `H0STASP0`(국내주식 실시간호가, KRX) | 종목 코드 6자리 | 된다 |
| `TRADE` | `H0STCNT0`(국내주식 실시간체결가, KRX) | 종목 코드 6자리 | 된다 |
| `INDEX` | `H0UPCNT0`(국내지수 실시간체결) | 업종 코드([KisIndexSeries](#6111-지수-일별-종가)의 `code`, KOSPI `0001`, KOSPI200 `2001`) | 모의투자 미지원 |

- 주문과 체결통보(`H0STCNI0`, 모의 `H0STCNI9`)는 이 목록에 없으므로 실전 키로도 모의 키로도 등록할 길이 없다(S79). 체결통보는 AES256-CBC로 암호화되어 오고(첫 칸이 `1`), 열쇠와 IV는 등록 응답의 `body.output.key`, `body.output.iv`, 본문은 Base64라고 공식 문서와 [다른 사람의 글](https://algolab.co.kr/blog/kis-api-websocket-realtime-quote-2026)이 적었다. 이 모듈은 풀지 않는다. 암호화된 시세가 오면 경고 로그만 남기고 버린다.
- 모의 환경에서 `INDEX`를 등록하려 하면 연결 전에 `UnsupportedRequestError`다.

#### 6.4.2 만들기

[KisRealtimeClient](../../../src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient)의 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 기본값 | 뜻 |
| --- | --- | --- | --- |
| `app_key`, `app_secret` | `str` | 없음 | 앱키와 앱시크릿 |
| `environment` | `KisEnvironment` | `LIVE` | 실전은 웹소켓 `ws://ops.koreainvestment.com:21000`, 모의는 `ws://ops.koreainvestment.com:31000`. 접속키는 그 환경의 REST 주소([6.1.1](#611-만들기))에서 받는다. |
| `max_subscriptions` | `int` | 41 | 한 번에 등록해 둘 수 있는 최대 건수. 1~41이다. |
| `reconnect_wait` | `timedelta` | 5초 | 끊기거나 접속키 발급·접속이 실패한 뒤 다시 붙기 전에 처음 기다리는 시간 |
| `max_reconnect_wait` | `timedelta` | 60초 | 실패가 이어질 때 늘어나는 기다림의 한계. `reconnect_wait`보다 작으면 `ValueError`다. |
| `http` | | `None` | 접속키 발급에 쓰는 HTTP 함수([6.1.2](#612-http와-호출-간격)) |
| `connect` | `Callable[[str], WebSocketConnection] \| None` | `None` | 웹소켓 주소를 받아 연결을 여는 함수. `None`이면 [open_websocket](#644-웹소켓)이다. 테스트는 가짜를 넣는다. |
| `clock`, `monotonic`, `sleep` | | `None` | 지금 시각, 접속키 발급 간격, 기다리기 |

- 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다.
- 앱키, 앱시크릿, 접속키는 로그, 예외 메시지, `repr`에 나오지 않는다. `repr`은 `KisRealtimeClient(environment=LIVE)`다.
- [from_env](../../../src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient.from_env)`(*, environment=LIVE, lookup=None, **options)`: 실전은 `KIS_APP_KEY`, `KIS_APP_SECRET`, 모의는 `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET`을 `lookup`(기본 `get_secret`)으로 읽는다. 없으면 이름만 담은 `MarketDataError`(`AUTH`)다.

#### 6.4.3 접속, 등록, 받기

- 접속키: `POST /oauth2/Approval`에 `{"grant_type": "client_credentials", "appkey": …, "secretkey": <앱시크릿>}`을 보내고 응답의 `approval_key`를 쓴다. 발급은 초당 1건이 한도라([호출 유량 안내](../../../reference/api/kis/호출유량안내.md#웹소켓)) 발급 사이를 1.1초 띄운다. 공식 문서는 접속키가 24시간 유효하고 연결할 때 한 번만 쓰인다고 적었다. 그래서 받은 뒤 23시간 안에는 다시 붙을 때도 같은 키를 쓰고, 그보다 오래되면 새로 받는다. 응답에 `approval_key`가 없으면 `KisApiError`다. 응답 코드(`error_code`나 `msg_cd`)가 있으면 종류는 `AUTH`, 없으면 HTTP 상태로 정한다([6.3](#63-에러-종류)).
  - 쓰기 전 확인: 받은 `approval_key`는 앞뒤 빈칸을 떼고 `[A-Za-z0-9._~+/=:-]` 8~512자여야 쓴다(공식 문서는 모양을 정하지 않았고, [다른 사람의 글](https://algolab.co.kr/blog/kis-api-websocket-realtime-quote-2026)의 예는 `a1b2c3d4-…`처럼 하이픈이 든 글이다). 아니면 쓰지도 남기지도 않고 `KisApiError`(`MALFORMED`, 글에 값 없음)다. 남긴 키를 다시 쓸 때도 받은 때가 23시간 안이고 지금보다 뒤가 아닐 때만 쓴다(시계가 뒤로 가면 새로 받는다). 응답에 `expires_in`은 오지 않는다고 알려져 있다.
  - 접속키 거절: 등록 응답의 `msg_cd`가 `OPSP0011`이거나, `msg_cd`가 없거나 비었고 `msg1`에 `invalid approval`이 든 것이다(공식 문서에서 찾지 못했고 [실측 글](https://wikidocs.net/453549)이 같은 앱키로 새 키가 발급된 뒤 옛 키로 다시 붙을 때 받았다고 적었다). `msg_cd`가 다른 값으로 있으면 글이 그렇더라도 보통의 등록 실패로 본다. 거절이면 그 등록을 목록에서 빼지 않는다(키의 탓이지 종목의 탓이 아니다). 남긴 키를 버리고 연결을 닫은 뒤 `KisApiError`(`AUTH`, 코드 `OPSP0011`, 글에 키와 `msg1` 없음)를 낸다. 연이은 실패 횟수는 늘리지 않는다.
  - 거절 뒤 새로 받기: 새 키를 받아 다시 붙고 목록을 모두 다시 등록하는 때를 정한다. 기다리는 동안의 `receive`는 아래의 `retry_at` 규칙대로 외부를 부르지 않고 앞의 실패를 다시 낸다.
    - 빠른 다시 받기 **3번**: 첫 거절이면 `retry_at`을 지금으로 두어 다음 `receive`가 쉬지 않고 새로 받는다. 이어진 거절("refused again")이면 `retry_at`을 10분 뒤로 두고, 그때가 지난 뒤의 `receive`가 한 번 새로 받는다. 이 3번은 되돌리지 않는다.
    - 3번을 다 쓴 뒤의 거절: 거절마다 `retry_at`을 **60분 뒤**로 두고, 그때가 지난 뒤 한 번 새로 받아 본다. KIS가 장 앞(08:55)에 나으면 늦어도 한 시간 안(08:50에 거절되었으면 09:50)에 돌아온다. 되면 보통의 연결로 이어진다.
    - 하루의 한도: 객체 하나(하루)가 받은 키가 처음 것까지 **12개**면 거절 뒤에 더 받지 않는다. 그 뒤의 `receive`는 외부를 부르지 않고 `timeout`만 쉰 뒤 같은 예외("not issuing another")를 내며, `retry_at`이 지날 때마다 60분 뒤로 다시 미룬다. `retry_at`을 따르는 수집기는 그 세션을 한 시간에 한 번만 불러 경고를 쏟거나 다른 세션을 늦추지 않는다.
    - 연결의 로그는 거절마다 한 줄이다(기다리는 동안의 `receive`는 로그를 남기지 않는다). 3번을 다 쓴 뒤부터는 오류(`ERROR`)로 적는다.
    - 연이은 거절의 수는 시세나 등록 성공 답을 받고 1분 이상 이어진 연결이 끊기거나 거절된 때만 0으로 돌아간다(아래 n과 같은 때). 성공 답 하나로 되돌리면, 넷은 성공하고 하나만 거절되는 연결에서 거절마다 "첫 거절"이 되어 약 1초마다 새로 받는다.
- 세션: 앱키 하나에 세션 하나다(호출 유량 안내). 객체 하나가 연결 하나를 연다. 같은 앱키로 두 곳에서 붙지 않는 것은 부르는 쪽의 일이다.
- `subscribe(channel, key)`: 등록 목록에 더한다. `ORDER_BOOK`과 `TRADE`의 키는 종목 코드(영문자·숫자 6자리), `INDEX`의 키는 `KisIndexSeries`다. 이미 있으면 아무것도 하지 않는다. 더하면 `max_subscriptions`를 넘으면 [RealtimeLimitError](../../../src/roboframework/marketdata/kis_realtime.py#RealtimeLimitError)(`MarketDataError`의 하위 예외)를 내고 등록하지 않는다. 등록 41건은 실시간 시세를 모두 합친 한도다(호출 유량 안내). 연결되어 있으면 바로 등록 요청을 보내고, 아니면 다음 연결 때 보낸다.
- `unsubscribe(channel, key)`: 목록에서 빼고, 연결되어 있으면 해제 요청(`tr_type` `2`)을 보낸다. 목록에 없으면 아무것도 하지 않는다.
- 등록 요청은 `{"header": {"approval_key": …, "custtype": "P", "tr_type": "1" 또는 "2", "content-type": "utf-8"}, "body": {"input": {"tr_id": …, "tr_key": …}}}`의 JSON 글이다.
- `receive(timeout: float = 1.0) -> tuple[RealtimeEvent, ...]`: 연결이 없으면 접속키를 준비해 붙고 목록을 모두 등록한 뒤 빈 튜플을 돌려준다. 연결이 있으면 메시지 하나를 `timeout`초까지 기다려 사건으로 바꿔 돌려준다. 받은 것이 없거나 시세가 아니면 빈 튜플이다. `timeout`이 음수거나 숫자가 아니면 `ValueError`다.
  - `PINGPONG`: JSON의 `header.tr_id`가 `PINGPONG`이면 받은 글을 그대로 돌려보낸다. 돌려보내지 않으면 서버가 연결을 끊는다고 알려져 있다.
  - 등록 응답: JSON의 `body.rt_cd`가 `"0"`이면 성공이다(`msg1` 예: `SUBSCRIBE SUCCESS`). 아니면 그 등록을 목록에서 빼고 `KisApiError`(코드 `msg_cd`, 종류 `UNKNOWN`. 웹소켓 등록 응답 코드는 아직 확인한 것이 없다)를 낸다. 연결은 그대로다.
  - 시세: `<암호화 0|1>|<TR_ID>|<건수 3자리>|<값^값^…>`이다. 한 메시지에 여러 건이 오면 값들이 `^`로 이어져 온다. 값의 개수를 건수로 나눈 것이 한 건의 칸 수이고, 나누어떨어지지 않거나 칸 수가 아래 표의 쓰는 칸보다 적으면 `MALFORMED`다. 한 건의 칸이 문서보다 많아도(뒤에 칸이 더해져도) 앞의 칸만 쓴다.
  - 끊김: 연결이 끊기거나 받기·보내기가 실패하면 연결을 닫고 다음 시도 때를 정한 뒤, 그 `receive`는 종류가 원래 실패와 같은 `MarketDataError`("realtime connection lost: …")를 낸다. 쉬지 않고 바로 다시 붙지 않는다. 다음 시도 때가 지난 뒤의 `receive`가 접속키를 준비해 다시 붙어 목록을 모두 다시 등록하고 빈 튜플을 돌려준다. 다시 붙기가 실패하면 그 실패를 낸다(접속이면 종류 `TRANSIENT`인 `MarketDataError`, 접속키 발급이면 그 `MarketDataError`·`KisApiError`). 등록 요청을 보내다 끊기면(`subscribe`·`unsubscribe` 중) 예외 없이 닫고 다음 시도 때를 정한다. 몇 번까지 다시 부를지, 언제 그만둘지는 부르는 쪽이 정한다.
  - 다시 붙기 전 기다림: 접속키 발급, 접속, 붙은 뒤의 등록, 받기·보내기가 어떤 까닭으로든(3xx, 4xx, 5xx, 모양이 틀린 200, 네트워크, 끊김) 실패하면 연이은 실패 횟수 n을 하나 늘리고 다음 시도 때 `retry_at`을 지금(`clock()`) + `min(reconnect_wait × 2^(n-1), max_reconnect_wait)`로 정한다(기본 5, 10, 20, 40, 60, 60, …초). 처음 붙을 때(n = 0)는 쉬지 않는다.
  - n을 0으로 되돌리는 때: 붙은 뒤 시세나 등록 성공 답(`rt_cd` `"0"`)을 받고, 그로부터 1분 이상 연결이 이어진 뒤에 끊기거나 실패한 때다. 붙어서 등록까지 되었어도 1분 안에 끊기는 일이 되풀이되면 기다림은 계속 는다. 그래서 거부나 끊김이 이어져도 접속키 요청과 접속은 한계 간격(기본 60초)마다 하나보다 많지 않다.
  - `retry_at`이 지나기 전의 `receive(timeout)`: 외부(접속키 발급, 접속)를 부르지 않고, `min(timeout, retry_at까지 남은 초)`만 쉰 뒤 앞의 실패(같은 예외 객체)를 다시 낸다. 빈 튜플을 돌려주지 않는다. 끊긴 직후도 같다. 한 번의 `receive`는 이 기다림으로 `timeout`을 넘게 막지 않는다.
  - [retry_at](../../../src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient.retry_at) 속성: 다음 시도 때다. 연결의 `clock`(기본은 UTC 지금 시각, `datetime.now(UTC)`)으로 잰 시간대가 있는 `datetime`이고, 연결되어 있거나 아직 실패가 없으면 `None`이다. 수집기는 같은 시계로 견주어 그때까지 그 세션의 `receive`를 건너뛴다. 그 시간이 지난 뒤의 첫 `receive`가 다시 붙기를 시도하고, 성공하면 `None`이 된다.
  - 기다림은 연결이 정하고 수집기는 따른다([6.1.2](#612-http와-호출-간격)의 다시 부르기와 기다림).
- `close()`: 연결을 닫는다. 등록 목록은 남아 다음 `receive`가 다시 붙으면 다시 등록한다.

#### 6.4.4 웹소켓

표준 라이브러리에는 웹소켓 클라이언트가 없다. 받을 것이 글 메시지뿐이고 주소가 암호화되지 않은 `ws://`라서, 새 의존성을 들이지 않고 [RFC 6455](https://www.rfc-editor.org/rfc/rfc6455)의 클라이언트에 필요한 만큼만 [open_websocket](../../../src/roboframework/marketdata/kis_realtime.py#open_websocket)`(url: str) -> WebSocketConnection`으로 만든다.

- `ws://`와 `wss://`(TLS)를 받는다. 연결의 제한 시간은 10초이고, 핸드셰이크의 답은 천천히 와도 보내기부터 모두 10초 안에 받아야 한다. 응답이 `101`이 아니거나 `Sec-WebSocket-Accept`가 맞지 않으면 `MALFORMED`, 연결 실패는 `TRANSIENT`인 `MarketDataError`다.
- 경로는 주소의 경로이고 없으면 `/`다. 공식 문서의 "URL 명"(`/tryitout/H0STASP0` 등)은 TR마다 다르지만 한 세션으로 여러 TR을 등록하므로 경로 없이 붙는다. 실제로 붙는지는 리드가 시험 명령으로 확인한다.
- [WebSocketConnection](../../../src/roboframework/marketdata/kis_realtime.py#WebSocketConnection)은 `send_text(text: str) -> None`, `receive_text(timeout: float) -> str | None`(시간 안에 온 글, 없으면 `None`), `close() -> None`을 가진다. 끊기면 `send_text`와 `receive_text`가 `TRANSIENT`인 `MarketDataError`를 낸다.
- 보내는 프레임은 규약대로 가린다(mask). 받은 핑(ping)에는 같은 내용의 퐁(pong)으로 답하고, 조각난 글은 이어 붙이며, 이진 프레임은 UTF-8 글로 읽는다. 닫기 프레임을 받으면 끊긴 것으로 본다. 한 프레임을 읽기 시작하면 끝까지 30초 제한으로 읽는다.

#### 6.4.5 돌려주는 값

`RealtimeEvent`는 `OrderBook | Trade | IndexTick`이다. 시각은 서울 시간(`Asia/Seoul`)이고 가격, 수량, 지수, 금액은 `Decimal`이다.

- [OrderBook](../../../src/roboframework/marketdata/kis_realtime.py#OrderBook): `symbol`, `at`(그날 서울 날짜와 `BSOP_HOUR`. 호가에는 날짜 칸이 없어 받은 때의 서울 날짜를 쓴다), `asks`, `bids`(각각 [OrderBookLevel](../../../src/roboframework/marketdata/kis_realtime.py#OrderBookLevel)`(price, quantity)` 10개, 1단계부터. 호가가 없는 단계는 가격 0으로 온다), `total_ask_quantity`(`TOTAL_ASKP_RSQN`), `total_bid_quantity`(`TOTAL_BIDP_RSQN`), `hour_class`(`HOUR_CLS_CODE`, `0`이 장중).
- [Trade](../../../src/roboframework/marketdata/kis_realtime.py#Trade): `symbol`, `at`(`BSOP_DATE`와 `STCK_CNTG_HOUR`), `price`(`STCK_PRPR`), `change`(`PRDY_VRSS`, 전일 대비, 부호 있음), `volume`(`CNTG_VOL`, 그 체결의 수량), `cumulative_volume`(`ACML_VOL`), `best_ask`(`ASKP1`), `best_bid`(`BIDP1`), `side`(`CCLD_DVSN`: `1` 매수, `3` 장전, `5` 매도), `change_sign`(`PRDY_VRSS_SIGN`, 전일 대비 부호), `halted`(`TRHT_YN`, 거래정지 여부).
  - `change_sign: KisChangeSign | None`은 [KisChangeSign](../../../src/roboframework/marketdata/kis.py#KisChangeSign)이다: `1` 상한(`UPPER_LIMIT`), `2` 상승(`RISE`), `3` 보합(`FLAT`), `4` 하한(`LOWER_LIMIT`), `5` 하락(`FALL`). 비었거나 문서에 없는 값은 `None`이다. 하한가에 닿았는지는 이 값이 `LOWER_LIMIT`인지로 본다.
  - `halted: bool | None`은 `Y`면 참(정지), `N`이면 거짓(정상 거래), 비었거나 다른 값이거나 칸이 없으면 `None`이다. **`None`은 정상이 아니라 모름이다.** 부르는 쪽은 `halted is False`일 때만 정상으로 본다.
  - 읽기는 [change_sign_or_none](../../../src/roboframework/marketdata/kis.py#change_sign_or_none)과 [halted_or_none](../../../src/roboframework/marketdata/kis.py#halted_or_none)이 하며, 시세 조회([6.1.15](#6115-거래정지와-가격-제한폭))도 같은 함수를 쓴다.
  - 두 필드는 기본값이 `None`이라 이 필드를 모르던 코드와 저장된 옛 자료로 `Trade`를 만들어도 깨지지 않는다. 받는 칸은 늘리지 않으므로(최소 34칸) 칸이 36개보다 적은 체결도 받고 `halted`만 `None`으로 둔다.
- [IndexTick](../../../src/roboframework/marketdata/kis_realtime.py#IndexTick): `index: KisIndexSeries`(등록 키 `bstp_cls_code`에서), `at`(그날 서울 날짜와 `bsop_hour`), `value`(`prpr_nmix`), `change`(`bstp_nmix_prdy_vrss`), `cumulative_volume`(`acml_vol`), `cumulative_amount`(`acml_tr_pbmn`).
- 쓰는 칸(0부터 센 자리): 호가는 0 종목, 1 시각, 2 시간 구분, 3~12 매도호가, 13~22 매수호가, 23~32 매도 잔량, 33~42 매수 잔량, 43 총 매도 잔량, 44 총 매수 잔량. 체결은 0 종목, 1 시각, 2 현재가, 3 전일 대비 부호, 4 전일 대비, 10 매도호가1, 11 매수호가1, 12 체결량, 13 누적 거래량, 21 체결구분, 33 영업 일자, 35 거래정지 여부(있을 때만). 지수는 0 업종, 1 시각, 2 현재가 지수, 4 전일 대비, 5 누적 거래량, 6 누적 거래대금.
- 숫자 칸이 숫자가 아니거나 시각이 `HHMMSS`, 날짜가 `YYYYMMDD`가 아니면 `MALFORMED`다.

#### 6.4.6 시험 명령

```text
python -m roboframework.marketdata.kis_realtime watch --symbol 005930 [--seconds 30] [--paper] [--index KOSPI]
```

- [main](../../../src/roboframework/marketdata/kis_realtime.py#main)`(argv=None, *, lookup=None, http=None, connect=None) -> int`이 이 명령이다. `from_env`로 만들어 종목 하나의 호가와 체결(그리고 `--index`를 주면 그 지수)을 등록하고 `--seconds`초 동안 받은 사건을 한 줄씩 찍는다. `--paper`는 모의 키와 모의 주소를 쓴다.
- 성공하면 종료 코드 0, `MarketDataError`면(끊김 포함) 종류와 글을 표준 오류에 찍고 1이다. 다시 붙지 않는다.

#### 6.4.7 확인하지 못한 것

우리 키로 붙어 본 것은 아직 없다. 리드가 시험 명령으로 확인할 것:

- 경로 없이 붙어도 되는지(6.4.4).
- 등록 실패의 응답 모양과 코드(한도 초과, 이미 등록, 틀린 접속키 등). 지금은 `rt_cd`가 `"0"`이 아니면 실패로 본다.
- 등록 한도 41건이 실시간 시세 전체의 한도인지. 호가와 체결을 합쳐 20건이라는 [다른 사람의 글](https://algolab.co.kr/blog/kis-api-websocket-realtime-quote-2026)도 있다. 다르면 `max_subscriptions`를 낮춰 준다.
- 모의 주소에서 호가와 체결이 실제로 오는지.
- 접속키 거절의 응답 모양(`OPSP0011`, `invalid approval`). 다르면 거절이 보통의 등록 실패로 보여 그 등록만 빠진다.
- 호가의 `BSOP_HOUR`가 받은 때의 서울 날짜와 어긋나는 때(자정 넘어)가 없는지.

### 6.5 DART 공시 목록

[roboframework.marketdata.dart](../../../src/roboframework/marketdata/dart.py)에 있다. 금융감독원 전자공시 [DART 오픈API](https://opendart.fss.or.kr/)에서 공시 목록과 회사 고유번호 목록을 받는다. 종목 분석 모델(M10)에 쓸 글 자료를 공개 시각과 함께 미리 쌓기 위한 연결이다(E910, E862). 공시 조회만 하고 주문·계좌와는 관계가 없다. 원문 본문(`document.xml`)은 아직 받지 않는다. 나중에 붙일 수 있게 접수번호를 꼭 담는다. 근거는 공식 개발가이드의 [공시검색](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019001)과 [고유번호](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019018)다(2026-12-24에 읽음).

#### 6.5.1 만들기와 키

[DartDisclosureSource](../../../src/roboframework/marketdata/dart.py#DartDisclosureSource)의 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 기본값 | 뜻 |
| --- | --- | --- | --- |
| `api_key` | `str` | 없음 | DART 인증키(영문자·숫자 40자) |
| `call_interval` | `timedelta` | 1초 | 호출 사이 최소 간격([CallPacer](#612-http와-호출-간격)). 분당 한도는 공식 문서에 없다. 2026-12-26에 0.2초로 약 6,500번을 부른 뒤 받은 302를 막힌 것으로 보고 늦췄다. 그 302는 많이 불러서가 아니었던 것으로 보이지만([6.5.4](#654-오류와-한도)), 안전한 간격을 모르므로 그대로 둔다. |
| `http`, `monotonic`, `sleep` | | `None` | [6.2.1](#621-만들기와-호출-단위)과 같다. 테스트는 가짜를 넣는다. |

- 키는 `require_secret`으로 검사하고 영문자·숫자 40자가 아니면 `ValueError`다(메시지에 값을 넣지 않는다). 인코딩해도 바뀌지 않는 글자만 받으므로 주소의 키와 받은 키가 같다.
- [DartDisclosureSource.from_env](../../../src/roboframework/marketdata/dart.py#DartDisclosureSource.from_env)`(*, lookup=None, **options)`: 키를 `lookup("DART_API_KEY")`로 읽는다(`None`이면 [키 보관 설계](EngineSecrets.md)의 `get_secret`). 없거나 비었거나 `lookup`이 예외를 내면 이름만 담은 `DartAuthError`(`AUTH`)다.
- 키 숨기기: 키가 주소의 `crtfc_key` 인자로 나가므로 [6.2.1](#621-만들기와-호출-단위)의 공공데이터포털과 같이 지킨다. 요청의 `repr`에 주소를 넣지 않고, 로그에는 기능 이름·날짜·쪽만 남기고, 예외 메시지의 글에 키가 있으면 `***`로 가리고, 원인 예외를 잇지 않는다. `repr`은 `DartDisclosureSource()`다.
- `calls`(속성) `-> int`: 지금까지 보낸 HTTP 요청 수. 하루 한도를 세는 것은 부르는 쪽의 일이고, 이 값은 그 셈과 확인 명령에 쓴다.
- `MarketDataSource`를 상속하지 않는다. 시세가 아니라 글 자료이고 호출 단위(날짜 구간의 전체 공시)가 그 클래스와 맞지 않는다. 예외는 같은 `MarketDataError` 계열을 쓴다.

#### 6.5.2 공시 목록

[DartDisclosureSource.list_disclosures](../../../src/roboframework/marketdata/dart.py#DartDisclosureSource.list_disclosures)`(start: date, end: date, corp_class: DartCorpClass | None = None, disclosure_type: DartDisclosureType | None = None) -> tuple[Disclosure, ...]`은 접수일자가 `start`~`end`(둘 다 포함)인 공시를 모두 받는다. `disclosure_type`을 주면 그 유형의 공시만 받는다(재무제표를 모을 때는 `REGULAR`, 정기공시: 사업·반기·분기 보고서와 그 정정).

- 요청: `GET https://opendart.fss.or.kr/api/list.json`, 인자 `crtfc_key`, `bgn_de`, `end_de`(YYYYMMDD), `last_reprt_at=N`(정정 전 보고서도 받는다. 그때 공개된 글을 그대로 쌓기 위해서다), `sort=date`, `sort_mth=asc`, `page_no`, `page_count=100`(최대), `corp_cls`(주면), `pblntf_ty`(`disclosure_type`을 주면). `disclosure_type`을 주지 않으면 요청과 답이 앞과 똑같다(`pblntf_ty`를 보내지 않는다). `last_reprt_at=N`은 유형을 골라도 그대로이므로 정정 보고서(`[기재정정]` 등)와 정정 전 보고서가 함께 온다. 공식 문서의 글은 "N지정시 정정보고서를 포함한 제출 보고서 전체를 검색함"이다.
- 인자 검사: `date`가 아니거나 `datetime`이면 `TypeError`, `start`가 `end`보다 늦거나 구간이 90일을 넘으면 `ValueError`다. 회사를 정하지 않은 검색은 공식 문서가 3개월로 제한하기 때문이다. `corp_class`가 `DartCorpClass`가 아니거나 `disclosure_type`이 `DartDisclosureType`이 아니면 `TypeError`다.
- 한도(공식 문서 https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019001, 2026-12-26 다시 확인): "고유번호(corp_code)가 없는 경우 검색기간은 3개월로 제한"이고, 쪽당 건수는 "페이지당 건수(1~100) 기본값 : 10, 최대값 : 100", 쪽 번호는 "페이지 번호(1~n)"로 쪽 수의 한도는 적혀 있지 않다. 그래서 하루나 한 달은 한 번의 구간으로 묻고 `total_page`까지 쪽을 넘긴다. 한 달은 90일 안이다. 하루 전체 공시는 보통 수백~천여 건(10쪽 안팎), 정기공시만이면 분기 마감 달에도 그보다 훨씬 적다.
- [DartDisclosureType](../../../src/roboframework/marketdata/dart.py#DartDisclosureType)은 공식 문서의 `pblntf_ty` 열 가지다: `REGULAR`(`A` 정기), `MAJOR`(`B` 주요사항), `ISSUANCE`(`C` 발행), `OWNERSHIP`(`D` 지분), `OTHER`(`E` 기타), `AUDIT`(`F` 외부감사관련), `FUND`(`G` 펀드), `SECURITIZATION`(`H` 자산유동화), `EXCHANGE`(`I` 거래소), `FAIR_TRADE`(`J` 공정위). 한 번에 하나만 준다.
- [DartCorpClass](../../../src/roboframework/marketdata/dart.py#DartCorpClass)는 `KOSPI`(`Y`), `KOSDAQ`(`K`), `KONEX`(`N`), `OTHER`(`E`)다. 공식 문서상 한 번에 하나만 줄 수 있다. 수집은 `KOSPI`와 `KOSDAQ`을 따로 부르거나 `None`(전체)으로 불러 거른다.
- 페이지: 1쪽부터 `total_page`까지 부른다. 응답의 `page_no`가 요청과 다르거나, 받은 건수가 `total_count`와 다르거나, 남았는데 빈 쪽이 오면 `MALFORMED`다. 쪽 사이에 `total_count`가 바뀌면(받는 동안 새 공시가 들어옴) `NOT_READY`이고 부르는 쪽이 다시 부른다. 같은 접수번호가 두 번 나와도 `MALFORMED`다.
- 1쪽이 `013`(조회된 데이터 없음)이면 오류가 아니라 빈 튜플이다. 2쪽 이후의 `013`은 `MALFORMED`다.
- 돌려주는 순서는 받은 순서(접수일자 오름차순)다.

[Disclosure](../../../src/roboframework/marketdata/dart.py#Disclosure)는 공시 하나다. 모두 만들 때 검사하고 틀리면 `ValueError`(타입이 틀리면 `TypeError`)이며, 응답 행이 틀리면 그 목록 전체가 `MALFORMED`다.

| 필드 | 타입 | 응답 필드 | 규칙 |
| --- | --- | --- | --- |
| `receipt_no` | `str` | `rcept_no` | 숫자 14자리. 원문(`document.xml`)과 공시 뷰어(`https://dart.fss.or.kr/dsaf001/main.do?rcpNo=<접수번호>`)의 열쇠다. |
| `corp_code` | `str` | `corp_code` | 숫자 8자리. 회사 고유번호 |
| `corp_class` | `DartCorpClass` | `corp_cls` | `corp_class`를 주고 불렀으면 같아야 한다. |
| `corp_name` | `str` | `corp_name` | 비지 않은 글 |
| `stock_code` | `str \| None` | `stock_code` | 상장회사면 영문 대문자·숫자 6자리, 아니면(빈 글, 공백) `None` |
| `report_name` | `str` | `report_nm` | 비지 않은 글. `[기재정정]` 같은 머리말을 그대로 둔다. |
| `filer_name` | `str` | `flr_nm` | 비지 않은 글 |
| `receipt_date` | `date` | `rcept_dt` | YYYYMMDD. 요청 구간 안이어야 한다. |
| `remarks` | `str` | `rm` | 받은 글 그대로(없으면 빈 글). 글자마다 `유`(유가증권), `코`(코스닥), `채`(채권상장법인), `넥`(코넥스), `공`(공정위 공시), `연`(연결부분 포함), `정`(뒤에 정정 공시가 있음), `철`(철회)이다. `정`과 `철`은 나중에 붙으므로 같은 공시도 언제 받았는지에 따라 다르다. |

- `available_at`(속성) `-> datetime`: 이 공시를 쓸 수 있다고 보는 첫 시각. 아래 [6.5.5](#655-공개-시각).

#### 6.5.3 고유번호 목록

[DartDisclosureSource.get_corp_codes](../../../src/roboframework/marketdata/dart.py#DartDisclosureSource.get_corp_codes)`() -> tuple[DartCorpCode, ...]`은 공시대상회사 전체의 고유번호 목록을 받는다.

- 요청: `GET https://opendart.fss.or.kr/api/corpCode.xml`, 인자 `crtfc_key`뿐이다. 성공하면 본문이 ZIP 파일이고 안의 XML 하나(`CORPCODE.xml`로 알려짐)에 `<list>` 요소가 회사마다 있다.
- 본문이 ZIP이 아니면 오류 응답으로 보고 JSON이나 XML에서 `status`·`message`를 찾는다([6.5.4](#654-오류와-한도)). 둘 다 없으면 `MALFORMED`다.
- ZIP 안에 XML 파일이 정확히 하나가 아니거나, 풀린 크기가 200MB를 넘거나, XML이 깨졌거나, 회사가 하나도 없으면 `MALFORMED`다. 크기 한도는 깨진 응답이 메모리를 다 쓰지 않게 하기 위해서다.
- [DartCorpCode](../../../src/roboframework/marketdata/dart.py#DartCorpCode)는 `corp_code: str`(숫자 8자리), `corp_name: str`, `english_name: str | None`(`corp_eng_name`, 없거나 비면 `None`), `stock_code: str | None`(6자리, 비상장이면 `None`), `modify_date: date`(`modify_date`)다. 같은 고유번호가 두 번 나오면 `MALFORMED`다.
- [stock_code_map](../../../src/roboframework/marketdata/dart.py#stock_code_map)`(codes: Iterable[DartCorpCode]) -> Mapping[str, DartCorpCode]`: 종목코드가 있는 회사만 종목코드로 찾는 바꿀 수 없는 표를 만든다. 한 종목코드에 회사가 둘 이상이면 `modify_date`가 늦은 쪽을, 같으면 고유번호가 큰 쪽을 남긴다(예전에 쓰던 종목코드가 남아 있는 회사가 있을 수 있다고 보았다, 추정). 실제 목록에는 상장폐지된 회사도 종목코드를 가진 채 남아 있으므로, 이 표는 지금 상장된 종목만의 표가 아니다.

#### 6.5.4 오류와 한도

응답의 `status`가 `000`이 아니면 실패다(`013`의 빈 결과만 예외). 공식 문서의 메시지 코드표로 종류를 정한다. 확인 정도는 모두 공식 문서다.

| 코드 | 뜻 | 예외 | 종류 |
| --- | --- | --- | --- |
| `010` | 등록되지 않은 키 | [DartAuthError](../../../src/roboframework/marketdata/dart.py#DartAuthError) | `AUTH` |
| `011` | 사용할 수 없는 키(일시 사용 중지) | `DartAuthError` | `AUTH` |
| `012` | 접근할 수 없는 IP | `DartAuthError` | `AUTH` |
| `901` | 개인정보 보유기간이 끝나 쓸 수 없는 키 | `DartAuthError` | `AUTH` |
| `020` | 요청 제한 초과(공식 문서: 일반적으로 20,000건 이상) | [DartLimitError](../../../src/roboframework/marketdata/dart.py#DartLimitError) | `DAILY_LIMIT` |
| `800` | 시스템 점검으로 서비스 중지 | [DartApiError](../../../src/roboframework/marketdata/dart.py#DartApiError) | `TRANSIENT` |
| `013` | 조회된 데이터 없음 | 공시 목록 1쪽이면 빈 결과, 그 밖은 `DartApiError` | `UNKNOWN` |
| `014`, `021`, `100`, `101`, `900`, 표에 없는 코드 | 파일 없음, 회사 수 초과, 필드 값이 틀림, 부적절한 접근, 정의되지 않은 오류 | `DartApiError` | `UNKNOWN` |

- `DartApiError`는 `MarketDataError`의 하위 예외이고 `DartAuthError`, `DartLimitError`의 부모다. `status`(HTTP 상태)와 `code`(DART 코드)를 갖는다. 메시지에는 기능 이름, HTTP 상태, 코드, DART의 메시지만 넣는다.
- 코드가 없으면 HTTP 상태로 정한다([6.3](#63-에러-종류)의 표). 연결 실패와 시간 초과는 `TRANSIENT`다.
- **오류 쪽으로의 302**: 302이고 `Location`이 `opendart.fss.or.kr`(또는 상대 주소)의 `/error1.html`이면 `UNKNOWN`이고 `code`는 `error1.html`이다(예외는 `MarketDataError`). DART가 **그 요청을 거절했다**는 뜻으로만 읽는다. 글에는 요청의 모양 때문일 수 있다는 것만 적고 주소는 넣지 않는다(키가 들어 있을 수 있다). 다른 곳으로의 3xx도 `UNKNOWN`이지만 `code`가 없다.
  - **잰 것**(2026-12-27 밤, 진짜 DART의 다중회사 주요계정). 같은 100곳을 번갈아 다섯 번씩 물으니(네 번은 2026년 1분기, 한 번은 2025년) 고유번호 사이의 쉼표를 `%2C`로 바꾼 요청은 다섯 번 모두 302, 쉼표 그대로는 다섯 번 모두 200이었다. `%2C`여도 그 가운데 앞 90곳, 뒤 99곳, 차례를 뒤집은 100곳과 다른 100곳은 200이었고 앞 99곳은 302였다. 그래서 길이나 회사 수가 아니라 주소의 글의 어떤 모양에 걸리는 것으로 보인다. **정확한 규칙은 모른다.** 쉼표를 그대로 보내면 다시는 걸리지 않는다는 보장도 없다.
  - `User-Agent`가 없는 요청도 302였다. 같은 때 공시 목록과 회사 정보는 `User-Agent`가 있으면 200이었다. 우리 요청은 표준 라이브러리가 붙이는 `User-Agent`로 나간다.
  - 2026-12-26 15:12부터 받은 302를 앞서 "모든 요청에 주었다"고 적은 것은 맞지 않았고, "많이 불러 막힌 것일 수 있다"는 짐작은 그렇게 볼 근거가 없었다. 한 시간마다 확인하던 요청은 `User-Agent`가 없는 것이었고, 27일 아침 평소의 공시 수집은 됐다. 재무 수집이 멈춘 것은 위의 묶음에 걸린 탓으로 보인다. 많이 부르면 302로 막는지는 본 적이 없어 모른다.
  - `DAILY_LIMIT`이 아닌 까닭: 부르는 쪽이 그날 수집을 통째로 멈추는 종류인데, 걸린 것은 요청 하나이고 다른 요청은 같은 때 됐다. `TRANSIENT`가 아닌 까닭: 같은 요청을 다시 보내도 같은 답이었다. `AUTH`, `INSTRUMENT`, `MALFORMED`의 뜻과도 다르다.
  - 부르는 쪽이 할 일: 그 묶음만 받지 못한 것으로 적고 다음 묶음으로 넘어간다. 같은 요청을 곧바로 되풀이하지 않는다. 서로 다른 요청이 잇달아 이 답을 받으면 묶음의 탓이 아닐 수 있으므로 멈춘다. 자료 없음(`013`)으로 적으면 안 된다.
- 부르는 쪽은 `AUTH`와 `DAILY_LIMIT`이면 그날 수집을 멈추고 사용자에게 알린다. 이 구현은 스스로 다시 부르지 않는다.
- 호출 한도: 공식 문서는 `020`의 설명에 "일반적으로 20,000건 이상의 요청"이라고만 적는다. 키마다 다르게 설정될 수 있다고 한다. 분당 한도와 한도가 풀리는 시각은 공식 문서에서 찾지 못했다. 하루 공시는 수백 건에서 천여 건(2026-12-23은 704건, [6.5.7](#657-확인한-것과-남은-추정))이라 하루치 목록은 열 번 안팎(100건씩)이면 되고, 고유번호 목록은 한 번이다. 같은 키를 다른 수집(재무제표 등)과 나눠 쓰면 횟수가 합쳐진다.

#### 6.5.5 공개 시각

목록에는 접수일자만 있고 시각이 없다. 접수번호의 앞 8자리도 날짜일 뿐이고, 접수일자와 다를 수도 있다(정정 공시에서 앞 8자리가 전날인 것을 실제 응답에서 보았다). 그래서 접수번호로 날짜를 짐작하지 않고 `rcept_dt`만 쓴다. 그래서 보수적으로 **접수일 다음 날 0시(한국 시각)에 공개된 것**으로 본다. `Disclosure.available_at`이 이 값이다.

- t일 결정에는 `available_at`이 결정 시각 이전인 공시, 곧 t일보다 앞선 날에 접수된 공시만 쓴다. 매일 아침(07:30) 만드는 목표에는 전날까지의 공시가 들어간다.
- 같은 날 장 마감(15:30) 뒤로 보지 않는 까닭: 장 마감 뒤에 접수되는 공시가 많아, 그렇게 보면 그날 종가 결정에 아직 나오지 않은 공시가 섞인다. 장중 공시가 그날 반영되지 않는 손해는 미래 정보가 섞이는 위험보다 작다고 보았다.
- 실제 공개 시각이 필요하면 나중에 공시 뷰어나 원문에서 시각을 얻는 방법을 따로 찾는다. 이것은 리드에게 올린 결정이다.

#### 6.5.6 확인 명령

리드가 키를 확인하는 명령이다. 키는 `from_env`로 읽는다.

```text
python -m roboframework.marketdata.dart list --date <YYYY-MM-DD> [--corp-class Y|K|N|E]
python -m roboframework.marketdata.dart corp-codes
```

- [main](../../../src/roboframework/marketdata/dart.py#main)`(argv=None, *, lookup=None, http=None) -> int`이 이 명령이다. `lookup`과 `http`는 테스트가 가짜를 넣는 자리다.
- `list`는 그날 하루의 공시를 받아 건수, 시장별 건수, 비고 글자별 건수, HTTP 호출 수, 첫 공시 하나를 찍는다. `corp-codes`는 회사 수, 종목코드가 있는 회사 수, 종목코드 표의 크기, HTTP 호출 수, 상장회사 하나를 찍는다. 키는 찍지 않는다.
- 성공하면 0, `MarketDataError`나 `ValueError`면 종류와 글을 표준 오류에 찍고 1이다.

#### 6.5.7 확인한 것과 남은 추정

2026-12-24에 리드의 허락으로 실제 키로 두 번 불렀다(확인 명령).

- 공시 목록: 2026-12-23 하루(법인구분 없이) 704건, HTTP 8번(100건씩 8쪽). 시장별 KOSPI 219, KOSDAQ 243, KONEX 6, OTHER 236. 비고 글자는 `공` 88, `코` 101, `유` 79, `정` 7, `넥` 1이었다. 필드 모양은 [6.5.2](#652-공시-목록)의 표와 같았고 모든 행이 검사를 통과했다. 접수번호의 앞 8자리가 접수일자와 다른 정정 공시가 있었다.
- 고유번호 목록: 회사 120,400개, 종목코드가 있는 회사 4,032개, 종목코드 표 4,032개(한 종목코드에 회사가 둘인 경우는 없었다). HTTP 1번. 종목코드가 있는 회사에 상장폐지된 회사(최종변경일자 2017년)도 있었다.

아래는 아직 추정이다. 어긋나면 이 절을 먼저 고친다.

- 오류 응답의 모양: 고유번호 목록의 오류가 JSON인지 XML인지 공식 문서에 없어 둘 다 읽는다. 실제 오류 응답은 보지 않았다.
- 분당 한도와 하루 한도가 풀리는 시각.

### 6.6 DART 분기 재무

[DartDisclosureSource.get_multi_accounts](../../../src/roboframework/marketdata/dart.py#DartDisclosureSource.get_multi_accounts)`(corp_codes: Sequence[str], business_year: int, report: DartReport) -> tuple[DartAccount, ...]`은 회사 여러 곳(1~100곳)의 한 사업연도, 한 보고서의 주요 계정을 한 번에 받는다(I82). 시세 밖의 자료(수익성, 실적 놀람)를 2015년부터 미리 모으기 위한 것이다(`reference/research/새자료조사.md` 1절, 6절). 저장과 통계량은 data와 models가 한다. 읽기는 [dart_financials](../../../src/roboframework/marketdata/dart_financials.py)에 있다. 근거는 공식 개발가이드의 [다중회사 주요계정](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019017)과 [공시검색](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019001)이다(2026-12-26에 읽음).

- **요청**: `GET https://opendart.fss.or.kr/api/fnlttMultiAcnt.json`, 인자 `crtfc_key`, `corp_code`(고유번호를 쉼표로 이음. 쉼표는 `%2C`로 바꾸지 않고 그대로 보낸다. 바꾸면 어떤 묶음을 DART가 302로 거절한다([6.5.4](#654-오류와-한도)). 다른 값은 보통대로 바꾼다), `bsns_year`(네 자리), `reprt_code`. 키, 호출 간격, `calls`의 셈은 [6.5.1](#651-만들기와-키)과 같다(한 번 부르면 1건). 하루 한도(키 하나에 약 20,000건)는 공시 목록과 함께 센다. 회사 100곳씩이면 사업연도 12개 × 보고서 넷 × 약 40묶음 = 약 2,000건이다.
- **인자 검사**(HTTP를 부르기 전): `corp_codes`는 숫자 8자리 글의 목록(글 하나를 그대로 주면 `TypeError`)이고 1~100개이며 같은 번호가 두 번 있으면 `ValueError`다. 공식 문서상 100곳을 넘으면 `021`이다. `business_year`는 `int`(참·거짓은 아님)이고 2015 이상 2100 이하다(공식 문서: 2015년 이후부터 정보 제공). `report`는 [DartReport](../../../src/roboframework/marketdata/dart_financials.py#DartReport)다: `Q1`(1분기보고서 `11013`), `HALF`(반기보고서 `11012`), `Q3`(3분기보고서 `11014`), `ANNUAL`(사업보고서 `11011`).
- **답**: 본문이 너무 깊게 겹친 JSON이라 읽을 수 없으면(`RecursionError`) `MALFORMED`다(공시 목록과 고유번호 목록의 오류 답도 같다). `status`가 `013`(조회된 데이터 없음)이면 빈 튜플이다. 그 밖의 오류는 [6.5.4](#654-오류와-한도)의 종류다(`020`은 `DartLimitError`(`DAILY_LIMIT`), `021`(회사 수 초과)은 `UNKNOWN`). `list`가 목록이 아니거나 줄이 틀리면 그 답 전체가 `MALFORMED`다. 줄은 받은 차례로 돌려준다.
- **엄격히 읽음**: 줄마다 아래 칸을 읽는다. 모르는 모양은 조용히 버리지 않고 `MALFORMED`다. 물은 고유번호가 아닌 회사, 네 자리 숫자가 아닌 사업연도, 물은 것과 다른 보고서, `CFS`·`OFS`가 아닌 `fs_div`, `BS`·`IS`가 아닌 `sj_div`, 14자리 숫자가 아닌 접수번호, 앞 8자리가 날짜가 아닌 접수번호가 그렇다. 칸이 글이 아니어도 실패다(`null`은 빈 글로 읽는다).
- **물은 해가 아닌 줄**: 네 자리이지만 물은 것과 다른 사업연도의 줄이 하나라도 있는 (회사, 접수번호)는 물은 해의 줄까지 통째로 버린다. 다른 회사와 다른 접수번호의 줄은 그대로 준다. 실제 DART가 2024년 사업보고서를 물었을 때 한 회사(`00442455`)의 접수번호 `20260324000091`을 2024와 2025의 줄로 함께 주었고 둘 다 기간 끝이 2025.12.31이었다(2025년을 물어도 같음. 2026-12-26에 봄). 어느 해의 값인지 믿을 수 없어 쓰지 않는다. 답 전체를 실패로 보면 회사 100곳이 함께 막힌다. 버린 (회사, 접수번호)마다 경고 로그 한 줄에 물은 해, 보고서, 고유번호, 접수번호, 온 해들을 적는다(키는 읽는 쪽에 오지 않는다). 버릴 줄도 나머지 칸은 똑같이 엄격히 읽으며, 틀리면 `MALFORMED`다. 모두 버리면 빈 튜플이다.
- **금액**: 앞뒤 공백을 떼고, 쉼표(세 자리마다)와 앞의 `-`(음수)를 읽어 정수로 둔다(`'156,976,839,000,000'`, `'-1,234'`, `'1234'`). 빈 글과 `-` 하나는 `None`이다(0으로 읽지 않는다). 세 자리마다가 아닌 쉼표, 소수점, 괄호의 음수, 지수, 그 밖의 글은 실패다. 통화(`currency`)는 받은 글 그대로다. 원이 아닌 통화를 바꾸지 않는다.

[DartAccount](../../../src/roboframework/marketdata/dart_financials.py#DartAccount)는 계정 한 줄이다.

| 필드 | 타입 | 응답 칸 | 규칙 |
| --- | --- | --- | --- |
| `corp_code` | `str` | `corp_code` | 숫자 8자리. 물은 회사여야 한다 |
| `stock_code` | `str \| None` | `stock_code` | 영문 대문자·숫자 6자리, 비거나 공백이면 `None` |
| `receipt_no` | `str` | `rcept_no` | 숫자 14자리. 이 값을 낸 보고서의 접수번호다 |
| `receipt_no_date` | `date` | `rcept_no`의 앞 8자리 | 접수번호에서 읽은 날. 이 답에는 접수일 칸이 없다. 정정 공시에서는 접수일(`rcept_dt`)과 하루 다를 수 있다([6.5.5](#655-공개-시각)) |
| `business_year` | `int` | `bsns_year` | 물은 사업연도 |
| `report` | `DartReport` | `reprt_code` | 물은 보고서 |
| `basis` | [DartStatementBasis](../../../src/roboframework/marketdata/dart_financials.py#DartStatementBasis) | `fs_div` | `CONSOLIDATED`(`CFS`, 연결) 또는 `SEPARATE`(`OFS`, 별도) |
| `statement` | [DartStatement](../../../src/roboframework/marketdata/dart_financials.py#DartStatement) | `sj_div` | `BALANCE_SHEET`(`BS`) 또는 `INCOME_STATEMENT`(`IS`) |
| `account_name` | `str` | `account_nm` | 받은 글 그대로(공백도 그대로). 같은 뜻의 계정도 회사마다 이름이 다를 수 있어 맞추는 것은 쓰는 쪽의 일이다. 매출총이익은 이 기능에 없다 |
| `current_name`, `current_period` | `str` | `thstrm_nm`, `thstrm_dt` | 당기의 이름과 기간 글(`'제 50 기반기말'`, `'2018.06.30 현재'`) |
| `current_amount` | `int \| None` | `thstrm_amount` | 당기 금액 |
| `current_cumulative_amount` | `int \| None` | `thstrm_add_amount` | 당기 누적 금액. 칸이 없으면 `None` |
| `prior_name`, `prior_period` | `str` | `frmtrm_nm`, `frmtrm_dt` | 전기의 이름과 기간 글. 칸이 없으면 빈 글 |
| `prior_amount`, `prior_cumulative_amount` | `int \| None` | `frmtrm_amount`, `frmtrm_add_amount` | 전기 금액과 누적. 칸이 없으면 `None` |
| `before_prior_name`, `before_prior_period`, `before_prior_amount` | `str`, `str`, `int \| None` | `bfefrmtrm_nm`, `bfefrmtrm_dt`, `bfefrmtrm_amount` | 전전기. 공식 문서상 사업보고서에만 온다. 칸이 없으면 빈 글과 `None` |
| `order` | `int \| None` | `ord` | 계정의 보이는 차례. 빈 글이면 `None` |
| `currency` | `str` | `currency` | 통화 단위, 받은 글 그대로 |

- **확인 명령**: `python -m roboframework.marketdata.dart accounts --corp-code <고유번호> [--corp-code …] --year <YYYY> --report Q1|HALF|Q3|ANNUAL`. [main](../../../src/roboframework/marketdata/dart.py#main)이 줄 수, HTTP 호출 수, 회사별 줄 수, 회사별 접수번호, 통화, 앞의 세 줄을 찍는다. 키는 찍지 않는다. 리드가 아래의 실제 확인에 쓴다.
- 키 숨기기는 [6.5.1](#651-만들기와-키)과 같다. 로그에는 기능 이름, 사업연도, 보고서, 회사 수만 남긴다.
- 필수 칸은 `corp_code`, `stock_code`, `rcept_no`, `bsns_year`, `reprt_code`, `fs_div`, `sj_div`, `account_nm`, `thstrm_nm`, `thstrm_dt`, `thstrm_amount`, `currency`다. 없으면 실패다. 나머지는 없으면 위의 빈 값이다. `corp_code`는 공식 문서의 응답 칸 표에 없지만 실제 답의 모든 줄에 있었다(상장 4,033곳 × 네 분기).
- 손익의 `thstrm_dt`는 `thstrm_amount`가 석 달치인 반기와 3분기에도 **회계연도 첫날부터의 누적 기간**이다(실제 답, 2018·2023·2025년). 사업보고서에는 `thstrm_add_amount`가 없다. `당기순이익(손실)` 줄은 한 보고서에 두 번 오고 값이 같았다(9,073건 모두).

**언제 쓸 수 있는가와 정정.**

- 값을 쓸 수 있는 때는 그 보고서의 **접수일의 다음 거래일부터**다(회계 기간의 끝날이 아니다). 접수일에는 시각이 없고 장 마감 뒤에도 접수되기 때문이다([6.5.5](#655-공개-시각)). 접수일은 공시 목록에서 같은 접수번호의 `rcept_dt`로 읽는다. 공시 목록을 받지 않았으면 `receipt_no_date`를 쓰되, 정정 공시는 하루 이를 수 있어 그다음 거래일보다 하루 더 늦춰 쓰는 쪽이 안전하다(짐작).
- **정정 뒤의 값이 옛 분기에 섞일 수 있다.** 이 기능은 보고서마다 한 벌만 주고, 정정이 있었으면 **마지막 정정판**의 값과 그 접수번호를 준다(공식 문서에는 없고 리드가 실제로 확인함: 한국전력 2022년 사업보고서는 처음 `20230320001084`, 정정 둘, 이 기능은 `20230525000309`). 정정의 몫은 2017년 사업 21%, 반기 7%, 분기 8%, 2023년 사업 26%, 반기 11%, 분기 6%였다. 그러면 정정 전에 시장이 보았던 값이 아니다. 지난 날을 한꺼번에 받으면 이 차이가 앞날을 본 실수가 된다.
- **정정을 가리는 방법(권함)**: 회사마다 공시 목록([6.5.2](#652-공시-목록)과 같은 `list.json`)을 `corp_code`, `pblntf_ty=A`(정기공시), `last_reprt_at=N`으로 받는다. 공식 문서: `last_reprt_at`은 "기본값: N (N지정시 정정보고서를 포함한 제출 보고서 전체를 검색함)", `corp_code`를 주면 검색 기간의 3개월 제한이 없다. 정기공시의 상세 유형은 `A001` 사업보고서, `A002` 반기보고서, `A003` 분기보고서다.
  - 받은 재무의 `receipt_no`가 그 회사, 그 기간 보고서의 처음 접수번호(머리말 `[기재정정]` 등이 없는 것)와 같으면 정정이 없는 값이고, 처음 접수일의 다음 거래일부터 쓴다.
  - 다르면 정정 뒤의 값이다. 이 값은 그 정정 접수번호의 `rcept_dt` 다음 거래일부터만 쓰고, 그 앞의 날에는 쓰지 않는다(정정 전 값은 이 기능으로 받을 수 없다). 처음 보고서의 비고(`rm`)에 `정`(본 보고서 제출 후 정정신고가 있음)이 붙어 있는 것으로도 정정이 있었음을 안다.
  - 보고서마다 접수번호를 열쇠로 저장하고, 나중에 다시 받아 접수번호가 바뀌었으면 새 판으로 따로 저장한다(덮어쓰지 않는다).
- **실제로 확인한 것**(2026-12-26, 리드, 상장 4,033곳을 네 분기로 165번 불러 오류 0):
  - 정정이 있으면 마지막 정정판의 접수번호와 값만 온다(위). 정정 앞의 값은 [6.7](#67-dart-xbrl-원본-재무)의 XBRL로 받는다.
  - 모든 줄에 `corp_code`가 있다. 자료가 없는 회사가 섞여도 `013`이 아니라 있는 회사의 줄만 온다. 그래서 받은 줄에 없는 회사는 그 보고서의 자료가 없는 회사다.
  - 이 함수는 받은 줄을 그대로 돌려주고 가리지 않는다. 답에서 빠진 회사(물었는데 줄이 없는 회사)와 칸이 모두 똑같은 줄이 두 번 온 것은 **저장하는 쪽이 가린다**(빠진 회사는 그 보고서의 자료가 없는 것으로 적고, 똑같은 줄은 하나만 둔다).
  - 통화는 `KRW` 밖에 `CNY`, `USD`, `HKD`, `JPY`, `GBP`가 있다. 비율은 같은 통화끼리만 셈한다.
  - 분기 보고서의 `thstrm_amount`는 석 달치이고 `thstrm_add_amount`가 누적이다. 1분기는 둘이 같고, 사업보고서에는 누적 칸이 없다.
  - 12월 결산이 아닌 회사는 `bsns_year`가 회계연도의 첫 해가 아니며 보고서마다 다르게 붙을 수 있다(3월 결산 039670: 2023년 1분기가 2023-04~06, 2023년 사업보고서가 2022-04~2023-03). 기간은 `current_period` 글로만 맞춘다.
  - 금융회사(은행, 보험, 증권, 지주)는 2023년 3분기 앞의 값이 없다(12곳에서 2015~2023년 반기가 모두 빈 답).
  - 자료가 있는 회사는 2016년 1분기 1,772곳, 2018년 반기 1,965곳, 2023년 사업 2,671곳이다. 2015년은 사업보고서만, 2016년 1분기부터 분기도 온다.

### 6.7 DART XBRL 원본 재무

[DartDisclosureSource.get_xbrl_accounts](../../../src/roboframework/marketdata/dart.py#DartDisclosureSource.get_xbrl_accounts)`(receipt_no: str, report: DartReport) -> tuple[DartXbrlAccount, ...]`은 접수번호 하나의 재무제표 원본 파일(XBRL)을 받아 우리가 쓰는 계정 일곱만 읽는다(I82 둘째). [6.6](#66-dart-분기-재무)의 다중회사 주요계정은 마지막 정정판만 주므로, 정정 앞의 처음 판 값을 그 판의 접수번호로 얻으려는 것이다. 읽기는 [dart_xbrl](../../../src/roboframework/marketdata/dart_xbrl.py)에 있다. 근거는 공식 개발가이드의 [재무제표 원본파일(XBRL)](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019019)과 [단일회사 전체 재무제표](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019020)(계정ID는 XBRL 표준계정ID이고, 아니면 "-표준계정코드 미사용-")이다(2026-12-26에 읽음). XBRL의 문맥(context), 기간, 차원(segment의 `xbrldi:explicitMember`), 단위, `xsi:nil`, 이름표 링크베이스는 XBRL 2.1과 차원 1.0 규격의 일반 구조다.

- **요청**: `GET https://opendart.fss.or.kr/api/fnlttXbrl.xml`, 인자 `crtfc_key`, `rcept_no`(14자리), `reprt_code`. 성공하면 본문이 ZIP이다. 키, 호출 간격, `calls`는 [6.5.1](#651-만들기와-키)과 같고 한 번에 1건이다. 공식 가이드상 2015년 이후 정기보고서다.
- **인자 검사**(부르기 전): `receipt_no`는 숫자 14자리 글, `report`는 `DartReport`다. 틀리면 `TypeError`·`ValueError`다.
- **답**: 본문이 ZIP이 아니면 [6.5.3](#653-고유번호-목록)처럼 JSON이나 XML의 `status`를 찾는다. `014`(파일이 존재하지 않습니다)면 빈 튜플이다. 그 밖은 [6.5.4](#654-오류와-한도)의 종류다(`013`도 오류다). HTTP 200인데 오류 상태도 ZIP도 아니면(`000`인데 ZIP이 아님 포함) `MALFORMED`다. ZIP이나 XML을 읽다 틀리면 `MALFORMED`다. XML은 재귀 없이 읽어 아주 깊은 XML도 멈추지 않는다(만일의 `RecursionError`도 `MALFORMED`로 바꾼다).
- [DartDisclosureSource.get_xbrl_file](../../../src/roboframework/marketdata/dart.py#DartDisclosureSource.get_xbrl_file)`(receipt_no, report) -> bytes | None`: 같은 요청으로 ZIP의 바이트만 돌려준다(`014`면 `None`). 확인 명령이 두 판의 파일이 같은지 보는 데 쓴다.

**ZIP과 XML의 안전.** [parse_xbrl_zip](../../../src/roboframework/marketdata/dart_xbrl.py#parse_xbrl_zip)`(body, receipt_no, report)`가 읽는다.

- ZIP의 항목은 500개까지, 풀린 크기는 파일 하나 50MB, 합계 100MB까지다. 적힌 크기를 믿지 않고 한도보다 1바이트 더 읽어 본다. 넘으면 `MALFORMED`다.
- 인스턴스 문서(이름이 `.xbrl`로 끝나는 것)는 정확히 하나여야 한다. 한국어 이름표는 하나까지 읽는다(없으면 회사 계정의 이름표 찾기를 하지 않는다). ZIP 안 이름의 마지막 조각(옛 파일은 폴더를 역슬래시로 나눈다)이 `…lab-ko.xml`(2024년 접수부터, `entity00378363_2024-03-31_lab-ko.xml`)이거나 `lab_…-ko_….xml`(2023년 접수까지, `labels\lab_00126380-ko_2011-04-30.xml`)인 것이다. 다른 파일(스키마, 표시·계산·정의 링크베이스, 영문 이름표)은 읽지 않는다.
- 글 조각(문자 참조 `&#65;`의 되풀이처럼 한 글자씩 오는 것)은 목록에 모았다가 요소가 끝날 때 한 번에 잇는다. 이어 붙이기가 조각 수의 제곱으로 느려져 수십 KB의 ZIP으로 수십 분 멈추지 않게 하기 위해서다(5MB의 참조 되풀이가 몇 초 안에 끝나는 시험).
- XML에 `<!DOCTYPE`나 `<!ENTITY`가 있으면 읽기 전에 `MALFORMED`다. 외부 엔터티와 엔터티 늘리기(billion laughs)를 열지 않기 위해서다. 스키마나 링크를 따라 밖의 파일을 부르지 않는다. 깨진 XML도 `MALFORMED`다.

**계정과 개념.** [DartXbrlItem](../../../src/roboframework/marketdata/dart_xbrl.py#DartXbrlItem)이 일곱 계정이다. 개념(concept)은 이름 공간과 이름으로 맞춘다. 이름 공간은 옛 IFRS(`http://xbrl.iasb.org/taxonomy/2010-04-30/ifrs`, 접두어 `ifrs`, 견본의 2016~2019년 접수)와 새 IFRS(`http://xbrl.ifrs.org/taxonomy/<날짜>/ifrs-full`, 접두어 `ifrs-full`, 2020년 접수부터)를 같은 `ifrs`로 보고(두 호스트 `xbrl.iasb.org`, `xbrl.ifrs.org` 모두), 파일이 접두어 `dart`로 선언한 이름 공간을 DART 확장으로 본다. 둘이 아닌 이름 공간은 회사가 만든 확장이다.

| 계정 | 뜻 | 표준 개념(차례대로 찾음) | 회사 계정의 한국어 이름표(공백을 빼고 같음) |
| --- | --- | --- | --- |
| `TOTAL_ASSETS` | 자산총계 | `ifrs:Assets` | 자산총계 |
| `TOTAL_LIABILITIES` | 부채총계 | `ifrs:Liabilities` | 부채총계 |
| `TOTAL_EQUITY` | 자본총계 | `ifrs:Equity` | 자본총계 |
| `REVENUE` | 매출액 | `ifrs:Revenue` | 매출액, 수익(매출액), 영업수익 |
| `OPERATING_INCOME` | 영업이익 | `dart:OperatingIncomeLoss`, `ifrs:ProfitLossFromOperatingActivities` | 영업이익, 영업이익(손실), 영업손실 |
| `PRETAX_INCOME` | 법인세비용차감전순이익 | `ifrs:ProfitLossBeforeTax` | 법인세비용차감전순이익, 법인세비용차감전순이익(손실), 법인세차감전순이익, 법인세차감전순이익(손실) |
| `NET_INCOME` | 당기순이익 | `ifrs:ProfitLoss` | 당기순이익, 당기순이익(손실), 분기순이익, 분기순이익(손실), 반기순이익, 반기순이익(손실) |

- 표준 개념의 값이 있으면 그것을 쓴다. 같은 뜻의 표준 개념이 둘 이상 값을 가지면(영업이익의 `dart:OperatingIncomeLoss`와 `ifrs:ProfitLossFromOperatingActivities`, 한 파일에 `ifrs`와 `ifrs-full`이 함께 있음) 모두 견주어, 같은 칸(당기·누적·통화)에 서로 다른 값이 있으면 파일이 아니라 **그 계정만** 모름으로 한다(금액 `None`, `problem`에 까닭). 같으면 표의 차례로 앞의 개념을 쓴다. **두 개념이 당기와 누적을 나눠 가지면**(한쪽은 당기만, 다른 쪽은 누적만, I82 다듬기 (3)) 앞의 개념의 빈 칸을 뒤의 개념의 값으로 채우고 `concept`에 둘을 `+`로 잇는다(`dart_OperatingIncomeLoss+ifrs-full_ProfitLossFromOperatingActivities`). 표의 개념은 같은 계정의 같은 뜻으로 고른 것이라 칸을 비우는 것보다 낫고, 겹치는 칸이 하나라도 다르면 위처럼 모름이므로 서로 다른 뜻을 섞지 않는다. 이름표로 찾은 회사 계정 둘에도 같은 규칙을 쓴다(겹치는 칸이 다르면 모름, 나눠 가지면 채움, 같은 값이면 앞의 것). 없을 때만 회사 계정에서 이름표(표준 이름표 역할 `http://www.xbrl.org/2003/role/label`, 한국어)가 위의 글과 같은 것을 찾는다. 이름표의 열쇠는 링크베이스 `loc`의 `xlink:href` 조각(`#` 뒤)이고, 사실의 `<접두어>_<이름>`과 맞춘다(DART 파일의 요소 id 관례, 짐작). 찾은 회사 계정이 둘 이상이고 값이 다르면 고르지 않고 그 계정만 모름이다(`problem`에 까닭).
- 다른 IFRS 개념(예: `RevenueFromContractsWithCustomers`)이나 금융회사의 영업수익 개념은 표준으로 찾지 않는다. 금융회사는 [6.6](#66-dart-분기-재무)에서 보듯 2023년 3분기 앞의 값이 없어 이 길로도 맞출 값이 적다.
- 못 찾은 계정도 줄을 만들고 금액을 `None`, `concept`를 `None`으로 밝힌다. 못 찾은 것(`problem`이 `None`)과 값이 어긋나 모르는 것(`problem`이 있음)을 가린다.

**문맥과 기간.**

- 연결·별도는 문맥의 차원 `ConsolidatedAndSeparateFinancialStatementsAxis`(IFRS 이름 공간)의 값 `ConsolidatedMember`(연결) 또는 `SeparateMember`(별도)로 가른다. 차원은 2023년 접수까지의 파일은 `<scenario>`에, 2024년 접수부터는 `<entity><segment>`에 있다(견본 15개로 확인). 둘을 합쳐 이 차원 하나만 있는 문맥만 읽는다. 다른 차원이 더 있는 문맥(자본 구성요소 `ComponentsOfEquityAxis`, `dart-gcd:PeriodAxis` 등)과 차원이 없는 문맥은 읽지 않는다.
- **조용히 비우지 않는다**: 파일은 있는데 읽을 문맥이 하나도 없거나, 일곱 계정이 연결·별도 모두 당기·누적 값이 하나도 없고 `problem`도 없으면 빈 결과가 아니라 `MALFORMED`다. 처음 판에서 옛 파일이 모두 빈 답이던 결함(`<scenario>`를 읽지 않음)이 다시 숨지 않게 하기 위해서다. 빈 결과는 `014`(파일 없음, 리드가 본 비율 약 10%)뿐이다.
- 이번 기간의 끝날은 읽는 문맥(위의 차원 하나)의 기간 끝날 가운데 가장 늦은 날이다. 조용히 틀리지 않게 둘을 맞춰 본다. 어긋나면 `MALFORMED`다.
  - 문서 정보의 끝날: `dart-gcd:DocumentPeriodEndDate` 가운데 문맥의 차원이 `dart-gcd:PeriodAxis` = `PeriodCoveredbytheReportofCurrentFiscalYearorQuarterorHalfYearMember` 하나인 값(견본 15개 모두에 있음. 2024년 접수 파일에도 있다)이 있으면 그날과 같아야 한다. 그런 값이 서로 다르면 그것도 `MALFORMED`다. 없으면 이 맞춤은 건너뛴다.
  - 문서의 종류: 같은 `PeriodAxis` 이번 기간 문맥의 id 앞머리 `CFY<연도>d<종류>`(견본 15개 모두: `FQA` 1분기, `HYA` 반기, `TQA` 3분기, `FY` 사업)가 있으면 `report`와 같아야 한다(DART의 id 관례, 짐작). 없으면 건너뛴다.
  - 그 끝날에 끝나는 기간 문맥이 없으면 `MALFORMED`다. 늦은 날의 엉뚱한 문맥이 끝날이 되는 것을 이것과 문서 정보의 끝날로 막는다.
  - 보고서와 손익 기간: 그 끝날에 끝나는 기간 문맥 가운데 가장 긴 것의 길이를 `report`의 기간(`Q1` 80~100일, `HALF` 170~190일, `Q3` 260~280일, `ANNUAL` 350~380일)과 견준다. **길면** `MALFORMED`다(반기 파일을 `Q1`로 읽어 누적이 석 달치가 되는 경우. 리드가 실제로 본 틀린 값은 모두 이쪽이었다). **짧으면** 거절하지 않는다. 신설·분할·SPAC의 짧은 첫 회계 기간(실제: 20160330000912의 275일), 여섯 달이나 석 달 결산(20230817000147의 182일, 20241022000280의 92일), 석 달치 문맥만 있는 반기 파일(20230814001459의 91일)이 그렇다. 있는 기간의 값과 그 기간의 첫날·날 수를 돌려주고, 없는 누적은 `None`으로 둔다(아래). 재무상태표 계정은 그대로 준다.
  - 줄마다 `report_length_ok`에 가장 긴 기간이 보고서의 길이에 드는지를 담는다(파일 하나에 같은 값). 짧은 쪽이 보고서를 잘못 준 것(예: 분기 파일을 사업보고서로 부름)일 수도 있다. 위의 문서 종류가 있으면 그것으로 막는다. 없는 파일에서는 가리지 못하므로, **부르는 쪽이 `report_length_ok`와 `current_days`·`cumulative_days`로 가린다**(거짓이면 짧은 회계 기간이거나 문맥이 모자란 파일이거나 보고서를 잘못 준 것이다).
  - **견줄 때의 규칙**(I82 다듬기 (2)): 부르는 쪽은 **그 칸의 날 수가 표준 범위(석 달 80~100, 누적 170~190과 260~280, 사업 350~380)에 들 때만 다른 줄과 견준다**(다중회사 주요계정, 같은 회사의 다른 판, 앞뒤 분기의 차로 낸 분기 값). 범위 밖의 칸(짧은 첫 회계 기간, 석 달 결산의 누적 등)은 같은 이름의 칸이어도 다른 길이의 값이라 견주면 틀린 차이가 난다. 이 읽기는 견주지 않고 날 수만 담는다.
- 재무상태표 계정(`TOTAL_*`)은 이번 끝날의 시점(instant) 값이 `current_amount`이고 누적과 기간 칸은 `None`이다.
- 손익 계정은 끝날이 이번 기간의 끝날인 기간 문맥만 보고, 길이(끝날 − 시작날 + 1일)로 고른다. 고른 기간의 첫날과 날 수를 `current_start`·`current_days`, `cumulative_start`·`cumulative_days`에 담는다.
  - `Q1`: 80~100일 기간이 당기이고 누적도 같은 값이다(다중회사 주요계정의 1분기와 같다). 그런 기간이 없고 가장 긴 기간이 80일보다 짧으면(짧은 첫 분기) 그 기간이 당기이자 누적이다.
  - `HALF`, `Q3`: 80~100일이 당기(석 달치), 170~190일(반기)·260~280일(3분기)이 누적이다. 누적 길이의 기간이 없고 가장 긴 기간이 100일보다 길고 누적 길이보다 짧으면 그 기간이 누적이다(짧은 회계연도의 처음부터). 석 달치만 있으면 누적은 `None`이다.
  - `ANNUAL`: 350~380일이 당기이고 누적은 `None`이다(다중회사 주요계정의 사업보고서에 누적 칸이 없는 것과 같다). 그런 기간이 없으면 가장 긴 기간(350일보다 짧은 회계연도 전체)이 당기다.
  - 맞는 기간이 없으면 `None`이다.
  - **석 달 기간이 둘이면**(I82 다듬기 (1)): 이번 끝날에 끝나는 80~100일 기간 문맥이 둘 이상이면(예: 시작날이 하루 다른 91일과 92일) 당기 값은 가장 이른 시작의 기간에서 읽고 `current_start`·`current_days`도 그 기간이다. 다른 석 달 기간에 그 계정의 값이 있고 다르면 그 계정만 모름이다(`problem`: `… has different values for two three-month periods ending <끝날>`). **같은 뜻의 개념 사이에서도 견준다**(I82 드문 틈 (1)): 앞 개념이 92일 기간에만 40, 뒤 개념이 91일 기간에만 41이면 합친 당기 40과 다른 기간의 41이 달라 모름이다(`<개념> and <개념> have different values for two three-month periods ending <끝날>`). 같으면 그대로 쓴다. **당기가 다른 석 달 기간에만 있어 비면**(I82 드문 틈 (2)) 조용히 비우지 않고 그 계정을 모름으로 하고 까닭을 적는다(`<개념> has the current value only for another three-month period ending <끝날>`). 날 수와 값이 어긋나지 않게 다른 기간의 값을 당기로 옮기지 않으며, 누적 값이 있어도 그 계정은 모름이다(`problem`이 있으면 금액은 모두 `None`이라는 규칙을 지킨다). 이 견줌은 회사 계정의 이름표 찾기에도 같다. 석 달 기간이 하나뿐인 보통 파일의 답은 그대로다. 표준 개념이 다른 석 달 기간에만 있을 때도 모름이고, 회사 계정의 이름표로 넘어가 찾지 않는다.
- 같은 계정, 같은 연결·별도, 같은 기간에 값이 둘 이상이고 서로 다르거나, 당기와 누적의 통화가 다르면 그 계정만 모름이다(금액 `None`, `problem`에 까닭). 같은 값은 하나로 본다.
- 금액: 사실의 글은 앞뒤 공백을 떼고 `-?숫자`, 또는 소수 부분이 모두 0인 `-?숫자.0…`만 정수로 읽는다. `xsi:nil="true"`는 `None`이다. 그 밖은 `MALFORMED`다. XBRL의 값은 원 단위 그대로라(`decimals`는 정밀도일 뿐 값의 배율이 아니다) 다중회사 주요계정의 금액과 같은 단위다.
- 통화: 사실의 `unitRef`가 가리키는 단위의 `measure`(`iso4217:KRW`)에서 접두어 뒤를 쓴다(`KRW`). 단위가 하나의 measure가 아니면 `MALFORMED`다. 한 줄의 당기와 누적의 통화가 다르면 `MALFORMED`다.
- 이름표 파일은 이름표 글 가운데 위 표의 글만 열쇠마다 모은다(열쇠마다 많아야 위 표의 글 수). 같은 `xlink:label`의 이름표와 호가 아주 많아도 셈이 수의 제곱이 되지 않게 하기 위해서다(2MB 넘는 되풀이가 몇 초 안에 끝나는 시험).
- 숫자와 단위는 고른 개념의 사실만 읽는다. 일곱 계정에 쓰지 않는 사실(비율, 주식 수, 글)의 모양으로는 실패하지 않는다. `unitRef`가 없는 사실(글 사실)은 읽지 않는다.

[DartXbrlAccount](../../../src/roboframework/marketdata/dart_xbrl.py#DartXbrlAccount)는 한 줄이다. 파일에 있는 연결·별도마다(연결, 별도의 차례) 계정 일곱 줄을 만든다.

| 필드 | 타입 | 뜻 |
| --- | --- | --- |
| `receipt_no` | `str` | 부른 접수번호 |
| `report` | `DartReport` | 부른 보고서 |
| `basis` | `DartStatementBasis` | 연결 또는 별도 |
| `item` | `DartXbrlItem` | 계정 |
| `period_end` | `date` | 이번 기간의 끝날 |
| `current_amount` | `int \| None` | [6.6](#66-dart-분기-재무)의 `current_amount`와 같은 뜻 |
| `current_cumulative_amount` | `int \| None` | [6.6](#66-dart-분기-재무)의 `current_cumulative_amount`와 같은 뜻 |
| `currency` | `str \| None` | 통화. 값이 없으면 `None` |
| `concept` | `str \| None` | 값을 읽은 개념(`ifrs-full_Assets`, `dart_OperatingIncomeLoss`, `entity00126380_Foo`처럼 파일의 접두어와 이름). 당기와 누적을 두 개념에서 채웠으면 `+`로 잇는다. 못 찾았으면 `None` |
| `current_start`, `current_days` | `date \| None`, `int \| None` | 손익 계정의 당기 기간의 첫날과 날 수. 재무상태표 계정과 값이 없을 때는 `None` |
| `cumulative_start`, `cumulative_days` | `date \| None`, `int \| None` | 누적 기간의 첫날과 날 수. 누적이 없으면 `None` |
| `report_length_ok` | `bool` | 그 끝날에 끝나는 가장 긴 기간이 보고서의 길이에 드는지(파일마다 같은 값). 거짓이면 짧은 기간의 파일이다 |
| `problem` | `str \| None` | 그 계정을 모르는 까닭(같은 기간의 두 값, 석 달 기간 둘의 다른 값, 같은 뜻의 개념의 어긋남, 회사 계정 둘의 어긋남, 통화의 어긋남). 없으면 `None` |

- 다중회사 주요계정과 달리 회사 고유번호, 계정의 받은 이름, 전기 금액은 담지 않는다. 회사는 부른 접수번호로 공시 목록에서 안다.

**두 판을 견주는 명령.** 처음 판이 처음 값을 주는지 리드가 가려 보는 명령이다.

```text
python -m roboframework.marketdata.dart xbrl --receipt-no <처음 접수번호> --receipt-no <정정 접수번호> --report Q1|HALF|Q3|ANNUAL
```

- 읽다 틀리면 오류 글은 키를 가리고(`***`) 원인 예외를 잇지 않는다.
- 접수번호마다 ZIP의 크기, 인스턴스 파일 이름과 크기, 인스턴스의 SHA-256 앞 16자, 기간 끝날, `report_length_ok`를 찍고, 모르는 계정은 그 까닭(`problem`)을 한 줄씩 찍고, 계정·연결별도마다 접수번호별 당기·누적 값을 나란히 찍고 다르면 `DIFF`를 붙인다. 키는 찍지 않는다.
- 숫자가 바뀐 정정(공시 목록의 정정 보고서에서 재무 숫자를 고친 것)을 골라 이 명령을 돌린다. 두 판의 값이 다르고 정정판의 값이 다중회사 주요계정과 같으면 처음 판이 처음 값을 준다고 본다. 인스턴스의 SHA-256이 같으면 같은 파일이다(한국전력 2022년 사업보고서는 크기만 같았다).

**견본으로 확인한 것**(2026-12-26, 리드가 받은 공개 공시 15개, 2016·2018·2019·2020·2022·2023·2024년 접수, 분기·반기·사업):
- 15개 모두 일곱 계정이 연결·별도마다 찾아졌다(연결이 없는 두 회사는 별도 일곱 줄). 표준 개념만으로 찾았고 회사 계정의 이름표 찾기는 쓰이지 않았다. 영업이익은 모든 해가 `dart:OperatingIncomeLoss`다.
- 반기·3분기는 석 달치와 누적이, 1분기는 둘이 같게 읽혔다(삼성전자 2018년 반기 연결 매출 58,482,658백만 원, 누적 119,046,372백만 원).
- 한국전력 2022년 사업보고서의 처음 판 `20230320001084`와 정정판 `20230525000309`는 ZIP 바이트는 다르지만 인스턴스의 SHA-256(`77bc136ed0693b55…`)이 같고 일곱 계정 값도 모두 같다(연결 자산총계 234,804,994백만 원, 당기순이익 −24,429,108백만 원). 이 정정은 재무 숫자를 고치지 않은 것이거나, 처음 판의 번호로도 마지막 파일을 주는 것인데 이 한 쌍으로는 가를 수 없다. 리드가 돌린 정정 8건 가운데 3건은 처음 판의 값이 정정판과 달랐으므로, 처음 판의 번호로 처음 값을 받을 수 있는 경우가 있다.
- 남은 확인: 숫자가 바뀐 정정이 늘 처음 값을 주는지(8건 가운데 3건 밖), 연결이 없는 회사의 차원 모양이 늘 `SeparateMember`인지.

### 6.8 DART 기업개황

[DartDisclosureSource.get_company](../../../src/roboframework/marketdata/dart.py#DartDisclosureSource.get_company)`(corp_code: str) -> DartCompany | None`은 회사 하나의 기업개황에서 업종 코드와 결산월을 받는다(I82 셋째). 12월 결산이 아닌 회사의 분기를 맞추고 업종으로 종목군을 나누는 데 쓴다. 근거는 공식 개발가이드의 [기업개황](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019002)이다(2026-12-26에 읽음).

- 요청: `GET https://opendart.fss.or.kr/api/company.json`, 인자 `crtfc_key`, `corp_code`. 키, 호출 간격, `calls`는 [6.5.1](#651-만들기와-키)과 같고 회사 하나에 1건이다. `corp_code`가 숫자 8자리 글이 아니면 부르기 전에 `TypeError`·`ValueError`다.
- `013`이면 `None`이다. 그 밖의 오류는 [6.5.4](#654-오류와-한도)의 종류다. 칸이 틀리면 `MALFORMED`다.
- **지금의 값이다.** 기업개황은 부른 날의 업종과 결산월만 준다. 지난날의 업종이나 결산월 변경 이력이 아니므로, 지난 구간의 종목군을 이것으로 나누면 뒤에 바뀐 업종이 앞날에 섞인다. 저장하는 쪽은 받은 날을 함께 적는다.
- 대표자명, 법인·사업자등록번호, 주소, 전화·팩스 번호는 쓸 데가 없어 담지 않는다.

[DartCompany](../../../src/roboframework/marketdata/dart.py#DartCompany)는 다음 칸이다. 응답의 `corp_code`가 물은 것과 다르면 `MALFORMED`다.

| 필드 | 타입 | 응답 칸 | 규칙 |
| --- | --- | --- | --- |
| `corp_code` | `str` | `corp_code` | 숫자 8자리, 물은 회사 |
| `corp_name` | `str` | `corp_name` | 비지 않은 글 |
| `stock_name` | `str \| None` | `stock_name` | 종목명(상장사) 또는 약식명칭, 비면 `None` |
| `stock_code` | `str \| None` | `stock_code` | 영문 대문자·숫자 6자리, 비면 `None` |
| `corp_class` | `DartCorpClass` | `corp_cls` | `Y`, `K`, `N`, `E` |
| `industry_code` | `str \| None` | `induty_code` | 업종 코드(한국표준산업분류 KSIC의 숫자, 1~6자리로 받음). 비면 `None` |
| `fiscal_month` | `int` | `acc_mt` | 결산월 1~12(`MM`) |
| `established` | `date \| None` | `est_dt` | 설립일(YYYYMMDD), 비면 `None` |

- 확인 명령: `python -m roboframework.marketdata.dart company --corp-code <고유번호>`가 위의 칸을 찍는다.

### 6.9 FMP 미국 일봉

미국 주식·ETF의 종목 설명과 일봉은 [FmpMarketDataSource](../../../src/roboframework/marketdata/fmp.py#FmpMarketDataSource)에서 받는다(M7-T1). 근거는 FMP Stable API의 [종목 정보](https://site.financialmodelingprep.com/developer/docs/stable/profile-symbol), [원주가 일봉](https://site.financialmodelingprep.com/developer/docs/stable/historical-price-eod-non-split-adjusted), [분할 수정 일봉](https://site.financialmodelingprep.com/developer/docs/stable/historical-price-eod-full), [응답 예시](https://site.financialmodelingprep.com/how-to/fmp-historical-price-apis-from-light-charts-to-dividendadjusted-analysis), [기존 실제 응답 확인](../../../reference/api/fmp/실제응답확인.md)이다.

- `FmpMarketDataSource(api_key, *, symbols=(), call_interval=timedelta(seconds=1), http=None, monotonic=None, sleep=None)`은 미국 시장과 일봉을 지원한다. `from_env(*, symbols=())`는 기존 키 읽기로 `FMP_API_KEY`를 갖는다. 종목 코드는 FMP에서 쓰는 영문 대문자·숫자와 점·붙임표를 그대로 준다. 종목 목록은 지정한 코드의 설명을 입력 순서대로 돌려준다. 비어 있으면 빈 결과다. 이 목록은 시험 범위이며 현재 전종목이나 과거 특정 시점의 종목군을 뜻하지 않는다.
- `get_instrument(Market.US, symbol)`은 `GET /stable/profile`의 물은 코드 한 건을 읽는다. USD로 거래되고 `NASDAQ`, `NYSE`, `AMEX`, `NYSE ARCA`, `NYSEARCA`, `NYSE AMERICAN` 중 하나에 상장된 주식·ETF를 받는다. 발행사의 설립 국가와 상장 거래소를 구분한다. `isEtf`가 참이면 ETF, 거짓이면서 `isFund`가 거짓이면 주식이다. ETF 이외의 펀드는 제외하고, 폐지 전 자료를 읽을 수 있도록 현재 거래 여부를 종목 판정에 쓰지 않는다. 빈 목록 또는 프로필의 404는 `InstrumentNotFoundError`, 다른 코드·중복·틀린 필수 칸은 `MALFORMED`, 지원하지 않는 시장·통화·상품은 `UnsupportedRequestError`다.
- `get_bars`는 `/stable/historical-price-eod/full`에서 액면 분할을 반영한 일봉을 받는다. `open`, `high`, `low`, `close`, `volume`을 읽는다. `get_raw_daily_bars(instrument, start, end)`는 `/stable/historical-price-eod/non-split-adjusted`에서 원주가를 받는다. 이 응답은 원주가에도 `adjOpen`, `adjHigh`, `adjLow`, `adjClose`, `volume`을 쓰므로 가격 기준은 요청 주소로 판단한다. 한쪽을 못 받으면 다른 쪽 가격으로 채우지 않는다. 두 메서드 모두 종목 설명의 상장시장·통화·상품 종류를 확인한다. 현금 배당을 가격에 미리 넣은 시계열은 배당 현금을 따로 기록하는 평가에 섞지 않도록 여기에서 쓰지 않는다.
- 일봉 시각은 FMP의 `date`를 뉴욕 현지 자정으로 읽고, `start <= 봉의 시각 < end`에 맞는 날짜만 `from`·`to`로 요청한다. `to` 날짜는 포함한다. [FMP 요청당 5,000건 한도](https://site.financialmodelingprep.com/developer/docs)에 맞춰 달력 날짜 5,000일씩 겹침 없이 나누며 각 응답을 그 요청 구간 안에서 검사한다. 현지 자정이 범위에 하나도 없으면 HTTP를 부르지 않는다. 값은 `Decimal`로 읽고 일자 오름차순으로 돌려준다. 다른 종목, 중복 일자, 범위 밖 일자, 틀린 가격·수량이 하나라도 있으면 `MALFORMED`다. 빈 가격 목록은 빈 결과다. 이 시각은 일봉의 날짜 표시이며, 실제 종가 제공 시각과 미국 거래일·조기 마감 판정은 수집 단계에서 다룬다.
- HTTP는 기존 [공통 전송과 호출 간격](#612-http와-호출-간격)을 쓴다. 고정 FMP HTTPS 주소에 GET과 `apikey`만 쓰고 리다이렉트는 따라가지 않는다. HTTP 402는 구독 접근 제한으로 `AUTH`와 코드 `402`를 준다. 그 밖의 HTTP 상태는 [6.3](#63-에러-종류)을 따른다. 응답 전체나 키를 오류나 로그에 넣지 않는다. 각 요청은 최대 한 번 보낸다.
- 이 단계는 명시한 종목들의 조회 연결이다. 미국 일자별 원주가 저장에는 전종목 범위와 시점이 맞는 상장주식수 확인이 남아 있다. 일부 종목 조회를 완결된 시장 파일로 쓰지 않는다. 환전·평가액·해외 주문은 이 연결에서 계산하거나 실행하지 않는다.
- 원·달러 기준 환율 조회는 [get_usd_krw_quote](../../../src/roboframework/marketdata/fmp.py#FmpMarketDataSource.get_usd_krw_quote)가 `/stable/quote?symbol=USDKRW`를 읽어 `FxQuote`(`source="fmp"`)로 돌려준다(M7-T2).

## 7. 테스트

단위 테스트는 [엔진 설계의 테스트](Engine.md#4-테스트) 배치를 따른다. 추상 클래스는 테스트 파일 안의 가짜 구현으로 약속(입력 검사, 결과 검사, 실전 계좌 보호)을 확인한다. 구현은 HTTP를 가짜로 바꿔 확인한다. 테스트는 외부 API와 실전 계좌를 부르지 않는다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_market](../../../tests/unit/roboframework/test_market.py) | [3. 공통 시장 타입](#3-공통-시장-타입): 검사 함수, 시장의 시간대와 통화, 종목의 자산 종류별 필드 규칙, 종목 해시를 세어 두기(같은 값이면 같은 해시, pickle·복사·`dataclasses.replace` 뒤 해시, 바꿀 수 없음), 종목 설명, 봉의 가격 관계와 일봉 시각 |
| [llm/test_client](../../../tests/unit/roboframework/llm/test_client.py) | [4. LLM 연결](#4-llm-연결): 메시지와 사용량 검사(캐시·생각 토큰 포함), 사용량 더하기, `complete`의 입력 검사와 결과 검사, 실패 사용량과 종류, 증권사·주문 패키지를 가져오지 않음 |
| [llm/test_gemini](../../../tests/unit/roboframework/llm/test_gemini.py) | [4.2 Gemini 구현](#42-gemini-구현)·[4.7](#47-만드는-함수): 글이 있는데 토큰 칸이 없거나 0인 답(`STOP`·잘림·막힘)은 `malformed`이고 lost, 생각만 한 답과 입력이 막힌 답의 사용량, `llm` 밖에서 `GeminiClient`를 가져오지 않음, 다른 호스트로의 3xx를 따라가지 않고 키를 보내지 않음(로컬 서버 둘), 요청 하나의 전체 한도(로컬 서버의 느린 머리글·느린 본문, 첫 답을 오래 기다리는 것은 끊지 않음, 기록에 잡아 둔 비용과 한 번으로 남음, 버린 스레드가 끝남, 늦은 연결로 보내지 않음), 사용량 없는 200의 실패는 답을 잃은 것, 요청의 주소·머리·본문(키는 머리에만), 시스템 메시지와 역할, 사용량 칸(캐시, 생각, 도구 입력, 남는 합), 생각 부분 빼기, 막힘·잘림·빈 응답과 그 사용량, 오류 상태의 종류와 다시 부를 수 있음, 끊긴 답, 모양이 틀린 200, 키가 repr·예외·로그에 없음, `from_env`. 가짜 HTTP만 쓴다. |
| [llm/test_budget](../../../tests/unit/roboframework/llm/test_budget.py) | [4.3 비용 한도](#43-비용-한도)·[4.5 비용 기록](#45-비용-기록)·[4.7 만드는 함수](#47-만드는-함수): 경로를 한곳에서 정함과 없는 폴더(만들지 않음), 글이 있는데 셈을 믿을 수 없는 200을 겉싸개까지 이어 잡아 둔 만큼 셈, 줄바꿈만 빠진 마지막 줄을 살림, 최악의 비용, 한도를 넘으면 부르지 않음, 실제 사용량으로 바꿈, 끊긴 답은 잡아 둔 만큼, 실패 사용량, 다시 부르기의 횟수·기다림·비용, 값 표에 없는 모델, 날과 달이 바뀌는 때(KST), 여러 프로세스가 함께 불러도 한도를 넘지 않음, 끊긴 마지막 줄, 깨진 기록과 권한, 기록에 글과 키가 없음. 가짜 안 클라이언트만 쓴다., `llm` 밖에서 테스트용 인자와 `BudgetedLLM`·`CostLedger`를 쓰거나 무료 등급의 허락된 caller 이름을 빌리면 잡음, 기록 줄의 `v` 2 모양(등급, 그림자 값), 글도 생각도 없고 사용량이 `{}`인 200은 잡아 둔 만큼 [4.5.1](#451-호출마다의-비용): 답의 줄 ID·확정 원화·모든 줄 ID·호출 전체의 합(무작위로 섞은 실패에서 기록과 같음), 실패한 호출의 줄 ID, 이미 있는 값과 확정 줄을 쓰지 못한 때. |
| [llm/test_settings](../../../tests/unit/roboframework/llm/test_settings.py) | [4.4 설정](#44-설정): 기본값, TOML 읽기, 틀린 값, 날짜별 값 고르기, 무료 모델 표와 무료 한도 |
| [llm/test_options](../../../tests/unit/roboframework/llm/test_options.py) | [4. LLM 연결](#4-llm-연결)·[4.2](#42-gemini-구현)·[4.3](#43-비용-한도): 인자를 주지 않으면 요청이 같음, JSON 스키마의 요청 칸과 답의 글을 그대로 돌려줌, 생각 깊이의 칸과 모델 표가 받지 않는 값, 한 시도의 벽시계 한도(느린 가짜 HTTP), 전체 한도와 다시 부르기(모자라면 network, 시간 초과는 잡아 둔 만큼), `caller`마다 하루 수의 한도(KST, 다시 부르기 포함, 없는 caller는 한도 없음), 무료의 허락 표시를 다른 스레드에서도 지킴, 인자 검사. 가짜 HTTP만 쓴다. |
| [llm/test_caller_groups](../../../tests/unit/roboframework/llm/test_caller_groups.py) | [4.3](#43-비용-한도)·[4.4](#44-설정): 기본 무리 한도와 그대로인 무료 허락 목록, `spent_by_prefix`, 유료 무리의 하루·한 달 한도, 무료 무리의 그림자 값 한도, 변환의 이름 넷이 한 몫을 나눠 씀, 여러 무리를 모두 지킴, 무리 밖 caller는 전과 같음, 여러 프로세스가 함께 잡아도 넘지 않음, TOML과 옛 설정. 실제 Gemini는 부르지 않는다. |
| [llm/test_public_for_agents](../../../tests/unit/roboframework/llm/test_public_for_agents.py) | [4.7](#47-만드는-함수): `agent_key_names`가 유료·무료 키 이름 둘만 주는 것. `open_spend_source`가 `create_llm`과 같은 기록에서 무리의 합만 읽는 것. 기록이 없으면 0이고 아무 파일도 만들지 않는 것. 끊긴 마지막 줄을 고치지 않는 것. 폴더 규칙과 심볼릭 링크 잠금 파일. |
| [llm/test_free_retry](../../../tests/unit/roboframework/llm/test_free_retry.py) | [4.2](#42-gemini-구현)·[4.8.1 무료의 다시 부르기와 모델 넘기기](#481-무료의-다시-부르기와-모델-넘기기)·[4.9](#49-연결-시험): 실제 답의 모양을 본뜬 503·429(하루와 분, `QuotaFailure`, `RetryInfo`)의 원인 낱말과 글(공급자 글과 키 없음), 무료의 시간 한도 기본값, 503과 시간 초과의 다시 부르기와 기다림, 다음 무료 모델로 넘어가기와 답한 모델의 기록, 넘어가지 않게 하기, 하루 한도를 기억해 그 모델을 태평양 자정까지 건너뜀, 모델마다 하루 수(실패도 셈), 전체 한도에선 넘어가지 않음, 유료는 전과 같음, 연결 시험의 512와 `--no-fallback`. 가짜 HTTP만 쓴다. |
| [llm/test_minute_wait](../../../tests/unit/roboframework/llm/test_minute_wait.py) | [4.7](#47-만드는-함수)·[4.8.1 무료의 다시 부르기와 모델 넘기기](#481-무료의-다시-부르기와-모델-넘기기): 기다리기를 켜지 않으면 지금처럼 넘어가고 모두 한도면 `budget`(`limit="minute"`), 켜면 잠금 없이 기다렸다 같은 모델(우리가 센 수와 공급자의 429), 65초를 넘으면 넘어감, 하루·돈의 한도는 기다리지 않고 `day`·`money`, 무료 한도에서 같은 모델의 유료로 잇되 유료 수가 답한 무료 수를 넘지 않음, 보내지 못한 무료는 세지 않음, 유료도 원화 한도를 지키고 실패를 `(paid)`로 적음, `create_llm`은 켠 때만 쓴다 |
| [llm/test_free_tier](../../../tests/unit/roboframework/llm/test_free_tier.py) | [4.8 무료 등급](#48-무료-등급)·[4.9 연결 시험](#49-연결-시험): 기본은 유료, 허락 목록 밖의 `caller`와 무료 아닌 모델은 키를 읽지 않고 부르지 않음, 등급마다 자기 키 이름만 읽음, 무료 키가 없거나 429·실패여도 유료로 넘어가지 않음, 무료 줄의 등급·0원·그림자 값, 그림자 값의 하루 한도, 분과 하루(태평양 시각)의 호출 수 한도, 옛 `v1` 줄을 유료로 읽음, 기록과 오류에 키가 없음, 연결 시험 명령. 가짜 HTTP만 쓴다. |
| [broker/test_client](../../../tests/unit/roboframework/broker/test_client.py) | [5. 증권사 연결](#5-증권사-연결): 주문 요청과 주문 상태 규칙, 계좌 상태 검사, 조회와 주문, 실전 계좌 보호, 합친 체결의 값 검사와 체결 조회의 결과 검사·기본 미지원 |
| [broker/test_kis](../../../tests/unit/roboframework/broker/test_kis.py) | [5.5 한국투자증권 모의투자 계좌](#55-한국투자증권-모의투자-계좌): 하루 체결 내역(체결 여럿·일부 체결·체결 없음·여러 쪽·날짜 범위·오류 응답과 빠진 값·수수료 `None`, 정정 주문의 원주문 번호), 만들기의 검사와 키·계좌 번호 숨기기, `from_env`의 이름과 계좌 번호 모양, 모의 주소와 모의 거래 코드만 부름(소스 검사 포함), 잔고·보유·미체결의 필드 대응과 연속 조회, 주문 상태 정하기, 주문 본문과 주문 기록, 같은 `client_order_id` 막기, 주문 전 검사, 취소, `EGW00201`과 거부된 토큰의 다시 부르기, 연결 실패를 다시 보내지 않음, 토큰 파일 다시 쓰기, 확인 명령. 고정 응답과 가짜 HTTP만 쓴다., 주문의 3xx는 결과를 모르는 실패로 다시 보내지 않고 기록하지 않음, 조회의 3xx는 성공이 아님. 주문과 취소의 시험은 실전 구현으로도 똑같이 돈다([5.5.11](#5511-모의와-실전이-함께-쓰는-주문)). 이상한 주문 기록(UTF-8이 아님, 너무 깊음)은 모의도 실전도 요청 0건으로 거절. |
| [marketdata/test_source](../../../tests/unit/roboframework/marketdata/test_source.py) | [6. 시장 데이터 연결](#6-시장-데이터-연결): 종목 조회, 봉 조회의 입력 검사와 결과 검사, 예외의 종류와 코드([6.3](#63-에러-종류)) |
| [marketdata/test_fmp](../../../tests/unit/roboframework/marketdata/test_fmp.py) | [6.9 FMP 미국 일봉](#69-fmp-미국-일봉)의 종목 확인, 원주가와 분할 수정 가격 구분, 뉴욕 날짜, 범위와 오류 처리. 가짜 HTTP만 쓴다. |
| [marketdata/test_kis](../../../tests/unit/roboframework/marketdata/test_kis.py) | [6.1 한국투자증권 시장 데이터](#61-한국투자증권-시장-데이터): 만들기의 검사와 키 숨기기, 토큰 발급·보관·다시 쓰기와 파일 권한, 거부된 토큰을 한 번만 새로 받기, 호출 간격과 초당 거래건수 초과 뒤 다시 부르기, 오류 감싸기, 1분봉·수정주가 일봉의 요청 인자와 나눠 부르기, 봉 시각과 범위·순서, 모의 분봉 거부, 마스터 파일의 원본과 종목 목록, 지수 구성, 일봉과 락 구분·분할 비율, 거래량이 0인 날, 증권그룹, KOSPI·KOSPI200 종가와 CD 91일 금리의 나눠 부르기, 지수별 업종 코드, ETF 구성 종목과 목록이 비거나 덜 온 때, 실패마다의 종류와 코드표. 가짜 HTTP만 쓴다., 거래정지와 가격 제한폭(값마다, 빈 값, 모의 거부, 조회 오류) |
| [broker/test_kis_live](../../../tests/unit/roboframework/broker/test_kis_live.py) | [5.6 실전 계좌](#56-한국투자증권-실전-계좌)와 [5.5.10 하루의 주문](#5510-하루의-주문을-모두-읽기): `allow_live`가 거짓이면 토큰도 받지 않음, 지금의 코드로 주문·취소는 아무것도 보내지 않음, 나간 조회가 허용 표와 같음, 표를 넓혀도 막힘, 같은 응답을 모의와 똑같이 읽음, 하루의 주문의 모든 상태·여러 쪽·0건, "모름"이 되는 꼴마다(모의와 실전), 정정된 주문, 비밀이 글·로그·자취에 없음, 키 이름, 다른 연결의 토큰 파일을 거절, 진짜 서버를 막는 [막기](../../../tests/unit/roboframework/broker/kis_guard.py). 가짜 HTTP만 쓴다. |
| [broker/test_kis_live_orders](../../../tests/unit/roboframework/broker/test_kis_live_orders.py) | [5.6.6 주문의 자물쇠](#566-주문의-자물쇠)와 [5.6.5](#565-실전의-주문과-취소): 상수가 정확히 `True`가 아니거나 읽지 못하면 요청 0건, 환경 변수와 인자로 풀리지 않음, 상수를 바꾸는 코드가 `src`에 없음, 허가가 없음·예외·단계마다, 주문마다 다시 물음, 토큰을 받거나 기다리는 사이에 잠김, 연결을 바로 불러도 막힘, 꾸민 주소와 다른 서버로는 조회·주문·토큰 발급이 모두 나가지 않음, 표에 없는 요청과 모의 코드, 모의는 실전 코드를 보내지 않음, KRX인지 모르는 남의 주문, 모름인 주문은 한 번만. 상수는 시험 안에서만 풀고 가짜 HTTP만 쓴다. |
| [rehearsal/test_practice_servers](../../../tests/rehearsal/test_practice_servers.py) | [5.7](#57-연습용-가짜-증권사와-가짜-텔레그램): 체결·일부 체결·미체결·거부·취소와 현금·보유, 지정가의 체결 값, 장부의 주문 번호와 체결의 짝, 열린 매수가 잡은 수수료, 고정 응답과 같은 칸, 같은 요청에 같은 답, 장부의 칸과 비밀 가림, 판정하는 코드가 장부를 읽음, 고장마다의 답과 계좌, 고장의 차례, 토큰의 나이와 다음 날 이어짐, 거절된 토큰이 또 올 때의 `AUTH`와 발급의 수, 다른 판의 상태 파일로는 시작하지 않음, 모르는 요청이면 멈춤, 이어서 시작, 틀린 설정과 진짜일 수 있는 키로는 시작하지 않음, 정한 때의 버튼과 글, 따로 뜬 두 서버에 우리 연결을 고치지 않고 붙여 조회부터 상수에 막힌 주문까지, 표준 라이브러리만 씀. 이 컴퓨터 안의 서버만 부른다 |
| [broker/test_kis_us](../../../tests/unit/roboframework/broker/test_kis_us.py) | [미국 모의 보유 조회](#58-한국투자증권-미국-모의-보유-조회)의 거래소·통화·쪽 나눔, 빈 응답, 재시도, 비밀 가림과 모의 인증·조회 경계. 가짜 HTTP만 쓴다. |
| [marketdata/test_kis_allowed](../../../tests/unit/roboframework/marketdata/test_kis_allowed.py) | [6.1.2 HTTP와 호출 간격](#612-http와-호출-간격)의 허용 표: 공개 메서드를 모두 불러 나간 요청이 표와 정확히 같음(새 메서드를 더하면 시험에도 더해야 지나감), 표에 없는 코드·짝이 틀린 경로·`POST`는 토큰도 받지 않고 끝남, 실전 연결의 표를 넓힐 수 없음, 부를 때도 다시 봄, 예외의 코드, 모의 계좌의 표, `src`의 한국투자증권 경로와 거래 ID가 모두 표에 있음, 주소와 `domain`·`http`를 쓰는 자리가 정한 곳뿐임, 실전 주문 코드가 저장소 어디에도 없음. 조회도 자기 환경의 정해진 서버로만 감. |
| [marketdata/test_http](../../../tests/unit/roboframework/marketdata/test_http.py) | [6.1.2 HTTP와 호출 간격](#612-http와-호출-간격): `urllib_http`의 오류 상태와 연결 실패, `send_request`의 종류와 키 숨기기, 키 검사, 요청 하나의 전체 한도(로컬 서버의 느린 머리글·느린 본문·압축 본문·정상, 늦게 이어진 연결로는 보내지 않음, 키가 글과 로그에 없음), 받는 중의 멈춤(느린 본문을 받는 프로세스가 SIGTERM에 곧 끝남, 이미 멈추는 중이면 보내지 않음, 요청은 한 번, 다 받은 답은 그대로), redirect를 따라가지 않음(로컬 서버 둘, 다섯 코드를 GET과 POST로, 둘째 서버가 요청을 받지 않음), 3xx는 `UNKNOWN`이고 Location이 글과 로그에 없음. 느린 로컬 서버(`llm/test_gemini`에도 같은 것이 있음)는 닫을 때 스스로 붙어 `accept`를 깨운다. 듣는 소켓의 `shutdown`에 기대지 않아 Linux와 macOS에서 모두 스레드가 곧 끝난다 |
| [marketdata/test_pacing](../../../tests/unit/roboframework/marketdata/test_pacing.py) | [6.1.2 HTTP와 호출 간격](#612-http와-호출-간격): 기간 검사, 호출 사이 기다리기 |
| [marketdata/test_files](../../../tests/unit/roboframework/marketdata/test_files.py) | [6.1.2 HTTP와 호출 간격](#612-http와-호출-간격): 주인만 읽는 파일 쓰기(폴더·파일 권한, 바꿔 쓰기, 임시 파일이 남지 않음, 실패는 `OSError`) |
| [marketdata/test_datagokr](../../../tests/unit/roboframework/marketdata/test_datagokr.py) | [6.2 공공데이터포털 일봉](#62-공공데이터포털-일봉원주가): 요청 인자와 키 인코딩, 페이지와 건수, 필드 대응, 문자열·숫자 값, 거래가 없던 종목, 상장주식수, 인증키 검사와 숨기기, 인증·한도·다른 오류·형식 오류·빈 응답의 구분과 종류. 가짜 HTTP만 쓴다., 3xx는 빈 날이 아닌 실패 |
| [marketdata/test_kis_dividends](../../../tests/unit/roboframework/marketdata/test_kis_dividends.py) | [6.1.16 배당일정](#6116-배당일정): 요청 주소·거래 ID·인자, 필드마다의 타입, 섞인 날짜 모양, 금액 0과 빈칸(`zero_or_undecided`), 보통·우선·n우선·빈칸의 주식 종류, 빈칸 배당 종류, ETF 분배금(액면가 0, 큰 금액), 우선주 코드, 폐지 종목 코드, 기간 밖 줄 버림, 잘린 답(`F`, `M`)에서 기간을 반으로 나눠 다시 받기와 하루짜리도 잘릴 때의 실패, 모르는 `tr_cont`, 겹친 줄 합치기, 모르는 날짜·숫자·종류·빠진 필드의 실패, 모의·외국 종목 거부, 한도 초과의 다시 부르기. 가짜 HTTP만 쓴다. |
| [marketdata/test_kis_flows](../../../tests/unit/roboframework/marketdata/test_kis_flows.py) | [6.1.17 투자자별 매매, 공매도, 신용 잔고, 대차 거래](#6117-투자자별-매매-공매도-신용-잔고-대차-거래): 네 함수의 시세 조회 주소·거래 ID·인자, 연휴를 낀 긴 기간의 이어 받기(빠짐과 겹침 없음), 칸과 단위와 알 수 있는 날, 폐지 뒤의 가짜 줄(빈 날짜, 마지막 거래일 뒤)과 상장 중의 0인 날, 빈 답과 짧은 첫 답, 긴 연휴 바로 앞의 신용 끝(2017년 추석), 꽉 찬 빈 날짜 답에서 이어 받기, 상장 앞의 칸 없는 줄 `{}`(99줄, 진짜 3줄과 96줄, 네 자료, 그 앞의 자료를 잃지 않음), 겹친 날, 끝보다 늦은 줄, 대차의 `tr_cont` F, 엄격한 읽기와 빈칸의 `None`, 모의 환경과 틀린 인자 |
| [marketdata/test_kis_realtime](../../../tests/unit/roboframework/marketdata/test_kis_realtime.py) | [6.4 한국투자증권 실시간 시세](#64-한국투자증권-실시간-시세): 만들기의 검사와 키·접속키 숨기기, `from_env`, 접속키 발급과 다시 쓰기, 등록·해제 요청, 등록 한도, 모의의 지수 막기, PINGPONG, 등록 응답의 성공과 실패, 호가·체결·지수의 필드와 여러 건, 암호화된 시세 버리기, 형식 오류, 끊긴 뒤 다시 붙어 다시 등록, 접속키 발급(3xx·4xx·5xx·틀린 200)과 접속이 되풀이 실패할 때의 호출 수, `retry_at`, 그 전의 `receive`가 외부를 부르지 않고 `timeout`까지만 쉬고 앞의 실패를 다시 냄, 늘어나는 기다림과 한계, 붙자마자 끊기는 되풀이에서도 느는 기다림, 1분 이어진 뒤의 되돌림, 웹소켓 핸드셰이크와 프레임(로컬 소켓 쌍), 시험 명령. 가짜 웹소켓과 가짜 HTTP만 쓴다., 체결의 전일 대비 부호와 거래정지 여부(값마다, 모르는 값, 빈 값, 칸이 짧은 옛 모양, 옛 자료로 만들기), 모양이 틀린 접속키를 쓰지 않음, 시계가 뒤로 가면 접속키를 새로 받음, 접속키 거절에 바로 한 번, 거듭 거절이면 10분 뒤에, 세 번 뒤에는 60분마다 새로 받고 하루 12개에서 그만둠(등록은 남고 글과 로그에 키 없음, 그만둔 뒤 `retry_at`이 늘 앞에 있음), 08:55까지 거절되다 나으면 09:50에 돌아옴, 성공 답 뒤 1분 이상 이어진 연결에서만 거절의 수를 되돌리고 한도는 되돌리지 않음, 넷은 성공하고 하나는 거절되는 연결의 한 시간(새로 받기 세 번, 경고의 수), 다른 `msg_cd`가 있으면 글만으로 거절로 보지 않음, 가짜 서버의 하루(장 전 접속, 늦은 답, 두 번 등록, 41개 한도, 10시에 여는 날, 장중 끊김과 다시 붙은 뒤의 첫 시세 시각, 15:30 마감 뒤의 조용함) |
| [marketdata/test_dart](../../../tests/unit/roboframework/marketdata/test_dart.py) | [6.5 DART 공시 목록](#65-dart-공시-목록): 만들기의 검사와 키 숨기기(repr, 로그, 예외), `from_env`, 공시 목록의 요청 인자와 페이지 넘김, 필드 대응과 행 검사, `013` 빈 결과, 받는 동안 건수가 바뀜, 인증·한도·점검·다른 코드·HTTP 상태의 종류, 공개 시각, 고유번호 ZIP 풀기와 오류 응답, 크기 한도, 종목코드 표, 확인 명령. 302(error1.html)는 빈 날이 아닌 `UNKNOWN` 실패(`code`는 `error1.html`)이고 한 번만 부르며 다음 요청은 이어 됨, 다른 곳으로의 3xx는 `code` 없는 `UNKNOWN`, 기본 호출 간격 1초. 가짜 HTTP만 쓴다. |
| [marketdata/test_dart_financials](../../../tests/unit/roboframework/marketdata/test_dart_financials.py) | [6.6 DART 분기 재무](#66-dart-분기-재무): 요청 인자(쉼표로 이은 고유번호, 사업연도, 보고서)와 칸 대응, 보낸 주소에 쉼표가 그대로 있고 다른 값은 바뀜, 사업보고서의 전전기, 금액 모양(쉼표, 음수, 빈 값과 `-`)과 모르는 모양의 실패, 묻지 않은 회사·보고서와 틀린 줄의 `MALFORMED`, 물은 해가 아닌 줄이 든 (회사, 접수번호)만 버리고 경고함(키 없음, 다른 줄은 남음), 필수 칸, `013` 빈 결과, 한도·인증·점검·회사 수 초과·HTTP 상태의 종류, 부르기 전의 인자 검사(100곳까지), 키 숨기기, 확인 명령 |
| [marketdata/test_dart_xbrl](../../../tests/unit/roboframework/marketdata/test_dart_xbrl.py) | [6.7 DART XBRL 원본 재무](#67-dart-xbrl-원본-재무): 지어낸 XBRL로 요청 인자, 연결·별도의 일곱 줄, 시점·기간과 석 달치·누적, 옛 `ifrs`와 새 `ifrs-full`, `dart` 확장, 회사 계정의 이름표 찾기와 모호함, 옛 파일의 `scenario` 차원과 `xbrl.iasb.org` 이름 공간, 역슬래시가 든 옛 이름표 파일 이름, 다른 차원과 차원 없는 문맥, 아는 문맥이나 계정이 없는 파일의 `MALFORMED`, `014` 빈 결과, 오류 종류, DOCTYPE·외부 엔터티·엔터티 늘리기의 거부, ZIP의 파일 수·크기, 값의 충돌과 모양, 깊은 XML, 키 숨기기, 두 판을 견주는 명령. [6.8 DART 기업개황](#68-dart-기업개황): 요청, 칸, `013`, 틀린 칸, 오류 종류, 확인 명령 |
| [accounts/test_supabase](../../../tests/unit/roboframework/accounts/test_supabase.py) | [9. 회원 계정](#9-회원-계정): 만들기의 주소·키 검사와 비밀 키 거부, `from_env`, 가입(바로 로그인, 이메일 확인 대기), 로그인과 세션 파일(권한, 내용), 세션 갱신과 만료 직전 갱신, 갱신 실패 뒤 세션 지우기, 현재 사용자 확인과 한 번 갱신 뒤 다시 묻기, 로그아웃(서버 실패에도 지움), 오류 코드와 상태의 종류, 옛 오류 모양, 토큰·비밀번호·키가 repr·로그·예외에 나오지 않음. 가짜 HTTP만 쓴다., 3xx는 로그인이 아니고 세션을 쓰지 않음 |
| [integration/test_supabase_schema](../../../tests/integration/test_supabase_schema.py) | [10. Supabase 표와 행 수준 보안](#10-supabase-표와-행-수준-보안): 로컬 PostgreSQL 컨테이너에서 마이그레이션 두 번 적용, 기본값 `auth.uid()`, 본인 행만 읽기, 다른 사용자·anon·로그인하지 않은 authenticated의 읽기·쓰기 막힘, 다른 사용자의 계좌에 행 붙이기 막힘, 다른 계좌의 회차·주문에 붙이기 막힘, 별칭의 긴 숫자 막힘, update·delete·truncate 막힘, 엔진 ID 중복 없음, 계좌번호 자리 수, 정책·색인·권한, 회원 삭제의 연쇄 삭제. `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다. |
| [papers/test_arxiv](../../../tests/unit/roboframework/papers/test_arxiv.py) | [11. 논문 받기(arXiv)](#11-논문-받기arxiv): [11.4](#114-테스트)의 항목. 가짜 HTTP만 쓴다. |
| [notify/test_live](../../../tests/unit/roboframework/notify/test_live.py) | [8.7](#87-모의와-실전을-가르는-글과-버튼): 글마다 첫 줄, 요청 번호로 계좌 가르기, 같은 날 두 계좌에 물어 엇갈려 누름, 실전의 요청이 모의처럼 보이면 보내지 않음, 되돌리기 버튼의 계좌 글자, 64바이트, 멈추지 못한 쪽, 실전의 정지를 확인하지 못했으면 모른다고 말함, 끄기는 맡겼다고만 말함, 경고를 주문 위에 모두 보임, 계좌번호와 키를 가림, 모의 요청의 본문이 앞과 같음. 가짜 HTTP만 쓴다 |
| [notify/test_telegram](../../../tests/unit/roboframework/notify/test_telegram.py) | [8. 텔레그램 봇](#8-텔레그램-봇): 만들기의 검사와 토큰 숨기기, `from_env`, MarkdownV2 이스케이프, 긴 글 나누기, 확인 요청의 버튼과 만료, 메시지 고치기, 받기 위치 저장과 처음 켤 때 쌓인 것 버리기, 다른 대화 버리기, 명령 해석, 버튼 응답의 승인·거절·만료·모르는 요청·중복, 명령이 아닌 메시지(글, 종류, 보낸 사람, 1:1, 전달, 고침, 글이 repr과 로그에 없음), 받기 위치를 나중에 저장하기, 429 다시 보내기, 기다리지 않고 보내기(quick, 전체 시간 한도, 보내지 못함과 보냈는지 모름의 구분, 버튼 응답의 답), 봇이 버튼의 결과를 정하기(미루기, 네 결과, 두 번 누름, 죽은 뒤 다시 받음), 실패 종류, 시험 명령(글 대신 길이). 가짜 HTTP만 쓴다., 3xx는 본문이 ok여도 실패, 닫기의 고치기를 간격을 늘려 가며 다시 함(5초부터 두 배, 많아야 5분, 다시 켜도 이음, 그 시각 전에는 고치지 않음), 닫은 요청의 `resolve`가 note 없이도 닫을 때의 글을 다시 씀, 다시 고칠 칸의 틀린 모양, 시계가 튀었다 돌아온 뒤 먼 앞날의 다시 고칠 시각, 더 받는 버튼과 명령(켜지 않은 봇의 요청·사건·상태 파일이 그 전 코드에서 뜬 값과 같음, 켜도 걸리지 않는 것은 같음, 긴급 정지와 승인보다 뒤, 승인·긴급 정지의 이름은 못 줌, 답은 받기 하나에 한 번이고 느린 성공도 3.9초 안, 밀린 것이 있는지, 버튼이 달린 글과 서식 없는 한 통) |

## 8. 텔레그램 봇

[roboframework.notify.telegram](../../../src/roboframework/notify/telegram.py)은 텔레그램 봇 하나로 사용자에게 알림과 확인 요청을 보내고, 사용자의 명령과 버튼 응답을 받는다. 봇은 받은 것을 정해진 모양으로 바꿔 돌려줄 뿐이고 주문, 위험 관리 한도, 실전 사용을 직접 바꾸지 않는다. 받은 것으로 무엇을 할지는 봇을 돌리는 서비스(infra가 만든다)와 엔진 구성 요소가 정한다. 그래서 이 모듈은 `roboframework.broker`, `roboframework.risk`, `roboframework.trading`을 가져오지 않는다. 패키지 루트 [roboframework.notify](../../../src/roboframework/notify/__init__.py)가 공개 심볼을 다시 내보낸다.

API는 [Telegram Bot API](https://core.telegram.org/bots/api)의 `sendMessage`, `editMessageText`, `answerCallbackQuery`, `getUpdates`만 쓴다. 주소는 `https://api.telegram.org/bot<토큰>/<메서드>`이고 요청은 모두 `POST`에 JSON 본문이다. HTTP는 시장 데이터의 [HttpRequest·HttpResponse·send_request](#612-http와-호출-간격)와 [CallPacer](#612-http와-호출-간격)를 그대로 쓴다.

### 8.1 만들기

[TelegramBot](../../../src/roboframework/notify/telegram.py#TelegramBot)의 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 기본값 | 뜻 |
| --- | --- | --- | --- |
| `token` | `str` | 없음 | 봇 토큰 |
| `chat_id` | `int` | 없음 | 알림을 보내고 명령을 받을 대화 하나 |
| `state_path` | `str \| os.PathLike` | 없음 | 받기 위치(offset)와 확인 요청을 보관할 파일([8.4](#84-상태-파일)) |
| `call_interval` | `timedelta` | 1초 | 호출 사이 최소 간격. 한 대화에 초당 1건을 넘기지 말라는 [공식 FAQ](https://core.telegram.org/bots/faq)를 따른다. |
| `max_rate_limit_retries` | `int` | 3 | 호출 한도 초과(HTTP 429) 뒤 같은 요청을 다시 보내는 최대 횟수 |
| `button_prefixes` | `Sequence[str]` | `()` | 더 받을 버튼의 앞말(`"ag"`면 `ag:…`). 비면 끔([8.3](#83-받기)의 "더 받는 버튼과 명령") |
| `extra_commands` | `Sequence[str]` | `()` | 더 받을 명령의 이름(`"agents"`면 `/agents`). 비면 끔 |
| `http`, `clock`, `monotonic`, `sleep` | | `None` | [6.1.1](#611-만들기)과 같다. 테스트는 가짜를 넣는다. |

- 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다. `bool`은 `chat_id`로 받지 않는다.
- 토큰은 주소에 들어가므로 로그, 예외 메시지, `repr`, HTTP 오류 메시지에서 모두 `***`로 가린다. `repr`은 `TelegramBot(chat_id=<대화 id>)`다. 대화 id는 비밀로 보지 않는다.
- [from_env](../../../src/roboframework/notify/telegram.py#TelegramBot.from_env)`(*, state_path, lookup=None, environ=None, **options)`: 토큰은 `lookup("TELEGRAM_BOT_TOKEN")`으로 읽고(`None`이면 [키 보관 설계](EngineSecrets.md)의 `get_secret`), 대화 id는 `environ`(기본 `os.environ`)의 `TELEGRAM_CHAT_ID`를 정수로 읽는다. 없거나 비었거나 정수가 아니거나 `lookup`이 예외를 내면 이름만 담은 [TelegramError](../../../src/roboframework/notify/telegram.py#TelegramError)다.

### 8.2 보내기

- **기다리지 않고 보내기**(M5-T7, E1564): `send_text`, `send_markdown`, `send_confirmation`, `edit_message`는 키워드 인자 `quick: bool = False`와 `timeout_seconds: float | None = None`을 받는다. 봇이 429에서 60초씩 세 번 기다리는 동안 같은 고리의 `/halt`가 551초 늦은 일이 있었기 때문이다.
  - `quick=True`면 429에서 자지 않고 다시 보내지도 않는다. 바로 [TelegramNotSent](../../../src/roboframework/notify/telegram.py#TelegramNotSent)(`kind=RATE_LIMIT`, `retry_after`)를 낸다. `retry_after`는 응답의 `parameters.retry_after`초(없거나 틀리면 1)이고, 위쪽 끝(60초)으로 자르지 않은 값이다. 호출 간격([8.1](#81-만들기)의 `call_interval`, 기본 1초)은 `quick`에서도 지킨다.
  - `timeout_seconds`는 한 번의 호출 전체(주소 찾기, 연결, 보내기, 읽기를 합친 것)의 벽시계 한도다(0보다 크고 300 이하). `http` 함수를 따로 띄운 스레드에서 부르고 그 시간 안에 끝나지 않으면 기다리지 않고 [TelegramMaybeSent](../../../src/roboframework/notify/telegram.py#TelegramMaybeSent)(`kind=TRANSIENT`, "timed out after <초> s")를 낸다. 그 스레드는 버린다(`daemon`, 소켓의 시간 초과로 끝난다). `quick`과 따로 쓸 수 있다.
  - 기본값(`quick=False`, `timeout_seconds=None`)이면 이 일 전과 같다(429면 기다렸다 다시 보내고, 시간 한도는 `http` 함수의 것뿐이다). 예외의 타입만 아래 [8.5](#85-실패와-다시-보내기)의 두 하위 타입으로 더 나뉜다(둘 다 `TelegramError`다).
  - `send_text`가 글을 여러 조각으로 나눠 보낼 때 시간 한도는 조각마다 걸린다. 앞 조각을 보낸 뒤 뒤 조각이 실패하면 예외만 나고 보낸 조각은 돌려주지 않는다(지금과 같다).
  - 버튼 응답에 대한 답(`answerCallbackQuery`와 결과를 남기는 메시지 고치기, [8.3](#83-받기))도 `poll(..., quick=True, send_timeout_seconds=<초>)`로 같은 선택을 쓴다. 이 둘의 실패는 지금처럼 경고 로그만 남는다.
  - `send_confirmation`이 `TelegramMaybeSent`로 끝나면 상태 파일에 적지 않는다. 메시지가 늦게 닿았다면 그 버튼은 모르는 요청이라 눌러도 승인으로 다루지 않는다. 같은 `request_id`로 다시 보내면 메시지가 둘이 될 수 있고, 어느 쪽을 눌러도 같은 요청의 답이지만 앞 메시지의 버튼은 지워지지 않고 남는다.

- [escape_markdown](../../../src/roboframework/notify/telegram.py#escape_markdown)`(text: str) -> str`: MarkdownV2에서 글자 그대로 보이게 `\`, `_`, `*`, `[`, `]`, `(`, `)`, `~`, `` ` ``, `>`, `#`, `+`, `-`, `=`, `|`, `{`, `}`, `.`, `!` 앞에 `\`를 붙인다([공식 문서의 MarkdownV2](https://core.telegram.org/bots/api#markdownv2-style)). 강조 등을 쓰는 쪽은 바뀌는 값에만 이 함수를 쓰고 `send_markdown`으로 보낸다.
- `send_text(text: str) -> tuple[SentMessage, ...]`: 글을 그대로 보이게 보낸다. 이스케이프해 `parse_mode=MarkdownV2`로 보낸다. 글이 한 메시지 한도(4,096자, UTF-16 단위로 센다)보다 길면 줄바꿈에서 나누고, 한 줄이 한도보다 길면 한도에서 자른다. 나눈 조각을 차례로 보내고 보낸 메시지들을 돌려준다. 빈 글(공백뿐 포함)은 `ValueError`다.
- `send_markdown(markdown: str) -> SentMessage`: 이미 MarkdownV2로 쓴 글을 그대로 보낸다. 나누면 서식이 깨질 수 있으므로 한도보다 길면 `ValueError`다.
- [SentMessage](../../../src/roboframework/notify/telegram.py#SentMessage)는 `message_id: int`, `chat_id: int`다.
- `send_confirmation(request_id: str, text: str, *, expires_at: datetime, buttons: tuple[str, str] = ("승인", "거절")) -> SentMessage`: 승인·거절 버튼이 달린 확인 요청을 보낸다. `buttons`는 버튼에 보이는 글이고, 실전의 요청에 거는 검사는 [8.7](#87-모의와-실전을-가르는-글과-버튼)에 있다.
  - `request_id`는 영문자·숫자·`_`·`.`·`-` 1~60자다. 콜백 데이터는 `a:<id>`(승인)와 `r:<id>`(거절)이므로 공식 한도 1~64바이트 안에 든다.
  - `expires_at`은 시간대가 있어야 하고 지금보다 뒤여야 한다. 글 끝에 "(만료: YYYY-MM-DD HH:MM KST)"를 붙인다. 붙인 뒤에 한도를 넘으면 `ValueError`다.
  - 같은 `request_id`가 상태 파일에 있으면 `ValueError`다(한 요청에 한 번만 묻는다).
  - 보낸 뒤 상태 파일에 요청 id, 만료 시각, 메시지 id, 보낸 글을 남긴다(8.3의 결과 남기기에 쓴다). 쓰지 못하면 `STORAGE`인 `TelegramError`이고, 그 요청의 응답은 모르는 요청이 되어 거절로 다뤄진다(아래 8.3).
- `edit_message(message_id: int, text: str) -> None`: 보낸 메시지의 글을 바꾸고 버튼을 없앤다(`editMessageText`, 이스케이프한 MarkdownV2). 버튼을 확실히 없애려고 `reply_markup`에 빈 키보드 `{"inline_keyboard": []}`를 보낸다. [공식 문서](https://core.telegram.org/bots/api#editmessagetext)는 `reply_markup`을 "inline keyboard"(InlineKeyboardMarkup)로만 적고, 빼면 키보드가 어떻게 되는지는 적지 않는다. [InlineKeyboardMarkup](https://core.telegram.org/bots/api#inlinekeyboardmarkup)의 `inline_keyboard`는 버튼 줄의 배열이라 빈 배열도 올바른 값이다. 빈 키보드로 버튼이 없어지는 것은 공식 문서에 적힌 것이 아니라 널리 쓰는 방법이므로, 리드가 실제 봇으로 확인한다. 글이 같아 "message is not modified"(400)가 오면 성공으로 본다. `poll`이 확인 요청의 결과를 남길 때 이것을 쓴다(8.3).

### 8.3 받기

`poll(timeout: int = 25, *, save_offset: bool = True) -> tuple[TelegramEvent, ...]`은 `getUpdates`를 한 번 부르고 받은 업데이트를 사건으로 바꿔 돌려준다. `timeout`은 긴 폴링의 기다리는 초(0~25)다. HTTP 제한 시간 30초보다 짧아야 하기 때문이다. `allowed_updates`는 `["message", "edited_message", "callback_query"]`다(고친 글을 받으려고 `edited_message`를 더했다, M5-T7).

- 받기 위치: `offset`은 마지막으로 받은 `update_id`보다 1 큰 값이고 상태 파일에 남긴다. 다음 `getUpdates`가 이 값을 보내야 앞의 업데이트가 확인된다(공식 문서). 상태 파일을 먼저 쓰고 나서 사건을 돌려준다. 쓰지 못하면 사건을 돌려주지 않고 `STORAGE` 오류를 내며 메모리의 위치도 올리지 않는다. 그래서 다음 `poll`이 같은 업데이트를 다시 받는다.
- 받기 위치를 나중에 저장하기(M5-T7): `save_offset=False`면 상태 파일의 위치는 그대로 두고(확인 요청의 답은 전처럼 남긴다) 받은 위치는 메모리에만 둔다. 부르는 쪽이 받은 글을 제 기록에 남긴 뒤 [save_offset](../../../src/roboframework/notify/telegram.py#TelegramBot.save_offset)`()`을 부르면 그때 메모리의 위치를 상태 파일에 쓴다(쓰지 못하면 `STORAGE`). **저장하지 않은 위치가 있는 동안의 `poll`은 부르지 않고 `RuntimeError`다.** 다음 `getUpdates`가 더 큰 `offset`을 보내면 텔레그램이 그 앞의 업데이트를 지우므로([getUpdates](https://core.telegram.org/bots/api#getupdates): "All previous updates will be forgotten"), 저장하기 전에 다음 위치로 받으면 아직 남기지 않은 글을 잃기 때문이다. 저장하기 전에 프로세스가 끝나면 다음에 켤 때 저장된 위치부터 다시 받는다. 그래서 같은 업데이트가 두 번 올 수 있고, 부르는 쪽은 사건의 `update_id`로 거른다. 다시 온 버튼 응답은 이미 답한 요청이라 사건을 내지 않는다. 기본(`True`)은 이 일 전과 같다. 처음 켤 때 쌓인 것을 버리는 것(아래)은 늘 바로 저장한다.
- 처음(상태 파일에 위치가 없을 때)은 쌓인 업데이트를 버린다. `offset=-1`로 마지막 하나만 받아 그 다음을 위치로 삼고 사건으로 돌려주지 않는다. 봇이 꺼져 있던 동안 쌓인 옛 명령(`/resume` 등)이 처음 켤 때 실행되지 않게 하기 위해서다.
- 대화 거르기: 메시지의 `chat.id`, 콜백의 `message.chat.id`가 `chat_id`가 아니면 버리고 `update_id`와 대화 id만 경고 로그로 남긴다. 위치는 그래도 올린다.
- 모양이 틀린 메시지: 허락한 대화의 메시지(명령, 명령이 아닌 글, 고친 글)의 `message_id`나 `date`가 없거나 정수가 아니거나 `date`를 시각으로 바꿀 수 없으면(터무니없이 큰 수 등) 예외를 내지 않고 버리며 `update_id`만 경고 로그로 남긴다. 위치는 올린다. 이상한 업데이트 하나가 받기를 되풀이해 멈추게 하여 그 뒤의 `/halt`가 닿지 않는 일을 막기 위해서다.
- 명령: 대화의 글이 `/`로 시작하면 첫 낱말에서 `@봇이름`을 떼고 이름은 대소문자를 구별하지 않는다. 나머지는 공백으로 나눈 인자로 본다. [Command](../../../src/roboframework/notify/telegram.py#Command)는 `name: CommandName`, `args: tuple[str, ...]`, `message_id: int`, `sent_at: datetime`(메시지의 `date`, UTC), `update_id: int | None`이다. `poll`이 낸 사건에는 `update_id`가 늘 있다(다시 온 것을 거르는 데 쓴다). 기본값 `None`은 사건을 직접 만드는 옛 코드를 위한 것이다. [CommandName](../../../src/roboframework/notify/telegram.py#CommandName)은 `STATUS`(`/status`), `HALT`(`/halt`), `RESUME`(`/resume`), `PAPER_HALT`(`/paper_halt`), `PAPER_RESUME`(`/paper_resume`), `LIVE_HALT`(`/live_halt`, 목업), `LIVE_RESUME`(`/live_resume`, 목업), `AUTO`(`/auto`, M4-T6), `FILLS`(`/paper_fills`, 호환 별칭 `/fills`, I103), `PAPER_PORTFOLIO`(`/paper_portfolio`, I104), `LIVE_PORTFOLIO`(`/live_portfolio`, I110), `TRANSFER`(`/transfer`, I126), `HELP`(`/help`, `/start`), `UNKNOWN`(그 밖의 `/명령`)이다. 허락한 대화에서 처음 보낸 글만 명령으로 해석한다. 봇의 명령 목록을 텔레그램에 올리는 곳(`setMyCommands`)은 없다. 오래된 명령을 버릴지는 `sent_at`을 보고 부르는 쪽이 정한다.
  - `/auto`는 `args=()`, `/auto off 휴가 중`은 `("off", "휴가", "중")`, `/auto on`은 `("on",)`으로 넘긴다. `on`·`off`의 뜻과 까닭의 검사(200자, 제어 문자)는 서비스 쪽이 한다([배포 설계 14.4](Deploy.md#144-명령)).
  - `/paper_fills`는 오늘의 모의 체결 갱신을 요청하는 명령이다. `/paper_fills`와 `/fills`는 `args=()`으로, `/paper_fills 오늘`은 `("오늘",)`로 넘긴다. 인자가 없는 요청을 받아 갱신하는 일은 서비스 쪽이 한다([배포 설계 14.4](Deploy.md#144-명령)).
  - `/paper_portfolio`와 `/live_portfolio`는 각각 모의와 실전 계좌의 마지막 보유 기록을 보는 명령이다. 인자가 없으면 `args=()`으로, `/Live_Portfolio@RoboBot 2`는 `("2",)`로 넘긴다. `/portfolio`는 기본 명령에서 `UNKNOWN`이다. 페이지 번호를 검사하고 해당 계좌의 보유 기록을 읽는 일은 서비스 쪽이 한다([배포 설계 14.4](Deploy.md#144-명령)).
- 버튼 응답: 콜백 데이터가 `a:<id>`나 `r:<id>`가 아니면 버린다. [ConfirmationAnswer](../../../src/roboframework/notify/telegram.py#ConfirmationAnswer)는 `request_id`, `decision: `[Decision](../../../src/roboframework/notify/telegram.py#Decision)(`APPROVED`, `REJECTED`), `expired: bool`, `answered_at: datetime`(받아 처리한 시각), `update_id: int | None`(`Command`와 같다)이다.
  - 상태 파일의 그 요청이 아직 답이 없고 처리 시각이 만료 전이면 누른 버튼대로다.
  - 만료 뒤면 어느 버튼이든 `REJECTED`이고 `expired`가 참이다. 콜백에는 누른 시각이 없으므로 받아 처리한 시각으로 판단한다. 봇이 늦게 받으면 제때 누른 승인도 거절이 되는데, 이것이 안전한 쪽이다.
  - 모르는 요청 id면 `REJECTED`, `expired` 참으로 돌려준다. 이미 답한 요청이면 사건을 내지 않는다(첫 응답이 정한다).
  - 답은 상태 파일에 남는다. 콜백마다 `answerCallbackQuery`로 "승인함", "거절함", "만료되어 거절함", "이미 응답함" 가운데 하나를 띄운다. 이것이 실패하면 경고 로그만 남긴다(사용자 화면의 표시일 뿐이다).
- 결과 남기기: 잠깐 뜨는 알림만으로는 버튼이 그대로 남아 처리되지 않은 것처럼 보이므로, 확인 요청 메시지를 `edit_message`로 고쳐 버튼을 없애고 보낸 글(만료 줄 포함) 끝에 빈 줄과 결과 한 줄을 붙인다.
  - 답을 처리한 요청(상태 파일에 있는 것): 승인은 "✅ 승인함 HH:MM", 거절은 "❌ 거절함 HH:MM"(처리 시각, KST), 만료 뒤 응답은 "⌛ 만료되어 거절함"이다. 모르는 요청과 이미 답한 요청은 고치지 않는다.
  - 답 없이 만료된 요청: `poll`마다 상태 파일에서 답이 없고 처리 시각이 만료 뒤이고 아직 닫지 않은 요청을 찾아 "⌛ 만료됨"을 붙인다. 사건은 내지 않는다(답이 없던 요청을 거절로 다루는 것은 부르는 쪽이 만료 시각으로 정한다). 닫은 표시(`closed`)를 남겨 다시 고치지 않는다. 그 뒤에 버튼 응답이 오면 위와 같이 만료 뒤 응답으로 다룬다.
  - 고칠 글이 한도를 넘으면 보낸 글을 줄여 결과 줄이 들어가게 한다. 상태 파일에 보낸 글이 없으면(이 기능 전의 파일) 보낸 글 대신 "확인 요청 <id>"를 쓴다.
  - 고치기는 상태 파일을 쓰고 `answerCallbackQuery`를 보낸 뒤에 한다. 요청마다 한 번만 해 본다. 실패하면 요청 id와 오류 종류만 경고 로그로 남기고, 사건은 그대로 돌려준다(사용자 화면의 표시일 뿐이다). 그래서 상태 파일에는 고치기 전에 답과 닫은 표시를 남긴다.
- 명령이 아닌 메시지(M5-T7, S65): 허락한 대화에서 온 메시지 가운데 `/`로 시작하는 글이 아닌 것은 버리지 않고 [ChatMessage](../../../src/roboframework/notify/telegram.py#ChatMessage)로 돌려준다. 봇이 답하는 것은 봇을 돌리는 서비스(infra)가 한다. 허락하지 않은 대화의 것은 위의 대화 거르기대로 버린다.
  - `update_id: int`, `message_id: int`, `sent_at: datetime`(메시지의 `date`, UTC).
  - `text: str | None`: 글(`text`). 글이 없고 사진 등에 붙은 설명(`caption`)이 있으면 그것. 둘 다 없으면 `None`.
  - `content:` [MessageContent](../../../src/roboframework/notify/telegram.py#MessageContent): 메시지의 종류. `TEXT`, `PHOTO`, `STICKER`, `DOCUMENT`, `VOICE`, `VIDEO`, `AUDIO`, `ANIMATION`, `VIDEO_NOTE`, `LOCATION`, `CONTACT`, `POLL`, 그 밖은 `OTHER`. [Message](https://core.telegram.org/bots/api#message)의 같은 이름 칸(`text`, `photo`, `sticker` …)이 있는지로 정한다. `animation`인 메시지에는 `document`도 함께 오므로 `animation`을 먼저 본다.
  - `sender_id: int | None`: 보낸 사람(`from.id`). 없으면(채널 등) `None`.
  - `private: bool`: 1:1 대화(`chat.type`이 `"private"`)인지.
  - `forwarded: bool`: 전달된 글(`forward_origin`, 옛 칸 `forward_date`가 있음)인지.
  - `edited: bool`: 고친 글(`edited_message` 업데이트)인지. 고친 글은 `/`로 시작해도 명령으로 보지 않고 버린다. 명령은 처음 보낸 글로만 정한다(지금과 같다).
  - 글은 `repr`에 넣지 않는다(`text` 칸은 `repr=False`). 이 모듈은 글을 로그에 남기지 않는다. 시험 명령의 `poll`도 글 대신 길이만 찍는다.
  - 이 사건을 모르는 옛 봇 코드는 사건의 타입을 보고 다루므로(`Command`, `ConfirmationAnswer`) 새 사건에는 아무 일도 하지 않는다. 그래서 옛 봇 코드와 함께 돌아도 깨지지 않는다.
- **봇이 결과를 정하기**(M5-T7): `poll(..., save_offset=False, defer_answers=True)`이면 버튼 응답에 연결이 답하지 않는다. 위의 알림 띄우기, 메시지 고치기, 상태 파일에 답 남기기를 모두 미루고 `ConfirmationAnswer` 사건만 돌려준다. 부르는 쪽(봇)이 응답마다 [resolve](../../../src/roboframework/notify/telegram.py#TelegramBot.resolve)`(answer, outcome, *, note=None, quick=False, timeout_seconds=None)`로 화면에 보일 결과를 정한다. 기본(`defer_answers=False`)은 위와 같다(요청과 화면, 상태 파일이 바이트까지 같다).
  - 고른 방법과 까닭: 사건을 돌려준 뒤 따로 정하는 함수를 두었다. 봇이 결과를 정하는 데 위험 관리, 주문, LLM 같은 오래 걸리고 실패할 수 있는 일이 끼므로, `poll` 안에서 부르는 되부름(callback)보다 봇의 고리에서 차례대로 부르는 편이 다루기 쉽고, 받기 위치의 저장(`save_offset`)과 차례를 맞추기 쉽다.
  - `outcome:` [AnswerOutcome](../../../src/roboframework/notify/telegram.py#AnswerOutcome). 알림(`answerCallbackQuery`)에 띄우는 글과 메시지에 붙이는 기본 줄은 다음과 같다. `note`를 주면 기본 줄 대신 그 글을 붙인다(1~200자, 이스케이프해 보낸다).

    | `outcome` | 알림 | 메시지의 기본 줄 | 상태 파일의 답 |
    | --- | --- | --- | --- |
    | `APPROVED` | 승인함 | ✅ 승인함 HH:MM(정한 시각, KST) | `approved` |
    | `REJECTED` | 거절함 | ❌ 거절함 HH:MM | `rejected` |
    | `RETRY` | 다시 확인 필요 | 🔁 다시 확인 필요 | `rejected` |
    | `UNAVAILABLE` | 지금 받을 수 없음 | 만료 전이면 고치지 않음(버튼이 남음). 만료 뒤면 ⚠️ 지금 받을 수 없음 | 만료 전이면 남기지 않음(비어 있음). 만료 뒤면 `rejected` |

  - 정하는 차례: 상태 파일에 답(과 닫은 표시)을 먼저 쓰고, 알림을 띄우고, 메시지를 고쳐 버튼을 없앤다. 상태 파일을 쓰지 못하면 `STORAGE` 오류이고 화면에는 아무것도 띄우지 않는다. 알림과 고치기의 실패는 지금처럼 경고 로그만 남긴다. `quick`과 `timeout_seconds`는 이 둘에 [8.2](#82-보내기)대로 걸린다. 모르는 요청이면 알림만 띄우고 고치지 않는다.
  - `RETRY`(다시 확인 필요)는 그 요청을 닫는다. 버튼을 없애고 답을 `rejected`로 남기므로 같은 버튼은 다시 누를 수 없다(뒤에 오면 "이미 응답함"). 다시 받으려면 봇이 새 요청 id로 `send_confirmation`을 보낸다. 까닭: 내용이 바뀌어 다시 묻는 것이므로 옛 메시지의 승인이 나중에 통하지 않게 하기 위해서다.
  - `UNAVAILABLE`(지금 받을 수 없음)은 그 요청이 만료 전이면 닫지 않는다. 알림만 띄우고, 상태 파일의 답은 비워 두며, 메시지와 버튼을 그대로 둔다. 같은 묶음(한 `poll`)의 뒤 응답에도 같은 알림을 띄운다. 그 뒤에 사용자가 다시 누른 것만 새 사건이 된다. 다만 `save_offset` 앞에서 죽으면 같은 누름이 다시 올 수 있고, 그것도 실제로 누른 승인이므로 새 사건으로 다룬다. 까닭: 봇이 잠깐 받을 수 없던 것(예: 다른 일을 처리 중)이면 그날 같은 요청으로 다시 승인할 길이 있어야 한다. 만료된 요청(사건의 `expired`가 참이거나 정할 때 만료 시각이 지남)이면 `RETRY`처럼 닫는다.
  - 만료된 응답(`expired` 참)이나 모르는 요청에 `APPROVED`를 정하면 `ValueError`다(만료 뒤의 승인을 받지 않는 지금의 규칙). 다만 `resolve(..., already_recorded=True)`로 봇이 그 승인을 이미 제 기록에 남겼다고 분명히 밝히면, 만료된 응답이라도 알려진 요청이면 `APPROVED`로 정해 화면과 알림을 "승인함"으로 맞춘다. 봇이 승인을 기록한 뒤 화면을 고치기 전에 죽고 만료 뒤에 다시 켜 같은 응답을 다시 받은 경우를 위한 것이다. `already_recorded`는 `APPROVED`에만 쓴다(다른 결과와 함께면 `ValueError`). 같은 사건을 두 번 정하거나 이 봇이 미뤄 둔 적 없는 사건을 정해도 `ValueError`다.
  - 같은 버튼을 두 번 누르면: 한 `poll`에서 같은 요청의 응답이 여럿 오면 첫 응답만 사건이 되고, 나머지는 그 응답을 정할 때 "이미 응답함" 알림으로 답한다. 이미 답이 남은 요청의 응답은 지금처럼 바로 "이미 응답함"이다.
  - 죽어도 거짓이 남지 않고 잃지 않음: `defer_answers=True`는 `save_offset=False`와 함께만 쓴다(아니면 `ValueError`). 정하지 않은 응답이 있으면 `save_offset()`은 `RuntimeError`다. 그래서 봇이 정하기 전에 죽으면 화면에는 아무 결과도 없고(버튼과 텔레그램의 기다림 표시만 남는다), 상태 파일에 답도 위치도 남지 않아 다시 켤 때 같은 응답을 다시 받는다. 순서는 `poll(save_offset=False, defer_answers=True)` → 응답마다 `resolve` → `save_offset()`이다.
  - 정하지 않은 응답이 있는 요청은 `poll`의 "⌛ 만료됨" 닫기에서 뺀다.
  - 정하지 않은 응답은 다음 `poll`이 시작할 때 버린다(저장하지 않은 위치가 없을 때만 `poll`이 불리므로, 그것은 앞 `poll`이 상태 파일을 쓰지 못해 위치가 올라가지 않은 경우다). 그 응답은 같은 업데이트로 다시 오므로 다시 사건이 된다. 그래서 쓰기가 한 번 실패해도 다음 `poll`이 버튼 응답과 `/halt`를 받는다.
- **확인 요청 목록**(M5-T7, 봇이 글을 받는 기능 F5): [confirmations](../../../src/roboframework/notify/telegram.py#TelegramBot.confirmations)`() -> Mapping[str, int] | None`은 상태 파일에 남은 확인 요청의 이름과 메시지 번호를 준다. 봇이 켤 때 보낸 뒤 표시를 메우고, 새 이름을 정할 때 이미 쓴 이름을 아는 데 쓴다(EngineFeedback.md 14.7).
  - 답한 것, 만료된 것, 닫은 것을 모두 넣는다. 쓸 때 만료가 7일보다 지나 버린 것([8.4](#84-상태-파일))은 없다.
  - 상태 파일이 아예 없으면 `None`이다(처음 켰거나 파일을 잃음. 둘을 가리는 것은 부르는 쪽이다). 파일이 있지만 확인 요청이 없으면 빈 값이다. 읽지 못하거나 형식이 틀리면(빈 바이트 파일 포함) `TelegramError(kind=STORAGE)`다.
  - 부를 때마다 파일을 새로 읽고, 상태 파일도 메모리의 상태도 바꾸지 않는다. HTTP도 부르지 않는다.
- **확인 요청 닫기**(M5-T7 F5): [close_confirmation](../../../src/roboframework/notify/telegram.py#TelegramBot.close_confirmation)`(request_id, note, *, quick=False, timeout_seconds=None) -> bool`은 답을 받지 않은 확인 요청을 답 없이 닫는다. 다른 안으로 바꾸거나("다른 안을 아래에 보냈어요.") 오늘 쉬기로 할 때(EngineFeedback.md 2.4, 3.4) 쓴다.
  - 차례: 상태 파일의 그 요청에 닫은 글(`note`)을 먼저 남긴다. 답(`decision`)은 비워 둔다. 그다음 원래 글(만료 줄 포함) 끝에 빈 줄과 `note`를 붙여 메시지를 고치고 버튼을 없앤다. 고치기에 성공하면 닫은 표시(`closed`)를 남긴다. `note`는 1~200자이고 이스케이프해 보낸다. 고칠 글이 한도를 넘으면 원래 글을 줄인다(결과 줄과 같다).
  - 상태 파일을 쓰지 못하면 `STORAGE` 오류이고 메시지는 고치지 않는다. 고치기가 실패하면 경고 로그만 남기고 참을 돌려준다. 닫은 글은 남았으므로 다음 `poll`이나 같은 이름의 `close_confirmation`이 다시 고친다. 그래서 상태 파일에 쓴 뒤 고치기 전에 죽거나 텔레그램이 끊겨도 다음에 이어서 버튼을 없앤다.
  - 다시 고치는 간격: `poll`은 받기마다 곧바로 되풀이하지 않는다. 고치기가 n번째로 실패하면(다시 해 볼 만한 실패) 다음 시도는 `min(5초 × 2^(n-1), 300초)` 뒤다(5초, 10초, 20초 … 많아야 5분). 실패 수와 다음 시각은 그 요청의 상태 파일 칸(`close_retries`, `close_retry_at`)에 남아 다시 켜도 잇는다. 그 시각 전의 `poll`은 고치지 않는다. 다만 다음 시각이 지금보다 5분(간격의 최대)을 넘게 앞이면 시계가 앞으로 튀었다 돌아온 것이므로 때가 된 것으로 보고 고친다(M5-T3 고칠 점 둘째 (4)). 같은 이름의 `close_confirmation`은 부르는 쪽이 정한 때이므로 시각을 기다리지 않고 바로 해 보며, 실패하면 같은 규칙으로 간격을 늘린다. 상태 파일에 다음 시각을 쓰지 못하면 경고만 남긴다(다음 `poll`이 다시 해 본다). 고치기에 성공하거나 400으로 닫으면 두 칸을 지운다. 그 줄은 이 일 전과 바이트까지 같다(`note` 칸은 남는다). 다만 텔레그램이 400으로 거절하면(메시지가 지워짐 등) 다시 해도 되지 않으므로 경고만 남기고 닫은 것으로 한다. 글이 같다는 400은 지금처럼 성공이다.
  - 두 번 불러도 같다. 이미 닫았으면 HTTP를 부르지 않고 참이다. 닫은 글은 처음 것을 쓴다(다른 `note`로 다시 불러도 바꾸지 않는다).
  - 모르는 이름(상태 파일에 없음)이면 `ValueError`이고 아무것도 쓰거나 보내지 않는다. 틀린 모양의 이름과 `note`도 `ValueError`다.
  - 이미 답한 요청(`decision`이 있음)이면 아무것도 바꾸지 않고 거짓을 돌려준다. 그 메시지에는 답의 결과 줄이 있거나 붙을 것이므로 덮지 않는다.
  - 답 없이 만료되어 "⌛ 만료됨"으로 이미 닫은 요청이면 아무것도 바꾸지 않고 참이다(이미 버튼이 없다).
  - 닫은 요청은 `poll`의 "⌛ 만료됨" 닫기에서 빼므로 만료 때 다시 고치지 않는다.
  - 닫은 요청에 늦게 온 버튼 응답: 승인으로 적지 않는다. 사건은 지금처럼 `ConfirmationAnswer`로 넘기되 `decision`은 `REJECTED`, 새 칸 `withdrawn`이 참이다(`expired`는 만료 시각대로). `defer_answers=True`면 봇이 `resolve(answer, RETRY, note=…)`로 정한다. 그때 답은 `rejected`로 남고 메시지는 `resolve`의 `note`로, 넘기지 않았으면 닫을 때 남긴 `note`로 다시 고친다(다시 켠 뒤에도 상태 파일의 글을 쓰므로 부르는 쪽이 넘기지 않아도 닫힌 까닭이 보인다). 닫을 때의 글도 없는 요청이면 기본 줄이다. 닫은 요청에 `APPROVED`를 정하면 만료된 응답과 같이 `ValueError`이고(`already_recorded=True`면 맞춘다), `UNAVAILABLE`은 열어 두지 않고 `RETRY`처럼 닫는다. `defer_answers=False`면 연결이 답을 남기지 않고 메시지도 고치지 않으며 "이미 닫힌 요청"을 띄운다.
  - 두 함수를 부르지 않으면 요청, 화면, 상태 파일이 이 일 전과 바이트까지 같다(`note` 칸은 닫은 요청에만 쓴다).
- `TelegramEvent`는 `Command | ConfirmationAnswer | ChatMessage | ButtonPress | ExtraCommand`다. 돌려주는 순서는 업데이트 순서이고, 뒤의 둘(더 받는 것)만 그 묶음의 맨 뒤에 모은다.
- **더 받는 버튼과 명령**(M5-T2): 승인과 상관없는 버튼과 명령(에이전트의 `ag:` 버튼, `/agents`, `/card`)을 받는 공개 자리다. 봇의 안쪽을 이어받지 않고 쓴다. 이 연결은 뜻을 모르고 모양만 바꿔 넘긴다. 무엇을 할지는 서비스가 정한다([주 1회 텔레그램 요약](EngineAgents.md#157-주-1회-텔레그램-요약)).
  - 켜기: 만들 때 `button_prefixes=("ag",)`, `extra_commands=("agents", "card")`를 준다. 앞말은 `[a-z0-9_]{1,16}`, 명령은 `[a-z0-9_]{1,32}`이고 겹치면 `ValueError`다. 승인의 앞말 `a`·`r`과 이미 있는 명령(`status`, `halt`, `resume`, `auto`, `help`, `start`)은 줄 수 없다(`ValueError`). 그래서 긴급 정지와 승인을 이 길로 돌릴 수 없다.
  - **켜지 않으면** 요청, 사건, 화면, 상태 파일이 이 일 전과 바이트까지 같다. 켜도 걸리지 않는 버튼(다른 앞말, `:`이 없음)과 명령의 다룸은 같다(버튼은 버림, 명령은 `UNKNOWN`).
  - [ButtonPress](../../../src/roboframework/notify/telegram.py#ButtonPress): `data: str`(받은 그대로. `ag:`처럼 뒤가 빈 것도 넘겨 서비스가 답하게 한다), `message_id: int | None`(버튼이 달린 글. 없으면 `None`), `pressed_at: datetime`(받아 처리한 시각), `update_id: int`, `sender_id: int | None`, `sender_is_bot: bool | None`(`from.is_bot`), `chat_type: str | None`(`chat.type`, `"private"` 등), `callback_id: str`(답할 때 쓴다. `repr`에 넣지 않음). [ExtraCommand](../../../src/roboframework/notify/telegram.py#ExtraCommand): `name: str`(소문자, `/`와 `@봇이름`은 뗌), `args`, `message_id`, `sent_at`, `update_id`, `sender_id`, `sender_is_bot`, `chat_type`. 뒤의 셋은 없거나 타입이 틀리면 `None`이다. 연결은 대화만 거르고 보낸 사람은 거르지 않는다. 다른 대화의 것(대화를 모르는 버튼 포함), 고친 명령, 모양이 틀린 것은 다른 사건처럼 버린다.
  - 밀린 것: [caught_up](../../../src/roboframework/notify/telegram.py#TelegramBot.caught_up)(속성) `-> bool`은 마지막 `poll`이 쌓인 업데이트를 다 받았는지다. 한 번에 받는 최대([getUpdates](https://core.telegram.org/bots/api#getupdates)의 `limit` 기본 100개)보다 적게 왔으면 참이다. `poll` 전이거나 `poll`이 실패했으면 거짓이다. 거짓이면 뒤에 `/halt`가 더 있을 수 있으므로 더 받은 것을 처리하거나 답하기 전에 다음 `poll`을 먼저 한다.
  - 차례: 더 받는 것은 같은 묶음의 다른 사건 **뒤에** 온다. 사용자가 `/agents stop` 뒤에 `/halt`를 보냈어도 `/halt`와 승인이 먼저 나온다. 상태 파일에는 아무것도 남기지 않으므로 받기 위치를 저장하기 전에 죽으면 다시 온다. 부르는 쪽은 `update_id`로 거르거나 두 번 해도 같은 일만 한다.
  - 답하기: [answer_press](../../../src/roboframework/notify/telegram.py#TelegramBot.answer_press)`(press, text) -> bool`이 누른 버튼에 뜨는 글을 띄운다(200자에서 자름). `poll`은 스스로 답하지 않는다. 승인과 `/halt`를 늦추지 않도록 묶는다: (1) 정하지 않은 승인 응답이 있으면 `RuntimeError`다. (2) 한도 초과(429)에도 기다리지 않고 호출 하나는 전체 2.9초까지다. (3) `poll` 하나에 한 번만 보낸다. 성공했든 실패했든 다음 `poll`까지 더 보내지 않는다. 느리게 성공하는 답이 쌓여도 받기가 늦어지지 않게 하기 위해서다. 보내지 않았거나 실패하면 거짓이다(실패는 경고 로그에 종류만). 그래서 버튼을 많이 눌러도 다음 받기가 늦어지는 것은 많아야 호출 간격 1초와 2.9초를 더한 3.9초다(지금 창구와 같다). 답하지 못한 버튼의 대기 표시는 스스로 사라진다.
  - 버튼이 달린 글 보내기: [send_buttons](../../../src/roboframework/notify/telegram.py#TelegramBot.send_buttons)`(text, buttons, *, plain=False, link_preview=True, quick=False, timeout_seconds=None) -> tuple[SentMessage, ...]`은 글을 `send_text`처럼 그대로 보이게 보내고(길면 나눔) 마지막 글에 버튼을 단다. `buttons`는 줄마다 `(글, data)`의 목록이다. `data`는 켠 앞말로 시작하고(`ag:…`, 뒤가 비지 않음) UTF-8로 64바이트까지([InlineKeyboardButton](https://core.telegram.org/bots/api#inlinekeyboardbutton)), 버튼의 글은 비지 않아야 한다. 아니면 보내기 전에 `ValueError`다. 그래서 승인 버튼(`a:`, `r:`)을 이것으로 만들 수 없다. `plain=True`면 서식 없이(`parse_mode`를 보내지 않고 이스케이프하지 않음) 나누지 않고 한 통으로 보내며, 4,096자를 넘으면 보내기 전에 `ValueError`다. `link_preview=False`면 보내는 글마다 링크 미리 보기를 끈다(`link_preview_options`의 `is_disabled`). 버튼을 없애려면 `edit_message`를 쓴다.
  - 부르는 쪽의 차례: `poll` → 승인마다 `resolve`, 다른 명령 → `save_offset` → 더 받은 것의 처리와 답. 더 받은 것을 처리하다 난 예외가 봇의 고리를 멈추지 않게 감싸고, 오래 걸리는 일은 이 고리에서 하지 않는다. 다음 `poll`이 늦으면 그 사이의 `/halt`도 늦기 때문이며, 이것은 연결이 막을 수 없다. `save_offset` 뒤에 죽으면 그 누름은 잃는다. 잃으면 안 되는 일이면 `save_offset` 앞에서 자기 기록에 남긴다.
  - 옮길 때 견줄 표다. 옮기기 앞의 창구의 코드는 이 역할이 읽을 수 없어, 왼쪽은 [주 1회 텔레그램 요약](EngineAgents.md#157-주-1회-텔레그램-요약)이 봇에 바라는 일과 평가에서 드러난 지금 창구의 일이다. "서비스"는 연결이 하지 않으므로 옮길 때 서비스가 직접 해야 하는 일이다.

    | 창구가 하는 일 | 공개 자리로 | 어떻게 |
    | --- | --- | --- |
    | `ag:stop:<주>`, `ag:resume:<주>`, `ag:reject:<주>:<카드 ID>` 버튼 받기 | 됨 | `button_prefixes=("ag",)` → `ButtonPress.data`를 `answer_button`에 넘김 |
    | `/agents stop`, `/agents resume`, `/card reject <카드 ID>` 받기 | 됨 | `extra_commands=("agents", "card")` → `ExtraCommand.name`, `args`를 `answer_command`에 넘김 |
    | 다른 대화의 버튼과 명령을 버림 | 됨 | 연결이 버림 |
    | 남의 버튼과 64바이트를 넘는 버튼에 답함 | 서비스 | 연결은 거르지 않고 넘김. `sender_id`, `sender_is_bot`, `chat_type`, `data`의 바이트 수를 보고 `answer_press`로 답함 |
    | 뒤가 빈 버튼(`ag:`)과 `message_id`가 없는 버튼에 답함 | 서비스 | 사건으로 넘어옴(`message_id`는 `None`). `answer_press`로 답함 |
    | 남이나 봇이 보낸 `/agents`, `/card`를 모르는 명령으로 다룸 | 서비스 | `ExtraCommand`의 `sender_id`, `sender_is_bot`, `chat_type`을 보고 `UNKNOWN`과 같은 답을 함 |
    | 버튼의 대기 표시를 끄고 짧은 답을 띄움 | 됨 | `answer_press`. 정하지 않은 승인이 남아 있으면 `RuntimeError`이므로 승인을 모두 `resolve`한 뒤에 부름 |
    | 뜨는 알림은 묶음에 하나이고, 누른 지 10초가 지나면 버림 | 하나는 됨, 10초는 서비스 | `answer_press`가 `poll` 하나에 한 번만 보냄. 어느 버튼에 답할지와 `pressed_at`(받은 시각)부터의 10초는 서비스가 봄 |
    | 알림을 띄운 바퀴에는 글을 보내지 않음 | 서비스 | `answer_press`를 부른 바퀴(거짓이어도)에는 `send_text`, `send_buttons`를 부르지 않고 다음 바퀴로 미룸 |
    | 늦게 온 "다시 시작" 버튼을 가림 | 서비스 | `poll`을 시작한 시각을 재어, 돌아왔을 때 `caught_up`이 참이면 그 시각을 적어 둔다. 다음 묶음의 버튼은 **그 묶음 앞에** 적어 둔 시각이 없거나 10분을 넘었으면 늦은 것으로 본다. 이번 묶음의 시각을 먼저 적으면 묵은 "다시 시작"이 통한다 |
    | 버튼과 명령의 답을 글로 보냄 | 됨 | `send_text(quick=True, timeout_seconds=…)` |
    | 버튼이 달린 주간 요약을 꾸밈 없이 보냄 | 됨 | `send_buttons(…, plain=True, link_preview=False)`. `{"text", "data"}`를 `(text, data)`로 바꿈 |
    | 버튼이 없는 글(기록이 깨졌다는 경고 등)을 보냄 | 서비스 | `buttons`가 비면 `send_buttons`는 `ValueError`이므로 `send_text`로 보냄 |
    | 같은 `id`의 글은 한 번만 보냄(보낼 글 상자) | 연결 밖 | 지금처럼 서비스가 함. 보냈는지 모르는 실패는 `TelegramMaybeSent`로 가림 |
    | 누른 뒤 요약의 버튼을 없앰 | 됨 | `edit_message(press.message_id, 글)`. 원래 글은 서비스가 앎 |
    | 다시 온 버튼과 명령, 한 묶음 안의 같은 `update_id`를 거름 | 서비스 | 연결은 거르지 않음. 사건의 `update_id`를 봄 |
    | 처음 켤 때 쌓인 것을 버림 | 됨 | 다른 사건과 같음 |

### 8.4 상태 파일

- JSON 객체 `{"offset": <정수 또는 null>, "confirmations": {<요청 id>: {"expires_at": <ISO 8601>, "message_id": <정수>, "decision": <"approved", "rejected" 또는 null>, "text": <보낸 글(만료 줄 포함)>, "closed": <참이면 답 없이 만료되어 메시지를 고쳤다>, "note": <close_confirmation의 닫은 글. 닫은 요청에만 있다>, "close_retries": <고치기가 실패한 수. 고치기가 남았고 실패한 적이 있을 때만 있다>, "close_retry_at": <다음에 고쳐 볼 ISO 8601 시각. close_retries와 함께만 있다>}}}`이다. `text`와 `closed`는 이 기능 전의 파일에 없을 수 있으며 없으면 `null`, 거짓으로 읽는다. `note`가 없으면 닫지 않은 것이다. `note`가 있고 `closed`가 거짓이면 메시지 고치기가 남은 것이다. `close_retries`와 `close_retry_at`이 없으면 바로 해 본다. 이 두 칸이 없는 옛 파일도 그대로 읽힌다. 옛 판은 두 칸을 모르는 칸으로 버린다.
- 되돌릴 때(옛 판이 `note`가 있는 파일을 읽을 때): 옛 판은 모르는 칸을 버리고 읽으므로 실패하지 않는다. 대신 닫은 요청을 닫지 않은 요청으로 본다. 만료 전에 늦게 누른 승인 버튼을 승인으로 받고, 고치기가 남은 요청은 만료 때 "⌛ 만료됨"으로 고친다. 옛 판이 파일을 다시 쓰면 `note`가 사라진다. 그러므로 되돌리려면 닫은 요청이 모두 만료된 뒤에 한다.
- 쓰기는 [write_private_file](#612-http와-호출-간격)로 한다(권한 `0600`). 쓸 때 만료가 7일보다 지난 확인 요청은 버린다.
- 파일이 없으면 처음이다. 읽지 못하거나 형식이 틀리면 `STORAGE` 오류다. 위치를 잃고 처음부터 받으면 하루치 옛 명령이 다시 오기 때문이다.
- 봇 하나(프로세스 하나)가 쓴다. 같은 토큰으로 `getUpdates`를 두 곳에서 부르면 텔레그램이 409로 거부한다.

### 8.5 실패와 다시 보내기

- 실패는 `TelegramError`다. 읽기 속성 `kind: FailureKind`([6.3](#63-에러-종류)), `code: int | None`(응답의 `error_code`나 HTTP 상태), `retry_after: int | None`(429일 때만)을 갖는다. 보냈는지로 두 하위 타입이 있다(M5-T7):
  - [TelegramNotSent](../../../src/roboframework/notify/telegram.py#TelegramNotSent): 텔레그램이 받지 않았다. 429와 4xx(401, 403, 404, 400, 409 등) 응답이다. 다시 보내도 두 번 가지 않는다.
  - [TelegramMaybeSent](../../../src/roboframework/notify/telegram.py#TelegramMaybeSent): 보냈는지 알 수 없다. 연결 실패, 시간 초과(우리 벽시계 한도 포함), 5xx, 상태 200인데 본문의 모양이 틀린 것이다. 다시 보내면 두 번 갈 수 있다.
  - 상태 파일의 실패(`STORAGE`)와 그 밖은 하위 타입이 없는 `TelegramError`다. 메시지에는 메서드 이름, 상태, 응답의 `description`만 넣고 토큰은 가린다. 원인 예외는 잇지 않는다.
- 응답 본문은 `{"ok": true, "result": …}`여야 한다. 종류는 다음과 같다.

| 경우 | 종류 |
| --- | --- |
| 401, 404(토큰이 틀리면 404가 온다고 알려져 있다, 추정), 403(봇이 막힘) | `AUTH` |
| 429 | `RATE_LIMIT` |
| 500 이상, 연결 실패, 시간 초과 | `TRANSIENT` |
| `ok`가 참인데 `result`의 모양이 다름, 본문이 JSON이 아님(상태 200) | `MALFORMED` |
| 상태 파일 | `STORAGE` |
| 그 밖(400, 409 등) | `UNKNOWN` |

- 429면 응답의 `parameters.retry_after`초(없으면 1초, 최대 60초)를 기다렸다 같은 요청을 다시 보낸다. `max_rate_limit_retries`번 다시 보내도 같으면 `RATE_LIMIT` 오류다. 한도 초과는 서버가 요청을 받지 않은 것이라 다시 보내도 메시지가 두 번 가지 않는다.
- 연결 실패와 시간 초과는 다시 보내지 않는다. 보낸 메시지가 닿았는지 모르기 때문이다. 다시 부를지는 부르는 쪽이 정한다.

### 8.6 시험 명령

리드가 봇을 확인하는 명령이다. 키는 `from_env`로 읽는다.

```text
python -m roboframework.notify.telegram send-test --state-path <상태 파일>
python -m roboframework.notify.telegram poll --state-path <상태 파일> [--timeout 25]
```

- [main](../../../src/roboframework/notify/telegram.py#main)`(argv=None, *, lookup=None, environ=None, http=None) -> int`이 이 명령이다. `lookup`, `environ`, `http`는 테스트가 가짜를 넣는 자리다.
- `send-test`는 시험 글 하나와 5분 뒤 만료되는 확인 요청 하나(요청 id `send-test-<UTC 시각>`)를 보내고 메시지 id를 찍는다.
- `poll`은 `poll`을 한 번 불러 받은 사건을 한 줄씩 찍는다(처음이면 쌓인 것을 버리므로 아무것도 찍지 않을 수 있다). 명령이 아닌 메시지는 종류, 글의 길이, 1:1·전달·고침 여부만 찍고 글은 찍지 않는다.
- 성공하면 종료 코드 0, `TelegramError`면 종류와 글을 표준 오류에 찍고 1이다.

### 8.7 모의와 실전을 가르는 글과 버튼

[notify/live.py](../../../src/roboframework/notify/live.py)는 봇 하나가 모의와 실전 두 계좌를 다룰 때의 글과 버튼을 만든다(M7-T4 6단계). 값만 받고 파일, 환경 변수, 텔레그램을 건드리지 않는다. 보내는 자리는 봇과 매매 서비스가 잇는다. 지금의 모의 글, 버튼 자료, 명령의 답은 이 일로 바뀌지 않는다.

**계좌를 가르기.** 상태 파일의 확인 요청과 버튼 자료(`a:<요청 번호>`, `r:<요청 번호>`)는 요청 번호로만 이어진다. 번호가 계좌마다 달라 한쪽의 버튼이 다른 쪽의 답이 되지 않는다.

- [account_of_request](../../../src/roboframework/notify/live.py#account_of_request)`(request_id) -> AccountMode | None`: `live-trade-<날짜>-<16진 소문자 8자>`면 실전, `trade-<날짜>`와 `list-<날짜>`(뒤에 `-r<n>`·`-c<n>`·`-k<n>` 하나까지)면 모의다. 그 밖과 없는 날짜는 `None`이고 부르는 쪽은 어느 쪽의 답으로도 쓰지 않는다.
- `send_confirmation`은 `live-`로 시작하는 번호면 위의 실전 꼴이고, 버튼의 글이 `실전 승인`·`실전 거절`([LIVE_BUTTONS](../../../src/roboframework/notify/live.py#LIVE_BUTTONS))이고, 글이 `[실전매매]`([LIVE_HEAD](../../../src/roboframework/notify/live.py#LIVE_HEAD))로 시작할 때만 보낸다. 그 밖의 번호에 "실전"이 든 버튼의 글도 거절한다. 어긋나면 아무것도 보내지 않고 `ValueError`다. 실제 돈의 요청이 모의처럼 보이지 않게 하기 위해서다.
- 되돌리기 버튼: [rollback_button](../../../src/roboframework/notify/live.py#rollback_button)`(data, account) -> str`은 `rt:b:<YYYY-MM>:<16자리 16진 소문자>` 끝에 `:p`(모의)나 `:l`(실전)을 붙인다(31바이트). 이 꼴이 아니거나 이미 붙었으면 `ValueError`다. [read_rollback_button](../../../src/roboframework/notify/live.py#read_rollback_button)`(data) -> (뗀 값, AccountMode) | None`은 거꾸로 읽는다. 글자가 붙지 않은 것은 옛 버튼이고 모의의 것이다. 그 밖의 글자나 꼴은 `None`이다.

**글.** 모두 실제 돈이라는 말과 `[실전매매]`가 첫 줄에 있다. 글머리는 모의 `[모의매매]`([PAPER_HEAD](../../../src/roboframework/notify/live.py#PAPER_HEAD)), 실전 `[실전매매]`, 시험 회차 `[실전매매] 시험`([LIVE_TRIAL_HEAD](../../../src/roboframework/notify/live.py#LIVE_TRIAL_HEAD))이다.

| 함수 | 언제 | 적는 것 |
| --- | --- | --- |
| [live_approval](../../../src/roboframework/notify/live.py#live_approval)`(day, expires_at, orders, *, changed_day=None, warnings=())` | 승인을 물을 때 | 날짜, 경고(`warnings`), 팔 것과 살 것, 금액의 합, 기한, 답이 없으면 주문하지 않음, 묶음이나 정책이 바뀐 뒤 몇째 거래일인지(`changed_day`, 1~3. 셋을 넘으면 `ValueError`이므로 넘기지 않는다) |
| [live_trial](../../../src/roboframework/notify/live.py#live_trial)`(day, orders, *, warnings=())` | 시험 회차 뒤 | 경고(`warnings`), 주문했다면 냈을 목록, 주문은 없음 |
| [live_sell_plan](../../../src/roboframework/notify/live.py#live_sell_plan)`(day, orders)` | 팔기만 하는 허가의 아침 | 팔 것, 승인을 묻지 않음, 막으려면 `/halt`(모의도 함께 멈춤). 팔 것이 없으면 그날 주문하지 않는다는 말만 한다. 사는 주문이 있으면 `ValueError` |
| [live_not_approved](../../../src/roboframework/notify/live.py#live_not_approved)`(day, *, rejected)` | 거절했거나 답이 없음 | 그날 주문하지 않음 |
| [halt_answer](../../../src/roboframework/notify/live.py#halt_answer)`(*, paper_stopped, live_stopped, steps="")` | `/halt` | 둘 다 멈춤, 또는 첫 줄에 **멈추지 못한 쪽**과 컴퓨터에서 할 일(`steps`). `live_stopped`가 `None`이면 **아직 확인하지 못한 것**이다. 멈췄다고도 멈추지 못했다고도 하지 않고, 주문이 나갈 수 있음과 계속 해 보고 있음, 기다리지 말고 컴퓨터에서 할 일을 적는다. 모의의 결과는 첫 줄에 함께 적는다. 그 밖에 참이 아닌 값은 모두 멈추지 못한 것이다 |
| [resume_which_account](../../../src/roboframework/notify/live.py#resume_which_account)`()` | 계좌를 적지 않은 `/resume` | 아무것도 풀지 않음, 모의는 계좌를 적어 다시 보내기, 실전은 컴퓨터에서 풀기 |
| [auto_off_answer](../../../src/roboframework/notify/live.py#auto_off_answer)`(*, paper_off, live_off, steps="")` | 계좌를 적지 않은 `/auto off`의 끄기 요청을 둔 때 | 끄기를 맡겼고 30초 안에 꺼짐, 이미 도는 회차는 끝난 뒤에 꺼지므로 지금 막으려면 `/halt`. 맡기지 못한 쪽이 있으면 `halt_answer`와 같은 모양으로 첫 줄에 적는다. `paper_off`와 `live_off`의 참은 꺼졌다는 뜻이 아니라 **끄기 요청을 두었다**는 뜻이다 |
| [live_auto_on_refused](../../../src/roboframework/notify/live.py#live_auto_on_refused)`()` | 텔레그램에서 실전을 켜려 함 | 컴퓨터의 명령으로만 켬 |
| [live_permit_ending](../../../src/roboframework/notify/live.py#live_permit_ending)`(until, days_left)` | 끝나기 다섯 거래일([PERMIT_NOTICE_DAYS](../../../src/roboframework/notify/live.py#PERMIT_NOTICE_DAYS)) 앞부터 날마다 | 남은 거래일(오늘 뒤의 수, 0이면 오늘이 마지막), 저절로 늘어나지 않음, 보유는 남음 |
| [live_permit_ended](../../../src/roboframework/notify/live.py#live_permit_ended)`(until)` | 허가가 끝남 | 주문만 멈추고 보유는 남음 |
| [live_bundle_answer](../../../src/roboframework/notify/live.py#live_bundle_answer)`(change)` | 묶음 버튼([LiveBundleChange](../../../src/roboframework/notify/live.py#LiveBundleChange): 넣음, 되돌림, 현금까지 되돌림) | 버튼은 주문을 켜지 않음, 다시 승인받음. 현금이면 `live leave` |
| [live_unsold](../../../src/roboframework/notify/live.py#live_unsold)`(day, holdings)` | 팔 허가가 없는 동안 날마다 | 아직 팔지 않음, 가진 종목 수, `live leave` |
| [live_sold_out](../../../src/roboframework/notify/live.py#live_sold_out)`(day)` | 다 팔림 | 모두 팔았음 |
| [live_limit_reached](../../../src/roboframework/notify/live.py#live_limit_reached)`(day, limit)` | 한도에 닿음 | 장중에 끊지 못하고 다음 날 더 사지 않게 할 뿐임 |

- 주문은 [LiveOrder](../../../src/roboframework/notify/live.py#LiveOrder)(`name`, `side`, `quantity`, `amount`: 원으로 셈한 예상 금액)로 받는다. 글이 4,000자를 넘으면 줄여 보이지 않고 `ValueError`다. 주문 몇 개를 감춘 채 실제 돈의 승인을 받지 않기 위해서다. 그때 부르는 쪽은 승인이 없는 것으로 다룬다.
- **경고.** `live_approval`과 `live_trial`의 `warnings`는 손실 한도, 묵은 기준가, 막힌 주문 따위를 부르는 쪽이 쉬운 글로 쓴 목록이다. 하나를 한 줄로, 준 차례대로 주문의 목록 **위에** 보인다. 비면 글은 경고가 없던 때와 같다. 경고를 자르거나 몇 개만 보이지 않는다. 주문과 합쳐 4,000자를 넘거나 빈 경고가 있으면 `ValueError`이고, 목록이 아니라 글 하나를 주면 `TypeError`다. 줄바꿈을 없애고 아래의 이름처럼 가린다. 금액을 쉼표 없이 8자리 넘게 쓰면 가려지므로 `10,000,000원`처럼 쓴다.
- **개인 정보.** 계좌번호, 키, 총자산을 받는 인자가 없다. 밖에서 받는 이름(종목, 한도)에 계좌번호 꼴(8자리, 10자리)이나 8자리 이상의 숫자, 32자 이상 이어진 영문·숫자가 있으면 "(가림)"으로 바꾼다. 상품 이름의 만기일(`20251231`)과 연도 둘(`2030 2040`)은 남긴다. 그래서 날짜로 읽히는 8자리 계좌번호는 가리지 못한다. 이름은 줄바꿈을 없애고 40자에서 자른다. `steps`는 우리 코드가 쓰는 글이라 계좌번호 꼴만 가린다. 멈추는 명령(`docker stop roboframework-live-trading-trading-1`)이 가려지면 멈출 수 없기 때문이다. 그러므로 부르는 쪽은 `steps`에 키를 넣지 않는다.
- `/halt`와 `/auto off`의 답은 `steps`가 비거나 틀려도 예외를 내지 않는다. 멈추지 못했다는 말이 먼저 나가야 한다.

## 9. 회원 계정

[roboframework.accounts.supabase](../../../src/roboframework/accounts/supabase.py)는 Supabase Auth로 회원 계정의 이메일·비밀번호 가입, 로그인, 세션 갱신, 로그아웃, 현재 사용자 확인을 한다. 화면(M4-T2)과 투자 이력(M3-T6)이 이 연결을 쓴다. 데이터베이스 표와 행 수준 보안은 이 모듈의 일이 아니다. 패키지 루트 [roboframework.accounts](../../../src/roboframework/accounts/__init__.py)가 공개 심볼을 다시 내보낸다.

API는 Supabase Auth(GoTrue)의 REST를 표준 라이브러리 HTTP로 부른다. 새 의존성은 없다. 주소는 `<SUPABASE_URL>/auth/v1/<경로>`이고 요청 본문은 JSON이다. HTTP는 시장 데이터의 [HttpRequest·HttpResponse·send_request](#612-http와-호출-간격)를 그대로 쓴다. 근거는 [Supabase Auth 저장소의 README](https://github.com/supabase/auth/blob/master/README.md), [API 키 안내](https://supabase.com/docs/guides/api/api-keys), [오류 코드 안내](https://supabase.com/docs/guides/auth/debugging/error-codes)다(2026-12-24에 읽음).

| 하는 일 | 요청 | 인증 |
| --- | --- | --- |
| 가입 | `POST /auth/v1/signup` `{"email", "password"}` | `apikey` |
| 로그인 | `POST /auth/v1/token?grant_type=password` `{"email", "password"}` | `apikey` |
| 세션 갱신 | `POST /auth/v1/token?grant_type=refresh_token` `{"refresh_token"}` | `apikey` |
| 현재 사용자 | `GET /auth/v1/user` | `apikey`, `Authorization: Bearer <접근 토큰>` |
| 로그아웃 | `POST /auth/v1/logout?scope=local` | `apikey`, `Authorization: Bearer <접근 토큰>` |

- 공개 키는 늘 `apikey` 헤더로만 보낸다. 새 공개 키(`sb_publishable_…`)는 JWT가 아니므로 `Authorization: Bearer`에 넣지 말라는 것이 공식 안내다. `Authorization`에는 사용자의 접근 토큰만 넣는다.
- 로그아웃의 `scope=local`은 이 컴퓨터의 세션만 끝낸다(다른 기기의 로그인은 그대로). 공식 클라이언트의 [signOut 범위](https://supabase.com/docs/reference/javascript/auth-signout)와 같은 인자다.

### 9.1 만들기

[SupabaseAuth](../../../src/roboframework/accounts/supabase.py#SupabaseAuth)의 인자는 모두 키워드 전용이다.

| 인자 | 타입 | 기본값 | 뜻 |
| --- | --- | --- | --- |
| `url` | `str` | 없음 | 프로젝트 주소(`https://<프로젝트>.supabase.co`). 끝의 `/`는 뗀다. |
| `publishable_key` | `str` | 없음 | 공개 키(`sb_publishable_…` 또는 예전의 `anon` JWT) |
| `session_path` | `str \| os.PathLike` | 없음 | 세션 토큰을 둘 파일([9.4](#94-세션-파일)) |
| `refresh_margin` | `timedelta` | 60초 | 접근 토큰의 만료가 이만큼 남으면 미리 갱신한다. |
| `http`, `clock` | | `None` | HTTP 함수와 지금 시각(시간대 있는 `datetime`). 테스트는 가짜를 넣는다. |

- 주소는 `https`여야 한다. 로컬 개발용 `http://localhost`와 `http://127.0.0.1`(포트 가능)만 예외다. 경로·인자·사용자 정보가 있거나 호스트가 없으면 `ValueError`다.
- 공개 키는 `require_secret`으로 검사한다. 비밀 키(`sb_secret_…`)와 역할이 `service_role`인 예전 JWT는 `ValueError`로 거부한다. 서비스 역할 키는 행 수준 보안을 건너뛰므로 사용자 컴퓨터에 두지 않는다. 메시지에 키 값을 넣지 않는다.
- [SupabaseAuth.from_env](../../../src/roboframework/accounts/supabase.py#SupabaseAuth.from_env)`(*, session_path, lookup=None, environ=None, **options)`: 주소는 `environ`(기본 `os.environ`)의 `SUPABASE_URL`, 키는 `lookup("SUPABASE_PUBLISHABLE_KEY")`(`None`이면 [키 보관 설계](EngineSecrets.md)의 `get_secret`)로 읽는다. 없거나 비었거나 `lookup`이 예외를 내면 이름만 담은 `CONFIG` 오류다.
- `repr`은 `SupabaseAuth(url=<주소>)`다. 주소는 비밀로 보지 않는다.

### 9.2 메서드

- [AccountUser](../../../src/roboframework/accounts/supabase.py#AccountUser)는 `id: str`(비지 않은 글), `email: str | None`, `email_confirmed_at: datetime | None`, `created_at: datetime | None`이다. `email_confirmed` 속성은 `email_confirmed_at`이 있으면 참이다. 응답의 시각은 ISO 8601(UTC)이고 읽지 못하면 `None`으로 둔다.
- `sign_up(email: str, password: str) -> SignUpResult`: 가입한다. [SignUpResult](../../../src/roboframework/accounts/supabase.py#SignUpResult)는 `user: AccountUser`, `signed_in: bool`이다.
  - 응답에 접근 토큰이 있으면(이메일 확인을 끈 프로젝트) 세션을 저장하고 `signed_in`이 참이다.
  - 없으면(이메일 확인을 켠 프로젝트) 세션 없이 사용자만 돌려준다. 사용자가 메일의 링크를 누른 뒤 `sign_in`한다.
  - 이메일 확인을 켠 프로젝트는 이미 있는 이메일에도 가짜 사용자를 돌려준다(README). 그래서 `USER_EXISTS`가 오지 않을 수 있다. 계정이 있는지 남에게 알리지 않기 위한 서버의 동작이다.
- `sign_in(email: str, password: str) -> AccountUser`: 로그인하고 세션을 저장한다.
- `refresh() -> AccountUser`: 저장된 갱신 토큰으로 새 세션을 받아 저장한다. 갱신 토큰은 한 번 쓰면 바뀌므로 새 세션을 저장하고 나서 돌려준다.
- `access_token() -> str`: 쓸 수 있는 접근 토큰. 만료까지 `refresh_margin`보다 적게 남았으면 먼저 갱신한다. 투자 이력 연결이 데이터베이스를 부를 때 쓴다.
- `current_user() -> AccountUser`: 서버에 현재 사용자를 묻는다. 접근 토큰이 거부되면(`SESSION_EXPIRED`) 한 번 갱신하고 다시 묻는다. 서버에서 사용자가 지워졌거나 막혔는지 알 수 있다.
- `session_user() -> AccountUser | None`: 세션 파일의 사용자. 서버를 부르지 않는다. 없으면 `None`이다.
- `sign_out() -> None`: 서버에 로그아웃을 알리고 세션 파일을 지운다. 서버 호출이 실패해도 경고 로그만 남기고 파일은 지운다(이 컴퓨터에서 토큰을 없애는 것이 먼저다). 세션이 없으면 아무것도 하지 않는다.
- 이메일은 `@`와 `.`이 있는 공백 없는 글이어야 하고, 비밀번호는 비지 않은 글이어야 한다. 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`이고 부르기 전에 검사한다. 비밀번호의 강도는 서버가 정한다(`WEAK_PASSWORD`).
- 세션이 없는데 `refresh`, `access_token`, `current_user`를 부르면 `NOT_SIGNED_IN`이다.

### 9.3 오류

실패는 [AccountError](../../../src/roboframework/accounts/supabase.py#AccountError)다. 읽기 속성 `kind: `[AccountFailure](../../../src/roboframework/accounts/supabase.py#AccountFailure), `status: int | None`(HTTP 상태), `code: str | None`(응답의 오류 코드)를 갖는다. 메시지에는 하는 일, HTTP 상태, 오류 코드, 서버의 글만 넣고 원인 예외를 잇지 않는다.

응답의 오류 코드는 `error_code`, 글자인 `code`, 예전 모양의 `error` 가운데 먼저 있는 것이다. 글은 `msg`, `message`, `error_description` 가운데 먼저 있는 것이다.

| 코드 | 종류 |
| --- | --- |
| `invalid_credentials` | `INVALID_CREDENTIALS` |
| `email_not_confirmed` | `EMAIL_NOT_CONFIRMED` |
| `user_already_exists`, `email_exists` | `USER_EXISTS` |
| `weak_password` | `WEAK_PASSWORD` |
| `over_request_rate_limit`, `over_email_send_rate_limit`, 또는 HTTP 429 | `RATE_LIMIT` |
| `refresh_token_not_found`, `refresh_token_already_used`, `session_not_found`, `session_expired`, `bad_jwt`, `user_not_found` | `SESSION_EXPIRED` |
| `no_authorization` | `NOT_SIGNED_IN` |
| `signup_disabled`, `email_provider_disabled` | `SIGNUP_DISABLED` |
| `email_address_invalid`, `validation_failed` | `INVALID_INPUT` |

- 표에 없거나 코드가 없으면 HTTP 상태로 정한다. 500 이상과 연결 실패·시간 초과는 `TRANSIENT`다. 400, 401, 403은 하는 일에 따라 정한다. 로그인은 `INVALID_CREDENTIALS`(예전 모양의 `invalid_grant`가 여기 든다), 갱신·현재 사용자·로그아웃은 `SESSION_EXPIRED`, 가입은 `INVALID_INPUT`이다. 그 밖은 `UNKNOWN`이다.
- 성공 상태인데 본문이 약속한 모양이 아니면 `MALFORMED`, 세션 파일을 읽거나 쓰지 못하면 `STORAGE`, 주소나 키가 없으면 `CONFIG`다.
- 갱신이 `SESSION_EXPIRED`로 실패하면 세션 파일을 지운다. 다시 써도 소용없는 토큰을 남기지 않고 화면이 로그인으로 돌아가게 하기 위해서다.
- 다시 부르기는 하지 않는다. `RATE_LIMIT`과 `TRANSIENT`를 다시 부를지는 부르는 쪽이 정한다.

### 9.4 세션 파일

- JSON 객체 `{"access_token", "refresh_token", "expires_at": <ISO 8601>, "user": {"id", "email", "email_confirmed_at", "created_at"}}`이다.
- 쓰기는 [write_private_file](#612-http와-호출-간격)로 한다(폴더 `0700`, 파일 `0600`, 임시 파일을 바꿔 넣음). 사용자 컴퓨터의 주인만 읽는다.
- `expires_at`은 응답의 `expires_in`(초)을 받은 시각에 더한 값이다. 서버의 시각이 아니라 이 컴퓨터의 시계로 재므로 시계가 어긋나도 미리 갱신하는 셈이 맞다.
- 파일이 없으면 로그인하지 않은 것이다. 읽지 못하거나 형식이 틀리면 `STORAGE`다.
- 한 세션 파일은 한 프로세스가 쓴다고 본다. 두 프로세스가 같은 갱신 토큰을 동시에 쓰면 서버의 재사용 허용 시간을 넘긴 쪽이 `SESSION_EXPIRED`가 될 수 있다(추정).

### 9.5 비밀 숨기기

- 공개 키, 비밀번호, 접근 토큰, 갱신 토큰을 로그, 예외 메시지, `repr`에 넣지 않는다. 서버의 글이나 HTTP 함수의 오류 글에 이 값이 있으면 `***`로 가린다. 공개 키는 공개해도 되는 값이지만 다른 키와 같이 다룬다.
- 가입·로그인 중에 받은 이메일도 그 호출의 오류 글에서 `***`로 가린다. 서버가 "이미 있는 이메일" 같은 글에 이메일을 되돌려 보내도 `AccountError`의 글에 남지 않는다. 예외 글은 로그나 알림으로 퍼질 수 있기 때문이다.
- 로그에는 하는 일과 HTTP 상태, 오류 코드만 남긴다. 이메일은 로그에 남기지 않는다.
- 예외: `AccountUser`의 `repr`에는 이메일이 보인다. 본인 화면에 자기 계정을 보여 주는 값이라 그대로 둔다. 부르는 쪽은 `AccountUser`를 남이 보는 로그에 찍지 않는다.
- 세션 토큰은 메모리에 두는 동안에도 `repr`에 나오지 않는다.

### 9.6 실제로 쓰기 전에 사용자가 할 것

이 연결은 실제 Supabase를 불러 보지 않았다. 실제 확인 전에 사용자가 Supabase 대시보드에서 할 일이다.

- Authentication → Providers에서 Email을 켠다.
- 이메일 확인(Confirm email)을 켤지 정한다. 켜면 가입 뒤 메일의 링크를 눌러야 로그인할 수 있다. 기본 메일 발송은 시간당 몇 통으로 제한되므로 실제 서비스 전에는 SMTP를 붙인다(대시보드의 안내).
- 확인 메일의 링크가 돌아올 주소(Site URL, Redirect URLs)를 화면(M4)의 주소로 정한다.
- `SUPABASE_URL`을 `.env`에, `SUPABASE_PUBLISHABLE_KEY`를 키 저장소에 넣는다. 비밀 키(서비스 역할 키)는 넣지 않는다.

## 10. Supabase 표와 행 수준 보안

투자 이력을 Supabase(PostgreSQL)에 둘 표와 "본인 행만 읽고 쓰기" 행 수준 보안(RLS)이다. 화면(M4-T5 투자 이력과 계좌 상태)이 이 표를 읽는다. 주문 기록은 사용자 컴퓨터의 [주문 기록](EngineTrading.md#3-주문-기록)(`journal.jsonl`)에 먼저 적고 Supabase에 맞춘다([시스템 구조의 데이터 저장](../Architecture.md#4-데이터-저장)). 연결이 끊겨도 기록이 남게 하기 위해서다. 엔진에서 표에 올리는 코드는 아직 없다(나중 일). 로그인은 [9. 회원 계정](#9-회원-계정)이 한다.

### 10.1 파일과 실행 순서

- [supabase/migrations/20261225000000_trading_history.sql](../../../supabase/migrations/20261225000000_trading_history.sql): 표, 색인, 권한, 정책을 만드는 SQL 하나. 한 트랜잭션(`begin`…`commit`)이라 중간에 실패하면 아무것도 바뀌지 않는다.
- [supabase/migrations/20261226000000_order_fill_summaries.sql](../../../supabase/migrations/20261226000000_order_fill_summaries.sql): `trading_fills`를 주문마다 합친 체결에 맞춘다(E986, E1026). 옛 열 넷을 지우고(표에 자료가 없을 때만 된다) 새 열과 겹침 막기를 더한다. 행 수준 보안은 그대로다. 앞 파일 뒤에 실행한다.
- [supabase/migrations/20261227000000_trading_runs_auto_off.sql](../../../supabase/migrations/20261227000000_trading_runs_auto_off.sql): `trading_runs.status`의 검사에 `auto_off`(자동 투자를 꺼서 그날 새 매매를 하지 않은 회차, 엔진의 `RunStatus.AUTO_OFF`)를 더한다(M4-T6). 이름이 `trading_runs_status_check`인 상태 검사 하나만 `drop constraint if exists`로 지우고 같은 이름으로 다시 만든다(반복문으로 검사를 찾아 지우지 않는다). 다른 검사(status와 다른 열을 함께 보는 검사 등), 있는 행, 권한, 행 수준 보안은 건드리지 않고 다시 실행해도 된다. 실행하지 않으면 그 회차만 올라가지 못해 엔진이 나중에 다시 올린다. 앞 두 파일 뒤에 실행한다.
- [supabase/README.md](../../../supabase/README.md): 사용자가 대시보드의 SQL Editor에 붙여 넣어 실행하는 순서와 확인 방법.
- 다시 실행해도 깨지지 않는다. 표와 색인은 `if not exists`로 만들고, 권한은 거둔 뒤 다시 주고, 정책은 `drop policy if exists` 뒤 다시 만든다. 이미 있는 표의 열을 바꾸는 일은 이 파일이 하지 않는다. 표를 바꿀 때는 번호가 더 큰 새 파일을 더한다.
- 파일 이름은 Supabase CLI의 마이그레이션 이름(`<UTC 시각>_<이름>.sql`)을 따른다. 나중에 CLI로 옮겨도 그대로 쓸 수 있게 하기 위해서다.

### 10.2 표와 열

모든 표에 `user_id uuid not null default auth.uid() references auth.users on delete cascade`가 있다. 올리는 쪽은 `user_id`를 보내지 않고 기본값(로그인한 사람)에 맡긴다. 회원을 지우면 그 회원의 행이 모두 지워진다. 기본 키는 `id uuid`(`gen_random_uuid()`), 행을 쓴 시각은 `created_at`(`now()`)이다. 금액·수량은 `numeric`이다(엔진의 `Decimal`을 문자열로 보내 반올림 없이 담는다).

아래 표가 다른 표를 가리킬 때는 `user_id`를 함께 묶은 외래 키를 쓴다. 외래 키 검사는 RLS를 거치지 않으므로, 이렇게 해야 다른 사람의 계좌·회차·주문에 자기 행을 붙이지 못한다. 회차와 주문을 가리킬 때는 계좌까지 묶는다: 주문의 회차는 `(run_id, account_id, user_id)`, 체결의 주문은 `(order_id, account_id, user_id)`다. 그래서 같은 사용자라도 다른 계좌의 회차에 주문을, 다른 계좌의 주문에 체결을 붙이지 못한다. 주문의 `run_id`가 비어 있으면 회차 검사는 하지 않는다.

**`trading_accounts`**: 증권사 계좌 하나. 사용자당 여럿.

| 열 | 타입 | 규칙 | 오는 곳 |
| --- | --- | --- | --- |
| `broker` | `text` | 영문 소문자·숫자·`_` 20자 이하, 기본 `kis` | 증권사 구현 |
| `mode` | `text` | `paper`, `live` | 계좌 조회의 `mode`([주문 기록 3.2](EngineTrading.md#32-줄-형식)) |
| `alias` | `text` | 1~40자, 숫자가 여섯 자리 넘게 이어지지 않음, 사용자 안에서 겹치지 않음 | 사용자가 정한 이름. 긴 숫자를 막는 것은 계좌번호 원문이 별칭으로 들어가지 않게 하기 위해서다(S79). 다섯 자리까지는 된다. |
| `account_suffix` | `text` | 숫자 2~4자리 또는 비움 | 계좌번호의 끝 몇 자리. 계좌번호 원문은 넣지 않는다(S79). 실전 계좌는 비워 두기를 권한다. |

**`trading_runs`**: 하루 주문 한 회([6절](EngineTrading.md#6-하루-주문-한-회)). `(account_id, run_id)`가 겹치지 않는다.

| 열 | 타입 | 규칙 | 오는 곳 |
| --- | --- | --- | --- |
| `account_id` | `uuid` | 같은 사용자의 계좌 | |
| `run_id` | `text` | 1~80자 | `run_started`의 `run`(예: `2026-12-24-daily`) |
| `day` | `date` | | `run_started`의 `day` |
| `status` | `text` | `RunStatus`의 값 14가지 | `run_finished`의 `status`, [회차 결과 파일](EngineTrading.md#96-회차-결과-파일)의 `status` |
| `dry_run` | `boolean` | | 결과 파일의 `dry_run` |
| `approval` | `text` | `not_required`, `approved`, `rejected`, `expired` | 매매 서비스의 텔레그램 확인 요청 결과([8.3](#83-받기)). 확인이 필요 없던 날은 `not_required` |
| `placed_count` | `integer` | 0 이상 | `run_finished`의 `placed` |
| `message` | `text` | 2,000자 이하 | 결과 파일의 `message`. 긴 숫자를 막지 않는다(아래). |
| `started_at`, `finished_at` | `timestamptz` | 비어도 됨 | `run_started`, `run_finished`의 `at` |

회차의 `message`는 엔진이 만든 자유 글이라 별칭과 같은 위험이 있다. 그래도 긴 숫자를 막지 않는다. 결과 글에는 증권사 주문 번호(예: `0000117057`), 날짜(`20261224`), 금액 같은 긴 숫자가 정상으로 들어가 막으면 회차를 올리지 못한다. 계좌번호는 증권사 연결이 오류 글에서 이미 가리고([5.5](#55-한국투자증권-모의투자-계좌)) 결과 파일에도 넣지 않으므로([9.6](EngineTrading.md#96-회차-결과-파일)), 올리는 코드가 보내기 전에 계좌번호를 한 번 더 가리는 것으로 막는다(올리는 코드를 만들 때 정한다).

**`trading_orders`**: 낸 주문 하나. `(account_id, client_order_id)`가 겹치지 않아 같은 주문을 두 번 올려도 한 행이다.

| 열 | 타입 | 규칙 | 오는 곳 |
| --- | --- | --- | --- |
| `account_id`, `run_id` | `uuid` | 같은 사용자의 계좌·회차(`run_id`는 비어도 됨) | |
| `client_order_id` | `text` | 1~80자 | `submitting`의 `request.client_order_id` |
| `broker_order_id` | `text` | 비어도 됨 | `placed`의 `order.order_id` |
| `market`, `symbol`, `asset_class` | `text` | `KR`·`US`, 1~40자, `stock`·`etf`·`option`·`future` | `request.instrument` |
| `side` | `text` | `buy`, `sell` | `request.side` |
| `quantity` | `numeric` | 0보다 큼 | `request.quantity` |
| `order_type`, `limit_price` | `text`, `numeric` | `market`·`limit`. 지정가일 때만 가격이 있다 | `request.order_type`, `request.limit_price` |
| `order_value` | `numeric` | 0 이상, 비어도 됨 | `submitting`의 `value` |
| `submitted_status` | `text` | `OrderStatus`의 값 또는 비움 | `placed`의 `order.status`. 비어 있으면 증권사가 받았다는 기록이 없는 주문(`place_failed`, 결과 모름)이다. |
| `submitted_at` | `timestamptz` | | `submitting`의 `at` |

주문의 상태는 바뀌지만 행은 고치지 않는다. 낼 때의 상태만 담고, 그 뒤의 진행은 체결 행으로 쌓는다.

**`trading_fills`**: 증권사 주문 하나의 누적 체결이 늘어난 때 하나. 증권사가 체결 한 건마다가 아니라 주문마다 합친 값을 주기 때문이다([5.5.8](#558-하루-체결-내역)). 행은 엔진 주문 기록의 `fill` 줄([체결 내역](EngineTrading.md#99-체결-내역)) 하나다. 주문 하나에 여럿(누적이 늘 때마다, 정정 주문마다). **`(account_id, day, broker_order_id, filled_quantity)`가 겹치지 않는다**: 같은 날 같은 주문의 같은 누적 수량은 한 번만 들어간다(`trading_fills_order_cumulative_key`). 날짜를 묶는 것은 증권사 주문 번호가 날마다 새로 매겨질 수 있어서다([5.5](#55-한국투자증권-모의투자-계좌)). 그래서 다른 날의 같은 번호·같은 수량은 다른 행이다. 이 제약은 마이그레이션을 돌릴 때마다 지우고 다시 만들어, 날짜 없이 만든 옛 제약이 있어도 새 모양이 된다.

| 열 | 타입 | 규칙 | 오는 곳(`fill` 줄) |
| --- | --- | --- | --- |
| `account_id`, `order_id` | `uuid` | 같은 사용자의 계좌·주문 | `client_order_id`로 찾은 주문 행 |
| `day` | `date` | | `day` |
| `broker_order_id` | `text` | 1~40자 | `order_id`(증권사 주문 번호. 정정 주문이면 정정 주문의 번호) |
| `original_order_id` | `text` | 비면 `null`, 1~40자 | `original_order_id`(원주문 번호) |
| `filled_quantity` | `numeric` | 0보다 큼 | 그 주문의 누적 체결 수량 |
| `added_quantity` | `numeric` | 0보다 큼, `filled_quantity` 이하 | 이번에 늘어난 수량 |
| `average_price` | `numeric` | 0보다 큼 | 누적 체결의 평균가(체결 수량 가중) |
| `filled_amount` | `numeric` | 비면 `null`, 0보다 큼 | 누적 체결 금액 |
| `estimated_cost` | `numeric` | 0 이상 | 비용 모델로 어림한 수수료·세금 |
| `fee`, `tax` | `numeric` | 비면 `null`(모름), 0 이상 | 증권사가 준 수수료와 세금. 한국투자증권은 주지 않으므로 지금은 늘 `null`이다. 0으로 적지 않는다. |
| `ordered_at` | `timestamptz` | | 주문 시각 |
| `notified_at` | `timestamptz` | 비면 `null` | 증권사의 마지막 체결 통보 시각 |

옛 열(`fill_key`, `quantity`, `price`, `filled_at`, 체결 한 건마다)은 두 번째 마이그레이션이 지운다. 표에 자료가 없던 때에 바꿨다.

**`account_valuations`**: 계좌의 하루 평가. `(account_id, day)`가 겹치지 않는다.

| 열 | 타입 | 규칙 | 오는 곳 |
| --- | --- | --- | --- |
| `account_id` | `uuid` | 같은 사용자의 계좌 | |
| `day` | `date` | | 회차의 날짜 |
| `cash` | `numeric` | 음수 가능(미수) | 회차 뒤 계좌 조회(`snapshot`, `phase: after`)의 원화 예수금 |
| `holdings_value` | `numeric` | 0 이상 | 같은 조회의 보유 평가액([평가액 5.1](EngineTrading.md#51-기준-평가액과-하루-시작-평가액)의 셈) |
| `equity` | `numeric` | 만든 열(`cash + holdings_value`) | |
| `taken_at` | `timestamptz` | | 계좌 조회의 `taken_at` |

### 10.3 행 수준 보안

- 다섯 표 모두 RLS를 켠다. 정책은 표마다 둘이다.
  - `<표>_select_own`: `authenticated`의 `select`, `using ((select auth.uid()) = user_id)`.
  - `<표>_insert_own`: `authenticated`의 `insert`, `with check ((select auth.uid()) = user_id)`.
- `auth.uid()`를 `(select …)`로 감싸 행마다 다시 부르지 않고 한 번만 부르게 한다. Supabase의 [RLS 안내](https://supabase.com/docs/guides/database/postgres/row-level-security)("Call functions with `select`", "Add indexes")를 따른 것이고, 같은 까닭으로 표마다 `user_id`에 색인을 단다.
- 권한: 표마다 `anon`, `authenticated`, `PUBLIC`의 권한을 모두 거둔 뒤 `authenticated`에만 `select`, `insert`를 준다. Supabase는 `public`의 새 표에 `anon`, `authenticated`, `service_role`의 권한을 모두 열어 두므로(같은 안내) 이렇게 거둬야 `anon`이 표에 아무것도 하지 못한다. 정책과 권한을 겹쳐 두어 한쪽이 잘못되어도 다른 쪽이 막는다.
- 로그인하지 않은 요청(공개 키만, `anon`)은 표를 읽지도 쓰지도 못한다. 로그인했는데 `sub`가 없으면 `auth.uid()`가 비어 아무 행도 보이지 않고 `user_id`가 비어 쓸 수 없다.
- 서비스 역할 키는 RLS를 건너뛰므로 엔진과 화면 어디에도 두지 않는다([9.1](#91-만들기)). 표 주인(대시보드의 `postgres`)은 RLS를 건너뛰며, 바로잡기는 그 자리에서만 한다(10.4).

### 10.4 바꿀 수 없는 기록

- `update`와 `delete` 정책도 권한도 두지 않는다. 그래서 로그인한 주인도 행을 고치거나 지우지 못한다(`truncate`도 막힌다).
- 까닭: 사용자 컴퓨터의 주문 기록이 덧붙이기만 하므로([3.1](EngineTrading.md#31-위치와-잠금)) 그 사본도 같은 성질이어야 한다. 열쇠를 잃거나 화면 코드가 잘못되어도 지난 기록이 바뀌지 않는다. 같은 기록을 다시 올리면 겹치지 않는 열(`client_order_id` 등)에 걸리므로, 올리는 쪽은 `on conflict do nothing`으로 넘긴다.
- 바로잡기가 필요하면(잘못 올린 계좌 별칭 등) 지금은 대시보드에서 표 주인으로 한다. 자주 필요해지면 행을 고치지 않고 "바로잡음" 행을 더하는 표를 따로 제안한다.
- 계좌를 지우는 길은 회원 삭제(연쇄 삭제)뿐이다.

### 10.5 사용자 실행 순서

[supabase/README.md](../../../supabase/README.md)에 적는다. 요약: 대시보드 → SQL Editor → 새 질의에 마이그레이션 파일을 번호 순서대로 하나씩 통째로 붙여 넣고 Run(이미 실행한 파일은 건너뜀) → Table Editor에서 다섯 표에 "RLS enabled"가 붙었는지 본다. 실제 Supabase에서 돌려 보지는 않았다.

### 10.6 검증

[test_supabase_schema](../../../tests/integration/test_supabase_schema.py)가 로컬 Docker의 `postgres:17-alpine`에서 확인한다. 실제 Supabase는 부르지 않는다. `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다.

- Supabase의 `auth` 스키마를 흉내 낸다: `auth.users(id)`, `request.jwt.claims`의 `sub`를 읽는 `auth.uid()`, `anon`·`authenticated` 역할, 그리고 Supabase처럼 `public`의 새 표에 두 역할의 권한을 모두 여는 기본 권한.
- 마이그레이션을 두 번 적용한 뒤: 사용자 A가 표마다 한 행씩 쓰고 읽는다. B와 `anon`은 A의 행을 읽지 못한다. B는 A의 `user_id`로 쓰지 못하고, 자기 `user_id`로 A의 계좌·주문에 행을 붙이지도 못한다. update·delete·truncate는 A에게도 막힌다. 같은 엔진 ID는 한 번만 쌓인다. 체결 행은 새 열을 담고 수수료·세금을 비울 수 있으며, 같은 날 같은 주문의 같은 누적 수량은 한 번만 들어가되 다른 날의 같은 번호·수량은 들어가고, 날짜 없는 옛 제약을 미리 만들어 두고 다시 돌려도 새 제약이 되며, 더한 수량이 누적을 넘지 못하며 옛 열이 없다. 정책 식이 `(select auth.uid()) = user_id`이고 `user_id` 색인과 권한이 맞다. 회원을 지우면 행이 지워진다.
- 회차 상태 `auto_off`: 넣을 수 있고, 목록에 없는 상태는 거부된다. 행이 있는 채로 그 마이그레이션을 다시 적용해도 행이 그대로이고 검사는 하나뿐이며, 정책과 권한은 위와 같다. status와 다른 열을 함께 보는 검사는 다시 적용해도 지워지지 않는다.
- [Database](../../../tests/integration/test_supabase_schema.py#Database)와 [PostgresError](../../../tests/integration/test_supabase_schema.py#PostgresError)는 이 테스트가 `docker exec psql`로 SQL을 보내는 도구다. 새 Python 의존성을 더하지 않기 위해서다.

## 11. 논문 받기(arXiv)

[roboframework.papers.arxiv](../../../src/roboframework/papers/arxiv.py)는 전략 수집 에이전트(EngineAgents.md 10절의 4단계)가 쓸 arXiv 새 논문의 메타데이터(제목, 요약, ID, 판, 낸 날, 고친 날)를 받는다. 본문(PDF)과 원천은 받지 않는다. 받은 것을 파일로 남기는 일과 이미 받은 것을 거르는 일은 engine이 한다. 패키지 루트 [roboframework.papers](../../../src/roboframework/papers/__init__.py)가 공개 심볼을 다시 내보낸다.

### 11.1 공식 문서에서 확인한 것(2026-12-25)

- [arXiv API User's Manual](https://info.arxiv.org/help/api/user-manual.html): 질의는 `export.arxiv.org/api/query`에 `search_query`(분류는 `cat:` 앞붙이), `start`(0부터), `max_results`(한 번에 많아야 2,000, 기본 10), `sortBy`(`relevance`, `lastUpdatedDate`, `submittedDate`), `sortOrder`(`ascending`, `descending`)다. 답은 UTF-8의 Atom 1.0이다. `entry`마다 `id`(`http://arxiv.org/abs/<ID>`, 보통 끝에 `v<판>`), `published`(첫 판을 낸 때), `updated`(받은 판을 낸 때), `title`, `summary`, `link`(판이 붙은 주소)가 있다. 질의의 오류도 같은 꼴로 오고, `entry` 하나의 `summary`에 오류 글이 든다. 같은 질의를 되풀이하면 3초를 띄우라고 한다.
- [arXiv API Terms of Use](https://info.arxiv.org/help/api/tou.html): 3초에 한 번보다 자주 부르지 않고, 연결은 한 번에 하나다. 모든 기계를 합친 한도다. 본문을 저장하거나 내보이지 않는다. 메타데이터는 CC0 1.0이다. User-Agent에 대한 요구는 없다.

### 11.2 받기

- [ArxivClient](../../../src/roboframework/papers/arxiv.py#ArxivClient)`(*, pace_file, http=None, clock=None, sleep=None, max_requests=50, max_retries=3)`.
  - `pace_file`은 여러 프로세스가 함께 쓰는 간격 파일의 경로다(아래 11.3).
  - `max_requests`는 한 객체(한 실행)가 보내는 요청의 수(다시 하기 포함)의 한도다(1~50). 넘으면 보내지 않고 `DAILY_LIMIT`(한 실행의 한도로 쓴다)인 [ArxivError](../../../src/roboframework/papers/arxiv.py#ArxivError)다. `ArxivError`는 읽기 속성 `kind`([6.3](#63-에러-종류)의 `FailureKind`)와 `status`(HTTP 상태, 없으면 `None`)를 갖는다.
- [fetch](../../../src/roboframework/papers/arxiv.py#ArxivClient.fetch)`(category, *, since=None, resume=None, page_size=100, max_pages=5) -> `[PaperBatch](../../../src/roboframework/papers/arxiv.py#PaperBatch).
  - `category`는 [ArxivCategory](../../../src/roboframework/papers/arxiv.py#ArxivCategory)(`q-fin.TR`, `q-fin.PM`, `q-fin.ST`)뿐이다. 질의는 코드가 만든 `search_query=cat:<분류>`, `sortBy=lastUpdatedDate`, `sortOrder=descending`, `start`(처음 0, 이어 받을 때는 `resume`의 `next_start`), `max_results`뿐이고 부르는 쪽의 검색어를 받지 않는다.
  - 고친 날이 새것부터 차례로 받는다. `since`(시간대가 있는 시각)를 주면 `updated`가 `since` 이하인 논문을 만나면 거기서 멈추고 그 앞의 것만 돌려준다. `page_size`(1~500)씩 `max_pages`(1~20)쪽까지 받는다.
  - [PaperBatch](../../../src/roboframework/papers/arxiv.py#PaperBatch)는 `category`, `since`(이 묶음을 받은 기준), `papers`, `total`(질의의 전체 수), `complete`, `next_start`(다 받지 못했으면 이어 받을 자리, 아니면 `None`), `newest_updated`, `next_since`, `removed_characters`(이 묶음에서 지운 글자 수의 합)다.
  - `complete`는 `since`에 닿았거나 `total`까지 받았을 때만 참이다. `total`에 이르기 전에 빈 쪽이 오면 끝으로 보지 않고 `complete=False`와 그 자리의 `next_start`를 돌려준다(그 자리를 다시 받는다). `resume`으로 이어 받는데 `total`이 0으로 와도 앞 묶음과 맞지 않으므로 `complete=False`와 같은 `next_start`를 돌려준다.
  - 이어 받기: `complete`가 아니면 `fetch(category, resume=<그 묶음>)`로 부른다. `resume`은 앞 묶음의 `since`와 `next_start`를 그대로 쓰므로 `since`와 함께 줄 수 없고, 분류가 같아야 하며, 다 받은 묶음은 받지 않는다. 이어 받은 묶음의 `newest_updated`는 앞 묶음들까지 합친 가장 늦은 `updated`다(이어 받는 쪽은 고친 날이 더 이른 논문이므로 그 묶음만의 값을 쓰면 다음 기준이 뒤로 밀린다).
  - 다음 기준: `complete`인 묶음의 `next_since`를 다음 `since`로 남긴다. `next_since`는 `min(newest_updated, 지금)`에서 겹침 [SINCE_OVERLAP](../../../src/roboframework/papers/arxiv.py#SINCE_OVERLAP)(14일)을 뺀 시각이다. 고친 날이 앞날로 적혀 와도 기준이 지금보다 앞으로 가지 않게 지금 시각(`clock`)으로 자른다. 받은 논문이 없으면 준 `since` 그대로다(처음 부를 때처럼 `since`가 없었으면 `None`). 다 받지 못한 묶음의 `next_since`는 `None`이다. 겹침은 arXiv에 늦게 나타나는 논문(고친 날이 이미 지난 시각으로 적혀 나오는 것)이 빠지지 않게 하려는 것이다. 그래서 같은 논문과 판이 여러 번 오며 engine이 ID와 판으로 거른다.
  - 실패: 여러 쪽을 받다가 뒤쪽에서 실패하면 [ArxivError](../../../src/roboframework/papers/arxiv.py#ArxivError)를 내고 그 호출에서 앞서 받은 쪽도 버린다. 부르는 쪽은 남긴 기준(같은 `since`나 같은 `resume`)으로 다시 부른다.
  - [Paper](../../../src/roboframework/papers/arxiv.py#Paper)는 `arxiv_id`(판을 뗀 ID, 예 `2612.01234`나 `q-fin/0501001`), `version`(판, 정수), `title`, `summary`, `published`, `updated`(UTC), `removed_characters`다.
- 글 다듬기([clean_text](../../../src/roboframework/papers/arxiv.py#clean_text)): NFC로 맞추고, 줄바꿈과 탭을 뺀 유니코드 범주 C(제어, 형식, 대리, 사용자 정의, 미할당)의 글자를 지우며 지운 수를 센다. 앞뒤의 공백을 떼고, 제목은 300자, 요약은 5,000자에서 자른다(자른 것은 지운 수에 넣지 않는다). 빈 제목이나 요약은 빈 글 그대로 둔다.

### 11.3 요청의 규칙

- 주소는 `https://export.arxiv.org/api/query`로 고정이다. HTTPS만, 이 호스트만 쓴다. 3xx는 어디로 가든 따르지 않고 `UNKNOWN`인 실패다. 기본 HTTP 함수는 `http.client.HTTPSConnection`으로 이 주소에 바로 보내며, 넘겨주기를 따르는 처리기가 없다. 이 주소(scheme, 호스트, 경로)가 아닌 URL은 보내지 않고 `UNKNOWN`이다. 프록시 환경 변수(`HTTPS_PROXY`, `ALL_PROXY` 등)는 따르지 않고 늘 `export.arxiv.org:443`에 바로 붙는다(`http.client`는 그 변수를 읽지 않는다). 프록시가 있어야만 나갈 수 있는 곳에서는 받기가 연결 실패(`TRANSIENT`)로 끝난다.
- 간격: `pace_file`을 `flock`으로 잠근 채 파일에 적힌 앞 요청의 시작 시각(벽시계)에서 3초가 지날 때까지 기다리고, 지금 시각을 적고, 요청을 보내고 답을 다 읽은 뒤에 잠금을 푼다. 그래서 같은 파일을 쓰는 여러 프로세스가 함께 불러도 3초에 한 번, 연결 하나다. 파일은 주인만 읽고 쓴다(`0600`). 파일을 열거나 잠그지 못하면 `STORAGE`다. 간격 파일은 `O_NOFOLLOW`로 열어 심볼릭 링크를 따르지 않는다(`STORAGE`). 기다림은 많아야 3초다. 파일에 앞날의 시각이 적혀 있거나 숫자 꼴(정수 12자리, 소수 9자리까지)이 아니면 3초를 기다린다. 그래서 잠금을 쥔 채 오래 멈추지 않는다.
- 다시 하기: 503과 429면 `Retry-After`(정수 초, 1~60)나 없으면 `3 × 2^(n-1)`초(60초까지)를 기다렸다 `max_retries`번(0~5)까지 다시 보낸다. 다시 보낼 때도 간격과 요청 수를 지킨다. 500·502·504와 시간 초과, 연결 실패(`status`가 없는 `TRANSIENT`)는 같은 간격과 요청 수 안에서 모두 합쳐 2번까지 다시 한다(기다림은 간격 3초뿐이다). `MALFORMED`, 넘겨주기, 그 밖의 4xx·5xx는 다시 하지 않는다. 다 다시 한 뒤에도 실패하면 그 종류대로 낸다(`AUTH`, `TRANSIENT`, `UNKNOWN`은 [6.3](#63-에러-종류)의 [http_failure_kind](#612-http와-호출-간격)대로). `Retry-After`가 60초를 넘으면 기다리지 않고 다시 하지도 않으며 그 상태의 실패(429는 `RATE_LIMIT`, 503은 `TRANSIENT`)다. 다시 하기 전의 기다림은 잠금 밖에서 한다.
- 크기: 답은 2 MiB(2,097,152바이트)까지 읽으며 세고 넘으면 끊고 `MALFORMED`다. 기본 HTTP 함수는 조각으로 읽어 한도를 넘는 순간 그만 읽는다([read_limited](../../../src/roboframework/papers/arxiv.py#read_limited)). 가짜 HTTP의 답도 길이를 다시 본다. 시간: 답 하나는 연결부터 다 읽기까지 [RESPONSE_DEADLINE_SECONDS](../../../src/roboframework/papers/arxiv.py#RESPONSE_DEADLINE_SECONDS)(60초) 안에 끝난다. 기본 HTTP 함수([https_limited_http](../../../src/roboframework/papers/arxiv.py#https_limited_http))는 소켓의 한 번 기다림을 30초로 둔다(실제 arXiv의 첫 바이트가 10초를 넘긴 일이 있다). 연결과 함께 60초 타이머를 켜고, 60초가 되면 타이머가 소켓을 `shutdown`으로 끊는다. 그래서 첫 바이트가 늦어도 60초까지는 본문을 읽는다. 머리가 느리거나 조각 크기 줄(chunked)이 느리거나 본문이 멈춘 것도 60초에 끊긴다. 끊긴 뒤에는 끝난 것처럼 보이는 본문도 답으로 주지 않고 `TRANSIENT`다. 조각은 `read1`로 읽고, 한도 시각이 지났으면 다음 조각을 읽지 않는다. 연결(`connect()`)은 요청을 보내기 전에 따로 하고, 바로 뒤에 한도가 지났는지 본다. 지났으면 보내지 않고 `TRANSIENT`다. 다만 이름 찾기(DNS)와 연결에는 타이머가 끊을 소켓이 아직 없다. 그래서 이 둘은 60초를 넘어 더 걸릴 수 있다(연결은 소켓 기다림 30초, 이름 찾기는 시스템의 시간 한도까지). 그 밖에는 잠금을 60초보다 오래 쥐지 않는다(소켓을 끊는 데 걸리는 짧은 시간은 뺀다). 머리의 `Content-Length`보다 짧게 끝난 본문(연결이 일찍 닫힘)은 잘린 답이므로 `TRANSIENT`이고 위의 다시 하기를 따른다. chunked 본문이 잘리면 `http.client`가 내는 오류로 역시 `TRANSIENT`다.
- 답의 검사(넘으면 `MALFORMED`): 상태 200, `Content-Type`이 `application/atom+xml`(뒤의 매개변수 허용, `charset`이 있으면 `utf-8`만), 본문은 UTF-8로 엄격히 푼다(깨지면 실패). 본문에 `<!DOCTYPE`나 `<!ENTITY`(대소문자 무시)가 있으면 읽지 않는다. 그래서 XML 파서는 DTD와 엔티티, 바깥 자원을 만나지 않는다. `opensearch:totalResults`가 없거나 `entry`의 `id`, `updated`, `published`가 틀리면 실패다. arXiv의 오류 답(`id`가 `http://arxiv.org/api/errors`로 시작하는 `entry`)은 `UNKNOWN`이고 글에는 오류 글의 앞 200자만 넣는다. 숫자와 날짜도 본다: `totalResults`는 9자리까지, 판은 4자리까지, ID는 64자까지다. `published`와 `updated`는 1991-01-01 이상 2200-01-01 미만이어야 한다. 넘으면 `MALFORMED`다.
- 빈 결과(`entry`가 없음)는 실패가 아니라 빈 `papers`와 `complete=True`다.
- User-Agent는 일반적인 이름 `paper-reader/1.0`만 보낸다. 이메일, 사용자 이름, 저장소 이름을 넣지 않는다.

### 11.4 테스트

[papers/test_arxiv](../../../tests/unit/roboframework/papers/test_arxiv.py)는 가짜 HTTP와 가짜 시계로 시험한다. 실제 arXiv는 부르지 않는다(리드가 한 번 시험한다). 넘겨주기, 크기(가짜와 조각 읽기), `DOCTYPE`과 `ENTITY`, 틀린 `Content-Type`, 깨진 UTF-8, 빈 결과, arXiv의 오류 답, 정해진 질의만 보냄과 HTTPS·호스트, 간격(같은 프로세스와 여러 프로세스), 503·429의 다시 하기와 한 실행의 요청 수, `since`에서 멈추기와 이어 가기, 글 다듬기와 자르기, User-Agent를 본다. 고친 뒤에 더한 시험: 총수 앞의 빈 쪽, `resume`과 합친 `newest_updated`와 `next_since`, 새 논문이 없을 때의 `next_since`, 앞날이나 깨진 간격 파일의 기다림 3초, 심볼릭 링크 간격 파일, 60초를 넘는 `Retry-After`, 긴 숫자와 범위 밖의 날짜, `read1`과 시간 한도. 셋째 판에서 더한 시험: 기본 HTTP 함수가 이 주소에만 30초 소켓으로 보냄, 늦은 머리와 멈춘 본문을 타이머가 끊음, 시간 초과·연결 실패·500·502·504를 2번까지 다시 함과 MALFORMED·4xx는 다시 하지 않음, `next_since`를 지금으로 자름, `resume` 중의 `total` 0. 손질에서 더한 시험: 느린 연결 뒤 한도를 보고 보내지 않음, `Content-Length`보다 짧은 본문은 `TRANSIENT`이고 다시 해서 받음, 프록시 변수를 따르지 않음.

