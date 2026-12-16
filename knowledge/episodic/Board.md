# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M1-T2 → connectors
- 목표: 갈아 끼우는 외부 연결 세 가지의 추상 클래스 `LLMClient`(`roboframework.llm`), `BrokerClient`(`roboframework.broker`), `MarketDataSource`(`roboframework.marketdata`)와 이들이 함께 쓰는 시장 타입 모듈 `roboframework.market`을 설계하고 구현한다. 문서 우선 절차대로 설계 문서 `knowledge/semantic/design/Connectors.md`를 먼저 쓴다. 실제 구현(Gemini, 한국투자증권, KRX)은 이용 조건을 확인하는 M2-T1 뒤의 일이니 만들지 않는다.
- 범위: `src/roboframework/market.py`, `src/roboframework/llm/**`, `src/roboframework/broker/**`, `src/roboframework/marketdata/**`, `tests/unit/roboframework/test_market.py`, `tests/unit/roboframework/{llm,broker,marketdata}/**`, `knowledge/semantic/design/Connectors.md`.
- 완료 조건: 루트에서 `uv run pytest`가 통과한다. 공개 동작마다 정상 경우와 실패 경우를 하나 이상 테스트한다(추상 클래스는 테스트 폴더 안의 가짜 구현으로 약속을 확인한다). `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.2 projinit check`가 통과한다. 단, `Connectors.md`의 고아 문서 오류는 리드가 수락할 때 인덱스에 링크하므로 남아도 된다. `@stub:`이 남지 않는다. 표준 라이브러리만 쓴다. 새 의존성이 꼭 필요하면 `막힘`으로 올린다(`pyproject.toml`은 범위 밖이다).
- 참고: 공유 요약 전부. 특히 "설계 원칙"과 "인터페이스가 담아야 할 것". 메서드의 정확한 이름과 시그니처는 네가 정해 설계 문서에 적는다. M1-T3(투자 모델 명세)이 이 작업 뒤에 `roboframework.market`의 시장 타입을 가져다 쓴다.

### M1-T4 → infra
- 목표: 학습과 추론을 다른 컨테이너로 띄우는 Docker Compose 구성을 만들고, 컨테이너가 죽으면 Docker가 자동으로 되살리게 한다. 각 컨테이너가 돌릴 서비스 실행기를 `roboframework.services`에 만든다(학습 서비스, 추론 서비스). 지금은 두 서비스 모두 실제 학습·추론 없이 살아 있음을 알리며 기다리기만 한다. 문서 우선 절차대로 설계 문서 `knowledge/semantic/design/Deploy.md`를 먼저 쓴다.
- 범위: `deploy/**`(Dockerfile, Compose 파일), `.dockerignore`, `src/roboframework/services/**`, `tests/unit/roboframework/services/**`, `tests/integration/**`, `knowledge/semantic/design/Deploy.md`.
- 완료 조건: 루트에서 `uv run pytest`가 통과하고, 그때 컨테이너 통합 테스트는 건너뛴다. `docker compose -f deploy/<compose 파일> config`가 통과한다. `ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest tests/integration`이 실제로 이미지를 만들고 두 서비스를 띄운 뒤, 한 서비스의 프로세스가 죽으면 다시 살아나는 것을 확인하고 통과한다(끝나면 컨테이너와 네트워크를 지운다). 이 환경에는 Docker 데몬이 떠 있다. `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.2 projinit check`가 통과한다. 단, `Deploy.md`의 고아 문서 오류는 남아도 된다. `@stub:`이 남지 않는다. 보고에 이미지 빌드와 통합 테스트에 걸린 시간을 적는다.
- 참고: 공유 요약 전부. 이미지는 `uv.lock`대로 uv로 설치한다(`pyproject.toml`, `uv.lock`은 읽기만 한다). 컨테이너는 root가 아닌 사용자로 돌린다. 학습·추론 컨테이너에는 증권사·LLM 키를 넣지 않는다. 컨테이너 사이의 통신과 작업 대기열은 아직 정하지 않았으므로 만들지 않는다. GPU는 쓰지 않는다. 통합 테스트를 건너뛰는 조건은 `tests/integration/` 안(예: `conftest.py`)에서 처리한다.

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
