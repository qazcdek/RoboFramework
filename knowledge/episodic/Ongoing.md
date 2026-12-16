# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## I13 매매 정책의 `float` 비중을 공개 메서드가 `Decimal`로 바꾸도록 투자 모델 설계와 코드 고치기

- 시작일: 2026-12-16
- 근거 문서: [투자 모델 설계의 부동소수점과 Decimal의 경계](../semantic/design/Models.md#11-부동소수점과-decimal의-경계), [검토 대기 목록](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- 사용자가 R3에서 정책 구현은 `float` 비중을 내고 공개 메서드가 `Decimal`로 바꾸기로 골랐고(E71), R4에서 종목과 현금 비중을 한 매핑으로 돌려주는 모양을 그대로 두기로 했다(E72). `models` 역할에 맡겨 `decide`가 모든 정책에 같은 규칙으로 바꾸게 하고 설계와 테스트를 맞춘다.
- 남는 몫을 받을 통화는 설명서의 기준 통화, 허용 오차는 0.000001, 자릿수는 넷째 자리로 잠정 결정하고 검토 대기 목록에 남긴다.
- M1 PR이 병합되지 않았으므로 같은 브랜치에서 한다.

### 진행 기록
- 2026-12-16: R4 검토 뒤 바로 시작해 `models`에 맡겼다(E73).

### 결정 사항
- 매매 정책 구현은 종목과 통화별 현금 비중을 한 `float` 매핑으로 돌려주고, 공개 메서드 `decide`가 모든 정책에 같은 규칙으로 `Decimal`로 바꾼다(R3, E71, R4, E72).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
