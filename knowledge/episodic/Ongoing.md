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
- 2026-12-16: 검사기가 `.gitignore`와 상관없이 코드 루트 아래의 모든 코드 파일을 검사함을 확인했다(`src/desktop/node_modules/` 안의 `.ts` 파일에 포인터 오류가 났다). 그래서 npm 설정을 루트에 두기로 하고 시스템 구조의 디렉터리 표에 적었으며, `desktop` 범위에 루트 npm 설정 파일을 더했다(E17). `.gitignore`에 `node_modules/`, `.venv/` 등을 더했다.
- 2026-12-16: blackboard를 만들고 `engine`(E18)과 `desktop`(E19)에 뼈대를 맡겼다.
- 2026-12-16: 작업 도중 사용자 요청으로 ProjInit을 0.6.2로 올렸다(I2, E20). 별도 작업 폴더에서 올려 커밋했고, blackboard의 검사 명령도 0.6.2로 맞췄다.
- 2026-12-16: `engine`이 엔진 뼈대를 보고했다(E21). 공개 심볼은 `roboframework.get_version()`과 `DISTRIBUTION_NAME`이고 `uv run pytest`로 2개가 통과한다. 평가자의 수락 권고(E22)를 받아 수락하고(E23) 인덱스의 상세 설계 표에 엔진 설계를 링크했다.

### 결정 사항
- 리드는 작업 브랜치 규칙의 `m1-t1-…` 대신 이 클라우드 세션에 정해진 브랜치 `claude/sharp-galileo-un26de`에서 작업한다. 세션이 그 밖의 브랜치로 push하는 것을 허락받지 않았기 때문이다. PR을 열기 전에 사용자에게 브랜치 이름을 확인한다.
- npm 설정(`package.json`, `package-lock.json`)은 루트에 두고 앱의 빌드·테스트 설정은 `src/desktop/`에 둔다. `node_modules/`가 코드 루트 밖에 생겨야 검사기가 통과하기 때문이다. [시스템 구조](../semantic/Architecture.md#6-디렉터리-구조)에 적었다.
- 엔진의 Python 최소 버전은 3.12로 한다. 시스템 구조가 정하지 않은 세부이고, 나중에 올리기 쉽다. [시스템 구조](../semantic/Architecture.md#5-기술-스택)에 적었다.
- PyTorch는 뼈대에 넣지 않고 모델 작업(M2)에서 의존성에 더한다. 뼈대의 설치와 테스트를 가볍게 하기 위해서다.

### 변경 파일
- `projinit.toml`
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/index.md`
- `knowledge/episodic/Board.md`
- `knowledge/semantic/Architecture.md`
- `.gitignore`
- `knowledge/semantic/design/Engine.md`
- `pyproject.toml`
- `uv.lock`
- `.python-version`
- `src/roboframework/__init__.py`
- `tests/unit/roboframework/test_package.py`
