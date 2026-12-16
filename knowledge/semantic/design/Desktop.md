# 데스크톱 앱 설계

이 문서는 데스크톱 앱(화면)의 폴더 구조, Electron 주 프로세스와 화면의 나눔, 구현할 심볼과 동작, 빌드와 테스트 방법을 정한다. 화면과 엔진을 나누는 전체 구조는 [시스템 구조](../Architecture.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 범위

M1-T1은 앱의 뼈대만 만든다. 창 하나를 열어 Vue 화면을 보여 주고, 루트에서 빌드와 단위 테스트가 돈다.

- 엔진과 통신하지 않는다. 엔진 API를 정한 뒤의 태스크에서 엔진 주소 설정과 통신을 더한다.
- 화면이 주 프로세스의 기능을 쓰지 않으므로 preload 스크립트를 두지 않는다. 필요해지면 preload에서 `contextBridge`로 필요한 함수만 내보낸다([3. 주 프로세스와 화면의 나눔](#3-주-프로세스와-화면의-나눔)).

## 2. 폴더 구조

npm 설정(`package.json`, `package-lock.json`)은 저장소 루트에 두고, 앱의 코드와 빌드·테스트 설정은 `src/desktop/` 안에 둔다. 루트의 npm 스크립트가 `src/desktop/`의 설정 파일을 부른다. `node_modules/`는 루트에 생긴다. `src/` 아래에 생기면 검사기가 그 안의 파일까지 코드로 검사하기 때문이다.

| 경로 | 용도 |
| --- | --- |
| `src/desktop/main/` | Electron 주 프로세스 코드([4. 주 프로세스](#4-주-프로세스)) |
| `src/desktop/renderer/` | 화면 코드. Vite의 루트이며 `index.html`이 여기 있다([5. 화면](#5-화면)) |
| `src/desktop/vite.config.ts` | 화면 빌드 설정 |
| `src/desktop/vitest.config.ts` | 단위 테스트 설정 |
| `src/desktop/tsconfig.json` | 타입 검사 설정. 화면, 주 프로세스, 테스트, 설정 파일 전부를 검사한다. 출력하지 않는다 |
| `src/desktop/tsconfig.main.json` | 주 프로세스 컴파일 설정. `out/desktop/main/`에 JavaScript를 낸다 |
| `tests/unit/desktop/` | 단위 테스트. 안은 `src/desktop/`의 구조(`main/`, `renderer/`)를 따른다 |
| `out/desktop/` | 빌드 결과(`main/`, `renderer/`). git에서 뺀다 |

- `package.json`은 `"type": "module"`이다. 주 프로세스도 ES 모듈로 컴파일해 Electron이 ES 모듈로 읽는다. `package.json`의 `main`은 `out/desktop/main/main.js`다.
- `.vue` 파일은 포인터 검사 대상이 아니므로 표시만 맡기고, 판단이나 계산이 필요한 로직은 `.ts`에 둔다.

## 3. 주 프로세스와 화면의 나눔

| 구분 | 실행 환경 | 맡는 일 |
| --- | --- | --- |
| 주 프로세스 | Node.js와 Electron API | 앱 수명(시작, 창이 모두 닫힘, 다시 활성화), 창 만들기, 화면 파일 읽어 들이기 |
| 화면(renderer) | 창 안의 웹 페이지. Node.js API를 쓰지 못한다 | Vue로 그리는 사용자 화면 |

- 화면은 격리한다. 창의 `webPreferences`는 `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`다. 화면 코드가 Node.js와 파일 시스템에 직접 닿지 못하게 하기 위해서다.
- 화면은 빌드 결과 파일(`out/desktop/renderer/index.html`)을 `file://`로 읽는다. 그래서 화면 빌드의 `base`는 상대 경로 `./`다.
- 화면의 `index.html`은 콘텐츠 보안 정책 `default-src 'self'`를 둔다. 앱 자신의 파일만 읽는다.

## 4. 주 프로세스

주 프로세스 코드는 [app.ts](../../../src/desktop/main/app.ts)와 진입점 [main.ts](../../../src/desktop/main/main.ts)다. 동작은 `app.ts`에 두고 `main.ts`는 부르기만 해서, 동작을 Electron 없이 단위 테스트한다.

- [createMainWindow](../../../src/desktop/main/app.ts#createMainWindow)`(indexHtmlPath: string): Promise<BrowserWindow>`: 주 창을 만들고 화면 파일을 읽어 들인다.
  - 창은 너비 1200, 높이 800, 제목 `RoboFramework`이고, `webPreferences`는 [3절](#3-주-프로세스와-화면의-나눔)의 격리 설정이다.
  - `indexHtmlPath`를 `loadFile`로 읽고, 다 읽으면 그 창으로 이행한다.
  - 읽기가 실패하면 그 오류로 거부한다.
- [startApp](../../../src/desktop/main/app.ts#startApp)`(indexHtmlPath: string): void`: 앱 수명 이벤트를 등록한다.
  - 앱이 준비되면 `createMainWindow(indexHtmlPath)`로 주 창을 연다.
  - 창이 모두 닫히면 앱을 끝낸다(`app.quit()`). macOS(`process.platform === "darwin"`)에서는 관례대로 앱을 끝내지 않는다.
  - 앱이 다시 활성화되었는데(`activate`) 열린 창이 없으면 주 창을 다시 연다.
  - 주 창을 열지 못하면 오류를 표준 오류에 `주 창을 열지 못했다:`와 함께 출력하고 종료 코드 1로 앱을 끝낸다(`app.exit(1)`). 빈 앱이 창 없이 떠 있지 않게 하기 위해서다.
- [main.ts](../../../src/desktop/main/main.ts): 진입점이다. 자기 파일 위치에서 `../renderer/index.html`(빌드 결과의 `out/desktop/renderer/index.html`)의 경로를 만들어 `startApp`을 부른다.

## 5. 화면

- `src/desktop/renderer/index.html`: 화면의 HTML. `#app` 요소와 진입 스크립트 `main.ts`를 둔다.
- [renderer/main.ts](../../../src/desktop/renderer/main.ts): 화면 진입점이다. 최상위 컴포넌트 `App.vue`로 Vue 앱을 만들어 `#app`에 붙인다.
- [App.vue](../../../src/desktop/renderer/App.vue): 최상위 컴포넌트다. 제목 `RoboFramework`와 안내 문장 `엔진 연결은 아직 없다.`를 보여 준다.

## 6. 빌드와 실행

루트에서 npm 스크립트로 실행한다.

| 명령 | 하는 일 |
| --- | --- |
| `npm test` | Vitest로 `tests/unit/desktop/`의 단위 테스트를 한 번 돌린다 |
| `npm run typecheck` | `vue-tsc`로 `src/desktop/tsconfig.json`의 타입을 검사한다(출력 없음) |
| `npm run build` | 타입 검사, 화면 빌드([vite.config.ts](../../../src/desktop/vite.config.ts), `out/desktop/renderer/`), 주 프로세스 컴파일(`tsc`, `out/desktop/main/`)을 차례로 한다 |
| `npm start` | 빌드한 앱을 Electron으로 띄운다. 먼저 `npm run build`를 한다 |

- Node.js 22.12 이상이 필요하다(`package.json`의 `engines`). Electron과 Vite가 요구하는 최소 버전이다.
- 단위 테스트와 빌드에는 Electron 실행 파일이 필요 없다. `electron` 패키지(45 이상)는 설치 때 실행 파일을 내려받지 않고 `npm start`로 처음 띄울 때 내려받으므로, 일괄 검사와 CI의 설치는 실행 파일을 내려받지 않는다.
- 일괄 검사가 쓰는 한 줄 명령은 `npm install --no-audit --no-fund && npm test`다. 이미 설치되어 있으면 `npm install`은 바로 끝난다.

## 7. 테스트

- 위치: `tests/unit/desktop/` 아래에 `src/desktop/`의 구조를 따라 둔다. 파일 이름은 `<대상>.test.ts`다.
- 실행: 루트에서 `npm test`. 설정은 [vitest.config.ts](../../../src/desktop/vitest.config.ts)이고, 저장소 루트를 기준으로 `tests/unit/desktop/**/*.test.ts`를 찾는다. 테스트 환경은 `happy-dom`이며 `.vue` 파일은 Vite의 Vue 플러그인으로 읽는다.
- 주 프로세스 테스트는 `electron` 모듈을 가짜로 바꿔(`vi.mock`) Electron 없이 돈다. 테스트는 외부 API를 부르지 않는다.

| 테스트 | 확인하는 동작 |
| --- | --- |
| [main/app.test.ts](../../../tests/unit/desktop/main/app.test.ts) | [4절](#4-주-프로세스)의 `createMainWindow`(격리 설정과 파일 읽기, 읽기 실패 시 거부)와 `startApp`(준비되면 창 열기, 모든 창이 닫힐 때의 플랫폼별 동작, 활성화 시 창 다시 열기, 창을 열지 못하면 종료 코드 1) |
| [renderer/App.test.ts](../../../tests/unit/desktop/renderer/App.test.ts) | [5절](#5-화면)의 `App.vue`가 제목과 안내 문장을 보여 준다 |
