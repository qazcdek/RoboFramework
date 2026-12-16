# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## M1-T2 LLM, 증권사, 시장 데이터의 추상 클래스 설계와 구현

- 시작일: 2026-12-16
- 근거 문서: [시스템 구조](../semantic/Architecture.md#3-모듈-인터페이스)
- 참고 자료: 없음

### 계획
- `connectors` 역할에 맡긴다. 설계 문서 `Connectors.md`를 먼저 쓰고 `LLMClient`, `BrokerClient`, `MarketDataSource` 추상 클래스와 공통 시장 타입 `roboframework.market`을 만든다.
- 첫 구현(Gemini, 한국투자증권, KRX)은 이용 조건을 확인하는 M2-T1 뒤에 만든다. 이번에는 추상 클래스와 타입, 테스트용 가짜 구현만 만든다.
- 보고를 평가자에게 맡겨 수락하고, 인덱스에 설계 문서를 링크한다.

### 진행 기록
- 2026-12-16: 사용자가 M1을 이어서 진행하라고 했다(E29). PR 단위가 마일스톤이므로 마일스톤 끝(M1)까지 자율 실행한다. M1-T4와 함께 시작했다. M1-T3은 이 작업의 시장 타입을 쓰므로 이 작업을 받아들인 뒤 시작한다.
- 2026-12-16: 엔진 패키지를 역할별로 나눴다. `engine`은 패키지 루트와 프로젝트 설정만 맡고, 이 작업은 `connectors`(worker-3)가 맡는다(E30, E31).

### 결정 사항
- 엔진 패키지의 하위 모듈 이름(`market`, `llm`, `broker`, `marketdata`, `models`, `services`)을 정해 [시스템 구조](../semantic/Architecture.md#3-모듈-인터페이스)에 적었다. 시스템 구조가 정한 구성 요소와 추상 클래스를 따른 세부다.

### 변경 파일
- `knowledge/semantic/Architecture.md`
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/AutonomousRunLog.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `projinit.toml`

## M1-T4 학습과 추론을 나눈 컨테이너 구성과 자동 되살리기

- 시작일: 2026-12-16
- 근거 문서: [제품 비전의 실행 환경](../semantic/ProductVision.md#43-실행-환경), [시스템 구조](../semantic/Architecture.md#5-기술-스택)
- 참고 자료: 없음

### 계획
- `infra` 역할에 맡긴다. 설계 문서 `Deploy.md`를 먼저 쓰고, `deploy/`에 학습과 추론을 다른 컨테이너로 띄우는 Docker Compose 설정과 이미지를, `roboframework.services`에 두 서비스의 실행기를 만든다.
- 컨테이너가 죽으면 Docker가 되살리게 하고, 실제로 되살아나는지 통합 테스트로 확인한다. 이 테스트는 이미지를 만들어 느리므로 일괄 검사에 넣지 않고 명령을 따로 둔다.
- 컨테이너 사이의 통신과 작업 대기열은 아직 정하지 않았으므로 만들지 않는다.

### 진행 기록
- 2026-12-16: M1-T2와 함께 시작했다(E29). 이 환경에 Docker가 있어 데몬을 띄우고 이미지를 받을 수 있음을 확인했다. `infra`(worker-4) 역할을 만들어 맡겼다(E30, E32).

### 결정 사항
- 컨테이너 통합 테스트는 이미지를 만들어 느리므로 기본 `uv run pytest`에서는 건너뛰고, 환경 변수를 켤 때만 돈다. [코드 작업 규칙의 실행](../procedural/CodeRule.md#53-실행)대로 시스템 구조에 그 결정을 적는다.

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
