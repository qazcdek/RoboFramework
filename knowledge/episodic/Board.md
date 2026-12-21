# blackboard

이 문서는 리드·작업자 팀의 작업 기억이다. 리드만 쓰고 모든 작업자가 읽는다. 형식은 [팀 규칙의 blackboard](../procedural/TeamRule.md#3-blackboard)를 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 맡긴 일

### M2-T12 → backtest
- 목표: 사용자가 정한 잇는 방식(E632)의 마지막 단계로, `QuoteHistory`가 배율 값을 `QuoteColumns.put_factor`로 넣고, `series`가 `QuoteColumns.align`의 결과를 `DailySeries._from_aligned`로 바꿔 돌려주게 한다. 그러면 통계량 계산의 `align_all`이 맞춘 결과를 다시 계산하지 않고 쓴다.
- 범위: backtest의 쓰는 곳 안에서 `Backtest.md` 4.3절을 먼저 고치고 `backtest/history.py`(필요하면 통계량 계산에 `trading_days`를 넘기는 곳)와 그 테스트를 고친다. 공개 인터페이스는 바꾸지 않는다.
- 완료 조건: (1) `QuoteHistory`가 배율이 1이 아닌 날마다 `put_factor(column, position, numerator, denominator)`를 부른다. (2) `series(first, stop, full_bars=…)`가 `QuoteColumns.align(first, stop, max_stale_days=MAX_STALE_DAYS, full_bars=…)`의 항목마다 `DailySeries._from_aligned(item, *, trading_days, first, stop, max_stale_days, share_factors=None)`로 바꿔 돌려준다(`max_stale_days`는 features의 `MAX_STALE_DAYS`). (3) 통계량 계산에 넘기는 `trading_days`가 `trading_days[first:stop]`과 같아 맞춘 결과가 실제로 쓰인다는 테스트가 있다(같은 튜플 객체를 넘기면 날짜 비교도 건너뛴다). (4) 결과가 지금과 같다: 옛 값 테스트와 `test_history.py`가 Rust와 Python 대체 구현 모두에서 통과한다. (5) `projinit check`가 모두 통과한다. 진짜 `private/`의 시도 기록에 시도를 더하지 않는다.
- 참고: E632, E636, R31, `Native.md` 5, 6절, `Features.md` 3.1, 3.2절, `Backtest.md` 4.3절.

## 공유 요약

### 실험 시간 재기(2차)
- 근거: M2-T12, E626. Rust 1단계 뒤 같은 실험을 다시 쟀다. 시세 읽기 130초, 워크포워드 1,027초(전 1,756초).
- 누적: `features/selected.py:31 compute_selected_features` 588초, `features/series.py:224 align_all` 208초, `features/series.py:151 __init__`(AlignedSeries) 206초, `backtest/history.py:45 series` 185초, `features/history.py:137 evaluate`/`formula_values.py:31 value` 175초, `backtest/stored_data.py:107 quotes` 154초.
- 자기 시간: `features/series.py:151 __init__` 78초(198만 번), `features/history.py:30 __init__` 62초(196만 번), `formula_values.py:35 _at` 54초, `features/series.py:67 _from_window` 38초(400만 번), `isinstance` 38초(7.2억 번), `features/series.py:254 _require_day` 35초, `features/series.py:136 position` 34초, `formula_values.py:77 _over_period` 34초, `features/series.py:178 return_between` 28초, `market.py:238 __post_init__` 26초(1,015만 번).

### 실험 시간 재기
- 근거: M2-T12. 리드가 `h5_linear`(설정 v3)를 실제 시세로 cProfile하며 돌렸다. 시세 읽기 137초, 워크포워드 1,756초.
- 자기 시간이 큰 함수: `backtest/history.py:96 pick` 161초(813만 번), `features/series.py:206 _to_positive_float` 156초(6.5억 번), `market.py:13 require_decimal` 133초(7억 번), `features/series.py:213 _require_day` 72초(5.5억 번), `features/series.py:110 __init__` 72초, `features/series.py:32 __init__` 58초(400만 번, 누적 680초), `features/history.py:30 __init__` 57초.
- 누적: `backtest/history.py:88 series` 900초(449만 번), `features/series.py:202 _to_floats` 468초, 비교 기준 전략 `references.py:170 _least_volatile` 697초와 `comparison.py:131 choose_largest` 365초가 날마다 시세 묶음을 다시 만든다. 통계량 계산 `features/selected.py:31` 553초, `formula_values.py` 약 167초, 시세 읽기 `stored_data.py:107 quotes` 153초.
