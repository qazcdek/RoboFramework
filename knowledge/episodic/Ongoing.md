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

### 결정 사항
- 목표 비중은 여섯째 자리(0.000001)에서 내린다(R7, E80).

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`

## I16 ProjInit 0.6.4로 올리고 체크리스트로 선호 여부 정하기

- 시작일: 2026-12-16
- 근거 문서: [ProjInit 0.6.4 기대 개선점](../prospective/ProjInitChecklist.md), [작업 관리 규칙의 ProjInit 버전 올리기](../procedural/TaskRule.md#49-projinit-버전-올리기)
- 참고 자료: 없음

### 계획
- 사용자가 0.6.4가 나왔다며 올리고 체크리스트로 선호 여부를 정하자고 했다(E85). `projinit upgrade`로 올리고, 다시 쓰인 공통 파일로 체크리스트의 14개 항목을 확인한 뒤, 반영되지 않은 항목 가운데 리드가 지킬 수 있는 것을 사용자에게 하나씩 묻는다(S5).

### 진행 기록
- 2026-12-16: 작업자의 I18, I21 파일이 커밋되지 않아 별도 작업 폴더에서 0.6.3에서 0.6.4로 올렸다. 팀 규칙, 작업 관리 규칙 4.10, 검증 도구, 팀 skill과 작업자·평가자 칸 정의가 바뀌었다.
- 2026-12-16: 체크리스트를 확인했다. 반영 9개, 일부 4개, 없음 1개(C14)다. 선호 후보는 C5 하나다.

### 결정 사항
- 없음

### 변경 파일
- `projinit.toml`
- `.claude/`, `.githooks/`, `.github/`의 공통 파일
- `knowledge/procedural/TaskRule.md`
- `knowledge/procedural/TeamRule.md`
- `knowledge/procedural/VerificationTools.md`
- `knowledge/prospective/ProjInitChecklist.md`
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M1.md`

