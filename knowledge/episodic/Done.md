# 완료

이 문서는 끝난 작업의 상세 기록이다. 최신 기록이 맨 위에 온다. 기록 형식은 [작업 관리 규칙](../procedural/TaskRule.md#5-기록-형식)을 따르며, 할 일 목록은 [로드맵](../prospective/Roadmap.md)과 [이슈](../prospective/Issue.md)에 있다. 닫힌 마일스톤의 기록은 [작업 관리 규칙](../procedural/TaskRule.md#47-완료-기록-보관)에 따라 보관 문서로 옮긴다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다. 보관 문서: [완료 보관 M0](Done-M0.md), [완료 보관 M1](Done-M1.md), [완료 보관 M2](Done-M2.md).


## I79 Gemini 무료 등급 키를 따로 두고, 시험과 중요하지 않은 작업을 무료 모델로 돌리기

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 없음
- 2026-12-25: 완료 절차의 정본 병합: knowledge/semantic/design/Connectors.md

### 결정 사항
- 없음

### 변경 파일
- `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineFeedback.md`

### 결과
- Gemini 무료 등급 키(GEMINI_FREE_API_KEY)를 유료와 나눴다. 허락한 작업만 무료로 부르고, 막혀도 유료로 넘어가지 않는다. 실제 무료 키로 연결 시험을 통과했다.
- 다시 볼 문서 절: knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#GeminiClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#HttpRequest: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#HttpResponse: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#KEY_NAME: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/gemini.py#urllib_http: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#42-gemini-구현 ↔ src/roboframework/llm/settings.py#require_model_name: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#43-비용-한도 ↔ src/roboframework/llm/budget.py#BudgetedLLM: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#43-비용-한도 ↔ src/roboframework/llm/budget.py#Spent: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#44-설정 ↔ src/roboframework/llm/settings.py#LLMSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#44-설정 ↔ src/roboframework/llm/settings.py#load_settings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#45-비용-기록 ↔ src/roboframework/llm/budget.py#CostLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#changeImpact: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#serviceLabel: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#servicesLabel: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#storedLabel: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Desktop.md#55-키-관리-화면 ↔ src/desktop/renderer/keys.ts#updatedLabel: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineApi.md#213-get-v1keys ↔ src/roboframework/api/keys.py#KEYS: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineApi.md#214-put-v1keysname ↔ tests/unit/roboframework/api/test_keys.py#test_put_change_delete_and_file_modes: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/EngineApi.md#5-패키지-구조 ↔ src/roboframework/api/keys.py#KEYS: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 1개

### 검증
- python -m roboframework.llm check --tier free 성공, llm·api 테스트 통과


## M5-T1 Gemini 연결과 LLM 비용 한도

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 한도의 기본값은 검토 대기 R73에 있다
- 2026-12-25: 완료 절차의 정본 병합: Connectors.md 4절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- Gemini를 비용 한도 안에서만 부르는 연결이 실제 호출까지 된다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#build_deploy_policy: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#predict_all_periods: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#prediction_spans: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; … 외 4개

### 검증
- 실제 호출 1회 성공(E1463), projinit check 전체 통과(2026-12-25)와 평가자의 수락 권고


## I78 실시간 등록 거부와 세션 끊김의 알림이 빠지거나 겹치는 것 다듬기(뒤늦은 지수 거부, 전날 시세가 섞일 때, 종목마다 겹치는 알림)

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Data.md 15절, Deploy.md 15.7절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- 뒤늦은 거부만 다시 알리고, 다른 날의 시세가 그날의 감시를 끄지 않으며, 같은 까닭의 종목별 알림을 내지 않는다. 배포는 I77에 적었다
- 다시 볼 문서 절: knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## I76 모든 연결이 redirect를 따라가지 않게 하기: 공통 `urllib_http`가 301~303 등을 따라가며 키가 든 머리를 다른 호스트로 보낼 수 있다

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: 없음
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 아직 없음

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Connectors.md 6.1.2와 6.4.3절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- 어떤 연결도 redirect를 따라가지 않고, 실시간 연결은 거부되면 다른 세션을 막지 않고 늘려 가며 쉰다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#build_deploy_policy: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#predict_all_periods: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책 ↔ src/roboframework/experiments/policy_test.py#prediction_spans: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; … 외 4개

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## I55 `setup.sh`가 실험 컨테이너의 `ROBOFRAMEWORK_EXPERIMENTS_DIR`, `ROBOFRAMEWORK_JOURNAL_DIR`, 수집 컨테이너의 `ROBOFRAMEWORK_COLLECTION_USER`도 데이터 폴더처럼 저장소 위치와 `id -u`·`id -g`로 제안해 채우게 하기(E528의 원칙)

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: knowledge/semantic/design/Deploy.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- infra: 실험·기록 폴더와 수집 사용자를 제안해 동의를 받고 채운다.

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Deploy.md 9절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/desktop/main/app.ts`, `src/desktop/main/contract.ts`, `src/desktop/main/engine.ts`, `src/desktop/main/ipc.ts`, `src/desktop/main/main.ts`, `src/desktop/main/preload.cts`, `src/desktop/main/sample.ts`, `src/desktop/main/sampleCleanup.ts`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/AuthPanel.vue`, `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/DockerCleanupPanel.vue`, `src/desktop/renderer/bridge.ts`, `src/desktop/renderer/dockerCleanup.ts`, `src/roboframework/api/app.py`, `src/roboframework/api/docker_cleanup.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/allocation_training.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/policy_periods.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/backfill.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/catalog.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/docker_cleanup.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/backfill.py`, `src/roboframework/storage/backfill_check.py`, `src/roboframework/storage/daily_bars.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/desktop/live/longRequest.live.ts`, `tests/unit/desktop/main/dockerCleanup.test.ts`, `tests/unit/desktop/main/ipc.test.ts`, `tests/unit/desktop/main/localHttpFetch.test.ts`, `tests/unit/desktop/main/sampleCleanup.test.ts`, `tests/unit/desktop/renderer/AuthPanel.test.ts`, `tests/unit/desktop/renderer/AutoTradingPanel.test.ts`, `tests/unit/desktop/renderer/DockerCleanupPanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/dockerCleanup.test.ts`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/api/test_docker_cleanup.py`, `tests/unit/roboframework/backtest/allocation_training_cases.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_policy_periods.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_backfill_check.py`, `tests/unit/roboframework/collector/test_backfill_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_catalog.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/experiments/test_runner.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_docker_cleanup.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/storage/test_backfill.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- setup.sh가 실험, 기록 폴더와 수집 사용자를 제안해 채운다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#1610-명령 ↔ src/roboframework/collector/backfill.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 36개

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## I54 `setup.sh --json`의 `data_dir`에 적을 줄을 문장이 아닌 따로 된 필드로 줄지 정하기. 데스크톱 앱의 첫 실행 화면(M4-T7)이 같은 채우기를 하려면 지금은 할 일 문장을 파싱해야 한다(E532). M4-T7 화면을 설계할 때 정한다

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: knowledge/semantic/design/Deploy.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- infra: `--json`에 채울 줄을 따로 된 필드로 더한다. 앱 화면은 그 뒤에 잇는다.

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Deploy.md 9절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/desktop/main/app.ts`, `src/desktop/main/contract.ts`, `src/desktop/main/engine.ts`, `src/desktop/main/ipc.ts`, `src/desktop/main/main.ts`, `src/desktop/main/preload.cts`, `src/desktop/main/sample.ts`, `src/desktop/main/sampleCleanup.ts`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/AuthPanel.vue`, `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/DockerCleanupPanel.vue`, `src/desktop/renderer/bridge.ts`, `src/desktop/renderer/dockerCleanup.ts`, `src/roboframework/api/app.py`, `src/roboframework/api/docker_cleanup.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/allocation_training.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/policy_periods.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/backfill.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/catalog.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/docker_cleanup.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/backfill.py`, `src/roboframework/storage/backfill_check.py`, `src/roboframework/storage/daily_bars.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/desktop/live/longRequest.live.ts`, `tests/unit/desktop/main/dockerCleanup.test.ts`, `tests/unit/desktop/main/ipc.test.ts`, `tests/unit/desktop/main/localHttpFetch.test.ts`, `tests/unit/desktop/main/sampleCleanup.test.ts`, `tests/unit/desktop/renderer/AuthPanel.test.ts`, `tests/unit/desktop/renderer/AutoTradingPanel.test.ts`, `tests/unit/desktop/renderer/DockerCleanupPanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/dockerCleanup.test.ts`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/api/test_docker_cleanup.py`, `tests/unit/roboframework/backtest/allocation_training_cases.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_policy_periods.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_backfill_check.py`, `tests/unit/roboframework/collector/test_backfill_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_catalog.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/experiments/test_runner.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_docker_cleanup.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/storage/test_backfill.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- setup.sh --json이 채울 줄을 따로 된 필드로 준다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#1610-명령 ↔ src/roboframework/collector/backfill.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 36개

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## I53 `Deploy.md` 9.4절의 동의 답("`y`나 `yes`만")을 `setup.sh`가 받는 대소문자(`Y`, `Yes`, `YES`도 받음)와 맞추기(E532)

- 시작일: 2026-12-25
- 완료일: 2026-12-25
- 근거 문서: knowledge/semantic/design/Deploy.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- infra: 문서의 동의 답을 스크립트와 맞춘다.

### 진행 기록
- 2026-12-25: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 문서와 사건 기록에 다 있다
- 2026-12-25: 완료 절차의 정본 병합: Deploy.md 9.4절

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\262\251\353\246\254\353\260\251\353\262\225\354\241\260\354\202\254.md"`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/index.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Desktop.md`, `knowledge/semantic/design/EngineApi.md`, `knowledge/semantic/design/Experiments.md`, `knowledge/semantic/design/Features.md`, `knowledge/semantic/design/Isolation.md`, `projinit.toml`, `src/desktop/main/app.ts`, `src/desktop/main/contract.ts`, `src/desktop/main/engine.ts`, `src/desktop/main/ipc.ts`, `src/desktop/main/main.ts`, `src/desktop/main/preload.cts`, `src/desktop/main/sample.ts`, `src/desktop/main/sampleCleanup.ts`, `src/desktop/renderer/App.vue`, `src/desktop/renderer/AuthPanel.vue`, `src/desktop/renderer/AutoTradingPanel.vue`, `src/desktop/renderer/DockerCleanupPanel.vue`, `src/desktop/renderer/bridge.ts`, `src/desktop/renderer/dockerCleanup.ts`, `src/roboframework/api/app.py`, `src/roboframework/api/docker_cleanup.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/allocation_training.py`, `src/roboframework/backtest/holdout.py`, `src/roboframework/backtest/market_data.py`, `src/roboframework/backtest/policy_periods.py`, `src/roboframework/backtest/runner.py`, `src/roboframework/backtest/stored_data.py`, `src/roboframework/collector/backfill.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/catalog.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/policy_test.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/summary.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/llm/__init__.py`, `src/roboframework/llm/budget.py`, `src/roboframework/llm/client.py`, `src/roboframework/llm/gemini.py`, `src/roboframework/llm/settings.py`, `src/roboframework/marketdata/http.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/services/docker_cleanup.py`, `src/roboframework/services/intraday_alerts.py`, `src/roboframework/storage/backfill.py`, `src/roboframework/storage/backfill_check.py`, `src/roboframework/storage/daily_bars.py`, `src/roboframework/storage/intraday_alerts.py`, `tests/unit/desktop/live/longRequest.live.ts`, `tests/unit/desktop/main/dockerCleanup.test.ts`, `tests/unit/desktop/main/ipc.test.ts`, `tests/unit/desktop/main/localHttpFetch.test.ts`, `tests/unit/desktop/main/sampleCleanup.test.ts`, `tests/unit/desktop/renderer/AuthPanel.test.ts`, `tests/unit/desktop/renderer/AutoTradingPanel.test.ts`, `tests/unit/desktop/renderer/DockerCleanupPanel.test.ts`, `tests/unit/desktop/renderer/KeysPanel.test.ts`, `tests/unit/desktop/renderer/dockerCleanup.test.ts`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/api/test_docker_cleanup.py`, `tests/unit/roboframework/backtest/allocation_training_cases.py`, `tests/unit/roboframework/backtest/test_delisting.py`, `tests/unit/roboframework/backtest/test_policy_periods.py`, `tests/unit/roboframework/backtest/test_stored_data.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_backfill_check.py`, `tests/unit/roboframework/collector/test_backfill_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_catalog.py`, `tests/unit/roboframework/experiments/test_policy_test.py`, `tests/unit/roboframework/experiments/test_runner.py`, `tests/unit/roboframework/experiments/test_targets.py`, `tests/unit/roboframework/llm/test_budget.py`, `tests/unit/roboframework/llm/test_client.py`, `tests/unit/roboframework/llm/test_gemini.py`, `tests/unit/roboframework/llm/test_settings.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_datagokr.py`, `tests/unit/roboframework/marketdata/test_http.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/notify/test_telegram.py`, `tests/unit/roboframework/services/test_docker_cleanup.py`, `tests/unit/roboframework/services/test_intraday_alerts.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/storage/test_backfill.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`

### 결과
- setup.sh와 문서의 동의 답이 같다
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#41-dailymarketdata ↔ src/roboframework/backtest/market_data.py#DailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#43-pastmarketdata ↔ src/roboframework/backtest/market_data.py#PastMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#44-storeddailymarketdata ↔ src/roboframework/backtest/stored_data.py#StoredDailyMarketData: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#52-run_backtest ↔ src/roboframework/backtest/runner.py#run_backtest: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#53-backtestresult ↔ src/roboframework/backtest/runner.py#BacktestResult: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매 ↔ src/roboframework/backtest/runner.py#run_tranches: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리 ↔ src/roboframework/backtest/allocation_training.py#train_allocation: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#71-시도-장부 ↔ src/roboframework/backtest/holdout.py#HoldoutLedger: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#LLMClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#4-llm-연결 ↔ src/roboframework/llm/client.py#Usage: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/http.py#urllib_http: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#612-http와-호출-간격 ↔ src/roboframework/marketdata/http.py#send_request: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#642-만들기 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#13-실시간-호가체결지수 ↔ src/roboframework/marketdata/kis_realtime.py#KisRealtimeClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#134-세션-나눠-쓰기 ↔ src/roboframework/collector/realtime.py#RealtimeSessions: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#136-수집기 ↔ src/roboframework/collector/realtime.py#RealtimeQuoteCollector: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#151-들어오는-것 ↔ src/roboframework/collector/intraday_watch.py#IntradayWatcher: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#152-규칙과-처음-값 ↔ src/roboframework/collector/intraday_watch.py#WatchRules: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#154-중복-막기 ↔ src/roboframework/storage/intraday_alerts.py#IntradayAlertLog: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Data.md#1610-명령 ↔ src/roboframework/collector/backfill.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 36개

### 검증
- projinit check 전체 통과(2026-12-25, infra의 I78 보고 때 작업 폴더)와 평가자의 수락 권고


## M3-T1 Supabase 회원 계정과 로그인

- 시작일: 2026-12-24
- 완료일: 2026-12-25
- 근거 문서: knowledge/semantic/Architecture.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- connectors: accounts/ 패키지의 Supabase 로그인·세션 연결(공개 키만, 서비스 키 없음)
- 이후: supabase/ 마이그레이션과 행 수준 보안(역할 범위 정한 뒤)

### 진행 기록
- 2026-12-24: 작업을 시작했다.
- 2026-12-24: 2026-12-24: connectors의 Supabase 로그인·세션 연결을 받아들였다(E929, E935, E936). 남은 것: 사용자의 Supabase 대시보드 설정과 실제 가입·로그인 확인, 표와 행 수준 보안 마이그레이션(supabase/).
- 2026-12-25: 2026-12-25: 실제 Supabase에서 가입·로그인·세션을 확인했다(E957). 이메일 확인은 끔(S53).
- 2026-12-25: 완료 절차의 `facts` 절차: S53
- 2026-12-25: 완료 절차의 정본 병합: Connectors.md 9절에 이미 반영함

### 결정 사항
- 없음

### 변경 파일
- `"reference/research/\352\260\225\355\231\224\355\225\231\354\212\265\354\232\264\354\232\251\352\270\260\354\244\200\352\260\222\354\241\260\354\202\254.md"`, `"reference/research/\354\247\200\354\210\230\354\230\210\354\270\241\353\252\250\353\215\270\352\262\200\355\206\240.md"`, `.env.example`, `deploy/compose.collection.yaml`, `deploy/compose.realtime.secrets.yaml`, `deploy/compose.realtime.yaml`, `deploy/compose.trading.allocation.yaml`, `deploy/compose.trading.yaml`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineTrading.md`, `knowledge/semantic/design/Experiments.md`, `projinit.toml`, `src/roboframework/accounts/__init__.py`, `src/roboframework/accounts/supabase.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/validation.py`, `src/roboframework/broker/__init__.py`, `src/roboframework/broker/client.py`, `src/roboframework/broker/kis.py`, `src/roboframework/collector/__init__.py`, `src/roboframework/collector/disclosures.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/live_allocation.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/marketdata/files.py`, `src/roboframework/marketdata/kis.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/notify/telegram.py`, `src/roboframework/services/cli.py`, `src/roboframework/services/collection.py`, `src/roboframework/services/collection_jobs.py`, `src/roboframework/services/collection_settings.py`, `src/roboframework/services/collection_status.py`, `src/roboframework/services/order_preview.py`, `src/roboframework/services/realtime.py`, `src/roboframework/services/runner.py`, `src/roboframework/services/targets.py`, `src/roboframework/services/trading.py`, `src/roboframework/storage/__init__.py`, `src/roboframework/storage/disclosures.py`, `src/roboframework/storage/intraday_alerts.py`, `src/roboframework/trading/accounts.py`, `src/roboframework/trading/cli.py`, `src/roboframework/trading/fills.py`, `src/roboframework/trading/history.py`, `src/roboframework/trading/journal.py`, `src/roboframework/trading/preview.py`, `src/roboframework/trading/runner.py`, `src/roboframework/trading/targets.py`, `supabase/README.md`, `supabase/migrations/20261225000000_trading_history.sql`, `tests/integration/test_compose.py`, `tests/integration/test_supabase_schema.py`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/backtest/test_allocation_run.py`, `tests/unit/roboframework/backtest/test_forward_predictions.py`, `tests/unit/roboframework/broker/test_client.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_disclosure_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_live_allocation.py`, `tests/unit/roboframework/marketdata/test_files.py`, `tests/unit/roboframework/marketdata/test_kis.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/services/test_cli.py`, `tests/unit/roboframework/services/test_collection_jobs.py`, `tests/unit/roboframework/services/test_collection_loop.py`, `tests/unit/roboframework/services/test_collection_settings.py`, `tests/unit/roboframework/services/test_order_preview.py`, `tests/unit/roboframework/services/test_realtime_service.py`, `tests/unit/roboframework/services/test_runner.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/services/test_targets_service.py`, `tests/unit/roboframework/services/test_trading_service.py`, `tests/unit/roboframework/storage/test_disclosures.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`, `tests/unit/roboframework/trading/conftest.py`, `tests/unit/roboframework/trading/test_fills.py`, `tests/unit/roboframework/trading/test_history.py`, `tests/unit/roboframework/trading/test_preview.py`

### 결과
- Supabase 이메일 가입과 로그인, 세션 파일을 만들었고 사용자가 실제 계정으로 로그인했다.
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#DecisionRecord: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#Snapshot: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerError: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#53-실전-계좌-보호 ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#53-실전-계좌-보호 ↔ tests/unit/roboframework/broker/test_client.py#test_live_account_blocked_by_default: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#55-한국투자증권-모의투자-계좌 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#552-모의만-부르기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/kis.py#KisMarketDataSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#131-설정 ↔ src/roboframework/services/trading.py#TradingServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#133-하루의-차례 ↔ src/roboframework/services/trading.py#TradingLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#134-상태-파일 ↔ src/roboframework/services/trading.py#TradingDayState: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#137-목표-서비스 ↔ src/roboframework/services/targets.py#TargetsLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#137-목표-서비스 ↔ src/roboframework/services/targets.py#TargetsServiceSettings: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/cli.py#install_stop_handlers: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/runner.py#run_service: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#CollectionJob: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#CollectionSettings.from_env: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#data_dir_from_env: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; … 외 20개

### 검증
- 실제 Supabase에서 가입·로그인·세션을 확인함(E957). 사용자의 로그인 뒤 서버가 세션을 받아들임


## M3-T11 종목 분석(M10)에 쓸 DART 공시를 공개 시각과 함께 미리 매일 쌓는 수집기

- 시작일: 2026-12-24
- 완료일: 2026-12-25
- 근거 문서: reference/research/Winnow12B검토.md
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- connectors: DART 오픈API 공시 목록 연결(시세 키와 따로, DART_API_KEY)
- data: 공시 목록 저장소와 매일 수집(공개 시각 보존)
- infra: 수집 서비스의 저녁 단계에 붙이기

### 진행 기록
- 2026-12-24: 작업을 시작했다.
- 2026-12-25: 완료 절차의 `facts` 절차: 올리지 않음: 새 결정은 E941과 기존 항목에 있다
- 2026-12-25: 완료 절차의 정본 병합: Data.md, Connectors.md, Deploy.md에 이미 반영함

### 결정 사항
- 없음

### 변경 파일
- `"reference/api/dart/\352\263\265\354\213\234\352\262\200\354\203\211\352\263\274\352\263\240\354\234\240\353\262\210\355\230\270.md"`, `"reference/research/\352\260\225\355\231\224\355\225\231\354\212\265\354\232\264\354\232\251\352\270\260\354\244\200\352\260\222\354\241\260\354\202\254.md"`, `"reference/research/\354\247\200\354\210\230\354\230\210\354\270\241\353\252\250\353\215\270\352\262\200\355\206\240.md"`, `.env.example`, `deploy/compose.collection.secrets.yaml`, `deploy/compose.collection.telegram.yaml`, `deploy/compose.collection.yaml`, `deploy/compose.realtime.secrets.yaml`, `deploy/compose.realtime.yaml`, `deploy/compose.trading.allocation.yaml`, `deploy/compose.trading.secrets.yaml`, `deploy/compose.trading.yaml`, `deploy/market-days-kr.json`, `deploy/setup.sh`, `knowledge/episodic/Board.md`, `knowledge/prospective/ReviewQueue.md`, `knowledge/semantic/Reference.md`, `knowledge/semantic/design/Backtest.md`, `knowledge/semantic/design/Connectors.md`, `knowledge/semantic/design/Data.md`, `knowledge/semantic/design/Deploy.md`, `knowledge/semantic/design/Engine.md`, `knowledge/semantic/design/EngineTrading.md`, `knowledge/semantic/design/Experiments.md`, `projinit.toml`, `src/roboframework/accounts/__init__.py`, `src/roboframework/accounts/supabase.py`, `src/roboframework/backtest/__init__.py`, `src/roboframework/backtest/allocation_run.py`, `src/roboframework/backtest/validation.py`, `src/roboframework/broker/__init__.py`, `src/roboframework/broker/client.py`, `src/roboframework/broker/kis.py`, `src/roboframework/collector/__init__.py`, `src/roboframework/collector/disclosures.py`, `src/roboframework/collector/intraday_watch.py`, `src/roboframework/collector/realtime.py`, `src/roboframework/experiments/cli.py`, `src/roboframework/experiments/journal.py`, `src/roboframework/experiments/live_allocation.py`, `src/roboframework/experiments/runner.py`, `src/roboframework/experiments/targets.py`, `src/roboframework/marketdata/dart.py`, `src/roboframework/marketdata/files.py`, `src/roboframework/marketdata/kis.py`, `src/roboframework/marketdata/kis_realtime.py`, `src/roboframework/notify/telegram.py`, `src/roboframework/services/cli.py`, `src/roboframework/services/collection.py`, `src/roboframework/services/collection_jobs.py`, `src/roboframework/services/collection_settings.py`, `src/roboframework/services/collection_status.py`, `src/roboframework/services/commands.py`, `src/roboframework/services/disk_watch.py`, `src/roboframework/services/market_days.py`, `src/roboframework/services/order_preview.py`, `src/roboframework/services/realtime.py`, `src/roboframework/services/runner.py`, `src/roboframework/services/secret_split.py`, `src/roboframework/services/targets.py`, `src/roboframework/services/telegram_folder.py`, `src/roboframework/services/telegram_service.py`, `src/roboframework/services/trading.py`, `src/roboframework/storage/__init__.py`, `src/roboframework/storage/disclosures.py`, `src/roboframework/storage/intraday_alerts.py`, `src/roboframework/trading/accounts.py`, `src/roboframework/trading/cli.py`, `src/roboframework/trading/fills.py`, `src/roboframework/trading/history.py`, `src/roboframework/trading/journal.py`, `src/roboframework/trading/preview.py`, `src/roboframework/trading/runner.py`, `src/roboframework/trading/targets.py`, `supabase/README.md`, `supabase/migrations/20261225000000_trading_history.sql`, `tests/integration/test_compose.py`, `tests/integration/test_supabase_schema.py`, `tests/unit/roboframework/accounts/test_supabase.py`, `tests/unit/roboframework/backtest/test_allocation_run.py`, `tests/unit/roboframework/backtest/test_forward_predictions.py`, `tests/unit/roboframework/broker/test_client.py`, `tests/unit/roboframework/broker/test_kis.py`, `tests/unit/roboframework/collector/test_disclosure_collector.py`, `tests/unit/roboframework/collector/test_intraday_watch.py`, `tests/unit/roboframework/collector/test_realtime_collector.py`, `tests/unit/roboframework/experiments/test_live_allocation.py`, `tests/unit/roboframework/marketdata/test_dart.py`, `tests/unit/roboframework/marketdata/test_files.py`, `tests/unit/roboframework/marketdata/test_kis.py`, `tests/unit/roboframework/marketdata/test_kis_realtime.py`, `tests/unit/roboframework/services/test_cli.py`, `tests/unit/roboframework/services/test_collection_jobs.py`, `tests/unit/roboframework/services/test_collection_loop.py`, `tests/unit/roboframework/services/test_collection_settings.py`, `tests/unit/roboframework/services/test_commands.py`, `tests/unit/roboframework/services/test_disk_watch.py`, `tests/unit/roboframework/services/test_market_days.py`, `tests/unit/roboframework/services/test_order_preview.py`, `tests/unit/roboframework/services/test_realtime_service.py`, `tests/unit/roboframework/services/test_runner.py`, `tests/unit/roboframework/services/test_secret_split.py`, `tests/unit/roboframework/services/test_setup_script.py`, `tests/unit/roboframework/services/test_targets_service.py`, `tests/unit/roboframework/services/test_telegram_service.py`, `tests/unit/roboframework/services/test_trading_service.py`, `tests/unit/roboframework/storage/test_disclosures.py`, `tests/unit/roboframework/storage/test_intraday_alerts.py`, `tests/unit/roboframework/trading/conftest.py`, `tests/unit/roboframework/trading/test_fills.py`, `tests/unit/roboframework/trading/test_history.py`, `tests/unit/roboframework/trading/test_preview.py`

### 결과
- DART 공시 목록을 접수일별로 모으는 수집기가 날마다 06:00에 돈다. 2020-01-02부터 2026-12-24까지 2,549일을 모두 받았고 공시 1,677,040건이며 빠진 거래일이 없다.
- 다시 볼 문서 절: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#DecisionRecord: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기 ↔ src/roboframework/backtest/allocation_run.py#Snapshot: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#52-brokerclient ↔ src/roboframework/broker/client.py#BrokerError: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#53-실전-계좌-보호 ↔ src/roboframework/broker/client.py#BrokerClient: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#53-실전-계좌-보호 ↔ tests/unit/roboframework/broker/test_client.py#test_live_account_blocked_by_default: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#55-한국투자증권-모의투자-계좌 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#551-만들기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#552-모의만-부르기 ↔ src/roboframework/broker/kis.py#KisPaperBroker: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Connectors.md#611-만들기 ↔ src/roboframework/marketdata/kis.py#KisMarketDataSource: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/cli.py#install_stop_handlers: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/cli.py#main: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#6-명령줄 ↔ src/roboframework/services/runner.py#run_service: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#CollectionJob: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#CollectionSettings.from_env: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#81-설정 ↔ src/roboframework/services/collection_settings.py#data_dir_from_env: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#82-때 ↔ src/roboframework/services/collection.py#latest_slot: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#83-수집-하나의-실행 ↔ src/roboframework/services/collection.py#BreakPoint: 문서 절이 바뀌었다. 구현이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#83-수집-하나의-실행 ↔ src/roboframework/services/collection_jobs.py#build_jobs: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; knowledge/semantic/design/Deploy.md#84-순서와-실패 ↔ src/roboframework/services/collection.py#CollectionLoop: 심볼이 바뀌었다. 문서 절이 아직 맞는지 다시 본다; … 외 16개

### 검증
- 리드가 저장된 파일과 날짜 기록을 대조함(빠진 날 0). 각 구현의 테스트와 전체 검사는 받아들일 때 통과함(E942, E946)


## M3-T2 증권사·데이터·LLM 키를 사용자 컴퓨터에 암호화해 보관

- 시작일: 2026-12-24
- 완료일: 2026-12-24
- 근거 문서: [시스템 구조](../semantic/Architecture.md) 4절·9절, [제품 비전](../semantic/ProductVision.md)
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 지금 `.env`에 평문으로 둔 키(한국투자증권 실전·모의, 공공데이터포털, Gemini, 텔레그램 등)를 사용자 컴퓨터에 암호화해 두고, 엔진과 서비스(Docker 포함)가 화면 없이도 다시 켜질 때 읽을 수 있게 한다. 암호화 열쇠를 어디에 두는지(Architecture.md 9절의 미결정)는 engine이 선택지를 조사해 추천과 함께 올리고 잠정안으로 만든다.
- `.env`에서 옮기는 명령과, 키 값을 화면·로그에 내지 않는 규칙을 둔다.

### 진행 기록
- 2026-12-24: engine에 맡겼다(E833).
- 2026-12-24: `roboframework.secrets`를 받아들였다(E834, E837, E839). 사용자가 열쇠 파일 방식을 정했고(E838, S45) 서비스가 저장소를 읽게 하는 일을 infra에 맡겼다.

### 결정 사항
- 없음
- 열쇠 파일 방식과 옮기는 순서는 사용자가 정했다(E838, S45). 세부는 R55.

### 변경 파일
- 없음
- `knowledge/semantic/design/EngineSecrets.md`, `Engine.md`, `Deploy.md`, `pyproject.toml`, `uv.lock`
- `src/roboframework/secrets/`, `src/roboframework/services/collection_settings.py`, `deploy/compose.collection.yaml`, `deploy/compose.collection.secrets.yaml`, `deploy/setup.sh`
- 테스트 `tests/unit/roboframework/secrets/`, `services/`의 conftest·test_collection_settings·test_setup_script, `tests/integration/test_compose.py`
- 2026-12-24: infra 후속을 받아들이고(E844~E846) 키 9개를 저장소로 옮겼으며(E848), 사용자가 `.env`의 키 줄을 지운 뒤 서비스가 저장소로 도는 것을 확인했다(E852).

### 결과
- 키 암호화 보관 `roboframework.secrets`(열쇠 파일과 AES-256-GCM 저장 파일, `get_secret`, `set|list|delete|import-env`)를 만들고, 수집 서비스가 저장소를 읽게 했다. `.env`에는 이제 키가 없다.

### 검증
- 평가자가 두 번 수락 권고했다(E837, E845). 수집 컨테이너가 환경 변수 없이 저장소로 설정을 읽고, 모의 계좌 확인 명령이 저장소의 키로 돈다(E852).


## M3-T4 주문 구성 요소와 재시작 때 잔고·미체결 주문 맞추기

- 시작일: 2026-12-24
- 완료일: 2026-12-24
- 근거 문서: [연결 설계](../semantic/design/Connectors.md) 5절, [위험 관리 설계](../semantic/design/EngineRisk.md), [자금 배분 설계](../semantic/design/Allocation.md)
- 참고 자료: `reference/api/kis/API목록.csv`, `reference/api/kis/호출유량안내.md`
- 관련 이슈: 없음

### 계획
- connectors가 한국투자증권 모의투자 `BrokerClient` 구현(모의 주소와 `VTTC…` 거래 코드만, 실전 주소로는 주문할 수 없게)을 만들고, engine이 주문 구성 요소(목표 비중 → 자금 배분 → 위험 관리 → 주문, 주문 기록, 재시작 때 `snapshot()`으로 맞춰 보기)를 만든다. 둘의 계약은 기존 `BrokerClient`다.
- 실제 모의투자 호출 확인은 작업자가 `.env`를 읽지 못하므로 리드가 한다(S43: 모의투자 키로만).

### 진행 기록
- 2026-12-24: connectors와 engine에 맡겼다(E835).

### 결정 사항
- 없음
- 주문 처리 규칙과 모의 계좌 금액 한도는 사용자가 정했다(E850, S46). 세부는 R57.

### 변경 파일
- 없음
- `knowledge/semantic/design/EngineTrading.md`, `Engine.md`, `Connectors.md`
- `src/roboframework/trading/`(records, journal, reconcile, runner), `src/roboframework/broker/kis.py`, `src/roboframework/marketdata/kis.py`, `marketdata/http.py`
- 테스트 `tests/unit/roboframework/trading/`, `broker/test_kis.py`와 fixtures, `marketdata/test_kis.py`, `test_http.py`
- 2026-12-24: 두 쪽을 받아들였다(E843, E847, E849~E851). 리드가 조회 전용 확인 명령으로 모의 계좌를 불러 PAPER, 현금 10,000,000원을 받았다(E848).

### 결과
- 주문 구성 요소 `roboframework.trading`(맞춰 보기 → 자금 배분 → 위험 관리 → 주문, 덧붙이는 주문 기록, 회차 멱등, `adopt`와 입출금 기록)과 한국투자증권 모의투자 `KisPaperBroker`(모의 주소와 `VTTC` 코드만)를 만들었다.

### 검증
- 평가자가 수락 권고했다(E849). marketdata·broker·trading·risk 테스트 701개, 전체 `projinit check` 통과. 실제 모의 계좌 조회 성공(E848). 주문·취소의 실제 응답은 M3-T5의 첫 모의 매매에서 확인한다.


## M3-T7 한국투자증권의 수수료·세금 기준을 자금 배분의 비용 모델에 정확히 적용

- 시작일: 2026-12-23
- 완료일: 2026-12-24
- 근거 문서: [자금 배분 설계](../semantic/design/Allocation.md) 3절
- 참고 자료: 없음
- 관련 이슈: 없음

### 계획
- 한국투자증권 국내 주식의 매매 수수료(온라인·API 기준, 유관기관 제비용 포함)와 증권거래세·농어촌특별세(시장별, 시행 연도별)를 조사해 출처와 함께 적고, `CostModel` 구현으로 넣는다. 모의투자 계좌의 수수료 기준도 확인한다.
- 백테스트와 실험의 연구 설정 비용(지금은 `buy_fee_rate` 등 비율)과의 관계를 정한다. 연구 설정을 바꾸면 판이 바뀌므로 바꿀지는 잠정으로 정해 검토 목록에 올린다.

### 진행 기록
- 2026-12-23: backtest에 맡겼다(E826).
- 2026-12-23: `KisCostModel`을 받아들였고(E828, E829, E832), 사용자가 연구 설정을 지금 바꾸기로 해(E830) 연구 설정에 넣는 일을 다시 맡겼다.

### 결정 사항
- 없음
- 연구 설정을 지금 한국투자증권 기준으로 바꾼다(사용자, E830). 세부는 R54, R56.

### 변경 파일
- 없음
- `knowledge/semantic/design/Allocation.md`, `Backtest.md`, `Experiments.md`
- `src/roboframework/allocation/kis_costs.py`, `costs.py`, `__init__.py`, `src/roboframework/backtest/research.py`, `runner.py`, `allocation_run.py`
- 테스트 `test_kis_costs.py`, `test_costs.py`, `test_research.py`, `test_runner.py`, `test_allocation_run.py`
- 2026-12-24: 후속을 수락하고 연구 설정 v5를 만들었다(E840~E842).

### 결과
- 한국투자증권 비용 모델 `KisCostModel`(뱅키스 수수료, 매도 거래세·농특세를 시장과 시행 기간별로, 원 미만 버림, ETF 매도세 0)을 만들고 출처를 Allocation.md 3.5에 적었다.
- 연구 설정에 비용 모델 종류(`"rate"`, `"kis"`)를 두고 백테스트가 거래일마다 그날 세율을 쓰게 했다. 연구 설정 v5부터 `"kis"`로 평가한다.

### 검증
- 평가자가 두 번 수락 권고했다(E829, E841). `"rate"` 결과가 바뀌기 전과 비트까지 같음을 테스트가 지킨다. backtest·experiments·allocation 테스트 785개 통과.


## M3-T3 에이전트 밖의 손실 한도, 주문 한도, 긴급 정지

- 시작일: 2026-12-23
- 완료일: 2026-12-23
- 근거 문서: [시스템 구조](../semantic/Architecture.md), [연결 설계](../semantic/design/Connectors.md) 5절, [제품 비전](../semantic/ProductVision.md)
- 참고 자료: `reference/api/kis/호출유량안내.md`
- 관련 이슈: 없음

### 계획
- 주문이 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐를 때의 위험 관리 단계를 만든다. 모델·에이전트·LLM이 고칠 수 없는 곳(사용자 설정 파일과 코드)에 손실 한도(하루·누적), 주문 한도(주문 하나·하루 금액, 종목 비중, 주문 수), 긴급 정지(파일이나 명령으로 켜면 새 주문을 모두 막음)를 둔다.
- 먼저 engine이 설계 문서(`EngineRisk.md`)를 쓰고 `src/roboframework/risk/`에 만든다. 주문 구성 요소(M3-T4)가 이것을 부른다. 한도의 기본값은 잠정으로 정해 검토 목록에 올린다.

### 진행 기록
- 2026-12-23: engine에 맡겼다(E826).
- 2026-12-23: 보고(E827), 평가 수락 권고(E829), 사용자가 기본값을 확정했다(E830).

### 결정 사항
- 없음
- 한도 기본값과 동작은 사용자가 확정했다(E830, S44). 설정을 주문 컨테이너에 붙이는 방법과 기준 평가액은 M3-T4가 정한다.

### 변경 파일
- 없음
- `knowledge/semantic/design/EngineRisk.md`, `knowledge/semantic/design/Engine.md`
- `src/roboframework/risk/`(`__init__.py`, `__main__.py`, `limits.py`, `review.py`, `emergency.py`, `gate.py`, `cli.py`)
- `tests/unit/roboframework/risk/`(test_limits, test_review, test_emergency, test_gate, test_cli)

### 결과
- 주문 앞의 위험 관리 단계 `roboframework.risk`를 만들었다. `review_orders`(순수 함수)가 한도 7종과 늘 거부하는 4가지(통화 다름, 최근가 없음, 현금 초과 매수, 보유 초과 매도)로 주문마다 통과·거부와 이유를 낸다. `RiskGate`는 판정마다 설정을 다시 읽고 거부를 로그에 남긴다.
- 긴급 정지는 정지 파일로 켜지고 `python -m roboframework.risk halt|resume|status`로 다룬다. 설정이 없거나 망가지면 모든 주문을 거부한다.

### 검증
- 평가자가 수락 권고했다(E829). risk 테스트 83개, 전체 `projinit check` 통과. NaN·Infinity 설정 거부, models·llm·네트워크 라이브러리를 가져오지 않음을 평가자가 확인했다.
