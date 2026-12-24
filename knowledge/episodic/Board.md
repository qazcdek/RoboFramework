# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T5 → infra
- 목표: 저녁 수집 단계를 수집 서비스에 붙이고, 매일 모의 매매와 텔레그램 봇을 컨테이너 서비스로 돌린다(S48, S49, S50).
- 범위: infra의 쓰는 곳 안에서 `Deploy.md`를 먼저 고치고 `src/roboframework/services/`, `deploy/`, 테스트를 고친다. trading·experiments·notify·collector는 부르기만 한다.
- 완료 조건: (1) 수집 서비스: 새 단계 `daily_raw_kis`(`DailyBarCollector.collect_provisional_raw()`, 하루 한 번 20:30 뒤)와 그 뒤 수정주가 단계를 돌려 다음 날 아침 목표 만들기가 `MissingMarketDataError` 없이 돈다(평가자 지적). `ROBOFRAMEWORK_COLLECT` 기본값과 문서. (2) 매매 서비스(새 역할 또는 새 compose): 거래일마다 07:30 `python -m roboframework.experiments targets --date <오늘>`(실패하면 그날 멈추고 알림), 08:00 텔레그램 확인 요청(주문 목록은 `trading run --dry-run`의 판정으로, 처음 3거래일만, 만료 09:00), 09:01 `trading run --targets <파일>`(승인이 필요한 날은 승인됐을 때만). 휴장일(주말, 연말 휴장 등)에는 돌지 않는다. 결과(`last_result.json`)를 텔레그램으로 알린다(체결·거부·멈춤·오류). 승인이 필요한 거래일 수는 설정값(기본 3)이고 지난 승인 기록으로 센다. (3) 텔레그램 봇: 한 프로세스만 `poll`하고(같은 토큰 둘이면 409), `/status`는 `trading status`와 위험 관리 상태를, `/halt`·`/resume`은 위험 관리 긴급 정지 명령을 부른다. 봇은 한도를 바꾸거나 실전을 켤 수 없다. 등록된 대화만. 승인 버튼 응답을 매매 서비스에 넘기는 방법(파일 등)을 정한다. (4) 계좌 폴더(`ROBOFRAMEWORK_TRADING_DIR`), 위험 관리 설정(읽기 전용), 열쇠·저장소 파일을 컨테이너에 연결한다(수집 overlay와 같은 방식). 실전 주문 경로는 없다(S43). (5) 시각은 모두 한국 시각, 가짜 시계로 테스트, 외부 API 없음. (6) `projinit check`(v0.12.0) 통과. 실제로 띄우는 것과 첫 시험 회차는 리드가 한다.
- 참고: S43, S44, S46, S48, S49, S50, E858, E869, E872, E883, EngineTrading.md 9절, Connectors.md 8절, Data.md 9.6.
- 고칠 점: (E894, R61) (1) 휴장일 파일 형식에 늦게 여는 날을 더한다(예: `{"2027": {"holidays": [...], "late_open": {"2027-01-04": "10:00"}}}`). 그날은 승인 만료를 개장 시각, 주문을 개장 1분 뒤로 옮기고, 09:30 건너뛰기 기준도 개장 시각 + 30분으로 옮긴다. (2) 저장소에 잠정 파일(예: `deploy/market-days-kr.json`)을 둔다: 2026년 남은 휴장일 12-25, 12-31과 2027년 휴장일 01-01, 02-08, 02-09, 03-01, 05-03, 05-05, 05-13, 07-19, 08-16, 09-14, 09-15, 09-16, 10-04, 10-11, 12-27, 12-31, 늦은 개장 2027-01-04 10:00. 파일 안이나 Deploy.md에 '공식 발표 전 잠정, 확실하지 않은 날은 쉬는 쪽'과 출처(https://astro.kasi.re.kr/kor/life/post/calendarData?year=2027, https://biz.sbs.co.kr/amp/article/20000353397)를 적는다. 수능일 늦은 개장은 발표되면 더한다. (3) 위험 관리 설정 연결(`ROBOFRAMEWORK_RISK_DIR`+`ROBOFRAMEWORK_RISK_SETTINGS_NAME`, 긴급 정지 파일은 그 폴더 안)은 EngineTrading.md 7절의 계약과 맞는지 리드가 볼 것이다. 그대로 둔다.

### M3-T10 → data
- 목표: 한국투자증권 실시간 호가·체결·지수를 장중에 받아 하루 파일로 쌓는 저장소와 수집기를 만든다(고도화 M10을 위해 지금부터 쌓기, E862).
- 범위: data의 쓰는 곳 안에서 `Data.md`에 새 절을 먼저 쓰고 `storage/`, `collector/`와 테스트를 만든다. 연결은 `marketdata/kis_realtime.py`(connectors 것)를 부르기만 한다. 서비스는 infra가 뒤에 붙인다.
- 완료 조건: (1) 저장 형식: 날짜·종목별로 받은 그대로(10단계 호가와 잔량, 체결, 지수)를 Parquet로, 장중에 일정 간격으로 덧붙여도 깨지지 않게(예: 몇 분마다 조각 파일, 장 뒤 하루 파일로 합침). 하루 용량 어림을 문서에 적는다. (2) 종목 고르기(R59 잠정안): 실전 앱키 세션과 모의 앱키 세션 각 41건. 보유 종목, KOSPI·KOSPI200 지수, 그날 목표 종목을 먼저, 남는 자리는 전날 거래대금 상위로 채운다. 고른 목록과 이유를 그날 기록에 남긴다. 실전 키 세션은 장중 감시(M3-T9)와 나눠 써야 하므로 한 프로세스가 두 세션을 맡고 구독을 나눠 줄 수 있는 모양으로 한다. (3) 장 시작 전 붙고 장 뒤(15:40) 끊는다. 끊김·다시 붙기 동안 빠진 구간을 기록한다. (4) 테스트는 가짜 연결, 외부 API 없음. (5) `projinit check`(v0.12.0) 통과.
- 참고: E862, E863, E870, R59, S48, Connectors.md 6.4, Data.md.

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
