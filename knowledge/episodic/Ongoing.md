# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## M2-T6 목표 비중을 정수 주식 수로 바꾸는 국내 자금 배분

- 시작일: 2026-12-16
- 근거 문서: [투자 모델 설계의 입출력 값](../semantic/design/Models.md#4-입출력-값), [시스템 구조](../semantic/Architecture.md)
- 참고 자료: 없음

### 계획
- backtest 역할(worker-6)에 맡긴다. 작업자가 자금 배분 설계 문서를 먼저 쓰고 목업, 구현, 단위 테스트 순으로 만든다.
- R8 결정을 따른다: 주식 수 내림, 비용 모델로 수수료·세금을 미리 뗌, 0.5%p 미만 차이는 매매하지 않음, M2에서 달러 비중 거부.
- 수락하면 문서 인덱스에 자금 배분 설계 문서를 더한다(리드 범위).

### 진행 기록
- 2026-12-16: 사용자가 R8을 정했다(E101). backtest에 맡겼다(E102).

### 결정 사항
- 없음

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/episodic/Board.md`
