# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T8 → models
- 목표: 예측을 쓰는 포트폴리오(`CostAwareTopEqualStrategy`, 예측 크기를 쓰는 `ForecastSizeWeightStrategy`)가 새로 사고 갈아탈지를 기대수익 전체가 아니라 **시장의 몫을 뺀 종목의 몫**으로 판단하게 한다(사용자 결정 E777). 시장이 나쁠 때 현금을 늘리는 일은 3층이 한다(E537).
- 배경: 첫 GRPO 운용 시도(E776)에서 예측 시도 26의 예측이 75% 넘게 음수(크기 맞춤의 시장 몫이 음수)라 예측 상위 포트폴리오가 평가 252일 내내 평균 0.5종목, 현금 98.7%였다. 2층이 시장 타이밍까지 한 셈이다.
- 범위: models의 쓰는 곳 안에서 `Portfolio.md`(3.4, E509를 적은 곳, 5절의 질문 1 등)와 필요하면 `Models.md` 14절을 먼저 고치고 `models/portfolio_strategies.py`와 그 테스트를 고친다. backtest·experiments 파일은 고치지 않는다(필요하면 보고에 적음).
- 완료 조건: (1) 종목의 몫을 정의한다. 크기 맞춤(`Models.md` 14절)이 시장의 몫과 종목의 몫을 나누는 방식과 맞게, 전략이 받는 예측만으로 그날 계산할 수 있어야 한다(예: 그날 종목들 예측의 평균이나 중앙값을 빼기). 어느 쪽인지와 이유를 설계에 적는다. (2) 새로 살 기준과 갈아탈 기준이 종목의 몫 − 비용으로 바뀐다. 예측이 모두 음수여도 종목의 몫이 비용보다 큰 종목은 산다. (3) 예측 크기 비중 전략도 같은 원칙으로 맞추거나, 맞추지 않으면 이유를 적는다. (4) 명세(`roboframework.portfolio_report`)의 전망 등 기대수익을 적는 칸의 뜻이 바뀌면 설계에 적고 보고에 알린다(3층은 시장 상태로 시장을 본다). (5) 테스트: 모든 예측이 음수인 날에도 종목의 몫이 큰 종목을 담음, 기존 비용 기준 테스트가 새 정의로 맞게 고쳐짐. (6) `projinit check`가 모두 통과한다. 진짜 `private/`는 건드리지 않는다.
- 참고: E509, E537, E776, E777, `Portfolio.md` 3절·5절, `Models.md` 14절.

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
