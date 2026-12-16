# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M1-T3 → models
- 목표: 갈아 끼우는 투자 모델의 입출력 명세를 정한다. `roboframework.models`에 예측 모델 `PredictionModel`(통계량을 받아 예측값과 확신도를 낸다)과 매매 정책 `TradingPolicy`(통계량과 예측값을 받아 종목별 목표 비중을 낸다)의 추상 클래스, 그리고 모델마다 붙는 설명서 타입과 그것을 파일로 쓰고 읽는 함수를 만든다. 문서 우선 절차대로 설계 문서 `knowledge/semantic/design/Models.md`를 먼저 쓴다.
- 범위: `src/roboframework/models/**`, `tests/unit/roboframework/models/**`, `knowledge/semantic/design/Models.md`.
- 완료 조건: 루트에서 `uv run pytest`가 통과한다. 공개 동작마다 정상 경우와 실패 경우를 하나 이상 테스트한다(추상 클래스는 테스트 폴더 안의 가짜 구현으로 약속을 확인한다). `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.2 projinit check`가 통과한다. 단, `Models.md`의 고아 문서 오류는 리드가 수락할 때 인덱스에 링크하므로 남아도 된다. `@stub:`이 남지 않는다. 표준 라이브러리와 `roboframework.market`만 쓴다. 새 의존성(numpy, PyTorch 등)이 꼭 필요하면 `막힘`으로 올린다. 보고에 아래 "잠정 결정"을 따로 적는다.
- 참고: 공유 요약 전부, 특히 "투자 모델 명세가 담아야 할 것". 시장·종목·봉 타입은 `roboframework.market`(`src/roboframework/market.py`, 설계 `knowledge/semantic/design/Connectors.md` 3절)을 가져다 쓰고 다시 만들지 않는다. 외부 연결 설계 1절의 관례(바꿀 수 없는 dataclass를 만들 때 검사, 공개 메서드가 검사하고 구현은 `_` 보호 메서드만 채움)를 따르면 엔진 안에서 일관된다. 실제 모델(기본 제공 모델)은 M2의 일이니 만들지 않는다. 잠정 결정: 설명서의 파일 형식처럼 아직 정하지 않은 것은 네가 권하는 안으로 정해 설계 문서에 적고, 보고에 정한 것과 다른 선택지, 고른 이유를 적는다.

### I7 → engine
- 목표: 엔진 설계(`knowledge/semantic/design/Engine.md`) 2절의 패키지 구조 그림과 설명에 지금 있는 하위 모듈 `market`, `llm`, `broker`, `marketdata`, `services`를 더하고, 각 모듈의 설계 문서(`Connectors.md`, `Deploy.md`)로 링크한다. `models`는 M1-T3이 동시에 만드는 중이니 이름과 한 줄 설명만 적고 링크는 걸지 않는다(설계 문서 `Models.md`가 아직 없다).
- 범위: `knowledge/semantic/design/Engine.md`.
- 완료 조건: `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.2 projinit check`가 통과한다(models 범위 파일에서 난 오류는 빼고 보고한다). 코드는 바꾸지 않는다.
- 참고: 공유 요약의 "시스템 구조 요약"의 엔진 패키지 모듈 목록. 각 모듈이 무엇을 담는지는 `src/roboframework/` 코드와 `Connectors.md`, `Deploy.md`에서 읽는다.

## 공유 요약

### 시스템 구조 요약
- 근거: `knowledge/semantic/Architecture.md` 1~8절(리드 범위라 작업자는 읽지 못한다).
- 화면(데스크톱 앱)과 엔진(역할별 컨테이너)을 나눈다. 화면을 닫아도 엔진은 계속 돈다. 엔진은 사용자 컴퓨터에서 시작하고 나중에 서버로 옮길 수 있다.
- 엔진 구성 요소: API, 데이터 수집, 학습, 추론, 백테스트, 에이전트, 격리 실행, 위험 관리, 주문. 증권사 키는 주문 구성 요소만 쓴다(데이터 수집은 시세 조회에 필요하면 읽기용으로만). 학습·추론·백테스트·에이전트는 키가 없다.
- 주문은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐른다. 엔진이 다시 켜지면 새 주문을 내기 전에 증권사의 실제 잔고와 미체결 주문을 먼저 맞춰 본다.
- 엔진 패키지 모듈: `roboframework.market`(공통 시장 타입), `roboframework.llm`, `roboframework.broker`, `roboframework.marketdata`, `roboframework.models`(M1-T3), `roboframework.services`(컨테이너 서비스 실행기).
- 갈아 끼우는 추상 클래스와 첫 구현: `LLMClient`(Gemini), `BrokerClient`(한국투자증권), `MarketDataSource`(국내 KRX·한국투자증권, 미국 FMP — S3), `PredictionModel`·`TradingPolicy`(M1-T3).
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

### 인터페이스가 담아야 할 것
- `LLMClient`: 비용 한도를 지킬 수 있게 호출마다 사용량(입력·출력 토큰 수)을 돌려준다. 주문 경로와 이어지지 않는다.
- `BrokerClient`: 계좌 잔고, 보유 종목, 미체결 주문 조회, 주문 내기와 취소. 연결된 계좌가 모의인지 실전인지 알 수 있어야 하고, 실전은 명시적으로 켜야만 쓰게 한다. 엔진이 다시 켜질 때 잔고와 미체결 주문을 맞춰 볼 수 있어야 한다.
- `MarketDataSource`: 종목 정보, 일봉, 분봉. 국내와 미국 시장을 함께 다룬다. 시각은 시간대가 있는 값으로 다룬다.
- 시장 타입(`roboframework.market`): 시장, 종목, 시세 등 위 세 클래스와 M1-T3의 투자 모델 설명서(대상 시장)가 함께 쓰는 타입. 옵션과 선물로 넓힐 때 깨지지 않게 둔다.

### 투자 모델 명세가 담아야 할 것
- 근거: `knowledge/semantic/Architecture.md` 3절, `knowledge/semantic/ProductVision.md` 4.4·5절, E8.
- 다른 코드는 추상 클래스만 안다. 모델은 모듈처럼 갈아 끼우고, 나중에 모델을 사고파는 플랫폼으로 넓혀도 설계가 막지 않아야 한다(지금은 범위 밖).
- `PredictionModel`: 통계량을 받아 예측값과 확신도를 낸다. `TradingPolicy`: 통계량과 예측값을 받아 목표 비중을 낸다. 목표 비중은 자금 배분과 위험 관리를 거쳐서만 주문이 된다(`추론 → 자금 배분 → 위험 관리 → 주문`). 모델은 증권사, LLM, 키에 닿지 않는다(`roboframework.broker`, `roboframework.llm`을 가져오지 않는다).
- 모델 안의 학습·추론은 부동소수점을 써도 된다. 금액·수량 계산으로 넘어가는 값의 경계는 설계에서 분명히 한다.
- 설명서 항목: 입출력 형식(어떤 통계량을 받고 무엇을 내는지), 대상 시장, 보유 주기, 학습 기간, 필요한 데이터(시장, 봉 주기), 버전, 백테스트 결과.
- 진화가 볼 수 없는 검증 구간을 둔다. 이 구간과 모의투자를 통과한 모델만 실전 투자에 쓴다. 그래서 설명서의 성과 기록은 학습에 쓴 구간과 검증 구간을 구분할 수 있어야 한다.
- 에이전트와 모델의 코드는 나중에 격리해 실행한다(격리 방식은 미결정). 설명서는 코드를 실행하지 않고도 읽을 수 있어야 한다.
