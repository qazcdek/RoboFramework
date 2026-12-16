# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## I9 목표 비중을 매수만(0 이상) 허용하도록 투자 모델 설계와 코드 고치기

- 시작일: 2026-12-16
- 근거 문서: [투자 모델 설계의 입출력 값](../semantic/design/Models.md#4-입출력-값), [검토 대기 목록](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- 사용자가 R1에서 목표 비중을 매수만 허용하기로 골랐다(E61). `models` 역할에 맡겨 `TargetWeights`의 검사를 종목마다 0 이상 1 이하, 합 1 이하로 좁히고 설계 문서와 테스트를 맞춘다.
- 정책 구현이 softmax처럼 합이 1인 `float` 비중을 `Decimal`로 바꿀 때 반올림으로 합이 1을 넘지 않게 하는 방법을 설계 1.1에 적는다.
- 사용자가 바로 처리하라고 했다(E62). M1 PR이 병합되지 않았으므로 같은 브랜치에서 한다.

### 진행 기록
- 2026-12-16: `models`에 맡겼다(E63).

### 결정 사항
- 목표 비중은 종목마다 0 이상 1 이하, 합이 1 이하다. 매도 포지션을 내지 않는다(R1, E61).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
