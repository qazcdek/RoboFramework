# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M3-T3 → engine
- 목표: 모델·에이전트·LLM 밖에서 주문을 막는 위험 관리 단계(손실 한도, 주문 한도, 긴급 정지)를 만든다. 주문은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐른다(Connectors.md 5절). 주문 구성 요소(M3-T4)가 이것을 부르게 된다.
- 범위: engine의 쓰는 곳 안에서 새 설계 문서 `knowledge/semantic/design/EngineRisk.md`를 먼저 쓰고 `src/roboframework/risk/`와 `tests/unit/roboframework/risk/`를 만든다. 증권사 연결 타입(`roboframework.broker`의 주문·계좌 타입, `market.py`)은 읽어서 쓰기만 한다.
- 완료 조건: (1) 설계 문서에 한도의 종류와 뜻(하루 손실·누적 손실 한도, 주문 하나·하루 주문 금액, 한 종목 비중, 하루 주문 수, 가격이 최근가에서 크게 벗어난 주문 막기), 한도를 어디에 두는지(사용자 설정 파일, 모델·에이전트가 고칠 수 없음), 판정 결과(통과·거부와 이유), 긴급 정지(켜는 법·끄는 법, 켜져 있으면 모든 새 주문을 거부하고 매도만 허용할지 여부), 한도에 걸렸을 때 남길 기록을 적는다. (2) 계좌 상태(잔고·평가액·하루 시작 평가액)와 제안 주문 목록을 받아 주문마다 통과·거부를 내는 순수 함수/클래스를 만든다. 금액은 `Decimal`, float면 `TypeError`. (3) 긴급 정지는 파일(경로는 설정)이 있으면 켜진 것으로 보고, 켜고 끄는 명령(예: `python -m roboframework.risk halt`/`resume`)을 둔다. 읽을 수 없거나 망가진 설정은 모든 주문을 거부한다(안전한 쪽으로 실패). (4) 기본값은 잠정으로 정해 문서에 적고 보고에 올릴 결정으로 적는다. (5) 테스트: 한도마다 경계값, 긴급 정지 켜짐·꺼짐, 망가진 설정이면 거부, float 거부. 외부 API를 부르지 않는다. (6) `projinit check`가 모두 통과한다.
- 참고: S43(실전 계좌 주문 금지), E825, Architecture.md, Connectors.md 5절.

### M3-T7 → backtest
- 목표: 한국투자증권 국내 주식의 수수료·세금 기준을 정확히 조사해 자금 배분의 `CostModel` 구현으로 넣는다.
- 범위: backtest의 쓰는 곳 안에서 `Allocation.md`(필요하면 `Backtest.md`)를 먼저 고치고 `src/roboframework/allocation/`과 테스트를 고친다. 조사는 WebSearch·WebFetch로 하고 출처(주소와 확인한 날)를 문서에 적는다.
- 완료 조건: (1) 문서에 한국투자증권 국내 주식 온라인(API 포함) 매매 수수료율과 유관기관 제비용, 증권거래세·농어촌특별세의 시장별(KOSPI·KOSDAQ·KONEX) 세율과 시행 기간(2023~2026년 변경 포함, 매도에만), 금액 끝자리 처리(원 미만 절사 등), 모의투자 계좌의 수수료를 출처와 함께 적는다. 확인하지 못한 값은 그렇다고 적는다. (2) `KisCostModel`(이름은 정해도 됨)을 만든다: 매매 방향·시장·날짜(세율 시행 기간)를 보고 비용을 낸다. 시장 정보를 어디서 받는지(종목 정보, `InstrumentInfo` 등)를 정한다. (3) 연구 설정의 비율 비용(`buy_fee_rate`, `sell_fee_rate`, `sell_tax_rate`)과 견주어 차이를 보이고, 연구 설정을 새 모델로 바꿀지(바꾸면 판이 바뀜)는 바꾸지 말고 보고에 올릴 결정으로 적는다. (4) 테스트: 시장·날짜별 세율, 끝자리 처리, 매수·매도. 외부 API를 부르지 않는다. (5) `projinit check`가 모두 통과한다. 진짜 `private/`는 건드리지 않는다.
- 참고: Allocation.md 3절, E825.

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
