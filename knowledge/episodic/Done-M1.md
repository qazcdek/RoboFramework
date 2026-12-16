# 완료 보관 M1 뼈대와 모듈 명세

이 문서는 닫힌 마일스톤 M1의 완료 기록과, M1을 닫을 때 완료 문서에 있던 이슈의 완료 기록을 보관한다. 아직 닫히지 않은 마일스톤의 기록은 [완료](Done.md)에 있다.

## M1-T3 투자 모델의 입출력 명세와 설명서 형식 설계와 구현

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [시스템 구조](../semantic/Architecture.md#3-모듈-인터페이스), [제품 비전의 설계 원칙](../semantic/ProductVision.md#5-설계-원칙)
- 참고 자료: 없음

### 계획
- `models` 역할에 맡긴다. 설계 문서 `Models.md`를 먼저 쓰고 `roboframework.models`에 `PredictionModel`, `TradingPolicy` 추상 클래스와 투자 모델 설명서 타입, 설명서를 파일로 읽고 쓰는 함수를 만든다.
- 설명서의 파일 형식은 시스템 구조의 미결정 사항이다. 질문 시점이 batch이므로 작업자가 권하는 형식으로 잠정 결정하고 검토 대기 목록에 남긴다.
- I7과 함께 시작한다. 쓰기 범위가 겹치지 않는다.

### 진행 기록
- 2026-12-16: M1-T2를 받아들인 뒤 시작했다. 작업자 칸이 모자라 `desktop`을 worker-5로 옮기고 worker-2에 `models`를 만들었다(E42). 맡겼다(E43).

- 2026-12-16: `models`가 보고했다(E49). `roboframework.models`에 값 검사, 입출력 값, 두 추상 클래스, 설명서 타입과 JSON 파일 쓰기·읽기를 만들고 설계 문서 `Models.md`를 썼다. 처음에 범위 밖인 로드맵의 한 줄을 읽었다.
- 2026-12-16: 평가자의 수락 권고(E50)를 받아 수락했다(E51). 범위 밖 읽기는 결과물에 영향이 없어 절차 위반으로만 남겼다. 설계 8절의 잠정 결정 목록에 빠진 결정이 있어 `models`에 보완을, `engine`에 엔진 설계의 `models` 행 링크를 맡겼다(E52, E53).
- 2026-12-16: 두 역할이 보고하고(E54, E55) 평가자가 둘 다 수락을 권고해(E56, E57) 수락했다(E58, E59). 인덱스의 상세 설계 표에 투자 모델 설계를 더했다.
- 2026-12-16: 잠정 결정 가운데 사용자가 고를 만한 세 가지를 검토 대기 목록에 올렸다. 예측 모델과 정책 분리, `ModelError`로 감싸기, 성과 기록 구간 규칙, 이름 형식은 설계 원칙과 공유 요약이 이미 방향을 정한 것의 세부라 설계 8절에만 남겼다. 사실·결정 목록에 올릴 것이 없다. 정한 것은 투자 모델 설계에 있다.
- 2026-12-16: M1의 태스크를 모두 마쳐 M1의 완료 기록을 보관 문서로 옮기고 자율 실행을 마쳤다(E60).

### 결정 사항
- 없음
- 목표 비중은 종목마다 -1 이상 1 이하, 절댓값의 합이 1 이하이고 음수는 매도 포지션이다(잠정, R1).
- 투자 모델 설명서 파일은 JSON이다(잠정, R2).
- 목표 비중만 `Decimal`이고 통계량·예측값·확신도·성과 지표는 `float`다(잠정, R3).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `projinit.toml`
- `knowledge/semantic/design/Models.md`
- `knowledge/semantic/design/Engine.md`
- `src/roboframework/models/__init__.py`
- `src/roboframework/models/_checks.py`
- `src/roboframework/models/values.py`
- `src/roboframework/models/base.py`
- `src/roboframework/models/manifest.py`
- `src/roboframework/models/manifest_json.py`
- `tests/unit/roboframework/models/conftest.py`
- `tests/unit/roboframework/models/test_checks.py`
- `tests/unit/roboframework/models/test_values.py`
- `tests/unit/roboframework/models/test_base.py`
- `tests/unit/roboframework/models/test_manifest.py`
- `tests/unit/roboframework/models/test_manifest_json.py`
- `knowledge/index.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/AutonomousRunLog.md`
- `knowledge/episodic/Done.md`
- `knowledge/episodic/Done-M1.md`

### 결과
- 다른 코드가 예측 모델과 매매 정책을 추상 클래스로만 다루고, 모델이 무엇을 받고 내는지와 성과를 코드 실행 없이 설명서 JSON으로 읽을 수 있다. 목표 비중이 범위를 벗어나거나 학습 구간이 검증 구간과 겹치면 만들 때 막힌다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.2 projinit check` 통과(작업자, 평가자, 리드가 각각 실행). `uv run pytest`에서 `models` 단위 테스트 176개가 통과한다.

## I7 엔진 설계의 패키지 구조에 새 하위 패키지 더하기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [엔진 설계](../semantic/design/Engine.md#2-패키지-구조)
- 참고 자료: 없음

### 계획
- M1-T2와 M1-T4의 평가에서 엔진 설계 2절의 패키지 그림에 새 하위 패키지가 없다는 지적이 있었다. `engine` 역할에 맡겨 그림에 하위 패키지를 더하고 각 설계 문서로 잇는다.

### 진행 기록
- 2026-12-16: M1-T3과 함께 시작해 `engine`에 맡겼다(E44).
- 2026-12-16: `engine`이 보고했다(E45). 패키지 구조 그림에 하위 모듈을 더하고, 모듈·담는 것·설계 문서 표를 넣어 외부 연결 설계와 배포 설계의 절로 링크했다. 하위 모듈 코드로 가는 코드 포인터는 그 파일에 `@doc:`을 달아야 해서 걸지 않았다.
- 2026-12-16: 평가자의 수락 권고(E47)를 받아 수락했다(E48). `models` 행은 설계 문서가 생기는 M1-T3을 받아들일 때 링크한다. 사실·결정 목록에 올릴 것이 없다.

### 결정 사항
- 없음

### 변경 파일
- `knowledge/prospective/Issue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/semantic/design/Engine.md`
- `knowledge/episodic/Done.md`

### 결과
- 엔진 설계에서 하위 모듈 목록과 각 설계 문서로 찾아갈 수 있다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.2 projinit check` 통과(작업자와 평가자가 각각 실행).

## M1-T4 학습과 추론을 나눈 컨테이너 구성과 자동 되살리기

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [제품 비전의 실행 환경](../semantic/ProductVision.md#43-실행-환경), [시스템 구조](../semantic/Architecture.md#5-기술-스택)
- 참고 자료: 없음

### 계획
- `infra` 역할에 맡긴다. 설계 문서 `Deploy.md`를 먼저 쓰고, `deploy/`에 학습과 추론을 다른 컨테이너로 띄우는 Docker Compose 설정과 이미지를, `roboframework.services`에 두 서비스의 실행기를 만든다.
- 컨테이너가 죽으면 Docker가 되살리게 하고, 실제로 되살아나는지 통합 테스트로 확인한다. 이 테스트는 이미지를 만들어 느리므로 일괄 검사에 넣지 않고 명령을 따로 둔다.
- 컨테이너 사이의 통신과 작업 대기열은 아직 정하지 않았으므로 만들지 않는다.

### 진행 기록
- 2026-12-16: M1-T2와 함께 시작했다(E29). 이 환경에 Docker가 있어 데몬을 띄우고 이미지를 받을 수 있음을 확인했다. `infra`(worker-4) 역할을 만들어 맡겼다(E30, E32).
- 2026-12-16: `infra`가 보고했다(E37). 같은 이미지로 `training`, `inference` 두 서비스를 `restart: unless-stopped`로 띄우고, 서비스 실행기가 하트비트 파일을 쓰며 healthcheck가 그것을 본다. 통합 테스트가 training 프로세스를 죽여 그 컨테이너만 되살아나는 것을 확인한다. 이미지가 있으면 약 6초, 처음부터는 약 8초 걸린다.
- 2026-12-16: uv는 ghcr.io가 이 환경의 프록시에서 막혀 Docker Hub의 `astral/uv` 이미지에서 복사한다. 이 환경에서는 Docker 빌드 안에서 PyPI로 나가는 연결이 프록시 인증서 검증에 실패한다. 지금은 받을 실행 의존성이 없어 문제가 없고, 실행 의존성을 더하는 작업에서 다룬다.
- 2026-12-16: 평가자의 수락 권고(E39)를 받아 수락하고(E41) 인덱스에 배포 설계를 링크했다. 사실·결정 목록에 올릴 것이 없다. 정한 것은 배포 설계와 시스템 구조에 있다.

### 결정 사항
- 컨테이너 통합 테스트는 이미지를 만들어 느리므로 기본 `uv run pytest`에서는 건너뛰고, 환경 변수를 켤 때만 돈다. [코드 작업 규칙의 실행](../procedural/CodeRule.md#53-실행)대로 시스템 구조에 그 결정을 적는다.

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `knowledge/semantic/Architecture.md`
- `knowledge/index.md`
- `knowledge/semantic/design/Deploy.md`
- `deploy/Dockerfile`
- `deploy/compose.yaml`
- `.dockerignore`
- `src/roboframework/services/__init__.py`
- `src/roboframework/services/__main__.py`
- `src/roboframework/services/runner.py`
- `src/roboframework/services/cli.py`
- `tests/unit/roboframework/services/test_runner.py`
- `tests/unit/roboframework/services/test_cli.py`
- `tests/integration/conftest.py`
- `tests/integration/test_compose.py`
- `knowledge/episodic/Done.md`

### 결과
- `docker compose -f deploy/compose.yaml up`으로 학습과 추론 서비스가 다른 컨테이너에서 돌고, 죽은 컨테이너는 Docker가 되살린다. 두 서비스는 아직 실제 학습·추론 없이 살아 있음만 알린다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.2 projinit check` 통과. `docker compose -f deploy/compose.yaml config -q` 통과. `ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest tests/integration` 3개 통과(작업자와 평가자가 각각 실행).

## M1-T2 LLM, 증권사, 시장 데이터의 추상 클래스 설계와 구현

- 시작일: 2026-12-16
- 완료일: 2026-12-16
- 근거 문서: [시스템 구조](../semantic/Architecture.md#3-모듈-인터페이스)
- 참고 자료: 없음

### 계획
- `connectors` 역할에 맡긴다. 설계 문서 `Connectors.md`를 먼저 쓰고 `LLMClient`, `BrokerClient`, `MarketDataSource` 추상 클래스와 공통 시장 타입 `roboframework.market`을 만든다.
- 첫 구현(Gemini, 한국투자증권, KRX)은 이용 조건을 확인하는 M2-T1 뒤에 만든다. 이번에는 추상 클래스와 타입, 테스트용 가짜 구현만 만든다.
- 보고를 평가자에게 맡겨 수락하고, 인덱스에 설계 문서를 링크한다.

### 진행 기록
- 2026-12-16: 사용자가 M1을 이어서 진행하라고 했다(E29). PR 단위가 마일스톤이므로 마일스톤 끝(M1)까지 자율 실행한다. M1-T4와 함께 시작했다. M1-T3은 이 작업의 시장 타입을 쓰므로 이 작업을 받아들인 뒤 시작한다.
- 2026-12-16: 엔진 패키지를 역할별로 나눴다. `engine`은 패키지 루트와 프로젝트 설정만 맡고, 이 작업은 `connectors`(worker-3)가 맡는다(E30, E31).
- 2026-12-16: `connectors`가 보고했다(E36). 금액·가격·수량은 `Decimal`만, 시각은 시간대가 있는 값만 받고, 실전 계좌는 `allow_live=True` 없이는 증권사를 부르기 전에 막는다. `LLMClient`는 호출마다 토큰 사용량을 돌려준다. 목업 단계는 거치지 않았으나 설계 문서를 먼저 썼다.
- 2026-12-16: 평가자의 수락 권고(E38)를 받아 수락하고(E40) 인덱스의 상세 설계 표에 외부 연결 설계를 링크했다. 엔진 설계 2절의 패키지 그림에 새 하위 패키지가 빠져 있어 이슈로 따로 맡긴다.
- 2026-12-16: 사실·결정 목록에 올릴 것이 없다. 정한 것은 모두 외부 연결 설계에 있다.

### 결정 사항
- 엔진 패키지의 하위 모듈 이름(`market`, `llm`, `broker`, `marketdata`, `models`, `services`)을 정해 [시스템 구조](../semantic/Architecture.md#3-모듈-인터페이스)에 적었다. 시스템 구조가 정한 구성 요소와 추상 클래스를 따른 세부다.
- 첫 구현(Gemini, 한국투자증권, KRX, FMP)은 만들지 않고 추상 클래스와 타입만 만든다. 이용 조건을 M2-T1에서 확인한 뒤 만든다.

### 변경 파일
- `knowledge/semantic/Architecture.md`
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/AutonomousRunLog.md`
- `knowledge/episodic/Board.md`
- `knowledge/episodic/Events-M1.md`
- `projinit.toml`
- `knowledge/index.md`
- `knowledge/semantic/design/Connectors.md`
- `src/roboframework/market.py`
- `src/roboframework/llm/__init__.py`
- `src/roboframework/llm/client.py`
- `src/roboframework/broker/__init__.py`
- `src/roboframework/broker/client.py`
- `src/roboframework/marketdata/__init__.py`
- `src/roboframework/marketdata/source.py`
- `tests/unit/roboframework/test_market.py`
- `tests/unit/roboframework/llm/test_client.py`
- `tests/unit/roboframework/broker/test_client.py`
- `tests/unit/roboframework/marketdata/test_source.py`
- `knowledge/episodic/Done.md`

### 결과
- 엔진의 다른 코드가 LLM, 증권사, 시장 데이터를 추상 클래스만 알고 쓸 수 있다. 시장(KR, US), 종목(주식, ETF, 옵션, 선물), 봉(1~60분, 일) 타입이 있고, 구현은 보호 메서드만 채우면 입력·결과 검사와 실전 계좌 차단을 추상 클래스가 맡는다.

### 검증
- `uvx --from git+https://github.com/qazcdesnu/ProjInit@v0.6.2 projinit check` 통과. `uv run pytest` 160개 통과, 3개 건너뜀(컨테이너 통합 테스트).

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
