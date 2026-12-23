# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T5 → backtest
- 목표: 모의 매매 서비스가 매일 장 시작 전에 부를 "그날의 목표 비중"을 낸다.
- 범위: backtest의 쓰는 곳 안에서 `Experiments.md`(또는 새 절)를 먼저 고치고 `experiments/`(필요하면 `backtest/`)와 테스트를 고친다.
- 완료 조건: (1) 시도를 고르는 법: 기본은 지금 연구 설정(v5) 순위의 1위 시도, 또는 사용자가 번호로 고른 시도. 홀드아웃을 열지 않는다. (2) 그 시도의 설정으로 모델을 오늘까지의 자료로 다시 학습하거나(학습 구간을 오늘 쪽으로 민다) 저장된 모델을 쓰는 법을 정하고, 어제 장 마감까지의 시세만으로 오늘의 예측과 목표 비중(종목별 비중, 현금 포함, 합 1 이하)을 낸다. 미래 정보가 들지 않음을 테스트로 지킨다. (3) 결과 파일(날짜, 시도 번호, 연구 설정 id, 목표 비중, 예측, 만든 시각)을 정해진 폴더에 쓰고, 같은 날 다시 부르면 같은 결과를 낸다. 명령 예: `python -m roboframework.experiments targets --date YYYY-MM-DD [--attempt N]`. (4) 시세가 그날 갱신되지 않았거나(수집 실패) 시도를 다시 돌릴 수 없으면 목표를 내지 않고 이유를 담은 종료 코드로 끝난다(주문하지 않는 쪽). (5) 테스트(가짜 시세), 외부 API 없음. (6) `projinit check` 통과. 진짜 `private/`는 건드리지 않는다.
- 참고: S42, E853, Experiments.md, Backtest.md.

### M3-T5 → engine
- 목표: 주문 구성 요소를 사람과 서비스가 부를 수 있게 명령을 붙이고, 한 계좌의 파일 경로를 하나로 맞춘다.
- 범위: engine의 쓰는 곳 안에서 `EngineTrading.md`를 먼저 고치고 `src/roboframework/trading/`(예: `cli.py`, `__main__.py`)와 테스트를 고친다. `broker/kis.py`(connectors 것)는 읽어서 쓰기만 한다.
- 완료 조건: (1) `python -m roboframework.trading` 명령: `adopt`(지금 계좌를 받아들임, 기준 평가액 출력), `transfer --amount ±N --note`(입출금 기록), `run --targets <목표 파일> [--dry-run]`(하루 회차, dry-run은 위험 관리 판정까지만 하고 주문하지 않음), `status`(마지막 회차, 기준·하루 시작 평가액, 멈춤 이유). 결과는 사람이 읽을 수 있게, 종료 코드로 멈춤·거부·성공을 구분한다. (2) 계좌 하나의 폴더 하나(예: `ROBOFRAMEWORK_TRADING_DIR`) 안에 주문 기록, `KisPaperBroker`의 토큰 파일과 증권사 쪽 주문 기록을 두는 경로 계약(평가자 지적: 두 기록의 경로를 계좌마다 하나로). 위험 관리 설정은 `ROBOFRAMEWORK_RISK_SETTINGS`(읽기 전용). (3) 증권사는 `KisPaperBroker.from_env`(키는 `get_secret`), 비용은 `KisCostModel.bankis`, 종목 시장·ETF는 저장 일봉의 정보로. (4) 멈춤·거부·체결 결과를 다른 구성 요소(텔레그램 알림)가 읽을 수 있게 회차 결과를 정해진 모양(JSON)으로 남긴다. (5) 테스트는 가짜 증권사, 외부 API 없음. (6) `projinit check` 통과.
- 참고: S43, S44, S46, E853, EngineTrading.md, Connectors.md 5.5.

