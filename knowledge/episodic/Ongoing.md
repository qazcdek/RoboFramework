# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## M1-T1 엔진과 데스크톱 앱의 뼈대와 테스트 명령 만들기

- 시작일: 2026-12-16
- 근거 문서: [시스템 구조](../semantic/Architecture.md)
- 참고 자료: 없음

### 계획
- 팀에 엔진(`engine`)과 화면(`desktop`) 역할을 만들어 뼈대를 나눠 맡긴다.
- `engine`: 엔진 설계 문서를 먼저 쓰고, uv로 관리하는 `src/roboframework/` 패키지와 `tests/unit/roboframework/`의 pytest 단위 테스트를 만든다. `uv run pytest`가 통과해야 한다.
- `desktop`: 화면 설계 문서를 먼저 쓰고, `src/desktop/`에 Vue·TypeScript·Vite·Electron 뼈대와 `tests/unit/desktop/`의 Vitest 단위 테스트를 만든다. 루트에서 한 명령으로 테스트가 돌아야 한다.
- 두 보고를 평가자에게 맡겨 받은 뒤, 테스트 명령을 `projinit.toml`의 `check.commands`에 적고 시스템 구조와 README, `.gitignore`를 맞춘다.
- 컨테이너(`deploy/`)는 M1-T4, 데이터베이스(`supabase/`)는 뒤 마일스톤에서 만든다. 이 작업에서는 만들지 않는다.

### 진행 기록
- 2026-12-16: 작업을 시작했다. `core.hooksPath`가 `.githooks`임을 확인했다. 사실·결정 목록은 없고, 기억 검색에서 시스템 구조 8절의 테스트 명령(`uv run pytest`, `npm test`) 말고 관련 결정은 찾지 못했다.
- 2026-12-16: 팀에 역할이 없어 `engine`(worker-1)과 `desktop`(worker-2)을 만들고, 리드 범위에 `.gitignore`를 더했다(E16).

### 결정 사항
- 리드는 작업 브랜치 규칙의 `m1-t1-…` 대신 이 클라우드 세션에 정해진 브랜치 `claude/sharp-galileo-un26de`에서 작업한다. 세션이 그 밖의 브랜치로 push하는 것을 허락받지 않았기 때문이다. PR을 열기 전에 사용자에게 브랜치 이름을 확인한다.

### 변경 파일
- `projinit.toml`
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/index.md`
