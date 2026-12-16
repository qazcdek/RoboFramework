# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### I21 → models
- 목표: 사용자가 목표 비중을 넷째 자리가 아니라 여섯째 자리(0.000001)에서 내리기로 정했다(검토 대기 R7, E80). 종목이 1,000개여도 한 통화 현금에 쏠리는 양이 0.001 안이 되게 하기 위해서다. I18의 규칙에 이 자릿수를 쓴다.
- 범위: I18과 같다.
- 완료 조건: 자릿수 상수가 여섯째 자리이고, 설계 1.1과 8절(R7 행은 바뀐 것과 이유: 1억 원 배분이면 한 단위가 100원이라 주식 한 주 가격보다 훨씬 작다), 테스트의 기대값이 이 자릿수와 맞는다. `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.4 projinit check`가 통과한다.
- 참고: I18과 한 번에 해도 된다. 보고는 작업마다 따로 낸다.
- 고칠 점: `tests/unit/roboframework/models/test_values.py`의 `test_truncated_softmax_weights_sum_to_exactly_one`이 넷째 자리와 옛 기준 통화 규칙으로 기대값을 계산한다(완료 조건 미달, E89). 설계 1.1의 변환을 다시 계산하지 않는 `TargetWeights` 자체의 검사(예: 여섯째 자리 값들의 합이 정확히 1이면 받음)로 바꾸고 주석도 맞춘다. 변환은 `test_base.py`가 본다. I18의 변환 코드는 사용자 결정을 기다리므로 건드리지 않는다.
- 평가: 간단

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
