# 완료

이 문서는 끝난 작업의 상세 기록이다. 최신 기록이 맨 위에 온다. 기록 형식은 [작업 관리 규칙](../procedural/TaskRule.md#5-기록-형식)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 닫힌 마일스톤의 기록은 [작업 관리 규칙](../procedural/TaskRule.md#47-완료-기록-보관)에 따라 보관 문서로 옮긴다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다. 보관 문서: [완료 보관 M0](Done-M0.md).

## I4 미국 시장 데이터 서비스 다시 조사

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [제품 비전의 투자 범위와 미결정 사항](../semantic/ProductVision.md#3-투자-범위)
- 참고 자료: 없음

### 계획
- 사용자 요청(E33)으로 미국 주식 시세 서비스를 월 20만원 한도 안에서 다시 조사한다. 일봉, 분봉, 실시간, 상장폐지 종목, 이용 조건을 본다.

### 진행 기록
- 2026-12-16: 공식 가격 페이지(massive.com, alpaca.markets, databento.com, eodhd.com, tiingo.com)는 이 세션의 네트워크 허용 목록 밖이라 열지 못했다. 웹 검색 요약과 M0-T1에서 공식 페이지로 확인한 내용으로 정리했다. 아래에서 M0-T1에서 공식 확인한 것 말고는 모두 2차 자료다.
- 2026-12-16: Massive(옛 Polygon.io) 미국 주식은 월 0달러(2년), 29달러(5년, 15분 지연), 79달러(10년, 15분 지연), 199달러(20년 이상, 실시간)이고 모든 등급에 분봉이 있다(M0-T1에서 공식 확인). 29달러 등급부터 일봉·분봉 묶음 파일(flat files)을 받는다.
- 2026-12-16: Sharadar 개인 구독은 전체 기간 묶음 월 69달러이고 미국 주가·펀드·재무와 상장폐지 종목을 포함한다(M0-T1에서 공식 확인). 일봉 위주이고 분봉은 없다. 이용 조건은 개인 사용이며 남에게 넘길 수 없다.
- 2026-12-16: Alpaca는 무료 등급에서도 2016년부터의 전체 시장(SIP) 과거 분봉을 주되 최근 15분은 뺀다. 무료 실시간은 IEX 한 거래소(거래량 약 2.5%)뿐이고, 월 99달러 Algo Trader Plus가 실시간 SIP와 7년 이상 과거를 준다. Alpaca 계좌가 필요하며 한국 거주자의 가입 조건은 확인하지 못했다.
- 2026-12-16: EODHD All World Extended는 월 29.99달러이고 미국 1분봉이 2004년부터라고 한다. 상장폐지 종목의 분봉 포함 여부는 확인하지 못했다.
- 2026-12-16: Databento는 사용량 과금(과거 데이터)과 월 199달러 구독이 있다. 품질은 높지만 통합 분봉 데이터셋(EQUS.MINI)이 2023년 3월부터라 오래된 분봉은 비싸다. Tiingo Power는 월 30달러이고 분봉은 IEX 기준으로 2017년 8월부터다. FMP는 등급과 가격이 자료마다 달라 판단하지 않았다.
- 2026-12-16: 한국투자증권 Open API에도 해외주식 분봉 조회가 있으나, 2차 자료에 따르면 과거 분봉은 한 달 정도만 준다. 미국 시세는 무료로도 실시간에 가깝다는 개인 블로그가 있으나 공식 확인이 필요하다. 주문을 이 증권사로 내므로 실시간 시세는 여기서 받을 수 있는지 M2-T1에서 함께 확인한다.
- 2026-12-16: 월 20만원 안의 조합으로 Sharadar 69달러(일봉, 상장폐지 종목, 재무) + Massive 29달러(5년 분봉, 15분 지연)를 권한다. 약 98달러로 환율에 따라 14만원 안팎이다. 실시간은 한국투자증권이나 Alpaca 무료 IEX로 받는다. 분봉 10년이 필요하면 Massive 79달러로 올리면 약 148달러로 한도에 가깝거나 넘는다. 사용자 결정은 아직 없다.

### 결정 사항
- 미국 시장 데이터 서비스는 정하지 않는다. 외부 서비스와 비용이라 사용자가 정하고, 미국 시장은 개발 단계 7이라 급하지 않다. 제품 비전의 미결정 사항에 후보를 더했다.
- 위 서비스는 모두 개인용 이용 조건이다. 각자 자기 키로 구독해 쓰는 오픈소스 앱(E7)이라 맞지만, 앱이 데이터를 다른 사람에게 보여 주거나 넘기면 안 된다.

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/episodic/Done.md`
- `knowledge/semantic/ProductVision.md`

### 결과
- 미국 시장 데이터 후보 7곳의 가격, 기간, 실시간 여부와 권하는 조합을 정리했다. 공식 페이지로 다시 확인해야 할 점(Alpaca 가입 조건, EODHD 상장폐지 분봉, 한국투자증권 해외 시세)을 남겼다.

### 검증
- 일괄 검사 `projinit check` 통과.
- 사실·결정 목록에 올릴 것이 없다. 결정이 아직 없기 때문이다.

## M1-T1 엔진과 데스크톱 앱의 뼈대와 테스트 명령 만들기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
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
- 2026-12-16: `desktop`이 화면 뼈대를 보고했다(E24). 평가자의 수락 권고(E25)를 받아 수락하고(E26) 인덱스의 상세 설계 표에 데스크톱 앱 설계를 링크했다. CI 실행 환경(ubuntu-latest, Ubuntu 24.04)의 Node.js가 22.23.5로 화면에 필요한 22.12 이상임을 확인했다.
- 2026-12-16: `check.commands`에 엔진과 화면 테스트 명령을 적고, 시스템 구조의 디렉터리·테스트 절과 README의 설치와 실행을 맞췄다. 일괄 검사가 약 3.6초에 통과한다.
- 2026-12-16: 사용자가 브랜치를 정했다(E27). 이 세션의 브랜치를 그대로 쓰고 PR용 브랜치는 사용자가 만든다. 사실·결정 목록을 만들어 S1로 올렸다.
### 결정 사항
- 리드는 작업 브랜치 규칙의 `m1-t1-…` 대신 이 클라우드 세션에 정해진 브랜치 `claude/sharp-galileo-un26de`에서 작업한다. 세션이 그 밖의 브랜치로 push하는 것을 허락받지 않았기 때문이다. PR을 열기 전에 사용자에게 브랜치 이름을 확인한다.
- npm 설정(`package.json`, `package-lock.json`)은 루트에 두고 앱의 빌드·테스트 설정은 `src/desktop/`에 둔다. `node_modules/`가 코드 루트 밖에 생겨야 검사기가 통과하기 때문이다. [시스템 구조](../semantic/Architecture.md#6-디렉터리-구조)에 적었다.
- 엔진의 Python 최소 버전은 3.12로 한다. 시스템 구조가 정하지 않은 세부이고, 나중에 올리기 쉽다. [시스템 구조](../semantic/Architecture.md#5-기술-스택)에 적었다.
- PyTorch는 뼈대에 넣지 않고 모델 작업(M2)에서 의존성에 더한다. 뼈대의 설치와 테스트를 가볍게 하기 위해서다.
- 브랜치는 이 세션의 `claude/sharp-galileo-un26de`를 그대로 쓴다. PR이 필요하면 사용자가 `m1-t1-skeleton`으로 직접 push해 연다(사용자 결정, E27). 이 브랜치에는 I2의 커밋도 있으므로 PR 제목에 두 작업 ID를 함께 적는다.
- 화면 테스트 명령에 타입 검사(`npm run typecheck`)도 넣는다. 몇 초 더 걸리지만 CI에서 타입 오류를 잡기 위해서다. 의존성 설치는 `npm ci`가 아니라 `npm install`로 한다. `npm ci`는 매번 `node_modules`를 새로 깔아 Stop hook마다 느려지기 때문이다.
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
- `knowledge/semantic/design/Desktop.md`
- `package.json`
- `package-lock.json`
- `src/desktop/main/app.ts`
- `src/desktop/main/main.ts`
- `src/desktop/renderer/index.html`
- `src/desktop/renderer/main.ts`
- `src/desktop/renderer/App.vue`
- `src/desktop/vite.config.ts`
- `src/desktop/vitest.config.ts`
- `src/desktop/tsconfig.json`
- `src/desktop/tsconfig.main.json`
- `tests/unit/desktop/main/app.test.ts`
- `tests/unit/desktop/renderer/App.test.ts`
- `README.md`
- `knowledge/semantic/Facts.md`
- `knowledge/episodic/Done.md`

### 결과
- 루트에서 엔진(`uv run pytest`)과 데스크톱 앱(`npm test`, `npm run typecheck`, `npm run build`)의 테스트와 빌드가 돌고, 일괄 검사가 두 테스트를 함께 실행한다. 엔진은 `roboframework.get_version()`만, 앱은 Vue 화면 하나를 띄우는 Electron 창만 있다. 실제 앱 실행(`npm start`)은 확인하지 않았다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.2 projinit check` 통과(문서, 포인터, 작업 관리, 강제 장치, 커밋 이력, 템플릿, 자료 폴더, `uv run pytest` 2개, `npm install --no-audit --no-fund && npm test && npm run typecheck` 9개와 타입 검사).
