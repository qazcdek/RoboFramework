# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T11 → models
- 목표: 장세 지표 가운데 시장 전체 지표(`UniverseFeature`: `market_trend`, `market_volatility`, `volatility_trend`, `average_correlation`, `cross_dispersion`, `breadth_above_average`, `turnover_heat`, `limit_balance`, `concentration`)를 예측 모델이 받을 수 있게 한다. 지금 `boosted_trees`는 `check_columns`에서 "needs one or more features per stock and no others"로 거부하고, `rank_linear_with_average`는 `uses_market_trend` 하나만 받는다. 그래서 M2-T11의 시장 지표를 실험에서 시험할 수 없다.
- 범위: models의 쓰는 곳 안에서 `Models.md`(구조 절)와 `Features.md` 10절을 먼저 고치고 `models/`의 구조와 그 테스트를 고친다.
- 완료 조건: (1) 부스팅 트리가 시장 전체 지표를 받는다. 권장: 그날 모든 종목 행에 같은 값으로 붙여 넣는다(트리가 시장 상황에 따라 종목 지표를 다르게 쓸 수 있게). 학습과 예측이 같은 방식이다. (2) 순위로 바꾸는 선형 구조에서는 시장 지표가 순위를 바꾸지 않으므로 받지 않는 것이 맞는지, 받는다면 어떻게 쓰는지 정해 설계에 적는다. (3) 지금 실험(시장 지표를 쓰지 않는 것)의 실험 ID와 결과는 그대로다. (4) 공개 인터페이스나 실험 파일의 모양이 바뀌면 보고 본문에 따로 적는다. (5) `projinit check`가 모두 통과한다.
- 참고: E580, E589, `Features.md` 10절, `Models.md`의 부스팅 트리와 선형 구조 절.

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
