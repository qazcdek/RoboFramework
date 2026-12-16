# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## M1-T3 투자 모델의 입출력 명세와 설명서 형식 설계와 구현

- 시작일: 2026-12-16
- 근거 문서: [시스템 구조](../semantic/Architecture.md#3-모듈-인터페이스), [제품 비전의 설계 원칙](../semantic/ProductVision.md#5-설계-원칙)
- 참고 자료: 없음

### 계획
- `models` 역할에 맡긴다. 설계 문서 `Models.md`를 먼저 쓰고 `roboframework.models`에 `PredictionModel`, `TradingPolicy` 추상 클래스와 투자 모델 설명서 타입, 설명서를 파일로 읽고 쓰는 함수를 만든다.
- 설명서의 파일 형식은 시스템 구조의 미결정 사항이다. 질문 시점이 batch이므로 작업자가 권하는 형식으로 잠정 결정하고 검토 대기 목록에 남긴다.
- I7과 함께 시작한다. 쓰기 범위가 겹치지 않는다.

### 진행 기록
- 2026-12-16: M1-T2를 받아들인 뒤 시작했다. 작업자 칸이 모자라 `desktop`을 worker-5로 옮기고 worker-2에 `models`를 만들었다(E42). 맡겼다(E43).

### 결정 사항
- 없음

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `projinit.toml`

## I7 엔진 설계의 패키지 구조에 새 하위 패키지 더하기

- 시작일: 2026-12-16
- 근거 문서: [엔진 설계](../semantic/design/Engine.md#2-패키지-구조)
- 참고 자료: 없음

### 계획
- M1-T2와 M1-T4의 평가에서 엔진 설계 2절의 패키지 그림에 새 하위 패키지가 없다는 지적이 있었다. `engine` 역할에 맡겨 그림에 하위 패키지를 더하고 각 설계 문서로 잇는다.

### 진행 기록
- 2026-12-16: M1-T3과 함께 시작해 `engine`에 맡겼다(E44).

### 결정 사항
- 없음

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
