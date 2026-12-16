# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## I21 목표 비중을 여섯째 자리에서 내리도록 투자 모델 설계와 코드 고치기

- 시작일: 2026-12-16
- 근거 문서: [투자 모델 설계의 부동소수점과 Decimal의 경계](../semantic/design/Models.md#11-부동소수점과-decimal의-경계), [검토 대기 목록](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- 사용자가 R7에서 목표 비중을 넷째 자리가 아니라 여섯째 자리에서 내리기로 골랐다(E80). I18과 함께 `models`에 맡긴다.

### 진행 기록
- 2026-12-16: I18과 함께 `models`에 맡겼다(E82).
- 2026-12-16: `models`가 보고했다(E84). 평가자가 `test_values.py`에 넷째 자리 기대값이 남아 반려를 권고해(E88) 완료 조건 미달로 반려했다(E89).

### 결정 사항
- 목표 비중은 여섯째 자리(0.000001)에서 내린다(R7, E80).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
