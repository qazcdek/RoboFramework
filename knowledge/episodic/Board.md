# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T6 → backtest
- 목표: 매매 정책이 낸 목표 비중(`TargetWeights`)을 국내 종목의 정수 주식 수와 매매 수량으로 바꾸는 자금 배분을 `roboframework.allocation`에 만든다. 공유 요약의 "자금 배분 결정(R8)"을 그대로 따른다.
- 범위: backtest의 쓰는 곳 안에서 한다. 코드 작업 규칙대로 자금 배분 설계 문서를 먼저 쓰고, 목업, 구현, 단위 테스트 순으로 만든다. 고칠 파일 예: `knowledge/semantic/design/Allocation.md`, `src/roboframework/allocation/__init__.py`, `tests/unit/roboframework/allocation/test_allocate.py`. 문서 인덱스는 리드가 수락할 때 고치므로 건드리지 않는다.
- 완료 조건: 아래를 모두 만족한다.
  1. 설계 문서에 공개 심볼, 입력과 출력, 오류, 계산 순서, 테스트가 있고 구현한 심볼은 코드 포인터 링크다.
  2. 공유 요약의 공개 인터페이스(입력, 출력, 비용 모델)를 그대로 지킨다. 바꿔야 하면 구현하기 전에 보고에 이유를 적고 멈춘다.
  3. 단위 테스트가 다음을 각각 확인한다: 주식 수 내림과 남는 돈의 현금화, 비용을 뗀 뒤 매매 뒤 현금이 음수가 되지 않음(가격이 크고 예산이 빠듯한 경우 포함), 0.5%p 미만 차이의 건너뜀과 기준값 경계, 목표 비중 0인 보유 종목의 전량 매도, 달러 종목·달러 현금 비중 거부, 가격 누락·0 이하 가격·음수 보유 같은 잘못된 입력, 비용 0 구현과 비율 구현의 값.
  4. 금액과 수량에 `float`를 쓰지 않는다(`Decimal`, 수량은 `int`).
  5. `uv run pytest`와 `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.4 projinit check`가 통과한다.
- 참고: `knowledge/semantic/design/Models.md` 4절(`TargetWeights`)과 1.1, `knowledge/semantic/design/Connectors.md` 3절(공통 시장 타입). 결정 S6(일이 바뀌면 바로 알림).

## 공유 요약

### 자금 배분 결정(R8)
- 근거: 검토 대기 목록 R8, 사건 E101.
- 주식 수는 목표 금액을 원주가로 나눠 내린다. 남는 돈은 그 통화의 현금으로 둔다.
- 수수료와 세금은 비용 모델이 주문 하나(매수·매도, 종목, 수량, 가격)의 예상 비용을 그 종목 통화의 `Decimal`로 낸다. 자금 배분은 그만큼을 매수 예산에서 미리 떼어, 매매 뒤 현금이 음수가 되지 않게 매수 수량을 줄인다. 정확한 한국투자증권 기준은 나중(M3-T7)에 이 비용 모델의 구현으로 넣는다. 그래서 M2는 추상 비용 모델과, 비용 0 구현, 매수·매도 수수료율과 매도 세율을 만들 때 받는 비율 구현만 둔다. 비율 구현의 비율에는 기본값을 두지 않는다.
- 목표 비중과 지금 비중의 차이가 0.005(0.5%p) 미만인 종목은 매매하지 않고 지금 수량을 둔다. 기준값은 인자로 받고 기본값이 0.005다. 단, 목표 비중이 0인 보유 종목은 차이와 관계없이 모두 판다. 작은 잔량이 남아 정책이 뺀 종목을 계속 들고 있지 않게 하기 위해서다.
- M2는 국내만 다룬다. 달러 종목 비중이나 달러 현금 비중이 0보다 크면 오류로 거부한다. 환전은 M7에서 정한다.
- 공개 인터페이스: 입력은 `TargetWeights`, 지금 보유(종목별 `int` 주식 수, 0 이상), 통화별 현금(`Decimal`), 종목별 가격(`Decimal`, 원주가, 0보다 큼), 비용 모델, 건너뛰기 기준이다. 평가 금액은 원화 현금과 보유 종목 평가액의 합이다. 출력은 종목별 목표 주식 수, 종목별 매매 수량(양수 매수, 음수 매도, 0은 넣지 않음), 예상 비용의 합, 매매 뒤 통화별 현금을 담은 바꿀 수 없는 값이다. 목표 비중이나 보유가 있는데 가격이 없는 종목은 오류다. 타입이 틀리면 `TypeError`, 값이 틀리면 `ValueError`다(외부 연결 설계의 관례).

### 시스템 구조 요약
- 근거: `knowledge/semantic/Architecture.md` 1~8절(리드 범위라 작업자는 읽지 못한다).
- 화면(데스크톱 앱)과 엔진(역할별 컨테이너)을 나눈다. 화면을 닫아도 엔진은 계속 돈다. 엔진은 사용자 컴퓨터에서 시작하고 나중에 서버로 옮길 수 있다.
- 엔진 구성 요소: API, 데이터 수집, 학습, 추론, 백테스트, 에이전트, 격리 실행, 위험 관리, 주문. 증권사 키는 주문 구성 요소만 쓴다(데이터 수집은 시세 조회에 필요하면 읽기용으로만). 학습·추론·백테스트·에이전트는 키가 없다.
- 주문은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐른다. 엔진이 다시 켜지면 새 주문을 내기 전에 증권사의 실제 잔고와 미체결 주문을 먼저 맞춰 본다.
- 엔진 패키지 모듈: `roboframework.market`(공통 시장 타입), `roboframework.llm`, `roboframework.broker`, `roboframework.marketdata`, `roboframework.models`, `roboframework.services`(컨테이너 서비스 실행기). M2에서 `roboframework.storage`(Parquet 저장소), `roboframework.collector`(수집기), `roboframework.features`(통계량), `roboframework.backtest`, `roboframework.allocation`(자금 배분)을 더한다.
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
