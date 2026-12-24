# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T5 → engine
- 목표: 주문 구성 요소를 사람과 서비스가 부를 수 있게 명령을 붙이고, 한 계좌의 파일 경로를 하나로 맞춘다.
- 범위: engine의 쓰는 곳 안에서 `EngineTrading.md`를 먼저 고치고 `src/roboframework/trading/`(예: `cli.py`, `__main__.py`)와 테스트를 고친다. `broker/kis.py`(connectors 것)는 읽어서 쓰기만 한다.
- 완료 조건: (1) `python -m roboframework.trading` 명령: `adopt`(지금 계좌를 받아들임, 기준 평가액 출력), `transfer --amount ±N --note`(입출금 기록), `run --targets <목표 파일> [--dry-run]`(하루 회차, dry-run은 위험 관리 판정까지만 하고 주문하지 않음), `status`(마지막 회차, 기준·하루 시작 평가액, 멈춤 이유). 결과는 사람이 읽을 수 있게, 종료 코드로 멈춤·거부·성공을 구분한다. (2) 계좌 하나의 폴더 하나(예: `ROBOFRAMEWORK_TRADING_DIR`) 안에 주문 기록, `KisPaperBroker`의 토큰 파일과 증권사 쪽 주문 기록을 두는 경로 계약(평가자 지적: 두 기록의 경로를 계좌마다 하나로). 위험 관리 설정은 `ROBOFRAMEWORK_RISK_SETTINGS`(읽기 전용). (3) 증권사는 `KisPaperBroker.from_env`(키는 `get_secret`), 비용은 `KisCostModel.bankis`, 종목 시장·ETF는 저장 일봉의 정보로. (4) 멈춤·거부·체결 결과를 다른 구성 요소(텔레그램 알림)가 읽을 수 있게 회차 결과를 정해진 모양(JSON)으로 남긴다. (5) 테스트는 가짜 증권사, 외부 API 없음. (6) `projinit check` 통과.
- 참고: S43, S44, S46, E853, EngineTrading.md, Connectors.md 5.5.
- 고칠 점: (반려 E859, 보고 충돌) `trading/targets.py`의 `load_targets`가 backtest의 목표 파일 `roboframework.daily-targets` v1(Experiments.md 5.6: `format`·`format_version` 확인, `target.weights[]`의 `symbol`·`asset_class`·`weight` 글, `target.cash` 글을 원화로, 기준 날은 `close_day`)을 읽게 한다. 형식·판이 틀리면 `TargetsError`. backtest가 만든 모양 그대로의 파일을 읽는 테스트를 더하고 EngineTrading.md 9.3을 고친다. 함께 `Engine.md` 3절 패키지 표에 `roboframework.notify`(텔레그램 봇, Connectors.md 8절, broker·risk·trading을 가져오지 않음)를 더한다.

### M3-T5 → data
- 목표: 사용자 결정(E858)대로 장 마감 뒤 저녁에 한국투자증권 시세 API(실전 키, 시세 조회만, S43)로 그날 전종목 원주가 일봉을 받아 원주가 저장소에 넣고, 다음 날 13시 뒤 공공데이터포털 원주가가 오면 그것으로 덮어 맞춘다. 그래서 장 시작 전에 어제 종가가 있다.
- 범위: data의 쓰는 곳 안에서 `Data.md`(9.2 원주가 등)를 먼저 고치고 `collector/`, `storage/`와 테스트를 고친다. 한국투자증권 시세 호출은 `marketdata/kis.py`(connectors 것)를 읽어서 쓴다. 새 조회가 필요하면 보고에 적는다(connectors에 맡긴다).
- 완료 조건: (1) 저녁(예: 18시 뒤) 수집 단계: 그날 종목 목록(종목 마스터)의 원주가 일봉(시가·고가·저가·종가·거래량, 상장주식수는 받을 수 있으면)을 받아 원주가 저장소에 "임시(출처 KIS)"로 쓴다. 호출 한도(실전 초당 한도, 호출유량안내.md) 안에서 전종목(약 2,700)을 받는 시간과 방법(종목별 기간 시세 또는 전종목 조회 API가 있으면 그것)을 조사해 문서에 적는다. (2) 다음 날 공공데이터포털 원주가가 오면 그날 행을 덮어쓰고 출처를 바꾼다. 두 값이 다르면 차이를 기록한다(얼마나 다른지 알기 위해). (3) 읽는 쪽(통계량, 백테스트, `experiments targets`)은 출처와 상관없이 그날 원주가를 읽는다. 수정주가·배율 계산이 임시 값을 어떻게 다루는지 정한다. (4) 수집 서비스가 이 단계를 돌리게 하는 설정(`ROBOFRAMEWORK_COLLECT`의 새 단계 이름 등)을 적는다(서비스 쪽 변경이 필요하면 보고에 적어 infra에 맡긴다). (5) 테스트(가짜 응답), 외부 API 없음. (6) `projinit check` 통과. 진짜 `private/`는 건드리지 않는다. 실제 호출 확인은 리드가 한다.
- 참고: E858, S43, Data.md 9.2, `reference/api/kis/`.

### M3-T10 → connectors
- 목표: 한국투자증권 실시간 웹소켓으로 국내 주식의 호가와 체결, 지수를 받는 연결을 만든다. 고도화(M10)에 쓸 호가를 지금부터 쌓고, M3-T9 장중 감시도 같은 연결을 쓴다.
- 범위: connectors의 쓰는 곳 안에서 `Connectors.md`에 새 절을 먼저 쓰고 `src/roboframework/marketdata/`(예: `kis_realtime.py`)와 테스트를 만든다. 저장소와 서비스는 다른 역할이 나중에 한다.
- 완료 조건: (1) 접속키 발급(`/oauth2/Approval`, 1초당 1건)과 웹소켓 접속, 등록·해제, PINGPONG 응답, 끊기면 다시 붙어 다시 등록. (2) 실시간 호가(KRX `H0STASP0`, 10단계 매도·매수 호가와 잔량, 총잔량, 시각)와 실시간 체결가(`H0STCNT0`), 국내 지수 실시간 체결(전체문서에서 TR을 찾아 적음)을 받아 정해진 값(시각은 서울 시간, 가격은 Decimal)으로 돌려준다. 여러 건이 한 메시지에 오는 경우와 암호화된 응답(체결통보)을 다루는 법을 문서대로 적고, 체결통보는 받지 않는다. (3) 앱키 하나에 한 세션, 등록 41건(호출유량안내.md)을 넘기지 않는다. 넘기려 하면 오류. (4) 실전 키로는 시세 등록만 한다(S43). 모의 키로도 시세를 받을 수 있게 주소(실전 `ops.koreainvestment.com:21000`, 모의 `:31000`)를 골라 쓰되, 주문·체결통보 TR은 어느 쪽에도 없다. (5) 키는 `get_secret`, 접속키와 키는 로그·예외·repr에 내지 않는다. (6) 테스트는 가짜 웹소켓, 외부 API 없음. 리드가 돌릴 시험 명령(예: 종목 하나를 30초 받아 찍기)을 둔다. 새 의존성이 필요하면 이유를 보고에 적는다. (7) `projinit check` 통과.
- 참고: E862, E863, S43, R59, Connectors.md 5절(KisSession), 8절(텔레그램의 비밀 가리기).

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
