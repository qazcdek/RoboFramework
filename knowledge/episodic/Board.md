# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I9 → models
- 목표: 사용자가 목표 비중의 음수(매도 포지션)를 허용하지 않고 매수만 허용하기로 정했다(검토 대기 R1, E61). 또 현금을 무위험 자산으로 보고 원화와 달러 현금을 따로 목표 비중의 항목으로 적기로 정했다(E64). `TargetWeights`에 통화별 현금 비중 필드(예: `cash: Mapping[Currency, Decimal]`, `Currency`는 `roboframework.market`의 것)를 더하고, 종목 비중과 현금 비중은 모두 0 이상 1 이하, 종목 비중과 현금 비중을 모두 더하면 정확히 1이어야 한다. 정책 구현이 softmax처럼 현금 칸을 포함해 합이 1인 `float` 비중을 `Decimal`로 바꿀 때 합을 정확히 1로 맞추는 방법(예: 종목 비중을 정해진 자릿수로 내림하고 남는 몫을 현금 항목에 더함)을 설계 1.1에 적는다.
- 범위: `src/roboframework/models/values.py`, `tests/unit/roboframework/models/**`, `knowledge/semantic/design/Models.md`.
- 완료 조건: 음수 비중은 `ValueError`, 합이 1이 아니면 `ValueError`, 현금 키가 `Currency`가 아니면 `TypeError`다. 종목이 하나도 없고 현금만 있어도 된다(모두 현금). 4절 `TargetWeights` 설명, 8절 표의 비중 범위 행(결정, 다른 선택지, 고른 이유: 사용자가 R1에서 매수만을, E64에서 통화별 현금 항목을 골랐다는 것과 국내 개인 공매도 제약), 그 밖에 음수·매도 포지션·절댓값·"나머지는 현금"을 말하는 곳이 모두 새 규칙과 맞는다. `TargetWeights`를 만드는 테스트의 가짜 정책도 맞춘다. `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.3 projinit check`가 통과한다.
- 참고: 레버리지 없음은 그대로다. 하락에 거는 일은 인버스 ETF 같은 종목을 매수하는 것으로 한다. 어느 통화 현금을 얼마나 둘지는 정책이 정하고, 환전과 실제 금액 계산은 자금 배분의 일이다. 다른 결정은 바꾸지 않는다.

## 공유 요약

### 시스템 구조 요약
- 근거: `knowledge/semantic/Architecture.md` 1~8절(리드 범위라 작업자는 읽지 못한다).
- 화면(데스크톱 앱)과 엔진(역할별 컨테이너)을 나눈다. 화면을 닫아도 엔진은 계속 돈다. 엔진은 사용자 컴퓨터에서 시작하고 나중에 서버로 옮길 수 있다.
- 엔진 구성 요소: API, 데이터 수집, 학습, 추론, 백테스트, 에이전트, 격리 실행, 위험 관리, 주문. 증권사 키는 주문 구성 요소만 쓴다(데이터 수집은 시세 조회에 필요하면 읽기용으로만). 학습·추론·백테스트·에이전트는 키가 없다.
- 주문은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐른다. 엔진이 다시 켜지면 새 주문을 내기 전에 증권사의 실제 잔고와 미체결 주문을 먼저 맞춰 본다.
- 엔진 패키지 모듈: `roboframework.market`(공통 시장 타입), `roboframework.llm`, `roboframework.broker`, `roboframework.marketdata`, `roboframework.models`, `roboframework.services`(컨테이너 서비스 실행기).
- 갈아 끼우는 추상 클래스와 첫 구현: `LLMClient`(Gemini), `BrokerClient`(한국투자증권), `MarketDataSource`(국내 KRX·한국투자증권, 미국 FMP — S4), `PredictionModel`·`TradingPolicy`(`knowledge/semantic/design/Models.md`).
- 데이터: 시세와 학습 데이터는 사용자 컴퓨터의 Parquet, 계정·이력은 Supabase, 키는 사용자 컴퓨터에 암호화해 둔다.
- 기술: Python 3.12 이상, uv. 컨테이너는 Docker Compose(여러 대로 넓힐 때 k8s). 테스트는 pytest.
- 테스트: 단위는 `tests/unit/roboframework/` 아래에 `src/roboframework/` 구조를 따라 두고, 통합은 `tests/integration/`. 테스트는 외부 API와 실전 계좌를 부르지 않는다. 컨테이너 통합 테스트는 `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다.
- 스타일: 함수·변수 `snake_case`, 클래스 `PascalCase`, 공개 함수에 타입. 금액과 수량 계산에 부동소수점을 쓰지 않는다(`decimal.Decimal`). 모델의 학습과 추론은 예외다.

### 설계 원칙
- 근거: `knowledge/semantic/ProductVision.md` 2~5절.
- 투자 범위: 처음은 국내 주식, 미국 주식, ETF. 나중에 옵션(콜·풋), 선물. 증권사는 한국투자증권으로 시작해 다른 증권사로 넓힌다. 보유 주기는 단타부터 몇 달까지 섞는다(일봉과 분봉이 모두 필요하다).
- 모의투자가 기본이다. 실전 투자는 사용자가 직접 켜야 한다.
- 손실 한도, 주문 한도, 긴급 정지는 에이전트와 모델 밖에 두고 클라우드 연결이 끊겨도 동작한다.
- LLM은 실시간 주문을 정하지 않는다. 전략과 모델을 만드는 데만 쓴다.
- LLM 비용에 하루·한 달 한도를 둔다. 넘으면 에이전트를 멈춘다.
- 에이전트와 모델의 코드는 격리해 실행하고, 키와 회원 정보와 허락하지 않은 네트워크에 접근할 수 없다.
