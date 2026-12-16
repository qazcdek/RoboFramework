# 진행 중

이 문서는 지금 진행 중인 작업의 상세 내역을 적는다. 작업을 시작하면 항목을 추가하고, 끝나면 항목을 [완료](Done.md)로 옮기고 이 문서에서 지운다. 기록 형식과 흐름은 [작업 관리 규칙](../procedural/TaskRule.md#4-작업-흐름)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## M2-T4 진화가 볼 수 없는 검증 구간을 둔 백테스팅 환경

- 시작일: 2026-12-16
- 근거 문서: [검토 대기 목록의 R9](../prospective/ReviewQueue.md), [시스템 구조](../semantic/Architecture.md), [자금 배분 설계](../semantic/design/Allocation.md)
- 참고 자료: 없음

### 계획
- 사용자가 쓸 만한 오픈소스 백테스트가 있는지 먼저 보라고 했다(E117). 리드가 조사 에이전트로 후보의 라이선스, 유지보수, 목표 비중 리밸런싱, 분봉, 강화학습 연동, 속도를 조사하고, 라이브러리를 엔진으로 쓸지, 일부만 쓸지, 얇은 루프를 직접 만들지 사용자에게 올린다.
- 정해지면 R9(홀드아웃)와 R12(저장 구조) 결정을 따라 backtest 역할에 맡긴다.

### 진행 기록
- 2026-12-16: 오픈소스 조사를 시작했다(E117).
- 2026-12-16: 사용자가 백테스트를 직접 만들고 WorldQuant BRAIN의 지표를 빌려 쓰기로 정했다(E118, S13). 조사 범위를 BRAIN 지표의 정의, 이용 조건, 지표 라이브러리로 바꿨다.
- 2026-12-16: 조사 결과를 받았다. BRAIN 공식 문서·약관과 관련 논문은 로그인과 네트워크 제한으로 읽지 못해, 정의는 서로 일치하는 공개 2차 자료(GitHub 정리글, API 클라이언트 코드)에 기댄다. Fitness = Sharpe × √(|Returns| ÷ max(Turnover, 0.125)), Returns = 연환산 PnL ÷ (장부/2), Margin = PnL ÷ 거래 금액, 합격 기준(delay-1) Sharpe 1.25·Fitness 1.0·Turnover 1~70%·한 종목 10% 미만이 공통으로 나온다. Turnover 분모, Margin 단위, 연환산 계수는 확인하지 못했다. 매수만 하는 정책은 Returns·Turnover·Drawdown 분모를 NAV로 바꾸고 지수 대비 지표와 잔차 상관을 더해야 하므로 지표 정의를 사용자에게 바로 물었다(E119). 지표 라이브러리는 empyrical-reloaded(Apache-2.0)가 가볍고 활발해 검산용으로 알맞고, Fitness·Margin·상관·부분 유니버스 검사는 어느 라이브러리에도 없다. 백테스트 라이브러리 가운데 backtrader·backtesting.py·pysystemtrade는 GPL·AGPL, vectorbt·PyBroker는 Commons Clause, nautilus_trader v2는 Python 3.12를 지원하지 않는다.
- 2026-12-16: 저장소가 필요 없는 성과 지표를 먼저 backtest에 맡겼다(E136).

### 결정 사항
- 없음
- 백테스트 엔진은 직접 만들고 성과 지표는 WorldQuant BRAIN의 정의를 빌린다(사용자 결정, E118, S13).
- 지표 묶음과 정의는 권장안대로 한다(사용자 결정, E120, S14).
- Turnover는 거래를 얼마나 많이 하는지이고 높을수록 나쁘다(비용). Fitness에서 분모에 들어가 높을수록 Fitness를 낮춘다. 백테스트 설계 문서와 결과 설명에 이 방향을 적는다(사용자 결정, E121).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/semantic/Facts.md`

## M2-T2 국내 분봉을 매일 쌓는 수집기

- 시작일: 2026-12-16
- 근거 문서: [시스템 구조의 시세 출처](../semantic/Architecture.md#41-시세-출처), [외부 연결 설계의 시장 데이터 연결](../semantic/design/Connectors.md#6-시장-데이터-연결), [검토 대기 목록의 R10·R12](../prospective/ReviewQueue.md)
- 참고 자료: `reference/api/kis/전체문서_국내주식시세발췌.md`, `reference/api/kis/API목록.csv`, `reference/api/kis/국내주식시세.md`

### 계획
- 네 역할로 나눈다. engine이 실행 의존성(pyarrow)과 검산용 개발 의존성(empyrical-reloaded)을 먼저 더한다. 그동안 connectors가 한국투자증권 시장 데이터 구현(1분봉, 종목 목록, 토큰 보관, 호출 간격)을 만든다.
- engine이 끝나면 data가 Parquet 저장소(분봉, 수집 기록)와 분봉 수집기(하루 받기, 빠진 날 찾기, 처음 1년 받기)를 만들고, infra가 Docker 빌드에서 실행 의존성을 받게 고친다(I22의 인증서 문제).
- 매일 정해진 때 도는 서비스는 수집기와 한국투자증권 구현이 생긴 뒤 infra에 맡긴다.

### 진행 기록
- 2026-12-16: 사용자가 R12를 정했다(E122, S15). connectors와 data가 `reference/api/**`를 읽게 했다.
- 2026-12-16: engine과 connectors에 맡겼다(E124, E125). engine 의존성을 수락했다(E126~E128). 작업자와 평가자의 `projinit check` 명령은 auto mode 분류기에 막혀, 리드가 전체 검사를 돌려 통과를 확인했다.
- 2026-12-16: connectors의 한국투자증권 시세 구현을 사용자 결정(E131)을 받아 수락했다(E129~E132). 사용자가 작업 환경을 로컬 Claude Code로 옮기기로 해, data·infra·backtest는 로컬에서 맡긴다. 마스터 파일 형식 출처를 참고 자료 `reference/api/kis/종목마스터파일.md`로 넣었다.
- 2026-12-16: 로컬로 옮겨 해외 IP에서 막혔던 것을 다시 시도했다(E133). 한국투자증권 포털은 열려 공식 호출 한도와 고객 약관 원문을 확인했고(S17), 호출 간격 기본값이 한도를 넘어 I25로 고친다. API 서버는 연결된다.
- 2026-12-16: 종목 마스터 파일 서버는 이 컴퓨터에서도 받지 못했다. TCP 연결은 되지만 HTTPS와 HTTP 모두 응답이 없다. 두 주소, 다른 TLS 설정, Python으로도 같았다. 이 네트워크의 방화벽 때문인지 서버 문제인지는 모른다. 그래서 I24의 마스터 파일 칸 위치는 아직 확인하지 못했고, 나머지 둘은 실전 앱키가 있어야 확인한다.
- 2026-12-16: FMP 가격 페이지는 자동으로 읽는 것을 거부해(403) 확인하지 못했다.
- 2026-12-16: data에 분봉 저장소와 수집기를 맡겼다(E135).

### 결정 사항
- 없음
- 한국투자증권 시세 구현의 공개 인터페이스를 그대로 받고, 종목 목록은 주식과 ETF만, 락 구분과 분할 비율은 M2-T3에서 별도 메서드로 낸다(사용자 결정, E131, S16).

### 변경 파일
- `knowledge/prospective/Roadmap.md`
- `knowledge/prospective/ReviewQueue.md`
- `knowledge/episodic/Ongoing.md`
- `knowledge/episodic/Events-M2.md`
- `knowledge/episodic/Board.md`
- `knowledge/semantic/Facts.md`
- `projinit.toml`
- `pyproject.toml`
- `uv.lock`
- `knowledge/semantic/design/Engine.md`
- `knowledge/semantic/design/Connectors.md`
- `src/roboframework/marketdata/kis.py`
- `tests/unit/roboframework/marketdata/test_kis.py`
- `knowledge/semantic/Reference.md`
- `reference/api/kis/종목마스터파일.md`
- `reference/api/kis/호출유량안내.md`
- `reference/api/kis/이용약관_고객.md`
- `knowledge/semantic/Architecture.md`
- `knowledge/semantic/ProductVision.md`
- `knowledge/prospective/Issue.md`

## I25 한국투자증권 호출 간격 기본값을 공식 한도에 맞추기

- 시작일: 2026-12-16
- 근거 문서: [외부 연결 설계의 시장 데이터 연결](../semantic/design/Connectors.md#6-시장-데이터-연결), [시스템 구조의 시세 출처](../semantic/Architecture.md#41-시세-출처)
- 참고 자료: `reference/api/kis/호출유량안내.md`

### 계획
- connectors가 설계 6.1절을 고친 뒤 코드의 기본값과 테스트를 고친다.

### 진행 기록
- 2026-12-16: 포털 공지로 공식 한도를 확인하고 connectors에 맡겼다(E134).

### 결정 사항
- 기본 간격은 한도보다 조금 느린 실전 0.06초, 모의 1.1초로 한다. 다른 프로그램이 같은 계좌로 부르거나 시간이 조금 어긋나도 한도를 넘지 않게 하기 위해서다.

### 변경 파일
- `knowledge/semantic/Facts.md`
- `knowledge/semantic/Reference.md`
