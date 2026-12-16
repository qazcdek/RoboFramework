# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I13 → models
- 목표: 사용자가 매매 정책 구현은 `float` 비중을 내고, 공개 메서드 `decide`가 모든 정책에 같은 규칙으로 `Decimal`로 바꾸기로 정했다(검토 대기 R3, E71). `_decide`가 종목과 통화별 현금 비중을 한 매핑으로 돌려주는 모양은 그대로 두되(R4, E72) 값은 `float`(`Mapping[Instrument | Currency, float]`)로 바꾼다. `decide`가 다음 규칙으로 `TargetWeights`를 만든다: 값을 `require_real`로 검사한다. 합이 1에서 허용 오차(0.000001)보다 많이 벗어나거나, 허용 오차보다 큰 음수가 있으면 `ModelError`다. 허용 오차 안의 작은 음수는 0으로 맞춘다. 기준 통화의 현금을 뺀 칸을 넷째 자리에서 내리고(`ROUND_DOWN`), 기준 통화의 현금 비중은 1에서 그 합을 뺀 값으로 한다(돌려준 매핑에 기준 통화가 없으면 더한다). 기준 통화는 정책의 설명서에 새 필드(예: `base_currency: Currency`)로 적고, 설명서 JSON 쓰기·읽기와 검사도 맞춘다. `TargetWeights`의 엄격한 검사(`Decimal`, 0 이상 1 이하, 합이 정확히 1)는 그대로 둔다.
- 범위: `src/roboframework/models/**`, `tests/unit/roboframework/models/**`, `knowledge/semantic/design/Models.md`.
- 완료 조건: 설계 1.1(바꾸는 일은 정책이 아니라 `decide`가 한다), 5.4, 6절(기준 통화 필드와 어느 모델 종류에 필요한지), 7절(JSON 형식), 8절 표(경계 행은 R3에서 바뀐 것과 이유: 정책은 대부분 `float`를 내고 격리된 모델을 믿지 않으므로 반올림을 바깥의 믿을 수 있는 코드가 한다. 새 잠정 결정인 기준 통화·허용 오차·자릿수 행을 다른 선택지와 함께 더한다)이 새 규칙과 맞는다. 테스트는 softmax 같은 `float` 결과가 합이 정확히 1인 `TargetWeights`가 되는지, 기준 통화가 없을 때 더해지는지, 허용 오차 밖의 합과 음수가 `ModelError`인지 본다. `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.3 projinit check`가 통과한다.
- 참고: 매수만(R1, E61), 통화별 현금 항목과 합이 정확히 1(E64), 설명서 JSON(R2, E70)은 그대로다. 남는 몫이 기준 통화에 모이는 양은 최대 내린 칸 수 × 0.0001이다.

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
