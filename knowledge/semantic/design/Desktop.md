# 데스크톱 앱 설계

이 문서는 데스크톱 앱(화면)의 폴더 구조, Electron 주 프로세스와 화면의 나눔, 구현할 심볼과 동작, 빌드와 테스트 방법을 정한다. 화면과 엔진을 나누는 전체 구조는 [시스템 구조](../Architecture.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 범위

- M1-T1이 뼈대를 만들었다. 창 하나에 Vue 화면을 보여 주고, 루트에서 빌드와 단위 테스트가 돈다.
- M4-T5(E1027)가 **계좌 화면**을 더한다. 계좌 상태와 투자 이력을 [엔진 API](EngineApi.md)에서 읽어 보여 주고 긴급 정지를 걸 수 있다. 엔진이 없어도 볼 수 있게 예시 자료로 켜는 방식이 있다([4.4](#44-예시-자료)).
- M4-T2가 **회원 계정 칸**을 더한다. 회원가입, 로그인, 로그아웃과 지금 로그인한 상태를 [엔진 API 2.8~2.12](EngineApi.md#28-get-v1authsession)로 다룬다([4.6](#46-회원-계정), [5.4](#54-회원-계정-화면)). 로그인은 투자 이력을 회원 계정에 올리는 데만 쓰고, 로그인하지 않아도 계좌 화면과 긴급 정지는 그대로 쓴다.
- M4-T3이 **키 관리 화면**과 **메뉴**를 더한다. 증권사, 데이터, LLM, 알림, 회원 계정의 키를 [엔진 API 2.13~2.16](EngineApi.md#213-get-v1keys)으로 넣고 바꾸고 지운다([4.7](#47-키-관리), [5.5](#55-키-관리-화면)). 화면이 길어져 계좌, 회원 계정, 키를 메뉴로 나눈다([5.6](#56-메뉴)).
- 화면은 보기, 긴급 정지, 회원 계정, 키 관리만 한다. 주문, 승인, 정지 해제는 하지 않는다(엔진 API에 그 길이 없다).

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
| 주 프로세스 | Node.js와 Electron API | 앱 수명(시작, 창이 모두 닫힘, 다시 활성화), 창 만들기, 화면 파일 읽어 들이기, **엔진 API 부르기와 토큰 읽기**, 예시 자료, 화면 그림 남기기 |
| preload | 화면이 뜨기 전에 도는 격리된 스크립트 | `contextBridge`로 계좌 화면의 함수 둘(`loadDashboard`, `stopTrading`)과 회원 계정의 함수 넷(`loadSession`, `signIn`, `signUp`, `signOut`), 키 관리의 함수 셋(`loadKeys`, `setKey`, `deleteKey`)만 화면에 내놓는다 |
| 화면(renderer) | 창 안의 웹 페이지. Node.js API를 쓰지 못한다 | Vue로 그리는 사용자 화면. 값의 셈과 글 만들기 |

- **토큰은 주 프로세스만 안다.** 주 프로세스가 엔진의 토큰 파일을 읽어 요청 헤더에 넣고, 화면에는 응답의 자료만 넘긴다. 화면이 받는 값(4.2의 `DashboardResult`, `StopResult`)에는 토큰도 토큰 파일 경로도 없다. 화면은 엔진 주소를 모르고 HTTP를 직접 부르지 않는다(콘텐츠 보안 정책도 막는다).
- 화면과 주 프로세스는 IPC 채널로만 말한다: `dashboard:load`(인자 없음)와 `safety:stop`(정지 까닭 글 하나), 회원 계정의 `auth:session`, `auth:sign-in`·`auth:sign-up`(이메일과 비밀번호), `auth:sign-out`, 키 관리의 `keys:list`, `keys:set`(이름과 값), `keys:delete`(이름). 채널 이름은 [contract.ts](../../../src/desktop/main/contract.ts)의 `CHANNELS`, `AUTH_CHANNELS`, `KEY_CHANNELS`에 있다.
- **비밀번호는 입력 칸과 그 요청에만 있다.** 화면은 보내기 전에 입력 칸을 비우고, 주 프로세스는 받은 비밀번호를 엔진 요청의 본문에 넣기만 한다. 로그, 오류 글, 결과, 화면 상태, 브라우저 저장소(`localStorage` 등)에 넣지 않는다(S43). 엔진이 돌려주는 이메일은 가린 것(`a***@example.com`)이다. **키 값도 같은 규칙이다.** 넣기·바꾸기의 입력 칸과 그 요청에만 있고, 엔진의 어떤 응답에도 값이 없다(일부, 가린 모양, 길이도 없다).

- 화면은 격리한다. 창의 `webPreferences`는 `contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`다. 화면 코드가 Node.js와 파일 시스템에 직접 닿지 못하게 하기 위해서다.
- 화면은 빌드 결과 파일(`out/desktop/renderer/index.html`)을 `file://`로 읽는다. 그래서 화면 빌드의 `base`는 상대 경로 `./`다.
- 화면의 `index.html`은 콘텐츠 보안 정책 `default-src 'self'`를 둔다. 앱 자신의 파일만 읽는다.

## 4. 주 프로세스

주 프로세스 코드는 [app.ts](../../../src/desktop/main/app.ts)와 진입점 [main.ts](../../../src/desktop/main/main.ts)다. 동작은 `app.ts`, [engine.ts](../../../src/desktop/main/engine.ts), [sample.ts](../../../src/desktop/main/sample.ts), [ipc.ts](../../../src/desktop/main/ipc.ts)에 두고 `main.ts`는 부르기만 해서, 동작을 Electron 없이 단위 테스트한다.

### 4.1 창과 앱 수명

- [createMainWindow](../../../src/desktop/main/app.ts#createMainWindow)`(indexHtmlPath: string, preloadPath?: string): Promise<BrowserWindow>`: 주 창을 만들고 화면 파일을 읽어 들인다.
  - 창은 너비 1200, 높이 800, 제목 `RoboFramework`이고, `webPreferences`는 [3절](#3-주-프로세스와-화면의-나눔)의 격리 설정이다. `preloadPath`를 주면 `webPreferences.preload`로 둔다.
  - 읽기 전에 [guardNavigation](../../../src/desktop/main/app.ts#guardNavigation)`(window, appUrl)`으로 창을 앱의 화면에 묶는다: 새 창 열기는 늘 거절하고(`setWindowOpenHandler` → `deny`), 앱의 `index.html` 주소([isAppPage](../../../src/desktop/main/ipc.ts#isAppPage))가 아닌 곳으로 옮기기(`will-navigate`)와 돌려보내기(`will-redirect`)는 막는다. 다른 쪽이 앱 창 안에서 IPC를 부르지 못하게 하기 위해서다.
  - `indexHtmlPath`를 `loadFile`로 읽고, 다 읽으면 그 창으로 이행한다.
  - 읽기가 실패하면 그 오류로 거부한다.
- [startApp](../../../src/desktop/main/app.ts#startApp)`(indexHtmlPath: string, options?: StartOptions): void`: 앱 수명 이벤트를 등록한다. [StartOptions](../../../src/desktop/main/app.ts#StartOptions)는 `preloadPath`, `source`(자료를 주는 쪽, 4.2), `screenshotPath`(4.5)다.
  - 앱이 준비되면 `source`가 있으면 [registerDashboardHandlers](../../../src/desktop/main/ipc.ts#registerDashboardHandlers)로 IPC를 등록하고(앱 주소는 `indexHtmlPath`의 `file:` URL), `createMainWindow(indexHtmlPath, preloadPath)`로 주 창을 연다.
  - 창이 모두 닫히면 앱을 끝낸다(`app.quit()`). macOS(`process.platform === "darwin"`)에서는 관례대로 앱을 끝내지 않는다.
  - 앱이 다시 활성화되었는데(`activate`) 열린 창이 없으면 주 창을 다시 연다.
  - 주 창을 열지 못하면 오류를 표준 오류에 `주 창을 열지 못했다:`와 함께 출력하고 종료 코드 1로 앱을 끝낸다(`app.exit(1)`). 빈 앱이 창 없이 떠 있지 않게 하기 위해서다.
  - `screenshotPath`가 있으면 창을 연 뒤 [captureWindow](../../../src/desktop/main/app.ts#captureWindow)로 그림을 남기고 앱을 끝낸다(4.5).
- [main.ts](../../../src/desktop/main/main.ts): 진입점이다. 자기 파일 위치에서 `../renderer/index.html`(빌드 결과의 `out/desktop/renderer/index.html`)과 `preload.cjs`의 경로를 만들고, 명령 인자를 [parseLaunchOptions](../../../src/desktop/main/app.ts#parseLaunchOptions)로 읽어 자료를 주는 쪽(예시 자료나 엔진)을 고른 뒤 `startApp`을 부른다.
  - [parseLaunchOptions](../../../src/desktop/main/app.ts#parseLaunchOptions)`(argv, env)`: `--sample`이나 환경 변수 `ROBOFRAMEWORK_DESKTOP_SAMPLE=1`이면 예시 자료, `--screenshot=<경로>`면 그림을 남길 경로를 돌려준다.

### 4.2 자료의 모양

[contract.ts](../../../src/desktop/main/contract.ts)는 주 프로세스와 화면이 함께 쓰는 타입이다(Electron을 가져오지 않는다). 엔진 응답의 타입은 [엔진 API 2절](EngineApi.md#2-응답-예시)의 모양 그대로다: `AccountResponse`(2.2), `TargetsResponse`(2.3), `OrdersResponse`(2.4), `HistoryResponse`(2.5), `SafetyResponse`(2.6), `StopResponse`(2.7). 금액·비중은 글이다. 보유 종목, 목표 종목, 주문의 줄에는 종목 이름 `name`이 있을 수 있다(engine이 더하는 중. 없거나 `null`이면 화면은 코드만 보인다).

- [DashboardSource](../../../src/desktop/main/contract.ts#DashboardSource): `loadDashboard(): Promise<DashboardResult>`, `stopTrading(reason: string): Promise<StopResult>`. 엔진(4.3)과 예시 자료(4.4)가 이것을 채우고, preload가 화면에 내놓는 함수도 같은 모양이다.
- [DashboardResult](../../../src/desktop/main/contract.ts#DashboardResult): `source`(`"engine"`이나 `"sample"`), `fetchedAt`(주 프로세스가 읽은 UTC 시각), `data`(다섯 응답을 묶은 `DashboardData`, 읽지 못하면 `null`), `failure`(`null`이나 `{kind, message}`).
  - `kind`는 [LoadFailureKind](../../../src/desktop/main/contract.ts#LoadFailureKind)다: `not_configured`(토큰 파일 설정이 없음, 엔진 주소가 이 컴퓨터가 아님), `unreachable`(엔진에 닿지 못함, 토큰 파일이 없음), `timeout`(5초 안에 답이 없음), `unauthorized`(HTTP 401, 엔진이 다시 켜져 토큰이 바뀐 때 등), `bad_response`(JSON이 아니거나 `status`가 없음, 그 밖의 HTTP 오류).
  - `message`는 사람이 읽을 한국어 한 줄이다. 토큰, 토큰 파일의 내용, 응답 본문을 넣지 않는다.
- [StopResult](../../../src/desktop/main/contract.ts#StopResult): `outcome`, `stopped`(엔진이 정지를 켰다고 답했는지), `alreadyHalted`, `haltedAt`, `message`(실패나 안내 글, 없으면 `null`).
  - `outcome`은 셋이다. `stopped`: 엔진이 정지를 켰다고 답함. `not_stopped`: 정지가 걸리지 않은 것이 확실함. `maybe`: 요청이 닿았는지, 엔진이 무엇을 했는지 모름. 실패를 "거절됐다"나 "주문이 막혀 있다"로 뭉뚱그리지 않는다. 엔진이 정지를 걸지 못했으면 주문이 계속 나갈 수 있기 때문이다.

### 4.3 엔진 API 부르기

[createEngineSource](../../../src/desktop/main/engine.ts#createEngineSource)`(env, deps?) -> DashboardSource`가 [엔진 API](EngineApi.md)를 부른다.

- 설정: `ROBOFRAMEWORK_ENGINE_URL`(기본 `http://127.0.0.1:8731`), `ROBOFRAMEWORK_ENGINE_TOKEN_FILE`(엔진의 토큰 파일, [엔진 API 3.1](EngineApi.md#31-인증)의 기본은 `<계좌 폴더>/api/token`). 토큰 파일 설정이 없거나 주소가 `127.0.0.1`, `::1`, `localhost`가 아니면 부르지 않고 `not_configured`로 답한다(엔진 API가 밖에 열리지 않는 것과 같은 까닭).
- `loadDashboard`: 부를 때마다 토큰 파일을 새로 읽는다(엔진을 다시 켜면 토큰이 바뀐다). `GET /v1/account`, `/v1/targets/latest`, `/v1/orders`, `/v1/history`, `/v1/safety`를 함께 부르고, 다섯이 모두 오면 `data`로 묶는다. 하나라도 실패하면 `data`는 `null`이고 첫 실패의 `kind`를 준다. 반쪽 자료를 섞어 보이지 않기 위해서다.
- 제한 시간: 각 요청은 5초 제한이고, 응답 머리가 온 뒤 본문(`response.json()`)을 다 읽을 때까지 같은 제한 안에 든다. 본문이 멈추면 `timeout`이다.
- 응답의 `status`가 `empty`나 `broken`인 것은 실패가 아니다. 그대로 넘기고 화면이 그 자리에 "자료 없음"이나 "자료를 읽을 수 없음"과 `problem`을 보인다.
- `stopTrading(reason)`: `POST /v1/safety/stop`에 `{"reason": reason}`을 보낸다(앞뒤 공백을 떼고, 비면 본문 없이). 실패해도 다시 보내지 않는다(사람이 다시 누른다. 정지는 두 번 눌러도 된다). 결과는 [엔진 API 2.7](EngineApi.md#27-post-v1safetystop)의 `code`대로 나눈다.
  - HTTP 200이고 `stopped`가 참: `outcome: "stopped"`.
  - `not_stopped`(글은 늘 "정지되지 않았다. 주문이 계속 나갈 수 있다."로 시작한다):
    - `stop_failed_settings_broken`: 덧붙여 "지금은 위험 관리 설정이 망가져 엔진이 주문을 거부하고 있지만 정지는 걸리지 않았다. 설정을 고치는 순간 주문이 다시 나갈 수 있다." 주문이 거부되고 있다는 말은 엔진이 이 코드로 답한 때만 쓴다.
    - `stop_not_applied`: 덧붙여 매매 서비스 쪽에서 `python -m roboframework.risk halt`나 `touch <정지 파일>`, 또는 증권사 앱으로 멈추라는 안내.
    - `bad_request`, `bad_host`, `not_found`, `method_not_allowed`, HTTP 401: 엔진이 요청을 받지 않았다.
    - 보내기 전의 실패(설정 없음, 토큰 파일 없음)와 연결이 맺어지지 않은 실패. 연결이 맺어지지 않았다는 것은 [connectionNotMade](../../../src/desktop/main/engine.ts#connectionNotMade)가 fetch 오류와 그 `cause`(여러 겹, `AggregateError`의 `errors` 포함)에서 `ECONNREFUSED`, `ENOTFOUND`, `EAI_AGAIN`, `EHOSTUNREACH`, `ENETUNREACH`, `EADDRNOTAVAIL`, `UND_ERR_CONNECT_TIMEOUT` 코드를 찾은 때뿐이다.
  - `maybe`(글은 "정지되지 않았을 수 있다."로 시작하고 증권사 앱과 엔진 상태를 보라고 한다): 위에 없는 `code`(예전 `stop_failed`, `internal` 포함), 200인데 `stopped`가 참이 아님, JSON이 아닌 답, 보낸 뒤의 시간 초과, 보낸 뒤 끊긴 연결(`ECONNRESET`, `UND_ERR_SOCKET`, `EPIPE` 등)과 코드가 없는 연결 실패. 엔진이 요청을 받아 정지를 켠 뒤 끊겼을 수 있기 때문이다. 이때 글은 "엔진과의 연결이 답을 받기 전에 끊겼다"다. 읽기(`loadDashboard`)에서는 둘 다 `unreachable`이다. 이때만 엔진의 글을 HTTP 상태, `code`와 함께 덧붙인다.
- `deps`는 `fetch`, `readFile`, `now`, `timeoutMs`를 바꿔 넣는 자리다(테스트용).

### 4.4 예시 자료

[createSampleSource](../../../src/desktop/main/sample.ts#createSampleSource)`(now?) -> DashboardSource`는 엔진 없이 화면을 보이는 자료다. [엔진 API 2절](EngineApi.md#2-응답-예시)의 예시를 바탕으로 모의 계좌, 보유 종목 다섯(넷은 이름이 있고 하나는 이름 없이 코드만, `name`을 주기 전의 엔진 모양), 30거래일의 평가액(주말과 12월 25일 휴장을 뺀 거래일, 가격 날짜는 마지막 거래일 12월 24일), 오늘 주문 넷(체결, 일부 체결, 위험 관리가 막음, 결과 모름)을 준다. 정지는 꺼져 있고, `stopTrading`을 부르면 그 실행 동안 정지가 켜진 것으로 바뀐다. 파일을 쓰지 않는다.

- `source`는 `"sample"`이고 화면은 맨 위에 "예시 자료"를 크게 보인다. 실제 계좌로 오해하지 않게 하기 위해서다.
- 예시 회원 계정: 로그아웃 상태로 시작하고 메모리에만 둔다. 아무 이메일로나 로그인·가입되고, 비밀번호는 견주기만 하고 남기지 않는다. 실패를 보려고 비밀번호 `wrong-password`는 `invalid_credentials`, 가입의 `taken@example.com`은 `user_exists`, `offline@example.com`은 `supabase_unreachable`, `@`가 없는 이메일이나 빈 비밀번호는 `bad_request`, 로그인한 동안 다른 이메일은 `other_user`로 답한다. 이메일은 [maskEmail](../../../src/desktop/main/sample.ts#maskEmail)로 가린다.
- 예시 키 관리: 엔진 API 2.13의 열 개 키를 주고, 처음에는 실전 앱 키·시크릿, 모의 앱 키·시크릿, 모의 계좌번호(바꾼 날 모름), 공공데이터포털 키, 텔레그램 봇 토큰(바꾼 날 모름), Supabase 공개 키가 들어 있다. 들어 있는지와 바꾼 날만 메모리에 두고 값은 견주기만 하고 버린다. `reaches`는 2.13의 표에서 서비스마다 만든다. 계좌를 받아들인 계좌 폴더로 쳐서 들어 있는 모의 계좌번호를 바꾸거나 지우는 것과 모의 앱 키·시크릿을 지우는 것은 `account_in_use`, 앞뒤 빈칸·줄바꿈이 있거나 모양이 틀린 계좌번호는 `bad_value`, 표에 없는 이름은 `unknown_key`로 답한다. `trading_running`은 흉내 내지 않는다.
- 화면을 브라우저에서 바로 열었을 때(preload가 없음) 주소에 `?sample=1`이 있으면 화면이 같은 예시 자료를 쓴다(그림 남기기와 화면 손보기용). 없으면 "주 프로세스와 연결되지 않았다"고 보인다.

### 4.5 IPC와 그림 남기기

- [registerDashboardHandlers](../../../src/desktop/main/ipc.ts#registerDashboardHandlers)`(ipcMain, source, appUrl, now?)`: `dashboard:load`와 `safety:stop`을 `ipcMain.handle`로 등록한다. 보낸 쪽 프레임의 주소가 앱의 화면 주소 `appUrl`이 아니면 거절한다.
  - [isAppPage](../../../src/desktop/main/ipc.ts#isAppPage)`(url, appUrl)`: 둘 다 `file:`이고, 쿼리와 `#` 뒤를 뗀 두 주소를 `fileURLToPath`로 파일 경로로 바꾸어 같을 때만 참이다. 주소 글 그대로 견주지 않는다. 설치 경로에 `~`, `[`, `]`, `^`, `|`, 빈칸, 한글이 있으면 `pathToFileURL`과 Chromium이 글자를 다르게 이스케이프해서, 글로 견주면 앱이 자기 화면의 IPC를 모두 거절하기 때문이다. `file:`로 시작한다고 받지 않는다. 같은 컴퓨터의 다른 HTML 파일이 정지를 부를 수 있기 때문이다. 프레임이 없으면 거절한다.
  - 정지 까닭은 글이 아니거나 200자를 넘으면 엔진을 부르지 않고 `not_stopped`로 답한다.
  - `source`가 예외를 내면 잡는다. 읽기는 `bad_response` 실패로, 정지는 `maybe`("정지되지 않았을 수 있다")로 바꾼다(화면에 예외 글이 그대로 가지 않게).
- [preload.cts](../../../src/desktop/main/preload.cts): `contextBridge.exposeInMainWorld("roboframework", {loadDashboard, stopTrading, loadSession, signIn, signUp, signOut, loadKeys, setKey, deleteKey})`. 함수들은 `ipcRenderer.invoke`로 위 채널, 회원 계정의 채널(4.6), 키 관리의 채널(4.7)만 부른다. 샌드박스 preload는 CommonJS여야 하므로 `.cts`로 써서 `out/desktop/main/preload.cjs`로 컴파일한다. 다른 파일을 가져올 수 없으므로 채널 이름을 글로 적고, 테스트가 `CHANNELS`와 같은지 본다.
- [captureWindow](../../../src/desktop/main/app.ts#captureWindow)`(window, path, delayMs=1500)`: 화면이 자료를 그릴 때까지 기다린 뒤 `webContents.capturePage()`로 PNG를 `path`에 쓴다. 쓰지 못하면 표준 오류에 까닭을 쓰고 종료 코드 1로 끝낸다.

### 4.6 회원 계정

[contract.ts](../../../src/desktop/main/contract.ts)의 타입과 [엔진 API 2.8~2.12](EngineApi.md#28-get-v1authsession)를 잇는 쪽이다. 계좌 화면(4.2~4.5)과 따로 두어 그 동작을 바꾸지 않는다.

- [AuthSource](../../../src/desktop/main/contract.ts#AuthSource): `loadSession(): Promise<AuthSessionResult>`, `signIn(email, password)`, `signUp(email, password)`, `signOut()`(셋 다 `Promise<AuthResult>`). 엔진(4.3의 `createEngineSource`)과 예시 자료(4.4의 `createSampleSource`)가 `DashboardSource`와 함께 이것도 채운다.
- [AuthSessionResponse](../../../src/desktop/main/contract.ts#AuthSessionResponse)는 엔진 API 2.8의 모양 그대로다(`status`: `signed_in`, `signed_out`, `not_configured`, `broken`, [AuthStatus](../../../src/desktop/main/contract.ts#AuthStatus)). [AuthSessionResult](../../../src/desktop/main/contract.ts#AuthSessionResult)는 `{session, failure}`이고 읽지 못하면 `session`이 `null`, `failure`는 4.2의 `LoadFailure`다.
- [AuthResult](../../../src/desktop/main/contract.ts#AuthResult): `ok`, `code`(실패의 까닭, 성공이면 `null`), `signedIn`, `needsConfirmation`, `email`(가린 이메일).
  - `code`는 엔진 API 2.12의 `code`이거나, 엔진에 닿지 못한 실패면 `LoadFailureKind`(`not_configured`, `unreachable`, `timeout`, `unauthorized`, `bad_response`)다. 3.2 모양이 아닌 HTTP 오류는 `http_<상태>`, JSON이 아닌 답은 `bad_response`다. 글은 화면이 정한다(5.4). 엔진의 글은 쓰지 않는다.
  - 로그인 성공(2.9)은 `signedIn: true`. 회원가입(2.10)과 로그아웃(2.11)은 응답의 `signed_in`과 `needs_confirmation`을 그대로 옮긴다.
- 엔진 쪽([createEngineSource](../../../src/desktop/main/engine.ts#createEngineSource)): `GET /v1/auth/session`, `POST /v1/auth/sign-in`·`/sign-up`(본문 `{"email", "password"}`), `POST /v1/auth/sign-out`(본문 없음)을 토큰과 함께 부른다. 엔진이 Supabase를 거치므로 로그인·가입·로그아웃의 제한 시간은 40초(`deps.authTimeoutMs`, 엔진이 로그인 때 Supabase를 최대 30초 기다리므로 그보다 길게 해 엔진의 답을 받는다)이고, 상태 읽기는 읽기와 같은 5초다. 실패해도 다시 보내지 않는다.
- IPC([registerAuthHandlers](../../../src/desktop/main/ipc.ts#registerAuthHandlers)`(ipcMain, source, appUrl)`): 네 채널을 등록한다. 4.5처럼 앱의 화면 주소에서 온 요청만 받는다. 이메일과 비밀번호가 빈 글이 아닌 1,000자 이하의 글이 아니면 엔진을 부르지 않고 `bad_request`로 답한다. `source`가 예외를 내면 잡아서 상태 읽기는 `bad_response` 실패로, 나머지는 `code: "bad_response"`로 바꾼다. 예외의 글은 넘기지 않는다(비밀번호가 섞일 수 있다).
- [startApp](../../../src/desktop/main/app.ts#startApp)은 [StartOptions](../../../src/desktop/main/app.ts#StartOptions)의 `auth`가 있으면 네 채널도 등록한다. `main.ts`는 계좌 화면과 같은 쪽(엔진이나 예시 자료)을 `auth`로 준다.

### 4.7 키 관리

[엔진 API 2.13~2.16](EngineApi.md#213-get-v1keys)을 잇는 쪽이다. 계좌 화면과 회원 계정(4.2~4.6)과 따로 두어 그 동작을 바꾸지 않는다.

- [KeySource](../../../src/desktop/main/contract.ts#KeySource): `loadKeys(): Promise<KeysResult>`, `setKey(name, value)`, `deleteKey(name)`(둘 다 `Promise<KeyChangeResult>`). 엔진과 예시 자료가 채운다.
- [KeysResponse](../../../src/desktop/main/contract.ts#KeysResponse)와 [KeyRow](../../../src/desktop/main/contract.ts#KeyRow)(`group`은 [KeyGroup](../../../src/desktop/main/contract.ts#KeyGroup))는 엔진 API 2.13의 모양 그대로다. [KeysResult](../../../src/desktop/main/contract.ts#KeysResult)는 `{keys, failure}`다. 정한 이름과 차례는 `KEY_NAMES`(2.13의 표)다.
- [KeyChangeResult](../../../src/desktop/main/contract.ts#KeyChangeResult): `ok`, `code`(엔진 API 2.16의 `code`나 `LoadFailureKind`, 3.2 모양이 아닌 HTTP 오류는 `http_<상태>`), `name`, `created`(넣기), `existed`(지우기), `updatedAt`, `reaches`([KeyReach](../../../src/desktop/main/contract.ts#KeyReach)의 목록, 2.14). 값은 없다.
- 엔진 쪽([createEngineSource](../../../src/desktop/main/engine.ts#createEngineSource)): `GET /v1/keys`, `PUT /v1/keys/{name}`(본문 `{"value"}`), `DELETE /v1/keys/{name}`(본문 없음)을 토큰과 함께 부른다. 이름은 URL 인코딩한다. 제한 시간은 읽기와 같은 5초이고 다시 보내지 않는다. `reaches`의 줄 가운데 모양이 틀린 것은 버린다.
- IPC([registerKeyHandlers](../../../src/desktop/main/ipc.ts#registerKeyHandlers)`(ipcMain, source, appUrl)`): 세 채널을 등록한다. 앱의 화면 주소에서 온 요청만 받는다. 이름이 `KEY_NAMES`에 없으면 엔진을 부르지 않고 `unknown_key`, 값이 빈 글이 아닌 4,096자 이하의 글이 아니면 `bad_value`로 답한다(모양의 나머지 검사는 엔진이 한다). 예외는 잡아서 목록은 `bad_response` 실패로, 나머지는 `code: "bad_response"`로 바꾼다. 예외의 글은 넘기지 않는다(값이 섞일 수 있다).
- [startApp](../../../src/desktop/main/app.ts#startApp)은 `StartOptions.keys`가 있으면 세 채널도 등록한다. `main.ts`는 계좌 화면과 같은 쪽을 준다.
- 실전 주문을 켜는 함수, 채널, 단추는 없다(엔진 API에도 없다, S43).

## 5. 화면

- `src/desktop/renderer/index.html`: 화면의 HTML. `#app` 요소와 진입 스크립트 `main.ts`를 둔다.
- [renderer/main.ts](../../../src/desktop/renderer/main.ts): 화면 진입점이다. 최상위 컴포넌트 `App.vue`로 Vue 앱을 만들어 `#app`에 붙인다.
- [KeysPanel.vue](../../../src/desktop/renderer/KeysPanel.vue): 키 관리 화면([5.5](#55-키-관리-화면)). 묶음과 글은 [keys.ts](../../../src/desktop/renderer/keys.ts)가 정한다.
- [AuthPanel.vue](../../../src/desktop/renderer/AuthPanel.vue): 회원 계정 칸([5.4](#54-회원-계정-화면)). 글은 [auth.ts](../../../src/desktop/renderer/auth.ts)가 정한다.
- [App.vue](../../../src/desktop/renderer/App.vue): 최상위 컴포넌트다. [bridge.ts](../../../src/desktop/renderer/bridge.ts)의 [pickBridge](../../../src/desktop/renderer/bridge.ts#pickBridge)로 자료를 주는 쪽(preload의 `window.roboframework`, 브라우저의 `?sample=1`이면 예시 자료, 둘 다 없으면 `null`)을 고르고 계좌 화면을 그린다. 판단과 셈은 [dashboard.ts](../../../src/desktop/renderer/dashboard.ts)에 있다.

### 5.1 화면 구성

메뉴의 `계좌` 화면이다. 1의 계좌 띠와 8의 긴급 정지 확인 칸은 메뉴([5.6](#56-메뉴)) 위의 붙은 칸에 있어 회원 계정과 키 화면에서도 보인다. 위에서 아래로:

1. **계좌 띠**(맨 위, 화면 너비 전체, 내려도 위에 붙어 늘 보인다): 계좌 종류를 크게 보인다. 모의 계좌는 파란 띠에 `모의매매`, 실계좌는 붉은 띠에 `실제 매매 · 실제 돈`, 모르면 회색 띠에 `계좌 종류 모름`. 예시 자료면 띠 옆에 `예시 자료`를 붙인다. 띠에는 마지막으로 읽은 시각(`fetchedAt`), 새로 고침 단추, **긴급 정지 단추**(8)가 있다.
2. **연결 알림**(실패했을 때만): 노란 줄에 실패 글과 "마지막 자료: <시각>"을 보인다. 마지막 자료가 있으면 아래는 그 자료를 그대로 보이고, 없으면 "아직 받은 자료가 없다"만 보인다.
3. **요약 칸 넷**: 총액(`equity`), 오늘 바뀐 금액과 비율(계좌 조회가 오늘의 것이 아니면 제목을 "12월 24일 계좌 조회의 바뀐 금액"처럼 그 날로 쓴다), 현금 비중(`cash ÷ equity`), 안전 상태(정상, 긴급 정지 켜짐, 위험 관리 설정 오류, 정지 여부 모름 중 하나와 오늘 주문 수, "오늘 주문 2,181,000원 / 하루 한도 100,000,000원 (2.2%)"처럼 사용액과 한도와 비율을 함께).
4. **총액 그래프**: 날마다의 평가액(`/v1/history`의 `days`) 꺾은선. 왼쪽에 금액 눈금(`990만원`처럼 짧게)과 가로 격자, 아래에 날짜 넷(처음, 1/3, 2/3, 끝)을 둔다. 세로축은 값의 범위에 맞춰 0에서 시작하지 않으므로 그래프 아래에 "세로축은 0이 아니라 <첫 눈금>에서 시작한다"를 적는다. 점을 가리키면 그날 날짜와 금액을 그래프 아래와 풍선 도움말로 보인다. 기준 평가액을 점선으로 긋고, 입출금이 있던 날을 표시한다. 이틀이 안 되면 그래프 대신 "그래프를 그릴 날이 부족하다".
5. **보유 종목 표**: 종목(`삼성전자 005930`처럼 이름과 코드. 응답에 `name`이 없으면 코드만), 수량, 평균가, 현재가, 평가 금액, 손익(원과 %), 비중. 평가 금액 큰 순. 숫자 칸은 제목과 값 모두 오른쪽에 맞춘다(아래 표들도 같다).
6. **목표와 실제 비중**: 최근 목표 파일의 종목·현금 비중과 지금 비중, 차이(실제 − 목표, %p). 차이가 큰 순. 제목 옆에 "2026-12-28 목표 · 예측 모델 33번 · 강화학습 운용 3번"처럼 목표의 날짜와 출처를 보인다(운용 번호는 있을 때만).
7. **주문과 체결**: 최근 주문(날짜, 종목 이름과 코드, 매수·매도, 수량, 결과, 체결 수량·평균가, 막힌 까닭을 쉬운 글로).
8. **긴급 정지**: 계좌 띠의 붉은 단추 `긴급 정지`. 누르면 바로 정지하지 않고 띠 바로 아래에 확인 칸("정말 정지할까요?", 까닭 입력, `정말 정지한다`, `취소`)이 열린다. 확인을 눌러야 `stopTrading`을 부른다. 결과를 그 칸에 [stopOutcomeLine](../../../src/desktop/renderer/dashboard.ts#stopOutcomeLine)의 글로 보인다: "정지했다.", "이미 정지돼 있다.", 실패면 `not_stopped`의 "정지되지 않았다. 주문이 계속 나갈 수 있다. …"나 `maybe`의 "정지되지 않았을 수 있다. …"를 붉고 굵게. `stopTrading`이 예외를 내도(IPC 끊김 등) `maybe`로 보인다. 정지 뒤 다시 읽은 새 자료에서 정지가 켜져 있지 않으면(`halted`가 참이 아님) "정지했다."를 지운다. 정지되지 않았는데 멈춘 것처럼 보이지 않게 하기 위해서다. 거꾸로 실패 글을 보인 뒤 새 자료에서 긴급 정지가 켜졌으면(정지 파일, 다른 창 등 다른 길) 실패 글을 지운다. 긴급 정지가 켜져 있다고 확인됐을 때(`halted`가 참이고 설정은 읽힘)만 단추 대신 "긴급 정지 중 — 해제는 `python -m roboframework.risk resume`"을 보인다. 위험 관리 설정 오류는 긴급 정지가 아니므로 단추를 남기고 해제 명령을 붙이지 않는다.

각 칸에는 그 자료의 시각(`as_of`, 한국 시각 `12월 28일 09:05`)을 작게 붙인다. 칸의 응답이 `empty`면 "자료 없음", `broken`이면 "자료를 읽을 수 없음: <problem>"을 그 칸에 보인다.

### 5.2 표시 규칙

[dashboard.ts](../../../src/desktop/renderer/dashboard.ts)의 함수들이다. 값을 모르면(빈 글, `null`, 숫자가 아님) 모두 `—`를 돌려준다. 금액은 글을 그대로 끊어 쓰고 부동소수로 바꾸지 않는다. 비율 셈에만 `Number`를 쓴다.

| 함수 | 하는 일 |
| --- | --- |
| [formatWon](../../../src/desktop/renderer/dashboard.ts#formatWon) | `"10012000"` → `10,012,000원`, 소수는 둘째 자리까지 `70,950.5원`. `signed`면 `+`·`−`를 붙인다 |
| [formatPercent](../../../src/desktop/renderer/dashboard.ts#formatPercent) | 비율 `0.0142857` → `1.43%`(자리 수를 받음), `signed`면 `+1.43%` |
| [formatKst](../../../src/desktop/renderer/dashboard.ts#formatKst) | UTC ISO 시각 → 한국 시각 `12월 28일 09:05` |
| [formatCompactWon](../../../src/desktop/renderer/dashboard.ts#formatCompactWon) | 그래프 눈금의 짧은 금액: `9900000` → `990만원`, `9925000` → `992.5만원`, `120000000` → `1억 2,000만원` |
| [stockLabel](../../../src/desktop/renderer/dashboard.ts#stockLabel) | 종목 코드와 이름 → `삼성전자 005930`. 이름이 없거나 비면 코드만 |
| [reasonLabel](../../../src/desktop/renderer/dashboard.ts#reasonLabel) | 위험 관리의 거부 까닭 → 쉬운 글: `order_value` 주문 한 번의 한도를 넘음, `daily_order_value` 하루 주문 금액 한도를 넘음, `daily_order_count` 하루 주문 수 한도를 넘음, `position_weight` 한 종목 비중 한도를 넘음, `price_deviation` 기준가와 너무 다른 가격, `daily_loss` 하루 손실 한도에 닿음, `total_loss` 누적 손실 한도에 닿음, `halted` 긴급 정지 중, `bad_settings` 위험 관리 설정을 읽지 못함, `currency` 계좌와 다른 통화, `no_price` 기준 가격이 없음, `insufficient_cash` 주문할 현금이 모자람, `oversell` 가진 것보다 많이 팔려 함(위험 관리의 `RejectReason` 13개 전부. 아는 이름의 목록은 `KNOWN_REASONS`). 모르는 이름은 그대로 |
| [targetsLabel](../../../src/desktop/renderer/dashboard.ts#targetsLabel) | 목표의 날짜, 예측 모델 번호(`attempt`), 강화학습 운용 번호(`allocation_trial`, 있을 때만) |
| [modeBanner](../../../src/desktop/renderer/dashboard.ts#modeBanner) | `mode` → 띠의 글과 색(`paper` 파랑 `모의매매`, `live` 빨강 `실제 매매 · 실제 돈`, 그 밖 회색 `계좌 종류 모름`) |
| [cashWeight](../../../src/desktop/renderer/dashboard.ts#cashWeight) | `cash ÷ equity`. 총액이 0 이하거나 모르면 `null` |
| [todayChange](../../../src/desktop/renderer/dashboard.ts#todayChange) | `(account, history, now)`: 지금 총액과, 계좌 조회 날(한국 날짜)보다 앞선 마지막 날의 평가액의 차이. 그 사이의 입출금은 뺀다. 계좌 조회 날 `day`와 그 날이 `now`의 한국 날짜와 같은지 `isToday`를 함께 준다. 견줄 날이 없으면 `null` |
| [changeTitle](../../../src/desktop/renderer/dashboard.ts#changeTitle) | 바뀐 금액 칸의 제목. `isToday`면 `오늘 바뀐 금액`, 아니면 `12월 24일 계좌 조회의 바뀐 금액` |
| [weightGaps](../../../src/desktop/renderer/dashboard.ts#weightGaps) | 목표와 보유의 종목을 합쳐 목표 비중, 지금 비중(`value ÷ equity`), 차이를 만든다. 현금 줄을 끝에 더한다. 차이의 크기 순 |
| [equityChart](../../../src/desktop/renderer/dashboard.ts#equityChart) | `days`를 너비·높이 안의 SVG 꺾은선 경로, 기준선 높이, 금액 눈금(1·2·2.5·5·10 × 10ⁿ 간격 넷쯤, 범위를 눈금에 맞춰 넓힘), 날짜 이름표, 점마다의 금액, 0에서 시작하는지로 바꾼다. 이틀이 안 되면 `null` |
| [orderRows](../../../src/desktop/renderer/dashboard.ts#orderRows) | 주문을 표의 줄로: 종목 이름과 코드, `buy` 매수·`sell` 매도, 결과(`placed` 접수, `place_failed` 실패, `unknown` 결과 모름, `rejected` 위험 관리가 막음), 체결 `10/10`, 막힌 까닭(`reasonLabel`). `placed`라도 `broker_status`가 `rejected`면 `증권사가 거부`, `cancelled`면 `취소됨`으로 보이고 경고색을 칠한다("접수"로 보이지 않는다) |
| [safetySummary](../../../src/desktop/renderer/dashboard.ts#safetySummary) | 안전 칸의 상태 `state`, 제목, 설명, 오늘 주문 금액과 하루 주문 금액 한도(`max_daily_order_value`)와 그 비율, 긴급 정지가 켜졌다고 확인됐는지 `emergencyHalted`. 아래 차례로 고른다 |
| [stopOutcomeLine](../../../src/desktop/renderer/dashboard.ts#stopOutcomeLine) | `StopResult`를 확인 칸의 한 줄로(5.1의 8) |

[safetySummary](../../../src/desktop/renderer/dashboard.ts#safetySummary)의 상태:

1. `settings_ok`가 거짓이고 `halted`가 `null`(API에 `ROBOFRAMEWORK_RISK_SETTINGS`가 없어 매매 쪽 설정을 모름, [엔진 API 2.6](EngineApi.md#26-get-v1safety)): `unknown`, `정지 여부 모름`과 `problem`. 주문이 막혀 있다고 하지 않고 정지 단추를 남긴다.
2. `settings_ok`가 거짓(그 밖): `settings_broken`, 제목 `위험 관리 설정 오류`, "위험 관리 설정을 읽지 못했다. 엔진은 이때 모든 주문을 거부한다고 답했다"와 `problem`([엔진 API 2.6](EngineApi.md#26-get-v1safety)). 엔진이 `halted`를 참으로 주어도 긴급 정지로 보이지 않는다(`emergencyHalted` 거짓). 정지 파일이 없으니 설정을 고치면 주문이 다시 나가므로, 정지 단추를 남긴다.
3. `halted`가 참: `halted`, `긴급 정지 켜짐`, 까닭과 시각.
4. `halted`가 거짓: `running`, `정상`, 오늘 주문 수.
5. `halted`가 없거나 `null`이거나 그 밖의 값: `unknown`, `정지 여부 모름`. 없으면 정상이라 하지 않는다.

설정은 읽히는데 응답이 `broken`이면(주문 기록만 깨짐) 위 3~5의 정지 여부를 그대로 보이고 설명에 "주문 기록을 읽을 수 없음: <problem>"을 덧붙인다. 사용액은 모르므로 비운다.
| [applyResult](../../../src/desktop/renderer/dashboard.ts#applyResult) | 화면 상태에 새 `DashboardResult`를 넣는다. 성공이면 자료를 바꾸고, 실패면 마지막 자료를 두고 실패와 그 자료의 시각을 둔다 |

### 5.3 상태마다의 모습

계좌 화면(메뉴의 `계좌`)의 상태다.

| 상태 | 모습 |
| --- | --- |
| 처음 읽는 중 | 계좌 띠(회색 `계좌 종류 모름`)와 "자료를 읽는 중" |
| 정상 | 5.1 전체 |
| 계좌 자료 없음(`empty`) | 요약 칸·보유 표에 "자료 없음 — 계좌를 받아들인 적이 없다". 목표, 주문, 안전은 각자의 상태대로 |
| 자료 깨짐(`broken`) | 그 칸에 "자료를 읽을 수 없음: <problem>". 다른 칸은 그대로 |
| 엔진에 닿지 못함, 마지막 자료 있음 | 노란 연결 알림과 "마지막 자료: <시각>", 아래는 마지막 자료 |
| 엔진에 닿지 못함, 자료 없음 | 노란 연결 알림과 "아직 받은 자료가 없다" |
| 주 프로세스와 연결 없음(브라우저, `?sample` 없음) | "주 프로세스와 연결되지 않았다" |
| 정지 확인 중 | 확인 칸이 열리고 다른 칸은 그대로 |
| 정지됨 | 안전 칸이 붉게 `긴급 정지 켜짐`과 까닭·시각, 띠에 해제 명령 |
| 위험 관리 설정 오류 | 안전 칸이 붉게 `위험 관리 설정 오류`와 까닭. 띠에 긴급 정지 단추가 그대로 있다 |
| 정지 여부 모름 | 안전 칸이 노랗게 `정지 여부 모름` |
| 정지 실패 | 확인 칸에 붉고 굵게 "정지되지 않았다. 주문이 계속 나갈 수 있다. …"나 "정지되지 않았을 수 있다. …" |

- 화면은 30초마다, 그리고 새로 고침 단추와 정지 뒤에 다시 읽는다. 읽기마다 번호를 매겨, 더 새 읽기를 시작한 뒤에 도착한 옛 응답은 버린다. 늦게 온 옛 응답이 정지 켜짐을 정지 꺼짐으로 덮지 않게 하기 위해서다.

### 5.4 회원 계정 화면

메뉴의 **회원 계정** 화면이다([5.6](#56-메뉴)). 자료를 주는 쪽이 계정 함수 넷을 모두 가질 때만 메뉴에 둔다([pickAuth](../../../src/desktop/renderer/bridge.ts#pickAuth)). 계좌 자료를 읽지 못해도 이 칸은 따로 돈다. 위의 계좌 띠와 긴급 정지는 로그인과 상관없이 늘 쓸 수 있다.

- 배치(위에서 아래로): 제목, 상태 줄(굵은 제목과 그 아래 띄운 설명), "로그인은 투자 이력을 회원 계정에 올리는 데만 쓴다. 로그인하지 않아도 계좌 화면과 긴급 정지는 그대로 쓸 수 있다.", 양식 상자(맨 위에 `로그인`·`회원가입` 탭, 그 아래 이름표 붙은 이메일 칸과 비밀번호 칸을 차례로 쌓고, 맨 아래 상자 너비의 파란 보내기 단추 하나), 결과 줄. 탭과 보내는 단추를 한 줄에 섞지 않는다.
- 상태 줄([sessionView](../../../src/desktop/renderer/auth.ts#sessionView)): 칸이 뜰 때와 요청마다 `loadSession`을 다시 부른다.

| 상태 | 제목 | 설명 | 아래 |
| --- | --- | --- | --- |
| 읽는 중 | 로그인 상태를 읽는 중 | — | 없음 |
| `signed_in` | 로그인됨: `a***@example.com` | 투자 이력을 올린다/올리지 않는다(`uploads`), 다른 회원이면(`owner_matches` 거짓) 그 말, 이메일 미확인이면 그 말, `problem`이 있으면 "문제: <problem>". `uploads`가 `on`이 아니거나 `problem`이 있으면 경고색 | 로그아웃 단추와 "로그아웃하면 매매 서비스가 투자 이력을 올리지 않는다. 주문과 계좌 화면은 그대로다." |
| `signed_out` | 로그인하지 않았다 | 투자 이력을 올리지 않는다. | 로그인·회원가입 양식 |
| `not_configured` | 회원 서버 설정이 없다 | 빠진 설정: `problem` | 양식 |
| `broken` | 로그인 정보를 읽지 못했다 | `problem` | 양식 |
| 읽지 못함 | 로그인 상태를 알 수 없다 | 연결 실패 글 | 양식 |

- 양식: `로그인`과 `회원가입` 탭(요청 중에는 탭도 막는다), 이메일 칸(`type=email`), 비밀번호 칸(`type=password`, 가입이면 `autocomplete=new-password`), `로그인한다`/`가입한다` 단추. 둘 다 1,000자까지이고 비면 단추를 누를 수 없다.
- 보낼 때: 비밀번호를 지역 변수로 옮기고 입력 칸을 바로 비운 뒤(화면에 비운 값이 그려진 다음) 요청을 보낸다. 결과가 실패여도 비밀번호를 되살리지 않는다. 이메일은 남긴다. 요청이 예외를 내면 `bad_response`로 본다.
- 결과 줄([authResultLine](../../../src/desktop/renderer/auth.ts#authResultLine)): "로그인했다.", "가입하고 로그인했다.", "가입했다. 확인 메일의 링크를 누른 뒤 로그인한다."(`needsConfirmation`), "로그아웃했다.", 실패면 [authMessage](../../../src/desktop/renderer/auth.ts#authMessage)의 글을 붉고 굵게.
- [authMessage](../../../src/desktop/renderer/auth.ts#authMessage)의 글(아는 이름의 목록은 `KNOWN_AUTH_CODES`):

| `code` | 글 |
| --- | --- |
| `invalid_credentials` | 이메일이나 비밀번호가 틀렸다. |
| `user_exists` | 이미 가입한 이메일이다. 로그인을 누른다. |
| `other_user` | 이 계좌 폴더는 다른 회원의 것이다. 처음 로그인한 회원으로 로그인한다. |
| `weak_password` | 비밀번호가 너무 약하다. 더 길게 만든다. |
| `invalid_input` | 회원 서버가 이 이메일을 받지 않았다. |
| `email_not_confirmed` | 확인 메일의 링크를 누른 뒤 로그인한다. |
| `signup_disabled` | 지금은 회원가입을 받지 않는다. |
| `rate_limited` | 시도가 너무 많다. 잠시 뒤 다시 한다. |
| `session_storage` | 로그인 정보를 파일에 쓰지 못했다. 계좌 폴더의 권한을 본다. |
| `supabase_error` | 회원 서버의 답을 알 수 없다. 잠시 뒤 다시 한다. |
| `supabase_unreachable` | 회원 서버에 닿지 못했다. 인터넷 연결을 본다. |
| `not_configured` | 회원 서버 설정이 없다. 엔진에 SUPABASE_URL과 SUPABASE_PUBLISHABLE_KEY를 정한다. |
| `bad_request` | 이메일 모양이 틀렸거나 비밀번호가 비었다. |
| `unreachable` | 엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다. |
| `timeout` | 답이 오지 않았다. 로그인됐는지 모르니 로그인 상태를 다시 읽었다. 위의 상태를 본다. (요청이 끝나면 늘 `loadSession`을 다시 부르므로 시간 초과 뒤에도 상태 줄이 지금 상태다) |
| `unauthorized` | 엔진이 토큰을 받지 않았다. 엔진을 다시 켰다면 잠시 뒤 다시 한다. |
| `bad_response` | 엔진의 답을 읽을 수 없다. |
| 그 밖 | 계정 요청이 실패했다(`<code>`). |

### 5.5 키 관리 화면

메뉴의 **키** 화면이다. 자료를 주는 쪽이 키 함수 셋을 모두 가질 때만 메뉴에 둔다([pickKeys](../../../src/desktop/renderer/bridge.ts#pickKeys)). 화면이 뜰 때와 넣기·지우기 뒤에 `loadKeys`를 다시 부른다.

- 맨 위에 "키 값은 화면에 보이지 않는다. 넣은 값은 엔진의 암호화 보관소에만 있다"를 적는다. 목록의 상태([keysStateLine](../../../src/desktop/renderer/keys.ts#keysStateLine)): 읽는 중, 읽지 못함(연결 실패 글), 보관소가 깨짐("키 보관소를 읽지 못했다: <problem>", 들어 있는지는 `모름`), 보관소가 없음("첫 키를 넣으면 만든다").
- 묶음([keySections](../../../src/desktop/renderer/keys.ts#keySections)): 차례대로 **모의투자 키**(파란 왼쪽 띠와 `모의` 표, "모의 계좌로 주문하는 데 쓴다"), **실전 키 · 시세에만 씀**(붉은 왼쪽 띠와 `실전` 표, "실전 계좌의 키는 시세·호가를 받는 데만 쓰고 주문에 쓰지 않는다. 실전 주문을 켜는 길은 앱에도 엔진에도 없다"), 데이터 키, LLM 키, 알림 키, 회원 계정 키. 실전 주문을 켜는 단추는 만들지 않는다.
- 줄마다: 이름, 쓰임(`purpose`), 들어 있음([storedLabel](../../../src/desktop/renderer/keys.ts#storedLabel): 들어 있음, 없음, 모름), 바꾼 날([updatedLabel](../../../src/desktop/renderer/keys.ts#updatedLabel): 한국 시각, 들어 있는데 `updated_at`이 없으면 "모름(명령줄로 바꿈)", 없으면 `—`), 쓰는 서비스([servicesLabel](../../../src/desktop/renderer/keys.ts#servicesLabel), [serviceLabel](../../../src/desktop/renderer/keys.ts#serviceLabel): `collection` 수집, `realtime` 실시간 시세, `trading` 매매, `telegram` 텔레그램 봇, Supabase 공개 키는 "앱의 로그인(바로)"을 더함, 없으면 "아직 쓰는 서비스가 없다"), 단추 `넣기`(없을 때)나 `바꾸기`와, 들어 있거나 모를 때 `지우기`. 값은 어느 칸에도 없다.
- 넣기·바꾸기: 매매에 닿는 키(`services`에 `trading`)는 먼저 [changeImpact](../../../src/desktop/renderer/keys.ts#changeImpact)의 글(무엇을 바꾸는지, 쓰는 서비스, 나눈 파일을 다시 만들고 다시 띄우면 새 키로 돎, 틀린 값이면 다음 매매 회차가 실패함, 회차가 도는 중이면 엔진이 거절함)을 노란 상자에 보이고 `이해했다. 값을 넣는다`를 눌러야 입력 칸이 열린다. 그 밖의 키는 바로 입력 칸이 열린다. 입력 칸은 이름표 "<이름>의 새 값", `type=password`, `autocomplete=off`이고, 보내기 단추(`넣는다`/`바꾼다`)는 하나다. 보낼 때 값을 지역 변수로 옮기고 입력 칸을 비운 뒤(화면에 그려진 다음) 보낸다. 취소하면 칸을 비운다. 값은 한 번만 받는다(결과가 실패여도 되살리지 않는다).
- 지우기: 늘 [changeImpact](../../../src/desktop/renderer/keys.ts#changeImpact)의 글(되돌릴 수 없음, 쓰는 서비스, 매매에 쓰는 키면 다음 회차가 닿지 못할 수 있음)을 보이고 `정말 지운다`를 눌러야 부른다. `취소`하면 부르지 않는다.
- 결과([changeResultLine](../../../src/desktop/renderer/keys.ts#changeResultLine)): "<이름>를 넣었다/바꿨다/지웠다", "원래 없던 키다", 실패면 [keyMessage](../../../src/desktop/renderer/keys.ts#keyMessage)의 글을 붉고 굵게. 성공이면 `reaches`마다 [reachLine](../../../src/desktop/renderer/keys.ts#reachLine)("매매: secrets-trading.json를 다시 만들고 컨테이너를 다시 띄운 뒤에 닿는다. 그 전에는 옛 키를 쓴다.")과 그 `command`를 글 상자로 보인다. 화면은 명령을 돌리지 않는다(엔진 API 2.14의 정한 길: 사람이 돌린다). 요청이 예외를 내면 `bad_response`로 본다.
- [keyMessage](../../../src/desktop/renderer/keys.ts#keyMessage)의 글(아는 이름의 목록은 `KNOWN_KEY_CODES`):

| `code` | 글 |
| --- | --- |
| `bad_value` | 값의 모양이 틀렸다. 앞뒤 빈칸과 줄바꿈 없이 넣는다. 모의 계좌번호는 50123456-01 모양이다. |
| `unknown_key` | 엔진이 모르는 키 이름이다. |
| `trading_running` | 매매 회차가 도는 중이라 모의 키를 바꾸거나 지우지 않았다. 회차가 끝난 뒤 다시 한다. |
| `account_in_use` | 이 계좌 폴더는 이미 계좌를 받아들여서 계좌번호를 바꾸거나 모의 앱 키를 지울 수 없다. 다른 계좌는 새 계좌 폴더에서 받아들인다. |
| `store_broken` | 키 보관소 파일을 읽지 못했다. 바꾸지 않았다. |
| `key_file_problem` | 열쇠 파일이 없거나 권한이 넓거나 보관소와 맞지 않는다. 바꾸지 않았다. |
| `journal_broken` | 매매 중인지 보려고 읽은 주문 기록이 깨져 바꾸지 않았다. |
| `not_configured` | 엔진 연결 설정이 없다. |
| `unreachable` | 엔진에 닿지 못했다. 엔진 API가 켜져 있는지 본다. |
| `timeout` | 답이 오지 않았다. 바뀌었는지 모르니 목록을 다시 읽어 확인한다. |
| `unauthorized` | 엔진이 토큰을 받지 않았다. 엔진을 다시 켰다면 잠시 뒤 다시 한다. |
| `bad_response` | 엔진의 답을 읽을 수 없다. 바뀌었는지 목록을 다시 읽어 확인한다. |
| 그 밖 | 키 요청이 실패했다(`<code>`). |

### 5.6 메뉴

[App.vue](../../../src/desktop/renderer/App.vue)의 위에 붙은 칸(계좌 띠와 긴급 정지 확인 칸) 바로 아래에 메뉴 `계좌`, `회원 계정`, `키`를 탭 모양으로 둔다. 회원 계정과 키는 자료를 주는 쪽이 그 함수를 가질 때만 있고, 메뉴가 하나뿐이면 메뉴를 그리지 않는다. 처음은 `계좌`이고, 주소에 `#auth`나 `#keys`가 있으면 그 화면으로 시작한다(그림 남기기용, 예: `index.html?sample=1#keys`).

- 계좌 띠(모의·실전 표시), 읽은 시각, 새로 고침, **긴급 정지 단추와 확인 칸, 정지 결과**는 메뉴 위의 붙은 칸에 있어 어느 화면에서나 보이고 쓸 수 있다. 연결 실패 알림도 화면과 상관없이 보인다.
- 계좌 자료는 어느 화면에 있든 30초마다 읽는다. 긴급 정지 표시가 늘 지금 상태이게 하기 위해서다.
- 회원 계정과 키 화면은 메뉴로 열 때마다 새로 그리고 상태를 다시 읽는다.

## 6. 빌드와 실행

루트에서 npm 스크립트로 실행한다.

| 명령 | 하는 일 |
| --- | --- |
| `npm test` | Vitest로 `tests/unit/desktop/`의 단위 테스트를 한 번 돌린다 |
| `npm run typecheck` | `vue-tsc`로 `src/desktop/tsconfig.json`의 타입을 검사한다(출력 없음) |
| `npm run build` | 타입 검사, 화면 빌드([vite.config.ts](../../../src/desktop/vite.config.ts), `out/desktop/renderer/`), 주 프로세스 컴파일(`tsc`, `out/desktop/main/`)을 차례로 한다 |
| `npm start` | 빌드한 앱을 Electron으로 띄운다. 먼저 `npm run build`를 한다. 엔진에 붙으려면 `ROBOFRAMEWORK_ENGINE_TOKEN_FILE`(필요하면 `ROBOFRAMEWORK_ENGINE_URL`)을 준다 |
| `npm run start:sample` | 예시 자료로 띄운다(`electron . --sample`). 엔진이 필요 없다 |
| `npm run screenshot:sample` | 예시 자료로 띄워 화면을 `out/desktop/screenshot.png`로 남기고 끝낸다(`electron . --sample --screenshot=out/desktop/screenshot.png`). 화면(디스플레이)이 있어야 한다. 리눅스 서버에서는 `xvfb-run -a npm run screenshot:sample` |

- Electron 없이 화면만 그림으로 남길 때: `npm run build` 뒤 `out/desktop/renderer`를 `python3 -m http.server 8765 --bind 127.0.0.1`로 열고 `google-chrome --headless=new --window-size=1200,1500 --virtual-time-budget=3000 --screenshot=<경로> "http://127.0.0.1:8765/index.html?sample=1"`. 모듈 스크립트를 `file://`로는 읽지 못하므로 로컬 서버를 거친다. preload가 없으므로 [4.4](#44-예시-자료)의 브라우저 예시 자료를 쓴다.
- Node.js 22.12 이상이 필요하다(`package.json`의 `engines`). Electron과 Vite가 요구하는 최소 버전이다.
- 단위 테스트와 빌드에는 Electron 실행 파일이 필요 없다. `electron` 패키지(45 이상)는 설치 때 실행 파일을 내려받지 않고 `npm start`로 처음 띄울 때 내려받으므로, 일괄 검사와 CI의 설치는 실행 파일을 내려받지 않는다.
- 일괄 검사가 쓰는 한 줄 명령은 `npm install --no-audit --no-fund && npm test`다. 이미 설치되어 있으면 `npm install`은 바로 끝난다.

## 7. 테스트

- 위치: `tests/unit/desktop/` 아래에 `src/desktop/`의 구조를 따라 둔다. 파일 이름은 `<대상>.test.ts`다.
- 실행: 루트에서 `npm test`. 설정은 [vitest.config.ts](../../../src/desktop/vitest.config.ts)이고, 저장소 루트를 기준으로 `tests/unit/desktop/**/*.test.ts`를 찾는다. 테스트 환경은 `happy-dom`이며 `.vue` 파일은 Vite의 Vue 플러그인으로 읽는다.
- 주 프로세스 테스트는 `electron` 모듈을 가짜로 바꿔(`vi.mock`) Electron 없이 돈다. 테스트는 외부 API를 부르지 않는다.

| 테스트 | 확인하는 동작 |
| --- | --- |
| [main/app.test.ts](../../../tests/unit/desktop/main/app.test.ts) | [4.1](#41-창과-앱-수명)의 `createMainWindow`(격리 설정과 preload, 파일 읽기, 읽기 실패 시 거부, 다른 주소로 옮기기·돌려보내기와 새 창을 막고 앱 주소는 둠)와 `startApp`(준비되면 IPC 등록과 창 열기, 모든 창이 닫힐 때의 플랫폼별 동작, 활성화 시 창 다시 열기, 창을 열지 못하면 종료 코드 1, 그림 남기기), `parseLaunchOptions`, 회원 계정을 주면 그 채널 넷도 등록함([4.6](#46-회원-계정)), 키 관리를 주면 그 채널 셋도 등록함([4.7](#47-키-관리)) |
| [main/engine.test.ts](../../../tests/unit/desktop/main/engine.test.ts) | [4.3](#43-엔진-api-부르기): 다섯 경로를 토큰과 함께 부름, 설정 없음·밖 주소, 토큰 파일 없음, 닿지 못함, 시간 초과, 401, JSON 아님, 본문이 멈추면 시간 초과, `empty`·`broken`은 실패가 아님, 정지 성공·이미 정지, `stop_failed_settings_broken`과 `stop_not_applied`의 다른 글, 모르는 코드·이상한 답·보낸 뒤 시간 초과·보낸 뒤 끊긴 연결은 `maybe`, 연결이 맺어지지 않은 실패만 `not_stopped`, 결과와 실패 글에 토큰이 없음; [4.6](#46-회원-계정): 로그인 상태 읽기, 로그인·가입의 본문과 결과에 비밀번호가 없음, 실패 `code`, 닿지 못함·설정 없음·JSON 아님, 로그아웃은 본문 없음, 회원 계정 요청의 긴 제한 시간; [4.7](#47-키-관리): 키 목록, 넣기의 PUT 본문과 결과에 값이 없음, 지우기의 DELETE, 실패 `code` 일곱, 닿지 못함 |
| [main/sample.test.ts](../../../tests/unit/desktop/main/sample.test.ts) | [4.4](#44-예시-자료): 예시 자료의 모양과 합(총액 = 현금 + 보유), 정지를 누르면 켜짐, 예시 회원 계정의 로그인·로그아웃과 실패 흉내, 이메일 가리기, 예시 키 관리의 열 개 키와 넣기·지우기, 실패 흉내 |
| [main/ipc.test.ts](../../../tests/unit/desktop/main/ipc.test.ts) | [4.5](#45-ipc와-그림-남기기): 채널 등록, 앱 밖에서 보낸 요청 거절(다른 `file:` HTML과 프레임 없음 포함, `isAppPage`의 쿼리·경로, 설치 경로의 특수 글자), 정지 예외는 `maybe`, 까닭 검사, 예외를 실패로 바꿈, preload가 내놓는 함수와 채널 이름이 같고 토큰을 다루지 않음; [4.6](#46-회원-계정): 네 채널 등록, 앱 밖 거절, 이메일·비밀번호 검사, 예외를 비밀번호 없이 실패로 바꿈, preload가 아홉 함수만 내놓고 콘솔·저장소를 쓰지 않음; [4.7](#47-키-관리): 세 채널 등록, 앱 밖 거절, 모르는 이름·틀린 값은 엔진을 부르지 않음, 예외를 값 없이 실패로 바꿈 |
| [renderer/dashboard.test.ts](../../../tests/unit/desktop/renderer/dashboard.test.ts) | [5.2](#52-표시-규칙): 금액과 비율의 표시, 모르는 값, 계좌 종류의 띠, 현금 비중, 오늘 바뀐 금액과 입출금, 오늘이 아닌 계좌 조회의 제목, 비중 차이, 그래프, 주문 줄(증권사 거부·취소는 접수가 아님), 안전 요약(설정 오류, 주문 기록만 깨짐, `halted` 없음은 모름), 정지 결과의 글, 연결 실패에 마지막 자료 남기기 |
| [renderer/auth.test.ts](../../../tests/unit/desktop/renderer/auth.test.ts) | [5.4](#54-회원-계정-화면): 엔진 API 2.12의 13개 `code`와 연결 실패 넷의 글(하나라도 빠지면 실패), 모르는 `code`, 결과 줄, 상태마다의 제목 |
| [renderer/AuthPanel.test.ts](../../../tests/unit/desktop/renderer/AuthPanel.test.ts) | [5.4](#54-회원-계정-화면): 로그인하지 않은 상태와 쓰임, 로그인·가입·로그아웃 성공, 틀린 비밀번호, 이미 있는 이메일, 연결 안 됨과 설정 없음, 상태를 읽지 못함, 예외, 비밀번호가 보내기 전에 지워지고 화면·저장소·콘솔에 남지 않음, 로그인하지 않고 긴급 정지, 계정 함수가 없으면 칸이 없음, `signed_in`의 `problem`, 요청 중 탭 막기, 배치(탭, 이름표, 보내는 단추 하나) |
| [renderer/keys.test.ts](../../../tests/unit/desktop/renderer/keys.test.ts) | [5.5](#55-키-관리-화면): 엔진 API 2.16의 일곱 `code`와 연결 실패 다섯의 글(하나라도 빠지면 실패), 모의·실전 묶음, 들어 있음·바꾼 날·쓰는 서비스, 확인이 필요한 때, 결과와 상태의 글 |
| [renderer/KeysPanel.test.ts](../../../tests/unit/desktop/renderer/KeysPanel.test.ts) | [5.5](#55-키-관리-화면)·[5.6](#56-메뉴): 줄의 내용과 모의·실전의 색과 말, 실전 주문 단추 없음, 값이 보내기 전에 지워지고 화면·저장소·콘솔·결과에 남지 않음, 매매에 닿는 키의 확인과 닿는 곳의 명령, 지우기 확인과 취소, 실패의 까닭마다, 예외, 보관소 깨짐·목록 못 읽음, 메뉴를 옮겨도 계좌 띠와 긴급 정지가 보이고 됨, 키 함수가 없으면 메뉴에 없음 |
| [renderer/App.test.ts](../../../tests/unit/desktop/renderer/App.test.ts) | [5.1](#51-화면-구성)·[5.3](#53-상태마다의-모습): 모의와 실제의 띠, 빈 자료, 깨진 자료, 연결 실패와 마지막 자료, 주 프로세스 없음, 정지는 확인을 눌러야만 부름과 취소, 정지 실패 글, 정지 예외도 실패로 보임, 새 자료에서 정지가 꺼져 있으면 "정지했다." 지움, 다른 길로 정지가 켜지면 실패 글 지움, 늦게 온 옛 응답 버림, 설정 오류는 해제 명령 없이 정지 단추를 남김, 정지 여부 모름, 오늘이 아닌 계좌 조회의 제목, 화면에 토큰이 닿지 않음 |
