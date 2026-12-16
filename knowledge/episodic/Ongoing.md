# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## I18 목표 비중을 내릴 때 잘린 몫을 종목의 통화 현금에 넣도록 투자 모델 설계와 코드 고치기

- 시작일: 2026-12-16
- 근거 문서: [투자 모델 설계의 부동소수점과 Decimal의 경계](../semantic/design/Models.md#11-부동소수점과-decimal의-경계), [검토 대기 목록](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- 사용자가 R5에서 잘린 몫을 정책의 기준 통화가 아니라 각 종목의 통화 현금에 넣기로 골랐다(E78). `models` 역할에 맡겨 `decide`가 통화별 묶음으로 나눠 바꾸게 하고, 필요 없어진 설명서의 기준 통화를 뺀다.
- 같은 코드를 고치는 I21과 함께 맡긴다.

### 진행 기록
- 2026-12-16: R6, R7을 검토한 뒤 I21과 함께 `models`에 맡겼다(E81).
- 2026-12-16: `models`가 보고했다(E83). 첫 평가가 중간에 멈춰 0.6.4 규칙으로 다시 맡겼고, 평가자가 수락을 권고하면서 `float`를 가장 짧은 십진 표현으로 옮기는 방식을 올릴 결정으로 적었다(E87). 수락 전에 사용자에게 묻는다(E90).

### 결정 사항
- 잘린 몫은 각 종목의 통화 현금에 넣는다. 반올림 때문에 통화 사이에 환전이 생기지 않는다(R5, E78).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`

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