### M3-T8 → connectors
- 목표: 텔레그램 봇 연결을 만든다. 알림 보내기와 명령 받기를 한 봇으로 한다.
- 범위: connectors의 쓰는 곳 안에서 `Connectors.md`에 새 절을 먼저 쓰고 `src/roboframework/notify/`(예: `telegram.py`)와 `tests/unit/roboframework/notify/`를 만든다. 봇을 돌리는 서비스는 infra가 나중에 만든다.
- 완료 조건: (1) 보내기: 글(긴 글 나누기, Markdown 이스케이프), 승인·거절 버튼이 달린 확인 요청(콜백 데이터에 요청 id), 보낸 메시지 고치기. (2) 받기: 긴 폴링(`getUpdates`, offset 저장)으로 명령(`/status`, `/halt`, `/resume`, `/help`)과 버튼 응답을 받아 정해진 모양으로 돌려준다. `TELEGRAM_CHAT_ID`가 아닌 대화에서 온 것은 버리고 기록만 한다. (3) 봇은 명령을 해석해 돌려줄 뿐이고 주문·한도를 직접 바꾸지 않는다. 확인 요청에는 만료 시각을 두고, 만료 뒤의 응답은 거절로 본다. (4) 토큰은 `get_secret("TELEGRAM_BOT_TOKEN")`, 대화 id는 환경 변수 `TELEGRAM_CHAT_ID`. 토큰은 로그·예외·repr에 내지 않는다(주소에 토큰이 들어가므로 HTTP 오류 메시지도 가린다). 호출 한도와 다시 보내기. (5) 테스트는 가짜 HTTP, 외부 API 없음. 리드가 돌릴 시험 명령(예: `python -m roboframework.notify.telegram send-test`)을 둔다. (6) `projinit check` 통과.
- 참고: E836, E853, 사용자 대화(봇은 알림과 확인 요청을 함께, 한도 변경·실전 켜기 불가, 승인 만료면 주문하지 않음).

## 공유 요약

### 실험 시간 재기(3차)
- 근거: M2-T12, E643. 2단계 뒤 같은 실험: 시세 읽기 130초, 워크포워드 818초(1차 1,756초, 2차 1,027초).
- 누적: `features/selected.py:31` 299초, `backtest/history.py:45 series` 287초, `features/series.py:123 _from_aligned` 198초, `formula_values.py:31 value` 166초, `backtest/stored_data.py:107 quotes` 155초.
- 자기 시간: `formula_values.py:35 _at` 52초, `features/series.py:141 <genexpr>` 43초(6.6억 번), `features/series.py:81 _from_window` 38초, `features/series.py:114 <genexpr>` 34초(3억 번), `features/series.py:140 pick` 32초(2,000만 번), `features/series.py:111 <genexpr>` 24초(3억 번).

### 실험 시간 재기(2차)
- 근거: M2-T12, E626. Rust 1단계 뒤 같은 실험을 다시 쟀다. 시세 읽기 130초, 워크포워드 1,027초(전 1,756초).
- 누적: `features/selected.py:31 compute_selected_features` 588초, `features/series.py:224 align_all` 208초, `features/series.py:151 __init__`(AlignedSeries) 206초, `backtest/history.py:45 series` 185초, `features/history.py:137 evaluate`/`formula_values.py:31 value` 175초, `backtest/stored_data.py:107 quotes` 154초.
- 자기 시간: `features/series.py:151 __init__` 78초(198만 번), `features/history.py:30 __init__` 62초(196만 번), `formula_values.py:35 _at` 54초, `features/series.py:67 _from_window` 38초(400만 번), `isinstance` 38초(7.2억 번), `features/series.py:254 _require_day` 35초, `features/series.py:136 position` 34초, `formula_values.py:77 _over_period` 34초, `features/series.py:178 return_between` 28초, `market.py:238 __post_init__` 26초(1,015만 번).

### 실험 시간 재기
- 근거: M2-T12. 리드가 `h5_linear`(설정 v3)를 실제 시세로 cProfile하며 돌렸다. 시세 읽기 137초, 워크포워드 1,756초.
- 자기 시간이 큰 함수: `backtest/history.py:96 pick` 161초(813만 번), `features/series.py:206 _to_positive_float` 156초(6.5억 번), `market.py:13 require_decimal` 133초(7억 번), `features/series.py:213 _require_day` 72초(5.5억 번), `features/series.py:110 __init__` 72초, `features/series.py:32 __init__` 58초(400만 번, 누적 680초), `features/history.py:30 __init__` 57초.
- 누적: `backtest/history.py:88 series` 900초(449만 번), `features/series.py:202 _to_floats` 468초, 비교 기준 전략 `references.py:170 _least_volatile` 697초와 `comparison.py:131 choose_largest` 365초가 날마다 시세 묶음을 다시 만든다. 통계량 계산 `features/selected.py:31` 553초, `formula_values.py` 약 167초, 시세 읽기 `stored_data.py:107 quotes` 153초.
