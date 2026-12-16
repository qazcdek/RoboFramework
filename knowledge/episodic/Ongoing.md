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
