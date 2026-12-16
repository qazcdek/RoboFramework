# 완료

이 문서는 끝난 작업의 상세 기록이다. 최신 기록이 맨 위에 온다. 기록 형식은 [작업 관리 규칙](../procedural/TaskRule.md#5-기록-형식)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 닫힌 마일스톤의 기록은 [작업 관리 규칙](../procedural/TaskRule.md#47-완료-기록-보관)에 따라 보관 문서로 옮긴다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다. 보관 문서: [완료 보관 M0](Done-M0.md), [완료 보관 M1](Done-M1.md).

## I9 목표 비중을 매수만(0 이상) 허용하도록 투자 모델 설계와 코드 고치기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [투자 모델 설계의 입출력 값](../semantic/design/Models.md#4-입출력-값), [검토 대기 목록](../prospective/ReviewQueue.md)
- 참고 자료: 없음

### 계획
- 사용자가 R1에서 목표 비중을 매수만 허용하기로 골랐다(E61). `models` 역할에 맡겨 `TargetWeights`의 검사를 종목마다 0 이상 1 이하, 합 1 이하로 좁히고 설계 문서와 테스트를 맞춘다.
- 정책 구현이 softmax처럼 합이 1인 `float` 비중을 `Decimal`로 바꿀 때 반올림으로 합이 1을 넘지 않게 하는 방법을 설계 1.1에 적는다.
- 사용자가 바로 처리하라고 했다(E62). M1 PR이 병합되지 않았으므로 같은 브랜치에서 한다.

### 진행 기록
- 2026-12-16: `models`에 맡겼다(E63).
- 2026-12-16: 사용자가 현금을 무위험 자산으로 보고 원화와 달러 현금을 따로 목표 비중의 항목으로 적기로 정해(E64), 맡긴 일에 통화별 현금 비중과 합이 정확히 1이라는 조건을 더했다(E65).
- 2026-12-16: `models`가 처음 맡긴 범위(매수만, 합 1 이하)로 보고했다(E66). 맡긴 일이 바뀐 뒤라 평가에 넘기지 않고 같은 작업자에게 바뀐 맡긴 일을 이어 하게 했다.

- 2026-12-16: `models`가 바뀐 맡긴 일로 다시 보고했다(E67). `TargetWeights`에 통화별 현금 비중 `cash`를 더하고, 종목과 현금 비중이 모두 0 이상 1 이하이며 합이 정확히 1이게 했다. 정책이 현금 비중을 내려면 `decide`를 고쳐야 해서, 맡긴 범위에 없던 `base.py`에서 `_decide`가 종목과 현금 비중을 한 매핑으로 돌려주게 바꿨다.
- 2026-12-16: 평가자의 수락 권고(E68)를 받아 수락했다(E69). `_decide`의 반환 모양은 새 인터페이스라 검토 대기 R4로 남겼다. 설계 1.1의 내림 방법은 내린 칸 수 × 0.0001만큼 남는 몫을 받는 현금이 커질 수 있어, 종목이 아주 많은 정책을 만들 때(M2) 자릿수를 다시 본다. 사실·결정 목록에 올릴 것이 없다. 정한 것은 투자 모델 설계에 있다.

### 결정 사항
- 목표 비중은 종목마다 0 이상 1 이하, 합이 1 이하다. 매도 포지션을 내지 않는다(R1, E61).
- 현금은 원화와 달러를 따로 목표 비중의 항목으로 적고, 종목 비중과 현금 비중의 합은 정확히 1이다(사용자 결정, E64).
- 정책 구현의 `_decide`는 종목과 통화별 현금 비중을 한 매핑으로 돌려준다(잠정, R4).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/semantic/design/Models.md`
- `src/roboframework/models/values.py`
- `src/roboframework/models/base.py`
- `tests/unit/roboframework/models/test_values.py`
- `tests/unit/roboframework/models/test_base.py`
- `knowledge/episodic/Done.md`

### 결과
- 매매 정책은 매도 포지션을 낼 수 없고, 목표 비중은 종목과 원화·달러 현금을 더해 정확히 1이다. softmax에 현금 칸을 넣은 결과를 설계 1.1의 방법으로 바꾸면 그대로 목표 비중이 된다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.3 projinit check` 통과(작업자, 평가자, 리드가 각각 실행). `uv run pytest`에서 349개 통과, 3개 건너뜀.
