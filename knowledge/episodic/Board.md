# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M1-T1 → engine
- 목표: 엔진 Python 패키지 `roboframework`의 뼈대를 uv 프로젝트로 만들고, 루트에서 `uv run pytest`로 단위 테스트가 돌게 한다. 문서 우선 절차대로 엔진 설계 문서 `knowledge/semantic/design/Engine.md`를 먼저 쓴다(패키지 구조, 이번에 만드는 심볼과 동작, 테스트 위치와 명령).
- 범위: `pyproject.toml`, `uv.lock`, `.python-version`, `src/roboframework/**`, `tests/unit/roboframework/**`, `tests/conftest.py`(필요하면), `knowledge/semantic/design/Engine.md`.
- 완료 조건: 루트에서 `uv run pytest`가 통과한다(테스트가 하나 이상 실제로 돈다). `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.1 projinit check`가 통과한다. 단, `Engine.md`가 인덱스에서 도달할 수 없다는 고아 문서 오류는 리드가 수락할 때 인덱스에 링크하므로 남아도 된다. `@stub:` 표시가 남지 않는다. 문서 ↔ 코드 포인터가 양방향으로 걸린다. 보고에 `.gitignore`에 더 넣어야 할 것이 있으면 적는다.
- 참고: 공유 요약의 "시스템 구조 요약". 구성 요소 하위 패키지(API, 데이터 수집 등)의 실제 동작은 뒤 태스크의 일이니, 이번에는 패키지가 설치·임포트되고 테스트가 도는 데 필요한 최소한만 만든다. PyTorch는 모델 작업(M2)에서 더하므로 이번에 의존성에 넣지 않는다. pytest는 개발 의존성(`[dependency-groups]`)으로 둔다.

### M1-T1 → desktop
- 목표: 데스크톱 앱의 뼈대를 Vue 3·TypeScript·Vite·Electron으로 만들고, 루트에서 Vitest로 단위 테스트가 돌게 한다. 문서 우선 절차대로 화면 설계 문서 `knowledge/semantic/design/Desktop.md`를 먼저 쓴다(폴더 구조, Electron 주 프로세스와 화면의 나눔, 이번에 만드는 심볼과 동작, 테스트 위치와 명령).
- 범위: `package.json`, `package-lock.json`, `.npmrc`(필요하면), `src/desktop/**`, `tests/unit/desktop/**`, `knowledge/semantic/design/Desktop.md`.
- 완료 조건: 루트에서 `npm test`가 Vitest로 `tests/unit/desktop/`의 테스트를 돌려 통과한다(테스트가 하나 이상 실제로 돈다). `npm run build`(또는 그에 해당하는 타입 검사·빌드)가 통과한다. `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.1 projinit check`가 통과한다. 단, `Desktop.md`의 고아 문서 오류는 리드가 수락할 때 인덱스에 링크하므로 남아도 된다. `@stub:` 표시가 남지 않는다. 문서 ↔ 코드 포인터가 양방향으로 걸린다. 보고에 리드가 `check.commands`에 넣을 **루트에서 한 줄로 실행하는 명령**을 적는다. CI는 `projinit check`만 돌리고 `npm install`을 따로 하지 않으므로, 그 명령이 의존성 설치(이미 설치됐으면 빨리 끝나야 한다)와 테스트를 함께 해야 한다. 테스트에는 Electron 실행 파일이 필요 없으니 설치 때 내려받지 않는 방법이 있으면 쓴다.
- 참고: 공유 요약의 "시스템 구조 요약". npm 설정(`package.json`)은 루트에 두고, 앱의 빌드·테스트 설정 파일(`vite.config.ts`, `vitest.config.ts`, `tsconfig.json` 등)은 `src/desktop/` 안에 두어 루트 스크립트가 부르게 한다. `node_modules/`가 `src/` 아래에 생기면 검사기가 그 안의 파일까지 검사해 실패하기 때문이다. `.vue` 파일은 포인터 검사 대상이 아니므로 화면 로직은 `.ts`에 두고 `.vue`는 표시만 맡긴다. 설정 파일(`*.config.ts`)도 코드 루트 안의 `.ts`라 `@doc:` 포인터가 필요하다. 이번에 엔진과 실제로 통신하지는 않는다. 엔진 API는 아직 정하지 않았다.

## 공유 요약

### 시스템 구조 요약
- 근거: `knowledge/semantic/Architecture.md`(리드 범위라 작업자는 읽지 못한다. 필요한 내용을 여기 옮겼다).
- 화면(데스크톱 앱)과 엔진을 나눈다. 화면을 닫아도 엔진은 계속 돈다. 데스크톱 앱은 엔진 주소를 설정으로 받는다. 엔진을 서버로 옮기면 주소만 바꾼다.
- 기술: 엔진은 Python 3.12 이상, PyTorch, 의존성과 실행은 uv. 화면은 Vue, TypeScript, Vite, Electron. 테스트는 pytest(엔진), Vitest(화면).
- 디렉터리: `src/roboframework/`는 엔진 Python 패키지로 구성 요소마다 하위 패키지를 둔다. `src/desktop/`는 데스크톱 앱이다. `tests/unit/` 안에서 `roboframework/`와 `desktop/`으로 나눈다. `tests/integration/`, `tests/e2e/`는 이번에 만들지 않는다. `pyproject.toml`, `uv.lock`, `.python-version`, `package.json`, `package-lock.json`은 루트에 둔다.
- 스타일: Python은 `snake_case`(함수·변수)와 `PascalCase`(클래스), 공개 함수에 타입을 적는다. TypeScript는 `camelCase`(함수·변수)와 `PascalCase`(컴포넌트·타입). 금액과 수량 계산에는 부동소수점을 쓰지 않는다(모델 학습·추론은 예외).
- 테스트 실행 명령: 엔진 `uv run pytest`, 화면 `npm test`(Vitest). 테스트는 외부 API를 부르지 않는다.
- 상세 설계 문서는 `knowledge/semantic/design/`에 둔다. 인덱스의 상세 설계 표 링크는 리드가 수락할 때 더한다.
